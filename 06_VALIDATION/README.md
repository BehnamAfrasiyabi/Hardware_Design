# Validation

Validation records must distinguish planned, executed, passed, failed, blocked, and waived checks. Store setup, tool/instrument versions, configurations, raw evidence, acceptance criteria, actual results, and issue references. A checklist is not proof a check was completed.

## Validating the tools

- Unit and end-to-end tests: `python -m unittest discover -s 04_TOOLS/tests -t 04_TOOLS`.
- Readers against real projects: set `HWD_SAMPLE_PROJECTS` to a folder of Altium projects and run the same command.
- A design against the approved style: `python 04_TOOLS/hwd.py check <project.PrjPcb>`. A pass means the design follows the recorded conventions. It is not evidence of electrical correctness; ERC, DRC, calculation review and physical tests remain separate checks with their own records.
- The live bridge against the files: with the project open in Altium, `python 04_TOOLS/hwd.py altium crosscheck`. Agreement means Altium's compiled view and the file readers describe the same design; repeat it after an Altium or eda-agent update. It says nothing about edits made through the bridge, which need their own check on a disposable project.
- The verification already performed is summarised in `04_TOOLS/hwdesign/README.md`, section "Verification status".
