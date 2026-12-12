"""Footprints of a PCB library (.PcbLib), read from the saved file, in millimetres.

A footprint is one storage of the library: ``Parameters`` holds its name, height and description, ``Data`` its
pads, lines, arcs, fills, texts, regions and 3D bodies, each laid out as the board file lays out the same object.
The name of a storage is cut at 31 characters and cannot hold a slash, so a footprint is found by the name in its
``Parameters``.

* ``names(path)``, ``heights(path)``: what the library holds, and the height each footprint gives its part
  (0.0: none set; a part placed from it has no height on the board either).
* ``read(path, name)``: one ``Footprint``.
* ``changes(before, after)``: what differs between two saves of a library, judged by what the footprints hold.
  The bytes are no measure: when Altium saves one edited footprint it also writes new ids for the extruded bodies
  of others, another order of the embedded models, other bytes behind a font name and another cache state of pads.
* ``placed_differences(board, designator, footprint)``: where a part on a board differs from this footprint, that
  is what an update from the library would change beside the fields of the part.
* ``review_placed(board_path, library_folder)``: every part of a board against the footprint of its library.
"""

from __future__ import annotations

import hashlib
import math
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

from ..cfb import CompoundFile
from ..geom2d import rectangle
from . import pcbgeom
from .pcbdoc import _pascal_string, read_property_records
from .records import clean_text, dimension_to_mm

UNITS_PER_MM = 10000.0 / 0.0254
RECORD_ARC = 1
RECORD_PAD = 2
RECORD_VIA = 3
RECORD_TRACK = 4
RECORD_TEXT = 5
RECORD_FILL = 6
RECORD_REGION = 11
RECORD_BODY = 12
_BLOCKS = {RECORD_ARC: 1, RECORD_PAD: 6, RECORD_VIA: 1, RECORD_TRACK: 1, RECORD_TEXT: 2, RECORD_FILL: 1, RECORD_REGION: 1, RECORD_BODY: 1}
KINDS = ("pads", "tracks", "arcs", "fills", "texts", "regions", "bodies")
MASK_MANUAL = 2


@dataclass
class Footprint:
    """One footprint in its own frame: millimetres from its origin, degrees counter-clockwise."""

    name: str
    storage: str
    height: float = 0.0
    description: str = ""
    pads: List[dict] = field(default_factory=list)
    tracks: List[dict] = field(default_factory=list)
    arcs: List[dict] = field(default_factory=list)
    fills: List[dict] = field(default_factory=list)
    texts: List[dict] = field(default_factory=list)
    regions: List[dict] = field(default_factory=list)
    bodies: List[dict] = field(default_factory=list)
    unread: List[str] = field(default_factory=list)

    def contents(self) -> Dict[str, list]:
        """What the footprint holds, in an order and a rounding that two saves of the same footprint share.

        Ids are left out: the id and checksum of an extruded body are written anew with every save.
        """
        return {
            "pads": sorted(
                (pad["name"], pad["layer"], pad["x"], pad["y"], pad["size"], pad["size_bottom"], pad["hole"], pad["shape"], pad["rotation"],
                 pad["plated"], pad["mask_expansion"], pad["mask_manual"], pad["paste_expansion"], pad["paste_manual"])
                for pad in self.pads
            ),
            "tracks": sorted((track["layer"],) + tuple(sorted([track["start"], track["end"]])) + (track["width"],) for track in self.tracks),
            "arcs": sorted((arc["layer"], arc["centre"], arc["radius"], arc["start_angle"], arc["end_angle"], arc["width"]) for arc in self.arcs),
            "fills": sorted((fill["layer"], tuple(sorted(fill["corners"]))) for fill in self.fills),
            "texts": sorted((text["layer"], text["content"], text["x"], text["y"], text["height"], text["rotation"]) for text in self.texts),
            "regions": sorted((region["layer"], region["keepout"], tuple(sorted(region["outline"])), region["holes"]) for region in self.regions),
            "bodies": sorted(
                (body["layer"], body["model"], body["checksum"] if body["embedded"] else "", body["embedded"], body["standoff"], body["overall"],
                 body["rotation"], body["offset"], tuple(sorted(body["outline"])))
                for body in self.bodies
            ),
        }


