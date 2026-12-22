"""P5 & P6 系统辨识（一阶灰箱热网络）与学习型前馈模型训练脚本.

用法:
  1. 基于实测 SQLite 数据辨识并训练:
     python3 ml/identify_and_train.py --db data/icebox.db --out data/feedforward_model.joblib
  2. 在初期实测样本不足时，用物理灰箱先验合成冷启动模型并测算板端推理耗时:
     python3 ml/identify_and_train.py --bootstrap --out data/feedforward_model.joblib
"""

from __future__ import annotations

import argparse
import sqlite3
import time
from pathlib import Path
from typing import Dict, Tuple

import joblib
import numpy as np
from sklearn.ensemble import GradientBoostingRegressor


def load_samples_from_db(db_path: Path) -> np.ndarray:
    if not db_path.exists():
        return np.empty((0, 7))
    with sqlite3.connect(str(db_path)) as conn:
        rows = conn.execute(
            """SELECT ts, t_box, t_cold, t_hot, t_env, tec_duty, setpoint
               FROM samples
               WHERE door_open = 0
                 AND t_box IS NOT NULL
                 AND t_hot IS NOT NULL
                 AND t_env IS NOT NULL
                 AND mode IN ('auto', 'eco')
               ORDER BY ts ASC"""
        ).fetchall()
    if not rows:
        return np.empty((0, 7))
    return np.asarray(rows, dtype=float)


def identify_greybox(arr: np.ndarray) -> Dict[str, float]:
    """最小二乘拟合 dT_box/dt = a*(T_env - T_box) - b*u*(1 - dT_th/58)."""
    default = {"r_box_k_per_w": 1.45, "c_box_j_per_k": 420.0, "tec_qmax_w": 38.0}
    if arr.shape[0] < 120:
        return default

    ts = arr[:, 0]
    t_box = arr[:, 1]
    t_hot = arr[:, 3]
    t_env = arr[:, 4]
    u = arr[:, 5]

    dt = np.diff(ts)
    valid = (dt >= 0.5) & (dt <= 5.0)
    if np.sum(valid) < 80:
        return default

    dt_b = np.diff(t_box)[valid] / dt[valid]
    x_leak = (t_env[:-1][valid] - t_box[:-1][valid])
    cop_term = np.clip(1.0 - np.maximum(0.0, t_hot[:-1][valid] - t_box[:-1][valid]) / 58.0, 0.15, 1.0)
    x_cool = -u[:-1][valid] * cop_term

    A = np.column_stack([x_leak, x_cool])
    theta, *_ = np.linalg.lstsq(A, dt_b, rcond=None)
    a, b = float(theta[0]), float(theta[1])
    if a <= 1e-5 or b <= 1e-5:
        return default

    # a = 1 / (R*C), b = Qmax / C; 固定 Qmax ≈ 38W 反解 C 与 R
    q_max = 38.0
    c_est = float(np.clip(q_max / b, 150.0, 2500.0))
    r_est = float(np.clip(1.0 / (a * c_est), 0.5, 4.0))
    return {"r_box_k_per_w": round(r_est, 3), "c_box_j_per_k": round(c_est, 1), "tec_qmax_w": q_max}


def build_training_set(arr: np.ndarray, greybox: Dict[str, float], bootstrap: bool) -> Tuple[np.ndarray, np.ndarray]:
    X_list, y_list = [], []

    if arr.shape[0] >= 60:
        ts = arr[:, 0]
        t_box = arr[:, 1]
        t_cold = np.where(np.isnan(arr[:, 2]), t_box - 3.0, arr[:, 2])
        t_hot = arr[:, 3]
        t_env = arr[:, 4]
        u = arr[:, 5]
        sp = arr[:, 6]

        for i in range(15, arr.shape[0]):
            dt_win = ts[i] - ts[i - 15]
            if dt_win <= 3.0 or dt_win > 60.0:
                continue
            rate_cpm = (t_box[i] - t_box[i - 15]) / dt_win * 60.0
            # 取准稳态工况样本作为“维持该温度所需前馈占空比”真值
            if abs(rate_cpm) <= 0.18 and abs(t_box[i] - sp[i]) <= 0.6:
                X_list.append([
                    sp[i], t_box[i], t_cold[i], t_hot[i], t_env[i],
                    t_hot[i] - t_box[i], t_env[i] - sp[i], rate_cpm,
                ])
                y_list.append(u[i])

    if bootstrap or len(X_list) < 50:
        rng = np.random.default_rng(42)
        r_box = greybox["r_box_k_per_w"]
        q_max = greybox["tec_qmax_w"]
        for _ in range(800):
            sp = rng.uniform(-1.0, 8.0)
            t_env = rng.uniform(15.0, 34.0)
            t_box = sp + rng.normal(0.0, 0.4)
            t_cold = t_box - rng.uniform(2.0, 7.0)
            q_leak = max(0.0, (t_env - sp) / r_box)
            t_hot = t_env + 2.0 + 0.16 * (q_leak * 2.5) + rng.normal(0.0, 0.8)
            dt_th = max(0.0, t_hot - min(t_box, sp))
            q_avail = max(4.0, q_max * max(0.18, 1.0 - dt_th / 58.0))
            rate_cpm = rng.normal(0.0, 0.25)
            u_target = np.clip(q_leak / q_avail + 0.04 * rate_cpm, 0.0, 0.88)
            X_list.append([
                sp, t_box, t_cold, t_hot, t_env,
                t_hot - t_box, t_env - sp, rate_cpm,
            ])
            y_list.append(float(u_target))

    return np.asarray(X_list, dtype=float), np.asarray(y_list, dtype=float)


def main() -> None:
    parser = argparse.ArgumentParser(description="TEC-11 系统辨识与前馈模型训练")
    parser.add_argument("--db", type=Path, default=Path("data/icebox.db"))
    parser.add_argument("--out", type=Path, default=Path("data/feedforward_model.joblib"))
    parser.add_argument("--bootstrap", action="store_true", help="允许融合灰箱物理先验样本完成冷启动训练")
    args = parser.parse_args()

    arr = load_samples_from_db(args.db)
    print(f"[1/4] 从数据库读取有效运行样本: {arr.shape[0]} 条")

    greybox = identify_greybox(arr)
    print(f"[2/4] 灰箱热参数辨识结果: R_box={greybox['r_box_k_per_w']} K/W, C_box={greybox['c_box_j_per_k']} J/K")

    X, y = build_training_set(arr, greybox, bootstrap=args.bootstrap or arr.shape[0] < 100)
    print(f"[3/4] 训练特征矩阵规模: X={X.shape}, y={y.shape}")

    model = GradientBoostingRegressor(
        n_estimators=60,
        max_depth=3,
        learning_rate=0.08,
        random_state=42,
    )
    model.fit(X, y)
    pred = model.predict(X)
    rmse = float(np.sqrt(np.mean((pred - y) ** 2)))

    # 测试单步推理耗时（用于验证全志 H618 边缘侧时延预算）
    sample_one = X[:1]
    t0 = time.perf_counter()
    for _ in range(200):
        model.predict(sample_one)
    latency_ms = (time.perf_counter() - t0) / 200.0 * 1000.0

    args.out.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump({"model": model, "greybox": greybox, "rmse": rmse, "latency_ms": latency_ms}, args.out)
    print(f"[4/4] 模型已导出至 {args.out} (训练集 RMSE={rmse:.4f}, 单步推理耗时={latency_ms:.3f} ms)")


if __name__ == "__main__":
    main()
