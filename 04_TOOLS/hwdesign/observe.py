"""Turn a corpus record into observations.

An observation is one measured fact about one object: "this sheet uses a
100 mil grid", "this resistor's value is written 10K". The miner aggregates
observations from approved projects into rules; the checker makes the same
observations on a new design and compares them with the approved rules.
Because both sides share this module, a rule can only say something the tools
can also verify.

Each observation key has a ``Spec`` that says how it is aggregated:

``equals``    one value dominates ("the snap grid is 100 mil")
``one_of``    a small palette of values is used ("sheet sizes A4, A3, A2")
``includes``  every object carries at least these items ("resistors have
              Value, Tolerance and Package parameters")
``mapping``   a lookup table ("symbol 'Resistor SMD' is designated R")
"""

from __future__ import annotations

import os
import re
from pathlib import PurePosixPath
from typing import Any, Dict, Iterable, List, NamedTuple, Optional

from .altium.records import dimension_to_mm
from .corpus import designator_prefix, is_ground_net


class Observation(NamedTuple):
    key: str
    value: Any
    where: str
    weight: float = 1.0
    context: str = ""


class Spec(NamedTuple):
    key: str
    category: str
    mode: str  # equals | one_of | includes | mapping
    statement: str  # text with {expected}
    context: str = "none"  # none | always | auto
    checkable: bool = True
    unit: str = "instances"
    min_ratio: float = 0.8
    min_share: float = 0.03
    # The value is made of names taken from the projects (libraries, templates,
    # symbols, footprints). Such names can identify a client or an employer.
    carries_names: bool = False


CATEGORY_PROJECT = "Project structure"
CATEGORY_SHEET = "Schematic sheet setup"
CATEGORY_SCH_STYLE = "Schematic text and colour"
CATEGORY_POWER = "Power ports"
CATEGORY_NETS = "Net naming"
CATEGORY_COMPONENTS = "Components and libraries"
CATEGORY_STACK = "PCB stack-up"
CATEGORY_RULES = "PCB design rules"
CATEGORY_ROUTING = "PCB routing"
CATEGORY_BOARD = "PCB silkscreen, placement and pours"

CATEGORY_ORDER = (
    CATEGORY_PROJECT, CATEGORY_SHEET, CATEGORY_SCH_STYLE, CATEGORY_POWER, CATEGORY_NETS,
    CATEGORY_COMPONENTS, CATEGORY_STACK, CATEGORY_RULES, CATEGORY_ROUTING, CATEGORY_BOARD,
)

# Default-scope design rules worth learning: (rule kind, value key, kind of value, wording).
RULE_FIELDS = (
    ("Clearance", "GAP", "dimension", "Default electrical clearance is {expected} mm."),
    ("Width", "MINLIMIT", "dimension", "Default routing width rule: minimum {expected} mm."),
    ("Width", "PREFEREDWIDTH", "dimension", "Default routing width rule: preferred {expected} mm."),
    ("Width", "MAXLIMIT", "dimension", "Default routing width rule: maximum {expected} mm."),
    ("RoutingVias", "WIDTH", "dimension", "Routing via rule: preferred via diameter {expected} mm."),
    ("RoutingVias", "HOLEWIDTH", "dimension", "Routing via rule: preferred via hole {expected} mm."),
    ("RoutingVias", "MINWIDTH", "dimension", "Routing via rule: minimum via diameter {expected} mm."),
    ("RoutingVias", "MINHOLEWIDTH", "dimension", "Routing via rule: minimum via hole {expected} mm."),
    ("PolygonConnect", "SMDPAD.CONNECTSTYLE", "text", "Polygons connect to SMD pads with style: {expected}."),
    ("PolygonConnect", "THPAD.CONNECTSTYLE", "text", "Polygons connect to through-hole pads with style: {expected}."),
    ("PolygonConnect", "VIA.CONNECTSTYLE", "text", "Polygons connect to vias with style: {expected}."),
    ("PolygonConnect", "SMDPAD.RELIEFCONDUCTORWIDTH", "dimension", "Thermal relief conductor width is {expected} mm."),
    ("PolygonConnect", "SMDPAD.RELIEFENTRIES", "text", "Thermal reliefs use {expected} conductors."),
    ("PolygonConnect", "SMDPAD.AIRGAPWIDTH", "dimension", "Thermal relief air gap is {expected} mm."),
    ("PlaneClearance", "CLEARANCE", "dimension", "Power plane clearance is {expected} mm."),
    ("SolderMaskExpansion", "EXPANSION", "dimension", "Solder mask expansion is {expected} mm."),
    ("PasteMaskExpansion", "EXPANSION", "dimension", "Paste mask expansion is {expected} mm."),
    ("ComponentClearance", "GAP", "dimension", "Component clearance is {expected} mm."),
    ("MinimumAnnularRing", "MINIMUMRING", "dimension", "Minimum annular ring is {expected} mm."),
    ("HoleSize", "MINLIMIT", "dimension", "Minimum hole size is {expected} mm."),
    ("HoleToHoleClearance", "GAP", "dimension", "Hole-to-hole clearance is {expected} mm."),
    ("MinimumSolderMaskSliver", "MINSOLDERMASKWIDTH", "dimension", "Minimum solder mask sliver is {expected} mm."),
    ("SilkToSolderMaskClearance", "MINSILKSCREENTOMASKGAP", "dimension", "Silkscreen to solder mask clearance is {expected} mm."),
    ("RoutingCorners", "CORNERSTYLE", "text", "Routing corner style is {expected}."),
)


