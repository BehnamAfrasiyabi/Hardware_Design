"""The engineer's approved style profile.

The profile is the only part of the tools' memory that is committed to the
repository: ``01_CORE/style_profile.json`` is the source of truth and
``01_CORE/style_profile.md`` is rendered from it for people and AI agents to
read. It holds decisions, not project data: a rule keeps how much evidence
supported it, never which project, sheet or part the evidence came from.

A rule enters the profile in one of three ways:

* a mined candidate the engineer approved, rejected or limited to one project;
* a mined candidate the engineer corrected (``set``);
* an explicit instruction the engineer gave (``add``), which the tools cannot
  measure and therefore do not check.
"""

from __future__ import annotations

import datetime
import json
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from .mine import (
    STATUS_APPROVED,
    STATUS_PROJECT_ONLY,
    STATUS_REJECTED,
    make_statement,
    plain_value,
    show,
)
from .observe import CATEGORY_ORDER, SPECS
from .workspace import profile_json_path, profile_markdown_path, read_json, write_json, write_text

PROFILE_SCHEMA = "hwdesign.style_profile/1"
DEFAULT_OWNER = "Behnam Afrasyabi"
CATEGORY_EXPLICIT = "Explicit instructions"

_PUBLIC_EVIDENCE = ("support", "total", "ratio", "unit", "projects_agree", "projects_total")


class ProfileError(ValueError):
    """A profile change that cannot be made as asked."""


def empty_profile() -> dict:
    return {"schema": PROFILE_SCHEMA, "owner": DEFAULT_OWNER, "revision": 0, "updated": "", "rules": []}


def load_profile(path: Optional[Path] = None) -> dict:
    profile = read_json(path or profile_json_path())
    return profile if profile else empty_profile()


def save_profile(profile: dict, path: Optional[Path] = None, markdown_path: Optional[Path] = None) -> None:
    """Write the profile and the Markdown rendered from it."""
    profile["revision"] = int(profile.get("revision", 0)) + 1
    profile["updated"] = datetime.date.today().isoformat()
    profile["rules"].sort(key=lambda rule: rule["id"])
    write_json(path or profile_json_path(), profile)
    write_text(markdown_path or profile_markdown_path(), render_markdown(profile))


def decisions(profile: dict) -> Dict[str, dict]:
    return {rule["id"]: rule for rule in profile["rules"]}


def rules_with_status(profile: dict, statuses: Iterable[str]) -> List[dict]:
    wanted = set(statuses)
    return [rule for rule in profile["rules"] if rule["status"] in wanted]


def _history(action: str, by: str, note: str) -> dict:
    return {"date": datetime.date.today().isoformat(), "action": action, "by": by, "note": note}


def _require_author(by: str) -> None:
    if not by or not by.strip():
        raise ProfileError("say who decided with --by; only the engineer's own decisions belong in the profile")


def _candidate(proposals: Optional[dict], identifier: str) -> Optional[dict]:
    if not proposals:
        return None
    for group in ("candidates", "questions"):
        for record in proposals.get(group, []):
            if record["id"] == identifier:
                return record
    return None


def _public_rule(candidate: dict) -> dict:
    """Copy a mined candidate without anything that names a project."""
    evidence = candidate.get("evidence", {})
    return {
        "id": candidate["id"],
        "key": candidate["key"],
        "context": candidate.get("context", ""),
        "category": candidate["category"],
        "mode": candidate["mode"],
        "checkable": candidate.get("checkable", True),
        "carries_names": candidate.get("carries_names", False),
        "expected": plain_value(candidate["expected"]),
        "statement": candidate["statement"],
        "confidence": candidate.get("confidence", ""),
        "note": candidate.get("note", ""),
        "source": "mined",
        "evidence": {name: evidence[name] for name in _PUBLIC_EVIDENCE if name in evidence},
        "history": [],
    }


def _decide(profile: dict, proposals: Optional[dict], identifiers: Iterable[str], status: str, by: str, note: str, action: str) -> List[str]:
    _require_author(by)
    existing = decisions(profile)
    changed = []
    for identifier in identifiers:
        rule = existing.get(identifier)
        if rule is None:
            candidate = _candidate(proposals, identifier)
            if candidate is None:
                raise ProfileError(f"{identifier}: not a mined candidate and not in the profile; run 'style mine' first")
            if candidate.get("status") == "OPEN_QUESTION" and status == STATUS_APPROVED:
                raise ProfileError(
                    f"{identifier}: the examples do not agree on this, so there is nothing to approve as it stands. "
                    "State your standard with 'style set'."
                )
            rule = _public_rule(candidate)
            profile["rules"].append(rule)
            existing[identifier] = rule
        rule["status"] = status
        rule["history"].append(_history(action, by, note))
        changed.append(identifier)
    return changed


