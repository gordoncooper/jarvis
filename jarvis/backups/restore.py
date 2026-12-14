"""Restore PVC data with a one-shot VolSync ReplicationDestination.

Pauses that PVC's ReplicationSource first (annotation backup: paused),
after the workloads that mount it are stopped.
"""

from __future__ import annotations

import argparse
import json
import re
import shlex
import sys
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from subprocess import CompletedProcess

import yaml

from jarvis.env.runtime import (
    EnvError,
    instance_root,
    kubeconfig_for,
    not_found,
    reason,
    repository_values,
    validate_cluster,
)
from jarvis.env.runtime import (
    kubectl as run_kubectl,
)
from jarvis.paths import PRODUCT_ROOT
from jarvis.schema.values import env_name_ok

REPO_ROOT = PRODUCT_ROOT

PAUSE_BUDGET_SECONDS = 120
RESTORE_BUDGET_SECONDS = 30 * 60
_POLL_SECONDS = 5.0
_NO_SNAPSHOT = "No eligible snapshots found"
# VolSync's restic log filter keeps a line that starts with "restoring" after a real restore.
_RESTORING = re.compile(r"(?im)^\s*restoring\b")
# restic 0.19.1 (VolSync 0.17 mover) prints the short id on that line.
_SNAPSHOT_ID = re.compile(r"(?im)^\s*restoring\s+snapshot\s+([0-9a-f]{8})\b")
_FLUX_NAME = "kustomize.toolkit.fluxcd.io/name"
_FLUX_NS = "kustomize.toolkit.fluxcd.io/namespace"
# The rebuild hold (core/platform/backups/CONTRACT.md): verify and drill read these names too.
HOLD_NAMESPACE = "kube-system"
HOLD_NAME = "backup-rebuild-hold"
_DONE_PHASES = {"Succeeded", "Failed"}
# local-path is WaitForFirstConsumer: an unbound claim's volume is made on its restore mover's node.
_NODE_NAME = re.compile(r"[a-z0-9]([-a-z0-9.]{0,251}[a-z0-9])?")

Kubectl = Callable[..., CompletedProcess[str]]
Mono = Callable[[], float]
Sleeper = Callable[[float], None]


class Fail(Exception):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class NoSnapshot(Exception):
    """Mover exited 0 and printed that nothing matched restoreAsOf."""

    def __init__(self, namespace: str, pvc: str) -> None:
        super().__init__(f"{namespace}/{pvc}: no eligible snapshots")
        self.namespace = namespace
        self.pvc = pvc


class _Quiesce:
    def __init__(self) -> None:
        self.deployments: dict[str, int] = {}
        self.statefulsets: dict[str, int] = {}
        self.cronjobs: list[str] = []
        self.kustomizations: list[tuple[str, str]] = []
        self.paused = False
        self.destination = False


def _line(text: str) -> None:
    print(text, flush=True)


def _kubectl(
    args: Sequence[str],
    input: str | None = None,
    *,
    kubeconfig: Path,
) -> CompletedProcess[str]:
    return run_kubectl(args, input=input, repo_root=REPO_ROOT, kubeconfig=kubeconfig)


def _ok(proc: CompletedProcess[str], what: str) -> None:
    if proc.returncode != 0:
        raise Fail(f"{what}: {reason(proc)}")


def _load(proc: CompletedProcess[str], what: str) -> dict:
    _ok(proc, what)
    try:
        body = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise Fail(f"{what}: invalid kubectl JSON") from exc
    if not isinstance(body, dict):
        raise Fail(f"{what}: invalid kubectl JSON")
    return body


def _load_if_present(proc: CompletedProcess[str], what: str) -> dict | None:
    if not_found(proc):
        return None
    return _load(proc, what)


def restore_as_of(created: str) -> str:
    stamp = datetime.fromisoformat(created.replace("Z", "+00:00"))
    earlier = stamp - timedelta(seconds=1)
    return earlier.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_as_of(value: str) -> str:
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise Fail(f"--as-of must be RFC3339: {value}") from exc
    if stamp.tzinfo is None:
        raise Fail(f"--as-of must include a timezone: {value}")
    return stamp.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def eligible(item: dict) -> bool:
    meta = item.get("metadata") or {}
    annotations = meta.get("annotations") or {}
    labels = meta.get("labels") or {}
    if annotations.get("backup") == "none":
        return False
    if labels.get("app.kubernetes.io/created-by") == "volsync":
        return False
    return True


def destination_body(namespace: str, pvc: str, as_of: str, manual: str, placement: dict | None = None) -> dict:
    """The one-shot restore; for an unbound claim, placement puts its mover where the volume belongs."""
    placed = placement or {}
    mover = {key: placed[field] for key, field in (("moverAffinity", "affinity"), ("moverTolerations", "tolerations"))
             if placed.get(field)}
    return {
        "apiVersion": "volsync.backube/v1alpha1",
        "kind": "ReplicationDestination",
        "metadata": {"name": f"restore-{pvc}", "namespace": namespace},
        "spec": {
            "trigger": {"manual": manual},
            "restic": {
                "destinationPVC": pvc,
                "repository": f"restic-{pvc}",
                "copyMethod": "Direct",
                "enableFileDeletion": True,
                "restoreAsOf": as_of,
                **mover,
            },
        },
    }


