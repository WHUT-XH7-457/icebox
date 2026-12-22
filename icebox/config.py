"""配置加载与线程安全持久化管理."""

from __future__ import annotations

import copy
import os
import threading
from pathlib import Path
from typing import Any, Dict

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config" / "icebox.yaml"


class ConfigManager:
    """管理 icebox.yaml 配置，支持运行时修改设定值、模式与探头映射并原子落盘."""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path or os.environ.get("ICEBOX_CONFIG", DEFAULT_CONFIG_PATH))
        self._lock = threading.RLock()
        self._data: Dict[str, Any] = {}
        self.reload()

    def reload(self) -> Dict[str, Any]:
        with self._lock:
            with self.path.open("r", encoding="utf-8") as f:
                self._data = yaml.safe_load(f) or {}
            return copy.deepcopy(self._data)

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._data)

    def update_control(self, **kwargs: Any) -> Dict[str, Any]:
        with self._lock:
            ctrl = self._data.setdefault("control", {})
            for k, v in kwargs.items():
                ctrl[k] = v
            self._save_locked()
            return copy.deepcopy(ctrl)

    def update_sensor_mapping(self, mapping: Dict[str, str]) -> Dict[str, str]:
        valid_keys = {"t_box", "t_cold", "t_hot", "t_env"}
        with self._lock:
            cur = self._data.setdefault("sensors", {}).setdefault("mapping", {})
            for k, v in mapping.items():
                if k in valid_keys and isinstance(v, str):
                    cur[k] = v.strip()
            self._save_locked()
            return copy.deepcopy(cur)

    def _save_locked(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.path.with_suffix(".yaml.tmp")
        with tmp_path.open("w", encoding="utf-8") as f:
            yaml.safe_dump(
                self._data,
                f,
                allow_unicode=True,
                sort_keys=False,
                default_flow_style=False,
            )
        tmp_path.replace(self.path)
