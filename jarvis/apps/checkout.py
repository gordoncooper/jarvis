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

from jarvis.apps import values as _apps
from jarvis.paths import cache_dir, git_env

_APPS_REPO_ENV = "APPS_REPO"


class AppsRepoError(Exception):
    """The apps repository checkout is missing or unreadable."""


def _git(checkout: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(checkout), *args], capture_output=True, text=True, check=False, env=git_env())


# Each repository's checkout, fetched once per run.
_FETCHED: dict[str, Path] = {}


def _fetch(url: str) -> Path:
    """The cache's checkout of url, holding its tags only: each app is read at a tag. When the
    fetch fails over tags fetched before, it goes on with those, with a WARN."""
    if url in _FETCHED:
        return _FETCHED[url]
    checkout = cache_dir() / "apps" / hashlib.sha256(url.encode()).hexdigest()[:16]
    checkout.mkdir(parents=True, exist_ok=True)
    init = _git(checkout, "init", "-q")
    if init.returncode:
        raise AppsRepoError(f"git init {checkout} failed: {init.stderr.strip()}")
    # --force: Flux follows a moved tag, so the checks read where it points now.
    fetch = _git(checkout, "fetch", "-q", "--depth", "1", "--force", url, "+refs/tags/*:refs/tags/*")
    if fetch.returncode:
        reason = next(iter((fetch.stderr or fetch.stdout).strip().splitlines()), "git fetch failed")
        if not _git(checkout, "tag", "--list").stdout.strip():
            raise AppsRepoError(f"cannot read the tags of {url}: {reason}")
        print(f"WARN apps: cannot fetch {url} ({reason}); reading the tags cached in {checkout}", file=sys.stderr)
    _FETCHED[url] = checkout
    return checkout


_PINNED_VIEWS: dict[tuple[Path, tuple[tuple[str, str], ...]], Path] = {}


def _archive(checkout: Path, tag: str, app: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(["git", "-C", str(checkout), "archive", "--format=tar", tag, app],
                          capture_output=True, check=False, env=git_env())


def _pinned_view(checkout: Path, env_dir: Path) -> Path:
    """The app folders the env runs (values/apps.yaml), each at its pinned tag. A pinned tag the
    checkout lacks fails: the checks must read the release the cluster runs, not the tip."""
    data, _errors = _apps.load_values(env_dir)
    pins = tuple(sorted((app, str(data[app].get("version"))) for app in _apps.app_names(data)))
    key = (checkout, pins)
    if key in _PINNED_VIEWS:
        return _PINNED_VIEWS[key]
    view = Path(tempfile.mkdtemp(prefix="jarvis-apps-pinned-"))
    fetched = False
    for app, version in pins:
        tag = f"refs/tags/{app}/{version}"
        archive = _archive(checkout, tag, app)
        if archive.returncode and not fetched:
            # A pin newer than the checkout's last fetch: fetch its tags once (it moves no branch).
            fetched = True
            subprocess.run(["git", "-C", str(checkout), "fetch", "--quiet", "--tags"], capture_output=True, check=False, env=git_env())
            archive = _archive(checkout, tag, app)
        if archive.returncode:
            raise AppsRepoError(f"{checkout}: no tag {app}/{version} with an {app}/ folder, even after fetching "
                                f"the apps repository's tags ({archive.stderr.decode(errors='replace').strip()})")
        with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
            tar.extractall(view, filter="data")
    _PINNED_VIEWS[key] = view
    return view


def apps_repo_root(env_dir: Path) -> Path:
    """Directory of app folders (<name>/app.yaml), each app as the env pins it: from APPS_REPO, a
    git checkout with the tags, or else the env's own repository's tags."""
    override = os.environ.get(_APPS_REPO_ENV)
    if override:
        return _pinned_view(Path(override).expanduser().resolve(), env_dir)
    url = _apps.hosting(env_dir).get(_apps.REPOSITORY)
    if not isinstance(url, str) or not url.strip():
        raise AppsRepoError(f"envs/{env_dir.name}/{_apps.APPS_VALUES} lists apps and names no {_apps.REPOSITORY}")
    return _pinned_view(_fetch(url.strip()), env_dir)