def parse_repo(repo: str) -> tuple[str, str] | None:
    if "/" not in repo:
        return None
    left, right = repo.split("/", 1)
    if not left.startswith("ns-") or not right.startswith("pvc-"):
        return None
    return left.removeprefix("ns-"), right.removeprefix("pvc-")


def _wait(pred: Callable[[], bool], *, budget_s: float, monotonic: Mono, sleep: Sleeper) -> bool:
    deadline = monotonic() + budget_s
    while True:
        if pred():
            return True
        if monotonic() >= deadline:
            return False
        sleep(min(_POLL_SECONDS, max(0.0, deadline - monotonic())))


def _pvc_body(kubectl: Kubectl, namespace: str, pvc: str) -> dict:
    return _load(
        kubectl(["get", "pvc", pvc, "-n", namespace, "-o", "json"]),
        f"get pvc {namespace}/{pvc}",
    )


def _replication_source(kubectl: Kubectl, namespace: str, pvc: str) -> dict | None:
    return _load_if_present(
        kubectl(["get", "replicationsource", pvc, "-n", namespace, "-o", "json"]),
        f"get replicationsource {namespace}/{pvc}",
    )


def _source_unpaused(kubectl: Kubectl, namespace: str, pvc: str) -> bool:
    """Missing is not ready. A missing source is not an unpaused source."""
    body = _replication_source(kubectl, namespace, pvc)
    if body is None:
        return False
    return (body.get("spec") or {}).get("paused") is not True


def _mover_stopped(kubectl: Kubectl, namespace: str, pvc: str) -> bool:
    """The source's mover Job, if any, has parallelism 0, as VolSync sets it once the source is paused."""
    body = _load(kubectl(["get", "jobs", "-n", namespace, "-o", "json"]), f"list jobs {namespace}")
    return all(
        (job.get("spec") or {}).get("parallelism", 1) == 0
        for job in body.get("items") or []
        if any(ref.get("controller") and ref.get("kind") == "ReplicationSource" and ref.get("name") == pvc
               for ref in (job.get("metadata") or {}).get("ownerReferences") or [])
    )


def _pod_mounts(pod: dict, pvc: str) -> bool:
    for volume in (pod.get("spec") or {}).get("volumes") or []:
        claim = (volume.get("persistentVolumeClaim") or {}).get("claimName")
        if claim == pvc:
            return True
    return False


def _pod_blocks_volume(pod: dict) -> bool:
    """Running, pending, or still terminating. status.active ignores terminating pods."""
    meta = pod.get("metadata") or {}
    if meta.get("deletionTimestamp"):
        return True
    phase = (pod.get("status") or {}).get("phase") or "Pending"
    return phase not in _DONE_PHASES


def volume_holders(kubectl: Kubectl, namespace: str, pvc: str) -> list[str]:
    body = _load(
        kubectl(["get", "pods", "-n", namespace, "-o", "json"]),
        f"list pods {namespace}",
    )
    return [
        str((pod.get("metadata") or {}).get("name") or "")
        for pod in body.get("items") or []
        if _pod_mounts(pod, pvc) and _pod_blocks_volume(pod)
    ]


def _secret_ready(kubectl: Kubectl, namespace: str, pvc: str) -> bool:
    proc = kubectl(["get", "secret", f"restic-{pvc}", "-n", namespace, "-o", "name"])
    return proc.returncode == 0


def _not_paused(kubectl: Kubectl, namespace: str, pvc: str, *, unbound: bool) -> str | None:
    """What the restore still waits on before it writes, or None."""
    source = _replication_source(kubectl, namespace, pvc)
    # An unbound claim has no source yet: Kyverno makes it, paused, once the restore's mover binds the claim.
    if source is None and not unbound:
        return "no ReplicationSource"
    if source is not None and (source.get("spec") or {}).get("paused") is not True:
        return "its ReplicationSource is not paused"
    if not _mover_stopped(kubectl, namespace, pvc):
        return "its ReplicationSource's mover Job still runs"
    holders = volume_holders(kubectl, namespace, pvc)
    if holders:
        return f"pods still mounted ({', '.join(holders)})"
    if not _secret_ready(kubectl, namespace, pvc):
        return f"no Secret restic-{pvc}"
    return None


def _restored(kubectl: Kubectl, namespace: str, name: str, manual: str) -> bool:
    body = _load_if_present(
        kubectl(["get", "replicationdestination", name, "-n", namespace, "-o", "json"]),
        f"get replicationdestination {namespace}/{name}",
    )
    if body is None:
        return False
    return (body.get("status") or {}).get("lastManualSync") == manual


def _flux_ref(obj: dict) -> tuple[str, str] | None:
    labels = (obj.get("metadata") or {}).get("labels") or {}
    name = labels.get(_FLUX_NAME)
    namespace = labels.get(_FLUX_NS)
    if name and namespace:
        return namespace, name
    return None


