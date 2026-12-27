"""restic-check and the off-host copy (the platform-backups contract): each CronJob as an env builds it, and its script over a fake restic."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from jarvis.schema.env import resolve_cluster_vars
from support import REPO_ROOT as ROOT
from support import copy_sample, flux_built, render_switches, sample_root, set_switches, yaml_docs

# App hosting registers app credentials in restic-check and restic-offsite.
_APPS_AND_OFFSITE = ("app-hosting", "offsite-backup-copy")


def _container(cronjob: dict) -> dict:
    return cronjob["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]


def _cronjob(root: Path, name: str) -> dict:
    docs = [doc for stage in ("platform-configs", "features") for doc in flux_built(root, "env-00", stage)]
    return next(doc for doc in docs if doc["kind"] == "CronJob" and doc["metadata"]["name"] == name)


def _run(tmp_path: Path, container: dict, fake: str, repos: list[str], **env: str) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """The container's script over repos under tmp_path, fake as restic beside tmp_path/bin's tools: its run and calls."""
    data, bindir = tmp_path / "data", tmp_path / "bin"
    data.mkdir()
    for repo in repos:
        (data / repo).mkdir(parents=True)
    bindir.mkdir(exist_ok=True)
    (bindir / "restic").write_text(fake, encoding="utf-8")
    (bindir / "restic").chmod(0o755)
    values = {item["name"]: item["value"] for item in container["env"] if "value" in item}
    script = container["command"][-1].replace("/repositories", str(data)).replace("/credentials", str(tmp_path / "credentials"))
    proc = subprocess.run(["sh", "-c", script], env={**values, "PATH": f"{bindir}:{os.environ['PATH']}", "LOG": str(tmp_path / "log"), **env},
                          capture_output=True, text=True, check=False)  # fmt: skip
    return proc, (tmp_path / "log").read_text(encoding="utf-8").splitlines()


@pytest.mark.parametrize(("name", "command"), [pytest.param("restic-check", "check", id="restic-check"),
                                               pytest.param("restic-offsite", "copy", id="restic-offsite")])
def test_restic_check_and_offsite_read_repositories_without_a_lock(name: str, command: str) -> None:
    """restic-check or restic-offsite can block, delete, prune or unlock a repository, or runs off the backup node, uncapped, or with a token or capability."""
    root = sample_root(*_APPS_AND_OFFSITE)
    pod = _cronjob(root, name)["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    container = pod["containers"][0]
    assert container["image"] == _container(yaml_docs(ROOT / "core/platform/backups/etcd-snapshots.yaml")[0])["image"]
    assert re.fullmatch(r"restic/restic:\d+\.\d+\.\d+@sha256:[a-f0-9]{64}", container["image"])
    assert container["resources"]["requests"]["memory"] and container["resources"]["limits"]["memory"]
    assert "nodeSelector" not in pod
    assert pod["affinity"] == {"nodeAffinity": {"requiredDuringSchedulingIgnoredDuringExecution": {"nodeSelectorTerms": [
        {"matchExpressions": [{"key": "node-role.jarvis.io/backup", "operator": "In", "values": ["true"]}]}]}}}
    assert pod["tolerations"] == [{"key": "node-role.jarvis.io/dedicated", "operator": "Equal", "value": "true", "effect": "NoSchedule"}]
    # No API token and no capabilities: root may only read files it owns.
    assert pod["automountServiceAccountToken"] is False
    assert container["securityContext"] == {"runAsUser": 0, "allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}}
    assert re.search(rf"\brestic\b[^\n]*--no-lock\b[^\n]*\b{command}\b", container["command"][-1])
    values = resolve_cluster_vars(yaml.safe_load((root / "envs" / "env-00" / "values" / "cluster-vars.yaml").read_text(encoding="utf-8")))
    mounts = {mount["name"]: mount for mount in container["volumeMounts"]}
    assert [(volume["hostPath"]["path"], mounts[volume["name"]]["readOnly"]) for volume in pod["volumes"] if "hostPath" in volume] == [
        (f"{values['backup_path']}/restic", True)]


def test_core_schedules_its_backup_jobs_in_utc() -> None:
    """A backup CronJob runs in another zone than UTC, in which verify and an env read its schedule, or in the node's own."""
    root = sample_root(*_APPS_AND_OFFSITE)
    assert {name: _cronjob(root, name)["spec"].get("timeZone") for name in ("etcd-snapshots", "restic-check", "restic-offsite")} == dict.fromkeys(
        ("etcd-snapshots", "restic-check", "restic-offsite"), "Etc/UTC")


