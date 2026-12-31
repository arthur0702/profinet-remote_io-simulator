"""PROFINET DCP (Discovery and Configuration Protocol) responder."""

from __future__ import annotations

import logging
import socket
import struct
import time
from dataclasses import dataclass

from ..devices.base_device import BaseGFNDDevice
from .transport import PROFINET_ETHERTYPE, build_eth_frame

logger = logging.getLogger(__name__)

DCP_MULTICAST_MAC = b"\x01\x0e\xcf\x00\x00\x00"

# Frame IDs
DCP_FRAME_GET_SET = 0xFEFD
DCP_FRAME_IDENT_REQ = 0xFEFE
DCP_FRAME_IDENT_RES = 0xFEFF

# Service IDs & Types
DCP_SVC_GET = 0x03
DCP_SVC_SET = 0x04
DCP_SVC_IDENTIFY = 0x05

DCP_TYPE_REQ = 0x00
DCP_TYPE_RES_OK = 0x01

# Options / Suboptions
OPT_IP = 0x01
SUB_IP_PARAM = 0x02

OPT_DEV = 0x02
SUB_DEV_VENDOR = 0x01
SUB_DEV_NAME = 0x02
SUB_DEV_ID = 0x03
SUB_DEV_ROLE = 0x04
SUB_DEV_OPTIONS = 0x05

OPT_CONTROL = 0x05
SUB_CTRL_SIGNAL = 0x01
SUB_CTRL_RESPONSE = 0x04
SUB_CTRL_RESET_FACTORY = 0x06

OPT_ALL = 0xFF
SUB_ALL = 0xFF


@dataclass
class NetworkConfig:
    ip_address: str = "192.168.3.10"
    netmask: str = "255.255.255.0"
    gateway: str = "192.168.3.1"


def _pack_dcp_block(option: int, suboption: int, data: bytes) -> bytes:
    """Pack a DCP block with 16-bit alignment padding."""
    blk = struct.pack("!BBH", option, suboption, len(data)) + data
    if len(blk) % 2 != 0:
        blk += b"\x00"
    return blk


def _parse_dcp_blocks(payload: bytes) -> list[tuple[int, int, bytes]]:
    blocks: list[tuple[int, int, bytes]] = []
    pos = 0
    while pos + 4 <= len(payload):
        opt, sub, length = struct.unpack("!BBH", payload[pos : pos + 4])
        pos += 4
        if pos + length > len(payload):
            break
        data = payload[pos : pos + length]
        pos += length
        if length % 2 != 0:
            pos += 1
        blocks.append((opt, sub, data))
    return blocks