def _claim_in_pod_spec(spec: dict, pvc: str) -> bool:
    return _pod_mounts({"spec": spec}, pvc)


def _sts_owns(sts: dict, pvc: str) -> bool:
    template = ((sts.get("spec") or {}).get("template") or {}).get("spec") or {}
    if _claim_in_pod_spec(template, pvc):
        return True
    sts_name = (sts.get("metadata") or {}).get("name") or ""
    for claim in (sts.get("spec") or {}).get("volumeClaimTemplates") or []:
        template_name = (claim.get("metadata") or {}).get("name") or ""
        prefix = f"{template_name}-{sts_name}-"
        ordinal = pvc[len(prefix) :] if pvc.startswith(prefix) else ""
        if ordinal.isdigit():
            return True
    return False


def _replicas(spec: dict) -> int:
    replicas = spec.get("replicas")
    if replicas is None:
        return 1
    return replicas


def _items(kubectl: Kubectl, kind: str, namespace: str) -> list[dict]:
    body = _load(kubectl(["get", kind, "-n", namespace, "-o", "json"]), f"list {kind}")
    return list(body.get("items") or [])


def _cronjob_owns(cronjob: dict, pvc: str) -> bool:
    template = (
        (((cronjob.get("spec") or {}).get("jobTemplate") or {}).get("spec") or {})
        .get("template", {})
        .get("spec", {})
    )
    return _claim_in_pod_spec(template, pvc)


def _suspend(kubectl: Kubectl, owners: list[dict], state: _Quiesce, held_back: list[tuple[str, str]] | None) -> None:
    refs: list[tuple[str, str]] = []
    for obj in owners:
        ref = _flux_ref(obj)
        if ref is not None and ref not in refs:
            refs.append(ref)
    known = set(state.kustomizations)
    for ref_ns, ref_name in refs:
        if (ref_ns, ref_name) in known:
            continue
        if held_back is not None and (ref_ns, ref_name) in held_back:
            # An earlier PVC of this run left it suspended: it is this PVC's to resume or print now.
            held_back.remove((ref_ns, ref_name))
            state.kustomizations.append((ref_ns, ref_name))
            continue
        body = _load_if_present(
            kubectl(["get", "kustomization", ref_name, "-n", ref_ns, "-o", "json"]),
            f"get kustomization {ref_ns}/{ref_name}",
        )
        if body is None or (body.get("spec") or {}).get("suspend") is True:
            continue
        _ok(
            kubectl(
                [
                    "patch",
                    "kustomization",
                    ref_name,
                    "-n",
                    ref_ns,
                    "--type",
                    "merge",
                    "-p",
                    json.dumps({"spec": {"suspend": True}}),
                ]
            ),
            f"suspend kustomization {ref_ns}/{ref_name}",
        )
        state.kustomizations.append((ref_ns, ref_name))


def _suspend_cronjobs(
    kubectl: Kubectl,
    namespace: str,
    cronjobs: list[dict],
    pvc: str,
    state: _Quiesce,
) -> None:
    for cronjob in cronjobs:
        name = (cronjob.get("metadata") or {}).get("name")
        spec = cronjob.get("spec") or {}
        if not name or not _cronjob_owns(cronjob, pvc) or spec.get("suspend") is True:
            continue
        _ok(
            kubectl(
                [
                    "patch",
                    "cronjob",
                    name,
                    "-n",
                    namespace,
                    "--type",
                    "merge",
                    "-p",
                    json.dumps({"spec": {"suspend": True}}),
                ]
            ),
            f"suspend cronjob {namespace}/{name}",
        )
        state.cronjobs.append(name)


def _scale_kind(
    kubectl: Kubectl,
    namespace: str,
    kind: str,
    stored: dict[str, int],
    owns: Callable[[dict], bool],
) -> None:
    for obj in _items(kubectl, kind, namespace):
        name = (obj.get("metadata") or {}).get("name")
        if not name or not owns(obj):
            continue
        if name not in stored:
            current = _replicas(obj.get("spec") or {})
            if current == 0:
                continue
            stored[name] = current
        _ok(
            kubectl(["scale", kind, name, "-n", namespace, "--replicas=0"]),
            f"scale {kind} {namespace}/{name}",
        )


def _quiesce(
    kubectl: Kubectl, namespace: str, pvc: str, pvc_body: dict, state: _Quiesce, held_back: list[tuple[str, str]] | None
) -> None:
    deployments = _items(kubectl, "deployment", namespace)
    statefulsets = _items(kubectl, "statefulset", namespace)
    cronjobs = _items(kubectl, "cronjob", namespace)
    mounting_cronjobs = [
        cronjob for cronjob in cronjobs if _cronjob_owns(cronjob, pvc)
    ]
    owners = [pvc_body, *deployments, *statefulsets, *mounting_cronjobs]
    _suspend(kubectl, owners, state, held_back)
    _suspend_cronjobs(kubectl, namespace, mounting_cronjobs, pvc, state)
    _scale_kind(
        kubectl,
        namespace,
        "deployment",
        state.deployments,
        lambda obj: _claim_in_pod_spec(
            ((obj.get("spec") or {}).get("template") or {}).get("spec") or {}, pvc
        ),
    )
    _scale_kind(
        kubectl,
        namespace,
        "statefulset",
        state.statefulsets,
        lambda obj: _sts_owns(obj, pvc),
    )


