# Tools

Tool-specific procedures state supported versions, prerequisites, inputs, actions, outputs, limitations, and validation.

| Folder | What it is |
|---|---|
| `hwd.py`, `hwdesign/` | The design tools of this repository, one command line (`python 04_TOOLS/hwd.py --help`) and one Python package. `hwdesign/README.md` describes every command and module. |
| `tests/` | Their tests: `python -m unittest discover -s 04_TOOLS/tests -t 04_TOOLS`. They build their own small Altium files and need no project, no library and no Altium. |
| `eda-agent/` | The bridge to a running Altium (third-party MCP server). `eda-agent/README.md` holds what was observed with it here: every trap that has cost time, and how it is installed. Its source is kept in `eda-agent/source/` on the machine that uses it and is not part of this repository. |
| `altium/` | Notes on Altium Designer scripts, SDK and project automation. |

What `hwdesign` does, by stage of a design run (`01_CORE/design_process.md`):

| Stage | Tools |
|---|---|
| Before the start | `brief` (the decisions agreed before a design starts), `flow` (gates of the run with their evidence) |
| Memory of earlier designs | `corpus`, `style`, `check`, `patterns`, `sheets`, `frames` |
| Parts | `lib ...`: the component database, searched in the engineer's order of choice, grown from LCSC, audited; `lib pins`: where the pins of a symbol end |
| Schematic | `hwdesign/schematic`: a sheet planned and checked as data, drawn through the bridge and read back; `netlist show` / `netlist compare`: sheets, board and plan pin by pin without Altium |
| Board | `hwdesign/layout`: placement, routing, the way tracks meet their pads, ground, silkscreen planned on the saved board and judged before they are placed; `review board`: the saved board measured against the engineer's limits; `patch board-texts` |
| Changes to a finished board or library | `review saves`: two saves of a board or of a footprint library compared by what they hold, the proof that an edit changed only what it was meant to; `review footprints`: every part of a board against the footprint of its library |
| Live Altium | `altium ...` (status, cross-check, style check) and `hwdesign/live_safe.py`: guarded steps that prove their own result, and a plan drawn on the board in front with the pours held |
| After the engineer has made outputs | `fab review`: Gerber and drill files read back for what a rule check does not show |

The two Altium tools complement each other: `eda-agent` acts inside a running Altium session, `hwdesign` knows how this engineer's designs are built, plans the work as data and verifies the result. Neither supplies engineering judgement.

Reading needs only the Python standard library. Packages are needed where named in `hwdesign/README.md`: `pywin32` (block frames), `openpyxl` (component database), `numpy` (routing and silkscreen kits).

Never claim a tool action succeeded unless it was actually run and its output inspected.
