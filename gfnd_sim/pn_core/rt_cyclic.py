"""PROFINET RT_CLASS_1 Cyclic I/O engine (EtherType 0x8892)."""

from __future__ import annotations

import asyncio
import logging
import struct
import time

from ..devices.base_device import BaseGFNDDevice
from .rpc_cm import ARSession
from .transport import PROFINET_ETHERTYPE, build_eth_frame

logger = logging.getLogger(__name__)

IOPS_GOOD = 0x80
DATA_STATUS_RUN_VALID = 0x35  # State=Primary(1) | Valid(1) | ProviderState=RUN(1) | StationProblem=1


class RTCyclicEngine:
    """Manages periodic RT_CLASS_1 Input transmission and Output reception + Watchdog."""

    def __init__(self, device: BaseGFNDDevice, mac_bytes: bytes, send_cb) -> None:
        self.device = device
        self.mac_bytes = mac_bytes
        self.send_cb = send_cb
        self._ar: ARSession | None = None
        self._tx_task: asyncio.Task | None = None
        self._cycle_counter: int = 0
        self._last_rx_time: float = 0.0
        self._vlan_tci: int | None = None

    def start_ar(self, ar: ARSession, vlan_tci: int | None = None) -> None:
        self.stop_ar()
        self._ar = ar
        self._vlan_tci = vlan_tci
        self._cycle_counter = 0
        self._last_rx_time = time.monotonic()
        self.device.com_active = True
        self.device.watchdog_tripped = False
        self._tx_task = asyncio.create_task(self._tx_loop(ar))

    def stop_ar(self) -> None:
        if self._tx_task is not None:
            self._tx_task.cancel()
            self._tx_task = None
        self._ar = None
        self.device.com_active = False

    def handle_rt_frame(self, frame_id: int, payload: bytes) -> None:
        """Process an incoming RT_CLASS_1 Output frame from the Controller."""
        ar = self._ar
        if ar is None or not ar.active or ar.output_cr is None:
            return
        if frame_id != ar.output_cr.frame_id:
            return
        # RT frame = C_SDU + 4-byte APDU status (CycleCounter:2, DataStatus:1, TransferStatus:1)
        if len(payload) < 4:
            return
        csdu = payload[:-4]
        _cc, data_status, _ts = struct.unpack("!HBB", payload[-4:])
        if not (data_status & 0x04):  # Valid bit
            return

        self._last_rx_time = time.monotonic()
        out_len = self.device.gsdml_info.io_data.output_bytes
        if out_len > 0:
            off = ar.output_cr.io_offset if ar.output_cr.io_offset is not None else 0
            if off + out_len <= len(csdu):
                self.device.set_output_data(csdu[off : off + out_len])

    async def _tx_loop(self, ar: ARSession) -> None:
        """週期性傳送 Input RT 訊框，並同步監控 Output Watchdog 逾時。"""
        cr = ar.input_cr
        if cr is None:
            return
        # PROFINET 基準時間單位為 31.25 us；為確保 Windows asyncio 計時器穩定，下限鎖定為 2ms
        cycle_sec = max(0.002, (cr.send_clock_factor * cr.reduction_ratio) * 0.00003125)
        wd_sec = max(0.1, cycle_sec * max(3, cr.watchdog_factor))
        in_len = self.device.gsdml_info.io_data.input_bytes
        out_len = self.device.gsdml_info.io_data.output_bytes
        csdu_len = max(40, cr.data_length)

        try:
            while ar.active:
                self.device.tick(cycle_sec)

                # Check Watchdog if Output CR is configured
                if ar.output_cr is not None and (time.monotonic() - self._last_rx_time) > wd_sec:
                    if not self.device.watchdog_tripped:
                        logger.warning("PROFINET RT Watchdog timeout on %s", self.device.station_name)
                        self.device.on_watchdog_timeout()

                csdu = bytearray(csdu_len)
                if in_len > 0:
                    io_off = cr.io_offset if cr.io_offset is not None else 0
                    in_bytes = self.device.get_input_data()
                    csdu[io_off : io_off + in_len] = in_bytes
                    if io_off + in_len < csdu_len:
                        csdu[io_off + in_len] = IOPS_GOOD
                if out_len > 0 and cr.iocs_offset is not None and cr.iocs_offset < csdu_len:
                    csdu[cr.iocs_offset] = IOPS_GOOD

                self._cycle_counter = (self._cycle_counter + cr.send_clock_factor * cr.reduction_ratio) & 0xFFFF
                apdu = struct.pack("!HBB", self._cycle_counter, DATA_STATUS_RUN_VALID, 0x00)
                pn_payload = struct.pack("!H", cr.frame_id) + bytes(csdu) + apdu
                frame = build_eth_frame(
                    ar.controller_mac,
                    self.mac_bytes,
                    pn_payload,
                    PROFINET_ETHERTYPE,
                    vlan_tci=self._vlan_tci,
                )
                self.send_cb(frame)
                await asyncio.sleep(cycle_sec)
        except asyncio.CancelledError:
            pass
