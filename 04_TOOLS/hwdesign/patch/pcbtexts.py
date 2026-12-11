"""Fields of the texts of a saved board that the live bridge cannot write: angle, height, stroke font, TrueType
font, inverted rectangle.

``patch_texts`` rewrites those fields in the ``Texts6/Data`` stream of a .PcbDoc that is closed in Altium. The
stream keeps its length and every other stream stays as it is (``storage.overwrite_checked`` proves it, and puts
the copy back otherwise). The records are those Altium 20 to 26 write: a block of at least 44 bytes for the plain
fields, of 252 bytes for fonts and rectangles.

A label says which text and what to change::

    {"designator": "R12", "rotation": 90, "height_mm": 0.8}                  the designator of a part
    {"text": "REV 2.0", "font": "Times New Roman", "italic": true,
     "inverted": true, "rect_w_mm": 10.0, "rect_h_mm": 2.2}                  a free text, found by its exact string
    {"text": "1", "component": true, "near_mm": [12.5, 40.0], "rotation": 0} a text of a footprint, found by string and place

Fields: ``rotation`` (degrees), ``height_mm``, ``stroke_mm``, ``stroke_font`` (1 default, 2 sans serif, 3 serif),
``font`` with ``bold`` and ``italic`` (TrueType), ``inverted``, ``border_mm``, ``rect_w_mm`` with ``rect_h_mm`` and
``justify`` (1 to 9, 5 is the middle). ``count`` is how many texts a label must match (default 1): a label that
matches another number is an error and nothing is written.

The place of a text (X, Y) is written through the bridge, after the angle is right: the anchor of a turned text is
not that of the upright one.
"""

from __future__ import annotations

import math
import struct
from pathlib import Path
from typing import Dict, Iterable, List, Optional

from ..cfb import CompoundFile
from .storage import PatchError, overwrite_checked

UNITS_PER_MM = 10000.0 / 0.0254
STREAM = "Texts6/Data"
FULL_BLOCK = 252
LAYERS = {"top": 33, "bottom": 34}
NO_COMPONENT = 0xFFFF
STROKE_FONTS = {"default": 1, "sans_serif": 2, "serif": 3}


def _units(value_mm: float) -> int:
    return int(round(value_mm * UNITS_PER_MM))


def text_records(data: bytes, wide: Optional[Dict[int, str]] = None) -> List[dict]:
    """Every text record of the stream: where its block starts, its length, and what the block says."""
    found = []
    offset = 0
    while offset < len(data):
        if data[offset] != 5:
            raise PatchError(f"unexpected record type {data[offset]} at byte {offset} of the text stream")
        length = struct.unpack_from("<I", data, offset + 1)[0]
        block = offset + 5
        text_length = struct.unpack_from("<I", data, block + length)[0]
        raw = data[block + length + 4 : block + length + 4 + text_length]
        text = raw[1 : 1 + raw[0]].decode("cp1252", errors="replace") if raw else ""
        record = {"block": block, "length": length, "text": text}
        if length >= 44:
            x, y, height = struct.unpack_from("<3i", data, block + 13)
            if length >= 132 and wide:
                text = wide.get(struct.unpack_from("<i", data, block + 115)[0]) or text
            record.update({
                "text": text, "layer": data[block], "component": struct.unpack_from("<H", data, block + 7)[0],
                "x_mil": x / 10000.0, "y_mil": y / 10000.0, "height_mm": height / UNITS_PER_MM,
                "rotation": struct.unpack_from("<d", data, block + 27)[0], "stroke_mm": struct.unpack_from("<i", data, block + 36)[0] / UNITS_PER_MM,
                "stroke_font": struct.unpack_from("<H", data, block + 25)[0], "is_comment": bool(data[block + 40]), "is_designator": bool(data[block + 41]),
                "truetype": data[block + 43] == 1,
            })
        found.append(record)
        offset = block + length + 4 + text_length
    return found


def apply(data: bytearray, record: dict, label: dict) -> List[str]:
    """Write the fields of one label into one record; returns what was changed."""
    block, length = record["block"], record["length"]
    changed = []
    wants_full = any(key in label for key in ("font", "inverted", "border_mm", "rect_w_mm"))
    if wants_full and length != FULL_BLOCK:
        raise PatchError(f"text '{record['text']}' has a record of {length} bytes: fonts and rectangles are known for records of {FULL_BLOCK} bytes only")
    if "rotation" in label:
        struct.pack_into("<d", data, block + 27, float(label["rotation"]))
        changed.append("rotation")
    if "height_mm" in label:
        struct.pack_into("<i", data, block + 21, _units(label["height_mm"]))
        changed.append("height")
    if "stroke_mm" in label:
        struct.pack_into("<i", data, block + 36, _units(label["stroke_mm"]))
        changed.append("stroke")
    if "stroke_font" in label:
        font = label["stroke_font"]
        struct.pack_into("<H", data, block + 25, int(STROKE_FONTS.get(font, font)))
        changed.append("stroke font")
    font = label.get("font")
    if font:
        name = font.encode("utf-16-le")
        if len(name) > 62:
            raise PatchError(f"font name too long: {font}")
        data[block + 43] = 1
        data[block + 44] = 1 if label.get("bold") else 0
        data[block + 45] = 1 if label.get("italic") else 0
        data[block + 46 : block + 110] = name + bytes(64 - len(name))
        data[block + 160] = 1
        changed.append("font")
    if "inverted" in label:
        data[block + 110] = 1 if label["inverted"] else 0
        changed.append("inverted")
    if "border_mm" in label:
        struct.pack_into("<i", data, block + 111, _units(label["border_mm"]))
        changed.append("border")
    if "rect_w_mm" in label and "rect_h_mm" in label:
        width, height = label["rect_w_mm"], label["rect_h_mm"]
        data[block + 123] = 1
        struct.pack_into("<ii", data, block + 124, _units(width), _units(height))
        data[block + 132] = int(label.get("justify", 5))
        x, y = struct.unpack_from("<ii", data, block + 13)
        rotation = math.radians(struct.unpack_from("<d", data, block + 27)[0])
        # the second point of the record is where the justification holds the text: the middle of the rectangle
        half_w, half_h = _units(width) / 2.0, _units(height) / 2.0
        centre_x = x + half_w * math.cos(rotation) - half_h * math.sin(rotation)
        centre_y = y + half_w * math.sin(rotation) + half_h * math.cos(rotation)
        struct.pack_into("<ii", data, block + 244, int(round(centre_x)), int(round(centre_y)))
        changed.append("rectangle")
    if label.get("like_hand_made", bool(font)) and length == FULL_BLOCK:
        # the values Altium's own dialog leaves in a TrueType text
        data[block + 153 : block + 157] = bytes.fromhex("3fab0000")
        data[block + 230] = 1
        data[block + 240] = 1
    return changed


