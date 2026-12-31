"""CLI entry point for running Daudin GFND-Series PROFINET IO simulators."""

from __future__ import annotations

import argparse
import asyncio
import logging
from pathlib import Path

import yaml

from gfnd_sim.devices.factory import MODEL_CLASSES, create_device
from gfnd_sim.pn_core import (
    PNIO_RPC_PORT,
    ProfinetDeviceAdapter,
    ScapyL2Transport,
    VirtualL2Bus,
    VirtualL2Endpoint,
)
from gfnd_sim.web import WebControlServer

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("gfnd_sim")


async def run_adapters(
    adapters: list[ProfinetDeviceAdapter],
    web_host: str = "127.0.0.1",
    web_port: int = 8080,
) -> None:
    """啟動所有 PROFINET 設備配接器與 Web 控制伺服器，並持續運行至中斷。"""
    for adapter in adapters:
        await adapter.start()
    web_server: WebControlServer | None = None
    if web_port > 0:
        web_server = WebControlServer(adapters, host=web_host, port=web_port)
        await web_server.start()
    logger.info("Running %d PROFINET simulator(s). Press Ctrl+C to stop.", len(adapters))
    try:
        while True:
            await asyncio.sleep(1.0)
    except asyncio.CancelledError:
        pass
    finally:
        # 確保結束時依序關閉 Web 伺服器與各設備的通訊資源
        if web_server is not None:
            await web_server.stop()
        for adapter in adapters:
            await adapter.stop()


def _make_transport(iface: str, mac_address: str, vbus: VirtualL2Bus):
    """依介面設定建立虛擬 L2 端點或 Npcap/Scapy 實體網卡傳輸層。"""
    if iface.lower() == "virtual":
        return VirtualL2Endpoint(vbus, mac_address)
    return ScapyL2Transport(interface=iface, mac_address=mac_address)


def build_from_config(config_path: Path, iface_override: str | None = None) -> list[ProfinetDeviceAdapter]:
    """從 YAML 設定檔讀取多台設備參數並建立對應的配接器實例。"""
    cfg = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    gsdml_dir = Path(cfg.get("gsdml_dir", "."))
    iface = iface_override or cfg.get("interface", "virtual")
    vbus = VirtualL2Bus()  # 共用同一虛擬交換器，讓多台虛擬設備可同時被掃描
    adapters: list[ProfinetDeviceAdapter] = []

    for idx, item in enumerate(cfg.get("devices", []), start=1):
        dev = create_device(
            model=item["model"],
            gsdml_dir=gsdml_dir,
            station_name=item.get("station_name"),
            serial_number=item.get("serial_number", f"GFND0000{idx:04d}"),
        )
        mac = item.get("mac_address", f"02:00:d5:00:00:{idx:02x}")
        transport = _make_transport(iface, mac, vbus)
        adapters.append(
            ProfinetDeviceAdapter(
                device=dev,
                transport=transport,
                ip_address=item.get("ip_address", f"192.168.3.{10 + idx}"),
                netmask=item.get("netmask", "255.255.255.0"),
                gateway=item.get("gateway", "192.168.3.1"),
                rpc_port=int(item.get("rpc_port", PNIO_RPC_PORT)),
            )
        )
    return adapters


def main() -> None:
    parser = argparse.ArgumentParser(description="Daudin GFND-Series PROFINET IO Python Simulator")
    parser.add_argument("--model", choices=sorted(MODEL_CLASSES), help="Single device model (e.g. GFND-1A3A)")
    parser.add_argument("--station-name", help="PROFINET Station Name (default from GSDML)")
    parser.add_argument("--ip", default="192.168.3.11", help="Device IP address (default: 192.168.3.11)")
    parser.add_argument("--mac", default="02:00:d5:00:00:01", help="Virtual MAC address")
    parser.add_argument("--iface", default="virtual", help="NIC name for Npcap L2 or 'virtual' (default: virtual)")
    parser.add_argument("--rpc-port", type=int, default=PNIO_RPC_PORT, help="PROFINET RPC UDP port (default: 34964)")
    parser.add_argument("--gsdml-dir", default="gsdml", help="Directory containing GSDML ZIP/XML")
    parser.add_argument("--config", type=Path, help="YAML config file to run multiple devices")
    parser.add_argument("--web-host", default="127.0.0.1", help="Web UI bind host (default: 127.0.0.1)")
    parser.add_argument("--web-port", type=int, default=8080, help="Web UI port (0 to disable)")
    args = parser.parse_args()

    if args.config:
        adapters = build_from_config(args.config, iface_override=args.iface if args.iface != "virtual" else None)
    elif args.model:
        dev = create_device(args.model, gsdml_dir=args.gsdml_dir, station_name=args.station_name)
        transport = _make_transport(args.iface, args.mac, VirtualL2Bus())
        adapters = [
            ProfinetDeviceAdapter(
                device=dev,
                transport=transport,
                ip_address=args.ip,
                rpc_port=args.rpc_port,
            )
        ]
    else:
        parser.error("Specify either --model or --config")
        return

    try:
        asyncio.run(run_adapters(adapters, web_host=args.web_host, web_port=args.web_port))
    except KeyboardInterrupt:
        logger.info("Simulator stopped by user.")


if __name__ == "__main__":
    main()
