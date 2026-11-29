"""Which core checkout runs a command: the release the env pins.

An env pins core with core_git_ref (refs/tags/<tag>) and core_git_repo_url in its
values/cluster-vars.yaml. A command runs here when this checkout is exactly that tag. Otherwise
it runs from a checkout of the tag in the user's cache, set up from that release's own mise.lock
and uv.lock. So the CLI, the checks and the cluster always run the same core, and two envs in
one repo can pin different releases.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path

import yaml

from jarvis.env.pin import TAG_PREFIX, PinError, core_ref, pin_problem
from jarvis.paths import PRODUCT_ROOT, cache_dir

# Set in a command that runs from a cached checkout, so that checkout never hands off again.
DELEGATED_VAR = "JARVIS_DELEGATED"
# Set by --core: run that checkout as it is, whatever the env pins.
UNPINNED_VAR = "JARVIS_UNPINNED"
_READY = ".jarvis-ready"


class CoreError(Exception):
    """The pinned core cannot be checked out or set up (exit 4)."""


def _run(command: list[str], what: str, *, hint: str = "", cwd: Path | None = None, env: dict[str, str] | None = None) -> None:
    """One step of setting up a core checkout. A failure names the step (what) and keeps the tool's
    own reason: from its first error line on (uv's `error:` or mise's `ERROR`, before mise's closing
    `[deps] ERROR task failed`), else all it printed, as git's reason spans lines."""
    proc = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True, check=False)
    if proc.returncode:
        lines = [line.strip() for line in (proc.stderr or proc.stdout).splitlines() if line.strip()]
        first = next((i for i, line in enumerate(lines) if "ERROR" in line or line.startswith("error:")), 0)
        detail = " ".join(lines[first:]) or "no output"
        raise CoreError(f"{what}: {detail}" + (f"; {hint}" if hint else ""))


def core_url(env_dir: Path) -> str:
    path = env_dir / "values" / "cluster-vars.yaml"
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise PinError(f"{path}: unreadable ({exc})") from exc
    url = data.get("core_git_repo_url") if isinstance(data, dict) else None
    if not isinstance(url, str) or not url.strip():
        raise PinError(f"{path}: core_git_repo_url is not set")
    return url.strip()


def runs_here(instance: Path, env_dir: Path) -> bool:
    """True when this checkout should run the command itself."""
    if os.environ.get(UNPINNED_VAR) or instance == PRODUCT_ROOT:
        # --core, or core's own envs: the checkout is the code under test.
        return True
    return pin_problem(PRODUCT_ROOT, env_dir) is None


def pinned_tag(env_dir: Path) -> str:
    ref = core_ref(env_dir)
    if not ref.startswith(TAG_PREFIX):
        raise PinError(f"{env_dir.name} follows {ref}, not a tag; pin core_git_ref to refs/tags/<tag>")
    return ref.removeprefix(TAG_PREFIX)


def checkout(env_dir: Path) -> Path:
    """The cached checkout of the env's pinned core, cloned and set up on first use."""
    tag = pinned_tag(env_dir)
    return checkout_tag(core_url(env_dir), tag)


def checkout_tag(url: str, tag: str) -> Path:
    """The cached checkout of core at tag, cloned from url and set up on first use."""
    # A tag may hold slashes (release/1.0): its checkout nests, and the partial clone sits beside it.
    dest = cache_dir() / "core" / tag
    if not (dest / _READY).is_file():
        if not dest.is_dir():
            partial = dest.parent / f".{dest.name}.partial"
            shutil.rmtree(partial, ignore_errors=True)
            partial.parent.mkdir(parents=True, exist_ok=True)
            # The tag itself: `git clone --branch` takes a branch of the same name first.
            made = f"core {tag}: cannot make its checkout at {partial}"
            _run(["git", "init", "--quiet", str(partial)], made)
            _run(["git", "-C", str(partial), "remote", "add", "origin", url], made)
            _run(["git", "-C", str(partial), "fetch", "--quiet", "--depth", "1", "--no-tags", "origin", f"refs/tags/{tag}:refs/tags/{tag}"],
                 f"core {tag}: cannot fetch refs/tags/{tag} from {url}", hint="check core_git_ref and core_git_repo_url")
            _run(["git", "-C", str(partial), "-c", "advice.detachedHead=false", "checkout", "--quiet", f"refs/tags/{tag}"],
                 f"core {tag}: cannot check out refs/tags/{tag}")
            partial.rename(dest)
        setup(dest)
    return dest


def at_tag(core_root: Path, tag: str) -> bool:
    """True when core_root is a clean checkout of tag."""

    def git(*args: str) -> str | None:
        proc = subprocess.run(["git", "-C", str(core_root), *args], capture_output=True, text=True, check=False)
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
    """Run the command with that checkout's own CLI, replacing this process."""
    program = core / ".venv" / "bin" / "jarvis"
    if not program.is_file():
        raise CoreError(f"{program} is missing; delete {core} and run again")
    os.execve(program, [str(program), *argv], {**os.environ, DELEGATED_VAR: "1"})
