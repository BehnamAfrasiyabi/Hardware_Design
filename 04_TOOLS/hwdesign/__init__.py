"""hwdesign: design-memory tools for Altium Designer projects.

The package reads native Altium files without a running Altium, turns approved
example projects into a structured corpus, mines repeatable conventions from
that corpus, and checks new designs against the conventions the engineer has
approved.

It can also speak to a running Altium through the eda-agent MCP server, to
compare what that bridge reports with the files and to run the approved rules
on the design that is open.

It keeps the engineer's component database as well, the workbook behind his
Altium DbLib: parts are found in his order of choice, added from LCSC or by
hand with the symbol and footprint to place, refreshed with stock and price,
and a design is audited against them.

The fabrication files of a finished board (Gerber layers, drill files) are read
and checked for what a design-rule check does not show.

A design run is kept in step: the brief of what is agreed before the start, the
gates of the run with their evidence, and a review of the saved board against the
engineer's limits, as a senior reviewer looks at it after the rule check.

A design is made as data before it is drawn: net lists of sheets, board and plan
compared without Altium (``altium.netlist``), a sheet planned from the symbols of
the library and drawn through the bridge (``schematic``), copper, ground and
silkscreen planned on the saved board (``layout``), the few fields the bridge
cannot write patched into the closed file (``patch``), and guarded steps on the
live board (``live_safe``).

Reading needs only the Python standard library (Python 3.9+). Packages are
imported where they are needed: block frames into a schematic sheet
(``pywin32``), the component database's workbook (``openpyxl``), the routing and
silkscreen kits (``numpy``; ``scipy`` when installed).
"""

__version__ = "0.5.1"