def _unquiesce(kubectl: Kubectl, namespace: str, state: _Quiesce) -> None:
    for name, replicas in state.deployments.items():
        _ok(
            kubectl(["scale", "deployment", name, "-n", namespace, f"--replicas={replicas}"]),
            f"scale deployment {namespace}/{name}",
        )
    for name, replicas in state.statefulsets.items():
        _ok(
            kubectl(["scale", "statefulset", name, "-n", namespace, f"--replicas={replicas}"]),
            f"scale statefulset {namespace}/{name}",
        )
    for name in state.cronjobs:
        _ok(
            kubectl(
                [
                    "patch",
                    "cronjob",
                    name,
                    "-n",
                    namespace,
                    "--type",
                    "merge",
                    "-p",
                    json.dumps({"spec": {"suspend": False}}),
                ]
            ),
            f"resume cronjob {namespace}/{name}",
        )
    for ref_ns, ref_name in state.kustomizations:
        _ok(kubectl(_resume_kustomization(ref_ns, ref_name)), f"resume kustomization {ref_ns}/{ref_name}")
    state.deployments.clear()
    state.statefulsets.clear()
    state.cronjobs.clear()
    state.kustomizations.clear()


def _resume_kustomization(ref_ns: str, ref_name: str) -> list[str]:
    return ["patch", "kustomization", ref_name, "-n", ref_ns, "--type", "merge", "-p", json.dumps({"spec": {"suspend": False}})]


def _resume_line(kubeconfig: Path, ref_ns: str, ref_name: str) -> str:
    """The printed command that resumes a Flux Kustomization."""
    return f"{kubectl_command(kubeconfig)} patch kustomization {ref_name} -n {ref_ns} --type merge -p '{{\"spec\":{{\"suspend\":false}}}}'"


def _resume_kustomizations(kubectl: Kubectl, refs: list[tuple[str, str]], *, kubeconfig: Path) -> bool:
    """Resume each Flux Kustomization, printing the command for each that would not."""
    resumed = True
    for ref_ns, ref_name in refs:
        if kubectl(_resume_kustomization(ref_ns, ref_name)).returncode:
            resumed = False
            _line(_resume_line(kubeconfig, ref_ns, ref_name))
    return resumed


def kubectl_command(kubeconfig: Path) -> str:
    """kubectl on the env's kubeconfig, as a printed next step names it."""
    return f"kubectl --kubeconfig {shlex.quote(str(kubeconfig))}"


def _print_left(
    namespace: str,
    pvc: str,
    state: _Quiesce,
    *,
    kubeconfig: Path,
) -> None:
    command = kubectl_command(kubeconfig)
    if state.paused:
        _line(f"{command} annotate pvc {pvc} -n {namespace} backup-")
    for name, replicas in state.deployments.items():
        _line(f"{command} scale deployment {name} -n {namespace} --replicas={replicas}")
    for name, replicas in state.statefulsets.items():
        _line(f"{command} scale statefulset {name} -n {namespace} --replicas={replicas}")
    for name in state.cronjobs:
        _line(
            f"{command} patch cronjob {name} -n {namespace}"
            " --type merge -p '{\"spec\":{\"suspend\":false}}'"
        )
    for ref_ns, ref_name in state.kustomizations:
        _line(_resume_line(kubeconfig, ref_ns, ref_name))
    if state.destination:
        _line(
            f"{command} delete replicationdestination restore-{pvc}"
            f" -n {namespace} --wait=true"
        )


def _pod_template(obj: dict, kind: str) -> dict:
    spec = obj.get("spec") or {}
    if kind == "cronjob":
        spec = (spec.get("jobTemplate") or {}).get("spec") or {}
    return (spec.get("template") or {}).get("spec") or {}


def _node_placement(node: str) -> dict:
    return {
        "affinity": {
            "nodeAffinity": {
                "requiredDuringSchedulingIgnoredDuringExecution": {
                    "nodeSelectorTerms": [
                        {
                            "matchFields": [
                                {"key": "metadata.name", "operator": "In", "values": [node]}
                            ]
                        }
                    ]
                }
            }
        },
        # The operator named this node, so its taints must not keep the mover off it.
        "tolerations": [{"operator": "Exists"}],
    }


def _workload_placement(template: dict) -> dict:
    """A pod template's placement for VolSync's mover, which has no nodeSelector: each label it selects joins every required node term."""
    if template.get("nodeName"):
        # nodeName skips the scheduler, so the mover gets the same node by affinity.
        return _node_placement(str(template["nodeName"]))
    affinity = dict(template.get("affinity") or {})
    selected = [{"key": key, "operator": "In", "values": [value]}
                for key, value in sorted((template.get("nodeSelector") or {}).items())]
    if selected:
        node = dict(affinity.get("nodeAffinity") or {})
        required = node.get("requiredDuringSchedulingIgnoredDuringExecution") or {}
        terms = required.get("nodeSelectorTerms") or [{}]
        node["requiredDuringSchedulingIgnoredDuringExecution"] = {**required, "nodeSelectorTerms": [
            {**term, "matchExpressions": [*(term.get("matchExpressions") or []), *selected]} for term in terms]}
        affinity["nodeAffinity"] = node
    return {key: value for key, value in (("affinity", affinity), ("tolerations", template.get("tolerations"))) if value}


