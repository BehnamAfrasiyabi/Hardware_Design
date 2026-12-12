"""What differs between two saves of a board (.PcbDoc): the proof that an edit changed what it was meant to
change and nothing else.

Altium writes a board anew with every save. Parts and embedded models change their order, a part that was
replaced gets a new id, and a net that was edited is cut into other segments. Neither the bytes nor the order of
the records is therefore a measure. This module compares what the two files hold:

* parts by designator, with every field of their record (footprint, place, angle, side, height, source fields);
* pads, vias, texts, arcs, fills and regions as sets, each with the part that owns it;
* routed tracks as copper: the collinear pieces of a net on a layer are joined before they are compared, so a net
  that was only cut differently is the same; pieces of no length are counted apart;
* the parameters of every part, and whether they are the part's own or were written into a variant's set (Altium's
  comparison of the project sees only the part's own); the members of every class; rules, nets and pours;
* the embedded 3D models by their id, and the 3D bodies with their place.

    report = changes(before, after)
    report["same"]                  # nothing differs in what is compared
    print(render(report))

What is not compared is named in ``report["not_compared"]``.
"""

from __future__ import annotations

import hashlib
import math
import re
import struct
from collections import Counter
from pathlib import Path
from typing import Dict, Iterable, List, Tuple

from ..cfb import CompoundFile
from . import pcbgeom
from .pcbdoc import CLASS_KINDS, read_property_records
from .records import clean_text

PART_FIELDS_IGNORED = {"UNIQUEID", "SELECTION"}          # the id is new when a part is placed anew; said in the notes
RECORD_FIELDS_IGNORED = {"SELECTION", "UNIQUEID", "DATE", "TIME", "FILENAME"}   # of rules, pours and the board record
JOIN_TOLERANCE = 0.001                                   # mm: pieces of one line that touch or overlap are one piece
NOT_COMPARED = ["dimensions", "embedded fonts", "the view, the grids and the options of the board record (its outline, origin and layer stack are compared)"]
_MEMBER = re.compile(r"^M\d+$")
# of the board record: the outline, the origin and the layer stack; the rest is the view and caches of the last session
_BOARD_FIELD = re.compile(r"^(ORIGIN[XY]|(KIND|VX|VY|CX|CY|SA|EA|R)\d+|V9_STACK_LAYER\d+_.*|LAYER\d+(NAME|COPTHICK|DIELHEIGHT|DIELCONST|DIELMATERIAL|DIELTYPE))$")


def _near(values: Iterable[float], digits: int = 3) -> Tuple[float, ...]:
    return tuple(round(value, digits) for value in values)


# ------------------------------------------------------------- copper as shapes


def _union(first, second, tolerance: float):
    """The one piece two segments make when they lie on one line and touch or overlap, else None."""
    length_first = math.hypot(first[1][0] - first[0][0], first[1][1] - first[0][1])
    length_second = math.hypot(second[1][0] - second[0][0], second[1][1] - second[0][1])
    base, other, length = (first, second, length_first) if length_first >= length_second else (second, first, length_second)
    ux, uy = (base[1][0] - base[0][0]) / length, (base[1][1] - base[0][1]) / length
    along = []
    for point in other:
        dx, dy = point[0] - base[0][0], point[1] - base[0][1]
        if abs(dx * uy - dy * ux) > tolerance:
            return None
        along.append(dx * ux + dy * uy)
    if min(along) > length + tolerance or max(along) < -tolerance:
        return None
    ends = sorted([(0.0, base[0]), (length, base[1]), (along[0], other[0]), (along[1], other[1])])
    return (ends[0][1], ends[-1][1])


