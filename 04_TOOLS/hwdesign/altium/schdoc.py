"""Reader for Altium schematic documents (.SchDoc).

A schematic document is a compound file whose ``FileHeader`` stream holds a
flat list of property records. The first record is a file header; the rest
are numbered from zero and refer to their parent through ``OWNERINDEX``.

Design directives that cover an area are kept apart from the rest: a Blanket
(the dashed frame drawn round a circuit block) is a record of the
``Additional`` stream of the same file.

``read_schdoc`` returns plain dictionaries and lists so the result can be
written straight to JSON.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import Path, PureWindowsPath
from typing import Dict, List, Optional, Tuple

from ..cfb import CompoundFile
from .records import as_bool, as_int, clean_text, parse_properties, sch_coordinate_mil

RECORD_COMPONENT = "1"
RECORD_PIN = "2"
RECORD_LABEL = "4"
RECORD_RECTANGLE = "14"
RECORD_SHEET_SYMBOL = "15"
RECORD_SHEET_ENTRY = "16"
RECORD_POWER_PORT = "17"
RECORD_PORT = "18"
RECORD_NO_ERC = "22"
RECORD_NET_LABEL = "25"
RECORD_BUS = "26"
RECORD_WIRE = "27"
RECORD_TEXT_FRAME = "28"
RECORD_JUNCTION = "29"
RECORD_IMAGE = "30"
RECORD_SHEET = "31"
RECORD_SHEET_NAME = "32"
RECORD_SHEET_FILE_NAME = "33"
RECORD_DESIGNATOR = "34"
RECORD_BUS_ENTRY = "37"
RECORD_TEMPLATE = "39"
RECORD_PARAMETER = "41"
RECORD_PARAMETER_SET = "43"
RECORD_IMPLEMENTATION_LIST = "44"
RECORD_IMPLEMENTATION = "45"
RECORD_NOTE = "209"
RECORD_COMPILE_MASK = "211"
RECORD_HARNESS_CONNECTOR = "215"
RECORD_HARNESS_ENTRY = "216"
RECORD_HARNESS_TYPE = "217"
RECORD_SIGNAL_HARNESS = "218"
RECORD_BLANKET = "225"

SHEET_SIZES = (
    "A4", "A3", "A2", "A1", "A0", "A", "B", "C", "D", "E",
    "Letter", "Legal", "Tabloid", "OrCAD A", "OrCAD B", "OrCAD C", "OrCAD D", "OrCAD E",
)

POWER_PORT_STYLES = {
    0: "circle", 1: "arrow", 2: "bar", 3: "wave", 4: "power_ground", 5: "signal_ground",
    6: "earth", 7: "gost_arrow", 8: "gost_power_ground", 9: "gost_earth", 10: "gost_bar",
}

PORT_IO_TYPES = {0: "unspecified", 1: "output", 2: "input", 3: "bidirectional"}

PIN_ELECTRICAL_TYPES = {
    0: "input", 1: "io", 2: "output", 3: "open_collector",
    4: "passive", 5: "hiz", 6: "open_emitter", 7: "power",
}

_BINARY_RECORD = {"RECORD": "binary"}


def color_to_hex(value: Optional[str]) -> Optional[str]:
    """Altium stores colours as BGR integers; return ``#RRGGBB``."""
    if value is None:
        return None
    number = as_int(value)
    red = number & 0xFF
    green = (number >> 8) & 0xFF
    blue = (number >> 16) & 0xFF
    return f"#{red:02X}{green:02X}{blue:02X}"


def _stream_records(stream: bytes) -> List[Dict[str, str]]:
    """Every record of one schematic stream, the stream's own header first."""
    records: List[Dict[str, str]] = []
    offset = 0
    total = len(stream)
    while offset + 4 <= total:
        length = int.from_bytes(stream[offset : offset + 3], "little")
        record_type = stream[offset + 3]
        payload = stream[offset + 4 : offset + 4 + length]
        offset += 4 + length
        if record_type == 0:
            records.append(parse_properties(payload))
        else:
            records.append(dict(_BINARY_RECORD))
    return records