def rule_key(kind: str, field: str) -> str:
    return f"pcb.rule.{kind}.{field.replace('.', '_')}".lower()


def _build_specs() -> Dict[str, Spec]:
    specs = [
        # --- project structure
        Spec("prj.folder.schematic", CATEGORY_PROJECT, "equals", "Schematic sheets are kept in the project sub-folder: {expected}."),
        Spec("prj.folder.pcb", CATEGORY_PROJECT, "equals", "The board file is kept in the project sub-folder: {expected}."),
        Spec("prj.output_jobs", CATEGORY_PROJECT, "includes", "Every project has these output job files: {expected}."),
        Spec("prj.hierarchy", CATEGORY_PROJECT, "equals", "Projects are drawn as a {expected} design."),
        Spec("prj.top_sheet.content", CATEGORY_PROJECT, "equals", "The top sheet holds {expected}."),
        Spec("prj.top_sheet.name", CATEGORY_PROJECT, "equals", "The top sheet is named as: {expected}."),
        Spec("prj.sheet_symbol.designator", CATEGORY_PROJECT, "equals", "Sheet symbols are designated as: {expected}."),
        Spec("prj.sheet_name.project_prefix", CATEGORY_PROJECT, "equals", "Sheet file names start with a shared project code: {expected}."),
        Spec("prj.intersheet.harness", CATEGORY_PROJECT, "equals", "Signal harnesses carry grouped signals between sheets: {expected}.", checkable=False),
        Spec("prj.netlist.hierarchymode", CATEGORY_PROJECT, "equals", "Project option 'Net Identifier Scope' (HierarchyMode) is {expected}."),
        Spec("prj.netlist.allowportnetnames", CATEGORY_PROJECT, "equals", "Project option 'Allow Ports to Name Nets' is {expected}."),
        Spec("prj.netlist.allowsheetentrynetnames", CATEGORY_PROJECT, "equals", "Project option 'Allow Sheet Entries to Name Nets' is {expected}."),
        Spec("prj.netlist.powerportnamestakepriority", CATEGORY_PROJECT, "equals", "Project option 'Power Port Names Take Priority' is {expected}."),
        Spec("prj.netlist.appendsheetnumbertolocalnets", CATEGORY_PROJECT, "equals", "Project option 'Append Sheet Numbers to Local Nets' is {expected}."),
        Spec("prj.class_gen.component_class_per_sheet", CATEGORY_PROJECT, "equals", "A component class is generated for each sheet: {expected}."),
        Spec("prj.class_gen.room_per_sheet", CATEGORY_PROJECT, "equals", "A placement room is generated for each sheet: {expected}."),
        # --- sheet setup
        Spec("sch.sheet.size", CATEGORY_SHEET, "one_of", "Schematic sheets use these sizes: {expected}."),
        Spec("sch.sheet.orientation", CATEGORY_SHEET, "equals", "Schematic sheets are {expected}."),
        Spec("sch.sheet.snap_grid_mil", CATEGORY_SHEET, "equals", "The schematic snap grid is {expected} mil."),
        Spec("sch.sheet.visible_grid_mil", CATEGORY_SHEET, "equals", "The schematic visible grid is {expected} mil."),
        Spec("sch.sheet.uses_template", CATEGORY_SHEET, "equals", "Every sheet is based on a sheet template (.SchDot): {expected}."),
        Spec("sch.sheet.template_by_size", CATEGORY_SHEET, "mapping", "Each sheet size has its own template: {expected}.", carries_names=True),
        Spec("sch.sheet.title_filled", CATEGORY_SHEET, "includes", "These title-block parameters are filled in on every sheet: {expected}."),
        # --- schematic text and colour
        Spec("sch.sheet.system_font", CATEGORY_SCH_STYLE, "equals", "The sheet system font is {expected}."),
        Spec("sch.font.net_label", CATEGORY_SCH_STYLE, "equals", "Net labels are written in {expected}."),
        Spec("sch.font.designator", CATEGORY_SCH_STYLE, "equals", "Designators are written in {expected}."),
        Spec("sch.font.comment", CATEGORY_SCH_STYLE, "equals", "Component comments are written in {expected}."),
        Spec("sch.font.power_port", CATEGORY_SCH_STYLE, "equals", "Power port names are written in {expected}."),
        Spec("sch.wire.style", CATEGORY_SCH_STYLE, "equals", "Wires are drawn as: {expected}."),
        Spec("sch.color.net_label", CATEGORY_SCH_STYLE, "equals", "Net labels are coloured {expected}."),
        # --- power ports
        Spec("sch.power.ground_style", CATEGORY_POWER, "equals", "Ground nets use the power port style: {expected}."),
        Spec("sch.power.rail_style", CATEGORY_POWER, "equals", "Supply rails use the power port style: {expected}."),
        Spec("sch.power.ground_rotation", CATEGORY_POWER, "equals", "Ground ports are drawn at {expected} degrees (270 = pointing down)."),
        Spec("sch.power.rail_rotation", CATEGORY_POWER, "equals", "Supply rail ports are drawn at {expected} degrees (90 = pointing up)."),
        Spec("sch.power.rail_name", CATEGORY_POWER, "equals", "Supply rails are named in the form: {expected}."),
        Spec("sch.power.ground_name", CATEGORY_POWER, "one_of", "Ground nets are named: {expected}.", min_share=0.05, carries_names=True),
        # --- net naming
        Spec("sch.net_label.case", CATEGORY_NETS, "equals", "Net labels are written in: {expected}."),
        Spec("sch.net_label.diff_pair_suffix", CATEGORY_NETS, "equals", "Differential pair nets end with: {expected}."),
        # --- components and libraries
        Spec("sch.comp.parameters", CATEGORY_COMPONENTS, "includes", "Components carry these parameters: {expected}.", context="always"),
        Spec("sch.comp.comment", CATEGORY_COMPONENTS, "equals", "The Comment field is: {expected}.", context="always"),
        Spec("sch.comp.value_format", CATEGORY_COMPONENTS, "equals", "Values are written in the form: {expected}.", context="always"),
        Spec("sch.comp.prefix_by_symbol", CATEGORY_COMPONENTS, "mapping", "Each library symbol has a fixed designator prefix: {expected}.", carries_names=True),
        Spec("sch.comp.footprint_by_package", CATEGORY_COMPONENTS, "mapping", "Each package uses a fixed footprint: {expected}.", carries_names=True),
        # Every library an approved example used is acceptable, however few parts came from it.
        Spec("sch.comp.library", CATEGORY_COMPONENTS, "one_of", "Components are taken from these libraries: {expected}.", min_share=0.0, carries_names=True),
        Spec("sch.comp.library_kind", CATEGORY_COMPONENTS, "equals", "Components come from library type: {expected}."),
        Spec("sch.comp.has_footprint", CATEGORY_COMPONENTS, "equals", "Every component has a footprint model: {expected}."),
        # --- stack-up
        Spec("pcb.units", CATEGORY_STACK, "equals", "Boards are designed in {expected} units."),
        Spec("pcb.stack.thickness_mm", CATEGORY_STACK, "equals", "The stack-up is defined to a finished thickness of {expected} mm.", context="auto"),
        Spec("pcb.stack.outer_copper", CATEGORY_STACK, "equals", "Outer copper layers are {expected}.", context="auto"),
        Spec("pcb.stack.inner_copper", CATEGORY_STACK, "equals", "Inner copper layers are {expected}.", context="auto"),
        Spec("pcb.stack.dielectric_material", CATEGORY_STACK, "one_of", "Stack-up dielectric materials: {expected}.", context="auto", min_share=0.1),
        # --- routing
        Spec("pcb.route.signal_width_mm", CATEGORY_ROUTING, "one_of", "Signal nets are routed at these widths (mm): {expected}.", context="always", unit="mm of routed copper"),
        Spec("pcb.route.power_width_mm", CATEGORY_ROUTING, "one_of", "Power and ground nets are routed at these widths (mm): {expected}.", context="always", unit="mm of routed copper"),
        Spec("pcb.via.size_mm", CATEGORY_ROUTING, "one_of", "Vias use these diameter/hole sizes (mm): {expected}.", context="always", unit="vias"),
        # --- board
        Spec("pcb.silk.designator_height_mm", CATEGORY_BOARD, "one_of", "Designator text height on silkscreen (mm): {expected}.", context="auto", unit="designators"),
        Spec("pcb.silk.designator_stroke_mm", CATEGORY_BOARD, "one_of", "Designator text stroke width on silkscreen (mm): {expected}.", context="auto", unit="designators"),
        Spec("pcb.comp.orthogonal_rotation", CATEGORY_BOARD, "equals", "Components are placed at 0, 90, 180 or 270 degrees: {expected}.", checkable=False),
        Spec("pcb.fiducials.present", CATEGORY_BOARD, "equals", "Boards carry at least three fiducial marks: {expected}."),
        Spec("pcb.polygon.hatch", CATEGORY_BOARD, "equals", "Copper pours are filled as: {expected}."),
        Spec("pcb.polygon.remove_dead_copper", CATEGORY_BOARD, "equals", "Copper pours remove dead copper: {expected}."),
        Spec("pcb.polygon.ground_pour_layers", CATEGORY_BOARD, "equals", "Ground is poured on: {expected}.", context="auto"),
    ]
    for kind, field, _value_kind, wording in RULE_FIELDS:
        specs.append(Spec(rule_key(kind, field), CATEGORY_RULES, "equals", wording, context="auto"))
    return {spec.key: spec for spec in specs}


