# Manufacturing Preparation and Release
Status: Draft — expanded controlled-release workflow.

## Purpose
Produce a complete, internally consistent, revision-controlled package that a fabricator and assembler can build without relying on undocumented assumptions.

The engineer makes the outputs of his projects himself (`01_CORE/design_process.md`, "Outputs are the engineer's"). An agent uses this skill only for an output he has asked for in that project, and then for that output alone. It says how each is made and checked; it is not a list of what a project must have.

## Required inputs
Approved Altium project baseline; approved BOM and alternates; fabricator/assembler capability data; board stackup; assembly variants; test/calibration requirements; change and approval records.

## Procedure
1. Confirm release authority and freeze the exact source revision. Record project commit/revision, CAD version, libraries, variants, and release date. Work from a clean release copy.
2. Generate fabrication outputs: Gerber X2 or agreed native data, NC drill, board outline, stackup, impedance/coupon requirements, fabrication drawing, notes, and controlled layer mapping.
3. Generate assembly outputs: BOM with exact MPNs and approved alternates, pick-and-place/centroid, assembly drawings, polarity/orientation, paste layers, stencil notes, variants, and special process notes.
4. Generate test and programming data: programming images/configuration, calibration instructions, production test procedure, fixture/interface requirements, acceptance limits, and traceability fields.
5. Perform DFM/DFA review against the selected supplier's actual capabilities: minimum trace/space, drill and annular ring, copper balance, solder mask, paste, panelization, fiducials, tooling, edge plating, controlled impedance, surface finish, and assembly tolerances.
6. Reconcile BOM with schematic and PCB: every fitted designator has a BOM entry; DNP items are explicit; MPN/package/value/footprint match; alternates are approved and mapped; lifecycle/procurement concerns are visible.
7. Inspect generated plots and 3D/assembly outputs independently. Check board outline, drill registration, layer polarity, solder mask openings, silkscreen, polarity, connector orientation, and revision consistency. Review the files themselves, not the design: run `python 04_TOOLS/hwd.py fab review <output folder>` after every export and dispose of each finding (see "Review of the fabrication files").
8. Verify outputs were generated from the frozen source, not a stale intermediate. Reopen source and output package where possible; compare hashes/manifests and inspect critical layers.
9. Create a release manifest with file names, revision, generation tool/version, timestamps, checksums, approvals, deviations, and known limitations.
10. Archive source snapshot, release package, reports, supplier correspondence, and approval record. Any subsequent change creates a new revision and requires impact analysis/re-release.

## Review of the fabrication files
A clean DRC says the design obeys its rules. It does not say what was plotted. Check these on the Gerber and drill files, with `fab review` and by looking at pictures of the layers:
- **Outline file holds the outline only.** Closed contours for the board and each cut-out, nothing filled. A keep-out region inside a footprint (antenna keep-out of a radio module, for example) that sits on the layer plotted as outline arrives at the factory as a filled shape that can be milled out. Keep such keep-outs on the copper layers they concern (layer-specific keep-outs are not plotted), and send one outline file, not two.
- **Every plated hole has copper round it on every layer.** Pads with a per-layer stack can have a smaller land on one side than the DRC view suggests. State the smallest annular ring per hole size and layer.
- **No solder paste over or against a hole.** Paste windows on an exposed pad are laid out round its vias, not across them.
- **No via hole inside or against the mask opening of a soldered pad** unless the hole is small enough not to take the solder (the usual figure is 0.3 mm or less) or is covered by its own island of solder mask. Where the fabricator's smallest hole is larger, cover the vias of an exposed pad with a mask island and solder the pad on what remains; a via beside a pad needs a web of mask between pad opening and hole.
- **Fiducials are bare.** Copper dot, mask opening about twice its diameter, no other copper inside that opening and no paste. Check the assembler's distance from the board edge.
- **No paste where no part is soldered**: test points, fiducials, mounting pads.
- **Pours connect as intended.** Thermal reliefs on soldered pads; stitching and thermal vias solid in the pour. In Altium the first matching polygon-connect rule by priority wins: after rules are edited, look at a via in the plot.
- **Variants reach the outputs.** Read the bill of materials and the pick-and-place file and look for a part that should be absent. In a hierarchical Altium project a variation is keyed by the full path of unique ids (sheet symbol and part); an entry written with the part's id alone is ignored without a message.
- **Assembly lists agree.** Same designators in BOM and pick-and-place; positions taken at the centre of the pads, not at a footprint origin that lies elsewhere; rotations confirmed in the assembler's own preview.

## Design document
When a design document or data sheet belongs to the release, build it from the release and by script, so that it can be built again after every change:
- Pictures of the board are drawn from the fabrication files (copper, mask openings, silkscreen, holes), not from the editor: they show what will be made and are a second look at the files.
- Schematic sheets go in as vector pages of the CAD program's own PDF, not as pictures: they stay sharp and their text can be searched.
- Connector tables, pin maps and test-point tables are compared with the netlist of the released board before the document is issued; component references in the text are checked the same way.
- Every claim about a device (a command, a limit, a rating) is read in its data sheet again when the document is written; what was true of a sister part is the usual source of a wrong sentence.
- State on the first page what kind of evidence the document rests on (rule check, review of files, simulation, calculation, measurement) and what has not been measured.

## Deliverables
Fabrication package; assembly package; BOM and approved alternate list; drawings; programming/calibration/test package; DFM/DFA disposition; release manifest and checksums; approval/change records; design document where required.

## Quality gate
All files map to one approved source revision. BOM and designators reconcile. Supplier capabilities are confirmed. No critical DFM/DFA issue remains unresolved. Output plots and manifest are checked. Required approvals are recorded.

## Agent constraints
Do not place fabrication/assembly orders, publish production files, or declare production release without explicit authorization. Never invent supplier acceptance or qualification. Do not silently substitute parts or change revision after release freeze.
