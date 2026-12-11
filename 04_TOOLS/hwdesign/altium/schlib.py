"""Reader for Altium schematic libraries (.SchLib): every symbol with its pins and the box of its body.

A library is a compound file with one storage per symbol; the ``Data`` stream of a storage holds the records of
the symbol. Graphics and parameters are text records as in a sheet; a pin is a binary record. The geometry is what
a sheet needs to be planned as data: where each pin ends when the symbol is placed, turned or mirrored.

Coordinates are mils in the symbol's own frame (x to the right, y up). The location of a pin is its end at the
body; its electrical end, where a wire is joined, lies one pin length further in the direction it points
(``pin_end``).
"""

from __future__ import annotations

import struct
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from ..cfb import CompoundFile
from .records import as_bool, as_int, clean_text, parse_properties, sch_coordinate_mil

PIN_DIRECTIONS = {0: (1, 0), 1: (0, 1), 2: (-1, 0), 3: (0, -1)}
RECORD_PIN = 2


def _raw_records(stream: bytes):
    offset = 0
    total = len(stream)
    while offset + 4 <= total:
        length = int.from_bytes(stream[offset : offset + 3], "little")
        kind = stream[offset + 3]
        yield kind, stream[offset + 4 : offset + 4 + length]
        offset += 4 + length


def _short_string(payload: bytes, position: int) -> Tuple[str, int]:
    length = payload[position]
    return payload[position + 1 : position + 1 + length].decode("cp1252", errors="replace"), position + 1 + length


def _binary_pin(payload: bytes) -> Optional[dict]:
    """A pin as a library stores it: record number, owner part, symbols, description, kind, flags, length, place, names."""
    if len(payload) < 26 or struct.unpack_from("<i", payload, 0)[0] != RECORD_PIN:
        return None
    part = struct.unpack_from("<h", payload, 5)[0]
    display_mode = payload[7]
    description, position = _short_string(payload, 12)
    position += 1                                  # formal type
    electrical = payload[position]
    flags = payload[position + 1]
    length, x, y = struct.unpack_from("<3h", payload, position + 2)
    position += 8 + 4                              # after the place: the colour
    name, position = _short_string(payload, position)
    designator, position = _short_string(payload, position)
    return {
        "designator": clean_text(designator), "name": clean_text(name), "electrical": electrical, "orientation": flags & 3, "hidden": bool(flags & 4),
        "length_mil": length * 10, "x_mil": x * 10, "y_mil": y * 10, "part": part, "display_mode": display_mode, "description": clean_text(description),
    }


def _text_pin(record: Dict[str, str]) -> dict:
    flags = as_int(record.get("PINCONGLOMERATE"))
    return {
        "designator": clean_text(record.get("DESIGNATOR")), "name": clean_text(record.get("NAME")), "electrical": as_int(record.get("ELECTRICAL")),
        "orientation": flags & 3, "hidden": bool(flags & 4), "length_mil": int(round(sch_coordinate_mil(record, "PINLENGTH"))),
        "x_mil": int(round(sch_coordinate_mil(record, "LOCATION.X"))), "y_mil": int(round(sch_coordinate_mil(record, "LOCATION.Y"))),
        "part": as_int(record.get("OWNERPARTID"), 1), "display_mode": as_int(record.get("OWNERPARTDISPLAYMODE")), "description": clean_text(record.get("DESCRIPTION")),
    }


def pin_end(pin: dict) -> Tuple[int, int]:
    """The electrical end of a pin in the symbol's frame."""
    dx, dy = PIN_DIRECTIONS[pin["orientation"]]
    return pin["x_mil"] + dx * pin["length_mil"], pin["y_mil"] + dy * pin["length_mil"]


