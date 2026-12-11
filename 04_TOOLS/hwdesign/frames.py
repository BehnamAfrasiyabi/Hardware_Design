"""Block frames, block titles and notes of a schematic sheet.

The engineer's sheets separate the functional blocks of a circuit (profile rules
``SCHEMATIC.BLOCK_FRAMES``, ``SCHEMATIC.BLOCK_TITLE`` and ``SCHEMATIC.FRAME_COLOURS``):

* every block stands inside its own Blanket directive, a red dashed frame;
* the block's title is Arial 12 inside a hollow light-grey box at the top-left of the blanket;
* the colour of a frame tells what its text is: grey = the name of the block, blue = a
  description, orange = a warning or something the PCB layout must respect.

This module reads those objects from a sheet, checks a sheet against the rules and writes them.
Writing goes into the file: the eda-agent bridge can create neither a Blanket nor a text frame
without a border, and cannot set a text margin, so the objects are appended as records to the
``FileHeader`` and ``Additional`` streams of the .SchDoc while the document is closed in Altium.
Altium rewrites the whole file in its own form at its next save.

All lengths are mils; rectangles are ``(left, bottom, right, top)``.
"""

from __future__ import annotations

import math
import random
import shutil
import string
import struct
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from .altium.schdoc import read_schdoc
from .cfb import CompoundFile

Rectangle = Tuple[float, float, float, float]


class FramesError(ValueError):
    """A plan that cannot be drawn, or a sheet that cannot take it."""


# ------------------------------------------------------------------ the style

# Altium stores a colour as blue * 65536 + green * 256 + red; the readers report "#RRGGBB".
COLOUR_BLANKET = 255
COLOUR_TITLE = 13026246
COLOUR_NOTE = {"description": 15238730, "warning": 39423}
HEX_TITLES = ("#C6C3C6", "#B7B7B7")   # the grey of the reference sheets, and the grey of his older blocks
HEX_NOTE = {"#4A86E8": "description", "#FF9900": "warning"}
NOTE_ALIASES = {"blue": "description", "orange": "warning", "description": "description", "warning": "warning"}
WHITE = 16777215

LINE_MEDIUM = 2                 # Altium's line width "Medium"
LINE_MEDIUM_WIDTH = 30          # mils it is drawn with
TITLE_FONT = ("Arial", 12)
NOTE_FONT = ("Arial", 10)
TITLE_BOX_HEIGHT = 350
TITLE_BOX_LEFT_INSET = 100      # left edge of the blanket to the title box
TITLE_BOX_TOP_INSET = 150       # top edge of the blanket to the title box
TITLE_TEXT_INSET = (100, 50, 100, 100)   # left, bottom, right, top: text frame inside the title box
NOTE_MARGIN = 20                # text margin of a note frame; Altium adds the border width to it
WIDTH_ALLOWANCE = 1.03          # Altium draws long lines up to 2.5 % wider than the font metrics say
GRID = 50

# One em of Arial in a schematic, in mils per point of the font size; one text line is ten mils
# per point high. Both were measured on Altium's own PDF of a sheet.
ARIAL_EM_PER_POINT = 8.75
LINE_PITCH_PER_POINT = 10.0

# Advance widths of the characters 32 to 126 in thousandths of an em. Arial has the metrics of
# Helvetica, whose widths are published with the PDF core fonts.
_ARIAL_WIDTHS = (
    278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333, 278, 278,
    556, 556, 556, 556, 556, 556, 556, 556, 556, 556, 278, 278, 584, 584, 584, 556,
    1015, 667, 667, 722, 722, 667, 611, 778, 722, 278, 500, 667, 556, 833, 722, 778,
    667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 278, 278, 278, 469, 556,
    333, 556, 556, 500, 556, 556, 278, 556, 556, 222, 222, 500, 222, 833, 556, 556,
    556, 556, 333, 500, 278, 556, 500, 722, 500, 500, 500, 334, 260, 334, 584,
)


def text_width(line: str, size: int) -> float:
    """Width in mils of one line of Arial text as Altium draws it on a schematic."""
    try:
        thousandths = sum(_ARIAL_WIDTHS[ord(character) - 32] for character in line)
    except IndexError:
        raise FramesError(f"text {line!r} holds a character outside printable ASCII") from None
    return thousandths / 1000.0 * ARIAL_EM_PER_POINT * size


