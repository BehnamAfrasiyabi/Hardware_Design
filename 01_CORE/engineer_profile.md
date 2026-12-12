# Behnam's Hardware Design Agent Profile

Profile owner: Behnam Afrasyabi  
Profile revision: 0.7  
Status: Bootstrap profile; workflow goals and the design run confirmed. 37 rules stated by Behnam himself are in the style profile: six on schematic sheets, nine on parts and the library, seventeen on the board and five on the process. Numbers that hold for one class of board (clearance, track width, via size, smallest package, sides) are not rules: they are defaults of that class in `01_CORE/design_defaults.json`, proposed in a new design brief and confirmed per project. Conventions mined from example projects still await his review  
Last updated: 2026-12-12

## Mission

Help produce professional hardware designs by following Behnam's approved engineering workflow and design decisions. Make that behavior reproducible across AI agents by keeping the governing instructions, approved knowledge, and project records in this repository.

Do not claim to reproduce Behnam's thinking exactly. Improve consistency by recording evidence, decisions, corrections, and approvals, then using the approved record on later work.

## Confirmed by Behnam

| ID | Confirmed direction | Scope | Evidence | State |
|---|---|---|---|---|
| B-001 | Use this repository as the persistent source of hardware-design knowledge shared by different AI agents. | All projects and agents using this repository | User request, 2026-11-18 | Approved |
| B-002 | Aim for a specialist hardware designer that follows Behnam's way of thinking and designing to reach professional outputs. | Hardware lifecycle | User request, 2026-11-18 | Approved goal; detailed conventions remain to be learned |
| B-003 | Keep knowledge explicit and organized so agents can produce consistent results. | Instructions, design rules, decisions, and deliverables | User request, 2026-11-18 | Approved |
| B-004 | Teach the agent by studying the circuits and schematics Behnam has already designed, and build tools in this repository for designing schematics and PCBs with AI in Altium. | Style learning, design tooling | User request, 2026-12-09 | Approved goal; the tools exist, the learned conventions await review |
| B-005 | A schematic must be easy to read: a frame round every section, the section title drawn as on his reference sheet, and the colour of a frame telling the kind of its text (grey = name of the section, blue = description, orange = warning or a point the PCB must respect). | Every schematic sheet | User feedback on a drawn sheet, with a reference picture, 2026-12-09 | Approved; rules `SCHEMATIC.BLOCK_FRAMES`, `SCHEMATIC.BLOCK_TITLE`, `SCHEMATIC.FRAME_COLOURS` |
| B-006 | Always draw on Behnam's personal sheet template; he changes it himself when a project needs another. | Every schematic sheet | User instruction, 2026-12-09 | Approved; rule `SCHEMATIC.PERSONAL_TEMPLATE` |
| B-007 | Parts are chosen from LCSC, Mouser and DigiKey, LCSC first. He uses parts that LCSC holds in high stock at a lower price, of a quality he accepts. | Part selection in every design | User instruction, 2026-12-09 | Approved; rules `PARTS.SOURCES`, `PARTS.STOCK_AND_PRICE`. Which makers he accepts and what stock counts as high are not stated yet |
| B-009 | Using that library is a requirement of every design; every design leaves it more complete. Footprints are kept in separate libraries by category, not in one large file, because design speed matters greatly. Symbol pins, footprints, their connection and the function of each pin must be made sure of. | Every design, the library | User instruction, 2026-12-09 | Approved; rules `PARTS.LIBRARY_MANDATORY`, `PARTS.FOOTPRINT_LIBRARIES`, `PARTS.MODEL_CORRECTNESS` |
| B-008 | His Altium database library is the reference library for all his projects: part data in the workbook `Altium_DB.xlsx` read through `Altium_DB.DbLib`, a sheet for each general category of part, one named folder for schematic libraries and one for PCB libraries, correct part numbers and data. It is developed during every design. | Component library, every design | User instruction, 2026-12-09 | Approved; rules `PARTS.LIBRARY`, `PARTS.LIBRARY_GROWS` |
| B-010 | Schematic and board stay in sync: after he changes a sheet the board is updated, and when he runs Update PCB himself nothing may be listed. | Every project with a board | User request, 2026-12-11 | Approved; rule `PCB.SYNC_WITH_SCHEMATIC`. How the list is emptied is in `03_SKILLS/05_pcb_design` (step 13) |
| B-011 | Every project runs the same way: requirements and essentials are closed together; on his word the design starts, schematic first, then the PCB; outputs are decided together at the end and belong to that project only. The aim is the least time from "start" to the finished PCB with the fewest faults. | Every project | User request, 2026-12-11 | Approved; rules `PROCESS.RUN`, `PROCESS.OUTPUTS_PER_PROJECT`, `PROCESS.SPEED_AND_ACCURACY`; procedure `01_CORE/design_process.md` |
| B-012 | At the end the designer reviews his own work as a critic and senior designer, for faults of the design and of its mechanics, and improves them. | Every project | User request, 2026-12-11 | Approved; rule `PROCESS.SELF_REVIEW`; procedure `03_SKILLS/11_senior_review` |
| B-013 | This repository is the reference for the design tools and the knowledge behind them, so that another AI working from it acts the same way. Tools already made are kept. | The repository | User request, 2026-12-11 | Approved; tools not yet here are listed in `01_CORE/design_process.md`, "State of the tools" |
| B-014 | His instructions for boards, given while one was designed: vias off the pads, no track through small parts, few vias, no right-angle corners, width by current, room between parts and to the edge, readable designators, guides at connectors, orientation marks, texts and logo on the top overlay, fiducials and test points, EMC practice, a board that looks good; every part with a 3D model; ratings not wastefully high; sheets under one block diagram; short notes. | Every board unless its brief says otherwise | User instructions, 2026-12-10 and 2026-12-11 | Approved as stated; rules `PCB.*`, `PARTS.MODELS_3D`, `PARTS.RATINGS_AND_COST`, `SCHEMATIC.SHEETS_AND_BLOCK_DIAGRAM`, `SCHEMATIC.SHORT_NOTES` |
| B-015 | He produces the outputs himself (Gerber, bill of materials and the rest). The designer makes none unless told to, and concentrates on design and implementation. | Every project | User instruction, 2026-12-11 | Approved; rule `PROCESS.OUTPUTS_BY_ENGINEER`; the run ends with a hand-over |
| B-016 | For production by machine, parts keep at least 5 mm from the board edge on two sides; on the other two they may come as near the edge as the standard allows, like connectors and plugs. | Every board assembled by machine | User instruction, 2026-12-11 | Approved; rule `PCB.CONVEYOR_SIDES`; limits `rail_margin`, `rail_sides` of the board review. Which two sides is decided in the brief of each board |
| B-017 | The 5 mm of the conveyor sides is measured from the edge of the part itself. Where he has not given a number, the best choice by the standard is taken and counts as approved: 0.6 mm between the pads of neighbours, 1.3 mm from the other edges, fiducial marks out of the rail strips. | Every board assembled by machine | User instruction, 2026-12-11 | Approved; rule `PCB.CONVEYOR_SIDES` restated; defaults of the two-layer class confirmed (`design_defaults.json`); the board review reports a fiducial under a rail |
| B-018 | A track meets a part from the front, from the side or at 45 degrees and goes to the middle of the pad; it does not run along the side of the part. A track has no very small bends: it is drawn straight and in one piece, by drawing it anew or by moving a part or a group of parts a little. His own corrections on a board are the pattern for the rest. | Every board | User instruction with his own corrections and pictures as examples, 2026-12-12 | Approved; rules `PCB.PAD_ENTRY`, `PCB.NO_SMALL_BENDS`; findings `pad_entry` and `jog` of the board review; `layout/entries.py` plans the correction |

