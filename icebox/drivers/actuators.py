"""高层执行器封装：TEC 与风扇联锁、2pin 风扇 100% 启动脉冲、40% 下限及停机延迟排热."""

from __future__ import annotations

import time
from dataclasses import dataclass

from .pca9685 import PCA9685Driver


@dataclass
class ActuatorState:
    tec_duty: float
    fan_duty: float
    fan_kickstarting: bool
    fan_cooling_down: bool


class ActuatorController:
    """保证物理与硬件约束：
    1. TEC 开启 (>0) 时，风扇必须同时运转（至少 >= min_duty）。
    2. 2pin 风扇从静止启动时，先输出 100% 满占空比 kickstart_sec 秒，防止低电压卡死。
    3. 风扇运行占空比硬下限 min_duty (默认 40%)。
    4. TEC 从运行转为停止后，风扇继续以 min_duty 运转 cooldown_after_tec_sec 秒排走热端余热。
    """

    def __init__(
        self,
        pwm: PCA9685Driver,
        tec_channel: int = 0,
        fan_channel: int = 1,
        fan_min_duty: float = 0.40,
        kickstart_sec: float = 1.2,
        cooldown_after_tec_sec: float = 30.0,
    ) -> None:
        self.pwm = pwm
        self.tec_channel = int(tec_channel)
        self.fan_channel = int(fan_channel)
        self.fan_min_duty = max(0.35, min(1.0, float(fan_min_duty)))
        self.kickstart_sec = max(0.5, float(kickstart_sec))
        self.cooldown_after_tec_sec = max(0.0, float(cooldown_after_tec_sec))

        self._fan_was_running = False
        self._kickstart_until = 0.0
        self._cooldown_until = 0.0
        self._tec_was_running = False

    def apply(
        self,
        tec_duty: float,
        fan_target_duty: float,
        now: float | None = None,
    ) -> ActuatorState:
        now = time.monotonic() if now is None else now
        tec_duty = max(0.0, min(1.0, float(tec_duty)))
        if tec_duty < 0.01:
            tec_duty = 0.0

        # 记录 TEC 刚停机时刻，启动余热排风倒计时
        if self._tec_was_running and tec_duty == 0.0:
            self._cooldown_until = max(
                self._cooldown_until, now + self.cooldown_after_tec_sec
            )
        self._tec_was_running = tec_duty > 0.0

        cooling_down = (tec_duty == 0.0) and (now < self._cooldown_until)

        # 计算风扇目标：联锁要求 TEC 开或排余热期间风扇必须开启
        desired_fan = float(fan_target_duty)
        if tec_duty > 0.0:
            # 随 TEC 功率自动提升风量：40% 起步，满载 TEC 时风扇 100%
            auto_fan = self.fan_min_duty + (1.0 - self.fan_min_duty) * tec_duty
            desired_fan = max(desired_fan, auto_fan)
        elif cooling_down:
            desired_fan = max(desired_fan, self.fan_min_duty)

        kickstarting = False
        if desired_fan <= 0.01:
            actual_fan = 0.0
            self._fan_was_running = False
        else:
            desired_fan = max(self.fan_min_duty, min(1.0, desired_fan))
            if not self._fan_was_running:
                self._kickstart_until = now + self.kickstart_sec
                self._fan_was_running = True
            if now < self._kickstart_until:
                actual_fan = 1.0
                kickstarting = True
            else:
                actual_fan = desired_fan

        self.pwm.set_duty(self.fan_channel, actual_fan)
        self.pwm.set_duty(self.tec_channel, tec_duty)

        return ActuatorState(
            tec_duty=round(tec_duty, 4),
            fan_duty=round(actual_fan, 4),
            fan_kickstarting=kickstarting,
            fan_cooling_down=cooling_down,
        )

    def emergency_off(self) -> None:
        self._fan_was_running = False
        self._tec_was_running = False
        self._cooldown_until = 0.0
        self.pwm.all_off()
