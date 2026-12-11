"""Planning model of a schematic sheet: the sheet as data before anything is drawn.

A sheet is planned on the 100 mil grid: parts (each a row of the engineer's database library, or a library symbol
for a part that is not bought), wires, power ports, net labels, sheet ports and No-ERC marks. Where a pin ends is
worked out from the symbol geometry of the library (``altium.schlib``), so a wire is written as ``"U1.7"`` or
``"U1.VIN"`` instead of a coordinate, and a part can be placed by saying which of its pins ends where.

The net list the geometry makes is compared with the one written down for the sheet (``expect``): a misplaced
wire, a short between two names, a pin left open without a No-ERC mark, a wire off the grid or outside the usable
area of the sheet are found by ``Plan.check()`` in milliseconds, before the sheet exists. The planned sheets of a
project are joined as Altium joins them (``planned_netlist``) and written as a list that ``hwd netlist compare``
holds against the drawn sheets and against the board.

    catalog = Catalog.load(workbook, libraries=[symbol_folder], kinds={"R10K": ("0603WAF1002T5E", None)})
    plan = Plan(catalog, "Power", "Power supply", size="A3")
    u1 = plan.add("U", "BUCK", 5000, 6000)
    r1 = plan.add_at("R", "R10K", 1, "U1.FB", rotation=90)     # pin 1 of the resistor on the FB pin
    plan.wire("U1.VIN", (4000, 6300)); plan.rail("+12V", (4000, 6300), rise=200)
    plan.gnd("U1.GND", drop=200)
    plan.expect = {"+12V": ["U1.1"], "GND": ["U1.2", "R1.2"], "_fb": ["U1.5", "R1.1"]}
    problems = plan.check()

Coordinates are mils from the lower left corner of the sheet, x to the right and y up; rotations are 0, 90, 180
and 270 degrees counter-clockwise. A name of ``expect`` that begins with ``_`` stands for a net without a name.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path, PureWindowsPath
from typing import Dict, Iterable, List, Optional

from ..altium import netlist as netlist_module
from ..altium.schlib import pin_end, symbol_table


def _natural(text: str) -> list:
    return [int(piece) if piece.isdigit() else piece for piece in re.split(r"(\d+)", text)]


def rotate_point(point, rotation: int) -> tuple:
    x, y = point
    rotation %= 360
    if rotation == 0:
        return x, y
    if rotation == 90:
        return -y, x
    if rotation == 180:
        return -x, -y
    if rotation == 270:
        return y, -x
    raise ValueError(f"rotation {rotation}: a symbol stands at 0, 90, 180 or 270 degrees")


class Catalog:
    """What a plan may place, by a short name (a kind).

    ``symbols``: ``{(library file name, lib_ref): symbol}`` as ``altium.schlib.symbol_table`` gives it.
    ``rows``: ``{part number: (table name, row)}`` of the database library; a row names its symbol and footprint
    in the columns ``Library Path``, ``Library Ref``, ``Footprint Path`` and ``Footprint Ref``.
    ``kinds``: ``{"R10K": (part number, text to show or None)}``; a part number of the database is a kind too.
    ``symbol_kinds``: parts that are not bought, ``{"TP": (symbol library, lib_ref, footprint, footprint library, text)}``.
    """

    def __init__(self, symbols: Dict[tuple, dict], rows: Optional[Dict[str, tuple]] = None, kinds: Optional[Dict[str, tuple]] = None,
                 symbol_kinds: Optional[Dict[str, tuple]] = None, library_paths: Optional[Dict[str, str]] = None):
        self.symbols = symbols
        self.rows = rows or {}
        self.kinds = dict(kinds or {})
        self.symbol_kinds = dict(symbol_kinds or {})
        self.library_paths = dict(library_paths or {})

    @classmethod
    def load(cls, workbook=None, libraries: Iterable = (), kinds: Optional[Dict[str, tuple]] = None, symbol_kinds: Optional[Dict[str, tuple]] = None) -> "Catalog":
        """From the workbook of the database library and the symbol libraries (files, or folders of .SchLib)."""
        rows: Dict[str, tuple] = {}
        if workbook:
            from .. import libdb

            for sheet_name, sheet_rows in libdb.read_tables(Path(workbook)).items():
                for row in sheet_rows:
                    if row.get("PartNumber"):
                        rows.setdefault(row["PartNumber"], (sheet_name, row))
        paths: Dict[str, str] = {}
        for entry in libraries:
            entry = Path(entry)
            for file in (sorted(entry.glob("*.SchLib")) if entry.is_dir() else [entry]):
                paths[file.name] = str(file)
        return cls(symbol_table(libraries), rows, kinds, symbol_kinds, paths)

    def resolve(self, kind: str) -> dict:
        """Everything a placed part needs to know of its kind."""
        if kind in self.symbol_kinds:
            library, lib_ref, footprint, footprint_library, shown = self.symbol_kinds[kind]
            found = {"table": "", "key": "", "row": {}, "library": library, "lib_ref": lib_ref, "footprint": footprint,
                     "footprint_library": footprint_library, "shown": shown, "library_path": self.library_paths.get(library, library)}
        else:
            part_number, shown = self.kinds.get(kind, (kind, None))
            if part_number not in self.rows:
                known = "a kind of this catalogue" if kind in self.kinds else "neither a kind nor a part number of the database"
                raise KeyError(f"{kind}: {part_number} is not in the database ({known})")
            sheet_name, row = self.rows[part_number]
            library = PureWindowsPath(str(row.get("Library Path") or "")).name
            found = {"table": f"{sheet_name}$", "key": part_number, "row": row, "library": library, "lib_ref": row.get("Library Ref") or "",
                     "footprint": row.get("Footprint Ref") or "", "footprint_library": PureWindowsPath(str(row.get("Footprint Path") or "")).name,
                     "shown": shown, "library_path": self.library_paths.get(library, str(row.get("Library Path") or ""))}
        try:
            found["symbol"] = self.symbols[(found["library"], found["lib_ref"])]
        except KeyError:
            raise KeyError(f"{kind}: no symbol geometry for {found['lib_ref']} in {found['library']}") from None
        return found


class Part:
    """One placed part: where it sits and where its pins end."""

    def __init__(self, catalog: "Catalog", designator: str, kind: str, x: int, y: int, rotation: int = 0, comment=None, fitted: bool = True, note: str = "",
                 mirrored: bool = False):
        self.designator = designator
        self.mirrored = mirrored
        self.kind = kind
        self.x = x
        self.y = y
        self.rotation = rotation
        self.fitted = fitted
        self.note = note
        found = catalog.resolve(kind)
        self.table = found["table"]                      # the table of the database library, "" for a part that is not bought
        self.key = found["key"]                          # its part number there
        self.row = found["row"]
        self.library = found["library"]                  # file name of the symbol library
        self.library_path = found["library_path"]
        self.lib_ref = found["lib_ref"]
        self.footprint = found["footprint"]
        self.footprint_library = found["footprint_library"]
        self.comment = comment if comment is not None else found["shown"]
        self.symbol = found["symbol"]

    def pins(self) -> dict:
        ends = {}
        for pin in self.symbol["pins"]:
            if pin["part"] not in (0, 1) or pin.get("display_mode", 0) != 0:
                continue
            end = pin_end(pin)
            if self.mirrored:
                # Altium mirrors a symbol about its own Y axis before rotating it
                end = (-end[0], end[1])
            dx, dy = rotate_point(end, self.rotation)
            ends.setdefault(pin["designator"], []).append((self.x + dx, self.y + dy))
        return ends

    def pin(self, number) -> tuple:
        ends = self.pins()
        if str(number) not in ends:
            raise KeyError(f"{self.designator}: no pin {number}")
        return ends[str(number)][0]

    def pin_by_name(self, name: str) -> tuple:
        for pin in self.symbol["pins"]:
            if pin["name"].replace("\\", "").upper() == name.upper():
                return self.pin(pin["designator"])
        raise KeyError(f"{self.designator}: no pin named {name}")

    def body_box(self) -> tuple:
        body = self.symbol.get("body") or [0, 0, 0, 0]
        corners = [rotate_point(corner, self.rotation) for corner in ((body[0], body[1]), (body[2], body[1]), (body[2], body[3]), (body[0], body[3]))]
        xs = [self.x + corner[0] for corner in corners]
        ys = [self.y + corner[1] for corner in corners]
        return min(xs), min(ys), max(xs), max(ys)


def origin_for(catalog: "Catalog", kind: str, pin_number, target, rotation: int = 0, mirrored: bool = False) -> tuple:
    """Where a part must be placed for one of its pins to end on ``target``."""
    probe = Part(catalog, "probe", kind, 0, 0, rotation, mirrored=mirrored)
    px, py = probe.pin(pin_number)
    return target[0] - px, target[1] - py


# Where drawing may go on Altium's sheets (mils): inside the border, above the title block row.
USABLE_AREA = {"A4": (400, 1000, 11100, 7300), "A3": (400, 1000, 15100, 10800), "A2": (400, 1000, 21900, 15400)}


def port_width(name: str) -> int:
    """Length of a sheet port that holds its name."""
    return max(500, 100 * ((len(name) * 70 + 250) // 100 + 1))


class Designators:
    """Designators handed out in the order the sheets are planned."""

    def __init__(self):
        self.counters = defaultdict(int)

    def next(self, prefix: str) -> str:
        self.counters[prefix] += 1
        return f"{prefix}{self.counters[prefix]}"


class Plan:
    """One planned sheet."""

    def __init__(self, catalog: "Catalog", name: str, title: str, size: str = "A3", designators: Designators = None):
        self.catalog = catalog
        self.name = name
        self.title = title
        self.size = size
        self.designators = designators or Designators()
        self.parts = {}
        self.wires = []
        self.power = []        # (net, point, style, orientation)
        self.labels = []       # (net, point, orientation)
        self.ios = []          # (name, point, io type, arrow style, side)
        self.no_erc = []       # points
        self.expect = {}       # net -> ["U1.3", ...]
        self.blocks = {}       # frames: name -> {"title", "blanket"}
        self.notes = {}        # frames: name -> {...}
        self.texts = []        # free labels: (text, point)
        self.text_moves = {}   # designator -> {"designator": (x, y), "comment": (x, y)}: lower-left corner of the text
        self.big_labels = []   # free labels of a block diagram: {"text", "x", "y", "size", "colour"}

    # ---- parts
    def add(self, prefix: str, kind: str, x: int, y: int, rotation: int = 0, **options) -> str:
        designator = self.designators.next(prefix)
        self.parts[designator] = Part(self.catalog, designator, kind, x, y, rotation, **options)
        return designator

    def add_at(self, prefix: str, kind: str, pin_number, target, rotation: int = 0, **options) -> str:
        """Place a part so that the given pin ends on ``target`` (a point or a pin reference)."""
        x, y = origin_for(self.catalog, kind, pin_number, self.at(target), rotation, options.get("mirrored", False))
        return self.add(prefix, kind, x, y, rotation, **options)

    def at(self, reference) -> tuple:
        """A point: (x, y), or "U1.7" for the end of a pin, or "U1.VIN" by pin name."""
        if isinstance(reference, str):
            designator, pin_name = reference.split(".", 1)
            part = self.parts[designator]
            try:
                return part.pin(pin_name)
            except KeyError:
                return part.pin_by_name(pin_name)
        return (int(reference[0]), int(reference[1]))

    # ---- wires
    def wire(self, *points, corner: str = "hv") -> None:
        """A wire through the points; two points off-axis get one corner (horizontal first, or "vh")."""
        resolved = [self.at(point) for point in points]
        path = [resolved[0]]
        for point in resolved[1:]:
            last = path[-1]
            if last[0] != point[0] and last[1] != point[1]:
                path.append((point[0], last[1]) if corner == "hv" else (last[0], point[1]))
            path.append(point)
        cleaned = [path[0]]
        for point in path[1:]:
            if point != cleaned[-1]:
                cleaned.append(point)
        if len(cleaned) >= 2:
            self.wires.append(cleaned)

    # ---- power ports
    def port(self, net: str, at, style: str = None, orientation: int = None) -> None:
        point = self.at(at)
        if style is None:
            style = "gnd_power" if "GND" in net.upper() else "bar"
        if orientation is None:
            orientation = 3 if style.startswith("gnd") else 1
        self.power.append((net, point, style, orientation))

    def gnd(self, at, drop: int = 0) -> None:
        """A ground symbol at a point, or ``drop`` mils below it at the end of a wire."""
        point = self.at(at)
        if drop:
            end = (point[0], point[1] - drop)
            self.wire(point, end)
            point = end
        self.port("GND", point)

    def rail(self, net: str, at, rise: int = 0) -> None:
        """A supply bar at a point, or ``rise`` mils above it at the end of a wire."""
        point = self.at(at)
        if rise:
            end = (point[0], point[1] + rise)
            self.wire(point, end)
            point = end
        self.port(net, point, "bar", 1)

    # ---- names
    def label(self, net: str, at, orientation: int = 0) -> None:
        self.labels.append((net, self.at(at), orientation))

    def stub(self, at, dx: int, net: str, label_offset: int = None) -> tuple:
        """A horizontal wire stub from a pin with the net's name on it; returns the far end."""
        start = self.at(at)
        end = (start[0] + dx, start[1])
        self.wire(start, end)
        if label_offset is None:
            label_x = min(start[0], end[0]) + 50 if abs(dx) >= 300 else min(start[0], end[0])
        else:
            label_x = start[0] + label_offset
        self.label(net, (label_x, start[1]))
        return end

    def io(self, name: str, at, io_type: str = "bidirectional", side: str = "left") -> None:
        """A sheet port at the end of a wire. ``side`` says on which side of the point the port body lies."""
        self.ios.append((name, self.at(at), io_type, side))

    def nc(self, at) -> None:
        self.no_erc.append(self.at(at))

    def text(self, text: str, at) -> None:
        self.texts.append((text, self.at(at)))

    def big_label(self, text: str, at, size: int = 24, colour: str = "#FF0000", vertical: bool = False) -> None:
        """A free label in Times New Roman: the name of a block (red, 24) or of a group of wires."""
        self.big_labels.append({"text": text, "x": int(at[0]), "y": int(at[1]), "size": size, "colour": colour, "vertical": vertical})

    def move_text(self, designator: str, comment=None, name=None) -> None:
        """Where the comment and the designator of a part are written, when the symbol's own places
        collide with something: lower-left corners in sheet mils."""
        if designator not in self.parts:
            raise KeyError(designator)
        entry = self.text_moves.setdefault(designator, {})
        if comment is not None:
            entry["comment"] = (int(comment[0]), int(comment[1]))
        if name is not None:
            entry["designator"] = (int(name[0]), int(name[1]))

    # ---- frames
    def block(self, key: str, title: str, x1: int, y1: int, x2: int, y2: int) -> None:
        self.blocks[key] = {"title": title, "blanket": [x1, y1, x2, y2]}

    def note(self, key: str, block: str, kind: str, left: int, top: int, lines: list) -> None:
        self.notes[key] = {"block": block, "kind": kind, "left": left, "top": top, "lines": list(lines)}

    # ---- designators in reading order
    def renumber(self, designators: "Designators") -> dict:
        """Give the parts their final designators: block by block in the order the frames were
        planned, left to right and top to bottom inside a block. Notes name a part as <R12> with the
        designator it had while the sheet was planned; those names follow. Returns {old: new}."""
        frames = [block["blanket"] for block in self.blocks.values()]

        def place(part):
            x1, y1, x2, y2 = part.body_box()
            centre_x, centre_y = (x1 + x2) / 2, (y1 + y2) / 2
            for index, (left, bottom, right, top) in enumerate(frames):
                if left <= centre_x <= right and bottom <= centre_y <= top:
                    return index, int(centre_x // 300), -centre_y
            return len(frames), int(centre_x // 300), -centre_y

        mapping = {}
        for part in sorted(self.parts.values(), key=place):
            prefix = re.match(r"[A-Za-z]+", part.designator).group(0)
            mapping[part.designator] = designators.next(prefix)
        parts = {}
        for old, part in self.parts.items():
            part.designator = mapping[old]
            parts[mapping[old]] = part
        # keep the dictionary in the new order, so that listings read naturally
        self.parts = dict(sorted(parts.items(), key=lambda item: _natural(item[0])))

        def pin(reference: str) -> str:
            name, _dot, number = reference.partition(".")
            return f"{mapping[name]}.{number}"

        self.expect = {net: [pin(reference) for reference in pins] for net, pins in self.expect.items()}
        self.text_moves = {mapping[old]: moves for old, moves in self.text_moves.items()}
        for note in self.notes.values():
            note["lines"] = [re.sub(r"<([A-Za-z]+\d+)>", lambda found: mapping[found.group(1)], line) for line in note["lines"]]
        return mapping

    # ---- netlist
    def pin_points(self) -> dict:
        points = {}
        for designator, part in self.parts.items():
            for number, ends in part.pins().items():
                for index, end in enumerate(ends):
                    points[f"{designator}.{number}" if index == 0 else f"{designator}.{number}#{index}"] = end
        return points

    def segments(self) -> list:
        result = []
        for path in self.wires:
            for first, second in zip(path, path[1:]):
                if first[0] != second[0] and first[1] != second[1]:
                    raise ValueError(f"{self.name}: wire {first} -> {second} is neither horizontal nor vertical")
                result.append((first, second))
        return result

    def netlist(self):
        """(nets, problems): the nets the geometry makes, as Altium joins wires, pins, ports and labels."""
        segments = self.segments()
        parent = {}

        def find(item):
            parent.setdefault(item, item)
            while parent[item] != item:
                parent[item] = parent[parent[item]]
                item = parent[item]
            return item

        def union(first, second):
            root_first, root_second = find(first), find(second)
            if root_first != root_second:
                parent[root_first] = root_second

        problems = []
        for index in range(len(segments)):
            find(("seg", index))
        # a wire end on another wire joins it; two wires crossing in their middles do not
        for index, segment in enumerate(segments):
            for other_index, other in enumerate(segments):
                if index != other_index and any(on_segment(end, other) for end in segment):
                    union(("seg", index), ("seg", other_index))
        pin_points = self.pin_points()
        for reference, point in pin_points.items():
            find(("pin", reference))
            touched = False
            for index, segment in enumerate(segments):
                if on_segment(point, segment):
                    # Altium joins a pin whose end lies on a wire, also in the middle of it
                    union(("pin", reference), ("seg", index))
                    touched = True
            for other_reference, other_point in pin_points.items():
                if other_reference != reference and other_point == point:
                    union(("pin", reference), ("pin", other_reference))
        named_points = [(net, point, "port") for net, point, _style, _orientation in self.power]
        named_points += [(net, point, "label") for net, point, _orientation in self.labels]
        named_points += [(name, point, "io") for name, point, _io, _side in self.ios]
        for number, (net, point, kind) in enumerate(named_points):
            # power ports and net labels of one name are one net on the sheet; a sheet port names
            # only the wire it touches (it joins other sheets through the sheet symbol above)
            node = ("name", net) if kind != "io" else ("io", net, number)
            find(node)
            touched = False
            for index, segment in enumerate(segments):
                if on_segment(point, segment):
                    union(node, ("seg", index))
                    touched = True
            for reference, pin_point in pin_points.items():
                if pin_point == point:
                    union(node, ("pin", reference))
                    touched = True
            if not touched:
                problems.append(f"{kind} {net} at {point} touches nothing")
        groups = defaultdict(lambda: {"pins": [], "names": set(), "ios": set()})
        for item in list(parent):
            root = find(item)
            if item[0] == "pin":
                groups[root]["pins"].append(item[1].split("#")[0])
            elif item[0] == "name":
                groups[root]["names"].add(item[1])
            elif item[0] == "io":
                groups[root]["ios"].add(item[1])
        nets = {}
        for group in groups.values():
            pins = sorted(set(group["pins"]))
            if not pins:
                continue
            if len(group["names"]) > 1:
                problems.append(f"short between {sorted(group['names'])}: {pins}")
            if len(group["ios"]) > 1:
                problems.append(f"two sheet ports {sorted(group['ios'])} on one net: {pins}")
            if group["names"] and group["ios"] and not (group["ios"] <= group["names"]):
                problems.append(f"sheet port {sorted(group['ios'])} sits on the net named {sorted(group['names'])}")
            if group["names"]:
                name = sorted(group["names"])[0]
            elif group["ios"]:
                name = sorted(group["ios"])[0]
            else:
                name = "Net_" + pins[0]
            if name in nets:
                problems.append(f"net {name} is drawn in two pieces that only the name joins: {nets[name]} and {pins}")
                nets[name] = sorted(set(nets[name]) | set(pins))
            else:
                nets[name] = pins
        return nets, problems

    def net_groups(self) -> list:
        """The nets of the sheet with what names each: [{"pins", "power", "labels", "ios"}], the names
        kept apart by kind, for joining the sheets into the netlist of the whole design."""
        segments = self.segments()
        parent = {}

        def find(item):
            parent.setdefault(item, item)
            while parent[item] != item:
                parent[item] = parent[parent[item]]
                item = parent[item]
            return item

        def union(first, second):
            root_first, root_second = find(first), find(second)
            if root_first != root_second:
                parent[root_first] = root_second

        for index in range(len(segments)):
            find(("seg", index))
        for index, segment in enumerate(segments):
            for other_index, other in enumerate(segments):
                if index != other_index and any(on_segment(end, other) for end in segment):
                    union(("seg", index), ("seg", other_index))
        pin_points = self.pin_points()
        for reference, point in pin_points.items():
            find(("pin", reference))
            for index, segment in enumerate(segments):
                if on_segment(point, segment):
                    union(("pin", reference), ("seg", index))
            for other_reference, other_point in pin_points.items():
                if other_reference != reference and other_point == point:
                    union(("pin", reference), ("pin", other_reference))
        named = [("power", net, point) for net, point, _style, _orientation in self.power]
        named += [("label", net, point) for net, point, _orientation in self.labels]
        named += [("io", name, point) for name, point, _io, _side in self.ios]
        for number, (kind, net, point) in enumerate(named):
            # on one sheet a power port joins every other of its name, a label every other label of its name
            node = (kind, net) if kind != "io" else ("io", net, number)
            find(node)
            for index, segment in enumerate(segments):
                if on_segment(point, segment):
                    union(node, ("seg", index))
            for reference, pin_point in pin_points.items():
                if pin_point == point:
                    union(node, ("pin", reference))
        groups = defaultdict(lambda: {"pins": set(), "power": set(), "labels": set(), "ios": set()})
        for item in list(parent):
            root = find(item)
            if item[0] == "pin":
                groups[root]["pins"].add(item[1].split("#")[0])
            elif item[0] == "power":
                groups[root]["power"].add(item[1])
            elif item[0] == "label":
                groups[root]["labels"].add(item[1])
            elif item[0] == "io":
                groups[root]["ios"].add(item[1])
        return [group for group in groups.values() if group["pins"] or group["power"] or group["labels"] or group["ios"]]

    def check(self) -> list:
        """Everything wrong with the sheet: geometry problems and differences from the expected netlist."""
        nets, problems = self.netlist()
        io_names = {name for name, _point, _io, _side in self.ios}
        problems = [
            problem for problem in problems
            if "only the name joins" not in problem or any(f"net {name} is drawn in two pieces" in problem for name in io_names)
        ]
        marked = {point for point in self.no_erc}
        pin_points = self.pin_points()
        expected_groups = {name: frozenset(pins) for name, pins in self.expect.items()}
        drawn_named = {name: frozenset(pins) for name, pins in nets.items() if not name.startswith("Net_")}
        drawn_unnamed = {frozenset(pins) for name, pins in nets.items() if name.startswith("Net_")}
        for name, pins in expected_groups.items():
            if name.startswith("_"):
                if pins not in drawn_unnamed:
                    problems.append(f"unnamed net {sorted(pins)} is not drawn so")
                continue
            if name not in drawn_named:
                problems.append(f"net {name} is expected and not drawn")
            elif drawn_named[name] != pins:
                missing = sorted(pins - drawn_named[name])
                extra = sorted(drawn_named[name] - pins)
                problems.append(f"net {name}: missing {missing}, extra {extra}")
        for name in drawn_named:
            if name not in expected_groups:
                problems.append(f"net {name} is drawn and not expected: {sorted(drawn_named[name])}")
        expected_unnamed = {pins for name, pins in expected_groups.items() if name.startswith("_")}
        for pins in drawn_unnamed:
            if pins in expected_unnamed:
                continue
            if len(pins) == 1:
                reference = next(iter(pins))
                if pin_points[reference] in marked:
                    continue
                problems.append(f"pin {reference} is not connected and has no No-ERC mark")
            else:
                problems.append(f"unnamed net {sorted(pins)} is drawn and not expected")
        for point in marked:
            if point not in pin_points.values():
                problems.append(f"No-ERC mark at {point} is not on a pin end")
        for path in self.wires:
            for point in path:
                if point[0] % 100 or point[1] % 100:
                    problems.append(f"wire point {point} is off the 100 mil grid")
        x1, y1, x2, y2 = USABLE_AREA[self.size]
        outside = []
        for path in self.wires:
            outside += [f"wire point {point}" for point in path if not (x1 <= point[0] <= x2 and y1 <= point[1] <= y2)]
        for designator, part in self.parts.items():
            bx1, by1, bx2, by2 = part.body_box()
            if bx1 < x1 or by1 < y1 or bx2 > x2 or by2 > y2:
                outside.append(f"part {designator}")
        for name, point, _io, side in self.ios:
            far = point[0] + port_width(name) if side == "right" else point[0] - port_width(name)
            if not (x1 <= far <= x2):
                outside.append(f"sheet port {name} (reaches x={far})")
        for key, block in self.blocks.items():
            bx1, by1, bx2, by2 = block["blanket"]
            if bx1 < x1 or by1 < y1 or bx2 > x2 or by2 > y2:
                outside.append(f"frame {key}")
        if outside:
            problems.append(f"outside the usable area of the {self.size} sheet: {outside[:8]}")
        return problems

    # ---- export
    def template(self) -> dict:
        """The sheet in the shape eda-agent's sch_preview_template checks and draws to a picture."""
        parts = []
        for designator, part in self.parts.items():
            parts.append({
                "designator": designator,
                "lib_reference": part.lib_ref,
                "library_path": part.library_path,
                "x": part.x,
                "y": part.y,
                "rotation": part.rotation,
                "value": part.comment or part.key or part.lib_ref,
            })
        nets, _problems = self.netlist()
        wire_nets = {}
        for name, pins in nets.items():
            for pin in pins:
                wire_nets[pin] = name
        wires = [{"net": "", "path": [list(point) for point in path]} for path in self.wires]
        ports = [{"net": net, "at": list(point), "style": style} for net, point, style, _orientation in self.power]
        labels = [{"net": net, "at": list(point)} for net, point, _orientation in self.labels]
        labels += [{"net": name, "at": list(point)} for name, point, _io, _side in self.ios]
        return {"parts": parts, "wires": wires, "ports": ports, "labels": labels}

    def frames_plan(self) -> dict:
        return {"blocks": self.blocks, "notes": self.notes}


def on_segment(point, segment) -> bool:
    (x1, y1), (x2, y2) = segment
    x, y = point
    if x1 == x2 == x:
        return min(y1, y2) <= y <= max(y1, y2)
    if y1 == y2 == y:
        return min(x1, x2) <= x <= max(x1, x2)
    return False


class TopPlan(Plan):
    """The top sheet: a sheet symbol for every child sheet, its entries, and the wires between them."""

    def __init__(self, catalog: "Catalog", name: str, title: str, size: str = "A3", designators: Designators = None):
        super().__init__(catalog, name, title, size, designators)
        self.sheet_symbols = {}     # name -> {"file", "box": (x1, y1, x2, y2), "fill", "title", "entries": [...]}

    def symbol(self, name: str, file_name: str, x1: int, y1: int, x2: int, y2: int, fill: str = "", title: str = "") -> str:
        self.sheet_symbols[name] = {"file": file_name, "box": (x1, y1, x2, y2), "fill": fill, "title": title, "entries": []}
        return name

    def entry(self, symbol: str, name: str, io_type: str, side: str, distance: int) -> tuple:
        """A sheet entry; ``distance`` runs from the top on the left and right sides, from the left on the others."""
        self.sheet_symbols[symbol]["entries"].append({"name": name, "io": io_type, "side": side, "distance": distance})
        return self.entry_point(symbol, name)

    def entry_point(self, symbol: str, name: str) -> tuple:
        x1, y1, x2, y2 = self.sheet_symbols[symbol]["box"]
        for entry in self.sheet_symbols[symbol]["entries"]:
            if entry["name"] == name:
                distance = entry["distance"]
                return {"left": (x1, y2 - distance), "right": (x2, y2 - distance), "top": (x1 + distance, y2), "bottom": (x1 + distance, y1)}[entry["side"]]
        raise KeyError(f"{symbol}: no entry {name}")

    def at(self, reference) -> tuple:
        if isinstance(reference, str):
            symbol, _dot, name = reference.partition(".")
            if symbol in self.sheet_symbols:
                return self.entry_point(symbol, name)
        return super().at(reference)

    def pin_points(self) -> dict:
        points = super().pin_points()
        for symbol, data in self.sheet_symbols.items():
            for entry in data["entries"]:
                points[f"{symbol}.{entry['name']}"] = self.entry_point(symbol, entry["name"])
        return points

    def renumber(self, designators: "Designators") -> dict:
        expect = self.expect
        own = {net: [pin for pin in pins if pin.partition(".")[0] in self.parts] for net, pins in expect.items()}
        others = {net: [pin for pin in pins if pin.partition(".")[0] not in self.parts] for net, pins in expect.items()}
        self.expect = own
        mapping = super().renumber(designators)
        self.expect = {net: self.expect[net] + others[net] for net in expect}
        return mapping


# ------------------------------------------------------------------ the planned sheets together


def planned_groups(plan: Plan) -> List[dict]:
    """The pieces of wiring of a planned sheet in the form ``altium.netlist.join_groups`` joins."""
    symbols = getattr(plan, "sheet_symbols", {})
    sheet = plan.name if plan.name.lower().endswith(".schdoc") else plan.name + ".SchDoc"
    groups = []
    for group in plan.net_groups():
        pins, entries = [], []
        for reference in sorted(group["pins"], key=_natural):
            owner, _dot, name = reference.partition(".")
            if owner in symbols:
                entries.append((symbols[owner]["file"], name))
            else:
                pins.append(reference)
        groups.append({"sheet": sheet, "pins": pins, "power": sorted(group["power"]), "labels": sorted(group["labels"]),
                       "ports": sorted(group["ios"]), "entries": entries})
    return groups


def planned_parts(plans: Iterable[Plan]) -> Dict[str, dict]:
    """The parts of the planned sheets as ``altium.netlist.compare_parts`` reads them."""
    parts: Dict[str, dict] = {}
    for plan in plans:
        for designator, part in plan.parts.items():
            entry = parts.setdefault(designator, {"footprint": part.footprint, "comment": part.comment or "", "sheet": plan.name, "kind": 0, "count": 0})
            entry["count"] += 1
    return parts


def planned_netlist(plans: Iterable[Plan], scope: str = "automatic") -> Dict[str, object]:
    """The net list the planned sheets make together: ``{"nets", "aliases", "parts", "scope", "notes"}``."""
    plans = list(plans)
    groups = [group for plan in plans for group in planned_groups(plan)]
    joined = netlist_module.join_groups(groups, scope)
    joined["parts"] = planned_parts(plans)
    return joined


def save_planned(plans: Iterable[Plan], path, scope: str = "automatic") -> Path:
    """Write the planned net list as the JSON file ``hwd netlist compare <file> <project.PrjPcb>`` reads."""
    joined = planned_netlist(plans, scope)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"nets": joined["nets"], "aliases": joined["aliases"], "parts": joined["parts"], "scope": joined["scope"]},
                               indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def check_all(plans: Iterable[Plan]) -> Dict[str, List[str]]:
    """``check()`` of every sheet, and designators used on two sheets: ``{sheet name: [problems]}``, empty when clean."""
    found: Dict[str, List[str]] = {}
    seen: Dict[str, str] = {}
    for plan in plans:
        problems = list(plan.check())
        for designator in plan.parts:
            if designator in seen:
                problems.append(f"{designator} is also on sheet {seen[designator]}")
            seen[designator] = plan.name
        if problems:
            found[plan.name] = problems
    return found
