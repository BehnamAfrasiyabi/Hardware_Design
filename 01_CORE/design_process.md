# The Design Run

Status: Working procedure, drawn from one complete run on a real two-layer board (2026-12). It governs every new design until a later run corrects it.

## What this is for

The engineer's aim is the shortest time from "start the design" to a finished board, with the fewest faults. Both come from the same three things, each measured on the first run:

1. **Nothing decided late.** Four rounds of rework came from limits that were set after the board was routed (clearance, track width, via size, vias at pads, gaps between parts, distance from the edge). Each was known to the engineer before the start; nobody had asked.
2. **Nothing built twice.** Most of the hours went into tools written during the run: a drawing kit for sheets, a routing kit, a silkscreen placer, readers and checks. Tools belong in this repository, generic and tested; a project supplies only its own data.
3. **Nothing checked late.** Faults found at the end, by a review of the fabrication files or by the engineer's eye, cost a full loop each. A check that runs in seconds belongs at the gate of the stage that makes the fault.

## The run

The run is the same in every project. `hwd flow status <state>` prints it with its gates; the list in `04_TOOLS/hwdesign/flow.py` is the authority.

| Stage | Who | What happens | It is finished when |
|---|---|---|---|
| Brief | engineer and designer together | Requirements and every decision the design needs are closed in the design brief | `hwd brief check` says READY, and the engineer says "start" |
| Library | designer | Every part is in the reference library with symbol, footprint, 3D body and its source data | library audit clean; new models compared with their data sheets |
| Schematic | designer | The netlist is planned as data, the sheets are drawn from it, on the engineer's template | `hwd netlist compare <plan> <project>` shows no difference, ERC clean, sheets reviewed |
| Placement | designer | Outline and mechanics in, rules set from the brief, parts placed | board review: no gap, edge, height or side finding |
| Routing | designer | Routed with the widths of the brief, ground poured and stitched | DRC clean; board review: nothing to correct |
| Silkscreen | designer | Designators, pin names, titles, marks, graphics | board review: no text on a pad, every pin name at its net |
| Review | designer, as a critic | Fabrication files read back; the whole design reviewed (`03_SKILLS/11_senior_review`); board and schematic in sync | every finding corrected or accepted with its reason |
| Hand-over | designer to engineer | The reviewed, saved design with the review record and the points left for him | he has it; the outputs are his own work |

Three things belong to the engineer: closing the brief, saying "start", and the outputs, which he makes himself. Between "start" and the reviewed board the designer does not stop to ask what the brief answers. A question is asked only when the answer changes what the product does or costs; everything else is decided as the brief says, written into the brief, and reported at the end.

## Rules of the run

1. **The brief comes first.** `hwd brief new <file> --preset <class>` writes it with every decision open, or proposed from the engineer's defaults for that class of board (`01_CORE/design_defaults.json`). A proposal counts only after he has confirmed it. A decision is closed in one of three ways: agreed, left to the designer, not applicable. The list of decisions is the list of things that have cost a correction when left open; add to it when a new one is found.
2. **Design as data.** The netlist, the placement, the routes and the texts are files before they are drawings. They are checked as files (pins, gaps, angles, connectivity), drawn once, and the saved document is read back and compared with them.
3. **Local and offline first.** A file read from disk answers in a second and cannot hang. Readers, reviews and comparisons work on saved files (`hwd inspect`, `hwd netlist`, `hwd review board`, `hwd review saves`, `hwd review footprints`, `hwd fab review`, `hwd frames check`, `hwd check`). The live link to Altium is for what only Altium can do: placing, the transfer to the board, pours, its own rule checks, its outputs. Before the first call of a session read `04_TOOLS/eda-agent/README.md`: every trap met so far is there.
4. **Check at the gate.** `hwd review board <PcbDoc> --brief <brief>` takes seconds: run it after placement, after routing and after the silkscreen, not once at the end. A finding is corrected, or accepted with a reason that is written down. A change to a finished board is proved the same way: `hwd review saves <copy before> <board>` lists what the edit changed, and that list must hold what was meant and nothing else.
5. **State on disk.** The brief, the state of the run (`hwd flow`), the plan files and the notes live with the project. Nothing that matters lives only in an interpreter or in a conversation: either is lost without warning. After a lost session `hwd flow status` says where the run stands.
6. **A change reopens what it touches.** When the engineer changes a sheet or a decision, `hwd flow reopen <state> <gate>` reopens that gate and the passed ones behind it. They are passed again by new evidence.
7. **The engineer's own edits are the authority.** A board or sheet he has edited by hand is the reference from then on; a change is applied to it as a difference and his edits are read as corrections of style (`03_SKILLS/05_pcb_design`, step 14).
8. **In sync at the end of every change.** `hwd netlist compare <project.PrjPcb>` shows no difference in nets, pins, parts and footprints (two seconds, on the saved files), and Update PCB in Altium shows none either, from the sheet and from the board (`PCB.SYNC_WITH_SCHEMATIC`).
9. **Review as someone else.** The last stage before the hand-over is a review by the designer in the role of a senior reviewer who did not make the design and wants to find its faults: electrical, layout, mechanical, assembly. Measured checks first, then eyes on pictures, area by area (`03_SKILLS/11_senior_review`).
10. **Measure the run.** The state file keeps the time of every gate. After the run, the stage that took longest and every fault that was found late are turned into a tool, a default or a decision of the brief.

