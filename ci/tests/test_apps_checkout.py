"""An instance's apps checkout: when env checks need it, which repository fetch reads, and that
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
    render_switches,
)

_GIT = ["git", "-c", "user.email=fixture@example.com", "-c", "user.name=fixture"]


def _instance(tmp_path: Path, *, core_only: bool) -> Path:
    """Instance checkout with env-00; core-only drops its apps."""
    instance = tmp_path / "instance"
    env_dir = copy_sample(instance, "app-hosting") / "envs" / "env-00"
    if core_only:
        (env_dir / "values" / "apps.yaml").write_text("{}\n", encoding="utf-8")
        shutil.rmtree(env_dir / "secrets" / "app-notes")
        render_switches(env_dir, instance)
    return instance


def _env_schema(instance: Path, apps_repo: Path | None) -> subprocess.CompletedProcess[str]:
    env = {key: value for key, value in os.environ.items() if key != "APPS_REPO"}
    env["INSTANCE"] = str(instance)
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
    """Rule: an instance that lists no app passes env checks with an empty or absent checkout."""
    instance = _instance(tmp_path, core_only=True)
    checkout = tmp_path / "apps"
    checkout.mkdir()
    proc = _env_schema(instance, checkout if empty else None)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_instance_listing_apps_refuses_an_empty_checkout(tmp_path: Path) -> None:
    """Rule: an instance that lists an app fails closed on a checkout holding no apps."""
    instance = _instance(tmp_path, core_only=False)
    checkout = tmp_path / "apps"
    checkout.mkdir()
    proc = _env_schema(instance, checkout)
    assert proc.returncode != 0
    assert "not a git repository" in proc.stdout + proc.stderr


def _apps_remote(path: Path) -> str:
    """A local apps repository whose default branch no longer holds notes, while notes/v0.1.0
    tags the commit that does. Returns the default branch's SHA."""
    shutil.copytree(REPO_ROOT / "ci" / "tests" / "fixtures" / "app-hosting" / "jarvis-apps", path)

    def run(*args: str) -> str:
        return subprocess.run([*_GIT, *args], cwd=path, check=True, capture_output=True, text=True).stdout

    run("init", "-q", "-b", "main")
    run("add", "-A")
    run("commit", "-q", "-m", "notes 0.1.0")
    run("tag", "-a", "notes/v0.1.0", "-m", "notes/v0.1.0")
    run("rm", "-rq", "notes")
    run("commit", "-q", "-m", "notes moved on")
    return run("rev-parse", "HEAD").strip()


def _write_env(instance: Path, name: str, url: str, apps: list[str]) -> None:
    values = instance / "envs" / name / "values"
    values.mkdir(parents=True)
    (values / "cluster-vars.yaml").write_text(yaml.safe_dump({"apps_git_repo_url": url}), encoding="utf-8")
    (values / "apps.yaml").write_text(yaml.safe_dump({app: {"version": "v0.1.0"} for app in apps}), encoding="utf-8")


def _fetch(tmp_path: Path, instance: Path) -> Path | None:
    from jarvis.apps.checkout import fetch

    return fetch(instance, tmp_path / "checkout")


def test_fetch_checks_out_the_default_branch_with_every_tag(tmp_path: Path) -> None:
    """Rule: the URL comes from the env that lists apps; the checkout holds the default branch
    (its SHA logged) and the app tags, and the checks read each app at its pinned tag."""
    from jarvis.apps import checkout as _checkout

    sha = _apps_remote(tmp_path / "remote")
    instance = tmp_path / "instance"
    _write_env(instance, "env-a", "file:///nonexistent/core-only", [])
    _write_env(instance, "env-b", f"file://{tmp_path / 'remote'}", ["notes"])
    checkout = _fetch(tmp_path, instance)
    assert checkout is not None
    head = subprocess.run([*_GIT, "rev-parse", "HEAD"], cwd=checkout, check=True, capture_output=True, text=True)
    assert head.stdout.strip() == sha
    assert not (checkout / "notes").exists()
    pinned = _checkout._pinned_view(checkout, instance / "envs" / "env-b")
    assert (pinned / "notes" / "app.yaml").is_file()


