"""Integrated PROFINET IO Device Adapter tying together Transport, DCP, RPC CM, and RT Cyclic."""

from __future__ import annotations

import logging
import struct

from ..devices.base_device import BaseGFNDDevice
from .dcp import DCPHandler, NetworkConfig
from .rpc_cm import PNIO_RPC_PORT, ARSession, RPCCMServer
from .rt_cyclic import RTCyclicEngine
from .transport import PROFINET_ETHERTYPE, L2Transport, parse_eth_frame

logger = logging.getLogger(__name__)


class ProfinetDeviceAdapter:
    """Runs a single simulated GFND PROFINET IO Device."""

    def __init__(
        self,
        device: BaseGFNDDevice,
        transport: L2Transport,
        ip_address: str = "192.168.3.10",
        netmask: str = "255.255.255.0",
        gateway: str = "192.168.3.1",
        rpc_host: str = "0.0.0.0",
        rpc_port: int = PNIO_RPC_PORT,
    ) -> None:
        self.device = device
        self.transport = transport
        self.net_cfg = NetworkConfig(ip_address=ip_address, netmask=netmask, gateway=gateway)
        self.rpc_host = rpc_host
        self.rpc_port = rpc_port

        self.dcp = DCPHandler(
            device=device,
            net_cfg=self.net_cfg,
            mac_bytes=transport.mac_bytes,
            send_cb=transport.send_frame,
        )
        self.rt = RTCyclicEngine(
            device=device,
            mac_bytes=transport.mac_bytes,
            send_cb=transport.send_frame,
        )
        self.rpc = RPCCMServer(
            device=device,
            mac_bytes=transport.mac_bytes,
            host=rpc_host,
            port=rpc_port,
            on_ar_ready=self._on_ar_ready,
            on_ar_release=self._on_ar_release,
        )

    def _on_ar_ready(self, ar: ARSession) -> None:
        self.rt.start_ar(ar)

    def _on_ar_release(self, _ar: ARSession) -> None:
        self.rt.stop_ar()

    def _on_eth_frame(self, raw: bytes) -> None:
        """過濾 Layer 2 乙太網路訊框，並依 FrameID 分流至 DCP 或 RT_CLASS_1 處理器。"""
        try:
            dst, src, ethertype, payload, vlan_tci = parse_eth_frame(raw)
        except ValueError:
            return
        if ethertype != PROFINET_ETHERTYPE or len(payload) < 2:
            return
        # 僅接收廣播、PROFINET 群播 (01:0e:cf:...) 或目的 MAC 為本機的單播訊框
        is_multicast = dst[0] & 0x01 == 1
        if not is_multicast and dst != self.transport.mac_bytes:
            return

        (frame_id,) = struct.unpack("!H", payload[:2])
        body = payload[2:]

        if frame_id in (0xFEFD, 0xFEFE):
            self.dcp.handle_frame(src, frame_id, body, vlan_tci=vlan_tci)
        elif 0x8000 <= frame_id <= 0xFBFF:
            self.rt.handle_rt_frame(frame_id, body)

    async def start(self) -> None:
        await self.rpc.start()
        self.rpc_port = self.rpc.port
        await self.transport.start(self._on_eth_frame)
        logger.info(
            "Started %s (station=%s, ip=%s, mac=%s, rpc_port=%d)",
            self.device.model,
            self.device.station_name,
            self.net_cfg.ip_address,
            self.transport.mac_address,
            self.rpc_port,
        )

    async def stop(self) -> None:
        self.rt.stop_ar()
        await self.transport.stop()
        await self.rpc.stop()
