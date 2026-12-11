"""Minimal reader for Excel workbooks (.xlsx), using only the standard library.

It reads cell values as text, which is all a database library needs. Styles,
formulas and dates are not interpreted: a formula cell yields its cached
result and a date yields its serial number.

The workbook is read into memory when it is opened and the file is let go at
once. Altium reaches an Excel database through the ACE driver, and that driver
cannot open a workbook any other program has open (see ``filelock``), so a
reader that kept the file open would break the engineer's DbLib for as long as
it ran.
"""

from __future__ import annotations

import io
import re
import zipfile
from pathlib import Path
from typing import Dict, Iterator, List, Optional
from xml.etree import ElementTree

from .filelock import read_snapshot

_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_RELATIONSHIPS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PACKAGE_RELATIONSHIPS = "http://schemas.openxmlformats.org/package/2006/relationships"

_CELL_REFERENCE = re.compile(r"^([A-Z]+)")
_LONG_FLOAT = re.compile(r"^-?\d+\.\d{12,}$")
_EXPONENT = re.compile(r"^-?\d+(\.\d+)?[eE][-+]?\d+$")


def _tag(name: str) -> str:
    return f"{{{_MAIN}}}{name}"


def _column_index(reference: str) -> int:
    match = _CELL_REFERENCE.match(reference or "")
    if not match:
        return -1
    index = 0
    for letter in match.group(1):
        index = index * 26 + (ord(letter) - ord("A") + 1)
    return index - 1


def _string_item(element) -> str:
    """Concatenate the text runs of a shared or inline string."""
    parts = []
    for node in element.iter():
        if node.tag == _tag("rPh"):
            continue
        if node.tag == _tag("t") and node.text:
            parts.append(node.text)
    return "".join(parts)


def _tidy_number(text: str) -> str:
    """Excel writes 0.1 as 0.10000000000000001 and 0.0625 as 6.25E-2; return the short form."""
    if _LONG_FLOAT.match(text) or _EXPONENT.match(text):
        try:
            number = float(text)
        except ValueError:
            return text
        if number == int(number) and abs(number) < 1e15:
            return str(int(number))
        return repr(number)
    if text.endswith(".0"):
        return text[:-2]
    return text


class Workbook:
    """A snapshot of a workbook; iterate a sheet's rows with ``rows(name)``.

    The file itself is not kept open: later changes to it are not seen, and
    nothing here stops Altium or Excel from opening it.
    """

    def __init__(self, path) -> None:
        self.path = Path(path)
        self._archive = zipfile.ZipFile(io.BytesIO(read_snapshot(self.path)))
        self._shared: Optional[List[str]] = None
        self._sheets = self._sheet_files()

    def close(self) -> None:
        self._archive.close()

    def __enter__(self) -> "Workbook":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    @property
    def sheet_names(self) -> List[str]:
        return list(self._sheets)

    def _sheet_files(self) -> Dict[str, str]:
        relationships = {}
        with self._archive.open("xl/_rels/workbook.xml.rels") as handle:
            for node in ElementTree.parse(handle).getroot():
                if node.tag == f"{{{_PACKAGE_RELATIONSHIPS}}}Relationship":
                    target = node.get("Target", "")
                    target = target.lstrip("/") if target.startswith("/") else "xl/" + target
                    relationships[node.get("Id")] = target
        sheets = {}
        with self._archive.open("xl/workbook.xml") as handle:
            root = ElementTree.parse(handle).getroot()
            for node in root.iter(_tag("sheet")):
                target = relationships.get(node.get(f"{{{_RELATIONSHIPS}}}id"))
                if target:
                    sheets[node.get("name")] = target
        return sheets

    def _shared_strings(self) -> List[str]:
        if self._shared is None:
            self._shared = []
            if "xl/sharedStrings.xml" in self._archive.namelist():
                with self._archive.open("xl/sharedStrings.xml") as handle:
                    for _event, node in ElementTree.iterparse(handle):
                        if node.tag == _tag("si"):
                            self._shared.append(_string_item(node))
                            node.clear()
        return self._shared

    def rows(self, sheet_name: str) -> Iterator[List[str]]:
        """Yield each row as a list of cell texts, empty cells as ''."""
        if sheet_name not in self._sheets:
            raise KeyError(f"no sheet {sheet_name!r} in {self.path.name}; sheets: {', '.join(self._sheets)}")
        shared = self._shared_strings()
        with self._archive.open(self._sheets[sheet_name]) as handle:
            for _event, node in ElementTree.iterparse(handle):
                if node.tag != _tag("row"):
                    continue
                cells: List[str] = []
                for cell in node.iter(_tag("c")):
                    index = _column_index(cell.get("r", ""))
                    if index < 0:
                        index = len(cells)
                    kind = cell.get("t", "n")
                    value_node = cell.find(_tag("v"))
                    raw = value_node.text if value_node is not None and value_node.text is not None else ""
                    if kind == "s":
                        text = shared[int(raw)] if raw.isdigit() and int(raw) < len(shared) else ""
                    elif kind == "inlineStr":
                        inline = cell.find(_tag("is"))
                        text = _string_item(inline) if inline is not None else ""
                    elif kind == "b":
                        text = "TRUE" if raw == "1" else "FALSE"
                    elif kind in ("str", "e"):
                        text = raw
                    else:
                        text = _tidy_number(raw)
                    while len(cells) < index:
                        cells.append("")
                    if index < len(cells):
                        cells[index] = text
                    else:
                        cells.append(text)
                yield cells
                node.clear()
