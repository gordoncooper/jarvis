"""jarvis restore on a fake cluster: it pauses the source, then writes a Direct destination."""

from __future__ import annotations

import contextlib
import copy
import functools
import io
import itertools
import json
import subprocess
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from subprocess import CompletedProcess

import pytest
import yaml

from jarvis.backups import restore as restore_tool
from jarvis.env.runtime import kubectl_command
from support import completed, write_env_marker


@pytest.fixture(autouse=True)
def _instance(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """restore checks env-00's repository marker in the instance before it reads the cluster."""
    write_env_marker(tmp_path, "env-00")
    monkeypatch.setenv("INSTANCE", str(tmp_path))


def _pvc(namespace: str, name: str, *, volume: str = "pv", **meta: object) -> dict:
    """A PVC made at 00:00:10, bound to volume ("" while unbound); meta holds its annotations or labels."""
    created = {"name": name, "namespace": namespace, "creationTimestamp": "2026-10-29T00:00:10Z"}
    return {"metadata": {**created, **meta}, "spec": {"volumeName": volume}}


def _mover(source: str, parallelism: int) -> dict:
    """A VolSync mover Job, which its ReplicationSource controls."""
    owner = {"apiVersion": "volsync.backube/v1alpha1", "kind": "ReplicationSource", "name": source, "controller": True}
    return {"metadata": {"name": f"mover-{parallelism}", "ownerReferences": [owner]}, "spec": {"parallelism": parallelism}}


def _mounting(kind: str, placement: dict, *, name: str | None = None, claim="pending", replicas=1) -> dict:
    """A Deployment, StatefulSet or CronJob whose pods mount claim, placed by placement."""
    volume = {"name": "data", "persistentVolumeClaim": {"claimName": claim}}
    template = {"template": {"spec": {**placement, "volumes": [volume]}}}
    if kind == "cronjob":
        return {"metadata": {"name": name or kind}, "spec": {"jobTemplate": {"spec": template}}}
    return {"metadata": {"name": name or kind}, "spec": {"replicas": replicas, **template}}


_PLACED = {
    "nodeSelector": {"disk": "fast"},
    "affinity": {
        "nodeAffinity": {
            "requiredDuringSchedulingIgnoredDuringExecution": {
                "nodeSelectorTerms": [
                    {"matchExpressions": [{"key": "zone", "operator": "In", "values": ["a"]}]}
                ]
            }
        }
    },
    "tolerations": [{"key": "dedicated", "operator": "Exists", "effect": "NoSchedule"}],
}
_LOW = {**_PLACED, "priorityClassName": "low"}
# _PLACED as VolSync's mover takes it: the nodeSelector joins the required node term.
_MOVER_PLACED = {
    "affinity": {"nodeAffinity": {"requiredDuringSchedulingIgnoredDuringExecution": {"nodeSelectorTerms": [
        {"matchExpressions": [{"key": "zone", "operator": "In", "values": ["a"]},
                              {"key": "disk", "operator": "In", "values": ["fast"]}]}]}}},
    "tolerations": _PLACED["tolerations"],
}  # fmt: skip
_WRITER = _mounting("deployment", {}, name="writer", claim="drill", replicas=2)
_SNAPSHOT_LOG = "restoring abc to /data\n"
_NO_SNAPSHOT_LOG = "No eligible snapshots found\n=== No data will be restored ===\n"
_ALL = {"in_namespace": None, "all_pvcs": True}


def _volume(*nodes: str) -> dict:
    """PV pv-old as local-path makes it, pinned to nodes by hostname."""
    match = [{"matchExpressions": [{"key": "kubernetes.io/hostname", "operator": "In", "values": list(nodes)}]}] if nodes else []
    return {"metadata": {"name": "pv-old"}, "spec": {"nodeAffinity": {"required": {"nodeSelectorTerms": match}}}}


_ON_GONE_NODE = _volume("node-gone")
_FLUX = {"kustomize.toolkit.fluxcd.io/name": "demo", "kustomize.toolkit.fluxcd.io/namespace": "flux-system"}
_SUSPEND_DEMO, _RESUME_DEMO = (["patch", "kustomization", "demo", "-n", "flux-system", "--type", "merge", "-p",
                                json.dumps({"spec": {"suspend": state}})] for state in (True, False))


def _not_found(argv: list[str], kind: str) -> CompletedProcess[str]:
    return completed(argv, returncode=1, stderr=f'Error from server (NotFound): {kind} "{argv[2]}" not found')


@dataclass
class _Cluster:
    """kubectl on a fake cluster (PVC demo/drill unless items says otherwise, VolSync's objects, the rebuild hold, pods and workloads) that binds an unbound PVC once a mover mounts it and records each call."""

    items: list[dict] = field(default_factory=lambda: [_pvc("demo", "drill")])
    will_pause: bool = True
    logs: str = _SNAPSHOT_LOG
    hold: list[str] | None = None
    marker: str = "env-00"
    destination_done: bool = True
    # A bound PVC with no source (its namespace is not enrolled), and a PVC with no restic Secret.
    no_source: bool = False
    no_secret: bool = False
    drop_source_after_hold: bool = False
    # Claims whose source never pauses, as one whose mover still runs.
    never_paused: set[str] = field(default_factory=set)
    interrupt_destination: bool = False
    interrupt_resume: bool = False
    jobs: list[dict] = field(default_factory=lambda: [_mover("drill", 0)])
    # The PVs, nodes node-a and node-b (hostname host-b), the claims made again, and how many reads still find what Kyverno
    # made from a deleted one.
    pvs: list[dict] = field(default_factory=list)
    made: list[dict] = field(default_factory=list)
    generated: int = 0
    interrupt_create: bool = False
    pods: list[dict] = field(default_factory=list)
    deployments: list[dict] = field(default_factory=list)
    statefulsets: list[dict] = field(default_factory=list)
    cronjobs: list[dict] = field(default_factory=list)
    calls: list[list[str]] = field(default_factory=list)
    applied: list[dict] = field(default_factory=list)
    bound: set[str] = field(default_factory=set)
    paused: set[str] = field(default_factory=set)
    resumed: set[str] = field(default_factory=set)
    suspended: set[str] = field(default_factory=set)

    def _pvcs(self, argv: list[str]) -> list[dict]:
        """The PVCs in argv's namespace (all of them with -A), each bound once a destination's mover mounted it."""
        return [{**pvc, "spec": {"volumeName": "pv-bound"}} if pvc["metadata"]["name"] in self.bound else pvc
                for pvc in self.items if "-A" in argv or pvc["metadata"]["namespace"] == argv[argv.index("-n") + 1]]

    def kubectl(self, args: Sequence[str], input: str | None = None) -> CompletedProcess[str]:
        argv = list(args)
        self.calls.append(argv)
        listed = {"pods": self.pods, "deployment": self.deployments, "statefulset": self.statefulsets,
                  "cronjob": self.cronjobs, "jobs": self.jobs}  # fmt: skip
        if argv[:2] == ["get", "pvc"] and not argv[2].startswith("-"):
            return completed(argv, next(pvc for pvc in self._pvcs(argv) if pvc["metadata"]["name"] == argv[2]))
        if argv[:2] == ["get", "pvc"]:
            return completed(argv, {"items": self._pvcs(argv)})
        if argv[0] == "get" and argv[1] in listed:
            return completed(argv, {"items": listed[argv[1]]})
        if argv[:2] == ["get", "nodes"]:
            return completed(argv, {"items": [{"metadata": {"name": node, "labels": {"kubernetes.io/hostname": host}}}
                                              for node, host in (("node-a", "node-a"), ("node-b", "host-b"))]})  # fmt: skip
        if argv[:2] == ["get", "pv"]:
            return completed(argv, {"items": self.pvs})
        if argv[:2] == ["get", "secrets,replicationsources"]:
            self.generated -= 1
            return completed(argv, "secret/restic-drill\nreplicationsource.volsync.backube/drill\n" if self.generated >= 0 else "")
        if argv[:2] == ["get", "node"] and argv[2] not in {"node-a", "node-b"}:
            return _not_found(argv, "nodes")
        if argv[:2] == ["get", "secret"] and self.no_secret:
            return _not_found(argv, "secrets")
        if argv[:2] in (["get", "node"], ["get", "secret"]):
            return completed(argv, f"{argv[1]}/{argv[2]}\n")
        if argv[:3] == ["get", "configmap", "cluster-vars"]:
            return completed(argv, {"data": {"jarvis_env": self.marker}})
        if argv[:3] == ["get", "configmap", restore_tool.HOLD_NAME]:
            if self.hold is None:
                return _not_found(argv, "configmaps")
            return completed(argv, {"data": {"repos": "\n".join(self.hold) + "\n"}})
        if argv[:2] == ["get", "replicationsource"]:
            if self.drop_source_after_hold and self.hold is None:
                return _not_found(argv, "replicationsources.volsync.backube")
            name = argv[2]
            unbound = any(pvc["metadata"]["name"] == name and not pvc["spec"].get("volumeName") for pvc in self.items)
            if self.no_source or (unbound and name not in self.bound):
                return _not_found(argv, "replicationsources.volsync.backube")
            # The rebuild hold keeps a source paused whatever its PVC's annotation says.
            paused = (self.will_pause and name not in self.never_paused and name in self.paused
                      and (name not in self.resumed or self.hold is not None))
            return completed(argv, {"spec": {"paused": paused}})
        if argv[:2] == ["get", "replicationdestination"] and self.destination_done:
            status = {"lastManualSync": self.applied[-1]["spec"]["trigger"]["manual"],
                      "latestMoverStatus": {"result": "Successful", "logs": self.logs}}  # fmt: skip
            return completed(argv, {"status": status})
        if argv[:2] == ["get", "replicationdestination"]:
            # As VolSync shows one that waits on its repository's Secret.
            waiting = {"type": "Synchronizing", "status": "False", "reason": "Error",
                       "message": f'Secret "restic-{argv[2].removeprefix("restore-")}" not found'}  # fmt: skip
            return completed(argv, {"status": {"conditions": [waiting], "latestMoverStatus": {}}})
        if argv[:2] == ["get", "kustomization"]:
            return completed(argv, {"spec": {"suspend": argv[2] in self.suspended}})
        if argv[:2] == ["patch", "kustomization"]:
            self.suspended = self.suspended | {argv[2]} if json.loads(argv[-1])["spec"]["suspend"] else self.suspended - {argv[2]}
        if argv[:2] == ["annotate", "pvc"]:
            for pvc in (pvc for pvc in self.items if pvc["metadata"]["name"] == argv[2]):
                annotations = dict(pvc["metadata"].get("annotations") or {})
                for arg in argv[5:]:
                    if arg.endswith("-"):
                        annotations.pop(arg[:-1], None)
                    elif "=" in arg and not arg.startswith("--"):
                        annotations |= dict([arg.split("=", 1)])
                pvc["metadata"]["annotations"] = annotations
        if argv[:2] == ["annotate", "pvc"] and "backup=paused" in argv:
            self.paused.add(argv[2])
        elif argv[:2] == ["annotate", "pvc"] and "backup-" in argv:
            if self.interrupt_resume:
                self.interrupt_resume = False
                raise KeyboardInterrupt
            self.resumed.add(argv[2])
        elif argv[:2] == ["apply", "-f"]:
            doc = yaml.safe_load(input or "")
            if doc["kind"] == "ConfigMap":
                self.hold = doc["data"]["repos"].splitlines()
            elif self.interrupt_destination:
                raise KeyboardInterrupt
            else:
                self.applied.append(doc)
                self.bound.add(doc["spec"]["restic"]["destinationPVC"])
        elif argv[:3] == ["delete", "configmap", restore_tool.HOLD_NAME]:
            self.hold = None
        elif argv[:2] == ["delete", "pvc"]:
            self.items = [pvc for pvc in self.items if pvc["metadata"]["name"] != argv[2]]
        elif argv[0] == "create":
            if self.interrupt_create:
                raise KeyboardInterrupt
            # JSON as kubectl reads it as written, where YAML can read a value such as 1234e56 as a number.
            claim = json.loads(input or "")
            self.made.append(claim)
            self.items.append({**claim, "metadata": {**claim["metadata"], "uid": "new-uid", "creationTimestamp": _MADE}})
            return completed(argv, self.items[-1])
        elif argv[:2] not in (["annotate", "pvc"], ["delete", "replicationdestination"], ["scale", "deployment"],
                              ["scale", "statefulset"], ["patch", "cronjob"], ["patch", "kustomization"]):
            return completed(argv, returncode=1, stderr=f"unexpected kubectl: {argv}")
        return completed(argv, "done\n")


def _boom(_seconds: float) -> None:
    raise AssertionError("slept")


_KUBECONFIG = Path("/home/op/.kube/jarvis-env-00.yaml")
_KUBECTL = kubectl_command(_KUBECONFIG)


def _run(cluster: _Cluster, *, kubectl=None, **kwargs: object) -> int:
    """restore on cluster, for namespace demo unless kwargs say otherwise, with a clock that never sleeps."""
    args = {"env": "env-00", "in_namespace": "demo", "all_pvcs": False, "monotonic": lambda: 0.0, "sleep": _boom,
            "now": lambda: 1000.0, "kubeconfig": _KUBECONFIG, **kwargs}  # fmt: skip
    return restore_tool.run(kubectl or cluster.kubectl, **args)  # type: ignore[arg-type]


def _changes(cluster: _Cluster) -> list[list[str]]:
    """The kubectl calls that were not reads, in order."""
    return [call for call in cluster.calls if call[0] != "get"]


_AS_OF = "2026-10-29T00:00:09Z"  # a second before the PVCs were made
_MADE = "2026-10-29T06:00:10Z"  # when a claim is made again


def _restored(*pvcs: str) -> list[str]:
    """What restore prints for each PVC it restores from the default snapshot."""
    lines = []
    for pvc in pvcs:
        lines += [f"pause {pvc}", f"restore {pvc} as-of {_AS_OF}", f"PASS restore {pvc} snapshot unknown"]
    return lines


_DRILL_WRITTEN = ["pause demo/drill", f"restore demo/drill as-of {_AS_OF}"]
_DRILL_UNDO = [f"{_KUBECTL} delete replicationdestination restore-drill -n demo --wait=true",
               f"{_KUBECTL} annotate pvc drill -n demo backup-"]  # fmt: skip
_UNLEARNED = ("demo/drill: its mover finished, but restore didn't learn what it did: run the lines above, and look at the data before you"
              " restore it again")
_PAUSE_DRILL = ["annotate", "pvc", "drill", "-n", "demo", "backup=paused", "--overwrite"]
_APPLY = ["apply", "-f", "-"]
_RESUME_DRILL = ["annotate", "pvc", "drill", "-n", "demo", "backup-"]
_DELETE_HOLD = ["delete", "configmap", restore_tool.HOLD_NAME, "-n", restore_tool.HOLD_NAMESPACE, "--wait=true",
                "--ignore-not-found=true"]  # fmt: skip
_DELETE_DESTINATION = ["delete", "replicationdestination", "restore-drill", "-n", "demo", "--wait=true",
                       "--ignore-not-found=true"]  # fmt: skip
# Restoring drill: the pause, the destination, its deletion (the resume comes after, unless the hold is set).
_RESTORE_DRILL = [_PAUSE_DRILL, _APPLY, _DELETE_DESTINATION]


@pytest.mark.parametrize(
    ("argv", "error"),
    [
        pytest.param([], "one of the arguments --namespace --all is required", id="neither"),
        pytest.param(["--namespace", "demo", "--all"], "argument --all: not allowed with argument --namespace",
                     id="both"),
    ],
)
def test_cli_takes_one_namespace_or_all(argv: list[str], error: str, capsys) -> None:
    """jarvis restore restores one namespace or every PVC, so it refuses neither flag and both."""
    with pytest.raises(SystemExit) as refused:
        restore_tool.main(["--env", "env-00", *argv])
    out, err = capsys.readouterr()
    assert (refused.value.code, out, err.splitlines()[-1]) == (2, "", f"jarvis restore: error: {error}")


def test_kubectl_is_bound_to_the_environment_file(tmp_path: Path, monkeypatch, capsys) -> None:
    """restore runs kubectl on the default kubeconfig instead of the env's own (the marker read first names another env, so that is its only call)."""
    kubeconfig = tmp_path / ".kube" / "jarvis-env-00.yaml"
    kubeconfig.parent.mkdir()
    kubeconfig.touch()
    monkeypatch.setenv("HOME", str(tmp_path))
    seen: list[list[str]] = []

    def record(argv: list[str], **_kwargs: object) -> CompletedProcess[str]:
        seen.append(argv)
        return completed(argv, {"data": {"jarvis_env": "env-other"}})

    monkeypatch.setattr(subprocess, "run", record)
    assert restore_tool.main(["--env", "env-00", "--namespace", "demo"]) == 1
    assert seen == [["kubectl", "--kubeconfig", str(kubeconfig), "get", "configmap", "cluster-vars",
                     "-n", "flux-system", "-o", "json"]]  # fmt: skip
    assert capsys.readouterr().out == (
        "SUMMARY restored=0 accepted=0 retired=0\nFAIL refusing cluster whose environment marker is not ENV=env-00\n"
    )


def test_missing_environment_kubeconfig_refuses_before_kubectl(tmp_path: Path, monkeypatch, capsys) -> None:
    """With no ~/.kube/jarvis-<env>.yaml, restore refuses before any kubectl call."""
    monkeypatch.setenv("HOME", str(tmp_path))

    def forbidden(*_args: object, **_kwargs: object) -> CompletedProcess[str]:
        raise AssertionError("kubectl must not run")

    monkeypatch.setattr(subprocess, "run", forbidden)
    assert restore_tool.main(["--env", "env-00", "--namespace", "demo"]) == 1
    assert capsys.readouterr().out == f"FAIL kubeconfig does not exist: {tmp_path}/.kube/jarvis-env-00.yaml\n"


def test_repository_environment_marker_must_match(tmp_path: Path, capsys) -> None:
    """An instance whose env-00 marker names another env refuses before any kubectl call."""
    write_env_marker(tmp_path, "env-00", "wrong-env")
    cluster = _Cluster()
    assert _run(cluster) == 1
    assert capsys.readouterr().out == (
        "SUMMARY restored=0 accepted=0 retired=0\nFAIL ENV=env-00 does not match its repository marker\n"
    )
    assert cluster.calls == []


_UNBOUND = {"items": [_pvc("demo", "drill"), _pvc("demo", "pending", volume="")]}
_HOLD = {"hold": ["ns-demo/pvc-drill"]}


@pytest.mark.parametrize(
    ("knobs", "flags", "message"),
    [
        pytest.param({"marker": "wrong-env"}, {}, "refusing cluster whose environment marker is not ENV=env-00",
                     id="cluster-marker"),
        pytest.param(_HOLD, {"in_namespace": "typo"}, "no PVC to restore", id="no-pvc-in-namespace"),
        pytest.param({}, {"retire": ["ns-other/pvc-gone"]}, "--retire and --accept-empty are only valid with --all",
                     id="retire-without-all"),
        pytest.param({}, {"accept_empty": ["demo/drill"]}, "--retire and --accept-empty are only valid with --all",
                     id="accept-empty-without-all"),
        pytest.param(_HOLD, {**_ALL, "accept_empty": ["other/missing"]}, "accepted PVC is not selected: other/missing",
                     id="accept-empty-unselected"),
        pytest.param(_HOLD, {**_ALL, "retire": ["ns-other/pvc-gone"]},
                     "retired repository is not missing from the hold: ns-other/pvc-gone", id="retire-not-in-hold"),
        pytest.param(_HOLD, {**_ALL, "retire": ["ns-demo/pvc-drill"]},
                     "retired repository is not missing from the hold: ns-demo/pvc-drill", id="retire-with-a-pvc"),
        pytest.param(_UNBOUND, {}, "demo/pending: unbound and no Deployment, StatefulSet or CronJob mounts it;"
                     " pass --node <node> to choose the node its volume lives on", id="no-workload-mounts-it"),
        pytest.param({**_UNBOUND, "deployments": [_mounting("deployment", _PLACED)],
                      "cronjobs": [_mounting("cronjob", {})]}, {},
                     "demo/pending: the workloads that mount it ask for different placement; pass --node <node>",
                     id="workloads-disagree"),
        pytest.param(_UNBOUND, {"node": "node-z"},
                     'node node-z: Error from server (NotFound): nodes "node-z" not found', id="unknown-node"),
        pytest.param(_UNBOUND, {"node": "Node_A"}, "invalid node name: Node_A", id="invalid-node-name"),
        pytest.param({"items": [_pvc("demo", "drill", volume="pv-old")], "pvs": [_ON_GONE_NODE]}, {},
                     "demo/drill: its volume's node node-gone is gone; pass --node <node> to make the claim again"
                     " and restore it there", id="node-gone-without-node"),
        pytest.param({"items": [_pvc("demo", "drill", volume="pv-old", annotations={"backup": "none"})],
                      "pvs": [_ON_GONE_NODE]}, {},
                     "demo/drill: its volume's node node-gone is gone; pass --node <node> to make the claim again"
                     " (backup: none, so it binds where its pod next runs)", id="backup-none-node-gone-without-node"),
    ],
)
def test_refuses_before_any_change(knobs: dict, flags: dict, message: str, capsys) -> None:
    """A restore refusal (the marker, a flag, an unbound PVC's node) comes after its first change."""
    cluster = _Cluster(**knobs)
    assert _run(cluster, **flags) == 1
    assert capsys.readouterr().out == f"SUMMARY restored=0 accepted=0 retired=0\nFAIL {message}\n"
    assert _changes(cluster) == []


@pytest.mark.parametrize(
    ("as_of", "restored_as_of"),
    [
        pytest.param(None, _AS_OF, id="a-second-before-the-pvc"),
        pytest.param("2026-10-29T12:00:00Z", "2026-10-29T12:00:00Z", id="as-of-utc"),
        pytest.param("2026-10-29T13:00:00+01:00", "2026-10-29T12:00:00Z", id="as-of"),
    ],
)
def test_restore_pauses_the_source_then_writes_a_direct_destination(
    as_of: str | None, restored_as_of: str, capsys
) -> None:
    """restore writes the PVC other than in place from the right snapshot (the last before the PVC was made, or --as-of), or leaves the source paused or the destination behind."""
    cluster = _Cluster()
    assert _run(cluster, as_of=as_of) == 0
    assert cluster.applied == [{
        "apiVersion": "volsync.backube/v1alpha1",
        "kind": "ReplicationDestination",
        "metadata": {"name": "restore-drill", "namespace": "demo"},
        "spec": {
            "trigger": {"manual": "restore-1000"},
            "restic": {"destinationPVC": "drill", "repository": "restic-drill", "copyMethod": "Direct",
                       "enableFileDeletion": True, "restoreAsOf": restored_as_of},
        },
    }]  # fmt: skip
    assert _changes(cluster) == [*_RESTORE_DRILL, _RESUME_DRILL]
    assert capsys.readouterr().out.splitlines() == [
        "pause demo/drill", f"restore demo/drill as-of {restored_as_of}", "PASS restore demo/drill snapshot unknown",
        "SUMMARY restored=1 accepted=0 retired=0",
    ]


@pytest.mark.parametrize(
    ("scope", "restored"),
    [
        pytest.param({}, ["demo/drill"], id="namespace"),
        pytest.param(_ALL, ["demo/drill", "other/keep"], id="all"),
    ],
)
def test_restore_takes_every_enrolled_pvc_in_scope(scope: dict, restored: list[str], capsys) -> None:
    """restore skips a PVC marked backup: none and VolSync's own; --namespace keeps to its namespace."""
    skipped = [_pvc("demo", "scratch", annotations={"backup": "none"}),
               _pvc("demo", "mover", labels={"app.kubernetes.io/created-by": "volsync"})]  # fmt: skip
    cluster = _Cluster([_pvc("demo", "drill"), _pvc("other", "keep"), *skipped])
    assert _run(cluster, **scope) == 0
    written = [f"{doc['metadata']['namespace']}/{doc['spec']['restic']['destinationPVC']}" for doc in cluster.applied]
    assert written == restored
    assert capsys.readouterr().out.splitlines() == [
        *_restored(*restored), f"SUMMARY restored={len(restored)} accepted=0 retired=0",
    ]


_DRILL_VOLUME = {"volumes": [{"name": "data", "persistentVolumeClaim": {"claimName": "drill"}}]}
_HOLDERS = [  # pods that mount drill: running, not started, terminating (still running, or done), finished
    {"metadata": {"name": "app"}, "spec": _DRILL_VOLUME, "status": {"phase": "Running"}},
    {"metadata": {"name": "starting"}, "spec": _DRILL_VOLUME},
    {"metadata": {"name": "stopping", "deletionTimestamp": "2026-10-29T00:00:00Z"}, "spec": _DRILL_VOLUME,
     "status": {"phase": "Running"}},
    {"metadata": {"name": "old-mover", "deletionTimestamp": "2026-10-29T00:00:00Z"}, "spec": _DRILL_VOLUME,
     "status": {"phase": "Succeeded"}},
    {"metadata": {"name": "done"}, "spec": _DRILL_VOLUME, "status": {"phase": "Succeeded"}},
]


_UNBOUND_DRILL = {"items": [_pvc("demo", "drill", volume="")]}


@pytest.mark.parametrize(
    ("knobs", "flags", "message"),
    [
        pytest.param({"no_source": True}, {}, "no ReplicationSource", id="bound-with-no-source"),
        pytest.param({"will_pause": False}, {}, "its ReplicationSource is not paused", id="source-never-pauses"),
        pytest.param({"jobs": [_mover("drill", 1), _mover("keep", 0)]}, {}, "its ReplicationSource's mover Job still runs",
                     id="mover-still-running"),
        pytest.param({"pods": _HOLDERS}, {}, "pods still mounted (app, starting, stopping, old-mover)",
                     id="a-pod-mounts-the-pvc"),
        pytest.param({"no_secret": True}, {}, "no Secret restic-drill", id="no-restic-secret"),
        # An unbound PVC has no source yet, but still waits for its Secret and for every pod that mounts it.
        pytest.param({**_UNBOUND_DRILL, "no_secret": True}, {"node": "node-a"}, "no Secret restic-drill",
                     id="unbound-with-no-secret"),
        pytest.param({**_UNBOUND_DRILL, "pods": _HOLDERS}, {"node": "node-a"},
                     "pods still mounted (app, starting, stopping, old-mover)", id="unbound-and-mounted"),
    ],
)
def test_restore_writes_nothing_until_the_source_has_paused(knobs: dict, flags: dict, message: str, capsys) -> None:
    """restore writes a destination while the source isn't paused, its mover or a pod still mounts the PVC, or its restic Secret is missing."""
    cluster = _Cluster(**knobs)
    assert _run(cluster, pause_budget_s=0, **flags) == 1
    assert (cluster.applied, cluster.resumed) == ([], set())
    assert capsys.readouterr().out.splitlines() == [
        "pause demo/drill", f"{_KUBECTL} annotate pvc drill -n demo backup-", *([_RERUN_DRILL] if flags else []),
        "SUMMARY restored=0 accepted=0 retired=0", f"FAIL demo/drill: not ready to restore: {message}",
    ]


def test_pass_line_names_the_snapshot(capsys) -> None:
    """The PASS line names the snapshot restic restored, read from the mover log VolSync keeps."""
    logs = "restoring snapshot 3727b648 of [/data] at 2026-10-29 00:00:00.000000000 +0000 UTC by root@volsync to .\n"
    assert _run(_Cluster(logs=logs)) == 0
    assert capsys.readouterr().out.splitlines() == [
        *_DRILL_WRITTEN, "PASS restore demo/drill snapshot 3727b648", "SUMMARY restored=1 accepted=0 retired=0",
    ]


@pytest.mark.parametrize(
    ("knobs", "left", "message"),
    [
        pytest.param({"logs": _NO_SNAPSHOT_LOG}, [], "no eligible snapshots", id="no-snapshot"),
        pytest.param({"logs": ""}, [_UNLEARNED], "mover log has no restore result", id="empty-mover-log"),
        pytest.param({"destination_done": False}, [], 'ReplicationDestination did not finish: Synchronizing False: Secret '
                     '"restic-drill" not found; latest mover no mover result yet', id="destination-never-finishes"),
    ],
)
def test_restore_that_fails_after_writing_keeps_the_pause_for_a_rerun(knobs: dict, left: list[str], message: str, capsys) -> None:
    """A restore that fails after writing prints PASS, resumes the source or leaves out the undo plan, or a rerun then doesn't restore."""
    cluster = _Cluster(**knobs)
    assert _run(cluster, restore_budget_s=0) == 1
    assert capsys.readouterr().out.splitlines() == [
        *_DRILL_WRITTEN, *_DRILL_UNDO, *left, "SUMMARY restored=0 accepted=0 retired=0", f"FAIL demo/drill: {message}",
    ]
    assert cluster.resumed == set()
    cluster.logs, cluster.destination_done = _SNAPSHOT_LOG, True
    assert _run(cluster) == 0
    assert capsys.readouterr().out.splitlines() == [*_restored("demo/drill"), "SUMMARY restored=1 accepted=0 retired=0"]
    assert cluster.resumed == {"drill"}


@pytest.mark.parametrize(
    ("accept_empty", "rc", "lines", "hold", "resumed"),
    [
        pytest.param([], 1, [*_DRILL_UNDO, "SUMMARY restored=0 accepted=0 retired=0",
                             "FAIL demo/drill: no eligible snapshots"], ["ns-demo/pvc-drill"], set(), id="no-snapshot"),
        pytest.param(["demo/drill"], 0,
                     ["ACCEPT empty demo/drill", "HOLD lifted", "SUMMARY restored=0 accepted=1 retired=0"],
                     None, {"drill"}, id="accepted-empty"),
    ],
)
def test_restore_all_fails_closed_on_no_snapshot(
    accept_empty: list[str], rc: int, lines: list[str], hold: list[str] | None, resumed: set[str], capsys
) -> None:
    """restore-all passes, or lifts the hold for, a PVC with no snapshot that --accept-empty doesn't name, or doesn't accept and lift one it names."""
    cluster = _Cluster(logs=_NO_SNAPSHOT_LOG, hold=["ns-demo/pvc-drill"])
    assert _run(cluster, **_ALL, accept_empty=accept_empty) == rc
    assert capsys.readouterr().out.splitlines() == [*_DRILL_WRITTEN, *lines]
    assert (cluster.hold, cluster.resumed) == (hold, resumed)


def test_restore_all_on_an_empty_env_is_a_clean_no_op(capsys) -> None:
    """restore-all on a fresh env (no hold, no PVC) says so, exits 0 and changes nothing."""
    cluster = _Cluster([])
    assert _run(cluster, **_ALL) == 0
    assert capsys.readouterr().out == "nothing to restore: no rebuild hold and no PVC\n"
    assert _changes(cluster) == []


def _placement(destination: dict) -> dict:
    """Where a destination's mover runs: the placement restore gives VolSync."""
    return {key: value for key, value in destination["spec"]["restic"].items() if key.startswith("mover")}


def _pinned(node: str) -> dict:
    """The placement on a node the operator named, matched by name whatever its taints."""
    term = {"matchFields": [{"key": "metadata.name", "operator": "In", "values": [node]}]}
    return {"affinity": {"nodeAffinity": {"requiredDuringSchedulingIgnoredDuringExecution": {"nodeSelectorTerms": [term]}}},
            "tolerations": [{"operator": "Exists"}]}  # fmt: skip


def _as_mover(placement: dict) -> dict:
    """A placement as a destination gives it to VolSync's mover."""
    return {f"mover{key.title()}": value for key, value in placement.items()}


def test_unbound_pvc_is_restored_by_a_mover_placed_on_the_node(capsys) -> None:
    """An unbound PVC's restore mover lands off --node, or its mark is under a kubectl manager's name, whose fields Flux drops."""
    cluster = _Cluster([_pvc("demo", "pending", volume="")])
    assert _run(cluster, node="node-a") == 0
    assert _changes(cluster) == [
        ["annotate", "pvc", "pending", "-n", "demo", f"{restore_tool.REMADE}=unbound", "--field-manager=jarvis-restore"],
        ["annotate", "pvc", "pending", "-n", "demo", "backup=paused", "--overwrite"],
        _APPLY,
        ["delete", "replicationdestination", "restore-pending", "-n", "demo", "--wait=true", "--ignore-not-found=true"],
        ["annotate", "pvc", "pending", "-n", "demo", f"{restore_tool.REMADE}-"],
        ["annotate", "pvc", "pending", "-n", "demo", "backup-"],
    ]
    assert [(doc["spec"]["restic"]["destinationPVC"], _placement(doc)) for doc in cluster.applied] == [
        ("pending", _as_mover(_pinned("node-a")))]
    assert capsys.readouterr().out.splitlines() == [
        *_restored("demo/pending"), "SUMMARY restored=1 accepted=0 retired=0",
    ]


def test_node_is_unused_when_every_selected_pvc_is_bound(capsys) -> None:
    """--node goes unchecked when every PVC is bound, or moves a bound PVC's mover off its volume."""
    cluster = _Cluster([_pvc("demo", "bound")])
    assert _run(cluster, node="node-a", **_ALL) == 0
    assert ["get", "node", "node-a", "-o", "name"] in cluster.calls
    assert [_placement(doc) for doc in cluster.applied] == [{}]
    assert capsys.readouterr().out.splitlines() == [
        "node node-a: no PVC needed it", *_restored("demo/bound"), "SUMMARY restored=1 accepted=0 retired=0",
    ]


def test_restore_all_node_pins_every_unbound_pvc(capsys) -> None:
    """A restore-all run with one --node places every unbound PVC's mover on that node, and no bound one's."""
    cluster = _Cluster([_pvc("demo", "one", volume=""), _pvc("other", "two", volume=""), _pvc("demo", "bound")])
    assert _run(cluster, **_ALL, node="node-a") == 0
    placed = [(doc["metadata"]["namespace"], doc["spec"]["restic"]["destinationPVC"], _placement(doc)) for doc in cluster.applied]
    assert placed == [("demo", "bound", {}), ("demo", "one", _as_mover(_pinned("node-a"))),
                      ("other", "two", _as_mover(_pinned("node-a")))]  # fmt: skip
    assert capsys.readouterr().out.splitlines() == [
        *_restored("demo/bound", "demo/one", "other/two"), "SUMMARY restored=3 accepted=0 retired=0",
    ]


@pytest.mark.parametrize(
    ("kind", "template", "node", "placement"),
    [
        pytest.param("deployment", _PLACED, None, _MOVER_PLACED, id="deployment"),
        pytest.param("statefulset", _PLACED, None, _MOVER_PLACED, id="statefulset"),
        pytest.param("cronjob", _PLACED, None, _MOVER_PLACED, id="cronjob"),
        pytest.param("deployment", {"nodeSelector": {"disk": "fast"}}, None, {"affinity": {"nodeAffinity": {
            "requiredDuringSchedulingIgnoredDuringExecution": {"nodeSelectorTerms": [
                {"matchExpressions": [{"key": "disk", "operator": "In", "values": ["fast"]}]}]}}}}, id="node-selector-only"),
        pytest.param("deployment", {"tolerations": _PLACED["tolerations"]}, None, {"tolerations": _PLACED["tolerations"]},
                     id="tolerations-only"),
        # The mover is VolSync's own pod, which admission lets in at any class.
        pytest.param("deployment", _LOW, None, _MOVER_PLACED, id="priority-class-not-copied"),
        pytest.param("deployment", {"nodeName": "node-b"}, None, _pinned("node-b"), id="pinned-by-node-name"),
        pytest.param("deployment", _PLACED, "node-b", _pinned("node-b"), id="node-wins"),
    ],
)  # fmt: skip
def test_mover_placement_comes_from_the_workload_or_the_node(
    kind: str, template: dict, node: str | None, placement: dict
) -> None:
    """An unbound PVC's restore mover ignores --node or its workload's nodeSelector or nodeName, so local-path makes its volume elsewhere."""
    cluster = _Cluster([])
    setattr(cluster, f"{kind}s", [_mounting(kind, template)])
    assert restore_tool.mover_placement(cluster.kubectl, "demo", "pending", node) == placement


def test_restore_places_an_unbound_pvcs_mover_where_its_workload_runs(capsys) -> None:
    """An unbound PVC's restore mover lands away from the workload that mounts it."""
    cluster = _Cluster([_pvc("demo", "pending", volume="")], deployments=[_mounting("deployment", _PLACED)])
    assert _run(cluster) == 0
    assert [_placement(doc) for doc in cluster.applied] == [_as_mover(_MOVER_PLACED)]
    assert capsys.readouterr().out.splitlines() == [
        *_restored("demo/pending"), "SUMMARY restored=1 accepted=0 retired=0",
    ]


def test_pvc_unbound_after_selection_fails_unplaced(capsys) -> None:
    """restore binds a PVC that came unbound after selection with no decided placement."""
    cluster = _Cluster()

    def kubectl(args: Sequence[str], input: str | None = None) -> CompletedProcess[str]:
        if list(args)[:3] == ["get", "pvc", "drill"]:
            return completed(args, _pvc("demo", "drill", volume=""))
        return cluster.kubectl(args, input)

    assert _run(cluster, kubectl=kubectl) == 1
    assert cluster.applied == []
    assert capsys.readouterr().out.splitlines() == [
        "pause demo/drill", f"{_KUBECTL} annotate pvc drill -n demo backup-",
        "SUMMARY restored=0 accepted=0 retired=0", "FAIL demo/drill: was bound when selected and is unbound now",
    ]


_LABELS = {**_FLUX, "commit": "1234e56"}  # a value YAML leaves unquoted, and kubectl reads as a number


def _stranded(name: str = "drill", **annotations: str) -> dict:
    """Claim demo/<name> bound to pv-old, as the API server keeps it, with the old volume's annotations."""
    claim = _pvc("demo", name, volume="pv-old", uid="old-uid", resourceVersion="7", labels=_LABELS,
                 finalizers=["kubernetes.io/pvc-protection"], ownerReferences=[{"kind": "App", "name": "demo"}],
                 annotations={"pv.kubernetes.io/bind-completed": "yes", "volume.kubernetes.io/selected-node": "node-gone",
                              "volume.beta.kubernetes.io/storage-provisioner": "rancher.io/local-path", "note": "kept", **annotations})
    claim["spec"] |= {"storageClassName": "local-path", "volumeMode": "Filesystem", "accessModes": ["ReadWriteOnce"]}
    return {**claim, "status": {"phase": "Bound"}}


def _made(**annotations: str) -> dict:
    """The claim restore makes again from _stranded: its own spec, unbound, under its own name."""
    return {"apiVersion": "v1", "kind": "PersistentVolumeClaim",
            "metadata": {"name": "drill", "namespace": "demo", "labels": _LABELS, "annotations": {"note": "kept", **annotations}},
            "spec": {"storageClassName": "local-path", "volumeMode": "Filesystem", "accessModes": ["ReadWriteOnce"]}}  # fmt: skip


_CREATE = ["create", "--field-manager=jarvis-restore", "-o", "json", "-f", "-"]
_REMADE = {restore_tool.REMADE: "node-gone"}
_UNMARK_DRILL = ["annotate", "pvc", "drill", "-n", "demo", f"{restore_tool.REMADE}-"]
_UNMARK_LINE = f"{_KUBECTL} {' '.join(_UNMARK_DRILL)}"
_RESUME_DEMO_LINE = f"{_KUBECTL} {' '.join(_RESUME_DEMO[:-1])} '{{\"spec\":{{\"suspend\":false}}}}'"
_RERUN_DRILL = "demo/drill is not restored yet: run the lines above, then this restore again"
_KYVERNO_MADE = ["get", "secrets,replicationsources", "-n", "demo", "-l", "generate.kyverno.io/trigger-uid=old-uid", "-o", "name"]


@pytest.mark.parametrize(
    ("nodes", "gone"),
    [
        pytest.param(("node-gone",), {("demo", "drill"): "node-gone"}, id="its-node-is-gone"),
        pytest.param(("node-gone", "node-b"), {}, id="one-of-its-nodes-is-left"),
        pytest.param(("node-a",), {}, id="its-node-is-there"),
        pytest.param(("host-b",), {}, id="its-node-is-there-by-hostname"),
        pytest.param(("node-b",), {}, id="its-node-is-there-by-name"),
        pytest.param((), {}, id="not-pinned"),
    ],
)
def test_a_claim_is_stranded_only_when_no_node_its_volume_names_is_left(nodes: tuple[str, ...], gone: dict) -> None:
    """restore takes a claim on a live node, or an unpinned one, for one whose node is gone, or misses one that is."""
    cluster = _Cluster(pvs=[_volume(*nodes)])
    assert restore_tool.stranded(cluster.kubectl, [_pvc("demo", "drill", volume="pv-old")]) == gone


def test_restore_makes_again_a_claim_whose_node_is_gone(capsys) -> None:
    """restore deletes a claim before its writers stop, makes it again while Kyverno still holds what it made from the old one, keeps the old volume, loses the claim's own fields, or restores from before its backups."""
    cluster = _Cluster([_stranded()], pvs=[_ON_GONE_NODE], deployments=[_WRITER], generated=2)
    clock = [0.0]
    assert _run(cluster, node="node-a", monotonic=lambda: clock[0], sleep=lambda seconds: clock.append(clock.pop() + seconds)) == 0
    assert _changes(cluster) == [
        _SUSPEND_DEMO, ["scale", "deployment", "writer", "-n", "demo", "--replicas=0"], _PAUSE_DRILL,
        ["delete", "pvc", "drill", "-n", "demo", "--wait=true"], _CREATE, *_RESTORE_DRILL[1:], _UNMARK_DRILL, _RESUME_DRILL,
        ["scale", "deployment", "writer", "-n", "demo", "--replicas=2"], _RESUME_DEMO,
    ]  # fmt: skip
    reads = [call for call in cluster.calls if call == _KYVERNO_MADE]
    assert len(reads) == 3 and cluster.calls.index(_CREATE) > len(cluster.calls) - 1 - cluster.calls[::-1].index(_KYVERNO_MADE)
    assert cluster.made == [_made(backup="paused", **_REMADE)]
    assert [(_placement(doc), doc["spec"]["restic"]["restoreAsOf"]) for doc in cluster.applied] == [
        (_as_mover(_pinned("node-a")), "2026-10-29T06:00:09Z")]
    assert capsys.readouterr().out.splitlines() == [
        "pause demo/drill", "remake demo/drill: node node-gone is gone", "restore demo/drill as-of 2026-10-29T06:00:09Z",
        "PASS restore demo/drill snapshot unknown", "SUMMARY restored=1 accepted=0 retired=0",
    ]  # fmt: skip


# VolSync's cache claim, on the gone node too: it goes with the source Kyverno deletes.
_CACHE = _pvc("demo", "volsync-src-drill-cache", volume="pv-old", labels={"app.kubernetes.io/created-by": "volsync"})


@pytest.mark.parametrize(("scope", "restored", "left"), [
    pytest.param({}, ["drill", "new"], ["left as they are, on a node still there: demo/kept"], id="namespace"),
    pytest.param(_ALL, ["drill", "kept", "new"], [], id="all"),
])  # fmt: skip
def test_a_claim_whose_node_is_gone_is_restored_alone_in_its_namespace(scope: dict, restored: list[str], left: list[str],
                                                                       capsys) -> None:
    """restore --namespace --node restores a claim on a node still there beside the one whose node is gone, leaves out an unbound one, or makes VolSync's own claim again; or restore --all (a rebuild) leaves one out."""
    cluster = _Cluster([_stranded(), _pvc("demo", "kept"), _pvc("demo", "new", volume=""), _CACHE], pvs=[_ON_GONE_NODE])
    assert _run(cluster, node="node-a", **scope) == 0
    assert [doc["spec"]["restic"]["destinationPVC"] for doc in cluster.applied] == restored
    assert capsys.readouterr().out.splitlines() == [
        *left, "pause demo/drill", "remake demo/drill: node node-gone is gone", "restore demo/drill as-of 2026-10-29T06:00:09Z",
        "PASS restore demo/drill snapshot unknown", *_restored(*(f"demo/{pvc}" for pvc in restored[1:])),
        f"SUMMARY restored={len(restored)} accepted=0 retired=0",
    ]  # fmt: skip


def test_a_backup_none_claim_whose_node_is_gone_is_only_made_again(capsys) -> None:
    """A backup: none claim whose node is gone is restored, loses its annotation, or stays on the old volume."""
    cluster = _Cluster([_stranded(backup="none")], pvs=[_ON_GONE_NODE], deployments=[_WRITER])
    assert _run(cluster, node="node-a") == 0
    assert _changes(cluster) == [
        _SUSPEND_DEMO, ["scale", "deployment", "writer", "-n", "demo", "--replicas=0"],
        ["delete", "pvc", "drill", "-n", "demo", "--wait=true"], _CREATE,
        ["scale", "deployment", "writer", "-n", "demo", "--replicas=2"], _RESUME_DEMO,
    ]  # fmt: skip
    assert cluster.made == [_made(backup="none")]
    assert capsys.readouterr().out.splitlines() == [
        "remake demo/drill: node node-gone is gone", "PASS remake demo/drill: backup: none, nothing to restore",
        "SUMMARY restored=0 accepted=0 retired=0",
    ]


@pytest.mark.parametrize(
    ("knobs", "failure"),
    [
        pytest.param({"generated": 99}, "FAIL demo/drill: Kyverno has not deleted what it made from the old claim:"
                     " secret/restic-drill, replicationsource.volsync.backube/drill", id="kyverno-keeps-them"),
        pytest.param({"interrupt_create": True}, None, id="interrupted"),
    ],
)  # fmt: skip
def test_a_claim_deleted_and_not_made_again_is_printed_to_create(knobs: dict, failure: str | None, capsys) -> None:
    """A restore stopped between a claim's delete and its create leaves no way to make the claim again as it was."""
    cluster = _Cluster([_stranded()], pvs=[_ON_GONE_NODE], **knobs)
    if failure is None:
        with pytest.raises(KeyboardInterrupt):
            _run(cluster, node="node-a")
    else:
        assert _run(cluster, node="node-a", pause_budget_s=0) == 1
    out = capsys.readouterr().out.splitlines()
    head, rest = out[:3], out[3:]
    end = rest.index("JARVIS_CLAIM")
    assert head == ["pause demo/drill", "remake demo/drill: node node-gone is gone",
                    f"cat <<'JARVIS_CLAIM' | {_KUBECTL} create --field-manager=jarvis-restore -f -"]
    assert json.loads("\n".join(rest[:end])) == _made(backup="paused", **_REMADE)
    assert rest[end + 1 :] == [f"{_KUBECTL} annotate pvc drill -n demo backup-", _RESUME_DEMO_LINE, _RERUN_DRILL,
                               *(["SUMMARY restored=0 accepted=0 retired=0", failure] if failure else [])]  # fmt: skip


@pytest.mark.parametrize(("annotations", "lines"), [
    pytest.param({}, ["pause demo/drill", f"{_KUBECTL} annotate pvc drill -n demo backup-", "SUMMARY restored=0 accepted=0 retired=0",
                      "FAIL demo/drill: not ready to restore: pods still mounted (app, starting, stopping, old-mover)"], id="backed-up"),
    pytest.param({"backup": "none"}, ["SUMMARY restored=0 accepted=0 retired=0",
                                      "FAIL demo/drill: pods still mounted (app, starting, stopping, old-mover)"], id="backup-none"),
])  # fmt: skip
def test_a_claim_whose_node_is_gone_stays_while_a_pod_mounts_it(annotations: dict, lines: list[str], capsys) -> None:
    """restore deletes a claim whose node is gone while a pod still mounts it, or before its source has paused."""
    cluster = _Cluster([_pvc("demo", "drill", volume="pv-old", annotations=annotations)], pvs=[_ON_GONE_NODE], pods=_HOLDERS)
    assert _run(cluster, node="node-a", pause_budget_s=0) == 1
    assert _changes(cluster) == ([] if annotations else [_PAUSE_DRILL])
    assert capsys.readouterr().out.splitlines() == lines


_LEFT_KEPT = ["left as they are, on a node still there: demo/a-kept"]
_LEFT_FIRST = [f"{_LEFT_KEPT[0]}; an earlier restore left demo/drill unfinished, so this one finishes that first"]


@pytest.mark.parametrize(("items", "node", "left", "restored"), [
    pytest.param([_pvc("demo", "a-kept"), _stranded()], "node-a", _LEFT_KEPT, ["drill"], id="a-healthy-claim-stays"),
    pytest.param([_pvc("demo", "a-kept"), _stranded()], None, _LEFT_KEPT, ["drill"], id="a-healthy-claim-stays-without-node"),
    pytest.param([_stranded(), _stranded("extra")], "node-a", [], ["drill", "extra"], id="the-claim-made-again-goes-too"),
])  # fmt: skip
def test_the_same_restore_after_a_stopped_one_finishes_it(items: list[dict], node: str | None, left: list[str], restored: list[str],
                                                          capsys) -> None:
    """After a restore --namespace --node that stopped once it made a claim again, the same command rolls back the namespace's healthy claim, or leaves out the one made again; or that claim keeps restore's mark."""
    cluster = _Cluster(items, pvs=[_ON_GONE_NODE], destination_done=False)
    assert _run(cluster, node="node-a", restore_budget_s=0) == 1
    out = capsys.readouterr().out.splitlines()
    assert out[:-1] == [
        *left, "pause demo/drill", "remake demo/drill: node node-gone is gone", "restore demo/drill as-of 2026-10-29T06:00:09Z",
        *_DRILL_UNDO, _RESUME_DEMO_LINE, _RERUN_DRILL,
        "SUMMARY restored=0 accepted=0 retired=0",
    ]  # fmt: skip
    cluster.destination_done, cluster.applied = True, []
    assert _run(cluster, node=node) == 0
    assert [doc["spec"]["restic"]["destinationPVC"] for doc in cluster.applied] == restored
    assert [pvc["metadata"]["name"] for pvc in cluster.items if restore_tool.REMADE in pvc["metadata"].get("annotations", {})] == []
    lines = capsys.readouterr().out.splitlines()
    assert lines == [
        *(_LEFT_FIRST if left else []), *(["node node-a: no PVC needed it"] if node and restored == ["drill"] else []),
        "pause demo/drill", "restore demo/drill as-of 2026-10-29T06:00:09Z", "PASS restore demo/drill snapshot unknown",
        *(["pause demo/extra", "remake demo/extra: node node-gone is gone", "restore demo/extra as-of 2026-10-29T06:00:09Z",
           "PASS restore demo/extra snapshot unknown"] if "extra" in restored else []),
        f"SUMMARY restored={len(restored)} accepted=0 retired=0",
    ]  # fmt: skip


@pytest.mark.parametrize(("other", "node", "restored"), [
    pytest.param(_pvc("demo", "b-new", volume=""), "node-a", ["a-new", "b-new"], id="beside-another-unbound"),
    pytest.param(_pvc("demo", "kept"), "node-a", ["a-new"], id="beside-a-healthy-one"),
    # Unmarked without --node, so the claims the first run didn't reach go too.
    pytest.param(_pvc("demo", "kept"), None, ["a-new", "kept"], id="without-node"),
])  # fmt: skip
def test_the_same_restore_finishes_one_stopped_on_an_unbound_claim(other: dict, node: str | None, restored: list[str]) -> None:
    """Once a stopped restore's mover, or the app it started again, has bound a claim, the same command leaves it out as healthy, or keeps its mark."""
    cluster = _Cluster([_pvc("demo", "a-new", volume=""), other], deployments=[_mounting("deployment", {}, claim="a-new")],
                       destination_done=False)
    assert _run(cluster, node=node, restore_budget_s=0) == 1
    assert [doc["spec"]["restic"]["destinationPVC"] for doc in cluster.applied] == ["a-new"]
    # The printed lines start the app, which binds every claim it mounts.
    cluster.bound.add(other["metadata"]["name"])
    cluster.destination_done, cluster.applied = True, []
    assert _run(cluster, node=node) == 0
    assert [doc["spec"]["restic"]["destinationPVC"] for doc in cluster.applied] == restored
    assert restore_tool.REMADE not in json.dumps(cluster.items)


def _stopping(cluster: _Cluster, call: list[str]):
    """cluster's kubectl, stopped with Ctrl-C at call."""
    def kubectl(args: Sequence[str], input: str | None = None) -> CompletedProcess[str]:
        if list(args) == call:
            raise KeyboardInterrupt
        return cluster.kubectl(args, input)

    return kubectl


@pytest.mark.parametrize(("annotations", "stop"), [
    pytest.param({}, _CREATE, id="before-the-create"),
    pytest.param({"backup": "none"}, _RESUME_DEMO, id="backup-none-made-again"),
])  # fmt: skip
def test_the_same_restore_leaves_a_healthy_claim_when_the_stop_left_no_mark(annotations: dict, stop: list[str], capsys) -> None:
    """After a restore --namespace --node stopped with no claim marked, the same command rolls back the namespace's healthy claim."""
    cluster = _Cluster([_pvc("demo", "a-kept"), _stranded(**annotations)], pvs=[_ON_GONE_NODE])
    with pytest.raises(KeyboardInterrupt):
        _run(cluster, kubectl=_stopping(cluster, stop), node="node-a")
    capsys.readouterr()
    assert _run(cluster, node="node-a") == 1
    assert cluster.applied == []
    assert capsys.readouterr().out.splitlines() == [
        *_LEFT_KEPT, "SUMMARY restored=0 accepted=0 retired=0",
        "FAIL no PVC to restore: --node takes only an unbound one or one whose node is gone",
    ]  # fmt: skip


def test_a_restore_that_finishes_a_stopped_one_marks_its_unbound_claims_too() -> None:
    """Without --node, a restore that takes only what a stopped one left stops at that claim, and its re-run then takes the healthy ones."""
    cluster = _Cluster([_pvc("demo", "drill", annotations=_REMADE), _pvc("demo", "new", volume=""), _pvc("demo", "kept")],
                       deployments=[_mounting("deployment", {}, claim="new")])
    assert _run(cluster) == 0
    assert [call for call in cluster.calls if f"{restore_tool.REMADE}=unbound" in call] == [
        ["annotate", "pvc", "new", "-n", "demo", f"{restore_tool.REMADE}=unbound", "--field-manager=jarvis-restore"]]
    assert [doc["spec"]["restic"]["destinationPVC"] for doc in cluster.applied] == ["drill", "new"]


@pytest.mark.parametrize(("call", "line"), [
    pytest.param(_SUSPEND_DEMO, _RESUME_DEMO_LINE, id="kustomization"),
    pytest.param(["patch", "cronjob", "job", "-n", "demo", "--type", "merge", "-p", '{"spec": {"suspend": true}}'],
                 f"{_KUBECTL} patch cronjob job -n demo --type merge -p '{{\"spec\":{{\"suspend\":false}}}}'", id="cronjob"),
    pytest.param(_PAUSE_DRILL, _DRILL_UNDO[1], id="pause"),
])  # fmt: skip
def test_a_call_whose_answer_is_lost_still_prints_its_undo_line(call: list[str], line: str, capsys) -> None:
    """A restore stopped as a call takes effect leaves the app off Git, its CronJob off or its backups paused, and prints nothing for it."""
    cluster = _Cluster([_pvc("demo", "drill", labels=_FLUX)], cronjobs=[_mounting("cronjob", {}, name="job", claim="drill")])
    with pytest.raises(KeyboardInterrupt):
        _run(cluster, kubectl=_stopping(cluster, call))
    assert line in capsys.readouterr().out.splitlines()


def test_a_leftover_mark_on_a_backup_none_claim_holds_back_no_restore() -> None:
    """A mark on a claim since set to backup: none, which no restore takes off, keeps restore --namespace from the others."""
    cluster = _Cluster([_pvc("demo", "cache", annotations={"backup": "none", **_REMADE}), _pvc("demo", "kept")])
    assert _run(cluster) == 0
    assert [doc["spec"]["restic"]["destinationPVC"] for doc in cluster.applied] == ["kept"]


def test_restore_waits_for_what_kyverno_makes_for_the_claim_made_again() -> None:
    """restore writes a destination for a claim it made again before that claim has its restic Secret."""
    cluster = _Cluster([_stranded()], pvs=[_ON_GONE_NODE])
    slept: list[float] = []

    def kubectl(args: Sequence[str], input: str | None = None) -> CompletedProcess[str]:
        if list(args)[:2] == ["get", "secret"] and cluster.made and not slept:
            return _not_found(list(args), "secrets")
        return cluster.kubectl(args, input)

    assert _run(cluster, kubectl=kubectl, node="node-a", sleep=slept.append) == 0
    assert (len(slept), len(cluster.applied)) == (1, 1)


_HAS_DATA = "demo/drill has its data back: run the lines above, and don't restore it again, which would undo what its app writes from then on"


@pytest.mark.parametrize(("knobs", "flags", "stop", "lines"), [
    pytest.param({"items": [_stranded()], "pvs": [_ON_GONE_NODE]}, {"node": "node-a"}, _UNMARK_DRILL, [
        _DRILL_UNDO[1], _RESUME_DEMO_LINE, _UNMARK_LINE, _HAS_DATA], id="made-again"),
    pytest.param({}, {}, _DELETE_DESTINATION, [*_DRILL_UNDO, _HAS_DATA], id="ordinary"),
    pytest.param({"items": [_stranded(), _pvc("demo", "z-new", volume="")], "pvs": [_ON_GONE_NODE]}, {"node": "node-a"}, _UNMARK_DRILL, [
        _DRILL_UNDO[1], _RESUME_DEMO_LINE, _UNMARK_LINE, "demo/drill has its data back: run the lines above. Then this restore again,"
        " for demo/z-new, which it didn't reach; that leaves demo/drill as it is"], id="made-again-and-one-not-reached"),
    pytest.param({"items": [_pvc("demo", "drill"), _pvc("demo", "next")]}, {}, _DELETE_DESTINATION, [
        *_DRILL_UNDO, "demo/drill: this restore, run again, restores it again and does demo/next, not reached yet: run that first, then"
        " the lines above, which start its app"], id="ordinary-and-one-not-reached"),
    pytest.param({**_HOLD, "items": [_pvc("demo", "drill"), _pvc("demo", "next")]}, _ALL, _DELETE_DESTINATION, [
        *_DRILL_UNDO, "demo/drill: jarvis restore --all, which lifts the rebuild hold, restores it again and does demo/next, not reached"
        " yet: run that first, then the lines above, which start its app"], id="under-a-hold"),
])  # fmt: skip
def test_a_restore_stopped_after_the_data_is_back_never_asks_for_another(
    knobs: dict, flags: dict, stop: list[str], lines: list[str], capsys
) -> None:
    """A restore stopped once the data is back asks for another over what the app writes, or leaves out the line that takes its mark off."""
    cluster = _Cluster(**knobs)
    with pytest.raises(KeyboardInterrupt):
        _run(cluster, kubectl=_stopping(cluster, stop), **flags)
    out = capsys.readouterr().out.splitlines()
    assert out[-len(lines) - 1].startswith("restore demo/drill as-of ") and out[-len(lines) :] == lines


def test_the_same_restore_leaves_a_finished_claim_and_does_the_one_not_reached() -> None:
    """Run again after the printed lines, a restore stopped once one claim's data was back restores that claim again, or leaves out the next."""
    cluster = _Cluster([_stranded(), _pvc("demo", "z-new", volume="")], pvs=[_ON_GONE_NODE])
    with pytest.raises(KeyboardInterrupt):
        _run(cluster, kubectl=_stopping(cluster, _UNMARK_DRILL), node="node-a")
    cluster.kubectl(_UNMARK_DRILL)
    cluster.bound.add("z-new")  # by the app, which the printed lines start
    cluster.applied = []
    assert _run(cluster, node="node-a") == 0
    assert [doc["spec"]["restic"]["destinationPVC"] for doc in cluster.applied] == ["z-new"]


def test_a_stop_before_any_restore_names_the_claims_not_reached(capsys) -> None:
    """A stop at a backup: none claim says nothing of the claims behind it, which the same command would restore."""
    cluster = _Cluster([_stranded(backup="none"), _pvc("demo", "z-new", volume="")], pvs=[_ON_GONE_NODE], pods=_HOLDERS)
    assert _run(cluster, node="node-a", pause_budget_s=0) == 1
    assert "This run didn't reach demo/z-new: run the lines above, if any, then this restore again" in capsys.readouterr().out.splitlines()


@pytest.mark.parametrize(("logs", "line", "failure"), [
    pytest.param(_NO_SNAPSHOT_LOG, "demo/drill has no snapshot as of 2026-10-29T06:00:09Z: run the lines above, then this restore again with"
                 f" another --as-of, or, to keep the claim empty, {_UNMARK_LINE} (under --all, this restore again with --accept-empty"
                 " demo/drill)", "no eligible snapshots", id="no-snapshot"),
    pytest.param("", f"{_UNLEARNED}; if the data is back, {_UNMARK_LINE}", "mover log has no restore result", id="empty-mover-log"),
])  # fmt: skip
def test_a_claim_made_again_names_what_ends_its_restore(logs: str, line: str, failure: str, capsys) -> None:
    """A claim made again whose restore found no snapshot, or may have put the data back, sends the operator to the same restore."""
    cluster = _Cluster([_stranded(), _pvc("demo", "z-new", volume="")], pvs=[_ON_GONE_NODE], logs=logs)
    assert _run(cluster, node="node-a") == 1
    line += ". Then this restore again, for demo/z-new, which it didn't reach"
    assert capsys.readouterr().out.splitlines()[-3:] == [line, "SUMMARY restored=0 accepted=0 retired=0", f"FAIL demo/drill: {failure}"]


def test_a_claim_made_again_and_accepted_empty_loses_the_mark(capsys) -> None:
    """restore --all --accept-empty leaves its mark on a claim it made again, for a later restore to take for unfinished."""
    cluster = _Cluster([_stranded()], pvs=[_ON_GONE_NODE], logs=_NO_SNAPSHOT_LOG)
    assert _run(cluster, node="node-a", accept_empty=["demo/drill"], **_ALL) == 0
    assert (cluster.made[0]["metadata"]["annotations"][restore_tool.REMADE], _UNMARK_DRILL in cluster.calls) == ("node-gone", True)
    assert "ACCEPT empty demo/drill" in capsys.readouterr().out.splitlines()


@pytest.mark.parametrize(
    ("hold", "flags", "rc", "lines", "changes"),
    [
        pytest.param(["ns-demo/pvc-drill"], {}, 0,
                     ["HOLD still set; backup=paused remains until jarvis restore --all lifts it",
                      "SUMMARY restored=1 accepted=0 retired=0"], _RESTORE_DRILL, id="namespace-restore"),
        pytest.param(["ns-demo/pvc-drill", "ns-ghost/pvc-gone"], _ALL, 1,
                     ["HOLD kept: no PVC for ns-ghost/pvc-gone", "HOLD kept: backup=paused remains",
                      "SUMMARY restored=1 accepted=0 retired=0", "FAIL rebuild hold kept"], _RESTORE_DRILL,
                     id="a-repo-has-no-pvc"),
        pytest.param(["ns-demo/pvc-drill"], _ALL, 0, ["HOLD lifted", "SUMMARY restored=1 accepted=0 retired=0"],
                     [*_RESTORE_DRILL, _DELETE_HOLD, _RESUME_DRILL], id="every-repo-restored"),
        pytest.param(["ns-demo/pvc-drill", "ns-ghost/pvc-gone"], {**_ALL, "retire": ["ns-ghost/pvc-gone"]}, 0,
                     ["HOLD retired ns-ghost/pvc-gone", "HOLD lifted", "SUMMARY restored=1 accepted=0 retired=1"],
                     [*_RESTORE_DRILL, _DELETE_HOLD, _RESUME_DRILL], id="the-rest-retired"),
    ],
)
def test_hold_stays_until_restore_all_restores_or_retires_every_repo(
    hold: list[str], flags: dict, rc: int, lines: list[str], changes: list[list[str]], capsys
) -> None:
    """A source resumes before restore --all has restored or retired every repo in the hold, or once it has, the hold isn't deleted before the resume."""
    cluster = _Cluster(hold=hold)
    assert _run(cluster, **flags) == rc
    assert capsys.readouterr().out.splitlines() == [*_restored("demo/drill"), *lines]
    assert _changes(cluster) == changes


_RESTORE_DATA = [["annotate", "pvc", "data", "-n", "demo", "backup=paused", "--overwrite"], _APPLY,
                 [*_DELETE_DESTINATION[:2], "restore-data", *_DELETE_DESTINATION[3:]]]


@pytest.mark.parametrize(
    ("hold", "pvcs", "knobs", "rc", "changes", "printed"),
    [
        pytest.param(["ns-demo/pvc-drill"], ["drill"], {}, 0,
                     [_SUSPEND_DEMO, *_RESTORE_DRILL, _DELETE_HOLD, _RESUME_DRILL, _RESUME_DEMO], None, id="lifted"),
        pytest.param(["ns-demo/pvc-drill"], ["drill"], {"logs": _NO_SNAPSHOT_LOG, "accept_empty": ["demo/drill"]}, 0,
                     [_SUSPEND_DEMO, *_RESTORE_DRILL, _DELETE_HOLD, _RESUME_DRILL, _RESUME_DEMO], None, id="accepted-empty"),
        # Two claims of one Kustomization: the second can't pause, so it stays suspended and Flux brings back no writer.
        pytest.param(["ns-demo/pvc-data", "ns-demo/pvc-drill"], ["data", "drill"],
                     {"never_paused": {"drill"}, "pause_budget_s": 0}, 1, [_SUSPEND_DEMO, *_RESTORE_DATA, _PAUSE_DRILL],
                     f"{_KUBECTL} patch kustomization demo -n flux-system --type merge -p '{{\"spec\":{{\"suspend\":false}}}}'",
                     id="a-later-claim-fails"),
        # The hold stays for a repository with no claim; the app's Kustomization still resumes.
        pytest.param(["ns-demo/pvc-drill", "ns-ghost/pvc-gone"], ["drill"], {}, 1, [_SUSPEND_DEMO, *_RESTORE_DRILL, _RESUME_DEMO],
                     None, id="hold-kept"),
    ],
)
def test_restore_all_resumes_an_apps_kustomization_only_after_lifting_the_hold_and_its_pause(
    hold: list[str], pvcs: list[str], knobs: dict, rc: int, changes: list[list[str]], printed: str | None, capsys
) -> None:
    """restore --all resumes a claim's Flux Kustomization before the hold and the claim's pause are gone, so Flux's apply of the claim can pause its source again, over a claim it could not restore, or not at all."""
    flags = {key: knobs[key] for key in ("accept_empty", "pause_budget_s") if key in knobs}
    cluster = _Cluster([_pvc("demo", name, labels=_FLUX) for name in pvcs], hold=hold, jobs=[],
                       **{key: value for key, value in knobs.items() if key not in flags})
    assert _run(cluster, **_ALL, **flags) == rc
    assert _changes(cluster) == changes
    out = capsys.readouterr().out.splitlines()
    assert printed is None or printed in out, out


# A lift that fails: drill restored, the hold deleted and drill's resume tried, then its pause and the hold put back.
_LIFT_UNDONE = [*_RESTORE_DRILL, _DELETE_HOLD, _RESUME_DRILL, _PAUSE_DRILL, _APPLY]


def test_lift_does_not_treat_a_missing_source_as_unpaused(capsys) -> None:
    """A source gone once the hold is lifted counts as resumed, instead of restore putting the pause and the hold back and failing."""
    cluster = _Cluster(hold=["ns-demo/pvc-drill"], drop_source_after_hold=True)
    assert _run(cluster, **_ALL, pause_budget_s=0) == 1
    assert (_changes(cluster), cluster.hold) == (_LIFT_UNDONE, ["ns-demo/pvc-drill"])
    assert capsys.readouterr().out.splitlines() == [
        *_restored("demo/drill"),
        "HOLD restored after lift failure; backup=paused remains",
        "SUMMARY restored=1 accepted=0 retired=0",
        "FAIL demo/drill: source stayed paused after the hold was lifted",
    ]


def test_interrupt_during_hold_resume_restores_hold_and_reraises(capsys) -> None:
    """An interrupt while restore-all resumes the sources puts the pause and the hold back, then re-raises."""
    cluster = _Cluster(hold=["ns-demo/pvc-drill"], interrupt_resume=True)
    with pytest.raises(KeyboardInterrupt):
        _run(cluster, **_ALL)
    assert (_changes(cluster), cluster.hold) == (_LIFT_UNDONE, ["ns-demo/pvc-drill"])
    assert capsys.readouterr().out.splitlines() == [
        *_restored("demo/drill"), "HOLD restored after lift failure; backup=paused remains",
    ]


def test_printed_hold_recovery_preserves_repo_lines(capsys) -> None:
    """The recovery printed when restore cannot put the hold back re-creates it with every repo line."""
    hold = ["ns-demo/pvc-drill", "ns-other/pvc-data"]
    restore_tool._print_hold_recovery(hold, [], kubeconfig=_KUBECONFIG)
    lines = capsys.readouterr().out.splitlines()
    start = lines.index(f"cat <<'JARVIS_REBUILD_HOLD' | {_KUBECTL} apply -f -") + 1
    end = lines.index("JARVIS_REBUILD_HOLD", start)
    configmap = yaml.safe_load("\n".join(lines[start:end]))

    def kubectl(args: Sequence[str], input: str | None = None) -> CompletedProcess[str]:
        assert input is None
        assert list(args) == ["get", "configmap", restore_tool.HOLD_NAME, "-n", restore_tool.HOLD_NAMESPACE,
                              "-o", "json"]  # fmt: skip
        return completed(args, configmap)

    assert restore_tool._hold_repos(kubectl) == hold


@pytest.mark.parametrize(
    "kustomizations", [pytest.param(["demo"], id="flux-managed"), pytest.param([], id="no-kustomization")]
)
def test_restore_suspends_and_restores_real_workloads(kustomizations: list[str], capsys) -> None:
    """restore leaves the PVC's writers or Kustomization running through the restore, or doesn't start them after."""
    cronjob = _mounting("cronjob", {}, name="scheduled-writer", claim="drill")
    cronjob["spec"]["suspend"] = False
    in_flux_system = {"kustomize.toolkit.fluxcd.io/namespace": "flux-system"}
    unrelated = {
        "metadata": {
            "name": "other-schedule",
            "labels": {"kustomize.toolkit.fluxcd.io/name": "other", **in_flux_system},
        },
        "spec": {"jobTemplate": {"spec": {"template": {"spec": {"volumes": []}}}}},
    }
    labels = {"kustomize.toolkit.fluxcd.io/name": "demo", **in_flux_system} if kustomizations else {}
    cluster = _Cluster([_pvc("demo", "drill", labels=labels)], deployments=[_WRITER], cronjobs=[cronjob, unrelated])
    assert _run(cluster) == 0
    suspend = ["patch", "cronjob", "scheduled-writer", "-n", "demo", "--type", "merge", "-p"]
    flux = [["patch", "kustomization", name, "-n", "flux-system", "--type", "merge", "-p"] for name in kustomizations]
    assert [[*call[:-1], json.loads(call[-1])] if call[0] == "patch" else call for call in _changes(cluster)] == [
        *([*patch, {"spec": {"suspend": True}}] for patch in flux),
        [*suspend, {"spec": {"suspend": True}}],
        ["scale", "deployment", "writer", "-n", "demo", "--replicas=0"],
        *_RESTORE_DRILL,
        _RESUME_DRILL,
        ["scale", "deployment", "writer", "-n", "demo", "--replicas=2"],
        [*suspend, {"spec": {"suspend": False}}],
        *([*patch, {"spec": {"suspend": False}}] for patch in flux),
    ]
    assert [call[2] for call in cluster.calls if call[:2] == ["get", "kustomization"]] == kustomizations
    assert capsys.readouterr().out.splitlines() == [*_restored("demo/drill"), "SUMMARY restored=1 accepted=0 retired=0"]


def test_interrupt_prints_complete_undo_plan(capsys) -> None:
    """An interrupt mid-restore leaves out an undo command or the env's kubeconfig, or is swallowed."""
    cronjob = _mounting("cronjob", {}, name="scheduled-writer", claim="drill")
    cluster = _Cluster(deployments=[_WRITER], cronjobs=[cronjob], interrupt_destination=True)
    with pytest.raises(KeyboardInterrupt):
        _run(cluster)
    undo = [
        "delete replicationdestination restore-drill -n demo --wait=true",
        "annotate pvc drill -n demo backup-",
        "scale deployment writer -n demo --replicas=2",
        """patch cronjob scheduled-writer -n demo --type merge -p '{"spec":{"suspend":false}}'""",
    ]
    assert capsys.readouterr().out.splitlines() == [
        *_DRILL_WRITTEN, *(f"{_KUBECTL} {command}" for command in undo),
    ]


def test_restore_stops_the_statefulset_whose_claim_template_made_the_pvc(capsys) -> None:
    """A StatefulSet whose claim template made the PVC keeps running through the restore, or a set that only resembles it is stopped."""
    claim_set = {"metadata": {"name": "db"}, "spec": {"replicas": 3, "template": {"spec": {}},
                                                       "volumeClaimTemplates": [{"metadata": {"name": "data"}}]}}
    lookalike = {"metadata": {"name": "db-0"}, "spec": {"replicas": 1, "template": {"spec": {}},
                                                         "volumeClaimTemplates": [{"metadata": {"name": "data"}}]}}
    cluster = _Cluster([_pvc("demo", "data-db-0")], jobs=[], statefulsets=[claim_set, lookalike])
    assert _run(cluster) == 0
    pause, resume = ["annotate", "pvc", "data-db-0", "-n", "demo"], ["annotate", "pvc", "data-db-0", "-n", "demo", "backup-"]
    assert _changes(cluster) == [
        ["scale", "statefulset", "db", "-n", "demo", "--replicas=0"],
        [*pause, "backup=paused", "--overwrite"],
        _APPLY,
        ["delete", "replicationdestination", "restore-data-db-0", "-n", "demo", "--wait=true", "--ignore-not-found=true"],
        resume,
        ["scale", "statefulset", "db", "-n", "demo", "--replicas=3"],
    ]
    assert capsys.readouterr().out.splitlines() == [*_restored("demo/data-db-0"), "SUMMARY restored=1 accepted=0 retired=0"]


# The stop model: a restore stopped at every kubectl call, then the same command again.


def _volume_ruled(*terms: list[tuple[str, str, list[str]]]) -> dict:
    """A volume's spec, whose node rule is these terms."""
    return {"nodeAffinity": {"required": {"nodeSelectorTerms": [
        {"matchExpressions": [{"key": key, "operator": operator, "values": values} for key, operator, values in term]} for term in terms]}}}


_NODE = {"node": "node-a"}
_START = datetime(2026, 10, 29, 6, tzinfo=UTC)
_FRESH = ("restored", "used")


class _Killed(BaseException):
    """The process is gone: no handler of its own can reach the cluster again."""


@functools.cache
def _stamp(seconds: int) -> str:
    return (_START + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class _Mover:
    """One VolSync mover: its pod writes claim until it has run its polls, whether or not its destination is still there."""

    destination: str
    claim: tuple[str, str]
    job: str
    as_of: str
    was: str
    left: int = 3
    killed: bool = False


class _Model:
    """kubectl on a cluster with controllers: Flux's parent and apps, Kyverno's Secrets and sources, VolSync's movers, and apps that write."""

    PLURALS = {"pods": "pod", "jobs": "job", "nodes": "node", "secrets": "secret", "replicationsources": "replicationsource"}  # noqa: RUF012

    def __init__(self) -> None:
        self.objects: dict[tuple[str, str, str], dict] = {}
        self.managers: dict[tuple[str, str, str], str] = {}
        self.time = self.calls = self.version = 0
        self.stop: tuple[int, bool, str] | None = None
        self.stop_when: tuple[str, str, str] | None = None
        self.dead = False
        self.log: list[str] = []
        self.bad: list[str] = []
        self.data: dict[tuple[str, str], str] = {}
        self.backups: dict[tuple[str, str], str] = {}
        self.last: dict[tuple[str, str], str] = {}
        self.held: dict[str, str] = {}
        self.movers: list[_Mover] = []
        # Each claim and as-of a mover has written.
        self.written: set[tuple[str, str, str]] = set()
        self.stale: dict[tuple[str, str, str], int] = {}
        # Claims an app's pods still hold as they stop.
        self.leaving: dict[tuple[str, str], int] = {}
        self.want: set[tuple[str, str]] = set()
        self.healthy: set[tuple[str, str]] = set()
        # The as-of every wanted claim must end with, where a case names one.
        self.as_of: str | None = None
        # Apps whose pods can't be placed as they are, so their claims stay unbound until they start anew.
        self.pending: set[str] = set()
        self.git: dict[tuple[str, str, str], dict] = {}
        self.arrivals: list[Callable[[_Model], None]] = []
        self.given_up = self.recorded = self.left_writing = False
        # What a case can bend: a mover's log, movers that never end, sources that never pause, more pods and Jobs, when each
        # repository's snapshots were taken, and what a VolSync, Kyverno or Flux event between two polls does.
        self.mover_log = _RESTORED_LOG
        self.never_done = self.never_paused = False
        self.snapshots: dict[str, list[str]] = {}
        self.lagging: set[tuple[str, str]] = set()
        self.on_tick: Callable[[_Model], None] | None = None
        self.took = False
        # What happens right after a change, by how it reads; the change a run is stopped before; and the last object written.
        self.on_change: dict[str, Callable[[_Model], object]] = {}
        self.stop_before: str | None = None
        self.wrote: dict = {}
        self.changes: list[str] = []
        self.out: list[str] = []
        self.add("node", "", "node-a", metadata={"labels": {"kubernetes.io/hostname": "node-a"}})
        self.add("pv", "", "pv-old", spec=_volume_ruled([("kubernetes.io/hostname", "In", ["node-gone"])]))
        self.add("configmap", "flux-system", "cluster-vars", data={"jarvis_env": "env-00"})
        self.add("cronjob", "platform-backups", "restic-check", spec={"suspend": False, "jobTemplate": {"spec": {"template": {"spec": {
            "containers": [{"name": "restic", "image": "restic", "volumeMounts": []}], "volumes": []}}}}})
        self.add("kustomization", "flux-system", "platform", spec={}, status={"inventory": {"entries": [{"id": "core_core_apps_Deployment"}]}})

    # What a case is made of.

    def add(self, kind: str, namespace: str, name: str, *, metadata: dict | None = None, **body: object) -> dict:
        self.version += 1
        meta = {"name": name, "uid": f"uid-{self.version}", "creationTimestamp": _stamp(self.time), "resourceVersion": str(self.version),
                **({"namespace": namespace} if namespace else {}), **(metadata or {})}  # fmt: skip
        if namespace and kind == "pvc" and ("namespace", "", namespace) not in self.objects:
            self.add("namespace", "", namespace)
        self.objects[kind, namespace, name] = obj = {"metadata": meta, **body}
        return obj

    def claim(self, name: str, data: str = "live", *, namespace: str = "demo", flux: str | None = "kustomization", want: bool = True,
              backup: str | None = None) -> None:
        """A claim, backed up unless backup says none: live data on a node still there, lost on one that is gone, or none while unbound."""
        volume = {"live": f"pv-{name}", "lost": "pv-old", "none": ""}[data]
        labels = _owned(flux, namespace)
        self.add("pvc", namespace, name, spec={"volumeName": volume}, metadata={
            "creationTimestamp": "2026-10-29T00:00:10Z", "labels": labels, **({"annotations": {"backup": backup}} if backup else {})})  # fmt: skip
        self.data[namespace, name] = data
        if want and not backup:
            self.want.add((namespace, name))
        elif data == "live":
            self.healthy.add((namespace, name))
        if flux:
            self.owner(flux, namespace)["claims"].append(name)
            self.list_in(flux, namespace, f"{namespace}_{name}__PersistentVolumeClaim")
        self.kyverno(namespace, name)

    def app(self, kind: str, name: str, *claims: str, namespace: str = "demo", replicas: int = 2, flux: str | None = "kustomization",
            forged: bool = False) -> None:
        obj = _mounting(kind, {}, name=name, claim=claims[0], replicas=replicas)
        template = _pod_spec(kind, obj)
        template["volumes"] = [{"name": claim, "persistentVolumeClaim": {"claimName": claim}} for claim in claims]
        labels = _owned(flux, namespace) | (_owned("kustomization", "platform") if forged else {})
        self.add(kind, namespace, name, metadata={"labels": labels}, spec=obj["spec"])
        if flux:
            self.owner(flux, namespace)["apps"][kind, name] = replicas
            self.list_in(flux, namespace, f"{namespace}_{name}_{'batch' if kind == 'cronjob' else 'apps'}_{_KINDS[kind]}")

    def owner(self, kind: str, namespace: str) -> dict:
        """What Git holds for an app's Kustomization or HelmRelease, which its own parent Kustomization applies."""
        if (kind, "flux-system", namespace) not in self.objects:
            self.add(kind, "flux-system", namespace, spec={}, status={"inventory": {"entries": []}})
        return self.git.setdefault((kind, "flux-system", namespace), {"claims": [], "apps": {}})

    def list_in(self, kind: str, namespace: str, entry: str) -> None:
        self.objects[kind, "flux-system", namespace]["status"]["inventory"]["entries"].append({"id": entry})

    def hold(self, *repositories: str) -> None:
        self.add("configmap", "kube-system", restore_tool.HOLD_NAME, data={"repos": "\n".join(repositories) + "\n"})
        for kind, namespace, name in list(self.objects):
            if kind == "pvc":
                self.kyverno(namespace, name)

    # The controllers.

    def held_back(self) -> bool:
        return ("configmap", "kube-system", restore_tool.HOLD_NAME) in self.objects

    def kyverno(self, namespace: str, name: str) -> None:
        """What Kyverno makes for a claim it saw written, once nothing it made from an older one has the name."""
        claim = self.objects.get(("pvc", namespace, name))
        if claim is None or claim["metadata"].get("annotations", {}).get("backup") == "none":
            return
        made = {"labels": {"generate.kyverno.io/trigger-uid": claim["metadata"]["uid"]}}
        if ("secret", namespace, f"restic-{name}") not in self.objects:
            self.add("secret", namespace, f"restic-{name}", metadata=made)
        if not claim["spec"].get("volumeName"):
            return
        paused = not self.never_paused and (self.held_back() or claim["metadata"].get("annotations", {}).get("backup") == "paused")
        source = self.objects.get(("replicationsource", namespace, name))
        if source is None:
            source = self.add("replicationsource", namespace, name, metadata=made, spec={"paused": True})
            # VolSync takes a snapshot at once, paused or not, and uploads it once it isn't.
            self.held[source["metadata"]["uid"]] = self.data[namespace, name]
        elif paused and not source["spec"]["paused"]:
            # Its schedule comes due while it is paused.
            self.held[source["metadata"]["uid"]] = self.data[namespace, name]
        if source["spec"]["paused"] and not paused:
            if self.data[namespace, name] not in _FRESH and (namespace, name) in self.want and not self.given_up and self.log:
                self.bad.append(f"backups of {name} resumed over data not back")
            self.backups[namespace, name] = self.held.pop(source["metadata"]["uid"])
        source["spec"]["paused"] = paused

    def volsync(self, namespace: str, name: str) -> None:
        """A destination applied: a mover for a new one or another as-of, the same mover for a new id."""
        destination = self.objects["replicationdestination", namespace, name]
        spec, status = destination["spec"], destination["status"]
        uid, claim = destination["metadata"]["uid"], (namespace, spec["restic"]["destinationPVC"])
        running = [mover for mover in self.movers if mover.destination == uid and not mover.killed]
        if running and status.get("as_of") == spec["restic"]["restoreAsOf"]:
            return
        if not running and status.get("lastManualSync") == spec["trigger"]["manual"]:
            return
        for mover in running:
            mover.killed, mover.left = True, 2
        status["as_of"] = spec["restic"]["restoreAsOf"]
        body = self.objects["pvc", *claim]
        if claim in self.leaving:
            self.bad.append(f"a mover wrote {claim[1]} beside the app's last pod")
        if (*claim, spec["restic"]["restoreAsOf"]) in self.written:
            self.bad.append(f"restored {claim[1]} twice")
        self.written.add((*claim, spec["restic"]["restoreAsOf"]))
        if self.data[claim] == "used":
            self.bad.append(f"rolled back {claim[1]}, which its app had written to")
        if ("secret", namespace, spec["restic"]["repository"]) not in self.objects:
            self.bad.append(f"a mover started before {claim[1]} had its Secret")
        was, self.data[claim] = self.data[claim], "half"
        self.movers.append(_Mover(uid, claim, f"volsync-dst-{name}", spec["restic"]["restoreAsOf"], was))
        if not body["spec"].get("volumeName"):
            body["spec"]["volumeName"] = f"pv-{claim[1]}"
            self.kyverno(*claim)

    def reconcile(self, key: tuple[str, str, str]) -> None:
        """An app's Kustomization, or its HelmRelease as an upgrade lands, applies what Git holds, unless it is suspended."""
        if self.objects[key]["spec"].get("suspend"):
            return
        namespace = key[2]
        for (kind, name), replicas in self.git[key]["apps"].items():
            app = self.objects[kind, namespace, name]
            if kind != "cronjob":
                app["spec"]["replicas"] = replicas
            elif self.managers.get((kind, namespace, name), "").startswith("kubectl"):
                app["spec"]["suspend"] = False
        for name in self.git[key]["claims"]:
            claim = self.objects.get(("pvc", namespace, name))
            if claim is None:
                self.add("pvc", namespace, name, metadata={"labels": _owned(key[0], namespace)}, spec={"volumeName": ""})
                self.data[namespace, name] = "none"
                self.kyverno(namespace, name)
            elif self.managers.get(("pvc", namespace, name), "").startswith("kubectl") and claim["metadata"].get("annotations", {}).pop("backup", None):
                self.kyverno(namespace, name)

    def flux(self) -> None:
        """The parents' interval: each drops what a manager named kubectl… set on its child, which then reconciles."""
        for key in self.git:
            if self.managers.get(key, "").startswith("kubectl"):
                self.objects[key]["spec"].pop("suspend", None)
            self.reconcile(key)

    def tick(self) -> None:
        """One poll's worth of time."""
        if self.on_tick:
            self.on_tick(self)
        for claim in sorted(self.lagging):
            self.kyverno(*claim)
        self.lagging.clear()
        self.leaving = {claim: left - 1 for claim, left in self.leaving.items() if left > 1}
        self.flux()
        for key in [key for key, left in self.stale.items() if left <= 0]:
            # Kyverno makes nothing for a claim written while these were there, until the claim is written again.
            del self.stale[key], self.objects[key]
        self.stale = {key: left - 1 for key, left in self.stale.items()}
        for mover in list(self.movers):
            mover.left -= 0 if self.never_done and not mover.killed else 1
            if mover.left > 0:
                continue
            self.movers.remove(mover)
            if mover.killed:
                continue
            self.data[mover.claim] = "restored" if "Restic completed" in self.mover_log and "No eligible" not in self.mover_log else mover.was
            self.last[mover.claim] = mover.as_of
            destination = next(obj for (kind, *_), obj in self.objects.items()
                               if kind == "replicationdestination" and obj["metadata"]["uid"] == mover.destination)  # fmt: skip
            destination["status"] |= {"lastManualSync": destination["spec"]["trigger"]["manual"],
                                      "latestMoverStatus": {"result": "Successful", "logs": self.mover_log}}  # fmt: skip
        self.live()

    def live(self) -> None:
        """Every app that can run does: it binds its claims, and writes."""
        for (kind, namespace, name), app in list(self.objects.items()):
            if kind not in _KINDS or namespace == "platform-backups":
                continue
            spec = app["spec"]
            if name in self.pending or (spec.get("suspend") if kind == "cronjob" else not spec["replicas"]):
                continue
            claims = [(namespace, volume["persistentVolumeClaim"]["claimName"]) for volume in _pod_spec(kind, app)["volumes"]]
            bodies = [body for claim in claims if (body := self.objects.get(("pvc", *claim)))]
            if len(bodies) < len(claims) or any(body["spec"].get("volumeName") == "pv-old" for body in bodies):
                continue
            if any(mover.claim in claims for mover in self.movers):
                self.bad.append(f"{name} ran beside a mover")
            back = {self.data[claim] in _FRESH for claim in claims if claim in self.want}
            if len(back) > 1 and not self.given_up:
                self.bad.append(f"{name} ran on some claims restored and some not")
            for claim, body in zip(claims, bodies, strict=True):
                if not body["spec"].get("volumeName"):
                    body["spec"]["volumeName"] = f"pv-{claim[1]}"
                    self.data[claim] = "empty"
                    self.kyverno(*claim)
                if self.data[claim] == "restored":
                    self.data[claim] = "used"

    def pods(self, namespace: str) -> list[dict]:
        found = [obj for (kind, where, _), obj in self.objects.items() if kind == "pod" and where == namespace]
        for (kind, where, name), app in self.objects.items():
            if kind in ("deployment", "statefulset") and where == namespace and app["spec"]["replicas"]:
                found.append({"metadata": {"name": f"{name}-0"}, "spec": _pod_spec(kind, app), "status": {"phase": "Running"}})
        for (where, name), _ in self.leaving.items():
            if where == namespace:
                found.append({"metadata": {"name": "stopping", "deletionTimestamp": "now"}, "status": {"phase": "Running"},
                              "spec": {"volumes": [{"persistentVolumeClaim": {"claimName": name}}]}})  # fmt: skip
        for mover in self.movers:
            if mover.claim[0] == namespace:
                volumes = [{"persistentVolumeClaim": {"claimName": mover.claim[1]}}]
                found.append({"metadata": {"name": f"{mover.job}-x", "ownerReferences": [{"kind": "Job", "name": mover.job, "controller": True}],
                                           **({"deletionTimestamp": "now"} if mover.killed else {})},
                              "spec": {"volumes": volumes}, "status": {"phase": "Running"}})  # fmt: skip
        return found

    def jobs(self, namespace: str) -> list[dict]:
        found = [obj for (kind, where, _), obj in self.objects.items() if kind == "job" and where == namespace]
        return found + [{"metadata": {"name": mover.job, "ownerReferences": [
                            {"kind": "ReplicationDestination", "name": f"restore-{mover.claim[1]}", "controller": True}]},
                         "spec": {"parallelism": 1, "template": {"spec": {"volumes": [{"persistentVolumeClaim": {"claimName": mover.claim[1]}}]}}}}
                        for mover in self.movers if mover.claim[0] == namespace and not mover.killed]  # fmt: skip

    # The API server.

    def kubectl(self, args: Sequence[str], input: str | None = None) -> CompletedProcess[str]:
        argv = list(args)
        if self.dead:
            raise _Killed
        self.calls += 1
        self.log.append(argv[0])
        if self.stop_before and argv[0] not in ("get", "logs") and _said(argv, input) == self.stop_before:
            raise KeyboardInterrupt
        if self.stop is None or self.stop[0] != self.calls:
            out = self.answer(argv, input)
            if self.stop_when not in self.objects:
                return out
            self.dead = True
            raise _Killed
        _, after, how = self.stop
        if after:
            self.answer(argv, input)
        if how == "error":
            return completed(argv, returncode=1, stderr="Unable to connect to the server: lost")
        self.dead = how == "kill"
        raise _Killed if self.dead else KeyboardInterrupt

    def answer(self, argv: list[str], input: str | None) -> CompletedProcess[str]:
        if argv[0] == "get":
            return self.get(argv)
        if argv[0] == "logs":
            return completed(argv, self.objects["pod", argv[3], argv[1]]["log"])
        self.time += 1
        self.changes.append(_said(argv, input))
        out = self.change(argv, input)
        self.live()
        if after := self.on_change.pop(self.changes[-1], None):
            after(self)
        return out

    def get(self, argv: list[str]) -> CompletedProcess[str]:
        namespace = "" if "-n" not in argv else argv[argv.index("-n") + 1]
        kinds = [self.PLURALS.get(kind, kind) for kind in argv[1].split(",")]
        if not argv[2].startswith("-"):
            obj = self.objects.get((kinds[0], namespace, argv[2]))
            return _absent(argv) if obj is None else completed(argv, f"{kinds[0]}/{argv[2]}\n" if "name" in argv else obj)
        if kinds == ["pod"]:
            found = self.pods(namespace)
        elif kinds == ["job"]:
            found = self.jobs(namespace)
        else:
            found = [obj for (kind, where, _), obj in self.objects.items() if kind in kinds and ("-A" in argv or where == namespace)]
        if "-l" in argv:
            label, _, value = argv[argv.index("-l") + 1].partition("=")
            found = [obj for obj in found if label in obj["metadata"].get("labels", {}) and value in ("", obj["metadata"]["labels"][label])]
        return completed(argv, "".join(f"{obj['metadata']['name']}\n" for obj in found) if "name" in argv else {"items": found})

    def change(self, argv: list[str], input: str | None) -> CompletedProcess[str]:
        manager = next((arg.partition("=")[2] for arg in argv if arg.startswith("--field-manager=")), f"kubectl-{argv[0]}")
        if argv[0] in ("create", "replace", "apply"):
            return self.write(argv, yaml.safe_load(input or "") if argv[0] == "apply" else json.loads(input or ""))
        kind, name, namespace = argv[1], argv[2], argv[argv.index("-n") + 1]
        key = (kind, namespace, name)
        obj = self.objects.get(key)
        if obj is None:
            return completed(argv) if "--ignore-not-found=true" in argv else _absent(argv)
        if argv[0] == "scale":
            if obj["spec"]["replicas"] and argv[-1] == "--replicas=0":
                self.leaving |= {(namespace, volume["persistentVolumeClaim"]["claimName"]): 2 for volume in _pod_spec(kind, obj)["volumes"]}
            obj["spec"]["replicas"] = int(argv[-1].partition("=")[2])
            self.pending.discard(name)
        elif argv[0] == "patch":
            obj["spec"] |= json.loads(argv[argv.index("-p") + 1])["spec"]
            self.managers[key] = manager
            if key == ("kustomization", "flux-system", "platform"):
                self.bad.append("suspended a Kustomization that doesn't apply the app")
            if key in self.git:
                self.reconcile(key)
            if kind == "replicationdestination":
                self.volsync(namespace, name)
        elif argv[0] == "annotate":
            annotations = obj["metadata"].setdefault("annotations", {})
            for arg in argv[5:]:
                if arg.endswith("-"):
                    annotations.pop(arg[:-1], None)
                elif not arg.startswith("--"):
                    annotations.update([arg.split("=", 1)])
                    self.managers[key] = manager
            self.kyverno(namespace, name)
        elif argv[0] == "delete":
            self.delete(key)
        else:
            raise AssertionError(argv)
        return completed(argv, "done\n")

    def delete(self, key: tuple[str, str, str]) -> None:
        kind, namespace, name = key
        obj = self.objects.pop(key)
        if kind == "replicationdestination":
            for mover in self.movers:
                if mover.destination == obj["metadata"]["uid"]:
                    mover.killed, mover.left = True, 2
                    if not self.given_up and self.as_of in (None, obj["spec"]["restic"]["restoreAsOf"]):
                        self.bad.append(f"killed {name}'s mover, which it could have gone on with")
        elif kind == "replicationsource":
            self.held.pop(obj["metadata"]["uid"], None)
            self.kyverno(namespace, name)
        elif kind == "pvc":
            if self.data[namespace, name] != "lost":
                self.bad.append(f"deleted {name} with its data ({self.data[namespace, name]})")
            self.data[namespace, name] = "none"
            self.stale |= dict.fromkeys(((made, namespace, f"{prefix}{name}") for made, prefix in (("secret", "restic-"), ("replicationsource", ""))
                                         if (made, namespace, f"{prefix}{name}") in self.objects), 1)  # fmt: skip

    def write(self, argv: list[str], doc: dict) -> CompletedProcess[str]:
        kind = "pvc" if doc["kind"] == "PersistentVolumeClaim" else str(doc["kind"]).lower()
        meta = doc["metadata"]
        key = (kind, meta["namespace"], meta["name"])
        if self.on_change:
            self.wrote = copy.deepcopy(doc)
        body = {field: value for field, value in doc.items() if field not in ("kind", "apiVersion", "metadata")}
        old = self.objects.get(key)
        if argv[0] == "create" and old is not None:
            return completed(argv, returncode=1, stderr=f'Error from server (AlreadyExists): {kind} "{meta["name"]}" already exists')
        if argv[0] == "replace" and (old is None or old["metadata"]["resourceVersion"] != meta["resourceVersion"]):
            return _absent(argv) if old is None else completed(argv, returncode=1, stderr="Error from server (Conflict): the object has been modified")
        if old is None:
            obj = self.add(kind, meta["namespace"], meta["name"], metadata={field: meta[field] for field in ("labels", "annotations", "ownerReferences") if field in meta}, **body)
        else:
            self.version += 1
            old.update(body)
            old["metadata"]["resourceVersion"] = str(self.version)
            obj = old
        if kind == "replicationdestination":
            obj.setdefault("status", {})
            self.volsync(*key[1:])
        elif kind == "pvc":
            obj["spec"].setdefault("volumeName", "")
            self.data[key[1:]] = "none"
            self.managers[key] = "jarvis-restore"
            self.lagging.add(key[1:])
        elif kind == "configmap" and argv[0] != "apply":
            self.recorded = self.took = True
        elif kind == "pod":
            repositories = obj["spec"]["containers"][0]["command"][4:]
            taken = {name: [{"time": stamp, "paths": ["/data"]} for stamp in self.snapshots.get(name, ["2026-10-28T01:00:00.5Z"])] for name in repositories}
            obj["log"] = "".join(f"{name} {json.dumps(found)}\n" for name, found in taken.items())
            obj["status"] = {"phase": "Succeeded"}
        return completed(argv, obj)

    # A run, and what a stop leaves.

    def sleep(self, seconds: float) -> None:
        self.time += int(seconds) or 1
        self.tick()

    def run(self, **flags: object) -> int | str:
        self.dead, out = False, io.StringIO()
        with contextlib.redirect_stdout(out):
            try:
                return restore_tool.run(self.kubectl, **{  # type: ignore[arg-type]
                    "env": "env-00", "in_namespace": "demo", "all_pvcs": False, "kubeconfig": _KUBECONFIG, "monotonic": lambda: self.time,
                    "sleep": self.sleep, "now": lambda: _START.timestamp() + self.time, "pause_budget_s": 60, "restore_budget_s": 60, **flags})  # fmt: skip
            except (KeyboardInterrupt, _Killed):
                return "stopped"
            finally:
                self.out = out.getvalue().splitlines()

    def between(self, polls: int) -> None:
        """The time from one command to the next, with every parent's interval in it."""
        if self.arrivals:
            self.arrivals.pop(0)(self)
        for _ in range(polls):
            self.tick()

    def left(self) -> list[str]:
        """What the last command left wrong."""
        bad = list(self.bad)
        for namespace, name in sorted(self.want):
            if not self.given_up and self.data[namespace, name] not in _FRESH:
                bad.append(f"{name} is {self.data[namespace, name]}")
            elif self.as_of and self.last[namespace, name] != self.as_of:
                bad.append(f"{name} is back as of {self.last[namespace, name]}")
            elif not self.given_up and self.backups.get((namespace, name)) not in _FRESH:
                bad.append(f"the newest backup of {name} holds {self.backups.get((namespace, name))} data")
        for (kind, namespace, name), obj in self.objects.items():
            meta, spec = obj["metadata"], obj.get("spec", {})
            if kind == "pvc" and (namespace, name) in self.healthy and (namespace, name) in self.last:
                bad.append(f"restored {name}, which needed nothing")
            if spec.get("suspend") or kind in _FLUX_KINDS and "suspend" in spec:
                bad.append(f"{kind} {name} left suspended, or its suspend where Flux won't clear it")
            if kind in ("deployment", "statefulset") and spec["replicas"] != 2:
                bad.append(f"{name} left at {spec['replicas']}")
            if meta.get("annotations", {}).get("backup") == "paused" or kind == "replicationsource" and (
                    spec["paused"] or meta["labels"]["generate.kyverno.io/trigger-uid"] != self.objects["pvc", namespace, name]["metadata"]["uid"]):
                bad.append(f"backups of {name} left paused")
            if kind == "replicationdestination" or kind == "configmap" and namespace == "kube-system":
                bad.append(f"{kind} {name} left")
        return sorted({*bad, *(f"a mover still writes {mover.claim[1]}" for mover in self.movers)})


_FLUX_KINDS = ("kustomization", "helmrelease")
_KINDS = {"deployment": "Deployment", "statefulset": "StatefulSet", "cronjob": "CronJob"}
_RESTORED_LOG = "restoring snapshot 3727b648 of [/data] at 2026-10-28 01:00:00 by root@volsync to .\nRestic completed in 2s"


def _owned(flux: str | None, name: str) -> dict:
    prefix = {"kustomization": "kustomize", "helmrelease": "helm"}.get(flux or "")
    return {f"{prefix}.toolkit.fluxcd.io/name": name, f"{prefix}.toolkit.fluxcd.io/namespace": "flux-system"} if prefix else {}


def _pod_spec(kind: str, obj: dict) -> dict:
    spec = obj["spec"]["jobTemplate"]["spec"] if kind == "cronjob" else obj["spec"]
    return spec["template"]["spec"]


def _said(argv: list[str], input: str | None) -> str:
    """A change as a test reads it: its words, or the object it wrote."""
    if argv[-1] != "-":
        return " ".join(argv)
    doc = json.loads(input or "") if argv[0] != "apply" else yaml.safe_load(input or "")
    return f"{argv[0]} {doc['kind']} {doc['metadata']['namespace']}/{doc['metadata']['name']}"


def _absent(argv: list[str]) -> CompletedProcess[str]:
    return completed(argv, returncode=1, stderr=f'Error from server (NotFound): {argv[1]} "{argv[2]}" not found')


def _two(cluster: _Model, *, namespace: str = "demo", flux: str = "kustomization", want: bool = True) -> _Model:
    for name in ("a-one", "b-two"):
        cluster.claim(name, namespace=namespace, flux=flux, want=want)
    cluster.app("deployment", "writer", "a-one", "b-two", namespace=namespace, flux=flux)
    return cluster


def _held(cluster: _Model, *more: str) -> _Model:
    cluster.hold(*(f"ns-{namespace}/pvc-{name}" for namespace, name in sorted(cluster.want)), *more)
    return cluster


def _needing_a_node(cluster: _Model) -> _Model:
    cluster.claim("a-kept", want=False)
    cluster.claim("drill", "lost")
    cluster.claim("z-new", "none")
    cluster.app("deployment", "writer", "a-kept", "drill", "z-new")
    return cluster


def _two_unbound(cluster: _Model) -> _Model:
    cluster.claim("a-new", "none")
    cluster.claim("b-new", "none")
    cluster.app("deployment", "writer", "a-new", "b-new")
    cluster.pending.add("writer")
    return cluster


def _three_kinds(cluster: _Model) -> _Model:
    for name in ("a-one", "b-two", "c-three"):
        cluster.claim(name)
    cluster.app("deployment", "writer", "a-one")
    cluster.app("statefulset", "store", "b-two")
    cluster.app("cronjob", "tidy", "c-three")
    return cluster


def _forged(cluster: _Model) -> _Model:
    cluster.claim("a-one", flux="helmrelease")
    cluster.app("deployment", "writer", "a-one", flux="helmrelease", forged=True)
    return cluster


def _late(cluster: _Model, *, held: bool) -> _Model:
    """Between the first command and the next, Git gains a claim for Flux to make, or another app comes."""
    def arrives(cluster: _Model) -> None:
        if held:
            cluster.want.add(("demo", "c-late"))
            cluster.owner("kustomization", "demo")["claims"].append("c-late")
            cluster.data["demo", "c-late"] = "none"
            cluster.app("deployment", "reader", "c-late", flux=None)
        else:
            cluster.claim("c-late", "none", namespace="late", want=False)
            cluster.app("deployment", "reader", "c-late", namespace="late")

    cluster.arrivals.append(arrives)
    return _held(cluster, "ns-demo/pvc-c-late") if held else cluster


def _stopped_in_the_second(cluster: _Model, **flags: object) -> _Model:
    """A restore killed once its second claim's mover runs, and given up from here on."""
    cluster.stop_when = ("replicationdestination", "demo", "restore-b-two")
    assert cluster.run(**flags) == "stopped"
    cluster.between(1)
    cluster.stop_when, cluster.given_up = None, True
    return cluster


def _another_as_of(cluster: _Model) -> _Model:
    """A restore killed in its second claim, and run again as of another time."""
    cluster.as_of = _AS_OF
    cluster.stop_when = ("replicationdestination", "demo", "restore-b-two")
    assert cluster.run(as_of=_AS_OF) == "stopped"
    cluster.between(1)
    cluster.stop_when, cluster.as_of = None, "2026-10-28T12:00:00Z"
    return cluster


def _left_before(cluster: _Model) -> _Model:
    """A finished destination of an older restore, for the as-of this one takes."""
    status = {"as_of": _AS_OF, "lastManualSync": "old", "latestMoverStatus": {"result": "Successful", "logs": _RESTORED_LOG}}
    cluster.time = -60
    cluster.add("replicationdestination", "demo", "restore-a-one", status=status, spec={
        "trigger": {"manual": "old"}, "restic": {"destinationPVC": "a-one", "restoreAsOf": _AS_OF}})  # fmt: skip
    cluster.time = 0
    return cluster


_NODE = {"node": "node-a"}
_GIVE_UP = {"give_up": True}
_CASES = [
    pytest.param(_needing_a_node, [_NODE], id="a-lost-an-unbound-and-a-healthy-claim"),
    pytest.param(_two_unbound, [_NODE], id="two-unbound-claims"),
    pytest.param(_two, [{}], id="two-claims"),
    pytest.param(_two, [_ALL], id="all"),
    pytest.param(lambda cluster: _held(_two(cluster)), [_ALL], id="all-under-a-hold"),
    pytest.param(lambda cluster: _two(_two(cluster), namespace="other"), [_ALL], id="all-over-two-namespaces"),
    pytest.param(lambda cluster: _held(_two(_two(cluster), namespace="other")), [_ALL], id="all-over-two-namespaces-under-a-hold"),
    pytest.param(lambda cluster: _held(_two(_two(cluster), namespace="other")), [{}, _ALL], id="namespace-then-all-under-a-hold"),
    pytest.param(lambda cluster: _late(_two(cluster), held=False), [_ALL], id="a-claim-that-appears-between-runs"),
    pytest.param(lambda cluster: _late(_two(cluster), held=True), [_ALL], id="a-held-claim-made-after-the-first-run"),
    pytest.param(_three_kinds, [{}], id="a-deployment-a-statefulset-and-a-cronjob"),
    pytest.param(lambda cluster: _two(cluster, flux="helmrelease"), [{}], id="a-chart-app"),
    pytest.param(_forged, [{}], id="a-forged-label"),
    pytest.param(lambda cluster: _another_as_of(_two(cluster)), [{"as_of": "2026-10-28T12:00:00Z"}], id="another-as-of-on-the-re-run"),
    pytest.param(lambda cluster: _left_before(_two(cluster)), [{}], id="a-destination-from-before"),
    pytest.param(lambda cluster: _lifting(_held(_two(_two(cluster), namespace="other"))), [_ALL], id="the-holds-lift"),
    pytest.param(lambda cluster: _stopped_in_the_second(_two(cluster)), [_GIVE_UP], id="give-up"),
    pytest.param(lambda cluster: _stopped_in_the_second(_held(_two(cluster))), [_GIVE_UP, _ALL], id="give-up-under-a-hold"),
]


def _lifting(cluster: _Model) -> _Model:
    """Every claim restored a namespace at a time, so all that restore --all has left is the lift."""
    for namespace in ("demo", "other"):
        assert cluster.run(in_namespace=namespace) == 0
        cluster.between(1)
    return cluster


def _follow(cluster: _Model, commands: list[dict], runs: int, polls: int = 2) -> int:
    """Run each command, again until it exits 0, in at most this many runs; how many it took."""
    taken = 0
    for flags in commands:
        cluster.took = False
        while True:
            taken += 1
            ended = cluster.run(**flags)
            if cluster.took:  # a re-run needs no flags but which restore it is
                flags = {key: value for key, value in flags.items() if key in ("in_namespace", "all_pvcs", "give_up")}
            cluster.left_writing |= bool(cluster.movers)
            cluster.between(polls if taken == 1 else 2)
            # verify names a restore to run again; one whose record is gone again has ended.
            if ended == 0 or cluster.recorded and not any(kind == "configmap" and namespace == "kube-system" for kind, namespace, _ in cluster.objects):
                break
            if taken == runs:
                cluster.bad.append(f"the last run ended with {ended}")
                return taken
    return taken


def _made_by(make: Callable[[_Model], _Model], stop: tuple[int, bool, str] | None = None) -> _Model:
    cluster = make(_Model())
    cluster.calls, cluster.stop = 0, stop
    cluster.log.clear()
    return cluster


def _stops(make: Callable[[_Model], _Model], commands: list[dict]) -> tuple[int, dict[str, list[str]]]:
    """These commands stopped at every place (an error, Ctrl-C or a kill, before and after each change), and what each that ends wrong leaves."""
    whole = _made_by(make)
    runs = _follow(whole, commands, 3)
    total, wrong = 1, defaultdict(list, {problem: ["with no stop"] for problem in whole.left()})
    for number, verb in enumerate(whole.log, start=1):
        for after, how in [(False, "error")] if verb in ("get", "logs") else itertools.product((False, True), ("error", "ctrl-c", "kill")):
            for polls in (1, 6):  # the next run finds the stopped one's mover still writing, or done
                total += 1
                cluster = _made_by(make, (number, after, how))
                _follow(cluster, commands, runs + 1, polls)
                for problem in cluster.left():
                    wrong[problem].append(f"{how} {'after' if after else 'before'} call {number} ({verb}), then {polls} polls")
                if not cluster.left_writing:
                    break
    return total, wrong


@pytest.mark.parametrize(("make", "commands"), _CASES)
def test_the_same_command_finishes_a_restore_stopped_anywhere(make: Callable[[_Model], _Model], commands: list[dict]) -> None:
    """A stop leaves an app on half its data or beside a mover, a finished claim restored again, backups of data not back, or a state the same command doesn't finish."""
    total, wrong = _stops(make, commands)
    assert {problem: (len(places), places[:3]) for problem, places in wrong.items()} == {}, f"of {total} stops"
