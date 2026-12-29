"""Restore volumes from their backups, each with a one-shot VolSync ReplicationDestination.

A namespace's restore stops every workload that mounts a claim it restores, restores the claims in turn, and starts the
workloads last. Its plan is a record in the cluster, so a restore that stopped partway is finished by running it again.
"""

from __future__ import annotations

import argparse
import copy
import json
import re
import socket
import sys
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from subprocess import CompletedProcess

from jarvis.backups.volsync import (
    HOLD_NAME,
    HOLD_NAMESPACE,
    LIST_RECORDS,
    RECORD_FORMAT,
    RECORD_LABEL,
    RECORD_NAMESPACE,
    eligible,
    movers_own,
    other_format,
    record_name,
    record_origin,
    volsync_status,
)
from jarvis.env.runtime import (
    EnvError,
    Kubectl,
    Misused,
    Refused,
    instance_root,
    kubeconfig_for,
    kubectl_command,
    not_found,
    reason,
    repository_values,
    validate_cluster,
)
from jarvis.env.runtime import (
    kubectl as run_kubectl,
)
from jarvis.paths import PRODUCT_ROOT

REPO_ROOT = PRODUCT_ROOT

PAUSE_BUDGET_SECONDS = 120
RESTORE_BUDGET_SECONDS = 30 * 60
_POLL_SECONDS = 5.0
# VolSync's own lines (its mover-restic/entry.sh): the mover also exits 0 when nothing matched restoreAsOf.
_NO_SNAPSHOT = "No eligible snapshots found"
_COMPLETED = "Restic completed in"
_DONE_PHASES = {"Succeeded", "Failed"}
_NODE_NAME = re.compile(r"[a-z0-9]([-a-z0-9.]{0,251}[a-z0-9])?")
# Kyverno's label on what a GeneratingPolicy made, naming its trigger: here the claim's uid.
_TRIGGER_UID = "generate.kyverno.io/trigger-uid"
# kustomize-controller drops the fields a kubectl-named manager set and Git lacks at its next reconcile, 10 minutes away at
# most: a suspend, a pause and a claim made again hold only under this name. What resumes them keeps kubectl's.
FIELD_MANAGER = "jarvis-restore"
_OLD_VOLUME = re.compile(r"(pv|volume)\.(beta\.)?kubernetes\.io/")
# The labels each Flux controller puts on what it applies, by the kind that applied it.
_FLUX = {"kustomization": "kustomize.toolkit.fluxcd.io", "helmrelease": "helm.toolkit.fluxcd.io"}
_WORKLOADS = {"deployment": "apps_Deployment", "statefulset": "apps_StatefulSet", "cronjob": "batch_CronJob"}
MOVER_RESOURCES = {"requests": {"cpu": "50m", "memory": "256Mi"}, "limits": {"cpu": "1", "memory": "256Mi"}}
# What a mover takes of a placement.
_MOVER = {"affinity": "moverAffinity", "tolerations": "moverTolerations"}
_SNAPSHOTS_POD = "jarvis-restore-snapshots"
_BACKUP_NAMESPACE = "platform-backups"
_MADE_AGAIN = "made again, empty"
# What a claim holds where no mover has written to it.
_UNWRITTEN = ("untouched", _MADE_AGAIN)
# VolSync takes a mover's tolerations from a running app's pod, and restore has stopped it: the taint of a node only GPU apps use.
_TOLERATIONS = [{"key": "node-role.jarvis.io/dedicated", "operator": "Exists", "effect": "NoSchedule"}]
# Run in restic-check's pod, which can open every repository.
_LIST_SNAPSHOTS = """
set -eu
for repo in "$@"; do
  run= key= found='[]'
  case "$repo" in
    $OWN_PASSWORD_REPOSITORIES)
      run="env -u RESTIC_PASSWORD"
      key="--password-file /credentials/$(dirname "$repo" | cut -c4-)/RESTIC_PASSWORD"
      ;;
  esac
  if [ -e "/repositories/$repo/config" ]; then
    found="$($run restic --repo "/repositories/$repo" --no-lock snapshots --json $key)" || { echo "FAIL $repo"; exit 1; }
  fi
  printf '%s %s\\n' "$repo" "$found"
done
""".strip()

Mono = Callable[[], float]
Sleeper = Callable[[float], None]


class Fail(EnvError):
    """Why a restore ends; again says that running it again finishes it, where the message doesn't say what to do."""

    def __init__(self, message: str, *, again: bool = True) -> None:
        super().__init__(message)
        self.message = message
        self.again = again


class Unread(Fail):
    """A read that failed: not yet, while waiting."""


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
    if proc.returncode != 0:
        raise Unread(f"{what}: {reason(proc)}")
    try:
        body = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise Unread(f"{what}: invalid kubectl JSON") from exc
    if not isinstance(body, dict):
        raise Unread(f"{what}: invalid kubectl JSON")
    return body


def _get(kubectl: Kubectl, kind: str, name: str, namespace: str = "") -> dict | None:
    proc = kubectl(["get", kind, name, *(["-n", namespace] if namespace else []), "-o", "json"])
    return None if not_found(proc) else _load(proc, f"get {kind} {namespace}/{name}" if namespace else f"get {kind} {name}")


def _items(kubectl: Kubectl, kind: str, namespace: str | None) -> list[dict]:
    scope = ["-A"] if namespace is None else ["-n", namespace]
    return list(_load(kubectl(["get", kind, *scope, "-o", "json"]), f"list {kind}").get("items") or [])


def _key(obj: dict) -> tuple[str, str]:
    return str(obj["metadata"]["namespace"]), str(obj["metadata"]["name"])


def restore_as_of(created: str) -> str:
    stamp = datetime.fromisoformat(created.replace("Z", "+00:00"))
    earlier = stamp - timedelta(seconds=1)
    return earlier.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_as_of(value: str) -> str:
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise Misused(f"--as-of must be RFC3339: {value}") from exc
    if stamp.tzinfo is None:
        raise Misused(f"--as-of must include a timezone: {value}")
    return stamp.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def cache_class(kubectl: Kubectl, claim: dict) -> str | None:
    """The class for a mover's cache: the claim's, as the default one may not reach its node, unless its volume was made by hand."""
    name, volume = claim["spec"].get("storageClassName"), claim["spec"].get("volumeName")
    if not name:
        return None
    # A class that made no volume for this claim may make none for its cache, and the mover would wait for it.
    if volume:
        annotations = ((_get(kubectl, "pv", volume) or {}).get("metadata") or {}).get("annotations") or {}
        return name if "pv.kubernetes.io/provisioned-by" in annotations else None
    provisioner = (_get(kubectl, "storageclass", name) or {}).get("provisioner")
    return name if provisioner and provisioner != "kubernetes.io/no-provisioner" else None


def destination_body(namespace: str, pvc: str, as_of: str, manual: str, *, cache: str | None = None, placement: dict | None = None) -> dict:
    """The one-shot restore of a claim; for an unbound one, placement puts its mover where the volume belongs."""
    placed = {"tolerations": _TOLERATIONS} if placement is None else placement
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
                "moverResources": MOVER_RESOURCES,
                **({"cacheStorageClassName": cache} if cache else {}),
                **{key: placed[field] for field, key in _MOVER.items() if placed.get(field)},
            },
        },
    }  # fmt: skip


def parse_repo(repo: str) -> tuple[str, str] | None:
    if "/" not in repo:
        return None
    left, right = repo.split("/", 1)
    if not left.startswith("ns-") or not right.startswith("pvc-"):
        return None
    return left.removeprefix("ns-"), right.removeprefix("pvc-")


def _controlled_by(obj: dict, kind: str, name: str) -> bool:
    return any(ref.get("controller") and ref.get("kind") == kind and ref.get("name") == name
               for ref in (obj.get("metadata") or {}).get("ownerReferences") or [])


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


def volume_holders(kubectl: Kubectl, namespace: str, pvc: str, *, but: Sequence[str] = ()) -> list[str]:
    """The pods that hold a claim, but for those of the Jobs named."""
    return [
        str((pod.get("metadata") or {}).get("name") or "")
        for pod in _items(kubectl, "pods", namespace)
        if _pod_mounts(pod, pvc) and _pod_blocks_volume(pod) and not any(_controlled_by(pod, "Job", job) for job in but)
    ]