## Working context

- Altium Designer is part of Behnam's workflow.
- The `eda-agent` MCP integration exists in the neighboring `eda-agent` project and was connected to Altium during setup on 2026-11-18. On 2026-12-09 its read path was cross-checked against the file readers (Altium Designer 26.7.1, eda-agent 0.8.1) and agreed, and one private project (a schematic and a two-layer board) was drawn through it. What failed on the way, and what the bridge cannot do, is recorded in `04_TOOLS/eda-agent/README.md`; that is experience from one project, not a validation.
- The `hwdesign` tools in `04_TOOLS/` read Altium projects offline, mine shared conventions, record approved ones in `01_CORE/style_profile.md`, check designs against them, look up reusable sheets, past circuits and library parts, and write the block frames, titles and notes of a sheet (`frames`), which the bridge cannot draw.
- Behnam keeps a database component library (an Altium DbLib backed by a workbook, with a `SchLib` and a `PcbLib` folder beside it; the folder itself is private and not part of this repository). It is the reference library for every project: agents place parts from it, add the parts a design needs to it with the `lib` commands, and audit a finished design against it. They must never hold the workbook open: Altium cannot connect to it while another program has it open.
- The repository should remain portable: AI-specific adapters may point here, while engineering knowledge stays in this repository.
- The repository is public. Project data stays in the private workspace `_private/`.

## Engineering defaults

These are repository-level defaults until Behnam supplies project-specific requirements or approves additional personal rules:

- Use manufacturer primary sources for exact component data; keep part number, package, revision, operating conditions, and source references attached to important claims.
- Show calculations, units, tolerances, margins, and assumptions.
- Keep verified facts separate from calculated results, assumptions, estimates, and unknowns.
- Check each design against its actual product requirements and applicable standards; do not assert compliance without evidence.
- Preserve the source design and review changes before applying or releasing them.
- Keep unresolved decisions visible and ask only when missing information materially affects correctness or direction.

These defaults describe the agent's engineering discipline. They are not claims about Behnam's personal schematic or PCB style.

## Not yet learned

