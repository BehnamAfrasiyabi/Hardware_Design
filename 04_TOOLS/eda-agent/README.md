# Altium AI Tool Adapter: eda-agent

Upstream: https://github.com/salitronic/eda-agent
License: Apache-2.0. The upstream license is retained here.

## Purpose
Provide a practical bridge between an AI assistant and a running Altium Designer session. Upstream documents live schematic, PCB, library, project, audit, BOM, netlist, and manufacturing workflows through MCP.

## Where the bridge is kept, and how it is installed
eda-agent is third-party software (Apache-2.0) with its own repository. It is not part of this repository: its source lives beside these notes, in `04_TOOLS/eda-agent/source/`, on the machine that uses it, and git ignores that folder.

- The notes and traps below were written against **eda-agent 0.8.1, commit `a932ec3`**. Tool names and arguments change between versions: a newer version must be tried on a copy of a project before these notes are trusted for it.
- Install (Windows, Python 3.11, beside these notes):
  1. `git clone https://github.com/salitronic/eda-agent 04_TOOLS/eda-agent/source`, then `git -C 04_TOOLS/eda-agent/source checkout a932ec3`
  2. `py -3.11 -m pip install -e 04_TOOLS/eda-agent/source` (this puts `eda-agent.exe` into the Scripts folder of that Python)
  3. In Altium the bridge runs as a script that eda-agent places in the user's own folder (`%USERPROFILE%\EDA Agent`); `eda-agent relaunch` asks the running Altium to start it.
- `hwdesign` finds the bridge as `eda-agent` on the path, or by the command in the environment variable `HWD_EDA_AGENT`.
- The source folder may be moved: run step 2 again from its new place (the installation points at the folder), and nothing else changes.

## Important status
The upstream README explicitly labels the project experimental and warns that some tools may crash the Altium DelphiScript engine. This repository does not certify its safety or reliability.

## Controlled evaluation protocol
1. Use a disposable copy of a project, never the sole source of a production design.
2. Record Altium version, agent version/commit, Windows/Python environment, MCP client, and enabled tool permissions.
3. Start with read-only inspection: project summary, sheets, components, nets, BOM, design rules, and reports.
4. Compare extracted connectivity and component data with Altium's own compiled project/netlist.
5. Test writes only on a throwaway project; make a checkpoint and inspect every change in Altium.
6. Run native ERC/DRC and independent connectivity audits after edits.
7. Test save/reopen and recovery from interrupted operations.
8. Maintain a compatibility matrix and known-issues list.

## Permission policy
Default to read-only. Enable write operations only for an explicitly scoped task, after backup/checkpoint, with human approval before high-impact mutations. Never allow unattended deletion, library replacement, project conversion, release export, or fabrication ordering.

## Division of work with `hwdesign`
eda-agent is the hands: it reads and edits the design inside a running Altium. `hwdesign` (`../hwdesign/README.md`) is the memory and the second opinion: the approved style rules, the circuits and sheets of past designs, the component library index, and checks that do not depend on the bridge. An agent drawing in Altium is given eda-agent's own MCP server; `python 04_TOOLS/hwd.py altium …` is the guarded way to reach the same bridge for status, cross-checks and single calls.

## Observed with this repository's tools
Environment: Windows 10, Altium Designer 26.7.1, eda-agent 0.8.1 with bridge script 2026.10.30.7, installed under Python 3.11 and driven over MCP by `hwd altium`. Five sessions (a read-only one on an existing project, a new board built from nothing, block frames, the component database, and a second board taken to its fabrication files): data points, not a qualification.

