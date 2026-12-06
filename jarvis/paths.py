"""Where the core checkout this package runs from keeps its trees, and which repository its git
calls read."""

from __future__ import annotations

import functools
import os
import subprocess
from pathlib import Path

# The core checkout: the package lives at <core>/jarvis/.
PRODUCT_ROOT = Path(__file__).resolve().parents[1]


def core_root() -> Path:
    """The core whose tree (core/) an env reads: the checkout running this code. The CLI
    hands off to the checkout at the env's pin and instance CI runs the pinned core, so this is
    always the core the env pins. An instance repository never holds core's trees itself."""
    return PRODUCT_ROOT


def cache_dir() -> Path:
    """Where the CLI keeps its checkouts: $XDG_CACHE_HOME/jarvis, default ~/.cache/jarvis."""
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "jarvis"


@functools.cache
def _repository_variables() -> frozenset[str]:
    """The variables that point git at a repository, as git lists them, less the two that carry
    config, which git itself passes on when it runs in another repository (a submodule's)."""
    proc = subprocess.run(["git", "rev-parse", "--local-env-vars"], capture_output=True, text=True, check=False)
    return frozenset(proc.stdout.split()) - {"GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT"}


def git_env() -> dict[str, str]:
    """This process's environment, for a git call that names its repository, without the variables
    that point git at another. A git hook exports its own repository's (a linked worktree's absolute
    GIT_DIR and GIT_INDEX_FILE): a call that kept them acted there, and git init re-made it bare."""
    unset = _repository_variables()
    return {key: value for key, value in os.environ.items() if key not in unset}