## Outputs are the engineer's

The designer designs and implements; the run ends with a reviewed board that is saved and in sync with its schematic. Fabrication files, bills of materials, placement lists, drawings and documents are made by the engineer himself. An agent makes an output only when he says so, for that project, and then only the one he named. Nothing is made because an earlier project had it.

What exists for the day he asks:

| Output | Made with | Checked with |
|---|---|---|
| Fabrication files (Gerber, drill) | the project's fabrication OutJob | `hwd fab review` |
| Assembly files: bill of materials, pick and place | the project's assembly OutJob | compared with the variants and the library |
| Lists in the form of one assembler | from the pick-and-place file and the parts' parameters | part numbers, rotations in the factory's preview |
| 3D model (STEP), PDF of sheets and assembly drawing | OutJob | opened and looked at |
| Design document with calculations and simulations | `07_manufacturing_release`, "Design document"; `06_simulation_verification` | numbers read from result files |

When he has made fabrication files himself, `hwd fab review <folder>` on them is part of the review if he asks for it.

## Where things live

- This repository: tools, procedures, the engineer's profile and defaults. Public: no project data.
- The project folder: the Altium project, its design brief, the state of the run, plan files, notes.
- `_private/` in the repository (not published): the corpus of past designs, mining reports, the library index.

## State of the tools

| Step | In this repository | Still only in a private project kit |
|---|---|---|
| Brief, run state | `hwd brief`, `hwd flow` | |
| Library | `hwd lib ...` | offline edits of footprints (pads, mask, paste, 3D) |
| Schematic | readers, `hwd frames`, `hwd check`, `hwd patterns`, `hwd sheets`, `hwd netlist` (net lists of sheets, of a board and of a plan, and their comparison), `hwd lib pins`, the schematic kit `hwdesign/schematic` (the planning model of a sheet with its checks, the planned sheets joined, the sheet drawn through the bridge and read back) | an empty sheet on the engineer's template, texts of parts moved after drawing |
| Board | `hwd review board` (with the connectivity of every net), `hwd fab review`, readers, the routing kit and the silkscreen kit `hwdesign/layout` (world, search, drawn tracks, the plan as a board, its difference; tracks brought to the middle of their pads and parts moved a little where that makes a track straight; ground model, ties and stitching; text sizes, the surface, the designator placer), `hwd patch board-texts`, `hwd review saves` (two saves of a board or a footprint library compared by what they hold), `hwd review footprints` (the parts of a board against their library footprints) | a placement helper for small parts beside the pins they serve |
| Live link | `hwd altium ...`, known traps in `04_TOOLS/eda-agent/README.md`, the guarded steps `hwdesign/live_safe.py` (tools that are refused, the save that is read back, rules without a descriptor, the rule check as counts, copper placed in batches, the state of the transfer with a picture of its change order, the transfer executed) | restarting Altium with the bridge, reading the lines of a change order from its picture |

The right-hand column is what is left. A tool that a run needs and does not find here is written here, generic and with a test, not inside the project: a second run must not pay for the same tool again.
