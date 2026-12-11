# Component Research and Selection
Status: Draft — expanded workflow; requires review against representative projects.

## Purpose
Select exact, orderable components using authoritative evidence, worst-case suitability, lifecycle risk, manufacturability, and project sourcing constraints.

## Required inputs
Approved requirements and interface limits; schematic function; operating/environmental conditions; package and assembly constraints; target lifecycle/volume/cost; approved vendors and sourcing policy; library conventions. For this engineer the sourcing policy and the library are rules of `01_CORE/style_profile.md` (`PARTS.SOURCES`, `PARTS.STOCK_AND_PRICE`, `PARTS.LIBRARY`, `PARTS.LIBRARY_GROWS`), and the tools for both are the `lib` commands of `04_TOOLS/hwdesign` (see "Component database" in `04_TOOLS/hwdesign/README.md`).

## Procedure
1. Translate each circuit function into a component specification: electrical range, precision, bandwidth, noise, transient behavior, thermal limits, package, pinout, reliability, qualification, lifecycle, and cost.
2. Search manufacturer product pages, datasheets, errata, reference designs, application notes, and package/land-pattern documents. Distributor listings are useful for orderability, not as sole authority for electrical claims.
3. Verify the exact full manufacturer part number (MPN) including suffixes, package, temperature grade, tape/reel, voltage option, memory density, speed grade, and qualification. Never transfer evidence from a similar family member without confirming applicability.
4. Build a comparison matrix using the parameters that decide the design. Include min/typ/max and test conditions, not just typical values. Explain why each candidate passes or fails.
5. Check absolute maximum ratings separately from recommended operating conditions. Evaluate startup, shutdown, sequencing, transients, load steps, fault states, temperature corners, tolerance stack-up, aging, and derating where relevant.
6. Check ecosystem compatibility: logic thresholds, drive strength, pull-ups, clocking, reset, boot straps, package pin mapping, thermal pad, required passives, firmware support, programming/debug, and reference-layout constraints.
7. Verify package drawing and land pattern. Record dimensions, pitch, pad geometry, exposed pad/via needs, polarity/pin-1 marker, courtyard and assembly constraints. Do not create a footprint from a distributor thumbnail.
8. Assess lifecycle and procurement. Record lifecycle status, authorized source, stock/lead-time observation date, MOQ, alternates, country/region constraints, and single-source exposure. Stock is volatile and must be timestamped.
9. Apply the engineer's sourcing policy. He chooses on LCSC first, then Mouser, then DigiKey, and takes parts that LCSC holds in high stock at a lower price, of a quality he accepts. This is a sourcing preference, not permission to choose an electrically inferior substitute: first fix what the circuit needs (steps 1 to 7), then choose among the parts that meet it.
   - Look in his database first: `python 04_TOOLS/hwd.py lib find …`. It lists the matching rows in his order of choice: the part he marked as preferred, a part he used before, high stock at LCSC, the lower price. Narrow the search to the electrical requirement (`--where`, `--contains`) before reading the order.
   - When the database has no suitable part, look on LCSC: `lib search <part number or words>`, then `lib lcsc <C…>` for the parameters, the datasheet and the price breaks of a candidate. A maker marked `?` is not on the list of accepted makers: propose such a part only with that said, and let the engineer decide.
   - Only when LCSC does not list a suitable part, or lists it without stock, go to Mouser and then DigiKey, and take the part numbers and data from their pages by hand.
   - Stock and price in the database carry the day they were read (`LCSC_Stock_Date`). Read them again (`lib refresh --where PartNumber=<part>`, or `lib lcsc <C…> --fresh`) before relying on them for a purchase.
10. Select primary and fallback parts. Define whether alternates are pin-to-pin, footprint-compatible, firmware-compatible, or require redesign. Record qualification and approval status.
11. Add the selected part to the engineer's component database when it is not there, as part of the design that needs it; do not place a part from anywhere else.
   - Find the symbol and the footprint in his library: `lib models <words>`. Compare the symbol's pins and the footprint's land pattern with the datasheet (step 7). If the library has none that fits, one has to be drawn in the library's `SchLib` or `PcbLib` folder first: say so and stop there for that part.
   - Add the row: `lib add --lcsc <C…> --symbol <name> --symbol-library <file.SchLib> --footprint <name>`, first with `--dry-run` to read the row. For a part LCSC does not list: `lib add --part-number <MPN> --sheet <sheet> --manufacturer … --description … --mouser <number>`.
   - The command writes what LCSC says of the part and marks the row as not yet checked against the datasheet. When you have checked the part number, the pins and the land pattern against the manufacturer's datasheet, record that: `lib set <PartNumber> "Record_Status=…"` naming the datasheet revision and the date.
   - Run `lib check`. `Preferred` is the engineer's own mark: never set it for him.
12. Make sure of the symbol and the footprint before the part is used (`PARTS.MODEL_CORRECTNESS`). This is not optional, and it is where reused library parts go wrong:
   - Every pin number of the symbol has a pad of that number in the footprint, and no pad that carries current is left without a pin.
   - The pin numbers carry the functions the datasheet gives them for this package. A generic symbol (`NPN`, `PNP`, `MOSFET-N`, `MOSFET-P`, a plain diode) has one pin order, and packages differ: a SOT-23 transistor is B-E-C, a TO-92 one may be E-B-C or C-B-E, a TO-220 MOSFET is G-D-S while a SOT-23 one is G-S-D. Use a symbol whose numbers fit the package, or have one drawn.
   - Polarity: the pad the silkscreen marks is the pin the symbol calls cathode (diodes, LEDs) or pin 1 (ICs, connectors, polarised capacitors).
   - The footprint is of the package variant that is bought: through-hole or surface-mount, the lead form, the pitch, the row spacing, an exposed pad.
   - The land pattern is compared with the datasheet's recommended one. Where the datasheet cannot be had, a second source (LCSC's own footprint of the part) is a check, not an authority.
   - Record what was checked, and when, in the row's `Model_Check`: `lib set <PartNumber> "Model_Check=…"`. A row whose `Model_Check` says `CHECK` or `MISMATCH`, or that names a footprint the library does not have, is not placed until it is put right.

## Required evidence record
MPN; manufacturer; function; datasheet revision/date and page/table; operating and absolute limits; package drawing; land-pattern source; critical calculated margins; lifecycle; dated distributor links/order codes; approved alternate mapping; known errata; unresolved risks; reviewer.

## Quality gate
No selected part relies solely on an AI answer, search snippet, or distributor summary. Exact MPN and suffix match every cited source. Critical limits are checked at relevant corners. Footprint and pin numbering are verified. Availability claims include an observation date. No alternate is called drop-in unless every relevant pin, electrical, thermal, mechanical, and firmware dependency is checked.

## Agent constraints
Never fabricate MPNs, stock, prices, datasheet pages, qualification status, or footprints. If a primary source cannot be accessed, mark the item unverified. Do not silently replace an approved component; provide impact analysis and request approval.

A row of the component database is a catalogue entry, and what `lib search` and `lib add` report is the distributor's listing: enough for orderability, stock and price, not for electrical claims. Never type stock, price or an LCSC, Mouser or DigiKey number from memory into the database; they come from the supplier, through the tools or from the page you read, with the day. Never edit the workbook with a spreadsheet library of your own or while it is open in Excel: use the `lib` commands, which keep a copy and prove what they wrote.
