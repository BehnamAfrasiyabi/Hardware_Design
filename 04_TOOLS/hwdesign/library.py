"""Index and search the engineer's component database library.

An Altium DbLib points at a database of parts. The index copies that database
into SQLite inside the workspace so an agent can pick parts the engineer
already has, with the symbol and footprint Altium will use, instead of
inventing part numbers.

A row in the database is a catalogue entry, not a verified part. Many rows
are distributor snapshots; the ``Record_Status`` column says so. The exact
part still has to be confirmed against the manufacturer's datasheet.

The workbook is read as a snapshot and never held open (see ``filelock``),
and the index remembers the size and time of the workbook it was built from,
so a search can say when the database has changed since.
"""

from __future__ import annotations

import datetime
import re
import sqlite3
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence

from .altium.dblib import read_dblib
from .xlsx import Workbook

INDEX_FILE = "parts.sqlite"

# Columns shown by default, in this order, when the table has them.
DEFAULT_COLUMNS = (
    "PartNumber", "Manufacturer", "Comment", "Value", "Tolerance", "Voltage", "Power_Rating_W", "Dielectric",
    "Package", "Library Ref", "Footprint Ref", "Description", "Supplier", "LCSC_Part_Number", "LCSC_Stock",
    "LCSC_Price_USD", "Preferred", "Record_Status",
)

# How the engineer chooses among parts that fit: the part he marked as preferred, then a part he
# has used before, then what LCSC holds in high stock, then the cheaper one. Stock counts by steps
# of an order of magnitude up to 100 000 pieces (``suppliers.stock_level``): above that more stock
# is no longer better and the price decides. Applied when the table has these columns.
_STOCK = "CAST(COALESCE(NULLIF(TRIM({column}), ''), '0') AS REAL)"
_POLICY_ORDER = (
    ("Preferred", "CASE WHEN LOWER(TRIM({column})) = 'yes' THEN 0 ELSE 1 END"),
    ("Used_In_Designs", "CASE WHEN CAST(COALESCE(NULLIF(TRIM({column}), ''), '0') AS REAL) > 0 THEN 0 ELSE 1 END"),
    ("LCSC_Stock", (
        f"CASE WHEN {_STOCK} >= 100000 THEN 6 WHEN {_STOCK} >= 10000 THEN 5 WHEN {_STOCK} >= 1000 THEN 4 "
        f"WHEN {_STOCK} >= 100 THEN 3 WHEN {_STOCK} >= 10 THEN 2 WHEN {_STOCK} > 0 THEN 1 ELSE 0 END DESC"
    )),
    ("LCSC_Price_USD", "CASE WHEN TRIM({column}) = '' THEN 1 ELSE 0 END, CAST(NULLIF(TRIM({column}), '') AS REAL)"),
    ("LCSC_Stock", f"{_STOCK} DESC"),
)

_MULTIPLIERS = {
    "p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "μ": 1e-6, "m": 1e-3,
    "r": 1.0, "k": 1e3, "meg": 1e6, "g": 1e9,
}
# number, optional multiplier/unit letters, then digits only when they touch
# the letters ("4K7"): "100n 50V" must not read the 50 as decimals.
_VALUE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([a-zA-Zµμ]*)(\d*)")
_UNIT_WORDS = re.compile(r"(ohms?|farads?|henr(y|ies)|f|h)$", re.IGNORECASE)


def parse_value(text: Optional[str]) -> Optional[float]:
    """Read a component value such as ``10k``, ``4K7``, ``100nF`` or ``0Ω``.

    Returns the value in base units (ohm, farad, henry) or ``None``. An upper
    case ``M`` is mega and a lower case ``m`` is milli, as in SI.
    """
    if text is None:
        return None
    cleaned = str(text).strip().replace(",", ".")
    match = _VALUE.match(cleaned)
    if not match:
        return None
    number, letters, tail = match.group(1), match.group(2), match.group(3)
    letters = _UNIT_WORDS.sub("", letters)
    if letters == "M" or letters.lower() == "meg":
        factor = 1e6
    elif letters == "":
        factor = 1.0
    else:
        factor = _MULTIPLIERS.get(letters[0].lower() if letters[0] not in "µμ" else "µ")
        if factor is None or len(letters) > 1:
            return None
    if tail and "." not in number and letters:
        # "4K7" style: the multiplier letter stands where the decimal point is.
        return float(f"{number}.{tail}") * factor
    return float(number) * factor


def index_path(workspace: Path) -> Path:
    return workspace / "library" / INDEX_FILE


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _connect(workspace: Path) -> sqlite3.Connection:
    path = index_path(workspace)
    if not path.exists():
        raise FileNotFoundError(f"no parts index at {path}; run 'lib index <file.DbLib>' first")
    connection = sqlite3.connect(str(path))
    connection.row_factory = sqlite3.Row
    return connection


