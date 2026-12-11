"""Check a design against the approved style profile.

The checker makes the same observations on the design that the miner made on
the examples and compares each one with the rule that covers it. It reports
where the design departs from the profile; it does not judge whether the
circuit is correct. Electrical checks stay with Altium's ERC and DRC and with
engineering review.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Dict, Iterable, List

from .mine import STATUS_APPROVED, show
from .observe import SPECS, Observation, observe_project

MAX_EXAMPLES = 10

OUTCOME_PASS = "pass"
OUTCOME_VIOLATION = "violation"
OUTCOME_NOT_APPLICABLE = "not_applicable"
OUTCOME_MANUAL = "manual"


def _same(left: Any, right: Any) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return left == right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return abs(float(left) - float(right)) < 1e-6
    return left == right


def conforms(rule: dict, observation: Observation) -> bool:
    """Say whether one observation follows one rule."""
    mode = rule["mode"]
    expected = rule["expected"]
    value = observation.value
    if mode == "equals":
        return _same(value, expected)
    if mode == "one_of":
        return any(_same(value, allowed) for allowed in expected)
    if mode == "includes":
        present = {str(item).lower() for item in value}
        return all(str(item).lower() in present for item in expected)
    if mode == "mapping":
        map_key, map_value = value
        return str(map_key) not in expected or _same(expected[str(map_key)], map_value)
    return True


def _found(rule: dict, observation: Observation) -> str:
    if rule["mode"] == "includes":
        present = {str(item).lower() for item in observation.value}
        missing = [str(item) for item in rule["expected"] if str(item).lower() not in present]
        return "missing " + ", ".join(missing)
    if rule["mode"] == "mapping":
        map_key, map_value = observation.value
        return f"{map_key} → {show(map_value)} (profile: {show(rule['expected'][str(map_key)])})"
    return show(observation.value)


def check_project(project: dict, rules: Iterable[dict], statuses: Iterable[str] = (STATUS_APPROVED,)) -> dict:
    """Compare one extracted project with the rules whose status is wanted."""
    wanted = set(statuses)
    observations: Dict[str, List[Observation]] = defaultdict(list)
    for observation in observe_project(project):
        observations[observation.key].append(observation)

    results = []
    for rule in rules:
        if rule["status"] not in wanted:
            continue
        result = {
            "id": rule["id"],
            "status": rule["status"],
            "category": rule["category"],
            "statement": rule["statement"],
            "outcome": OUTCOME_PASS,
            "checked": 0,
            "violations": 0,
            "share": 0.0,
            "examples": [],
        }
        if not rule.get("checkable", True) or rule.get("key") not in SPECS:
            result["outcome"] = OUTCOME_MANUAL
            results.append(result)
            continue

        context = rule.get("context", "")
        relevant = [item for item in observations.get(rule["key"], []) if not context or item.context == context]
        if not relevant:
            result["outcome"] = OUTCOME_NOT_APPLICABLE
            results.append(result)
            continue

        failing = [item for item in relevant if not conforms(rule, item)]
        total_weight = sum(item.weight for item in relevant)
        failing_weight = sum(item.weight for item in failing)
        result["checked"] = len(relevant)
        result["violations"] = len(failing)
        result["share"] = round(failing_weight / total_weight, 4) if total_weight else 0.0
        result["unit"] = SPECS[rule["key"]].unit
        if failing:
            result["outcome"] = OUTCOME_VIOLATION
            ranked = sorted(failing, key=lambda item: -item.weight)
            result["examples"] = [{"where": item.where, "found": _found(rule, item)} for item in ranked[:MAX_EXAMPLES]]
        results.append(result)

    summary = defaultdict(int)
    for result in results:
        summary[result["outcome"]] += 1
    return {
        "project": project["name"],
        "project_id": project["id"],
        "statuses": sorted(wanted),
        "summary": dict(summary),
        "extraction_problems": project.get("errors", []),
        "results": results,
    }


def render_check(report: dict) -> str:
    """Render a check report as text for a terminal or an agent."""
    summary = report["summary"]
    lines = [
        f"Style check: {report['project']}",
        f"Rules checked with status: {', '.join(report['statuses'])}",
        f"  pass {summary.get(OUTCOME_PASS, 0)}, violation {summary.get(OUTCOME_VIOLATION, 0)}, "
        f"not applicable {summary.get(OUTCOME_NOT_APPLICABLE, 0)}, to review by eye {summary.get(OUTCOME_MANUAL, 0)}",
    ]
    if not report["results"]:
        lines.append("")
        lines.append("No rules to check. Approve rules first: see 'style mine' and 'style approve'.")
    for problem in report["extraction_problems"]:
        lines.append(f"  could not read {problem['document']}: {problem['error']}")

    violations = [result for result in report["results"] if result["outcome"] == OUTCOME_VIOLATION]
    if violations:
        lines += ["", "Violations:"]
    for result in violations:
        if result.get("unit", "instances") == "instances":
            amount = f"{result['violations']} of {result['checked']}"
        else:
            amount = f"{result['share']:.1%} of the {result['unit']}"
        lines.append(f"  [{result['status']}] {result['id']}: {result['statement']}")
        lines.append(f"      departs in {amount}")
        for example in result["examples"]:
            lines.append(f"      - {example['where']}: {example['found']}")

    manual = [result for result in report["results"] if result["outcome"] == OUTCOME_MANUAL]
    if manual:
        lines += ["", "To review by eye (the tool cannot measure these):"]
        lines += [f"  {result['id']}: {result['statement']}" for result in manual]
    return "\n".join(lines) + "\n"