SPECS: Dict[str, Spec] = _build_specs()

# Values Altium gives a new document. A convention that equals one of these may
# be a default nobody changed rather than a choice, and the report says so.
ALTIUM_DEFAULTS: Dict[str, Any] = {
    "sch.sheet.snap_grid_mil": 100.0,
    "sch.sheet.visible_grid_mil": 100.0,
    "sch.font.net_label": "Times New Roman 10",
    "sch.font.designator": "Times New Roman 10",
    "sch.font.comment": "Times New Roman 10",
    "sch.font.power_port": "Times New Roman 10",
    "sch.wire.style": "#000080, small width",
    "sch.color.net_label": "#800000",
    rule_key("Clearance", "GAP"): 0.254,
    rule_key("PlaneClearance", "CLEARANCE"): 0.508,
    rule_key("SolderMaskExpansion", "EXPANSION"): 0.1016,
    rule_key("PasteMaskExpansion", "EXPANSION"): 0.0,
    rule_key("HoleToHoleClearance", "GAP"): 0.254,
    rule_key("HoleSize", "MINLIMIT"): 0.0254,
    rule_key("ComponentClearance", "GAP"): 0.254,
    rule_key("RoutingCorners", "CORNERSTYLE"): "45-Degree",
}
DEFAULT_NOTE = "Same as Altium's default for a new document: this may be a default nobody changed rather than a choice."

