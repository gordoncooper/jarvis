"""The apps checkout: when env checks need it, which repository the first read fetches, and that
the checks read each app at its pinned tag."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import sample
import yaml

from support import (
    REPO_ROOT,
    RUN_MODULE,
    copy_sample,
    git,
    hook_in_linked_worktree,
    render_switches,
    serve_as,
)

_GIT = ["git", "-c", "user.email=fixture@example.com", "-c", "user.name=fixture"]


def _instance(tmp_path: Path, *, core_only: bool) -> Path:
    """Instance checkout with env-00; core-only drops its apps."""
    instance = tmp_path / "instance"
    env_dir = copy_sample(instance, "app-hosting") / "envs" / "env-00"
    if core_only:
        (env_dir / "values" / "apps.yaml").write_text("repository: https://example.invalid/o/apps\n", encoding="utf-8")
        shutil.rmtree(env_dir / "secrets" / "app-notes")
        render_switches(env_dir, instance)
    return instance


def _env_schema(instance: Path, apps_repo: Path | None) -> subprocess.CompletedProcess[str]:
    env = {key: value for key, value in os.environ.items() if key != "APPS_REPO"}
    env["INSTANCE"] = str(instance)
    env["XDG_CACHE_HOME"] = str(instance.with_name("cache"))
    if apps_repo is not None:
        env["APPS_REPO"] = str(apps_repo)
    return subprocess.run(
        [*RUN_MODULE, "jarvis.env.validate", "--only", "env-schema"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize("empty", [False, True], ids=["absent", "empty"])
def test_core_only_instance_needs_no_apps_checkout(tmp_path: Path, empty: bool) -> None:
    """Rule: an instance that lists no app passes env checks with an empty or absent checkout, and fetches none."""
    instance = _instance(tmp_path, core_only=True)
    checkout = tmp_path / "apps"
    checkout.mkdir()
    proc = _env_schema(instance, checkout if empty else None)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not (tmp_path / "cache").exists()


def test_instance_listing_apps_refuses_an_empty_checkout(tmp_path: Path) -> None:
    """Rule: an instance that lists an app fails closed on a checkout holding no apps."""
    instance = _instance(tmp_path, core_only=False)
    checkout = tmp_path / "apps"
    checkout.mkdir()
    proc = _env_schema(instance, checkout)
    assert proc.returncode != 0
    assert "not a git repository" in proc.stdout + proc.stderr


def _apps_remote(path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """A local apps repository whose default branch no longer holds notes, while notes/v0.1.0
    tags the commit that does, served at an https URL; returns the URL."""
    shutil.copytree(REPO_ROOT / "ci" / "tests" / "fixtures" / "app-hosting" / "jarvis-apps", path)

    def run(*args: str) -> str:
        return subprocess.run([*_GIT, *args], cwd=path, check=True, capture_output=True, text=True).stdout

    run("init", "-q", "-b", "main")
    run("add", "-A")
    run("commit", "-q", "-m", "notes 0.1.0")
    run("tag", "-a", "notes/v0.1.0", "-m", "notes/v0.1.0")
    run("rm", "-rq", "notes")
    run("commit", "-q", "-m", "notes moved on")
    return serve_as(monkeypatch, path, f"https://example.invalid/apps/{path.name}")


def _write_env(instance: Path, name: str, url: str, apps: list[str]) -> Path:
    values = instance / "envs" / name / "values"
    values.mkdir(parents=True)
    (values / "apps.yaml").write_text(yaml.safe_dump({"repository": url, "apps": {app: {"version": "v0.1.0"} for app in apps}}),
                                      encoding="utf-8")
    return values.parent


@pytest.fixture
def cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """No APPS_REPO, the user's cache at tmp_path/cache, and no repository fetched yet this run."""
    from jarvis.apps import checkout as _checkout

    monkeypatch.delenv("APPS_REPO", raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr(_checkout, "_FETCHED", {})
    return tmp_path / "cache" / "jarvis" / "apps"


def _refs(checkout: Path) -> set[str]:
    return set(git(checkout, "for-each-ref", "--format=%(refname)").split())


def test_the_first_read_fetches_the_envs_repository_tags_only(tmp_path: Path, cache: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Rule: with no APPS_REPO, an env's first app read fetches the tags of the repository its apps.yaml names, and no
    branch: each app is read at its pinned tag."""
    from jarvis.apps import checkout as _checkout

    env_dir = _write_env(tmp_path / "instance", "env-b", _apps_remote(tmp_path / "remote", monkeypatch), ["notes"])
    view = _checkout.apps_repo_root(env_dir)
    assert (view / "notes" / "app.yaml").is_file()
    [checkout] = cache.iterdir()
    assert (_refs(checkout), [path.name for path in checkout.iterdir()]) == ({"refs/tags/notes/v0.1.0"}, [".git"])


def test_each_env_reads_its_own_apps_repository(tmp_path: Path, cache: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Rule: two envs that name two apps repositories each read their own, at their own pins."""
    from jarvis.apps import checkout as _checkout

    urls = {name: _apps_remote(tmp_path / name, monkeypatch) for name in ("one", "two")}
    for args in (["checkout", "-q", "notes/v0.1.0"], ["commit", "-q", "--allow-empty", "-m", "two"],
                 ["tag", "-f", "-a", "notes/v0.1.0", "-m", "two"]):  # fmt: skip
        subprocess.run([*_GIT, *args], cwd=tmp_path / "two", check=True, capture_output=True)
    instance = tmp_path / "instance"
    views = [_checkout.apps_repo_root(_write_env(instance, f"env-{name}", url, ["notes"])) for name, url in urls.items()]
    assert [(view / "notes" / "app.yaml").is_file() for view in views] == [True, True]
    assert sorted(git(checkout, "rev-parse", "notes/v0.1.0^{commit}") for checkout in cache.iterdir()) == sorted(
        git(tmp_path / name, "rev-parse", "notes/v0.1.0^{commit}") for name in urls)


def test_fetch_from_a_hook_in_a_linked_worktree_leaves_the_instance_as_it_was(tmp_path: Path, cache: Path,
                                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    """Rule: the checkout is a repository of its own also from a git hook in a linked worktree of the instance (the
    pre-commit hook's validate reads it for an env with apps), whose GIT_DIR and GIT_INDEX_FILE git exports: the
    instance stays a work tree with its index and no remote, and the checkout holds the apps' tags."""
    from jarvis.apps import checkout as _checkout

    instance = tmp_path / "instance"
    _write_env(instance, "env-b", _apps_remote(tmp_path / "remote", monkeypatch), ["notes"])
    with hook_in_linked_worktree(instance, monkeypatch) as worktree:
        view = _checkout.apps_repo_root(worktree / "envs" / "env-b")
    assert (view / "notes" / "app.yaml").is_file()


def _git_reason(folder: Path, *args: str) -> str:
    """The first line git prints for a failed command in folder, in its own wording."""
    from jarvis.paths import git_env

    subprocess.run(["git", "init", "-q", str(folder)], check=True, capture_output=True, env=git_env())
    proc = subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True, env=git_env())
    return proc.stderr.strip().splitlines()[0]


def test_an_unreachable_repository_fails_until_its_tags_are_cached_then_warns(
    tmp_path: Path, cache: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Rule: an unreachable apps repository fails the read with git's reason until the cache holds its tags; then the
    read goes on from them with one WARN naming the repository, and a pin they lack fails saying what to do."""
    from jarvis.apps import checkout as _checkout

    remote = tmp_path / "remote"
    url = serve_as(monkeypatch, remote, f"https://example.invalid/apps/{remote.name}")
    env_dir = _write_env(tmp_path / "instance", "env-b", url, ["notes"])
    reason = _git_reason(tmp_path / "oracle", "fetch", "-q", "--depth", "1", "--force", url, "+refs/tags/*:refs/tags/*")
    with pytest.raises(_checkout.AppsRepoError) as raised:
        _checkout.apps_repo_root(env_dir)
    assert str(raised.value) == f"cannot read the tags of {url}: {reason}"
    _apps_remote(remote, monkeypatch)
    _checkout._FETCHED.clear()
    _checkout.apps_repo_root(env_dir)
    shutil.rmtree(remote)
    _checkout._FETCHED.clear()
    capsys.readouterr()
    view = _checkout.apps_repo_root(env_dir)
    [checkout] = cache.iterdir()
    assert (view / "notes" / "app.yaml").is_file()
    assert capsys.readouterr().err == f"WARN apps: cannot fetch {url} ({reason}); reading the tags cached in {checkout}\n"
    (env_dir / "values" / "apps.yaml").write_text(f"repository: {url}\napps:\n  notes:\n    version: v9.9.9\n", encoding="utf-8")
    with pytest.raises(_checkout.AppsRepoError) as raised:
        _checkout.apps_repo_root(env_dir)
    missing = _git_reason(checkout, "archive", "refs/tags/notes/v9.9.9", "notes")
    assert str(raised.value) == (f"{checkout}: no tag notes/v9.9.9 with an notes/ folder ({missing}); it is not cached, and {url}"
                                 f" could not be reached ({reason}): pin a version cached there, or retry once it is reachable")


def test_a_repository_its_schema_refuses_is_never_fetched(tmp_path: Path, cache: Path) -> None:
    """Rule: the checkout reads only a repository the file's schema takes (https, no credential), whoever asks, jarvis
    secrets too, and fetches nothing otherwise."""
    from jarvis import features
    from jarvis.apps import checkout as _checkout
    from jarvis.schema import values

    url = "ssh://git@example.invalid/o/apps"
    https = values.schema(features.folder("app-hosting") / features.SETTINGS_SCHEMA)["properties"]["repository"]["pattern"]
    with pytest.raises(_checkout.AppsRepoError) as raised:
        _checkout.apps_repo_root(_write_env(tmp_path / "instance", "env-b", url, ["notes"]))
    assert (str(raised.value), cache.exists()) == (f"envs/env-b/values/apps.yaml: repository: {url!r} does not match {https!r}", False)


def test_a_pin_the_checkout_lacks_fails(tmp_path: Path, cache: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Rule: the checks never fall back to the tip for an app whose pinned tag is missing."""
    from jarvis.apps import checkout as _checkout

    url = _apps_remote(tmp_path / "remote", monkeypatch)
    env_dir = _write_env(tmp_path / "instance", "env-b", url, ["notes"])
    (env_dir / "values" / "apps.yaml").write_text(f"repository: {url}\napps:\n  notes:\n    version: v9.9.9\n", encoding="utf-8")
    with pytest.raises(_checkout.AppsRepoError) as raised:
        _checkout.apps_repo_root(env_dir)
    [checkout] = cache.iterdir()
    missing = _git_reason(checkout, "archive", "refs/tags/notes/v9.9.9", "notes")
    assert str(raised.value) == f"{checkout}: no tag notes/v9.9.9 with an notes/ folder ({missing}); pin a version {url} tags"


def test_a_pin_newer_than_the_clone_fetches_its_tags_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Rule: an operator's clone that predates a pinned tag fetches the remote's tags and reads
    the app at it, instead of asking the operator to fetch; it moves no branch."""
    from jarvis.apps import checkout as _checkout

    remote = tmp_path / "remote"
    _apps_remote(remote, monkeypatch)
    clone = tmp_path / "clone"
    subprocess.run([*_GIT, "clone", "-q", str(remote), str(clone)], check=True, capture_output=True)
    head = subprocess.run([*_GIT, "rev-parse", "HEAD"], cwd=clone, check=True, capture_output=True, text=True).stdout
    subprocess.run([*_GIT, "tag", "-a", "notes/v0.1.1", "notes/v0.1.0", "-m", "notes/v0.1.1"], cwd=remote, check=True)
    env_dir = tmp_path / "instance" / "envs" / "env-b"
    (env_dir / "values").mkdir(parents=True)
    (env_dir / "values" / "apps.yaml").write_text("apps:\n  notes:\n    version: v0.1.1\n", encoding="utf-8")
    monkeypatch.setenv("APPS_REPO", str(clone))
    view = _checkout.apps_repo_root(env_dir)
    assert (view / "notes" / "app.yaml").is_file()
    after = subprocess.run([*_GIT, "rev-parse", "HEAD"], cwd=clone, check=True, capture_output=True, text=True).stdout
    assert after == head


def test_an_app_missing_from_the_checkout_names_the_pinned_tag(tmp_path: Path) -> None:
    """Rule: when the checkout cannot answer for a listed app, the failure says it reads the pinned tag."""
    instance = _instance(tmp_path, core_only=False)
    stale = sample.tag_apps(shutil.copytree(sample.FIXTURE_APPS_REPO, tmp_path / "apps", ignore=shutil.ignore_patterns("notes")))
    proc = _env_schema(instance, stale)
    assert proc.returncode != 0
    assert "no tag notes/v0.3.0 with an notes/ folder" in proc.stdout + proc.stderr
