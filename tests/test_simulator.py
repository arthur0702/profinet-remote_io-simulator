"""End-to-end tests for Daudin GFND-1A1A, GFND-1A3A, and GFND-3A3A PROFINET simulators."""

from __future__ import annotations

import asyncio
import json
import struct
import unittest
import uuid
from pathlib import Path

from gfnd_sim.devices import (
    DeviceMode,
    GFND1A1ADevice,
    GFND1A3ADevice,
    GFND3A3ADevice,
    create_device,
    parse_gsdml,
)
from gfnd_sim.pn_core import (
    PROFINET_ETHERTYPE,
    ProfinetDeviceAdapter,
    VirtualL2Bus,
    VirtualL2Endpoint,
)
from gfnd_sim.pn_core.dcp import (
    DCP_FRAME_GET_SET,
    DCP_FRAME_IDENT_REQ,
    DCP_FRAME_IDENT_RES,
    DCP_MULTICAST_MAC,
    DCP_SVC_IDENTIFY,
    DCP_SVC_SET,
    DCP_TYPE_REQ,
    _pack_dcp_block,
    _parse_dcp_blocks,
)
from gfnd_sim.pn_core.rpc_cm import (
    BLK_APP_READY_REQ,
    BLK_AR_REQ,
    BLK_IOCR_REQ,
    BLK_IOD_READ_REQ,
    BLK_IOD_WRITE_REQ,
    BLK_PRM_END_REQ,
    BLK_RELEASE_REQ,
    OP_CONNECT,
    OP_CONTROL,
    OP_READ,
    OP_RELEASE,
    OP_WRITE,
    PNIO_DEVICE_IF_UUID,
    RPC_PTYPE_REQUEST,
    RPC_PTYPE_RESPONSE,
    _pack_block,
    _parse_blocks,
)
from gfnd_sim.pn_core.transport import build_eth_frame, mac_str_to_bytes, parse_eth_frame
from gfnd_sim.web import WebControlServer

WORKSPACE = Path(__file__).resolve().parent.parent


class TestGSDMLParser(unittest.TestCase):
    def test_parse_gfnd_models(self) -> None:
        gsdml_zip = WORKSPACE / "gsdml" / "GSDML-V2.43-Daudin-GFND-Series-20250515.zip"
        expected = {
            "GFND-1A1A": (0x0000D583, 4, 0),
            "GFND-1A3A": (0x0000D581, 2, 2),
            "GFND-3A3A": (0x0000D585, 0, 4),
        }
        for model, (mod_ident, in_b, out_b) in expected.items():
            info = parse_gsdml(gsdml_zip, model=model)
            self.assertEqual(info.vendor_id, 0x0760)
            self.assertEqual(info.device_id, 0xD500)
            self.assertEqual(info.module_ident_number, mod_ident)
            self.assertEqual(info.io_data.input_bytes, in_b)
            self.assertEqual(info.io_data.output_bytes, out_b)


class TestDeviceModels(unittest.TestCase):
    def test_gfnd1a1a_32di(self) -> None:
        dev = create_device("GFND-1A1A", WORKSPACE)
        self.assertIsInstance(dev, GFND1A1ADevice)
        dev.set_di_mask(0x80000005)  # CH0, CH2, CH31
        raw = dev.get_input_data()
        self.assertEqual(len(raw), 4)
        self.assertEqual(int.from_bytes(raw, "little"), 0x80000005)

    def test_gfnd1a3a_loopback_and_fsv(self) -> None:
        dev = create_device("GFND-1A3A", WORKSPACE)
        self.assertIsInstance(dev, GFND1A3ADevice)
        dev.add_loopback_rule(do_ch=0, di_ch=0, delay_sec=0.02)
        dev.set_output_data(struct.pack("<H", 0x0001))
        self.assertTrue(dev.do_states[0])
        self.assertFalse(dev.di_states[0])

        dev.tick(0.03)
        self.assertTrue(dev.di_states[0])
        self.assertEqual(struct.unpack("<H", dev.get_input_data())[0] & 1, 1)

        dev.on_watchdog_timeout()
        self.assertTrue(dev.watchdog_tripped)
        self.assertFalse(dev.do_states[0])

    def test_gfnd3a3a_32do(self) -> None:
        dev = create_device("GFND-3A3A", WORKSPACE)
        self.assertIsInstance(dev, GFND3A3ADevice)
        dev.set_output_data((0x12345678).to_bytes(4, "little"))
        self.assertEqual(dev.get_do_mask(), 0x12345678)