class _Library:
    """One library file, opened once."""

    def __init__(self, path) -> None:
        self.path = Path(path)
        self.document = CompoundFile(self.path)
        self.storages: Dict[str, str] = {}
        self.fields: Dict[str, Dict[str, str]] = {}
        for stream in self.document.names():
            storage, _, leaf = stream.partition("/")
            if leaf != "Parameters" or storage == "Library":
                continue
            records = read_property_records(self.document.read(stream))
            if not records:
                continue
            name = clean_text(records[0].get("PATTERN")) or storage
            self.storages[name] = storage
            self.fields[name] = records[0]

    def height(self, name: str) -> float:
        return dimension_to_mm(self.fields[name].get("HEIGHT")) or 0.0

    def read(self, name: str) -> Footprint:
        if name not in self.storages:
            raise KeyError(f"{self.path.name} holds no footprint named {name}")
        storage = self.storages[name]
        footprint = Footprint(name=name, storage=storage, height=self.height(name), description=clean_text(self.fields[name].get("DESCRIPTION")))
        _read_data(self.document.read_or_empty(f"{storage}/Data"), footprint)
        return footprint

    def models(self) -> Dict[str, Tuple[str, str]]:
        """Embedded 3D models by their id: ``(file name, digest of the stored bytes)``."""
        found = {}
        for index, record in enumerate(read_property_records(self.document.read_or_empty("Library/Models/Data"))):
            stream = f"Library/Models/{index}"
            digest = hashlib.sha256(self.document.read(stream)).hexdigest() if self.document.exists(stream) else ""
            found[record.get("ID", str(index))] = (clean_text(record.get("NAME")), digest)
        return found


def _mm(value: int) -> float:
    return round(value / UNITS_PER_MM, 4)


def _point(x: float, y: float) -> Tuple[float, float]:
    return (round(x / UNITS_PER_MM, 4), round(y / UNITS_PER_MM, 4))


def _properties(block: bytes) -> Tuple[Dict[str, str], int]:
    """The text properties a region or a body begins with, and where its outline starts."""
    return pcbgeom._region_properties(block)


def _outlines(block: bytes, position: int, count: int) -> List[List[Tuple[float, float]]]:
    outlines = []
    for _ in range(count):
        if position + 4 > len(block):
            break
        points = struct.unpack_from("<I", block, position)[0]
        position += 4
        if position + 16 * points > len(block):
            break
        outlines.append([_point(*struct.unpack_from("<2d", block, position + 16 * index)) for index in range(points)])
        position += 16 * points
    return outlines


