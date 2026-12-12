"""Command line for the design-memory tools.

Run ``python 04_TOOLS/hwd.py --help`` from the repository root. Every command
prints text meant for a person or an agent; add ``--json`` for structured
output.
"""

from __future__ import annotations

import argparse
import json
import platform
import sys
from pathlib import Path
from typing import List, Optional

from . import __version__
from . import boardreview as boardreview_module
from . import brief as brief_module
from . import corpus as corpus_module
from . import export as export_module
from . import fabfiles as fabfiles_module
from . import flow as flow_module
from . import frames as frames_module
from . import libdb as libdb_module
from . import library as library_module
from . import live as live_module
from . import mine as mine_module
from . import patterns as patterns_module
from . import profile as profile_module
from . import sheets as sheets_module
from . import suppliers as suppliers_module
from .altium import netlist as netlist_module
from .altium import pcbdiff as pcbdiff_module
from .altium import pcblib as pcblib_module
from .altium import read_dblib, read_pcbdoc, read_prjpcb, read_schdoc
from .check import check_project, render_check
from .workspace import (
    REPOSITORY_ROOT,
    git_ignores,
    profile_json_path,
    profile_markdown_path,
    read_json,
    resolve_workspace,
    use_profile,
    workspace_is_private,
    write_json,
    write_text,
)


def _print_json(data) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, default=_json_default))


def _json_default(value):
    if isinstance(value, (set, frozenset)):
        return sorted(value)
    if isinstance(value, Path):
        return str(value)
    raise TypeError(f"cannot serialise {type(value).__name__}")


def _proposals_path(workspace: Path) -> Path:
    return workspace / "style" / "proposals.json"


def _report_path(workspace: Path) -> Path:
    return workspace / "style" / "style_report.md"


def _patterns_path(workspace: Path) -> Path:
    return workspace / "patterns" / "patterns.json"


def _sheets_path(workspace: Path) -> Path:
    return workspace / "sheets" / "catalog.json"


def _policy_folder(workspace: Path) -> Path:
    return workspace / "eda-agent-policy"


def _warn_if_exposed(workspace: Path) -> None:
    private = workspace_is_private(workspace)
    if private is False:
        print(
            f"WARNING: {workspace} is inside the repository and git does not ignore it.\n"
            "         Project data written there could be committed and published.\n"
            "         Add it to .gitignore or choose another folder with --workspace.",
            file=sys.stderr,
        )


# ---------------------------------------------------------------------- inspect


def command_inspect(arguments) -> int:
    path = Path(arguments.file)
    suffix = path.suffix.lower()
    readers = {".schdoc": read_schdoc, ".pcbdoc": read_pcbdoc, ".prjpcb": read_prjpcb, ".dblib": read_dblib}
    if suffix not in readers:
        print(f"cannot inspect {path.name}: expected .SchDoc, .PcbDoc, .PrjPcb or .DbLib", file=sys.stderr)
        return 2
    data = readers[suffix](path)
    if arguments.json:
        _print_json(data)
        return 0
    if suffix == ".schdoc":
        sheet = data["sheet"]
        print(f"{data['file']}: sheet {sheet['size']} {sheet['orientation']}, template {sheet['template'] or '(none)'}")
        print(f"  snap grid {sheet['snap_grid_mil']:g} mil, visible grid {sheet['visible_grid_mil']:g} mil")
        print("  " + ", ".join(f"{name} {count}" for name, count in sorted(data["counts"].items()) if count))
        print("  power nets: " + ", ".join(sorted({port["net"] for port in data["power_ports"]})))
    elif suffix == ".pcbdoc":
        board = data["board"]
        stack = data["stackup"]
        print(f"{data['file']}: {board['width_mm']} x {board['height_mm']} mm, {stack['copper_layers']} copper layers, {stack['thickness_mm']} mm thick")
        for layer in stack["layers"]:
            if layer["thickness_mm"] is not None:
                print(f"  {layer['name']:<18} {layer['type']:<12} {layer['thickness_mm']} mm  {layer['material']}")
        print(f"  components {len(data['components'])}, nets {len(data['nets'])}, rules {len(data['rules'])}, vias {data['vias']['count']}")
        widths = ", ".join(f"{row['width_mm']:g} mm ({row['length_mm']:.0f} mm)" for row in data["tracks"]["by_width"][:8])
        print(f"  routed widths by length: {widths}")
        for warning in data["warnings"]:
            print(f"  warning: {warning}")
    elif suffix == ".prjpcb":
        print(f"{data['file']}: {len(data['documents'])} documents")
        for document in data["documents"]:
            print(f"  {document['kind']:<20} {document['path']}" + ("" if document["exists"] else "   (missing)"))
    else:
        print(f"{data['file']}: database {data['database_path']}")
        for table in data["tables"]:
            print(f"  table {table['sheet']}" + ("" if table["enabled"] else " (disabled)"))
    return 0


# ----------------------------------------------------------------------- frames


def _schematic_sheets(target: str) -> List[Path]:
    """The sheet named, or every schematic sheet of the project named."""
    path = Path(target)
    if path.suffix.lower() == ".prjpcb":
        project = read_prjpcb(path)
        return [Path(document["absolute_path"]) for document in project["documents"]
                if document["kind"] == "schematic" and document["exists"]]
    return [path]


def command_frames_show(arguments) -> int:
    descriptions = [frames_module.describe_sheet(sheet) for sheet in _schematic_sheets(arguments.target)]
    if arguments.json:
        _print_json(descriptions)
    else:
        print("\n\n".join(frames_module.render_description(description) for description in descriptions))
    return 0


def command_frames_check(arguments) -> int:
    descriptions = [frames_module.describe_sheet(sheet) for sheet in _schematic_sheets(arguments.target)]
    violations = sum(1 for description in descriptions for finding in description["findings"] if finding["level"] == "violation")
    if arguments.json:
        _print_json([{"file": description["file"], "findings": description["findings"]} for description in descriptions])
    else:
        for description in descriptions:
            print(f"{description['file']}: {len(description['blocks'])} block(s), {len(description['findings'])} finding(s)")
            for finding in description["findings"]:
                print(f"  {finding['level']:9s} {finding['rule']}: {finding['message']}")
    return 1 if violations else 0


def command_frames_write(arguments) -> int:
    plan = read_json(Path(arguments.plan))
    if not plan:
        print(f"no plan in {arguments.plan}", file=sys.stderr)
        return 2
    try:
        if arguments.dry_run:
            items = frames_module.resolve_plan(plan)
            problems = frames_module.plan_problems(plan, items)
            result = {"file": arguments.sheet, "problems": problems, "objects": items}
        else:
            result = frames_module.write_frames(arguments.sheet, plan, backup_path=arguments.backup)
    except frames_module.FramesError as failure:
        print(f"not written: {failure}", file=sys.stderr)
        return 1
    if arguments.json:
        _print_json(result)
    elif arguments.dry_run:
        for item in result["objects"]:
            left, bottom, right, top = item["rectangle"]
            print(f"  {item['what']:10s} {item.get('name') or item['block']:20s} ({left:g}, {bottom:g})-({right:g}, {top:g})")
        print("problems: " + ("; ".join(result["problems"]) if result["problems"] else "none"))
    else:
        print(f"{len(result['added'])} objects written to {result['file']}")
        print(f"copy of the file as it was: {result['backup']}")
        print("Open the sheet in Altium, look at it, and save it there.")
    return 1 if arguments.dry_run and result["problems"] else 0


# ----------------------------------------------------------------------- corpus


def command_corpus_build(arguments) -> int:
    workspace = resolve_workspace(arguments.workspace)
    _warn_if_exposed(workspace)
    result = corpus_module.build_corpus(arguments.sources, workspace, arguments.role, progress=print)
    if arguments.json:
        _print_json(result["built"])
    else:
        print(f"{len(result['built'])} project(s) written to {corpus_module.corpus_folder(workspace)}")
    return 0 if result["built"] else 1


def command_corpus_list(arguments) -> int:
    index = corpus_module.load_index(resolve_workspace(arguments.workspace))
    if arguments.json:
        _print_json(index["projects"])
        return 0
    if not index["projects"]:
        print("The corpus is empty. Add projects with: corpus build <folder>")
        return 0
    print(f"{'id':<28} {'role':<10} {'sheets':>6} {'parts':>6} {'layers':<8} problems")
    for entry in index["projects"]:
        layers = ",".join(str(count) for count in entry["copper_layers"]) or "-"
        print(f"{entry['id']:<28} {entry['role']:<10} {entry['sheets']:>6} {entry['components']:>6} {layers:<8} {entry['errors']}")
    return 0


def command_corpus_role(arguments) -> int:
    entry = corpus_module.set_role(resolve_workspace(arguments.workspace), arguments.project, arguments.role)
    print(f"{entry['id']} is now '{entry['role']}'")
    return 0


def command_corpus_show(arguments) -> int:
    record = corpus_module.load_project(resolve_workspace(arguments.workspace), arguments.project)
    if arguments.json:
        _print_json(record)
        return 0
    print(f"{record['name']} ({record['id']})")
    print(f"  file: {record['project_file']}")
    print(f"  hierarchy: {'hierarchical' if record['hierarchy']['hierarchical'] else 'flat'}, top sheet(s): {', '.join(record['hierarchy']['top_sheets']) or '-'}")
    print(f"  power nets: {', '.join(record['power_nets'])}")
    for sheet in record["sheets"]:
        settings = sheet["sheet"]
        print(f"  sheet {sheet['name']:<44} {settings['size']:<6} {sheet['counts'].get('components', 0):>4} components  template {settings['template']}")
    for board in record["boards"]:
        print(
            f"  board {board['name']}: {board['board']['width_mm']} x {board['board']['height_mm']} mm, "
            f"{board['stackup']['copper_layers']} layers, {len(board['components'])} components, {len(board['nets'])} nets"
        )
    for problem in record["errors"]:
        print(f"  problem: {problem['document']}: {problem['error']}")
    return 0


# ------------------------------------------------------------------------ style


def command_style_mine(arguments) -> int:
    workspace = resolve_workspace(arguments.workspace)
    _warn_if_exposed(workspace)
    projects = corpus_module.load_projects(workspace)
    if not projects:
        print("No example projects in the corpus. Run: corpus build <folder>", file=sys.stderr)
        return 1
    if arguments.only:
        known = {project["id"] for project in projects}
        unknown = [identifier for identifier in arguments.only if identifier not in known]
        if unknown:
            print(f"not an example project in the corpus: {', '.join(unknown)}", file=sys.stderr)
            return 2
        projects = [project for project in projects if project["id"] in set(arguments.only)]
    proposals = mine_module.mine(projects)
    profile = profile_module.load_profile()
    write_json(_proposals_path(workspace), proposals)
    write_text(_report_path(workspace), mine_module.render_report(proposals, profile_module.decisions(profile)))
    if arguments.json:
        _print_json(proposals)
        return 0
    statuses = {}
    for candidate in proposals["candidates"]:
        statuses[candidate["status"]] = statuses.get(candidate["status"], 0) + 1
    print(f"Mined {len(projects)} example project(s).")
    print(f"  candidates: {len(proposals['candidates'])} ({', '.join(f'{count} {status}' for status, count in sorted(statuses.items()))})")
    print(f"  open questions: {len(proposals['questions'])}")
    print(f"  review report: {_report_path(workspace)}")
    return 0


def _load_proposals(workspace: Path) -> Optional[dict]:
    return read_json(_proposals_path(workspace))


def _profile_is_published() -> bool:
    """True when the profile file sits in the repository and git would commit it."""
    path = profile_json_path()
    try:
        path.relative_to(REPOSITORY_ROOT)
    except ValueError:
        return False
    return git_ignores(path) is not True


def _finish_profile_change(profile: dict, message: str, changed=()) -> int:
    profile_module.save_profile(profile)
    print(message)
    print(f"Profile revision {profile['revision']}: {profile_json_path()}")
    print(f"Rendered: {profile_markdown_path()}")
    active = (mine_module.STATUS_APPROVED, mine_module.STATUS_PROJECT_ONLY)
    named = [
        rule["id"]
        for rule in profile["rules"]
        if rule["id"] in set(changed) and rule.get("carries_names") and rule["status"] in active
    ]
    if named and _profile_is_published():
        print(
            "\nNOTE: these rules store names taken from your projects (libraries, templates, symbols,\n"
            f"      footprints, nets): {', '.join(named)}\n"
            "      The profile is committed with this repository. Read the rendered profile and make sure\n"
            "      no name identifies a client or an employer. Trim a value with 'style set', or keep a\n"
            "      profile private with --profile <file outside the repository>."
        )
    return 0


def _expand_identifiers(arguments, proposals: Optional[dict]) -> List[str]:
    identifiers = list(arguments.ids)
    if getattr(arguments, "all_repeated", False):
        if not proposals:
            raise profile_module.ProfileError("nothing mined yet; run 'style mine' first")
        identifiers += [c["id"] for c in proposals["candidates"] if c["status"] == mine_module.STATUS_REPEATED]
    excluded = set(getattr(arguments, "exclude", None) or [])
    unique = []
    for identifier in identifiers:
        if identifier not in excluded and identifier not in unique:
            unique.append(identifier)
    if not unique:
        raise profile_module.ProfileError("no rule ids given")
    return unique