def _round_up(value: float, step: int = GRID) -> int:
    return int(math.ceil(value / step - 1e-9) * step)


def title_geometry(title: str, blanket: Sequence[float]) -> Tuple[Rectangle, Rectangle]:
    """The grey box of a block title and the text frame inside it."""
    left, _bottom, _right, top = blanket
    inset_left, inset_bottom, inset_right, inset_top = TITLE_TEXT_INSET
    frame_width = _round_up(text_width(title, TITLE_FONT[1]) + 40)
    box_left = left + TITLE_BOX_LEFT_INSET
    box_top = top - TITLE_BOX_TOP_INSET
    box = (box_left, box_top - TITLE_BOX_HEIGHT, box_left + inset_left + frame_width + inset_right, box_top)
    frame = (box[0] + inset_left, box[1] + inset_bottom, box[2] - inset_right, box[3] - inset_top)
    return box, frame


def note_size(lines: Sequence[str]) -> Tuple[int, int]:
    """Smallest frame on the 50 mil grid that shows the lines without wrapping or clipping.

    Altium starts the text one border width plus the text margin inside the frame, on every side.
    """
    inset = LINE_MEDIUM_WIDTH + NOTE_MARGIN
    widest = max(text_width(line, NOTE_FONT[1]) for line in lines)
    width = _round_up(WIDTH_ALLOWANCE * widest + 2 * inset + 30)
    height = _round_up(len(lines) * NOTE_FONT[1] * LINE_PITCH_PER_POINT + 2 * inset + 20)
    return width, height


# ------------------------------------------------------------------ plans

def resolve_plan(plan: dict) -> List[dict]:
    """Turn a plan into the objects to draw.

    ``plan["blocks"]``: name -> ``{"title": str, "blanket": [left, bottom, right, top]}``.
    ``plan["notes"]``:  name -> ``{"block": name, "kind": "description" | "warning", "lines": [str],
    "left": x, "top": y}``, optionally ``"width"`` and ``"height"`` to make the frame larger than
    its text needs ("blue" and "orange" are accepted for the kind).
    """
    items: List[dict] = []
    blocks = plan.get("blocks") or {}
    for name, block in blocks.items():
        blanket = tuple(block["blanket"])
        box, frame = title_geometry(block["title"], blanket)
        items.append({"what": "blanket", "block": name, "rectangle": blanket})
        items.append({"what": "title_box", "block": name, "rectangle": box})
        items.append({"what": "title_text", "block": name, "rectangle": frame, "lines": [block["title"]]})
    for name, note in (plan.get("notes") or {}).items():
        kind = NOTE_ALIASES.get(str(note.get("kind", "")).lower())
        if kind is None:
            raise FramesError(f"note {name}: kind must be 'description' (blue) or 'warning' (orange)")
        if note.get("block") not in blocks:
            raise FramesError(f"note {name}: block {note.get('block')!r} is not in the plan")
        lines = list(note["lines"])
        if not lines:
            raise FramesError(f"note {name}: no text")
        width, height = note_size(lines)
        width = max(width, note.get("width") or 0)
        height = max(height, note.get("height") or 0)
        rectangle = (note["left"], note["top"] - height, note["left"] + width, note["top"])
        items.append({"what": "note", "name": name, "block": note["block"], "kind": kind, "rectangle": rectangle, "lines": lines})
    return items


def _label(item: dict) -> str:
    return f"{item['what']} {item.get('name') or item['block']}"


def _closer_than(first: Rectangle, second: Rectangle, clearance: float) -> bool:
    return (first[0] < second[2] + clearance and second[0] < first[2] + clearance
            and first[1] < second[3] + clearance and second[1] < first[3] + clearance)