def mover_placement(kubectl: Kubectl, namespace: str, pvc: str, node: str | None) -> dict:
    """Where an unbound claim's restore mover runs, and so its volume is made: the named node, or where its workloads run."""
    if node is not None:
        return _node_placement(node)
    owns: dict[str, Callable[[dict], bool]] = {
        "deployment": lambda obj: _claim_in_pod_spec(_pod_template(obj, "deployment"), pvc),
        "statefulset": lambda obj: _sts_owns(obj, pvc),
        "cronjob": lambda obj: _cronjob_owns(obj, pvc),
    }
    placements = [
        _workload_placement(_pod_template(obj, kind))
        for kind, mounts in owns.items() for obj in _items(kubectl, kind, namespace) if mounts(obj)
    ]
    if not placements:
        raise Fail(
            f"{namespace}/{pvc}: unbound and no Deployment, StatefulSet or CronJob mounts it;"
            " pass --node <node> to choose the node its volume lives on"
        )
    if any(placement != placements[0] for placement in placements[1:]):
        raise Fail(
            f"{namespace}/{pvc}: the workloads that mount it ask for different placement;"
            " pass --node <node>"
        )
    return placements[0]


def _check_node(kubectl: Kubectl, node: str) -> None:
    proc = kubectl(["get", "node", node, "-o", "name"])
    if proc.returncode != 0:
        raise Fail(f"node {node}: {reason(proc)}")


def _hold_repos(kubectl: Kubectl) -> list[str] | None:
    proc = kubectl(["get", "configmap", HOLD_NAME, "-n", HOLD_NAMESPACE, "-o", "json"])
    body = _load_if_present(proc, "read rebuild hold")
    if body is None:
        return None
    text = ((body.get("data") or {}).get("repos")) or ""
    return [line.strip() for line in text.splitlines() if line.strip()]


def _resume(kubectl: Kubectl, namespace: str, pvc: str) -> None:
    _ok(
        kubectl(["annotate", "pvc", pvc, "-n", namespace, "backup-"]),
        f"resume {namespace}/{pvc}",
    )


def _delete_destination(kubectl: Kubectl, namespace: str, pvc: str) -> None:
    _ok(
        kubectl(
            [
                "delete",
                "replicationdestination",
                f"restore-{pvc}",
                "-n",
                namespace,
                "--wait=true",
                "--ignore-not-found=true",
            ]
        ),
        f"delete {namespace}/restore-{pvc}",
    )


def _snapshot_id(logs: str) -> str:
    found = _SNAPSHOT_ID.search(logs)
    if found is None:
        return "unknown"
    return found.group(1)


def mover_result(status: dict) -> str:
    """A VolSync object's latest mover result and the last line of its log, as VolSync keeps them."""
    latest = status.get("latestMoverStatus") or {}
    lines = [line.strip() for line in str(latest.get("logs") or "").splitlines() if line.strip()]
    result = str(latest.get("result") or "no mover result yet")
    return f"latest mover {result}: {lines[-1]}" if lines else f"latest mover {result}"


def volsync_status(body: dict | None) -> str:
    """A ReplicationSource's or ReplicationDestination's conditions and latest mover, printed before a wait gives up."""
    if body is None:
        return "it does not exist"
    status = body.get("status") or {}
    conditions = [f"{item.get('type')} {item.get('status')}: {item.get('message') or item.get('reason')}"
                  for item in status.get("conditions") or [] if isinstance(item, dict)]
    return "; ".join([*conditions, mover_result(status)])


def _mover_logs(kubectl: Kubectl, namespace: str, pvc: str) -> str:
    # VolSync 0.17 writes the filtered mover log here, then deletes the Job.
    name = f"restore-{pvc}"
    body = _load(
        kubectl(["get", "replicationdestination", name, "-n", namespace, "-o", "json"]),
        f"get {namespace}/{name}",
    )
    latest = (body.get("status") or {}).get("latestMoverStatus") or {}
    return latest.get("logs") or ""


