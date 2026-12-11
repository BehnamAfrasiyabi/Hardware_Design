"""Reader for Altium database library link files (.DbLib).

A DbLib is INI text that points Altium at an external database (here an Excel
workbook) and says which table columns map to component parameters.
"""

from __future__ import annotations

import configparser
import re
from pathlib import Path
from typing import Dict, List

_DATA_SOURCE = re.compile(r"Data Source\s*=\s*([^;]+)", re.IGNORECASE)


def _strip_table_suffix(name: str) -> str:
    """Excel table names end with ``$``; the sheet is the name without it."""
    return name[:-1] if name.endswith("$") else name


def read_dblib(path) -> dict:
    """Return the database path, enabled tables and parameter mapping."""
    path = Path(path)
    parser = configparser.RawConfigParser(strict=False, interpolation=None, delimiters=("=",), comment_prefixes=(";",))
    parser.optionxform = str
    parser.read_string(path.read_text(encoding="utf-8-sig", errors="replace"))

    links = dict(parser.items("DatabaseLinks")) if parser.has_section("DatabaseLinks") else {}
    source_match = _DATA_SOURCE.search(links.get("ConnectionString", ""))
    connection_source = source_match.group(1).strip().strip('"') if source_match else ""
    if connection_source and not Path(connection_source).is_absolute():
        connection_source = str(path.parent / connection_source)

    database_path = links.get("LibraryDatabasePath", "")
    if not database_path:
        database_path = source_match.group(1).strip().strip('"') if source_match else ""

    relative = links.get("DatabasePathRelative", "0") == "1"
    resolved = Path(database_path)
    if database_path and (relative or not resolved.is_absolute()):
        resolved = path.parent / database_path
    if database_path and not resolved.exists():
        # The link stores an absolute path; fall back to a file of the same
        # name beside the DbLib so a moved library still resolves.
        sibling = path.parent / Path(database_path.replace("\\", "/")).name
        if sibling.exists():
            resolved = sibling

    tables: List[dict] = []
    for section in parser.sections():
        if not re.fullmatch(r"Table\d+", section):
            continue
        item = dict(parser.items(section))
        name = item.get("TableName", "")
        if "_xlnm#" in name:
            continue
        tables.append(
            {
                "table": name,
                "sheet": _strip_table_suffix(name),
                "enabled": item.get("Enabled", "True") == "True",
            }
        )

    field_map: Dict[str, Dict[str, str]] = {}
    for section in parser.sections():
        if not re.fullmatch(r"FieldMap\d+", section):
            continue
        options = {}
        for part in parser.get(section, "Options", fallback="").split("|"):
            key, separator, value = part.partition("=")
            if separator:
                options[key] = value
        table = _strip_table_suffix(options.get("TableNameOnly", ""))
        column = options.get("FieldNameOnly", "")
        if table and column:
            field_map.setdefault(table, {})[column] = options.get("ParameterName", column)

    return {
        "file": path.name,
        "database_path": str(resolved) if database_path else "",
        # The file the connection string itself names: what Altium opens.
        "connection_source": connection_source,
        "database_type": links.get("LibraryDatabaseType", ""),
        "tables": tables,
        "field_map": field_map,
    }