def plan_problems(plan: dict, items: Optional[List[dict]] = None, clearance: int = 50) -> List[str]:
    """What is wrong with a plan's geometry and text; an empty list when it can be drawn."""
    items = resolve_plan(plan) if items is None else items
    blocks = plan.get("blocks") or {}
    problems: List[str] = []
    for item in items:
        left, bottom, right, top = item["rectangle"]
        if any(value % 10 for value in item["rectangle"]):
            problems.append(f"{_label(item)}: {item['rectangle']} is not on the 10 mil grid")
        if right <= left or top <= bottom:
            problems.append(f"{_label(item)}: empty rectangle {item['rectangle']}")
        for line in item.get("lines", []):
            if not line.isascii() or not line.isprintable() or "|" in line or "~" in line:
                problems.append(f"{_label(item)}: {line!r} holds a character a schematic record cannot carry")
    inside = [item for item in items if item["what"] in ("title_box", "note")]
    for item in inside:
        left, bottom, right, top = item["rectangle"]
        b_left, b_bottom, b_right, b_top = blocks[item["block"]]["blanket"]
        if left < b_left + clearance or bottom < b_bottom + clearance or right > b_right - clearance or top > b_top - clearance:
            problems.append(f"{_label(item)} does not fit inside the blanket of {item['block']}")
    for index, first in enumerate(inside):
        for second in inside[index + 1:]:
            if _closer_than(first["rectangle"], second["rectangle"], clearance):
                problems.append(f"{_label(first)} and {_label(second)} are closer than {clearance} mil")
    blankets = [item for item in items if item["what"] == "blanket"]
    for index, first in enumerate(blankets):
        for second in blankets[index + 1:]:
            if _closer_than(first["rectangle"], second["rectangle"], 0) and not (
                _contains(first["rectangle"], second["rectangle"]) or _contains(second["rectangle"], first["rectangle"])
            ):
                problems.append(f"blankets {first['block']} and {second['block']} overlap")
    return problems


def _contains(outer: Rectangle, inner: Rectangle) -> bool:
    return outer[0] <= inner[0] and outer[1] <= inner[1] and outer[2] >= inner[2] and outer[3] >= inner[3]


# ------------------------------------------------------------------ records and streams

def split_records(stream: bytes) -> List[bytes]:
    """The payloads of a schematic stream, each without its length prefix and closing NUL."""
    payloads = []
    offset = 0
    while offset + 4 <= len(stream):
        length = struct.unpack_from("<I", stream, offset)[0]
        if length >> 24:
            raise FramesError("the stream holds a binary record; only plain schematic sheets can be written")
        payloads.append(stream[offset + 4: offset + 4 + length].rstrip(b"\x00"))
        offset += 4 + length
    if offset != len(stream):
        raise FramesError("the stream does not end on a record boundary")
    return payloads


def join_records(payloads: Iterable[bytes]) -> bytes:
    return b"".join(struct.pack("<I", len(payload) + 1) + payload + b"\x00" for payload in payloads)


def _fields(payload: bytes) -> Dict[str, str]:
    """The fields of one record; Altium's keys are not case-sensitive, so they are upper-cased."""
    fields = {}
    for part in payload.split(b"|"):
        key, separator, value = part.partition(b"=")
        if separator:
            fields[key.decode("latin-1").upper()] = value.decode("cp1252", errors="replace")
    return fields


def _key(part: bytes) -> str:
    return part.partition(b"=")[0].decode("latin-1").upper()


def _font_table(sheet_payload: bytes) -> Dict[int, Tuple[str, int, bool]]:
    fields = _fields(sheet_payload)
    table = {}
    for font_id in range(1, int(fields.get("FONTIDCOUNT", "0")) + 1):
        plain = not any(fields.get(f"{style}{font_id}") for style in ("BOLD", "ITALIC", "UNDERLINE", "STRIKEOUT", "ROTATION"))
        table[font_id] = (fields.get(f"FONTNAME{font_id}", ""), int(fields.get(f"SIZE{font_id}", "0")), plain)
    return table


def ensure_font(sheet_payload: bytes, family: str, size: int) -> Tuple[bytes, int]:
    """The id of the plain font in the sheet's font table; the font is added when it is missing."""
    for font_id, (name, font_size, plain) in _font_table(sheet_payload).items():
        if plain and name.lower() == family.lower() and font_size == size:
            return sheet_payload, font_id
    parts = sheet_payload.split(b"|")
    keys = [_key(part) for part in parts]
    if "FONTIDCOUNT" not in keys:
        raise FramesError("the sheet record has no font table")
    count_position = keys.index("FONTIDCOUNT")
    new_id = int(parts[count_position].partition(b"=")[2]) + 1
    font_prefixes = ("SIZE", "FONTNAME", "BOLD", "ITALIC", "UNDERLINE", "STRIKEOUT", "ROTATION")
    font_positions = [
        index for index, key in enumerate(keys)
        if any(key.startswith(prefix) and key[len(prefix):].isdigit() for prefix in font_prefixes)
    ]
    insert_at = (max(font_positions) if font_positions else count_position) + 1
    parts[count_position] = b"FontIdCount=%d" % new_id
    parts[insert_at:insert_at] = [b"Size%d=%d" % (new_id, size), b"FontName%d=%s" % (new_id, family.encode("ascii"))]
    return b"|".join(parts), new_id


