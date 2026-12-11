"""The component database behind the engineer's Altium database library (DbLib).

One Excel workbook holds the parts, one sheet per kind of part; a ``.DbLib`` beside it tells Altium
how to read it. Every row is one orderable part: its manufacturer part number is the key, and the
row names the schematic symbol and the footprint Altium places for it. Symbols live in the
``SchLib`` folder beside the workbook and footprints in the ``PcbLib`` folder, so the folder is the
one reference library for every project.

The engineer chooses parts on LCSC first, then Mouser and DigiKey, and prefers what LCSC holds in
high stock at a low price (profile rules ``PARTS.SOURCES`` and ``PARTS.STOCK_AND_PRICE``). A row
therefore carries the LCSC number, LCSC's stock and price on the day it was read, and room for the
other two distributors' numbers.

This module knows the sheets and their columns, builds a row from a supplier's answer, checks the
database, and writes to it. Reading needs only the standard library. Writing needs ``openpyxl``:
the workbook is taken as a snapshot, changed in memory, written beside the original, read back and
compared cell by cell, and only then put in the original's place, with a dated copy kept.
"""

from __future__ import annotations

import datetime
import io
import os
import re
import shutil
import struct
from collections import Counter
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from . import filelock
from .cfb import CompoundFile
from .suppliers import unit_price
from .xlsx import Workbook

SYMBOL_FOLDER = "SchLib"
FOOTPRINT_FOLDER = "PcbLib"
BACKUP_FOLDER = "_backup"
KEY_COLUMN = "PartNumber"


class DatabaseError(RuntimeError):
    """The database cannot be read or written as asked."""


# ------------------------------------------------------------------ sheets and columns

# Sheet name, what belongs on it. Sheet names are table names in the DbLib: letters, digits, "_".
CATEGORIES: Tuple[Tuple[str, str], ...] = (
    ("Capacitors", "capacitors of every kind"),
    ("Resistors", "resistors, arrays, shunts, potentiometers, NTC thermistors"),
    ("Inductors", "inductors, ferrite beads, chokes, transformers"),
    ("Diodes", "rectifier, Schottky, Zener and TVS/ESD diodes, bridges"),
    ("LEDs_Opto", "LEDs, optocouplers, infrared parts, displays"),
    ("Transistors", "bipolar transistors, MOSFETs, IGBTs, thyristors, triacs"),
    ("Power_ICs", "linear and switching regulators, chargers, supervisors, references, drivers"),
    ("Interface_ICs", "bus transceivers, USB and Ethernet parts, level shifters, isolators, expanders"),
    ("Analog_ICs", "amplifiers, comparators, data converters, analog switches"),
    ("Logic_Memory", "logic, memories, real-time clocks, timers"),
    ("Microcontrollers", "microcontrollers, processors, programmable logic"),
    ("Modules", "radio and processor modules, power modules"),
    ("Sensors", "sensors and sensor ICs"),
    ("Connectors", "connectors, headers, terminal blocks, sockets, test points"),
    ("Crystals", "crystals, oscillators, resonators"),
    ("Switches_Relays", "switches, push buttons, relays, buzzers"),
    ("Protection", "fuses, resettable fuses, varistors, gas discharge tubes"),
    ("Mechanical", "mounting hardware, heat sinks, battery holders, enclosures, board marks"),
)
SHEET_NAMES = tuple(name for name, _what in CATEGORIES)

IDENTITY_COLUMNS = (
    "PartNumber", "Component_Type", "Comment", "Value", "Description", "Manufacturer", "Package",
    "Mounting_Type", "Specifications", "Operating_Temperature",
)
MODEL_COLUMNS = ("Library Ref", "Library Path", "Footprint Ref", "Footprint Path")
SUPPLY_COLUMNS = (
    "LCSC_Part_Number", "Mouser_Part_Number", "DigiKey_Part_Number", "Supplier", "Supplier_Part_Number",
    "Catalog_Part_Number", "LCSC_Stock", "LCSC_Price_USD", "LCSC_Price_Qty", "LCSC_MOQ", "JLCPCB_Class", "Lifecycle",
)
RECORD_COLUMNS = (
    "Datasheet_URL", "Source_URL", "Data_Checked_Date", "Record_Status", "Source_Notes", "Preferred", "Used_In_Designs",
)
# The day LCSC's stock and price were read: both age quickly, and a number without its day misleads.
STOCK_DATE_COLUMN = "LCSC_Stock_Date"
# A sheet made by this tool has these columns. The two sheets that existed before it keep their
# own, wider set and receive the ones of this tuple that they lack.
# What was checked of the symbol and the footprint the row names, and when: pin numbers against
# pad numbers, pin names and land pattern against a second source, what still differs.
MODEL_CHECK_COLUMN = "Model_Check"
STANDARD_COLUMNS = IDENTITY_COLUMNS + MODEL_COLUMNS + SUPPLY_COLUMNS + RECORD_COLUMNS + (STOCK_DATE_COLUMN, MODEL_CHECK_COLUMN)
ADDED_TO_OLDER_SHEETS = (
    "Mouser_Part_Number", "DigiKey_Part_Number", "LCSC_Stock", "LCSC_Price_USD", "LCSC_Price_Qty", "LCSC_MOQ",
    "JLCPCB_Class", "Lifecycle", "Preferred", "Used_In_Designs", STOCK_DATE_COLUMN, MODEL_CHECK_COLUMN,
)
DISTRIBUTOR_COLUMNS = ("LCSC_Part_Number", "Mouser_Part_Number", "DigiKey_Part_Number")
REQUIRED_COLUMNS = ("PartNumber", "Description", "Library Ref", "Library Path", "Footprint Ref", "Footprint Path")
# Always a number or empty, never text: the database driver decides a column's type from its
# first rows and returns nothing for a cell of another type. The second line is columns of the two
# older sheets: the symbols of those sheets build the text on the schematic from them
# (``=Value+','+Voltage+'V'``), so a voltage is the number of volts, without the unit.
NUMERIC_COLUMNS = frozenset({
    "LCSC_Stock", "LCSC_Price_USD", "LCSC_Price_Qty", "LCSC_MOQ", "Used_In_Designs",
    "Voltage", "Power_Rating_W", "Temperature_Coefficient_ppm_C", "Min_Operating_Temp_C", "Max_Operating_Temp_C",
})