def _pod_template(obj: dict, kind: str) -> dict:
    spec = obj.get("spec") or {}
    if kind == "cronjob":
        spec = (spec.get("jobTemplate") or {}).get("spec") or {}
    return (spec.get("template") or {}).get("spec") or {}


def _owns(obj: dict, kind: str, pvc: str) -> bool:
    """Whether a workload's pods mount a claim, one its StatefulSet's claim template made included."""
    if _pod_mounts({"spec": _pod_template(obj, kind)}, pvc):
        return True
    return kind == "statefulset" and _made_claim(obj, pvc)


def _made_claim(sts: dict, pvc: str) -> bool:
    sts_name = (sts.get("metadata") or {}).get("name") or ""
    for claim in (sts.get("spec") or {}).get("volumeClaimTemplates") or []:
        prefix = f"{(claim.get('metadata') or {}).get('name') or ''}-{sts_name}-"
        if pvc.startswith(prefix) and pvc[len(prefix) :].isdigit():
            return True
    return False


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
    placements = [_workload_placement(_pod_template(obj, kind))
                  for kind in _WORKLOADS for obj in _items(kubectl, kind, namespace) if _owns(obj, kind, pvc)]  # fmt: skip
    if not placements:
        raise Refused(
            f"{namespace}/{pvc}: unbound and no Deployment, StatefulSet or CronJob mounts it;"
            " pass --node <node> to choose the node its volume lives on"
        )
    if any(placement != placements[0] for placement in placements[1:]):
        raise Refused(
            f"{namespace}/{pvc}: the workloads that mount it ask for different placement;"
            " pass --node <node>"
        )
    return placements[0]


def _check_node(kubectl: Kubectl, node: str) -> None:
    proc = kubectl(["get", "node", node, "-o", "name"])
    if proc.returncode != 0:
        raise (Misused if not_found(proc) else Fail)(f"node {node}: {reason(proc)}")


def _matches(term: dict, name: str, labels: dict) -> bool:
    """Whether a node meets a nodeSelectorTerm; an operator not read here counts as met, so its volume is left alone."""
    def met(rule: dict, value: str | None) -> bool:
        values = rule.get("values") or []
        return {"In": value in values, "NotIn": value not in values, "Exists": value is not None,
                "DoesNotExist": value is None}.get(str(rule.get("operator")), True)  # fmt: skip

    return (all(met(rule, labels.get(rule.get("key"))) for rule in term.get("matchExpressions") or [])
            and all(met(rule, name) for rule in term.get("matchFields") or []))


def stranded(kubectl: Kubectl, claims: list[dict]) -> dict[tuple[str, str], str]:
    """Each bound claim whose volume's own node rule no node meets, with that rule."""
    bound = [claim for claim in claims if (claim.get("spec") or {}).get("volumeName")]
    if not bound:
        return {}
    nodes = {str(node["metadata"]["name"]): node["metadata"].get("labels") or {}
             for node in _load(kubectl(["get", "nodes", "-o", "json"]), "list nodes").get("items") or []}  # fmt: skip
    volumes = {pv["metadata"]["name"]: pv for pv in _load(kubectl(["get", "pv", "-o", "json"]), "list pv").get("items") or []}
    found = {}
    for claim in bound:
        spec = (volumes.get(claim["spec"]["volumeName"]) or {}).get("spec") or {}
        terms = ((spec.get("nodeAffinity") or {}).get("required") or {}).get("nodeSelectorTerms") or []
        rules = [[*(term.get("matchExpressions") or []), *(term.get("matchFields") or [])] for term in terms]
        named = {value for term in rules for rule in term for value in rule.get("values") or []}
        # A node one of its values names is still there: a storage driver labels a node only once it registers.
        if terms and not named & set(nodes) and not any(_matches(term, *node) for term in terms for node in nodes.items()):
            found[_key(claim)] = " or ".join(
                " and ".join(f"{rule.get('key')} {rule.get('operator')} {','.join(rule.get('values') or [])}".strip() for rule in term)
                for term in rules)
    return found


def _claim_again(claim: dict) -> dict:
    """The claim from its own spec, unbound: no volume, status, finalizers, owners, server fields or old volume's annotations."""
    meta = claim.get("metadata") or {}
    kept = {key: meta[key] for key in ("name", "namespace", "labels") if meta.get(key)}
    annotations = {key: value for key, value in (meta.get("annotations") or {}).items() if not _OLD_VOLUME.match(key)}
    if annotations:
        kept["annotations"] = annotations
    spec = {key: value for key, value in (claim.get("spec") or {}).items() if key != "volumeName"}
    return {"apiVersion": "v1", "kind": "PersistentVolumeClaim", "metadata": kept, "spec": spec}


def _hold_repos(kubectl: Kubectl) -> list[str] | None:
    body = _get(kubectl, "configmap", HOLD_NAME, HOLD_NAMESPACE)
    if body is None:
        return None
    text = ((body.get("data") or {}).get("repos")) or ""
    return [line.strip() for line in text.splitlines() if line.strip()]


def _names(values: Sequence[str] | None) -> set[str]:
    found: set[str] = set()
    for value in values or []:
        for part in value.replace(",", " ").split():
            found.add(part)
    return found


def _made_for(source: dict, claim: dict) -> bool:
    """Whether Kyverno made a source for this claim, not for one before it of the same name."""
    return (source["metadata"].get("labels") or {}).get(_TRIGGER_UID) == claim["metadata"]["uid"]


def _annotation(claim: dict) -> str | None:
    return ((claim.get("metadata") or {}).get("annotations") or {}).get("backup")


def _newest(taken: Sequence[datetime]) -> str:
    return f"{max(taken).astimezone(UTC):%Y-%m-%dT%H:%M:%SZ}"


def _no_snapshot(namespace: str, name: str, as_of: str, state: str, taken: Sequence[datetime] = ()) -> str:
    newest = f" (its newest is of {_newest(taken)})" if taken else ""
    again = f"run it again with --namespace {namespace} --as-of <time>, or with"
    if state in _UNWRITTEN:
        return (f"{namespace}/{name} has no snapshot as of {as_of}{newest}, so nothing was written to it: {again} --accept-empty {namespace}/{name}"
                " to go on with it as it is.")
    return (f"{namespace}/{name} is {state} by a stopped run, and has no snapshot as of {as_of}{newest}: {again} --namespace {namespace} --give-up"
            " to end its restore as it is.")


def _logs(destination: dict | None) -> str:
    # VolSync 0.17 writes the filtered mover log here, then deletes the Job.
    return (((destination or {}).get("status") or {}).get("latestMoverStatus") or {}).get("logs") or ""


def _finished(destination: dict | None, manual: str) -> bool:
    status = (destination or {}).get("status") or {}
    return status.get("lastManualSync") == manual and (status.get("latestMoverStatus") or {}).get("result") == "Successful"


def _result(destination: dict | None) -> str:
    """The log of a destination that has finished and says what it did, or ""."""
    logs = _logs(destination)
    said = _NO_SNAPSHOT in logs or _COMPLETED in logs
    return logs if destination and said and _finished(destination, destination["spec"]["trigger"]["manual"]) else ""


