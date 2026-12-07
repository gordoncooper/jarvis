"""Each hosted app's folder at the tag an env pins: from APPS_REPO, or from the env's own apps
repository (values/apps.yaml's repository), whose tags the first read fetches into the user's cache."""

from __future__ import annotations

import hashlib
import io
import os
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

from jarvis import features as _features
from jarvis.apps import values as _apps
from jarvis.paths import cache_dir, git_env

_APPS_REPO_ENV = "APPS_REPO"


class AppsRepoError(Exception):
    """The apps repository checkout is missing or unreadable."""


def _git(checkout: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(checkout), *args], capture_output=True, text=True, check=False, env=git_env())


# Each repository's checkout, fetched once per run.
_FETCHED: dict[str, tuple[Path, str]] = {}


def _fetch(url: str) -> tuple[Path, str]:
    """The cache's checkout of url's tags, fetched once per run, or the tags it already holds with
    git's reason the fetch failed."""
    if url in _FETCHED:
        return _FETCHED[url]
    checkout = cache_dir() / "apps" / hashlib.sha256(url.encode()).hexdigest()[:16]
    checkout.mkdir(parents=True, exist_ok=True)
    init = _git(checkout, "init", "-q")
    if init.returncode:
        raise AppsRepoError(f"git init {checkout} failed: {init.stderr.strip()}")
    fetch = _git(checkout, "fetch", "-q", "--depth", "1", url, "+refs/tags/*:refs/tags/*")
    reason = ""
    if fetch.returncode:
        reason = next(iter((fetch.stderr or fetch.stdout).strip().splitlines()), "git fetch failed")
        if not _git(checkout, "tag", "--list").stdout.strip():
            raise AppsRepoError(f"cannot read the tags of {url}: {reason}")
        print(f"WARN apps: cannot fetch {url} ({reason}); reading the tags cached in {checkout}", file=sys.stderr)
    _FETCHED[url] = (checkout, reason)
    return _FETCHED[url]


_PINNED_VIEWS: dict[tuple[Path, tuple[tuple[str, str], ...]], Path] = {}


def _archive(checkout: Path, tag: str, app: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(["git", "-C", str(checkout), "archive", "--format=tar", tag, app],
                          capture_output=True, check=False, env=git_env())


def _pinned_view(checkout: Path, env_dir: Path, then: str) -> Path:
    """Each app the env lists at its pinned tag, never the tip; a pin the checkout lacks fails, ending with then."""
    data, _errors = _apps.load_values(env_dir)
    pins = tuple(sorted((app, str(data[app].get("version"))) for app in _apps.app_names(data)))
    key = (checkout, pins)
    if key in _PINNED_VIEWS:
        return _PINNED_VIEWS[key]
    view = Path(tempfile.mkdtemp(prefix="jarvis-apps-pinned-"))
    for app, version in pins:
        archive = _archive(checkout, f"refs/tags/{app}/{version}", app)
        if archive.returncode:
            raise AppsRepoError(f"{checkout}: no tag {app}/{version} with an {app}/ folder"
                                f" ({archive.stderr.decode(errors='replace').strip()}){then}")
        with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
            tar.extractall(view, filter="data")
    _PINNED_VIEWS[key] = view
    return view


def apps_repo_root(env_dir: Path) -> Path:
    """Each listed app's folder at its pinned tag, from APPS_REPO or the env's own repository."""
    override = os.environ.get(_APPS_REPO_ENV)
    if override:
        clone = Path(override).expanduser().resolve()
        try:
            return _pinned_view(clone, env_dir, "")
        except AppsRepoError:
            # A pin newer than the clone's last fetch: fetch its remote's tags once; it moves no branch.
            _git(clone, "fetch", "--quiet", "--tags")
            return _pinned_view(clone, env_dir, ", even after fetching the apps repository's tags")
    # Held to its schema first, so nothing is fetched from a repository it refuses (not https, or none).
    settings, problems = _features.settings(env_dir, "app-hosting")
    if problems:
        raise AppsRepoError("; ".join(problems))
    url = settings.get(_apps.REPOSITORY)
    if not url:
        raise AppsRepoError(f"envs/{env_dir.name}/{_apps.APPS_VALUES}: no {_apps.REPOSITORY} to read the apps from")
    checkout, unreachable = _fetch(url)
    then = f"; pin a version {url} tags"
    if unreachable:
        then = f"; it is not cached, and {url} could not be reached ({unreachable}): pin a version cached there, or retry once it is reachable"
    return _pinned_view(checkout, env_dir, then)
