"""The apps checkout: when env checks need it, which repository it fetches, and that each app is read at its pinned tag."""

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
    """An instance that lists no app passes env checks with an empty or absent checkout, and fetches none."""
    instance = _instance(tmp_path, core_only=True)
    checkout = tmp_path / "apps"
    checkout.mkdir()
    proc = _env_schema(instance, checkout if empty else None)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not (tmp_path / "cache").exists()


def test_instance_listing_apps_refuses_an_empty_checkout(tmp_path: Path) -> None:
    """An instance that lists an app fails closed on a checkout holding no apps."""
    instance = _instance(tmp_path, core_only=False)
    checkout = tmp_path / "apps"
    checkout.mkdir()
    proc = _env_schema(instance, checkout)
    assert proc.returncode != 0
    assert "not a git repository" in proc.stdout + proc.stderr


def _apps_remote(path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """A local apps repository at an https URL whose default branch dropped notes, with notes/v0.1.0 tagging the commit that has it; returns the URL."""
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


def _retag(remote: Path, marker: str) -> None:
    """Move remote's notes/v0.1.0 to a commit that adds notes/<marker>."""
    git(remote, "checkout", "-q", "notes/v0.1.0")
    (remote / "notes" / marker).write_text("", encoding="utf-8")
    for args in (["add", "-A"], ["commit", "-q", "-m", marker], ["tag", "-f", "-a", "notes/v0.1.0", "-m", marker]):
        git(remote, *args)


@pytest.fixture
def cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """No APPS_REPO, the user's cache at tmp_path/cache, and no repository fetched yet this run."""
    from jarvis.features.app_hosting import checkout as _checkout

    monkeypatch.delenv("APPS_REPO", raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr(_checkout, "_FETCHED", {})
    return tmp_path / "cache" / "jarvis" / "apps"


def test_each_env_reads_its_own_apps_repository(tmp_path: Path, cache: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An env's app read fetches from another env's repository or cache, or reads an app other than at its pinned tag."""
    from jarvis.features.app_hosting import checkout as _checkout

    urls = {name: _apps_remote(tmp_path / name, monkeypatch) for name in ("one", "two")}
    _retag(tmp_path / "two", "two")
    instance = tmp_path / "instance"
    views = [_checkout.apps_repo_root(_write_env(instance, f"env-{name}", url, ["notes"])) for name, url in urls.items()]
    assert [[(view / "notes" / name).is_file() for name in ("app.yaml", "two")] for view in views] == [[True, False], [True, True]]
    assert [(set(git(checkout, "for-each-ref", "--format=%(refname)").split()), [path.name for path in checkout.iterdir()])
            for checkout in cache.iterdir()] == [({"refs/tags/notes/v0.1.0"}, [".git"])] * 2


def test_a_tag_moved_upstream_is_read_where_it_now_points(tmp_path: Path, cache: Path, monkeypatch: pytest.MonkeyPatch,
                                                         capsys: pytest.CaptureFixture[str]) -> None:
    """A later run reads a pinned tag where the apps repository now points it, not the cached copy."""
    from jarvis.features.app_hosting import checkout as _checkout

    env_dir = _write_env(tmp_path / "instance", "env-b", _apps_remote(tmp_path / "remote", monkeypatch), ["notes"])
    first = _checkout.apps_repo_root(env_dir)
    _retag(tmp_path / "remote", "moved")
    monkeypatch.setattr(_checkout, "_FETCHED", {})
    monkeypatch.setattr(_checkout, "_PINNED_VIEWS", {})
    capsys.readouterr()
    view = _checkout.apps_repo_root(env_dir)
    assert [(path / "notes" / "moved").is_file() for path in (first, view)] == [False, True]
    assert capsys.readouterr().err == ""


def test_a_copy_reads_its_apps_folder_at_its_own_tag_under_its_own_name(tmp_path: Path, cache: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A copy reads another folder than its app's, or its app's at another entry's tag, or isn't found under its own name."""
    from jarvis.features.app_hosting import checkout as _checkout

    remote = tmp_path / "remote"
    url = _apps_remote(remote, monkeypatch)
    _retag(remote, "moved")
    git(remote, "tag", "-a", "notes/v0.0.9", "-m", "old", "notes/v0.1.0^")
    env_dir = _write_env(tmp_path / "instance", "env-b", url, [])
    (env_dir / "values" / "apps.yaml").write_text(yaml.safe_dump({"repository": url, "apps": {
        "notes": {"version": "v0.1.0"}, "notes-old": {"app": "notes", "version": "v0.0.9"}}}), encoding="utf-8")
    view = _checkout.apps_repo_root(env_dir)
    assert sorted(path.name for path in view.iterdir()) == ["notes", "notes-old"]
    assert [((view / name / "app.yaml").is_file(), (view / name / "moved").is_file()) for name in ("notes", "notes-old")] == [
        (True, True), (True, False)]


def test_the_pinned_view_goes_when_the_run_ends(tmp_path: Path, cache: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A run leaves its pinned view of the apps in the temporary folder."""
    url = _apps_remote(tmp_path / "remote", monkeypatch)
    env_dir = _write_env(tmp_path / "instance", "env-b", url, ["notes"])
    script = "import sys; from pathlib import Path; from jarvis.features.app_hosting.checkout import apps_repo_root; print(apps_repo_root(Path(sys.argv[1])))"
    proc = subprocess.run([RUN_MODULE[0], "-c", script, str(env_dir)], cwd=REPO_ROOT, capture_output=True, text=True, check=False,
                          env={**os.environ, "APPS_REPO": str(tmp_path / "remote")})
    assert proc.returncode == 0, proc.stderr
    assert not Path(proc.stdout.strip()).exists()


def test_fetch_from_a_hook_in_a_linked_worktree_leaves_the_instance_as_it_was(tmp_path: Path, cache: Path,
                                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    """The apps checkout from a git hook in a linked worktree writes into the instance's repository through the exported GIT_DIR and GIT_INDEX_FILE."""
    from jarvis.features.app_hosting import checkout as _checkout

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
    """An unreachable apps repository passes with nothing cached, or fails though its tags are cached, or a missing pin fails without saying what to do."""
    from jarvis.features.app_hosting import checkout as _checkout

    remote = tmp_path / "remote"
    url = serve_as(monkeypatch, remote, f"https://example.invalid/apps/{remote.name}")
    env_dir = _write_env(tmp_path / "instance", "env-b", url, ["notes"])
    reason = _git_reason(tmp_path / "oracle", "fetch", "-q", "--depth", "1", url, "+refs/tags/*:refs/tags/*")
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
    missing = _git_reason(checkout, "archive", "--prefix=notes/", "refs/tags/notes/v9.9.9:notes")
    assert str(raised.value) == (f"{checkout}: no tag notes/v9.9.9 with a notes/ folder ({missing}); it is not cached, and {url}"
                                 f" could not be reached ({reason}): pin a version cached there, or retry once it is reachable")


def test_a_pin_the_checkout_lacks_fails(tmp_path: Path, cache: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The checks never fall back to the tip for an app whose pinned tag is missing."""
    from jarvis.features.app_hosting import checkout as _checkout

    url = _apps_remote(tmp_path / "remote", monkeypatch)
    env_dir = _write_env(tmp_path / "instance", "env-b", url, ["notes"])
    (env_dir / "values" / "apps.yaml").write_text(f"repository: {url}\napps:\n  notes:\n    version: v9.9.9\n", encoding="utf-8")
    with pytest.raises(_checkout.AppsRepoError) as raised:
        _checkout.apps_repo_root(env_dir)
    [checkout] = cache.iterdir()
    missing = _git_reason(checkout, "archive", "--prefix=notes/", "refs/tags/notes/v9.9.9:notes")
    assert str(raised.value) == f"{checkout}: no tag notes/v9.9.9 with a notes/ folder ({missing}); pin a version that {url} tags"


def test_a_pin_newer_than_the_clone_fetches_its_tags_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A clone that predates a pinned tag asks the operator to fetch, or moves a branch."""
    from jarvis.features.app_hosting import checkout as _checkout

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
    """When the checkout cannot answer for a listed app, the failure says it reads the pinned tag."""
    instance = _instance(tmp_path, core_only=False)
    stale = sample.tag_apps(shutil.copytree(sample.FIXTURE_APPS_REPO, tmp_path / "apps", ignore=shutil.ignore_patterns("notes")))
    proc = _env_schema(instance, stale)
    assert proc.returncode != 0
    assert "no tag notes/v0.4.0 with a notes/ folder" in proc.stdout + proc.stderr