def joined(segments: Iterable[Tuple[Tuple[float, float], Tuple[float, float]]], tolerance: float = JOIN_TOLERANCE):
    """Collinear segments that touch or overlap, joined into the longest pieces: ``(pieces, specks)``.

    ``pieces``: sorted ``((x1, y1), (x2, y2))`` with the smaller end first, rounded to a micrometre. ``specks``: how
    many segments had no length (Altium leaves such pieces behind when it cuts a net). Whether two pieces lie on
    one line is measured at the pieces themselves, since the direction of a short piece is known only roughly.
    """
    pieces: List[tuple] = []
    specks = 0
    for start, end in segments:
        if math.hypot(end[0] - start[0], end[1] - start[1]) < tolerance:
            specks += 1
            continue
        piece = (tuple(start), tuple(end))
        absorbed = True
        while absorbed:
            absorbed = False
            for index, other in enumerate(pieces):
                union = _union(piece, other, tolerance)
                if union is not None:
                    piece = union
                    del pieces[index]
                    absorbed = True
                    break
        pieces.append(piece)
    return sorted(tuple(sorted([_near(piece[0]), _near(piece[1])])) for piece in pieces), specks


# ----------------------------------------------------------------- one board


class _Save:
    """What one saved board holds, in a form two saves can be compared in."""

    def __init__(self, path) -> None:
        self.path = Path(path)
        self.board = pcbgeom.read_board(self.path)
        self.document = CompoundFile(self.path)
        self.records = read_property_records(self.document.read_or_empty("Components6/Data"))
        self.designator = {index: part.designator for index, part in enumerate(self.board.components)}
        self.specks = 0

    def owner(self, index: int) -> str:
        return self.designator.get(index, "")

    # parts ---------------------------------------------------------------
    def parts(self) -> Dict[str, Dict[str, str]]:
        found: Dict[str, Dict[str, str]] = {}
        for index, record in enumerate(self.records):
            name = self.owner(index) or clean_text(record.get("SOURCEDESIGNATOR")) or f"#{index}"
            found[name if name not in found else f"{name}#{index}"] = record
        return found

    # objects -------------------------------------------------------------
    def objects(self) -> Dict[str, Counter]:
        board = self.board
        free: Dict[tuple, list] = {}
        owned = Counter()
        poured = Counter()
        for track in board.tracks:
            if track.in_polygon:
                poured[(track.net, track.layer)] += 1
            elif track.component >= 0:
                owned[(self.owner(track.component), track.layer, tuple(sorted([_near(track.start), _near(track.end)])), round(track.width, 3), track.keepout)] += 1
            else:
                free.setdefault((track.net, track.layer, round(track.width, 3), track.keepout), []).append((track.start, track.end))
        copper = Counter()
        for key, segments in free.items():
            pieces, specks = joined(segments)
            self.specks += specks
            for piece in pieces:
                copper[key + (piece,)] += 1
        return {
            "pads": Counter(
                (self.owner(pad.component), pad.name, pad.net, _near((pad.x, pad.y)), pad.layer, _near(pad.top), _near(pad.bottom), round(pad.hole, 3),
                 pad.shape_top, pad.shape_bottom, round(pad.rotation % 360.0, 2), pad.plated, pad.mask_manual, round(pad.mask_expansion, 3) if pad.mask_manual else 0.0)
                for pad in board.pads
            ),
            "vias": Counter((via.net, _near((via.x, via.y)), round(via.diameter, 3), round(via.hole, 3), via.tented_top, via.tented_bottom) for via in board.vias),
            "routed tracks": copper,
            "footprint lines": owned,
            "arcs": Counter(
                (self.owner(arc.component), arc.net, arc.layer, _near(arc.centre), round(arc.radius, 3), round(arc.start_angle % 360.0, 2),
                 round(arc.end_angle % 360.0, 2), round(arc.width, 3), arc.keepout) for arc in board.arcs
            ),
            "texts": Counter(
                (self.owner(text.component), text.content, text.layer, _near((text.x, text.y)), round(text.rotation % 360.0, 2), round(text.height, 3),
                 round(text.stroke, 3), text.is_designator, text.is_comment, text.truetype, text.inverted, text.mirrored) for text in board.texts
            ),
            "fills": Counter((self.owner(fill.component), fill.net, fill.layer, tuple(sorted(_near(corner, 2) for corner in fill.corners)), fill.keepout) for fill in board.fills),
            "regions": Counter(
                (self.owner(region.component), region.net, region.layer, region.name.strip(), region.keepout, region.board_cutout,
                 tuple(sorted(_near(point) for point in region.outline)), len(region.holes)) for region in board.regions if not region.in_polygon
            ),
            "poured regions": Counter(
                (region.net, region.layer, tuple(sorted(_near(point) for point in region.outline)), len(region.holes)) for region in board.regions if region.in_polygon
            ),
            "poured tracks": poured,
            "3D bodies": self.bodies(),
        }

    def bodies(self) -> Counter:
        found = Counter()
        for block in pcbgeom._region_blocks(self.document.read_or_empty("ComponentBodies6/Data"), pcbgeom.RECORD_BODY):
            properties, _ = pcbgeom._region_properties(block)
            found[(
                self.owner(struct.unpack_from("<H", block, 7)[0]), block[0], properties.get("MODEL.NAME", ""),
                properties.get("MODEL.CHECKSUM", "") if properties.get("MODEL.EMBED", "").upper() == "TRUE" else "",
                properties.get("MODEL.2D.X", ""), properties.get("MODEL.2D.Y", ""), properties.get("MODEL.2D.ROTATION", ""),
                properties.get("MODEL.3D.ROTX", ""), properties.get("MODEL.3D.ROTY", ""), properties.get("MODEL.3D.ROTZ", ""), properties.get("MODEL.3D.DZ", ""),
                properties.get("STANDOFFHEIGHT", ""), properties.get("OVERALLHEIGHT", ""),
            )] += 1
        return found

    # parameters ----------------------------------------------------------
    def parameters(self) -> Dict[str, Dict[str, Dict[str, str]]]:
        """Designator -> ``{"": the part's own parameters, variant id: those written into that variant's set}``."""
        by_id = {}
        for index, record in enumerate(self.records):
            if record.get("UNIQUEID"):
                by_id[record["UNIQUEID"]] = self.owner(index)
        found: Dict[str, Dict[str, Dict[str, str]]] = {}
        records = read_property_records(self.document.read_or_empty("PrimitiveParameters/Data"))
        position = 0
        while position < len(records):
            header = records[position]
            count = int(header.get("COUNT", "0") or 0)
            members = records[position + 1 : position + 1 + count]
            position += 1 + count
            if header.get("APPURTENANCE") or not members:
                continue
            part = by_id.get(header.get("PRIMITIVEID", ""), header.get("PRIMITIVEID", ""))
            values = found.setdefault(part, {}).setdefault(header.get("VARIANTGUID", ""), {})
            for member in members:
                values[clean_text(member.get("NAME"))] = clean_text(member.get("VALUE"))
        return found

    # tables --------------------------------------------------------------
    def classes(self) -> Dict[str, List[str]]:
        found = {}
        for record in read_property_records(self.document.read_or_empty("Classes6/Data")):
            members = sorted(clean_text(value) for key, value in record.items() if _MEMBER.match(key))
            try:
                kind = CLASS_KINDS.get(int(record.get("KIND", "")), record.get("KIND", ""))
            except ValueError:
                kind = record.get("KIND", "")
            found[f"{clean_text(record.get('NAME'))} ({kind})"] = members
        return found

    def table(self, stream: str, key: str, prefix_bytes: int = 0, only=None) -> Dict[str, Dict[str, str]]:
        found: Dict[str, Dict[str, str]] = {}
        for index, record in enumerate(read_property_records(self.document.read_or_empty(stream), prefix_bytes)):
            name = (clean_text(record.get(key)) if key else "") or f"record {index}"
            found[name if name not in found else f"{name}#{index}"] = {
                field: value for field, value in record.items()
                if field not in RECORD_FIELDS_IGNORED and "USEDBYPRIMS" not in field and (only is None or only.match(field))
            }
        return found

    def models(self) -> Dict[str, Tuple[str, str]]:
        found = {}
        for index, record in enumerate(read_property_records(self.document.read_or_empty("Models/Data"))):
            stream = f"Models/{index}"
            digest = hashlib.sha256(self.document.read(stream)).hexdigest() if self.document.exists(stream) else ""
            found[record.get("ID", str(index))] = (clean_text(record.get("NAME")), digest)
        return found


