"""最高优先级安全保护与自动除霜状态机（任何控制算法均不可绕过）."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional


@dataclass
class SafetyDecision:
    tec_duty: float
    fan_duty: float
    state: str
    active_alarms: List[str] = field(default_factory=list)
    events: List[tuple[str, str, str]] = field(default_factory=list)  # (level, type, msg)
    defrosting: bool = False
    controller_frozen: bool = False  # True 时冻结控制器积分项


class SafetySupervisor:
    """实现开门停 TEC、热端超温降功率/切断、箱内防冻、探头掉线停机与低温自动除霜."""

    def __init__(self, cfg: Dict[str, float]) -> None:
        self.update_config(cfg)
        self._door_was_open = False
        self._door_closed_at = -1e9
        self._door_warned = False
        self._overheat_latched = False
        self._defrosting = False
        self._defrost_started_at = 0.0
        self._cold_below_since: Optional[float] = None
        self._last_alarms: set[str] = set()

    def update_config(self, cfg: Dict[str, float]) -> None:
        self.hot_derate_start_c = float(cfg.get("hot_derate_start_c", 55.0))
        self.hot_cutoff_c = float(cfg.get("hot_cutoff_c", 65.0))
        self.box_freeze_cutoff_c = float(cfg.get("box_freeze_cutoff_c", -2.0))
        self.door_resume_delay_sec = float(cfg.get("door_resume_delay_sec", 3.0))
        self.door_open_warn_sec = float(cfg.get("door_open_warn_sec", 60.0))
        self.defrost_trigger_cold_c = float(cfg.get("defrost_trigger_cold_c", -6.0))
        self.defrost_hold_sec = float(cfg.get("defrost_hold_sec", 600.0))
        self.defrost_exit_cold_c = float(cfg.get("defrost_exit_cold_c", 2.0))

    def trigger_manual_defrost(self, now: float) -> None:
        self._defrosting = True
        self._defrost_started_at = now

    def evaluate(
        self,
        *,
        mode: str,
        raw_tec_duty: float,
        raw_fan_duty: float,
        temps: Dict[str, Optional[float]],
        door_open: bool,
        door_open_sec: float,
        now: float,
    ) -> SafetyDecision:
        events: List[tuple[str, str, str]] = []
        alarms: List[str] = []

        t_box = temps.get("t_box")
        t_cold = temps.get("t_cold")
        t_hot = temps.get("t_hot")

        # 门状态边沿检测
        if door_open and not self._door_was_open:
            events.append(("INFO", "door_open", "检测到箱门打开，已暂停 TEC 制冷"))
            self._door_warned = False
        elif not door_open and self._door_was_open:
            self._door_closed_at = now
            events.append(("INFO", "door_close", "检测到箱门关闭，准备恢复运行"))
        self._door_was_open = door_open

        if door_open and door_open_sec >= self.door_open_warn_sec:
            alarms.append("箱门开启超过 60 秒，请及时关门")
            if not self._door_warned:
                events.append(("WARN", "door_open_long", f"箱门已持续打开 {int(door_open_sec)} 秒"))
                self._door_warned = True

        # 1. 待机模式
        if mode == "off":
            self._defrosting = False
            self._cold_below_since = None
            return self._finalize(
                SafetyDecision(
                    tec_duty=0.0,
                    fan_duty=0.0,
                    state="off",
                    active_alarms=alarms,
                    events=events,
                    controller_frozen=True,
                )
            )

        # 2. 热端超温锁存与恢复（最高硬件安全优先级，即使手动模式也不可绕过）
        if t_hot is not None:
            if t_hot >= self.hot_cutoff_c:
                if not self._overheat_latched:
                    events.append(
                        ("ERROR", "overheat_cutoff", f"热端温度 {t_hot:.1f}℃ 超过 {self.hot_cutoff_c:.1f}℃，紧急切断 TEC！")
                    )
                self._overheat_latched = True
            elif self._overheat_latched and t_hot <= (self.hot_derate_start_c - 2.0):
                self._overheat_latched = False
                events.append(("INFO", "overheat_clear", f"热端温度回落至 {t_hot:.1f}℃，解除过热锁存"))

        if self._overheat_latched:
            alarms.append(f"热端过热保护中 ({t_hot if t_hot is not None else '?'}℃)，请检查水泵与水路循环")
            return self._finalize(
                SafetyDecision(
                    tec_duty=0.0,
                    fan_duty=1.0,  # 风扇满速帮助排热
                    state="fault_overheat",
                    active_alarms=alarms,
                    events=events,
                    controller_frozen=True,
                )
            )

        # 3. 关键温度传感器掉线保护（箱内 T1 与热端 T3 必须在线才允许开 TEC）
        if t_box is None or t_hot is None:
            missing = []
            if t_box is None:
                missing.append("T1箱内")
            if t_hot is None:
                missing.append("T3热端")
            msg = f"关键温度探头离线 ({'、'.join(missing)})，已安全停用 TEC"
            alarms.append(msg)
            return self._finalize(
                SafetyDecision(
                    tec_duty=0.0,
                    fan_duty=0.0,
                    state="fault_sensor",
                    active_alarms=alarms,
                    events=events,
                    controller_frozen=True,
                )
            )

        # 4. 开门及关门后恢复延迟保护
        if door_open:
            return self._finalize(
                SafetyDecision(
                    tec_duty=0.0,
                    fan_duty=0.0,
                    state="door_open",
                    active_alarms=alarms,
                    events=events,
                    controller_frozen=True,
                )
            )

        if (now - self._door_closed_at) < self.door_resume_delay_sec:
            return self._finalize(
                SafetyDecision(
                    tec_duty=0.0,
                    fan_duty=0.45,
                    state="door_resume_wait",
                    active_alarms=alarms,
                    events=events,
                    controller_frozen=True,
                )
            )

        # 5. 箱内防冻硬下限保护 (T1 < -2.0℃)
        if t_box <= self.box_freeze_cutoff_c:
            alarms.append(f"箱内温度 {t_box:.2f}℃ 触及防冻下限 ({self.box_freeze_cutoff_c:.1f}℃)，暂停制冷")
            return self._finalize(
                SafetyDecision(
                    tec_duty=0.0,
                    fan_duty=0.40,
                    state="freeze_guard",
                    active_alarms=alarms,
                    events=events,
                    controller_frozen=True,
                )
            )

        # 6. 冷端结霜监测与自动除霜
        if t_cold is not None:
            if not self._defrosting:
                if t_cold <= self.defrost_trigger_cold_c:
                    if self._cold_below_since is None:
                        self._cold_below_since = now
                    elif (now - self._cold_below_since) >= self.defrost_hold_sec:
                        self._defrosting = True
                        self._defrost_started_at = now
                        events.append(
                            ("INFO", "defrost_start", f"冷端持续低温 ({t_cold:.1f}℃)，启动自动除霜")
                        )
                else:
                    self._cold_below_since = None
            else:
                # 冷端回温至 > 2.0℃ 或除霜满 10 分钟后退出
                if t_cold >= self.defrost_exit_cold_c or (now - self._defrost_started_at) >= 600.0:
                    self._defrosting = False
                    self._cold_below_since = None
                    events.append(("INFO", "defrost_end", f"冷端回升至 {t_cold:.1f}℃，自动除霜完成"))
        elif self._defrosting and (now - self._defrost_started_at) >= 300.0:
            self._defrosting = False

        if self._defrosting:
            return self._finalize(
                SafetyDecision(
                    tec_duty=0.0,
                    fan_duty=0.65,  # 停 TEC，风扇吹风融霜
                    state="defrosting",
                    active_alarms=alarms,
                    events=events,
                    defrosting=True,
                    controller_frozen=True,
                )
            )

        # 7. 热端高温线性降额 (55℃ ~ 65℃)
        tec_duty = max(0.0, min(1.0, float(raw_tec_duty)))
        fan_duty = max(0.0, min(1.0, float(raw_fan_duty)))
        state = "Manual" if mode == "manual" else ("cooling" if tec_duty > 0.05 else "holding")
        state = state.lower()

        if t_hot > self.hot_derate_start_c:
            span = max(1.0, self.hot_cutoff_c - self.hot_derate_start_c)
            derate_cap = max(0.0, min(1.0, (self.hot_cutoff_c - t_hot) / span))
            tec_duty = min(tec_duty, derate_cap)
            fan_duty = 1.0
            state = "hot_derating"
            alarms.append(f"热端温度偏高 ({t_hot:.1f}℃)，已自动限制功率至 {int(derate_cap*100)}%")

        return self._finalize(
            SafetyDecision(
                tec_duty=tec_duty,
                fan_duty=fan_duty,
                state=state,
                active_alarms=alarms,
                events=events,
                controller_frozen=False,
            )
        )

    def _finalize(self, decision: SafetyDecision) -> SafetyDecision:
        cur_set = set(decision.active_alarms)
        for msg in cur_set - self._last_alarms:
            if not any(e[2] == msg for e in decision.events):
                decision.events.append(("WARN", "alarm", msg))
        self._last_alarms = cur_set
        return decision
