"""Flux Git entry: cluster-vars, sealed secrets, the secret scan, and what each Flux path applies."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import yaml
from ansible_role_proof import load_cluster_vars

from jarvis.checks.flux_build import env_tree
from jarvis.env.validate import CHECKS
from jarvis.render.cluster_vars import CLUSTER_VARS_PUBLISHED, cluster_vars_configmap
from jarvis.secrets.age import create_key
from support import ExampleCopy, git, sample_root


def test_cluster_vars_configmap_publishes_only_the_allow_list() -> None:
    """Rule: the live ConfigMap is the allow-list, a list value JSON-encoded. Host-only keys stay in the values file."""
    raw = load_cluster_vars(sample_root())
    data = cluster_vars_configmap(raw)["data"]
    listed = cluster_vars_configmap({**raw, "dns_suffix": ["a.example", "b.example"]})["data"]["dns_suffix"]
    assert set(data) == set(CLUSTER_VARS_PUBLISHED) and {"ssh_user", "ntp_pools"} <= set(raw) - set(data)
    assert (data["jarvis_env"], listed) == (raw["jarvis_env"], '["a.example","b.example"]')


def test_sops_secret_leaves_stay_encrypted(example_copy: ExampleCopy) -> None:
    """Rule: every sealed file's data and stringData leaves are SOPS ciphertext, an app credential's folder included."""
    secrets = example_copy.env_dir / "secrets"
    paths = sorted(secrets.rglob("*.sops.yaml"))
    assert any(path.parent != secrets for path in paths), paths
    for path in paths:
        docs = [doc for doc in yaml.safe_load_all(path.read_text(encoding="utf-8")) if doc is not None]
        assert docs, path
        for doc in docs:
            leaves = [leaf for key in ("data", "stringData") if key in doc for leaf in doc[key].values()]
            assert isinstance(doc.get("sops"), dict) and leaves and all(str(leaf).startswith("ENC[") for leaf in leaves), path


def test_secret_scan_rejects_planted_age_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Rule: jarvis's secret scan reads the instance's git history: it passes a clean one, and an age key
    committed there fails it, even once deleted."""
    monkeypatch.setenv("NO_COLOR", "1")
    git(tmp_path, "init", "-q")
    git(tmp_path, "commit", "-q", "--allow-empty", "-m", "clean")
    clean = CHECKS["secret-scan"](tmp_path)
    create_key(tmp_path / "key.txt")
    git(tmp_path, "add", "key.txt")
    git(tmp_path, "commit", "-q", "-m", "plant")
    git(tmp_path, "rm", "-q", "key.txt")
    git(tmp_path, "commit", "-q", "-m", "remove")
    found = CHECKS["secret-scan"](tmp_path)
    # gitleaks's lines start with the time; its count varies, as its generic rule flags the public key line only at times.
    assert clean == [] and found and found[-1].split(" ", 1)[1].startswith("WRN leaks found: "), found


def test_secret_scan_reads_what_is_staged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Rule: the secret scan also reads what is staged, so the pre-commit hook's validate stops an age key before
    the commit that would hold it."""
    monkeypatch.setenv("NO_COLOR", "1")
    git(tmp_path, "init", "-q")
    git(tmp_path, "commit", "-q", "--allow-empty", "-m", "clean")
    create_key(tmp_path / "key.txt")
    git(tmp_path, "add", "key.txt")
    found = CHECKS["secret-scan"](tmp_path)
    # Each finding names its file; gitleaks's last line, after the time, counts them.
    assert "File:        key.txt" in found and found[-1].split(" ", 1)[1].startswith("WRN leaks found: "), found


def test_secret_scan_reads_the_index_the_hook_gives(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Rule: the scan of what is staged reads the index git gives the hook (GIT_INDEX_FILE), the one a partial commit
    or a commit in a linked worktree stages into, not the repository's own: an age key staged only there is found."""
    monkeypatch.setenv("NO_COLOR", "1")
    git(tmp_path, "init", "-q")
    git(tmp_path, "commit", "-q", "--allow-empty", "-m", "clean")
    create_key(tmp_path / "key.txt")
    monkeypatch.setenv("GIT_INDEX_FILE", str(tmp_path / ".git" / "next-index"))
    git(tmp_path, "add", "key.txt")
    found = CHECKS["secret-scan"](tmp_path)
    assert "File:        key.txt" in found and found[-1].split(" ", 1)[1].startswith("WRN leaks found: "), found


