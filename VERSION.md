# Version

- Repository version: 0.6.0
- Status: Design-memory tools, a live link to Altium and component-database tools added; the style profile holds 35 rules, all stated by the engineer (six on schematic sheets, nine on parts and the library, fifteen on the board, five on the process), and no mined convention is approved yet; drawing through the bridge was exercised on one private project, not validated; the database tools were tried on the engineer's own library; a review of fabrication files (Gerber, drill) was added and run on one private two-layer board; the design run (brief, gates, the designer's own review) was written down after that board, with a board review that was run on it and on six earlier boards of the engineer; the drawing and routing kits of that run are not in the repository yet
- Date: 2026-12-11
- Format: Markdown-first, vendor-neutral, with Python tools that need only the standard library for reading. Two writers need a package: `frames write` needs `pywin32` on Windows, and the commands that change the component database need `openpyxl`.
- Tools: `hwdesign` 0.3.0 (`04_TOOLS/`), Draft.

MAJOR: incompatible core workflow or skill contract changes. MINOR: new skills/domains/templates or significant compatible capability. PATCH: corrections and clarifications.

A skill is not mature until reviewed and validated against representative projects. Third-party source maturity does not transfer automatically.