def command_style_approve(arguments) -> int:
    proposals = _load_proposals(resolve_workspace(arguments.workspace))
    profile = profile_module.load_profile()
    changed = profile_module.approve(profile, proposals, _expand_identifiers(arguments, proposals), arguments.by, arguments.note)
    return _finish_profile_change(profile, f"Approved {len(changed)} rule(s): {', '.join(changed)}", changed)


def command_style_reject(arguments) -> int:
    proposals = _load_proposals(resolve_workspace(arguments.workspace))
    profile = profile_module.load_profile()
    changed = profile_module.reject(profile, proposals, _expand_identifiers(arguments, proposals), arguments.by, arguments.reason)
    return _finish_profile_change(profile, f"Rejected {len(changed)} candidate(s): {', '.join(changed)}")


def command_style_project_only(arguments) -> int:
    proposals = _load_proposals(resolve_workspace(arguments.workspace))
    profile = profile_module.load_profile()
    changed = profile_module.limit_to_project(profile, proposals, _expand_identifiers(arguments, proposals), arguments.by, arguments.note)
    return _finish_profile_change(profile, f"Limited to one project: {', '.join(changed)}", changed)


def command_style_set(arguments) -> int:
    proposals = _load_proposals(resolve_workspace(arguments.workspace))
    profile = profile_module.load_profile()
    rule = profile_module.set_expected(profile, proposals, arguments.id, arguments.expected, arguments.by, arguments.note, arguments.statement)
    return _finish_profile_change(profile, f"{rule['id']}: {rule['statement']}", [rule["id"]])


def command_style_add(arguments) -> int:
    profile = profile_module.load_profile()
    rule = profile_module.add_explicit(profile, arguments.id, arguments.statement, arguments.by, arguments.category, arguments.note)
    return _finish_profile_change(profile, f"Added {rule['id']}: {rule['statement']}")


def command_style_render(arguments) -> int:
    profile = profile_module.load_profile()
    if not profile_json_path().exists():
        # First use: write the empty profile so agents find both files.
        write_json(profile_json_path(), profile)
        print(f"Created: {profile_json_path()}")
    write_text(profile_markdown_path(), profile_module.render_markdown(profile))
    print(f"Rendered: {profile_markdown_path()}")
    return 0


def command_style_show(arguments) -> int:
    profile = profile_module.load_profile()
    statuses = [status.strip().upper() for status in arguments.status.split(",") if status.strip()]
    rules = profile_module.rules_with_status(profile, statuses)
    if arguments.category:
        rules = [rule for rule in rules if arguments.category.lower() in rule["category"].lower()]
    if arguments.json:
        _print_json(rules)
        return 0
    if not rules:
        print(f"No rules with status {', '.join(statuses)}. The style profile has not been calibrated yet.")
        return 0
    category = None
    for rule in sorted(rules, key=lambda item: (item["category"], item["id"])):
        if rule["category"] != category:
            category = rule["category"]
            print(f"\n{category}")
        print(f"  [{rule['status']}] {rule['id']}: {rule['statement']}")
    return 0


def command_style_pending(arguments) -> int:
    workspace = resolve_workspace(arguments.workspace)
    proposals = _load_proposals(workspace)
    if not proposals:
        print("Nothing mined yet. Run: style mine", file=sys.stderr)
        return 1
    decided = profile_module.decisions(profile_module.load_profile())
    pending = [candidate for candidate in proposals["candidates"] if candidate["id"] not in decided]
    questions = [question for question in proposals["questions"] if question["id"] not in decided]
    if arguments.json:
        _print_json({"candidates": pending, "questions": questions})
        return 0
    print(f"{len(pending)} candidate(s) waiting for a decision, {len(questions)} open question(s).")
    category = None
    for candidate in sorted(pending, key=lambda item: (item["category"], item["id"])):
        if candidate["category"] != category:
            category = candidate["category"]
            print(f"\n{category}")
        evidence = candidate["evidence"]
        print(
            f"  [{candidate['status']}, {candidate['confidence']}] {candidate['id']}: {candidate['statement']} "
            f"({evidence['ratio']:.0%}, {evidence['projects_agree']}/{evidence['projects_total']} projects)"
        )
    if questions:
        print("\nOpen questions (the examples disagree):")
        for question in questions:
            print(f"  {question['id']}: {mine_module.distribution_text(question['evidence'], 4)}")
    return 0


# ------------------------------------------------------------------------ check


def command_check(arguments) -> int:
    project_file = Path(arguments.project)
    if not project_file.exists():
        print(f"not found: {project_file}", file=sys.stderr)
        return 2
    project = corpus_module.extract_project(project_file.resolve())
    profile = profile_module.load_profile()
    statuses = [mine_module.STATUS_APPROVED]
    rules = list(profile["rules"])
    if arguments.include_candidates:
        proposals = _load_proposals(resolve_workspace(arguments.workspace)) or {"candidates": []}
        decided = profile_module.decisions(profile)
        rules += [candidate for candidate in proposals["candidates"] if candidate["id"] not in decided]
        statuses += [mine_module.STATUS_REPEATED, mine_module.STATUS_PROPOSED]
    report = check_project(project, rules, statuses)
    if arguments.json:
        _print_json(report)
    else:
        print(render_check(report), end="")
    return 3 if report["summary"].get("violation") else 0


# --------------------------------------------------------------------- patterns


def command_patterns_build(arguments) -> int:
    workspace = resolve_workspace(arguments.workspace)
    _warn_if_exposed(workspace)
    roles = (corpus_module.ROLE_EXAMPLE, corpus_module.ROLE_REFERENCE)
    projects = corpus_module.load_projects(workspace, roles)
    if not projects:
        print("The corpus is empty. Run: corpus build <folder>", file=sys.stderr)
        return 1
    store = patterns_module.build_patterns(projects)
    write_json(_patterns_path(workspace), store)
    kinds = {}
    for pattern in store["patterns"]:
        kinds[pattern["kind"]] = kinds.get(pattern["kind"], 0) + 1
    print(f"{len(store['patterns'])} pattern(s) from {len(projects)} project(s): " + ", ".join(f"{count} {kind}" for kind, count in sorted(kinds.items())))
    if store["projects_without_board"]:
        print("No board, so no patterns: " + ", ".join(store["projects_without_board"]))
    print(f"Written to {_patterns_path(workspace)}")
    return 0


def _load_patterns(workspace: Path) -> Optional[dict]:
    store = read_json(_patterns_path(workspace))
    if store is None:
        print("No patterns yet. Run: patterns build", file=sys.stderr)
    return store


def command_patterns_find(arguments) -> int:
    store = _load_patterns(resolve_workspace(arguments.workspace))
    if store is None:
        return 1
    matches = patterns_module.find_patterns(store, " ".join(arguments.query), arguments.kind)
    groups = patterns_module.summarize(matches)
    if arguments.json:
        _print_json(groups)
        return 0
    if not groups:
        print("No pattern matches. Try the part number, the symbol name or a word from the description.")
        return 0
    print(f"{len(matches)} use(s) of {len(groups)} part(s):")
    for group in groups[: arguments.limit]:
        description = f"  {group['description']}" if group["description"] else ""
        print(f"  {group['part'] or group['lib_ref']:<34} {group['uses']} use(s) in {len(group['projects'])} project(s){description}")
        print(f"      show with: patterns show {' '.join(group['ids'][:3])}")
    if len(groups) > arguments.limit:
        print(f"  … {len(groups) - arguments.limit} more; narrow the search or raise --limit")
    return 0


def command_patterns_show(arguments) -> int:
    store = _load_patterns(resolve_workspace(arguments.workspace))
    if store is None:
        return 1
    by_id = {pattern["id"]: pattern for pattern in store["patterns"]}
    selected = []
    for target in arguments.targets:
        if target in by_id:
            selected.append(by_id[target])
        else:
            selected += patterns_module.find_patterns(store, target)
    unique = list({pattern["id"]: pattern for pattern in selected}.values())[: arguments.limit]
    if arguments.json:
        _print_json(unique)
        return 0
    if not unique:
        print("No pattern matches.")
        return 0
    print("\n".join(patterns_module.render_pattern(pattern) for pattern in unique), end="")
    print("These are records of past designs, not verified reference circuits: confirm every value against the datasheet for the new use.")
    return 0


# ---------------------------------------------------------------------- library


def _today() -> str:
    import datetime

    return datetime.date.today().isoformat()


def _pairs(items: Optional[List[str]], option: str) -> dict:
    pairs = {}
    for item in items or []:
        name, separator, value = item.partition("=")
        if not separator or not name.strip():
            raise ValueError(f"{option} expects Column=value, got {item!r}")
        pairs[name.strip()] = value
    return pairs


def command_lib_index(arguments) -> int:
    workspace = resolve_workspace(arguments.workspace)
    _warn_if_exposed(workspace)
    result = library_module.build_index(arguments.source, workspace, progress=print)
    print(f"Index written to {result['index']}")
    return 0


def command_lib_tables(arguments) -> int:
    workspace = resolve_workspace(arguments.workspace)
    tables = library_module.list_tables(workspace)
    if arguments.json:
        _print_json(tables)
        return 0
    for table in tables:
        print(f"{table['table']}: {table['rows']} parts")
        print("  columns: " + ", ".join(table["columns"]))
    note = library_module.index_state(workspace)["note"]
    if note:
        print(f"WARNING: {note}")
    return 0


def command_lib_find(arguments) -> int:
    result = library_module.find_parts(
        resolve_workspace(arguments.workspace),
        table=arguments.table,
        value=arguments.value,
        text=" ".join(arguments.text) if arguments.text else None,
        where=_pairs(arguments.where, "--where"),
        contains=_pairs(arguments.contains, "--contains"),
        columns=arguments.columns.split(",") if arguments.columns else None,
        limit=arguments.limit,
    )
    if arguments.json:
        _print_json(result)
        return 0
    print(f"{result['matches']} match(es), showing {result['shown']}:")
    for part in result["parts"]:
        head = part.get("PartNumber") or part.get("Value") or f"row {part['row']}"
        details = ", ".join(f"{key}={value}" for key, value in part.items() if key not in ("table", "row", "PartNumber"))
        print(f"  [{part['table']} row {part['row']}] {head}: {details}")
    if result["matches"]:
        print("Catalogue rows are not verified parts: confirm the exact part against the manufacturer's datasheet.")
    if result.get("warning"):
        print(f"WARNING: {result['warning']}")
    return 0


def _database_location(arguments):
    """The DbLib, its workbook and the library folder: from --dblib, or from the last 'lib index'."""
    workspace = resolve_workspace(arguments.workspace)
    if getattr(arguments, "dblib", None):
        dblib = Path(arguments.dblib)
    else:
        try:
            dblib = Path(library_module.index_source(workspace)["source"])
        except FileNotFoundError:
            raise libdb_module.DatabaseError("name the library with --dblib <file.DbLib>, or run 'lib index <file.DbLib>' once") from None
    if dblib.suffix.lower() != ".dblib" or not dblib.exists():
        raise libdb_module.DatabaseError(f"no database library at {dblib}; name it with --dblib")
    return workspace, dblib, Path(read_dblib(dblib)["database_path"]), dblib.parent


def _library_contents(workspace: Path, root: Path) -> dict:
    """Symbol and footprint names of the library folders, kept until one of the files changes."""
    files = sorted((root / libdb_module.SYMBOL_FOLDER).glob("*.SchLib")) + sorted((root / libdb_module.FOOTPRINT_FOLDER).glob("*.PcbLib"))
    stamps = {str(path): [path.stat().st_size, path.stat().st_mtime_ns] for path in files}
    cache = workspace / "library" / "contents.json"
    kept = read_json(cache)
    if kept and kept.get("stamps") == stamps:
        return kept["contents"]
    contents = libdb_module.library_contents(root)
    write_json(cache, {"stamps": stamps, "contents": contents})
    return contents


def _lcsc_cache(workspace: Path) -> Path:
    return workspace / "library" / "lcsc"


def _print_product(product: dict) -> None:
    price, price_break = suppliers_module.unit_price(product["prices"])
    print(f"{product['lcsc']}  {product['mpn']}  ({product['manufacturer']}, {product['package']})")
    print(f"  {product['parent_category']} / {product['category']}: {product['description']}")
    print(f"  LCSC stock {product['stock']:,}; " + (f"{price:g} USD each from {price_break} pcs; " if price is not None else "no price; ") + f"minimum order {product['moq']}; lifecycle {product['lifecycle'] or 'not stated'}")
    print(f"  datasheet {product['datasheet'] or '(none)'}")
    print(f"  {product['url']}  (read {product['checked']})")