def _plain(tmp_path: Path, key: bool) -> Path:
    """A folder in no git repository, holding key.txt, an age key, if key."""
    path = tmp_path / "plain"
    path.mkdir()
    (path / "notes.txt").write_text("nothing to hide\n", encoding="utf-8")
    if key:
        create_key(path / "key.txt")
    return path


def _shallow(tmp_path: Path, key: str | None) -> Path:
    """A clone that holds only the last of three commits. key.txt, an age key, is committed in the last ("last"), or
    committed in the first and removed in the second ("before")."""
    source = tmp_path / "source"
    git(tmp_path, "init", "-q", str(source))
    for step in ("one", "two", "three"):
        if (key, step) in {("before", "one"), ("last", "three")}:
            create_key(source / "key.txt")
            git(source, "add", "key.txt")
        if (key, step) == ("before", "two"):
            git(source, "rm", "-q", "key.txt")
        git(source, "commit", "-q", "--allow-empty", "-m", step)
    git(tmp_path, "clone", "-q", "--depth", "1", f"file://{source}", str(tmp_path / "shallow"))
    return tmp_path / "shallow"


_UNREAD = ("WARN secret-scan: only the files in {path} were scanned, not its history or what is staged, since git cannot"
           " read it: {why}\n")
_SHALLOW = ("WARN secret-scan: {path} is a shallow clone, so its history before its oldest commit was not scanned; git fetch"
            " --unshallow scans it\n")


@pytest.mark.parametrize(
    ("folder", "warned", "leak"),
    [
        pytest.param(lambda tmp: _plain(tmp, key=False), _UNREAD, None, id="no-git"),
        # gitleaks names a file it read from disk by its path, and one from git by its path in the repository.
        pytest.param(lambda tmp: _plain(tmp, key=True), _UNREAD, "{path}/key.txt", id="no-git-holding-a-key"),
        pytest.param(lambda tmp: _shallow(tmp, None), _SHALLOW, None, id="shallow-clone"),
        pytest.param(lambda tmp: _shallow(tmp, "last"), _SHALLOW, "key.txt", id="shallow-clone-holding-a-key"),
        # What the WARN names: history before the clone's oldest commit goes unread.
        pytest.param(lambda tmp: _shallow(tmp, "before"), _SHALLOW, None, id="a-key-before-the-oldest-commit"),
    ],
)
def test_secret_scan_warns_what_it_cannot_read_and_scans_the_rest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys,
                                                                   folder, warned: str, leak: str | None) -> None:
    """Rule: the secret scan reads a folder git cannot read as its files, and a shallow clone as the history it holds,
    each with a WARN naming what it did not scan; a key in what it scanned still fails it."""
    monkeypatch.setenv("NO_COLOR", "1")
    # git looks no higher than tmp_path, so a run whose temporary folder sits in a checkout finds no repository above.
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    path = folder(tmp_path)
    # git's own refusal, in its wording, from git on the same folder.
    why = (subprocess.run(["git", "-C", str(path), "rev-parse", "--is-shallow-repository"], capture_output=True,
                          text=True).stderr.strip().splitlines() or [""])[0]  # fmt: skip
    found = CHECKS["secret-scan"](path)
    assert capsys.readouterr().out == warned.format(path=path, why=why)
    assert {line for line in found if line.startswith("File:")} == ({f"File:        {leak.format(path=path)}"} if leak else set())
    # gitleaks's lines start with the time; its last counts the leaks.
    assert found[-1].split(" ", 1)[1].startswith("WRN leaks found: ") if leak else found == [], found


def test_no_object_is_applied_by_two_flux_paths(example_copy: ExampleCopy) -> None:
    """Rule: the full env's Flux paths build, and no object is applied by two of them, the root included (they
    would fight). The walk reaches the paths a built path applies (each app's own, read from the apps repository)."""
    tree = env_tree(example_copy.root, f"envs/{example_copy.name}/flux")
    named = [(path.kustomization["metadata"]["name"], path) for path in tree.paths]
    assert (tree.error, {name: path.error for name, path in named if path.error}) == (None, {})
    assert any(path.parent and path.partial for _, path in named), [name for name, _ in named]
    seen: dict[tuple[str, str, str], str] = {}
    for name, docs in [("flux-system", tree.env_docs), *((name, path.docs) for name, path in named)]:
        for doc in docs:
            meta = doc.get("metadata") or {}
            ident = (str(doc.get("kind")), str(meta.get("namespace") or ""), str(meta.get("name")))
            assert ident not in seen, f"{ident} applied by both {seen[ident]} and {name}"
            seen[ident] = name
