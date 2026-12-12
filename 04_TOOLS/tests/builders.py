"""Builders for synthetic Altium files used by the tests.

They write the same binary layouts the readers parse: a compound file
container, schematic property records, and PCB property and primitive
streams. The layouts were established against real Altium Designer files; the
builders keep that knowledge executable without shipping anyone's design.
"""

from __future__ import annotations

import struct
import zipfile
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple
from xml.sax.saxutils import escape

SECTOR = 512
MINI_SECTOR = 64
MINI_CUTOFF = 4096
END_OF_CHAIN = 0xFFFFFFFE
FREE = 0xFFFFFFFF
FAT_SECTOR = 0xFFFFFFFD
NO_STREAM = 0xFFFFFFFF

MIL = 10000  # PCB internal units per mil


def mm(value: float) -> int:
    """Millimetres to PCB internal units."""
    return round(value / 0.0254 * MIL)


# --------------------------------------------------------------- compound file


def _pad(data: bytes, size: int) -> bytes:
    remainder = len(data) % size
    return data if remainder == 0 else data + b"\x00" * (size - remainder)


def _directory_entry(name: str, kind: int, left: int, right: int, child: int, start: int, size: int) -> bytes:
    encoded = name.encode("utf-16-le")
    entry = bytearray(128)
    entry[: len(encoded)] = encoded
    struct.pack_into("<H", entry, 64, len(encoded) + 2)
    entry[66] = kind
    entry[67] = 1  # black
    struct.pack_into("<3I", entry, 68, left, right, child)
    struct.pack_into("<I", entry, 116, start)
    struct.pack_into("<Q", entry, 120, size)
    return bytes(entry)