def command_lib_lcsc(arguments) -> int:
    workspace = resolve_workspace(arguments.workspace)
    try:
        product = suppliers_module.lcsc_product(arguments.code, _lcsc_cache(workspace), max_age_hours=0 if arguments.fresh else suppliers_module.CACHE_HOURS)
    except suppliers_module.SupplierError as failure:
        print(str(failure), file=sys.stderr)
        return 1
    if product is None:
        print(f"LCSC lists no part {arguments.code}", file=sys.stderr)
        return 1
    if arguments.json:
        _print_json(product)
        return 0
    _print_product(product)
    for name, value in product["parameters"].items():
        print(f"    {name}: {value}")
    suggestion = libdb_module.sheet_for(product["parent_category"], product["category"])
    print(f"  sheet for this kind of part: {suggestion or '(no rule; name it with --sheet)'}")
    return 0


def _accepted_makers() -> Optional[List[str]]:
    """The engineer's own list of makers, when the profile holds one (rule PARTS.ACCEPTED_MAKERS)."""
    rule = profile_module.decisions(profile_module.load_profile()).get("PARTS.ACCEPTED_MAKERS")
    if rule and rule.get("status") == mine_module.STATUS_APPROVED and isinstance(rule.get("expected"), list) and rule["expected"]:
        return [str(name) for name in rule["expected"]]
    return None


def command_lib_search(arguments) -> int:
    workspace = resolve_workspace(arguments.workspace)
    keyword = " ".join(arguments.words)
    try:
        hits = suppliers_module.search_parts(keyword, limit=arguments.limit)
        products = []
        for hit in hits[: arguments.details]:
            product = suppliers_module.lcsc_product(hit["lcsc"], _lcsc_cache(workspace))
            if product is not None:
                product["jlcpcb_class"] = hit["jlcpcb_class"]
                products.append(product)
    except suppliers_module.SupplierError as failure:
        print(str(failure), file=sys.stderr)
        return 1
    makers = _accepted_makers()
    ranked = suppliers_module.rank_by_policy(products, makers=makers)
    for product in ranked:
        product["maker_accepted"] = suppliers_module.established(product["manufacturer"], makers)
    owned = {}
    try:
        _workspace, _dblib, workbook, _root = _database_location(arguments)
        tables = libdb_module.read_tables(workbook)
        owned = {product["lcsc"]: found[0][0] for product in ranked for found in [libdb_module.find_key(tables, product["mpn"])] if found}
    except libdb_module.DatabaseError:
        pass
    if arguments.json:
        _print_json({"keyword": keyword, "found": len(hits), "parts": ranked, "in_database": owned})
        return 0
    print(f"{len(hits)} part(s) found for '{keyword}'; the first {len(products)} read from LCSC, best choice first:")
    for product in ranked:
        price, price_break = suppliers_module.unit_price(product["prices"])
        price_text = f"{price:g} USD @{price_break}" if price is not None else "no price"
        mark = f"  [in database: {owned[product['lcsc']]}]" if product["lcsc"] in owned else ""
        maker = product["manufacturer"][:18] + ("" if product["maker_accepted"] else " ?")
        print(f"  {product['lcsc']:10s} {product['mpn'][:30]:30s} {maker:20s} {product['package'][:16]:16s} stock {product['stock']:>9,}  {price_text:18s} {product['jlcpcb_class']}{mark}")
    print(f"Order: in stock first, then makers on the list, then stock by order of magnitude up to {suppliers_module.HIGH_STOCK:,} (high stock), then the lower price.")
    print(
        "A maker marked '?' is not on " + ("the engineer's list of accepted makers (profile rule PARTS.ACCEPTED_MAKERS)." if makers else
        "the tool's proposed list of established makers; the engineer's own list goes in profile rule PARTS.ACCEPTED_MAKERS.")
    )
    return 0


def command_lib_models(arguments) -> int:
    try:
        workspace, _dblib, _workbook, root = _database_location(arguments)
    except libdb_module.DatabaseError as failure:
        print(str(failure), file=sys.stderr)
        return 2
    found = libdb_module.find_models(_library_contents(workspace, root), arguments.words, kind=arguments.kind, limit=arguments.limit)
    if arguments.json:
        _print_json(found)
        return 0
    if not found:
        print(f"No symbol or footprint of the library has all of: {' '.join(arguments.words)}")
        print("A part without a symbol or a footprint needs one drawn in the SchLib or PcbLib folder before it is added.")
        return 1
    for item in found:
        folder = libdb_module.SYMBOL_FOLDER if item["kind"] == "symbol" else libdb_module.FOOTPRINT_FOLDER
        print(f"  {item['kind']:9s} {item['name']:44s} {folder}\\{item['library']}")
    return 0


def command_lib_check(arguments) -> int:
    try:
        workspace, dblib, workbook, root = _database_location(arguments)
    except libdb_module.DatabaseError as failure:
        print(str(failure), file=sys.stderr)
        return 2
    tables = libdb_module.read_tables(workbook)
    findings = libdb_module.check_database(tables, root, _library_contents(workspace, root))
    listed = {table["sheet"] for table in read_dblib(dblib)["tables"] if table["enabled"]}
    for sheet in tables:
        if sheet not in listed:
            findings.insert(0, {"level": "error", "sheet": sheet, "message": "sheet is not a table of the DbLib; run 'lib sync-dblib'", "count": 1, "examples": []})
    summary = libdb_module.summarise(tables)
    if arguments.json:
        _print_json({"workbook": str(workbook), "summary": summary, "findings": findings})
    else:
        print(f"{workbook}")
        for item in summary:
            print(f"  {item['sheet']:18s} {item['rows']:6d} parts, {item['with_lcsc_number']:5d} with an LCSC number, {item['with_lcsc_stock']:5d} in stock at LCSC, {item['preferred']:3d} preferred")
        print(f"{len(findings)} finding(s):" if findings else "No findings.")
        for finding in findings:
            print(f"  {finding['level']:7s} {finding['sheet']}: {finding['message']} ({finding['count']})")
            for example in finding["examples"]:
                print(f"            {example}")
    return 1 if any(finding["level"] == "error" for finding in findings) else 0


def _rebuild_index(workspace: Path, dblib: Path) -> None:
    library_module.build_index(dblib, workspace)
    print("Parts index rebuilt.")


def _library_of(files: dict, name: str, named: Optional[str], kind: str, folder: str) -> str:
    """The library file that holds a symbol or footprint: the one named, or the only one that has it."""
    if named:
        if name not in files.get(named, []):
            raise libdb_module.DatabaseError(f"{kind} '{name}' is not in {folder}\\{named}; see 'lib models'")
        return named
    holders = sorted(file_name for file_name, names in files.items() if name in names)
    if not holders:
        raise libdb_module.DatabaseError(f"no library in {folder}\\ has a {kind} '{name}'; see 'lib models'")
    if len(holders) > 1:
        raise libdb_module.DatabaseError(f"{kind} '{name}' is in several libraries ({', '.join(holders)}); name one with --{kind}-library")
    return holders[0]


def command_lib_add(arguments) -> int:
    try:
        workspace, dblib, workbook, root = _database_location(arguments)
        product = None
        if arguments.lcsc:
            product = suppliers_module.lcsc_product(arguments.lcsc, _lcsc_cache(workspace))
            if product is None:
                raise libdb_module.DatabaseError(f"LCSC lists no part {arguments.lcsc}; a part LCSC does not list is added with --part-number")
            if arguments.part_number and arguments.part_number.strip().lower() != product["mpn"].lower():
                raise libdb_module.DatabaseError(f"{product['lcsc']} is {product['mpn']} at LCSC, not {arguments.part_number}")
            part_number = product["mpn"]
            sheet = arguments.sheet or libdb_module.sheet_for(product["parent_category"], product["category"])
            kind = f"'{product['parent_category']} / {product['category']}'"
        else:
            missing = [option for option, value in (
                ("--part-number", arguments.part_number), ("--sheet", arguments.sheet),
                ("--manufacturer", arguments.manufacturer), ("--description", arguments.description),
            ) if not value]
            if missing:
                raise libdb_module.DatabaseError(
                    "give --lcsc <C1234>; or, for a part LCSC does not list, the data from the distributor's page: " + ", ".join(missing) + " missing"
                )
            part_number = arguments.part_number.strip()
            sheet = arguments.sheet
            kind = "this part"
        if sheet not in libdb_module.SHEET_NAMES:
            raise libdb_module.DatabaseError(f"no sheet for {kind}; name one with --sheet: {', '.join(libdb_module.SHEET_NAMES)}")
        contents = _library_contents(workspace, root)
        # The library file of a symbol or footprint is looked up when it is not named: the
        # footprints are kept in one library per kind, and a name is in one of them.
        arguments.symbol_library = _library_of(contents["symbols"], arguments.symbol, arguments.symbol_library, "symbol", libdb_module.SYMBOL_FOLDER)
        arguments.footprint_library = _library_of(contents["footprints"], arguments.footprint, arguments.footprint_library, "footprint", libdb_module.FOOTPRINT_FOLDER)
        already = libdb_module.find_key(libdb_module.read_tables(workbook), part_number)
        if already:
            raise libdb_module.DatabaseError(f"{part_number} is already in the database: sheet {already[0][0]}, row {already[0][1]['_row']}")
        if product is not None:
            row = libdb_module.row_from_product(
                product, sheet, root, arguments.symbol, arguments.symbol_library, arguments.footprint, arguments.footprint_library,
                comment=arguments.comment or "", value=arguments.value or "", jlcpcb_class=arguments.jlcpcb_class or "",
                preferred=arguments.preferred, notes=arguments.note or "", mouser=arguments.mouser or "", digikey=arguments.digikey or "",
            )
        else:
            row = libdb_module.row_by_hand(
                part_number, sheet, root, arguments.symbol, arguments.symbol_library, arguments.footprint, arguments.footprint_library,
                manufacturer=arguments.manufacturer, description=arguments.description, package=arguments.package or "",
                comment=arguments.comment or "", value=arguments.value or "", mouser=arguments.mouser or "", digikey=arguments.digikey or "",
                datasheet=arguments.datasheet or "", source_url=arguments.source_url or "", preferred=arguments.preferred, notes=arguments.note or "",
            )
        # Every sheet has the supply columns: a sheet that lacks some gets them with this row.
        header = libdb_module.read_headers(workbook).get(sheet) or list(libdb_module.STANDARD_COLUMNS)
        header += [name for name in libdb_module.ADDED_TO_OLDER_SHEETS if name not in header]
        row, left_out = libdb_module.fit_to_sheet(row, header, product)
        if arguments.dry_run:
            if arguments.json:
                _print_json({"sheet": sheet, "row": row, "no_column_for": left_out})
            else:
                print(f"Would add to sheet {sheet}:")
                for name, value in row.items():
                    if value not in (None, ""):
                        print(f"  {name}: {value}")
                if left_out:
                    print(f"Sheet {sheet} has no column for: {', '.join(left_out)}")
            return 0
        database = libdb_module.Database(workbook)
        database.ensure_sheet(sheet)
        database.ensure_columns(sheet, libdb_module.ADDED_TO_OLDER_SHEETS)
        number = database.append(sheet, row)
        result = database.save()
        libdb_module.sync_dblib(dblib, workbook)
    except (libdb_module.DatabaseError, suppliers_module.SupplierError) as failure:
        print(f"not added: {failure}", file=sys.stderr)
        return 1
    source_text = f"{product['lcsc']}, LCSC stock {product['stock']:,}" if product is not None else "entered by hand"
    print(f"{row['PartNumber']} added to sheet {sheet}, row {number} ({source_text}).")
    if left_out:
        print(f"Sheet {sheet} has no column for: {', '.join(left_out)}")
    print(f"Copy of the workbook as it was: {result['backup']}")
    _rebuild_index(workspace, dblib)
    print("The symbol's pins and the land pattern are not checked by this command: compare them with the datasheet.")
    return 0


def command_lib_set(arguments) -> int:
    try:
        workspace, dblib, workbook, root = _database_location(arguments)
        values = _pairs(arguments.values, "lib set")
        tables = libdb_module.read_tables(workbook)
        found = libdb_module.find_key(tables, arguments.part_number)
        if not found:
            raise libdb_module.DatabaseError(f"{arguments.part_number} is not in the database")
        sheet, row = found[0]
        header = libdb_module.read_headers(workbook)[sheet]
        unknown = [name for name in values if name not in header]
        if unknown:
            raise libdb_module.DatabaseError(f"sheet {sheet} has no column {', '.join(unknown)}; its columns: {', '.join(header)}")
        for name, text in values.items():
            if name in libdb_module.NUMERIC_COLUMNS and text.strip():
                try:
                    float(text)
                except ValueError:
                    raise libdb_module.DatabaseError(f"column {name} holds numbers only, not '{text}'") from None
        if libdb_module.KEY_COLUMN in values:
            new_key = values[libdb_module.KEY_COLUMN].strip()
            if not new_key:
                raise libdb_module.DatabaseError("a row needs a part number")
            others = [item for item in libdb_module.find_key(tables, new_key) if (item[0], item[1]["_row"]) != (sheet, row["_row"])]
            if others:
                raise libdb_module.DatabaseError(f"{new_key} is already in the database: sheet {others[0][0]}, row {others[0][1]['_row']}")
        # The row must not become worse than it was: a symbol or footprint that does not exist, a malformed number.
        changed = dict(row)
        changed.update({name: text.strip() for name, text in values.items()})
        contents = _library_contents(workspace, root)
        before = {finding["message"] for finding in libdb_module.check_database({sheet: [row]}, root, contents)}
        worse = [
            finding for finding in libdb_module.check_database({sheet: [changed]}, root, contents)
            if finding["level"] != "note" and finding["message"] not in before
        ]
        if worse:
            raise libdb_module.DatabaseError("; ".join(f"{finding['message']}: {finding['examples'][0]}" for finding in worse))
        database = libdb_module.Database(workbook)
        database.set(sheet, row["_row"], values)
        database.changes.append(f"{sheet}: {row['PartNumber']}: " + ", ".join(f"{name} = {text!r}" for name, text in values.items()))
        result = database.save()
    except (libdb_module.DatabaseError, ValueError) as failure:
        print(f"not changed: {failure}", file=sys.stderr)
        return 1
    for name, text in values.items():
        print(f"{row['PartNumber']} ({sheet} row {row['_row']}): {name}: {row.get(name, '')!r} -> {text.strip()!r}")
    print(f"Copy of the workbook as it was: {result['backup']}")
    _rebuild_index(workspace, dblib)
    return 0


