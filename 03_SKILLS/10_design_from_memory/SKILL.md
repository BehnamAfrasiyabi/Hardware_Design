---
name: design-from-memory
description: Design or review an Altium schematic or PCB the way the engineer does, using the approved style profile, the circuit patterns of past designs and the engineer's own component library from the hwdesign tools. Use when creating, editing or reviewing a schematic or board for this engineer, or when choosing parts and support components.
---

# Designing From the Engineer's Design Memory
Status: Draft. The lookup and check tools are verified. Reading a live Altium session through the bridge is verified on one project. Drawing through the bridge was exercised on one private project (a schematic and a two-layer board), which is experience, not validation.

## Purpose
Produce designs that look and are built like the engineer's own, and prove it with a check, while keeping
engineering correctness above imitation. The design memory answers four questions before drawing:
what are the conventions, is there a finished sheet for this function, how was this part wired before,
and which parts are already in the library.

The engineer's component database is the reference library for every project (`PARTS.LIBRARY`): each
part of a design is placed from it. It grows with the design (`PARTS.LIBRARY_GROWS`): a part the design
needs and the database lacks is added to it first and placed from it then. Both are requirements of
every design, not options (`PARTS.LIBRARY_MANDATORY`), and so is being sure of each part's symbol,
footprint and pin functions before it is used (`PARTS.MODEL_CORRECTNESS`): read the row's `Model_Check`,
and do not place a part whose check is open or failed.

The surest way to design like the engineer is to draw as little as possible anew. Reuse goes from large
to small: a whole sheet the engineer already drew and built; failing that, the circuit around one part;
new drawing only where there is no precedent.

## Required inputs
Project requirements; `01_CORE/style_profile.md`; the private workspace with corpus, patterns, sheet
catalogue and parts index (built with `03_SKILLS/09_style_learning/SKILL.md`, then
`python 04_TOOLS/hwd.py sheets build`); a way to edit Altium (a live bridge such as
`04_TOOLS/eda-agent`, or the engineer drawing from your instructions).

## Procedure
1. **Load the conventions.** Read `01_CORE/style_profile.md` (or `python 04_TOOLS/hwd.py style show`).
   Approved rules are normative. If the profile has no approved rules, say that the style is not
   calibrated and work from the engineering defaults in `01_CORE/engineer_profile.md`.
2. **Plan the sheets** as the profile says: hierarchy, top sheet, sheet names, template per sheet size,
   how signals cross sheets.
3. **For each functional block, look for precedent, largest first.**
   - A whole sheet: `python 04_TOOLS/hwd.py sheets find <function or part>` then `sheets show <id>`.
     When one fits, reuse the file itself: it carries the engineer's page layout, symbols, parameters
     and net names, which no description reproduces. `sheets show` says how to bring it into the new
     project.
   - The circuit around one part: `patterns find <part or function>` then `patterns show <id>`.
   - Nothing found: say so. Draw it new, to the profile, and label the block as having no precedent.
   Prefer a part and a circuit the engineer has already built. Cite the sheet or pattern id you reused.
4. **Re-verify the reused circuit for the new conditions.** A pattern records what was built for another
   input voltage, load and environment. Recalculate the values against the manufacturer's datasheet
   following `03_SKILLS/03_circuit_design_calculations/SKILL.md`. Change what the new use requires and
   state each change with its reason. This applies to a reused sheet in full: it is a record, not a
   reference design.
5. **Take every part from the engineer's component database, and add what it lacks.**
   `python 04_TOOLS/hwd.py lib find --table <table> --value <value> --where Package=<package>`.
   The rows come in his order of choice: the part he marked as preferred, a part he used before, high
   stock at LCSC, the lower price (`PARTS.SOURCES`, `PARTS.STOCK_AND_PRICE`). Narrow the search to
   what the circuit needs first (tolerance, voltage, dielectric, package), then take the first row
   that meets it, and say why when you pass one over. A row without stock data was never read from
   LCSC: prefer one that was, or read it (`lib refresh --where PartNumber=<part>`).
   Use the `Library Ref` and `Footprint Ref` of the chosen row. A library row is a catalogue entry: confirm
   the exact part number, ratings and footprint against the datasheet
   (`03_SKILLS/02_component_selection/SKILL.md`).
   When the database has no suitable part, do not place one from another library and do not invent a
   part number. Find it (`lib search`), find its symbol and footprint (`lib models`), add it
   (`lib add`, first with `--dry-run`) and then place it from the database; steps 9 and 11 of the
   component selection skill give the procedure. Report every part added. If the library has no symbol
   or footprint for it, say so: drawing a library component is a task of its own.
   If a search warns that the database changed after it was indexed, run `lib index` again first.
6. **Draw to the profile.** Apply the approved conventions for sheet setup, power port styles, net
   naming, designator prefixes, component parameters, comment expressions and value notation. On the
   board, apply the approved rule values, width and via palettes for the board's layer count.
   With a live bridge, first read "Working through a live bridge" below.
   Place the blocks of a sheet so that each can take a frame of its own, with room for its title
   above the circuit and its notes beneath. When the circuit is drawn and saved, frame the blocks,
   title them and write their notes as `SCHEMATIC.BLOCK_FRAMES`, `SCHEMATIC.BLOCK_TITLE` and
   `SCHEMATIC.FRAME_COLOURS` say, with `python 04_TOOLS/hwd.py frames write`; the procedure is in
   `03_SKILLS/04_altium_schematic/SKILL.md`. Write as a description (blue) what the block does and
   how its values were chosen, and as a warning (orange) every limit a user must not exceed and
   every rule the PCB layout must keep; the board is then laid out against those orange notes.
