"""TEC-11 安全保护、温控算法、执行器联锁与 REST API 单元测试."""

from __future__ import annotations

from pathlib import Path
import pytest

from icebox.config import ConfigManager
from icebox.control.controllers import ThermalControlSuite
from icebox.control.safety import SafetySupervisor
from icebox.control.thermal_theory import predict_thermal_equilibrium
from icebox.drivers.actuators import ActuatorController
from icebox.drivers.pca9685 import PCA9685Driver
from icebox.server.app import create_app


def _make_test_config(tmp_path: Path) -> Path:
    cfg_file = tmp_path / "icebox.yaml"
    cfg_file.write_text(
        f"""
hardware:
  mock: true
  pwm_freq_hz: 500
sensors:
  mapping:
    t_box: "28-0301a279cea9"
    t_cold: "28-3c01d607125f"
    t_hot: "28-3c01d60714e9"
    t_env: "28-3c01d6072f40"
control:
  mode: "off"
  controller_type: "learned"
  setpoint_c: 4.0
  setpoint_min_c: -1.0
  setpoint_max_c: 8.0
  pi:
    kp: 0.22
    ki: 0.01
    max_duty: 1.0
  fan:
    min_duty: 0.40
    kickstart_sec: 1.2
    cooldown_after_tec_sec: 30.0
safety:
  hot_derate_start_c: 55.0
  hot_cutoff_c: 65.0
  box_freeze_cutoff_c: -2.0
  door_resume_delay_sec: 3.0
  door_open_warn_sec: 60.0
  defrost_trigger_cold_c: -6.0
  defrost_hold_sec: 10.0
  defrost_exit_cold_c: 2.0
storage:
  db_path: "{(tmp_path / 'test.db').as_posix()}"
  flush_interval_sec: 1.0
server:
  access_token: "testtoken"
""",
        encoding="utf-8",
    )
    return cfg_file


def test_door_open_and_resume_delay():
    sup = SafetySupervisor({"door_resume_delay_sec": 3.0})
    temps = {"t_box": 10.0, "t_cold": 5.0, "t_hot": 32.0, "t_env": 25.0}

    # 开门立即切 0%
    d1 = sup.evaluate(
        mode="auto", raw_tec_duty=0.8, raw_fan_duty=0.8,
        temps=temps, door_open=True, door_open_sec=1.0, now=10.0,
    )
    assert d1.tec_duty == 0.0
    assert d1.state == "door_open"

    # 刚关门 1 秒内保持等待，不开 TEC
    d2 = sup.evaluate(
        mode="auto", raw_tec_duty=0.8, raw_fan_duty=0.8,
        temps=temps, door_open=False, door_open_sec=0.0, now=11.0,
    )
    assert d2.tec_duty == 0.0
    assert d2.state == "door_resume_wait"

    # 关门满 3.5 秒后自动恢复
    d3 = sup.evaluate(
        mode="auto", raw_tec_duty=0.8, raw_fan_duty=0.8,
        temps=temps, door_open=False, door_open_sec=0.0, now=14.6,
    )
    assert d3.tec_duty == 0.8
    assert d3.state == "cooling"


def test_overheat_derate_and_cutoff_latch():
    sup = SafetySupervisor({"hot_derate_start_c": 55.0, "hot_cutoff_c": 65.0})

    # 60℃ 线性降额至 50% 上限
    d_derate = sup.evaluate(
        mode="auto", raw_tec_duty=0.9, raw_fan_duty=0.5,
        temps={"t_box": 8.0, "t_cold": 2.0, "t_hot": 60.0, "t_env": 25.0},
        door_open=False, door_open_sec=0.0, now=1.0,
    )
    assert abs(d_derate.tec_duty - 0.5) < 1e-6
    assert d_derate.fan_duty == 1.0
    assert d_derate.state == "hot_derating"

    # 66℃ 触发过热锁存切断，风扇满速排热
    d_cut = sup.evaluate(
        mode="auto", raw_tec_duty=0.9, raw_fan_duty=0.5,
        temps={"t_box": 8.0, "t_cold": 2.0, "t_hot": 66.0, "t_env": 25.0},
        door_open=False, door_open_sec=0.0, now=2.0,
    )
    assert d_cut.tec_duty == 0.0
    assert d_cut.fan_duty == 1.0
    assert d_cut.state == "fault_overheat"


