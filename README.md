# Hardware Design AI Engineering Knowledge

A vendor-neutral, modular engineering knowledge base and specialist skill library for electronics product development. The long-term goal is to make an AI agent reproduce the engineer's approved workflow and design conventions while preserving engineering evidence and human control.

## Lifecycle scope
1. Requirements analysis and hardware architecture
2. Component research and selection
3. Circuit design and calculations
4. Altium schematic design
5. PCB design
6. Simulation and verification
7. Manufacturing preparation
8. Firmware and embedded software

## Core architecture
- `SKILL.md`: portable agent entry point.
- `AI_INSTRUCTIONS.md`: universal instructions for different AI systems.
- `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, and `.github/copilot-instructions.md`: thin client adapters pointing to the same canonical rules.
- `01_CORE/`: engineering rules, evidence, personalization, standards applicability, and quality gates.
- `02_KNOWLEDGE_BASE/`: reusable domain knowledge.
- `03_SKILLS/`: native lifecycle, orchestration, automotive/industrial, and curated external specialist skills.
- `04_TOOLS/`: the `hwdesign` design-memory tools, Altium automation, EDA integrations, simulation, and automation.
- `05_TEMPLATES/`: requirements, component selection, design review, engineer style profile, and standards applicability.
- `06_VALIDATION/`: checklists and test procedures.
- `07_REFERENCES/`: authoritative source index.

## Agent workflow
1. Classify the product and target markets.
2. Load project requirements, standards applicability, and the approved engineer style profile.
3. Select a lead architect, task specialists, and an independent reviewer.
4. Research exact parts from primary sources and show calculations.
5. Design in Altium using the approved schematic/PCB conventions and project constraints.
6. Validate through native EDA checks, simulation, independent review, and physical tests as required.
7. Record decisions, findings, evidence, and approval gates.

## Behnam's portable profile

`01_CORE/engineer_profile.md` is the initial profile shared by agents using this repository. It records the confirmed goal—consistent hardware-design behavior across agents—and clearly marks Behnam-specific schematic and PCB conventions as unknown until learned from approved examples. Agents should load it before substantial work. Record consequential corrections with `05_TEMPLATES/design_correction_log_template.md`; only Behnam-approved rules become normative. Client adapters point back to these canonical files instead of copying rules, which keeps the guidance aligned as it evolves.

Use `06_VALIDATION/agent_consistency_benchmark.md` to compare agents on identical tasks. It separates engineering correctness from personal-style fidelity and blocks unsupported claims regardless of how similar two outputs look.

## Design-memory tools

`04_TOOLS/hwdesign` is how the profile gets calibrated and enforced. It reads finished Altium projects without Altium, finds the conventions they share, records the ones Behnam approves, and checks new designs against them. It also keeps a searchable record of how each part was wired before, a catalogue of function sheets that can be reused whole, and an index of the component library. The component database behind Behnam's Altium DbLib is looked after with the same tools: searched in his order of choice (LCSC first, high stock, lower price), extended by the parts each design needs, and used to audit a finished design. It needs Python 3.9+; two kinds of command need a package (`pywin32` for `frames write`, `openpyxl` for the commands that change the component database).

```
python 04_TOOLS/hwd.py doctor                          # where data goes, and that it is private
python 04_TOOLS/hwd.py corpus build "<folder of approved projects>"
python 04_TOOLS/hwd.py style mine                      # review report in _private/style/
python 04_TOOLS/hwd.py style approve <RULE.ID> --by "Behnam"
python 04_TOOLS/hwd.py check "<project.PrjPcb>"        # does a new design follow the profile?
python 04_TOOLS/hwd.py sheets find rs485               # is there a finished sheet for this function?
python 04_TOOLS/hwd.py patterns find buck              # how was this done before?
python 04_TOOLS/hwd.py lib find --value 10k --where Package=0603
python 04_TOOLS/hwd.py lib search 100nF 0603 X7R 50V   # what LCSC holds, best choice first
python 04_TOOLS/hwd.py lib add --lcsc <C…> --symbol <name> --symbol-library <file.SchLib> --footprint <name>
python 04_TOOLS/hwd.py lib audit "<project.PrjPcb>"    # is every part from the database, and in stock?
python 04_TOOLS/hwd.py fab review "<output folder>"     # the Gerber and drill files, as the factory reads them
```

Drawing in Altium is done by a live bridge, `04_TOOLS/eda-agent`, which acts inside a running Altium session. The two divide the work: the bridge is the hands, `hwdesign` is the memory and the second opinion. With Altium running, `hwdesign` also checks the bridge against the files and runs the style rules on the design that is open:

```
python 04_TOOLS/hwd.py altium status                   # is the bridge answering, what is open, what is unsaved
python 04_TOOLS/hwd.py altium crosscheck               # does Altium report what the file readers extract?
python 04_TOOLS/hwd.py altium style-check              # the approved rules, on the open design
```

Designing like the engineer means drawing as little as possible anew: reuse a whole sheet they already drew and built, otherwise the circuit around one part, and draw new only where there is no precedent. Every reused value is re-checked for the new conditions.

- Approved rules: `01_CORE/style_profile.md`, generated from `01_CORE/style_profile.json`.
- How to learn a style: `03_SKILLS/09_style_learning/SKILL.md`.
- How to design with it: `03_SKILLS/10_design_from_memory/SKILL.md`.
- Reference and limits: `04_TOOLS/hwdesign/README.md`.
- The live bridge, what was observed with it and its known issues: `04_TOOLS/eda-agent/README.md`.

### Private data stays out of this repository

This repository is public. Real projects carry client names, file paths and circuit details, so everything extracted from them (the corpus, the mining evidence, the circuit patterns, the parts index) is written to `_private/`, which git ignores. Only decisions reach the repository: a rule in the profile records how much evidence supported it, never which project it came from. A rule's own value is published as approved, and some values are names taken from the projects: libraries, templates, symbols, footprints, nets. The tools mark those rules ‡ and say so when one is approved; read them before committing and keep out any name that identifies a client or an employer. Do not commit native Altium files or anything from `_private/`.

## Learning the engineer's style
The agent learns from multiple approved native Altium projects. The tools extract sheet hierarchy, templates, grids, fonts, naming, designators, net labels, power conventions, title blocks, libraries, component parameters, stack-ups, design rules, routed widths, via sizes and pours, and report what the projects share and where they disagree. The engineer must approve extracted rules before they become normative. What the tools cannot measure, such as placement and routing judgement, is recorded as explicit instructions. See `01_CORE/engineering_personalization.md`.

## Standards
Standards are selected per product category, target market, customer/OEM, installation, and risk. IPC, IEC, CISPR, ISO, AEC-Q, OEM and regulatory documents must be checked at the exact applicable edition. The repository stores original checklists and references, not copyrighted normative standards text. See `01_CORE/standards_applicability.md`.

## External specialist skills and tools
Selected third-party documents are stored with their license and attribution under `03_SKILLS/EXTERNAL/`. Altium live-session automation is documented under `04_TOOLS/eda-agent/`. External material is not automatically validated for this repository.

## Evidence labels
- VERIFIED: supported by authoritative evidence, measurement, or completed verification.
- CALCULATED: derived using stated inputs and method.
- ASSUMED: adopted but not confirmed.
- ESTIMATED: approximate judgment with uncertainty.
- UNKNOWN: not established; never silently guess.

AI output is not engineering approval. Critical designs require qualified review, simulation where appropriate, and physical validation.

## Maturity
See `VERSION.md` and `CHANGELOG.md`. Imported skills and new native skills remain Draft until technically reviewed and validated on representative projects.
