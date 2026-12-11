"""Shared helpers for Altium property records and unit conversion.

Altium documents store most objects as ``|KEY=VALUE|KEY=VALUE|`` text. Keys
are case-insensitive, so they are returned upper-cased. A key written as
``%UTF8%NAME`` carries the UTF-8 form of ``NAME`` and replaces the ANSI one.
"""

from __future__ import annotations

import re
from typing import Dict, Optional

MM_PER_MIL = 0.0254
SCH_UNIT_MIL = 10.0  # schematic coordinates are stored in units of 10 mil
SCH_FRACTION_DIVISOR = 100000.0  # *_FRAC keys hold 1/100000 of a schematic unit
PCB_UNITS_PER_MIL = 10000.0  # binary PCB coordinates are 1/10000 mil

_UTF8_PREFIX = "%UTF8%"
_DIMENSION = re.compile(r"^\s*(-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)\s*(mil|mm|in|inch)?\s*$")


def parse_properties(payload: bytes) -> Dict[str, str]:
    """Decode one ``|KEY=VALUE|`` record into a dictionary."""
    properties: Dict[str, str] = {}
    utf8_values: Dict[str, str] = {}
    for part in payload.rstrip(b"\x00").split(b"|"):
        if not part:
            continue
        key_bytes, separator, value_bytes = part.partition(b"=")
        if not separator:
            continue
        key = key_bytes.decode("latin-1").strip().upper()
        if key.startswith(_UTF8_PREFIX):
            utf8_values[key[len(_UTF8_PREFIX) :]] = value_bytes.decode("utf-8", errors="replace")
        else:
            properties[key] = value_bytes.decode("cp1252", errors="replace")
    properties.update(utf8_values)
    return properties


def as_int(value: Optional[str], default: int = 0) -> int:
    if value is None:
        return default
    try:
        return int(str(value).strip())
    except ValueError:
        try:
            return int(float(str(value).strip()))
        except ValueError:
            return default


def as_float(value: Optional[str], default: float = 0.0) -> float:
    if value is None:
        return default
    try:
        return float(str(value).strip())
    except ValueError:
        return default


def as_bool(value: Optional[str]) -> bool:
    return str(value).strip().upper() in ("T", "TRUE", "1") if value is not None else False


def dimension_to_mil(value: Optional[str]) -> Optional[float]:
    """Convert an Altium dimension string such as ``12.6mil`` to mils."""
    if value is None:
        return None
    match = _DIMENSION.match(str(value))
    if not match:
        return None
    number = float(match.group(1))
    unit = (match.group(2) or "mil").lower()
    if unit == "mm":
        return number / MM_PER_MIL
    if unit in ("in", "inch"):
        return number * 1000.0
    return number


def dimension_to_mm(value: Optional[str], digits: int = 4) -> Optional[float]:
    mil = dimension_to_mil(value)
    if mil is None:
        return None
    return round(mil * MM_PER_MIL, digits)


def mil_to_mm(mil: float, digits: int = 4) -> float:
    return round(mil * MM_PER_MIL, digits)


def pcb_units_to_mm(units: int, digits: int = 4) -> float:
    return round(units / PCB_UNITS_PER_MIL * MM_PER_MIL, digits)


def sch_coordinate_mil(record: Dict[str, str], key: str) -> float:
    """Return a schematic coordinate (for example ``LOCATION.X``) in mils."""
    whole = as_int(record.get(key))
    fraction = as_int(record.get(key + "_FRAC"))
    return round((whole + fraction / SCH_FRACTION_DIVISOR) * SCH_UNIT_MIL, 3)


def clean_text(value: Optional[str]) -> str:
    """Normalise a displayed string: trim it and drop control characters."""
    if value is None:
        return ""
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(value)).strip()