def approve(profile: dict, proposals: Optional[dict], identifiers: Iterable[str], by: str, note: str = "") -> List[str]:
    return _decide(profile, proposals, identifiers, STATUS_APPROVED, by, note, "approved")


def reject(profile: dict, proposals: Optional[dict], identifiers: Iterable[str], by: str, reason: str = "") -> List[str]:
    return _decide(profile, proposals, identifiers, STATUS_REJECTED, by, reason, "rejected")


def limit_to_project(profile: dict, proposals: Optional[dict], identifiers: Iterable[str], by: str, note: str = "") -> List[str]:
    return _decide(profile, proposals, identifiers, STATUS_PROJECT_ONLY, by, note, "limited to one project")


def coerce_expected(mode: str, text: str, current: Any = None) -> Any:
    """Turn the text of ``--expected`` into the kind of value the rule holds."""
    try:
        value = json.loads(text)
    except ValueError:
        value = text
    if mode in ("one_of", "includes"):
        if isinstance(value, str):
            value = [part.strip() for part in value.split(",") if part.strip()]
        if not isinstance(value, list):
            value = [value]
        return value
    if mode == "mapping":
        if not isinstance(value, dict):
            raise ProfileError('a mapping rule needs a JSON object, for example {"Resistor SMD": "R"}')
        return value
    if isinstance(current, bool) and isinstance(value, str):
        return value.strip().lower() in ("yes", "true", "1", "on")
    if isinstance(current, (int, float)) and not isinstance(current, bool) and isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return value
    return value


def set_expected(
    profile: dict,
    proposals: Optional[dict],
    identifier: str,
    expected_text: str,
    by: str,
    note: str = "",
    statement: Optional[str] = None,
) -> dict:
    """Record the engineer's own value for a rule and approve it."""
    _require_author(by)
    existing = decisions(profile)
    rule = existing.get(identifier)
    if rule is None:
        candidate = _candidate(proposals, identifier)
        if candidate is None:
            raise ProfileError(f"{identifier}: not a mined candidate and not in the profile")
        rule = _public_rule(candidate)
        profile["rules"].append(rule)
    previous = rule.get("expected")
    rule["expected"] = coerce_expected(rule["mode"], expected_text, previous)
    spec = SPECS.get(rule["key"])
    if statement:
        rule["statement"] = statement
    elif spec is not None:
        rule["statement"] = make_statement(spec, rule.get("context", ""), show(rule["expected"]))
    rule["source"] = "engineer"
    rule["status"] = STATUS_APPROVED
    detail = f"value set to {show(rule['expected'])} (examples showed {show(previous)})"
    rule["history"].append(_history("set by the engineer", by, f"{detail}. {note}".strip()))
    return rule


def add_explicit(profile: dict, identifier: str, statement: str, by: str, category: str = CATEGORY_EXPLICIT, note: str = "") -> dict:
    """Add a rule the engineer stated in words; the tools do not check it."""
    _require_author(by)
    identifier = identifier.strip().upper()
    if not identifier or not statement.strip():
        raise ProfileError("an explicit rule needs an id and a statement")
    if identifier in decisions(profile):
        raise ProfileError(f"{identifier} is already in the profile")
    rule = {
        "id": identifier,
        "key": "",
        "context": "",
        "category": category or CATEGORY_EXPLICIT,
        "mode": "explicit",
        "checkable": False,
        "expected": None,
        "statement": statement.strip(),
        "confidence": "",
        "source": "explicit",
        "evidence": {},
        "status": STATUS_APPROVED,
        "history": [_history("stated by the engineer", by, note)],
    }
    profile["rules"].append(rule)
    return rule


# -------------------------------------------------------------------- rendering


def _evidence_text(rule: dict) -> str:
    evidence = rule.get("evidence") or {}
    if rule.get("source") == "explicit":
        return "stated by the engineer"
    if not evidence:
        return "—"
    ratio = evidence.get("ratio", 0)
    text = f"{ratio:.0%} of {evidence.get('total', 0):g} {evidence.get('unit', 'instances')}"
    text += f", {evidence.get('projects_agree', 0)}/{evidence.get('projects_total', 0)} projects"
    if rule.get("source") == "engineer":
        text = "value set by the engineer; examples: " + text
    return text