COLUMN_WIDTHS = {
    "PartNumber": 26, "Component_Type": 26, "Comment": 24, "Value": 14, "Description": 50, "Manufacturer": 24,
    "Package": 18, "Mounting_Type": 15, "Specifications": 60, "Operating_Temperature": 20, "Library Ref": 24,
    "Library Path": 44, "Footprint Ref": 24, "Footprint Path": 44, "LCSC_Part_Number": 16, "Mouser_Part_Number": 24,
    "DigiKey_Part_Number": 24, "Supplier": 12, "Supplier_Part_Number": 20, "Catalog_Part_Number": 22, "LCSC_Stock": 12,
    "LCSC_Price_USD": 14, "LCSC_Price_Qty": 13, "LCSC_MOQ": 11, "JLCPCB_Class": 13, "Lifecycle": 12,
    "Datasheet_URL": 40, "Source_URL": 40, "Data_Checked_Date": 16, "Record_Status": 52, "Source_Notes": 52,
    "Preferred": 10, "Used_In_Designs": 14, "LCSC_Stock_Date": 15, "Model_Check": 60,
}

# LCSC's category words, most telling first. A part goes on the first sheet whose pattern is found
# in "parent category / category", lower case.
_SHEET_RULES: Tuple[Tuple[str, str], ...] = (
    (r"optoisolator|optocoupler|\bleds?\b|optoelectronic|\bdisplays?\b|infrared|photo|laser", "LEDs_Opto"),
    (r"^(logic|memory|clock/timing) /", "Logic_Memory"),
    (r"circuit protection.*(tvs|esd|diode)|(tvs|esd).*circuit protection|\btvs\b", "Diodes"),
    (r"^connectors /", "Connectors"),
    (r"^(switches|relays|audio products) /", "Switches_Relays"),
    (r"^sensors /", "Sensors"),
    (r"circuit protection|\bfuses?\b|varistor|gas discharge", "Protection"),
    (r"analog switch|multiplexer", "Analog_ICs"),
    (r"power management|pmic|regulator|dc[- ]dc|battery management|voltage reference|supervisor|gate driver|power switch", "Power_ICs"),
    (r"\bcapacitor", "Capacitors"),
    (r"\bresistor|potentiometer|thermistor", "Resistors"),
    (r"inductor|coils|choke|ferrite|transformer|\bfilters?\b", "Inductors"),
    (r"\bdiode|rectifier", "Diodes"),
    (r"transistor|mosfet|thyristor|triac|igbt", "Transistors"),
    (r"module", "Modules"),
    (r"embedded processor|microcontroller|\bmcu\b|fpga|cpld|programmable logic", "Microcontrollers"),
    (r"sensor", "Sensors"),
    (r"interface|isolator|transceiver|\busb\b|ethernet|level (shift|translat)|expander|\buart\b", "Interface_ICs"),
    (r"amplifier|comparator|data converter|\badc\b|\bdac\b|analog", "Analog_ICs"),
    (r"\blogic\b|memory|real[- ]time clock|clock|timer|\beeprom\b|flash", "Logic_Memory"),
    (r"crystal|oscillator|resonator", "Crystals"),
    (r"connector|header|terminal|socket|test point", "Connectors"),
    (r"switch|relay|buzzer|button", "Switches_Relays"),
    (r"hardware|fastener|heat ?sink|battery|enclosure|standoff", "Mechanical"),
)

# The LCSC parameter that is the part's principal value, by sheet.
_VALUE_PARAMETERS = {
    "Resistors": ("Resistance",),
    "Capacitors": ("Capacitance",),
    "Inductors": ("Inductance", "Impedance @ Frequency"),
    "Crystals": ("Frequency",),
    "LEDs_Opto": ("Emitted Color", "Illumination Color", "Color"),
    "Protection": ("Hold Current", "Current Rating", "Varistor Voltage"),
    "Diodes": ("Reverse Stand-Off Voltage (Vrwm)", "Zener Voltage(Nom)"),
}

# The two older sheets name the kind of part in one word on every row; the other sheets take
# LCSC's category, which says more.
_COMPONENT_TYPES = {"Resistors": "Resistor", "Capacitors": "Capacitor"}

_THROUGH_HOLE = re.compile(r"plugin|through[- ]?hole|\bdip\b|\bto-(220|92|247|3p|126)|\bthd\b|\btht\b|radial|axial|\bsip\b", re.IGNORECASE)
_SURFACE_MOUNT = re.compile(
    r"smd|smt|sot|sop|soic|qfn|qfp|dfn|bga|tssop|msop|sod|sma|smb|smc|do-214|lga|dpak|\b(0201|0402|0603|0805|1206|1210|1812|2010|2512)\b",
    re.IGNORECASE,
)


def sheet_for(parent_category: str, category: str) -> Optional[str]:
    """The sheet a part of this LCSC category belongs on, or ``None`` when no rule says."""
    words = f"{parent_category} / {category}".lower()
    for pattern, sheet in _SHEET_RULES:
        if re.search(pattern, words):
            return sheet
    return None


def mounting_type(package: str, parameters: Optional[dict] = None) -> str:
    stated = (parameters or {}).get("Mounting Type", "")
    for text in (stated, package):
        if _THROUGH_HOLE.search(text or ""):
            return "Through Hole"
        if _SURFACE_MOUNT.search(text or ""):
            return "SMD"
    return ""


def library_path(root, folder: str, file_name: str) -> str:
    """Where a library file of the reference library is, as the database stores it."""
    return str(Path(root) / folder / file_name)


