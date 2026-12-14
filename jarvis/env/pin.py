"""The env's core pin: a command acts on an env only with the core the env deploys."""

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


def tag_commit(core_root: Path, ref: str) -> str | None:
    """The commit a tag pin (ref) names in the core checkout, or None: a branch, or a tag the checkout lacks."""
    return _git(core_root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}") if ref.startswith(TAG_PREFIX) else None


def running_commit(core_root: Path, env: str, ref: str) -> str | None:
    """The commit this core runs from when it is a clean checkout of the env's tag (ref); else None (a branch, or --core elsewhere)."""
    return None if pin_problem(core_root, env, ref) else tag_commit(core_root, ref)


def rendered_commit(env_dir: Path, ref: str) -> str | None:
    """The commit the env's committed render pins its core source to, while that source is ref; else None."""
    try:
        docs = list(yaml.safe_load_all((env_dir / "flux" / "sync.yaml").read_text(encoding="utf-8")))
    except (OSError, yaml.YAMLError):
        return None
    for doc in docs:
        if isinstance(doc, dict) and doc.get("kind") == "GitRepository" and (doc.get("metadata") or {}).get("name") == "core":
            pinned = (doc.get("spec") or {}).get("ref") or {}
            return str(pinned["commit"]) if pinned.get("name") == ref and pinned.get("commit") else None
    return None


def pin_problem(core_root: Path, env: str, ref: str) -> str | None:
    """Why the core checkout is not the env's pin (ref), or None when it is."""
    if not ref.startswith(TAG_PREFIX):
        return f"{env} follows {ref}, whose tip this checkout may not be"
    name = ref.removeprefix(TAG_PREFIX)
    pinned = tag_commit(core_root, ref)
    if pinned is None:
        return f"{env} pins core {name}, which this checkout does not have"
    head = _git(core_root, "rev-parse", "HEAD")
    if head != pinned:
        return f"{env} pins core {name} ({pinned[:12]}), but this checkout is at {(head or 'no commit')[:12]}"
    if _git(core_root, "status", "--porcelain", "--untracked-files=no"):
        return f"this checkout has uncommitted changes to tracked files, so it is not {name}"
    return None
