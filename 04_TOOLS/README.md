# Tools

Tool-specific procedures state supported versions, prerequisites, inputs, actions, outputs, limitations, and validation.

- `hwdesign/` with the launcher `hwd.py`: design-memory tools. Read Altium projects offline, mine the conventions they share, record the ones the engineer approves, check new designs against them, look up past circuits, reusable sheets and library parts, cross-check a live Altium session against the files, write the block frames, titles and notes of a schematic sheet, and keep the engineer's component database: search it in his order of choice, add the parts a design needs from LCSC, refresh stock and price, audit a design against it, and review the Gerber and drill files of a finished board for what a DRC does not show. Python standard library only, except that writing frames needs `pywin32` and writing the component database needs `openpyxl`. See `hwdesign/README.md`. Tests in `tests/`.
- `eda-agent/`: live Altium/KiCad/EasyEDA MCP bridge and autonomous design skill. Experimental; evaluate on disposable copies first. `eda-agent/README.md` records what was observed with it here, including the known issues.
- `altium/`: Altium Designer scripts, SDK and project automation guidance.
- `simulation/`: SPICE/model selection, setup, convergence, result review.
- `automation/`: scripts, reproducible environments, CI, file conversion.

The two Altium tools complement each other: `eda-agent` acts inside a running Altium session, `hwdesign` knows how this engineer's designs are built and verifies that a result follows suit. Neither supplies engineering judgement.

Never claim a tool action succeeded unless it was actually run and its output inspected.
