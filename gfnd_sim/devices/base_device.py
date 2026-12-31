"""Base device abstraction for Daudin GFND-Series PROFINET IO modules."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from enum import Enum

from .gsdml_parser import GSDMLInfo


class DeviceMode(str, Enum):
    """Operating mode of the simulated GFND module."""

    INIT = "init"
    NORMAL = "normal"
    ERROR = "error"


@dataclass
class LEDState:
    """Front-panel LED indicators per GFND Datasheet."""

    pwr_green: str = "ON"     # ON, OFF
    sys_green: str = "ON"     # ON, FLASH, OFF
    alm_led: str = "OFF"      # OFF, GREEN, RED, RED_FLASH
    com_led: str = "OFF"      # OFF, GREEN, GREEN_FLASH, RED, RED_FLASH
    link1_green: str = "ON"   # ON, OFF
    link2_green: str = "OFF"  # ON, OFF


class BaseGFNDDevice:
    """Base class for simulated Daudin GFND PROFINET IO devices."""

    def __init__(
        self,
        gsdml_info: GSDMLInfo,
        station_name: str | None = None,
        serial_number: str = "GFND00000001",
    ) -> None:
        self.gsdml_info = gsdml_info
        self.station_name = (station_name or gsdml_info.dns_compatible_name).lower()
        self.serial_number = serial_number
        self.mode = DeviceMode.NORMAL
        self.com_active: bool = False
        self.watchdog_tripped: bool = False
        self.signal_blink_until: float = 0.0

        self._lock = threading.RLock()
        self._input_data = bytearray(gsdml_info.io_data.input_bytes)    # Device -> Controller
        self._output_data = bytearray(gsdml_info.io_data.output_bytes)  # Controller -> Device

    @property
    def model(self) -> str:
        return self.gsdml_info.model

    def get_led_state(self, now: float = 0.0) -> LEDState:
        """依運作模式、DCP 閃燈與 Watchdog 狀態計算前板 LED 燈號。"""
        # 優先序：ERROR > DCP Signal 閃燈 > INIT > NORMAL
        blinking = now > 0.0 and now < self.signal_blink_until
        if self.mode == DeviceMode.ERROR:
            return LEDState(
                pwr_green="ON",
                sys_green="OFF",
                alm_led="RED_FLASH",
                com_led="RED",
            )
        if blinking:
            return LEDState(
                pwr_green="ON",
                sys_green="FLASH",
                alm_led="GREEN",
                com_led="GREEN_FLASH",
            )
        if self.mode == DeviceMode.INIT:
            return LEDState(
                pwr_green="ON",
                sys_green="FLASH",
                alm_led="OFF",
                com_led="GREEN" if self.com_active else "OFF",
            )
        return LEDState(
            pwr_green="ON",
            sys_green="ON",
            alm_led="RED_FLASH" if self.watchdog_tripped else "OFF",
            com_led="GREEN" if self.com_active else "RED" if self.watchdog_tripped else "OFF",
        )

    def get_input_data(self) -> bytes:
        """Read cyclic Input bytes (Device -> Controller)."""
        with self._lock:
            return bytes(self._input_data)

    def set_output_data(self, data: bytes) -> None:
        """Write cyclic Output bytes (Controller -> Device)."""
        with self._lock:
            expected = len(self._output_data)
            if expected == 0:
                return
            if len(data) < expected:
                raise ValueError(f"Output expects {expected} bytes, got {len(data)}")
            self._output_data[:] = data[:expected]
            self.watchdog_tripped = False
            self.on_output_received(bytes(self._output_data))

    def on_output_received(self, data: bytes) -> None:
        """Hook called whenever new cyclic Output data arrives from Controller."""

    def on_watchdog_timeout(self) -> None:
        """Hook called when PROFINET RT cyclic watchdog expires."""
        with self._lock:
            self.com_active = False
            self.watchdog_tripped = True

    def tick(self, dt: float) -> None:
        """Advance internal device simulation by dt seconds."""

    def snapshot(self) -> dict:
        """回傳供 Web API 與監控介面使用的 JSON 序列化狀態快照。"""
        led = self.get_led_state()
        return {
            "model": self.model,
            "station_name": self.station_name,
            "vendor_id": f"0x{self.gsdml_info.vendor_id:04X}",
            "device_id": f"0x{self.gsdml_info.device_id:04X}",
            "module_ident": f"0x{self.gsdml_info.module_ident_number:08X}",
            "serial_number": self.serial_number,
            "mode": self.mode.value,
            "com_active": self.com_active,
            "watchdog_tripped": self.watchdog_tripped,
            "input_hex": self.get_input_data().hex(),
            "output_hex": bytes(self._output_data).hex(),
            "leds": {
                "pwr_green": led.pwr_green,
                "sys_green": led.sys_green,
                "alm_led": led.alm_led,
                "com_led": led.com_led,
                "link1_green": led.link1_green,
                "link2_green": led.link2_green,
            },
        }
