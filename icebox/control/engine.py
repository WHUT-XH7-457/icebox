"""1Hz 本地独立闭环控制引擎（不依赖网络与前端连接，退出时自动清零全部 PWM 通道）."""

from __future__ import annotations

import atexit
import logging
import threading
import time
from typing import Any, Callable, Dict, List, Optional

from ..config import ConfigManager, PROJECT_ROOT
from ..drivers.actuators import ActuatorController
from ..drivers.door import DoorSensor
from ..drivers.ds18b20 import DS18B20Manager
from ..drivers.pca9685 import PCA9685Driver
from ..storage.db import StorageDB
from .controllers import ThermalControlSuite
from .safety import SafetySupervisor
from .thermal_theory import predict_thermal_equilibrium

logger = logging.getLogger(__name__)


class IceboxEngine:
    """整合传感器驱动、温控算法、安全层、执行器联锁与数据日志."""

    def __init__(self, config_mgr: ConfigManager) -> None:
        self.config_mgr = config_mgr
        cfg = self.config_mgr.snapshot()

        hw = cfg.get("hardware", {})
        mock = bool(hw.get("mock", False))

        self.pwm = PCA9685Driver(
            bus_num=int(hw.get("i2c_bus", 2)),
            address=int(hw.get("pca9685_addr", 0x40)),
            freq_hz=float(hw.get("pwm_freq_hz", 500)),
            mock=mock,
        )
        fan_cfg = cfg.get("control", {}).get("fan", {})
        self.actuators = ActuatorController(
            pwm=self.pwm,
            tec_channel=int(hw.get("tec_channel", 0)),
            fan_channel=int(hw.get("fan_channel", 1)),
            fan_min_duty=float(fan_cfg.get("min_duty", 0.40)),
            kickstart_sec=float(fan_cfg.get("kickstart_sec", 1.2)),
            cooldown_after_tec_sec=float(fan_cfg.get("cooldown_after_tec_sec", 30.0)),
        )

        s_cfg = cfg.get("sensors", {})
        self.sensors = DS18B20Manager(
            base_dir=str(s_cfg.get("w1_base_dir", "/sys/bus/w1/devices")),
            poll_interval_sec=float(s_cfg.get("poll_interval_sec", 1.0)),
            stale_timeout_sec=float(s_cfg.get("stale_timeout_sec", 8.0)),
            mock=mock,
        )
        self.door = DoorSensor(
            chip_path=str(hw.get("door_gpio_chip", "/dev/gpiochip1")),
            line_offset=int(hw.get("door_gpio_line", 70)),
            closed_level=int(hw.get("door_closed_level", 0)),
            debounce_ms=float(hw.get("door_debounce_ms", 50.0)),
            mock=mock,
        )

        self.safety = SafetySupervisor(cfg.get("safety", {}))
        self.controllers = ThermalControlSuite(PROJECT_ROOT, cfg.get("control", {}))

        st_cfg = cfg.get("storage", {})
        db_rel = st_cfg.get("db_path", "data/icebox.db")
        db_path = PROJECT_ROOT / db_rel if not str(db_rel).startswith("/") else db_rel
        self.db = StorageDB(
            db_path=db_path,
            flush_interval_sec=float(st_cfg.get("flush_interval_sec", 10.0)),
            retention_days=int(st_cfg.get("retention_days", 90)),
        )

        self._lock = threading.RLock()
        self._manual_tec = 0.0
        self._manual_fan = 0.0
        self._latest_status: Dict[str, Any] = {}
        self._stop_evt = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._listeners: List[Callable[[Dict[str, Any]], None]] = []

        atexit.register(self.emergency_shutdown)

    def add_listener(self, cb: Callable[[Dict[str, Any]], None]) -> None:
        with self._lock:
            self._listeners.append(cb)

    def start(self) -> None:
        self.sensors.start()
        if not self.sensors.mock:
            self.sensors._scan_once()
        self._stop_evt.clear()
        self.db.record_event("INFO", "startup", "TEC-11 主控引擎已启动")
        self.step_once()
        self._thread = threading.Thread(
            target=self._run_loop, name="icebox-control-loop", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_evt.set()
        if self._thread is not None:
            self._thread.join(timeout=3.0)
        self.emergency_shutdown()
        self.sensors.stop()
        self.door.close()
        self.db.record_event("INFO", "shutdown", "TEC-11 主控引擎安全停止，PWM 已全部清零")
        self.db.flush()

    def emergency_shutdown(self) -> None:
        try:
            self.actuators.emergency_off()
            self.pwm.close()
        except Exception:
            pass

    def _run_loop(self) -> None:
        last_t = time.monotonic()
        while not self._stop_evt.is_set():
            t0 = time.monotonic()
            dt = max(0.2, min(5.0, t0 - last_t))
            last_t = t0
            try:
                self.step_once(dt=dt, now_mono=t0)
            except Exception as exc:
                logger.exception("Control loop error, forcing emergency off: %s", exc)
                self.actuators.emergency_off()
                self.db.record_event("ERROR", "loop_crash", f"控制循环异常: {exc}")
            period = float(
                self.config_mgr.snapshot().get("control", {}).get("loop_period_sec", 1.0)
            )
            deadline = t0 + period
            last_door = self._latest_status.get("door", {}).get("open")
            while not self._stop_evt.is_set():
                rem = deadline - time.monotonic()
                if rem <= 0:
                    break
                self._stop_evt.wait(min(0.15, rem))
                # 150ms 门磁边沿极速检测：开关门瞬间立即响应切断 TEC 并推送前端
                cur_open, _ = self.door.poll()
                if last_door is not None and cur_open != last_door:
                    break

    def step_once(self, dt: float = 1.0, now_mono: Optional[float] = None) -> Dict[str, Any]:
        now_mono = time.monotonic() if now_mono is None else now_mono
        now_wall = time.time()
        cfg = self.config_mgr.snapshot()
        ctrl_cfg = cfg.get("control", {})

        mode = str(ctrl_cfg.get("mode", "off"))
        controller_type = str(ctrl_cfg.get("controller_type", "learned"))
        setpoint_c = float(ctrl_cfg.get("setpoint_c", 4.0))
        mapping = cfg.get("sensors", {}).get("mapping", {})

        temps = self.sensors.get_mapped(mapping)
        discovered = self.sensors.get_all_discovered()
        door_open, door_open_sec = self.door.poll()

        # 先做一次预评估了解是否需要冻结控制器积分
        pre_safety = self.safety.evaluate(
            mode=mode,
            raw_tec_duty=0.0,
            raw_fan_duty=0.0,
            temps=temps,
            door_open=door_open,
            door_open_sec=door_open_sec,
            now=now_mono,
        )

        if mode == "manual":
            with self._lock:
                raw_tec = self._manual_tec
                raw_fan = self._manual_fan
            ctrl_out = self.controllers.compute(
                mode="off",
                controller_type=controller_type,
                target_setpoint_c=setpoint_c,
                temps=temps,
                dt=dt,
                now=now_mono,
                frozen=True,
            )
            used_ctrl = "manual"
        else:
            ctrl_out = self.controllers.compute(
                mode=mode,
                controller_type=controller_type,
                target_setpoint_c=setpoint_c,
                temps=temps,
                dt=dt,
                now=now_mono,
                frozen=pre_safety.controller_frozen,
            )
            raw_tec = ctrl_out.tec_duty
            raw_fan = 0.0
            used_ctrl = ctrl_out.controller_used

        # 正式经过安全层裁决
        decision = self.safety.evaluate(
            mode=mode,
            raw_tec_duty=raw_tec,
            raw_fan_duty=raw_fan,
            temps=temps,
            door_open=door_open,
            door_open_sec=door_open_sec,
            now=now_mono,
        )
        events = pre_safety.events + [
            e for e in decision.events if e not in pre_safety.events
        ]

        act_state = self.actuators.apply(
            tec_duty=decision.tec_duty,
            fan_target_duty=decision.fan_duty,
            now=now_mono,
        )

        # 估算整机 12V 实时电功率 (TEC 72W@100% + 风扇 3.2W@100% + 泵 5W 当非 off 时)
        est_power_w = round(
            72.0 * act_state.tec_duty
            + 3.24 * act_state.fan_duty
            + (5.0 if act_state.tec_duty > 0 or act_state.fan_duty > 0 else 0.0),
            1,
        )

        l_cfg = ctrl_cfg.get("learned", {})
        theory = predict_thermal_equilibrium(
            t_box=temps.get("t_box"),
            t_hot=temps.get("t_hot"),
            t_env=temps.get("t_env"),
            r_box_k_per_w=float(l_cfg.get("r_box_k_per_w", self.controllers.r_box)),
            c_eff_j_per_k=float(l_cfg.get("c_box_j_per_k", 1250.0)),
            r_cold_k_per_w=float(l_cfg.get("r_cold_k_per_w", 0.35)),
            fan_heat_w=float(l_cfg.get("fan_internal_heat_w", 1.44)),
            q_max_w=float(l_cfg.get("tec_qmax_w", 38.0)),
            dt_max_k=float(l_cfg.get("tec_dt_max_k", 58.0)),
        )

        status = {
            "ts": round(now_wall, 2),
            "iso_time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now_wall)),
            "mode": mode,
            "state": decision.state,
            "controller_type": controller_type,
            "controller_used": used_ctrl,
            "setpoint_c": setpoint_c,
            "effective_setpoint_c": ctrl_out.effective_setpoint_c,
            "setpoint_min_c": float(ctrl_cfg.get("setpoint_min_c", -1.0)),
            "setpoint_max_c": float(ctrl_cfg.get("setpoint_max_c", 8.0)),
            "temps": temps,
            "sensor_mapping": mapping,
            "discovered_sensors": discovered,
            "door": {
                "open": door_open,
                "open_sec": door_open_sec,
                "online": self.door.online,
            },
            "actuators": {
                "tec_duty": act_state.tec_duty,
                "fan_duty": act_state.fan_duty,
                "pi_baseline_duty": ctrl_out.pi_baseline_duty,
                "feedforward_duty": ctrl_out.feedforward_duty,
                "fan_kickstarting": act_state.fan_kickstarting,
                "fan_cooling_down": act_state.fan_cooling_down,
                "pca9685_online": self.pwm.online,
                "est_power_w": est_power_w,
            },
            "alarms": decision.active_alarms,
            "defrosting": decision.defrosting,
            "ml_model_loaded": self.controllers._ml_model is not None,
            "theory": theory,
        }

        with self._lock:
            self._latest_status = status
            listeners = list(self._listeners)

        self.db.buffer_sample(
            {
                "ts": now_wall,
                "t_box": temps.get("t_box"),
                "t_cold": temps.get("t_cold"),
                "t_hot": temps.get("t_hot"),
                "t_env": temps.get("t_env"),
                "door_open": door_open,
                "tec_duty": act_state.tec_duty,
                "fan_duty": act_state.fan_duty,
                "pi_duty": ctrl_out.pi_baseline_duty,
                "ff_duty": ctrl_out.feedforward_duty,
                "setpoint": setpoint_c,
                "mode": mode,
                "controller": used_ctrl,
                "state": decision.state,
            }
        )
        for level, ev_type, msg in events:
            self.db.record_event(level, ev_type, msg, ts=now_wall)

        for cb in listeners:
            try:
                cb(status)
            except Exception:
                pass
        return status

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._latest_status)

    def set_setpoint(self, setpoint_c: float) -> Dict[str, Any]:
        cfg = self.config_mgr.snapshot().get("control", {})
        lo = float(cfg.get("setpoint_min_c", -1.0))
        hi = float(cfg.get("setpoint_max_c", 8.0))
        val = round(float(setpoint_c), 2)
        if not (lo <= val <= hi):
            raise ValueError(f"目标温度需在 {lo}~{hi} ℃ 范围内")
        self.config_mgr.update_control(setpoint_c=val)
        self.db.record_event("INFO", "setpoint", f"目标温度更新为 {val:.1f} ℃")
        return self.get_status()

    def set_mode(self, mode: str, manual_tec: float = 0.0, manual_fan: float = 0.0) -> Dict[str, Any]:
        if mode not in {"off", "auto", "eco", "manual"}:
            raise ValueError(f"未知模式: {mode}")
        with self._lock:
            self._manual_tec = max(0.0, min(1.0, float(manual_tec)))
            self._manual_fan = max(0.0, min(1.0, float(manual_fan)))
        if mode == "off":
            self.controllers.reset()
            self.actuators.emergency_off()
        self.config_mgr.update_control(mode=mode)
        self.db.record_event("INFO", "mode", f"运行模式切换为 {mode}")
        return self.step_once()

    def set_controller_type(self, controller_type: str) -> Dict[str, Any]:
        if controller_type not in {"pi", "adaptive_pi", "learned"}:
            raise ValueError(f"未知控制器类型: {controller_type}")
        self.config_mgr.update_control(controller_type=controller_type)
        self.controllers.update_config(self.config_mgr.snapshot().get("control", {}))
        self.db.record_event("INFO", "controller", f"温控策略切换为 {controller_type}")
        return self.get_status()

    def set_sensor_mapping(self, mapping: Dict[str, str]) -> Dict[str, Any]:
        updated = self.config_mgr.update_sensor_mapping(mapping)
        self.db.record_event("INFO", "sensor_map", f"探头位置映射已更新: {updated}")
        return self.step_once()

    def start_defrost(self) -> Dict[str, Any]:
        self.safety.trigger_manual_defrost(time.monotonic())
        self.db.record_event("INFO", "defrost_manual", "手动触发除霜")
        return self.step_once()
