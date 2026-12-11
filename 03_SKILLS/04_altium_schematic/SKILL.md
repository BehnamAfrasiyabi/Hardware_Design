# Altium Schematic Design and Review
Status: Draft — expanded workflow; Altium version and engineer style profile must be project-confirmed.

## Purpose
Create a readable, electrically correct, maintainable Altium schematic that follows approved project conventions and is traceable to verified component data.

## Required inputs
Requirements and architecture baseline; circuit calculations; exact component MPNs; verified symbols/footprints; Altium Designer version; project templates/libraries; approved Engineer Style Profile; sheet/hierarchy conventions.

## Procedure
1. Inspect the project before editing: project files, document hierarchy, libraries, variants, parameters, compiler settings, design rules, existing conventions, and Altium version. Preserve a clean backup or work on a copy/branch.
2. Load the approved Engineer Style Profile. If no profile exists, infer only provisional conventions from multiple approved examples; label them provisional and do not claim they are the engineer's established style.
3. Plan sheets around functional boundaries and signal flow. Define sheet names, hierarchy, ports, power domains, and cross-sheet connectivity before drawing.
4. Verify every symbol against the exact component datasheet: designator, pin number, pin name, electrical type, hidden pins, no-connect pins, power pins, exposed pad, and package mapping. Record source and library revision.
5. Apply consistent designators, value/MPN parameters, net labels, power ports, sheet entries, connector naming, units, grid, fonts, wire junctions, and annotation policy from the style profile. Maintain readability; never sacrifice correctness for visual imitation.
6. Show functional grouping and signal direction clearly. Separate analog, digital, power, high-voltage, RF, and isolation domains where appropriate. Make power entry, protection, filtering, test access, programming/debug, boot/reset, and critical interfaces easy to review.
7. Frame every functional block and write its notes as the style profile says (`SCHEMATIC.BLOCK_FRAMES`, `SCHEMATIC.BLOCK_TITLE`, `SCHEMATIC.FRAME_COLOURS`); see "Block frames, titles and notes" below. Leave room for the title above each circuit and for notes beneath it when placing the parts.
8. Add component parameters required for BOM and procurement: manufacturer, exact MPN, description, value, tolerance/rating where relevant, lifecycle/source metadata according to project policy.
9. Cross-check power pins, decoupling, pull-ups/pull-downs, strap states, unused pins, connectors, net names, and pin swaps. Confirm no hidden power pin or global net creates unintended connectivity.
10. Compile and run ERC using the actual Altium project and configured rules. Review every error and warning; fix real issues and document justified exceptions with rationale and owner.
11. Independently inspect critical nets and pin mapping against datasheets. Where available, compare generated netlist against intended connectivity and prior approved design.
12. Save, reopen, and confirm the project compiles without missing libraries or broken references. Record tool version, actions actually performed, and files changed.

## Block frames, titles and notes
What the engineer decided (style profile) and what his sheets show:

- One Blanket (red dashed frame) round each functional block; neighbouring blankets 100 mil apart; a sub-block may have its own blanket inside a larger one.
- The block title at the top-left inside the blanket: Arial 12 in a hollow light-grey box (RGB 198,195,198, line width Medium, 350 mil high), 100 mil in from the left edge and 150 mil below the top edge. Title Case, as on his newer sheets (`PROPOSED`: older blocks are upper-case).
- The colour of a frame says what its text is: grey = name of the block, blue (RGB 74,134,232) = description, orange (RGB 255,153,0) = warning or a rule the PCB layout must respect. Put each fact in the frame of its kind; do not mix a layout rule into a description.
- `PROPOSED`, not yet confirmed by the engineer: notes are Arial 10, black text, Medium border, text margin 20 mil; a short key fact (two lines) stands beside the title, longer notes stand under the circuit of their block; red, yellow and green frames found on older sheets have no agreed meaning.

How to draw them:

1. The eda-agent bridge cannot create a Blanket or a text frame without a border and cannot set a text margin. Describe the blocks and notes in a plan (JSON) and write them with `python 04_TOOLS/hwd.py frames write <sheet.SchDoc> --plan <plan.json>` while the sheet is saved and closed in Altium (`--dry-run` first). The tool sizes every title box and note from the text, refuses a plan with overlaps, keeps a copy of the file, and reads the result back.
2. Open the sheet in Altium, compile, and confirm that the netlist and the ERC result are what they were before: frames must not change connectivity.
3. Look at Altium's own print of the sheet (PDF): no note wrapped or clipped, no frame over a part, a wire or a label. Then save the sheet in Altium.
4. `python 04_TOOLS/hwd.py frames check <sheet.SchDoc>` must report no violation: every part inside a blanket, every blanket with its grey title at the top-left.

## With the tools of this repository
The sheet is data first; the drawing follows it. Module `hwdesign/schematic` (see `04_TOOLS/hwdesign/README.md`, "Schematic kit").

1. Read the symbols: `hwd lib pins <library.SchLib> <symbol>` prints where each pin ends. `Catalog.load(workbook, libraries=[...], kinds={...})` gives every row of the database library its symbol geometry.
2. Write one function per sheet that builds a `Plan`: parts placed on the 100 mil grid (`add`, or `add_at` to put a pin on a point), wires from pin to pin (`"U1.VIN"`), rails, grounds, labels, sheet ports, No-ERC marks, frames and notes. Write down the net list the sheet must make (`expect`), from the calculations and the data sheets, not from the drawing.
3. `Plan.check()` after every change (milliseconds): the geometry against `expect`, shorts between names, open pins, wires off the grid or outside the sheet. `check_all(plans)` for the whole design; `save_planned(plans, planned.json)` writes the list of the project.
4. Draw only a plan without problems: `draw.draw_sheet(plan, call, save, sheet_path, dblib_path)` places the parts, reads the saved sheet back (`check_parts`), wires it and reads it back again (`check_netlist`). It stops at the first difference.
5. After every sheet and at the end: `hwd netlist compare planned.json <project.PrjPcb>` shows no difference; then ERC in Altium. A later change of a sheet is made in the plan first, then on the sheet, and compared again.

## Deliverables
Native project/schematic files; sheet hierarchy map; component/library provenance; pin-map checklist; BOM parameter check; ERC report and exception register; change summary; unresolved issues.

## Quality gate
No unverified pin mapping, unintended floating/shorted net, unexplained ERC finding, broken library link, or missing critical component parameter. Schematic is readable at normal review scale and matches approved conventions where evidence exists. Every block is framed and titled as the style profile says (`frames check` reports no violation), and no note is wrapped or clipped on Altium's print of the sheet.

## Agent constraints
Do not claim ERC, compile, or netlist checks ran unless the tool executed them. Do not overwrite the only source copy. Do not silently alter connectivity or component MPNs. If Altium automation is experimental, use a disposable copy and read-only inspection first; preserve logs and rollback path.