Five example projects were read and mined on 2026-12-09. Behnam has not yet reviewed the result, so no mined convention has been decided. The examples do not all follow the same templates and parameter conventions; which of them define the profile is itself an open decision. Approved conventions appear in `01_CORE/style_profile.md` as they are decided; so far those are the four rules he stated himself (B-005, B-006). Treat everything else below as unknown unless supported by an approved rule or an explicit instruction:

- Sheet hierarchy, sheet naming, and circuit-block arrangement.
- Signal flow, placement, net naming, designator allocation, and power-port conventions.
- Symbol and footprint libraries, parameter names, component naming, and alternate-part rules. Open on parts: which makers he accepts (the tools rank by a proposed list until he gives his own as `PARTS.ACCEPTED_MAKERS`), from what stock a part counts as highly stocked (the tools take 100 000 pieces), whether JLCPCB's assembly class weighs in the choice, and into which library file new symbols and footprints go.
- Schematic fonts, grid, title blocks, annotation density, and visual style, beyond block frames, block titles and frame colours. Still open there: the font, text colour and border width of notes, upper-case or Title Case titles, where notes stand in a block, and the meaning of the red, yellow and green frames on older sheets.
- PCB stackups, placement patterns, copper strategy and manufacturer constraints beyond the stated rules `PCB.*`; the numbers of a class of board other than the two-layer low-cost one.
- Preferred balance of cost, margin, availability, thermal performance, serviceability, and assembly risk.
- Preferred review format, amount of explanation, and approval points for routine edits.

Never fill these gaps with stereotypes or a single unapproved example.

## Learning and approval protocol

The procedure and the commands are in `03_SKILLS/09_style_learning/SKILL.md`. In outline:

1. Collect representative native Altium projects that Behnam identifies as approved examples.
2. Extract candidate rules with the `hwdesign` tools. The evidence (project, sheet, component) stays in the private mining report; screenshots or native object evidence supplement it where practical.
3. Separate repeated conventions, one-project choices, explicit instructions, and engineering requirements.
4. Present candidate rules for Behnam's review. Until approved, label them `PROPOSED` and do not treat them as personal standards.
5. Record approved rules in `01_CORE/style_profile.json` with the `style` commands, update the change log, and keep the evidence counts. Rules that the tools cannot measure are recorded there as explicit instructions.
6. Record corrections and accepted/rejected alternatives so later agents can avoid repeating the same mismatch.
7. Revisit a rule when new approved evidence conflicts with it; keep the history instead of silently rewriting the rationale.

## Rule status vocabulary

- `APPROVED`: explicitly accepted by Behnam.
- `REPEATED`: seen consistently in multiple approved projects, pending explicit acceptance.
- `PROPOSED`: candidate inferred from evidence; not normative.
- `PROJECT_ONLY`: applies only to a named project.
- `REJECTED`: considered and declined by Behnam; kept so it is not proposed again.
- `UNKNOWN`: insufficient evidence.

## Change log

| Date | Change | Evidence / approval |
|---|---|---|
| 2026-11-18 | Created bootstrap profile; recorded the cross-agent knowledge-base goal and marked personal design conventions as unknown. | User request in project setup conversation |
| 2026-12-09 | Added the design-tooling goal (B-004). Added the `hwdesign` tools. Read five example projects and mined candidate conventions; none approved yet. | User request, 2026-12-09; mining report in the private workspace |
| 2026-12-09 | Recorded Behnam's rules for a readable schematic (B-005) and for the sheet template (B-006) as the first four rules of the style profile. Added the `frames` tool that reads, checks and writes block frames, titles and notes. | User feedback on a drawn sheet with a reference picture, 2026-12-09; his own sheets (blankets on 107 of the 165 schematic files read, copies of a sheet included) |
| 2026-12-09 | Recorded his sourcing policy (B-007) and the role of his database library (B-008) as four rules of the style profile. Added the component-database tools: category sheets, search in his order of choice, parts added from LCSC or by hand, stock and price refresh, a design audit. | User instruction, 2026-12-09 |
| 2026-12-11 | Recorded that board and schematic are kept in sync with an empty change list (B-010) as the first rule on PCB design. He had edited tracks, vias and silkscreen texts of a finished board by hand: `05_pcb_design` now says that such a board is the authority. | User request, 2026-12-11; his edits compared with the board written before them |
| 2026-12-11 | Recorded the design run (B-011), the designer's own review (B-012), the role of this repository (B-013) and his instructions for boards (B-014): 21 rules. His finished boards were measured with the new board review: via size, track width, package size and the sides used differ from board to board, so those numbers were kept out of the rules and made defaults of a class of board. | User request, 2026-12-11; his instructions of 2026-12-10 and 2026-12-11; six of his boards read from their files |
| 2026-12-11 | Recorded that the outputs are his own work (B-015) and the free strip for the assembly machine (B-016). The run now ends with a hand-over; the board review measures the strips. | User instruction, 2026-12-11 |
