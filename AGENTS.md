# Hardware Design Agent Entry Point

This repository is the shared source of truth for hardware engineering rules and Behnam's approved design conventions. Before substantial hardware work in this repository:

1. Read `AI_INSTRUCTIONS.md`, `01_CORE/engineer_profile.md` and `01_CORE/style_profile.md`.
2. Follow the evidence, safety, standards, and approval rules in `01_CORE/`.
3. Load only the lifecycle and specialist skills needed for the task, starting from `SKILL.md`.
4. Use the design-memory tools: `python 04_TOOLS/hwd.py --help`. Look up reusable sheets, past circuits and library parts before designing, and run `check` on a project after editing it. Before acting in a running Altium through `04_TOOLS/eda-agent`, read its README and follow "Working through a live bridge" in `03_SKILLS/10_design_from_memory/SKILL.md`.
5. Record consequential decisions and corrections with the templates in `05_TEMPLATES/`.
6. Do not invent personal preferences. Mark unapproved inferences `PROPOSED`; only Behnam-approved rules are normative, and only Behnam approves them.
7. Never commit or quote anything from `_private/` or any native Altium file. This repository is public.

Tests for the tools: `python -m unittest discover -s 04_TOOLS/tests -t 04_TOOLS`.

Keep this adapter short. Put engineering knowledge in the canonical files above so all agents receive the same rules.
