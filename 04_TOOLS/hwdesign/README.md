# hwdesign: design-memory tools for Altium projects

`hwdesign` gives an AI agent a memory of how one engineer designs. It reads finished Altium projects
without Altium, finds the conventions they share, records the ones the engineer approves, and checks new
designs against them. It also keeps a searchable record of how each part was wired before, a catalogue
of the function sheets that can be reused whole, and an index of the engineer's own component library.
That library, the component database behind his Altium DbLib, is looked after here too: it is searched in
his own order of choice, grows by the parts each design needs, and is what a finished design is audited
against.

A finished board is checked once more where the factory reads it: `fab review` reads the Gerber and drill
files themselves and reports what a clean design-rule check does not show (see "Fabrication files").

It does not draw. Drawing in Altium is the job of a live bridge such as `eda-agent` (see
`../eda-agent/README.md`). `hwdesign` supplies what the bridge lacks: what this engineer's designs look
like, and a way to verify that a new design follows suit. It can also talk to that bridge, to check the
bridge against the files and to run the style rules on the design that is open (see "Live link").

```
approved projects ──► corpus ──► mined candidates ──► engineer decides ──► style profile ──► check a new design
 (.PrjPcb/.SchDoc/     (private)   (private report)     approve / reject     (in this repo)     (saved files, or the
  .PcbDoc)               │                                                                       design open in Altium)
                         ├──► circuit patterns: how each IC and connector was wired   (private)
                         └──► sheet catalogue: function sheets to reuse whole         (private)
component library (.DbLib + .xlsx) ──► parts index: pick parts the engineer already has (private)
        ▲                                       │ a part the design needs is missing
        └── lib add ◄── lib search (LCSC) ◄─────┘        lib audit: a design against the database
```

## Requirements

- Python 3.9 or newer. Reading, mining, checking and searching use only the standard library. Two
  kinds of command need a package: `frames write` needs `pywin32` on Windows
  (`py -m pip install pywin32`), and the `lib` commands that change the component database (`add`,
  `set`, `prefer`, `refresh`, `audit --count`) need `openpyxl` (`py -m pip install openpyxl`).
- The routing kit and the silkscreen kit (`hwdesign/layout`) need `numpy` (`py -m pip install numpy`);
  with `scipy` installed they are several times quicker. Measuring a TrueType text needs `Pillow`.
- Altium Designer is not needed for anything except the `altium` commands. The tools read the files as
  saved on disk.
- Read-only, with three exceptions (the third: `patch board-texts`, see "Offline patches"). `frames write` adds block frames, titles and notes to a `.SchDoc`
  that is closed in Altium, after copying the file; see "Block frames, titles and notes". The `lib`
  commands named above write the workbook of the component database and its `.DbLib`, after copying
  them; see "Component database". No other tool of this package writes to a file Altium uses.
  `altium call --allow-write` passes a request on to eda-agent, which then edits the design inside
  Altium; that is eda-agent's doing and is off unless asked for.
- `lib search`, `lib lcsc`, `lib add --lcsc` and `lib refresh` ask LCSC and JLCPCB over the internet.
- The `altium` commands need a running Altium Designer and an installed `eda-agent`.

## Quick start

Run from the repository root.

```
python 04_TOOLS/hwd.py doctor                              # where data goes, and that it is private
python 04_TOOLS/hwd.py corpus build "D:\path\to\approved projects"
python 04_TOOLS/hwd.py style mine                          # writes _private/style/style_report.md
python 04_TOOLS/hwd.py style pending                       # candidates waiting for the engineer
python 04_TOOLS/hwd.py style approve SCH.POWER.GROUND_STYLE --by "Behnam"
python 04_TOOLS/hwd.py check "D:\path\to\new\Project.PrjPcb"

python 04_TOOLS/hwd.py patterns build
python 04_TOOLS/hwd.py patterns find buck
python 04_TOOLS/hwd.py patterns show TPS5430

python 04_TOOLS/hwd.py sheets build
python 04_TOOLS/hwd.py sheets find rs485                   # function sheets that can be reused whole

python 04_TOOLS/hwd.py lib index "D:\path\to\Library.DbLib"
python 04_TOOLS/hwd.py lib find --table Resistors --value 10k --where Package=0603
python 04_TOOLS/hwd.py lib search 100nF 0603 X7R 50V       # what LCSC holds, best choice first
python 04_TOOLS/hwd.py lib models sot 23                   # symbols and footprints the library has
python 04_TOOLS/hwd.py lib add --lcsc C1234 --symbol <name> --symbol-library <file.SchLib> --footprint <name>
python 04_TOOLS/hwd.py lib audit "D:\path\to\new\Project.PrjPcb"   # the design against the database

python 04_TOOLS/hwd.py altium status                       # is the bridge to the running Altium answering?
python 04_TOOLS/hwd.py altium crosscheck                   # does Altium report what the readers extract?
python 04_TOOLS/hwd.py altium style-check                  # the approved rules, on the design that is open
```

Every command accepts `--json` for structured output and `--help` for its options.

Optionally, `pip install -e 04_TOOLS` adds a `hwd` command that does the same as `python 04_TOOLS/hwd.py`.
Install it in editable mode (`-e`) so the tools still find this repository and its profile.

## Where data is kept, and why

| Data | Place | Committed? |
|---|---|---|
| Tools, skills, tests | this repository | yes |
| Approved style profile | `01_CORE/style_profile.json` and `.md` | yes |
| Corpus, mining evidence, patterns, parts index, kept LCSC answers | the workspace: `_private/` | **never** |
| The component database: workbook, `.DbLib`, symbol and footprint libraries | the engineer's library folder, outside this repository | **never** |

Real projects carry client names, file paths and circuit details. This repository is public, so everything
extracted from a project goes to the workspace, which `.gitignore` excludes. The profile keeps decisions:
a rule records how much evidence supported it (counts), never which project, sheet or part.

One thing does reach the profile: the rule's own value. Some values are names taken from the projects
(libraries, templates, symbols, footprints, nets), and a name can identify a client or an employer. Those
rules are marked ‡ in the mining report and in the profile, and approving one prints a reminder. Read
them before committing; trim a value with `style set`, or keep a profile outside the repository with
`--profile`.

`python 04_TOOLS/hwd.py doctor` reports whether the workspace is private and exits non-zero when it is
not. To keep the workspace elsewhere, set `HWD_WORKSPACE` or pass `--workspace`. To share it between
machines, make it its own **private** repository; do not add it to this one.

## Commands