def build_index(source, workspace: Path, progress=None) -> dict:
    """Copy the database behind a DbLib (or a bare .xlsx) into the workspace."""
    source = Path(source)
    if source.suffix.lower() == ".dblib":
        link = read_dblib(source)
        database = Path(link["database_path"])
        wanted = [table["sheet"] for table in link["tables"] if table["enabled"]]
        field_map = link["field_map"]
    else:
        database = source
        wanted = []
        field_map = {}
    if database.suffix.lower() != ".xlsx":
        raise ValueError(f"only Excel (.xlsx) databases are supported; this library points at {database}")
    if not database.exists():
        raise FileNotFoundError(f"database not found: {database}")

    target = index_path(workspace)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".tmp")
    if temporary.exists():
        temporary.unlink()
    # Taken before the snapshot: a workbook saved while it is being read then
    # shows up as changed on the next search.
    stamp = database.stat()
    connection = sqlite3.connect(str(temporary))
    connection.execute("CREATE TABLE _tables (name TEXT PRIMARY KEY, columns TEXT, row_count INTEGER)")
    connection.execute("CREATE TABLE _meta (key TEXT PRIMARY KEY, value TEXT)")

    tables = []
    with Workbook(database) as workbook:
        sheets = [name for name in workbook.sheet_names if not wanted or name in wanted]
        for sheet in sheets:
            rows = workbook.rows(sheet)
            header = next(rows, None)
            if not header:
                continue
            columns = []
            used = set()
            for position, name in enumerate(header):
                name = name.strip()
                if not name or name.lower() in used:
                    columns.append(None)
                    continue
                used.add(name.lower())
                columns.append(name)
            kept = [(position, name) for position, name in enumerate(columns) if name]
            value_position = next((position for position, name in kept if name.lower() == "value"), None)

            definition = ", ".join(f"{_quote(name)} TEXT" for _, name in kept)
            connection.execute(f"CREATE TABLE {_quote(sheet)} (_row INTEGER, _value REAL, _text TEXT, {definition})")
            placeholders = ", ".join("?" for _ in range(len(kept) + 3))
            insert = f"INSERT INTO {_quote(sheet)} VALUES ({placeholders})"

            batch = []
            count = 0
            for row_number, row in enumerate(rows, start=2):
                values = [row[position].strip() if position < len(row) else "" for position, _ in kept]
                if not any(values):
                    continue
                numeric = parse_value(row[value_position]) if value_position is not None and value_position < len(row) else None
                batch.append([row_number, numeric, " ".join(values).lower()] + values)
                count += 1
                if len(batch) >= 2000:
                    connection.executemany(insert, batch)
                    batch = []
            if batch:
                connection.executemany(insert, batch)
            connection.execute(f"CREATE INDEX {_quote('ix_' + sheet + '_value')} ON {_quote(sheet)} (_value)")
            connection.execute(
                "INSERT INTO _tables VALUES (?, ?, ?)", (sheet, "\x1f".join(name for _, name in kept), count)
            )
            tables.append({"table": sheet, "rows": count, "columns": [name for _, name in kept]})
            if progress:
                progress(f"{sheet}: {count} parts")

    meta = {
        "source": str(source),
        "database": str(database),
        "built": datetime.datetime.now().isoformat(timespec="seconds"),
        "field_map": repr(field_map),
        "database_size": str(stamp.st_size),
        "database_mtime_ns": str(stamp.st_mtime_ns),
    }
    connection.executemany("INSERT INTO _meta VALUES (?, ?)", list(meta.items()))
    connection.commit()
    connection.close()
    temporary.replace(target)
    return {"index": str(target), "database": str(database), "tables": tables}


def index_state(workspace: Path) -> dict:
    """Say when the index was built and whether the database changed since.

    ``stale`` is True when the workbook's size or time differs from what the
    index recorded, False when both match, and None when that cannot be told
    (the workbook is not at its recorded place, or the index is an old one).
    """
    connection = _connect(workspace)
    try:
        meta = dict(connection.execute("SELECT key, value FROM _meta").fetchall())
    finally:
        connection.close()
    state = {"built": meta.get("built", ""), "database": meta.get("database", ""), "stale": None, "note": ""}
    database = Path(state["database"]) if state["database"] else None
    if "database_size" not in meta or "database_mtime_ns" not in meta:
        state["note"] = "this index does not record which version of the database it was built from; run 'lib index' again"
        return state
    if database is None or not database.exists():
        state["note"] = f"the database is not at {state['database']}, so the index cannot be compared with it"
        return state
    stamp = database.stat()
    state["stale"] = str(stamp.st_size) != meta["database_size"] or str(stamp.st_mtime_ns) != meta["database_mtime_ns"]
    if state["stale"]:
        state["note"] = (
            f"{database.name} changed after this index was built ({state['built']}); "
            "run 'lib index' again before choosing parts"
        )
    return state


