# Changelog

## 0.7.3 - 2026-12-12
- The engineer's rule for how a track is drawn, stated with his own corrections on a board as the example, and the
  third live rework of that board, which applied it (`hwdesign` 0.5.3; 438 tests).
  - Rules `PCB.PAD_ENTRY` (a track meets a pad from the front, the side or at 45 degrees and goes to its middle)
    and `PCB.NO_SMALL_BENDS` (no small sideways step: the track is drawn straight, or a part is moved a little);
    confirmed direction B-018; the decision `routing.style` of the brief carries the limits `pad_entry_tolerance`
    and `jog_offset_max`, and the defaults of the two-layer class name them.
  - `review board`: `pad_entry` (a track that touches a pad off its middle or stops before it; a warning on pads
    of 5 mm2 and more; twin pads of a module are one land; a pin tied to its thermal pad is not judged), `jog`
    (a sideways step smaller than 1 mm), `silk_on_outline` (a text on a drawn line of the silkscreen: the name
    beside a test point that stayed behind when the part was moved).
  - `layout/entries.py` (new): `Fixer` plans the correction of a routed board pad by pad, with at most three
    segments on the 45-degree grid, the clearance kept and no net left apart; tracks, vias and whole runs drawn by
    hand go into the same plan (`cut`, `draw`, `move_via`, `tidy`); `nudge` moves small parts a little where that
    makes their tracks straight. The searched route of the routing kit is finished with it.
  - `live_safe`: `pours_held` (no repour after every edit while a plan is drawn; the person's setting put back),
    `match_tracks` and `wanted_tracks` (the free tracks of the board in front made those of a plan, net by net and
    layer by layer, on the board as it is, within a time budget), `repour` (one polygon a request, after the
    save); the save guard lets the stream of open connections become empty.
  - `live`: the server is started without its daily look for updates; `ping` asks a plain question when
    `app_ping` gives no reply, and says so.
  - `04_TOOLS/eda-agent/README.md`: nine more traps (a repour after every edit, a repour of two pours in one
    request, tracks cut anew when parts move, seconds for each single delete, a restart sent to a busy Altium, a
    ping that hangs on news of an update and the local change that cures it, the empty stream of connections, the
    names beside test points, the time limit of one call) and four rules that follow.
  - Skill `05_pcb_design`: the rule as part of routing and placement; tracks of a routed board straightened, and a
    plan drawn on the board in front, step by step. `AI_INSTRUCTIONS.md`, the reviewer's skill and the process
    name the new findings and the order of the live work.
  - `pyproject.toml` takes the version from the package.

## 0.7.2 - 2026-12-12
- Second live rework of a finished board (two blocks changed places, 24 parts with their copper, texts and logos;
  two parts given the height of their footprint): what it showed is corrected here, and the checks it needed are
  tools now (`hwdesign` 0.5.2; 406 tests).
  - `review saves <before> <after>` (`altium/pcbdiff.py`, `altium/pcblib.py`): two saves of a board or of a
    footprint library compared by what they hold. Altium writes a file anew with every save, so bytes and lists of
    segments are no measure: parts are compared by designator with every field, routed copper with its collinear
    pieces joined, parameters by whether they are the part's own or a variant's, classes, rules, pours and models
    by name or id; a library footprint by footprint. It is the proof that an edit changed what it was meant to
    change and nothing else.
  - `review footprints <board> --libraries <folder>`: every part of a board against the footprint of its library:
    what a refresh from the library would change, and which board-side edits it would undo. `pcblib.heights` and
    `pcblib.read` give the height and the contents of a footprint without Altium.
  - `live_safe.save_board` no longer takes two whole saves for broken ones: an embedded model that became a
    duplicate is stored once (its numbered stream disappears; every model the table lists must be there), and the
    marks of the last rule check's violations are left out after a clean check.
  - `live_safe.transfer_state` photographs the change order (its grid has no window text);
    `live_safe.execute_transfer` carries it out and runs the comparison again: the way the parameters and class
    members of a part return after the part was replaced on the board.
  - `altium/pcbgeom.py`: a region knows whether a pour made it (`Region.in_polygon`).
  - `04_TOOLS/eda-agent/README.md`: eight more traps (what a refresh from the library loses, parameters written into
    a variant's set, other bytes in footprints nobody touched, a close that reports unsaved changes after a save,
    streams that come and go, named regions of the silkscreen, pin names that belong to a header, a stitching via
    cut off between two lanes) and three rules that follow.
  - Skill `05_pcb_design`: a change to a finished board and a footprint corrected in its library, step by step.
  - MCP tools `saves_compare` and `footprints_review`.

## 0.7.1 - 2026-12-11
- First live use of the kits, on a rework of a finished board (parts moved off the conveyor sides, four nets taken
  up and placed anew, corners chamfered, designators placed): what it showed is corrected here.
  - `review board`: a slanted join that lies inside one pad and a short piece held at both ends are no longer
    reported (21 such findings on that board were not faults); a track of no length is; a fiducial whose mark
    reaches into the strip of a conveyor side is reported (`fiducial_parts`), since the rail hides it.
  - `layout/place.py`: a placement as data: parts moved and turned on a copy of the board, with what their
    footprints own, and the same moves for the bridge.
  - `layout/plan.py`: a via row names its net as the via tool wants it; `live_safe.place_copper` refuses the wrong
    key and counts what was placed; `live_safe.transfer_state` says when the menu could not be pressed.
  - `04_TOOLS/eda-agent/README.md`: five more traps (net key of vias, taking up one net, designators turn with
    their part, menus need synthesised input, the height of a component).
- The engineer's instruction of the same day: the 5 mm of the conveyor sides is measured from the edge of the part
  itself, and where he gave no number the choice by the standard is approved. `PCB.CONVEYOR_SIDES` is restated;
  the defaults of the two-layer class (0.6 mm between neighbours, 1.3 mm from the other edges) are confirmed.
- The bridge to Altium (eda-agent, third party) is placed beside its notes: `04_TOOLS/eda-agent/README.md` says
  where its source is kept on a machine, which version the notes were written against, and how it is installed.

## 0.7.0 - 2026-12-11
- The kits a design is made with are in the repository, generic and tested, so that a run starts from tools instead
  of writing them (`hwdesign` 0.5.0; 377 tests). What each does and how it was measured is in
  `04_TOOLS/hwdesign/README.md`:
  - `netlist show` / `netlist compare` (`altium/netlist.py`): net lists of saved sheets joined by the project's net
    identifier scope, of a board and of a planned list, compared pin by pin in about two seconds without Altium. A
    difference is said in words that can be acted on (other pins, a net split or merged, pins that changed places,
    a part or footprint one side lacks). Structures it does not resolve are named in the notes.
  - `hwdesign/schematic`: symbol geometry from `.SchLib` files (`altium/schlib.py`, `lib pins`), the planning model
    of a sheet (`Plan`, `TopPlan`, `Catalog`) with `check()` against the net list written down for it, the planned
    sheets joined into one list, and the sheet drawn through the bridge and read back after the parts and after the
    wiring.
  - `hwdesign/layout`: the routing kit (`world`, `route`, `plan`), ground (`ground.py`: the model of the pours, ties
    from lone pads, stitching vias) and the silkscreen kit (`silk.py`: text sizes from measured glyph tables, the
    surface a text must keep clear of, the designator placer). Every plan is a board the review can judge before
    anything is placed. numpy is needed; scipy is used when installed.
  - `review board` also follows the copper of every net and names the pads it leaves apart (`unrouted`).
  - `hwdesign/patch` and `patch board-texts`: the fields of board texts the bridge cannot write (angle, height,
    stroke font, TrueType font, inverted rectangle), written in place into a closed file, copied first and read back.
  - `hwdesign/live_safe.py`: the traps of the bridge as code: tools that are refused, a save that is read back,
    rules without a descriptor, the rule check as counts, copper placed in batches, the state of the transfer.
- The engineer makes the outputs himself: the run ends with the hand-over of the reviewed, saved design
  (`PROCESS.OUTPUTS_BY_ENGINEER`, stage `handover` of `flow`). An output is made only when he names it.
- Machine assembly: parts keep 5 mm from the two opposite edges the conveyor holds and the edge distance of the
  class from the other two (`PCB.CONVEYOR_SIDES`, decision `assembly.conveyor_sides` of the brief, check
  `conveyor_side` of the board review with the free strip of every side in its notes).
- Skills `04_altium_schematic` and `05_pcb_design` say how the kits are used, step by step; `AI_INSTRUCTIONS.md`
  names them in the design run. MCP tools `netlist_compare` and `netlist_show`.
- Still outside the repository: a placement helper for small parts beside the pins they serve, an empty sheet on
  the engineer's template, restarting Altium with the bridge.

## 0.6.0 - 2026-12-11
- The design run is written down: `01_CORE/design_process.md`. A brief closed with the engineer, his word to start,
  schematic, board, the designer's own review, outputs chosen at the end. It says why (what a first run lost its
  hours to), ten rules of the run, which outputs exist as optional work, and which tools are still missing here.