def _used_in_path(workspace: Path) -> Path:
    return workspace / "library" / "used_in.json"


def command_lib_audit(arguments) -> int:
    try:
        workspace, dblib, workbook, _root = _database_location(arguments)
    except libdb_module.DatabaseError as failure:
        print(str(failure), file=sys.stderr)
        return 2
    sheets = _schematic_sheets(arguments.target)
    components = [component for sheet in sheets for component in read_schdoc(sheet)["components"]]
    report = libdb_module.audit_design(components, libdb_module.read_tables(workbook), dblib.name, min_stock=arguments.min_stock)
    design = arguments.design or Path(arguments.target).stem
    counted: List[str] = []
    if arguments.count:
        ledger = read_json(_used_in_path(workspace), {"designs": {}})
        known = set(ledger["designs"].get(design, []))
        fresh = [part for part in report["parts"] if part["part_number"] not in known]
        if fresh:
            try:
                database = libdb_module.Database(workbook)
                for part in fresh:
                    database.ensure_columns(part["sheet"], ["Used_In_Designs"])
                    database.set(part["sheet"], part["row"], {"Used_In_Designs": part["used_in_designs"] + 1})
                database.changes.append(f"design {design} counted for {len(fresh)} parts")
                database.save()
            except libdb_module.DatabaseError as failure:
                print(f"not counted: {failure}", file=sys.stderr)
                return 1
            counted = [part["part_number"] for part in fresh]
            ledger["designs"][design] = sorted(known | set(counted))
            write_json(_used_in_path(workspace), ledger)
    if arguments.json:
        _print_json({"design": design, "sheets": [str(sheet) for sheet in sheets], "counted": counted, **report})
    else:
        print(f"{design}: {report['components']} components on {len(sheets)} sheet(s); {report['from_database']} placed from {dblib.name}, {len(report['parts'])} different parts.")
        for part in report["parts"]:
            stock = "stock not read" if part["stock"] is None else f"stock {int(part['stock']):>10,}"
            price = "" if part["price"] is None else f"  {part['price']:g} USD"
            print(f"  {part['quantity']:3d} x {part['part_number'][:28]:28s} {part['sheet']:16s} {part['lcsc'] or '(no LCSC number)':12s} {stock}{price}")
        if report["priced_parts"]:
            print(f"Parts cost of one board at LCSC's 100-piece price: {report['cost_usd']:g} USD for {report['priced_parts']} of {len(report['parts'])} parts with a price.")
        print(f"{len(report['findings'])} finding(s):" if report["findings"] else "No findings.")
        for finding in report["findings"]:
            print(f"  {finding['level']:7s} {finding['message']}: {finding['where']}")
        if arguments.count:
            print(f"Used_In_Designs raised for {len(counted)} part(s)." if counted else "Every part of this design was counted before.")
    if counted:
        _rebuild_index(workspace, dblib)
    return 1 if any(finding["level"] == "warning" for finding in report["findings"]) else 0


def command_lib_prefer(arguments) -> int:
    try:
        workspace, dblib, workbook, _root = _database_location(arguments)
        found = libdb_module.find_key(libdb_module.read_tables(workbook), arguments.part_number)
        if not found:
            raise libdb_module.DatabaseError(f"{arguments.part_number} is not in the database")
        sheet, row = found[0]
        database = libdb_module.Database(workbook)
        database.ensure_columns(sheet, ["Preferred"])
        database.set(sheet, row["_row"], {"Preferred": "" if arguments.off else "Yes"})
        database.changes.append(f"{sheet}: {row['PartNumber']} {'no longer ' if arguments.off else ''}preferred")
        database.save()
    except libdb_module.DatabaseError as failure:
        print(f"not changed: {failure}", file=sys.stderr)
        return 1
    print(f"{row['PartNumber']} ({sheet}) is {'no longer ' if arguments.off else ''}marked as the preferred part.")
    _rebuild_index(workspace, dblib)
    return 0


def command_lib_refresh(arguments) -> int:
    try:
        workspace, dblib, workbook, _root = _database_location(arguments)
    except libdb_module.DatabaseError as failure:
        print(str(failure), file=sys.stderr)
        return 2
    tables = libdb_module.read_tables(workbook)
    sheets = arguments.sheet or list(tables)
    unknown = [sheet for sheet in sheets if sheet not in tables]
    if unknown:
        print(f"no sheet {', '.join(unknown)}; sheets: {', '.join(tables)}", file=sys.stderr)
        return 2
    cache = _lcsc_cache(workspace)
    wanted = [(sheet, row) for sheet in sheets for row in tables[sheet] if row.get("LCSC_Part_Number")]
    if arguments.where:
        conditions = _pairs(arguments.where, "--where")
        wanted = [(sheet, row) for sheet, row in wanted if all(row.get(column, "").lower() == value.lower() for column, value in conditions.items())]
    fetched = failed = in_a_row = 0
    answers = {}
    for sheet, row in wanted:
        code = row["LCSC_Part_Number"]
        kept = suppliers_module.cached_product(code, cache, arguments.max_age)
        if kept is None:
            if arguments.max is not None and fetched >= arguments.max:
                continue
            try:
                suppliers_module.lcsc_product(code, cache, arguments.max_age)
                kept = suppliers_module.cached_product(code, cache, None)
                fetched += 1
                in_a_row = 0
            except suppliers_module.SupplierError as failure:
                failed += 1
                in_a_row += 1
                print(f"  {code}: {failure}", file=sys.stderr)
                if in_a_row >= 5:
                    print("LCSC stopped answering; run the command again later to continue.", file=sys.stderr)
                    break
                continue
            if fetched % 50 == 0:
                print(f"  {fetched} parts read from LCSC ...", flush=True)
        answers[(sheet, row["_row"])] = kept
    print(f"{len(answers)} of {len(wanted)} parts have LCSC data ({fetched} read now, {failed} failed).")
    if arguments.fetch_only:
        return 0
    try:
        database = libdb_module.Database(workbook)
        rows = {(sheet, row["_row"]): row for sheet, row in wanted}
        changed = makers = 0
        remarks = []
        supply_columns = ["LCSC_Stock", "LCSC_Price_USD", "LCSC_Price_Qty", "LCSC_MOQ", "Lifecycle", libdb_module.STOCK_DATE_COLUMN]
        for (sheet, row_number), product in answers.items():
            database.ensure_columns(sheet, supply_columns)
            update, remark = libdb_module.refresh_update(rows[(sheet, row_number)], product)
            database.set(sheet, row_number, update)
            changed += 1
            makers += 1 if "Manufacturer" in update else 0
            if remark:
                remarks.append(f"{sheet} row {row_number}: {remark}")
        if changed:
            database.changes.append(f"LCSC stock and price written for {changed} rows")
            result = database.save()
            print(f"Stock and price written for {changed} rows. Copy of the workbook as it was: {result['backup']}")
            if makers:
                print(f"Maker filled in from LCSC for {makers} rows that named none.")
            for remark in remarks:
                print(f"  CHECK the LCSC number: {remark}")
            _rebuild_index(workspace, dblib)
    except libdb_module.DatabaseError as failure:
        print(f"not written: {failure}", file=sys.stderr)
        return 1
    return 0


def _links_path(workspace: Path) -> Path:
    return workspace / "library" / "lcsc_links.json"


def command_lib_link_lcsc(arguments) -> int:
    """Give rows that have no LCSC number the number of the LCSC listing of exactly their part number."""
    try:
        workspace, dblib, workbook, _root = _database_location(arguments)
    except libdb_module.DatabaseError as failure:
        print(str(failure), file=sys.stderr)
        return 2
    tables = libdb_module.read_tables(workbook)
    sheets = arguments.sheet or list(tables)
    unknown = [sheet for sheet in sheets if sheet not in tables]
    if unknown:
        print(f"no sheet {', '.join(unknown)}; sheets: {', '.join(tables)}", file=sys.stderr)
        return 2
    conditions = _pairs(arguments.where, "--where")
    wanted = [
        (sheet, row) for sheet in sheets for row in tables[sheet]
        if row.get(libdb_module.KEY_COLUMN) and not row.get("LCSC_Part_Number")
        and all(row.get(column, "").lower() == value.lower() for column, value in conditions.items())
    ]
    taken = {row["LCSC_Part_Number"] for rows in tables.values() for row in rows if row.get("LCSC_Part_Number")}

    # What the search said of each part number is kept, the answer "not listed" too.
    kept = read_json(_links_path(workspace), {})
    asked = failed = in_a_row = 0
    for _sheet, row in wanted:
        key = row[libdb_module.KEY_COLUMN]
        if key in kept or (arguments.max is not None and asked >= arguments.max):
            continue
        try:
            listings = suppliers_module.listings_of(key)
        except suppliers_module.SupplierError as failure:
            failed += 1
            in_a_row += 1
            print(f"  {key}: {failure}", file=sys.stderr)
            if in_a_row >= 5:
                print("The parts search stopped answering; run the command again later to continue.", file=sys.stderr)
                break
            continue
        in_a_row = 0
        asked += 1
        kept[key] = {"checked": _today(), "listings": [{"lcsc": hit["lcsc"], "jlcpcb_class": hit["jlcpcb_class"]} for hit in listings]}
        if asked % 25 == 0:
            write_json(_links_path(workspace), kept)
            print(f"  {asked} part numbers looked up ...", flush=True)
    if asked:
        write_json(_links_path(workspace), kept)

    answers = [(sheet, row, kept[row[libdb_module.KEY_COLUMN]]["listings"]) for sheet, row in wanted if row[libdb_module.KEY_COLUMN] in kept]
    single = []
    for sheet, row, listings in answers:
        # An LCSC number belongs to one row: a listing another row already has is left alone.
        if len(listings) == 1 and listings[0]["lcsc"] not in taken:
            taken.add(listings[0]["lcsc"])
            single.append((sheet, row, listings[0]))
    several = [(sheet, row, listings) for sheet, row, listings in answers if len(listings) > 1]
    print(
        f"{len(answers)} of {len(wanted)} rows without an LCSC number looked up ({asked} now, {failed} failed): "
        f"{len(single)} have one LCSC listing, {len(several)} several, {sum(1 for _s, _r, listings in answers if not listings)} none."
    )
    for sheet, row, listings in several[:20]:
        print(f"  several listings, choose one with 'lib set': {sheet} row {row['_row']} {row[libdb_module.KEY_COLUMN]}: {', '.join(item['lcsc'] for item in listings)}")
    if arguments.fetch_only or not single:
        return 0
    try:
        database = libdb_module.Database(workbook)
        for sheet, row, listing in single:
            database.ensure_columns(sheet, ["LCSC_Part_Number", "JLCPCB_Class"])
            database.set(sheet, row["_row"], {"LCSC_Part_Number": listing["lcsc"], "JLCPCB_Class": listing["jlcpcb_class"]})
        database.changes.append(f"LCSC number written for {len(single)} rows")
        result = database.save()
    except libdb_module.DatabaseError as failure:
        print(f"not written: {failure}", file=sys.stderr)
        return 1
    print(f"LCSC number written for {len(single)} rows. Copy of the workbook as it was: {result['backup']}")
    print("Stock and price of these parts are not read yet: run 'lib refresh'.")
    _rebuild_index(workspace, dblib)
    return 0


def command_lib_sync_dblib(arguments) -> int:
    try:
        _workspace, dblib, workbook, _root = _database_location(arguments)
        result = libdb_module.sync_dblib(dblib, workbook)
    except libdb_module.DatabaseError as failure:
        print(str(failure), file=sys.stderr)
        return 1
    print(f"{dblib.name} lists {len(result['tables'])} tables: {', '.join(result['tables'])}" + ("" if result["changed"] else " (no change)"))
    return 0


# ----------------------------------------------------------------------- sheets


