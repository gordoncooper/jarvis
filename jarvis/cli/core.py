"""Which core checkout runs a command: the core the env pins.

An env pins core with core_git_ref (refs/tags/<tag>, or a branch it follows) and core_git_repo_url
in its values/cluster-vars.yaml. A command runs here when this checkout is exactly that tag.
Otherwise, and always for a branch, it runs from a checkout of the tag, or of the branch's tip, in
the user's cache, set up from that checkout's own mise.lock and uv.lock. So the CLI, the checks and
the cluster run the same core, and two envs in one repo can pin different releases.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path

from jarvis.env.pin import TAG_PREFIX, PinError, pin_problem
from jarvis.paths import PRODUCT_ROOT, cache_dir, git_env

# Set in a command that runs from a cached checkout, so that checkout never hands off again.
DELEGATED_VAR = "JARVIS_DELEGATED"
# Set by --core: run that checkout as it is, whatever the env pins.
UNPINNED_VAR = "JARVIS_UNPINNED"
_READY = ".jarvis-ready"


class CoreError(Exception):
    """The pinned core cannot be checked out or set up (exit 4)."""


def _run(command: list[str], what: str, *, hint: str = "", cwd: Path | None = None, env: dict[str, str] | None = None) -> str:
    """One step of setting up a core checkout; returns what it printed. A failure names the step
    (what) and keeps the tool's own reason: from its first error line on (uv's `error:` or mise's
    `ERROR`, before mise's closing `[deps] ERROR task failed`), else all it printed, as git's reason
    spans lines."""
    proc = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True, check=False)
    if proc.returncode:
        lines = [line.strip() for line in (proc.stderr or proc.stdout).splitlines() if line.strip()]
        first = next((i for i, line in enumerate(lines) if "ERROR" in line or line.startswith("error:")), 0)
        detail = " ".join(lines[first:]) or "no output"
        raise CoreError(f"{what}: {detail}" + (f"; {hint}" if hint else ""))
    return proc.stdout


def runs_here(instance: Path, env: str, ref: str) -> bool:
    """True when this checkout should run the command itself."""
    if os.environ.get(UNPINNED_VAR) or instance == PRODUCT_ROOT:
        # --core, or core's own envs: the checkout is the code under test.
        return True
    if not ref.startswith(TAG_PREFIX):
        # A branch's tip runs from the cache: this checkout once checkout() has fetched it and handed off.
        return bool(os.environ.get(DELEGATED_VAR))
    return pin_problem(PRODUCT_ROOT, env, ref) is None


def checkout(env_dir: Path, ref: str, url: str | None) -> Path:
    """The cached checkout of the core the env pins (ref, from url), cloned and set up on first use:
    its tag, or the tip of the branch it follows, which a WARN names, as --core names its checkout."""
    tag = ref.removeprefix(TAG_PREFIX) if ref.startswith(TAG_PREFIX) else None
    if url is None:
        # Nothing to fetch from: only a tag's checkout already in the cache runs.
        unset = f"{env_dir / 'values' / 'cluster-vars.yaml'}: core_git_repo_url is not set"
        if tag is None or not (cache_dir() / "core" / tag / _READY).is_file():
            raise PinError(unset)
        print(f"WARN jarvis: {unset}; core {tag} runs from its cached checkout", file=sys.stderr)
        return cache_dir() / "core" / tag
    if tag is not None:
        return checkout_tag(url, tag)
    listed = _run(["git", "ls-remote", "--exit-code", url, ref], f"core {ref}: cannot read it from {url}",
                  hint="check core_git_ref and core_git_repo_url", env=git_env())
    tip = listed.split()[0]
    print(f"WARN jarvis: {env_dir.name} follows {ref}, not a tag: running its tip, {tip[:12]}", file=sys.stderr)
    return _cached(url, ref, tip[:12])


def checkout_tag(url: str, tag: str) -> Path:
    """The cached checkout of core at tag, cloned from url and set up on first use."""
    return _cached(url, TAG_PREFIX + tag, tag)


def _cached(url: str, ref: str, name: str) -> Path:
    """The cached checkout of core at ref, under name, cloned from url and set up on first use."""
    # A tag may hold slashes (release/1.0): its checkout nests, and the partial clone sits beside it.
    dest = cache_dir() / "core" / name
    if not (dest / _READY).is_file():
        if not dest.is_dir():
            partial = dest.parent / f".{dest.name}.partial"
            shutil.rmtree(partial, ignore_errors=True)
            partial.parent.mkdir(parents=True, exist_ok=True)
            # The ref itself, under its own name: `git clone --branch` takes a branch of a tag's name
            # first. A branch may be the one init named, unborn, so the fetch may write it.
            made = f"core {name}: cannot make its checkout at {partial}"
            _run(["git", "init", "--quiet", str(partial)], made, env=git_env())
            _run(["git", "-C", str(partial), "remote", "add", "origin", url], made, env=git_env())
            _run(["git", "-C", str(partial), "fetch", "--quiet", "--update-head-ok", "--depth", "1", "--no-tags", "origin",
                  f"{ref}:{ref}"], f"core {name}: cannot fetch {ref} from {url}", hint="check core_git_ref and core_git_repo_url",
                 env=git_env())
            _run(["git", "-C", str(partial), "-c", "advice.detachedHead=false", "checkout", "--quiet", ref],
                 f"core {name}: cannot check out {ref}", env=git_env())
            partial.rename(dest)
        setup(dest)
    return dest


def at_tag(core_root: Path, tag: str) -> bool:
    """True when core_root is a clean checkout of tag."""

    def git(*args: str) -> str | None:
        proc = subprocess.run(["git", "-C", str(core_root), *args], capture_output=True, text=True, check=False, env=git_env())
        return proc.stdout.strip() if proc.returncode == 0 else None

    tagged = git("rev-parse", "--verify", "--quiet", f"refs/tags/{tag}^{{commit}}")
    return tagged is not None and git("rev-parse", "HEAD") == tagged and not git("status", "--porcelain", "--untracked-files=no")


def own_release() -> tuple[str, str] | None:
    """(core URL, tag) of the core this CLI came from, or None when it cannot tell.

    An installed CLI (uv tool install git+<url>@<tag>) knows both from its install record (PEP 610
    direct_url.json). A core checkout's remotes are its own business: it is told --core-url and
    --core-ref.
    """
    try:
        record = json.loads(distribution("jarvis").read_text("direct_url.json") or "{}")
    except (PackageNotFoundError, ValueError):
        return None
    vcs = record.get("vcs_info") or {}
    url, tag = str(record.get("url", "")), str(vcs.get("requested_revision", ""))
    if vcs.get("vcs") != "git" or not url or not tag:
        return None
    return url.removeprefix("git+").removesuffix(".git"), tag


def pinned_tool_paths(core: Path) -> list[str] | None:
    """The folders of core's pinned CLIs (mise.toml), or None when mise is missing or cannot list them."""
    if shutil.which("mise") is None:
        return None
    proc = subprocess.run(["mise", "bin-paths"], cwd=core, capture_output=True, text=True, check=False)
    return [line for line in proc.stdout.splitlines() if line.strip()] if proc.returncode == 0 else None


