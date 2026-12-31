"""Layer-2 Ethernet transport abstraction for PROFINET (Npcap/Scapy & VirtualBus)."""

from __future__ import annotations

import asyncio
import logging
import struct
from abc import ABC, abstractmethod
from collections.abc import Callable

logger = logging.getLogger(__name__)

PROFINET_ETHERTYPE = 0x8892
VLAN_ETHERTYPE = 0x8100


def mac_str_to_bytes(mac: str) -> bytes:
    """Convert '00:11:22:33:44:55' or '00-11-22-33-44-55' to 6 bytes."""
    cleaned = mac.replace(":", "").replace("-", "").strip()
    if len(cleaned) != 12:
        raise ValueError(f"Invalid MAC address: {mac}")
    return bytes.fromhex(cleaned)


def mac_bytes_to_str(mac: bytes) -> str:
    """Convert 6 bytes to '00:11:22:33:44:55'."""
    return ":".join(f"{b:02x}" for b in mac[:6])


def parse_eth_frame(raw: bytes) -> tuple[bytes, bytes, int, bytes, int | None]:
    """Parse an Ethernet II frame, stripping 802.1Q VLAN tag if present.

    Returns: (dst_mac, src_mac, ethertype, payload, vlan_tci)
    """
    if len(raw) < 14:
        raise ValueError(f"Ethernet frame too short ({len(raw)} bytes)")
    dst = raw[0:6]
    src = raw[6:12]
    ethertype = struct.unpack("!H", raw[12:14])[0]
    offset = 14
    vlan_tci: int | None = None
    # 若為 802.1Q VLAN 標籤訊框 (0x8100)，剝除 4-byte VLAN Header 後取得內層 EtherType
    if ethertype == VLAN_ETHERTYPE:
        if len(raw) < 18:
            raise ValueError("Truncated 802.1Q VLAN header")
        vlan_tci, ethertype = struct.unpack("!HH", raw[14:18])
        offset = 18
    return dst, src, ethertype, raw[offset:], vlan_tci


def build_eth_frame(
    dst_mac: bytes,
    src_mac: bytes,
    payload: bytes,
    ethertype: int = PROFINET_ETHERTYPE,
    vlan_tci: int | None = None,
) -> bytes:
    """組裝乙太網路 II 訊框（依需求附帶 802.1Q VLAN 標籤，並補齊最小 60 bytes 長度）。"""
    if vlan_tci is not None:
        hdr = dst_mac[:6] + src_mac[:6] + struct.pack("!HHH", VLAN_ETHERTYPE, vlan_tci, ethertype)
    else:
        hdr = dst_mac[:6] + src_mac[:6] + struct.pack("!H", ethertype)
    frame = hdr + payload
    if len(frame) < 60:
        frame = frame + b"\x00" * (60 - len(frame))
    return frame


FrameCallback = Callable[[bytes], None]


class L2Transport(ABC):
    """Abstract Layer-2 Ethernet transport."""

    def __init__(self, mac_address: str) -> None:
        self.mac_address = mac_address.lower()
        self.mac_bytes = mac_str_to_bytes(mac_address)

    @abstractmethod
    async def start(self, on_frame: FrameCallback) -> None:
        """Start receiving Ethernet frames."""

    @abstractmethod
    async def stop(self) -> None:
        """Stop receiving Ethernet frames."""

    @abstractmethod
    def send_frame(self, raw_frame: bytes) -> None:
        """Transmit a raw Ethernet frame."""


class VirtualL2Bus:
    """In-memory Layer-2 switch for pure-Python testing without Npcap/Admin."""

    def __init__(self) -> None:
        self._endpoints: list[VirtualL2Endpoint] = []

    def attach(self, endpoint: VirtualL2Endpoint) -> None:
        if endpoint not in self._endpoints:
            self._endpoints.append(endpoint)

    def detach(self, endpoint: VirtualL2Endpoint) -> None:
        if endpoint in self._endpoints:
            self._endpoints.remove(endpoint)

    def broadcast(self, sender: VirtualL2Endpoint, raw_frame: bytes) -> None:
        for ep in list(self._endpoints):
            if ep is not sender and ep._running:
                ep._deliver(raw_frame)


class VirtualL2Endpoint(L2Transport):
    """Virtual L2 NIC attached to a VirtualL2Bus."""

    def __init__(self, bus: VirtualL2Bus, mac_address: str) -> None:
        super().__init__(mac_address)
        self.bus = bus
        self._on_frame: FrameCallback | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._running = False

    async def start(self, on_frame: FrameCallback) -> None:
        self._on_frame = on_frame
        self._loop = asyncio.get_running_loop()
        self._running = True
        self.bus.attach(self)

    async def stop(self) -> None:
        self._running = False
        self.bus.detach(self)

    def send_frame(self, raw_frame: bytes) -> None:
        if self._running:
            self.bus.broadcast(self, raw_frame)

    def _deliver(self, raw_frame: bytes) -> None:
        if self._on_frame is not None and self._loop is not None:
            self._loop.call_soon_threadsafe(self._on_frame, raw_frame)


class ScapyL2Transport(L2Transport):
    """Real Layer-2 Ethernet transport via Scapy + Npcap (for Mitsubishi RJ71PN92)."""

    def __init__(self, interface: str, mac_address: str | None = None) -> None:
        from scapy.all import get_if_hwaddr  # type: ignore

        resolved_mac = mac_address or get_if_hwaddr(interface)
        super().__init__(resolved_mac)
        self.interface = interface
        self._sniffer = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._on_frame: FrameCallback | None = None

    async def start(self, on_frame: FrameCallback) -> None:
        from scapy.all import AsyncSniffer  # type: ignore

        self._on_frame = on_frame
        self._loop = asyncio.get_running_loop()

        def _handle_pkt(pkt) -> None:
            raw = bytes(pkt)
            # Ignore frames we transmitted ourselves
            if len(raw) >= 12 and raw[6:12] == self.mac_bytes:
                return
            if self._on_frame is not None and self._loop is not None:
                self._loop.call_soon_threadsafe(self._on_frame, raw)

        self._sniffer = AsyncSniffer(
            iface=self.interface,
            filter="ether proto 0x8892 or (vlan and ether proto 0x8892)",
            prn=_handle_pkt,
            store=False,
        )
        self._sniffer.start()
        logger.info("Npcap L2 transport started on '%s' (MAC %s)", self.interface, self.mac_address)

    async def stop(self) -> None:
        if self._sniffer is not None:
            try:
                self._sniffer.stop()
            except Exception:
                pass
            self._sniffer = None

    def send_frame(self, raw_frame: bytes) -> None:
        from scapy.all import sendp  # type: ignore

        sendp(raw_frame, iface=self.interface, verbose=False)