def read_sch_records(path) -> Tuple[Dict[str, str], List[Dict[str, str]]]:
    """Return ``(file_header, records)`` with records numbered as Altium does."""
    records = _stream_records(CompoundFile(path).read("FileHeader"))
    if not records:
        return {}, []
    return records[0], records[1:]


def read_sch_additional(path) -> List[Dict[str, str]]:
    """The records of the ``Additional`` stream (blankets), without the stream header.

    A sheet that never had such an object has no stream, or a stream with only its header.
    """
    return _stream_records(CompoundFile(path).read_or_empty("Additional"))[1:]


def _rectangle_mil(record: Dict[str, str]) -> Dict[str, float]:
    """The area between ``LOCATION`` and ``CORNER`` in mils, lower-left corner first."""
    x_values = sorted((sch_coordinate_mil(record, "LOCATION.X"), sch_coordinate_mil(record, "CORNER.X")))
    y_values = sorted((sch_coordinate_mil(record, "LOCATION.Y"), sch_coordinate_mil(record, "CORNER.Y")))
    return {"x1_mil": x_values[0], "y1_mil": y_values[0], "x2_mil": x_values[1], "y2_mil": y_values[1]}


def _resolve_comment(comment: str, parameters: Dict[str, str]) -> str:
    """Evaluate an ``=Value+Tolerance`` style indirection against parameters."""
    if not comment.startswith("="):
        return comment
    lookup = {name.lower(): value for name, value in parameters.items()}
    pieces = []
    token = ""
    in_quote = False
    for character in comment[1:] + "+":
        if character == "'":
            in_quote = not in_quote
            token += character
        elif character == "+" and not in_quote:
            pieces.append(token.strip())
            token = ""
        else:
            token += character
    resolved = []
    for piece in pieces:
        if len(piece) >= 2 and piece.startswith("'") and piece.endswith("'"):
            resolved.append(piece[1:-1])
        elif piece.lower() in lookup:
            resolved.append(lookup[piece.lower()])
        elif piece:
            resolved.append(piece)
    return "".join(resolved)


def _library_kind(component: Dict[str, str]) -> str:
    if component.get("DATABASETABLENAME"):
        return "dblib"
    if component.get("VAULTGUID"):
        return "managed"
    name = component.get("SOURCELIBRARYNAME", "").lower()
    for suffix, kind in ((".schlib", "schlib"), (".intlib", "intlib"), (".dblib", "dblib"), (".svndblib", "dblib")):
        if name.endswith(suffix):
            return kind
    return "other"


def _font_table(sheet: Dict[str, str]) -> Dict[int, dict]:
    fonts = {}
    for index in range(1, as_int(sheet.get("FONTIDCOUNT")) + 1):
        fonts[index] = {
            "id": index,
            "name": sheet.get(f"FONTNAME{index}", ""),
            "size": as_int(sheet.get(f"SIZE{index}")),
            "bold": as_bool(sheet.get(f"BOLD{index}")),
            "italic": as_bool(sheet.get(f"ITALIC{index}")),
            "underline": as_bool(sheet.get(f"UNDERLINE{index}")),
            "rotation": as_int(sheet.get(f"ROTATION{index}")),
        }
    return fonts


def _font_label(fonts: Dict[int, dict], font_id: Optional[str]) -> str:
    font = fonts.get(as_int(font_id, 1))
    if not font:
        return "unknown"
    label = f"{font['name']} {font['size']}"
    if font["bold"]:
        label += " bold"
    if font["italic"]:
        label += " italic"
    return label


