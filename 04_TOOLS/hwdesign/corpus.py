"""Build the design corpus: one JSON record per Altium project.

The corpus is the tools' memory of past work. Each record joins what the
project file, the schematic sheets and the board say about one design, so the
miner and the pattern extractor never open an Altium file themselves.
"""

from __future__ import annotations

import datetime
import hashlib
import re
from pathlib import Path
from typing import Dict, Iterable, List, Optional

from . import __version__
from .altium import read_pcbdoc, read_prjpcb, read_schdoc
from .workspace import read_json, write_json

CORPUS_SCHEMA = "hwdesign.corpus/1"
INDEX_SCHEMA = "hwdesign.corpus_index/1"

ROLE_EXAMPLE = "example"  # an approved design: the miner learns from it
ROLE_REFERENCE = "reference"  # kept for lookup; never used to derive rules
ROLE_EXCLUDED = "excluded"
ROLES = (ROLE_EXAMPLE, ROLE_REFERENCE, ROLE_EXCLUDED)

# Folders Altium fills with copies of a project. A project found there is a
# duplicate of one found elsewhere.
_GENERATED_FOLDER = re.compile(r"^(project outputs for |project logs for |history$|__previews$|\.svn$|\.git$)", re.IGNORECASE)

_GROUND_NET = re.compile(r"GND|VSS|EARTH|CHASSIS|^0V$|^PE$", re.IGNORECASE)


def is_ground_net(name: str) -> bool:
    return bool(_GROUND_NET.search(name or ""))


def designator_prefix(designator: str) -> str:
    """Return the letters a designator starts with (``R`` for ``R12``)."""
    match = re.match(r"^([A-Za-z_]+)", designator or "")
    return match.group(1).rstrip("_").upper() if match else ""


def discover_projects(source) -> List[Path]:
    """Find project files under a folder, skipping Altium's generated copies."""
    source = Path(source)
    if source.is_file():
        return [source] if source.suffix.lower() == ".prjpcb" else []
    found = []
    for candidate in sorted(source.rglob("*")):
        if candidate.suffix.lower() != ".prjpcb" or not candidate.is_file():
            continue
        relative_parts = candidate.relative_to(source).parts[:-1]
        if any(_GENERATED_FOLDER.match(part) for part in relative_parts):
            continue
        found.append(candidate)
    return found


