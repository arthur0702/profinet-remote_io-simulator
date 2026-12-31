"""Zero-dependency asyncio HTTP REST API and Web dashboard server."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

from ..devices.base_device import DeviceMode
from ..devices.gfnd_io import _BaseGFNDDigitalDevice
from ..pn_core.device_adapter import ProfinetDeviceAdapter

logger = logging.getLogger(__name__)
DASHBOARD_PATH = Path(__file__).with_name("dashboard.html")


class WebControlServer:
    """Serves the HTML dashboard and JSON control API over asyncio TCP."""

    def __init__(
        self,
        adapters: list[ProfinetDeviceAdapter],
        host: str = "127.0.0.1",
        port: int = 8080,
    ) -> None:
        self.adapters = adapters
        self.host = host
        self.port = port
        self._server: asyncio.Server | None = None
        self._dashboard_bytes = DASHBOARD_PATH.read_bytes()

    async def start(self) -> None:
        self._server = await asyncio.start_server(
            self._handle_http,
            host=self.host,
            port=self.port,
        )
        if self._server.sockets:
            self.port = self._server.sockets[0].getsockname()[1]
        logger.info("Web Control UI available at http://%s:%d/", self.host, self.port)

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    async def _handle_http(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            raw_head = await reader.readuntil(b"\r\n\r\n")
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, OSError):
            writer.close()
            return

        lines = raw_head.decode("utf-8", errors="replace").split("\r\n")
        request_line = lines[0].split(" ")
        if len(request_line) < 2:
            writer.close()
            return
        method, path = request_line[0].upper(), request_line[1].split("?", 1)[0]

        content_length = 0
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                if k.strip().lower() == "content-length":
                    content_length = int(v.strip() or 0)

        body = await reader.readexactly(content_length) if content_length > 0 else b""
        status, ctype, resp_body = self._route(method, path, body)

        headers = (
            f"HTTP/1.1 {status}\r\n"
            f"Content-Type: {ctype}\r\n"
            f"Content-Length: {len(resp_body)}\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        writer.write(headers + resp_body)
        await writer.drain()
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass

    def _route(self, method: str, path: str, body: bytes) -> tuple[str, str, bytes]:
        """分派 Web Dashboard 頁面與 /api/devices/* 控制端點。"""
        if method == "GET" and path == "/":
            return "200 OK", "text/html; charset=utf-8", self._dashboard_bytes

        if method == "GET" and path == "/api/devices":
            payload = []
            for adapter in self.adapters:
                snap = adapter.device.snapshot()
                snap["ip_address"] = adapter.net_cfg.ip_address
                snap["netmask"] = adapter.net_cfg.netmask
                snap["gateway"] = adapter.net_cfg.gateway
                snap["mac_address"] = adapter.transport.mac_address
                snap["rpc_port"] = adapter.rpc_port
                payload.append(snap)
            return self._json_resp("200 OK", {"devices": payload})

        parts = [p for p in path.split("/") if p]
        if method == "POST" and len(parts) >= 4 and parts[0] == "api" and parts[1] == "devices":
            try:
                idx = int(parts[2])
                adapter = self.adapters[idx]
                data: dict[str, Any] = json.loads(body.decode("utf-8")) if body else {}
            except (ValueError, IndexError, json.JSONDecodeError) as exc:
                return self._json_resp("400 Bad Request", {"error": str(exc)})

            action = parts[3]
            dev = adapter.device

            if action == "mode":
                dev.mode = DeviceMode(data["mode"])
                return self._json_resp("200 OK", {"ok": True})

            if action == "watchdog":
                dev.on_watchdog_timeout()
                return self._json_resp("200 OK", {"ok": True})

            if action == "station_name":
                dev.station_name = str(data["station_name"]).strip().lower()
                return self._json_resp("200 OK", {"ok": True})

            if action == "network":
                if "station_name" in data and str(data["station_name"]).strip():
                    dev.station_name = str(data["station_name"]).strip().lower()
                if "ip_address" in data and str(data["ip_address"]).strip():
                    adapter.net_cfg.ip_address = str(data["ip_address"]).strip()
                if "netmask" in data and str(data["netmask"]).strip():
                    adapter.net_cfg.netmask = str(data["netmask"]).strip()
                if "gateway" in data and str(data["gateway"]).strip():
                    adapter.net_cfg.gateway = str(data["gateway"]).strip()
                return self._json_resp("200 OK", {"ok": True})

            if action == "di" and isinstance(dev, _BaseGFNDDigitalDevice):
                dev.set_di(int(data["channel"]), bool(data["state"]))
                return self._json_resp("200 OK", {"ok": True})

            if action == "di_mask" and isinstance(dev, _BaseGFNDDigitalDevice):
                raw_mask = data.get("mask", 0)
                mask = int(raw_mask, 0) if isinstance(raw_mask, str) else int(raw_mask)
                dev.set_di_mask(mask)
                return self._json_resp("200 OK", {"ok": True})

            if action == "fsv" and isinstance(dev, _BaseGFNDDigitalDevice):
                raw_mask = data.get("mask")
                mask = (int(raw_mask, 0) if isinstance(raw_mask, str) else int(raw_mask)) if raw_mask is not None else None
                dev.set_fsv(enabled=bool(data.get("enabled", True)), mask=mask)
                return self._json_resp("200 OK", {"ok": True})

            if action == "loopback" and isinstance(dev, _BaseGFNDDigitalDevice):
                dev.add_loopback_rule(
                    do_ch=int(data["do_ch"]),
                    di_ch=int(data["di_ch"]),
                    delay_sec=float(data.get("delay_sec", 0.1)),
                    invert=bool(data.get("invert", False)),
                )
                return self._json_resp("200 OK", {"ok": True})

            if action == "loopback_clear" and isinstance(dev, _BaseGFNDDigitalDevice):
                dev.clear_loopback_rules()
                return self._json_resp("200 OK", {"ok": True})

            return self._json_resp("404 Not Found", {"error": f"Unknown action '{action}'"})

        return self._json_resp("404 Not Found", {"error": "Not Found"})

    @staticmethod
    def _json_resp(status: str, obj: dict[str, Any]) -> tuple[str, str, bytes]:
        return status, "application/json; charset=utf-8", json.dumps(obj).encode("utf-8")