def _units(value: float) -> int:
    if value % 10:
        raise FramesError(f"{value} mil is not on the 10 mil grid")
    return int(value // 10)


def _area(rectangle: Sequence[float]) -> str:
    left, bottom, right, top = rectangle
    return f"Location.X={_units(left)}|Location.Y={_units(bottom)}|Corner.X={_units(right)}|Corner.Y={_units(top)}"


def blanket_record(rectangle: Sequence[float], index: int, unique_id: str) -> str:
    left, bottom, right, top = (_units(value) for value in rectangle)
    corners = f"X1={left}|Y1={bottom}|X2={left}|Y2={top}|X3={right}|Y3={top}|X4={right}|Y4={bottom}"
    return (f"|RECORD=225|IndexInSheet={index}|OwnerPartId=-1|{_area(rectangle)}|Color={COLOUR_BLANKET}"
            f"|AreaColor={WHITE}|LineStyle=1|LocationCount=4|{corners}|LineStyleExt=1|UniqueID={unique_id}")


def title_box_record(rectangle: Sequence[float], index: int, unique_id: str) -> str:
    return (f"|RECORD=14|IndexInSheet={index}|OwnerPartId=-1|{_area(rectangle)}|LineWidth={LINE_MEDIUM}"
            f"|Color={COLOUR_TITLE}|AreaColor={COLOUR_TITLE}|UniqueID={unique_id}")


def title_text_record(rectangle: Sequence[float], title: str, font_id: int, index: int, unique_id: str) -> str:
    return (f"|RECORD=28|IndexInSheet={index}|OwnerPartId=-1|{_area(rectangle)}|AreaColor={WHITE}|FontID={font_id}"
            f"|Alignment=1|WordWrap=T|ClipToRect=T|Text={title}|TextMargin_Frac=5|UniqueID={unique_id}")


def note_record(rectangle: Sequence[float], kind: str, lines: Sequence[str], font_id: int, index: int, unique_id: str) -> str:
    return (f"|RECORD=28|IndexInSheet={index}|OwnerPartId=-1|{_area(rectangle)}|LineWidth={LINE_MEDIUM}"
            f"|Color={COLOUR_NOTE[kind]}|AreaColor={WHITE}|FontID={font_id}|ShowBorder=T|Alignment=1|WordWrap=T"
            f"|ClipToRect=T|Text={'~1'.join(lines)}|TextMargin={_units(NOTE_MARGIN)}|UniqueID={unique_id}")


def _with_weight(header_payload: bytes, weight: int) -> bytes:
    parts = header_payload.split(b"|")
    keys = [_key(part) for part in parts]
    if "WEIGHT" in keys:
        parts[keys.index("WEIGHT")] = b"Weight=%d" % weight
    else:
        parts.insert(keys.index("HEADER") + 1, b"Weight=%d" % weight)
    return b"|".join(parts)


_ADDITIONAL_HEADER = b"|HEADER=Protel for Windows - Schematic Capture Binary File Version 5.0"


def build_streams(main_stream: bytes, additional_stream: bytes, items: Sequence[dict], seed=None) -> Tuple[bytes, bytes, List[dict]]:
    """The ``FileHeader`` and ``Additional`` streams with the items appended, and what was added.

    New records go after every existing one, so no owner index changes. They take the next free
    ``IndexInSheet`` values, the blankets first: a blanket is drawn under what stands in it.
    """
    main = split_records(main_stream)
    additional = split_records(additional_stream) if additional_stream else []
    if not additional:
        additional = [_ADDITIONAL_HEADER]
    if any(_fields(payload).get("RECORD") == "225" for payload in additional[1:]):
        raise FramesError("the sheet already has blankets; frames are written to a sheet that has none")

    sheet_position = next((index for index, payload in enumerate(main) if _fields(payload).get("RECORD") == "31"), None)
    if sheet_position is None:
        raise FramesError("no sheet record found: this is not a schematic sheet")
    main[sheet_position], title_font = ensure_font(main[sheet_position], *TITLE_FONT)
    main[sheet_position], note_font = ensure_font(main[sheet_position], *NOTE_FONT)

    taken_ids = set()
    highest_index = -1
    for payload in main + additional:
        fields = _fields(payload)
        if fields.get("UNIQUEID"):
            taken_ids.add(fields["UNIQUEID"])
        if "OWNERINDEX" not in fields and "INDEXINSHEET" in fields:
            highest_index = max(highest_index, int(fields["INDEXINSHEET"]))

    generator = random.Random(seed)

    def new_id() -> str:
        while True:
            candidate = "".join(generator.choice(string.ascii_uppercase) for _ in range(8))
            if candidate not in taken_ids:
                taken_ids.add(candidate)
                return candidate

    added: List[dict] = []
    next_index = highest_index + 1
    order = {"blanket": 0, "title_box": 1, "title_text": 2, "note": 3}
    for item in sorted(items, key=lambda entry: order[entry["what"]]):
        unique_id = new_id()
        if item["what"] == "blanket":
            additional.append(blanket_record(item["rectangle"], next_index, unique_id).encode("cp1252"))
        elif item["what"] == "title_box":
            main.append(title_box_record(item["rectangle"], next_index, unique_id).encode("cp1252"))
        elif item["what"] == "title_text":
            main.append(title_text_record(item["rectangle"], item["lines"][0], title_font, next_index, unique_id).encode("cp1252"))
        else:
            main.append(note_record(item["rectangle"], item["kind"], item["lines"], note_font, next_index, unique_id).encode("cp1252"))
        added.append({"what": item["what"], "block": item["block"], "name": item.get("name", ""),
                      "unique_id": unique_id, "index_in_sheet": next_index, "rectangle": list(item["rectangle"])})
        next_index += 1

    main[0] = _with_weight(main[0], len(main) - 1)
    additional[0] = _with_weight(additional[0], len(additional) - 1)
    return join_records(main), join_records(additional), added


# ------------------------------------------------------------------ the file

def replace_streams(path, replacements: Dict[str, bytes]) -> None:
    """Write whole streams of a compound file in place, with Windows' own structured storage."""
    try:
        import pythoncom
        from win32com import storagecon
    except ImportError as failure:
        raise FramesError(
            "writing into a .SchDoc needs pywin32 on Windows: run the tool with a Python that has it "
            "(py -3.11 -m pip install pywin32)"
        ) from failure
    storage_mode = storagecon.STGM_READWRITE | storagecon.STGM_SHARE_EXCLUSIVE
    stream_mode = storagecon.STGM_CREATE | storagecon.STGM_READWRITE | storagecon.STGM_SHARE_EXCLUSIVE
    storage = pythoncom.StgOpenStorage(str(path), None, storage_mode, None, 0)
    try:
        for name, data in replacements.items():
            stream = storage.CreateStream(name, stream_mode, 0, 0)
            stream.Write(data)
            stream.Commit(storagecon.STGC_DEFAULT)
            del stream
        storage.Commit(storagecon.STGC_DEFAULT)
    finally:
        del storage


def write_frames(
    schdoc_path,
    plan: dict,
    backup_path=None,
    replace: Optional[Callable[[Path, Dict[str, bytes]], None]] = None,
    seed=None,
) -> dict:
    """Append the plan's blankets, titles and notes to a .SchDoc that is closed in Altium.

    The file is copied to ``backup_path`` first. After the write it is read back: the two streams
    must hold exactly the new bytes and every other stream must be unchanged, or the copy is put
    back. Open the sheet in Altium afterwards, look at it, and save it there.
    """
    schdoc_path = Path(schdoc_path)
    items = resolve_plan(plan)
    problems = plan_problems(plan, items)
    if problems:
        raise FramesError("the plan cannot be drawn: " + "; ".join(problems))

    before = CompoundFile(schdoc_path)
    others = {name: before.read(name) for name in before.names() if name not in ("FileHeader", "Additional")}
    new_main, new_additional, added = build_streams(before.read("FileHeader"), before.read_or_empty("Additional"), items, seed)

    backup_path = Path(backup_path) if backup_path else schdoc_path.with_name(schdoc_path.stem + ".before_frames" + schdoc_path.suffix)
    shutil.copy2(schdoc_path, backup_path)
    try:
        (replace or replace_streams)(schdoc_path, {"FileHeader": new_main, "Additional": new_additional})
        after = CompoundFile(schdoc_path)
        intact = (
            after.read("FileHeader") == new_main
            and after.read_or_empty("Additional") == new_additional
            and all(after.exists(name) and after.read(name) == data for name, data in others.items())
        )
        if not intact:
            raise FramesError("the file read back differently from what was written")
    except Exception:
        shutil.copy2(backup_path, schdoc_path)
        raise
    return {"file": str(schdoc_path), "backup": str(backup_path), "added": added}


# ------------------------------------------------------------------ reading and checking

def _rectangle(entry: dict) -> Rectangle:
    return (entry["x1_mil"], entry["y1_mil"], entry["x2_mil"], entry["y2_mil"])


def _point_inside(rectangle: Rectangle, x: float, y: float) -> bool:
    return rectangle[0] <= x <= rectangle[2] and rectangle[1] <= y <= rectangle[3]


def sheet_blocks(sheet: dict) -> dict:
    """Group what ``read_schdoc`` found into blocks: blanket, title, notes and parts.

    An object belongs to the smallest blanket that contains it. A text counts as a title when it
    stands in a hollow grey box, as a description or a warning when its own border or the hollow
    box round it has that colour. Returns ``{"blocks": [...], "outside": {...}}``.
    """
    blankets = sorted((_rectangle(blanket) for blanket in sheet.get("blankets", [])), key=lambda r: (r[2] - r[0]) * (r[3] - r[1]))
    blocks = [{"blanket": list(rectangle), "title": "", "title_font": "", "title_box": None, "notes": [], "components": []} for rectangle in blankets]
    outside = {"components": [], "notes": [], "titles": []}

    def home(rectangle: Rectangle) -> Optional[dict]:
        for block in blocks:
            if _contains(tuple(block["blanket"]), rectangle):
                return block
        return None

    hollow_boxes = [box for box in sheet.get("boxes", []) if not box.get("solid")]
    frames = [entry for entry in sheet.get("texts", []) if entry.get("kind") in ("frame", "note") and "x1_mil" in entry]
    labels = [entry for entry in sheet.get("texts", []) if entry.get("kind") == "label" and "x_mil" in entry]
    boxed = set()

    grey_boxes: Dict[int, List[dict]] = {}
    for box in hollow_boxes:
        box_rectangle = _rectangle(box)
        colour = (box.get("color") or "#000000").upper()
        inside_texts = [entry for entry in frames if _contains(box_rectangle, _rectangle(entry))]
        inside_texts += [entry for entry in labels if _point_inside(box_rectangle, entry["x_mil"], entry["y_mil"])]
        if not inside_texts:
            continue
        for entry in inside_texts:
            boxed.add(id(entry))
        block = home(box_rectangle)
        kind = "grey" if colour in HEX_TITLES else HEX_NOTE.get(colour, "other")
        note = {"kind": kind, "colour": colour, "text": " ".join(entry["text"] for entry in inside_texts),
                "font": inside_texts[0].get("font", ""), "rectangle": list(box_rectangle)}
        if block is None and kind == "grey":
            outside["titles"].append(note["text"])
        elif block is None:
            outside["notes"].append(note)
        elif kind == "grey":
            grey_boxes.setdefault(id(block), []).append(note)
        else:
            block["notes"].append(note)

    # Of the grey boxes of a block, the one nearest to its top-left corner is the title.
    for block in blocks:
        candidates = grey_boxes.get(id(block), [])
        if not candidates:
            continue
        left, top = block["blanket"][0], block["blanket"][3]
        candidates.sort(key=lambda note: math.hypot(note["rectangle"][0] - left, top - note["rectangle"][3]))
        title = candidates[0]
        block["title"], block["title_font"], block["title_box"] = title["text"], title["font"], title["rectangle"]
        block["notes"].extend(candidates[1:])

    for entry in frames:
        if id(entry) in boxed or not entry.get("border"):
            continue
        colour = (entry.get("color") or "#000000").upper()
        note = {"kind": HEX_NOTE.get(colour, "other"), "colour": colour, "text": entry["text"],
                "font": entry.get("font", ""), "rectangle": list(_rectangle(entry))}
        block = home(_rectangle(entry))
        (block["notes"] if block is not None else outside["notes"]).append(note)

    for component in sheet.get("components", []):
        designator = component.get("designator") or component.get("lib_ref") or "?"
        owner = next((block for block in blocks if _point_inside(tuple(block["blanket"]), component["x_mil"], component["y_mil"])), None)
        (owner["components"] if owner is not None else outside["components"]).append(designator)

    blocks.sort(key=lambda block: (-block["blanket"][3], block["blanket"][0]))
    return {"blocks": blocks, "outside": outside}


def check_sheet(sheet: dict) -> List[dict]:
    """Compare one sheet with the frame rules; each finding names the rule it comes from."""
    grouped = sheet_blocks(sheet)
    blocks, outside = grouped["blocks"], grouped["outside"]
    findings: List[dict] = []

    def add(rule: str, level: str, message: str) -> None:
        findings.append({"rule": rule, "level": level, "message": message})

    if sheet.get("components") and not blocks:
        add("SCHEMATIC.BLOCK_FRAMES", "violation", "the sheet has no block frame (Blanket) at all")
    elif outside["components"]:
        add("SCHEMATIC.BLOCK_FRAMES", "violation", "parts outside every block frame: " + ", ".join(sorted(outside["components"])))
    for index, first in enumerate(blocks):
        for second in blocks[index + 1:]:
            a, b = tuple(first["blanket"]), tuple(second["blanket"])
            if _closer_than(a, b, 0) and not (_contains(a, b) or _contains(b, a)):
                add("SCHEMATIC.BLOCK_FRAMES", "violation", f"the frames of '{first['title'] or '?'}' and '{second['title'] or '?'}' overlap")

    for block in blocks:
        left, bottom, right, top = block["blanket"]
        where = f"the block at ({left:g}, {bottom:g})-({right:g}, {top:g})"
        if not block["title"]:
            add("SCHEMATIC.BLOCK_TITLE", "violation", f"{where} has no title in a grey box")
            continue
        box = block["title_box"]
        if not (0 <= box[0] - left <= 300 and 0 <= top - box[3] <= 300):
            add("SCHEMATIC.BLOCK_TITLE", "violation", f"the title '{block['title']}' is not at the top-left of its frame")
        if block["title_font"] and block["title_font"] != f"{TITLE_FONT[0]} {TITLE_FONT[1]}":
            add("SCHEMATIC.BLOCK_TITLE", "note", f"the title '{block['title']}' is {block['title_font']}, not {TITLE_FONT[0]} {TITLE_FONT[1]}")

    loose = list(outside["notes"])
    for block in blocks:
        for note in block["notes"]:
            if note["kind"] == "other":
                loose.append(note)
    for note in loose:
        first_line = note["text"].splitlines()[0][:50] if note["text"] else ""
        if note["kind"] == "other":
            add("SCHEMATIC.FRAME_COLOURS", "note", f"the frame round '{first_line}' is {note['colour']}: not grey, blue or orange")
        else:
            add("SCHEMATIC.BLOCK_FRAMES", "note", f"the {note['kind']} '{first_line}' stands outside every block frame")
    return findings


def describe_sheet(schdoc_path) -> dict:
    """Blocks and findings of one .SchDoc."""
    sheet = read_schdoc(schdoc_path)
    grouped = sheet_blocks(sheet)
    return {"file": sheet["file"], "blocks": grouped["blocks"], "outside": grouped["outside"], "findings": check_sheet(sheet)}


def render_description(description: dict) -> str:
    lines = [f"{description['file']}: {len(description['blocks'])} block(s)"]
    for block in description["blocks"]:
        left, bottom, right, top = block["blanket"]
        lines.append(f"  [{block['title'] or 'no title'}]  ({left:g}, {bottom:g})-({right:g}, {top:g})  {len(block['components'])} part(s)")
        if block["components"]:
            lines.append("      parts: " + ", ".join(sorted(block["components"])))
        for note in block["notes"]:
            first_line = note["text"].splitlines()[0] if note["text"] else ""
            lines.append(f"      {note['kind']}: {first_line}")
    outside = description["outside"]
    if outside["components"]:
        lines.append("  parts outside every frame: " + ", ".join(sorted(outside["components"])))
    if description["findings"]:
        lines.append("findings:")
        for finding in description["findings"]:
            lines.append(f"  {finding['level']:9s} {finding['rule']}: {finding['message']}")
    else:
        lines.append("findings: none")
    return "\n".join(lines)
