"""Reader for Altium PCB documents (.PcbDoc).

A PCB document is a compound file with one storage per object type. Board,
component, net, class, rule and polygon objects are property text; tracks,
vias, pads and strings are fixed-layout binary records.

The reader returns statistics rather than every primitive, so a corpus entry
stays small while still describing how the board was built: stack-up, rules,
routed widths, via sizes, drill sizes, silkscreen text and the netlist.

Every section is read independently. A section that cannot be read is
reported in ``warnings`` and the rest of the board is still returned.
"""

from __future__ import annotations

import math
import re
import struct
from collections import Counter, defaultdict
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple

from ..cfb import CompoundFile
from .records import (
    PCB_UNITS_PER_MIL,
    as_bool,
    as_float,
    as_int,
    clean_text,
    dimension_to_mil,
    dimension_to_mm,
    mil_to_mm,
    parse_properties,
    pcb_units_to_mm,
)

RECORD_ARC = 1
RECORD_PAD = 2
RECORD_VIA = 3
RECORD_TRACK = 4
RECORD_TEXT = 5

NO_INDEX = 0xFFFF

LAYER_TOP = 1
LAYER_BOTTOM = 32
LAYER_MULTI = 74

CLASS_KINDS = {0: "net", 1: "component", 2: "from_to", 3: "pad", 4: "layer", 6: "differential_pair", 7: "polygon"}

_RULE_BOILERPLATE = {
    "SELECTION", "LAYER", "LOCKED", "POLYGONOUTLINE", "USERROUTED", "KEEPOUT", "UNIONINDEX",
    "NETSCOPE", "LAYERKIND", "UNIQUEID", "DEFINEDBYLOGICALDOCUMENT", "PRIMITIVELOCK",
    "RULEKIND", "NAME", "ENABLED", "PRIORITY", "COMMENT", "SCOPE1EXPRESSION", "SCOPE2EXPRESSION",
}
_PER_MID_LAYER_KEY = re.compile(r"^(MIDLAYER\d+_|MID LAYER \d+|INTERNAL PLANE \d+|INTERNALPLANE\d+_)")
_MEMBER_KEY = re.compile(r"^M\d+$")
_STACK_KEY = re.compile(r"^V9_STACK_LAYER(\d+)_NAME$")
_VERTEX_KEY = re.compile(r"^VX(\d+)$")


def layer_name(layer_id: int) -> str:
    """Return Altium's default name for a numeric layer identifier."""
    if layer_id == LAYER_TOP:
        return "Top Layer"
    if 2 <= layer_id <= 31:
        return f"Mid-Layer {layer_id - 1}"
    if layer_id == LAYER_BOTTOM:
        return "Bottom Layer"
    if 39 <= layer_id <= 54:
        return f"Internal Plane {layer_id - 38}"
    if 57 <= layer_id <= 72:
        return f"Mechanical {layer_id - 56}"
    fixed = {
        33: "Top Overlay", 34: "Bottom Overlay", 35: "Top Paste", 36: "Bottom Paste",
        37: "Top Solder", 38: "Bottom Solder", 55: "Drill Guide", 56: "Keep-Out Layer",
        73: "Drill Drawing", 74: "Multi-Layer",
    }
    return fixed.get(layer_id, f"Layer {layer_id}")


def is_copper_layer(layer_id: int) -> bool:
    return 1 <= layer_id <= 32 or 39 <= layer_id <= 54


# ------------------------------------------------------------- record iterators


def read_property_records(stream: bytes, prefix_bytes: int = 0) -> List[Dict[str, str]]:
    """Split a property stream: ``[prefix][uint32 length][text]`` repeated."""
    records = []
    offset = 0
    total = len(stream)
    while offset + prefix_bytes + 4 <= total:
        offset += prefix_bytes
        length = struct.unpack_from("<I", stream, offset)[0]
        offset += 4
        if length == 0 or offset + length > total:
            break
        records.append(parse_properties(stream[offset : offset + length]))
        offset += length
    return records