# ----------------------------------------------------------------- two saves


def _table_changes(before: Dict[str, dict], after: Dict[str, dict]) -> dict:
    return {
        "gone": sorted(set(before) - set(after)),
        "new": sorted(set(after) - set(before)),
        "changed": {name: sorted(key for key in set(before[name]) | set(after[name]) if before[name].get(key) != after[name].get(key))
                    for name in sorted(set(before) & set(after)) if before[name] != after[name]},
    }


def _empty(table: dict) -> bool:
    return not any(table.values())


def _short(item, limit: int = 220) -> str:
    text = repr(item)
    return text if len(text) <= limit else text[: limit - 4] + " ...)"


def changes(before, after, examples: int = 6) -> dict:
    """What differs between two saves of a board; see the module text for what is compared and how."""
    old, new = _Save(before), _Save(after)
    report: dict = {"before": str(before), "after": str(after), "objects": {}, "notes": [], "not_compared": list(NOT_COMPARED)}

    objects_old, objects_new = old.objects(), new.objects()
    for kind in objects_old:
        only_old, only_new = objects_old[kind] - objects_new[kind], objects_new[kind] - objects_old[kind]
        report["objects"][kind] = {
            "before": sum(objects_old[kind].values()), "after": sum(objects_new[kind].values()),
            "only_before": sum(only_old.values()), "only_after": sum(only_new.values()),
            "examples_before": [_short(item) for item in sorted(only_old, key=repr)[:examples]],
            "examples_after": [_short(item) for item in sorted(only_new, key=repr)[:examples]],
        }
    if old.specks or new.specks:
        report["notes"].append(f"routed pieces of no length: {old.specks} before, {new.specks} after")

    parts_old, parts_new = old.parts(), new.parts()
    report["parts"] = {"gone": sorted(set(parts_old) - set(parts_new)), "new": sorted(set(parts_new) - set(parts_old)), "changed": {}}
    replaced = []
    for name in sorted(set(parts_old) & set(parts_new)):
        first, second = parts_old[name], parts_new[name]
        fields = {key: [first.get(key), second.get(key)] for key in sorted(set(first) | set(second))
                  if key not in PART_FIELDS_IGNORED and first.get(key) != second.get(key)}
        if fields:
            report["parts"]["changed"][name] = fields
        if first.get("UNIQUEID") != second.get("UNIQUEID"):
            replaced.append(name)
    if replaced:
        report["notes"].append("placed anew (the part has a new id): " + ", ".join(replaced[:20]) + (f" and {len(replaced) - 20} more" if len(replaced) > 20 else ""))

    parameters_old, parameters_new = old.parameters(), new.parameters()
    report["parameters"] = {}
    for name in sorted(set(parameters_old) | set(parameters_new)):
        own_old, own_new = parameters_old.get(name, {}).get("", {}), parameters_new.get(name, {}).get("", {})
        entry = {
            "gone": sorted(set(own_old) - set(own_new)), "new": sorted(set(own_new) - set(own_old)),
            "changed": sorted(key for key in set(own_old) & set(own_new) if own_old[key] != own_new[key]),
            "in_a_variant_before": sorted(key for variant, values in parameters_old.get(name, {}).items() if variant for key in values),
            "in_a_variant_after": sorted(key for variant, values in parameters_new.get(name, {}).items() if variant for key in values),
        }
        if entry["gone"] or entry["new"] or entry["changed"] or entry["in_a_variant_before"] != entry["in_a_variant_after"]:
            report["parameters"][name] = entry

    classes_old, classes_new = old.classes(), new.classes()
    report["classes"] = {
        name: {"gone": sorted(set(classes_old.get(name, [])) - set(classes_new.get(name, []))), "new": sorted(set(classes_new.get(name, [])) - set(classes_old.get(name, [])))}
        for name in sorted(set(classes_old) | set(classes_new)) if classes_old.get(name) != classes_new.get(name)
    }
    report["rules"] = _table_changes(old.table("Rules6/Data", "NAME", 2), new.table("Rules6/Data", "NAME", 2))
    report["pours"] = _table_changes(old.table("Polygons6/Data", "NAME"), new.table("Polygons6/Data", "NAME"))
    report["board"] = _table_changes(old.table("Board6/Data", "", only=_BOARD_FIELD), new.table("Board6/Data", "", only=_BOARD_FIELD))
    nets_old, nets_new = set(old.board.nets), set(new.board.nets)
    report["nets"] = {"gone": sorted(nets_old - nets_new), "new": sorted(nets_new - nets_old)}
    models_old, models_new = old.models(), new.models()
    report["models"] = {
        "gone": sorted(models_old[key][0] for key in set(models_old) - set(models_new)),
        "new": sorted(models_new[key][0] for key in set(models_new) - set(models_old)),
        "other_bytes": sorted(models_old[key][0] for key in set(models_old) & set(models_new) if models_old[key][1] != models_new[key][1]),
    }
    if old.board.warnings or new.board.warnings:
        report["notes"].append("streams that could not be read: " + "; ".join((old.board.warnings + new.board.warnings)[:4]))

    report["same"] = (
        all(not kind["only_before"] and not kind["only_after"] for kind in report["objects"].values())
        and _empty(report["parts"]) and not report["parameters"] and not report["classes"] and _empty(report["rules"]) and _empty(report["pours"])
        and _empty(report["board"]) and _empty(report["nets"]) and _empty(report["models"])
    )
    return report