def row_from_product(
    product: dict,
    sheet: str,
    root,
    symbol: str,
    symbol_library: str,
    footprint: str,
    footprint_library: str,
    comment: str = "",
    value: str = "",
    jlcpcb_class: str = "",
    preferred: bool = False,
    used_in_designs: Optional[int] = None,
    notes: str = "",
    mouser: str = "",
    digikey: str = "",
) -> Dict[str, object]:
    """A database row for a part as LCSC lists it, with the symbol and footprint to place for it."""
    parameters = product.get("parameters") or {}
    if not value:
        value = next((parameters[name] for name in _VALUE_PARAMETERS.get(sheet, ()) if parameters.get(name)), "")
    price, price_break = unit_price(product.get("prices") or [])
    checked = product.get("checked") or datetime.date.today().isoformat()
    code = product["lcsc"]
    row: Dict[str, object] = {
        "PartNumber": product["mpn"],
        "Component_Type": _COMPONENT_TYPES.get(sheet) or product.get("category", ""),
        "Comment": comment or product["mpn"],
        "Value": value,
        "Description": product.get("description", ""),
        "Manufacturer": product.get("manufacturer", ""),
        "Package": product.get("package", ""),
        "Mounting_Type": mounting_type(product.get("package", ""), parameters),
        "Specifications": "; ".join(f"{name}: {text}" for name, text in parameters.items()),
        "Operating_Temperature": parameters.get("Operating Temperature", ""),
        "Library Ref": symbol,
        "Library Path": library_path(root, SYMBOL_FOLDER, symbol_library),
        "Footprint Ref": footprint,
        "Footprint Path": library_path(root, FOOTPRINT_FOLDER, footprint_library),
        "LCSC_Part_Number": code,
        "Mouser_Part_Number": mouser,
        "DigiKey_Part_Number": digikey,
        "Supplier": "LCSC",
        "Supplier_Part_Number": code,
        "Catalog_Part_Number": f"LCSC:{code}",
        "LCSC_Stock": int(product.get("stock") or 0),
        "LCSC_Price_USD": price,
        "LCSC_Price_Qty": price_break,
        "LCSC_MOQ": int(product.get("moq") or 0) or None,
        "JLCPCB_Class": jlcpcb_class,
        "Lifecycle": product.get("lifecycle", ""),
        "Datasheet_URL": product.get("datasheet", ""),
        "Source_URL": product.get("url", ""),
        "Data_Checked_Date": checked,
        "Record_Status": (
            f"LCSC listing read on {checked}: part number, manufacturer, package, stock and price are LCSC's. "
            "Symbol pins and land pattern are not checked against the datasheet."
        ),
        "Source_Notes": notes,
        "Preferred": "Yes" if preferred else "",
        "Used_In_Designs": used_in_designs,
        STOCK_DATE_COLUMN: checked,
    }
    return row


def supply_update(product: dict, jlcpcb_class: Optional[str] = None) -> Dict[str, object]:
    """The cells a fresh LCSC answer changes in a row that is already in the database."""
    price, price_break = unit_price(product.get("prices") or [])
    update: Dict[str, object] = {
        "LCSC_Stock": int(product.get("stock") or 0),
        "LCSC_Price_USD": price,
        "LCSC_Price_Qty": price_break,
        "LCSC_MOQ": int(product.get("moq") or 0) or None,
        "Lifecycle": product.get("lifecycle", ""),
        STOCK_DATE_COLUMN: product.get("checked", ""),
    }
    if jlcpcb_class is not None:
        update["JLCPCB_Class"] = jlcpcb_class
    return update


NOT_LISTED = "not listed by LCSC"
_UNKNOWN_MAKERS = ("", "unknown")


def refresh_update(row: Dict[str, str], product: dict) -> Tuple[Dict[str, object], str]:
    """What a kept LCSC answer changes in a database row, and a remark when the two disagree.

    Stock, price and lifecycle are LCSC's to say. A maker the database does not know is filled in,
    but only when LCSC calls the part by the number the row has; a maker the row names is never
    replaced. A part LCSC no longer lists gets a stock of 0 and is marked.
    """
    if product.get("missing"):
        return {"LCSC_Stock": 0, "Lifecycle": NOT_LISTED, STOCK_DATE_COLUMN: product.get("checked", "")}, ""
    update = supply_update(product)
    same_part = "".join(product.get("mpn", "").lower().split()) == "".join(row.get(KEY_COLUMN, "").lower().split())
    if not same_part:
        return update, f"{product.get('lcsc', '')} is {product.get('mpn', '')} at LCSC, {row.get(KEY_COLUMN, '')} in the database"
    if row.get("Manufacturer", "").strip().lower() in _UNKNOWN_MAKERS and product.get("manufacturer") and "Manufacturer" in row:
        update["Manufacturer"] = product["manufacturer"]
    return update, ""


def row_by_hand(
    part_number: str,
    sheet: str,
    root,
    symbol: str,
    symbol_library: str,
    footprint: str,
    footprint_library: str,
    manufacturer: str = "",
    description: str = "",
    package: str = "",
    comment: str = "",
    value: str = "",
    lcsc: str = "",
    mouser: str = "",
    digikey: str = "",
    datasheet: str = "",
    source_url: str = "",
    preferred: bool = False,
    notes: str = "",
    checked: Optional[str] = None,
) -> Dict[str, object]:
    """A database row for a part entered by hand from a distributor's page.

    For what LCSC does not list: the part numbers at Mouser and DigiKey are typed in, because
    those two give catalogue data to a script only with an account key.
    """
    checked = checked or datetime.date.today().isoformat()
    supplier, number = next(
        ((name, text) for name, text in (("LCSC", lcsc), ("Mouser", mouser), ("DigiKey", digikey)) if text),
        ("", ""),
    )
    return {
        "PartNumber": part_number.strip(),
        "Component_Type": _COMPONENT_TYPES.get(sheet, ""),
        "Comment": comment or part_number.strip(),
        "Value": value,
        "Description": description,
        "Manufacturer": manufacturer,
        "Package": package,
        "Mounting_Type": mounting_type(package),
        "Library Ref": symbol,
        "Library Path": library_path(root, SYMBOL_FOLDER, symbol_library),
        "Footprint Ref": footprint,
        "Footprint Path": library_path(root, FOOTPRINT_FOLDER, footprint_library),
        "LCSC_Part_Number": lcsc,
        "Mouser_Part_Number": mouser,
        "DigiKey_Part_Number": digikey,
        "Supplier": supplier,
        "Supplier_Part_Number": number,
        "Catalog_Part_Number": f"{supplier.upper()}:{number}" if supplier else "",
        "Datasheet_URL": datasheet,
        "Source_URL": source_url,
        "Data_Checked_Date": checked,
        "Record_Status": (
            f"Entered by hand on {checked}; not read from a supplier's service. "
            "Part number, symbol pins and land pattern are to be checked against the datasheet."
        ),
        "Source_Notes": notes,
        "Preferred": "Yes" if preferred else "",
    }


