"""Mine candidate style rules from the approved example projects.

Mining never decides anything. It reports what the examples have in common,
how strong the evidence is and where they disagree. A candidate becomes a rule
of the engineer's profile only when the engineer approves it.

Status of a mined candidate:

``REPEATED``  the same convention holds across two or more example projects
``PROPOSED``  seen, but in one project only or with weak agreement

Where the examples disagree the miner emits an *open question* instead of a
rule, so the engineer can say which way is the standard.
"""

from __future__ import annotations

import datetime
from collections import Counter, defaultdict
from typing import Any, Dict, List, Optional, Tuple

from . import __version__
from .observe import (
    ALTIUM_DEFAULTS,
    CATEGORY_ORDER,
    DEFAULT_NOTE,
    SPECS,
    Observation,
    Spec,
    context_label,
    observe_project,
)

PROPOSALS_SCHEMA = "hwdesign.style_proposals/1"

STATUS_APPROVED = "APPROVED"
STATUS_REPEATED = "REPEATED"
STATUS_PROPOSED = "PROPOSED"
STATUS_REJECTED = "REJECTED"
STATUS_PROJECT_ONLY = "PROJECT_ONLY"

NAMES_NOTE = (
    "The value is made of names from your projects (libraries, templates, symbols, footprints, nets). "
    "Once approved it is stored in the profile, which is committed: check that no name identifies a client or an employer."
)

MAX_EXCEPTIONS = 12
MAX_DISTRIBUTION = 8
MIN_CONTEXT_OBSERVATIONS = 10  # component groups smaller than this are too thin to describe
MIN_PROJECT_AGREEMENT = 0.6
INCLUDES_MIN_PRESENCE = 0.9
MAPPING_MIN_INSTANCES = 3
MAPPING_MIN_CONSISTENCY = 0.95

Entry = Tuple[str, Observation]  # (project id, observation)


def rule_id(key: str, context: str = "") -> str:
    identifier = key.upper()
    return f"{identifier}@{context}" if context else identifier


def show(value: Any) -> str:
    """Format a value for a sentence or a table cell."""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:g}"
    if isinstance(value, (frozenset, set)):
        return ", ".join(sorted(str(item) for item in value)) or "(none)"
    if isinstance(value, (list, tuple)):
        return ", ".join(show(item) for item in value) or "(none)"
    if isinstance(value, dict):
        return "; ".join(f"{key} → {show(item)}" for key, item in value.items()) or "(none)"
    return str(value)


def _sort_key(value: Any):
    return (0, value) if isinstance(value, (int, float)) and not isinstance(value, bool) else (1, str(value))


def _round(number: float) -> float:
    return round(number, 2)


def _confidence(ratio: float, agree: int, projects: int) -> str:
    if ratio >= 0.95 and projects >= 3 and agree == projects:
        return "HIGH"
    if ratio >= 0.8 and projects >= 2 and agree >= 2:
        return "MEDIUM"
    return "LOW"


def _status(confidence: str, projects: int) -> str:
    return STATUS_REPEATED if projects >= 2 and confidence in ("HIGH", "MEDIUM") else STATUS_PROPOSED


def make_statement(spec: Spec, context: str, expected_text: str) -> str:
    sentence = spec.statement.format(expected=expected_text)
    label = context_label(spec.key, context)
    return f"[{label}] {sentence}" if label else sentence


def _by_project(entries: List[Entry]) -> Dict[str, List[Observation]]:
    grouped: Dict[str, List[Observation]] = defaultdict(list)
    for project_id, observation in entries:
        grouped[project_id].append(observation)
    return grouped


def _exceptions(entries: List[Entry], conforms) -> List[dict]:
    exceptions = []
    for project_id, observation in entries:
        if conforms(observation):
            continue
        exceptions.append({"project": project_id, "where": observation.where, "value": show(observation.value)})
        if len(exceptions) >= MAX_EXCEPTIONS:
            break
    return exceptions


# ----------------------------------------------------------------- aggregators