def command_sheets_build(arguments) -> int:
    workspace = resolve_workspace(arguments.workspace)
    _warn_if_exposed(workspace)
    projects = corpus_module.load_projects(workspace, (corpus_module.ROLE_EXAMPLE, corpus_module.ROLE_REFERENCE))
    if not projects:
        print("The corpus is empty. Run: corpus build <folder>", file=sys.stderr)
        return 1
    catalog = sheets_module.build_sheet_catalog(projects)
    write_json(_sheets_path(workspace), catalog)
    reusable = sum(1 for sheet in catalog["sheets"] if not sheet["top_sheet"])
    print(f"{len(catalog['sheets'])} sheet(s) from {len(projects)} project(s), {reusable} of them function sheets.")
    print(f"Written to {_sheets_path(workspace)}")
    return 0


def _load_sheets(workspace: Path) -> Optional[dict]:
    catalog = read_json(_sheets_path(workspace))
    if catalog is None:
        print("No sheet catalogue yet. Run: sheets build", file=sys.stderr)
    return catalog


def command_sheets_find(arguments) -> int:
    catalog = _load_sheets(resolve_workspace(arguments.workspace))
    if catalog is None:
        return 1
    matches = sheets_module.find_sheets(catalog, " ".join(arguments.query), arguments.include_top)
    if arguments.json:
        _print_json(matches)
        return 0
    if not matches:
        print("No sheet matches. Try a function (power, usb, rs485), a part number or a port name.")
        return 0
    print(f"{len(matches)} sheet(s):")
    for sheet in matches[: arguments.limit]:
        print("  " + sheets_module.render_sheet_line(sheet))
    if len(matches) > arguments.limit:
        print(f"  … {len(matches) - arguments.limit} more; narrow the search or raise --limit")
    print("Describe one with: sheets show <id>")
    return 0


def command_sheets_show(arguments) -> int:
    catalog = _load_sheets(resolve_workspace(arguments.workspace))
    if catalog is None:
        return 1
    selected = []
    for identifier in arguments.ids:
        sheet = sheets_module.get_sheet(catalog, identifier)
        if sheet is None:
            print(f"error: no sheet {identifier!r}; find ids with: sheets find <words>", file=sys.stderr)
            return 2
        selected.append(sheet)
    if arguments.json:
        _print_json(selected)
        return 0
    print("\n".join(sheets_module.render_sheet(sheet) for sheet in selected), end="")
    print("A reused sheet is a record of a past design: re-check every value against the datasheet for the new use.")
    return 0


# ----------------------------------------------------------------------- export


def _rules_for_export(arguments, workspace: Path):
    profile = profile_module.load_profile()
    rules = list(profile["rules"])
    if arguments.include_candidates:
        proposals = _load_proposals(workspace) or {"candidates": []}
        decided = profile_module.decisions(profile)
        rules += [candidate for candidate in proposals["candidates"] if candidate["id"] not in decided]
    return export_module.to_eda_agent_rules(rules, getattr(arguments, "name", None) or export_module.RULES_NAME, arguments.include_candidates)


def command_style_export(arguments) -> int:
    workspace = resolve_workspace(arguments.workspace)
    rules_file, _sources = _rules_for_export(arguments, workspace)
    counts = export_module.summarize(rules_file)
    if not counts["checks"]:
        print("Nothing to export: no approved rule yet. Add --include-candidates to try the mined ones.", file=sys.stderr)
        return 1
    folder = Path(arguments.out).expanduser().resolve() if arguments.out else _policy_folder(workspace)
    target = folder / "rules" / f"{rules_file['name']}.json"
    write_json(target, rules_file)
    print(f"{counts['checks']} rule(s) exported: {counts['measured']} measured by eda-agent, {counts['notes']} given to the agent as guidance.")
    print(f"Written to {target}")
    print(f"To use it in eda-agent, set EDA_AGENT_POLICY_DIR={folder} and call design_check_company_rules(rules='{rules_file['name']}').")
    return 0


# ----------------------------------------------------------------------- altium


def command_altium_status(arguments) -> int:
    command = live_module.eda_agent_command()
    with live_module.AltiumLink(command) as link:
        ping = link.ping()
        focused = link.call("proj_get_focused")
        documents = link.call("app_list_documents")
    documents = documents if isinstance(documents, list) else []
    unsaved = [document.get("file_name", "") for document in documents if document.get("modified")]
    status = {
        "eda_agent": ping.get("mcp_server_version"),
        "altium": ping.get("altium_version"),
        "bridge_script": ping.get("altium_script_version"),
        "script_matches": ping.get("version_match"),
        "saving_allowed": ping.get("saving_allowed"),
        "warnings": ping.get("warnings") or [],
        "focused_project": focused.get("project_path") if isinstance(focused, dict) else None,
        "unsaved_documents": unsaved,
    }
    if arguments.json:
        _print_json(status)
        return 0
    print(f"eda-agent {status['eda_agent']} is attached to Altium Designer {status['altium']}.")
    print(f"bridge script {status['bridge_script']}: " + ("matches the installed eda-agent" if status["script_matches"] else "DOES NOT MATCH; run eda-agent install-scripts"))
    print("synthesised keyboard and mouse input: off for calls made through hwd")
    print(f"focused project: {status['focused_project'] or '(none)'}")
    print("documents with unsaved edits in Altium: " + (", ".join(unsaved) if unsaved else "none"))
    for warning in status["warnings"]:
        print(f"warning from eda-agent: {warning}")
    return 0


def command_altium_start(arguments) -> int:
    print(live_module.start_loop())
    with live_module.AltiumLink() as link:
        ping = link.ping()
    print(f"The loop answers: Altium Designer {ping.get('altium_version')}, bridge script {ping.get('altium_script_version')}.")
    return 0


def _tool_arguments(arguments) -> dict:
    values = {}
    if arguments.args:
        try:
            values = json.loads(arguments.args)
        except ValueError as error:
            raise ValueError(f"--args is not JSON: {error}") from error
        if not isinstance(values, dict):
            raise ValueError("--args must be a JSON object")
    for item in arguments.arg or []:
        name, separator, text = item.partition("=")
        if not separator or not name.strip():
            raise ValueError(f"--arg expects name=value, got {item!r}")
        try:
            values[name.strip()] = json.loads(text)
        except ValueError:
            values[name.strip()] = text
    return values


def command_altium_call(arguments) -> int:
    tool_arguments = _tool_arguments(arguments)
    with live_module.AltiumLink(allow_ui=arguments.allow_ui) as link:
        link.ping()
        interaction = link.interaction(arguments.tool)
        if interaction != "readonly" and not arguments.allow_write:
            kind = f"marked '{interaction}'" if interaction else "not in eda-agent's catalogue"
            print(
                f"error: {arguments.tool} is {kind}, so it may change the design or open a dialog.\n"
                "       Read-only tools run freely; add --allow-write when the change is intended and the person agreed.",
                file=sys.stderr,
            )
            return 2
        if arguments.tool in live_module.SAVES_EVERYTHING and not arguments.allow_save_all:
            print(
                f"error: {arguments.tool} saves every modified document in Altium, including the person's own unsaved work.\n"
                "       Save one document with app_save_document instead, or add --allow-save-all when they asked for it.",
                file=sys.stderr,
            )
            return 2
        result = link.call(arguments.tool, tool_arguments, timeout=arguments.timeout)
    if isinstance(result, str):
        print(result)
    else:
        _print_json(result)
    return 0


def command_altium_crosscheck(arguments) -> int:
    with live_module.AltiumLink() as link:
        link.ping()
        live = live_module.read_live_project(link, arguments.project)
    project_file = Path(live["project_path"])
    if not project_file.exists():
        print(f"error: Altium reports {project_file}, which is not on disk (a project that was never saved?)", file=sys.stderr)
        return 2
    offline = corpus_module.extract_project(project_file)
    report = live_module.crosscheck(live, offline)
    report["file_problems"] = offline["errors"]
    if arguments.json:
        _print_json(report)
    else:
        print(live_module.render_crosscheck(report), end="")
        for problem in offline["errors"]:
            print(f"  could not read {problem['document']}: {problem['error']}")
    return 0 if report["agrees"] else 3


def command_altium_style_check(arguments) -> int:
    workspace = resolve_workspace(arguments.workspace)
    rules_file, sources = _rules_for_export(arguments, workspace)
    counts = export_module.summarize(rules_file)
    if not counts["checks"]:
        print("No rules to check: nothing is approved yet. Add --include-candidates to try the mined conventions.", file=sys.stderr)
        return 1
    with live_module.AltiumLink() as link:
        link.ping()
        result = live_module.run_rules(link, rules_file, arguments.project)
    if arguments.json:
        _print_json({"result": result, "sources": sources})
    else:
        print(live_module.render_rules_result(result, sources), end="")
        print(
            f"{counts['measured']} of {counts['checks']} rule(s) can be measured live. "
            "For the full comparison save the project and run: check <project.PrjPcb>"
        )
    return 0 if result.get("passed", True) else 3


# ----------------------------------------------------------------------- doctor


def command_fab_review(arguments) -> int:
    folder = Path(arguments.folder)
    if not folder.is_dir():
        print(f"not found: {folder}", file=sys.stderr)
        return 2
    limits = {
        name: value
        for name, value in (
            ("min_annular_ring", arguments.min_ring),
            ("min_paste_to_hole", arguments.paste_to_hole),
            ("min_mask_web", arguments.mask_web),
            ("via_max_diameter", arguments.via_max),
        )
        if value is not None
    }
    report = fabfiles_module.review(folder, limits)
    if arguments.json:
        _print_json(report)
    else:
        print(fabfiles_module.render_review(report), end="")
    return 3 if report["problems"] else 0


def command_netlist_show(arguments) -> int:
    loaded = netlist_module.load(arguments.source)
    nets = {name: pins for name, pins in loaded["nets"].items() if len(pins) > 1}
    if arguments.part:
        wanted = arguments.part
        rows = sorted(
            ((pin.partition(".")[2], name) for name, pins in loaded["nets"].items() for pin in pins if pin.partition(".")[0] == wanted),
            key=lambda row: netlist_module._natural(row[0]),
        )
        if arguments.json:
            _print_json({"part": wanted, "pins": [{"pin": pin, "net": name} for pin, name in rows]})
            return 0
        if not rows:
            print(f"{wanted} has no pin on a net in {loaded['name']}", file=sys.stderr)
            return 2
        print(f"{wanted} in {loaded['name']}:")
        for pin, name in rows:
            print(f"  {pin:<6} {name}")
        return 0
    if arguments.net:
        missing = [name for name in arguments.net if name not in nets]
        if missing:
            print(f"no such net in {loaded['name']}: {', '.join(missing)}", file=sys.stderr)
            return 2
        nets = {name: nets[name] for name in arguments.net}
    if arguments.json:
        _print_json({"name": loaded["name"], "kind": loaded["kind"], "nets": nets, "aliases": loaded.get("aliases", {}), "notes": loaded["notes"]})
        return 0
    parts = "" if loaded["parts"] is None else f", {len(loaded['parts'])} parts"
    print(f"{loaded['name']}: {len(nets)} nets{parts}" + (f", scope {loaded['scope']}" if loaded.get("scope") else ""))
    for name in sorted(nets, key=netlist_module._natural):
        also = loaded.get("aliases", {}).get(name)
        print(f"  {name}" + (f" (also {', '.join(also)})" if also else "") + f": {' '.join(nets[name])}")
    for note in loaded["notes"]:
        print(f"  note: {note}")
    return 0


def command_netlist_compare(arguments) -> int:
    report = netlist_module.compare_sources(arguments.first, arguments.second, names=not arguments.ignore_names)
    if arguments.json:
        _print_json(report)
    else:
        print(netlist_module.render_comparison(report), end="")
    return 3 if report["problems"] else 0


def command_patch_board_texts(arguments) -> int:
    from .patch import pcbtexts
    from .patch.storage import PatchError

    board = Path(arguments.board)
    if not board.is_file():
        print(f"not found: {board}", file=sys.stderr)
        return 2
    job = json.loads(Path(arguments.labels).read_text(encoding="utf-8"))
    labels = job.get("labels", []) if isinstance(job, dict) else job
    font_for_all = job.get("all_free_stroke_font") if isinstance(job, dict) else None
    try:
        result = pcbtexts.patch_texts(board, labels, side=arguments.side, all_free_stroke_font=font_for_all, dry_run=arguments.dry_run,
                                      backup_folder=arguments.backup_folder)
    except PatchError as failure:
        print(f"error: {failure}", file=sys.stderr)
        return 2
    if arguments.json:
        _print_json(result)
    else:
        for entry in result["report"]:
            if "text" in entry:
                print(f"  {entry['text']}: {', '.join(entry['changed']) or 'nothing'}")
            else:
                print(f"  stroke font {entry['all_free_stroke_font']} for {entry['texts']} free text(s)")
        for problem in result["problems"]:
            print(f"  PROBLEM: {problem}")
        if result["problems"]:
            print("nothing was written")
        elif arguments.dry_run:
            print(f"dry run: {len(result['report'])} change(s) would be written")
        elif result["written"]:
            print(f"written: {result['bytes_changed']} byte(s) of the text stream; copy of the file before: {result['backup']}")
            print("open the board in Altium, look at the texts and save it there")
        else:
            print("the texts already have these values: nothing was written")
    return 3 if result["problems"] else 0