def iter_primitives(stream: bytes, expected_type: int) -> Iterator[bytes]:
    """Yield the body of each single-block primitive (tracks, vias, arcs)."""
    offset = 0
    total = len(stream)
    while offset + 5 <= total:
        record_type = stream[offset]
        if record_type != expected_type:
            raise ValueError(f"unexpected primitive type {record_type} at byte {offset}")
        length = struct.unpack_from("<I", stream, offset + 1)[0]
        body = stream[offset + 5 : offset + 5 + length]
        if len(body) < length:
            raise ValueError(f"truncated primitive at byte {offset}")
        yield body
        offset += 5 + length


def _pascal_string(block: bytes) -> str:
    if not block:
        return ""
    return block[1 : 1 + block[0]].decode("cp1252", errors="replace")


# ------------------------------------------------------------------- sections


def _board_outline(board: Dict[str, str]) -> dict:
    xs = []
    ys = []
    has_arcs = False
    indexes = sorted(int(match.group(1)) for match in (_VERTEX_KEY.match(key) for key in board) if match)
    for index in indexes:
        x = dimension_to_mil(board.get(f"VX{index}"))
        y = dimension_to_mil(board.get(f"VY{index}"))
        if x is None or y is None:
            continue
        xs.append(x)
        ys.append(y)
        if as_int(board.get(f"KIND{index}")) != 0:
            has_arcs = True
    if not xs:
        return {"width_mm": None, "height_mm": None, "vertices": 0, "has_arcs": False}
    return {
        "width_mm": round(mil_to_mm(max(xs) - min(xs)), 2),
        "height_mm": round(mil_to_mm(max(ys) - min(ys)), 2),
        "vertices": len(xs),
        "has_arcs": has_arcs,
    }


def _stack_layer_type(name: str, has_copper: bool, has_dielectric: bool, material: str) -> str:
    lowered = name.lower()
    if has_copper:
        return "copper"
    if has_dielectric:
        if "solder" in lowered or "resist" in material.lower() or "mask" in material.lower():
            return "solder_mask"
        return "dielectric"
    if "overlay" in lowered:
        return "overlay"
    if "paste" in lowered:
        return "paste"
    return "other"


def _stackup(board: Dict[str, str]) -> dict:
    layers = []
    indexes = sorted(int(match.group(1)) for match in (_STACK_KEY.match(key) for key in board) if match)
    if indexes:
        for index in indexes:
            prefix = f"V9_STACK_LAYER{index}_"
            copper = dimension_to_mm(board.get(prefix + "COPTHICK"))
            dielectric = dimension_to_mm(board.get(prefix + "DIELHEIGHT"))
            material = clean_text(board.get(prefix + "DIELMATERIAL"))
            name = clean_text(board.get(prefix + "NAME"))
            layers.append(
                {
                    "name": name,
                    "type": _stack_layer_type(name, copper is not None, dielectric is not None, material),
                    "thickness_mm": copper if copper is not None else dielectric,
                    "material": material,
                    "dielectric_constant": as_float(board.get(prefix + "DIELCONST")) if dielectric is not None else None,
                }
            )
        source = "layer_stack_v9"
    else:
        layer_id = LAYER_TOP
        visited = set()
        while layer_id and layer_id not in visited and f"LAYER{layer_id}NAME" in board:
            visited.add(layer_id)
            prefix = f"LAYER{layer_id}"
            next_id = as_int(board.get(prefix + "NEXT"))
            layers.append(
                {
                    "name": clean_text(board.get(prefix + "NAME")),
                    "type": "copper",
                    "thickness_mm": dimension_to_mm(board.get(prefix + "COPTHICK")),
                    "material": "",
                    "dielectric_constant": None,
                }
            )
            if next_id:
                layers.append(
                    {
                        "name": f"Dielectric below {clean_text(board.get(prefix + 'NAME'))}",
                        "type": "dielectric",
                        "thickness_mm": dimension_to_mm(board.get(prefix + "DIELHEIGHT")),
                        "material": clean_text(board.get(prefix + "DIELMATERIAL")),
                        "dielectric_constant": as_float(board.get(prefix + "DIELCONST")),
                    }
                )
            layer_id = next_id
        source = "legacy_layer_chain"

    copper_layers = [layer for layer in layers if layer["type"] == "copper"]
    thickness = sum(
        layer["thickness_mm"] or 0.0
        for layer in layers
        if layer["type"] in ("copper", "dielectric", "solder_mask")
    )
    return {
        "source": source,
        "copper_layers": len(copper_layers),
        "thickness_mm": round(thickness, 3),
        "layers": layers,
    }