def _aggregate_equals(spec: Spec, context: str, entries: List[Entry]) -> dict:
    weights: Counter = Counter()
    for _, observation in entries:
        weights[observation.value] += observation.weight
    total = sum(weights.values())
    expected, support = weights.most_common(1)[0]
    ratio = support / total if total else 0.0

    per_project = {}
    agree = 0
    for project_id, observations in _by_project(entries).items():
        project_weights: Counter = Counter()
        for observation in observations:
            project_weights[observation.value] += observation.weight
        top_value, top_weight = project_weights.most_common(1)[0]
        per_project[project_id] = {"value": show(top_value), "share": _round(top_weight / sum(project_weights.values()))}
        if top_value == expected:
            agree += 1
    projects = len(per_project)

    return {
        "passes": ratio >= spec.min_ratio and agree / projects >= MIN_PROJECT_AGREEMENT,
        "expected": expected,
        "expected_text": show(expected),
        "ratio": ratio,
        "support": support,
        "total": total,
        "agree": agree,
        "projects": projects,
        "distribution": [[show(value), _round(weight)] for value, weight in weights.most_common(MAX_DISTRIBUTION)],
        "by_project": per_project,
        "exceptions": _exceptions(entries, lambda observation: observation.value == expected),
    }


def _aggregate_one_of(spec: Spec, context: str, entries: List[Entry]) -> dict:
    weights: Counter = Counter()
    for _, observation in entries:
        weights[observation.value] += observation.weight
    total = sum(weights.values())
    allowed = sorted((value for value, weight in weights.items() if weight / total >= spec.min_share), key=_sort_key)
    allowed_set = set(allowed)
    support = sum(weights[value] for value in allowed)

    per_project = {}
    agree = 0
    for project_id, observations in _by_project(entries).items():
        project_weights: Counter = Counter()
        for observation in observations:
            project_weights[observation.value] += observation.weight
        project_total = sum(project_weights.values())
        inside = sum(weight for value, weight in project_weights.items() if value in allowed_set) / project_total
        ranked = [value for value, _ in project_weights.most_common(6)]
        per_project[project_id] = {"value": show(sorted(ranked, key=_sort_key)), "share": _round(inside)}
        if inside >= 0.9:
            agree += 1
    projects = len(per_project)

    return {
        "passes": bool(allowed),
        "expected": allowed,
        "expected_text": show(allowed),
        "ratio": support / total if total else 0.0,
        "support": support,
        "total": total,
        "agree": agree,
        "projects": projects,
        "distribution": [[show(value), _round(weight)] for value, weight in weights.most_common(MAX_DISTRIBUTION)],
        "by_project": per_project,
        "exceptions": _exceptions(entries, lambda observation: observation.value in allowed_set),
    }


def canonical_names(names) -> Dict[str, str]:
    """Map each lower-cased name to its most common spelling."""
    spellings: Dict[str, Counter] = defaultdict(Counter)
    for name, weight in names:
        spellings[name.lower()][name] += weight
    return {lowered: counter.most_common(1)[0][0] for lowered, counter in spellings.items()}


def _aggregate_includes(spec: Spec, context: str, entries: List[Entry]) -> dict:
    canonical = canonical_names((item, observation.weight) for _, observation in entries for item in observation.value)
    presence: Counter = Counter()
    total = 0.0
    for _, observation in entries:
        total += observation.weight
        for lowered in {item.lower() for item in observation.value}:
            presence[lowered] += observation.weight
    required_lower = sorted(name for name, weight in presence.items() if weight / total >= INCLUDES_MIN_PRESENCE)
    required = sorted(canonical[name] for name in required_lower)

    def conforms(observation: Observation) -> bool:
        present = {item.lower() for item in observation.value}
        return all(name in present for name in required_lower)

    per_project = {}
    agree = 0
    for project_id, observations in _by_project(entries).items():
        conforming = sum(observation.weight for observation in observations if conforms(observation))
        share = conforming / sum(observation.weight for observation in observations)
        if not required:
            # Nothing is common to (almost) all objects, so there is nothing to agree on.
            per_project[project_id] = {"value": "nothing in common", "share": 0.0}
        elif share >= 0.8:
            per_project[project_id] = {"value": show(required), "share": _round(share)}
            agree += 1
        else:
            per_project[project_id] = {"value": "differs", "share": _round(share)}
    projects = len(per_project)
    support = sum(observation.weight for _, observation in entries if conforms(observation)) if required else 0.0

    return {
        "passes": bool(required) and agree / projects >= MIN_PROJECT_AGREEMENT,
        "expected": required,
        "expected_text": show(required),
        "ratio": support / total if total else 0.0,
        "support": support,
        "total": total,
        "agree": agree,
        "projects": projects,
        "distribution": [
            [canonical[name], _round(weight / total)]
            for name, weight in presence.most_common(MAX_DISTRIBUTION + 4)
            if weight / total >= 0.1
        ],
        "distribution_kind": "share of objects carrying each item",
        "by_project": per_project,
        "exceptions": _exceptions(entries, conforms),
    }