@dataclass
class _Record:
    """A namespace's restore as its ConfigMap keeps it: each claim whole with how far it got, and what the restore stops."""

    namespace: str
    claims: dict[str, dict] = field(default_factory=dict)
    node: str | None = None
    # What restore --all began, and the repositories it was told to retire.
    every: bool = False
    given_up: bool = False
    retired: list[str] = field(default_factory=list)
    # "deployment/<name>" and "statefulset/<name>" with their replicas, CronJobs, and [kind, namespace, name] of each Flux object.
    replicas: dict[str, int] = field(default_factory=dict)
    cronjobs: list[str] = field(default_factory=list)
    flux: list[list[str]] = field(default_factory=list)
    # The ConfigMap's own, once it is there.
    meta: dict = field(default_factory=dict)
    origin: str = ""

    @classmethod
    def read(cls, body: dict) -> _Record:
        meta, data = body["metadata"], body.get("data") or {}
        namespace = str((meta.get("labels") or {}).get(RECORD_LABEL))
        if other := other_format(body):
            raise Refused(f"{namespace}: a restore stopped partway: {other}")
        return cls(namespace, meta=meta, origin=record_origin(body), **json.loads(data["plan"]))

    def plan(self) -> str:
        return json.dumps({key: getattr(self, key) for key in ("claims", "node", "every", "given_up", "retired", "replicas", "cronjobs", "flux")})

    def todo(self) -> list[str]:
        return [name for name, entry in sorted(self.claims.items()) if not entry["done"]]

    def started(self) -> bool:
        """Whether the app may have run on every claim since its restore."""
        return all(entry["started"] for entry in self.claims.values())

    def as_of(self, name: str) -> str:
        """A claim whose node is gone has none of its own: every backup before the record is good."""
        return self.claims[name]["asOf"] or self.meta["creationTimestamp"]