def _grids(board: Dict[str, str]) -> dict:
    def grid(key: str) -> Optional[float]:
        value = as_float(board.get(key), -1.0)
        return pcb_units_to_mm(int(value)) if value > 0 else None

    return {
        "snap_mm": grid("SNAPGRIDSIZE"),
        "component_mm": grid("COMPONENTGRIDSIZE"),
        "track_mm": grid("TRACKGRIDSIZE"),
        "via_mm": grid("VIAGRIDSIZE"),
        "display_unit_raw": as_int(board.get("DISPLAYUNIT"), -1),
    }


def _components(records: List[Dict[str, str]], origin: Tuple[float, float]) -> List[dict]:
    components = []
    for record in records:
        x = dimension_to_mil(record.get("X")) or 0.0
        y = dimension_to_mil(record.get("Y")) or 0.0
        path = [part for part in record.get("SOURCEUNIQUEID", "").split("\\") if part]
        components.append(
            {
                "designator": clean_text(record.get("SOURCEDESIGNATOR")),
                "source_designator": clean_text(record.get("SOURCEDESIGNATOR")),
                "footprint": clean_text(record.get("PATTERN")),
                "layer": "bottom" if record.get("LAYER", "").upper() == "BOTTOM" else "top",
                "x_mm": mil_to_mm(x - origin[0], 3),
                "y_mm": mil_to_mm(y - origin[1], 3),
                "rotation": round(as_float(record.get("ROTATION")), 3),
                "height_mm": dimension_to_mm(record.get("HEIGHT"), 3),
                "lib_ref": clean_text(record.get("SOURCELIBREFERENCE")),
                "library": clean_text(record.get("SOURCECOMPONENTLIBRARY")),
                "footprint_library": clean_text(record.get("SOURCEFOOTPRINTLIBRARY")),
                "description": clean_text(record.get("SOURCEDESCRIPTION")),
                "unique_id": path[-1] if path else "",
                "sheet_symbol_ids": path[:-1],
                "sheet_path": clean_text(record.get("SOURCEHIERARCHICALPATH")),
                "locked": as_bool(record.get("LOCKED")),
                "designator_visible": as_bool(record.get("NAMEON")),
                "comment_visible": as_bool(record.get("COMMENTON")),
            }
        )
    return components


def _rules(records: List[Dict[str, str]]) -> List[dict]:
    rules = []
    for record in records:
        values = {
            key: value
            for key, value in record.items()
            if key not in _RULE_BOILERPLATE and not _PER_MID_LAYER_KEY.match(key)
        }
        rules.append(
            {
                "kind": clean_text(record.get("RULEKIND")),
                "name": clean_text(record.get("NAME")),
                "enabled": as_bool(record.get("ENABLED")),
                "priority": as_int(record.get("PRIORITY"), 1),
                "scope1": clean_text(record.get("SCOPE1EXPRESSION")),
                "scope2": clean_text(record.get("SCOPE2EXPRESSION")),
                "comment": clean_text(record.get("COMMENT")),
                "values": values,
            }
        )
    return rules


def _classes(records: List[Dict[str, str]]) -> List[dict]:
    classes = []
    for record in records:
        if as_bool(record.get("SUPERCLASS")):
            continue
        members = [value for key, value in sorted(record.items(), key=lambda item: (len(item[0]), item[0])) if _MEMBER_KEY.match(key)]
        classes.append(
            {
                "kind": CLASS_KINDS.get(as_int(record.get("KIND"), -1), "other"),
                "name": clean_text(record.get("NAME")),
                "members": members,
            }
        )
    return classes


def _decode_polygon_name(value: Optional[str]) -> str:
    """Polygon names are stored as comma-separated character codes."""
    if not value:
        return ""
    parts = value.split(",")
    if all(part.strip().isdigit() for part in parts):
        try:
            return "".join(chr(int(part)) for part in parts)
        except ValueError:
            return value
    return value