def _read_data(data: bytes, footprint: Footprint) -> None:
    if len(data) < 4:
        return
    offset = 4 + struct.unpack_from("<I", data, 0)[0]
    while offset < len(data):
        kind = data[offset]
        offset += 1
        if kind not in _BLOCKS:
            footprint.unread.append(f"record type {kind} at byte {offset - 1}: the rest of the footprint was not read")
            return
        blocks = []
        for _ in range(_BLOCKS[kind]):
            if offset + 4 > len(data):
                footprint.unread.append(f"record type {kind} is cut short at byte {offset}")
                return
            size = struct.unpack_from("<I", data, offset)[0]
            offset += 4
            blocks.append(data[offset : offset + size])
            offset += size
        body = blocks[0]
        if kind == RECORD_PAD:
            geometry = blocks[4]
            if len(geometry) < 61:
                continue
            x, y, top_x, top_y, _mid_x, _mid_y, bottom_x, bottom_y, hole = struct.unpack_from("<9i", geometry, 13)
            pad = {
                "name": _pascal_string(blocks[0]), "layer": geometry[0], "x": _mm(x), "y": _mm(y), "size": (_mm(top_x), _mm(top_y)),
                "size_bottom": (_mm(bottom_x), _mm(bottom_y)), "hole": _mm(hole), "shape": geometry[49],
                "rotation": round(struct.unpack_from("<d", geometry, 52)[0] % 360.0, 3), "plated": bool(geometry[60]),
                "mask_expansion": 0.0, "mask_manual": False, "paste_expansion": 0.0, "paste_manual": False,
            }
            if len(geometry) >= 103:
                pad["paste_expansion"] = _mm(struct.unpack_from("<i", geometry, 86)[0])
                pad["mask_expansion"] = _mm(struct.unpack_from("<i", geometry, 90)[0])
                pad["paste_manual"] = geometry[101] == MASK_MANUAL
                pad["mask_manual"] = geometry[102] == MASK_MANUAL
            footprint.pads.append(pad)
        elif kind == RECORD_TRACK and len(body) >= 33:
            x1, y1, x2, y2, width = struct.unpack_from("<5i", body, 13)
            footprint.tracks.append({"layer": body[0], "start": (_mm(x1), _mm(y1)), "end": (_mm(x2), _mm(y2)), "width": _mm(width), "keepout": body[2] == 2})
        elif kind == RECORD_ARC and len(body) >= 45:
            x, y, radius = struct.unpack_from("<3i", body, 13)
            start_angle, end_angle = struct.unpack_from("<2d", body, 25)
            footprint.arcs.append({"layer": body[0], "centre": (_mm(x), _mm(y)), "radius": _mm(radius), "start_angle": round(start_angle % 360.0, 3),
                                   "end_angle": round(end_angle % 360.0, 3), "width": _mm(struct.unpack_from("<i", body, 41)[0])})
        elif kind == RECORD_FILL and len(body) >= 37:
            x1, y1, x2, y2 = (_mm(value) for value in struct.unpack_from("<4i", body, 13))
            centre = ((x1 + x2) / 2.0, (y1 + y2) / 2.0)
            corners = rectangle(centre, abs(x2 - x1), abs(y2 - y1), struct.unpack_from("<d", body, 29)[0])
            footprint.fills.append({"layer": body[0], "corners": [(round(x, 4), round(y, 4)) for x, y in corners]})
        elif kind == RECORD_TEXT and len(body) >= 44:
            x, y, height = struct.unpack_from("<3i", body, 13)
            footprint.texts.append({"layer": body[0], "content": _pascal_string(blocks[1]), "x": _mm(x), "y": _mm(y), "height": _mm(height),
                                    "rotation": round(struct.unpack_from("<d", body, 27)[0] % 360.0, 3)})
        elif kind in (RECORD_REGION, RECORD_BODY) and len(body) >= 22:
            properties, position = _properties(body)
            if kind == RECORD_REGION:
                outlines = _outlines(body, position, struct.unpack_from("<H", body, 14)[0] + 1)
                footprint.regions.append({"layer": body[0], "keepout": body[2] == 2, "name": properties.get("NAME", "").strip(),
                                          "outline": outlines[0] if outlines else [], "holes": len(outlines) - 1 if outlines else 0})
            else:
                outlines = _outlines(body, position, 1)
                footprint.bodies.append({
                    "layer": body[0], "model": properties.get("MODEL.NAME", ""), "id": properties.get("MODELID", ""),
                    "checksum": properties.get("MODEL.CHECKSUM", ""), "embedded": properties.get("MODEL.EMBED", "").upper() == "TRUE",
                    "standoff": dimension_to_mm(properties.get("STANDOFFHEIGHT")) or 0.0, "overall": dimension_to_mm(properties.get("OVERALLHEIGHT")) or 0.0,
                    "rotation": tuple(round(float(properties.get(key, "0") or 0) % 360.0, 3) for key in ("MODEL.3D.ROTX", "MODEL.3D.ROTY", "MODEL.3D.ROTZ")),
                    "offset": dimension_to_mm(properties.get("MODEL.3D.DZ")) or 0.0, "outline": outlines[0] if outlines else [],
                })


# ---------------------------------------------------------------------- reading


def names(path) -> List[str]:
    """The footprints of a library, by name."""
    return sorted(_Library(path).storages)


def heights(path) -> Dict[str, float]:
    """Footprint name -> the height its parts get on a board, in millimetres. 0.0: the footprint sets none."""
    library = _Library(path)
    return {name: library.height(name) for name in sorted(library.storages)}


def read(path, name: str) -> Footprint:
    """One footprint of a library. Raises ``KeyError`` when the library holds none of that name."""
    return _Library(path).read(name)


