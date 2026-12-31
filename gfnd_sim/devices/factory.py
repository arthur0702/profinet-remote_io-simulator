"""Factory for creating GFND-Series virtual device instances from GSDML."""

from __future__ import annotations

from pathlib import Path

from .base_device import BaseGFNDDevice
from .gfnd_io import GFND1A1ADevice, GFND1A3ADevice, GFND3A3ADevice
from .gsdml_parser import parse_gsdml

MODEL_CLASSES: dict[str, type[BaseGFNDDevice]] = {
    "GFND-1A1A": GFND1A1ADevice,
    "GFND-1A3A": GFND1A3ADevice,
    "GFND-3A3A": GFND3A3ADevice,
}

DEFAULT_GSDML = "GSDML-V2.43-Daudin-GFND-Series-20250515.zip"


def _find_gsdml(gsdml_path: str | Path) -> Path:
    """依路徑或目錄尋找預設/最新的 GSDML 檔案。"""
    p = Path(gsdml_path)
    if p.is_file():
        return p
    search_dirs = [p, p / "gsdml"] if p.name != "gsdml" else [p]
    for d in search_dirs:
        candidate = d / DEFAULT_GSDML
        if candidate.exists():
            return candidate
        for pattern in ("GSDML-*.zip", "GSDML-*.xml"):
            matches = sorted(d.glob(pattern))
            if matches:
                return matches[-1]
    raise FileNotFoundError(f"No GSDML file found in {p}")


def create_device(
    model: str,
    gsdml_dir: str | Path = "gsdml",
    station_name: str | None = None,
    serial_number: str | None = None,
    **kwargs,
) -> BaseGFNDDevice:
    """Create a virtual GFND-Series device by model name and GSDML path/directory."""
    normalized = model.strip().upper()
    if normalized not in MODEL_CLASSES:
        supported = ", ".join(sorted(MODEL_CLASSES))
        raise ValueError(f"Unsupported model '{model}'. Supported: {supported}")

    gsdml_file = _find_gsdml(gsdml_dir)
    info = parse_gsdml(gsdml_file, model=normalized)
    cls = MODEL_CLASSES[normalized]
    if station_name is not None:
        kwargs["station_name"] = station_name
    if serial_number is not None:
        kwargs["serial_number"] = serial_number
    return cls(info, **kwargs)