def _restore_one(
    kubectl: Kubectl,
    namespace: str,
    pvc: str,
    created: str,
    *,
    placement: dict | None,
    as_of: str | None,
    resume: bool,
    accept_empty: bool,
    kubeconfig: Path,
    monotonic: Mono,
    sleep: Sleeper,
    now: Callable[[], float],
    pause_budget_s: float,
    restore_budget_s: float,
    held_back: list[tuple[str, str]] | None = None,
) -> None:
    """Restore one PVC; with held_back, its Flux Kustomizations stay suspended and join it, for the run to resume later."""
    state = _Quiesce()
    try:
        current = _pvc_body(kubectl, namespace, pvc)
        _quiesce(kubectl, namespace, pvc, current, state, held_back)
        _line(f"pause {namespace}/{pvc}")
        _ok(
            kubectl(["annotate", "pvc", pvc, "-n", namespace, "backup=paused", "--overwrite"]),
            f"annotate {namespace}/{pvc}",
        )
        state.paused = True
        unbound = not (current.get("spec") or {}).get("volumeName")
        if unbound and placement is None:
            raise Fail(f"{namespace}/{pvc}: was bound when selected and is unbound now")
        waiting: list[str | None] = [None]

        def paused() -> bool:
            waiting[0] = _not_paused(kubectl, namespace, pvc, unbound=unbound)
            return waiting[0] is None

        if not _wait(paused, budget_s=pause_budget_s, monotonic=monotonic, sleep=sleep):
            raise Fail(f"{namespace}/{pvc}: not ready to restore: {waiting[0]}")
        chosen_as_of = as_of if as_of is not None else restore_as_of(created)
        manual = f"restore-{int(now())}"
        name = f"restore-{pvc}"
        _line(f"restore {namespace}/{pvc} as-of {chosen_as_of}")
        body = yaml.safe_dump(
            destination_body(namespace, pvc, chosen_as_of, manual, placement if unbound else None),
            sort_keys=False,
        )
        # An interrupted apply may still have reached the API server.
        state.destination = True
        _ok(kubectl(["apply", "-f", "-"], input=body), f"apply {namespace}/{name}")
        if not _wait(
            lambda: _restored(kubectl, namespace, name, manual),
            budget_s=restore_budget_s,
            monotonic=monotonic,
            sleep=sleep,
        ):
            found = _load_if_present(
                kubectl(["get", "replicationdestination", name, "-n", namespace, "-o", "json"]),
                f"get replicationdestination {namespace}/{name}",
            )
            raise Fail(f"{namespace}/{pvc}: ReplicationDestination did not finish: {volsync_status(found)}")
        logs = _mover_logs(kubectl, namespace, pvc)
        if _NO_SNAPSHOT not in logs and _RESTORING.search(logs) is None:
            # An empty log is what VolSync stores when it cannot read the mover pod.
            raise Fail(f"{namespace}/{pvc}: mover log has no restore result")
        if _NO_SNAPSHOT in logs:
            # The mover exits 0 and still sets lastManualSync. That is not a restore.
            if not accept_empty:
                raise Fail(f"{namespace}/{pvc}: no eligible snapshots")
            _delete_destination(kubectl, namespace, pvc)
            state.destination = False
            if resume:
                _resume(kubectl, namespace, pvc)
                state.paused = False
            _hold_back(state, held_back)
            _unquiesce(kubectl, namespace, state)
            raise NoSnapshot(namespace, pvc)
        _delete_destination(kubectl, namespace, pvc)
        state.destination = False
        if not _wait(
            lambda: not volume_holders(kubectl, namespace, pvc),
            budget_s=pause_budget_s,
            monotonic=monotonic,
            sleep=sleep,
        ):
            raise Fail(f"{namespace}/{pvc}: mover pod still terminating")
        if resume:
            _resume(kubectl, namespace, pvc)
            state.paused = False
        _hold_back(state, held_back)
        _unquiesce(kubectl, namespace, state)
        _line(f"PASS restore {namespace}/{pvc} snapshot {_snapshot_id(logs)}")
    except NoSnapshot:
        raise
    except BaseException:
        _print_left(namespace, pvc, state, kubeconfig=kubeconfig)
        raise


def _hold_back(state: _Quiesce, held_back: list[tuple[str, str]] | None) -> None:
    if held_back is not None:
        held_back.extend(ref for ref in state.kustomizations if ref not in held_back)
        state.kustomizations.clear()


def _select(
    kubectl: Kubectl, in_namespace: str | None
) -> tuple[list[tuple[str, str, str]], set[tuple[str, str]], set[tuple[str, str]]]:
    args = ["get", "pvc", "-o", "json"]
    if in_namespace is None:
        args[2:2] = ["-A"]
    else:
        args[2:2] = ["-n", in_namespace]
    body = _load(kubectl(args), "list pvc")
    chosen: list[tuple[str, str, str]] = []
    present: set[tuple[str, str]] = set()
    unbound: set[tuple[str, str]] = set()
    for item in body.get("items") or []:
        meta = item.get("metadata") or {}
        namespace = meta.get("namespace")
        name = meta.get("name")
        if not namespace or not name:
            continue
        present.add((namespace, name))
        if not eligible(item):
            continue
        created = meta.get("creationTimestamp")
        if not created:
            raise Fail(f"{namespace}/{name}: no creationTimestamp")
        chosen.append((namespace, name, created))
        if not (item.get("spec") or {}).get("volumeName"):
            unbound.add((namespace, name))
    chosen.sort()
    return chosen, present, unbound


def _names(values: Sequence[str] | None) -> set[str]:
    found: set[str] = set()
    for value in values or []:
        for part in value.replace(",", " ").split():
            found.add(part)
    return found


