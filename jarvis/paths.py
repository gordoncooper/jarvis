"""Where the core checkout this package runs from keeps its trees, and which repository its git calls read."""

from __future__ import annotations

import functools
import os
import subprocess
from pathlib import Path

# The core checkout: the package lives at <core>/jarvis/.
PRODUCT_ROOT = Path(__file__).resolve().parents[1]


def core_root() -> Path:
    """The core whose tree (core/) an env reads: the checkout running this code, which is always the env's pin."""
    return PRODUCT_ROOT


def cache_dir() -> Path:
    """Where the CLI keeps its checkouts: $XDG_CACHE_HOME/jarvis, default ~/.cache/jarvis."""
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "jarvis"


@functools.cache
def _repository_variables() -> frozenset[str]:
    """The variables that point git at a repository, less the two that carry config, which git passes on itself."""
    proc = subprocess.run(["git", "rev-parse", "--local-env-vars"], capture_output=True, text=True, check=False)
    return frozenset(proc.stdout.split()) - {"GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT"}


def git_env() -> dict[str, str]:
    """This process's environment for a git call that names its repository, less the variables that point git elsewhere."""
    # A git hook exports its own repository's (a linked worktree's GIT_DIR and GIT_INDEX_FILE): a call that kept them
    # acted there, and git init re-made it bare.
    unset = _repository_variables()
    return {key: value for key, value in os.environ.items() if key not in unset}
