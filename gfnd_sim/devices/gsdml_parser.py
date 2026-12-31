"""GSDML XML/ZIP parser for Daudin GFND-Series PROFINET IO devices."""

from __future__ import annotations

import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class IODataSpec:
    """Input/Output cyclic byte layout for a submodule."""

    input_bytes: int = 0
    output_bytes: int = 0
    input_labels: list[str] = field(default_factory=list)
    output_labels: list[str] = field(default_factory=list)


@dataclass
class GSDMLInfo:
    """Parsed PROFINET device metadata from GSDML."""

    vendor_id: int
    device_id: int
    vendor_name: str
    model: str
    dap_id: str
    module_ident_number: int
    submodule_ident_number: int
    dns_compatible_name: str
    min_device_interval: int
    io_data: IODataSpec
    system_subslots: dict[int, int] = field(default_factory=dict)


def _load_xml_bytes(gsdml_path: Path) -> bytes:
    """從 .zip 壓縮檔或直接從 .xml 檔案讀取 GSDML XML 位元組內容。"""
    if gsdml_path.suffix.lower() == ".zip":
        with zipfile.ZipFile(gsdml_path, "r") as zf:
            # 排除 SHA256.xml，僅選取真正的 GSDML 設備描述檔
            xml_names = [n for n in zf.namelist() if n.lower().endswith(".xml") and "sha256" not in n.lower()]
            if not xml_names:
                raise FileNotFoundError(f"No GSDML XML found inside {gsdml_path}")
            return zf.read(xml_names[0])
    return gsdml_path.read_bytes()


def parse_gsdml(gsdml_path: str | Path, model: str | None = None) -> dict[str, GSDMLInfo] | GSDMLInfo:
    """Parse GSDML XML or ZIP into GSDMLInfo keyed by model name (e.g. 'GFND-1A1A').

    If `model` is provided, returns the single matching GSDMLInfo.
    """
    path = Path(gsdml_path)
    root = ET.fromstring(_load_xml_bytes(path))
    ns_uri = root.tag.split("}")[0].strip("{") if "}" in root.tag else ""
    ns = {"g": ns_uri} if ns_uri else {}

    def _find(el: ET.Element, q: str) -> ET.Element | None:
        return el.find(q, ns) if ns else el.find(q.replace("g:", ""))

    def _findall(el: ET.Element, q: str) -> list[ET.Element]:
        return el.findall(q, ns) if ns else el.findall(q.replace("g:", ""))

    # 建立 TextId -> 顯示名稱對照表，用於還原模組與通道名稱
    texts = {
        t.attrib["TextId"]: t.attrib["Value"]
        for t in _findall(root, ".//g:PrimaryLanguage/g:Text")
    }

    dev_ident = _find(root, ".//g:DeviceIdentity")
    if dev_ident is None:
        raise ValueError(f"Missing DeviceIdentity in {path}")
    vendor_id = int(dev_ident.attrib["VendorID"], 16)
    device_id = int(dev_ident.attrib["DeviceID"], 16)
    vendor_el = _find(dev_ident, "g:VendorName")
    vendor_name = vendor_el.attrib.get("Value", "Daudin Enterprise Co., Ltd.") if vendor_el is not None else "Daudin"

    result: dict[str, GSDMLInfo] = {}
    for dap in _findall(root, ".//g:DeviceAccessPointItem"):
        name_el = _find(dap, "g:ModuleInfo/g:Name")
        if name_el is None:
            continue
        dap_model = texts.get(name_el.attrib["TextId"], name_el.attrib["TextId"]).strip().upper()
        mod_ident = int(dap.attrib["ModuleIdentNumber"], 16)
        dns_name = dap.attrib.get("DNS_CompatibleName", dap_model.lower())
        min_interval = int(dap.attrib.get("MinDeviceInterval", "32"))

        sub_ident = 0x0001
        in_bytes = 0
        out_bytes = 0
        in_labels: list[str] = []
        out_labels: list[str] = []

        vsm = _find(dap, ".//g:VirtualSubmoduleItem")
        if vsm is not None:
            sub_ident = int(vsm.attrib.get("SubmoduleIdentNumber", "0x0001"), 16)
            io_el = _find(vsm, "g:IOData")
            if io_el is not None:
                in_el = _find(io_el, "g:Input")
                if in_el is not None:
                    for di in _findall(in_el, "g:DataItem"):
                        in_bytes += _datatype_size(di.attrib.get("DataType", "Unsigned8"))
                        in_labels.append(texts.get(di.attrib.get("TextId", ""), ""))
                out_el = _find(io_el, "g:Output")
                if out_el is not None:
                    for di in _findall(out_el, "g:DataItem"):
                        out_bytes += _datatype_size(di.attrib.get("DataType", "Unsigned8"))
                        out_labels.append(texts.get(di.attrib.get("TextId", ""), ""))

        sys_subslots: dict[int, int] = {}
        for sc in _findall(dap, ".//g:SystemDefinedSubmoduleList/*"):
            subslot = int(sc.attrib["SubslotNumber"])
            s_ident = int(sc.attrib["SubmoduleIdentNumber"], 16)
            sys_subslots[subslot] = s_ident

        result[dap_model] = GSDMLInfo(
            vendor_id=vendor_id,
            device_id=device_id,
            vendor_name=vendor_name,
            model=dap_model,
            dap_id=dap.attrib["ID"],
            module_ident_number=mod_ident,
            submodule_ident_number=sub_ident,
            dns_compatible_name=dns_name,
            min_device_interval=min_interval,
            io_data=IODataSpec(
                input_bytes=in_bytes,
                output_bytes=out_bytes,
                input_labels=in_labels,
                output_labels=out_labels,
            ),
            system_subslots=sys_subslots,
        )

    if model is not None:
        key = model.strip().upper()
        if key not in result:
            raise KeyError(f"Model '{model}' not found in {path}. Available: {sorted(result)}")
        return result[key]
    return result


def _datatype_size(dtype: str) -> int:
    sizes = {
        "Unsigned8": 1,
        "Integer8": 1,
        "Unsigned16": 2,
        "Integer16": 2,
        "Unsigned32": 4,
        "Integer32": 4,
    }
    return sizes.get(dtype, 1)