def render(report: dict, examples: int = 4) -> str:
    lines = [f"Board saves: {Path(report['before']).name} -> {Path(report['after']).name}"]
    lines.append("  nothing differs in what is compared" if report["same"] else "  differences:")
    for kind, counts in report["objects"].items():
        if counts["only_before"] or counts["only_after"]:
            lines.append(f"  {kind}: {counts['before']} -> {counts['after']}; {counts['only_before']} only before, {counts['only_after']} only after")
            for item in counts["examples_before"][:examples]:
                lines.append(f"      - {item}")
            for item in counts["examples_after"][:examples]:
                lines.append(f"      + {item}")
    parts = report["parts"]
    for label, names in (("parts gone", parts["gone"]), ("parts new", parts["new"])):
        if names:
            lines.append(f"  {label}: {', '.join(names[:30])}")
    for name, fields in parts["changed"].items():
        lines.append(f"  part {name}: " + "; ".join(f"{key} {values[0]!r} -> {values[1]!r}" for key, values in list(fields.items())[:6]))
    for name, entry in report["parameters"].items():
        words = [f"{len(entry[key])} {label}" for key, label in (("gone", "gone"), ("new", "new"), ("changed", "changed")) if entry[key]]
        if entry["in_a_variant_before"] != entry["in_a_variant_after"]:
            words.append(f"{len(entry['in_a_variant_after'])} held in a variant's set (were {len(entry['in_a_variant_before'])})")
        lines.append(f"  parameters of {name}: " + ", ".join(words))
    for name, entry in report["classes"].items():
        lines.append(f"  class {name}: " + "; ".join(f"{label} {', '.join(entry[key][:12])}" for key, label in (("gone", "lost"), ("new", "gained")) if entry[key]))
    for title in ("rules", "pours", "board", "nets", "models"):
        table = report[title]
        for key, label in (("gone", "gone"), ("new", "new"), ("other_bytes", "with other bytes")):
            if table.get(key):
                lines.append(f"  {title} {label}: {', '.join(table[key][:12])}")
        for name, fields in (table.get("changed") or {}).items():
            lines.append(f"  {title} changed: {name} ({', '.join(fields[:8])})")
    for note in report["notes"]:
        lines.append(f"  note: {note}")
    return "\n".join(lines) + "\n"