def _polygons(records: List[Dict[str, str]], net_names: List[str]) -> List[dict]:
    polygons = []
    for record in records:
        net_index = as_int(record.get("NET"), -1)
        polygons.append(
            {
                "name": _decode_polygon_name(record.get("NAME")),
                "layer": clean_text(record.get("LAYER")),
                "net": net_names[net_index] if 0 <= net_index < len(net_names) else "",
                "type": clean_text(record.get("POLYGONTYPE")),
                "hatch": clean_text(record.get("HATCHSTYLE")),
                "remove_dead_copper": as_bool(record.get("REMOVEDEAD")),
                "remove_islands_by_area": as_bool(record.get("REMOVEISLANDSBYAREA")),
                "remove_necks": as_bool(record.get("REMOVENECKS")),
                "pour_over": clean_text(record.get("POUROVERSTYLE") or record.get("POUROVER")),
                "track_width_mm": dimension_to_mm(record.get("TRACKWIDTH")),
                "grid_mm": dimension_to_mm(record.get("GRIDSIZE")),
                "shelved": as_bool(record.get("SHELVED")),
            }
        )
    return polygons


def _tracks(stream: bytes, net_names: List[str]) -> dict:
    by_width: Dict[float, List[float]] = defaultdict(lambda: [0, 0.0])
    by_layer: Dict[str, List[float]] = defaultdict(lambda: [0, 0.0])
    by_net: Dict[str, Dict[float, float]] = defaultdict(lambda: defaultdict(float))
    total_count = 0
    routed_count = 0
    routed_length = 0.0

    for body in iter_primitives(stream, RECORD_TRACK):
        total_count += 1
        if len(body) < 33:
            continue
        layer = body[0]
        is_keepout = body[2] == 2
        net_index, polygon_index, component_index = struct.unpack_from("<HHH", body, 3)
        if not is_copper_layer(layer) or is_keepout:
            continue
        if component_index != NO_INDEX or polygon_index != NO_INDEX:
            continue
        x1, y1, x2, y2, width = struct.unpack_from("<5i", body, 13)
        width_mm = pcb_units_to_mm(width)
        length_mm = math.hypot(x2 - x1, y2 - y1) / PCB_UNITS_PER_MIL * 0.0254
        routed_count += 1
        routed_length += length_mm
        by_width[width_mm][0] += 1
        by_width[width_mm][1] += length_mm
        name = layer_name(layer)
        by_layer[name][0] += 1
        by_layer[name][1] += length_mm
        net = net_names[net_index] if net_index < len(net_names) else ""
        by_net[net][width_mm] += length_mm

    return {
        "primitive_count": total_count,
        "routed_count": routed_count,
        "routed_length_mm": round(routed_length, 1),
        "by_width": [
            {"width_mm": width, "count": int(values[0]), "length_mm": round(values[1], 2)}
            for width, values in sorted(by_width.items(), key=lambda item: -item[1][1])
        ],
        "by_layer": {name: {"count": int(values[0]), "length_mm": round(values[1], 1)} for name, values in by_layer.items()},
        "by_net": {
            net: {f"{width:g}": round(length, 2) for width, length in sorted(widths.items())}
            for net, widths in by_net.items()
        },
    }


def _vias(stream: bytes, net_names: List[str]) -> dict:
    sizes: Counter = Counter()
    by_net: Counter = Counter()
    tented_top = 0
    tented_bottom = 0
    count = 0
    for body in iter_primitives(stream, RECORD_VIA):
        if len(body) < 31:
            continue
        count += 1
        flags = body[1]
        net_index = struct.unpack_from("<H", body, 3)[0]
        diameter, hole = struct.unpack_from("<2i", body, 21)
        start_layer = body[29]
        end_layer = body[30]
        sizes[(pcb_units_to_mm(diameter, 3), pcb_units_to_mm(hole, 3), start_layer, end_layer)] += 1
        if flags & 0x20:
            tented_top += 1
        if flags & 0x40:
            tented_bottom += 1
        by_net[net_names[net_index] if net_index < len(net_names) else ""] += 1
    return {
        "count": count,
        "sizes": [
            {
                "diameter_mm": diameter,
                "hole_mm": hole,
                "from_layer": layer_name(start_layer),
                "to_layer": layer_name(end_layer),
                "count": number,
            }
            for (diameter, hole, start_layer, end_layer), number in sizes.most_common()
        ],
        "tented_top": tented_top,
        "tented_bottom": tented_bottom,
        "by_net": dict(by_net.most_common(25)),
    }