TITLE_PARAMETERS = (
    "Title", "Revision", "DocumentNumber", "Organization", "Author", "DrawnBy", "Engineer",
    "CheckedBy", "ApprovedBy", "Project", "ProjectName", "CompanyName", "Date",
)
_PLACEHOLDER = re.compile(r"^(\*|-+|null|none|organization|address ?\d*|title|[-/. ]+)?$", re.IGNORECASE)


def is_placeholder(value: Optional[str]) -> bool:
    """True for a title-block value that was never filled in."""
    return bool(_PLACEHOLDER.match((value or "").strip()))


# ------------------------------------------------------------ classifications


def rail_name_form(name: str) -> str:
    if re.fullmatch(r"\+\d+(\.\d+)?V", name):
        return "+<volts>V (for example +3.3V)"
    if re.fullmatch(r"\+\d+V\d+", name):
        return "+<volts>V<decimal> (for example +3V3)"
    if re.fullmatch(r"\+\d+(\.\d+)?V\d*[_\-.].+", name):
        return "+<volts>V_<name> (for example +5V_USB)"
    if re.fullmatch(r"\d+(\.\d+)?V\d*", name):
        return "<volts>V without a sign (for example 3V3)"
    if re.fullmatch(r"-\d+(\.\d+)?V\d*", name):
        return "-<volts>V (for example -5V)"
    if re.match(r"V[A-Z]", name):
        return "V<name> (for example VDD3V3, VBUS)"
    if re.fullmatch(r"[A-Za-z]\w*[_\-]\d+(\.\d+)?V\d*", name):
        return "<name>_<volts>V (for example HDMI_5V)"
    return "other"


def net_label_case(name: str) -> str:
    if " " in name:
        return "names with spaces"
    letters = re.sub(r"[^A-Za-z]", "", name)
    if not letters:
        return "digits and symbols only"
    if letters.isupper():
        return "UPPER_CASE"
    if letters.islower():
        return "lower_case"
    return "Mixed_Case"


_DIFF_PAIR_SUFFIXES = (("_P", "_N"), ("_DP", "_DN"), ("_DP", "_DM"), ("+", "-"), ("_H", "_L"), ("P", "N"))


