"""The env's core pin: a command acts on an env only with the core the env deploys.

An env pins core with core_git_ref in values/cluster-vars.yaml: a tag (refs/tags/<tag>), or a
branch it follows. A checkout at another commit, or with uncommitted changes to tracked files,
would act with code the cluster does not run, so the jarvis CLI runs the pinned ref instead
(jarvis/cli/core.py) and says why when --core runs another checkout. A branch moves, so no
checkout is its pin by a local branch of its name: the CLI fetches its tip.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import yaml

from jarvis.paths import git_env

TAG_PREFIX = "refs/tags/"


class PinError(Exception):
    pass


def _git(core_root: Path, *args: str) -> str | None:
    proc = subprocess.run(["git", "-C", str(core_root), *args], capture_output=True, text=True, check=False, env=git_env())
    return proc.stdout.strip() if proc.returncode == 0 else None


def core_pin(env_dir: Path) -> tuple[str, str | None]:
    """The env's core_git_ref, and its core_git_repo_url or None, from one read of its cluster-vars."""
    path = env_dir / "values" / "cluster-vars.yaml"
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise PinError(f"{path}: unreadable ({exc})") from exc
    data = data if isinstance(data, dict) else {}
    ref, url = data.get("core_git_ref"), data.get("core_git_repo_url")
    if not isinstance(ref, str) or not ref.strip():
        raise PinError(f"{path}: core_git_ref is not set")
    return ref.strip(), url.strip() if isinstance(url, str) and url.strip() else None


def pin_problem(core_root: Path, env: str, ref: str) -> str | None:
    """Why the core checkout is not the env's pin (ref), or None when it is."""
    if not ref.startswith(TAG_PREFIX):
        return f"{env} follows {ref}, whose tip this checkout may not be"
    name = ref.removeprefix(TAG_PREFIX)
    pinned = _git(core_root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    if pinned is None:
        return f"{env} pins core {name}, which this checkout does not have"
    head = _git(core_root, "rev-parse", "HEAD")
    if head != pinned:
        return f"{env} pins core {name} ({pinned[:12]}), but this checkout is at {(head or 'no commit')[:12]}"
    if _git(core_root, "status", "--porcelain", "--untracked-files=no"):
        return f"this checkout has uncommitted changes to tracked files, so it is not {name}"
    return None