# Exits 10 for a missing repository, 1 for a broken one and 12 (a wrong password) for one another credential wrote;
# prints a file name it must not leak, on stdout and stderr.
_FAKE_CHECK = """#!/bin/sh
echo "$2 $5" >> "$LOG"
echo "tree 1: file private-file-name"; echo "tree 1: file private-file-name" >&2
[ -d "$2" ] || exit 10
case "$2" in */pvc-bad) exit 1 ;; */pvc-other) exit 12 ;; esac
"""


@pytest.mark.parametrize(
    ("repos", "code", "lines"),
    [
        pytest.param(["host-etcd-snapshots", "ns-a/pvc-ok", "ns-b/pvc-bad", "ns-c/pvc-other"], 1, [
            "PASS host-etcd-snapshots",
            "PASS ns-a/pvc-ok",
            "FAIL ns-b/pvc-bad: restic check exited 1",
            "FAIL ns-c/pvc-other: core's password does not open it. If a retired app or feature left it and its data is not needed,"
            " on the backup node: sudo rm -r '/backups/restic/ns-c/pvc-other'",
        ], id="broken-and-foreign"),
        pytest.param(["host-etcd-snapshots"], 0, ["PASS host-etcd-snapshots"], id="no-pvc-repository"),
        pytest.param(["ns-a/pvc-ok"], 0, ["PASS ns-a/pvc-ok"], id="before-the-first-etcd-copy"),
    ],
)  # fmt: skip
def test_restic_check_script_checks_every_repository_and_prints_only_results(
    tmp_path: Path, repos: list[str], code: int, lines: list[str]
) -> None:
    """restic-check skips a repository or its week's slice, fails an env with no PVC or none of the hourly etcd copies yet, misjudges a wrong password, or shows restic output."""
    container = _container(yaml_docs(ROOT / "core/platform/backups/restic-check.yaml")[0])
    (tmp_path / "bin").mkdir()
    # A date in week 5 since the epoch, so the slice the week picks is known: 5 % READ_DATA_SLICES + 1.
    (tmp_path / "bin" / "date").write_text(f"#!/bin/sh\necho {5 * 604800}\n", encoding="utf-8")
    (tmp_path / "bin" / "date").chmod(0o755)
    # Flux substitutes backup_path; here the shell does.
    proc, calls = _run(tmp_path, container, _FAKE_CHECK, repos, backup_path="/backups")
    assert (proc.returncode, proc.stdout.splitlines()) == (code, lines)
    assert "private-file-name" not in proc.stdout + proc.stderr
    slices = int(next(item["value"] for item in container["env"] if item["name"] == "READ_DATA_SLICES"))
    assert {call.split()[1] for call in calls} == {f"--read-data-subset={5 % slices + 1}/{slices}"}, calls


# Exits 10 for a repository with no config; logs each call with the passwords it could read.
_FAKE_KEYED = """#!/bin/sh
echo "$* core=${RESTIC_PASSWORD-unset} from=${RESTIC_FROM_PASSWORD-unset}" >> "$LOG"
case "$3" in cat) [ -e "$2/config" ] || exit 10 ;; init) mkdir -p "$2"; touch "$2/config" ;; esac
"""