def test_fetch_from_a_hook_in_a_linked_worktree_leaves_the_instance_as_it_was(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Rule: the checkout is a repository of its own also from a git hook in a linked worktree of the instance (the
    pre-commit hook's validate fetches it for an env with apps), whose GIT_DIR and GIT_INDEX_FILE git exports: the
    instance stays a work tree with its index, and the checkout holds the apps' default branch."""
    sha = _apps_remote(tmp_path / "remote")
    instance, worktree = tmp_path / "instance", tmp_path / "worktree"
    _write_env(instance, "env-b", f"file://{tmp_path / 'remote'}", ["notes"])

    def git(repo: Path, *args: str) -> str:
        return subprocess.run([*_GIT, "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()

    for args in (("init", "-q", "-b", "main"), ("add", "-A"), ("commit", "-q", "-m", "envs"), ("worktree", "add", "-q", "-b", "wt", str(worktree))):
        git(instance, *args)
    gitdir = Path(git(worktree, "rev-parse", "--absolute-git-dir"))
    index = (gitdir / "index").read_bytes()
    monkeypatch.setenv("GIT_DIR", str(gitdir))
    monkeypatch.setenv("GIT_INDEX_FILE", str(gitdir / "index"))
    checkout = _fetch(tmp_path, worktree)
    monkeypatch.delenv("GIT_DIR")
    monkeypatch.delenv("GIT_INDEX_FILE")
    assert checkout is not None
    assert (git(instance, "config", "--get", "core.bare"), (gitdir / "index").read_bytes()) == ("false", index)
    assert git(checkout, "rev-parse", "HEAD") == sha


def test_a_pin_the_checkout_lacks_fails(tmp_path: Path) -> None:
    """Rule: the checks never fall back to the tip for an app whose pinned tag is missing."""
    from jarvis.apps import checkout as _checkout

    _apps_remote(tmp_path / "remote")
    instance = tmp_path / "instance"
    _write_env(instance, "env-b", f"file://{tmp_path / 'remote'}", ["notes"])
    checkout = _fetch(tmp_path, instance)
    assert checkout is not None
    (instance / "envs" / "env-b" / "values" / "apps.yaml").write_text("notes:\n  version: v9.9.9\n", encoding="utf-8")
    with pytest.raises(_checkout.AppsRepoError, match="no tag notes/v9.9.9"):
        _checkout._pinned_view(checkout, instance / "envs" / "env-b")


def test_a_pin_newer_than_the_clone_fetches_its_tags_once(tmp_path: Path) -> None:
    """Rule: an operator's clone that predates a pinned tag fetches the remote's tags and reads
    the app at it, instead of asking the operator to fetch; it moves no branch."""
    from jarvis.apps import checkout as _checkout

    remote = tmp_path / "remote"
    _apps_remote(remote)
    clone = tmp_path / "clone"
    subprocess.run([*_GIT, "clone", "-q", str(remote), str(clone)], check=True, capture_output=True)
    head = subprocess.run([*_GIT, "rev-parse", "HEAD"], cwd=clone, check=True, capture_output=True, text=True).stdout
    subprocess.run([*_GIT, "tag", "-a", "notes/v0.1.1", "notes/v0.1.0", "-m", "notes/v0.1.1"], cwd=remote, check=True)
    instance = tmp_path / "instance"
    _write_env(instance, "env-b", f"file://{remote}", ["notes"])
    (instance / "envs" / "env-b" / "values" / "apps.yaml").write_text("notes:\n  version: v0.1.1\n", encoding="utf-8")
    view = _checkout._pinned_view(clone, instance / "envs" / "env-b")
    assert (view / "notes" / "app.yaml").is_file()
    after = subprocess.run([*_GIT, "rev-parse", "HEAD"], cwd=clone, check=True, capture_output=True, text=True).stdout
    assert after == head


def test_fetch_checks_out_nothing_for_a_core_only_instance(tmp_path: Path) -> None:
    """Rule: with no env listing an app nothing is checked out."""
    instance = tmp_path / "instance"
    _write_env(instance, "env-a", "file:///nonexistent/core-only", [])
    assert _fetch(tmp_path, instance) is None
    assert not (tmp_path / "checkout").exists()


def test_fetch_fails_clearly_on_an_unreadable_repository(tmp_path: Path) -> None:
    """Rule: an unreadable repository stops the checkout with the reason."""
    from jarvis.apps.checkout import AppsCheckoutError

    instance = tmp_path / "instance"
    _write_env(instance, "env-b", "file:///nonexistent/apps", ["notes"])
    with pytest.raises(AppsCheckoutError, match="cannot read branch HEAD"):
        _fetch(tmp_path, instance)


def test_fetch_refuses_envs_reading_different_repositories(tmp_path: Path) -> None:
    """Rule: one checkout cannot prove two repositories, so the conflict is named, not the first env's."""
    from jarvis.apps.checkout import AppsCheckoutError

    instance = tmp_path / "instance"
    _write_env(instance, "env-a", "file:///one", ["notes"])
    _write_env(instance, "env-b", "file:///two", ["notes"])
    with pytest.raises(AppsCheckoutError, match="different apps repositories"):
        _fetch(tmp_path, instance)


def test_an_app_missing_from_the_checkout_names_the_pinned_tag(tmp_path: Path) -> None:
    """Rule: when the checkout cannot answer for a listed app, the failure says it reads the pinned tag."""
    instance = _instance(tmp_path, core_only=False)
    stale = sample.tag_apps(shutil.copytree(sample.FIXTURE_APPS_REPO, tmp_path / "apps", ignore=shutil.ignore_patterns("notes")))
    proc = _env_schema(instance, stale)
    assert proc.returncode != 0
    assert "no tag notes/v0.3.0 with an notes/ folder" in proc.stdout + proc.stderr


def test_instance_listing_apps_without_a_checkout_fails(tmp_path: Path) -> None:
    """Rule: an instance that lists an app does not pass on core's fixtures when no APPS_REPO is set."""
    proc = _env_schema(_instance(tmp_path, core_only=False), None)
    assert proc.returncode != 0
    assert "APPS_REPO" in proc.stdout + proc.stderr
