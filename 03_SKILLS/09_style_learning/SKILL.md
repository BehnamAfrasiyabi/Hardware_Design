---
name: style-learning
description: Learn an engineer's schematic and PCB conventions from approved Altium projects with the hwdesign tools, review the findings with the engineer, and record the approved ones in the style profile. Use when the engineer supplies past projects to learn from, asks to calibrate or update the style profile, or corrects a design in a way that should become a rule.
---

# Style Learning From Approved Projects
Status: Draft. Tooling verified on real projects; the workflow has not yet been run through a full approval cycle.

## Purpose
Turn the engineer's finished Altium projects into explicit, evidence-backed rules that every AI agent
follows the same way. The tools find what the projects have in common; the engineer decides what is a
rule. An agent's task is to run the tools, present the findings honestly and record the decisions.

## Required inputs
Native Altium projects the engineer identifies as approved examples (`.PrjPcb` with their `.SchDoc` and
`.PcbDoc`); Python 3.9+; this repository. Altium does not need to be running.

## Procedure
1. **Confirm the examples.** Ask which projects are the engineer's own approved work and whether any
   follow someone else's rules (an employer's templates, a customer's library, a vendor reference
   design). Do not assume that every project in a folder represents the engineer's style.
2. **Check privacy first.** Run `python 04_TOOLS/hwd.py doctor`. Continue only when it reports the
   workspace as private. Project data must never be written to a tracked path.
3. **Build the corpus.** `python 04_TOOLS/hwd.py corpus build "<folder>"`. Read the output: every project
   should report 0 problems. Investigate a problem before trusting anything mined from that project.
4. **Set roles.** `corpus role <id> reference` for projects that are useful to look up but are not the
   engineer's style; `excluded` for anything that should not be used at all.
5. **Mine.** `python 04_TOOLS/hwd.py style mine`. If the examples fall into groups with different house
   rules, mine each group on its own with `--only` and keep a separate profile per group with
   `--profile`; do not average two styles into one.
6. **Read the report yourself** (`_private/style/style_report.md`) before presenting it. Check that the
   findings make engineering sense. A convention marked † equals Altium's default and may not be a choice.
   A convention marked ‡ has a value made of names from the projects (libraries, templates, symbols,
   footprints, nets); if approved, those names are published with the profile.
7. **Review with the engineer.** Present candidates by category with their evidence and exceptions, and
   the open questions with what each project does. Ask for a decision on each; do not ask for blanket
   approval of everything. Suggested order: project structure, sheet setup, power and net naming,
   components and libraries, then board rules.
8. **Record decisions exactly as given.**
   - approved: `style approve <ID…> --by "<engineer>"`
   - not the standard: `style reject <ID> --by "<engineer>" --reason "<their reason>"`
   - true for one project: `style project-only <ID> --by "<engineer>"`
   - the examples are inconsistent or wrong: `style set <ID> --expected <value> --by "<engineer>"`
   - a rule the tools cannot measure: `style add <NEW.ID> --statement "<rule>" --by "<engineer>"`
   - a rule given with a reference picture or sheet ("like this"): put what the reference shows into
     the statement, and say in `--note` which values were measured on it and were not spoken.
9. **Verify the profile.** Read `01_CORE/style_profile.md` back to the engineer. Run `check` on one of the
   example projects: it should pass, apart from the exceptions the engineer already knows about.
   Where a live Altium bridge is in use, `python 04_TOOLS/hwd.py style export` writes the approved rules
   as a rules file for it, and `altium style-check` runs them on the design that is open. Only part of
   the profile can be measured that way; the rest is passed to the bridge as written guidance.
10. **Commit only the profile, after reading it for names.** For every rule marked ‡, ask the engineer
    whether each name may be published; trim the value with `style set` or reject the rule if not.
    `git status` must show changes to `01_CORE/style_profile.json` and `01_CORE/style_profile.md` and
    nothing from `_private/`. Update `CHANGELOG.md` and the change log in `01_CORE/engineer_profile.md`.

## Learning from a correction
When the engineer corrects a design, decide with them whether the correction is a general rule.
- If the tools already measure it, record it with `style set` or `style approve`.
- If not, record it with `style add` in the engineer's words, and file the reasoning with
  `05_TEMPLATES/design_correction_log_template.md`.
- A one-off choice for one project is not a rule. Do not generalise it.

## Deliverables
Updated `01_CORE/style_profile.json` and `.md`; a private mining report; a list of open questions still
waiting for the engineer; change-log entries.

## Quality gate
Every rule in the profile traces to an explicit decision by the engineer, with a name and a date in its
history. No project name, file path, client name or circuit detail appears in any tracked file, including
inside the value of a rule marked ‡. Open questions are listed, not silently resolved.

## Agent constraints
- Never run `style approve`, `reject`, `set`, `add` or `project-only` without the engineer's explicit
  decision in the conversation. `--by` names the engineer, never the agent.
- Never use `--all-repeated` unless the engineer has seen the list and asked for it.
- Never present a mined candidate as the engineer's rule. `PROPOSED` and `REPEATED` are observations.
- Never copy text from the private report, the corpus or a pattern into a tracked file, an issue, a pull
  request or a commit message.
- Personal style never overrides a datasheet limit, a safety or standards requirement, or a project
  requirement. If a mined convention conflicts with one, say so instead of proposing it.
- Report what the tools actually printed. Do not claim a check passed unless it ran.
