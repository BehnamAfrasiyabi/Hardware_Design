"""Where the tools keep their data.

Two places are used, and they are deliberately different:

* the **repository** holds what is safe to publish: the tools, the skills and
  the style profile the engineer has approved;
* the **workspace** holds everything extracted from real projects: the corpus,
  the mined proposals with their evidence, the circuit patterns and the parts
  index. Real projects carry client names, file paths and circuit details, so
  the workspace is never committed.

By default the workspace is ``_private/`` inside the repository, which
``.gitignore`` excludes. Set ``HWD_WORKSPACE`` or pass ``--workspace`` to keep
it somewhere else.

The profile is ``01_CORE/style_profile.json`` unless ``HWD_PROFILE`` or
``--profile`` names another file. A second profile is how a second house
style is kept, for example an employer's conventions beside the engineer's own.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any, Optional

REPOSITORY_VARIABLE = "HWD_REPOSITORY"
# The package lives in <repository>/04_TOOLS/hwdesign. When it is installed
# somewhere else, HWD_REPOSITORY says where the repository is.
REPOSITORY_ROOT = (
    Path(os.environ[REPOSITORY_VARIABLE]).expanduser().resolve()
    if os.environ.get(REPOSITORY_VARIABLE)
    else Path(__file__).resolve().parents[2]
)
DEFAULT_WORKSPACE_NAME = "_private"
WORKSPACE_VARIABLE = "HWD_WORKSPACE"
PROFILE_VARIABLE = "HWD_PROFILE"

PROFILE_JSON = Path("01_CORE") / "style_profile.json"


def resolve_workspace(explicit: Optional[str] = None) -> Path:
    """Return the workspace folder, without creating it."""
    if explicit:
        return Path(explicit).expanduser().resolve()
    from_environment = os.environ.get(WORKSPACE_VARIABLE)
    if from_environment:
        return Path(from_environment).expanduser().resolve()
    return REPOSITORY_ROOT / DEFAULT_WORKSPACE_NAME


_profile_override: Optional[Path] = None


def use_profile(path: Optional[str]) -> None:
    """Select the profile file for this run; ``None`` returns to the default."""
    global _profile_override
    _profile_override = Path(path).expanduser().resolve() if path else None


def profile_json_path() -> Path:
    if _profile_override is not None:
        return _profile_override
    from_environment = os.environ.get(PROFILE_VARIABLE)
    if from_environment:
        return Path(from_environment).expanduser().resolve()
    return REPOSITORY_ROOT / PROFILE_JSON


def profile_markdown_path() -> Path:
    """The rendered profile sits beside its JSON, with the same name."""
    return profile_json_path().with_suffix(".md")


def read_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def git_ignores(path: Path) -> Optional[bool]:
    """Say whether this repository's git ignores ``path``.

    Returns ``None`` when that cannot be decided: git is not installed, or
    the repository folder is not a git work tree (a downloaded copy).
    """
    command = ["git", "-C", str(REPOSITORY_ROOT)]
    try:
        inside = subprocess.run(command + ["rev-parse", "--is-inside-work-tree"], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None
    if inside.returncode != 0 or inside.stdout.strip() != "true":
        return None
    try:
        result = subprocess.run(command + ["check-ignore", "-q", str(path)], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode == 0:
        return True
    if result.returncode == 1:
        return False
    return None


def workspace_is_private(workspace: Path) -> Optional[bool]:
    """True when the workspace cannot be committed to this repository.

    A workspace outside the repository folder is private. One inside it is
    private only while git ignores it; ``None`` means git could not say.
    """
    if not _inside_repository(workspace):
        return True
    return git_ignores(workspace / "corpus" / "index.json")


def _inside_repository(path: Path) -> bool:
    try:
        path.resolve().relative_to(REPOSITORY_ROOT)
    except ValueError:
        return False
    return True