| Command | What it does |
|---|---|
| `inspect <file>` | Summarise one `.SchDoc`, `.PcbDoc`, `.PrjPcb` or `.DbLib`. |
| `corpus build <folder…>` | Extract every project under the folders. Skips Altium's `Project Outputs for …` and `History` copies. |
| `corpus list` / `corpus show <id>` | List the projects; describe one. |
| `corpus role <id> example\|reference\|excluded` | `example`: the miner learns from it. `reference`: kept for pattern lookup only. |
| `style mine [--only <id…>]` | Find conventions shared by the example projects; write the review report. |
| `style pending` | Candidates and open questions not decided yet. |
| `style approve <id…> --by <name>` | Make candidates rules of the profile. `--all-repeated` takes every `REPEATED` candidate; `--exclude` leaves some out. |
| `style reject <id…> --by <name> --reason <why>` | Record that a candidate is not the standard. It is not proposed again. |
| `style project-only <id…> --by <name>` | Accept for one project; not a general rule. |
| `style set <id> --expected <value> --by <name>` | Record the engineer's own value where the examples differ or are wrong. |
| `style add <ID> --statement <text> --by <name>` | Record an instruction given in words. Followed by agents, not checked by the tool. |
| `style show` / `style render` | Print the profile; rewrite `style_profile.md`. |
| `style export [--out <file>] [--include-candidates]` | Write the rules as an eda-agent rules file, for checks on the design open in Altium. |
| `check <project.PrjPcb> [--include-candidates]` | Compare a project with the profile. Exit code 3 when it departs. |
| `frames show <sheet.SchDoc \| project.PrjPcb>` | List the blocks of a sheet: blanket, title, notes by kind, parts. |
| `frames check <sheet.SchDoc \| project.PrjPcb>` | Compare a sheet with the frame rules of the profile. Exit code 1 on a violation. |
| `frames write <sheet.SchDoc> --plan <plan.json> [--dry-run]` | Write blankets, block titles and notes into a sheet that is closed in Altium. |
| `patterns build` / `find <words>` / `show <id or words>` | Circuit patterns from the corpus. |
| `sheets build` / `find <words>` / `show <id>` | Function sheets of past designs that can be reused whole. |
| `lib index <file.DbLib>` / `tables` | Index the component database; list its tables and columns. The library named here is the one the other `lib` commands use. |
| `lib find [words] [--table] [--value] [--where] [--contains]` | Parts of the database, in the engineer's order of choice. |
| `lib search <words>` / `lib lcsc <C1234>` | What LCSC holds for a part number or keywords, best choice first; everything LCSC says of one part. |
| `lib models <words> [--kind symbol\|footprint]` | Symbols and footprints of the library by name, with their file. |
| `lib add --lcsc <C1234> --symbol … --symbol-library … --footprint … [--dry-run]` | Add a part with LCSC's data, on the sheet of its kind. |
| `lib add --part-number … --sheet … --manufacturer … --description … [--mouser] [--digikey]` | Add a part LCSC does not list, entered by hand. |
| `lib set <PartNumber> Column=value …` / `lib prefer <PartNumber> [--off]` | Correct cells of one part; set or take back the engineer's mark. |
| `lib refresh [--sheet] [--where] [--max] [--fetch-only]` | Read stock, price and lifecycle from LCSC for the rows that have an LCSC number. |
| `lib link-lcsc [--sheet] [--where] [--max] [--fetch-only]` | Find the LCSC number of rows that have none, by their exact manufacturer part number. |
| `lib pins <library.SchLib> <symbol>` | Where the pins of a library symbol end, its body and its footprints: what a sheet is planned with. |
| `lib check` | Keys that repeat, symbols and footprints that do not exist, malformed cells, sheets the DbLib does not offer. Exit code 1 on an error. |
| `lib audit <project.PrjPcb \| sheet.SchDoc> [--min-stock] [--count]` | A design against the database: source library, LCSC stock, lifecycle, parts cost. Exit code 1 on a warning. |
| `lib sync-dblib` | Make the DbLib offer every sheet of the workbook as a table. |
| `fab review <folder> [--min-ring] [--paste-to-hole] [--mask-web] [--via-max]` | Check the Gerber and NC drill files under a folder: outline, annular rings, paste and mask round holes. Exit code 3 on a finding. |
| `review board <board.PcbDoc> [--brief <brief.json>] [--limit name=value …] [--only <check>]` | Measure a saved board against the engineer's limits, as a reviewer looks after the rule check. Exit code 3 when something is to correct. |
| `review saves <before> <after> [--examples n]` | What differs between two saves of a board (`.PcbDoc`) or of a footprint library (`.PcbLib`), by what the files hold: the proof that an edit changed what it was meant to and nothing else. Exit code 3 on a difference. |
| `review footprints <board.PcbDoc> --libraries <folder> [--part <designator>]` | Every part of a saved board against the footprint of its library: pads, lines, arcs, fills, regions, height, 3D body. Exit code 3 on a difference. |
| `netlist show <source> [--net <name>] [--part <designator>]` | The nets of a project's sheets (`.PrjPcb`), of one sheet (`.SchDoc`), of a board (`.PcbDoc`) or of a planned list (`.json`); or the net of every pin of one part. |
| `netlist compare <first> [<second>] [--ignore-names]` | Where two of those differ, pin by pin; a project alone: its sheets against its board. Exit code 3 on a difference. |
| `patch board-texts <board.PcbDoc> --labels <labels.json> [--side] [--dry-run]` | Angle, height, stroke font, TrueType font and inverted rectangle of texts of a board that is closed in Altium: the fields the bridge cannot write. |
| `brief new <file> --name <project> [--preset <class>]` | Write a design brief: every decision open, or proposed from the defaults of a class of board. |
| `brief check <file> [--for schematic\|pcb]` | List the decisions still open or only proposed. Exit code 3 until the stage can start. |
| `brief set <file> <id> [--value …] [--status …] [--note …]` / `brief confirm <file> [ids…\|--all]` / `brief limit <file> name=value …` / `brief show <file>` | Write a decision; turn confirmed proposals into decisions; set limits of the board review; print the brief as Markdown. |
| `flow init <state> --name <project> [--brief <file>]` / `flow status <state>` | Start the record of a design run; where it stands, the next gate and how it is shown, time per stage. |
| `flow pass <state> <gate> --evidence <text>` / `flow reopen <state> <gate> --reason <text>` | Record a gate with what shows it; reopen a gate and the passed ones behind it after a change. |
| `altium status` / `start` | Whether the bridge to the running Altium answers; ask Altium to start it. |
| `altium crosscheck [--project <file>]` | Compare what Altium reports for the open project with what the readers extract from its files. Exit code 3 on a difference. |
| `altium style-check [--project <file>] [--include-candidates]` | Run the rules that can be measured live on the design open in Altium. Exit code 3 on a departure. |
| `altium call <tool> [--arg key=value…]` | Call one eda-agent tool. Read-only tools only, unless `--allow-write`. |
| `doctor` | Versions, paths, counts, privacy. |
| `mcp` | Serve the read-only tools to an MCP client. |

## How conventions are learned

