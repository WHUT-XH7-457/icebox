"""P6 学习型温控 vs 固定参数 PI 基线对比评估脚本（输出 Markdown 报告表格）."""

from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path
from typing import Dict, List

import numpy as np


def analyze_controller(rows: List[tuple]) -> Dict[str, float]:
    if not rows:
        return {"count": 0, "rmse_c": float("nan"), "band_95_c": float("nan"), "overshoot_c": float("nan"), "avg_duty_pct": float("nan"), "wh_per_hour": float("nan")}
    arr = np.asarray(rows, dtype=float)
    t_box, sp, duty = arr[:, 1], arr[:, 2], arr[:, 3]
    err = t_box - sp
    steady_mask = np.abs(err) < 1.5
    steady_err = err[steady_mask] if np.any(steady_mask) else err

    rmse = float(np.sqrt(np.mean(steady_err ** 2)))
    band95 = float(np.percentile(np.abs(steady_err), 95))
    # 制冷向超调：箱温跌破设定值的最大幅度
    overshoot = float(max(0.0, -np.min(err)))
    avg_duty = float(np.mean(duty) * 100.0)
    wh_per_h = float(np.mean(duty) * 72.0 + 3.2 + 5.0)
    return {
        "count": len(rows),
        "rmse_c": rmse,
        "band_95_c": band95,
        "overshoot_c": overshoot,
        "avg_duty_pct": avg_duty,
        "wh_per_hour": wh_per_h,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="对比 PI 基线与学习型温控实测指标")
    parser.add_argument("--db", type=Path, default=Path("data/icebox.db"))
    args = parser.parse_args()

    if not args.db.exists():
        print(f"未找到数据库 {args.db}")
        return

    with sqlite3.connect(str(args.db)) as conn:
        rows = conn.execute(
            """SELECT ts, t_box, setpoint, tec_duty, controller
               FROM samples
               WHERE mode = 'auto' AND door_open = 0 AND t_box IS NOT NULL"""
        ).fetchall()

    groups: Dict[str, List[tuple]] = {"pi": [], "learned": []}
    for ts, tb, sp, du, ctrl in rows:
        key = "pi" if ctrl == "pi" else "learned"
        groups[key].append((ts, tb, sp, du))

    print("| 控制策略 | 样本秒数 | 稳态 RMSE (℃) | 95% 波动带 (±℃) | 最大过冷超调 (℃) | 平均占空比 (%) | 等效功耗 (Wh/h) |")
    print("|---|---:|---:|---:|---:|---:|---:|")
    for name, label in [("pi", "固定参数 PI 基线"), ("learned", "学习型前馈控制")]:
        m = analyze_controller(groups[name])
        if m["count"] == 0:
            print(f"| {label} | 0 | — | — | — | — | — |")
        else:
            print(
                f"| {label} | {m['count']} | {m['rmse_c']:.3f} | ±{m['band_95_c']:.2f} | "
                f"{m['overshoot_c']:.2f} | {m['avg_duty_pct']:.1f}% | {m['wh_per_hour']:.1f} |"
            )


if __name__ == "__main__":
    main()