def _sheet_settings(sheet: Dict[str, str], fonts: Dict[int, dict]) -> dict:
    custom = as_bool(sheet.get("USECUSTOMSHEET"))
    style = as_int(sheet.get("SHEETSTYLE"))
    template_path = sheet.get("TEMPLATEFILENAME", "")
    system_font = fonts.get(as_int(sheet.get("SYSTEMFONT"), 1), {})
    return {
        "size": "custom" if custom else (SHEET_SIZES[style] if 0 <= style < len(SHEET_SIZES) else f"style_{style}"),
        "custom_size_mil": [sch_coordinate_mil(sheet, "CUSTOMX"), sch_coordinate_mil(sheet, "CUSTOMY")] if custom else None,
        "orientation": "portrait" if as_int(sheet.get("WORKSPACEORIENTATION")) == 1 else "landscape",
        "snap_grid_mil": sch_coordinate_mil(sheet, "SNAPGRIDSIZE"),
        "snap_grid_on": as_bool(sheet.get("SNAPGRIDON")),
        "visible_grid_mil": sch_coordinate_mil(sheet, "VISIBLEGRIDSIZE"),
        "visible_grid_on": as_bool(sheet.get("VISIBLEGRIDON")),
        "electrical_grid_mil": sch_coordinate_mil(sheet, "HOTSPOTGRIDSIZE"),
        "electrical_grid_on": as_bool(sheet.get("HOTSPOTGRIDON")),
        "border_on": as_bool(sheet.get("BORDERON")),
        "title_block_on": as_bool(sheet.get("TITLEBLOCKON")),
        "template": PureWindowsPath(template_path).name if template_path else "",
        "template_path": template_path,
        "show_template_graphics": as_bool(sheet.get("SHOWTEMPLATEGRAPHICS")),
        "system_font": {"name": system_font.get("name", ""), "size": system_font.get("size", 0)},
        "fonts": [fonts[index] for index in sorted(fonts)],
        "sheet_color": color_to_hex(sheet.get("AREACOLOR")),
    }


def _component(record: Dict[str, str], index: int, children: Dict[int, List[int]], records: List[Dict[str, str]], fonts: Dict[int, dict]) -> dict:
    designator = ""
    designator_font = ""
    comment = ""
    comment_visible = False
    comment_font = ""
    parameters: Dict[str, str] = {}
    visible_parameters: List[str] = []
    pins: List[dict] = []
    footprints: List[str] = []
    current_footprint = ""

    for child_index in children.get(index, ()):
        child = records[child_index]
        kind = child.get("RECORD")
        if kind == RECORD_DESIGNATOR:
            designator = clean_text(child.get("TEXT"))
            designator_font = _font_label(fonts, child.get("FONTID"))
        elif kind == RECORD_PARAMETER:
            name = clean_text(child.get("NAME"))
            value = clean_text(child.get("TEXT"))
            hidden = as_bool(child.get("ISHIDDEN"))
            if name.lower() == "comment":
                comment = value
                comment_visible = not hidden
                comment_font = _font_label(fonts, child.get("FONTID"))
            elif name and value and value != "*":
                parameters[name] = value
                if not hidden:
                    visible_parameters.append(name)
        elif kind == RECORD_PIN:
            pins.append(
                {
                    "number": clean_text(child.get("DESIGNATOR")),
                    "name": clean_text(child.get("NAME")),
                    "electrical": PIN_ELECTRICAL_TYPES.get(as_int(child.get("ELECTRICAL")), "input"),
                    "part": as_int(child.get("OWNERPARTID"), 1),
                }
            )
        elif kind == RECORD_IMPLEMENTATION_LIST:
            for model_index in children.get(child_index, ()):
                model = records[model_index]
                if model.get("RECORD") != RECORD_IMPLEMENTATION:
                    continue
                if model.get("MODELTYPE", "").upper() != "PCBLIB":
                    continue
                model_name = clean_text(model.get("MODELNAME"))
                if not model_name:
                    continue
                footprints.append(model_name)
                if as_bool(model.get("ISCURRENT")):
                    current_footprint = model_name

    if not current_footprint and footprints:
        current_footprint = footprints[0]

    return {
        "designator": designator,
        "lib_ref": clean_text(record.get("LIBREFERENCE")),
        "design_item_id": clean_text(record.get("DESIGNITEMID")),
        "description": clean_text(record.get("COMPONENTDESCRIPTION")),
        "library": clean_text(record.get("SOURCELIBRARYNAME")),
        "library_kind": _library_kind(record),
        "db_table": clean_text(record.get("DATABASETABLENAME")),
        "unique_id": clean_text(record.get("UNIQUEID")),
        "kind": as_int(record.get("COMPONENTKIND")),
        "x_mil": sch_coordinate_mil(record, "LOCATION.X"),
        "y_mil": sch_coordinate_mil(record, "LOCATION.Y"),
        "rotation": as_int(record.get("ORIENTATION")) * 90,
        "mirrored": as_bool(record.get("ISMIRRORED")),
        "part": as_int(record.get("CURRENTPARTID"), 1),
        "part_count": max(as_int(record.get("PARTCOUNT"), 2) - 1, 1),
        "comment": comment,
        "comment_text": _resolve_comment(comment, parameters),
        "comment_visible": comment_visible,
        "parameters": parameters,
        "visible_parameters": sorted(visible_parameters),
        "footprint": current_footprint,
        "footprints": footprints,
        "pins": pins,
        "fonts": {"designator": designator_font, "comment": comment_font},
    }