def summary(footprint: Footprint) -> dict:
    """A footprint in a few numbers: what a person checks before trusting it."""
    layers: Dict[int, int] = {}
    for track in footprint.tracks:
        layers[track["layer"]] = layers.get(track["layer"], 0) + 1
    return {
        "name": footprint.name, "height_mm": footprint.height, "description": footprint.description,
        "pads": [pad["name"] for pad in footprint.pads], "lines_by_layer": {str(layer): count for layer, count in sorted(layers.items())},
        "arcs": len(footprint.arcs), "fills": len(footprint.fills), "regions": len(footprint.regions),
        "texts": [text["content"] for text in footprint.texts],
        "bodies": [{"model": body["model"] or "extruded", "embedded": body["embedded"], "overall_mm": body["overall"]} for body in footprint.bodies],
        "unread": footprint.unread,
    }


# ------------------------------------------------------------------- two saves


def changes(before, after) -> dict:
    """What differs between two saves of a library.

    ``added`` and ``removed`` footprints; ``fields``: height or description of a footprint both hold;
    ``contents``: the kinds of object that differ in a footprint both hold (``KINDS``); ``models``: embedded
    3D models, found by their id, that one save lacks or holds with other bytes. ``same`` is True when none of
    these holds anything.
    """
    old, new = _Library(before), _Library(after)
    report = {
        "before": str(before), "after": str(after), "footprints": len(new.storages),
        "added": sorted(set(new.storages) - set(old.storages)), "removed": sorted(set(old.storages) - set(new.storages)),
        "fields": {}, "contents": {}, "unread": {},
    }
    for name in sorted(set(old.storages) & set(new.storages)):
        first, second = old.read(name), new.read(name)
        fields = {key: [getattr(first, key), getattr(second, key)] for key in ("height", "description") if getattr(first, key) != getattr(second, key)}
        if fields:
            report["fields"][name] = fields
        held_first, held_second = first.contents(), second.contents()
        kinds = [kind for kind in KINDS if held_first[kind] != held_second[kind]]
        if kinds:
            report["contents"][name] = kinds
        if first.unread or second.unread:
            report["unread"][name] = (first.unread + second.unread)[:2]
    models_old, models_new = old.models(), new.models()
    report["models"] = {
        "before": len(models_old), "after": len(models_new),
        "gone": sorted(models_old[key][0] for key in set(models_old) - set(models_new)),
        "new": sorted(models_new[key][0] for key in set(models_new) - set(models_old)),
        "other_bytes": sorted(models_old[key][0] for key in set(models_old) & set(models_new) if models_old[key][1] != models_new[key][1]),
    }
    report["same"] = not (report["added"] or report["removed"] or report["fields"] or report["contents"]
                          or report["models"]["gone"] or report["models"]["new"] or report["models"]["other_bytes"])
    return report


def render_changes(report: dict) -> str:
    lines = [f"Library saves: {Path(report['before']).name} -> {Path(report['after']).name} ({report['footprints']} footprints)"]
    if report["same"]:
        lines.append("  no footprint differs in what it holds")
    for name in report["added"]:
        lines.append(f"  added: {name}")
    for name in report["removed"]:
        lines.append(f"  removed: {name}")
    for name, fields in report["fields"].items():
        lines.append(f"  {name}: " + ", ".join(f"{key} {values[0]!r} -> {values[1]!r}" for key, values in fields.items()))
    for name, kinds in report["contents"].items():
        lines.append(f"  {name}: other {', '.join(kinds)}")
    models = report["models"]
    for key, label in (("gone", "embedded model gone"), ("new", "embedded model new"), ("other_bytes", "embedded model with other bytes")):
        for name in models[key]:
            lines.append(f"  {label}: {name}")
    for name, notes in report["unread"].items():
        lines.append(f"  {name}: not read whole ({notes[0]})")
    return "\n".join(lines) + "\n"


# ------------------------------------------------------ a part against its library

PLACED_TOLERANCE = 0.002   # mm: a footprint turned and moved by this reader against the numbers Altium stored


class _AnyOrder:
    """Points that are compared as a set: the corners of an outline, the two ends of a line."""

    def __init__(self, items: Iterable) -> None:
        self.items = list(items)

    def __repr__(self) -> str:
        return repr(self.items)


