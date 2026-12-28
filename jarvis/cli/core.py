"""Which core checkout runs a command: the core the env pins, so the CLI, the checks and the cluster run the same core."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path

from jarvis.env.pin import TAG_PREFIX, PinError, pin_problem, rendered_commit
from jarvis.paths import PRODUCT_ROOT, cache_dir, git_env

# Set in a command that runs from a cached checkout, so that checkout never hands off again.
DELEGATED_VAR = "JARVIS_DELEGATED"
# Set by --core: run that checkout as it is, whatever the env pins.
UNPINNED_VAR = "JARVIS_UNPINNED"
_READY = ".jarvis-ready"


class CoreError(Exception):
    """The pinned core cannot be checked out or set up (exit 4)."""


def _run(command: list[str], what: str, *, hint: str = "", cwd: Path | None = None, env: dict[str, str] | None = None) -> str:
    """One step of setting up a core checkout; returns what it printed, or fails naming the step and the tool's reason."""
    proc = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True, check=False)
    if proc.returncode:
        lines = [line.strip() for line in (proc.stderr or proc.stdout).splitlines() if line.strip()]
        # uv prints `error:`, mise `ERROR`: from the first, so mise's closing `[deps] ERROR task failed` doesn't
        # replace the cause; else every line, as git's reason spans lines.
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
    """The cached checkout of the core the env pins (ref, from url): the commit its render pins, else its ref's now."""
    tag = ref.removeprefix(TAG_PREFIX) if ref.startswith(TAG_PREFIX) else None
    rendered = rendered_commit(env_dir, ref) if tag is not None else None
    if rendered is not None and _ready(folder(tag, rendered)):
        # What the cluster runs, with no fetch.
        if url is None:
            _warn_cached(f"{env_dir / 'values' / 'cluster-vars.yaml'}: core_git_repo_url is not set", tag, rendered)
        return folder(tag, rendered)
    try:
        if url is None:
            raise PinError(f"{env_dir / 'values' / 'cluster-vars.yaml'}: core_git_repo_url is not set")
        commit = remote_commit(url, ref)
    except (PinError, CoreError) as unread:
        return _newest(tag, unread)
    if tag is None:
        print(f"WARN jarvis: {env_dir.name} follows {ref}, not a tag: running its tip, {commit[:12]}", file=sys.stderr)
    elif rendered is not None and rendered != commit:
        print(f"WARN jarvis: core {tag} at {url} is {commit[:12]} now, but {env_dir.name}'s render pins {rendered[:12]}:"
              f" running {commit[:12]}, which a render would pin", file=sys.stderr)  # fmt: skip
    return _cached(url, ref, commit, tag)


def _warn_cached(why: str, tag: str | None, commit: str) -> None:
    print(f"WARN jarvis: {why}; core {tag} runs from its cached checkout at {commit[:12]}", file=sys.stderr)


def _newest(tag: str | None, unread: Exception) -> Path:
    """The tag's most recently set-up cached checkout, of any commit, which runs where its commit can't be read now; none raises unread."""
    if tag is None:
        raise unread
    sample = folder(tag, "0" * 40)
    named = re.compile(re.escape(sample.name[:-40]) + "[0-9a-f]{40}")
    found = [path for path in sample.parent.glob("*") if named.fullmatch(path.name) and _ready(path)] if sample.parent.is_dir() else []
    if not found:
        raise unread
    newest = max(found, key=lambda path: (path / _READY).stat().st_mtime)
    _warn_cached(str(unread), tag, newest.name.rpartition("-")[2])
    return newest


def checkout_tag(url: str, tag: str) -> Path:
    """The cached checkout of core at tag as url holds it now, cloned and set up on first use, or the newest where url can't be read."""
    try:
        commit = remote_commit(url, TAG_PREFIX + tag)
    except CoreError as unread:
        return _newest(tag, unread)
    return _cached(url, TAG_PREFIX + tag, commit, tag)