_QUANTITY = re.compile(r"^\s*([+-]?\d+(?:\.\d+)?)(?:\s*/\s*(\d+(?:\.\d+)?))?\s*([kmuµμMG]?)\s*([A-Za-zΩ]+)\s*$")
_PREFIXES = {"": 1.0, "k": 1e3, "M": 1e6, "G": 1e9, "m": 1e-3, "u": 1e-6, "µ": 1e-6, "μ": 1e-6}
_DRIFT = re.compile(r"^\s*±?\s*(\d+(?:\.\d+)?)\s*ppm\s*/\s*(?:℃|°C|C|K)\s*$", re.IGNORECASE)


def _whole(number: float):
    """75 for 75.0: a whole number is written as one."""
    return int(number) if number == int(number) else number


def quantity(text: str, unit: str):
    """``75V`` as 75, ``200mW`` as 0.2, ``1/10W`` as 0.1; ``None`` for anything else, a range included."""
    match = _QUANTITY.match(text or "")
    if not match or match.group(4) != unit:
        return None
    number = float(match.group(1))
    if match.group(2):
        divisor = float(match.group(2))
        if not divisor:
            return None
        number /= divisor
    return _whole(round(number * _PREFIXES[match.group(3)], 12))


def _temperature_range(text: str) -> tuple:
    numbers = re.findall(r"[+-]?\d+(?:\.\d+)?", text or "")
    if len(numbers) != 2:
        return None, None
    low, high = float(numbers[0]), float(numbers[1])
    return (_whole(low), _whole(high)) if low < high else (None, None)


def older_columns(product: dict) -> Dict[str, object]:
    """What LCSC says of a part, in the columns the two older sheets describe a part with."""
    parameters = product.get("parameters") or {}
    coefficient = parameters.get("Temperature Coefficient", "")
    drift = _DRIFT.match(coefficient)
    low, high = _temperature_range(parameters.get("Operating Temperature", ""))
    return {
        "Tolerance": parameters.get("Tolerance", ""),
        "Voltage": quantity(parameters.get("Voltage Rating", ""), "V"),
        "Power_Rating_W": quantity(parameters.get("Power(Watts)", ""), "W"),
        # The same LCSC parameter is a drift in ppm for a resistor and the dielectric for a capacitor.
        "Dielectric": "" if "ppm" in coefficient.lower() else coefficient,
        "Temperature_Coefficient_ppm_C": _whole(float(drift.group(1))) if drift else None,
        "Construction": parameters.get("Type") or product.get("category", ""),
        "Operating_Temperature_C": parameters.get("Operating Temperature", ""),
        "Min_Operating_Temp_C": low,
        "Max_Operating_Temp_C": high,
    }


def fit_to_sheet(row: Dict[str, object], header: Sequence[str], product: Optional[dict] = None) -> Tuple[Dict[str, object], List[str]]:
    """The row as a sheet with these columns can hold it, and the values it has no column for.

    A sheet made by this tool takes the row as it is. The two older sheets have columns of their
    own instead of some standard ones: those are filled from the LCSC answer, and what still has
    no column is named so that the caller can say so.
    """
    fitted = {name: value for name, value in row.items() if name in header}
    if product is not None:
        for name, value in older_columns(product).items():
            if name in header and name not in fitted and value not in (None, ""):
                fitted[name] = value
    left_out = [name for name, value in row.items() if name not in header and value not in (None, "")]
    if "Operating_Temperature" in left_out and "Operating_Temperature_C" in header:
        fitted.setdefault("Operating_Temperature_C", row["Operating_Temperature"])
        left_out.remove("Operating_Temperature")
    return fitted, left_out


# ------------------------------------------------------------------ the symbol and footprint folders

def symbol_names(schlib_path) -> List[str]:
    """The component names of a schematic library, from its header."""
    header = CompoundFile(schlib_path).read("FileHeader")
    length = struct.unpack_from("<I", header, 0)[0] & 0x00FFFFFF
    names = []
    for part in header[4:4 + length].rstrip(b"\x00").split(b"|"):
        key, separator, value = part.partition(b"=")
        if separator and key.upper().startswith(b"LIBREF"):
            names.append(value.decode("cp1252", errors="replace"))
    return names


def footprint_names(pcblib_path) -> List[str]:
    """The footprint names of a PCB library, from its table of contents."""
    library = CompoundFile(pcblib_path)
    contents = library.read_or_empty("Library/ComponentParamsTOC/Data")
    names = []
    for line in contents[4:].decode("cp1252", errors="replace").splitlines():
        # Searched, not matched at the start: a library that holds a name outside the ANSI set
        # begins its table with "|UNICODE=EXISTS", written straight before the first "Name=".
        match = re.search(r"Name=([^|]*)", line.strip("\x00"))
        if match:
            names.append(match.group(1))
    return names


def library_contents(root) -> dict:
    """Every symbol and footprint of the reference library: file name -> names."""
    root = Path(root)
    symbols = {path.name: symbol_names(path) for path in sorted((root / SYMBOL_FOLDER).glob("*.SchLib"))}
    footprints = {path.name: footprint_names(path) for path in sorted((root / FOOTPRINT_FOLDER).glob("*.PcbLib"))}
    return {"symbols": symbols, "footprints": footprints}


def find_models(contents: dict, words: Sequence[str], kind: Optional[str] = None, limit: int = 40) -> List[dict]:
    """Symbols and footprints whose name holds every word, the shortest names first.

    ``kind`` is ``symbol`` or ``footprint`` to look for one of the two only.
    """
    wanted = [word.lower() for word in words if word.strip()]
    found = []
    for model_kind, group in (("symbol", "symbols"), ("footprint", "footprints")):
        if kind and kind != model_kind:
            continue
        for library, names in sorted(contents.get(group, {}).items()):
            for name in names:
                if all(word in name.lower() for word in wanted):
                    found.append({"kind": model_kind, "library": library, "name": name})
    found.sort(key=lambda item: (item["kind"] != "symbol", len(item["name"]), item["name"].lower(), item["library"]))
    return found[:limit] if limit else found