@pytest.mark.parametrize(
    ("name", "env", "code", "missing"),
    [
        pytest.param("restic-check", {}, 1, "FAIL ns-app-gone/pvc-db: no backup credential registered for it. If a retired app or"
                     " feature left it and its data is not needed, on the backup node: sudo rm -r"
                     " '/var/lib/jarvis/backup/restic/ns-app-gone/pvc-db'", id="restic-check"),
        pytest.param("restic-offsite", {"RESTIC_FROM_PASSWORD": "core-local"}, 0,
                     "SKIP ns-app-gone/pvc-db: no app's backup credential is registered for it", id="restic-offsite"),
    ],
)  # fmt: skip
def test_app_repository_opens_only_with_its_own_password(
    tmp_path: Path, name: str, env: dict[str, str], code: int, missing: str
) -> None:
    """An app repository opens with core's password or a core one with an app's, or one no credential opens (a removed
    app's once its sealed file is deleted) fails the others, or fails the off-host copy every night."""
    key = tmp_path / "credentials" / "app-shop" / "RESTIC_PASSWORD"
    key.parent.mkdir(parents=True)
    key.write_text("throwaway", encoding="utf-8")
    repos = ["host-etcd-snapshots", "ns-a/pvc-x", "ns-app-shop/pvc-db", "ns-app-gone/pvc-db"]
    target = {"RESTIC_REPOSITORY": f"{tmp_path / 'offsite'}/"} if name == "restic-offsite" else {}
    proc, calls = _run(tmp_path, _container(_cronjob(sample_root(*_APPS_AND_OFFSITE), name)), _FAKE_KEYED, repos,
                       RESTIC_PASSWORD="core", **target, **env)  # fmt: skip
    assert (proc.returncode, proc.stdout.splitlines()) == (code, [
        "PASS host-etcd-snapshots", "PASS ns-a/pvc-x", missing, "PASS ns-app-shop/pvc-db"])
    app_calls = [call for call in calls if "ns-app-shop" in call]
    assert app_calls and all(f"--password-file {key}" in call and call.endswith(" core=unset from=unset") for call in app_calls), calls
    assert not any("ns-app-gone" in call for call in calls), calls
    assert all("--password-file" not in call and " core=core " in call for call in calls if "ns-app-" not in call), calls


@pytest.mark.parametrize("features", [pytest.param(["app-hosting"], id="unlisted"), pytest.param(list(_APPS_AND_OFFSITE), id="listed")])
def test_offsite_copy_renders_only_where_the_env_lists_it(tmp_path: Path, features: list[str]) -> None:
    """restic-offsite renders for an env that doesn't list the off-host copy, or reads less than its whole sealed backups-offsite."""
    env_dir = copy_sample(tmp_path, *_APPS_AND_OFFSITE) / "envs" / "env-00"
    set_switches(env_dir, features=features)
    render_switches(env_dir, tmp_path)
    docs = flux_built(tmp_path, "env-00", "features")
    listed = "offsite-backup-copy" in features
    offsite = {("CronJob", "restic-offsite"), ("Secret", "backups-offsite")}
    assert {(doc["kind"], doc["metadata"]["name"]) for doc in docs} & offsite == (offsite if listed else set())
    assert [_container(doc)["envFrom"] for doc in docs if doc["metadata"]["name"] == "restic-offsite"] == (
        [[{"secretRef": {"name": "backups-offsite"}}]] if listed else [])


# Exits 10 for a destination with no config or a source that isn't there, and 1 for a copy into */pvc-bad; prints a
# file name it must not leak, on stdout and stderr.
_FAKE_COPY = """#!/bin/sh
echo "$*" >> "$LOG"
echo "tree 1: file private-file-name"; echo "tree 1: file private-file-name" >&2
case "$3" in cat) [ -e "$2/config" ] || exit 10 ;; init) [ -d "$5" ] || exit 10; mkdir -p "$2"; touch "$2/config" ;; esac
case "$3 $2" in "--no-lock "*/pvc-bad) exit 1 ;; "--no-lock "*) [ -d "$6" ] || exit 10 ;; esac
"""