- `hwdesign` 0.4.0, three new commands, standard library only, 27 new tests:
  - `brief`: the design brief of a project. 44 decisions, each one there because leaving it open has cost a
    correction; a decision is agreed, left to the designer or not applicable; defaults of a class of board are
    proposed and count only when the engineer confirms them (`01_CORE/design_defaults.json`).
  - `flow`: the state of a run as gates with their evidence and their time; nothing passes before the start; a
    change reopens the gates behind it; any agent can read where the run stands.
  - `review board`: a saved .PcbDoc measured as a reviewer looks at it after the rule check (vias at pads, tracks
    between pads, corners and stray pieces, gaps, edges, heights, screw heads, text on pads, a designator that reads
    as a neighbour's, a pin name at the wrong net, supply tracks against their current). It reads the file itself
    (`altium/pcbgeom.py`: every primitive with its place) in about three seconds for 170 parts.
- New skill `11_senior_review`: the designer reviews his own finished design in the role of a critic, measured checks
  first, then the sheets, the board area by area, the mechanics, and whether the parts of the design agree.
- Style profile: 21 rules the engineer stated in words (board, parts, sheets, process). Numbers that hold for one
  class of board only are defaults of that class, not rules: his own finished boards differ in them.
- `AI_INSTRUCTIONS.md`: the design run and its commands; `05_pcb_design`: the board is measured at three points;
  `07_manufacturing_release`: which outputs a project gets is decided at the end.
- MCP server: `board_review`, `brief_check`, `design_run_status`.

## 0.5.2 - 2026-12-11
- Style profile: `PCB.SYNC_WITH_SCHEMATIC`, stated by the engineer. When he runs Update PCB himself nothing may be
  listed; after a change of the schematic the board is updated until both are in sync.
- `05_pcb_design`: two steps added. 13: how the change list of a transfer is emptied (what fills it without a design
  fault, why a class that exists on the board only keeps coming back, what to do with the copper of a pin whose net
  changed, a connector with another pin order than its neighbours). 14: a board the engineer has edited by hand is
  the authority; a change is applied as a difference and his edits are kept and read as corrections of style.
- `04_TOOLS/eda-agent/README.md`: what a seventh session with the bridge showed (reading the change order dialog
  page by page, the message that replaces it when nothing differs, a rule that moves to priority 1 when its scope is
  changed, line breaks of a text frame, helpers lost with the interpreter).

## 0.5.1 - 2026-12-11
- `06_simulation_verification`: what a report may say about a simulation. An effect credited to a part needs the run
  without that part; a transient runs until the quoted limit is reached; bias- and temperature-dependent values are
  given as bounding runs; the report reads its numbers from the result files.
- `07_manufacturing_release`: new section "Design document" (pictures drawn from the fabrication files, schematic
  sheets as vector pages, tables compared with the netlist, device claims read again in the data sheet).
- `05_pcb_design`: how silkscreen is read (a row of pin names for every connector on the same side, a word space
  between texts on one line).
- `04_TOOLS/eda-agent/README.md`: what a sixth session with the bridge showed (designator rotation is not written,
  Altium re-segments an edited net, deleting by position at junctions, what an OutJob run leaves open).

## 0.5.0 - 2026-12-11
- Added `fab review` to `hwdesign` (now 0.3.0): the Gerber and NC drill files of a finished board are read
  and compared with each other, without the CAD program. Reported: anything but closed contours in the
  outline file, plated holes without a pad or with a thin annular ring on one layer, solder paste over or
  against a hole, via holes inside or against the mask opening of a pad. Standard library only; the same
  check is offered to MCP clients as the read-only tool `fabrication_review`. What it measures and what it
  leaves to the DRC: "Fabrication files" in `04_TOOLS/hwdesign/README.md`. 29 new tests on synthetic files.
- Every check answers a fault found on a real two-layer board whose DRC was clean: a keep-out region of a
  module footprint plotted into the outline file, a thermal-via pad with a 0.05 mm ring on the bottom layer,
  vias of 0.5 mm inside and against soldered pads. After the board was corrected the review found nothing.
- `07_manufacturing_release` gained "Review of the fabrication files": what to look for in the files that
  are sent (outline, rings, paste, vias at pads, fiducials, pour connections, variants in the outputs,
  agreement of the assembly lists). `05_pcb_design` says when to decide how vias meet soldered pads.
- `04_TOOLS/eda-agent/README.md`: what a fifth session with the bridge showed, among it a rule field that
  makes a board unsaveable without a message, a save call that reports success regardless, variations that
  are ignored in hierarchical projects, and how a library footprint was replaced.

## 0.4.0 - 2026-12-09
- Added the component-database tools to `hwdesign` (now 0.2.0): the workbook behind the engineer's Altium
  DbLib is kept by commands instead of by hand. `lib find` lists parts in his order of choice (his preferred
  part, a part he used before, high stock at LCSC, the lower price); `lib search` and `lib lcsc` read LCSC;
  `lib models` finds symbols and footprints of the library; `lib add` writes a part with LCSC's data, or one
  entered by hand for what LCSC does not list, on the sheet of its kind; `lib set` and `lib prefer` correct
  and mark a row; `lib refresh` reads stock, price and lifecycle with their day; `lib link-lcsc` finds the
  LCSC number of rows that have none; `lib check` checks keys, symbols, footprints and cell types;
  `lib audit` compares a design with the database; `lib sync-dblib` brings the DbLib in line with the sheets.
- The database has one sheet per general kind of part (18 categories) with a standard set of columns; the
  two older sheets keep their own columns. Layout, columns and procedure: "Component database" in
  `04_TOOLS/hwdesign/README.md`.
- Writing the workbook needs `openpyxl`, the second and last exception to "standard library only". Every
  change is made on a snapshot, written beside the original, read back and compared cell by cell, and only
  then moved into place with a dated copy kept; a workbook that changed meanwhile or is open in another
  program is left alone.
- Recorded four rules the engineer stated on parts in the style profile: `PARTS.SOURCES` (LCSC, Mouser,
  DigiKey; LCSC first), `PARTS.STOCK_AND_PRICE` (high stock at LCSC, lower price, acceptable quality),
  `PARTS.LIBRARY` (his database library is the reference for all projects) and `PARTS.LIBRARY_GROWS` (it is
  developed during every design). The list of makers the tools rank by is a proposal until he gives his
  own as `PARTS.ACCEPTED_MAKERS`.
- Recorded three more rules he stated: the library is mandatory in every design (`PARTS.LIBRARY_MANDATORY`),
  footprints are kept in separate libraries by category (`PARTS.FOOTPRINT_LIBRARIES`), and symbol pins,
  footprints and pin functions are to be made sure of (`PARTS.MODEL_CORRECTNESS`). The database has a
  `Model_Check` column for the result, `lib add` finds the library file of a symbol or footprint by its
  name, and step 12 of the component selection skill says what is checked. His one large footprint
  library was divided into 19 by kind and every pair of symbol and footprint in the database was checked;
  see "Verification status" in `04_TOOLS/hwdesign/README.md`.
- The MCP server offers four more read-only tools: `library_models`, `library_search`, `library_check`,
  `library_audit`. Changes to the database are not offered over MCP.
- Updated `02_component_selection` and `10_design_from_memory`: every part is placed from the database, a
  part it lacks is added to it during the design, and a finished design is audited against it.
- Tried on the engineer's own library, which is private and not part of this repository; what was and was
  not verified is listed under "Verification status" in `04_TOOLS/hwdesign/README.md`. Observations on the
  bridge's database calls are in `04_TOOLS/eda-agent/README.md`.

## 0.3.0 - 2026-12-09
- Added the `hwdesign` design-memory tools under `04_TOOLS/` (Python standard library only, apart from `frames write`):
  offline readers for Altium `.PrjPcb`, `.SchDoc`, `.PcbDoc` and `.DbLib`; a private project corpus;
  mining of shared conventions with evidence, exceptions and open questions; a versioned style profile
  of the engineer's decisions; a style checker for projects; circuit patterns from past designs; a
  searchable index of the component library; a read-only MCP server.
- Added a catalogue of reusable function sheets (`sheets build`, `find`, `show`) and the reuse order
  it serves: a whole sheet, then the circuit around one part, then new drawing.
- Added a live link to a running Altium Designer through the `eda-agent` MCP server (`altium status`,
  `start`, `call`, `crosscheck`, `style-check`), with a standard-library MCP client, and an export of
  the profile as an eda-agent rules file (`style export`). Calls that edit the design, save every
  document or synthesise input are off unless asked for.
- Verified the live link with Altium Designer 26.7.1 and eda-agent 0.8.1 on a project outside the
  corpus: Altium and the file readers agree on all 116 components, 369 pin names and 330 board pins.
  No edit was made in that session.
- Exercised editing through the bridge on one new, private project (schematic and a two-layer board
  from an empty folder). The bridge's failures met on the way, one of which hung Altium, and the rules
  for agents that follow from them are recorded in `04_TOOLS/eda-agent/README.md`. The project itself
  is not part of this repository.
- Made the component-library reader safe for Altium: the workbook is read as a snapshot and never held
  open, the index reports when the workbook has changed since it was built, and a live call that would
  make Altium open a workbook another program holds is refused before it is sent. Microsoft's ACE
  driver cannot open a workbook any other process has open and reports it as a format error; inside
  Altium that stopped the bridge script once. Recorded in `04_TOOLS/eda-agent/README.md`.
- Added `01_CORE/style_profile.md`, generated from `01_CORE/style_profile.json`. Its first four rules are the
  engineer's own statements about schematic sheets: a frame round every section, the section title as on his
  reference sheet, the meaning of grey, blue and orange frames, and his personal template for every sheet.
  No mined convention is approved yet.
- Added `frames show`, `frames check` and `frames write`: read the blankets, block titles and notes of a
  sheet, check a sheet against the three frame rules, and write these objects into a closed `.SchDoc`,
  because the eda-agent bridge can create neither a Blanket nor a text frame without a border. The
  schematic reader now also reads the `Additional` stream, where Altium keeps blankets. Tried on one
  private sheet: Altium Designer 26.7.1 opened, printed and saved the 27 objects written. This is the
  only command of the package that writes into an Altium file.
- Added the skills `09_style_learning` and `10_design_from_memory`.
- Added 174 automated tests; 167 of them build synthetic files and need neither a real project nor Altium. Verified the readers on five real projects
  and, for one board, against Altium's own NC drill, pick-and-place and bill-of-materials exports.
- Added a privacy boundary: project data is written to `_private/`, which git ignores; native Altium
  files are ignored; the profile stores decisions and evidence counts only.
- Added a project-level `.mcp.json` for MCP clients that read one.
- Updated the entry points, universal instructions, engineer profile and contribution rules to use the tools.
- Added Behnam's initial cross-agent profile with explicit evidence and approval states.
- Added lightweight entry-point adapters for Codex/AGENTS-compatible clients, Claude, Gemini, and GitHub Copilot.
- Added a correction log and cross-agent consistency benchmark for measured, reviewable learning.

## 0.2.0 - 2026-11-18
- Added curated third-party hardware specialist skills with retained attribution and licenses.
- Added Altium live-session MCP adapter documentation and upstream autonomous design skill.
- Added engineer-specific style learning framework and approval model.
- Added standards applicability framework and templates.
- Added automotive and industrial hardware workflow foundations.
- Added multi-agent orchestration with independent review gates.
- Updated agent entry point and universal instructions.

## 0.1.0 - 2026-11-18
- Initial modular repository architecture.
- Portable AI entry point and universal instructions.
- Engineering evidence labels, source hierarchy, and task workflow.
- Eight lifecycle skill foundations.
- Initial templates and validation checklist.

## Unreleased — Lifecycle Skills v1
- Expanded all eight native lifecycle skill documents from brief checklists into structured engineering workflows.
- Added explicit required inputs, procedures, deliverables, quality gates, and agent safety constraints.
- Clarified evidence levels and prohibited unsupported claims about ERC/DRC, simulation, physical testing, certification, and production release.
- Added requirements traceability, verification record, and architecture decision record templates.
- Updated the skill index with lifecycle gates and maturity definitions.
- All lifecycle skills remain Draft pending review and validation against representative engineer-approved projects.