def _alike(first, second, tolerance: float) -> bool:
    if isinstance(first, _AnyOrder) and isinstance(second, _AnyOrder):
        return len(first.items) == len(second.items) and not _unmatched(first.items, second.items, tolerance)[0]
    if isinstance(first, (tuple, list)) and isinstance(second, (tuple, list)):
        return len(first) == len(second) and all(_alike(one, other, tolerance) for one, other in zip(first, second))
    if isinstance(first, (bool, str)) or isinstance(second, (bool, str)):
        return first == second
    if isinstance(first, (int, float)) and isinstance(second, (int, float)):
        return abs(first - second) <= tolerance
    return first == second


def _unmatched(wanted: list, found: list, tolerance: float) -> Tuple[list, list]:
    """Items of ``wanted`` without a partner in ``found``, and the items of ``found`` left over."""
    rest = list(found)
    missing = []
    for item in wanted:
        for index, other in enumerate(rest):
            if _alike(item, other, tolerance):
                del rest[index]
                break
        else:
            missing.append(item)
    return missing, rest


def _placed(point: Tuple[float, float], part: pcbgeom.Component) -> Tuple[float, float]:
    angle = math.radians(part.rotation)
    x, y = point
    return (part.x + x * math.cos(angle) - y * math.sin(angle), part.y + x * math.sin(angle) + y * math.cos(angle))


def _angle(degrees: float) -> float:
    return round(degrees % 360.0, 1) % 360.0


def placed_differences(board: pcbgeom.Board, designator: str, footprint: Footprint, tolerance: float = PLACED_TOLERANCE) -> dict:
    """Where the part ``designator`` on ``board`` differs from ``footprint``.

    ``differs``: the kinds of object that are not those of the footprint moved to the place and angle of the part
    (pads with name, place, size, shape, hole, angle and a mask opening set by hand; lines, arcs, fills and regions
    with their layer). A mask opening that follows the rule is not compared: the file holds the value of the rule
    as it was last worked out, the library's own in the library and the board's on the board. ``height``: ``[on the board, in the library]`` when they differ; ``body``: the footprint has a 3D body
    and the part has none, or the reverse. A part on the bottom side is not compared (``skipped``): its footprint
    is mirrored and its layers are exchanged.
    """
    part = board.component(designator)
    if part is None:
        raise KeyError(f"the board holds no part {designator}")
    report: dict = {"part": designator, "footprint": footprint.name, "differs": [], "details": {}}
    if abs(part.height - footprint.height) > tolerance:
        report["height"] = [round(part.height, 3), round(footprint.height, 3)]
    if part.has_body != bool(footprint.bodies):
        report["body"] = "the library footprint has a 3D body, the part has none" if footprint.bodies else "the part has a 3D body, the library footprint has none"
    if part.side != "top":
        report["skipped"] = "the part is on the bottom side"
        return report

    def compare(kind: str, wanted: list, found: list) -> None:
        only_library, only_board = _unmatched(wanted, found, tolerance)
        if only_library or only_board:
            report["differs"].append(kind)
            report["details"][kind] = {"library": len(wanted), "board": len(found), "only_library": [repr(item) for item in only_library[:3]],
                                       "only_board": [repr(item) for item in only_board[:3]]}

    turn = part.rotation
    compare(
        "pads",
        [(pad["name"], _placed((pad["x"], pad["y"]), part), pad["size"], pad["shape"], pad["hole"], _angle(pad["rotation"] + turn),
          pad["mask_manual"], pad["mask_expansion"] if pad["mask_manual"] else 0.0) for pad in footprint.pads],
        [(pad.name, (pad.x, pad.y), tuple(pad.top), pad.shape_top, pad.hole, _angle(pad.rotation), pad.mask_manual,
          pad.mask_expansion if pad.mask_manual else 0.0) for pad in board.pads if pad.component == part.index],
    )
    compare(
        "tracks",
        [(track["layer"], _AnyOrder([_placed(track["start"], part), _placed(track["end"], part)]), track["width"]) for track in footprint.tracks],
        [(track.layer, _AnyOrder([track.start, track.end]), track.width) for track in board.tracks if track.component == part.index],
    )
    compare(
        "arcs",
        [(arc["layer"], _placed(arc["centre"], part), arc["radius"], arc["width"]) for arc in footprint.arcs],
        [(arc.layer, tuple(arc.centre), arc.radius, arc.width) for arc in board.arcs if arc.component == part.index],
    )
    compare(
        "fills",
        [(fill["layer"], _AnyOrder(_placed(corner, part) for corner in fill["corners"])) for fill in footprint.fills],
        [(fill.layer, _AnyOrder(fill.corners)) for fill in board.fills if fill.component == part.index],
    )
    compare(
        "regions",
        [(region["layer"], _AnyOrder(_placed(corner, part) for corner in region["outline"])) for region in footprint.regions],
        [(region.layer, _AnyOrder(region.outline)) for region in board.regions if region.component == part.index],
    )
    return report