class DCPHandler:
    """Handles PROFINET DCP Identify, Get, and Set frames."""

    def __init__(
        self,
        device: BaseGFNDDevice,
        net_cfg: NetworkConfig,
        mac_bytes: bytes,
        send_cb,
    ) -> None:
        self.device = device
        self.net_cfg = net_cfg
        self.mac_bytes = mac_bytes
        self.send_cb = send_cb

    def handle_frame(
        self,
        src_mac: bytes,
        frame_id: int,
        payload: bytes,
        vlan_tci: int | None = None,
    ) -> None:
        """解析並分派 PROFINET DCP 請求（Identify / Set / Get）。"""
        if len(payload) < 10:
            return
        # DCP 標頭固定 10 bytes：ServiceID(1), ServiceType(1), XID(4), ResponseDelay(2), DCPDataLength(2)
        svc_id, svc_type, xid, _resp_delay, dcp_len = struct.unpack("!BBIHH", payload[:10])
        if svc_type != DCP_TYPE_REQ:
            return
        block_bytes = payload[10 : 10 + dcp_len]
        blocks = _parse_dcp_blocks(block_bytes)

        if frame_id == DCP_FRAME_IDENT_REQ and svc_id == DCP_SVC_IDENTIFY:
            self._handle_identify(src_mac, xid, blocks, vlan_tci)
        elif frame_id == DCP_FRAME_GET_SET and svc_id == DCP_SVC_SET:
            self._handle_set(src_mac, xid, blocks, vlan_tci)
        elif frame_id == DCP_FRAME_GET_SET and svc_id == DCP_SVC_GET:
            self._handle_get(src_mac, xid, blocks, vlan_tci)

    def _matches_identify(self, blocks: list[tuple[int, int, bytes]]) -> bool:
        if not blocks:
            return True
        for opt, sub, data in blocks:
            if opt == OPT_ALL and sub == SUB_ALL:
                return True
            if opt == OPT_DEV and sub == SUB_DEV_NAME:
                req_name = data.decode("ascii", errors="ignore").rstrip("\x00").lower()
                if req_name == self.device.station_name:
                    return True
            if opt == OPT_DEV and sub == SUB_DEV_ID and len(data) >= 4:
                vid, did = struct.unpack("!HH", data[:4])
                if vid == self.device.gsdml_info.vendor_id and did == self.device.gsdml_info.device_id:
                    return True
            if opt == OPT_DEV and sub == SUB_DEV_VENDOR:
                req_v = data.decode("ascii", errors="ignore").rstrip("\x00")
                if req_v.lower() in self.device.gsdml_info.vendor_name.lower():
                    return True
        return False

    def _handle_identify(
        self,
        src_mac: bytes,
        xid: int,
        blocks: list[tuple[int, int, bytes]],
        vlan_tci: int | None,
    ) -> None:
        if not self._matches_identify(blocks):
            return

        ip_bytes = socket.inet_aton(self.net_cfg.ip_address)
        mask_bytes = socket.inet_aton(self.net_cfg.netmask)
        gw_bytes = socket.inet_aton(self.net_cfg.gateway)

        res_blocks = bytearray()
        # Supported options
        opts = bytes([OPT_IP, SUB_IP_PARAM, OPT_DEV, SUB_DEV_VENDOR, OPT_DEV, SUB_DEV_NAME, OPT_DEV, SUB_DEV_ID, OPT_DEV, SUB_DEV_ROLE, OPT_CONTROL, SUB_CTRL_SIGNAL])
        res_blocks += _pack_dcp_block(OPT_DEV, SUB_DEV_OPTIONS, struct.pack("!H", 0) + opts)
        # Vendor Value
        vendor_b = self.device.gsdml_info.vendor_name.encode("ascii", errors="replace")
        res_blocks += _pack_dcp_block(OPT_DEV, SUB_DEV_VENDOR, struct.pack("!H", 0) + vendor_b)
        # NameOfStation
        name_b = self.device.station_name.encode("ascii", errors="replace")
        res_blocks += _pack_dcp_block(OPT_DEV, SUB_DEV_NAME, struct.pack("!H", 0) + name_b)
        # DeviceID
        res_blocks += _pack_dcp_block(
            OPT_DEV,
            SUB_DEV_ID,
            struct.pack("!HHH", 0, self.device.gsdml_info.vendor_id, self.device.gsdml_info.device_id),
        )
        # DeviceRole (IO-Device = 0x01)
        res_blocks += _pack_dcp_block(OPT_DEV, SUB_DEV_ROLE, struct.pack("!HBB", 0, 0x01, 0x00))
        # IP Parameter (BlockInfo = 0x0001 -> IP set)
        res_blocks += _pack_dcp_block(OPT_IP, SUB_IP_PARAM, struct.pack("!H", 0x0001) + ip_bytes + mask_bytes + gw_bytes)

        dcp_hdr = struct.pack("!BBIHH", DCP_SVC_IDENTIFY, DCP_TYPE_RES_OK, xid, 0, len(res_blocks))
        pn_payload = struct.pack("!H", DCP_FRAME_IDENT_RES) + dcp_hdr + bytes(res_blocks)
        frame = build_eth_frame(src_mac, self.mac_bytes, pn_payload, PROFINET_ETHERTYPE, vlan_tci=vlan_tci)
        self.send_cb(frame)

    def _handle_set(
        self,
        src_mac: bytes,
        xid: int,
        blocks: list[tuple[int, int, bytes]],
        vlan_tci: int | None,
    ) -> None:
        res_blocks = bytearray()
        for opt, sub, data in blocks:
            err = 0x00
            if opt == OPT_IP and sub == SUB_IP_PARAM and len(data) >= 14:
                # 2-byte BlockQualifier + 4 IP + 4 Mask + 4 GW
                self.net_cfg.ip_address = socket.inet_ntoa(data[2:6])
                self.net_cfg.netmask = socket.inet_ntoa(data[6:10])
                self.net_cfg.gateway = socket.inet_ntoa(data[10:14])
                logger.info("DCP Set IP -> %s/%s gw %s", self.net_cfg.ip_address, self.net_cfg.netmask, self.net_cfg.gateway)
            elif opt == OPT_DEV and sub == SUB_DEV_NAME and len(data) >= 2:
                new_name = data[2:].decode("ascii", errors="ignore").rstrip("\x00").lower()
                if new_name:
                    self.device.station_name = new_name
                    logger.info("DCP Set NameOfStation -> %s", self.device.station_name)
            elif opt == OPT_CONTROL and sub == SUB_CTRL_SIGNAL:
                self.device.signal_blink_until = time.monotonic() + 3.0
                logger.info("DCP Signal (Flash LED) triggered for %s", self.device.station_name)
            elif opt == OPT_CONTROL and sub in (0x02, SUB_CTRL_RESET_FACTORY):
                self.device.station_name = self.device.gsdml_info.dns_compatible_name.lower()
                logger.info("DCP ResetToFactory for %s", self.device.model)
            else:
                err = 0x01  # Option not supported
            res_blocks += _pack_dcp_block(OPT_CONTROL, SUB_CTRL_RESPONSE, struct.pack("!BBB", opt, sub, err))

        dcp_hdr = struct.pack("!BBIHH", DCP_SVC_SET, DCP_TYPE_RES_OK, xid, 0, len(res_blocks))
        pn_payload = struct.pack("!H", DCP_FRAME_GET_SET) + dcp_hdr + bytes(res_blocks)
        frame = build_eth_frame(src_mac, self.mac_bytes, pn_payload, PROFINET_ETHERTYPE, vlan_tci=vlan_tci)
        self.send_cb(frame)

    def _handle_get(
        self,
        src_mac: bytes,
        xid: int,
        blocks: list[tuple[int, int, bytes]],
        vlan_tci: int | None,
    ) -> None:
        res_blocks = bytearray()
        for opt, sub, _data in blocks:
            if opt == OPT_IP and sub == SUB_IP_PARAM:
                ip_b = socket.inet_aton(self.net_cfg.ip_address)
                m_b = socket.inet_aton(self.net_cfg.netmask)
                g_b = socket.inet_aton(self.net_cfg.gateway)
                res_blocks += _pack_dcp_block(OPT_IP, SUB_IP_PARAM, struct.pack("!H", 0x0001) + ip_b + m_b + g_b)
            elif opt == OPT_DEV and sub == SUB_DEV_NAME:
                res_blocks += _pack_dcp_block(OPT_DEV, SUB_DEV_NAME, struct.pack("!H", 0) + self.device.station_name.encode("ascii"))
            elif opt == OPT_DEV and sub == SUB_DEV_ID:
                res_blocks += _pack_dcp_block(
                    OPT_DEV,
                    SUB_DEV_ID,
                    struct.pack("!HHH", 0, self.device.gsdml_info.vendor_id, self.device.gsdml_info.device_id),
                )
        dcp_hdr = struct.pack("!BBIHH", DCP_SVC_GET, DCP_TYPE_RES_OK, xid, 0, len(res_blocks))
        pn_payload = struct.pack("!H", DCP_FRAME_GET_SET) + dcp_hdr + bytes(res_blocks)
        frame = build_eth_frame(src_mac, self.mac_bytes, pn_payload, PROFINET_ETHERTYPE, vlan_tci=vlan_tci)
        self.send_cb(frame)