def _matches(records: List[dict], label: dict, layer: int, origin_mil) -> List[dict]:
    on_layer = [record for record in records if record.get("layer") == layer]
    if "designator" in label:
        return [record for record in on_layer if record["is_designator"] and record["text"] == label["designator"]]
    if label.get("component"):
        near_x, near_y = label["near_mm"]
        near_x, near_y = near_x / 0.0254 + origin_mil[0], near_y / 0.0254 + origin_mil[1]
        reach = float(label.get("within_mm", 0.03)) / 0.0254
        return [
            record for record in on_layer
            if record["text"] == label["text"] and record["component"] != NO_COMPONENT and not record["is_designator"] and not record["is_comment"]
            and abs(record["x_mil"] - near_x) < reach and abs(record["y_mil"] - near_y) < reach
        ]
    return [record for record in on_layer if record["text"] == label["text"] and record["component"] == NO_COMPONENT]


def patch_texts(path, labels: Iterable[dict], side: str = "top", all_free_stroke_font=None, dry_run: bool = False, backup_folder=None, write=None) -> dict:
    """Change texts of a saved board that is closed in Altium. See the module text for the labels.

    ``all_free_stroke_font``: give every free stroke text of the side this stroke font (a name or 1 to 3).
    Returns ``{"written", "backup", "bytes_changed", "report": [...], "problems": [...]}``; with a problem
    nothing is written.
    """
    path = Path(path)
    document = CompoundFile(path)
    data = bytearray(document.read(STREAM))
    from ..altium.pcbgeom import _wide_strings
    from ..altium.pcbdoc import read_property_records
    from ..altium.records import dimension_to_mil

    wide = _wide_strings(document.read_or_empty("WideStrings6/Data"))
    board_record = (read_property_records(document.read_or_empty("Board6/Data")) or [{}])[0]
    origin_mil = (dimension_to_mil(board_record.get("ORIGINX")) or 0.0, dimension_to_mil(board_record.get("ORIGINY")) or 0.0)
    records = text_records(bytes(data), wide)
    layer = LAYERS[side]
    report: List[dict] = []
    problems: List[str] = []
    if all_free_stroke_font:
        font = int(STROKE_FONTS.get(all_free_stroke_font, all_free_stroke_font))
        count = 0
        for record in records:
            if record.get("layer") == layer and record["component"] == NO_COMPONENT and not record["truetype"]:
                struct.pack_into("<H", data, record["block"] + 25, font)
                count += 1
        report.append({"all_free_stroke_font": font, "texts": count})
    for label in labels:
        name = label.get("designator") or label.get("text") or ""
        if "designator" in label:
            label = dict(label, like_hand_made=False)
        elif label.get("component"):
            label = dict(label, like_hand_made=False)
        matches = _matches(records, label, layer, origin_mil)
        wanted = int(label.get("count", 1))
        if len(matches) != wanted:
            problems.append(f"'{name}': {len(matches)} text(s) found on the {side} overlay, {wanted} expected")
            continue
        for record in matches:
            try:
                report.append({"text": name, "changed": apply(data, record, label)})
            except PatchError as failure:
                problems.append(str(failure))
    result = {"written": False, "backup": None, "bytes_changed": 0, "records": len(records), "report": report, "problems": problems}
    if problems or dry_run:
        return result
    outcome = overwrite_checked(path, {STREAM: bytes(data)}, backup_folder=backup_folder, write=write)
    result.update({"written": bool(outcome["backup"]), "backup": outcome["backup"], "bytes_changed": outcome["streams"][STREAM]})
    return result


def labels_from_rows(rows: Iterable[dict], board=None) -> List[dict]:
    """Labels that give each placed designator of ``silk.placements`` its angle, height and stroke.

    With the ``board`` the rows were planned on, only the designators whose angle or size differs are named.
    """
    current = {}
    if board is not None:
        for text in board.texts:
            if text.is_designator and 0 <= text.component < len(board.components):
                current[board.components[text.component].designator] = text
    labels = []
    for row in rows:
        if row.get("role") != "designator":
            continue
        old = current.get(row["text"])
        if old is not None and abs((old.rotation - row["rotation"]) % 360) < 0.01 and abs(old.height - row["height"]) < 0.001 and abs(old.stroke - row["stroke"]) < 0.001:
            continue
        labels.append({"designator": row["text"], "rotation": row["rotation"], "height_mm": row["height"], "stroke_mm": row["stroke"]})
    return labels