def index_source(workspace: Path) -> dict:
    """The library file and the database the index was built from."""
    connection = _connect(workspace)
    try:
        meta = dict(connection.execute("SELECT key, value FROM _meta").fetchall())
    finally:
        connection.close()
    return {"source": meta.get("source", ""), "database": meta.get("database", "")}


def list_tables(workspace: Path) -> List[dict]:
    connection = _connect(workspace)
    try:
        rows = connection.execute("SELECT name, columns, row_count FROM _tables ORDER BY name").fetchall()
        meta = dict(connection.execute("SELECT key, value FROM _meta").fetchall())
    finally:
        connection.close()
    return [
        {"table": row["name"], "rows": row["row_count"], "columns": row["columns"].split("\x1f"), "database": meta.get("database", "")}
        for row in rows
    ]


def _resolve_column(columns: Sequence[str], wanted: str) -> str:
    lowered = {name.lower(): name for name in columns}
    normalised = {re.sub(r"[\s_]+", "", name.lower()): name for name in columns}
    if wanted.lower() in lowered:
        return lowered[wanted.lower()]
    key = re.sub(r"[\s_]+", "", wanted.lower())
    if key in normalised:
        return normalised[key]
    raise KeyError(f"no column {wanted!r}; columns: {', '.join(columns)}")


def find_parts(
    workspace: Path,
    table: Optional[str] = None,
    value: Optional[str] = None,
    text: Optional[str] = None,
    where: Optional[Dict[str, str]] = None,
    contains: Optional[Dict[str, str]] = None,
    columns: Optional[Iterable[str]] = None,
    limit: int = 20,
) -> dict:
    """Search the parts index.

    ``value``     a component value in any spelling (10k, 4K7, 100nF)
    ``text``      words that must all appear somewhere in the row
    ``where``     column equals value, ignoring case
    ``contains``  column contains value, ignoring case
    """
    available = list_tables(workspace)
    selected = [item for item in available if table is None or item["table"].lower() == table.lower()]
    if not selected:
        raise KeyError(f"no table {table!r}; tables: {', '.join(item['table'] for item in available)}")

    target_value = None
    if value is not None:
        target_value = parse_value(value)
        if target_value is None:
            raise ValueError(f"cannot read {value!r} as a component value")

    connection = _connect(workspace)
    results = []
    total = 0
    try:
        for item in selected:
            clauses = []
            parameters: List = []
            try:
                for column, wanted in (where or {}).items():
                    clauses.append(f"LOWER(TRIM({_quote(_resolve_column(item['columns'], column))})) = ?")
                    parameters.append(wanted.strip().lower())
                for column, wanted in (contains or {}).items():
                    clauses.append(f"LOWER({_quote(_resolve_column(item['columns'], column))}) LIKE ?")
                    parameters.append(f"%{wanted.strip().lower()}%")
            except KeyError:
                if table is not None:
                    raise
                continue  # a table without that column cannot match
            if target_value is not None:
                tolerance = max(abs(target_value) * 1e-6, 1e-18)
                clauses.append("_value BETWEEN ? AND ?")
                parameters += [target_value - tolerance, target_value + tolerance]
            for word in (text or "").lower().split():
                clauses.append("_text LIKE ?")
                parameters.append(f"%{word}%")
            condition = " AND ".join(clauses) if clauses else "1"
            name = _quote(item["table"])
            total += connection.execute(f"SELECT COUNT(*) FROM {name} WHERE {condition}", parameters).fetchone()[0]
            if len(results) >= limit:
                continue
            shown = [column for column in (columns or DEFAULT_COLUMNS) if column.lower() in {c.lower() for c in item["columns"]}]
            shown = [_resolve_column(item["columns"], column) for column in shown]
            selection = ", ".join(_quote(column) for column in shown) or "_row"
            lowered = {column.lower(): column for column in item["columns"]}
            ordering = [
                expression.format(column=_quote(lowered[column.lower()]))
                for column, expression in _POLICY_ORDER
                if column.lower() in lowered
            ]
            query = f"SELECT _row, {selection} FROM {name} WHERE {condition} ORDER BY {', '.join(ordering + ['_row'])} LIMIT ?"
            for row in connection.execute(query, parameters + [limit - len(results)]):
                record = {"table": item["table"], "row": row["_row"]}
                record.update({column: row[column] for column in shown if row[column] not in (None, "")})
                results.append(record)
    finally:
        connection.close()
    result = {"matches": total, "shown": len(results), "parts": results}
    note = index_state(workspace)["note"]
    if note:
        result["warning"] = note
    return result