def command_lib_pins(arguments) -> int:
    from .altium import schlib as schlib_module

    library = schlib_module.read_schlib(arguments.library)
    wanted = arguments.symbol.lower()
    matches = [symbol for symbol in library["symbols"] if symbol["lib_ref"].lower() == wanted] or [
        symbol for symbol in library["symbols"] if wanted in symbol["lib_ref"].lower()
    ]
    if len(matches) != 1:
        names = ", ".join(symbol["lib_ref"] for symbol in (matches or library["symbols"])[:30])
        print(f"{len(matches)} symbols match '{arguments.symbol}' in {library['file']}: {names}", file=sys.stderr)
        return 2
    symbol = matches[0]
    for pin in symbol["pins"]:
        pin["end_mil"] = list(schlib_module.pin_end(pin))
    if arguments.json:
        _print_json(symbol)
        return 0
    print(f"{symbol['lib_ref']} ({library['file']}): {symbol['parts']} part(s), body {symbol['body']} mil, footprints {', '.join(symbol['footprints']) or '-'}")
    print("  pin    name                 part  wire end (mil)   points")
    points_to = {0: "right", 1: "up", 2: "left", 3: "down"}
    for pin in sorted(symbol["pins"], key=lambda pin: (pin["part"], netlist_module._natural(pin["designator"]))):
        hidden = "  hidden" if pin["hidden"] else ""
        mode = f"  mode {pin['display_mode']}" if pin["display_mode"] else ""
        print(f"  {pin['designator']:<6} {pin['name']:<20} {pin['part']:<5} {str(tuple(pin['end_mil'])):<16} {points_to[pin['orientation']]}{hidden}{mode}")
    return 0


def _parse_value(text: str):
    """A value given on the command line: JSON when it reads as JSON (numbers, lists, objects), else the text."""
    try:
        return json.loads(text)
    except ValueError:
        return text


def command_review_board(arguments) -> int:
    board = Path(arguments.board)
    if not board.is_file():
        print(f"not found: {board}", file=sys.stderr)
        return 2
    limits = {}
    if arguments.brief:
        limits.update(brief_module.review_limits(brief_module.load(arguments.brief)))
    limits.update(_pairs_json(arguments.limit, "--limit"))
    report = boardreview_module.review(board, limits)
    if arguments.only:
        wanted = set(arguments.only)
        report["findings"] = [finding for finding in report["findings"] if finding["check"] in wanted]
        report["problems"] = [finding for finding in report["problems"] if finding["check"] in wanted]
    if arguments.json:
        _print_json(report)
    else:
        print(boardreview_module.render_review(report, examples=arguments.examples), end="")
    return 3 if report["problems"] else 0


def command_review_saves(arguments) -> int:
    before, after = Path(arguments.before), Path(arguments.after)
    for path in (before, after):
        if not path.is_file():
            print(f"not found: {path}", file=sys.stderr)
            return 2
    kind = before.suffix.lower()
    if kind != after.suffix.lower() or kind not in (".pcbdoc", ".pcblib"):
        print("give two saves of one board (.PcbDoc) or of one footprint library (.PcbLib)", file=sys.stderr)
        return 2
    if kind == ".pcblib":
        report = pcblib_module.changes(before, after)
        text = pcblib_module.render_changes(report)
    else:
        report = pcbdiff_module.changes(before, after, examples=max(arguments.examples, 1))
        text = pcbdiff_module.render(report, examples=arguments.examples)
    if arguments.json:
        _print_json(report)
    else:
        print(text, end="")
    return 0 if report["same"] else 3


def command_review_footprints(arguments) -> int:
    board, libraries = Path(arguments.board), Path(arguments.libraries)
    if not board.is_file():
        print(f"not found: {board}", file=sys.stderr)
        return 2
    if not libraries.is_dir():
        print(f"not a folder: {libraries}", file=sys.stderr)
        return 2
    report = pcblib_module.review_placed(board, libraries, arguments.part)
    if arguments.json:
        _print_json(report)
    else:
        print(pcblib_module.render_placed(report, examples=arguments.examples), end="")
    return 3 if report["different"] or report["not_found"] else 0


def _pairs_json(items: Optional[List[str]], option: str) -> dict:
    values = {}
    for item in items or []:
        name, separator, value = item.partition("=")
        if not separator or not name.strip():
            raise ValueError(f"{option} takes name=value, not '{item}'")
        values[name.strip()] = _parse_value(value)
    return values


def command_brief_new(arguments) -> int:
    path = Path(arguments.file)
    if path.exists() and not arguments.force:
        print(f"{path} exists; --force writes a new brief over it", file=sys.stderr)
        return 2
    brief = brief_module.new_brief(arguments.name, arguments.preset or "")
    brief_module.save(brief, path)
    report = brief_module.check(brief, "pcb")
    print(f"Brief written: {path}")
    print(brief_module.render_check(brief, report), end="")
    return 0


def command_brief_check(arguments) -> int:
    brief = brief_module.load(arguments.file)
    report = brief_module.check(brief, arguments.stage)
    if arguments.json:
        _print_json(report)
    else:
        print(brief_module.render_check(brief, report), end="")
    return 0 if report["ready"] else 3


def command_brief_set(arguments) -> int:
    brief = brief_module.load(arguments.file)
    try:
        entry = brief_module.set_decision(brief, arguments.id, arguments.value, arguments.status, arguments.note)
    except brief_module.BriefError as error:
        raise ValueError(str(error)) from error
    brief_module.save(brief, arguments.file)
    print(f"{arguments.id}: {entry['status']}  {entry['value']}")
    return 0


def command_brief_confirm(arguments) -> int:
    brief = brief_module.load(arguments.file)
    if not arguments.ids and not arguments.all:
        raise ValueError("name the decisions the engineer confirmed, or --all when he confirmed every proposal")
    changed = brief_module.confirm(brief, None if arguments.all else arguments.ids)
    brief_module.save(brief, arguments.file)
    print(f"{len(changed)} proposal(s) are now decided: {', '.join(changed) or 'none'}")
    return 0


def command_brief_limit(arguments) -> int:
    brief = brief_module.load(arguments.file)
    try:
        for name, value in _pairs_json(arguments.pairs, "limit").items():
            brief_module.set_limit(brief, name, value)
    except brief_module.BriefError as error:
        raise ValueError(str(error)) from error
    brief_module.save(brief, arguments.file)
    _print_json(brief["limits"])
    return 0


def command_brief_show(arguments) -> int:
    brief = brief_module.load(arguments.file)
    text = brief_module.render_brief(brief)
    if arguments.out:
        Path(arguments.out).write_text(text, encoding="utf-8")
        print(f"written: {arguments.out}")
    else:
        print(text, end="")
    return 0


def command_flow_init(arguments) -> int:
    path = Path(arguments.file)
    if path.exists():
        print(f"{path} exists: a run is not started twice", file=sys.stderr)
        return 2
    flow_module.save(flow_module.new_state(arguments.name, arguments.brief or ""), path)
    print(f"State of the run written: {path}")
    return 0


def command_flow_status(arguments) -> int:
    report = flow_module.status(flow_module.load(arguments.file))
    if arguments.json:
        _print_json(report)
    else:
        print(flow_module.render_status(report), end="")
    return 0


def command_flow_pass(arguments) -> int:
    state = flow_module.load(arguments.file)
    try:
        if arguments.gate == "brief_closed":
            brief_path = arguments.brief or state.get("brief")
            if not brief_path:
                raise ValueError("brief_closed is shown by the brief itself: give --brief")
            report = brief_module.check(brief_module.load(brief_path), "pcb")
            if not report["ready"]:
                print(brief_module.render_check(brief_module.load(brief_path), report), end="")
                return 3
        event = flow_module.record(state, arguments.gate, "passed", arguments.evidence)
    except flow_module.FlowError as error:
        raise ValueError(str(error)) from error
    flow_module.save(state, arguments.file)
    print(f"{event['time']}  {arguments.gate} passed")
    print(flow_module.render_status(flow_module.status(state)).rsplit("\n\n", 1)[-1], end="")
    return 0


def command_flow_reopen(arguments) -> int:
    state = flow_module.load(arguments.file)
    try:
        reopened = flow_module.reopen_after(state, arguments.gate, arguments.reason)
    except flow_module.FlowError as error:
        raise ValueError(str(error)) from error
    flow_module.save(state, arguments.file)
    print(f"reopened: {', '.join(reopened) or 'nothing was passed from there on'}")
    return 0


def command_doctor(arguments) -> int:
    workspace = resolve_workspace(arguments.workspace)
    private = workspace_is_private(workspace)
    index = corpus_module.load_index(workspace)
    profile = profile_module.load_profile()
    proposals = _load_proposals(workspace)
    patterns = read_json(_patterns_path(workspace))
    sheet_catalog = read_json(_sheets_path(workspace))
    roles = {}
    for entry in index["projects"]:
        roles[entry["role"]] = roles.get(entry["role"], 0) + 1
    status = {
        "version": __version__,
        "python": platform.python_version(),
        "repository": str(REPOSITORY_ROOT),
        "workspace": str(workspace),
        "workspace_private": private,
        "profile_file": str(profile_json_path()),
        "corpus_projects": roles,
        "mined_candidates": len(proposals["candidates"]) if proposals else 0,
        "open_questions": len(proposals["questions"]) if proposals else 0,
        "approved_rules": len(profile_module.rules_with_status(profile, [mine_module.STATUS_APPROVED])),
        "rejected_candidates": len(profile_module.rules_with_status(profile, [mine_module.STATUS_REJECTED])),
        "patterns": len(patterns["patterns"]) if patterns else 0,
        "sheets": len(sheet_catalog["sheets"]) if sheet_catalog else 0,
        "parts_index": library_module.index_path(workspace).exists(),
        "parts_index_note": "",
    }
    if status["parts_index"]:
        status["parts_index_note"] = library_module.index_state(workspace)["note"]
    if arguments.json:
        _print_json(status)
        return 0
    print(f"hwdesign {status['version']} on Python {status['python']}")
    print(f"repository: {status['repository']}")
    print(f"workspace:  {status['workspace']}")
    if private is True:
        print("            private: git will not commit it")
    elif private is False:
        print("            NOT PRIVATE: inside the repository and not ignored by git")
    else:
        print("            could not ask git whether this folder is ignored; check .gitignore")
    print(f"corpus:     {', '.join(f'{count} {role}' for role, count in sorted(roles.items())) or 'empty'}")
    print(f"mining:     {status['mined_candidates']} candidate(s), {status['open_questions']} open question(s)")
    print(f"profile:    {status['approved_rules']} approved, {status['rejected_candidates']} rejected  ({status['profile_file']})")
    print(f"patterns:   {status['patterns']}")
    print(f"sheets:     {status['sheets']}")
    print(f"parts index: {'built' if status['parts_index'] else 'not built'}")
    if status["parts_index_note"]:
        print(f"            WARNING: {status['parts_index_note']}")
    return 0 if private is not False else 1


def command_mcp(arguments) -> int:
    from .mcp_server import serve

    return serve(resolve_workspace(arguments.workspace), arguments.profile)