def _aggregate_mapping(spec: Spec, context: str, entries: List[Entry]) -> dict:
    by_key: Dict[str, Counter] = defaultdict(Counter)
    for _, observation in entries:
        map_key, map_value = observation.value
        by_key[str(map_key)][map_value] += observation.weight

    mapping: Dict[str, Any] = {}
    ambiguous = []
    for map_key, values in sorted(by_key.items()):
        count = sum(values.values())
        if count < MAPPING_MIN_INSTANCES:
            continue
        top_value, top_weight = values.most_common(1)[0]
        if top_weight / count >= MAPPING_MIN_CONSISTENCY:
            mapping[map_key] = top_value
        else:
            ambiguous.append([map_key, show([f"{show(value)} ×{weight:g}" for value, weight in values.most_common(4)])])

    def conforms(observation: Observation) -> bool:
        map_key, map_value = observation.value
        return str(map_key) not in mapping or mapping[str(map_key)] == map_value

    covered = [entry for entry in entries if str(entry[1].value[0]) in mapping]
    total = sum(observation.weight for _, observation in covered)
    support = sum(observation.weight for _, observation in covered if conforms(observation))

    per_project = {}
    agree = 0
    for project_id, observations in _by_project(covered).items():
        share = sum(o.weight for o in observations if conforms(o)) / sum(o.weight for o in observations)
        per_project[project_id] = {"value": f"{len({str(o.value[0]) for o in observations})} entries used", "share": _round(share)}
        if share >= MAPPING_MIN_CONSISTENCY:
            agree += 1
    projects = len(per_project)

    shown = list(mapping.items())[:10]
    expected_text = "; ".join(f"{key} → {show(value)}" for key, value in shown)
    if len(mapping) > len(shown):
        expected_text += f"; … ({len(mapping)} entries in total)"

    return {
        "passes": bool(mapping) and projects > 0,
        "expected": mapping,
        "expected_text": expected_text,
        "ratio": support / total if total else 0.0,
        "support": support,
        "total": total,
        "agree": agree,
        "projects": projects,
        "distribution": ambiguous[:MAX_DISTRIBUTION],
        "distribution_kind": "entries that are not consistent and were left out",
        "by_project": per_project,
        "exceptions": _exceptions(covered, conforms),
    }


AGGREGATORS = {
    "equals": _aggregate_equals,
    "one_of": _aggregate_one_of,
    "includes": _aggregate_includes,
    "mapping": _aggregate_mapping,
}


# ----------------------------------------------------------------------- mining


def _groups(spec: Spec, entries: List[Entry]) -> List[Tuple[str, List[Entry]]]:
    if spec.context == "none":
        return [("", entries)]
    by_context: Dict[str, List[Entry]] = defaultdict(list)
    for entry in entries:
        by_context[entry[1].context].append(entry)
    minimum = MIN_CONTEXT_OBSERVATIONS if spec.key.startswith("sch.comp.") else 1
    contextual = [(context, group) for context, group in sorted(by_context.items()) if context and len(group) >= minimum]
    if spec.context == "always":
        return contextual
    # "auto": one rule for everything when the convention holds everywhere,
    # otherwise one rule per context (for example per layer count).
    if AGGREGATORS[spec.mode](spec, "", entries)["passes"] or len(contextual) <= 1:
        return [("", entries)]
    return contextual


