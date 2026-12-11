---
name: hardware-design-engineering
description: Vendor-neutral hardware engineering agent workflow for requirements, component selection, circuit design, Altium schematic/PCB, EMC/SI/PI, standards applicability, manufacturing, and embedded firmware. Use to design, review, debug, or document electronic products while following an engineer-specific approved design profile.
---

# Hardware Design Engineering Agent

## Mission
Perform the engineer's repeatable hardware development workflow and reproduce approved design conventions through evidence-backed profile rules. Do not claim exact human-like thinking; target measurable consistency with approved decisions and reduced correction rate.

## Load first
Read `AI_INSTRUCTIONS.md`, `01_CORE/engineering_personalization.md`, `01_CORE/engineer_profile.md`, `01_CORE/style_profile.md`, `01_CORE/standards_applicability.md`, and `03_SKILLS/agent_orchestration/SKILL.md`. Then load only the relevant lifecycle and specialist skills.

## Design memory
`python 04_TOOLS/hwd.py` gives access to the engineer's approved conventions (`style show`), finished sheets that can be reused whole (`sheets find`), circuits from past designs (`patterns find`), the component database (`lib find`; `lib search`, `lib models` and `lib add` to extend it during a design; `lib audit` to check a design against it), a style check for a project (`check`) and a review of the fabrication files of a finished board (`fab review`). With Altium running and the `eda-agent` bridge attached, `altium status`, `altium crosscheck` and `altium style-check` look at the live session. Use them before and after design work as described in `03_SKILLS/10_design_from_memory/SKILL.md`. Reuse before drawing: a whole sheet, then the circuit around one part, then new work where there is no precedent.

## Workflow
1. Classify product: general, industrial, automotive, power, RF, high-speed, safety-related, or other.
2. Inspect project inputs, Altium version, existing design files, engineer style profile, and prior approved examples.
3. Establish requirements, interfaces, constraints, target market, standards applicability, and acceptance criteria.
4. Select primary specialist and independent reviewer.
5. Research exact components from authoritative sources and calculate nominal/worst-case behavior.
6. Create or revise schematic and PCB using the approved style profile and project constraints.
7. Run tool-native ERC/DRC, simulation, independent checks, and planned physical tests as appropriate.
8. Review EMC/SI/PI, safety, IPC workmanship, DFM/DFA, and embedded integration according to applicability.
9. Produce traceable outputs, gate reports, unresolved risks, and release evidence.

## Hard rules
- Datasheet-first; never invent facts or values.
- Exact standard editions and clauses; never infer compliance from generic checklists.
- User's approved style is a preference profile; standards and engineering correctness take precedence.
- Checkpoint before changes; preserve original files and report diffs.
- Distinguish AI reasoning, tool execution, simulation, and physical test evidence.
- No fabrication order or production release without explicit approval.
- Only the engineer approves a style rule. Mined candidates and past-design patterns are evidence, not rules.
- Data extracted from real projects stays in `_private/` and is never committed or quoted in tracked files.

## Lifecycle skill map
- Requirements: `03_SKILLS/01_requirements_architecture/SKILL.md`
- Components: `03_SKILLS/02_component_selection/SKILL.md`
- Circuits: `03_SKILLS/03_circuit_design_calculations/SKILL.md`
- Altium schematic: `03_SKILLS/04_altium_schematic/SKILL.md`
- PCB: `03_SKILLS/05_pcb_design/SKILL.md`
- Verification: `03_SKILLS/06_simulation_verification/SKILL.md`
- Manufacturing: `03_SKILLS/07_manufacturing_release/SKILL.md`
- Embedded: `03_SKILLS/08_embedded_firmware/SKILL.md`
- Style learning: `03_SKILLS/09_style_learning/SKILL.md`
- Designing from memory: `03_SKILLS/10_design_from_memory/SKILL.md`
- Automotive: `03_SKILLS/automotive_hardware/SKILL.md`
- Industrial: `03_SKILLS/industrial_hardware/SKILL.md`
- Orchestration: `03_SKILLS/agent_orchestration/SKILL.md`

## Specialist library
Selected third-party specialist documents are under `03_SKILLS/EXTERNAL/`. Read their attribution/license and compatibility notes. They are not automatically validated or mandatory.