# ------------------------------------------------------------------ reading

def read_headers(workbook_path) -> Dict[str, List[str]]:
    """The column names of every sheet."""
    with Workbook(workbook_path) as workbook:
        return {sheet: [name.strip() for name in next(workbook.rows(sheet), [])] for sheet in workbook.sheet_names}



def read_tables(workbook_path) -> Dict[str, List[Dict[str, str]]]:
    """Every sheet as a list of rows (column -> text), with ``_row`` the row number in the sheet."""
    tables: Dict[str, List[Dict[str, str]]] = {}
    with Workbook(workbook_path) as workbook:
        for sheet in workbook.sheet_names:
            rows = workbook.rows(sheet)
            header = [name.strip() for name in next(rows, [])]
            table = []
            for number, cells in enumerate(rows, start=2):
                if not any(cell.strip() for cell in cells):
                    continue
                record = {name: (cells[index].strip() if index < len(cells) else "") for index, name in enumerate(header) if name}
                record["_row"] = number
                table.append(record)
            tables[sheet] = table
    return tables


def find_key(tables: Dict[str, List[Dict[str, str]]], part_number: str) -> List[Tuple[str, Dict[str, str]]]:
    wanted = part_number.strip().lower()
    return [(sheet, row) for sheet, rows in tables.items() for row in rows if row.get(KEY_COLUMN, "").lower() == wanted]


# ------------------------------------------------------------------ checking

_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def check_database(tables: Dict[str, List[Dict[str, str]]], root=None, contents: Optional[dict] = None, examples: int = 5) -> List[dict]:
    """What is wrong with the database; one finding per kind of fault and sheet, with examples.

    ``error`` stops Altium from placing the part or makes the key ambiguous; ``warning`` is a row
    that cannot be used as it stands; ``note`` is worth knowing.
    """
    if contents is None and root is not None:
        contents = library_contents(root)
    grouped: Dict[Tuple[str, str, str], List[str]] = {}

    def add(level: str, sheet: str, message: str, where: str) -> None:
        grouped.setdefault((level, sheet, message), []).append(where)

    seen: Dict[str, Tuple[str, int]] = {}
    for sheet, rows in tables.items():
        if sheet not in SHEET_NAMES:
            add("note", sheet, "sheet is not one of the database's categories", sheet)
        columns = set(rows[0]) - {"_row"} if rows else set()
        for column in REQUIRED_COLUMNS:
            if rows and column not in columns:
                add("error", sheet, f"column '{column}' is missing", sheet)
        for row in rows:
            where = f"row {row['_row']} {row.get(KEY_COLUMN, '')}".strip()
            key = row.get(KEY_COLUMN, "")
            if not key:
                add("error", sheet, "row without a part number", where)
            elif key.lower() in seen:
                first_sheet, first_row = seen[key.lower()]
                add("error", sheet, "part number is in the database twice", f"{where} (also {first_sheet} row {first_row})")
            else:
                seen[key.lower()] = (sheet, row["_row"])
            for column, folder, kind in (("Library", SYMBOL_FOLDER, "symbols"), ("Footprint", FOOTPRINT_FOLDER, "footprints")):
                reference = row.get(f"{column} Ref", "")
                path_text = row.get(f"{column} Path", "")
                if not reference or not path_text:
                    add("error", sheet, f"row without a {column.lower()} reference or path", where)
                    continue
                if contents is None or root is None:
                    continue
                path = Path(path_text)
                expected_folder = Path(root) / folder
                if path.parent != expected_folder:
                    add("warning", sheet, f"{column.lower()} path is outside {folder}\\", f"{where}: {path_text}")
                    continue
                names = contents[kind].get(path.name)
                if names is None:
                    add("error", sheet, f"{column.lower()} library file is not in {folder}\\", f"{where}: {path.name}")
                elif reference not in names:
                    add("warning", sheet, f"{'symbol' if kind == 'symbols' else 'footprint'} is not in its library", f"{where}: {reference}")
            lcsc = row.get("LCSC_Part_Number", "")
            if lcsc and not re.fullmatch(r"C\d+", lcsc):
                add("warning", sheet, "LCSC number is not of the form C1234", f"{where}: {lcsc}")
            if sheet != "Mechanical" and not any(row.get(column, "") for column in DISTRIBUTOR_COLUMNS):
                add("note", sheet, "row without a part number at LCSC, Mouser or DigiKey", where)
            for column in ("Data_Checked_Date", STOCK_DATE_COLUMN):
                date = row.get(column, "")
                if date and not _DATE.match(date):
                    add("warning", sheet, "date is not written as YYYY-MM-DD", f"{where}: {date}")
            for column in NUMERIC_COLUMNS:
                text = row.get(column, "")
                if text:
                    try:
                        float(text)
                    except ValueError:
                        add("error", sheet, f"column '{column}' must hold numbers only", f"{where}: {text}")

    order = {"error": 0, "warning": 1, "note": 2}
    findings = [
        {"level": level, "sheet": sheet, "message": message, "count": len(places), "examples": places[:examples]}
        for (level, sheet, message), places in grouped.items()
    ]
    return sorted(findings, key=lambda finding: (order[finding["level"]], finding["sheet"], finding["message"]))


# ------------------------------------------------------------------ a design against the database