def _slug(name: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_").lower()
    return slug or "project"


def _file_fingerprint(path: Path) -> dict:
    digest = hashlib.sha1()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    stat = path.stat()
    return {
        "size": stat.st_size,
        "modified": datetime.datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
        "sha1": digest.hexdigest(),
    }


def _hierarchy(sheets: List[dict]) -> dict:
    by_file = {sheet["file"].lower(): sheet["name"] for sheet in sheets}
    by_stem = {sheet["name"].lower(): sheet["name"] for sheet in sheets}
    children: Dict[str, List[str]] = {}
    referenced = set()
    for sheet in sheets:
        targets = []
        for symbol in sheet["sheet_symbols"]:
            file_name = Path(symbol["file"].replace("\\", "/")).name.lower()
            target = by_file.get(file_name) or by_stem.get(Path(file_name).stem)
            if target:
                targets.append(target)
                referenced.add(target)
        if targets:
            children[sheet["name"]] = targets
    top_sheets = [sheet["name"] for sheet in sheets if sheet["name"] in children and sheet["name"] not in referenced]
    return {
        "hierarchical": bool(children),
        "top_sheets": top_sheets,
        "children": children,
    }


def extract_project(project_file, project_id: Optional[str] = None) -> dict:
    """Read one project and everything it lists into a corpus record."""
    project_file = Path(project_file)
    project = read_prjpcb(project_file)
    errors: List[dict] = []
    sheets: List[dict] = []
    boards: List[dict] = []
    sources = [dict(path=project_file.name, **_file_fingerprint(project_file))]

    for document in project["documents"]:
        if not document["exists"]:
            if document["kind"] in ("schematic", "pcb"):
                errors.append({"document": document["path"], "error": "file listed in the project is missing"})
            continue
        if document["kind"] not in ("schematic", "pcb"):
            continue
        absolute = Path(document["absolute_path"])
        try:
            if document["kind"] == "schematic":
                sheet = read_schdoc(absolute)
                sheet["path"] = document["path"]
                sheets.append(sheet)
            else:
                board = read_pcbdoc(absolute)
                board["path"] = document["path"]
                boards.append(board)
            sources.append(dict(path=document["path"], **_file_fingerprint(absolute)))
        except Exception as error:  # noqa: BLE001 - keep the rest of the project
            errors.append({"document": document["path"], "error": f"{type(error).__name__}: {error}"})

    component_sheet = {}
    for sheet in sheets:
        for component in sheet["components"]:
            if component["unique_id"]:
                component_sheet[component["unique_id"]] = sheet["name"]
    for board in boards:
        for component in board["components"]:
            component["sheet"] = component_sheet.get(component["unique_id"], "")
        for warning in board.get("warnings", []):
            errors.append({"document": board["path"], "error": warning})

    power_nets = sorted({port["net"] for sheet in sheets for port in sheet["power_ports"] if port["net"]})
    designators = {component["designator"] for sheet in sheets for component in sheet["components"] if component["designator"]}

    return {
        "schema": CORPUS_SCHEMA,
        "id": project_id or _slug(project["name"]),
        "name": project["name"],
        "project_file": str(project_file),
        "extracted_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "tool_version": __version__,
        "documents": [
            {key: document[key] for key in ("path", "kind", "exists", "component_class_per_sheet", "room_per_sheet", "net_class_scope")}
            for document in project["documents"]
        ],
        "netlist_options": project["netlist_options"],
        "variants": project["variants"],
        "parameters": project["parameters"],
        "hierarchy": _hierarchy(sheets),
        "power_nets": power_nets,
        "ground_nets": [net for net in power_nets if is_ground_net(net)],
        "summary": {
            "sheets": len(sheets),
            "components": len(designators),
            "boards": len(boards),
            "copper_layers": [board["stackup"]["copper_layers"] for board in boards],
            "board_size_mm": [[board["board"]["width_mm"], board["board"]["height_mm"]] for board in boards],
        },
        "sheets": sheets,
        "boards": boards,
        "sources": sources,
        "errors": errors,
    }


# ----------------------------------------------------------------- the workspace


def corpus_folder(workspace: Path) -> Path:
    return workspace / "corpus"


def load_index(workspace: Path) -> dict:
    index = read_json(corpus_folder(workspace) / "index.json")
    if not index:
        return {"schema": INDEX_SCHEMA, "projects": []}
    return index


def _save_index(workspace: Path, index: dict) -> None:
    index["projects"].sort(key=lambda entry: entry["id"])
    write_json(corpus_folder(workspace) / "index.json", index)


def _index_entry(record: dict, role: str) -> dict:
    return {
        "id": record["id"],
        "name": record["name"],
        "role": role,
        "project_file": record["project_file"],
        "extracted_at": record["extracted_at"],
        "sheets": record["summary"]["sheets"],
        "components": record["summary"]["components"],
        "boards": record["summary"]["boards"],
        "copper_layers": record["summary"]["copper_layers"],
        "errors": len(record["errors"]),
    }


def build_corpus(sources: Iterable, workspace: Path, role: Optional[str] = None, progress=None) -> dict:
    """Extract every project found under ``sources`` into the workspace.

    A project keeps the identifier and role it already has. ``role`` sets the
    role of projects seen for the first time (default: example) and, when
    given explicitly, of every project in this run.
    """
    if role is not None and role not in ROLES:
        raise ValueError(f"role must be one of {', '.join(ROLES)}")
    index = load_index(workspace)
    by_path = {entry["project_file"].lower(): entry for entry in index["projects"]}
    used_ids = {entry["id"] for entry in index["projects"]}
    built = []

    for source in sources:
        project_files = discover_projects(source)
        if not project_files and progress:
            progress(f"no .PrjPcb found under {source}")
        for project_file in project_files:
            resolved = str(project_file.resolve())
            existing = by_path.get(resolved.lower())
            if existing:
                project_id = existing["id"]
            else:
                project_id = _slug(project_file.stem)
                suffix = 2
                while project_id in used_ids:
                    project_id = f"{_slug(project_file.stem)}_{suffix}"
                    suffix += 1
                used_ids.add(project_id)
            record = extract_project(project_file.resolve(), project_id)
            write_json(corpus_folder(workspace) / f"{project_id}.json", record)
            entry_role = role or (existing["role"] if existing else ROLE_EXAMPLE)
            entry = _index_entry(record, entry_role)
            index["projects"] = [item for item in index["projects"] if item["id"] != project_id] + [entry]
            by_path[resolved.lower()] = entry
            built.append(entry)
            if progress:
                progress(
                    f"{entry['id']}: {entry['sheets']} sheets, {entry['components']} components, "
                    f"{entry['boards']} board(s), {entry['errors']} problem(s)"
                )

    _save_index(workspace, index)
    return {"built": built, "index": index}


def set_role(workspace: Path, project_id: str, role: str) -> dict:
    if role not in ROLES:
        raise ValueError(f"role must be one of {', '.join(ROLES)}")
    index = load_index(workspace)
    for entry in index["projects"]:
        if entry["id"] == project_id:
            entry["role"] = role
            _save_index(workspace, index)
            return entry
    raise KeyError(f"no project {project_id!r} in the corpus")


def load_project(workspace: Path, project_id: str) -> dict:
    record = read_json(corpus_folder(workspace) / f"{project_id}.json")
    if record is None:
        raise KeyError(f"no project {project_id!r} in the corpus")
    return record


def load_projects(workspace: Path, roles: Iterable[str] = (ROLE_EXAMPLE,)) -> List[dict]:
    """Load the corpus records whose role is one of ``roles``."""
    wanted = set(roles)
    projects = []
    for entry in load_index(workspace)["projects"]:
        if entry["role"] not in wanted:
            continue
        record = read_json(corpus_folder(workspace) / f"{entry['id']}.json")
        if record is not None:
            projects.append(record)
    return projects
