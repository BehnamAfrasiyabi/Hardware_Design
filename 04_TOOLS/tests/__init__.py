"""Tests for the hwdesign tools.

Run from the repository root:

    python -m unittest discover -s 04_TOOLS/tests -t 04_TOOLS

The tests build small synthetic Altium files and workbooks and make up the
suppliers' answers, so they need no real project, no library and no network,
and publish no design data. Tests that write a workbook are skipped where
``openpyxl`` is not installed. ``test_real_projects`` checks the readers against
real projects when the environment variable ``HWD_SAMPLE_PROJECTS`` names a
folder that holds some; it is skipped otherwise.
"""