def source_libraries(board_path) -> Dict[str, Tuple[str, str]]:
    """Designator -> ``(footprint name, file name of the library it was placed from)`` for every part of a board."""
    document = CompoundFile(Path(board_path))
    found = {}
    for record in read_property_records(document.read_or_empty("Components6/Data")):
        designator = clean_text(record.get("SOURCEDESIGNATOR"))
        if designator:
            found[designator] = (clean_text(record.get("PATTERN")), Path(clean_text(record.get("SOURCEFOOTPRINTLIBRARY")).replace("\\", "/")).name)
    return found


def review_placed(board_path, library_folder, designators: Optional[Iterable[str]] = None) -> dict:
    """Every part of a saved board against the footprint of its library.

    The library of a part is the file its record names (``SourceFootprintLibrary``), looked for in
    ``library_folder`` and below; when the record names none, the one library of the folder that holds the
    footprint. Returns ``{"parts", "same", "different": [placed_differences...], "not_found": {designator: why}}``.
    """
    board = pcbgeom.read_board(board_path)
    libraries: Dict[str, _Library] = {}
    by_file: Dict[str, List[Path]] = {}
    for path in sorted(Path(library_folder).rglob("*.PcbLib")):
        by_file.setdefault(path.name.lower(), []).append(path)

    def opened(path: Path) -> _Library:
        if str(path) not in libraries:
            libraries[str(path)] = _Library(path)
        return libraries[str(path)]

    wanted = set(designators) if designators else None
    sources = source_libraries(board_path)
    report: dict = {"board": str(board_path), "libraries": str(library_folder), "parts": 0, "same": 0, "different": [], "not_found": {}}
    for part in board.components:
        if wanted is not None and part.designator not in wanted:
            continue
        report["parts"] += 1
        pattern, file_name = sources.get(part.designator, (part.footprint, ""))
        candidates = by_file.get(file_name.lower(), []) if file_name else [path for paths in by_file.values() for path in paths]
        holders = [path for path in candidates if pattern in opened(path).storages]
        if len(holders) != 1:
            if not candidates:
                reason = f"library {file_name or '(none named)'} is not in the folder"
            elif not holders:
                reason = f"no footprint {pattern} in {file_name or 'any library of the folder'}"
            else:
                reason = f"footprint {pattern} is in {len(holders)} libraries: " + ", ".join(path.name for path in holders[:4])
            report["not_found"][part.designator] = reason
            continue
        difference = placed_differences(board, part.designator, opened(holders[0]).read(pattern))
        difference["library"] = holders[0].name
        if difference["differs"] or "height" in difference or "body" in difference or "skipped" in difference:
            report["different"].append(difference)
        else:
            report["same"] += 1
    return report


def render_placed(report: dict, examples: int = 40) -> str:
    lines = [f"Placed footprints against the library: {Path(report['board']).name}",
             f"  {report['parts']} parts: {report['same']} equal to their library footprint, {len(report['different'])} not, {len(report['not_found'])} without one"]
    for difference in report["different"][:examples]:
        words = []
        if difference["differs"]:
            words.append("other " + ", ".join(difference["differs"]))
        if "height" in difference:
            words.append(f"height {difference['height'][0]} mm on the board, {difference['height'][1]} mm in the library")
        if "body" in difference:
            words.append(difference["body"])
        if "skipped" in difference:
            words.append("not compared: " + difference["skipped"])
        lines.append(f"  {difference['part']} ({difference['footprint']}, {difference['library']}): " + "; ".join(words))
    if len(report["different"]) > examples:
        lines.append(f"  ... and {len(report['different']) - examples} more")
    for designator, reason in list(report["not_found"].items())[:examples]:
        lines.append(f"  {designator}: {reason}")
    return "\n".join(lines) + "\n"