def diff_pair_suffixes(names: Iterable[str]) -> List[str]:
    """Return one suffix style per differential pair found among ``names``."""
    available = set(names)
    upper = {name.upper(): name for name in available}
    found = []
    claimed = set()
    for positive, negative in _DIFF_PAIR_SUFFIXES:
        for name in sorted(upper):
            if name in claimed or not name.endswith(positive):
                continue
            base = name[: -len(positive)]
            partner = base + negative
            if not base or partner not in upper or partner in claimed:
                continue
            if positive == "P" and (base.endswith("_") or not re.search(r"[A-Z0-9]$", base)):
                continue
            claimed.add(name)
            claimed.add(partner)
            found.append(f"{positive} / {negative}")
    return found


_VALUE_HEAD = re.compile(r"^(?P<head>[^\s,;/@]+)(?P<tail>.*)$")
# "220 Ω" and "10 uF": a space between the number and its unit is still one value.
_SPACED_UNIT = re.compile(
    r"^(\d+(?:\.\d+)?)\s+((?:[kKMmuµ]?(?:Ω|Ω|ohms?|Ohms?|OHM))|(?:[pnuµm]?[FfHh]))(?![A-Za-z0-9])"
)
_SAME_FIELD = ", then rating or tolerance in the same field"
OTHER_VALUE = "other (for example a part number)"
_NUMBER = r"\d+(?:\.\d+)?"
_OHM = r"(?:Ω|Ω|ohms?|Ohms?|OHM)"


def _unit_forms(unit: str) -> list:
    lower = unit.lower()
    return [
        (f"number + prefix + {unit}, µ for micro (for example 100n{unit})", rf"{_NUMBER}\s?µ{unit}"),
        (f"number + prefix + {unit}, u for micro (for example 100n{unit})", rf"{_NUMBER}\s?[pnum]?{unit}"),
        (f"number + prefix + lower-case {lower} (for example 100n{lower})", rf"{_NUMBER}\s?[pnuµm]?{lower}"),
        ("number + prefix, no unit (for example 100n)", rf"{_NUMBER}[pnuµm]"),
        ("prefix as decimal point (for example 4n7)", r"\d+[pnuµm]\d+"),
    ]


# How a passive value can be written: (name of the form, pattern of the whole
# value). The first form that fits names the value, so order matters. The same
# table classifies values and is exported as patterns for a live check.
VALUE_FORMS: Dict[str, list] = {
    "R": [
        ("number + R/K/M (for example 10K)", rf"{_NUMBER}[RKM]"),
        ("number + lower-case r/k (for example 10k)", rf"{_NUMBER}[rk]"),
        ("multiplier as decimal point (for example 4K7)", r"\d+[RKMrk]\d+"),
        ("with an ohm unit (for example 10kΩ)", rf"{_NUMBER}\s?[kKMmuµ]?\s?{_OHM}"),
        ("bare number (for example 100)", _NUMBER),
    ],
    "C": _unit_forms("F"),
    "L": _unit_forms("H"),
}


def _value_base(prefix: str, head: str) -> str:
    for label, pattern in VALUE_FORMS.get(prefix, ()):
        if re.fullmatch(pattern, head):
            return label
    return OTHER_VALUE


def value_format(prefix: str, value: str) -> str:
    """Classify how a passive value is written."""
    text = (value or "").strip()
    if not text:
        return "empty"
    text = _SPACED_UNIT.sub(r"\1\2", text, count=1)
    match = _VALUE_HEAD.match(text)
    base = _value_base(prefix, match.group("head"))
    if base == OTHER_VALUE:
        return base
    if match.group("tail").strip(" ,;/@"):
        return base + _SAME_FIELD
    return base


def value_form_pattern(prefix: str, label: str) -> Optional[str]:
    """Return a pattern for a whole value written in the named form, or None."""
    base_label = label[: -len(_SAME_FIELD)] if label.endswith(_SAME_FIELD) else label
    for known, pattern in VALUE_FORMS.get(prefix, ()):
        if known == base_label:
            if label.endswith(_SAME_FIELD):
                return rf"(?:{pattern})\s*[\s,;/@].*\S.*"
            return pattern
    return None


def unit_system(widths_mm: Dict[float, float]) -> str:
    """Say whether routed widths are round in millimetres or in mils."""
    metric = 0.0
    imperial = 0.0
    for width, weight in widths_mm.items():
        round_in_mm = abs(width / 0.05 - round(width / 0.05)) < 0.004
        mils = width / 0.0254
        round_in_mil = abs(mils - round(mils)) < 0.02
        if round_in_mm and not round_in_mil:
            metric += weight
        elif round_in_mil and not round_in_mm:
            imperial += weight
    if metric == 0 and imperial == 0:
        return "undetermined"
    if metric >= 2 * imperial:
        return "metric (mm)"
    if imperial >= 2 * metric:
        return "imperial (mil)"
    return "mixed mm and mil"


