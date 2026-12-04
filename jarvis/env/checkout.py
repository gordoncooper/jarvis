"""Whether this checkout holds what Flux reads for an env: its envs/<env> and .sops.yaml against a
commit, the tip of the env's flux_git_ref at flux_git_repo_url (jarvis site and up) or the commit
Flux applied (jarvis verify). Another env's commits don't count, so a detached checkout at that
commit, or at one that differs only in another env, matches."""

from __future__ import annotations

import subprocess
from pathlib import Path

import yaml


def _git(instance: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(instance), *args], capture_output=True, text=True, check=False)


def head(instance: Path) -> str:
    """The commit this checkout is at."""
    return _git(instance, "rev-parse", "HEAD").stdout.strip()


def flux_source(instance: Path, env: str) -> tuple[str, str]:
    """(flux_git_repo_url, flux_git_ref): the repository and ref Flux reads the env from."""
    data = yaml.safe_load((instance / "envs" / env / "values" / "cluster-vars.yaml").read_text(encoding="utf-8")) or {}
    return str(data.get("flux_git_repo_url") or ""), str(data.get("flux_git_ref") or "")


def fetch(instance: Path, env: str) -> tuple[str, str]:
    """(the commit at the tip of the env's flux_git_ref, "") after fetching it, or ("", why it can't be read)."""
    url, ref = flux_source(instance, env)
    if not url or not ref:
        return "", f"envs/{env}/values/cluster-vars.yaml sets no flux_git_repo_url or flux_git_ref"
    proc = _git(instance, "fetch", "--quiet", url, ref)
    if proc.returncode:
        lines = proc.stderr.strip().splitlines()
        return "", f"cannot fetch {ref} from {url}: {lines[0] if lines else f'git exited {proc.returncode}'}"
    return _git(instance, "rev-parse", "FETCH_HEAD").stdout.strip(), ""


def compare(instance: Path, env: str, commit: str) -> str | None:
    """How envs/<env> and .sops.yaml here stand against commit: None when HEAD holds them as commit
    does and nothing in them is uncommitted; else "uncommitted", "missing" (this checkout lacks
    commit), "behind" (commit holds HEAD), "ahead" (HEAD holds commit) or "apart" (neither)."""
    paths = ("--", f"envs/{env}", ".sops.yaml")
    if _git(instance, "status", "--porcelain", *paths).stdout.strip():
        return "uncommitted"
    if _git(instance, "cat-file", "-e", f"{commit}^{{commit}}").returncode:
        return "missing"
    if not _git(instance, "diff", "--quiet", "HEAD", commit, *paths).returncode:
        return None
    if not _git(instance, "merge-base", "--is-ancestor", "HEAD", commit).returncode:
        return "behind"
    if not _git(instance, "merge-base", "--is-ancestor", commit, "HEAD").returncode:
        return "ahead"
    return "apart"


def refusal(instance: Path, env: str) -> str | None:
    """Why a host change from this checkout would not be what Flux reads for the env, or None."""
    tip, error = fetch(instance, env)
    if error:
        return error
    url, ref = flux_source(instance, env)
    return {
        None: None,
        "uncommitted": f"envs/{env} or .sops.yaml has uncommitted changes; commit and push them first",
        "behind": f"{ref} on {url} has commits to envs/{env} or .sops.yaml that this checkout lacks; git pull first",
        "ahead": f"this checkout has commits that {ref} on {url} lacks; push them first",
        "apart": f"this checkout and {ref} on {url} each have commits the other lacks; pull, then push",
    }[compare(instance, env, tip)]