# ----------------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hwd",
        description="Design-memory tools for Altium projects: learn the engineer's conventions from approved designs and check new designs against them.",
    )
    parser.add_argument("--version", action="version", version=f"hwdesign {__version__}")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--workspace", help="private data folder (default: _private/ in the repository, or $HWD_WORKSPACE)")
    common.add_argument("--profile", help="style profile file (default: 01_CORE/style_profile.json, or $HWD_PROFILE)")
    common.add_argument("--json", action="store_true", help="print structured JSON instead of text")
    commands = parser.add_subparsers(dest="command", metavar="<command>")

    inspect = commands.add_parser("inspect", parents=[common], help="summarise one .SchDoc, .PcbDoc, .PrjPcb or .DbLib")
    inspect.add_argument("file")
    inspect.set_defaults(handler=command_inspect)

    corpus = commands.add_parser("corpus", help="the store of extracted example projects")
    corpus_commands = corpus.add_subparsers(dest="subcommand", metavar="<action>")
    build = corpus_commands.add_parser("build", parents=[common], help="extract every project under a folder")
    build.add_argument("sources", nargs="+", help="folder(s) or .PrjPcb file(s)")
    build.add_argument("--role", choices=corpus_module.ROLES, help="role for these projects (default: keep, or 'example' when new)")
    build.set_defaults(handler=command_corpus_build)
    listing = corpus_commands.add_parser("list", parents=[common], help="list the projects in the corpus")
    listing.set_defaults(handler=command_corpus_list)
    role = corpus_commands.add_parser("role", parents=[common], help="say whether a project is an example, a reference or excluded")
    role.add_argument("project")
    role.add_argument("role", choices=corpus_module.ROLES)
    role.set_defaults(handler=command_corpus_role)
    show = corpus_commands.add_parser("show", parents=[common], help="describe one project of the corpus")
    show.add_argument("project")
    show.set_defaults(handler=command_corpus_show)

    style = commands.add_parser("style", help="mine, review and record the engineer's conventions")
    style_commands = style.add_subparsers(dest="subcommand", metavar="<action>")
    mining = style_commands.add_parser("mine", parents=[common], help="find conventions shared by the example projects")
    mining.add_argument("--only", nargs="+", metavar="PROJECT", help="mine these example projects only, to compare groups of projects")
    mining.set_defaults(handler=command_style_mine)
    pending = style_commands.add_parser("pending", parents=[common], help="list mined candidates that await a decision")
    pending.set_defaults(handler=command_style_pending)

    def decision_parser(name: str, help_text: str, handler, reason_option: str):
        sub = style_commands.add_parser(name, parents=[common], help=help_text)
        sub.add_argument("ids", nargs="*", help="rule ids from the mining report")
        sub.add_argument("--by", required=True, help="who decided; the engineer's name")
        sub.add_argument(f"--{reason_option}", default="", help="why, in a sentence")
        sub.add_argument("--all-repeated", action="store_true", help="every candidate with status REPEATED")
        sub.add_argument("--exclude", nargs="*", help="ids to leave out of this decision")
        sub.set_defaults(handler=handler)
        return sub

    decision_parser("approve", "make mined candidates rules of the profile", command_style_approve, "note")
    decision_parser("reject", "record that a candidate is not the engineer's standard", command_style_reject, "reason")
    decision_parser("project-only", "accept a candidate for one project only", command_style_project_only, "note")
    setting = style_commands.add_parser("set", parents=[common], help="record the engineer's own value for a rule and approve it")
    setting.add_argument("id")
    setting.add_argument("--expected", required=True, help='the value: text, a number, or JSON for a list or mapping')
    setting.add_argument("--statement", help="replace the rule's wording")
    setting.add_argument("--by", required=True)
    setting.add_argument("--note", default="")
    setting.set_defaults(handler=command_style_set)
    adding = style_commands.add_parser("add", parents=[common], help="record an instruction the engineer gave in words")
    adding.add_argument("id", help="a new id, for example LAYOUT.DECOUPLING_PLACEMENT")
    adding.add_argument("--statement", required=True)
    adding.add_argument("--category", default=profile_module.CATEGORY_EXPLICIT)
    adding.add_argument("--by", required=True)
    adding.add_argument("--note", default="")
    adding.set_defaults(handler=command_style_add)
    showing = style_commands.add_parser("show", parents=[common], help="print the rules of the profile")
    showing.add_argument("--status", default="APPROVED", help="comma-separated: APPROVED, REJECTED, PROJECT_ONLY")
    showing.add_argument("--category", help="only categories containing this text")
    showing.set_defaults(handler=command_style_show)
    rendering = style_commands.add_parser("render", parents=[common], help="rewrite 01_CORE/style_profile.md from the profile")
    rendering.set_defaults(handler=command_style_render)
    exporting = style_commands.add_parser("export", parents=[common], help="write the rules as an eda-agent rules file, for live checks")
    exporting.add_argument("--out", help="policy folder to write into (default: eda-agent-policy/ in the workspace)")
    exporting.add_argument("--name", default=export_module.RULES_NAME, help="name of the rules file")
    exporting.add_argument("--include-candidates", action="store_true", help="also export mined conventions not yet decided, as warnings")
    exporting.set_defaults(handler=command_style_export)

    check = commands.add_parser("check", parents=[common], help="compare a project with the approved profile")
    check.add_argument("project", help="path to a .PrjPcb")
    check.add_argument("--include-candidates", action="store_true", help="also compare with mined candidates not yet decided")
    check.set_defaults(handler=command_check)

    frames = commands.add_parser("frames", help="block frames, block titles and notes of a schematic sheet")
    frame_commands = frames.add_subparsers(dest="subcommand", metavar="<action>")
    frames_show = frame_commands.add_parser("show", parents=[common], help="list the blocks of a sheet: frame, title, notes and parts")
    frames_show.add_argument("target", help="a .SchDoc, or a .PrjPcb for all its sheets")
    frames_show.set_defaults(handler=command_frames_show)
    frames_check = frame_commands.add_parser("check", parents=[common], help="compare a sheet with the frame rules of the profile")
    frames_check.add_argument("target", help="a .SchDoc, or a .PrjPcb for all its sheets")
    frames_check.set_defaults(handler=command_frames_check)
    frames_write = frame_commands.add_parser("write", parents=[common], help="write frames, titles and notes into a .SchDoc that is closed in Altium")
    frames_write.add_argument("sheet", help="the .SchDoc to write into")
    frames_write.add_argument("--plan", required=True, help="JSON file with the blocks and notes")
    frames_write.add_argument("--backup", help="where to keep a copy of the file as it was (default: beside it)")
    frames_write.add_argument("--dry-run", action="store_true", help="resolve and check the plan; write nothing")
    frames_write.set_defaults(handler=command_frames_write)

    patterns = commands.add_parser("patterns", help="how parts were wired in past designs")
    pattern_commands = patterns.add_subparsers(dest="subcommand", metavar="<action>")
    pattern_build = pattern_commands.add_parser("build", parents=[common], help="extract circuit patterns from the corpus")
    pattern_build.set_defaults(handler=command_patterns_build)
    pattern_find = pattern_commands.add_parser("find", parents=[common], help="search patterns by part, symbol or description")
    pattern_find.add_argument("query", nargs="+")
    pattern_find.add_argument("--kind", choices=("ic", "connector"))
    pattern_find.add_argument("--limit", type=int, default=25)
    pattern_find.set_defaults(handler=command_patterns_find)
    pattern_show = pattern_commands.add_parser("show", parents=[common], help="print the wiring of matching patterns")
    pattern_show.add_argument("targets", nargs="+", help="pattern ids, or words to search for")
    pattern_show.add_argument("--limit", type=int, default=4)
    pattern_show.set_defaults(handler=command_patterns_show)

    lib = commands.add_parser("lib", help="the engineer's component database library")
    lib_commands = lib.add_subparsers(dest="subcommand", metavar="<action>")
    lib_index = lib_commands.add_parser("index", parents=[common], help="index the database behind a .DbLib (or a .xlsx)")
    lib_index.add_argument("source")
    lib_index.set_defaults(handler=command_lib_index)
    lib_tables = lib_commands.add_parser("tables", parents=[common], help="list the indexed tables and their columns")
    lib_tables.set_defaults(handler=command_lib_tables)
    lib_find = lib_commands.add_parser("find", parents=[common], help="search the indexed parts")
    lib_find.add_argument("text", nargs="*", help="words that must all appear in the row")
    lib_find.add_argument("--table")
    lib_find.add_argument("--value", help="component value in any spelling: 10k, 4K7, 100nF")
    lib_find.add_argument("--where", action="append", metavar="Column=value", help="exact match, ignoring case; repeatable")
    lib_find.add_argument("--contains", action="append", metavar="Column=text", help="substring match; repeatable")
    lib_find.add_argument("--columns", help="comma-separated columns to show")
    lib_find.add_argument("--limit", type=int, default=20)
    lib_find.set_defaults(handler=command_lib_find)

    database = argparse.ArgumentParser(add_help=False)
    database.add_argument("--dblib", help="the database library file (default: the one given to 'lib index')")
    lib_pins = lib_commands.add_parser("pins", parents=[common], help="where the pins of a library symbol end: what a sheet is planned with")
    lib_pins.add_argument("library", help="the .SchLib")
    lib_pins.add_argument("symbol", help="its library reference (or a part of it that only one symbol has)")
    lib_pins.set_defaults(handler=command_lib_pins)
    lib_check = lib_commands.add_parser("check", parents=[common, database], help="check the database: keys, symbols, footprints, columns")
    lib_check.set_defaults(handler=command_lib_check)
    lib_lcsc = lib_commands.add_parser("lcsc", parents=[common], help="read one part from LCSC by its number (C1234)")
    lib_lcsc.add_argument("code")
    lib_lcsc.add_argument("--fresh", action="store_true", help="ask LCSC again even when today's answer is kept")
    lib_lcsc.set_defaults(handler=command_lib_lcsc)
    lib_search = lib_commands.add_parser("search", parents=[common, database], help="find parts on LCSC by keyword, best choice first")
    lib_search.add_argument("words", nargs="+", help="part number or keywords")
    lib_search.add_argument("--limit", type=int, default=20, help="hits to ask the search for")
    lib_search.add_argument("--details", type=int, default=8, help="how many of them to read from LCSC for stock and price")
    lib_search.set_defaults(handler=command_lib_search)
    lib_models = lib_commands.add_parser("models", parents=[common, database], help="find symbols and footprints of the library by name")
    lib_models.add_argument("words", nargs="+", help="words that must all be in the name")
    lib_models.add_argument("--kind", choices=("symbol", "footprint"), help="look for one of the two only")
    lib_models.add_argument("--limit", type=int, default=40)
    lib_models.set_defaults(handler=command_lib_models)
    lib_add = lib_commands.add_parser("add", parents=[common, database], help="add a part to the database with its symbol and footprint: from LCSC, or by hand")
    lib_add.add_argument("--lcsc", help="the LCSC number, C1234: the part's data is read from LCSC")
    lib_add.add_argument("--part-number", help="manufacturer part number; required for a part LCSC does not list")
    lib_add.add_argument("--manufacturer", help="for a part entered by hand")
    lib_add.add_argument("--description", help="for a part entered by hand")
    lib_add.add_argument("--package", help="for a part entered by hand")
    lib_add.add_argument("--datasheet", help="address of the datasheet, for a part entered by hand")
    lib_add.add_argument("--source-url", help="the distributor's page the data was taken from, for a part entered by hand")
    lib_add.add_argument("--mouser", help="the part's number at Mouser")
    lib_add.add_argument("--digikey", help="the part's number at DigiKey")
    lib_add.add_argument("--symbol", required=True, help="name of the symbol")
    lib_add.add_argument("--symbol-library", help="its file in the SchLib folder, for example Regulator.SchLib (default: the one library that has the symbol)")
    lib_add.add_argument("--footprint", required=True, help="name of the footprint")
    lib_add.add_argument("--footprint-library", help="its file in the PcbLib folder, for example Package.PcbLib (default: the one library that has the footprint)")
    lib_add.add_argument("--sheet", help="category sheet (default: from LCSC's category)")
    lib_add.add_argument("--comment", help="text shown on the schematic (default: the part number)")
    lib_add.add_argument("--value", help="principal value, where the part has one")
    lib_add.add_argument("--jlcpcb-class", choices=("Basic", "Preferred", "Extended"), help="JLCPCB's assembly class, from 'lib search'")
    lib_add.add_argument("--preferred", action="store_true", help="mark as the engineer's preferred part of its kind")
    lib_add.add_argument("--note", help="why this part, where it is used")
    lib_add.add_argument("--dry-run", action="store_true", help="show the row; write nothing")
    lib_add.set_defaults(handler=command_lib_add)
    lib_prefer = lib_commands.add_parser("prefer", parents=[common, database], help="mark a part as the engineer's preferred one (--off to unmark)")
    lib_prefer.add_argument("part_number")
    lib_prefer.add_argument("--off", action="store_true")
    lib_prefer.set_defaults(handler=command_lib_prefer)
    lib_set = lib_commands.add_parser("set", parents=[common, database], help="change cells of one part: lib set <PartNumber> Column=value ...")
    lib_set.add_argument("part_number")
    lib_set.add_argument("values", nargs="+", metavar="Column=value", help="an empty value clears the cell")
    lib_set.set_defaults(handler=command_lib_set)
    lib_audit = lib_commands.add_parser("audit", parents=[common, database], help="compare a design's parts with the database: source library, LCSC stock, cost")
    lib_audit.add_argument("target", help="a .PrjPcb or one .SchDoc")
    lib_audit.add_argument("--min-stock", type=int, default=1000, help="LCSC stock below this is reported (default 1000)")
    lib_audit.add_argument("--count", action="store_true", help="count this design in Used_In_Designs of the parts it uses, once per design")
    lib_audit.add_argument("--design", help="name of the design for --count (default: the file's name)")
    lib_audit.set_defaults(handler=command_lib_audit)
    lib_refresh = lib_commands.add_parser("refresh", parents=[common, database], help="read stock and price from LCSC for the rows that have an LCSC number")
    lib_refresh.add_argument("--sheet", action="append", help="only this sheet; repeatable")
    lib_refresh.add_argument("--where", action="append", metavar="Column=value", help="only rows with this value; repeatable")
    lib_refresh.add_argument("--max", type=int, help="read at most this many parts from LCSC in this run")
    lib_refresh.add_argument("--max-age", type=float, default=suppliers_module.CACHE_HOURS, help="hours an earlier answer stays good (default 24)")
    lib_refresh.add_argument("--fetch-only", action="store_true", help="read and keep the answers; do not write the workbook")
    lib_refresh.set_defaults(handler=command_lib_refresh)
    lib_link = lib_commands.add_parser("link-lcsc", parents=[common, database], help="find the LCSC number of rows that have none, by their exact part number")
    lib_link.add_argument("--sheet", action="append", help="only this sheet; repeatable")
    lib_link.add_argument("--where", action="append", metavar="Column=value", help="only rows with this value; repeatable")
    lib_link.add_argument("--max", type=int, help="look up at most this many part numbers in this run")
    lib_link.add_argument("--fetch-only", action="store_true", help="look up and keep the answers; do not write the workbook")
    lib_link.set_defaults(handler=command_lib_link_lcsc)
    lib_sync = lib_commands.add_parser("sync-dblib", parents=[common, database], help="make the DbLib offer every sheet of the workbook as a table")
    lib_sync.set_defaults(handler=command_lib_sync_dblib)

    sheets = commands.add_parser("sheets", help="function sheets of past designs, for reuse")
    sheet_commands = sheets.add_subparsers(dest="subcommand", metavar="<action>")
    sheet_build = sheet_commands.add_parser("build", parents=[common], help="catalogue every sheet in the corpus")
    sheet_build.set_defaults(handler=command_sheets_build)
    sheet_find = sheet_commands.add_parser("find", parents=[common], help="search sheets by function, part or port")
    sheet_find.add_argument("query", nargs="+")
    sheet_find.add_argument("--include-top", action="store_true", help="also list top sheets (block diagrams)")
    sheet_find.add_argument("--limit", type=int, default=25)
    sheet_find.set_defaults(handler=command_sheets_find)
    sheet_show = sheet_commands.add_parser("show", parents=[common], help="describe sheets and how to reuse them")
    sheet_show.add_argument("ids", nargs="+", help="sheet ids from 'sheets find'")
    sheet_show.set_defaults(handler=command_sheets_show)

    altium = commands.add_parser("altium", help="the live link to a running Altium Designer, through eda-agent")
    altium_commands = altium.add_subparsers(dest="subcommand", metavar="<action>")
    altium_status = altium_commands.add_parser("status", parents=[common], help="is the bridge answering, and what is open")
    altium_status.set_defaults(handler=command_altium_status)
    altium_start = altium_commands.add_parser("start", parents=[common], help="ask the running Altium to start the bridge script")
    altium_start.set_defaults(handler=command_altium_start)
    altium_call = altium_commands.add_parser("call", parents=[common], help="call one eda-agent tool; read-only tools unless --allow-write")
    altium_call.add_argument("tool")
    altium_call.add_argument("--args", help="the tool's arguments as a JSON object")
    altium_call.add_argument("--arg", action="append", metavar="name=value", help="one argument; repeatable; the value is read as JSON when it parses")
    altium_call.add_argument("--allow-write", action="store_true", help="permit a tool that edits the design or opens a dialog")
    altium_call.add_argument("--allow-save-all", action="store_true", help="permit app_save_all and app_detach, which save every modified document")
    altium_call.add_argument("--allow-ui", action="store_true", help="let eda-agent synthesise keyboard and mouse input for this call")
    altium_call.add_argument("--timeout", type=float, default=120.0)
    altium_call.set_defaults(handler=command_altium_call)
    altium_cross = altium_commands.add_parser("crosscheck", parents=[common], help="compare what Altium reports with the files on disk")
    altium_cross.add_argument("--project", help="a .PrjPcb open in Altium (default: the focused project)")
    altium_cross.set_defaults(handler=command_altium_crosscheck)
    altium_style = altium_commands.add_parser("style-check", parents=[common], help="run the style rules on the design open in Altium")
    altium_style.add_argument("--project", help="a .PrjPcb open in Altium (default: the focused project)")
    altium_style.add_argument("--include-candidates", action="store_true", help="also try mined conventions not yet decided, as warnings")
    altium_style.set_defaults(handler=command_altium_style_check)

    fab = commands.add_parser("fab", help="the fabrication files a factory builds from")
    fab_commands = fab.add_subparsers(dest="subcommand", metavar="<action>")
    fab_review = fab_commands.add_parser("review", parents=[common], help="check Gerber and drill files for what a DRC does not show")
    fab_review.add_argument("folder", help="folder with the Gerber and NC drill files; its subfolders are searched too")
    fab_review.add_argument("--min-ring", type=float, metavar="MM", help="smallest annular ring round a plated hole (default 0.15)")
    fab_review.add_argument("--paste-to-hole", type=float, metavar="MM", help="smallest distance from solder paste to a hole (default 0.10)")
    fab_review.add_argument("--mask-web", type=float, metavar="MM", help="smallest web of solder mask between a pad opening and a via hole (default 0.10)")
    fab_review.add_argument("--via-max", type=float, metavar="MM", help="plated round holes up to this diameter are taken as vias (default 0.60)")
    fab_review.set_defaults(handler=command_fab_review)

    review = commands.add_parser("review", help="the designer's own review of a finished stage, as a senior reviewer would look")
    review_commands = review.add_subparsers(dest="subcommand", metavar="<action>")
    review_board = review_commands.add_parser("board", parents=[common], help="measure a saved .PcbDoc against the limits of the brief: vias at pads, gaps, edges, corners, how tracks meet their pads, silkscreen, pin names")
    review_board.add_argument("board", help="the saved .PcbDoc")
    review_board.add_argument("--brief", help="design brief of the project: its limits are used")
    review_board.add_argument("--limit", action="append", metavar="NAME=VALUE", help="one limit, e.g. via_hole_min=0.5 (repeatable; wins over the brief)")
    review_board.add_argument("--only", action="append", metavar="CHECK", help="show only this kind of finding (repeatable)")
    review_board.add_argument("--examples", type=int, default=6, help="findings printed per kind (default 6)")
    review_board.set_defaults(handler=command_review_board)
    review_saves = review_commands.add_parser("saves", parents=[common], help="what differs between two saves of a board (.PcbDoc) or of a footprint library (.PcbLib), by what they hold. Exit code 3 on a difference")
    review_saves.add_argument("before", help="the save before the edit, e.g. the dated copy")
    review_saves.add_argument("after", help="the save after it")
    review_saves.add_argument("--examples", type=int, default=4, help="objects printed per kind that differs (default 4)")
    review_saves.set_defaults(handler=command_review_saves)
    review_footprints = review_commands.add_parser("footprints", parents=[common], help="every part of a saved board against the footprint of its library: pads, lines, height, 3D body. Exit code 3 on a difference")
    review_footprints.add_argument("board", help="the saved .PcbDoc")
    review_footprints.add_argument("--libraries", required=True, metavar="FOLDER", help="folder that holds the .PcbLib files (its subfolders are searched too)")
    review_footprints.add_argument("--part", action="append", metavar="DESIGNATOR", help="only this part (repeatable)")
    review_footprints.add_argument("--examples", type=int, default=40, help="parts printed (default 40)")
    review_footprints.set_defaults(handler=command_review_footprints)

    netlist = commands.add_parser("netlist", help="net lists without Altium: of sheets, of a board, and where two of them differ")
    netlist_commands = netlist.add_subparsers(dest="subcommand", metavar="<action>")
    netlist_show = netlist_commands.add_parser("show", parents=[common], help="the nets of a project (.PrjPcb), a sheet (.SchDoc), a board (.PcbDoc) or a list (.json)")
    netlist_show.add_argument("source")
    netlist_show.add_argument("--net", action="append", metavar="NAME", help="only this net (repeatable)")
    netlist_show.add_argument("--part", metavar="DESIGNATOR", help="the net of every pin of this part")
    netlist_show.set_defaults(handler=command_netlist_show)
    netlist_compare = netlist_commands.add_parser("compare", parents=[common], help="where two net lists differ; a project alone: its sheets against its board. Exit code 3 on a difference")
    netlist_compare.add_argument("first", help=".PrjPcb, .SchDoc, .PcbDoc or .json")
    netlist_compare.add_argument("second", nargs="?", help="the other source; left out with a project: the board of that project")
    netlist_compare.add_argument("--ignore-names", action="store_true", help="compare pins only, not the names of the nets")
    netlist_compare.set_defaults(handler=command_netlist_compare)

    patch = commands.add_parser("patch", help="fields of a saved file that the live bridge cannot write; the document must be closed in Altium")
    patch_commands = patch.add_subparsers(dest="subcommand", metavar="<action>")
    patch_texts = patch_commands.add_parser("board-texts", parents=[common], help="angle, height, stroke font, TrueType font and inverted rectangle of texts of a .PcbDoc")
    patch_texts.add_argument("board", help="the saved .PcbDoc, closed in Altium")
    patch_texts.add_argument("--labels", required=True, help="JSON file: a list of labels, or {\"labels\": [...], \"all_free_stroke_font\": \"sans_serif\"}")
    patch_texts.add_argument("--side", choices=["top", "bottom"], default="top")
    patch_texts.add_argument("--dry-run", action="store_true", help="say what would change and write nothing")
    patch_texts.add_argument("--backup-folder", help="where the copy of the file goes (default: beside the file)")
    patch_texts.set_defaults(handler=command_patch_board_texts)

    brief = commands.add_parser("brief", help="the design brief: what is agreed before the design starts")
    brief_commands = brief.add_subparsers(dest="subcommand", metavar="<action>")
    brief_new = brief_commands.add_parser("new", parents=[common], help="write a brief with every decision open, or proposed from a preset")
    brief_new.add_argument("file")
    brief_new.add_argument("--name", required=True, help="name of the project")
    brief_new.add_argument("--preset", help="class of board whose defaults are proposed (01_CORE/design_defaults.json)")
    brief_new.add_argument("--force", action="store_true")
    brief_new.set_defaults(handler=command_brief_new)
    brief_check = brief_commands.add_parser("check", parents=[common], help="list what is still open; exit code 3 until the stage can start")
    brief_check.add_argument("file")
    brief_check.add_argument("--for", dest="stage", choices=list(brief_module.STAGES), default="pcb", help="the stage that is to start (default pcb: everything)")
    brief_check.set_defaults(handler=command_brief_check)
    brief_set = brief_commands.add_parser("set", parents=[common], help="write one decision: its value, or leave it to the designer, or not applicable")
    brief_set.add_argument("file")
    brief_set.add_argument("id")
    brief_set.add_argument("--value")
    brief_set.add_argument("--status", choices=list(brief_module.STATUSES))
    brief_set.add_argument("--note")
    brief_set.set_defaults(handler=command_brief_set)
    brief_confirm = brief_commands.add_parser("confirm", parents=[common], help="the engineer confirmed proposals: they become decided")
    brief_confirm.add_argument("file")
    brief_confirm.add_argument("ids", nargs="*")
    brief_confirm.add_argument("--all", action="store_true")
    brief_confirm.set_defaults(handler=command_brief_confirm)
    brief_limit = brief_commands.add_parser("limit", parents=[common], help="set limits of the board review: name=value ...")
    brief_limit.add_argument("file")
    brief_limit.add_argument("pairs", nargs="+", metavar="NAME=VALUE")
    brief_limit.set_defaults(handler=command_brief_limit)
    brief_show = brief_commands.add_parser("show", parents=[common], help="the brief as Markdown, for the engineer to read")
    brief_show.add_argument("file")
    brief_show.add_argument("--out", help="write the Markdown to this file")
    brief_show.set_defaults(handler=command_brief_show)

    flow = commands.add_parser("flow", help="the design run: stages, gates and the time they took")
    flow_commands = flow.add_subparsers(dest="subcommand", metavar="<action>")
    flow_init = flow_commands.add_parser("init", parents=[common], help="write the state file of a new run")
    flow_init.add_argument("file")
    flow_init.add_argument("--name", required=True)
    flow_init.add_argument("--brief", help="path of the design brief")
    flow_init.set_defaults(handler=command_flow_init)
    flow_status = flow_commands.add_parser("status", parents=[common], help="where the run stands and what comes next")
    flow_status.add_argument("file")
    flow_status.set_defaults(handler=command_flow_status)
    flow_pass = flow_commands.add_parser("pass", parents=[common], help="record that a gate is passed, with what shows it")
    flow_pass.add_argument("file")
    flow_pass.add_argument("gate", choices=flow_module.GATE_IDS)
    flow_pass.add_argument("--evidence", required=True, help="the result, file or picture that shows it")
    flow_pass.add_argument("--brief", help="for brief_closed: the brief to check")
    flow_pass.set_defaults(handler=command_flow_pass)
    flow_reopen = flow_commands.add_parser("reopen", parents=[common], help="a change touched a gate: reopen it and the passed gates after it")
    flow_reopen.add_argument("file")
    flow_reopen.add_argument("gate", choices=flow_module.GATE_IDS)
    flow_reopen.add_argument("--reason", required=True)
    flow_reopen.set_defaults(handler=command_flow_reopen)

    doctor = commands.add_parser("doctor", parents=[common], help="show where data is kept and whether it is private")
    doctor.set_defaults(handler=command_doctor)

    mcp = commands.add_parser("mcp", parents=[common], help="serve the read-only tools to an MCP client over stdio")
    mcp.set_defaults(handler=command_mcp)
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    parser = build_parser()
    arguments = parser.parse_args(argv)
    handler = getattr(arguments, "handler", None)
    if handler is None:
        parser.parse_args((argv or sys.argv[1:]) + ["--help"])
        return 2
    use_profile(getattr(arguments, "profile", None))
    try:
        return handler(arguments)
    except (profile_module.ProfileError, live_module.LiveError, brief_module.BriefError, flow_module.FlowError, KeyError, FileNotFoundError, ValueError) as error:
        message = error.args[0] if isinstance(error, KeyError) and error.args else error
        print(f"error: {message}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