def build_compound_file(streams: Dict[str, bytes]) -> bytes:
    """Return a version 3 compound file holding ``streams``.

    A ``/`` in a name places the stream inside a storage; storages may be nested.
    """
    # A tree of (name, data, children): data is None for a storage. A storage stands where its
    # first stream was named.
    top_level: List[Tuple[str, Optional[bytes], list]] = []

    def place(siblings: list, parts: List[str], data: bytes) -> None:
        if len(parts) == 1:
            siblings.append((parts[0], data, []))
            return
        for name, payload, children in siblings:
            if name == parts[0] and payload is None:
                place(children, parts[1:], data)
                return
        children: list = []
        siblings.append((parts[0], None, children))
        place(children, parts[1:], data)

    for name, data in streams.items():
        place(top_level, name.split("/"), data)

    # Directory identifiers: root, then each top-level entry followed by its children.
    entries: List[dict] = [{"name": "Root Entry", "kind": 5, "left": NO_STREAM, "right": NO_STREAM, "child": NO_STREAM, "data": None}]

    def add_siblings(items: Sequence[Tuple[str, Optional[bytes], list]]) -> int:
        first = NO_STREAM
        previous = None
        for name, data, children in items:
            identifier = len(entries)
            entries.append(
                {"name": name, "kind": 2 if data is not None else 1, "left": NO_STREAM, "right": NO_STREAM, "child": NO_STREAM, "data": data}
            )
            if previous is None:
                first = identifier
            else:
                entries[previous]["right"] = identifier
            previous = identifier
            if children:
                entries[identifier]["child"] = add_siblings(children)
        return first

    entries[0]["child"] = add_siblings(top_level)

    # Small streams go to the mini stream, large ones to their own sector chain.
    mini_stream = bytearray()
    minifat: List[int] = []
    for entry in entries:
        data = entry["data"]
        if data is None:
            entry["start"], entry["size"] = 0, 0
            continue
        entry["size"] = len(data)
        if len(data) == 0:
            entry["start"] = END_OF_CHAIN
        elif len(data) < MINI_CUTOFF:
            first = len(minifat)
            count = (len(data) + MINI_SECTOR - 1) // MINI_SECTOR
            minifat.extend(list(range(first + 1, first + count)) + [END_OF_CHAIN])
            mini_stream += _pad(data, MINI_SECTOR)
            entry["start"] = first
        else:
            entry["start"] = None  # assigned once the sector layout is known

    directory_sectors = (len(entries) * 128 + SECTOR - 1) // SECTOR
    minifat_bytes = _pad(b"".join(struct.pack("<I", value) for value in minifat), SECTOR) if minifat else b""
    minifat_sectors = len(minifat_bytes) // SECTOR
    mini_container = _pad(bytes(mini_stream), SECTOR)
    mini_container_sectors = len(mini_container) // SECTOR

    sector_data: List[bytes] = []
    fat: List[int] = []

    def allocate(data: bytes) -> int:
        """Append ``data`` as a chain of sectors and return its first sector."""
        padded = _pad(data, SECTOR)
        first = len(sector_data)
        count = len(padded) // SECTOR
        for index in range(count):
            sector_data.append(padded[index * SECTOR : (index + 1) * SECTOR])
            fat.append(first + index + 1 if index < count - 1 else END_OF_CHAIN)
        return first

    directory_start = allocate(b"\x00" * (directory_sectors * SECTOR))  # filled in below
    minifat_start = allocate(minifat_bytes) if minifat_sectors else END_OF_CHAIN
    entries[0]["start"] = allocate(mini_container) if mini_container_sectors else END_OF_CHAIN
    entries[0]["size"] = len(mini_stream)
    for entry in entries[1:]:
        if entry["data"] is not None and entry["start"] is None:
            entry["start"] = allocate(entry["data"])

    directory = b"".join(
        _directory_entry(entry["name"], entry["kind"], entry["left"], entry["right"], entry["child"], entry["start"], entry["size"])
        for entry in entries
    )
    directory = _pad(directory, SECTOR)
    for index in range(directory_sectors):
        sector_data[directory_start + index] = directory[index * SECTOR : (index + 1) * SECTOR]

    # The FAT must also describe the sectors that hold the FAT itself.
    fat_sector_count = 1
    while fat_sector_count * (SECTOR // 4) < len(fat) + fat_sector_count:
        fat_sector_count += 1
    if fat_sector_count > 109:
        raise ValueError("test container too large for a header-only DIFAT")
    fat_first = len(sector_data)
    fat.extend([FAT_SECTOR] * fat_sector_count)
    fat.extend([FREE] * (fat_sector_count * (SECTOR // 4) - len(fat)))
    fat_bytes = b"".join(struct.pack("<I", value) for value in fat)
    for index in range(fat_sector_count):
        sector_data.append(fat_bytes[index * SECTOR : (index + 1) * SECTOR])

    header = bytearray(SECTOR)
    header[:8] = bytes.fromhex("D0CF11E0A1B11AE1")
    struct.pack_into("<HHHHH", header, 0x18, 0x3E, 3, 0xFFFE, 9, 6)
    struct.pack_into("<I", header, 0x28, 0)
    struct.pack_into(
        "<8I", header, 0x2C,
        fat_sector_count, directory_start, 0, MINI_CUTOFF,
        minifat_start, minifat_sectors, END_OF_CHAIN, 0,
    )
    difat = [fat_first + index for index in range(fat_sector_count)] + [FREE] * (109 - fat_sector_count)
    struct.pack_into("<109I", header, 0x4C, *difat)
    return bytes(header) + b"".join(sector_data)


# ------------------------------------------------------------------- libraries


def write_schlib(path: Path, symbols: Sequence[str]) -> Path:
    """A schematic library that names these symbols in its header, as Altium writes it."""
    fields = ["HEADER=Protel for Windows - Schematic Library Editor Binary File Version 5.0", f"COMPCOUNT={len(symbols)}"]
    for index, name in enumerate(symbols):
        fields += [f"LIBREF{index}={name}", f"COMPDESCR{index}=", f"PARTCOUNT{index}=2"]
    body = ("|" + "|".join(fields)).encode("cp1252") + b"\x00"
    streams = {"FileHeader": struct.pack("<I", len(body)) + body}
    for name in symbols:
        streams[f"{name[:31]}/Data"] = b""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(build_compound_file(streams))
    return path


def write_pcblib(path: Path, footprints: Sequence[str], unicode_marker: bool = False) -> Path:
    """A PCB library whose table of contents lists these footprints, as Altium writes it.

    With ``unicode_marker`` the table begins as Altium begins it when a name or a description
    holds a character outside the ANSI set.
    """
    lines = "".join(f"Name={name}|Pad Count=2|Height=0|Description=\r\n" for name in footprints)
    body = (b"|UNICODE=EXISTS" if unicode_marker else b"") + lines.encode("cp1252") + b"\x00"
    streams = {
        "FileHeader": b"PCB 6.0 Binary Library File",
        "Library/Header": struct.pack("<I", len(footprints)),
        "Library/ComponentParamsTOC/Header": struct.pack("<I", len(footprints)),
        "Library/ComponentParamsTOC/Data": struct.pack("<I", len(body)) + body,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(build_compound_file(streams))
    return path


# ------------------------------------------------------------------- schematic


def _properties(record: Dict[str, object]) -> bytes:
    text = "".join(f"|{key}={value}" for key, value in record.items())
    return text.encode("cp1252") + b"\x00"


class SheetBuilder:
    """Collect schematic records and write them as a .SchDoc."""

    def __init__(self, size_style: int = 0, snap_grid: int = 10, template: str = "A4_Temp.SchDot") -> None:
        self.records: List[Dict[str, object]] = []
        sheet = {
            "RECORD": 31, "FONTIDCOUNT": 2, "SIZE1": 10, "FONTNAME1": "Times New Roman",
            "SIZE2": 10, "FONTNAME2": "Arial", "SYSTEMFONT": 2, "SNAPGRIDON": "T", "SNAPGRIDSIZE": snap_grid,
            "VISIBLEGRIDON": "T", "VISIBLEGRIDSIZE": snap_grid, "BORDERON": "T", "AREACOLOR": 16317695,
        }
        if size_style:
            sheet["SHEETSTYLE"] = size_style
        if template:
            sheet["TEMPLATEFILENAME"] = "C:\\Templates\\" + template
        self.add(sheet)

    def add(self, record: Dict[str, object], owner: Optional[int] = None) -> int:
        record = dict(record)
        if owner is not None:
            record["OWNERINDEX"] = owner
        self.records.append(record)
        return len(self.records) - 1

    def title(self, **parameters: str) -> None:
        for name, value in parameters.items():
            self.add({"RECORD": 41, "NAME": name, "TEXT": value})

    def component(
        self,
        designator: str,
        lib_ref: str,
        library: str,
        comment: str,
        parameters: Optional[Dict[str, str]] = None,
        footprint: str = "",
        pins: Iterable[Tuple[str, str]] = (),
        unique_id: Optional[str] = None,
        part: int = 1,
        part_count: int = 1,
        description: str = "",
        design_item_id: Optional[str] = None,
        db_table: str = "",
    ) -> int:
        """A placed component. ``db_table`` marks it as placed from a database library, whose key is ``design_item_id``."""
        record = {
            "RECORD": 1, "LIBREFERENCE": lib_ref, "COMPONENTDESCRIPTION": description, "PARTCOUNT": part_count + 1,
            "CURRENTPARTID": part, "SOURCELIBRARYNAME": library, "UNIQUEID": unique_id or f"UID{designator}",
            "LOCATION.X": 100, "LOCATION.Y": 200, "DESIGNITEMID": design_item_id or lib_ref,
        }
        if db_table:
            record["DATABASETABLENAME"] = db_table
        index = self.add(record)
        self.add({"RECORD": 34, "NAME": "Designator", "TEXT": designator, "FONTID": 1}, index)
        self.add({"RECORD": 41, "NAME": "Comment", "TEXT": comment, "FONTID": 1}, index)
        for name, value in (parameters or {}).items():
            self.add({"RECORD": 41, "NAME": name, "TEXT": value, "ISHIDDEN": "T", "FONTID": 1}, index)
        for number, name in pins:
            self.add({"RECORD": 2, "DESIGNATOR": number, "NAME": name, "ELECTRICAL": 4, "OWNERPARTID": 1}, index)
        if footprint:
            models = self.add({"RECORD": 44}, index)
            self.add({"RECORD": 45, "MODELNAME": footprint, "MODELTYPE": "PCBLIB", "ISCURRENT": "T"}, models)
        return index

    def power_port(self, net: str, style: int, orientation: int) -> None:
        self.add({"RECORD": 17, "TEXT": net, "STYLE": style, "ORIENTATION": orientation, "FONTID": 1, "COLOR": 128, "SHOWNETNAME": "T"})

    def net_label(self, text: str) -> None:
        self.add({"RECORD": 25, "TEXT": text, "FONTID": 1, "COLOR": 128, "LOCATION.X": 10, "LOCATION.Y": 10})

    def port(self, name: str, harness: str = "") -> None:
        record = {"RECORD": 18, "NAME": name, "IOTYPE": 1, "FONTID": 1}
        if harness:
            record["HARNESSTYPE"] = harness
        self.add(record)

    def wire(self, count: int = 1) -> None:
        for _ in range(count):
            self.add({"RECORD": 27, "COLOR": 8388608, "LINEWIDTH": 1, "LOCATIONCOUNT": 2})

    def sheet_symbol(self, designator: str, file_name: str, entries: Iterable[str] = (), unique_id: str = "SYMUID") -> None:
        index = self.add({"RECORD": 15, "UNIQUEID": unique_id, "XSIZE": 100, "YSIZE": 60})
        self.add({"RECORD": 32, "TEXT": designator}, index)
        self.add({"RECORD": 33, "TEXT": file_name}, index)
        for entry in entries:
            self.add({"RECORD": 16, "NAME": entry, "IOTYPE": 1}, index)

    def stream(self) -> bytes:
        header = {"HEADER": "Protel for Windows - Schematic Capture Binary File Version 5.0", "WEIGHT": len(self.records)}
        chunks = []
        for record in [header] + self.records:
            payload = _properties(record)
            chunks.append(struct.pack("<H", len(payload)) + b"\x00\x00" + payload)
        return b"".join(chunks)

    def write(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(build_compound_file({"FileHeader": self.stream(), "Storage": b"|HEADER=Icon storage\x00"}))
        return path


# ------------------------------------------------------------------------- PCB


def _text_records(records: Iterable[Dict[str, object]], prefix: bytes = b"") -> bytes:
    chunks = []
    for record in records:
        payload = _properties(record)
        chunks.append(prefix + struct.pack("<I", len(payload)) + payload)
    return b"".join(chunks)


def _pascal(text: str) -> bytes:
    encoded = text.encode("cp1252")
    return bytes([len(encoded)]) + encoded


class BoardBuilder:
    """Collect board objects and write them as a .PcbDoc."""

    def __init__(self, width_mm: float = 50.0, height_mm: float = 30.0) -> None:
        self.origin_mil = 1000.0
        width = width_mm / 0.0254
        height = height_mm / 0.0254
        corners = [(0, 0), (width, 0), (width, height), (0, height), (0, 0)]
        self.board: Dict[str, object] = {"ORIGINX": f"{self.origin_mil}mil", "ORIGINY": f"{self.origin_mil}mil", "SNAPGRIDSIZE": "10000.000000"}
        for index, (x, y) in enumerate(corners):
            self.board[f"KIND{index}"] = 0
            self.board[f"VX{index}"] = f"{self.origin_mil + x:.4f}mil"
            self.board[f"VY{index}"] = f"{self.origin_mil + y:.4f}mil"
        self.stack_layers = 0
        self.components: List[Dict[str, object]] = []
        self.nets: List[str] = []
        self.rules: List[Dict[str, object]] = []
        self.classes: List[Dict[str, object]] = []
        self.polygons: List[Dict[str, object]] = []
        self.tracks: List[bytes] = []
        self.vias: List[bytes] = []
        self.pads: List[bytes] = []
        self.texts: List[bytes] = []
        self.regions: List[bytes] = []
        self.arcs: List[bytes] = []
        self.bodies: List[bytes] = []
        self.parameter_records: List[Dict[str, object]] = []
        self.models: List[Tuple[Dict[str, object], bytes]] = []

    def at(self, x_mm: float, y_mm: float) -> Tuple[int, int]:
        """A place given in millimetres from the board's origin, in the units of the file."""
        return (round(self.origin_mil * MIL) + mm(x_mm), round(self.origin_mil * MIL) + mm(y_mm))

    def stack_layer(self, name: str, copper_mil: Optional[float] = None, dielectric_mil: Optional[float] = None, material: str = "") -> None:
        prefix = f"V9_STACK_LAYER{self.stack_layers}_"
        self.board[prefix + "NAME"] = name
        if copper_mil is not None:
            self.board[prefix + "COPTHICK"] = f"{copper_mil}mil"
        if dielectric_mil is not None:
            self.board[prefix + "DIELHEIGHT"] = f"{dielectric_mil}mil"
            self.board[prefix + "DIELCONST"] = "4.500"
            self.board[prefix + "DIELMATERIAL"] = material
        self.stack_layers += 1

    def two_layer_stack(self) -> None:
        self.stack_layer("Top Overlay")
        self.stack_layer("Top Solder", dielectric_mil=0.4, material="Solder Resist")
        self.stack_layer("Top Layer", copper_mil=1.378)
        self.stack_layer("Dielectric 1", dielectric_mil=59.4, material="FR-4")
        self.stack_layer("Bottom Layer", copper_mil=1.378)
        self.stack_layer("Bottom Solder", dielectric_mil=0.4, material="Solder Resist")
        self.stack_layer("Bottom Overlay")

    def net(self, name: str) -> int:
        if name not in self.nets:
            self.nets.append(name)
        return self.nets.index(name)

    def component(self, designator: str, footprint: str, x_mm: float, y_mm: float, unique_id: str = "", rotation: float = 0.0,
                  layer: str = "TOP", lib_ref: str = "", source_designator: Optional[str] = None, part_id: str = "",
                  height_mil: Optional[float] = 40, library: str = "PCBlib.PcbLib") -> int:
        """``part_id``: the id of the part on the board (new when a part is placed anew); ``height_mil`` None: no height field."""
        record: Dict[str, object] = {
            "LAYER": layer, "X": f"{self.origin_mil + x_mm / 0.0254:.4f}mil", "Y": f"{self.origin_mil + y_mm / 0.0254:.4f}mil",
            "PATTERN": footprint, "ROTATION": f" {rotation:.14E}", "NAMEON": "TRUE", "COMMENTON": "FALSE",
            "SOURCEDESIGNATOR": designator if source_designator is None else source_designator,
            "SOURCEUNIQUEID": f"\\SYMUID\\{unique_id or 'UID' + designator}", "SOURCELIBREFERENCE": lib_ref,
            "SOURCEFOOTPRINTLIBRARY": library,
        }
        if height_mil is not None:
            record["HEIGHT"] = f"{height_mil:g}mil"
        if part_id:
            record["UNIQUEID"] = part_id
        self.components.append(record)
        index = len(self.components) - 1
        self.text(designator, component=index, designator=True)
        return index

    def rule(self, kind: str, name: Optional[str] = None, scope1: str = "All", scope2: str = "All", priority: int = 1, **values: str) -> None:
        record: Dict[str, object] = {
            "SELECTION": "FALSE", "RULEKIND": kind, "NAME": name or kind, "ENABLED": "TRUE", "PRIORITY": priority,
            "SCOPE1EXPRESSION": scope1, "SCOPE2EXPRESSION": scope2, "COMMENT": "",
        }
        record.update({key.replace("__", "."): value for key, value in values.items()})
        self.rules.append(record)

    def polygon(self, net: str, layer: str = "TOP", hatch: str = "Solid", remove_dead: bool = True) -> None:
        name = f"{net}_L01_P001"
        self.polygons.append(
            {
                "LAYER": layer, "POLYGONTYPE": "Polygon", "HATCHSTYLE": hatch, "REMOVEDEAD": "TRUE" if remove_dead else "FALSE",
                "NAME": ",".join(str(ord(character)) for character in name), "NET": self.net(net), "SHELVED": "FALSE",
                "TRACKWIDTH": "8mil", "GRIDSIZE": "20mil",
            }
        )

    def track(self, net: str, width_mm: float, length_mm: float, layer: int = 1, component: int = 0xFFFF, polygon: int = 0xFFFF, keepout: bool = False,
              start: Optional[Tuple[float, float]] = None, end: Optional[Tuple[float, float]] = None) -> None:
        """Without ``start`` the track lies along x from the zero of the file; with it, from ``start`` to ``end``
        (or ``length_mm`` along x), in millimetres from the board's origin."""
        body = bytearray(49)
        body[0] = layer
        body[2] = 2 if keepout else 0
        net_index = self.net(net) if net else 0xFFFF
        struct.pack_into("<HHH", body, 3, net_index, polygon, component)
        struct.pack_into("<I", body, 9, 0xFFFFFFFF)
        if start is None:
            ends = (0, 0, mm(length_mm), 0)
        else:
            ends = self.at(*start) + self.at(*(end if end is not None else (start[0] + length_mm, start[1])))
        struct.pack_into("<5i", body, 13, *ends, mm(width_mm))
        self.tracks.append(bytes([4]) + struct.pack("<I", len(body)) + bytes(body))

    def via(self, net: str, diameter_mm: float, hole_mm: float, tented: bool = False, at: Optional[Tuple[float, float]] = None) -> None:
        body = bytearray(40)
        body[1] = 0x60 if tented else 0
        struct.pack_into("<H", body, 3, self.net(net))
        place = self.at(*at) if at is not None else (0, 0)
        struct.pack_into("<4i", body, 13, place[0], place[1], mm(diameter_mm), mm(hole_mm))
        body[29] = 1
        body[30] = 32
        self.vias.append(bytes([3]) + struct.pack("<I", len(body)) + bytes(body))

    def pad(self, component: int, name: str, net: str, hole_mm: float = 0.0, at: Optional[Tuple[float, float]] = None,
            size_mm: Tuple[float, float] = (1.0, 1.0), rotation: float = 0.0, mask_mm: Optional[float] = None, shape: int = 0) -> None:
        """``at``: the place in millimetres from the board's origin (without it: the zero of the file);
        ``mask_mm``: a mask opening set by hand."""
        geometry = bytearray(110)
        geometry[0] = 74 if hole_mm else 1
        net_index = self.net(net) if net else 0xFFFF
        struct.pack_into("<H", geometry, 3, net_index)
        struct.pack_into("<H", geometry, 7, component)
        place = self.at(*at) if at is not None else (0, 0)
        width, height = mm(size_mm[0]), mm(size_mm[1])
        struct.pack_into("<9i", geometry, 13, place[0], place[1], width, height, width, height, width, height, mm(hole_mm))
        geometry[49] = geometry[50] = geometry[51] = shape
        struct.pack_into("<d", geometry, 52, rotation)
        if mask_mm is not None:
            struct.pack_into("<i", geometry, 90, mm(mask_mm))
            geometry[102] = 2
        blocks = [_pascal(name), b"\x00", b"|&|0\x00", b"\x00", bytes(geometry), b""]
        self.pads.append(bytes([2]) + b"".join(struct.pack("<I", len(block)) + block for block in blocks))

    def arc(self, layer: int, centre: Tuple[float, float], radius_mm: float, width_mm: float = 0.2, component: int = 0xFFFF) -> None:
        """A full circle with its centre in millimetres from the board's origin."""
        body = bytearray(56)
        body[0] = layer
        struct.pack_into("<HHH", body, 3, 0xFFFF, 0xFFFF, component)
        struct.pack_into("<3i", body, 13, *self.at(*centre), mm(radius_mm))
        struct.pack_into("<2d", body, 25, 0.0, 360.0)
        struct.pack_into("<i", body, 41, mm(width_mm))
        self.arcs.append(bytes([1]) + struct.pack("<I", len(body)) + bytes(body))

    def region(self, layer: int, corners: Sequence[Tuple[float, float]], component: int = 0xFFFF, polygon: int = 0xFFFF, name: str = "") -> None:
        """A region with its corners in millimetres from the board's origin; ``polygon``: the pour that made it."""
        properties = _properties({"V7_LAYER": "TOP", "NAME": name or " ", "KIND": 0})
        head = bytearray(18)
        head[0] = layer
        struct.pack_into("<HHH", head, 3, 0xFFFF, polygon, component)
        points = b"".join(struct.pack("<2d", *(float(value) for value in self.at(x, y))) for x, y in corners)
        block = bytes(head) + struct.pack("<I", len(properties)) + properties + struct.pack("<I", len(corners)) + points
        self.regions.append(bytes([11]) + struct.pack("<I", len(block)) + block)

    def body(self, component: int, model: str = "part.step", checksum: str = "1", embedded: bool = True, model_id: str = "{MODEL-1}") -> None:
        """The 3D body of a part."""
        properties = _properties({"V7_LAYER": "MECHANICAL13", "NAME": " ", "MODELID": model_id, "MODEL.CHECKSUM": checksum,
                                  "MODEL.EMBED": "TRUE" if embedded else "FALSE", "MODEL.NAME": model, "MODEL.2D.X": "0mil", "MODEL.2D.Y": "0mil"})
        head = bytearray(18)
        head[0] = 69
        struct.pack_into("<HHH", head, 3, 0xFFFF, 0xFFFF, component)
        block = bytes(head) + struct.pack("<I", len(properties)) + properties + struct.pack("<I", 0)
        self.bodies.append(bytes([12]) + struct.pack("<I", len(block)) + block)

    def parameters(self, part_id: str, component: int, values: Dict[str, str], variant: str = "") -> None:
        """The parameters of the part with this id: its own (as a transfer writes them), or those of a variant's set."""
        for kind in ("Footprint", "System"):
            self.parameter_records.append({"PRIMITIVEID": part_id, "ID": f"Component#{component}", "APPURTENANCE": kind, "VARIANTGUID": kind + variant, "COUNT": 0})
        self.parameter_records.append({"PRIMITIVEID": part_id, "ID": f"Component#{component}", "VARIANTGUID": variant, "COUNT": len(values)})
        for name, value in values.items():
            record: Dict[str, object] = {"NAME": name, "VALUE": value}
            if not variant:
                record["ISIMPORTED"] = "TRUE"
            self.parameter_records.append(record)

    def component_class(self, name: str, members: Sequence[str]) -> None:
        record: Dict[str, object] = {"NAME": name, "KIND": 1}
        record.update({f"M{index}": member for index, member in enumerate(members)})
        self.classes.append(record)

    def model(self, model_id: str, name: str, data: bytes) -> None:
        """An embedded 3D model: a row of the table and its numbered stream."""
        self.models.append(({"EMBED": "TRUE", "ID": model_id, "CHECKSUM": str(len(data)), "NAME": name}, data))

    def text(self, content: str, component: int = 0xFFFF, designator: bool = False, height_mm: float = 0.762, stroke_mm: float = 0.127, layer: int = 33) -> None:
        block = bytearray(252)
        block[0] = layer
        struct.pack_into("<H", block, 7, component)
        struct.pack_into("<i", block, 21, mm(height_mm))
        struct.pack_into("<i", block, 36, mm(stroke_mm))
        block[41] = 1 if designator else 0
        encoded = _pascal(content)
        self.texts.append(bytes([5]) + struct.pack("<I", len(block)) + bytes(block) + struct.pack("<I", len(encoded)) + encoded)

    def write(self, path: Path) -> Path:
        streams = {
            "FileHeader": b"\x00" * 16,
            "Board6/Data": _text_records([self.board]),
            "Components6/Data": _text_records(self.components),
            "Nets6/Data": _text_records({"NAME": name} for name in self.nets),
            "Rules6/Data": _text_records(self.rules, prefix=b"\x3e\x00"),
            "Classes6/Data": _text_records(self.classes),
            "Polygons6/Data": _text_records(self.polygons),
            "Tracks6/Data": b"".join(self.tracks),
            "Vias6/Data": b"".join(self.vias),
            "Pads6/Data": b"".join(self.pads),
            "Texts6/Data": b"".join(self.texts),
        }
        if self.regions:
            streams["Regions6/Data"] = b"".join(self.regions)
        if self.arcs:
            streams["Arcs6/Data"] = b"".join(self.arcs)
        if self.bodies:
            streams["ComponentBodies6/Data"] = b"".join(self.bodies)
        if self.parameter_records:
            streams["PrimitiveParameters/Data"] = _text_records(self.parameter_records)
        if self.models:
            streams["Models/Header"] = struct.pack("<I", len(self.models))
            streams["Models/Data"] = _text_records(record for record, _data in self.models)
            for index, (_record, data) in enumerate(self.models):
                streams[f"Models/{index}"] = data
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(build_compound_file(streams))
        return path


class LibraryBuilder:
    """Footprints with what they hold, written as a .PcbLib: one storage for each, as Altium writes them.

    Places are millimetres in the footprint's own frame. ``footprint`` starts one; the calls after it fill it.
    """

    def __init__(self) -> None:
        self.footprints: Dict[str, dict] = {}
        self.models: List[Tuple[Dict[str, object], bytes]] = []
        self.current: dict = {}

    def footprint(self, name: str, height_mil: float = 0.0, description: str = "") -> "LibraryBuilder":
        self.current = {"height": height_mil, "description": description, "records": [], "pads": 0}
        self.footprints[name] = self.current
        return self

    def _add(self, kind: int, *blocks: bytes) -> "LibraryBuilder":
        self.current["records"].append(bytes([kind]) + b"".join(struct.pack("<I", len(block)) + block for block in blocks))
        return self

    def pad(self, name: str, x_mm: float, y_mm: float, size_mm: Tuple[float, float] = (1.0, 1.0), hole_mm: float = 0.0, rotation: float = 0.0,
            mask_mm: Optional[float] = None, cache_state: int = 1) -> "LibraryBuilder":
        """``mask_mm``: a mask opening set by hand; ``cache_state``: what Altium notes of a mask that follows the rule
        (0 or 1: it rewrites this byte in footprints that were not edited)."""
        geometry = bytearray(142)
        geometry[0] = 74 if hole_mm else 1
        struct.pack_into("<HHH", geometry, 3, 0xFFFF, 0xFFFF, 0xFFFF)
        width, height = mm(size_mm[0]), mm(size_mm[1])
        struct.pack_into("<9i", geometry, 13, mm(x_mm), mm(y_mm), width, height, width, height, width, height, mm(hole_mm))
        geometry[49] = geometry[50] = geometry[51] = 2
        struct.pack_into("<d", geometry, 52, rotation)
        geometry[60] = 1
        geometry[101] = cache_state
        geometry[102] = cache_state
        if mask_mm is not None:
            struct.pack_into("<i", geometry, 90, mm(mask_mm))
            geometry[102] = 2
        self.current["pads"] += 1
        return self._add(2, _pascal(name), b"\x00", b"|&|0\x00", b"\x00", bytes(geometry), b"")

    def line(self, layer: int, start: Tuple[float, float], end: Tuple[float, float], width_mm: float = 0.2) -> "LibraryBuilder":
        body = bytearray(49)
        body[0] = layer
        struct.pack_into("<HHH", body, 3, 0xFFFF, 0xFFFF, 0xFFFF)
        struct.pack_into("<5i", body, 13, mm(start[0]), mm(start[1]), mm(end[0]), mm(end[1]), mm(width_mm))
        return self._add(4, bytes(body))

    def arc(self, layer: int, centre: Tuple[float, float], radius_mm: float, width_mm: float = 0.2) -> "LibraryBuilder":
        body = bytearray(56)
        body[0] = layer
        struct.pack_into("<3i", body, 13, mm(centre[0]), mm(centre[1]), mm(radius_mm))
        struct.pack_into("<2d", body, 25, 0.0, 360.0)
        struct.pack_into("<i", body, 41, mm(width_mm))
        return self._add(1, bytes(body))

    def fill(self, layer: int, first: Tuple[float, float], second: Tuple[float, float]) -> "LibraryBuilder":
        body = bytearray(46)
        body[0] = layer
        struct.pack_into("<4i", body, 13, mm(first[0]), mm(first[1]), mm(second[0]), mm(second[1]))
        return self._add(6, bytes(body))

    def region(self, layer: int, corners: Sequence[Tuple[float, float]]) -> "LibraryBuilder":
        properties = _properties({"V7_LAYER": "TOPOVERLAY", "NAME": " ", "KIND": 0})
        head = bytearray(18)
        head[0] = layer
        points = b"".join(struct.pack("<2d", float(mm(x)), float(mm(y))) for x, y in corners)
        return self._add(11, bytes(head) + struct.pack("<I", len(properties)) + properties + struct.pack("<I", len(corners)) + points)

    def body(self, model: str = "", model_id: str = "{BODY-1}", checksum: str = "1", embedded: bool = False, overall_mil: float = 40) -> "LibraryBuilder":
        """A 3D body: an embedded model, or (``embedded`` False) an extruded one, whose id and checksum Altium
        writes anew with every save."""
        properties = _properties({"V7_LAYER": "MECHANICAL13", "NAME": " ", "STANDOFFHEIGHT": "0mil", "OVERALLHEIGHT": f"{overall_mil:g}mil",
                                  "MODELID": model_id, "MODEL.CHECKSUM": checksum, "MODEL.EMBED": "TRUE" if embedded else "FALSE", "MODEL.NAME": model})
        head = bytearray(18)
        head[0] = 69
        return self._add(12, bytes(head) + struct.pack("<I", len(properties)) + properties + struct.pack("<I", 0))

    def model(self, model_id: str, name: str, data: bytes) -> "LibraryBuilder":
        self.models.append(({"EMBED": "TRUE", "ID": model_id, "CHECKSUM": str(len(data)), "NAME": name}, data))
        return self

    def write(self, path: Path) -> Path:
        lines = "".join(
            f"Name={name}|Pad Count={footprint['pads']}|Height={footprint['height']:g}|Description={footprint['description']}\r\n"
            for name, footprint in self.footprints.items()
        )
        contents = lines.encode("cp1252") + b"\x00"
        streams = {
            "FileHeader": b"PCB 6.0 Binary Library File",
            "Library/Header": struct.pack("<I", len(self.footprints)),
            "Library/ComponentParamsTOC/Header": struct.pack("<I", len(self.footprints)),
            "Library/ComponentParamsTOC/Data": struct.pack("<I", len(contents)) + contents,
        }
        if self.models:
            streams["Library/Models/Header"] = struct.pack("<I", len(self.models))
            streams["Library/Models/Data"] = _text_records(record for record, _data in self.models)
            for index, (_record, data) in enumerate(self.models):
                streams[f"Library/Models/{index}"] = data
        for name, footprint in self.footprints.items():
            storage = name[:31].replace("/", "_")
            streams[f"{storage}/Parameters"] = _text_records(
                [{"PATTERN": name, "HEIGHT": f"{footprint['height']:g}mil", "DESCRIPTION": footprint["description"], "ITEMGUID": "", "REVISIONGUID": ""}]
            )
            header = _pascal(name)
            streams[f"{storage}/Data"] = struct.pack("<I", len(header)) + header + b"".join(footprint["records"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(build_compound_file(streams))
        return path


# ----------------------------------------------------------------------- project


def write_project_file(path: Path, documents: Iterable[str], hierarchy_mode: int = 0) -> Path:
    lines = ["[Design]", "Version=1.0", f"HierarchyMode={hierarchy_mode}", "AllowPortNetNames=0", "AllowSheetEntryNetNames=1", ""]
    for index, document in enumerate(documents, start=1):
        lines += [f"[Document{index}]", f"DocumentPath={document}", "ClassGenCCAutoEnabled=1", "ClassGenCCAutoRoomEnabled=0", ""]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def make_project(
    root: Path,
    name: str = "Demo",
    snap_grid: int = 10,
    resistor_comment: str = "=Value+Tolerance",
    ground_style: int = 4,
    with_board: bool = True,
    schematic_folder: str = "Schematics",
) -> Path:
    """Write a small but complete project: block diagram, power sheet, board.

    The power sheet holds a buck regulator U1 with its feedback divider R1/R2,
    bootstrap capacitor C1, inductor L1 and input capacitor C2.
    """
    folder = root / name
    top = SheetBuilder(size_style=1, snap_grid=snap_grid, template="A3_Temp.SchDot")
    top.sheet_symbol(f"U_{name}_Power", f"{name}_Power.SchDoc", entries=["PWR_EN"])
    top.write(folder / schematic_folder / f"{name}_BlockDiagram.SchDoc")

    sheet = SheetBuilder(snap_grid=snap_grid)
    sheet.title(Title="*", Revision="1.0", Organization="ORGANIZATION")
    sheet.component(
        "U1", "TPS5430", "Regulator.SchLib", "TPS5430DDA", {"Type": "SMD", "Package": "HSOP8"}, "HSOP8",
        pins=[("1", "BOOT"), ("4", "VSENSE"), ("6", "GND"), ("7", "VIN"), ("8", "PH")], description="IC REG BUCK ADJUSTABLE 3A",
    )
    resistor = {"Value": "10K", "Tolerance": "[1%]", "Type": "SMD", "Package": "0805"}
    sheet.component("R1", "Resistor SMD", "Resistor.SchLib", resistor_comment, resistor, "0805_R", pins=[("1", "1"), ("2", "2")])
    sheet.component("R2", "Resistor SMD", "Resistor.SchLib", resistor_comment, dict(resistor, Value="5.9K"), "0805_R", pins=[("1", "1"), ("2", "2")])
    capacitor = {"Value": "10nF", "Rating": "[50V]", "Type": "SMD", "Package": "0805"}
    sheet.component("C1", "Capacitor SMD", "Capacitor.SchLib", "=Value+Rating", capacitor, "0805_C", pins=[("1", "1"), ("2", "2")])
    sheet.component("C2", "Capacitor SMD", "Capacitor.SchLib", "=Value+Rating", dict(capacitor, Value="10uF"), "0805_C", pins=[("1", "1"), ("2", "2")])
    sheet.component("L1", "Inductor SMD", "Inductor.SchLib", "22uH", {"Type": "SMD", "Package": "CDRH127"}, "CDRH127", pins=[("1", "1"), ("2", "2")])
    for _ in range(3):
        sheet.power_port("GND", ground_style, 3)
    sheet.power_port("+5V", 2, 1)
    sheet.power_port("+3.3V", 2, 1)
    sheet.net_label("USB_D_P")
    sheet.net_label("USB_D_N")
    sheet.net_label("PWR_EN")
    sheet.port("PWR_EN")
    sheet.wire(12)
    sheet.write(folder / schematic_folder / f"{name}_Power.SchDoc")

    documents = [f"{schematic_folder}\\{name}_BlockDiagram.SchDoc", f"{schematic_folder}\\{name}_Power.SchDoc"]
    if with_board:
        board = BoardBuilder()
        board.two_layer_stack()
        board.rule("Clearance", GAP="10mil")
        board.rule("Width", MINLIMIT="10mil", PREFEREDWIDTH="19.685mil", MAXLIMIT="196.8504mil")
        board.rule("Width", name="Width_Power", scope1="InNetClass('Power')", priority=1, MINLIMIT="39.37mil", PREFEREDWIDTH="39.37mil", MAXLIMIT="78.74mil")
        board.rule("RoutingVias", WIDTH="35.4331mil", HOLEWIDTH="19.685mil", MINWIDTH="35.4331mil", MINHOLEWIDTH="19.685mil")
        board.rule("PolygonConnect", SMDPAD__CONNECTSTYLE="Relief", SMDPAD__RELIEFCONDUCTORWIDTH="19.685mil")
        positions = {"U1": (10, 10), "R1": (14, 10), "R2": (14, 12), "C1": (8, 12), "C2": (12, 7), "L1": (18, 10)}
        footprints = {"U1": "HSOP8", "R1": "0805_R", "R2": "0805_R", "C1": "0805_C", "C2": "0805_C", "L1": "CDRH127"}
        index = {designator: board.component(designator, footprints[designator], *positions[designator]) for designator in positions}
        for pad, net in (("1", "NetC1_1"), ("4", "NetR1_1"), ("6", "GND"), ("7", "+5V"), ("8", "NetC1_2")):
            board.pad(index["U1"], pad, net)
        for designator, nets in {
            "R1": ("NetR1_1", "+3.3V"), "R2": ("NetR1_1", "GND"), "C1": ("NetC1_1", "NetC1_2"),
            "C2": ("+5V", "GND"), "L1": ("NetC1_2", "+3.3V"),
        }.items():
            board.pad(index[designator], "1", nets[0])
            board.pad(index[designator], "2", nets[1])
        fiducial = board.component("FID1", "Fiducial 1mm", 2, 2, unique_id="NOSCH")
        board.pad(fiducial, "1", "")
        board.track("NetR1_1", 0.5, 20)
        board.track("NetC1_2", 0.5, 10)
        board.track("+5V", 1.0, 30)
        board.track("GND", 1.0, 15)
        board.track("NetC1_1", 0.254, 5)
        board.track("", 0.2, 99, layer=33)  # silkscreen line: not copper
        board.track("GND", 0.3, 99, component=index["U1"])  # footprint copper: not routing
        board.track("GND", 0.3, 99, keepout=True)
        for _ in range(4):
            board.via("GND", 0.9, 0.5)
        board.via("+5V", 1.0, 0.5)
        board.polygon("GND", "TOP")
        board.polygon("GND", "BOTTOM")
        board.text("REV A", height_mm=1.5)
        board.write(folder / "Layout" / f"{name}.PcbDoc")
        documents.append(f"Layout\\{name}.PcbDoc")

    for output_job in ("Assembly.OutJob", "Fabrication.OutJob"):
        (folder / output_job).write_text("[OutputJobFile]\n", encoding="utf-8")
        documents.append(output_job)
    return write_project_file(folder / f"{name}.PrjPcb", documents)


# -------------------------------------------------------------------------- xlsx


def _column_letters(index: int) -> str:
    letters = ""
    index += 1
    while index:
        index, remainder = divmod(index - 1, 26)
        letters = chr(ord("A") + remainder) + letters
    return letters


def write_xlsx(path: Path, sheets: Dict[str, List[List[object]]]) -> Path:
    """Write a minimal workbook: strings are shared strings, numbers are numeric cells."""
    shared: List[str] = []
    shared_index: Dict[str, int] = {}
    sheet_xml = {}
    for sheet_number, (name, rows) in enumerate(sheets.items(), start=1):
        lines = ['<?xml version="1.0" encoding="UTF-8"?>', '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>']
        for row_number, row in enumerate(rows, start=1):
            cells = []
            for column, value in enumerate(row):
                if value is None or value == "":
                    continue
                reference = f"{_column_letters(column)}{row_number}"
                if isinstance(value, (int, float)):
                    cells.append(f'<c r="{reference}"><v>{value!r}</v></c>')
                else:
                    if value not in shared_index:
                        shared_index[value] = len(shared)
                        shared.append(value)
                    cells.append(f'<c r="{reference}" t="s"><v>{shared_index[value]}</v></c>')
            lines.append(f'<row r="{row_number}">{"".join(cells)}</row>')
        lines.append("</sheetData></worksheet>")
        sheet_xml[sheet_number] = (name, "".join(lines))

    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    relationships = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    workbook = (
        f'<?xml version="1.0" encoding="UTF-8"?><workbook xmlns="{main}" xmlns:r="{relationships}"><sheets>'
        + "".join(f'<sheet name="{escape(name)}" sheetId="{number}" r:id="rId{number}"/>' for number, (name, _) in sheet_xml.items())
        + "</sheets></workbook>"
    )
    workbook_rels = (
        '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + "".join(
            f'<Relationship Id="rId{number}" Type="{relationships}/worksheet" Target="worksheets/sheet{number}.xml"/>'
            for number in sheet_xml
        )
        + "</Relationships>"
    )
    strings = (
        f'<?xml version="1.0" encoding="UTF-8"?><sst xmlns="{main}">'
        + "".join(f"<si><t>{escape(value)}</t></si>" for value in shared)
        + "</sst>"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        archive.writestr("xl/workbook.xml", workbook)
        archive.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        archive.writestr("xl/sharedStrings.xml", strings)
        for number, (_, xml) in sheet_xml.items():
            archive.writestr(f"xl/worksheets/sheet{number}.xml", xml)
    return path