def folder(tag: str | None, commit: str) -> Path:
    """A commit's cached checkout: one per commit, so a moved tag or a fork's tag of the same name has its own."""
    return cache_dir() / "core" / (f"{tag}-{commit}" if tag else commit)


def _ready(dest: Path) -> bool:
    return (dest / _READY).is_file()


def remote_commit(url: str, ref: str) -> str:
    """The commit ref names at url now (a tag peeled)."""
    listed = _run(["git", "ls-remote", url, ref, f"{ref}^{{}}"], f"core {ref.removeprefix(TAG_PREFIX)}: cannot read {ref} from {url}",
                  hint="check core_git_repo_url", env=git_env())  # fmt: skip
    found = {name: commit for commit, _, name in (line.partition("\t") for line in listed.splitlines())}
    commit = found.get(f"{ref}^{{}}") or found.get(ref)
    if commit is None:
        raise CoreError(f"core {ref.removeprefix(TAG_PREFIX)}: {url} has no {ref}; check core_git_ref and core_git_repo_url")
    return commit


def _cached(url: str, ref: str, commit: str, tag: str | None) -> Path:
    """The cached checkout of commit, fetched from url as ref and set up on first use."""
    # A tag may hold slashes (release/1.0): its checkout nests, and the partial clone sits beside it.
    dest = folder(tag, commit)
    name = tag or commit[:12]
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
        # A ref that moved since it was read: the commit fetched is the one cached and run.
        dest = folder(tag, _run(["git", "-C", str(partial), "rev-parse", "HEAD"], made, env=git_env()).strip())
        if dest.is_dir():
            shutil.rmtree(partial, ignore_errors=True)
        else:
            partial.rename(dest)
    if not _ready(dest):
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
    """(core URL, tag) of the core this CLI came from, from its install record (PEP 610 direct_url.json), or None."""
    # A core checkout's remotes are its own business: it is told --core-url and --core-ref.
    try:
        record = json.loads(distribution("jarvis").read_text("direct_url.json") or "{}")
    except (PackageNotFoundError, ValueError):
        return None
    vcs = record.get("vcs_info") or {}
    url, tag = str(record.get("url", "")), str(vcs.get("requested_revision", ""))
    if vcs.get("vcs") != "git" or not url or not tag:
        return None
    return url.removeprefix("git+").removesuffix(".git"), tag.removeprefix(TAG_PREFIX)


def release(core: Path) -> str:
    """What git calls the core checked out here: its tag, else the last one and how far past it; its folder where git holds none of it."""
    # The app-check Action's copy of core comes without its repository, in a folder named after the ref.
    proc = subprocess.run(["git", "-C", str(core), "describe", "--tags", "--always", "--dirty"], capture_output=True, text=True, check=False,
                          env=git_env())  # fmt: skip
    return proc.stdout.strip() if proc.returncode == 0 else str(core)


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
    print(f"jarvis: setting up core in {core}, once: this downloads for a few minutes", file=sys.stderr, flush=True)
    _run(["mise", "trust", "--quiet", str(core / "mise.toml")], f"{core}: mise cannot trust its mise.toml")
    # The venv belongs in the checkout whatever the caller's environment says: hand_off runs it.
    _run(["mise", "-C", str(core), "run", "deps"], f"{core}: its pinned CLIs and packages did not install (mise run deps)",
         env={**os.environ, "UV_PROJECT_ENVIRONMENT": str(core / ".venv")})
    (core / _READY).write_text("ok\n", encoding="utf-8")


def hand_off(core: Path, argv: list[str]) -> None:
    """Run the command with that checkout's own CLI, replacing this process; one without its CLI is named with its fix."""
    program = core / ".venv" / "bin" / "jarvis"
    if not program.is_file():
        fix = (f"delete {core} and run again" if core.is_relative_to(cache_dir() / "core")
               else f"run UV_PROJECT_ENVIRONMENT={core / '.venv'} mise -C {core} run deps")
        raise CoreError(f"{program} is missing; {fix}")
    os.execve(program, [str(program), *argv], {**os.environ, DELEGATED_VAR: "1"})
