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
from support import ExampleCopy, git, sample_root


def test_cluster_vars_configmap_publishes_only_the_allow_list() -> None:
    """Rule: the live ConfigMap is the allow-list, a list value JSON-encoded. Host-only keys stay in the values file."""
    raw = load_cluster_vars(sample_root("app-dns"))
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
    subprocess.run(["age-keygen", "-o", str(tmp_path / "key.txt")], check=True, capture_output=True)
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
    subprocess.run(["age-keygen", "-o", str(tmp_path / "key.txt")], check=True, capture_output=True)
    git(tmp_path, "add", "key.txt")
    found = CHECKS["secret-scan"](tmp_path)
    # Each finding names its file; gitleaks's last line, after the time, counts them.
    assert "File:        key.txt" in found and found[-1].split(" ", 1)[1].startswith("WRN leaks found: "), found


def _shallow(tmp_path: Path) -> Path:
    """A clone of a two-commit repository that holds its last commit only."""
    source = tmp_path / "source"
    git(source.parent, "init", "-q", str(source))
    for message in ("one", "two"):
        git(source, "commit", "-q", "--allow-empty", "-m", message)
    git(tmp_path, "clone", "-q", "--depth", "1", f"file://{source}", str(tmp_path / "shallow"))
    return tmp_path / "shallow"


def _no_git(tmp_path: Path) -> Path:
    (tmp_path / "plain").mkdir()
    return tmp_path / "plain"


@pytest.mark.parametrize(
    ("folder", "lines"),
    [
        # git's own refusal, in its wording, from git on the same folder.
        pytest.param(_no_git, lambda path: [f"git cannot read {path}'s history, so there is nothing to scan:",
                                            *subprocess.run(["git", "-C", str(path), "rev-parse", "--is-shallow-repository"],
                                                            capture_output=True, text=True).stderr.strip().splitlines()],
                     id="no-git"),
        pytest.param(_shallow, lambda path: [f"{path} is a shallow clone, so its history cannot be scanned whole; run git fetch --unshallow"],
                     id="shallow-clone"),
    ],
)  # fmt: skip
def test_secret_scan_fails_a_history_it_cannot_read_whole(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, folder,
                                                           lines) -> None:
    """Rule: the secret scan fails a folder git cannot read, and a shallow clone, where gitleaks would pass having
    scanned nothing or part of the history."""
    # git looks no higher than tmp_path, so a run whose temporary folder sits in a checkout finds no repository above.
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    path = folder(tmp_path)
    assert CHECKS["secret-scan"](path) == lines(path)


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