7. **Check.** While drawing through a bridge, `python 04_TOOLS/hwd.py altium style-check` runs the rules
   that can be measured live, on the design as Altium holds it. It covers part of the profile only.
   Then save in Altium and run `python 04_TOOLS/hwd.py check "<project.PrjPcb>"`, which covers all of
   it, and `python 04_TOOLS/hwd.py frames check "<project.PrjPcb>"` for the frame rules. Fix each
   departure or justify it to the engineer; a justified exception is reported, not
   hidden. Use `--include-candidates` to also see departures from conventions that are mined but not
   yet decided; treat those as information, not errors.
   Then `python 04_TOOLS/hwd.py lib audit "<project.PrjPcb>"`: every part should come from the
   database library; a part LCSC has none of, or one whose lifecycle is not normal, is replaced by a
   stocked equivalent from the database or justified. The audit also gives the parts cost of one board.
8. **Run the electrical checks.** The style check says nothing about correctness. Compile, run ERC and
   DRC in Altium and review per `03_SKILLS/04_altium_schematic/SKILL.md` and
   `03_SKILLS/05_pcb_design/SKILL.md`. When fabrication files are written, read them back with
   `python 04_TOOLS/hwd.py fab review "<output folder>"` and dispose of each finding
   (`03_SKILLS/07_manufacturing_release/SKILL.md`, "Review of the fabrication files").
9. **Report.** List the sheets and patterns reused, the blocks drawn without precedent, the parts taken
   from the library, the parts added to the database for this design, the values changed and why, the
   style check result, the audit result, the ERC/DRC result, and what remains unverified.
   When the engineer accepts the design, `lib audit "<project.PrjPcb>" --count` counts it in
   `Used_In_Designs` of its parts, so that the next design finds them first.
10. **Feed corrections back.** When the engineer changes something, follow "Learning from a correction"
    in `03_SKILLS/09_style_learning/SKILL.md`.

## Working through a live bridge
The bridge acts inside the engineer's running Altium, next to their own open work. Read
`04_TOOLS/eda-agent/README.md` before the first call; its known issues were found the hard way.
1. `python 04_TOOLS/hwd.py altium status`: the bridge answers, which project is focused, which
   documents hold unsaved edits. If the engineer has unsaved work open, say so before doing anything.
2. Edit a new project or a copy made for the task, never the engineer's only copy, and not a project
   they have open for their own work unless they asked for exactly that.
3. Once per Altium or bridge version, and whenever results look odd: `altium crosscheck` on a saved
   project. It compares what Altium reports with what the file readers extract and shows whether the
   bridge can be trusted to describe the design.
4. Draw in small steps and read each step back from Altium before the next. A call that returns
   without error has not thereby done what was asked.
5. Save only the documents of the task, one by one. Never use a save-everything or detach call while
   the engineer has unsaved work anywhere.
6. Before a call that opens the component database, make sure nothing else has its workbook open.
7. If a call misbehaves (an error box, a document opened unasked, a stopped script), stop, restore
   what you can, check that the engineer's documents are unmodified, and report it plainly.

## Precedence
1. Datasheet limits, safety, applicable standards.
2. Requirements of the project in hand.
3. Approved rules of the style profile.
4. Sheets and patterns from past designs (a starting point, never an authority).
5. Mined candidates not yet approved (information only).

## Deliverables
The design or review; the list of reused sheets, patterns and library parts; the parts added to the
component database; recalculated values with sources; the style check report; the library audit;
ERC/DRC status; open items.

## Quality gate
No departure from an approved rule without a stated reason. No reused value without a check against the
datasheet for the new conditions. No part number that was not confirmed. No part placed from outside
the component database without the engineer's word. The style check, the library audit and the
electrical checks were actually run, on the saved files, and their real output is reported.

## Agent constraints
- Do not present a mined candidate, a pattern, a reused sheet or a library row as verified engineering
  data.
- Do not fill a gap in the profile with a guess about the engineer's taste. Ask, or propose and label it
  `PROPOSED`.
- `check` reads files on disk. Unsaved changes in Altium are not checked by it: save first, and say
  which revision was checked. `altium style-check` reads the design as Altium holds it but measures
  fewer rules; one does not replace the other.
- Patterns and sheets come from real projects and are private. Use them to design; do not paste them
  into tracked files, public issues or pull requests. A sheet reused from a project made for someone
  else may carry their names in its title block and parameters: clear those in the copy.
- Follow the write-safety rules of the Altium bridge in use: work on a copy or a checkpoint, and get
  approval before high-impact changes.
- Never keep the component database's workbook open in a script or an interpreter. Altium cannot
  connect to it while anything else holds it, and reports the failure as a format error.
- Change the component database only with the `lib` commands. They keep a dated copy, prove what they
  wrote and bring the DbLib and the index in line. `Preferred` is the engineer's mark, not yours.