def test_freeze_guard_and_sensor_offline():
    sup = SafetySupervisor({"box_freeze_cutoff_c": -2.0})

    # T1 <= -2℃ 防冻切断
    d_frz = sup.evaluate(
        mode="auto", raw_tec_duty=0.5, raw_fan_duty=0.5,
        temps={"t_box": -2.2, "t_cold": -8.0, "t_hot": 35.0, "t_env": 24.0},
        door_open=False, door_open_sec=0.0, now=1.0,
    )
    assert d_frz.tec_duty == 0.0
    assert d_frz.state == "freeze_guard"

    # 热端探头掉线必须停用 TEC
    d_off = sup.evaluate(
        mode="auto", raw_tec_duty=0.5, raw_fan_duty=0.5,
        temps={"t_box": 6.0, "t_cold": 1.0, "t_hot": None, "t_env": 24.0},
        door_open=False, door_open_sec=0.0, now=2.0,
    )
    assert d_off.tec_duty == 0.0
    assert d_off.state == "fault_sensor"


def test_fan_kickstart_and_cooldown():
    pwm = PCA9685Driver(mock=True)
    act = ActuatorController(pwm, fan_min_duty=0.40, kickstart_sec=1.2, cooldown_after_tec_sec=30.0)

    # 首次启动 0s: 风扇先打 100% 启动脉冲
    s1 = act.apply(tec_duty=0.2, fan_target_duty=0.0, now=100.0)
    assert s1.fan_duty == 1.0
    assert s1.fan_kickstarting is True

    # 1.5s 后恢复正常联锁比例 (>=40%)
    s2 = act.apply(tec_duty=0.2, fan_target_duty=0.0, now=101.5)
    assert 0.40 <= s2.fan_duty < 1.0
    assert s2.fan_kickstarting is False

    # TEC 停机后 5s 仍在余热排风期
    s3 = act.apply(tec_duty=0.0, fan_target_duty=0.0, now=105.0)
    assert s3.tec_duty == 0.0
    assert s3.fan_duty == 0.40
    assert s3.fan_cooling_down is True


def test_ml_anomaly_fallback_to_pi(tmp_path: Path):
    suite = ThermalControlSuite(tmp_path, {"pi": {"kp": 0.2, "ki": 0.01}})

    class BadModel:
        def predict(self, _x):
            return [float("nan")]

    suite._ml_model = BadModel()
    out = suite.compute(
        mode="auto",
        controller_type="learned",
        target_setpoint_c=4.0,
        temps={"t_box": 10.0, "t_cold": 6.0, "t_hot": 30.0, "t_env": 25.0},
        dt=1.0,
        now=1.0,
        frozen=False,
    )
    assert out.fallback_triggered is True
    assert out.controller_used == "pi_fallback"
    assert out.tec_duty == out.pi_baseline_duty


def test_thermal_equilibrium_prediction():
    # 热端越低，能达到的 T1 理论最低温度越低；热端升高，理论最低温度上升
    p_cool_hot = predict_thermal_equilibrium(t_box=18.0, t_hot=28.0, t_env=19.0)
    p_warm_hot = predict_thermal_equilibrium(t_box=18.0, t_hot=42.0, t_env=19.0)
    assert p_cool_hot["t1_min_c"] < p_warm_hot["t1_min_c"]
    assert p_cool_hot["eta_min"] > 0.0

    # 当箱温已接近理论最低温 (<= +0.5℃) 时，剩余时间应为 0
    p_done = predict_thermal_equilibrium(
        t_box=p_cool_hot["t1_min_c"] + 0.2, t_hot=28.0, t_env=19.0
    )
    assert p_done["eta_min"] == 0.0


def test_api_endpoints_and_auth(tmp_path: Path):
    pytest.importorskip("httpx2")
    from fastapi.testclient import TestClient

    cfg_path = _make_test_config(tmp_path)
    app = create_app(cfg_path)
    with TestClient(app) as client:
        r = client.get("/api/status")
        assert r.status_code == 200
        assert r.json()["mode"] == "off"

        # 未带口令被拒绝
        r_unauth = client.post("/api/setpoint", json={"setpoint_c": -0.5})
        assert r_unauth.status_code == 401

        # 带正确口令设定 -0.5℃ 成功
        headers = {"X-Access-Token": "testtoken"}
        r_ok = client.post("/api/setpoint", json={"setpoint_c": -0.5}, headers=headers)
        assert r_ok.status_code == 200
        assert r_ok.json()["setpoint_c"] == -0.5

        # 超界温度 (-3.0℃) 被校验拦截
        r_bad = client.post("/api/setpoint", json={"setpoint_c": -3.0}, headers=headers)
        assert r_bad.status_code == 400
