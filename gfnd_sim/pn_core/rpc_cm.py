"""PROFINET IO Context Manager (DCE/RPC over UDP port 34964)."""

from __future__ import annotations

import asyncio
import logging
import struct
import uuid
from dataclasses import dataclass, field

from ..devices.base_device import BaseGFNDDevice

logger = logging.getLogger(__name__)

PNIO_RPC_PORT = 34964

# DCE/RPC Packet Types
RPC_PTYPE_REQUEST = 0x00
RPC_PTYPE_RESPONSE = 0x02

# PNIO Device Interface UUID: DEA00001-6C97-11D1-8271-00A02442DF7D
PNIO_DEVICE_IF_UUID = uuid.UUID("dea00001-6c97-11d1-8271-00a02442df7d").bytes_le
PNIO_CONTROLLER_IF_UUID = uuid.UUID("dea00002-6c97-11d1-8271-00a02442df7d").bytes_le

# PNIO RPC Opnums
OP_CONNECT = 0
OP_RELEASE = 1
OP_READ = 2
OP_WRITE = 3
OP_CONTROL = 4

# PNIO Block Types
BLK_AR_REQ = 0x0101
BLK_IOCR_REQ = 0x0102
BLK_ALARM_CR_REQ = 0x0103
BLK_EXPECTED_SUBMODULE_REQ = 0x0104
BLK_PRM_END_REQ = 0x0110
BLK_APP_READY_REQ = 0x0112
BLK_RELEASE_REQ = 0x0114

BLK_AR_RES = 0x8101
BLK_IOCR_RES = 0x8102
BLK_ALARM_CR_RES = 0x8103
BLK_PRM_END_RES = 0x8110
BLK_APP_READY_RES = 0x8112
BLK_RELEASE_RES = 0x8114

BLK_IOD_WRITE_REQ = 0x0008
BLK_IOD_READ_REQ = 0x0009
BLK_IOD_WRITE_RES = 0x8008
BLK_IOD_READ_RES = 0x8009


@dataclass
class IOCRConfig:
    """Negotiated PROFINET IO Cyclic Relationship parameters."""

    iocr_type: int          # 1 = Input (Dev->Ctrl), 2 = Output (Ctrl->Dev)
    iocr_ref: int
    frame_id: int
    send_clock_factor: int = 32
    reduction_ratio: int = 32
    watchdog_factor: int = 3
    data_length: int = 40
    io_offset: int | None = None
    iops_offset: int | None = None
    iocs_offset: int | None = None


@dataclass
class ARSession:
    """Active Application Relationship (AR) between Controller (e.g. RJ71PN92) and GFND."""

    ar_uuid: bytes
    session_key: int
    controller_ip: str
    controller_mac: bytes
    controller_obj_uuid: bytes
    controller_udp_port: int
    controller_station_name: str
    input_cr: IOCRConfig | None = None
    output_cr: IOCRConfig | None = None
    active: bool = False
    _extra: dict = field(default_factory=dict)


def _pack_block(block_type: int, body: bytes, ver_hi: int = 1, ver_lo: int = 0) -> bytes:
    """Pack a PROFINET IO BlockHeader (Type + Length + VerHi + VerLo) + Body."""
    return struct.pack("!HHBB", block_type, len(body) + 2, ver_hi, ver_lo) + body


def _parse_blocks(data: bytes) -> list[tuple[int, int, int, bytes]]:
    """Parse sequential PROFINET IO blocks into (block_type, ver_hi, ver_lo, body)."""
    blocks: list[tuple[int, int, int, bytes]] = []
    pos = 0
    while pos + 6 <= len(data):
        btype, blen, vhi, vlo = struct.unpack("!HHBB", data[pos : pos + 6])
        body_len = blen - 2
        pos += 6
        if body_len < 0 or pos + body_len > len(data):
            break
        blocks.append((btype, vhi, vlo, data[pos : pos + body_len]))
        pos += body_len
    return blocks