def copper_weight(thickness_mm: Optional[float]) -> str:
    """Name a copper thickness by its nominal weight (35 um is 1 oz)."""
    if not thickness_mm:
        return "unknown"
    ounces = round(thickness_mm / 0.035 * 2) / 2
    if ounces <= 0:
        return f"{thickness_mm * 1000:.0f} um"
    return f"{ounces:g} oz"


def context_label(key: str, context: str) -> str:
    if not context:
        return ""
    if key.startswith("pcb."):
        return f"{context[1:]}-layer boards" if context.startswith("L") else context
    if key.startswith("sch.comp."):
        return f"{context} components"
    return context


# ------------------------------------------------------------------ generators


def _folder_of(path: str) -> str:
    parent = PurePosixPath(path.replace("\\", "/")).parent
    return str(parent) if str(parent) not in ("", ".") else "(project folder)"


def _project_structure(project: dict) -> List[Observation]:
    observations = []
    name = project["name"]
    output_jobs = set()
    for document in project["documents"]:
        if document["kind"] == "schematic":
            observations.append(Observation("prj.folder.schematic", _folder_of(document["path"]), document["path"]))
            observations.append(
                Observation("prj.class_gen.component_class_per_sheet", bool(document.get("component_class_per_sheet")), document["path"])
            )
            observations.append(Observation("prj.class_gen.room_per_sheet", bool(document.get("room_per_sheet")), document["path"]))
        elif document["kind"] == "pcb":
            observations.append(Observation("prj.folder.pcb", _folder_of(document["path"]), document["path"]))
        elif document["kind"] == "output_job":
            output_jobs.add(PurePosixPath(document["path"].replace("\\", "/")).name)
    if output_jobs:
        observations.append(Observation("prj.output_jobs", frozenset(output_jobs), name))

    hierarchy = project["hierarchy"]
    sheets = {sheet["name"]: sheet for sheet in project["sheets"]}
    if sheets:
        observations.append(Observation("prj.hierarchy", "hierarchical" if hierarchy["hierarchical"] else "flat", name))
    for top_name in hierarchy["top_sheets"]:
        top = sheets.get(top_name)
        if not top:
            continue
        content = "sheet symbols only (a block diagram)" if not top["components"] else "sheet symbols together with components"
        observations.append(Observation("prj.top_sheet.content", content, top_name))
        looks_like_block_diagram = re.search(r"block[\s_\-]*d\w*gram", top_name, re.IGNORECASE)
        observations.append(
            Observation("prj.top_sheet.name", "…BlockDiagram" if looks_like_block_diagram else "another name", top_name)
        )

    for sheet in project["sheets"]:
        for symbol in sheet["sheet_symbols"]:
            stem = PurePosixPath(symbol["file"].replace("\\", "/")).stem
            designator = symbol["designator"]
            if designator.lower() == f"u_{stem}".lower():
                form = "U_<sheet file name>"
            elif designator.lower().startswith("u_"):
                form = "U_<short name>"
            elif designator.lower() == stem.lower():
                form = "<sheet file name>"
            elif len(designator) >= 2 and re.search(rf"[_\-\s]{re.escape(designator.lower())}$", stem.lower()):
                form = "<function name> (the file name without the project code)"
            else:
                form = "another form"
            observations.append(Observation("prj.sheet_symbol.designator", form, f"{sheet['name']}: {designator}"))

    names = [sheet["name"] for sheet in project["sheets"]]
    if len(names) >= 3:
        common = os.path.commonprefix(names)
        cut = max(common.rfind("_"), common.rfind("-"), common.rfind(" "))
        shared = common[: cut + 1] if cut >= 2 else ""
        for sheet_name in names:
            observations.append(Observation("prj.sheet_name.project_prefix", bool(shared), sheet_name))

    uses_harness = any(port["harness"] for sheet in project["sheets"] for port in sheet["ports"]) or any(
        entry["harness"] for sheet in project["sheets"] for symbol in sheet["sheet_symbols"] for entry in symbol["entries"]
    )
    if hierarchy["hierarchical"]:
        observations.append(Observation("prj.intersheet.harness", uses_harness, name))

    for option, value in project["netlist_options"].items():
        key = f"prj.netlist.{option.lower()}"
        if key in SPECS:
            observations.append(Observation(key, str(value), name))
    return observations