def _last_decision(rule: dict) -> str:
    if not rule.get("history"):
        return ""
    last = rule["history"][-1]
    return f"{last['date']} by {last['by']}"


def _cell(text: Any) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def render_markdown(profile: dict) -> str:
    """Render the profile for people and AI agents."""
    approved = rules_with_status(profile, [STATUS_APPROVED])
    project_only = rules_with_status(profile, [STATUS_PROJECT_ONLY])
    rejected = rules_with_status(profile, [STATUS_REJECTED])

    lines = [
        f"# {profile.get('owner', DEFAULT_OWNER)}'s Design Style Profile",
        "",
        "> Generated from the `.json` file of the same name by `python 04_TOOLS/hwd.py style render`.",
        "> Do not edit this file by hand: change the profile with the `style` commands.",
        "",
        f"Revision {profile.get('revision', 0)}, updated {profile.get('updated') or 'never'}. "
        f"{len(approved)} approved rule(s), {len(project_only)} limited to one project, {len(rejected)} rejected.",
        "",
        "## How to use this profile",
        "",
        "- Every rule below was approved by the engineer. Follow it unless it conflicts with a datasheet limit,",
        "  a safety or standards requirement, or an explicit requirement of the project in hand; those come first.",
        "- A rule marked *checked by tool* is verified by `python 04_TOOLS/hwd.py check <project.PrjPcb>`.",
        "  The others are instructions to follow and to review by eye.",
        "- Anything not listed here has not been decided. Do not invent a preference; ask, or propose it and",
        "  mark it `PROPOSED`.",
        "- The profile records decisions. Evidence is summarised as counts, without naming any project.",
        "  A rule's value is stored as approved; a rule marked ‡ holds names from the engineer's projects",
        "  (libraries, templates, symbols, footprints, nets).",
        "",
    ]

    if not approved:
        lines += [
            "## No approved rules yet",
            "",
            "The style has not been calibrated. Build the corpus, run `style mine`, review the report with the",
            "engineer and record the decisions. See `03_SKILLS/09_style_learning/SKILL.md`.",
            "",
        ]

    by_category: Dict[str, List[dict]] = defaultdict(list)
    for rule in approved:
        by_category[rule["category"]].append(rule)
    ordered = [category for category in CATEGORY_ORDER if category in by_category]
    ordered += sorted(category for category in by_category if category not in CATEGORY_ORDER)

    for category in ordered:
        lines += [f"## {category}", "", "| ID | Rule | Checked by tool | Evidence | Decided |", "|---|---|---|---|---|"]
        for rule in sorted(by_category[category], key=lambda item: item["id"]):
            checked = "yes" if rule.get("checkable") and rule.get("key") in SPECS else "no"
            statement = _cell(rule["statement"]) + (" †" if rule.get("note") and rule.get("source") == "mined" else "")
            statement += " ‡" if rule.get("carries_names") else ""
            lines.append(
                f"| `{rule['id']}` | {statement} | {checked} | {_cell(_evidence_text(rule))} | {_last_decision(rule)} |"
            )
        lines.append("")
        if any(rule.get("note") and rule.get("source") == "mined" for rule in by_category[category]):
            lines += ["† Same as Altium's default for a new document.", ""]
        for rule in sorted(by_category[category], key=lambda item: item["id"]):
            if rule["mode"] == "mapping" and isinstance(rule.get("expected"), dict) and len(rule["expected"]) > 10:
                lines += [f"<details><summary><code>{rule['id']}</code>: all {len(rule['expected'])} entries</summary>", ""]
                lines += ["| Key | Value |", "|---|---|"]
                lines += [f"| {_cell(key)} | {_cell(show(value))} |" for key, value in sorted(rule["expected"].items())]
                lines += ["", "</details>", ""]

    if project_only:
        lines += ["## Limited to one project", "", "These were seen and accepted for a single project. They are not general rules.", ""]
        lines += [f"- `{rule['id']}`: {rule['statement']}" for rule in sorted(project_only, key=lambda item: item["id"])]
        lines.append("")

    if rejected:
        lines += [
            "## Rejected candidates",
            "",
            "The engineer rejected these. Do not follow them and do not propose them again.",
            "",
        ]
        for rule in sorted(rejected, key=lambda item: item["id"]):
            reason = rule["history"][-1]["note"] if rule.get("history") else ""
            lines.append(f"- `{rule['id']}`: {rule['statement']}" + (f" Reason: {reason}" if reason else ""))
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"
