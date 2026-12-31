"""GFND-1A1A, GFND-1A3A, and GFND-3A3A Digital I/O virtual device models."""

from __future__ import annotations

from dataclasses import dataclass

from .base_device import BaseGFNDDevice
from .gsdml_parser import GSDMLInfo


@dataclass
class LoopbackRule:
    """Optional DO -> DI delayed feedback rule for closed-loop PLC testing."""

    do_ch: int
    di_ch: int
    delay_sec: float = 0.1
    invert: bool = False


class _BaseGFNDDigitalDevice(BaseGFNDDevice):
    """Shared 32-bit DI/DO bitmask handling and FSV support for GFND-Series."""

    DI_COUNT: int = 0
    DO_COUNT: int = 0

    def __init__(
        self,
        gsdml_info: GSDMLInfo,
        station_name: str | None = None,
        serial_number: str = "GFND00000001",
    ) -> None:
        super().__init__(gsdml_info, station_name=station_name, serial_number=serial_number)
        self.di_states: list[bool] = [False] * self.DI_COUNT
        self.do_states: list[bool] = [False] * self.DO_COUNT
        self.fsv_enabled: bool = True
        self.fsv_values: list[bool] = [False] * self.DO_COUNT
        self.loopback_rules: list[LoopbackRule] = []
        self._pending_timers: dict[int, tuple[float, bool]] = {}
        self._pack_di()

    def set_di(self, ch: int, state: bool) -> None:
        """Set a single digital input channel state (0-based)."""
        if not 0 <= ch < self.DI_COUNT:
            raise IndexError(f"DI channel {ch} out of range 0..{self.DI_COUNT - 1}")
        with self._lock:
            self.di_states[ch] = bool(state)
            self._pack_di()

    def set_di_mask(self, mask: int) -> None:
        """Set all DI channels from an integer bitmask."""
        with self._lock:
            for i in range(self.DI_COUNT):
                self.di_states[i] = bool((mask >> i) & 1)
            self._pack_di()

    def get_do_mask(self) -> int:
        """Return current DO states as an integer bitmask."""
        with self._lock:
            mask = 0
            for i, state in enumerate(self.do_states):
                if state:
                    mask |= 1 << i
            return mask

    def add_loopback_rule(self, do_ch: int, di_ch: int, delay_sec: float = 0.1, invert: bool = False) -> None:
        """Configure a simulated physical feedback from DO to DI."""
        if not 0 <= do_ch < self.DO_COUNT:
            raise IndexError(f"DO channel {do_ch} out of range 0..{self.DO_COUNT - 1}")
        if not 0 <= di_ch < self.DI_COUNT:
            raise IndexError(f"DI channel {di_ch} out of range 0..{self.DI_COUNT - 1}")
        self.loopback_rules.append(LoopbackRule(do_ch=do_ch, di_ch=di_ch, delay_sec=delay_sec, invert=invert))

    def clear_loopback_rules(self) -> None:
        """Remove all configured DO -> DI loopback rules."""
        with self._lock:
            self.loopback_rules.clear()
            self._pending_timers.clear()

    def set_fsv(self, enabled: bool, mask: int | None = None) -> None:
        """Configure Fail-Safe Value (FSV) behavior on watchdog timeout."""
        with self._lock:
            self.fsv_enabled = bool(enabled)
            if mask is not None:
                for i in range(self.DO_COUNT):
                    self.fsv_values[i] = bool((mask >> i) & 1)

    def _pack_di(self) -> None:
        if self.DI_COUNT == 0:
            return
        nbytes = (self.DI_COUNT + 7) // 8
        mask = 0
        for i, state in enumerate(self.di_states):
            if state:
                mask |= 1 << i
        # PROFINET GSDML defines CH1-8 as Byte 0, CH9-16 as Byte 1, etc. (little-endian byte order)
        self._input_data[:nbytes] = mask.to_bytes(nbytes, "little")

    def on_output_received(self, data: bytes) -> None:
        if self.DO_COUNT == 0:
            return
        prev_do = list(self.do_states)
        nbytes = (self.DO_COUNT + 7) // 8
        mask = int.from_bytes(data[:nbytes], "little")
        for i in range(self.DO_COUNT):
            self.do_states[i] = bool((mask >> i) & 1)
        # 依序排程各條 Loopback 規則的延遲回授計時器
        for rule in self.loopback_rules:
            target = (not self.do_states[rule.do_ch]) if rule.invert else self.do_states[rule.do_ch]
            if self.do_states[rule.do_ch] != prev_do[rule.do_ch] or rule.di_ch not in self._pending_timers:
                self._pending_timers[rule.di_ch] = (rule.delay_sec, target)

    def tick(self, dt: float) -> None:
        """推進內部模擬時間 dt 秒，並於延遲到期時更新對應 DI 通道。"""
        if not self._pending_timers:
            return
        with self._lock:
            done = []
            for di_ch, (rem, target) in list(self._pending_timers.items()):
                rem -= dt
                if rem <= 0:
                    self.di_states[di_ch] = target
                    done.append(di_ch)
                else:
                    self._pending_timers[di_ch] = (rem, target)
            for ch in done:
                del self._pending_timers[ch]
            if done:
                self._pack_di()

    def on_watchdog_timeout(self) -> None:
        """RT 通訊逾時保護：若啟用 FSV，將所有 DO 輸出切換為安全預設值。"""
        super().on_watchdog_timeout()
        if self.DO_COUNT > 0 and self.fsv_enabled:
            with self._lock:
                nbytes = (self.DO_COUNT + 7) // 8
                fsv_mask = 0
                for i in range(self.DO_COUNT):
                    self.do_states[i] = self.fsv_values[i]
                    if self.fsv_values[i]:
                        fsv_mask |= 1 << i
                self._output_data[:nbytes] = fsv_mask.to_bytes(nbytes, "little")

    def snapshot(self) -> dict:
        data = super().snapshot()
        with self._lock:
            fsv_mask = 0
            for i, v in enumerate(self.fsv_values):
                if v:
                    fsv_mask |= 1 << i
            data["di_count"] = self.DI_COUNT
            data["do_count"] = self.DO_COUNT
            data["di"] = list(self.di_states)
            data["do"] = list(self.do_states)
            data["fsv_enabled"] = self.fsv_enabled
            data["fsv_mask"] = fsv_mask
            data["loopback_rules"] = [
                {
                    "do_ch": r.do_ch,
                    "di_ch": r.di_ch,
                    "delay_sec": r.delay_sec,
                    "invert": r.invert,
                }
                for r in self.loopback_rules
            ]
        return data


class GFND1A1ADevice(_BaseGFNDDigitalDevice):
    """Daudin GFND-1A1A: 32-ch Sink Digital Input."""

    DI_COUNT = 32
    DO_COUNT = 0


class GFND1A3ADevice(_BaseGFNDDigitalDevice):
    """Daudin GFND-1A3A: 16-ch Sink Digital Input + 16-ch Sink Digital Output."""

    DI_COUNT = 16
    DO_COUNT = 16


class GFND3A3ADevice(_BaseGFNDDigitalDevice):
    """Daudin GFND-3A3A: 32-ch Sink Digital Output."""

    DI_COUNT = 0
    DO_COUNT = 32