def _validate_environment(kubectl: Kubectl, env: str) -> None:
    try:
        repository_values(instance_root(REPO_ROOT), env)
        validate_cluster(kubectl, env)
    except EnvError as exc:
        raise Fail(str(exc)) from exc


def _hold_body(hold: list[str]) -> str:
    return yaml.safe_dump(
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {"name": HOLD_NAME, "namespace": HOLD_NAMESPACE},
            "data": {"repos": "".join(f"{repo}\n" for repo in hold)},
        },
        sort_keys=False,
    )


def _restore_hold(
    kubectl: Kubectl,
    hold: list[str],
    done: list[tuple[str, str]],
) -> bool:
    ok = True
    for namespace, pvc in done:
        proc = kubectl(
            [
                "annotate",
                "pvc",
                pvc,
                "-n",
                namespace,
                "backup=paused",
                "--overwrite",
            ]
        )
        ok = proc.returncode == 0 and ok
    proc = kubectl(["apply", "-f", "-"], input=_hold_body(hold))
    return proc.returncode == 0 and ok


def _print_hold_recovery(
    hold: list[str],
    done: list[tuple[str, str]],
    *,
    kubeconfig: Path,
) -> None:
    command = kubectl_command(kubeconfig)
    for namespace, pvc in done:
        _line(
            f"{command} annotate pvc {pvc} -n {namespace}"
            " backup=paused --overwrite"
        )
    delimiter = "JARVIS_REBUILD_HOLD"
    _line(f"cat <<'{delimiter}' | {command} apply -f -")
    _line(_hold_body(hold).rstrip())
    _line(delimiter)


def _lift_hold(
    kubectl: Kubectl,
    hold: list[str],
    present: set[tuple[str, str]],
    done: list[tuple[str, str]],
    retired: set[str],
    *,
    kubeconfig: Path,
    monotonic: Mono,
    sleep: Sleeper,
    pause_budget_s: float,
) -> int:
    missing = [
        repo for repo in hold if parse_repo(repo) not in present and repo not in retired
    ]
    if missing:
        for repo in missing:
            _line(f"HOLD kept: no PVC for {repo}")
        _line("HOLD kept: backup=paused remains")
        raise Fail("rebuild hold kept")
    retired_count = 0
    for repo in hold:
        if repo in retired and parse_repo(repo) not in present:
            _line(f"HOLD retired {repo}")
            retired_count += 1
    # Deleting the hold does not re-run generate. Remove backup: paused after it is gone.
    _ok(
        kubectl(
            [
                "delete",
                "configmap",
                HOLD_NAME,
                "-n",
                HOLD_NAMESPACE,
                "--wait=true",
                "--ignore-not-found=true",
            ]
        ),
        "delete rebuild hold",
    )
    try:
        for namespace, pvc in done:
            _resume(kubectl, namespace, pvc)
        for namespace, pvc in done:
            if not _wait(
                lambda namespace=namespace, pvc=pvc: _source_unpaused(
                    kubectl, namespace, pvc
                ),
                budget_s=pause_budget_s,
                monotonic=monotonic,
                sleep=sleep,
            ):
                raise Fail(
                    f"{namespace}/{pvc}: source stayed paused after the hold was lifted"
                )
    except BaseException:
        try:
            restored = _restore_hold(kubectl, hold, done)
        except BaseException:
            restored = False
        if restored:
            _line("HOLD restored after lift failure; backup=paused remains")
        else:
            _line("RECOVERY required after hold lift failure:")
            _print_hold_recovery(hold, done, kubeconfig=kubeconfig)
        raise
    _line("HOLD lifted")
    return retired_count


