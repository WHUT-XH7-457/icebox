"""DS18B20 4 路 1-Wire 异步测温驱动（过滤 85℃ 上电默认值、-127℃ 断线值与超界跳变）."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Optional

logger = logging.getLogger(__name__)


@dataclass
class SensorReading:
    sensor_id: str
    temp_c: float
    updated_at: float


class DS18B20Manager:
    """独立后台线程轮询 /sys/bus/w1/devices/28-*/temperature，不阻塞 1Hz 控制循环."""

    def __init__(
        self,
        base_dir: str = "/sys/bus/w1/devices",
        poll_interval_sec: float = 1.0,
        stale_timeout_sec: float = 8.0,
        mock: bool = False,
    ) -> None:
        self.base_dir = Path(base_dir)
        self.poll_interval_sec = max(0.5, float(poll_interval_sec))
        self.stale_timeout_sec = max(2.0, float(stale_timeout_sec))
        self.mock = mock

        self._lock = threading.RLock()
        self._readings: Dict[str, SensorReading] = {}
        self._ema: Dict[str, float] = {}
        self._stop_evt = threading.Event()
        self._thread: Optional[threading.Thread] = None

        if self.mock:
            now = time.monotonic()
            for idx, sid in enumerate(
                ["28-0301a279cea9", "28-3c01d607125f", "28-3c01d60714e9", "28-3c01d6072f40"]
            ):
                self._readings[sid] = SensorReading(sid, 22.0 + idx * 0.3, now)

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_evt.clear()
        self._thread = threading.Thread(
            target=self._poll_loop, name="ds18b20-poller", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_evt.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)

    def set_mock_temps(self, temps: Dict[str, float]) -> None:
        now = time.monotonic()
        with self._lock:
            for sid, val in temps.items():
                self._readings[sid] = SensorReading(sid, float(val), now)

    def _poll_loop(self) -> None:
        while not self._stop_evt.is_set():
            t0 = time.monotonic()
            if not self.mock:
                self._scan_once()
            elapsed = time.monotonic() - t0
            wait_sec = max(0.1, self.poll_interval_sec - elapsed)
            self._stop_evt.wait(wait_sec)

    def _scan_once(self) -> None:
        if not self.base_dir.exists():
            return
        for dev_dir in sorted(self.base_dir.glob("28-*")):
            sid = dev_dir.name
            val = self._read_single(dev_dir)
            if val is None:
                continue
            now = time.monotonic()
            with self._lock:
                # 轻量一阶指数滤波抑制 0.0625℃ 量化毛刺
                prev = self._ema.get(sid)
                smoothed = val if prev is None else (0.65 * val + 0.35 * prev)
                self._ema[sid] = smoothed
                self._readings[sid] = SensorReading(sid, round(smoothed, 3), now)

    @staticmethod
    def _read_single(dev_dir: Path) -> Optional[float]:
        temp_file = dev_dir / "temperature"
        try:
            if temp_file.exists():
                raw_txt = temp_file.read_text(encoding="utf-8").strip()
                if not raw_txt:
                    return None
                c = int(raw_txt) / 1000.0
            else:
                slave_file = dev_dir / "w1_slave"
                if not slave_file.exists():
                    return None
                lines = slave_file.read_text(encoding="utf-8").splitlines()
                if len(lines) < 2 or not lines[0].strip().endswith("YES"):
                    return None
                pos = lines[1].find("t=")
                if pos < 0:
                    return None
                c = int(lines[1][pos + 2 :]) / 1000.0
        except (OSError, ValueError):
            return None

        # 过滤 DS18B20 经典无效读数：85.0℃（上电复位未转换完）、-127℃（断线）及物理超界值
        if abs(c - 85.0) < 0.01 or c <= -55.0 or c >= 110.0:
            return None
        return c

    def get_mapped(self, mapping: Dict[str, str]) -> Dict[str, Optional[float]]:
        """按 {t_box, t_cold, t_hot, t_env} 返回有效温度，超时离线返回 None."""
        now = time.monotonic()
        result: Dict[str, Optional[float]] = {
            "t_box": None,
            "t_cold": None,
            "t_hot": None,
            "t_env": None,
        }
        with self._lock:
            for role in result:
                sid = mapping.get(role, "")
                rec = self._readings.get(sid)
                if rec is not None and (now - rec.updated_at) <= self.stale_timeout_sec:
                    result[role] = rec.temp_c
        return result

    def get_all_discovered(self) -> Dict[str, Dict[str, float | bool]]:
        """返回所有发现过的探头 ID、温度与在线状态（供手机 PWA 界面做探头位置标定）."""
        now = time.monotonic()
        out: Dict[str, Dict[str, float | bool]] = {}
        with self._lock:
            for sid, rec in sorted(self._readings.items()):
                age = now - rec.updated_at
                out[sid] = {
                    "temp_c": rec.temp_c,
                    "age_sec": round(age, 1),
                    "online": age <= self.stale_timeout_sec,
                }
        return out
