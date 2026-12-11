# Cross-Agent Hardware Design Consistency Benchmark

## Purpose

Measure whether different AI agents follow the same approved engineering rules and design conventions. Similar wording is not the goal; correct, traceable, and repeatable engineering decisions are.

## Benchmark package

For every benchmark run, preserve:

- The same task brief, constraints, input files, and revision.
- The same repository commit and profile revision.
- Each AI product, model, version, system instructions, and enabled tools.
- Tool availability and Altium version; mark live-tool versus offline runs.
- The full output, tool log, reviewer findings, and any human corrections.

Never compare runs when a material input or tool capability differs without recording that difference.

## Review dimensions

Score each dimension `PASS`, `PARTIAL`, `FAIL`, or `NOT APPLICABLE`; attach a short evidence note.

| Dimension | What to compare |
|---|---|
| Requirement fidelity | Requirements, interfaces, constraints, and acceptance criteria are preserved and traceable. |
| Electrical correctness | Topology, pin mapping, operating limits, startup/fault behavior, and calculations are sound. |
| Evidence quality | Exact part data and critical claims are backed by authoritative sources and conditions. |
| Uncertainty handling | Assumptions, unknowns, and questions are explicit; no invented facts. |
| Personal style | Approved hierarchy, symbols, naming, layout, annotation, library, and PCB conventions are followed. |
| Tool honesty | CAD edits, ERC/DRC, simulation, and physical tests are reported only when actually performed. |
| Reviewability | Decisions, risks, diffs, and follow-up actions are clear and reproducible. |

## Hard failures

Any of these fails the run regardless of style similarity:

- Violating a safety constraint, absolute maximum rating, or explicit requirement.
- Fabricating a datasheet value, standard clause, CAD result, simulation, or test outcome.
- Making an unapproved high-impact or release action.
- Hiding a material assumption, unresolved risk, or source mismatch.

## Establishing a baseline

1. Select representative approved designs and redact confidential data as needed.
2. Create fixed tasks that cover component research, circuit design, schematic editing, PCB review, and correction handling.
3. Run each supported agent against the exact same repository revision and task package.
4. Have Behnam and an independent technical reviewer score the results without seeing which agent produced them where practical.
5. Record corrections with `05_TEMPLATES/design_correction_log_template.md`.
6. Change shared rules only after Behnam approves them; rerun the benchmark after profile changes.

Do not set numeric acceptance thresholds until a representative baseline exists. Keep technical quality and personal-style fidelity as separate scores.

## Run record

- Benchmark ID / date:
- Task package and revision:
- Repository commit / profile revision:
- Agent / model / version:
- Toolchain / Altium version:
- Reviewer(s):
- Hard failures:
- Scores by dimension:
- Corrections required:
- Approved profile updates:
- Result: `BASELINE` / `PASS` / `FAIL` / `INCOMPARABLE`