def _pads(stream: bytes, net_names: List[str], components: List[dict]) -> Tuple[dict, Dict[str, List[str]]]:
    netlist: Dict[str, set] = defaultdict(set)
    drills: Counter = Counter()
    count = 0
    smd = 0
    through_hole = 0
    free = 0
    unconnected = 0
    mount: Dict[int, Counter] = defaultdict(Counter)

    offset = 0
    total = len(stream)
    while offset < total:
        if stream[offset] != RECORD_PAD:
            raise ValueError(f"unexpected pad record type {stream[offset]} at byte {offset}")
        offset += 1
        blocks = []
        for _ in range(6):
            if offset + 4 > total:
                raise ValueError("truncated pad record")
            length = struct.unpack_from("<I", stream, offset)[0]
            offset += 4
            blocks.append(stream[offset : offset + length])
            offset += length
        geometry = blocks[4]
        if len(geometry) < 49:
            continue
        count += 1
        pad_name = _pascal_string(blocks[0])
        net_index = struct.unpack_from("<H", geometry, 3)[0]
        component_index = struct.unpack_from("<H", geometry, 7)[0]
        hole = struct.unpack_from("<i", geometry, 45)[0]
        if hole > 0:
            through_hole += 1
            drills[pcb_units_to_mm(hole, 3)] += 1
        else:
            smd += 1
        if component_index == NO_INDEX or component_index >= len(components):
            free += 1
            continue
        mount[component_index]["through_hole" if hole > 0 else "smd"] += 1
        if net_index == NO_INDEX or net_index >= len(net_names):
            unconnected += 1
            continue
        designator = components[component_index]["designator"] or f"#{component_index}"
        netlist[net_names[net_index]].add(f"{designator}.{pad_name}")

    for component_index, usage in mount.items():
        components[component_index]["mount"] = "through_hole" if usage["through_hole"] >= usage["smd"] and usage["through_hole"] else "smd"
        components[component_index]["pad_count"] = sum(usage.values())

    summary = {
        "count": count,
        "smd": smd,
        "through_hole": through_hole,
        "free": free,
        "unconnected": unconnected,
        "drills": [{"hole_mm": hole, "count": number} for hole, number in sorted(drills.items())],
    }
    return summary, {net: sorted(pins) for net, pins in netlist.items()}


def _texts(stream: bytes, components: List[dict]) -> dict:
    designator_styles: Counter = Counter()
    comment_styles: Counter = Counter()
    free_texts = []
    count = 0
    offset = 0
    total = len(stream)
    while offset < total:
        if stream[offset] != RECORD_TEXT:
            raise ValueError(f"unexpected text record type {stream[offset]} at byte {offset}")
        offset += 1
        length = struct.unpack_from("<I", stream, offset)[0]
        offset += 4
        block = stream[offset : offset + length]
        offset += length
        text_length = struct.unpack_from("<I", stream, offset)[0]
        offset += 4
        content = _pascal_string(stream[offset : offset + text_length])
        offset += text_length
        if len(block) < 40:
            continue
        count += 1
        layer = block[0]
        component_index = struct.unpack_from("<H", block, 7)[0]
        height = pcb_units_to_mm(struct.unpack_from("<i", block, 21)[0], 3)
        stroke = pcb_units_to_mm(struct.unpack_from("<i", block, 36)[0], 3)
        is_comment = len(block) > 41 and block[40] != 0
        is_designator = len(block) > 41 and block[41] != 0
        true_type = len(block) > 43 and block[43] != 0
        font = ""
        if true_type and len(block) >= 110:
            font = block[46:110].decode("utf-16-le", errors="replace").split("\x00")[0]
        style = (height, stroke, "truetype" if true_type else "stroke", font)
        if is_designator:
            designator_styles[style] += 1
            # The designator string is the physical designator. It differs from
            # the schematic one in multi-channel designs and is the only name a
            # board-only component (a fiducial, a logo) has.
            if component_index < len(components) and content:
                components[component_index]["designator"] = content
        elif is_comment:
            comment_styles[style] += 1
        elif component_index == NO_INDEX and content and len(free_texts) < 80:
            free_texts.append({"text": content, "layer": layer_name(layer), "height_mm": height})

    def styles(counter: Counter) -> List[dict]:
        return [
            {"height_mm": height, "stroke_mm": stroke, "font_kind": kind, "font": font, "count": number}
            for (height, stroke, kind, font), number in counter.most_common()
        ]

    return {
        "count": count,
        "designator_styles": styles(designator_styles),
        "comment_styles": styles(comment_styles),
        "free_texts": free_texts,
    }