def setup(core: Path) -> None:
    """Install a core checkout's pinned CLIs and Python packages: that release's own deps task."""
    if shutil.which("mise") is None:
        raise CoreError("mise is not installed: https://mise.jdx.dev/getting-started.html")
    if not (core / "jarvis" / "cli").is_dir():
        raise CoreError(f"{core} predates the jarvis CLI (v0.5.0); pin core_git_ref to v0.5.0 or later")
    _run(["mise", "trust", "--quiet", str(core / "mise.toml")], f"{core}: mise cannot trust its mise.toml")
    # The venv belongs in the checkout whatever the caller's environment says: hand_off runs it.
    _run(["mise", "-C", str(core), "run", "deps"], f"{core}: its pinned CLIs and packages did not install (mise run deps)",
         env={**os.environ, "UV_PROJECT_ENVIRONMENT": str(core / ".venv")})
    (core / _READY).write_text("ok\n", encoding="utf-8")


def hand_off(core: Path, argv: list[str]) -> None:
    """Run the command with that checkout's own CLI, replacing this process. One without its CLI is
    named with its fix: a cached checkout is made again, and --core's is set up with its deps task, its
    venv in the checkout as setup puts it, whatever UV_PROJECT_ENVIRONMENT the user's shell exports."""
    program = core / ".venv" / "bin" / "jarvis"
    if not program.is_file():
        fix = (f"delete {core} and run again" if core.is_relative_to(cache_dir() / "core")
               else f"run UV_PROJECT_ENVIRONMENT={core / '.venv'} mise -C {core} run deps")
        raise CoreError(f"{program} is missing; {fix}")
    os.execve(program, [str(program), *argv], {**os.environ, DELEGATED_VAR: "1"})