@pytest.mark.parametrize(("repos", "code", "lines"), [
    pytest.param(["host-etcd-snapshots", "ns-a/pvc-x"], 0, ["PASS host-etcd-snapshots", "PASS ns-a/pvc-x"], id="every-repository"),
    pytest.param(["host-etcd-snapshots", "ns-a/pvc-x", "ns-b/pvc-bad"], 1,
                 ["PASS host-etcd-snapshots", "PASS ns-a/pvc-x", "FAIL ns-b/pvc-bad: restic exited 1"], id="a-copy-fails"),
    pytest.param(["ns-a/pvc-x"], 0, ["SKIP host-etcd-snapshots: not made yet", "PASS ns-a/pvc-x"],
                 id="before-the-first-etcd-copy"),
    pytest.param(["host-etcd-snapshots", "ns-platform-backups/pvc-x", "ns-platform-drill/pvc-drill"], 0,
                 ["PASS host-etcd-snapshots", "PASS ns-platform-backups/pvc-x",
                  "SKIP ns-platform-drill/pvc-drill: jarvis drill's, which it deletes"], id="during-a-drill"),
])  # fmt: skip
def test_offsite_copy_script_inits_and_copies_every_repository(tmp_path: Path, repos: list[str], code: int, lines: list[str]) -> None:
    """The off-host copy misses a repository, fails for one not made yet, copies a drill's that it never prunes, takes a lock,
    inits with other chunker parameters, or hides a failed copy."""
    offsite, data = tmp_path / "offsite", tmp_path / "data"
    container = _container(yaml_docs(ROOT / "core/feature/offsite-backup-copy/restic-offsite.yaml")[0])
    proc, calls = _run(tmp_path, container, _FAKE_COPY, repos, RESTIC_REPOSITORY=f"{offsite}/")
    assert (proc.returncode, proc.stdout.splitlines()) == (code, lines), proc.stdout
    assert "private-file-name" not in proc.stdout + proc.stderr
    asked = [] if "host-etcd-snapshots" in repos else [f"--repo {offsite}/host-etcd-snapshots cat config"]
    copied = [repo for repo in repos if not repo.startswith("ns-platform-drill/")]
    assert calls == [f"--repo {offsite}/probe cat config", *asked, *(call for repo in copied for call in (
        f"--repo {offsite}/{repo} cat config",
        f"--repo {offsite}/{repo} init --from-repo {data}/{repo} --copy-chunker-params",
        f"--repo {offsite}/{repo} --no-lock copy --from-repo {data}/{repo}"))]  # fmt: skip


@pytest.mark.parametrize(("fake", "code"), [pytest.param(_FAKE_COPY, 10, id="copied-before"),
                                            pytest.param(_FAKE_COPY.replace("\n", '\ncase "$2 $3" in */host-etcd-snapshots\\ cat) exit 12 ;; esac\n', 1), 12,
                                                         id="refused")])
def test_offsite_copy_fails_for_a_repository_lost_after_its_first_copy(tmp_path: Path, fake: str, code: int) -> None:
    """The off-host copy skips a local repository that is gone as if nothing had made it yet, though the target has it or
    refuses its password."""
    copied = tmp_path / "offsite" / "host-etcd-snapshots"
    copied.mkdir(parents=True)
    if code == 10:
        (copied / "config").touch()
    container = _container(yaml_docs(ROOT / "core/feature/offsite-backup-copy/restic-offsite.yaml")[0])
    proc, _ = _run(tmp_path, container, fake, ["ns-a/pvc-x"], RESTIC_REPOSITORY=f"{tmp_path / 'offsite'}/")
    assert (proc.returncode, proc.stdout.splitlines()) == (1, [f"FAIL host-etcd-snapshots: restic exited {code}", "PASS ns-a/pvc-x"])


def test_offsite_copy_fails_every_repository_at_once_when_the_target_is_down(tmp_path: Path) -> None:
    """A target that does not answer the first probe, or refuses its login, fails each repository, one not made yet included,
    and nothing more runs."""
    container = _container(yaml_docs(ROOT / "core/feature/offsite-backup-copy/restic-offsite.yaml")[0])
    proc, calls = _run(tmp_path, container, '#!/bin/sh\necho "$*" >> "$LOG"\nexit 1\n', ["ns-a/pvc-x"], RESTIC_REPOSITORY="rest:http://down/")  # fmt: skip
    assert (proc.returncode, proc.stdout.splitlines()) == (1, [
        "FAIL host-etcd-snapshots: off-host target not reachable or refused the login (probe exited 1)",
        "FAIL ns-a/pvc-x: off-host target not reachable or refused the login (probe exited 1)",
    ])
    assert calls == ["--repo rest:http://down/probe cat config"]