def _sheet_setup(sheet: dict) -> List[Observation]:
    name = sheet["name"]
    settings = sheet["sheet"]
    observations = [
        Observation("sch.sheet.size", settings["size"], name),
        Observation("sch.sheet.orientation", settings["orientation"], name),
        Observation("sch.sheet.snap_grid_mil", settings["snap_grid_mil"], name),
        Observation("sch.sheet.visible_grid_mil", settings["visible_grid_mil"], name),
        Observation("sch.sheet.uses_template", bool(settings["template"]), name),
    ]
    if settings["template"]:
        observations.append(Observation("sch.sheet.template_by_size", (settings["size"], settings["template"]), name))
    if settings["system_font"]["name"]:
        font = f"{settings['system_font']['name']} {settings['system_font']['size']}"
        observations.append(Observation("sch.sheet.system_font", font, name))

    filled = frozenset(
        parameter for parameter in TITLE_PARAMETERS if not is_placeholder(sheet["title_parameters"].get(parameter))
    )
    observations.append(Observation("sch.sheet.title_filled", filled, name))

    for kind in ("net_label", "designator", "comment", "power_port"):
        for font, count in sheet["font_usage"].get(kind, {}).items():
            observations.append(Observation(f"sch.font.{kind}", font, name, float(count)))
    for style in sheet["wire_styles"]:
        width_name = {0: "smallest", 1: "small", 2: "medium", 3: "large"}.get(style["line_width"], str(style["line_width"]))
        observations.append(Observation("sch.wire.style", f"{style['color']}, {width_name} width", name, float(style["count"])))
    for color, count in sheet["color_usage"].get("net_label", {}).items():
        observations.append(Observation("sch.color.net_label", color, name, float(count)))
    return observations


def _power_ports(sheet: dict) -> List[Observation]:
    observations = []
    for port in sheet["power_ports"]:
        where = f"{sheet['name']}: {port['net']}"
        if is_ground_net(port["net"]):
            observations.append(Observation("sch.power.ground_style", port["style"], where))
            observations.append(Observation("sch.power.ground_rotation", port["rotation"], where))
        else:
            observations.append(Observation("sch.power.rail_style", port["style"], where))
            observations.append(Observation("sch.power.rail_rotation", port["rotation"], where))
    return observations


def _components(project: dict) -> List[Observation]:
    observations = []
    seen = set()
    for sheet in project["sheets"]:
        for component in sheet["components"]:
            designator = component["designator"]
            if not designator or designator in seen:
                continue
            seen.add(designator)
            prefix = designator_prefix(designator)
            where = f"{sheet['name']}: {designator}"
            parameters = component["parameters"]
            observations.append(Observation("sch.comp.parameters", frozenset(parameters), where, 1.0, prefix))
            comment = component["comment"]
            comment_form = comment if comment.startswith("=") else "plain text (no =expression)"
            observations.append(Observation("sch.comp.comment", comment_form, where, 1.0, prefix))
            if prefix in ("R", "C", "L"):
                raw_value = parameters.get("Value") or parameters.get("value") or component["comment_text"]
                observations.append(Observation("sch.comp.value_format", value_format(prefix, raw_value), where, 1.0, prefix))
            if component["lib_ref"] and prefix:
                observations.append(Observation("sch.comp.prefix_by_symbol", (component["lib_ref"], prefix), where))
            if component["library"]:
                observations.append(Observation("sch.comp.library", component["library"], where))
            observations.append(Observation("sch.comp.library_kind", component["library_kind"], where))
            observations.append(Observation("sch.comp.has_footprint", bool(component["footprint"]), where))
            package = parameters.get("Package") or parameters.get("package")
            if package and component["footprint"] and prefix:
                observations.append(
                    Observation("sch.comp.footprint_by_package", (f"{prefix} {package}", component["footprint"]), where)
                )
    return observations


def _net_names(project: dict) -> List[Observation]:
    observations = []
    labels = sorted({label["text"] for sheet in project["sheets"] for label in sheet["net_labels"] if label["text"]})
    for label in labels:
        observations.append(Observation("sch.net_label.case", net_label_case(label), label))
    for suffix in diff_pair_suffixes(labels):
        observations.append(Observation("sch.net_label.diff_pair_suffix", suffix, project["name"]))
    for net in project["power_nets"]:
        if is_ground_net(net):
            observations.append(Observation("sch.power.ground_name", net, net))
        else:
            observations.append(Observation("sch.power.rail_name", rail_name_form(net), net))
    return observations