def _sheet_symbol(record: Dict[str, str], index: int, children: Dict[int, List[int]], records: List[Dict[str, str]]) -> dict:
    name = ""
    file_name = ""
    entries = []
    for child_index in children.get(index, ()):
        child = records[child_index]
        kind = child.get("RECORD")
        if kind == RECORD_SHEET_NAME:
            name = clean_text(child.get("TEXT"))
        elif kind == RECORD_SHEET_FILE_NAME:
            file_name = clean_text(child.get("TEXT"))
        elif kind == RECORD_SHEET_ENTRY:
            entries.append(
                {
                    "name": clean_text(child.get("NAME")),
                    "io": PORT_IO_TYPES.get(as_int(child.get("IOTYPE")), "unspecified"),
                    "side": as_int(child.get("SIDE")),
                    "harness": clean_text(child.get("HARNESSTYPE")),
                }
            )
    return {
        "designator": name,
        "file": file_name,
        "unique_id": clean_text(record.get("UNIQUEID")),
        "width_mil": sch_coordinate_mil(record, "XSIZE"),
        "height_mil": sch_coordinate_mil(record, "YSIZE"),
        "fill_color": color_to_hex(record.get("AREACOLOR")),
        "entries": entries,
    }


def read_schdoc(path) -> dict:
    """Extract everything the design-memory tools use from one schematic sheet."""
    path = Path(path)
    file_header, records = read_sch_records(path)

    children: Dict[int, List[int]] = defaultdict(list)
    for index, record in enumerate(records):
        owner = record.get("OWNERINDEX")
        if owner is not None:
            children[as_int(owner)].append(index)

    sheet_record: Dict[str, str] = {}
    sheet_index = 0
    for index, record in enumerate(records):
        if record.get("RECORD") == RECORD_SHEET:
            sheet_record = record
            sheet_index = index
            break
    fonts = _font_table(sheet_record)

    template_indexes = {index for index, record in enumerate(records) if record.get("RECORD") == RECORD_TEMPLATE}

    def is_sheet_level(record: Dict[str, str]) -> bool:
        owner = record.get("OWNERINDEX")
        return owner is None or as_int(owner) == sheet_index

    def owned_by_template(record: Dict[str, str]) -> bool:
        owner = record.get("OWNERINDEX")
        return owner is not None and as_int(owner) in template_indexes

    components: List[dict] = []
    power_ports: List[dict] = []
    net_labels: List[dict] = []
    ports: List[dict] = []
    sheet_symbols: List[dict] = []
    harness_connectors: List[dict] = []
    texts: List[dict] = []
    boxes: List[dict] = []
    directives: List[dict] = []
    title_parameters: Dict[str, str] = {}
    counts: Counter = Counter()
    wire_styles: Counter = Counter()
    font_usage: Dict[str, Counter] = defaultdict(Counter)
    color_usage: Dict[str, Counter] = defaultdict(Counter)

    for index, record in enumerate(records):
        kind = record.get("RECORD")
        if kind == RECORD_COMPONENT:
            component = _component(record, index, children, records, fonts)
            components.append(component)
            if component["fonts"]["designator"]:
                font_usage["designator"][component["fonts"]["designator"]] += 1
            if component["fonts"]["comment"]:
                font_usage["comment"][component["fonts"]["comment"]] += 1
        elif kind == RECORD_POWER_PORT:
            style = POWER_PORT_STYLES.get(as_int(record.get("STYLE")), f"style_{record.get('STYLE')}")
            power_ports.append(
                {
                    "net": clean_text(record.get("TEXT")),
                    "style": style,
                    "rotation": as_int(record.get("ORIENTATION")) * 90,
                    "show_net_name": as_bool(record.get("SHOWNETNAME")),
                    "off_sheet": as_bool(record.get("ISCROSSSHEETCONNECTOR")),
                    "x_mil": sch_coordinate_mil(record, "LOCATION.X"),
                    "y_mil": sch_coordinate_mil(record, "LOCATION.Y"),
                }
            )
            font_usage["power_port"][_font_label(fonts, record.get("FONTID"))] += 1
            color_usage["power_port"][color_to_hex(record.get("COLOR"))] += 1
        elif kind == RECORD_NET_LABEL:
            net_labels.append(
                {
                    "text": clean_text(record.get("TEXT")),
                    "rotation": as_int(record.get("ORIENTATION")) * 90,
                    "x_mil": sch_coordinate_mil(record, "LOCATION.X"),
                    "y_mil": sch_coordinate_mil(record, "LOCATION.Y"),
                }
            )
            font_usage["net_label"][_font_label(fonts, record.get("FONTID"))] += 1
            color_usage["net_label"][color_to_hex(record.get("COLOR"))] += 1
        elif kind == RECORD_PORT:
            ports.append(
                {
                    "name": clean_text(record.get("NAME")),
                    "io": PORT_IO_TYPES.get(as_int(record.get("IOTYPE")), "unspecified"),
                    "style": as_int(record.get("STYLE")),
                    "harness": clean_text(record.get("HARNESSTYPE")),
                    "fill_color": color_to_hex(record.get("AREACOLOR")),
                }
            )
            font_usage["port"][_font_label(fonts, record.get("FONTID"))] += 1
        elif kind == RECORD_SHEET_SYMBOL:
            sheet_symbols.append(_sheet_symbol(record, index, children, records))
        elif kind == RECORD_HARNESS_CONNECTOR:
            harness_type = ""
            entries = []
            for child_index in children.get(index, ()):
                child = records[child_index]
                if child.get("RECORD") == RECORD_HARNESS_TYPE:
                    harness_type = clean_text(child.get("TEXT"))
                elif child.get("RECORD") == RECORD_HARNESS_ENTRY:
                    entries.append(clean_text(child.get("NAME")))
            harness_connectors.append({"type": harness_type, "entries": entries})
        elif kind == RECORD_PARAMETER_SET:
            directives.append(
                {
                    "name": clean_text(record.get("NAME")),
                    "parameters": {
                        clean_text(records[child_index].get("NAME")): clean_text(records[child_index].get("TEXT"))
                        for child_index in children.get(index, ())
                        if records[child_index].get("RECORD") == RECORD_PARAMETER
                    },
                }
            )
        elif kind == RECORD_PARAMETER and is_sheet_level(record):
            name = clean_text(record.get("NAME"))
            if name:
                title_parameters[name] = clean_text(record.get("TEXT"))
        elif kind in (RECORD_LABEL, RECORD_TEXT_FRAME, RECORD_NOTE):
            if is_sheet_level(record) and not owned_by_template(record):
                content = clean_text(record.get("TEXT")).replace("~1", "\n")
                if content:
                    entry = {
                        "kind": {RECORD_LABEL: "label", RECORD_TEXT_FRAME: "frame", RECORD_NOTE: "note"}[kind],
                        "text": content,
                        "font": _font_label(fonts, record.get("FONTID")),
                        "color": color_to_hex(record.get("COLOR")),
                    }
                    if kind == RECORD_LABEL:
                        entry["x_mil"] = sch_coordinate_mil(record, "LOCATION.X")
                        entry["y_mil"] = sch_coordinate_mil(record, "LOCATION.Y")
                    else:
                        # For a frame COLOR is the border's colour; the text has its own.
                        entry.update(_rectangle_mil(record))
                        entry["border"] = as_bool(record.get("SHOWBORDER"))
                        entry["line_width"] = as_int(record.get("LINEWIDTH"))
                        entry["solid"] = as_bool(record.get("ISSOLID"))
                        entry["text_color"] = color_to_hex(record.get("TEXTCOLOR", "0"))
                        entry["margin_mil"] = sch_coordinate_mil(record, "TEXTMARGIN")
                        entry["unique_id"] = clean_text(record.get("UNIQUEID"))
                    texts.append(entry)
                    font_usage["text"][_font_label(fonts, record.get("FONTID"))] += 1
        elif kind == RECORD_RECTANGLE:
            if is_sheet_level(record) and not owned_by_template(record):
                box = _rectangle_mil(record)
                box["color"] = color_to_hex(record.get("COLOR", "0"))
                box["line_width"] = as_int(record.get("LINEWIDTH"))
                box["solid"] = as_bool(record.get("ISSOLID"))
                box["unique_id"] = clean_text(record.get("UNIQUEID"))
                boxes.append(box)
        elif kind == RECORD_WIRE:
            counts["wires"] += 1
            wire_styles[(color_to_hex(record.get("COLOR")), as_int(record.get("LINEWIDTH")))] += 1
        elif kind == RECORD_JUNCTION:
            counts["junctions"] += 1
        elif kind == RECORD_NO_ERC:
            counts["no_erc"] += 1
        elif kind == RECORD_BUS:
            counts["buses"] += 1
        elif kind == RECORD_BUS_ENTRY:
            counts["bus_entries"] += 1
        elif kind == RECORD_SIGNAL_HARNESS:
            counts["signal_harnesses"] += 1
        elif kind == RECORD_IMAGE:
            counts["images"] += 1
        elif kind == RECORD_COMPILE_MASK:
            counts["compile_masks"] += 1

    blankets: List[dict] = []
    for record in read_sch_additional(path):
        if record.get("RECORD") != RECORD_BLANKET:
            continue
        blanket = _rectangle_mil(record)
        blanket["color"] = color_to_hex(record.get("COLOR", "0"))
        blanket["collapsed"] = as_bool(record.get("ISCOLLAPSED"))
        blanket["unique_id"] = clean_text(record.get("UNIQUEID"))
        blankets.append(blanket)

    counts["components"] = len(components)
    counts["power_ports"] = len(power_ports)
    counts["net_labels"] = len(net_labels)
    counts["ports"] = len(ports)
    counts["sheet_symbols"] = len(sheet_symbols)
    counts["harness_connectors"] = len(harness_connectors)
    counts["directives"] = len(directives)
    counts["texts"] = len(texts)
    counts["boxes"] = len(boxes)
    counts["blankets"] = len(blankets)

    return {
        "file": path.name,
        "name": path.stem,
        "format": clean_text(file_header.get("HEADER")),
        "sheet": _sheet_settings(sheet_record, fonts),
        "title_parameters": title_parameters,
        "components": components,
        "power_ports": power_ports,
        "net_labels": net_labels,
        "ports": ports,
        "sheet_symbols": sheet_symbols,
        "harness_connectors": harness_connectors,
        "directives": directives,
        "texts": texts,
        "boxes": boxes,
        "blankets": blankets,
        "counts": dict(counts),
        "wire_styles": [
            {"color": color, "line_width": line_width, "count": count}
            for (color, line_width), count in wire_styles.most_common()
        ],
        "font_usage": {kind: dict(usage.most_common()) for kind, usage in font_usage.items()},
        "color_usage": {kind: dict(usage.most_common()) for kind, usage in color_usage.items()},
    }