@dataclass
class _Restore:
    """One run: the records it owns, and the namespace it is at."""

    kubectl: Kubectl
    every: bool
    kubeconfig: Path
    monotonic: Mono
    sleep: Sleeper
    started: str
    pause_budget_s: float
    restore_budget_s: float
    core: str = ""
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    records: dict[str, _Record] = field(default_factory=dict)
    # Where each unbound claim's mover goes, and the rule no node meets of each claim to make again.
    placements: dict[tuple[str, str], dict] = field(default_factory=dict)
    gone: dict[tuple[str, str], str] = field(default_factory=dict)
    hold: list[str] | None = None
    at: str = ""
    restored: int = 0
    accepted: int = 0
    retired: int = 0

    # Reading and changing the cluster.

    def _wait(self, left: Callable[[], str], budget_s: float) -> str:
        """Poll until nothing is left to wait on, or say what still is once the budget ends. A read that fails is not yet."""
        deadline = self.monotonic() + budget_s
        while True:
            try:
                waiting = left()
            except Unread as exc:
                waiting = exc.message
            if not waiting or self.monotonic() >= deadline:
                return waiting
            self.sleep(min(_POLL_SECONDS, max(0.0, deadline - self.monotonic())))

    def _find(self) -> dict[str, dict]:
        """The records there are, by namespace."""
        body = _load(self.kubectl(LIST_RECORDS), "list restore records")
        return {str(item["metadata"]["labels"][RECORD_LABEL]): item for item in body.get("items") or []}

    def say_unfinished(self) -> None:
        """The one line of a stop, where a record of this run is still there for the same command to finish."""
        try:
            left = bool(self.at) and any(item["data"].get("run") == self.id for item in self._find().values())
        except Fail:
            left = True
        if left:
            _line(f"{self.at}: this restore stopped partway; run it again to finish, and it starts the app last.")

    def _took_over(self, namespace: str) -> Fail:
        return Fail(f"{namespace}: another restore took over, so this one changes nothing more")

    def _own(self) -> None:
        """Whoever took a record last owns it: a run that lost one of its records ends."""
        found = self._find()
        for namespace in self.records:
            if namespace not in found:
                raise Fail(f"{namespace}: this restore's record is gone, with its namespace or as another run finished it, so this one"
                           " changes nothing more")
            if found[namespace]["data"].get("run") != self.id:
                raise self._took_over(namespace)

    def _change(self, args: list[str], what: str, *, input: str | None = None, gone: str = "") -> CompletedProcess[str] | None:
        """One change to the cluster, made only while this run still owns each of its records; None once what gone names is no more."""
        self._own()
        proc = self.kubectl(args, input=input)
        if gone and not_found(proc):
            _line(f"{gone} is gone since, so it is left out")
            return None
        _ok(proc, what)
        return proc

    def _pause(self, namespace: str, name: str) -> None:
        self._change(["annotate", "pvc", name, "-n", namespace, "backup=paused", "--overwrite", f"--field-manager={FIELD_MANAGER}"],
                     f"pause {namespace}/{name}")

    def _suspend(self, kind: str, namespace: str, name: str, state: bool) -> CompletedProcess[str] | None:
        """Suspend or resume a CronJob, Kustomization or HelmRelease; None if it is gone."""
        manager = [f"--field-manager={FIELD_MANAGER}"] if state else []
        return self._change(["patch", kind, name, "-n", namespace, "--type", "merge", "-p", json.dumps({"spec": {"suspend": state}}), *manager],
                            f"{'suspend' if state else 'resume'} {kind} {namespace}/{name}", gone=f"{kind} {namespace}/{name}")

    def _scale(self, namespace: str, workload: str, replicas: int) -> CompletedProcess[str] | None:
        kind, _, name = workload.partition("/")
        return self._change(["scale", kind, name, "-n", namespace, f"--replicas={replicas}"], f"scale {kind} {namespace}/{name}",
                            gone=f"{kind} {namespace}/{name}")

    def _save(self, record: _Record) -> None:
        """Write a record at the version this run last saw: whoever wrote it since owns it."""
        meta: dict = {"name": record_name(record.namespace), "namespace": RECORD_NAMESPACE, "labels": {RECORD_LABEL: record.namespace}}
        if record.meta:
            meta |= {"resourceVersion": record.meta["resourceVersion"], "ownerReferences": record.meta["ownerReferences"]}
        else:
            namespace = _load(self.kubectl(["get", "namespace", record.namespace, "-o", "json"]), f"get namespace {record.namespace}")
            # Kubernetes deletes the record with the namespace.
            meta["ownerReferences"] = [{"apiVersion": "v1", "kind": "Namespace", "name": record.namespace, "uid": namespace["metadata"]["uid"]}]
        command = "--all" if record.every or self.hold is not None else f"--namespace {record.namespace}"
        data = {"format": RECORD_FORMAT, "core": self.core, "run": self.id, "started": self.started, "host": socket.gethostname(),
                "command": command, "plan": record.plan()}  # fmt: skip
        self.at = record.namespace
        proc = self.kubectl(["replace" if record.meta else "create", "-o", "json", "-f", "-"],
                            input=json.dumps({"apiVersion": "v1", "kind": "ConfigMap", "metadata": meta, "data": data}))  # fmt: skip
        if proc.returncode and (not_found(proc) or "(Conflict)" in proc.stderr or "(AlreadyExists)" in proc.stderr):
            raise self._took_over(record.namespace)
        record.meta = _load(proc, f"write the record of {record.namespace}")["metadata"]
        self.records[record.namespace] = record

    def _take(self, record: _Record) -> None:
        """Own a record from here on: the last run to take one does."""
        if record.meta:
            rest = ("" if record.todo() else ": it was given up, so this run only ends it" if record.given_up
                    else ": every claim is back, so this run only finishes it")  # fmt: skip
            _line(f"{record.namespace}: going on with the restore that {record.origin}{rest}")
        self._save(record)

    def _delete_record(self, record: _Record) -> None:
        self.at = record.namespace
        self._change(["delete", "configmap", record_name(record.namespace), "-n", RECORD_NAMESPACE, "--wait=true", "--ignore-not-found=true"],
                     f"delete the record of {record.namespace}")
        del self.records[record.namespace]

    # The plan, before any change.

    def _note_workloads(self, record: _Record) -> None:
        """Add to the record whatever mounts a claim not yet done, and what applies it."""
        namespace, todo = record.namespace, record.todo()
        applied = [(claim, f"{namespace}_{claim['metadata']['name']}__PersistentVolumeClaim") for claim in _items(self.kubectl, "pvc", namespace)
                   if claim["metadata"]["name"] in todo]  # fmt: skip
        for kind, group in _WORKLOADS.items():
            for obj in _items(self.kubectl, kind, namespace):
                name, spec = obj["metadata"]["name"], obj.get("spec") or {}
                if not any(_owns(obj, kind, claim) for claim in todo):
                    continue
                applied.append((obj, f"{namespace}_{name}_{group}"))
                if kind != "cronjob" and spec.get("replicas") != 0:
                    record.replicas[f"{kind}/{name}"] = spec.get("replicas", 1)
                elif kind == "cronjob" and spec.get("suspend") is not True and name not in record.cronjobs:
                    record.cronjobs.append(name)
        for obj, entry in applied:
            labels = obj["metadata"].get("labels") or {}
            for kind, prefix in _FLUX.items():
                ref = [kind, labels.get(f"{prefix}/namespace"), labels.get(f"{prefix}/name")]
                if None in ref or ref in record.flux:
                    continue
                owner = _get(self.kubectl, kind, ref[2], ref[1])
                if owner is None or owner["spec"].get("suspend") is True:
                    continue
                inventory = [item.get("id") for item in ((owner.get("status") or {}).get("inventory") or {}).get("entries") or []]
                # An app's own manifest can carry any label: only what applies the object is suspended.
                if not inventory or entry in inventory:
                    record.flux.append(ref)

    def _check_workloads(self, record: _Record) -> None:
        """Refuse where stopping the workloads wouldn't stop every writer, or would delete a claim."""
        namespace, todo = record.namespace, record.todo()
        for job in _items(self.kubectl, "jobs", namespace):
            ended = any(item.get("type") in ("Complete", "Failed") and item.get("status") == "True"
                        for item in (job.get("status") or {}).get("conditions") or [])
            volsync = any(ref.get("kind") in ("ReplicationSource", "ReplicationDestination")
                          for ref in job["metadata"].get("ownerReferences") or [])  # fmt: skip
            for claim in () if ended or volsync else todo:
                if _owns(job, "job", claim):
                    raise Refused(f"{namespace}/{claim}: Job {job['metadata']['name']} mounts it and hasn't finished: wait for it, or delete it")
        for sts in _items(self.kubectl, "statefulset", namespace):
            policy = (sts.get("spec") or {}).get("persistentVolumeClaimRetentionPolicy") or {}
            for claim in todo if policy.get("whenScaled") == "Delete" else ():
                if _made_claim(sts, claim):
                    raise Refused(f"{namespace}/{claim}: StatefulSet {sts['metadata']['name']} would delete it as restore scales the set down:"
                                  " set its persistentVolumeClaimRetentionPolicy.whenScaled to Retain first")

    def _unenrolled(self, record: _Record) -> str:
        """Why a claim's own backups can't be paused and resumed: it is being deleted, or Kyverno hasn't made its Secret or, once bound, its source."""
        namespace, older = record.namespace, []
        for name in record.todo():
            claim = _get(self.kubectl, "pvc", name, namespace) if record.claims[name]["backedUp"] else None
            if claim is None:
                continue
            if claim["metadata"].get("deletionTimestamp"):
                return f"{namespace}/{name} is being deleted: run this again once it has gone"
            source = _get(self.kubectl, "replicationsource", name, namespace) if claim["spec"].get("volumeName") else None
            lacks = ""
            if _get(self.kubectl, "secret", f"restic-{name}", namespace) is None:
                lacks = f"Secret restic-{name}"
            elif claim["spec"].get("volumeName") and source is None:
                lacks = "ReplicationSource"
            if lacks:
                return (f"{namespace}/{name}: no {lacks}: Kyverno makes it once the claim changes: run {kubectl_command(self.kubeconfig)}"
                        f" annotate pvc {name} -n {namespace} touched=$(date +%s) --overwrite, then this again; or set backup=none on a claim"
                        " core doesn't back up")
            if source and not _made_for(source, claim):
                older.append(name)
        # No pause reaches it.
        return f"{', '.join(f'{namespace}/{name}' for name in older)}: its ReplicationSource is an old claim's. {self._renew(namespace, older)}" if older else ""

    def _renew(self, namespace: str, names: list[str]) -> str:
        """The steps that give claims their own source and Secret in place of an old claim's."""
        # Kyverno's background controller puts back what it made for an old claim, and makes nothing over it for a new one: its
        # pod goes first, and kubectl waits until it has.
        command = kubectl_command(self.kubeconfig)
        return (f"Run {command} delete pod -n kyverno -l app.kubernetes.io/component=background-controller;"
                f" {command} delete {' '.join(f'replicationsource/{name} secret/restic-{name}' for name in names)} -n {namespace};"
                f" {command} annotate pvc {' '.join(names)} -n {namespace} touched=$(date +%s) --overwrite; then this restore again")

    def _snapshots(self, repositories: list[str]) -> dict[str, list[datetime]]:
        """When each repository's snapshots were taken, read in one short pod shaped as restic-check's."""
        cronjob = _load(self.kubectl(["get", "cronjob", "restic-check", "-n", _BACKUP_NAMESPACE, "-o", "json"]), "read CronJob restic-check")
        spec = {**cronjob["spec"]["jobTemplate"]["spec"]["template"]["spec"], "restartPolicy": "Never", "activeDeadlineSeconds": 600}
        spec["containers"] = [{**spec["containers"][0], "command": ["/bin/sh", "-c", _LIST_SNAPSHOTS, "snapshots", *repositories]}]
        pod = {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": _SNAPSHOTS_POD, "namespace": _BACKUP_NAMESPACE}, "spec": spec}
        delete = ["delete", "pod", _SNAPSHOTS_POD, "-n", _BACKUP_NAMESPACE, "--wait=true", "--ignore-not-found=true"]
        _ok(self.kubectl(delete), f"delete pod {_SNAPSHOTS_POD}")
        phase = [""]

        def running() -> str:
            phase[0] = ((_get(self.kubectl, "pod", _SNAPSHOTS_POD, _BACKUP_NAMESPACE) or {}).get("status") or {}).get("phase") or "Pending"
            return "" if phase[0] in _DONE_PHASES else f"pod {_BACKUP_NAMESPACE}/{_SNAPSHOTS_POD} is {phase[0]}"

        try:
            _ok(self.kubectl(["create", "-f", "-"], input=json.dumps(pod)), f"create pod {_SNAPSHOTS_POD}")
            waiting = self._wait(running, self.pause_budget_s)
            logs = self.kubectl(["logs", _SNAPSHOTS_POD, "-n", _BACKUP_NAMESPACE]) if not waiting else None
        finally:
            self.kubectl(delete)
        if logs is None:
            raise Fail(f"list snapshots: {waiting}")
        _ok(logs, "list snapshots")
        if phase[0] == "Failed":
            lines = logs.stdout.strip().splitlines()
            shut = "".join(f"{line.removeprefix('FAIL ')} does not open: " for line in lines if line.startswith("FAIL "))
            raise Fail(f"list snapshots: {shut}{([line for line in lines if not line.startswith('FAIL ')] or ['the pod failed'])[-1]}")
        found = {}
        for repository, _, taken in (line.partition(" ") for line in logs.stdout.splitlines()):
            if repository in repositories:
                # As VolSync's mover picks: a snapshot of /data, to the second.
                found[repository] = [datetime.fromisoformat(item["time"]).replace(microsecond=0)
                                     for item in json.loads(taken) if "/data" in item.get("paths", [])]  # fmt: skip
        if unread := sorted(set(repositories) - set(found)):
            raise Fail(f"list snapshots: no answer for {', '.join(unread)}")
        return found

    def _check_snapshots(self, records: dict[str, _Record], fresh: dict[tuple[str, str], bool], unclaimed: list[str], *, chosen: bool) -> None:
        """Refuse before any app stops where a claim has no snapshot as of its time, or has newer ones than a time not chosen; or pass it by where fresh says so."""
        accepted = {(where, name) for where, name in fresh
                    if (entry := records[where].claims[name])["acceptEmpty"] and entry["state"] in _UNWRITTEN}  # fmt: skip
        asked = {f"ns-{where}/pvc-{name}": (where, name) for where, name in sorted(fresh) if not (chosen and (where, name) in accepted)}
        taken = self._snapshots(list(asked)) if asked else {}
        none, written, newer = {}, [], []
        for repository, key in asked.items():
            namespace, name = key
            entry = records[namespace].claims[name]
            older = [stamp for stamp in taken[repository] if entry["asOf"] is None or stamp <= datetime.fromisoformat(entry["asOf"])]
            since = [stamp for stamp in taken[repository] if stamp not in older]
            if older and since and not chosen:
                # A claim made again (by a rebuild, --node or a move) and backed up since: its data is newer than its default time.
                if fresh[key]:
                    entry["done"] = True
                    _line(f"{namespace}/{name} came since that restore began, and has newer backups than the claim: left as it is")
                else:
                    newer.append(f"{namespace}/{name} has a backup of {_newest(older)} from before the claim was made and one of {_newest(since)} since")
            elif older or key in accepted:
                continue
            elif fresh[key]:
                entry["done"] = True
                _line(f"{namespace}/{name} came since that restore began, and has no snapshot as of {entry['asOf'] or self.started}: left as it is")
            else:
                none[f"{namespace}/{name}"] = _no_snapshot(namespace, name, entry["asOf"] or self.started, entry["state"], taken[repository])
                written += [f"{namespace}/{name}"] if entry["state"] not in _UNWRITTEN else []
        refused = [f"{', '.join(newer)}: the older would go over newer data, so nothing was changed: run it again with --as-of <time>"] if newer else []
        if none and not self.every:
            refused += none.values()
        elif none:
            missing = (f"; no claim for {', '.join(unclaimed)}, which the rebuild hold holds: --retire {','.join(unclaimed)} if none will come"
                       if unclaimed else "")
            empty = [where for where in none if where not in written]
            accept = f", or with --accept-empty {','.join(empty)} to go on with each as it is" if empty else ""
            stopped = (f"; a stopped run wrote to {', '.join(written)}: jarvis restore --namespace <its namespace> --give-up ends its restore as it is"
                       if written else "")
            refused.append(f"no snapshot as of its time for {', '.join(none)}, so nothing was changed: run it again with --as-of <time>{accept}{stopped}{missing}")
        if refused:
            raise Refused("; ".join(refused))
        for where, name in sorted(accepted) if chosen else ():
            entry = records[where].claims[name]
            # A chosen time finds a snapshot for most claims, and this one holds data to keep, unless its node is gone.
            if entry["state"] == "untouched" and not entry["lost"]:
                entry["done"] = True
                self.accepted += 1
                _line(f"ACCEPT {where}/{name} as it is")

    # A namespace's restore.

    def _stop(self, record: _Record) -> None:
        """Stop what the record lists, so nothing writes to its claims until every one is done."""
        record.flux = [ref for ref in record.flux if self._suspend(ref[0], ref[1], ref[2], True)]
        record.cronjobs = [name for name in record.cronjobs if self._suspend("cronjob", record.namespace, name, True)]
        record.replicas = {workload: replicas for workload, replicas in record.replicas.items() if self._scale(record.namespace, workload, 0)}

    def _start(self, record: _Record, *, flux: bool = True) -> None:
        """Start what the record lists as it was; from then on it is no later run's to start, nor its claims' to restore."""
        for workload, replicas in record.replicas.items():
            self._scale(record.namespace, workload, replicas)
        for name in record.cronjobs:
            self._suspend("cronjob", record.namespace, name, False)
        record.replicas, record.cronjobs = {}, []
        for entry in record.claims.values():
            entry["started"] = True
        if flux:
            for kind, namespace, name in record.flux:
                self._suspend(kind, namespace, name, False)
            record.flux = []
        self._save(record)

    def _resume_backups(self, record: _Record) -> None:
        for name, entry in record.claims.items():
            claim = _get(self.kubectl, "pvc", name, record.namespace) if entry["backedUp"] else None
            source = _get(self.kubectl, "replicationsource", name, record.namespace) if claim else None
            if claim is None or _annotation(claim) != "paused" and (source is None or source["spec"].get("paused") is not True):
                continue
            if _annotation(claim) != "paused":
                # Paused by a hold that has gone: Kyverno looks again only once the claim changes.
                self._pause(record.namespace, name)
            # A paused source has taken its snapshot already, of the volume as it was: Kyverno's next one takes its own.
            self._change(["delete", "replicationsource", name, "-n", record.namespace, "--wait=true", "--ignore-not-found=true"],
                         f"delete replicationsource {record.namespace}/{name}")
            self._change(["annotate", "pvc", name, "-n", record.namespace, "backup-"], f"resume {record.namespace}/{name}")

    def _finish(self, records: list[_Record], *, keep: bool = False) -> None:
        """Delete each record once its claims back up again; one that doesn't holds up no other."""
        stuck = []
        for record in records:
            self.at = record.namespace
            waiting = [left for name, entry in record.claims.items() if entry["backedUp"] and (left := self._backs_up_again(record.namespace, name))]
            stuck += waiting
            if not waiting and not keep:
                self._delete_record(record)
        if stuck:
            raise Fail("; ".join(stuck), again=False)

    def _backs_up_again(self, namespace: str, name: str) -> str:
        """Wait for the source Kyverno makes for this claim, unpaused: it has brought back an old claim's instead. What is wrong, or ""."""
        def left() -> str:
            claim = _get(self.kubectl, "pvc", name, namespace)
            if claim is None or not claim["spec"].get("volumeName"):
                return ""
            source = _get(self.kubectl, "replicationsource", name, namespace)
            if source is None:
                return "Kyverno has not made its ReplicationSource"
            if not _made_for(source, claim):
                return "its ReplicationSource is an old claim's"
            return "its ReplicationSource is still paused" if source["spec"].get("paused") is True else ""

        waiting = self._wait(left, self.pause_budget_s)
        return waiting and f"{namespace}/{name}: its data is back, but its backups aren't: {waiting}. {self._renew(namespace, [name])}"

    def _clear(self, namespace: str, name: str) -> None:
        """Delete a claim's destination, if there is one, and wait for its mover, which outlives it and writes on."""
        if _get(self.kubectl, "replicationdestination", f"restore-{name}", namespace):
            self._change(["delete", "replicationdestination", f"restore-{name}", "-n", namespace, "--wait=true", "--ignore-not-found=true"],
                         f"delete {namespace}/restore-{name}")

        def left() -> str:
            if any(_controlled_by(job, "ReplicationDestination", f"restore-{name}") for job in _items(self.kubectl, "jobs", namespace)):
                return "its restore's mover Job is still there"
            # A done claim's app and backups may run again: only a restore's own mover counts, by VolSync's name for its Job.
            movers = [pod["metadata"]["name"] for pod in _items(self.kubectl, "pods", namespace)
                      if _pod_mounts(pod, name) and _pod_blocks_volume(pod)
                      and any(str(ref.get("name")).startswith("volsync-dst-") for ref in pod["metadata"].get("ownerReferences") or [])]
            return f"its restore's mover still runs ({', '.join(movers)})" if movers else ""

        if waiting := self._wait(left, self.pause_budget_s):
            raise Fail(f"{namespace}/{name}: {waiting}")

    def _settle(self, record: _Record) -> None:
        """What an app needs before it starts: no mover left on any of its claims, and every claim there."""
        for name, entry in record.claims.items():
            self._clear(record.namespace, name)
            if record.given_up and not entry["started"] and _get(self.kubectl, "pvc", name, record.namespace) is None:
                self._make(record, name)

    def _ours(self, record: _Record, claim: dict, destination: dict) -> bool:
        """Whether a stopped run of this restore made a destination, for this claim, as-of and node: its mover still writes, or is done."""
        name, meta, restic = claim["metadata"]["name"], destination["metadata"], destination["spec"]["restic"]
        placed = self.placements.get((record.namespace, name))
        return (meta["creationTimestamp"] >= max(record.meta["creationTimestamp"], claim["metadata"]["creationTimestamp"])
                and restic.get("restoreAsOf") == record.as_of(name)
                and (placed is None or all(restic.get(key) == placed.get(field) for field, key in _MOVER.items())))

    def _note_written(self, record: _Record, name: str, destination: dict) -> None:
        """Say in the record what a claim holds by a destination about to go: a mover may have written, unless it said it wrote nothing."""
        logs = _result(destination)
        if not logs:
            record.claims[name]["state"] = "half restored"
        elif _NO_SNAPSHOT not in logs and destination["metadata"]["creationTimestamp"] >= record.meta["creationTimestamp"]:
            record.claims[name]["state"] = "restored"

    def _in_use(self, record: _Record, name: str, going: bool) -> str:
        """What a claim waits on before its restore writes: its backups' pause, and every pod but the mover it goes on with."""
        namespace, jobs = record.namespace, _items(self.kubectl, "jobs", record.namespace)
        claim = _get(self.kubectl, "pvc", name, namespace) if record.claims[name]["backedUp"] else None
        if claim is not None:
            source = _get(self.kubectl, "replicationsource", name, namespace)
            # An unbound claim has no source yet: Kyverno makes it, paused, once the restore's mover binds the claim.
            if source is None and claim["spec"].get("volumeName"):
                return "no ReplicationSource"
            if source is not None and source["spec"].get("paused") is not True:
                return "its ReplicationSource is not paused"
            # VolSync sets a paused source's mover Job to 0.
            if any((job.get("spec") or {}).get("parallelism", 1) != 0 for job in jobs if _controlled_by(job, "ReplicationSource", name)):
                return "its ReplicationSource's mover Job still runs"
            if _get(self.kubectl, "secret", f"restic-{name}", namespace) is None:
                return f"no Secret restic-{name}"
        # A killed mover's Job can outlive its destination, and its pod writes on: only the one this run goes on with is left out.
        ours = [job["metadata"]["name"] for job in jobs if going and _controlled_by(job, "ReplicationDestination", f"restore-{name}")]
        holders = volume_holders(self.kubectl, namespace, name, but=ours)
        return f"pods still mounted ({', '.join(holders)})" if holders else ""

    def _wait_unused(self, record: _Record, name: str, *, going: bool = False) -> None:
        if waiting := self._wait(lambda: self._in_use(record, name, going), self.pause_budget_s):
            raise Fail(f"{record.namespace}/{name}: not ready to restore: {waiting}")

    def _delete_claim(self, namespace: str, name: str, uid: str) -> None:
        """Delete this very claim, never one made in its place since, and wait until it is gone."""
        body = {"kind": "DeleteOptions", "apiVersion": "v1", "preconditions": {"uid": uid}}
        self._change(["delete", "--raw", f"/api/v1/namespaces/{namespace}/persistentvolumeclaims/{name}", "-f", "-"],
                     f"delete pvc {namespace}/{name}", input=json.dumps(body))  # fmt: skip
        if self._wait(lambda: name if _get(self.kubectl, "pvc", name, namespace) else "", self.pause_budget_s):
            raise Fail(f"{namespace}/{name}: deleted, and still there")

    def _make(self, record: _Record, name: str) -> None:
        """Make a claim again from the record, once what Kyverno made from the old one is gone: it makes nothing beside those."""
        namespace, entry = record.namespace, record.claims[name]
        _line(f"remake {namespace}/{name}")

        def left() -> str:
            proc = self.kubectl(["get", "secrets,replicationsources", "-n", namespace, "-l", f"{_TRIGGER_UID}={entry['uid']}", "-o", "name"])
            if proc.returncode:
                raise Unread(f"list what Kyverno made from {namespace}/{name}: {reason(proc)}")
            return ", ".join(proc.stdout.split())

        if waiting := self._wait(left, self.pause_budget_s):
            raise Fail(f"{namespace}/{name}: Kyverno has not deleted what it made from the old claim: {waiting}")
        claim = copy.deepcopy(entry["claim"])
        if entry["backedUp"]:
            claim["metadata"].setdefault("annotations", {})["backup"] = "paused"
        what = f"create pvc {namespace}/{name}"
        made = self._change(["create", f"--field-manager={FIELD_MANAGER}", "-o", "json", "-f", "-"], what, input=json.dumps(claim))
        entry |= {"uid": _load(made, what)["metadata"]["uid"], "state": _MADE_AGAIN} if made else {}

    def _restore_claim(self, record: _Record, name: str) -> None:
        """Put one claim's data back, made again first when it is missing or its node is gone, and mark it done."""
        namespace, entry, where = record.namespace, record.claims[name], f"{record.namespace}/{name}"
        claim = _get(self.kubectl, "pvc", name, namespace)
        # Only the claim this run checked is deleted, not one made since.
        lost = claim is not None and (namespace, name) in self.gone and claim["metadata"]["uid"] == entry["uid"]
        if claim is not None:
            entry["uid"] = claim["metadata"]["uid"]
        going = _get(self.kubectl, "replicationdestination", f"restore-{name}", namespace)
        if going and (claim is None or lost or not self._ours(record, claim, going)):
            self._note_written(record, name, going)
            self._save(record)
            self._clear(namespace, name)
            going = None
        if claim is not None and entry["backedUp"]:
            _line(f"pause {where}")
            self._pause(namespace, name)
        if entry["backedUp"] and (claim is None or not claim["spec"].get("volumeName")) and (namespace, name) not in self.placements:
            raise Fail(f"{where}: was bound when selected and is unbound now")
        self._wait_unused(record, name, going=going is not None)
        if claim is None or lost:
            if claim is not None:
                if not stranded(self.kubectl, [claim]):
                    raise Fail(f"{where}: its node is back, so its volume isn't deleted")
                _line(f"{where}: no node matches this volume's rule: {self.gone[namespace, name]}")
                self._delete_claim(namespace, name, entry["uid"])
            self._make(record, name)
            self._wait_unused(record, name)
        if not entry["backedUp"]:
            entry["done"] = True
            self._save(record)
            _line(f"PASS {where}: backup: none, nothing to restore")
            return
        # Read again: a new id on a destination whose mover has finished since would run another.
        going = going and _get(self.kubectl, "replicationdestination", f"restore-{name}", namespace)
        logs = _result(going) or self._write(record, name, going)
        if _NO_SNAPSHOT in logs:
            if not entry["acceptEmpty"] or entry["state"] not in _UNWRITTEN:
                self._save(record)
                raise Fail(_no_snapshot(namespace, name, record.as_of(name), entry["state"]), again=False)
            said = f"ACCEPT empty {where}"
            self.accepted += 1
        elif _COMPLETED in logs:
            entry["state"] = "restored"
            lines = [line.strip() for line in logs.split(_COMPLETED)[0].splitlines() if line.strip()]
            said = f"PASS restore {where}: {lines[-1] if lines else 'done'}"
            self.restored += 1
        else:
            # An empty log is what VolSync stores when it cannot read the mover pod.
            raise Fail(f"{where}: mover log has no restore result")
        entry["done"] = True
        self._save(record)
        _line(said)

    def _write(self, record: _Record, name: str, going: dict | None) -> str:
        """Run the claim's mover, or go on with the one that runs, and return its log."""
        namespace, manual = record.namespace, f"restore-{self.id}"
        _line(f"restore {namespace}/{name} as-of {record.as_of(name)}" + (", going on with its mover" if going else ""))
        if going:
            # The same as-of keeps the running mover, which VolSync then marks done under the new id.
            self._change(["patch", "replicationdestination", f"restore-{name}", "-n", namespace, "--type", "merge", "-p",
                          json.dumps({"spec": {"trigger": {"manual": manual}}})], f"patch {namespace}/restore-{name}")  # fmt: skip
        else:
            claim = _get(self.kubectl, "pvc", name, namespace) or record.claims[name]["claim"]
            body = destination_body(namespace, name, record.as_of(name), manual, cache=cache_class(self.kubectl, claim),
                                    placement=self.placements.get((namespace, name)))  # fmt: skip
            self._change(["create", "-f", "-"], f"create {namespace}/restore-{name}", input=json.dumps(body))
        found: list[dict | None] = [None]

        def left() -> str:
            self._own()
            found[0] = _get(self.kubectl, "replicationdestination", f"restore-{name}", namespace)
            if found[0] is None:
                raise Fail(f"{namespace}/{name}: something deleted its ReplicationDestination as its mover ran")
            return "" if _finished(found[0], manual) else volsync_status(found[0])

        if waiting := self._wait(left, self.restore_budget_s):
            raise Fail(f"{namespace}/{name}: ReplicationDestination did not finish: {waiting}")
        return _logs(found[0])

    # A run.

    def _settled(self, repository: str, retired: set[str], live: dict[tuple[str, str], dict]) -> bool:
        """Whether the hold can let a repository go: restored by a record, retired, or of a claim marked backup: none."""
        key = parse_repo(repository)
        if key is None or key not in live:
            return repository in retired
        record = self.records.get(key[0])
        return _annotation(live[key]) == "none" or bool(record and (record.claims.get(key[1]) or {}).get("done"))

    def _lift(self, hold: list[str], retired: set[str]) -> None:
        """Lift the rebuild hold once every repository it lists is settled; if one isn't, keep it, and start everything all the same."""
        live = {_key(claim): claim for claim in _items(self.kubectl, "pvc", None)}
        if kept := [repository for repository in hold if not self._settled(repository, retired, live)]:
            for repository in kept:
                _line(f"HOLD kept: {f'{repository} is not restored yet' if parse_repo(repository) in live else f'no PVC for {repository}'}")
            for record in self.records.values():
                # Flux makes a held claim that isn't there yet only once it is resumed.
                self._start(record)
            raise Fail("rebuild hold kept, and backups stay paused: run jarvis restore --all again once each has its claim, or with --retire"
                       " for one that never will", again=False)
        for repository in hold:
            if repository in retired and parse_repo(repository) not in live:
                _line(f"HOLD retired {repository}")
                self.retired += 1
        # Deleting the hold does not re-run generate: the claims' backups resume after it.
        self._change(["delete", "configmap", HOLD_NAME, "-n", HOLD_NAMESPACE, "--wait=true", "--ignore-not-found=true"], "delete rebuild hold")
        _line("HOLD lifted")

    @staticmethod
    def _seen(claim: dict) -> dict:
        """What a record keeps of a claim as it is."""
        return {"claim": _claim_again(claim), "uid": claim["metadata"]["uid"], "backedUp": eligible(claim)}

    def _update(self, record: _Record, claims: list[dict], lost: dict[tuple[str, str], str], *, node: str | None = None, as_of: str | None = None) -> list[str]:
        """Bring a stopped restore's record to the claims as they are now, and to a new --as-of; return each it takes that for."""
        live, fresh = {_key(claim): claim for claim in claims}, []
        for name, entry in list(record.claims.items()):
            where, claim = f"{record.namespace}/{name}", live.get((record.namespace, name))
            other = claim is None or claim["metadata"]["uid"] != entry["uid"]
            if entry["done"] and not record.given_up and (other or (record.namespace, name) in lost):
                if entry["started"]:
                    # Its app has run on it since: whatever it is now, this restore has done its part.
                    del record.claims[name]
                    if claim is None:
                        _line(f"{where} is gone since its restore, so it is left out")
                    continue
                # What was restored went with it.
                entry |= {"done": False, "state": "untouched", "lost": (record.namespace, name) in lost}
            if claim is not None:
                entry |= self._seen(claim) | ({"state": _MADE_AGAIN} if other else {})
            # Still so once it is done: it was kept, and every later run keeps it too.
            if (entry["lost"] and not record.given_up and claim is not None and entry["state"] == "untouched"
                    and (record.namespace, name) not in lost):
                if self.every or node or not as_of:
                    # Everything written since its last backup is there.
                    entry["done"] = True
                    _line(f"{where}: its node is back, so it is left as it is")
                    continue
                entry |= {"lost": False, "done": False, "started": False}
            if as_of and not record.given_up and entry["backedUp"] and entry["asOf"] != as_of:
                if entry["started"] and self.every:
                    _line(f"{where}: its app has run since its restore, so --all leaves it: jarvis restore --namespace {record.namespace} --as-of"
                          f" {as_of} restores it anew")  # fmt: skip
                    continue
                entry |= {"asOf": as_of, "done": False, "started": False}
                fresh.append(name)
        return fresh

    def _plan(
        self, found: dict[str, _Record], claims: list[dict], *, namespace: str | None, node: str | None, as_of: str | None
    ) -> dict[tuple[str, str], bool]:
        """Bring the records up to date, and add each claim to restore that none lists; the claims to check for a snapshot, and if one can do without."""
        lost = stranded(self.kubectl, claims)
        # What a stopped --all doesn't list came since: with no snapshot it holds up nothing, unless the hold waits for it.
        resumed, listed = any(record.every for record in found.values()), {(where, name) for where, record in found.items() for name in record.claims}
        # With every claim done and no hold, a stopped --all was ending: whatever no record lists, it had finished.
        ending = self.every and self.hold is None and any(record.every for record in found.values()) and not any(record.todo() for record in found.values())
        finished = [record for record in found.values() if record.started()]
        fresh: dict[tuple[str, str], bool] = {}
        for where, record in found.items():
            fresh |= dict.fromkeys(((where, name) for name in self._update(record, claims, lost, node=node, as_of=as_of)), False)
        kept = []
        for claim in sorted(claims, key=_key):
            key = where, name = _key(claim)
            record = found.get(where)
            if record is None or name not in record.claims:
                # A stopped --namespace run is finished as it began, but for a lost claim --node is for.
                begun = namespace and record and record.meta and not (node and key in lost)
                if ending or begun or not eligible(claim) and key not in lost:
                    if key in listed:
                        _line(f"{where}/{name}: its app has run since its restore, so this run leaves it as it is now"
                              + (f", with no node for its volume: {lost[key]}" if key in lost else ""))  # fmt: skip
                    continue
                if namespace and node and key not in lost and claim["spec"].get("volumeName"):
                    kept.append(f"{where}/{name}")
                    continue
                record = found.setdefault(where, _Record(where))
                # A lost claim was made before every backup: its time is the record's own, or now in a record already there.
                own = (self.started if record.meta else None) if key in lost else restore_as_of(claim["metadata"]["creationTimestamp"])
                record.claims[name] = {**self._seen(claim), "asOf": as_of or own, "acceptEmpty": False, "done": False, "started": False,
                                       "lost": key in lost, "state": "untouched"}  # fmt: skip
                if eligible(claim):
                    fresh[key] = resumed and f"ns-{where}/pvc-{name}" not in (self.hold or [])
            if key in lost and not record.claims[name]["done"]:
                self.gone[key] = lost[key]
        for record in finished:
            # Restored anew by itself, it is no longer part of the --all that finished it.
            record.every = record.every and not record.todo()
        if kept:
            _line(f"left as they are, on a node still there: {', '.join(kept)}")
        return fresh

    def _check(self, records: dict[str, _Record], claims: list[dict], fresh: dict[tuple[str, str], bool], unclaimed: list[str], *, chosen: bool) -> None:
        """Refuse whatever would stop this restore partway, before it changes anything."""
        live = {_key(claim): claim for claim in claims}
        for (namespace, name), rule in sorted(self.gone.items()):
            if records[namespace].node is None:
                then = ("and restore it there" if records[namespace].claims[name]["backedUp"]
                        else "(backup: none, so it binds where its pod next runs)")  # fmt: skip
                raise Refused(f"{namespace}/{name}: no node matches this volume's rule: {rule}; pass --node <node> to make the claim again {then}")
        for namespace, record in sorted(records.items()):
            for name in record.todo() if record.meta else ():
                entry, claim = record.claims[name], live.get((namespace, name))
                going = _get(self.kubectl, "replicationdestination", f"restore-{name}", namespace) if claim else None
                if claim and going and not (entry["backedUp"] and self._ours(record, claim, going)):
                    self._note_written(record, name, going)
                if not entry["backedUp"] and entry["state"] == "half restored":
                    raise Refused(f"{namespace}/{name} is half restored by a stopped run, and backup: none now: take that off to finish its restore,"
                                  f" or end it as it is with --namespace {namespace} --give-up")
        self._check_snapshots(records, fresh, unclaimed, chosen=chosen)
        for namespace, record in sorted(records.items()):
            if not (todo := record.todo()):
                continue
            self._note_workloads(record)
            self._check_workloads(record)
            for name in todo:
                key = (namespace, name)
                bound = key in live and live[key]["spec"].get("volumeName") and key not in self.gone
                if record.claims[name]["backedUp"] and not bound:
                    self.placements[key] = mover_placement(self.kubectl, namespace, name, record.node)
            if waiting := self._wait(lambda record=record: self._unenrolled(record), self.pause_budget_s):
                raise Refused(waiting)

    def run(self, *, namespace: str | None, as_of: str | None, retire: set[str], accept_empty: set[str], node: str | None) -> None:
        everywhere = self._find()
        found = {name: _Record.read(body) for name, body in everywhere.items() if namespace in (None, name)}
        claims = [claim for claim in _items(self.kubectl, "pvc", namespace) if not movers_own(claim)]
        self.hold = hold = _hold_repos(self.kubectl)
        present = {_key(claim) for claim in claims}
        known = {"/".join(_key(claim)) for claim in claims if eligible(claim)}
        if unknown := sorted(accept_empty - known - {f"{where}/{name}" for where, record in found.items() for name in record.claims}):
            raise Misused(f"accepted PVC is not selected: {unknown[0]}")
        # With the hold gone and a record there, a stopped run has lifted it already.
        for repository in sorted(retire) if hold is not None or not found else ():
            if repository not in (hold or []) or parse_repo(repository) is None or parse_repo(repository) in present:
                raise Misused(f"retired repository is not missing from the hold: {repository}")
        for where, record in found.items():
            if record.given_up and as_of and namespace:
                ends = "--all, which lifts the hold" if hold is not None else f"--namespace {where}"
                raise Refused(f"{where}: its restore was given up: end it first, with jarvis restore {ends}")
        fresh = self._plan(found, claims, namespace=namespace, node=node, as_of=as_of)
        if not found and (hold is None or namespace):
            if namespace:
                raise Misused("no PVC to restore" + (": --node takes only an unbound one or one whose node is gone" if claims and node else ""))
            # A fresh env has no volumes yet; that is a finished restore, not a failure.
            _line("nothing to restore: no rebuild hold and no PVC")
            return
        for where, record in found.items():
            # The node a stopped run was given can be gone too.
            record.node = node or (None if record.node and not_found(self.kubectl(["get", "node", record.node, "-o", "name"])) else record.node)
            record.every = self.every or record.every
            record.retired = sorted({*record.retired, *retire})
            for name, entry in record.claims.items():
                entry["acceptEmpty"] |= f"{where}/{name}" in accept_empty
        self._check(found, claims, fresh, [repository for repository in hold or [] if parse_repo(repository) not in present], chosen=as_of is not None)
        if node and not self.placements and not self.gone:
            _line(f"node {node}: no PVC needed it")
        self._go([record for _, record in sorted(found.items())], keep=self._waited_for(everywhere, namespace), retire=retire)

    def _waited_for(self, everywhere: dict[str, dict], namespace: str | None) -> bool:
        """Whether a stopped --all has other namespaces to finish: this one's record then keeps it from restoring here again."""
        others = [_Record.read(body) for where, body in everywhere.items() if namespace not in (None, where) and not other_format(body)]
        return any(record.every and not record.started() for record in others)

    def _go(self, records: list[_Record], *, keep: bool, retire: set[str]) -> None:
        """Restore what each record has left to restore, and end it."""
        # Every record before the first change: a stopped --all then knows what it finished and what it never reached.
        for record in records:
            self._take(record)
        for record in records:
            self.at = record.namespace
            if todo := record.todo():
                self._stop(record)
                for name in todo:
                    self._restore_claim(record, name)
            self._settle(record)
            if self.hold is None:
                self._resume_backups(record)
            # A resumed Kustomization applies its claims again, and Kyverno would pause their sources by a hold about to go.
            self._start(record, flux=not (self.hold is not None and self.every))
            for name, entry in sorted(record.claims.items()) if record.given_up else ():
                _line(f"LEFT {record.namespace}/{name}: {entry['state']}")
        if self.hold is not None and not self.every:
            _line("HOLD still set; backup=paused remains until jarvis restore --all lifts it")
            return
        if self.hold is not None:
            self._lift(self.hold, {name for record in records for name in record.retired} | retire)
            for record in records:
                self._resume_backups(record)
                self._start(record)
        self._finish(records, keep=keep)
        if keep:
            _line(f"{records[0].namespace}: its record stays until jarvis restore --all has finished the other namespaces")

    def give_up(self, namespace: str) -> None:
        """End a stopped restore without restoring the rest: no mover left, every claim there, the app started."""
        everywhere = self._find()
        if namespace not in everywhere:
            raise Misused(f"{namespace}: no stopped restore to give up")
        record = _Record.read(everywhere[namespace])
        self.hold = _hold_repos(self.kubectl)
        record.given_up = True
        self._update(record, _items(self.kubectl, "pvc", namespace), {})
        for name in record.todo():
            if going := _get(self.kubectl, "replicationdestination", f"restore-{name}", namespace):
                self._note_written(record, name, going)
            record.claims[name]["done"] = True
        self._go([record], keep=self._waited_for(everywhere, namespace), retire=set())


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
    give_up: bool = False,
    kubeconfig: Path,
    monotonic: Mono | None = None,
    sleep: Sleeper | None = None,
    now: Callable[[], float] | None = None,
    pause_budget_s: float = PAUSE_BUDGET_SECONDS,
    restore_budget_s: float = RESTORE_BUDGET_SECONDS,
) -> int:
    if all_pvcs == (in_namespace is not None):
        _line("pass --namespace <namespace> or --all")
        return 2
    restore = _Restore(kubectl, every=all_pvcs, kubeconfig=kubeconfig, monotonic=monotonic or time.monotonic, sleep=sleep or time.sleep,
                       started=datetime.fromtimestamp((now or time.time)(), UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                       pause_budget_s=pause_budget_s, restore_budget_s=restore_budget_s)  # fmt: skip
    failed = None
    try:
        if node is not None and not _NODE_NAME.fullmatch(node):
            raise Misused(f"invalid node name: {node}")
        if retire and not all_pvcs:
            raise Misused("--retire is only valid with --all")
        if give_up and in_namespace is None or give_up and (as_of or accept_empty or node):
            raise Misused("--give-up takes --namespace and nothing else")
        restore.core = str(repository_values(instance_root(REPO_ROOT), env).get("core_git_ref"))
        validate_cluster(kubectl, env)
        if node is not None:
            _check_node(kubectl, node)
        if give_up and in_namespace:
            restore.give_up(in_namespace)
        else:
            restore.run(namespace=in_namespace, as_of=normalize_as_of(as_of) if as_of else None, retire=_names(retire),
                        accept_empty=_names(accept_empty), node=node)  # fmt: skip
    except EnvError as exc:
        failed = exc
    except KeyboardInterrupt:
        restore.say_unfinished()
        raise
    _line(f"SUMMARY restored={restore.restored} accepted={restore.accepted} retired={restore.retired}")
    if failed is None:
        return 0
    _line(f"{failed.word} {failed}")
    if isinstance(failed, Fail) and failed.again:
        restore.say_unfinished()
    return failed.code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="jarvis restore", description=__doc__)
    parser.add_argument("--env", required=True, help=argparse.SUPPRESS)
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--namespace", help="Namespace whose PVCs to restore")
    which.add_argument("--all", action="store_true", help="Restore every enrolled PVC")
    parser.add_argument(
        "--as-of",
        help="RFC3339 restoreAsOf for every selected PVC (default: creation time minus 1s); required where a PVC has backups from before and since",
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
        help="PVC namespace/name to go on with as it is: one with no snapshot, or any with --as-of (repeat, or comma-separate)",
    )
    parser.add_argument(
        "--node",
        help="Node for each unbound PVC this run restores (default: where its workload runs); required when no node matches a"
        " PVC's volume, as restore makes that PVC again, unbound; with --namespace, the run leaves every other PVC as it is",
    )
    parser.add_argument(
        "--give-up",
        action="store_true",
        help="End the namespace's stopped restore without restoring the rest: start its app, resume its backups, and say what each PVC holds",
    )
    args = parser.parse_args(argv)
    kubeconfig = kubeconfig_for(args.env)
    if not kubeconfig.is_file():
        _line(f"FAIL kubeconfig does not exist: {kubeconfig}")
        return 4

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
        give_up=args.give_up,
        kubeconfig=kubeconfig,
    )


if __name__ == "__main__":
    sys.exit(main())