def _number(text) -> Optional[float]:
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def audit_design(components: Sequence[dict], tables: Dict[str, List[Dict[str, str]]], dblib_name: str, min_stock: int = 1000) -> dict:
    """Compare the parts of a schematic with the database: where each comes from, and LCSC's stock.

    ``components`` are the component records of the schematic reader. A part counts as taken from
    the database when Altium recorded this DbLib as its source and its key is a row of the
    database. The findings say which parts are not, and which the engineer's rule on stock speaks
    against: nothing in stock at LCSC, little in stock, a lifecycle other than normal.
    """
    index = {row.get(KEY_COLUMN, "").lower(): (sheet, row) for sheet, rows in tables.items() for row in rows if row.get(KEY_COLUMN)}
    parts: Dict[str, dict] = {}
    outside: Dict[Tuple[str, str, str], set] = {}
    seen = set()
    for component in components:
        designator = component.get("designator", "")
        seen.add(designator)
        key = (component.get("parameters") or {}).get(KEY_COLUMN) or component.get("design_item_id") or ""
        from_this_library = component.get("library_kind") == "dblib" and str(component.get("library", "")).lower() == dblib_name.lower()
        entry = index.get(key.lower()) if key else None
        if not from_this_library or entry is None:
            if not from_this_library:
                reason = "in the database, but placed from another library" if entry else "not placed from the database library"
            else:
                reason = "placed from the database library, but its part number is no longer a row of it"
            label = key or component.get("comment_text") or component.get("lib_ref") or "?"
            outside.setdefault((reason, label, str(component.get("library", ""))), set()).add(designator)
            continue
        sheet, row = entry
        part = parts.setdefault(row[KEY_COLUMN], {
            "part_number": row[KEY_COLUMN], "sheet": sheet, "row": row["_row"], "designators": set(),
            "manufacturer": row.get("Manufacturer", ""), "lcsc": row.get("LCSC_Part_Number", ""),
            "stock": _number(row.get("LCSC_Stock")), "price": _number(row.get("LCSC_Price_USD")),
            "lifecycle": row.get("Lifecycle", ""), "preferred": row.get("Preferred", "").lower() == "yes",
            "used_in_designs": int(_number(row.get("Used_In_Designs")) or 0),
        })
        part["designators"].add(designator)

    findings = []
    for (reason, label, library), designators in sorted(outside.items()):
        where = f"{label} ({', '.join(sorted(designators))})" + (f", from {library}" if library else "")
        findings.append({"level": "warning", "message": reason, "where": where})
    for part in parts.values():
        part["designators"] = sorted(part["designators"])
        part["quantity"] = len(part["designators"])
        where = f"{part['part_number']} ({', '.join(part['designators'])})"
        if not part["lcsc"]:
            findings.append({"level": "note", "message": "no LCSC number in the database: bought elsewhere", "where": where})
        elif part["stock"] is None:
            findings.append({"level": "note", "message": "LCSC stock not read yet; run 'lib refresh'", "where": where})
        elif part["stock"] <= 0:
            findings.append({"level": "warning", "message": "LCSC has none in stock", "where": f"{where}, {part['lcsc']}"})
        elif part["stock"] < min_stock:
            findings.append({"level": "note", "message": f"LCSC stock below {min_stock:,}", "where": f"{where}, {part['lcsc']}: {int(part['stock']):,}"})
        if part["lifecycle"] and part["lifecycle"].lower() != "normal":
            findings.append({"level": "warning", "message": f"lifecycle at LCSC: {part['lifecycle']}", "where": where})
    order = {"warning": 0, "note": 1}
    findings.sort(key=lambda finding: (order[finding["level"]], finding["message"], finding["where"]))

    listed = sorted(parts.values(), key=lambda part: (part["sheet"], part["part_number"].lower()))
    priced = [part for part in listed if part["price"] is not None]
    return {
        "components": len(seen),
        "from_database": sum(part["quantity"] for part in listed),
        "parts": listed,
        "findings": findings,
        "priced_parts": len(priced),
        "cost_usd": round(sum(part["price"] * part["quantity"] for part in priced), 4),
    }


# ------------------------------------------------------------------ writing (openpyxl)

def _openpyxl():
    try:
        import openpyxl
    except ImportError as failure:
        raise DatabaseError("writing the workbook needs openpyxl: py -m pip install openpyxl") from failure
    return openpyxl


