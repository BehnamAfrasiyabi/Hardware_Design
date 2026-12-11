# Contributing

Preserve technical accuracy, traceability, and portability. Prefer primary sources. Never add fabricated or unverified specifications.

Every skill must define purpose, scope, prerequisites, inputs, workflow, engineering checks, outputs, acceptance criteria, stop conditions, and references.

For each reference record title, issuer/manufacturer, document number, revision/date, URL, access date, and exact parameter/claim supported. Record errata and conflicts.

Review changes for correct units/equations, worst-case analysis, safety/EMC/security/manufacturing implications, reproducibility, and honest test status.

## Tools

Code under `04_TOOLS/hwdesign` uses only the Python standard library and must run on Python 3.9 and later. There are two exceptions, each imported where it is called and nowhere else: the writer behind `frames write` needs `pywin32`, and the writer of the component database (`libdb.Database`) needs `openpyxl`. Tests that need either are skipped where it is missing. Run the tests before proposing a change:

```
python -m unittest discover -s 04_TOOLS/tests -t 04_TOOLS
```

A change to a file reader should also be run against real projects by setting `HWD_SAMPLE_PROJECTS` to a folder that holds some. Tests build synthetic Altium files; never add a real design file as a fixture.

Code that reads a file the engineer's Altium also uses, the component library's workbook above all, takes a snapshot and lets go: see `04_TOOLS/hwdesign/filelock.py` for why. Tests of the live link use the stand-in server in `04_TOOLS/tests/fake_eda_agent.py`; no test may need a running Altium.

Code that writes into an Altium file is the exception and stays one command (`frames write`): it only appends records of a form copied from files Altium wrote, keeps a copy of the file, reads its own result back, and is tried in Altium on a real sheet before its claim in the README is changed.

Code that writes the component database goes through `libdb.Database` and nothing else: the workbook is changed as a snapshot in memory, written beside the original, read back with the standard-library reader and compared cell by cell, and only then moved into place, with a dated copy kept. A numeric column holds numbers or nothing. No tool sets `Preferred` unasked, and no tool writes stock, a price or a distributor's number that did not come from the supplier's own answer or from the person at the keyboard.

No test may reach a supplier: answers are made up in the shape the services give them and passed in (`fetch=`), or `suppliers.http_json` is replaced. The supplier services are not published interfaces; code that asks them spaces its requests, retries, keeps the answers, and reports a service that does not answer instead of guessing.

## Private data

This repository is public. Never commit native Altium files, anything from `_private/`, or text copied from a mining report, a corpus record or a circuit pattern. The style profile holds decisions and evidence counts only. Check `git status` before every commit, and run `python 04_TOOLS/hwd.py doctor` if in doubt.
