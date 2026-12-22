"""温控算法层：
- BaselinePIController (pi): 固定参数抗积分饱和 PI 基线 + 设定值斜坡
- AdaptivePIController (adaptive_pi): L1 基于冷热端温差 ΔT 与误差带的增益调度 PI
- LearnedFeedforwardController (learned): L2 物理灰箱 / scikit-learn 模型前馈 + 自适应反馈 + 异常自动回退 PI
"""

from __future__ import annotations

import logging
import math
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)


@dataclass
class ControlOutput:
    tec_duty: float
    pi_baseline_duty: float
    feedforward_duty: float
    effective_setpoint_c: float
    controller_used: str
    fallback_triggered: bool = False


class SetpointRamper:
    """设定值斜坡发生器，防止大幅下调设定点引发严重积分超调."""

    def __init__(self, rate_c_per_min: float = 1.5) -> None:
        self.rate_c_per_sec = max(0.005, float(rate_c_per_min) / 60.0)
        self._current: Optional[float] = None

    def reset(self, value: Optional[float] = None) -> None:
        self._current = value

    def step(self, target: float, current_temp: float, dt: float) -> float:
        if self._current is None:
            # 首次启动从当前箱温与目标的折中处平滑切入
            self._current = current_temp if abs(current_temp - target) > 1.0 else target
        max_step = self.rate_c_per_sec * max(0.1, dt)
        diff = target - self._current
        if abs(diff) <= max_step:
            self._current = target
        else:
            self._current += math.copysign(max_step, diff)
        return self._current


class BaselinePIController:
    """固定参数 PI 控制器（带 Clamping 抗积分饱和）."""

    def __init__(self, kp: float = 0.22, ki: float = 0.008) -> None:
        self.kp = float(kp)
        self.ki = float(ki)
        self.integral = 0.0

    def reset(self) -> None:
        self.integral = 0.0

    def step(
        self,
        t_box: float,
        setpoint: float,
        dt: float,
        max_duty: float = 1.0,
        frozen: bool = False,
        kp_scale: float = 1.0,
        ki_scale: float = 1.0,
        feedforward: float = 0.0,
    ) -> float:
        if frozen:
            self.integral = max(0.0, min(max_duty, self.integral * 0.95))
            return 0.0

        error = t_box - setpoint  # 箱温高于设定值 -> error > 0 -> 需要制冷
        kp_eff = self.kp * kp_scale
        ki_eff = self.ki * ki_scale

        candidate_i = self.integral + ki_eff * error * dt
        raw = feedforward + kp_eff * error + candidate_i

        # 条件抗积分饱和：仅在未饱和或误差方向有助于退出饱和时更新积分器
        if (0.0 < raw < max_duty) or (raw >= max_duty and error < 0.0) or (raw <= 0.0 and error > 0.0):
            self.integral = max(-0.35, min(max_duty, candidate_i))

        out = feedforward + kp_eff * error + self.integral
        return max(0.0, min(max_duty, out))


