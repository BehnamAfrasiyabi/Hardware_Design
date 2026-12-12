# Senior Review of a Finished Design
Status: Draft — first version, drawn from one board that was reviewed after it had passed every rule check.

## Purpose
Find the faults of a design before the engineer or the factory does. The designer reviews his own work in the role of a senior reviewer who did not make it and expects it to be wrong somewhere. A rule check answers "does it break a rule"; this review answers "would I sign it": electrical sense, layout, mechanics, assembly, and whether the parts of the design still agree with each other.

On the first board reviewed this way, which had no rule violation left, the measured part alone found right-angle corners, a track of zero length and other stray pieces, segments off the 45-degree grid, thin necks on a supply net, two parts without a height and, in a replay of an earlier state, three pin names printed at the wrong pins.

## Required inputs
The design brief with its limits; the saved schematic sheets and board; the fabrication files if they exist; the enclosure model or drawing; data sheets of the main parts; the notes written on the sheets for the layout.

## Procedure
1. **Change role.** Work from the saved files, not from memory of how they were made. Every finding gets a line in the review record (step 8) the moment it is seen.
2. **Measure the board.** `hwd review board <PcbDoc> --brief <brief>`. Read every group, not the count. "To correct" are breaches of the brief's limits: vias at pads, small holes, narrow tracks, clearance, tracks between pads, tracks that meet a pad off its middle, gaps between parts, parts at the edge, text on pads, on text or on the outline of a part, pin names at the wrong net, parts over height, copper under a screw head. "To look at" are judgments: corners, stray and off-angle segments, small sideways steps of a track (each one that stays has a reason: a pin pitch, a clearance), entries off the middle of large pads, designators that read as a neighbour's, supply segments narrower than their current asks (a net is checked with one current: a branch to a small load is narrow by right), missing 3D bodies. The notes show the tightest gaps, the parts nearest the edge, the tallest parts and the parts without a height: a part without a height is not checked against the enclosure at all.
3. **Measure the rest.** The CAD program's rule checks with their real rule set, on the saved file; `hwd fab review <folder>` when fabrication files exist; `hwd check <project>` and `hwd frames check <sheet>` for the engineer's conventions; `hwd lib audit <project>` for the parts; `hwd review footprints <PcbDoc> --libraries <folder>` for parts that differ from the footprint of their library or carry a height the library does not give; the transfer from schematic to board, which must show no difference.
4. **Read the schematic, sheet by sheet**, with the data sheet open for each main part:
   - supplies: every rail from source to load, with protection, fuses, the voltage each part sees in the worst case against its rating, what happens while a source rises, falls or is absent;
   - every integrated circuit: all supply pins fed and decoupled as its data sheet asks, strap and mode pins at a defined level in every state, reset, unused pins as the data sheet says;
   - every interface: levels on both sides, pull-ups once and of a sensible value, series resistors and ESD parts where a line leaves the board;
   - every connector: pin order against the cable or the mating part, polarity, what a plug in the wrong place does;
   - analog paths: range at the pin against the range of the source, loading, filter corner;
   - programming, debugging and test access; variants: what is fitted in which, and that an unfitted part leaves no net floating;
   - parts: full part number, stock, package as drawn; notes for the layout that the layout must then show.
5. **Look at the board, area by area.** Make pictures of both copper layers with the silkscreen, one functional area per picture at a scale where a 0.25 mm track is clearly seen, and look at each one asking:
   - does the placement follow the signal and the current: source, converter, load; connector, protection, circuit;
   - switching converters: the hot loop small and on one side, the feedback node short and away from the inductor;
   - decoupling: each capacitor at its pin, the via after the capacitor, not before it;
   - ground: an unbroken return under every fast or sensitive track; no slot cut by a row of vias or tracks; pours connected, no orphan copper;
   - antenna and radio: keep-out respected on every layer, feed short, matching parts in line;
   - heat: parts that dissipate have copper and are not beside parts that drift;
   - tracks: parallel runs tidy, no needless detour or layer change, no acute angle, entries into pads straight;
   - assembly: polarised parts turned the same way where possible, marks visible beside the mounted part, room for a soldering iron at hand-soldered parts and for a probe at test points;
   - silkscreen: every text readable in the direction of the others, none under a part, a title at every connector, the name of the board and its version.
6. **Check the mechanics** against the enclosure and the brief:
   - outline, cut-outs and mounting holes against the drawing, hole by hole; the head of every screw and its washer free of copper and parts;
   - height, part by part in every height zone, with the tallest parts and the parts without a height from step 2;
   - every connector: at the edge it belongs to, facing out, reachable with the lid on, room for the plug, the latch and the bend of the cable;
   - parts that a hand or a cable touches: switches, battery, card slots, antenna; what is strapped or glued and where the strap runs;
   - when a 3D model of the enclosure exists, put the board's model into it and look for contact.
7. **Check that the parts of the design agree**: every decision of the brief with what was built; every layout note on a sheet with the board; every pin name on the silkscreen with the netlist (measured in step 2) and with the mating part; the bill of materials with the variants; the document, if there is one, with the final files.
8. **Close the findings.** One line each: where, what, how serious, what was done: corrected, accepted with the reason, or put to the engineer. Correct, then run steps 2 and 3 again on the saved result: a correction is a change like any other. The review is finished when nothing is left to correct and the record says why each accepted finding stays.

## Deliverables
The review record (the template `05_TEMPLATES/design_review_template.md` serves); the output of the measured reviews on the final files; the pictures that were looked at; the list of points put to the engineer.

## Quality gate
No finding "to correct" is open. Every accepted finding has a reason a second reviewer would accept. The measured reviews were run on the files as they were saved last. Board and schematic are in sync.

## Agent constraints
A review that finds nothing on a first pass is to be doubted, not reported. Do not review from the plan or from memory: only saved files and pictures count. Do not lower a limit to clear a finding; limits belong to the brief and to the engineer. Say what was not reviewed (no enclosure model, no data sheet, a part without a height) instead of passing over it. A measured check that cannot see something (current of a single branch, the meaning of a mark, heat) is named as such in the record.