1. **Observe.** Each project yields observations: one measured fact about one object ("this sheet uses a
   100 mil grid", "this resistor's value is written `10K`"). See `observe.py`.
2. **Aggregate.** Observations with the same key are combined across the example projects in one of four
   ways: `equals` (one value dominates), `one_of` (a small palette), `includes` (every object carries at
   least these items), `mapping` (a lookup table such as package to footprint).
3. **Qualify.** A convention is a candidate when at least 80 % of the instances agree **and** at least
   60 % of the projects agree, so one large project cannot outvote the others. Otherwise it is listed as
   an *open question* with what each project does.
4. **Decide.** The engineer approves, rejects, limits to one project, or states the right value.
   Only then is it a rule. Agents never approve on the engineer's behalf.

| Status | Meaning |
|---|---|
| `PROPOSED` | Seen in one project only, or with weak agreement. Not a rule. |
| `REPEATED` | Holds across two or more example projects. Not a rule until approved. |
| `APPROVED` | Decided by the engineer. Normative. |
| `PROJECT_ONLY` | Accepted for one project. Not general. |
| `REJECTED` | Not the standard. Kept so it is not proposed again. |

A candidate marked † equals Altium's default for a new document. It may be a default nobody changed
rather than a choice; decide with that in mind.

Rules that depend on the kind of board are mined per copper-layer count (`…@L2`, `…@L4`); rules about
component parameters are mined per designator prefix (`…@R`, `…@C`).

Two groups of projects that follow different house rules (for example personal work and an employer's
templates) should not be averaged into one profile. Mine them separately with `style mine --only` and
keep a second profile with `--profile <file>` or `HWD_PROFILE`.

## What is read

**Project (`.PrjPcb`)**: documents and folders, net-scope options, class generation per sheet, variants.

**Schematic (`.SchDoc`)**: sheet size, template, grids, fonts; title-block parameters; components with
symbol, library, parameters, comment expression, footprint models and pins; power ports with style and
rotation; net labels; ports and harness types; sheet symbols and entries; directives; notes; wire and
label styles; blankets (from the file's `Additional` stream), sheet-level rectangles and text frames
with their place, border, colours and font.

**Board (`.PcbDoc`)**: outline size; layer stack with thickness, material and dielectric constant;
design rules; classes; differential pairs; components with footprint, side, position and rotation; the
netlist from pad-to-net assignment; routed track widths by net and layer, weighted by length; via and
drill sizes; copper pours; silkscreen text sizes.

**Library (`.DbLib`)**: database path, enabled tables, column-to-parameter map; rows of an `.xlsx`
database.

## What the checker covers

`check` verifies every approved rule whose `Checked by tool` column says yes: sheet setup, fonts and
colours, power port styles, net-label naming, component parameters and comment expressions, value
notation, symbol-to-prefix and package-to-footprint tables, libraries used, project folders and options,
stack-up, board-wide design rules, routed width and via palettes, pours.

It does **not** judge the circuit. It does not replace Altium's ERC and DRC, datasheet verification,
calculation review or any standards check. A design can pass the style check and be wrong.

## Block frames, titles and notes

The engineer separates the blocks of a sheet with Blankets, names each block in a grey box at the
top-left of its blanket, and marks the kind of a note with the colour of its frame: blue for a
description, orange for a warning or a rule the PCB layout must respect (profile rules
`SCHEMATIC.BLOCK_FRAMES`, `SCHEMATIC.BLOCK_TITLE`, `SCHEMATIC.FRAME_COLOURS`).

`frames show` groups what is on a sheet into blocks: each blanket with its title, its notes by kind and
the parts whose origin lies inside it. `frames check` reports parts outside every blanket, crossing
blankets, a blanket without a grey title at its top-left, a title in another font than Arial 12, and
frames whose colour has no agreed meaning. These three rules are checked by this command, not by `check`.

`frames write` exists because the eda-agent bridge can create neither a Blanket nor a text frame
without a border, and cannot set a text margin. It takes a plan:

```json
{
  "blocks": {
    "power": {"title": "Power Input", "blanket": [500, 7100, 4800, 10400]}
  },
  "notes": {
    "supply": {"block": "power", "kind": "warning", "left": 1700, "top": 10250,
               "lines": ["Supply: 5 V to 12 V DC,", "15 V max. at the terminals."]}
  }
}
```

Lengths are mils; a blanket is `[left, bottom, right, top]`; a note is placed by its top-left corner and
its kind is `description` (blue) or `warning` (orange). The tool places the title box as on the
reference sheets, sizes every title box and note from the text (Arial metrics, so no line is wrapped
or clipped), refuses a plan with overlaps or text a record cannot carry, and then appends the objects
as records to the `FileHeader` and `Additional` streams of the `.SchDoc`, in the same form Altium
writes them. It keeps a copy of the file, reads the result back, and puts the copy back when the
result differs from what it meant to write. `--dry-run` resolves and checks the plan only.

Use it like this, and in this order:

1. Finish the circuit, save the sheet and **close it in Altium**. Altium must not hold the document
   while the file changes, and a sheet that already has blankets is refused: frames are written once,
   to a sheet without any.
2. `frames write --dry-run`, then `frames write`.
3. Open the sheet in Altium, compile, compare the netlist and the ERC result with what they were, and
   look at Altium's own print of the sheet. Then save it in Altium, which rewrites the file in its own
   form.

Writing needs Windows and `pywin32` (the same Python that runs eda-agent has it): the streams are
replaced through Windows' structured storage. The text metrics are those of Arial; a note in another
font is not supported.

## Circuit patterns

For each IC, module and connector on a board, a pattern lists every pin with its net, the passives on
that net with their values and where their other end goes (`to GND`, `to rail +3.3V`, `in series to …`),
and the decoupling capacitors within 10 mm on each supply pin. The netlist is the pad-to-net assignment
stored in the board file, which is the one Altium compiled.

A pattern is a record of what was built, not a verified reference design. Reuse it as a starting point
and re-check every value against the datasheet for the new operating conditions.

## Reusable sheets

A circuit the engineer has drawn, checked and built is worth more than one drawn again from a
description: it already has the layout on the page, the symbols, the parameters and the net names.
`sheets build` catalogues every sheet of the corpus with its size and template, its ports, its power
and ground nets, its main parts and the libraries they come from. `sheets find <words>` searches that
catalogue by function, part or port; `sheets show <id>` describes one sheet and says how to bring it
into a new project. Top sheets (block diagrams) are left out unless `--include-top` is given.

Reuse goes from large to small: a whole sheet when one exists for the function; otherwise the circuit
around one part, from `patterns`; new drawing only where the engineer has no precedent. A reused sheet
is still a record of a past design, made for other voltages, loads and surroundings: every value is
re-checked for the new use.

## Component database

The engineer's Altium database library is one folder, kept outside this repository:

```
<library folder>\
  Altium_DB.DbLib     what Altium opens: the connection to the workbook, one table per sheet
  Altium_DB.xlsx      the parts: one sheet per kind of part, one row per orderable part
  SchLib\             schematic libraries: the symbols the rows name
  PcbLib\             PCB libraries: the footprints the rows name, one library per kind of footprint
  _backup\            dated copies, made before every change
```

It is the reference library for all his projects (profile rule `PARTS.LIBRARY`). A part is placed from
it, and a part it lacks is added to it during the design that needs it (`PARTS.LIBRARY_GROWS`).
Using it is a requirement of every design, not an option (`PARTS.LIBRARY_MANDATORY`).
`lib index <file.DbLib>` tells the tools where the library is; the other `lib` commands use that
library unless `--dblib` names another.

Footprints are kept in one PCB library per kind (`Resistor.PcbLib`, `Package.PcbLib`, `Connector.PcbLib`
and so on), never all in one file: a very large library is slow to open, to add to and to save
(`PARTS.FOOTPRINT_LIBRARIES`). A row names the library file its footprint is in, and `lib add` finds
that file by the footprint's name when `--footprint-library` is not given.

### Sheets and columns

One sheet per general kind of part: `Capacitors`, `Resistors`, `Inductors`, `Diodes`, `LEDs_Opto`,
`Transistors`, `Power_ICs`, `Interface_ICs`, `Analog_ICs`, `Logic_Memory`, `Microcontrollers`, `Modules`,
`Sensors`, `Connectors`, `Crystals`, `Switches_Relays`, `Protection`, `Mechanical`. A sheet is a table of
the DbLib, so its name has letters, digits and `_` only. The key of a row is the manufacturer part
number, `PartNumber`, and it is unique in the whole workbook.

| Group | Columns of a sheet made by the tools |
|---|---|
| The part | `PartNumber`, `Component_Type`, `Comment`, `Value`, `Description`, `Manufacturer`, `Package`, `Mounting_Type`, `Specifications`, `Operating_Temperature` |
| What Altium places | `Library Ref`, `Library Path`, `Footprint Ref`, `Footprint Path` |
| Where it is bought | `LCSC_Part_Number`, `Mouser_Part_Number`, `DigiKey_Part_Number`, `Supplier`, `Supplier_Part_Number`, `Catalog_Part_Number` |
| LCSC on the day read | `LCSC_Stock`, `LCSC_Price_USD`, `LCSC_Price_Qty`, `LCSC_MOQ`, `Lifecycle`, `LCSC_Stock_Date`, `JLCPCB_Class` |
| The record | `Datasheet_URL`, `Source_URL`, `Data_Checked_Date`, `Record_Status`, `Source_Notes`, `Preferred`, `Used_In_Designs`, `Model_Check` |

- `LCSC_Price_USD` is the unit price at the price break that applies to 100 pieces; `LCSC_Price_Qty`
  names that break. `LCSC_Stock_Date` is the day stock and price were read: both age quickly.
- `Preferred` is the engineer's own mark (`Yes`). No tool sets it unasked.
- `Used_In_Designs` counts the engineer's designs that use the part.
- `Record_Status` says how far the row was verified. A row is a catalogue entry until its part number,
  symbol pins and land pattern have been compared with the manufacturer's datasheet.
- `Model_Check` says what was checked of the symbol and the footprint the row names, and when
  (`PARTS.MODEL_CORRECTNESS`): whether every pin number has a pad, whether pin names and pad positions
  agree with a second source, and what still has to be compared with the datasheet.
- The numeric columns hold numbers or nothing, never text. The database driver decides the type of a
  column from its first rows and returns nothing for a cell of another type.

The two sheets that existed before the tools, `Capacitors` and `Resistors`, keep their own, wider set
of columns (`Tolerance`, `Voltage`, `Power_Rating_W`, `Dielectric` and others) and have no `Comment`
column: their symbols build the text on the schematic from `Value` and `Voltage`. A part added to them
is written in those columns, the voltage in volts and the power in watts as plain numbers.

### Choosing a part

The engineer chooses on LCSC first, then Mouser and DigiKey (`PARTS.SOURCES`), and takes parts that
LCSC holds in high stock at a lower price, of a quality he accepts (`PARTS.STOCK_AND_PRICE`).
`lib find` lists the rows that match in that order:

1. the part he marked as preferred;
2. a part one of his designs already uses;
3. the higher stock at LCSC, in steps of an order of magnitude up to 100 000 pieces; from there on the
   stock counts as high and more of it is no longer better;
4. the lower price;
5. the larger stock.

The circuit comes first. Narrow the search to what the place needs (`--where Dielectric=X7R --where
Voltage=50`) and read the order afterwards: the cheapest 100 nF is not the right part everywhere.
`lib find --value` understands the usual spellings (`10k`, `10K`, `10kΩ`, `4K7`, `100nF`, `0.1uF`).
Results carry the `Library Ref` and `Footprint Ref` Altium will use.

The index remembers the size and time of the workbook it was built from. When the workbook has changed
since, `lib find`, `lib tables` and `doctor` print a warning; run `lib index` again before choosing
parts. The commands that change the workbook rebuild the index themselves.

### Growing the database during a design

```
lib find <words> [--table …] [--value …]     is the part there already?
lib search <part number or words>            what LCSC holds, best choice first, with the JLCPCB class
lib lcsc C1234                               everything LCSC says of one part
lib models <words>                           symbols and footprints the library has, with their file
lib add --lcsc C1234 --symbol <name> --symbol-library <file.SchLib> --footprint <name> --dry-run
lib add --lcsc C1234 --symbol <name> --symbol-library <file.SchLib> --footprint <name>
lib check                                    keys, symbols, footprints, cell types, DbLib tables
```

`lib search` asks JLCPCB's parts search, which uses LCSC's numbers, and then LCSC for stock and price
of the first hits. It lists them as the engineer would choose: in stock, a maker on the list of
accepted makers, the stock level as above, the lower price. The list of makers is a proposal built into
the tool until the engineer gives his own as profile rule `PARTS.ACCEPTED_MAKERS` (`style add`, then
`style set PARTS.ACCEPTED_MAKERS --expected '["TI", "YAGEO"]'`); a maker that is not on it is marked `?`.

`lib add --lcsc` reads the part from LCSC and writes one row: part number, maker, package, category,
description, parameters, datasheet, LCSC number, stock, price, lifecycle and the day they were read,
together with the symbol and footprint named. The sheet follows from LCSC's category (`--sheet`
overrides it). The command refuses a part number that is already in the database, a symbol or a
footprint the library does not have, and a part number that differs from the one LCSC gives for that
LCSC number. What it cannot do is judge whether the symbol's pins and the land pattern fit the part:
that comparison with the datasheet is the designer's, and the row says so in `Record_Status` until it
is done.

A part LCSC does not list is entered by hand from the distributor's page:

```
lib add --part-number <MPN> --sheet Modules --manufacturer <maker> --description "<text>" --package <package>
        --mouser <Mouser number> --digikey <DigiKey number> --datasheet <address>
        --symbol <name> --symbol-library <file.SchLib> --footprint <name>
```

Mouser and DigiKey give catalogue data to a program only with an account key, which these tools do not
use; their part numbers are typed in, here or later with `lib set <PartNumber> Mouser_Part_Number=…`.
`lib set` changes any cell of one part and refuses what would break the row: a column the sheet does
not have, text in a numeric column, a part number that exists, a symbol or footprint that does not.
`lib prefer <PartNumber>` sets the engineer's mark, `--off` takes it back.

A part whose symbol or footprint the library does not have needs one drawn in the `SchLib` or `PcbLib`
folder first. The tools do not draw library components.

### Stock and price

`lib refresh` reads stock, price, minimum order and lifecycle from LCSC for the rows that have an LCSC
number and writes them with the day. It asks one part a second and keeps every answer for a day in the
workspace, so a long run can be stopped and continued: `--fetch-only` reads without writing, `--max`
limits the parts read in one run, `--sheet` and `--where Column=value` choose the rows, `--max-age`
says how old a kept answer may be. Besides the supply cells it fills in a maker the row does not name,
when LCSC calls the part by the row's own number; it never replaces a maker the row names. A part LCSC
no longer lists gets a stock of 0 and the lifecycle `not listed by LCSC`. Where LCSC calls the part by
another number than the row does, the command prints `CHECK the LCSC number` and leaves the row's
identity alone.

A row that came from another catalogue has no LCSC number, and without one LCSC's stock cannot be
read for it. `lib link-lcsc` looks such rows up in the parts search by their manufacturer part number
and writes the LCSC number where exactly one listing has exactly that part number, together with
JLCPCB's assembly class. A part with several listings (another packing, or kept for assembly only) is
printed for the engineer to choose with `lib set`; a listing another row already has is left alone.
The answers are kept, "not listed" included, so the command continues where it stopped. Run
`lib refresh` afterwards: it reads stock and price for the new numbers, and it prints
`CHECK the LCSC number` if LCSC calls the part otherwise than the row does.

The services asked are the ones behind lcsc.com and jlcpcb.com, not published interfaces. They can
change, slow down or refuse; a command that gets no answer says so and changes nothing.

### Auditing a design

`lib audit <project.PrjPcb>` reads the schematic sheets of a design and compares its parts with the
database. A part counts as taken from the database when Altium recorded this DbLib as its source and
its key is a row. The report lists each such part with quantity, LCSC number, stock and price, and the
parts cost of one board at LCSC's 100-piece price. It warns of a part that was not placed from the
database library, a part LCSC has none of, and a lifecycle other than normal; it notes stock below
`--min-stock` (1000), a part without an LCSC number, and stock that was never read. The exit code is 1
when there is a warning. With `--count` the design is counted in `Used_In_Designs` of the parts it
uses, once per design name.

### How the database is written

A command that changes the workbook loads it as a snapshot, changes that copy in memory, writes it
beside the original, reads the written file back with the standard-library reader and compares every
cell with what was intended. Only then is a dated copy of the original put in `_backup\` and the new
file moved into the original's place in one step. The command refuses when the workbook changed in the
meantime or is open in another program, Excel above all. After a part is added the DbLib is brought
in line: every sheet is a table, and `Description`, `Comment`, `Library Ref`, `Footprint Ref` and the
two paths are mapped for the sheets that have those columns. `lib sync-dblib` does that alone, for a
sheet added in Excel. The connection settings of the DbLib are left as they are.

### The workbook must not be held open

Altium reaches an Excel database through Microsoft's ACE driver. Measured on Windows 10 with the
`Microsoft.ACE.OLEDB.12.0` provider on an `.xlsx` workbook of 27 000 rows:

| Situation | Result |
|---|---|
| Another process has the workbook open, even only for reading | ACE cannot open it and reports `External table is not in the expected format` |
| Two connections from one process | both work |
| ACE has the workbook open and another program reads it | works |

The error text points at the file's contents, but the workbook is fine; the cause is the other open
handle. Inside Altium the failed connection is worse than an error reply: it stops the running script
with an error box. The second row is why Altium's own connection is not treated as an obstacle for a
script running inside Altium; that pairing itself was not measured. Three things follow:

- Every command that reads the workbook takes it into memory in one go and lets go of the file at
  once; the commands that write it work on such a snapshot too. A reader that kept the file open, such
  as a spreadsheet library in read-only streaming mode left unclosed, would break the engineer's DbLib
  for as long as it ran.
- `altium call` refuses, before sending, any call that makes Altium open a database while another
  program holds the workbook, and names that program.
- Close the workbook in Excel before using the DbLib in Altium, whether by hand or through an agent.

## Fabrication files

A design-rule check runs on the design. The factory builds from the files. `fab review <folder>` reads the
files a fabrication job wrote (RS-274X Gerber layers and Excellon drill files, found by Altium's
extensions in the folder and its subfolders) and compares them with each other:

| Check | What is reported |
|---|---|
| Outline file (`GKO`, else `GM1`) | A filled region or a flash in it; a contour that does not close. The contours are listed with their size: the board and every cut-out. |
| Plated holes | A hole without a pad on a copper layer; the annular ring on each layer below `--min-ring` (0.15 mm). Slots are measured at both ends. |
| Solder paste | Paste over, touching or nearer than `--paste-to-hole` (0.10 mm) to a round hole. Paste on a plated slot (pin-in-paste) is listed, not judged. |
| Solder mask | A via hole (plated, round, up to `--via-max` 0.60 mm) inside the mask opening of a pad, or separated from one by less than `--mask-web` (0.10 mm). Vias that have their own opening are counted. |
| Inventory | Hole table, smallest ring per hole size and layer, a second outline file, objects on bottom paste and silk. |

Why these: each was found on a real board whose DRC was clean. A keep-out region of a module footprint
sat on the Keep-Out layer and was plotted into the outline file as a filled rectangle beside the board
edge, where a factory can mill it as a cut-out. A thermal via pad had a smaller land on the bottom layer
than on the top (ring 0.05 mm). Ground vias touched the mask opening of the capacitor pad they served,
and vias of 0.5 mm sat inside exposed pads under the paste: a hole that size takes the solder of the
pad. None of this is a rule violation in the CAD program unless a rule was written for it.

How it measures: a flash is its exact aperture (circle, rectangle, obround, and the rounded rectangles
Altium describes in an `AMPARAMS` comment), a region is its polygon read by the even-odd rule, and a
clear-polarity object (`%LPC`) erases what was drawn before it. Altium writes an island of solder mask
inside an opening that way, so a via under such an island is not reported. Distances are computed, not
rasterised; nothing but the standard library is used.

What it does not do: copper drawn as tracks and pours is not measured (clearances, copper to board
edge), silkscreen is not compared with mask, and fiducials or test points are not recognised. It does
not replace the DRC or the factory's own check; it covers what lies between them. Which holes are vias
is a guess by diameter: a thin through-hole pin with a rectangular land that is not centred on its hole
would be reported as a via in a pad. Files in inches are converted; incremental coordinates are not
supported.

## Board review

`review board <board.PcbDoc>` reads a board as it was saved, without Altium, and measures what a reviewer looks
for once the rule check has passed. It answers in seconds, so it is run after placement, after routing and after
the silkscreen (`01_CORE/design_process.md`). The limits come from the project's design brief (`--brief`), single
ones from `--limit name=value`, the rest from the defaults in `boardreview.py`.

| Group | What is reported |
|---|---|
| `via_hole`, `track_width`, `clearance` | Holes, tracks and gaps below the limits. A part whose own clearance rule on the board allows less (a fine-pitch package) is measured with that rule. |
| `unrouted` | A net whose pads are not all joined by copper: the groups of pads are named. Tracks, arcs, fills and regions of the net are followed, vias and through-hole pads join the layers. A net that has a pour is taken as joined by it (`pour_nets`). |
| `via_at_pad` | A via in, touching or nearer than the limit to a soldered pad, of any net. |
| `track_between_pads` | A track of another net between the two pads of a small part. |
| `corner`, `off_angle`, `short_segment` | Corners sharper than a right angle, right angles, segments off the 45-degree grid, short pieces with a free end, tracks of no length. A slanted join that lies inside one pad is not seen on the board and is not reported; a short piece held at both ends is a jog, not a stray piece. |
| `pad_entry` | A track that touches a pad of its net without going to the middle of it: one that runs along the side of a part into its pad or bends where its copper lies on the pad (`off its middle`), or one that points at the middle and stops before it. A track meets a pad from the front, from the side or at 45 degrees. Judged by the middle strip of the track (0.3 mm at most), to within `pad_entry_tolerance` (0.1 mm; 0 switches it off). On a pad of `pad_entry_large_pad` (5 mm2) or more it is a place to look, not a breach: a wide supply track into a large pad is drawn by hand. Two overlapping pads of one part and one net (two variants of a module in one footprint) are one land; a pin tied to the thermal pad beside it is counted in the notes and not judged. |
| `jog` | A sideways step of a track: a short piece between two runs of the same heading, smaller than `jog_offset_max` (1 mm; 0 switches it off). A place to look: such a track is drawn straight, or a part is moved a little (`layout/entries.py`); what stays is a step that a pin pitch or a clearance forces. |
| `track_current` | Segments of a net narrower than its current asks (IPC-2221, outer layer). One current per net: a branch to a small load is narrow by right, so this is a place to look, not a fault. |
| `conveyor_side` | Machine assembly: parts in the strip (`rail_margin`, usually 5 mm) along the two opposite sides the conveyor holds (`rail_sides`), measured from the part's own edge (pads and drawn body). A fiducial counts by the opening of its mark: under the rail the machine cannot see it. With no sides named, any free pair will do; the notes give the free strip of every side. |
| `part_gap`, `part_at_edge`, `outside_board`, `assembly_side`, `package_size` | Pads of neighbours too close; parts near the edge (edge connectors excepted); parts on the wrong side or smaller than wanted. Parts inside the footprint of another part are taken as alternates of it. |
| `silk_on_pad`, `silk_on_silk`, `silk_on_outline`, `silk_size`, `designator_missing`, `designator_far`, `designator_ambiguous` | Printed text against pad openings, other text and the drawn lines of the silkscreen (the outline of a part: a name printed beside a test point is a text of its own and stays behind when the part is moved), its size, and whether a designator reads as its own part's. |
| `legend` | A pin name printed at a pad whose net is another one, while a different pad of that part carries the named net. |
| `height`, `screw_head`, `no_3d_body`, `fiducials`, `test_point` | Parts over the height of their zone, copper or parts under a screw head, parts without a 3D body, fiducials and test points that are missing. |

The notes list the tightest gaps, the parts nearest the edge, the tallest parts, the parts without a height and
the mounting holes: a reviewer reads them even when nothing is reported.

Not measured: the copper of pours (it is not rebuilt here: whether a pour reaches every pad of its net is the
rule check's answer), currents of single branches, heat, whether a mark means what it should, anything about the
enclosure beyond the height zones and screw heads given in the brief. The reader takes pad shapes as rectangles
or ovals and text as its stored box.

## Two saves compared, and parts against their library

A finished board is changed by small edits, and each of them must change what it was meant to change and nothing
else. Altium writes a file anew with every save: parts and embedded models change their order, a part that was
replaced gets a new id, an edited net is cut into other segments, and in a library the footprints that were not
touched get new ids for their extruded bodies. So the bytes are no measure, and neither is a list of segments.

`review saves <before> <after>` compares what two saves hold (`altium/pcbdiff.py` for boards, `altium/pcblib.py`
for libraries). Take the dated copy `live_safe.save_board` keeps as `before`.

| Of a board | How it is compared |
|---|---|
| Parts | By designator, every field of the record (footprint, place, angle, side, height, source fields). A part placed anew has a new id: that is said in a note, not counted as a difference. |
| Pads, vias, texts, arcs, fills, regions, lines of footprints, 3D bodies | As sets, each with the part that owns it, to a micrometre. A mask opening that follows the rule is not compared (the file holds the rule's value as it was last worked out). |
| Routed tracks | As copper: collinear pieces of a net on a layer that touch or overlap are joined first (`pcbdiff.joined`), so a net that Altium only cut differently is the same. Pieces of no length are counted in a note. |
| Poured copper | Regions and tracks a pour made, apart from the drawn ones: a difference there alone means the pours were poured anew. |
| Parameters of parts | Name and value of the part's own set, and which parameters lie in the set of a variant instead. Altium's comparison of the project reads only the part's own. |
| Classes, rules, pours, nets, embedded models | Members of every class; rules and pours by name with the fields that differ; models by their id and their bytes. Of the board record: outline, origin and layer stack. |

`review saves` of two libraries reads every footprint of both and reports footprints added or removed, a height
or description that differs, the kinds of object that differ in a footprint, and embedded models that are gone,
new or hold other bytes. `pcblib.heights(path)` and `pcblib.read(path, name)` give the height and the contents of
a footprint without Altium; a footprint is found by the name in its `Parameters`, since the name of its storage is
cut at 31 characters and holds no slash.

`review footprints <board> --libraries <folder>` moves each library footprint to the place and angle of its part
and names the parts that differ: other pads (name, place, size, shape, hole, angle, a mask opening set by hand),
other lines, arcs, fills or regions, another height, a 3D body on one side only. It answers two questions before
a part is refreshed from its library: what the refresh would change, and which board-side edits it would undo.
The library of a part is the file its record names; parts on the bottom side are listed as not compared.

Not compared: dimensions, embedded fonts, the view and options of the board record, and in a footprint the
per-layer pad stack beyond top and bottom. A text of a footprint is compared by its stored string.

## Schematic kit

`hwdesign/schematic` holds a sheet as data before it is drawn, and draws it from that data.

| Module | What it gives |
|---|---|
| `altium/schlib.py` | `read_schlib`, `symbol_table`: every symbol of a `.SchLib` with its pins (number, name, place, length, direction, part, hidden) and the box of its body. Checked against 1179 symbols of a real library. |
| `schematic/plan.py` | `Catalog`: what may be placed, by a short name: a row of the database library (its symbol and footprint come from the row) or a library symbol for a part that is not bought. `Plan`: parts, wires written from pin to pin (`"U1.VIN"`), power ports, net labels, sheet ports, No-ERC marks, frames and notes; `add_at` places a part so that one of its pins ends on a point. `TopPlan`: sheet symbols and their entries. |
| `Plan.check()` | The net list the geometry makes against the one written down (`expect`), shorts between names, open pins without a mark, names that touch nothing, wires off the 100 mil grid or outside the usable area of the sheet. Milliseconds: it runs after every change of the plan. |
| `planned_netlist`, `save_planned` | The planned sheets joined as Altium joins them, written as the list `hwd netlist compare <planned.json> <project.PrjPcb>` holds against the drawn sheets and the board. |
| `schematic/draw.py` | `sheet_requests`: the plan as the items of the bridge's tools; `draw_sheet`: parts, save, `check_parts` (every part, its row, its footprint, where each pin ends), wiring, save, `check_netlist`. It stops at the first check that fails; the bridge's replies are never taken as proof. |

A plan is ordinary Python that calls these: a function per sheet, small helpers for what repeats (a capacitor
hanging from a rail, a pull-up, a test point). On a real design of ten sheets, 171 parts and 97 nets the plans are
built and checked in 0.1 s, and the planned list agrees with the drawn sheets and the board pin by pin.

## Net lists

`altium/netlist.py` builds net lists from saved files, without Altium and without compiling the project:

- **one sheet**: wires, T junctions, junctions on crossings, pin ends, net labels, power ports, ports, sheet
  entries (`sheet_netlist`);
- **the sheets of a project** joined by its net identifier scope (`project_netlist`, `join_sheets`): hierarchical
  (a sheet entry is the port of that name on the sheet below; power ports global, net labels local), strict, flat,
  global, or Altium's automatic choice from the contents;
- **a board**: the net of every pad of every part (`board_netlist`);
- **a planned list**: a JSON file `{net: ["R1.1", ...]}` written before the sheet is drawn.

`netlist compare` relates the nets of two sources by the pins they share and says what differs in words that can be
acted on: a net with other pins (which pins, on which side), a net of one side that is two on the other, two that
are one, a net or a part that one side lacks, another footprint. A net that carries two names on the sheets (a port
and a label) is not reported when the board uses the other one, and generated names (`NetR1_2`) are never compared.

```
hwd netlist compare project.PrjPcb                 # sheets against the board of the project
hwd netlist compare planned.json project.PrjPcb    # what was drawn against what was planned
hwd netlist show project.PrjPcb --part U5          # the net of every pin of U5
```

It takes about two seconds on a project of ten sheets, so it is run after every sheet and before and after every
transfer to the board, instead of once at the end. It compares nets, pins, parts and footprints. Parameters,
classes and rooms are compared by Altium only (Design > Import Changes), which stays the last word before a release.

Not resolved, and said in the notes when a sheet uses them: signal harnesses, buses, off-sheet connectors,
repeated sheets (multi-channel), hidden power pins. On such a project the differences reported are those
structures, not faults.

## Routing kit

`hwdesign/layout` holds what a route is planned with before anything is drawn in Altium. It needs `numpy`
(`scipy` is used when installed, and is not required).

| Module | What it gives |
|---|---|
| `layout/world.py` | `build(board, clearance=…, default_width=…, via_size=…, via_hole=…)`: a routing world from a board read with `pcbgeom.read_board`: outline and cut-outs, pads with their nets, bodies of small parts closed to other nets, existing copper (`copper=True`), boxes without copper, widths per net. |
| `layout/route.py` | `Router`: `route_net(net)` searches a net on the grid with corners of 45 degrees and as few vias as the cost allows; `draw(net, layer, points, width)` takes a track drawn by hand and refuses it when it breaks a clearance; `Pen` writes such a track as steps (`go("E", x=…)`, `go("NE", y=…)`). |
| `layout/place.py` | `moved(board, {"D10": {"x": …, "y": …, "rotation": 90}})`: a copy of the board with parts moved and turned, pads, footprint silk and texts with them, for the review to judge a placement before anything moves; `payload(...)`: the same moves for the bridge. |
| `layout/ground.py` | `model(router, board)`: where the pours of both layers can be, their connected groups, and the pads of the ground net the main group does not reach; `tie_to_plane(router, board, pad)`: a short top track from such a pad to a via in solid bottom pour, a web of solder mask away from every pad; `stitch(router, board, surface)`: stitching vias on a staggered grid, only where both layers are solid pour, clear of parts, print, openings and edges. |
| `layout/plan.py` | `as_board(board, router)`: the plan as a board, so that `review board` measures it before it exists; `difference(board, router)`: what to delete and what to place, leaving what is already there; `payload(...)`: the rows the bridge places, in mil. |
| `layout/entries.py` | How tracks meet pads, corrected as a plan (needs no `numpy`). `Fixer(board, clearance=…, exceptions=…, protect=["R1.1"], large_pad=5.0, keep_out={"top": [box, …]})`: `fix_all()` takes up the piece of every track that touches a pad off its middle, from a corner before the pad, and draws it again with at most three segments on the 45-degree grid (straight on, one bend clear of the pad, or a step and a straight entry; the pin of an IC or a connector is met along or square across it), keeping the clearance to every other net and the board edge and leaving no net apart; a row per pad says `fixed`, or `left` with the reason. `cut`, `draw` (points or pad names), `move_via` and `tidy` are for what is drawn by hand in the same plan. `fixer.board` is the plan to review; `fixer.deleted`, `fixer.placed`, `fixer.moved_vias` are the difference. `nudge(board, parts, …)` moves small parts by up to `largest` (0.6 mm) where that puts a pad on the line of its track and leaves fewer corners, with the gap to the neighbours kept; `shifts_that_straighten` and `part_cost` are its measures. |

The order of work: read the saved board, build the world, route or draw, bring the ends of the tracks to the
middle of their pads (`entries.Fixer` on `plan.as_board`: a search ends a track anywhere on the copper of a pad),
review the plan (`boardreview.review_board`), then place only the difference through the bridge and review the
saved board again. A fault found in the plan costs seconds; found on the board it costs a round through Altium.

A routed board whose tracks are to be straightened is planned the same way, in this order: (1) the moves that
make a track straight, a single part with `nudge` or a group of parts by hand (`place.moved`), since a track that
needs no step is better than a step drawn well; (2) the runs that are to be one line, by hand (`cut`, `draw`,
`move_via`); (3) `fix_all()` for everything else; (4) the review of `fixer.board`, where `pad_entry` must be
empty apart from the large pads and every `jog` that is left has a reason; (5) the names printed beside moved
parts and their designators. Only then is anything sent to Altium ("A plan drawn on the board in front" below).

## Silkscreen kit

`layout/silk.py` places the printed text of a board as data, before anything is moved in Altium.

| Piece | What it gives |
|---|---|
| Text sizes | `stroke_extent(text, height, stroke, font)`: the ink box of a text in Altium's stroke fonts, from measured glyph tables (`layout/stroke_fonts.json`). On a real board of 158 designators it agrees with the boxes Altium saved to 0.03 mm. `truetype_ink` measures a TrueType text with the font file. |
| `Surface(board, side)` | What a text must keep clear of: mask openings, silk already there (lines, arcs, fills, texts that stay), the board edge and cut-outs, via holes, bodies of parts. `problems(box)` answers in words. `open_parts` names parts whose body may carry text (a module footprint over other parts); `limits` are the distances (`silk_to_pad`, `silk_to_silk`, `silk_to_edge`, `silk_to_hole`). |
| `Placer(surface, fixed)` | Puts each designator beside its own part: readable, nearer to its part than to any other (by the measure the board review uses), turned as the part lies, a word space from other texts on its line. The text with the fewest free places goes first; one that finds none moves its neighbours. `failed` names what found no place. |
| `placements`, `with_texts` | The result as rows; the board with those texts, for `boardreview.review_board` to judge the plan. |
| `plan.silk_payload` | The rows as items for the bridge: X and Y of designators, new free texts. |

Order of work: route first, then build the surface from the saved board, place, review the plan, write. The angle
of a designator is not a field the bridge writes: either plan with the angles the designators have
(`designator_jobs(board, rotations="keep")`) or write angles and sizes into the closed file with
`patch board-texts` and the places through the bridge afterwards.

## Offline patches

`hwdesign/patch` changes the few fields of a saved file that the live bridge cannot write. The document must be
**closed in Altium** (Altium writes its own copy of an open document over the file at the next save). A patch
rewrites bytes of fixed length inside one stream, in place: the container is not rebuilt, the file keeps its size.
The file is copied first and read back afterwards; when anything but the intended stream differs, the copy is put
back (`patch/storage.py`). Needs nothing beyond the standard library.

`patch board-texts <board.PcbDoc> --labels labels.json` (module `patch/pcbtexts.py`): a label names a text and the
fields to write.

```json
[
  {"designator": "R12", "rotation": 90, "height_mm": 0.8, "stroke_mm": 0.15},
  {"text": "REV 2.0", "font": "Times New Roman", "italic": true, "inverted": true, "rect_w_mm": 10.0, "rect_h_mm": 2.2},
  {"text": "1", "component": true, "near_mm": [12.5, 40.0], "stroke_font": "sans_serif"}
]
```

A label must match exactly one text (or `count`); otherwise nothing is written. `--dry-run` says what would change.
`pcbtexts.labels_from_rows(rows, board)` turns a silkscreen placement into the labels of the designators whose
angle or size differs. Afterwards open the board in Altium, look, and save it there.

## Design brief and design run

`brief` keeps the decisions that are agreed before a design starts, one JSON file per project; the 45 decisions
and the reason for each are in `brief.py`. `flow` keeps the state of the run: gates passed, with the evidence and
the time of each. Both files live with the project. See `01_CORE/design_process.md`.

## Live link to Altium

The `altium` commands start `eda-agent` as a child process and speak MCP to it, so nothing here depends
on its code. They need Altium Designer running with the bridge script loop started (`altium start`
asks Altium to start it; the loop stops by itself after ten minutes without a client).

- `altium status` says which Altium and which bridge answered, which project is focused and which
  documents hold unsaved edits.
- `altium crosscheck` asks Altium for the components and the compiled netlist of the open project and
  compares them with what the file readers extract: component comment, footprint and library
  reference, pin names, and the schematic's netlist against the pad nets stored in the board file. It
  checks the readers and the bridge against each other; run it once on a new Altium or eda-agent
  version before relying on either.
- `altium style-check` exports the approved rules (`style export`) and runs them through eda-agent on
  the design as Altium holds it, which is how edits not yet saved come into view. Only part of the
  profile can be measured this way: required parameters, designator prefix per symbol, value
  notation, net-name form and the clearance floor. The other rules are passed along as written
  guidance and are still checked by `check` on the saved files.
- `altium call <tool>` calls any eda-agent tool. A tool that edits the design or opens a dialog is
  refused unless `--allow-write` is given; `app_save_all` and `app_detach`, which save every modified
  document including the person's own unsaved work, need `--allow-save-all` as well.

Calls made through the link never let eda-agent synthesise keyboard or mouse input unless `--allow-ui`
is given, because that input goes to whatever window the person is working in. Set `HWD_EDA_AGENT` to
the command that starts eda-agent when it is not on the path, for example `py -3.11 -m eda_agent`.

### Guarded steps (`live_safe.py`)

A design session works on the live board through `hwdesign.live_safe`, which takes nothing on trust:

| Function | What it guards against |
|---|---|
| `guarded(link.call)` | Refuses the tools that have stopped or hung Altium or overreach (`pcb_set_text_visibility`, `app_save_all`, `app_detach`, the pad-creating library tools), with the reason and what to do instead. |
| `save_board(call, board, backup_folder)` | A save that reports success and leaves a truncated file. Order: the board is in front, every rule has a readable descriptor, File > Save through the menu, the file gets newer, no dialog is left open, the file is read back whole against what it held before, a dated copy is kept. Two kinds of stream come and go in whole saves and are judged otherwise: the numbered streams of embedded 3D models (two equal models are stored once; every model the table lists must be there) and the marks of the last rule check's violations (a clean check leaves them out). |
| `rules_without_descriptor(call)` | A rule with a number in an enumerated field: such a board cannot be saved. Read after every rule edit. |
| `run_drc(call)` | The rule check as counts by rule. |
| `place_copper(call, plan.payload(...))`, `send_in_batches` | Long lists sent in parts and counted: fewer placed than sent raises. A via row must name its net as `net`, a track row as `net_name`; the wrong key is placed without a net and without a word, so it is refused. |
| `with pours_held(call):` | A repour after every edit. With Altium's "Repour Polygons After Modification" at "always" each scripted edit that touches a pour rebuilds it (three seconds a track on a board with two ground pours; a thousand such edits left an Altium that no longer answered). The setting is read, put to "never" for the run and put back afterwards, also when the run fails. |
| `match_tracks(call, board.origin_mil, wanted_tracks(plan))` | A plan drawn as hundreds of single edits. The free tracks of the board in front are compared with the plan net by net and layer by layer, as they are now (`free_tracks`): a net that holds a track the plan does not is taken up on that layer with one request and its planned tracks are placed; elsewhere what is missing is placed. It stops at its time budget and says what is left, so that it can be called again; a count that does not fit raises. |
| `repour(call)` | A repour that does not come back with unsaved work behind it: for after the save, one polygon a request. |
| `transfer_state(call, project, picture=png)` | Whether Design > Import Changes would change the board: "No Differences" or a change order, which is closed again and never executed by this function. With `picture` the change order is photographed first: its grid has no window text, the picture is what tells which changes it lists. The menu is pressed by synthesised input, so the link must be opened with `allow_ui=True`; otherwise the state is `not_run`. |
| `execute_transfer(call, project, picture=png)` | The change order carried out (Execute Changes, Close) and the comparison run again; the picture shows the ticks of its Check and Done columns. For what only a transfer settles: the parameters of a part and its place in the component classes after the part was replaced on the board. Read the list first and save the board before: it executes whatever the list holds. A dialog left open afterwards gives the state `unknown`. |

The offline checks stay the quick ones (`hwd netlist compare`, `hwd review board`, `hwd review saves`); these are
for what only Altium can say.

A plan drawn on the board in front (many tracks taken up and drawn, parts moved a little) goes this way, each
step in a request of its own that ends well inside the time a call may take:

1. A dated copy of the board as it stands (`save_board` when it has unsaved edits, else a copy of the file): it
   is what the result is compared with, and what is gone back to.
2. `with pours_held(call):` for all that follows up to the save.
3. The parts: `pcb_move_components` with `place.payload(...)`. Altium cuts the tracks of their nets anew when
   parts move, so nothing is compared with a file read before this step.
4. The tracks: `match_tracks(call, board.origin_mil, wanted_tracks(fixer.board))`, called again until it answers
   `done`.
5. Vias that move: the old one taken up (`obj_delete` by net and place), the new one placed (`place_copper`),
   its covering by solder mask set as the old one had it (`pcb_set_via_tenting`).
6. Designators and free texts that belong to moved parts (`obj_modify`), read back.
7. `save_board` (label it "before repour"), then `repour(call)`, `run_drc`, and the `save_board` that counts.
8. Proof, on the saved file: `review board` (no finding to correct), `review saves <copy of step 1> <file>` (the
   moved parts, the copper of the nets that were meant, the texts, the pours and nothing else),
   `netlist compare`, and `transfer_state` (no differences).

`AltiumLink.ping()` asks a plain question when `app_ping` gives no reply (`ping_unanswered` in its answer): a
ping that hangs on news of an update is not a dead loop (`../eda-agent/README.md`).

A part replaced on the board (the height of its footprint, a corrected silkscreen) goes this way, and
`04_TOOLS/eda-agent/README.md` says why each step is there: set the footprint in its library and read the library
back (`review saves` of the two library files); `review footprints --part` to see what the refresh would change;
note the part's description; `pcb_update_footprints_from_library`; write the description back; `execute_transfer`
for its parameters and classes; the rule check; `save_board`; `review saves` against the copy made before.

## Using the tools from an AI client

Any agent that can run shell commands can use the command line above. For clients that speak MCP, start
the server with `python 04_TOOLS/hwd.py mcp`. It offers read-only tools: `style_profile`,
`style_pending`, `style_check`, `patterns_find`, `patterns_show`, `sheets_find`, `sheets_show`,
`library_find`, `library_tables`, `library_models`, `library_search`, `library_check`, `library_audit`,
`corpus_list`, `corpus_project`, `inspect_file`, `fabrication_review`, `board_review`, `saves_compare`,
`footprints_review`, `netlist_compare`, `netlist_show`, `brief_check`, `design_run_status`. Profile decisions,
changes to the component database
and the live link to Altium are deliberately not offered over MCP: the first two are made with the
command line, where each leaves a record, and an agent that should act in Altium is given eda-agent's
own server, under that tool's safety rules.

Use the full path of `hwd.py` unless the client starts servers in the repository root. On Linux and macOS
the interpreter is usually `python3`.

Claude Code reads the `.mcp.json` at the repository root. For other clients:

```toml
# Codex CLI: ~/.codex/config.toml
[mcp_servers.hwdesign]
command = "python"
args = ["D:\\path\\to\\Hardware_Design\\04_TOOLS\\hwd.py", "mcp"]
```

```json
// Gemini CLI (~/.gemini/settings.json) and Cursor (.cursor/mcp.json)
{ "mcpServers": { "hwdesign": { "command": "python", "args": ["D:\\path\\to\\Hardware_Design\\04_TOOLS\\hwd.py", "mcp"] } } }
```

```json
// VS Code / GitHub Copilot: .vscode/mcp.json
{ "servers": { "hwdesign": { "type": "stdio", "command": "python", "args": ["D:\\path\\to\\Hardware_Design\\04_TOOLS\\hwd.py", "mcp"] } } }
```

Client configuration formats change; check the client's own documentation if a server does not appear.

## Verification status

- 438 automated tests. 429 build synthetic Altium files, fabrication files and workbooks, make up the suppliers' answers
  and use a stand-in for eda-agent, so they need no real project, no library, no network and no Altium
  (21 of them write a workbook and are skipped where `openpyxl` is missing; one writes through
  Windows' structured storage and is skipped where `pywin32` is missing); 8 run the readers against
  real projects and are skipped unless `HWD_SAMPLE_PROJECTS` is set, and one reads every footprint of a folder
  of real libraries when `HWD_SAMPLE_LIBRARIES` is set:
  `python -m unittest discover -s 04_TOOLS/tests -t 04_TOOLS`
- Tested on Python 3.10, 3.11, 3.13 and 3.14 on Windows.
- Readers were run on five real projects (55 sheets, two- and four-layer boards) saved by recent Altium
  Designer releases, with no read problems.
- For one four-layer board the readers were compared with Altium's own exports made from the same file:
  the NC drill report (12 of 12 hole sizes, 626 of 626 holes), the pick-and-place file (footprint, side
  and rotation equal for 74 of 74 parts) and the bill of materials (comment, part number, manufacturer
  and package equal for 74 of 74 parts).
- The kits of a design were measured on one real two-layer design (ten sheets, 172 parts, 97 nets) and partly on
  others; none of that data is in the repository:
  - net lists: the sheets against the board of that design, no difference; the sheets against the board of a
    second design of 196 nets, no difference in nets (three parts without a footprint). Four older designs use
    structures the reader does not resolve (repeated sheets, harnesses, hidden power pins) and are reported so.
  - symbols: 1179 symbols of the engineer's libraries read with the same pin geometry as an index made earlier
    through Altium; all 27 000 rows of the component database find their symbol.
  - planning: the ten sheets of that design, written as plans, are built and checked in 0.1 s; the planned list
    differs from today's sheets in exactly the two places the design was changed afterwards.
  - routing and ground: a net removed from the saved board and searched again without a clearance finding; no
    ground pad outside the main pour group on the finished board.
  - silkscreen: 158 of 159 designators placed in 9 s with no silkscreen finding of the board review (the one left
    has no room on the hand-finished board either); the glyph tables agree with the text boxes Altium saved to
    0.03 mm.
  - offline patch: all 461 text records of the saved board are found and read; the write itself is tested on
    synthetic boards only.
  - the guarded live steps were used on that board for a rework (parts moved, four nets taken up and placed anew, a
    save read back, the rule check, the state of the transfer): they worked, and the two faults the first live use
    showed (a via placed without its net, a menu that needs synthesised input) are corrected and tested.
  - drawing a sheet through the bridge is tested against a bridge played by the tests; its requests are those of
    the first run, and in this form it has not yet been run against Altium.
  - two saves compared (`review saves`), on the dated copies of that board: a save and the next one of the
    unchanged board, no difference; before and after two parts were given a height, the two height fields and
    nothing else; after those parts had been refreshed from their library, their parameters gone into a variant's
    set and their class membership lost, the same four changes Altium's own comparison then listed; before and
    after two blocks of the board changed places, the 24 parts that moved with their pads, copper, texts and
    logos. Each comparison takes about two seconds.
  - footprint libraries (`altium/pcblib.py`): all 2 105 footprints of the engineer's 22 libraries are read to their
    last record, under the names of the libraries' own tables. Two libraries saved by Altium after one height was
    set in each differ in that height and in nothing a footprint holds, while 215 other footprints of one of them
    had other bytes (new ids of extruded bodies, another order of the models, bytes behind a font name, the cache
    state of pads).
  - parts against their library (`review footprints`), on that board: 138 of 172 parts equal their footprint; 31
    carry a height the library does not give; three carry edits made on the board (mask openings set by hand, a
    silkscreen drawn on the board) that a refresh from the library would undo.
  - a part refreshed from its library on the live board, with the transfer executed afterwards: done once on that
    board for two parts, by the same requests `live_safe.execute_transfer` sends; Altium's comparison then showed
    no difference and `review saves` the two heights alone. The function itself is tested against a bridge played
    by the tests and was run live where nothing differed.
  - pad entries and small steps (`layout/entries.py`, `review board`), on that board after it had been routed to
    "anywhere on the copper of a pad": 136 segments at 120 pads off the middle and 30 sideways steps before; after
    the plan (44 parts moved by 0.005 to 1.3 mm, three vias moved, 467 tracks taken up and 298 drawn, the runs of
    the supply path and of two connectors drawn by hand, about forty pads corrected by `fix_all`) no entry off the middle
    apart from three large pads left by design, and 20 steps, each forced by a pin pitch or a clearance. The plan
    was drawn on the live board with `pours_held` and `match_tracks`, saved, poured again one polygon a request:
    rule check 0, `review board` nothing to correct, `review saves` the moved parts, the meant copper, the texts
    and the pours and nothing else, Altium's comparison no differences. `repour` as a function is tested against
    a bridge played by the tests; the same requests were sent by hand in that run. The first attempt of that run,
    without the pours held, ended in an Altium that no longer answered (`../eda-agent/README.md`).
- Live link, with Altium Designer 26.7.1 and eda-agent 0.8.1, on a sixth real project that is not in
  the corpus: `altium crosscheck` found Altium and the readers in full agreement. Comment, footprint
  and library reference were equal for 116 of 116 components, 369 of 369 pin names were equal, and 330
  of 330 pins were on the same net in the schematic as Altium compiled it and in the board file. 39
  pins alone on their net have no net on the board, as expected for that project's options.
- `altium style-check` ran the mined candidates on that project. 12 of 85 could be measured live; the
  others were passed on as guidance. What it reported was consistent with the offline check.
- Component library: one row fetched through Altium's own database connection equals the same row of
  the index in all 46 named columns, and the row counts of the index equal `SELECT COUNT(*)` through
  the ACE driver for both tables of a 27 000-row workbook.
- The sharing behaviour in "The workbook must not be held open" was measured out of process, with the
  provider and the connection string the DbLib uses. Inside Altium, the call that had stopped the
  script with that error connected normally once the workbook was free.
- Frames: 27 objects (6 blankets, 6 title boxes, 6 titles, 9 notes) were written into one real sheet
  of 39 parts. Altium Designer 26.7.1 opened it, printed every object where it was planned with no
  note wrapped or clipped, compiled the same netlist with the same ERC result as before, and its own
  save kept all 27 objects with their ids. `frames write`, run on a copy of the same sheet with the
  same plan, wrote the same records apart from the random ids; that copy was not opened in Altium.
  The title geometry equals the engineer's reference sheet to the mil. The frame reader ran on 165
  real sheets (429 blankets) without a read problem.
- Component database, on the engineer's own library (27 000 rows; 18 sheets, 16 of them made by the
  tools), with Altium Designer 26.7.1 and `openpyxl` 3.1.5:
  - After the sheets were added and paths, dates and columns rewritten, every cell of the columns the
    tools had not meant to change equalled the original workbook.
  - Altium read all 18 tables through its own connection and returned rows by key from an older and
    from a new sheet, among them a row `lib add` had written a minute earlier, with its symbol and
    footprint, and cells `lib refresh` had written.
  - `lib refresh` wrote stock and price for 2 282 rows in one run and for 3 876 in a later one, which
    also filled in 1 566 makers. Cell-by-cell comparisons with the copies kept before showed changes in
    the supply columns of those rows and in maker cells that had read `Unknown`, and nowhere else.
  - LCSC was asked for 3 876 rows. For 3 839 of the 3 840 it still lists, the part number LCSC gives
    for the LCSC number equals the row's; the one that differs does so in a remark in brackets. 36 are
    no longer listed.
  - `lib link-lcsc` looked up 303 part numbers that had no LCSC number: 301 had exactly one listing,
    one had two, one none. LCSC's product service then gave the same part number for all 298 of them
    it was asked for.
  - Compared with the workbook as it was before any of this, no part number was lost; 58 repeated
    part numbers had been merged into one row each.
  - `lib add`, `lib search`, `lib models`, `lib check` and `lib audit` were each run on that library
    and on one real project.
- Footprint libraries: one library of 2 065 footprints (238 MB) was divided into 19 libraries by kind
  with eda-agent's `lib_move_footprints` (copy, source kept). Read back from the files, every footprint
  is in exactly one new library and equals its original in pad names, positions, sizes and holes, in
  the count of every kind of primitive, and in the name and checksum of each embedded 3D model. The
  largest new library is 75 MB, sixteen are under 10 MB.
- Symbols against footprints, for the 224 pairs of symbol and footprint the database names: every pin
  number has a pad in all of them. For 88 pairs LCSC's own symbol and footprint of a part were fetched
  (EasyEDA's library, through eda-agent's converter) and compared: 65 answered, and they brought out
  three wrong rows (two SOT-23 transistors on a symbol numbered C-B-E, a through-hole part on a
  surface-mount land pattern), one row that could not be corrected for lack of a symbol and was
  removed, and one symbol of the library whose terminal names disagree with the maker's datasheet.
  Diode polarity was checked by drawing the footprints: the silkscreen marks pad 2 and the symbols
  have the cathode on pin 2. This comparison was made with the readers in a session; it is not yet a
  command of the tools.
- **Not verified:** placing a part of a new sheet from the DbLib into a schematic (Altium reading the
  table and the row is verified; the placement is not). The symbol pins and land patterns of rows
  added from LCSC against the manufacturers' datasheets: the rows say so. `lib add` for a part entered
  by hand and `lib set` on the real library (both are covered by tests only).
- **Not verified:** any edit made through eda-agent (placing, wiring, importing a sheet, saving). The
  link can pass such calls on; none has been exercised from this repository yet.

- `fab review` was run on the fabrication files of one two-layer board written by Altium Designer 26.7.1
  (nine Gerber layers, three drill files, 287 holes). Its findings were compared with pictures drawn
  from the same files by a separate program and with the board in Altium; every finding was a real
  fault, and after the board was corrected it reported none. It has not been run on files of another
  CAD program, on inch files of a real board, or on boards with more than two layers (inner layers are
  not read).

Maturity: **Draft**. The readers are verified as above; the mined conventions are only as representative
as the projects given; no rule has engineering authority until the engineer approves it.

## Known limits

- The net list reader does not resolve signal harnesses, buses, off-sheet connectors, repeated sheets and hidden
  power pins; it names them in its notes. Parameters, classes and rooms are compared by Altium only.
- The routing kit is for two-layer boards on a 0.1 mm raster; the ground model is a model: Altium's pours and its
  rule check stay the judges. The silkscreen kit places text at 0, 90, 180 and 270 degrees and knows two stroke
  fonts; a part that does not fill its box needs its body given (`body_shapes`, `open_parts`).
- `layout/entries.py` draws at most three segments from a corner up to three corners before the pad; what needs
  more room is left and named, and is drawn by hand or solved by moving a part. It does not move vias or groups of
  parts by itself, takes pads as rectangles or ovals, and knows nothing of pairs that must stay together
  (differential pairs, RF lines: name their pads in `protect`). `nudge` moves one part at a time. A step that is
  left is not always a fault: two parts of different pin pitch can have only one of their two links straight.
- An offline patch needs the document closed in Altium; a document that is open there is written over at the next
  save. Text places are not patched offline: the bridge writes them.
- `review saves` does not compare dimensions, embedded fonts or the view and options of the board record.
  `review footprints` does not compare parts on the bottom side or the pad stack between top and bottom, and takes a
  mask opening that follows the rule as equal whatever the rule gives.
- Circuit patterns need a board file. A schematic-only project yields style observations but no netlist.
- The sheet catalogue describes sheets; it does not copy them. Bringing a sheet into a new project is
  done in Altium or through the bridge, and the reused circuit still has to be re-checked.
- The live style check covers only the rules eda-agent's rule engine can express; `check` on the saved
  files remains the complete one. The live commands were exercised on saved documents only.
- eda-agent is experimental third-party software. A call it marks read-only can still stop Altium's
  script engine with an error box; see `../eda-agent/README.md` for what was observed.
- The refusal of a call on a held workbook works on Windows and for Excel workbooks only.
- Binary layouts were established on current Altium Designer files. Older files (before the V9 layer
  stack) fall back to the legacy layer chain; other differences are reported in `warnings`, not guessed.
- Component positions are footprint origins, not body centres. Routed length counts tracks, not arcs.
- Only board-wide design rules (scope `All`) are mined. Rules scoped to classes or rooms are extracted
  into the corpus but not turned into conventions.
- Variants are not applied: every component in the schematic is counted.
- Database libraries are read from, and written as, Excel workbooks only.
- LCSC and JLCPCB are asked through the services behind their web pages. These are not published
  interfaces: they can change or refuse, and they were unreachable for a minute or two several times
  while the tools were tried. Mouser and DigiKey are not asked at all; their numbers are typed in.
- What LCSC lists is the distributor's word. `lib add` cannot tell whether the symbol's pins and the
  land pattern fit the part, and the tools do not draw symbols or footprints.
- "High stock" is taken as 100 000 pieces or more, and "a maker of acceptable quality" as a maker on a
  list proposed by the tool. Both are the tool's reading of the engineer's rule until he gives his own.
- Stock and price are numbers of one day (`LCSC_Stock_Date`). Altium copies the columns of a row to
  the placed component as parameters, so a schematic carries the numbers of the day the part was placed.
- `lib audit` knows a part by the key Altium stored on the component when it was placed from the
  DbLib. A part placed from another library is reported as such even when the same part number is in
  the database. Variants are not applied.
- Only a workbook is supported as the database. Paths to symbol and footprint libraries are written
  as absolute paths: a library folder that is moved needs them rewritten.
- Placement and routing judgement (loop areas, return paths, grouping) is not measured. Capture those as
  explicit instructions with `style add`.
- `frames write` only adds, and only to a sheet that has no blanket yet: moving, resizing or removing a
  frame is done in Altium. It cannot know whether Altium has the sheet open; written under an open
  document, the frames are lost at Altium's next save. It was exercised on Altium Designer 26.7.1 only.
- `frames check` places a part by its origin, not by its drawn outline, and knows nothing about what
  a note says: whether a text is a description or a warning is the designer's judgement.

## Adding a convention

Add an observation in `observe.py` (a key, a value, where it was seen) and a `Spec` that says how to
aggregate it and how to word it. The miner, the report, the profile and the checker pick it up; nothing
else needs to change. Add a test in `04_TOOLS/tests/`.
