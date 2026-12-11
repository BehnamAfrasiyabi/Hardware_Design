"""Export the style profile as an eda-agent rules file.

eda-agent can check the design that is open in Altium against a "company
rules" file: JSON with a list of checks (see its ``design_check_company_rules``
tool). Exporting the approved profile in that form lets the live bridge
enforce the same decisions the offline checker enforces, on the design as it
is in the editor, before it is saved.

Only some rules have an equivalent check there:

==========================  =============================================
profile rule                eda-agent check
==========================  =============================================
component parameters        ``params_present`` for that designator prefix
symbol to designator        ``prefix_for_symbol``
value notation              ``param_matches`` on the Value parameter
net label case              ``net_names``
default clearance           ``board_rule_present`` with a floor on the gap
==========================  =============================================

Every other approved rule is exported as a ``note``: eda-agent shows it to the
agent as guidance and does not judge it. Use ``hwd check`` on the saved files
for the complete, measured comparison.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .mine import STATUS_APPROVED, STATUS_PROPOSED, STATUS_REPEATED
from .observe import rule_key, value_form_pattern

RULES_NAME = "engineer_style"
MAX_ID_LENGTH = 40

_NET_CASE_PATTERNS = {
    "UPPER_CASE": r"[^a-z]+",
    "lower_case": r"[^A-Z]+",
}
_CLEARANCE_KEY = rule_key("Clearance", "GAP")


def check_id(rule_id: str) -> str:
    """Shorten a profile rule id to what eda-agent accepts, staying unique."""
    cleaned = re.sub(r"[^A-Za-z0-9_.-]", "-", rule_id)
    if len(cleaned) <= MAX_ID_LENGTH:
        return cleaned
    digest = hashlib.sha1(rule_id.encode("utf-8")).hexdigest()[:8]
    return cleaned[: MAX_ID_LENGTH - 9] + "-" + digest


def _measured_check(rule: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Return the eda-agent check that measures this rule, or None when there is none."""
    key = rule.get("key", "")
    context = rule.get("context", "")
    expected = rule.get("expected")
    mode = rule.get("mode")

    if key == "sch.comp.parameters" and mode == "includes" and context and expected:
        return {"check": "params_present", "parameters": list(expected), "only": {"prefixes": [context]}}

    if key == "sch.comp.prefix_by_symbol" and mode == "mapping" and expected:
        entries = [{"symbol": "^" + re.escape(symbol) + "$", "prefixes": [prefix]} for symbol, prefix in sorted(expected.items())]
        return {"check": "prefix_for_symbol", "map": entries}

    if key == "sch.comp.value_format" and mode == "equals" and context:
        pattern = value_form_pattern(context, str(expected))
        if pattern:
            return {"check": "param_matches", "parameter": "Value", "pattern": pattern, "only": {"prefixes": [context]}}

    if key == "sch.net_label.case" and mode == "equals" and expected in _NET_CASE_PATTERNS:
        # eda-agent applies this to every named net, not only to nets named by a label.
        return {"check": "net_names", "pattern": _NET_CASE_PATTERNS[expected], "skip_unnamed": True}

    if key == _CLEARANCE_KEY and mode == "equals" and isinstance(expected, (int, float)) and not isinstance(expected, bool):
        # The profile states the usual gap; live, it is enforced as a floor.
        return {"check": "board_rule_present", "kind": "clearance", "at_least": {"Gap": f"{float(expected):g}mm"}}

    return None


def to_eda_agent_rules(
    rules: Iterable[Dict[str, Any]],
    name: str = RULES_NAME,
    include_candidates: bool = False,
) -> Tuple[Dict[str, Any], Dict[str, str]]:
    """Build an eda-agent rules file from profile rules.

    Approved rules become error-level checks. With ``include_candidates``,
    mined candidates that were not decided yet are added as warnings, to try
    them on a design before deciding. Returns the rules file and a map from
    each check id back to the profile rule id.
    """
    wanted = {STATUS_APPROVED: "error"}
    if include_candidates:
        wanted.update({STATUS_REPEATED: "warning", STATUS_PROPOSED: "warning"})

    checks: List[Dict[str, Any]] = []
    sources: Dict[str, str] = {}
    for rule in sorted(rules, key=lambda item: item["id"]):
        level = wanted.get(rule.get("status"))
        if level is None:
            continue
        identifier = check_id(rule["id"])
        suffix = 2
        while identifier in sources:
            identifier = check_id(f"{rule['id']}~{suffix}")
            suffix += 1
        measured = _measured_check(rule) if rule.get("checkable", True) else None
        if measured is not None:
            check = {"id": identifier, "level": level}
            check.update(measured)
            check["statement"] = rule["statement"]
        else:
            check = {"id": identifier, "check": "note", "level": "note", "text": rule["statement"]}
        check["profile_rule"] = rule["id"]
        checks.append(check)
        sources[identifier] = rule["id"]
    return {"name": name, "checks": checks}, sources


def summarize(rules_file: Dict[str, Any]) -> Dict[str, int]:
    measured = sum(1 for check in rules_file["checks"] if check["check"] != "note")
    return {"checks": len(rules_file["checks"]), "measured": measured, "notes": len(rules_file["checks"]) - measured}