def _cell_text(value) -> str:
    """A cell value as the standard-library reader reports it."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        number = float(value)
        return str(int(number)) if number == int(number) and abs(number) < 1e15 else repr(number)
    return str(value)


def _same_text(written: str, expected: str) -> bool:
    if written == expected:
        return True
    try:
        return abs(float(written) - float(expected)) <= 1e-9 * max(1.0, abs(float(expected)))
    except ValueError:
        return False


class Database:
    """The workbook, loaded as a snapshot for changing. Nothing reaches the file before ``save``."""

    def __init__(self, workbook_path) -> None:
        self.path = Path(workbook_path)
        stamp = self.path.stat()
        self._stamp = (stamp.st_size, stamp.st_mtime_ns)
        self._book = _openpyxl().load_workbook(io.BytesIO(filelock.read_snapshot(self.path)))
        # Kept, because openpyxl finds the width and height of a sheet by going through all its
        # cells: asked once per changed cell, that takes minutes on a sheet of 15 000 rows.
        self._headers: Dict[str, List[str]] = {}
        self._last_rows: Dict[str, int] = {}
        self.changes: List[str] = []

    # -------------------------------------------------------------- reading the model

    @property
    def sheets(self) -> List[str]:
        return list(self._book.sheetnames)

    def header(self, sheet: str) -> List[str]:
        if sheet not in self._headers:
            first_row = next(self._book[sheet].iter_rows(min_row=1, max_row=1, values_only=True), ())
            self._headers[sheet] = [str(value).strip() if value is not None else "" for value in first_row]
        return list(self._headers[sheet])

    def _column(self, sheet: str, name: str) -> int:
        header = self._headers[sheet] if sheet in self._headers else self.header(sheet)
        if name not in header:
            raise DatabaseError(f"sheet {sheet} has no column '{name}'")
        return header.index(name) + 1

    def rows(self, sheet: str) -> List[Dict[str, str]]:
        """The rows of a sheet as text, like ``read_tables``."""
        worksheet = self._book[sheet]
        header = self.header(sheet)
        table = []
        for number, cells in enumerate(worksheet.iter_rows(min_row=2, values_only=True), start=2):
            texts = [_cell_text(value).strip() for value in cells]
            if not any(texts):
                continue
            record = {name: (texts[index] if index < len(texts) else "") for index, name in enumerate(header) if name}
            record["_row"] = number
            table.append(record)
        return table

    def tables(self) -> Dict[str, List[Dict[str, str]]]:
        return {sheet: self.rows(sheet) for sheet in self.sheets}

    # -------------------------------------------------------------- changing the model

    def _style_header(self, worksheet, template_cell=None) -> None:
        from copy import copy

        from openpyxl.styles import Alignment, Font, PatternFill

        for cell in worksheet[1]:
            if template_cell is not None and template_cell.has_style:
                cell.font = copy(template_cell.font)
                cell.fill = copy(template_cell.fill)
                cell.alignment = copy(template_cell.alignment)
            else:
                cell.font = Font(name="Tahoma", size=10, bold=True, color="FFFFFFFF")
                cell.fill = PatternFill(fill_type="solid", fgColor="FF17365D")
                cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        worksheet.row_dimensions[1].height = 26.4

    def _refresh_filter(self, worksheet) -> None:
        from openpyxl.utils import get_column_letter

        last_column = get_column_letter(worksheet.max_column)
        worksheet.auto_filter.ref = f"A1:{last_column}{max(worksheet.max_row, 1)}"
        worksheet.freeze_panes = "A2"

    def _header_template(self):
        for sheet in self.sheets:
            cell = self._book[sheet].cell(row=1, column=1)
            if cell.value:
                return cell
        return None

    def ensure_sheet(self, sheet: str, columns: Sequence[str] = STANDARD_COLUMNS) -> bool:
        """Add an empty sheet with these columns, styled like the others; False when it exists."""
        if sheet in self._book.sheetnames:
            return False
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", sheet):
            raise DatabaseError(f"'{sheet}' cannot be a table name: letters, digits and '_' only")
        from openpyxl.utils import get_column_letter

        template = self._header_template()
        worksheet = self._book.create_sheet(sheet)
        worksheet.append(list(columns))
        self._style_header(worksheet, template)
        for index, name in enumerate(columns, start=1):
            worksheet.column_dimensions[get_column_letter(index)].width = COLUMN_WIDTHS.get(name, 20)
        worksheet.sheet_view.showGridLines = False
        self._refresh_filter(worksheet)
        self._headers[sheet] = list(columns)
        self._last_rows[sheet] = 1
        self.changes.append(f"sheet {sheet} added")
        return True

    def ensure_columns(self, sheet: str, columns: Sequence[str]) -> List[str]:
        """Append the columns the sheet lacks; returns the ones added."""
        from openpyxl.utils import get_column_letter

        worksheet = self._book[sheet]
        header = self.header(sheet)
        added = []
        for name in columns:
            if name in header:
                continue
            position = len(header) + 1
            cell = worksheet.cell(row=1, column=position, value=name)
            template = worksheet.cell(row=1, column=1)
            if template.has_style:
                from copy import copy

                cell.font, cell.fill, cell.alignment = copy(template.font), copy(template.fill), copy(template.alignment)
            worksheet.column_dimensions[get_column_letter(position)].width = COLUMN_WIDTHS.get(name, 20)
            header.append(name)
            added.append(name)
        if added:
            self._headers[sheet] = header
            self.changes.append(f"{sheet}: columns added: {', '.join(added)}")
        return added

    @staticmethod
    def _stored(column: str, value):
        """The value as the cell must hold it: numbers in numeric columns, text elsewhere."""
        if value is None or value == "":
            return None
        if column in NUMERIC_COLUMNS:
            number = float(value)
            return int(number) if number == int(number) else number
        return str(value)

    def _last_row(self, sheet: str) -> int:
        """The last row that holds a value; formatted but empty rows below it do not count."""
        if sheet not in self._last_rows:
            worksheet = self._book[sheet]
            width = max(len(self.header(sheet)), 1)
            number = worksheet.max_row
            while number > 1:
                values = next(worksheet.iter_rows(min_row=number, max_row=number, max_col=width, values_only=True), ())
                if any(value not in (None, "") for value in values):
                    break
                number -= 1
            self._last_rows[sheet] = number
        return self._last_rows[sheet]

    def append(self, sheet: str, row: Dict[str, object]) -> int:
        """Add a row; a value for a column the sheet lacks is refused. Returns the row number."""
        header = self.header(sheet)
        unknown = [name for name in row if name not in header and row[name] not in (None, "")]
        if unknown:
            raise DatabaseError(f"sheet {sheet} has no column for: {', '.join(unknown)}")
        if not str(row.get(KEY_COLUMN, "")).strip():
            raise DatabaseError("a row needs a part number")
        worksheet = self._book[sheet]
        number = self._last_row(sheet) + 1
        for index, name in enumerate(header, start=1):
            if name:
                worksheet.cell(row=number, column=index).value = self._stored(name, row.get(name))
        self._last_rows[sheet] = number
        self.changes.append(f"{sheet}: row {number} added: {row[KEY_COLUMN]}")
        return number

    def set(self, sheet: str, row_number: int, values: Dict[str, object]) -> None:
        """Write cells of one row; an empty value clears the cell."""
        worksheet = self._book[sheet]
        for name, value in values.items():
            # Assigned, not passed to cell(): openpyxl ignores a value of None there, and the cell would keep its text.
            worksheet.cell(row=row_number, column=self._column(sheet, name)).value = self._stored(name, value)

    def set_column(self, sheet: str, column: str, value: str, only_where=None) -> int:
        """Write one text into a whole column (of the rows ``only_where`` accepts); returns the count."""
        worksheet = self._book[sheet]
        index = self._column(sheet, column)
        changed = 0
        for record in self.rows(sheet):
            if only_where is not None and not only_where(record):
                continue
            if record.get(column, "") != value:
                worksheet.cell(row=record["_row"], column=index).value = self._stored(column, value)
                changed += 1
        if changed:
            self.changes.append(f"{sheet}: '{column}' set in {changed} rows")
        return changed

    def delete_rows(self, sheet: str, row_numbers: Iterable[int]) -> int:
        worksheet = self._book[sheet]
        numbers = sorted(set(row_numbers), reverse=True)
        for number in numbers:
            worksheet.delete_rows(number, 1)
        if numbers:
            self._last_rows.pop(sheet, None)
            self.changes.append(f"{sheet}: {len(numbers)} rows removed")
        return len(numbers)

    # -------------------------------------------------------------- saving

    def save(self, backup: bool = True) -> dict:
        """Write the workbook in the original's place, after proving the new file holds the model.

        Refused when the file changed since it was loaded, or when another program has it open.
        """
        stamp = self.path.stat()
        if (stamp.st_size, stamp.st_mtime_ns) != self._stamp:
            raise DatabaseError(f"{self.path.name} was changed by someone else after it was read; nothing written")
        holders = filelock.foreign_holders(self.path)
        if holders:
            raise DatabaseError(f"{self.path.name} is open in {filelock.describe(holders)}; close it there first")

        for worksheet in self._book.worksheets:
            self._refresh_filter(worksheet)
        buffer = io.BytesIO()
        self._book.save(buffer)
        data = buffer.getvalue()

        temporary = self.path.with_name(self.path.stem + ".writing" + self.path.suffix)
        temporary.write_bytes(data)
        try:
            written = read_tables(temporary)
            expected = self.tables()
            if list(written) != list(expected):
                raise DatabaseError("the written workbook has other sheets than intended")
            for sheet, rows in expected.items():
                if len(rows) != len(written[sheet]):
                    raise DatabaseError(f"sheet {sheet}: {len(written[sheet])} rows written, {len(rows)} intended")
                for intended, got in zip(rows, written[sheet]):
                    for name, text in intended.items():
                        if name != "_row" and not _same_text(got.get(name, ""), text):
                            raise DatabaseError(f"sheet {sheet} row {intended['_row']} column {name}: wrote {got.get(name)!r}, intended {text!r}")
            copy_path = None
            if backup:
                folder = self.path.parent / BACKUP_FOLDER
                folder.mkdir(exist_ok=True)
                copy_path = folder / f"{self.path.stem}_{datetime.datetime.now():%Y%m%d_%H%M%S}{self.path.suffix}"
                shutil.copy2(self.path, copy_path)
            try:
                os.replace(temporary, self.path)
            except PermissionError as failure:
                raise DatabaseError(f"{self.path.name} is open in another program; close it there first") from failure
        finally:
            if temporary.exists():
                temporary.unlink()
        stamp = self.path.stat()
        self._stamp = (stamp.st_size, stamp.st_mtime_ns)
        result = {"workbook": str(self.path), "backup": str(copy_path) if copy_path else "", "changes": list(self.changes)}
        self.changes = []
        return result


# ------------------------------------------------------------------ the DbLib

_MAPPED_FIELDS = (
    ("Description", "[Description]", 1),
    ("Comment", "[Comment]", 1),
    ("Library Ref", "[Library Ref]", 1),
    ("Footprint Ref", "[Footprint Ref]", 1),
    ("Library Path", "[Library Path]", 1),
    ("Footprint Path", "[Footprint Path]", 1),
    (KEY_COLUMN, KEY_COLUMN, 0),
)


def dblib_text(existing: str, sheets: Dict[str, Sequence[str]]) -> str:
    """The text of a DbLib that offers every sheet as a table, keeping the connection settings.

    ``sheets`` gives the columns of each sheet. Excel also shows the filtered range of a sheet as a
    table of its own; it is listed and switched off, as Altium itself does.
    """
    lines = existing.replace("\r\n", "\n").split("\n")
    kept: List[str] = []
    skipping = False
    for line in lines:
        section = re.fullmatch(r"\[(.+)\]", line.strip())
        if section:
            skipping = bool(re.fullmatch(r"(Table|FieldMap)\d+", section.group(1)))
        if not skipping:
            kept.append(line)
    while kept and not kept[-1].strip():
        kept.pop()

    table_number = 0
    for sheet in sheets:
        for name, enabled in ((f"{sheet}$", True), (f"{sheet}$_xlnm#_FilterDatabase", False)):
            table_number += 1
            kept += [f"[Table{table_number}]", "SchemaName=", f"TableName={name}", f"Enabled={enabled}", "UserWhere=0", "UserWhereText="]
    map_number = 0
    for sheet, columns in sheets.items():
        table = f"{sheet}$"
        for column, parameter, field_type in _MAPPED_FIELDS:
            if column not in columns:
                continue
            map_number += 1
            kept += [
                f"[FieldMap{map_number}]",
                f"Options=FieldName={table}.{column}|TableNameOnly={table}|FieldNameOnly={column}|FieldType={field_type}"
                f"|ParameterName={parameter}|VisibleOnAdd=False|AddMode=0|RemoveMode=0|UpdateMode=0",
            ]
    return "\r\n".join(kept) + "\r\n"


def sync_dblib(dblib_path, workbook_path=None, backup: bool = True) -> dict:
    """Make the DbLib offer every sheet of the workbook; returns the tables it now lists."""
    dblib_path = Path(dblib_path)
    existing = dblib_path.read_text(encoding="utf-8-sig", errors="replace")
    if workbook_path is None:
        match = re.search(r"^LibraryDatabasePath=(.+)$", existing, re.MULTILINE)
        if not match:
            raise DatabaseError(f"{dblib_path.name} does not name its workbook")
        workbook_path = match.group(1).strip()
    sheets = read_headers(workbook_path)
    updated = dblib_text(existing, sheets)
    changed = updated.replace("\r\n", "\n") != existing.replace("\r\n", "\n")
    if changed:
        if backup:
            folder = dblib_path.parent / BACKUP_FOLDER
            folder.mkdir(exist_ok=True)
            shutil.copy2(dblib_path, folder / f"{dblib_path.stem}_{datetime.datetime.now():%Y%m%d_%H%M%S}{dblib_path.suffix}")
        dblib_path.write_bytes(updated.encode("utf-8"))
    return {"dblib": str(dblib_path), "tables": list(sheets), "changed": changed}


def summarise(tables: Dict[str, List[Dict[str, str]]]) -> List[dict]:
    """Per sheet: rows, rows with an LCSC number, rows with stock on LCSC, preferred rows."""
    summary = []
    for sheet, rows in tables.items():
        suppliers = Counter(row.get("Supplier", "") or "(none)" for row in rows)
        summary.append({
            "sheet": sheet,
            "rows": len(rows),
            "with_lcsc_number": sum(1 for row in rows if row.get("LCSC_Part_Number")),
            "with_lcsc_stock": sum(1 for row in rows if row.get("LCSC_Stock") not in (None, "", "0")),
            "preferred": sum(1 for row in rows if row.get("Preferred", "").lower() == "yes"),
            "suppliers": dict(suppliers.most_common(4)),
        })
    return summary
