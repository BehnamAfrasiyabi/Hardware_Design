# Version

- Repository version: 0.7.3
- Status: Design-memory tools, a live link to Altium and component-database tools; the style profile holds 37 rules, all stated by the engineer (six on schematic sheets, nine on parts and the library, seventeen on the board, five on the process), and no mined convention is approved yet. The design run (brief, gates, the designer's own review, hand-over; the outputs are the engineer's) is written down. The kits a design is made with are in the repository, each with tests: net lists of sheets, board and plan and their comparison; the planning model of a sheet and its drawing through the bridge; the routing kit, tracks brought to the middle of their pads, ground and stitching; the silkscreen placer; offline patches of board texts; guarded steps on the live board and a plan drawn on it with the pours held; two saves of a board or of a footprint library compared by what they hold, and the parts of a board against their library footprints. They were measured on one private two-layer design of ten sheets, 172 parts and 97 nets (and the net lists on a second one of 196 nets); the drawing and the guarded steps are tested against a bridge played by the tests, their live use was exercised in the first run in their earlier, private form.
- Date: 2026-12-12
- Format: Markdown-first, vendor-neutral, with Python tools that need only the standard library for reading. `frames write` needs `pywin32` on Windows, the commands that change the component database need `openpyxl`, the routing and silkscreen kits need `numpy` (`scipy` when installed).
- Tools: `hwdesign` 0.5.3 (`04_TOOLS/`), Draft.

MAJOR: incompatible core workflow or skill contract changes. MINOR: new skills/domains/templates or significant compatible capability. PATCH: corrections and clarifications.

A skill is not mature until reviewed and validated against representative projects. Third-party source maturity does not transfer automatically.