class ThermalControlSuite:
    """同时维护 PI 基线与学习型前馈控制器，支持运行时一键无扰切换及异常回退."""

    def __init__(self, project_root: Path, ctrl_cfg: Dict[str, Any]) -> None:
        self.project_root = project_root
        self.ramper = SetpointRamper(ctrl_cfg.get("setpoint_ramp_c_per_min", 1.5))
        self.pi_base = BaselinePIController()
        self.pi_active = BaselinePIController()
        self._ml_model = None
        self._ml_mtime = 0.0
        self._last_duty = 0.0
        self._temp_hist: deque[tuple[float, float]] = deque(maxlen=60)
        self.update_config(ctrl_cfg)

    def update_config(self, ctrl_cfg: Dict[str, Any]) -> None:
        self.ramper.rate_c_per_sec = max(
            0.005, float(ctrl_cfg.get("setpoint_ramp_c_per_min", 1.5)) / 60.0
        )
        pi_cfg = ctrl_cfg.get("pi", {})
        for ctrl in (self.pi_base, self.pi_active):
            ctrl.kp = float(pi_cfg.get("kp", 0.22))
            ctrl.ki = float(pi_cfg.get("ki", 0.008))
        self.max_duty = float(pi_cfg.get("max_duty", 1.0))
        self.eco_max_duty = float(pi_cfg.get("eco_max_duty", 0.70))
        self.eco_offset_c = float(ctrl_cfg.get("eco_offset_c", 1.5))

        l_cfg = ctrl_cfg.get("learned", {})
        self.model_path = self.project_root / str(
            l_cfg.get("model_path", "data/feedforward_model.joblib")
        )
        self.r_box = float(l_cfg.get("r_box_k_per_w", 1.45))
        self.c_box = float(l_cfg.get("c_box_j_per_k", 420.0))
        self.tec_qmax = float(l_cfg.get("tec_qmax_w", 38.0))
        self.tec_dt_max = float(l_cfg.get("tec_dt_max_k", 58.0))
        self.max_delta_per_sec = float(l_cfg.get("max_delta_per_sec", 0.15))
        self.max_dev_from_pi = float(l_cfg.get("max_deviation_from_pi", 0.45))
        self._try_load_model()

    def _try_load_model(self) -> None:
        if not self.model_path.exists():
            if self._ml_mtime > 0.0:
                self._ml_model = None
                self._ml_mtime = 0.0
            return
        try:
            mtime = self.model_path.stat().st_mtime
            if self._ml_model is not None and mtime == self._ml_mtime:
                return
            import joblib

            loaded = joblib.load(self.model_path)
            self._ml_model = loaded["model"] if isinstance(loaded, dict) and "model" in loaded else loaded
            if isinstance(loaded, dict) and "greybox" in loaded:
                gb = loaded["greybox"]
                self.r_box = float(gb.get("r_box_k_per_w", self.r_box))
                self.c_box = float(gb.get("c_box_j_per_k", self.c_box))
            self._ml_mtime = mtime
            logger.info("Loaded learned feedforward model from %s", self.model_path)
        except Exception as exc:
            logger.warning("Failed to load ML model (%s), using grey-box prior.", exc)
            self._ml_model = None

    def reset(self) -> None:
        self.pi_base.reset()
        self.pi_active.reset()
        self.ramper.reset()
        self._last_duty = 0.0
        self._temp_hist.clear()

    def _estimate_rate_c_per_min(self, now: float, t_box: float) -> float:
        self._temp_hist.append((now, t_box))
        if len(self._temp_hist) < 5:
            return 0.0
        t0, v0 = self._temp_hist[0]
        dt = now - t0
        if dt < 2.0:
            return 0.0
        return (t_box - v0) / dt * 60.0

    @staticmethod
    def _adaptive_scales(t_box: float, setpoint: float, t_hot: float) -> tuple[float, float]:
        dt_th = max(0.0, t_hot - t_box)
        # 温差越大 TEC 制冷系数越低，适度提高比例增益补偿非线性衰减
        gain = 0.90 + 0.018 * min(30.0, dt_th)
        err = abs(t_box - setpoint)
        if err < 0.25:
            # 稳态细调带降低比例抖动
            return gain * 0.75, 1.0
        return gain, 1.05

    def _greybox_feedforward(self, setpoint: float, t_box: float, t_hot: float, t_env: float) -> float:
        q_leak = max(0.0, (t_env - setpoint) / max(0.2, self.r_box))
        dt_th = max(0.0, t_hot - min(t_box, setpoint))
        cop_factor = max(0.18, 1.0 - dt_th / max(20.0, self.tec_dt_max))
        q_avail = max(4.0, self.tec_qmax * cop_factor)
        return max(0.0, min(0.85, q_leak / q_avail))

    def compute(
        self,
        *,
        mode: str,
        controller_type: str,
        target_setpoint_c: float,
        temps: Dict[str, Optional[float]],
        dt: float,
        now: float,
        frozen: bool,
    ) -> ControlOutput:
        self._try_load_model()
        eff_target = target_setpoint_c + (self.eco_offset_c if mode == "eco" else 0.0)
        duty_cap = self.eco_max_duty if mode == "eco" else self.max_duty

        t_box = temps.get("t_box")
        if t_box is None or mode == "off":
            self.reset()
            return ControlOutput(0.0, 0.0, 0.0, eff_target, controller_type)

        t_hot = temps.get("t_hot") if temps.get("t_hot") is not None else (t_box + 15.0)
        t_env = temps.get("t_env") if temps.get("t_env") is not None else 24.0
        t_cold = temps.get("t_cold") if temps.get("t_cold") is not None else t_box

        ramped_sp = self.ramper.step(eff_target, t_box, dt)
        rate_cpm = self._estimate_rate_c_per_min(now, t_box)

        # 始终并行计算基线 PI 输出（用于对比指标与异常兜底回退）
        pi_ref = self.pi_base.step(
            t_box=t_box,
            setpoint=ramped_sp,
            dt=dt,
            max_duty=duty_cap,
            frozen=frozen,
        )

        if frozen:
            self.pi_active.step(t_box, ramped_sp, dt, max_duty=duty_cap, frozen=True)
            self._last_duty = 0.0
            return ControlOutput(0.0, round(pi_ref, 4), 0.0, round(ramped_sp, 3), controller_type)

        if controller_type == "pi":
            self.pi_active.integral = self.pi_base.integral
            self._last_duty = pi_ref
            return ControlOutput(
                round(pi_ref, 4), round(pi_ref, 4), 0.0, round(ramped_sp, 3), "pi"
            )

        kp_s, ki_s = self._adaptive_scales(t_box, ramped_sp, t_hot)
        if controller_type == "adaptive_pi":
            duty = self.pi_active.step(
                t_box=t_box,
                setpoint=ramped_sp,
                dt=dt,
                max_duty=duty_cap,
                kp_scale=kp_s,
                ki_scale=ki_s,
            )
            self._last_duty = duty
            return ControlOutput(
                round(duty, 4), round(pi_ref, 4), 0.0, round(ramped_sp, 3), "adaptive_pi"
            )

        # L2 学习型前馈 + 自适应反馈微调
        fallback = False
        u_ff = self._greybox_feedforward(eff_target, t_box, t_hot, t_env)
        used_name = "learned_greybox"

        if self._ml_model is not None:
            try:
                feats = [[
                    eff_target,
                    t_box,
                    t_cold,
                    t_hot,
                    t_env,
                    t_hot - t_box,
                    t_env - eff_target,
                    rate_cpm,
                ]]
                pred = float(self._ml_model.predict(feats)[0])
                if not math.isfinite(pred) or pred < -0.2 or pred > 1.2:
                    raise ValueError(f"Out-of-bounds prediction: {pred}")
                # 物理先验与数据模型融合，稳健防过拟合
                u_ff = max(0.0, min(0.90, 0.7 * pred + 0.3 * u_ff))
                used_name = "learned_ml"
            except Exception as exc:
                logger.warning("ML inference anomaly (%s), falling back to PI.", exc)
                fallback = True

        if fallback:
            duty = pi_ref
            u_ff = 0.0
            used_name = "pi_fallback"
        else:
            # 有前馈承担稳态负荷，PI 只负责消除残差（比例适度收敛防超调）
            raw_duty = self.pi_active.step(
                t_box=t_box,
                setpoint=eff_target,
                dt=dt,
                max_duty=duty_cap,
                kp_scale=kp_s * 0.85,
                ki_scale=ki_s * 0.75,
                feedforward=u_ff,
            )
            # 异常大偏差校验：若箱温已明显低于设定点但模型仍推高占空比，立即回退 PI
            if (t_box < eff_target - 0.4) and (raw_duty - pi_ref > self.max_dev_from_pi):
                duty = pi_ref
                fallback = True
                used_name = "pi_fallback"
            else:
                max_step = self.max_delta_per_sec * max(0.2, dt)
                delta = raw_duty - self._last_duty
                if abs(delta) > max_step:
                    duty = self._last_duty + math.copysign(max_step, delta)
                else:
                    duty = raw_duty
                duty = max(0.0, min(duty_cap, duty))

        self._last_duty = duty
        return ControlOutput(
            tec_duty=round(duty, 4),
            pi_baseline_duty=round(pi_ref, 4),
            feedforward_duty=round(u_ff, 4),
            effective_setpoint_c=round(eff_target, 3),
            controller_used=used_name,
            fallback_triggered=fallback,
        )