def _is_altium_default(spec: Spec, expected: Any) -> bool:
    if spec.mode != "equals" or spec.key not in ALTIUM_DEFAULTS:
        return False
    default = ALTIUM_DEFAULTS[spec.key]
    if isinstance(default, float) and isinstance(expected, (int, float)) and not isinstance(expected, bool):
        return abs(default - float(expected)) < 1e-6
    return default == expected


def _record(spec: Spec, context: str, outcome: dict) -> dict:
    confidence = _confidence(outcome["ratio"], outcome["agree"], outcome["projects"])
    return {
        "id": rule_id(spec.key, context),
        "key": spec.key,
        "context": context,
        "category": spec.category,
        "mode": spec.mode,
        "checkable": spec.checkable,
        "carries_names": spec.carries_names,
        "expected": outcome["expected"],
        "statement": make_statement(spec, context, outcome["expected_text"]),
        "confidence": confidence,
        "status": _status(confidence, outcome["projects"]),
        "note": DEFAULT_NOTE if _is_altium_default(spec, outcome["expected"]) else "",
        "evidence": {
            "support": _round(outcome["support"]),
            "total": _round(outcome["total"]),
            "ratio": round(outcome["ratio"], 3),
            "unit": spec.unit,
            "projects_agree": outcome["agree"],
            "projects_total": outcome["projects"],
            "distribution": outcome["distribution"],
            "distribution_kind": outcome.get("distribution_kind", "values seen, with their weight"),
            "by_project": outcome["by_project"],
            "exceptions": outcome["exceptions"],
        },
    }


def mine(projects: List[dict]) -> dict:
    """Aggregate the observations of ``projects`` into candidates and questions."""
    per_key: Dict[str, List[Entry]] = defaultdict(list)
    for project in projects:
        for observation in observe_project(project):
            per_key[observation.key].append((project["id"], observation))

    candidates = []
    questions = []
    for key, spec in SPECS.items():
        entries = per_key.get(key)
        if not entries:
            continue
        for context, group in _groups(spec, entries):
            outcome = AGGREGATORS[spec.mode](spec, context, group)
            record = _record(spec, context, outcome)
            if outcome["passes"]:
                candidates.append(record)
            else:
                record["status"] = "OPEN_QUESTION"
                record["statement"] = "No single convention: " + make_statement(spec, context, "…")
                questions.append(record)

    return {
        "schema": PROPOSALS_SCHEMA,
        "generated": datetime.date.today().isoformat(),
        "tool_version": __version__,
        "projects": [
            {
                "id": project["id"],
                "name": project["name"],
                "sheets": project["summary"]["sheets"],
                "components": project["summary"]["components"],
                "copper_layers": project["summary"]["copper_layers"],
            }
            for project in projects
        ],
        "candidates": candidates,
        "questions": questions,
    }


# ----------------------------------------------------------------------- report


def _evidence_cell(evidence: dict) -> str:
    unit = evidence["unit"]
    if unit == "instances":
        return f"{evidence['support']:g} of {evidence['total']:g} ({evidence['ratio']:.0%})"
    return f"{evidence['ratio']:.0%} of {evidence['total']:g} {unit}"


def _escape(text: str) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def distribution_text(evidence: dict, limit: int = 6) -> str:
    """Describe what was seen: values with their weight, or inconsistent entries."""
    parts = []
    for value, weight in evidence["distribution"][:limit]:
        if isinstance(weight, (int, float)):
            parts.append(f"{value} ({weight:g})")
        else:
            parts.append(f"{value}: {weight}")
    return ", ".join(parts) or "(nothing)"