class RPCCMServer(asyncio.DatagramProtocol):
    """DCE/RPC Context Manager UDP server for PROFINET IO."""

    def __init__(
        self,
        device: BaseGFNDDevice,
        mac_bytes: bytes,
        host: str = "0.0.0.0",
        port: int = PNIO_RPC_PORT,
        on_ar_ready=None,
        on_ar_release=None,
    ) -> None:
        self.device = device
        self.mac_bytes = mac_bytes
        self.host = host
        self.port = port
        self.on_ar_ready = on_ar_ready
        self.on_ar_release = on_ar_release
        self.transport: asyncio.DatagramTransport | None = None
        self.active_ar: ARSession | None = None
        self._next_frame_id = 0x8001

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        self.transport, _ = await loop.create_datagram_endpoint(
            lambda: self,
            local_addr=(self.host, self.port),
        )
        sockname = self.transport.get_extra_info("sockname")
        if sockname:
            self.port = sockname[1]
        logger.info("PROFINET RPC CM listening on %s:%d", self.host, self.port)

    async def stop(self) -> None:
        if self.transport is not None:
            self.transport.close()
            self.transport = None

    def _alloc_frame_id(self, requested: int) -> int:
        if 0x8000 <= requested <= 0xFBFF:
            return requested
        fid = self._next_frame_id
        self._next_frame_id = 0x8001 if self._next_frame_id >= 0xBFFE else self._next_frame_id + 1
        return fid

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if len(data) < 80 or self.transport is None:
            return
        ver, ptype, flags1, flags2 = data[0:4]
        if ver != 4 or ptype != RPC_PTYPE_REQUEST:
            return
        drep = data[4:7]
        le = bool(drep[0] & 0x10)
        endian = "<" if le else ">"

        obj_uuid = data[8:24]
        if_uuid = data[24:40]
        act_uuid = data[40:56]
        server_boot, if_ver, seqnum, opnum, ihint, ahint, frag_len, fragnum, auth_proto, serial_lo = struct.unpack(
            f"{endian}IIIHHHHHBB", data[56:80]
        )
        stub = data[80 : 80 + frag_len]
        if len(stub) < 20:
            return

        # NDR array header: ArgsMaximum(4), ArgsLength(4), MaxCount(4), Offset(4), ActualCount(4)
        _args_max, args_len, _max_cnt, _offset, actual_cnt = struct.unpack(f"{endian}IIIII", stub[:20])
        pnio_payload = stub[20 : 20 + actual_cnt]

        resp_pnio = self._dispatch_op(opnum, pnio_payload, addr)
        if resp_pnio is None:
            return

        # Build DCE/RPC Response stub: PNIOStatus(4) + ArgsLength(4) + MaxCount(4) + Offset(4) + ActualCount(4) + payload
        resp_stub = struct.pack(
            f"{endian}IIIII",
            0,  # PNIOStatus OK
            len(resp_pnio),
            len(resp_pnio),
            0,
            len(resp_pnio),
        ) + resp_pnio

        resp_hdr = bytearray(80)
        resp_hdr[0:4] = bytes([4, RPC_PTYPE_RESPONSE, 0x20, 0x00])
        resp_hdr[4:7] = drep
        resp_hdr[8:24] = obj_uuid
        resp_hdr[24:40] = if_uuid
        resp_hdr[40:56] = act_uuid
        struct.pack_into(
            f"{endian}IIIHHHHHBB",
            resp_hdr,
            56,
            server_boot or 1,
            if_ver,
            seqnum,
            opnum,
            ihint,
            ahint,
            len(resp_stub),
            0,
            auth_proto,
            serial_lo,
        )
        self.transport.sendto(bytes(resp_hdr) + resp_stub, addr)

    def _dispatch_op(self, opnum: int, payload: bytes, addr: tuple[str, int]) -> bytes | None:
        if opnum == OP_CONNECT:
            return self._handle_connect(payload, addr)
        if opnum == OP_RELEASE:
            return self._handle_release(payload)
        if opnum == OP_READ:
            return self._handle_read(payload)
        if opnum == OP_WRITE:
            return self._handle_write(payload)
        if opnum == OP_CONTROL:
            return self._handle_control(payload)
        logger.warning("Unsupported PNIO RPC opnum=%d", opnum)
        return None

    def _handle_connect(self, payload: bytes, addr: tuple[str, int]) -> bytes:
        blocks = _parse_blocks(payload)
        ar_session: ARSession | None = None
        resp_blocks = bytearray()

        for btype, _vhi, _vlo, body in blocks:
            if btype == BLK_AR_REQ and len(body) >= 54:
                ar_type, ar_uuid, session_key = struct.unpack("!H16sH", body[0:20])
                ctrl_mac = body[20:26]
                ctrl_obj_uuid = body[26:42]
                _ar_props, _timeout_factor, ctrl_udp_port, name_len = struct.unpack("!IHHI", body[42:54]) if len(body) >= 54 else (0, 0, 34964, 0)
                # Note: ARProperties(4) + TimeoutFactor(2) + InitiatorUDPRTPort(2) + StationNameLength(2) = 10 bytes (offset 42..52)
                _ar_props, _timeout_factor, ctrl_udp_port, name_len = struct.unpack("!IHHH", body[42:52])
                ctrl_name = body[52 : 52 + name_len].decode("ascii", errors="ignore")
                ar_session = ARSession(
                    ar_uuid=ar_uuid,
                    session_key=session_key,
                    controller_ip=addr[0],
                    controller_mac=ctrl_mac,
                    controller_obj_uuid=ctrl_obj_uuid,
                    controller_udp_port=ctrl_udp_port or PNIO_RPC_PORT,
                    controller_station_name=ctrl_name,
                )
                ar_res_body = struct.pack("!H16sH6sH", ar_type, ar_uuid, session_key, self.mac_bytes, PNIO_RPC_PORT)
                resp_blocks += _pack_block(BLK_AR_RES, ar_res_body)

            elif btype == BLK_IOCR_REQ and len(body) >= 36 and ar_session is not None:
                iocr_type, iocr_ref, _lt, _iocr_props, data_len, frame_id, send_clk, red_ratio, _phase, _seq, _wd_hold, wd_factor = struct.unpack(
                    "!HHHHHHIHHHHH", body[0:26]
                )
                # Extract first IODataObject / IOCS offset for Slot 0, Subslot 0x0001
                io_offset, iops_offset, iocs_offset = self._parse_iocr_offsets(body)
                assigned_fid = self._alloc_frame_id(frame_id)
                cr = IOCRConfig(
                    iocr_type=iocr_type,
                    iocr_ref=iocr_ref,
                    frame_id=assigned_fid,
                    send_clock_factor=send_clk or 32,
                    reduction_ratio=red_ratio or 32,
                    watchdog_factor=wd_factor or 3,
                    data_length=max(40, data_len),
                    io_offset=io_offset,
                    iops_offset=iops_offset,
                    iocs_offset=iocs_offset,
                )
                if iocr_type == 1:
                    ar_session.input_cr = cr
                elif iocr_type == 2:
                    ar_session.output_cr = cr
                iocr_res_body = struct.pack("!HHH", iocr_type, iocr_ref, assigned_fid)
                resp_blocks += _pack_block(BLK_IOCR_RES, iocr_res_body)

            elif btype == BLK_ALARM_CR_REQ and len(body) >= 6:
                alarm_type, _lt, _props, _rta_timeout, _rta_retries, local_alarm_ref = struct.unpack("!HHHHHH", body[:12]) if len(body) >= 12 else (1, 0, 0, 100, 3, 1)
                alarm_res_body = struct.pack("!HHH", alarm_type, local_alarm_ref, 200)
                resp_blocks += _pack_block(BLK_ALARM_CR_RES, alarm_res_body)

        if ar_session is not None:
            self.active_ar = ar_session
            logger.info(
                "PNIO Connect from %s (%s): InputFID=0x%04X OutputFID=0x%04X",
                ar_session.controller_ip,
                ar_session.controller_station_name,
                ar_session.input_cr.frame_id if ar_session.input_cr else 0,
                ar_session.output_cr.frame_id if ar_session.output_cr else 0,
            )
        return bytes(resp_blocks)

    @staticmethod
    def _parse_iocr_offsets(body: bytes) -> tuple[int | None, int | None, int | None]:
        """Parse NumberOfAPIs -> IODataObjects & IOCS offsets for subslot 0x0001."""
        io_off: int | None = None
        iops_off: int | None = None
        iocs_off: int | None = None
        if len(body) < 38:
            return None, None, None
        # Fixed header of IOCRBlockReq is 36 bytes before NumberOfAPIs (2 bytes)
        # Layout: Type(2), Ref(2), LT(2), Props(4), DataLen(2), FrameID(2), SendClk(2), RedRatio(2), Phase(2), Seq(2), WatchdogHold(2), WatchdogFactor(2), DataHoldFactor(2), TagHeader(2), MulticastMAC(6) = 36 bytes
        pos = 36
        if pos + 2 > len(body):
            return None, None, None
        (num_apis,) = struct.unpack("!H", body[pos : pos + 2])
        pos += 2
        for _ in range(num_apis):
            if pos + 6 > len(body):
                break
            _api, num_io_objs = struct.unpack("!IH", body[pos : pos + 6])
            pos += 6
            for _ in range(num_io_objs):
                if pos + 6 > len(body):
                    break
                _slot, subslot, frame_off = struct.unpack("!HHH", body[pos : pos + 6])
                pos += 6
                if subslot == 0x0001 and io_off is None:
                    io_off = frame_off
            if pos + 2 > len(body):
                break
            (num_iocs,) = struct.unpack("!H", body[pos : pos + 2])
            pos += 2
            for _ in range(num_iocs):
                if pos + 6 > len(body):
                    break
                _slot, subslot, frame_off = struct.unpack("!HHH", body[pos : pos + 6])
                pos += 6
                if subslot == 0x0001 and iocs_off is None:
                    iocs_off = frame_off
        if io_off is not None:
            # IOPS immediately follows the IO data bytes for subslot 0x0001
            iops_off = None  # Computed dynamically from device input/output length
        return io_off, iops_off, iocs_off

    def _handle_read(self, payload: bytes) -> bytes:
        blocks = _parse_blocks(payload)
        resp = bytearray()
        for btype, _vhi, _vlo, body in blocks:
            if btype == BLK_IOD_READ_REQ and len(body) >= 34:
                seq_num, ar_uuid, api, slot, subslot, _pad, index, rec_len = struct.unpack("!H16sIHHHHI", body[:34])
                rec_data = self._read_record(slot, subslot, index)
                res_hdr = struct.pack(
                    "!H16sIHHHHI24s",
                    seq_num,
                    ar_uuid,
                    api,
                    slot,
                    subslot,
                    0,
                    index,
                    len(rec_data),
                    b"\x00" * 24,
                )
                resp += _pack_block(BLK_IOD_READ_RES, res_hdr) + rec_data
        return bytes(resp)

    def _read_record(self, _slot: int, _subslot: int, index: int) -> bytes:
        if index == 0xAFF0:  # I&M0
            order_id = self.device.model.ljust(20, " ").encode("ascii")[:20]
            serial = self.device.serial_number.ljust(16, " ").encode("ascii")[:16]
            return self._pack_im0(order_id, serial)
        return b""

    def _pack_im0(self, order_id: bytes, serial: bytes) -> bytes:
        body = struct.pack(
            "!H20s16sHHBBBBHHHH",
            self.device.gsdml_info.vendor_id,
            order_id,
            serial,
            0x0001,
            ord("V"), 1, 0, 0,
            0x0000,
            0x0000,
            0x0000,
            0x0101,
            0x0001,
        )
        return _pack_block(0x0020, body)

    def _handle_write(self, payload: bytes) -> bytes:
        blocks = _parse_blocks(payload)
        resp = bytearray()
        for btype, _vhi, _vlo, body in blocks:
            if btype == BLK_IOD_WRITE_REQ and len(body) >= 34:
                seq_num, ar_uuid, api, slot, subslot, _pad, index, _rec_len = struct.unpack("!H16sIHHHHI", body[:34])
                res_hdr = struct.pack(
                    "!H16sIHHHHII20s",
                    seq_num,
                    ar_uuid,
                    api,
                    slot,
                    subslot,
                    0,
                    index,
                    0,
                    0,
                    b"\x00" * 20,
                )
                resp += _pack_block(BLK_IOD_WRITE_RES, res_hdr)
        return bytes(resp)

    def _handle_control(self, payload: bytes) -> bytes:
        """處理 ParameterEnd 控制指令，啟動 RT 週期性交換並排程回送 ApplicationReady。"""
        blocks = _parse_blocks(payload)
        resp = bytearray()
        for btype, _vhi, _vlo, body in blocks:
            if btype == BLK_PRM_END_REQ and len(body) >= 24:
                _pad, ar_uuid, session_key, _pad2, ctrl_cmd, _ctrl_props = struct.unpack("!H16sHHHH", body[:26]) if len(body) >= 26 else (0, b"\x00" * 16, 0, 0, 1, 0)
                res_body = struct.pack("!H16sHHHH", 0, ar_uuid, session_key, 0, 0x0008, 0)
                resp += _pack_block(BLK_PRM_END_RES, res_body)
                if self.active_ar is not None:
                    self.active_ar.active = True
                    if self.on_ar_ready is not None:
                        self.on_ar_ready(self.active_ar)
                    # Schedule ApplicationReady callback to controller
                    asyncio.get_running_loop().call_later(0.02, self._send_application_ready, self.active_ar)
        return bytes(resp)

    def _send_application_ready(self, ar: ARSession) -> None:
        """主動向控制器（如三菱 RJ71PN92）發送 ApplicationReady，通知設備已備妥進入 RUN。"""
        if self.transport is None or not ar.active:
            return
        ctrl_body = struct.pack("!H16sHHHH", 0, ar.ar_uuid, ar.session_key, 0, 0x0001, 0)
        pnio_payload = _pack_block(BLK_APP_READY_REQ, ctrl_body)
        stub = struct.pack(
            "<IIIII",
            len(pnio_payload),
            len(pnio_payload),
            len(pnio_payload),
            0,
            len(pnio_payload),
        ) + pnio_payload
        hdr = bytearray(80)
        hdr[0:4] = bytes([4, RPC_PTYPE_REQUEST, 0x20, 0x00])
        hdr[4:7] = bytes([0x10, 0x00, 0x00])
        hdr[8:24] = ar.controller_obj_uuid
        hdr[24:40] = PNIO_CONTROLLER_IF_UUID
        hdr[40:56] = uuid.uuid4().bytes_le
        struct.pack_into("<IIIHHHHHBB", hdr, 56, 1, 1, 0, OP_CONTROL, 0xFFFF, 0xFFFF, len(stub), 0, 0, 0)
        self.transport.sendto(bytes(hdr) + stub, (ar.controller_ip, ar.controller_udp_port))
        logger.info("Sent ApplicationReady to %s:%d", ar.controller_ip, ar.controller_udp_port)

    def _handle_release(self, payload: bytes) -> bytes:
        blocks = _parse_blocks(payload)
        resp = bytearray()
        for btype, _vhi, _vlo, body in blocks:
            if btype == BLK_RELEASE_REQ and len(body) >= 20:
                _pad, ar_uuid, session_key = struct.unpack("!H16sH", body[:20])
                res_body = struct.pack("!H16sHHHH", 0, ar_uuid, session_key, 0, 0x0008, 0)
                resp += _pack_block(BLK_RELEASE_RES, res_body)
        if self.active_ar is not None:
            self.active_ar.active = False
            if self.on_ar_release is not None:
                self.on_ar_release(self.active_ar)
            self.active_ar = None
        return bytes(resp)
