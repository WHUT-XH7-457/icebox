"""MC-38 门磁驱动（基于 libgpiod v2，启用内部上拉 + 软件去抖）."""

from __future__ import annotations

import logging
import time

logger = logging.getLogger(__name__)


class DoorSensor:
    """读取 PC6 (gpiochip1 line 70). 贴合闭合 = 0 (门关)，分开断开 = 1 (门开)."""

    def __init__(
        self,
        chip_path: str = "/dev/gpiochip1",
        line_offset: int = 70,
        closed_level: int = 0,
        debounce_ms: float = 50.0,
        mock: bool = False,
    ) -> None:
        self.chip_path = chip_path
        self.line_offset = int(line_offset)
        self.closed_level = int(closed_level)
        self.debounce_sec = max(0.0, float(debounce_ms) / 1000.0)
        self.mock = mock
        self.online = False

        self._request = None
        self._mock_open = False
        self._stable_open = False
        self._candidate_open = False
        self._candidate_since = time.monotonic()
        self._open_since: float | None = None

        if self.mock:
            self.online = True
            return

        self._init_gpio()

    def _init_gpio(self) -> None:
        try:
            import gpiod
            from gpiod.line import Bias, Direction

            settings = gpiod.LineSettings(
                direction=Direction.INPUT,
                bias=Bias.PULL_UP,
            )
            self._request = gpiod.request_lines(
                self.chip_path,
                consumer="icebox-door",
                config={self.line_offset: settings},
            )
            raw_open = self._read_raw_open()
            self._stable_open = raw_open
            self._candidate_open = raw_open
            if raw_open:
                self._open_since = time.monotonic()
            self.online = True
            logger.info(
                "DoorSensor initialized on %s line %d (initial door_open=%s)",
                self.chip_path,
                self.line_offset,
                raw_open,
            )
        except Exception as exc:
            self.online = False
            logger.error("DoorSensor init failed: %s", exc)

    def _read_raw_open(self) -> bool:
        if self.mock:
            return self._mock_open
        if self._request is None:
            return False
        from gpiod.line import Value

        val = self._request.get_value(self.line_offset)
        level = 1 if val == Value.ACTIVE else 0
        return level != self.closed_level

    def set_mock_open(self, is_open: bool) -> None:
        self._mock_open = bool(is_open)

    def poll(self) -> tuple[bool, float]:
        """更新并返回 (door_open, open_duration_sec)."""
        now = time.monotonic()
        try:
            raw_open = self._read_raw_open()
        except Exception as exc:
            logger.error("DoorSensor read failed: %s", exc)
            raw_open = self._stable_open

        if raw_open != self._candidate_open:
            self._candidate_open = raw_open
            self._candidate_since = now
        elif (now - self._candidate_since) >= self.debounce_sec:
            if self._stable_open != self._candidate_open:
                self._stable_open = self._candidate_open
                self._open_since = now if self._stable_open else None

        if self._stable_open and self._open_since is not None:
            return True, round(now - self._open_since, 1)
        return False, 0.0

    def close(self) -> None:
        if self._request is not None:
            try:
                self._request.release()
            except Exception:
                pass
            self._request = None