def _graphic_points(record: Dict[str, str]) -> List[Tuple[float, float]]:
    """Corner points of a drawn primitive (lines, polygons, rectangles, arcs, ellipses), for the box of the body."""
    kind = record.get("RECORD")
    points: List[Tuple[float, float]] = []
    if kind in ("5", "6", "7"):                    # bezier, polyline, polygon
        for number in range(1, as_int(record.get("LOCATIONCOUNT")) + 1):
            points.append((sch_coordinate_mil(record, f"X{number}"), sch_coordinate_mil(record, f"Y{number}")))
    elif kind in ("10", "14", "13"):               # round rectangle, rectangle, line
        points.append((sch_coordinate_mil(record, "LOCATION.X"), sch_coordinate_mil(record, "LOCATION.Y")))
        points.append((sch_coordinate_mil(record, "CORNER.X"), sch_coordinate_mil(record, "CORNER.Y")))
    elif kind in ("8", "11", "12"):                # ellipse, elliptical arc, arc
        x, y = sch_coordinate_mil(record, "LOCATION.X"), sch_coordinate_mil(record, "LOCATION.Y")
        radius = sch_coordinate_mil(record, "RADIUS")
        second = sch_coordinate_mil(record, "SECONDARYRADIUS") if "SECONDARYRADIUS" in record else radius
        points += [(x - radius, y - second), (x + radius, y + second)]
    return points


def _symbol(stream: bytes) -> Optional[dict]:
    header: Dict[str, str] = {}
    pins: List[dict] = []
    footprints: List[str] = []
    parameters: Dict[str, str] = {}
    designator = comment = ""
    xs: List[float] = []
    ys: List[float] = []
    for kind, payload in _raw_records(stream):
        if kind != 0:
            pin = _binary_pin(payload)
            if pin:
                pins.append(pin)
            continue
        record = parse_properties(payload)
        number = record.get("RECORD")
        if number == "1" and not header:
            header = record
        elif number == "2":
            pins.append(_text_pin(record))
        elif number == "34":
            designator = clean_text(record.get("TEXT"))
        elif number == "41":
            name = clean_text(record.get("NAME"))
            value = clean_text(record.get("TEXT"))
            if name.lower() == "comment":
                comment = value
            elif name and value and value != "*":
                parameters[name] = value
        elif number == "45":
            if record.get("MODELTYPE", "").upper() == "PCBLIB" and clean_text(record.get("MODELNAME")):
                footprints.append(clean_text(record.get("MODELNAME")))
        elif as_int(record.get("OWNERPARTID"), 1) in (1, 0, -1) and as_int(record.get("OWNERPARTDISPLAYMODE")) == 0:
            for x, y in _graphic_points(record):
                xs.append(x)
                ys.append(y)
    if not header:
        return None
    shown = [pin for pin in pins if pin["part"] in (0, 1) and pin["display_mode"] == 0]
    for pin in shown:                              # a symbol drawn with pins only still has a body: the line of their inner ends
        xs.append(pin["x_mil"])
        ys.append(pin["y_mil"])
    body = [int(min(xs)), int(min(ys)), int(max(xs)), int(max(ys))] if xs else [0, 0, 0, 0]
    return {
        "lib_ref": clean_text(header.get("LIBREFERENCE")),
        "description": clean_text(header.get("COMPONENTDESCRIPTION")),
        "parts": max(as_int(header.get("PARTCOUNT"), 2) - 1, 1),
        "display_modes": max(as_int(header.get("DISPLAYMODECOUNT"), 1), 1),
        "designator": designator,
        "comment": comment,
        "footprints": footprints,
        "parameters": parameters,
        "pins": pins,
        "body": body,
    }


def read_schlib(path) -> dict:
    """Every symbol of a library: ``{"file", "symbols": [{"lib_ref", "pins": [...], "body": [x1, y1, x2, y2], ...}]}``."""
    path = Path(path)
    document = CompoundFile(path)
    symbols = []
    for name in document.names():
        if not name.endswith("/Data") or name.count("/") != 1:
            continue
        symbol = _symbol(document.read(name))
        if symbol and symbol["lib_ref"]:
            symbols.append(symbol)
    symbols.sort(key=lambda symbol: symbol["lib_ref"].lower())
    return {"file": path.name, "symbols": symbols}


def symbol_table(libraries) -> Dict[Tuple[str, str], dict]:
    """``{(library file name, lib_ref): symbol}`` of several libraries (files, or folders searched for .SchLib)."""
    table: Dict[Tuple[str, str], dict] = {}
    for entry in libraries:
        entry = Path(entry)
        files = sorted(entry.glob("*.SchLib")) if entry.is_dir() else [entry]
        for file in files:
            for symbol in read_schlib(file)["symbols"]:
                table[(file.name, symbol["lib_ref"])] = symbol
    return table