def run(
    kubectl: Kubectl,
    *,
    env: str,
    in_namespace: str | None,
    all_pvcs: bool,
    as_of: str | None = None,
    retire: Sequence[str] | None = None,
    accept_empty: Sequence[str] | None = None,
    node: str | None = None,
    kubeconfig: Path,
    monotonic: Mono | None = None,
    sleep: Sleeper | None = None,
    now: Callable[[], float] | None = None,
    pause_budget_s: float = PAUSE_BUDGET_SECONDS,
    restore_budget_s: float = RESTORE_BUDGET_SECONDS,
) -> int:
    if all_pvcs == (in_namespace is not None):
        _line("pass --namespace <namespace> or --all")
        return 1
    clock = monotonic or time.monotonic
    pause = sleep or time.sleep
    stamp = now or time.time
    override = as_of or None
    restored: list[tuple[str, str]] = []
    accepted: list[tuple[str, str]] = []
    retired_count = 0
    try:
        if not env_name_ok(env):
            raise Fail(f"invalid ENV={env}")
        if node is not None and not _NODE_NAME.fullmatch(node):
            raise Fail(f"invalid node name: {node}")
        _validate_environment(kubectl, env)
        if override is not None:
            override = normalize_as_of(override)
        chosen, present, unbound = _select(kubectl, None if all_pvcs else in_namespace)
        hold = _hold_repos(kubectl)
        retired = _names(retire)
        accepted_names = _names(accept_empty)
        if not all_pvcs and (retired or accepted_names):
            raise Fail("--retire and --accept-empty are only valid with --all")
        chosen_names = {f"{namespace}/{pvc}" for namespace, pvc, _created in chosen}
        unknown_accepted = sorted(accepted_names - chosen_names)
        if unknown_accepted:
            raise Fail(f"accepted PVC is not selected: {unknown_accepted[0]}")
        invalid_retired = sorted(
            repo
            for repo in retired
            if hold is None
            or repo not in hold
            or parse_repo(repo) is None
            or parse_repo(repo) in present
        )
        if invalid_retired:
            raise Fail(f"retired repository is not missing from the hold: {invalid_retired[0]}")
        if not chosen and all_pvcs and hold is None:
            # A fresh env has no volumes yet; that is a finished restore, not a failure.
            _line("nothing to restore: no rebuild hold and no PVC")
            return 0
        if not chosen and (hold is None or not all_pvcs):
            raise Fail("no PVC to restore")
        if node is not None:
            _check_node(kubectl, node)
        # An unbound claim whose mover cannot be placed stops the run before the first change.
        placements = {
            (namespace, pvc): mover_placement(kubectl, namespace, pvc, node)
            for namespace, pvc, _created in chosen
            if (namespace, pvc) in unbound
        }
        if node is not None and not placements:
            _line(f"node {node}: no PVC needed it")
        done: list[tuple[str, str]] = []
        # Flux applies a claim again once its Kustomization resumes, and Kyverno then pauses the claim's source while the
        # hold or the claim's pause is there. So under a hold that this run lifts, each Kustomization resumes after the lift,
        # or once the run stops short of it.
        held_back: list[tuple[str, str]] = []
        try:
            for namespace, pvc, created in chosen:
                try:
                    _restore_one(
                        kubectl,
                        namespace,
                        pvc,
                        created,
                        placement=placements.get((namespace, pvc)),
                        as_of=override,
                        resume=hold is None,
                        accept_empty=f"{namespace}/{pvc}" in accepted_names,
                        kubeconfig=kubeconfig,
                        monotonic=clock,
                        sleep=pause,
                        now=stamp,
                        pause_budget_s=pause_budget_s,
                        restore_budget_s=restore_budget_s,
                        held_back=held_back if all_pvcs and hold is not None else None,
                    )
                except NoSnapshot:
                    accepted.append((namespace, pvc))
                    _line(f"ACCEPT empty {namespace}/{pvc}")
                else:
                    restored.append((namespace, pvc))
                done.append((namespace, pvc))
            if hold is not None and not all_pvcs:
                _line("HOLD still set; backup=paused remains until jarvis restore --all lifts it")
            if all_pvcs and hold is not None:
                retired_count = _lift_hold(
                    kubectl,
                    hold,
                    present,
                    done,
                    retired,
                    kubeconfig=kubeconfig,
                    monotonic=clock,
                    sleep=pause,
                    pause_budget_s=pause_budget_s,
                )
        finally:
            resumed = _resume_kustomizations(kubectl, held_back, kubeconfig=kubeconfig)
        if not resumed:
            raise Fail("a Flux Kustomization the restore suspended did not resume")
    except Fail as exc:
        _line(
            f"SUMMARY restored={len(restored)} accepted={len(accepted)}"
            f" retired={retired_count}"
        )
        _line(f"FAIL {exc.message}")
        return 1
    _line(
        f"SUMMARY restored={len(restored)} accepted={len(accepted)}"
        f" retired={retired_count}"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="jarvis restore", description=__doc__)
    parser.add_argument("--env", required=True, help=argparse.SUPPRESS)
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--namespace", help="Namespace whose PVCs to restore")
    which.add_argument("--all", action="store_true", help="Restore every enrolled PVC")
    parser.add_argument(
        "--as-of",
        help="RFC3339 restoreAsOf for every selected PVC (default: creation time minus 1s)",
    )
    parser.add_argument(
        "--retire",
        action="append",
        default=[],
        help="Hold repo id with no PVC that the owner retired (repeat, or comma-separate)",
    )
    parser.add_argument(
        "--accept-empty",
        action="append",
        default=[],
        help="PVC namespace/name explicitly accepted as empty (repeat, or comma-separate)",
    )
    parser.add_argument(
        "--node",
        help="Node for every unbound PVC this run binds (default: where its workload runs)",
    )
    args = parser.parse_args(argv)
    kubeconfig = kubeconfig_for(args.env)
    if not kubeconfig.is_file():
        _line(f"FAIL kubeconfig does not exist: {kubeconfig}")
        return 1

    def kubectl(args_: Sequence[str], input: str | None = None) -> CompletedProcess[str]:
        return _kubectl(args_, input=input, kubeconfig=kubeconfig)

    return run(
        kubectl,
        env=args.env,
        in_namespace=args.namespace or None,
        all_pvcs=args.all,
        as_of=args.as_of,
        retire=args.retire,
        accept_empty=args.accept_empty,
        node=args.node or None,
        kubeconfig=kubeconfig,
    )


if __name__ == "__main__":
    sys.exit(main())