class _MockControllerUDP(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.transport: asyncio.DatagramTransport | None = None
        self.queue: asyncio.Queue[tuple[bytes, tuple[str, int]]] = asyncio.Queue()

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self.queue.put_nowait((data, addr))


class TestProfinetIntegration(unittest.IsolatedAsyncioTestCase):
    def _build_rpc_req(self, opnum: int, pnio_payload: bytes, seqnum: int = 1) -> bytes:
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
        hdr[8:24] = uuid.uuid4().bytes_le
        hdr[24:40] = PNIO_DEVICE_IF_UUID
        hdr[40:56] = uuid.uuid4().bytes_le
        struct.pack_into("<IIIHHHHHBB", hdr, 56, 0, 1, seqnum, opnum, 0xFFFF, 0xFFFF, len(stub), 0, 0, 0)
        return bytes(hdr) + stub

    async def test_dcp_rpc_rt_and_web_lifecycle(self) -> None:
        bus = VirtualL2Bus()
        dev = create_device("GFND-1A3A", WORKSPACE, station_name="gfnd-1a3a")
        dev_ep = VirtualL2Endpoint(bus, "02:00:d5:81:00:02")
        adapter = ProfinetDeviceAdapter(
            device=dev,
            transport=dev_ep,
            ip_address="192.168.3.12",
            rpc_host="127.0.0.1",
            rpc_port=0,
        )
        await adapter.start()

        ctrl_mac = "02:00:71:92:00:01"
        ctrl_mac_bytes = mac_str_to_bytes(ctrl_mac)
        ctrl_frames: asyncio.Queue[bytes] = asyncio.Queue()
        ctrl_ep = VirtualL2Endpoint(bus, ctrl_mac)
        await ctrl_ep.start(ctrl_frames.put_nowait)

        loop = asyncio.get_running_loop()
        udp_proto = _MockControllerUDP()
        udp_transport, _ = await loop.create_datagram_endpoint(lambda: udp_proto, local_addr=("127.0.0.1", 0))
        ctrl_udp_port = udp_transport.get_extra_info("sockname")[1]

        web = WebControlServer([adapter], host="127.0.0.1", port=0)
        await web.start()

        try:
            # 1. DCP Identify All
            dcp_req = struct.pack("!HBBIHH", DCP_FRAME_IDENT_REQ, DCP_SVC_IDENTIFY, DCP_TYPE_REQ, 0x11223344, 0, 4)
            dcp_req += _pack_dcp_block(0xFF, 0xFF, b"")
            ctrl_ep.send_frame(build_eth_frame(DCP_MULTICAST_MAC, ctrl_mac_bytes, dcp_req, PROFINET_ETHERTYPE))

            raw_res = await asyncio.wait_for(ctrl_frames.get(), timeout=1.0)
            _dst, _src, etype, payload, _vlan = parse_eth_frame(raw_res)
            self.assertEqual(etype, PROFINET_ETHERTYPE)
            fid = struct.unpack("!H", payload[:2])[0]
            self.assertEqual(fid, DCP_FRAME_IDENT_RES)
            blocks = _parse_dcp_blocks(payload[12:])
            names = [b[2][2:].decode("ascii") for b in blocks if b[0] == 0x02 and b[1] == 0x02]
            self.assertEqual(names, ["gfnd-1a3a"])

            # 2. DCP Set NameOfStation
            set_blk = _pack_dcp_block(0x02, 0x02, b"\x00\x00" + b"rj71-gfnd-1")
            set_req = struct.pack("!HBBIHH", DCP_FRAME_GET_SET, DCP_SVC_SET, DCP_TYPE_REQ, 0x22334455, 0, len(set_blk)) + set_blk
            ctrl_ep.send_frame(build_eth_frame(mac_str_to_bytes("02:00:d5:81:00:02"), ctrl_mac_bytes, set_req, PROFINET_ETHERTYPE))
            _set_res = await asyncio.wait_for(ctrl_frames.get(), timeout=1.0)
            self.assertEqual(dev.station_name, "rj71-gfnd-1")

            # 3. DCE/RPC Connect
            ar_uuid = uuid.uuid4().bytes
            ctrl_obj_uuid = uuid.uuid4().bytes_le
            station = b"rj71pn92"
            ar_body = struct.pack("!H16sH6s16sIHHH", 1, ar_uuid, 1, ctrl_mac_bytes, ctrl_obj_uuid, 0x11, 100, ctrl_udp_port, len(station)) + station

            # Input CR (type=1, frame_id=0x8002) & Output CR (type=2, frame_id=0x8001)
            def _iocr_body(cr_type: int, ref: int, fid: int) -> bytes:
                hdr = struct.pack("!HHHHHHIHHHHHH6s", cr_type, ref, 0x8892, 0x0002, 40, fid, 32, 8, 1, 0, 3, 3, 3, b"\x00" * 6)
                # 1 API, 1 IODataObject (slot=0, subslot=1, offset=0), 1 IOCS (slot=0, subslot=1, offset=2)
                objs = struct.pack("!HIHHHHHHH", 1, 0, 1, 0, 1, 0, 1, 0, 1)
                # Fix: API(4) + num_io(2) + (slot,sub,off)(6) + num_iocs(2) + (slot,sub,off)(6)
                objs = struct.pack("!HIHHHHHHH", 1, 0, 1, 0, 1, 0, 1, 0, 1)[:0]
                objs = struct.pack("!HIHHHH", 1, 0, 1, 0, 1, 0) + struct.pack("!HHHH", 1, 0, 1, 2)
                return hdr + objs

            connect_pnio = (
                _pack_block(BLK_AR_REQ, ar_body)
                + _pack_block(BLK_IOCR_REQ, _iocr_body(1, 1, 0x8002))
                + _pack_block(BLK_IOCR_REQ, _iocr_body(2, 2, 0x8001))
            )
            dev_addr = ("127.0.0.1", adapter.rpc_port)
            udp_transport.sendto(self._build_rpc_req(OP_CONNECT, connect_pnio, seqnum=1), dev_addr)
            rpc_res, _ = await asyncio.wait_for(udp_proto.queue.get(), timeout=1.0)
            self.assertEqual(rpc_res[1], RPC_PTYPE_RESPONSE)

            # 4. DCE/RPC Read I&M0 (0xAFF0)
            read_body = struct.pack("!H16sIHHHHI", 1, ar_uuid, 0, 0, 1, 0, 0xAFF0, 64) + b"\x00" * 24
            udp_transport.sendto(self._build_rpc_req(OP_READ, _pack_block(BLK_IOD_READ_REQ, read_body), seqnum=2), dev_addr)
            read_res, _ = await asyncio.wait_for(udp_proto.queue.get(), timeout=1.0)
            self.assertIn(b"GFND-1A3A", read_res)

            # 5. DCE/RPC Write + Control ParameterEnd -> ApplicationReady
            write_body = struct.pack("!H16sIHHHHI", 1, ar_uuid, 0, 0, 1, 0, 0x8000, 4) + b"\x00" * 24 + b"\x01\x02\x03\x04"
            udp_transport.sendto(self._build_rpc_req(OP_WRITE, _pack_block(BLK_IOD_WRITE_REQ, write_body), seqnum=3), dev_addr)
            _wres, _ = await asyncio.wait_for(udp_proto.queue.get(), timeout=1.0)

            prm_end_body = struct.pack("!H16sHHHH", 0, ar_uuid, 1, 0, 0x0001, 0)
            udp_transport.sendto(self._build_rpc_req(OP_CONTROL, _pack_block(BLK_PRM_END_REQ, prm_end_body), seqnum=4), dev_addr)
            _prm_res, _ = await asyncio.wait_for(udp_proto.queue.get(), timeout=1.0)

            # Expect ApplicationReady request from device
            app_ready, _ = await asyncio.wait_for(udp_proto.queue.get(), timeout=1.0)
            self.assertEqual(app_ready[1], RPC_PTYPE_REQUEST)
            self.assertIn(struct.pack("!H", BLK_APP_READY_REQ), app_ready)

            # 6. RT_CLASS_1 Cyclic Output (DO = 0xA55A) & Input (DI = 0x1234)
            dev.set_di_mask(0x1234)
            csdu_out = bytearray(40)
            csdu_out[0:2] = struct.pack("<H", 0xA55A)
            csdu_out[2] = 0x80
            rt_out = struct.pack("!H", 0x8001) + bytes(csdu_out) + struct.pack("!HBB", 1, 0x35, 0)
            ctrl_ep.send_frame(build_eth_frame(mac_str_to_bytes("02:00:d5:81:00:02"), ctrl_mac_bytes, rt_out, PROFINET_ETHERTYPE))

            # Wait for an Input RT frame (0x8002)
            got_input = False
            for _ in range(10):
                frm = await asyncio.wait_for(ctrl_frames.get(), timeout=1.0)
                _, _, _, p, _ = parse_eth_frame(frm)
                if struct.unpack("!H", p[:2])[0] == 0x8002:
                    di_val = struct.unpack("<H", p[2:4])[0]
                    if di_val == 0x1234:
                        got_input = True
                        break
            self.assertTrue(got_input)
            self.assertEqual(dev.get_do_mask(), 0xA55A)

            # 7. Web REST API & GUI config endpoints check
            async def _http_req(method: str, path: str, payload: dict | None = None) -> dict:
                r, w = await asyncio.open_connection("127.0.0.1", web.port)
                body_b = json.dumps(payload).encode("utf-8") if payload is not None else b""
                req = (
                    f"{method} {path} HTTP/1.1\r\nHost: localhost\r\n"
                    f"Content-Length: {len(body_b)}\r\nContent-Type: application/json\r\n\r\n"
                ).encode("ascii") + body_b
                w.write(req)
                await w.drain()
                raw_http = await r.read()
                w.close()
                await w.wait_closed()
                return json.loads(raw_http.split(b"\r\n\r\n", 1)[1].decode("utf-8"))

            body_json = await _http_req("GET", "/api/devices")
            self.assertEqual(body_json["devices"][0]["model"], "GFND-1A3A")
            self.assertEqual(body_json["devices"][0]["station_name"], "rj71-gfnd-1")

            await _http_req("POST", "/api/devices/0/network", {"station_name": "gfnd-gui-1", "ip_address": "192.168.3.99"})
            await _http_req("POST", "/api/devices/0/di_mask", {"mask": "0x00FF"})
            await _http_req("POST", "/api/devices/0/fsv", {"enabled": True, "mask": "0x0003"})
            await _http_req("POST", "/api/devices/0/loopback", {"do_ch": 1, "di_ch": 1, "delay_sec": 0.05})
            snap_after = (await _http_req("GET", "/api/devices"))["devices"][0]
            self.assertEqual(snap_after["station_name"], "gfnd-gui-1")
            self.assertEqual(snap_after["ip_address"], "192.168.3.99")
            self.assertEqual(snap_after["fsv_mask"], 3)
            self.assertEqual(len(snap_after["loopback_rules"]), 1)
            await _http_req("POST", "/api/devices/0/loopback_clear", {})

            # 8. Release AR
            rel_body = struct.pack("!H16sH", 0, ar_uuid, 1)
            udp_transport.sendto(self._build_rpc_req(OP_RELEASE, _pack_block(BLK_RELEASE_REQ, rel_body), seqnum=5), dev_addr)
            _rel_res, _ = await asyncio.wait_for(udp_proto.queue.get(), timeout=1.0)
            self.assertFalse(dev.com_active)
        finally:
            await web.stop()
            udp_transport.close()
            await ctrl_ep.stop()
            await adapter.stop()


if __name__ == "__main__":
    unittest.main()