# ------------------------------------------------------------------- entry point


def read_pcbdoc(path) -> dict:
    """Extract everything the design-memory tools use from one board."""
    path = Path(path)
    compound = CompoundFile(path)
    warnings: List[str] = []

    def section(label: str, default, reader):
        try:
            return reader()
        except Exception as error:  # noqa: BLE001 - one bad stream must not hide the rest
            warnings.append(f"{label}: {type(error).__name__}: {error}")
            return default

    board_records = section("board", [], lambda: read_property_records(compound.read_or_empty("Board6/Data")))
    board = board_records[0] if board_records else {}
    origin = (dimension_to_mil(board.get("ORIGINX")) or 0.0, dimension_to_mil(board.get("ORIGINY")) or 0.0)

    net_records = section("nets", [], lambda: read_property_records(compound.read_or_empty("Nets6/Data")))
    net_names = [clean_text(record.get("NAME")) for record in net_records]

    components = section(
        "components", [], lambda: _components(read_property_records(compound.read_or_empty("Components6/Data")), origin)
    )
    texts = section(
        "texts",
        {"count": 0, "designator_styles": [], "comment_styles": [], "free_texts": []},
        lambda: _texts(compound.read_or_empty("Texts6/Data"), components),
    )
    pads, netlist = section(
        "pads",
        ({"count": 0, "smd": 0, "through_hole": 0, "free": 0, "unconnected": 0, "drills": []}, {}),
        lambda: _pads(compound.read_or_empty("Pads6/Data"), net_names, components),
    )
    tracks = section(
        "tracks",
        {"primitive_count": 0, "routed_count": 0, "routed_length_mm": 0.0, "by_width": [], "by_layer": {}, "by_net": {}},
        lambda: _tracks(compound.read_or_empty("Tracks6/Data"), net_names),
    )
    vias = section(
        "vias",
        {"count": 0, "sizes": [], "tented_top": 0, "tented_bottom": 0, "by_net": {}},
        lambda: _vias(compound.read_or_empty("Vias6/Data"), net_names),
    )
    rules = section("rules", [], lambda: _rules(read_property_records(compound.read_or_empty("Rules6/Data"), prefix_bytes=2)))
    classes = section("classes", [], lambda: _classes(read_property_records(compound.read_or_empty("Classes6/Data"))))
    polygons = section(
        "polygons", [], lambda: _polygons(read_property_records(compound.read_or_empty("Polygons6/Data")), net_names)
    )
    differential_pairs = section(
        "differential pairs",
        [],
        lambda: [
            {
                "name": clean_text(record.get("NAME")),
                "positive": clean_text(record.get("POSITIVENETNAME")),
                "negative": clean_text(record.get("NEGATIVENETNAME")),
            }
            for record in read_property_records(compound.read_or_empty("DifferentialPairs6/Data"))
        ],
    )

    return {
        "file": path.name,
        "name": path.stem,
        "board": section("outline", {"width_mm": None, "height_mm": None, "vertices": 0, "has_arcs": False}, lambda: _board_outline(board)),
        "stackup": section("stackup", {"source": "", "copper_layers": 0, "thickness_mm": 0.0, "layers": []}, lambda: _stackup(board)),
        "grids": section("grids", {}, lambda: _grids(board)),
        "components": components,
        "nets": net_names,
        "netlist": netlist,
        "classes": classes,
        "rules": rules,
        "differential_pairs": differential_pairs,
        "polygons": polygons,
        "tracks": tracks,
        "vias": vias,
        "pads": pads,
        "texts": texts,
        "warnings": warnings,
    }