def render_report(proposals: dict, decisions: Optional[Dict[str, dict]] = None) -> str:
    """Render the mining result as a review document for the engineer.

    ``decisions`` maps a rule id to the profile entry that already decided it,
    so a re-run shows what was approved or rejected before.
    """
    decisions = decisions or {}
    lines = [
        "# Style mining report",
        "",
        f"Generated {proposals['generated']} by hwdesign {proposals['tool_version']}. "
        "This file is produced from real projects and stays in the private workspace.",
        "",
        "## Example projects",
        "",
        "| Project | Sheets | Components | Copper layers |",
        "|---|---|---|---|",
    ]
    for project in proposals["projects"]:
        layers = ", ".join(str(count) for count in project["copper_layers"]) or "no board"
        lines.append(f"| {_escape(project['name'])} (`{project['id']}`) | {project['sheets']} | {project['components']} | {layers} |")

    statuses = Counter()
    for candidate in proposals["candidates"]:
        decided = decisions.get(candidate["id"])
        statuses[decided["status"] if decided else candidate["status"]] += 1
    lines += [
        "",
        "## What to do with this report",
        "",
        "Each row is a convention the tools found in the examples. Nothing here is a rule yet.",
        "Read the rows, then approve what is really your standard and reject what is an accident",
        "of one project:",
        "",
        "```",
        "python 04_TOOLS/hwd.py style approve <ID> [<ID> ...] --by \"Behnam\"",
        "python 04_TOOLS/hwd.py style reject  <ID> --by \"Behnam\" --reason \"why\"",
        "python 04_TOOLS/hwd.py style set     <ID> --expected <value> --by \"Behnam\"",
        "```",
        "",
        f"Candidates: {len(proposals['candidates'])} "
        f"({', '.join(f'{count} {status}' for status, count in sorted(statuses.items()))}). "
        f"Open questions: {len(proposals['questions'])}.",
        "",
        "- **REPEATED**: holds across two or more example projects.",
        "- **PROPOSED**: seen in one project only, or with weak agreement.",
        "- **Projects** column: projects that follow the convention / projects where it could be measured.",
        "",
    ]

    by_category: Dict[str, List[dict]] = defaultdict(list)
    for candidate in proposals["candidates"]:
        by_category[candidate["category"]].append(candidate)
    questions_by_category: Dict[str, List[dict]] = defaultdict(list)
    for question in proposals["questions"]:
        questions_by_category[question["category"]].append(question)

    for category in CATEGORY_ORDER:
        candidates = by_category.get(category, [])
        questions = questions_by_category.get(category, [])
        if not candidates and not questions:
            continue
        lines += [f"## {category}", ""]
        if candidates:
            lines += ["| ID | Convention found | Evidence | Projects | Confidence | Status |", "|---|---|---|---|---|---|"]
            for candidate in candidates:
                evidence = candidate["evidence"]
                decided = decisions.get(candidate["id"])
                status = candidate["status"]
                if decided:
                    status = decided["status"]
                    if decided["status"] == STATUS_APPROVED and decided.get("expected") != plain_value(candidate["expected"]):
                        status += " (the examples now differ from the approved value)"
                statement = _escape(candidate["statement"]) + (" †" if candidate.get("note") else "")
                statement += " ‡" if candidate.get("carries_names") else ""
                lines.append(
                    f"| `{candidate['id']}` | {statement} | {_evidence_cell(evidence)} | "
                    f"{evidence['projects_agree']}/{evidence['projects_total']} | {candidate['confidence']} | {status} |"
                )
            lines.append("")
            if any(candidate.get("note") for candidate in candidates):
                lines += [f"† {DEFAULT_NOTE}", ""]
            if any(candidate.get("carries_names") for candidate in candidates):
                lines += [f"‡ {NAMES_NOTE}", ""]
            for candidate in candidates:
                exceptions = candidate["evidence"]["exceptions"]
                if not exceptions:
                    continue
                shown = "; ".join(f"{item['project']} · {item['where']} = {item['value']}" for item in exceptions[:5])
                more = " …" if len(exceptions) > 5 else ""
                lines.append(f"- `{candidate['id']}` exceptions: {_escape(shown)}{more}")
            lines.append("")
        if questions:
            lines += ["### Open questions", ""]
            for question in questions:
                evidence = question["evidence"]
                per_project = "; ".join(f"{project}: {_escape(info['value'])}" for project, info in evidence["by_project"].items())
                lines.append(f"- `{question['id']}` — {_escape(question['statement'])}")
                lines.append(f"  - seen: {_escape(distribution_text(evidence))}")
                if per_project:
                    lines.append(f"  - by project: {per_project}")
            lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def plain_value(value: Any) -> Any:
    """Make a mined value comparable with one loaded from JSON."""
    if isinstance(value, (frozenset, set)):
        return sorted(value)
    if isinstance(value, tuple):
        return list(value)
    return value
