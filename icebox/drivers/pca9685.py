"""PCA9685 16 路 PWM I2C 驱动（支持 0%~100% 连续占空比、Full-ON/OFF 及 Mock 模式）."""

from __future__ import annotations

import logging
import threading
import time
from typing import Dict

logger = logging.getLogger(__name__)

MODE1 = 0x00
MODE2 = 0x01
LED0_ON_L = 0x06
ALL_LED_ON_L = 0xFA
PRESCALE = 0xFE


class PCA9685Driver:
    """封装 i2c-2 @ 0x40 上的 PCA9685."""

    def __init__(
        self,
        bus_num: int = 2,
        address: int = 0x40,
        freq_hz: float = 500.0,
        mock: bool = False,
    ) -> None:
        self.bus_num = bus_num
        self.address = address
        self.freq_hz = freq_hz
        self.mock = mock
        self._lock = threading.RLock()
        self._bus = None
        self._duties: Dict[int, float] = {}
        self.online = False

        if self.mock:
            self.online = True
            logger.info("PCA9685 running in MOCK mode.")
            return

        self._init_hardware()

    def _init_hardware(self) -> None:
        try:
            from smbus2 import SMBus

            with self._lock:
                self._bus = SMBus(self.bus_num)
                # 先强制全部通道 Full-OFF，确保上电瞬间零输出
                self._bus.write_i2c_block_data(
                    self.address, ALL_LED_ON_L, [0x00, 0x00, 0x00, 0x10]
                )
                # OUTDRV=1 推挽输出
                self._bus.write_byte_data(self.address, MODE2, 0x04)
                self._bus.write_byte_data(self.address, MODE1, 0x20)  # Auto-Increment
                time.sleep(0.005)
                self.set_pwm_freq(self.freq_hz)
                self.all_off()
                self.online = True
                logger.info(
                    "PCA9685 initialized on i2c-%d @ 0x%02x (%.1f Hz)",
                    self.bus_num,
                    self.address,
                    self.freq_hz,
                )
        except Exception as exc:
            self.online = False
            logger.error("PCA9685 init failed: %s", exc)

    def set_pwm_freq(self, freq_hz: float) -> None:
        freq_hz = max(24.0, min(1526.0, float(freq_hz)))
        self.freq_hz = freq_hz
        if self.mock or self._bus is None:
            return
        prescale = int(round(25_000_000.0 / (4096.0 * freq_hz)) - 1)
        prescale = max(3, min(255, prescale))
        with self._lock:
            old_mode = self._bus.read_byte_data(self.address, MODE1)
            sleep_mode = (old_mode & 0x7F) | 0x10
            self._bus.write_byte_data(self.address, MODE1, sleep_mode)
            self._bus.write_byte_data(self.address, PRESCALE, prescale)
            wake_mode = (old_mode & 0xEF) | 0x20
            self._bus.write_byte_data(self.address, MODE1, wake_mode)
            time.sleep(0.005)
            self._bus.write_byte_data(self.address, MODE1, wake_mode | 0x80)

    def _ensure_awake_locked(self) -> None:
        """若 PCA9685 曾复位或处于 SLEEP=1 / AI=0 状态，立即重新唤醒并配置频率."""
        if self.mock or self._bus is None:
            return
        mode1 = self._bus.read_byte_data(self.address, MODE1)
        if (mode1 & 0x30) != 0x20:
            logger.warning(
                "PCA9685 MODE1 was 0x%02x (asleep or AI=0), waking & reconfiguring...",
                mode1,
            )
            self._bus.write_byte_data(self.address, MODE2, 0x04)
            prescale = max(3, min(255, int(round(25_000_000.0 / (4096.0 * self.freq_hz)) - 1)))
            self._bus.write_byte_data(self.address, MODE1, 0x30)  # SLEEP=1, AI=1
            self._bus.write_byte_data(self.address, PRESCALE, prescale)
            self._bus.write_byte_data(self.address, MODE1, 0x20)  # SLEEP=0, AI=1
            time.sleep(0.005)
            self._bus.write_byte_data(self.address, MODE1, 0xA0)  # RESTART=1, AI=1

    def set_duty(self, channel: int, duty: float) -> float:
        """设置单通道占空比 (0.0 ~ 1.0)."""
        if not 0 <= channel <= 15:
            raise ValueError(f"Invalid PCA9685 channel: {channel}")
        duty = max(0.0, min(1.0, float(duty)))
        with self._lock:
            self._duties[channel] = duty
            if self.mock:
                return duty
            if self._bus is None:
                self._init_hardware()
                if self._bus is None:
                    return 0.0
            reg = LED0_ON_L + 4 * channel
            try:
                self._ensure_awake_locked()
                if duty <= 0.0005:
                    # Full OFF: LEDn_OFF_H bit 4 = 1
                    self._bus.write_i2c_block_data(self.address, reg, [0x00, 0x00, 0x00, 0x10])
                elif duty >= 0.9995:
                    # Full ON: LEDn_ON_H bit 4 = 1
                    self._bus.write_i2c_block_data(self.address, reg, [0x00, 0x10, 0x00, 0x00])
                else:
                    off_ticks = max(1, min(4095, int(round(duty * 4096.0))))
                    self._bus.write_i2c_block_data(
                        self.address,
                        reg,
                        [0x00, 0x00, off_ticks & 0xFF, (off_ticks >> 8) & 0x0F],
                    )
                self.online = True
            except Exception as exc:
                self.online = False
                logger.error("PCA9685 write channel %d failed: %s", channel, exc)
        return duty

    def get_duty(self, channel: int) -> float:
        with self._lock:
            return self._duties.get(channel, 0.0)

    def all_off(self) -> None:
        with self._lock:
            for ch in range(16):
                self._duties[ch] = 0.0
            if self.mock or self._bus is None:
                return
            try:
                self._bus.write_i2c_block_data(
                    self.address, ALL_LED_ON_L, [0x00, 0x00, 0x00, 0x10]
                )
            except Exception as exc:
                logger.error("PCA9685 all_off failed: %s", exc)

    def close(self) -> None:
        with self._lock:
            self.all_off()
            if self._bus is not None:
                try:
                    self._bus.close()
                except Exception:
                    pass
                self._bus = None