| Check | Result |
|---|---|
| Bridge answers and versions match (`app_ping`) | passed |
| Components, pin names and compiled netlist against the offline readers (`hwd altium crosscheck`) | full agreement: 116 components, 369 pin names, 330 pins on the board |
| Company-rules check fed with the exported style rules (`hwd altium style-check`) | ran; 12 of 85 mined candidates can be measured this way |
| Database library: declared tables and one record (`lib_dblib_info`, `lib_dblib_get_record`) | passed once the workbook was free; the record equals the offline index |
| Database library of 18 tables written by `hwd lib` (fourth session): tables and columns, and rows by key from an older and a new table (`lib_dblib_info`, `lib_dblib_get_record` with `key_field`) | passed: every table connected and listed its columns; a row added by `hwd lib add` a minute earlier was found by its key with its symbol and footprint; cells written by `hwd lib refresh` came back as written |
| Installed libraries moved to another folder (`lib_get_installed_libraries` with `with_counts=false`, `lib_uninstall_library`, `lib_install_library`) | passed for 27 schematic libraries and one PCB library; the list read back afterwards named the new paths |
| Any edit, import, annotation or save | run in a second session: one new project built from nothing (one A3 sheet, a two-layer board with 39 parts, placement, routing, pours, silkscreen, rules); ERC and DRC clean, board netlist equal to the schematic's by three independent reads |

### Known issues
- **A call catalogued as read-only stopped the script engine.** `lib_dblib_info` on an Excel-based DbLib raised `External table is not in the expected format` inside Altium and halted the script with an error box, although the script wraps the connection in `Try … Except`. The workbook was sound. Microsoft's ACE driver cannot open a workbook that any other process has open, and the only holder found afterwards was a diagnostic reader the agent itself had left unclosed in a long-running interpreter; with that closed, the same call connected normally. eda-agent restarted its loop unaided in about 47 s and left `Library.pas` open in a tab. `hwd altium call` now refuses such a call before sending it and names the program that holds the workbook.
- **`lib_get_installed_libraries` opens every installed library** to count its parts unless `with_counts=false` is passed.
- **`lib_dblib_search` did not answer within 240 s** on a workbook of 27 000 rows in 18 tables, searched without naming a table. It reads and compares the rows inside Altium. The bridge answered other calls afterwards. Search the database offline (`hwd lib find`), and use `lib_dblib_get_record` with the key for the one row to place.
- **`lib_dblib_info` with its fields took 110 s** on that workbook: it connects once per table, the switched-off `_xlnm#_FilterDatabase` twins included. Pass `with_fields=false` when the columns are not needed.
- **`app_save_all` and `app_detach` save every modified document**, including the person's unsaved work in other projects. Ending a session needs neither: close the MCP client and the loop in Altium stops by itself after ten minutes without one.
- **The loop stops after ten minutes without a client.** `eda-agent relaunch`, or `hwd altium start`, starts it again in the running Altium.
- The installed copy was several hundred commits behind upstream. Repeat the checks above after an update.

Found while building a board (second session). Each cost time; the first one cost the person a restart of Altium.
- **`pcb_set_text_visibility` with a `filter` can hang Altium.** With four names it changed three and skipped one; with one name it never returned: Altium sat at one full core for over twenty minutes and had to be killed. The script's loop advances its iterator and then calls `Continue` inside a `Try` block, which the interpreter does not treat as Delphi does. Without `filter` the call is safe. Do not pass `filter`.
- **Deleted schematic wires stay in the compiler's model until the sheet is closed and reopened.** After `obj_delete` on wires and new wires in their place, two nets were reported as one, and a forced recompile did not help. Save, `app_close_document`, reopen, then compile: the netlist was right again. The same holds for "floating power object" errors after a redraw.
- **Board connectivity is stale after pad nets are changed by script.** `pcb_get_unrouted_nets` reported nothing unrouted on a board with no ground copper, and the DRC then listed opens between pads of different nets. Save, close and reopen the board before trusting either.
- **`pcb_build_from_project` also creates a net for every unconnected pin** (`NetSCR1_1` …), which Altium's own update never does. `pcb_delete_net(force=True)` then leaves the pads pointing at nets that no longer exist; clear them with `obj_modify` (`ePadObject`, `Net=`).
- **Copper drawn inside a footprint has no net.** A solder-jumper footprint made of tracks and arcs gave 36 short-circuit and clearance violations until both the tracks (`eTrackObject`) and the arcs (`eArcObject`) were put on their pad's net with `obj_modify`.
- **`pcb_set_rule_properties(relief_angle=45)` writes a value Altium shows as "Polygon"**; after a reload the rule's descriptor could not be read at all and the rule had to be deleted and made again. A rule made by script can also change places in the priority order on reload: give rules that must not overlap exclusive scopes (`IsVia` / `Not IsVia`) instead of relying on priority.
- **`obj_modify` cannot turn board text** (`Rotation` is refused for `eTextObject`). `pcb_resize_designators` sets designators to 0° or 90° by the part's shape; positions can be written afterwards as `X`/`Y`.
- **There is no call that sets the board origin**, and Altium's own command is interactive.
- **`pcb_render_png` draws only the middle of the board** (82 % to 94 % of it, depending on the Altium window, whatever the zoom) and draws the top side for `side="bottom"`. `pcb_render_svg` draws a pour as one filled outline. For a whole-board picture run an OutJob: "Assembly Drawings" and "PCB 3D Print" from the person's own OutJob both printed to PDF without a dialog.
- **`proj_export_image(format="pdf")` opens the print preview dialog** on AD 26.7 and blocks the bridge until it is closed.
- **`sch_place_text_frame` always draws a border**, and `obj_modify` cannot remove it. `pcb_place_components` wants the layer as `TopLayer`, not `top`.
- **`lib_dblib_info` names the first column as the key**; the key that places a part is the one the DbLib declares (here `PartNumber`). Pass `key_field="PartNumber"` to `lib_dblib_get_record` for a table whose first column is another one.
- **`app_ping` can take more than a minute** although the bridge answers other calls at once; use a plain read to test the link. `pcb_layout_audit` did not answer within 170 s on a 39-part board.

