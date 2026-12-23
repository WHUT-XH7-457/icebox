"""基于实时热端温度 T3 与三节点稳态热平衡的 T1 理论最低温度及热平衡时间预测模型.

物理模型:
  1. TEC 满载 (12V, u=100%) 经冷端铝散热片 (热阻 R_cold) 对箱内空气 T1 的有效吸热功率:
       Q_c(T3, T1) = alpha * (dT_max - T3 + T1)
     其中 alpha = Q_max / (dT_max + Q_max * R_cold)
  2. 箱体漏热与箱内风扇发热:
       Q_load(T4, T1) = (T4 - T1) / R_box + Q_fan
  3. 令 Q_c(T3, T1_min) == Q_load(T4, T1_min)，解得热平衡理论最低箱温闭式解:
       T1_min = (T4 / R_box + Q_fan + alpha * (T3 - dT_max)) / (alpha + 1 / R_box)
  4. 一阶热容动态方程:
       C_eff * dT1/dt = -G_eff * (T1 - T1_min),  G_eff = alpha + 1 / R_box
     时间常数 tau = C_eff / G_eff，从当前 T1 进入热平衡带 (T1_min + tol_c) 所需时间:
       t_eq = tau * ln((T1 - T1_min) / tol_c)
"""

from __future__ import annotations

import math
from typing import Any, Dict, Optional


def predict_thermal_equilibrium(
    *,
    t_box: Optional[float],
    t_hot: Optional[float],
    t_env: Optional[float],
    r_box_k_per_w: float = 1.45,
    c_eff_j_per_k: float = 1250.0,
    r_cold_k_per_w: float = 0.35,
    fan_heat_w: float = 1.44,
    q_max_w: float = 38.0,
    dt_max_k: float = 58.0,
    eq_tolerance_c: float = 0.5,
) -> Dict[str, Optional[float]]:
    if t_hot is None and t_env is None:
        return {
            "t1_min_c": None,
            "eta_min": None,
            "tau_min": None,
            "settled_95_min": None,
            "net_cooling_w": None,
        }

    # 若环境或热端某一探头暂缺，使用合理物理关联值兜底
    env_c = float(t_env) if t_env is not None else (float(t_hot) - 8.0)
    hot_c = float(t_hot) if t_hot is not None else (env_c + 10.0)

    r_box = max(0.3, float(r_box_k_per_w))
    c_eff = max(200.0, float(c_eff_j_per_k))
    r_cold = max(0.05, float(r_cold_k_per_w))
    q_max = max(5.0, float(q_max_w))
    dt_max = max(20.0, float(dt_max_k))
    q_fan = max(0.0, float(fan_heat_w))
    tol = max(0.1, float(eq_tolerance_c))

    alpha = q_max / (dt_max + q_max * r_cold)
    inv_r_box = 1.0 / r_box
    g_eff = alpha + inv_r_box

    t1_min = (env_c * inv_r_box + q_fan + alpha * (hot_c - dt_max)) / g_eff
    tau_sec = c_eff / g_eff
    tau_min = tau_sec / 60.0
    settled_95_min = 3.0 * tau_min

    eta_min: Optional[float] = None
    net_w: Optional[float] = None
    if t_box is not None:
        box_c = float(t_box)
        q_c_now = alpha * (dt_max - hot_c + box_c)
        q_load_now = (env_c - box_c) * inv_r_box + q_fan
        net_w = round(q_c_now - q_load_now, 2)

        gap = box_c - t1_min
        if gap <= tol:
            eta_min = 0.0
        else:
            eta_min = round(tau_min * math.log(gap / tol), 1)

    return {
        "t1_min_c": round(t1_min, 2),
        "eta_min": eta_min,
        "tau_min": round(tau_min, 1),
        "settled_95_min": round(settled_95_min, 1),
        "net_cooling_w": net_w,
    }


def enrich_history_with_theory(
    points: list[Dict[str, Any]], learned_cfg: Dict[str, Any]
) -> list[Dict[str, Any]]:
    """为历史曲线每个采样点补充基于当时 T3 与 T4 的 T1 理论最低温度及预计平衡时间."""
    r_box = float(learned_cfg.get("r_box_k_per_w", 1.45))
    c_eff = float(learned_cfg.get("c_box_j_per_k", 1250.0))
    r_cold = float(learned_cfg.get("r_cold_k_per_w", 0.35))
    q_fan = float(learned_cfg.get("fan_internal_heat_w", 1.44))
    q_max = float(learned_cfg.get("tec_qmax_w", 38.0))
    dt_max = float(learned_cfg.get("tec_dt_max_k", 58.0))

    for p in points:
        pred = predict_thermal_equilibrium(
            t_box=p.get("t_box"),
            t_hot=p.get("t_hot"),
            t_env=p.get("t_env"),
            r_box_k_per_w=r_box,
            c_eff_j_per_k=c_eff,
            r_cold_k_per_w=r_cold,
            fan_heat_w=q_fan,
            q_max_w=q_max,
            dt_max_k=dt_max,
        )
        p["t1_theory_min"] = pred["t1_min_c"]
        p["eta_min"] = pred["eta_min"]
    return points