def default_rule(rules: List[dict], kind: str) -> Optional[dict]:
    """Return the board-wide rule of one kind: enabled, scoped to everything."""
    candidates = [
        rule
        for rule in rules
        if rule["kind"] == kind and rule["enabled"] and rule["scope1"].strip().lower() == "all"
        and rule["scope2"].strip().lower() in ("all", "")
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda rule: rule["priority"])


def _rule_value(raw: str, value_kind: str) -> Any:
    if value_kind == "dimension":
        return dimension_to_mm(raw)
    return raw.strip()


def _board(project: dict, board: dict) -> List[Observation]:
    observations = []
    name = board["name"]
    stack = board["stackup"]
    context = f"L{stack['copper_layers']}" if stack["copper_layers"] else ""

    all_widths = {row["width_mm"]: row["length_mm"] for row in board["tracks"]["by_width"]}
    if all_widths:
        observations.append(Observation("pcb.units", unit_system(all_widths), name))

    copper = [layer for layer in stack["layers"] if layer["type"] == "copper"]
    if copper:
        observations.append(Observation("pcb.stack.thickness_mm", round(stack["thickness_mm"], 1), name, 1.0, context))
        observations.append(Observation("pcb.stack.outer_copper", copper_weight(copper[0]["thickness_mm"]), name, 1.0, context))
        for layer in copper[1:-1]:
            observations.append(
                Observation("pcb.stack.inner_copper", copper_weight(layer["thickness_mm"]), f"{name}: {layer['name']}", 1.0, context)
            )
        for layer in stack["layers"]:
            if layer["type"] == "dielectric" and layer["material"]:
                observations.append(
                    Observation("pcb.stack.dielectric_material", layer["material"], f"{name}: {layer['name']}", 1.0, context)
                )

    for kind, field, value_kind, _wording in RULE_FIELDS:
        rule = default_rule(board["rules"], kind)
        if rule is None or field not in rule["values"]:
            continue
        value = _rule_value(rule["values"][field], value_kind)
        if value is None or value == "":
            continue
        observations.append(Observation(rule_key(kind, field), value, f"{name}: rule {rule['name']}", 1.0, context))

    power_nets = set(project["power_nets"])
    for net, widths in board["tracks"]["by_net"].items():
        key = "pcb.route.power_width_mm" if net in power_nets else "pcb.route.signal_width_mm"
        for width, length in widths.items():
            if length > 0:
                observations.append(Observation(key, float(width), f"{name}: net {net or '(no net)'}", float(length), context))

    for size in board["vias"]["sizes"]:
        value = f"{size['diameter_mm']:g}/{size['hole_mm']:g}"
        observations.append(Observation("pcb.via.size_mm", value, name, float(size["count"]), context))

    for style in board["texts"]["designator_styles"]:
        observations.append(Observation("pcb.silk.designator_height_mm", style["height_mm"], name, float(style["count"]), context))
        observations.append(Observation("pcb.silk.designator_stroke_mm", style["stroke_mm"], name, float(style["count"]), context))

    fiducials = 0
    for component in board["components"]:
        where = f"{name}: {component['designator'] or component['footprint']}"
        rotation = component["rotation"] % 90.0
        observations.append(Observation("pcb.comp.orthogonal_rotation", min(rotation, 90.0 - rotation) < 0.01, where))
        marker = f"{component['designator']} {component['footprint']} {component['lib_ref']}".lower()
        if "fiducial" in marker or designator_prefix(component["designator"]) in ("FID", "FD"):
            fiducials += 1
    if board["components"]:
        observations.append(Observation("pcb.fiducials.present", fiducials >= 3, name))

    ground_layers = set()
    for polygon in board["polygons"]:
        if polygon["shelved"] or polygon["type"].lower() not in ("polygon", ""):
            continue
        where = f"{name}: polygon {polygon['name'] or polygon['net']}"
        if polygon["hatch"]:
            observations.append(Observation("pcb.polygon.hatch", polygon["hatch"], where))
        observations.append(Observation("pcb.polygon.remove_dead_copper", polygon["remove_dead_copper"], where))
        if is_ground_net(polygon["net"]):
            ground_layers.add(polygon["layer"].title())
    if board["polygons"]:
        value = " + ".join(sorted(ground_layers)) if ground_layers else "no layer (no ground pour)"
        observations.append(Observation("pcb.polygon.ground_pour_layers", value, name, 1.0, context))

    return observations


def observe_project(project: dict) -> List[Observation]:
    """Return every observation the tools can make about one corpus record."""
    observations = _project_structure(project)
    for sheet in project["sheets"]:
        observations.extend(_sheet_setup(sheet))
        observations.extend(_power_ports(sheet))
    observations.extend(_components(project))
    observations.extend(_net_names(project))
    for board in project["boards"]:
        observations.extend(_board(project, board))
    return observations