Found while framing the blocks of a sheet (third session).
- **No call creates a Blanket.** `obj_create` and `obj_query` do not know the object, and `sch_add_directive` places parameter sets only. A Blanket is a record of the `Additional` stream of the `.SchDoc`, not of `FileHeader`.
- **A text frame can be given a border colour and a line width, nothing else of its look.** `obj_modify` on `eTextFrame` writes `Color`, `LineWidth`, `IsSolid`, the corners, `Alignment` and `Text`; it cannot write `ShowBorder`, `TextColor`, `FontID` or the text margin. A frame without a border (the engineer's block title) and a frame with room between border and text cannot be made through the bridge.
- **What to do instead:** `hwd frames write` appends blankets, title boxes, titles and notes to the saved and closed sheet as records; see `../hwdesign/README.md`. On Altium Designer 26.7.1 the sheet then opened, printed and saved with all of them.
- **Altium drops a font from the sheet's font table when its last user is deleted, and renumbers the others at the next save.** Read font ids from the file as saved, never from an earlier read.
- **`obj_query` on `eRectangle` and `eLabel` also returns the graphics inside symbols and the template's title block.** Filter by exact text or place before `obj_delete` or `obj_modify`.
- **`app_list_documents` kept two OutJobs listed as loaded after their files had been deleted** from disk. Close a document in Altium (`app_close_document`) before deleting its file.

Found while finishing a board for fabrication (fifth session: silkscreen, rules, variants, outputs, library footprints).
- **`pcb_set_rule_properties(relief_angle=…)` writes the number into an enumerated field.** Altium knows 0 (45°) and 1 (90°). With 45 or 90 the rule loses its descriptor, and a board that holds such a rule cannot be saved: Altium's save stops while writing the rules and leaves a truncated file, without a message, and `app_save_document` still answers that it saved. Send 0 or 1; after any rule edit read every rule's descriptor (`pcb_get_design_rules`) and treat an empty one as a broken board.
- **`app_save_document` is not proof of a save.** Save a board with Altium's own command (`app_menu`, `how="run"`, `File|Save`) on the focused document, then read the file back: every stream there and none empty. Keep a dated copy of each save that passes.
- **Rule priority cannot be set, but a new rule takes priority 1.** To put a rule above another of its kind, delete and create them in reverse order of priority, then read the order back. A general polygon-connect rule that had been recreated sat above the rule for vias, and every stitching via got thermal spokes until this was done.
- **A filter cannot tell two identical primitives apart.** Regions have no `X`/`Y`, so two equal regions of one footprint answer to the same filter. `pcb_delete_object` takes a position and a layer instead, and also deletes a primitive that belongs to a component. `obj_modify` can move a keep-out region to another layer (`Layer=TopLayer`); the keep-out stays one.
- **`pcb_place_region` draws on `TopPaste` and `TopSolder` too**, and takes a `name` to find the region again. A mask opening with an island comes out of the Gerber export as a dark region followed by a clear (`%LPC`) one.
- **Pad paste: `PasteMaskEnabled=false` holds only together with `PasteMaskExpansionMode=2`** (manual). The paste expansion itself cannot be written through `obj_modify`; a paste rule or `PasteMaskPercent` can.
- **`proj_set_component_variation` writes the part's own unique id.** In a hierarchical project Altium keys a variation by the whole path (`\SHEETSYMBOL\PART`, the `SourceUniqueId` of the board component). With the short id the variant is listed and selectable, and every output still contains the part. Correct the `Variation…` lines of the `.PrjPcb` with the project closed (`proj_close` with `save=False`, edit, `proj_open`), then read a pick-and-place file to see the part gone.
- **`proj_export_jlc_assembly` does not know variants**, lists fiducials and test points as parts, and gives footprint origins as positions (for a footprint whose origin is not the centre of its pads the position is off). It needs `lcsc_parameter` when the parameter is not one of the names it tries. Altium's own pick-and-place output from an OutJob has the variant and the centres.
- **`proj_run_outjob` can say that nothing was written when everything was.** An OutJob copied from another project keeps that project's name as base path; Altium writes to the open project's output folder all the same, and the tool looks in the folder that does not exist. Look at the output folder. An OutJob opens what it wrote when it is set to: a workbook in Excel, a PDF in its reader, and for a file type without a program a Windows "Open with" window that waits. Printing a Draftsman document updates it and leaves it modified.
- **`pcb_set_text_visibility` hung Altium again**, this time without the cause being clear; treat the call as unusable. A designator that must not print can be moved to a mechanical layer with `obj_modify` (`Layer=Mechanical7`).
- **Replacing a library footprint worked this way:** `lib_save_footprint_library` writes one footprint to a small library of its own, that file is edited, `lib_copy_footprint(overwrite=True)` puts it back, and `File|Save` on the focused library writes it (read the file back: same list of footprints as before). The pad-creating calls (`lib_add_footprint_pads`, `lib_create_standard_footprint`) stopped the script engine in an earlier session and were not used.
- **The list of valid property names in an `obj_query` error is cut short.** Try the name; an unknown one is refused before anything is sent.
- **The rotation of a designator is not written.** `obj_modify` on the designator text of a board part sets X and Y and reports that a property was not written; the text keeps its angle and now stands at the anchor meant for the other angle. Plan designators with the angle they have, or change the angle in the saved file and set X and Y again afterwards.
- **Altium re-segments a net after it was edited.** After tracks and vias of the ground net were deleted and placed in one corner of a board, ground tracks elsewhere had been split at their junctions, collinear pieces had been joined and six pieces of 0.0001 mil were left behind. The copper was the same. A comparison of the board with its plan by the list of segments reports dozens of differences where a comparison of the copper as shapes reports none.
- **`pcb_delete_object` takes the object nearest to a point.** At a junction several tracks are equally near. Give a point on the wanted track that is away from every other track and read `others_as_close` in the reply; remove degenerate pieces with `obj_delete` and a filter of their exact end points, tried first with `obj_query` (one match).
- **`proj_run_outjob` can answer "nothing was written" although the files are there**: it looks in the release folder named in the OutJob, which need not be the folder Altium writes to. Look at the modification times in the output folder. A publish (PDF) container asks before it overwrites its file: move the old file away first. The run opens what it wrote (spreadsheet, PDF viewer, a drawing document that is then marked as changed): close these again and discard the change.
- **The change list of a transfer (ECO) can be read although its grid has no window text.** The dialog `Engineering Change Order` holds one `TdxTreeList` child: `WM_VSCROLL` messages sent to it (top, page down) scroll the list, `app_screenshot` of the dialog shows each page, and the green ticks and red crosses of the Check and Done columns can be counted by colour. When nothing differs Altium opens no change order at all but a message `Comparator Results (No Differences)`: call the menu with an empty `expect_dialog` and read `app_list_open_dialogs`. `proj_get_differences` compares components only; pins, parameters and classes are not in its answer.
- **What filled that list on a board whose DRC was clean**: parameters changed on the sheets after the last transfer (one line per component), parts placed by script that were in no component class, and seven net classes made on the board with `pcb_create_net_class`, offered for removal every time. Executing the list settles the first two. For the classes the width rules were given the net names as scope (`pcb_set_rule_properties`, `scope1`), checked with `pcb_check_rule_scope`, and the classes were let go.
- **Changing the scope of a rule moves it to priority 1.** After several rules were changed their order had turned round. Read the priorities back and make sure the general rule of the kind is still the last one.
- **A text frame of a sheet reads back with CR LF between its lines** (`obj_query`, `eTextFrame`); the file holds `~1`. A note was changed in the closed file, found by its UniqueId, and the sheet opened again.
- **Helpers that live only in the interpreter are lost with it.** Closing what an OutJob opens was rebuilt from a table of the processes taken before the run: only viewers that are new since then are closed, never a program the person already had open.

### Rules for agents that follow from this
- "Read-only" in the tool catalogue means the design is not edited. It does not mean the call cannot open documents or libraries, or raise an error box in the person's Altium. Prefer a disposable copy even for inspection; when a call misbehaves, say so and say what was restored.
- Before a call that opens a database library, make sure nothing else has its workbook open: not Excel, not a script, not a reader object kept alive in a long-running interpreter.
- Keep synthesised keyboard and mouse input off while the person is at the machine (`EDA_AGENT_UI_AUTOMATION=0`, which `hwd altium` sets unless `--allow-ui` is given).
- Never call `app_save_all` or `app_detach` while the person has unsaved work.
- After changing nets or wires by script, reopen the document before reading a netlist, an ERC or a DRC, and say that you did.
- Save the document before any call you have not used before; a hang costs everything since the last save.
- **`pcb_place_vias` takes the net as `net`, `pcb_place_tracks` as `net_name`.** A via row with `net_name` is placed without a net and the reply says nothing; the rule check then reports the via as a short. `hwdesign.live_safe.place_copper` refuses such a row and counts what was placed.
- **`pcb_unroute(nets=[…])` takes up one net's tracks and vias and nothing else.** With a plan of the net as data (`layout.plan`), taking a net up and placing it anew is safer than picking single segments; `pcb_delete_object` at a point away from every junction (reply `others_as_close: 0`) removes one segment.
- **A designator turns with its part.** After `pcb_move_components` with a new rotation the designator has the part's new angle, and the bridge cannot turn it back: plan the designators of turned parts with the angle they have after the move.
- **A menu is pressed only by synthesised input** (`app_menu`, `how="click"`): a server started with `EDA_AGENT_UI_AUTOMATION=0` answers `ok: false`. `how="run"` (File|Save) needs no input. Open a link with `allow_ui=True` for the one call that needs it.
- **`obj_query` on `eComponentObject` returns an empty `Height`, and `obj_modify` does not know the property.** The reply lists it under `unknown`, nothing is written, and the board is marked as modified all the same: save it again (guarded) or the next person is asked to save a change that is none. The height of a footprint is set in the library (`lib_set_footprint_height`).
- Keep the plan of a board (placement, routes, texts) in a file and check it before sending it: clearances, 45° angles, connectivity. Altium's DRC then confirms the plan instead of finding it.
- Altium's default stroke font is about 0.97 of its height wide per character. Leave that much room for silkscreen text, and check it with the Silk To Silk rule at its default 10 mil.
- A save is done when the file has been read back, not when the call returns. A variant works when an output lacks the part, not when the variant is listed.
- Review the files a fabrication job wrote (`hwd fab review <folder>`) after every export: the DRC does not see what was plotted.
- Compare a routed board with its plan as copper shapes per net and layer, not as lists of segments.
- Apply a small change to a finished board as a difference (delete these, place those) and compare the whole board with the plan afterwards; nothing outside the changed area may differ.
- Once the person has edited the board by hand, compare with the board as it was before your change, not with the plan: the plan no longer describes it.
- Finish a change of the schematic with the program's own comparison, from the sheet and from the board, and leave it at "no differences".

## Why this matters
The MCP server supplies tool access, not engineering judgment. The native Hardware Design skills, engineer-specific style profile, project requirements, and standards applicability record govern what the agent should design.
