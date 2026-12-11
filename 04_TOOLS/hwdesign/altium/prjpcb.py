"""Reader for Altium PCB project files (.PrjPcb).

The project file is INI text. It lists the project documents and holds the
options that decide how nets are named and connected between sheets.
"""

from __future__ import annotations

import configparser
import re
from pathlib import Path, PureWindowsPath
from typing import Dict, List

from .records import as_bool, as_int

_NUMBERED_SECTION = re.compile(r"^(?P<family>[A-Za-z_ ]+?)(?P<number>\d+)$")

DOCUMENT_KINDS = {
    ".schdoc": "schematic",
    ".pcbdoc": "pcb",
    ".outjob": "output_job",
    ".schlib": "schematic_library",
    ".pcblib": "pcb_library",
    ".intlib": "integrated_library",
    ".dblib": "database_library",
    ".bomdoc": "bom",
    ".harness": "harness",
    ".pcbdwf": "draftsman",
    ".schdot": "schematic_template",
}

# Options that change net naming or sheet-to-sheet connectivity. They are kept
# as raw values: Altium numbers the choices, and the numbers are what a later
# comparison needs.
NETLIST_OPTIONS = (
    "HierarchyMode",
    "AllowPortNetNames",
    "AllowSheetEntryNetNames",
    "AppendSheetNumberToLocalNets",
    "NetlistSinglePinNets",
    "NameNetsHierarchically",
    "PowerPortNamesTakePriority",
    "ChannelDesignatorFormatString",
    "ChannelRoomNamingStyle",
)


def _load(path: Path) -> configparser.RawConfigParser:
    text = None
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            text = path.read_text(encoding=encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = path.read_text(encoding="latin-1")
    parser = configparser.RawConfigParser(strict=False, interpolation=None, delimiters=("=",), comment_prefixes=(";",))
    parser.optionxform = str  # keep the case of option names
    parser.read_string(text)
    return parser


def _numbered(parser: configparser.RawConfigParser, family: str) -> List[Dict[str, str]]:
    found = []
    for section in parser.sections():
        match = _NUMBERED_SECTION.match(section)
        if match and match.group("family") == family:
            found.append((int(match.group("number")), dict(parser.items(section))))
    return [items for _, items in sorted(found, key=lambda pair: pair[0])]


def read_prjpcb(path) -> dict:
    """Return the documents and connectivity options of one project."""
    path = Path(path)
    parser = _load(path)
    design = dict(parser.items("Design")) if parser.has_section("Design") else {}

    documents = []
    for item in _numbered(parser, "Document"):
        relative = item.get("DocumentPath", "")
        if not relative:
            continue
        windows_path = PureWindowsPath(relative)
        absolute = Path(relative) if windows_path.is_absolute() else path.parent.joinpath(*windows_path.parts)
        documents.append(
            {
                "path": relative.replace("\\", "/"),
                "absolute_path": str(absolute),
                "kind": DOCUMENT_KINDS.get(windows_path.suffix.lower(), "other"),
                "exists": absolute.exists(),
                "unique_id": item.get("DocumentUniqueId", ""),
                "annotate_start": as_int(item.get("AnnotateStartValue"), 1),
                "component_class_per_sheet": as_bool(item.get("ClassGenCCAutoEnabled")),
                "room_per_sheet": as_bool(item.get("ClassGenCCAutoRoomEnabled")),
                "net_class_scope": item.get("ClassGenNCAutoScope", ""),
            }
        )

    variants = [
        {"name": item.get("Description", ""), "variations": as_int(item.get("VariationCount"))}
        for item in _numbered(parser, "ProjectVariant")
    ]
    parameters = {
        item.get("Name", ""): item.get("Value", "") for item in _numbered(parser, "Parameter") if item.get("Name")
    }

    erc = {}
    if parser.has_section("Electrical Rules Check"):
        erc = dict(parser.items("Electrical Rules Check"))

    return {
        "file": path.name,
        "name": path.stem,
        "directory": str(path.parent),
        "documents": documents,
        "netlist_options": {name: design[name] for name in NETLIST_OPTIONS if name in design},
        "variants": variants,
        "parameters": parameters,
        "erc_levels": erc,
    }
