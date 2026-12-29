"""Standing-state verification uses only reads, prints one line per check and fails closed. No cluster."""

from __future__ import annotations

import errno
import os
import socket
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from subprocess import CompletedProcess
from types import SimpleNamespace

import dns.exception
import dns.message
import dns.query
import dns.rcode
import dns.resolver
import dns.rrset
import pytest
import yaml

from jarvis.backups.volsync import HOLD_NAME
from jarvis.env import flux_state, runtime
from jarvis.env.runtime import kubectl_command
from jarvis.features import app_dns
from jarvis.features.app_hosting import verify as verify_apps
from jarvis.features.gpu import verify as verify_gpu
from jarvis.verify import backups as verify_backups
from jarvis.verify import platform as verify_platform
from jarvis.verify import run as verify_tool
from jarvis.verify.backups import SECRET_KEYS_TEMPLATE
from jarvis.verify.common import CheckError, Context
from jarvis.verify.platform import ENABLELB, FLUX_RESOURCES
from support import REPO_ROOT, completed, copy_sample, write_env_marker, yaml_error

SECRET_VALUE = "SHOULD_NOT_PRINT"
NOW = datetime(2026, 10, 31, 12, 0, tzinfo=UTC)


def _cronjob(schedule: str, last, scheduled=None, active: str | None = None, suspend: bool = False,
             created: str = "2026-10-31T11:00:00Z") -> dict:
    """A CronJob as Kubernetes keeps its status: its last success, its latest scheduled run, a running Job."""
    status: dict = {}
    if last is not None:
        status["lastSuccessfulTime"] = last
    if scheduled is not None:
        status["lastScheduleTime"] = scheduled
    if active:
        status["active"] = [{"kind": "Job", "name": f"{active}-1"}]
    return {"metadata": {"creationTimestamp": created},
            "spec": {"schedule": schedule, "timeZone": "Etc/UTC", "suspend": suspend}, "status": status}


def _job(owner: str, name: str, created: str, *, kind: str = "CronJob", failed: int = 0) -> dict:
    """A Job its CronJob (or a volume's ReplicationSource) owns, with how many of its pods failed."""
    reference = {"kind": kind, "name": owner, "controller": True}
    return {"metadata": {"name": name, "creationTimestamp": created, "ownerReferences": [reference]},
            "status": {"failed": failed} if failed else {}}


_ROOT_REVISION = "refs/heads/main@sha1:0123456789abcdef0123456789abcdef01234567"
# The core source's artifact; the root source includes it.
_CORE = {"revision": "v9.9.9@sha1:89abcdef0123456789abcdef0123456789abcdef", "digest": "sha256:c0de", "lastUpdateTime": "2026-10-31T09:00:00Z"}


def _flux(kind: str, ready: bool, *, artifact: dict | None = None, name: str = "flux-system") -> dict:
    """One Flux object, named flux-system unless name says otherwise, at generation 1, as kubectl lists it."""
    condition = {"type": "Ready", "status": str(ready), "message": "not Ready"}
    status: dict = {"observedGeneration": 1, "conditions": [condition]}
    spec: dict = {}
    if artifact:
        status["artifact"] = artifact
    if kind == "Kustomization":
        spec = {"interval": "10m", "sourceRef": {"kind": "GitRepository", "name": "flux-system"}}
        status |= {"lastAppliedRevision": _ROOT_REVISION, "history": [{"lastReconciled": "2026-10-31T11:00:00Z"}]}
    metadata = {"name": name, "namespace": "flux-system", "generation": 1}
    return {"kind": kind, "metadata": metadata, "spec": spec, "status": status}


def _owned(owner: tuple[str, str] | None, controller: bool = True) -> dict:
    """The ownerReferences of an object owner (kind, name) made, as its controller unless controller says otherwise."""
    return {"ownerReferences": [{"kind": owner[0], "name": owner[1], "controller": controller}]} if owner else {}


def _pod(phase: str, created: str | None = "2026-10-31T11:59:50Z", waiting: str | None = None, *, namespace: str = "kyverno",
         unready: str | None = None, deleted: str | None = None, init: str | None = None, ready: str | None = None,
         name: str = "web", node: str | None = None, owner: tuple[str, str] | None = None, controller: bool = True) -> dict:
    """A pod of one of core's namespaces unless namespace says otherwise; waiting and init: what its container and init container wait on; ready and unready: since when its Ready condition is True or False."""
    metadata = {"namespace": namespace, "name": name, **({"creationTimestamp": created} if created else {}),
                **({"deletionTimestamp": deleted} if deleted else {}), **_owned(owner, controller)}
    status: dict = {"phase": phase}
    if since := ready or unready:
        status["conditions"] = [{"type": "Ready", "status": "True" if ready else "False", "lastTransitionTime": since}]
    if waiting:
        status["containerStatuses"] = [{"state": {"waiting": {"reason": waiting}}}]
    if init:
        status["initContainerStatuses"] = [{"state": {"waiting": {"reason": init}}}]
    return {"metadata": metadata, "spec": {"nodeName": node} if node else {}, "status": status}


def _replicaset(name: str, deployment: str | None = None, *, namespace: str = "kyverno") -> dict:
    """A ReplicaSet, which deployment owns when given."""
    return {"metadata": {"namespace": namespace, "name": name, **_owned(("Deployment", deployment) if deployment else None)}}


def _workload(kind: str, wanted: int, made: int, refused: str = "", *, namespace: str = "app-shop",
              created: str = "2026-10-31T11:00:00Z") -> dict:
    """An app's Deployment or StatefulSet: the pods it asks for, the ones it has, and why the API server refuses the rest."""
    status: dict = {"replicas": made}
    if refused:
        status["conditions"] = [{"type": "Available", "status": "False"},
                                {"type": "ReplicaFailure", "status": "True", "message": refused}]
    metadata = {"namespace": namespace, "name": "web", "creationTimestamp": created}
    return {"kind": kind, "metadata": metadata, "spec": {"replicas": wanted}, "status": status}


# Core's workloads and the one outside its layers, each with kubectl rollout status's exit status, stdout and stderr
# for it, as kubectl 1.36 answered on a k3s cluster: a Deployment and a StatefulSet (its own words) rolled out, and k3s's
# DaemonSet, which kubectl would fail, outside every layer.
_WORKLOADS = {
    "kyverno-admission-controller": ("Deployment", "kyverno",
                                     (0, 'deployment "kyverno-admission-controller" successfully rolled out\n', "")),
    "restic": ("Deployment", "platform-backups", (0, 'deployment "restic" successfully rolled out\n', "")),
    "cache": ("StatefulSet", "platform-backups", (0, "partitioned roll out complete: 1 new pods have been updated...\n", "")),
    "svclb-traefik": ("DaemonSet", "kube-system", (1, "", "error: timed out waiting for the condition\n")),
}
_TIMED_OUT = "error: timed out waiting for the condition\n"
_WAITING_RESTIC = 'Waiting for deployment "restic" rollout to finish: 0 of 1 updated replicas are available...\n'


def _rollouts(**answers: tuple[int, str, str]) -> dict:
    """The env's workloads, the named ones answering kubectl rollout status as given."""
    return {name: (kind, namespace, answers.get(name, answer)) for name, (kind, namespace, answer) in _WORKLOADS.items()}


# k3s's HelmCharts, each with its Helm release's records as (version, status) labels: Traefik's CRDs, and an upgrade of
# Traefik over its first install, each deployed.
_CHARTS = {"traefik-crd": [("1", "deployed")], "traefik": [("1", "superseded"), ("2", "deployed")]}


def _charts(**releases: list[tuple[str, str]]) -> dict:
    """k3s's HelmCharts, the named ones with the release records given."""
    return {**_CHARTS, **releases}


def _verbs(calls: list[list[str]]) -> set[str]:
    """The kubectl verbs calls ran, rollout's with its subcommand."""
    return {" ".join(call[:2]) if call[0] == "rollout" else call[0] for call in calls}


@dataclass
class Cluster:
    """A sound env for verify (its files, kubectl on its cluster, the canary's HTTPS answers), one field per piece a case can change; records each kubectl call."""

    # The env's files: its marker in cluster-vars, and its switches and apps files when given.
    repo_marker: str = "env-test"
    switches: str | None = None
    apps: str | None = None
    # None: Flux hasn't applied the env yet.
    marker: str | None = "env-test"
    # The namespaces that hold core's layer label; app's is the env's volume.
    core: tuple[str, ...] = ("app", "kyverno", "platform-backups")
    flux_empty: bool = False
    flux_ready: bool = True
    # When the root source last archived an artifact; its Kustomization last reconciled at 11:00.
    artifact_at: str = "2026-10-31T10:00:00Z"
    # The core artifact the root source's last artifact holds: core's own, unless a case says otherwise.
    root_holds: dict = field(default_factory=lambda: dict(_CORE))
    # The core source's generation; it has observed generation 1.
    core_generation: int = 1
    # The ref the root source follows, and the checkout's flux_git_try_ref; the env's flux_git_ref is refs/heads/main.
    follows: str = "refs/heads/main"
    try_ref: str | None = None
    secret_rc: int = 0
    node_roles: set[str] = field(default_factory=lambda: {"control_plane", "edge"})
    enablelb: bool = True
    # Source app/data's status, as VolSync keeps it: synced daily at 01:00, the next sync due tomorrow.
    source: bool = True
    source_status: dict = field(default_factory=lambda: {"lastSyncTime": "2026-10-31T01:01:00Z",
                                                         "nextSyncTime": "2026-11-01T01:00:00Z"})  # fmt: skip
    source_of: tuple[str, str] = ("app", "data")
    # When VolSync's source was made: yesterday, just over a first sync's day ago.
    source_created: str = "2026-10-30T11:59:00Z"
    source_paused: bool = False
    claim_annotations: dict[str, str] = field(default_factory=dict)
    # The records of restores (_record), and what a sync of app/data has made so far: its VolumeSnapshots, and its mover's pod.
    records: list[dict] = field(default_factory=list)
    copy_method: str = "Direct"
    snapshots: list[dict] = field(default_factory=list)
    mover_pods: list[dict] = field(default_factory=list)
    # Each backup CronJob's status (_cronjob), and the Jobs they own.
    etcd: dict = field(default_factory=lambda: _cronjob("15 * * * *", "2026-10-31T11:16:00Z", "2026-10-31T11:15:00Z"))
    check: dict = field(default_factory=lambda: _cronjob("30 6 * * 3", "2026-10-28T06:40:00Z", "2026-10-28T06:30:00Z"))
    offsite: dict = field(default_factory=lambda: _cronjob("0 4 * * *", "2026-10-31T04:20:00Z", "2026-10-31T04:00:00Z"))
    jobs: list[dict] = field(default_factory=list)
    # App hosting's job that acts on a removed grant, as its manifest schedules it, and VolSync's Jobs for app/data.
    revoke: dict = field(default_factory=lambda: _cronjob("*/5 * * * *", "2026-10-31T11:55:04Z", "2026-10-31T11:55:00Z"))
    movers: list[dict] = field(default_factory=list)
    hold: bool = False
    # How the hold's read fails when there is no hold.
    hold_error: str = 'Error from server (NotFound): configmap "hold" not found'
    bad_sources_json: bool = False
    node_ready: bool = True
    # More labels on node n1.
    labels: dict[str, str] = field(default_factory=dict)
    # The kubelet's last Lease renewal, and the API server's identity Lease's: the cluster's now.
    lease_renewed: str | None = "2026-10-31T11:59:50.000000Z"
    control_plane_renewed: str | None = "2026-10-31T11:59:58.000000Z"
    # The k3s release node n1 runs (the env's, core's).
    k3s_running: str = field(default_factory=lambda: verify_platform.release({})[0])
    # Core's namespaces' reads, and each workload by name: its kind, namespace and kubectl rollout status's answer.
    namespaces_rc: int = 0
    workloads: dict = field(default_factory=_rollouts)
    # More workloads, as listed: an app's (_workload).
    app_workloads: list[dict] = field(default_factory=list)
    # The env's own k3s release, set in its cluster-vars with its checksum; None: core's.
    k3s_pin: str | None = None
    nodes_rc: int = 0
    leases_rc: int = 0
    # k3s's HelmCharts in kube-system by name, with their release records (_CHARTS); whether helm-controller has made
    # each one's Job, helm-install-<name>; and the namespace they install into when not their own.
    charts: dict = field(default_factory=_charts)
    chart_jobs: bool = True
    chart_target: str | None = None
    charts_rc: int = 0
    releases_rc: int = 0
    workloads_rc: int = 0
    pods_rc: int = 0
    pods: list[dict] = field(default_factory=list)
    replicasets: list[dict] = field(default_factory=list)
    pvcs: list[tuple[str, str]] = field(default_factory=lambda: [("app", "data")])
    # The edge nodes' addresses, where ServiceLB publishes Traefik and App DNS.
    edges: list[str] = field(default_factory=lambda: ["192.0.2.10", "192.0.2.11"])
    traefik_rc: int = 0
    # What App DNS answers for testapp at each address (None: nothing answers), and what this controller's own resolver
    # gives for each name.
    app_dns: dict[str, list[str] | None] = field(default_factory=lambda: dict.fromkeys(("192.0.2.10", "192.0.2.11"), ["192.0.2.10", "192.0.2.11"]))
    lan_dns: dict[str, set[str]] = field(default_factory=lambda: {"testapp.test.example": {"192.0.2.10"}})
    # The canary's answer and its certificate's issuer, and the address that gives them (None: every one).
    canary: tuple[int, str] = (0, "testapp\n")
    issued: tuple[int, str] = (0, "issuer=CN = fixture-ca")
    broken: str | None = None
    calls: list[list[str]] = field(default_factory=list)

    def fetch(self, host: str, ca: Path, address: str) -> tuple[int, str]:
        return self.canary if self.broken in (None, address) else Cluster.canary

    def issuer(self, host: str, ca: Path, address: str) -> tuple[int, str]:
        return self.issued if self.broken in (None, address) else Cluster.issued

    def kubectl(self, args: Sequence[str], input: str | None = None) -> CompletedProcess[str]:
        assert input is None
        argv = list(args)
        self.calls.append(argv)
        # Each read verify makes, whole: its namespace and -A are what it checks.
        read = " ".join(argv)
        if read == "get configmap cluster-vars -n flux-system -o json":
            if self.marker is None:
                return completed(argv, "", returncode=1, stderr='Error from server (NotFound): configmaps "cluster-vars" not found')
            return completed(argv, {"data": {"jarvis_env": self.marker}})
        published = {"loadBalancer": {"ingress": [{"ip": address} for address in self.edges]}}
        if read == "get service -n kube-system traefik -o json":
            return completed(argv, {"status": published}, returncode=self.traefik_rc, stderr="forbidden" if self.traefik_rc else "")
        if read == "get services -n platform-app-dns -o json":
            return completed(argv, {"items": [{"spec": {"type": "ClusterIP"}}, {"spec": {"type": "LoadBalancer"}, "status": published}]})
        if read in (f"get {flux_state.SOURCES} -A -o json", "get gitrepositories.source.toolkit.fluxcd.io -A -o json"):
            root = _flux("GitRepository", self.flux_ready, artifact={"revision": _ROOT_REVISION, "lastUpdateTime": self.artifact_at})
            root["spec"] = {"ref": {"name": self.follows}, "include": [{"repository": {"name": "core"}, "fromPath": "core", "toPath": "core"}]}
            root["status"]["includedArtifacts"] = [self.root_holds]
            core = _flux("GitRepository", True, artifact=_CORE, name="core")
            core["metadata"]["generation"] = self.core_generation
            return completed(argv, {"items": [root, core]})
        if read in {f"get {resource} -A -o json" for resource in FLUX_RESOURCES}:
            kinds = {"kustomizations": "Kustomization", "gitrepositories": "GitRepository"}
            kind = kinds.get(argv[1].split(".")[0], "HelmRelease")
            return completed(argv, {"items": [] if self.flux_empty else [_flux(kind, self.flux_ready)]})
        if argv[:3] == ["get", "secret", "backups-restic"]:
            if self.secret_rc:
                return completed(argv, "", returncode=1, stderr="forbidden")
            if "go-template" in read or "jsonpath" in read:
                return completed(argv, "RESTIC_PASSWORD\n")
            return completed(argv, {"data": {"RESTIC_PASSWORD": SECRET_VALUE}})
        if read == "get nodes -o json":
            labels = {f"node-role.jarvis.io/{role}": "true" for role in self.node_roles} | self.labels
            if self.enablelb:
                labels[ENABLELB] = "true"
            ready = {"type": "Ready", "status": "True" if self.node_ready else "False"}
            status = {"conditions": [ready], "nodeInfo": {"kubeletVersion": self.k3s_running}}
            body = {"items": [{"metadata": {"name": "n1", "labels": labels}, "status": status}]}
            return completed(argv, body, returncode=self.nodes_rc, stderr="forbidden" if self.nodes_rc else "")
        if read == "get leases -n kube-system -o json":
            if self.leases_rc:
                return completed(argv, "", returncode=self.leases_rc, stderr="forbidden")
            spec = {"leaseDurationSeconds": 3600, "renewTime": self.control_plane_renewed}
            return completed(argv, {"items": [{"metadata": {"name": "apiserver-a1"}, "spec": spec}]})
        if read == "get leases -n kube-node-lease -o json":
            spec = {"holderIdentity": "n1", "leaseDurationSeconds": 40, "renewTime": self.lease_renewed}
            leases = [{"metadata": {"name": "n1"}, "spec": spec}] if self.lease_renewed else []
            return completed(argv, {"items": leases})
        if read == "get namespaces -l jarvis.io/layer in (platform,feature) -o json":
            names = [{"metadata": {"name": name}} for name in self.core]
            return completed(argv, {"items": names}, returncode=self.namespaces_rc, stderr="forbidden")
        if read == "get deployments,statefulsets,daemonsets -A -o json":
            return completed(argv, {"items": [{"kind": kind, "metadata": {"namespace": namespace, "name": name}}
                                              for name, (kind, namespace, _) in self.workloads.items()] + self.app_workloads},
                             returncode=self.workloads_rc, stderr="forbidden")  # fmt: skip
        rollout = {f"rollout status {kind.lower()}/{name} -n {namespace} --timeout=5s": answer
                   for name, (kind, namespace, answer) in self.workloads.items()}  # fmt: skip
        if read in rollout:
            returncode, stdout, stderr = rollout[read]
            return completed(argv, stdout, returncode=returncode, stderr=stderr)
        if read == "get helmcharts.helm.cattle.io -A -o json":
            spec = {"targetNamespace": self.chart_target} if self.chart_target else {}
            charts = [{"metadata": {"namespace": "kube-system", "name": name}, "spec": spec,
                       "status": {"jobName": f"helm-install-{name}"} if self.chart_jobs else {}} for name in self.charts]
            return completed(argv, {"items": charts}, returncode=self.charts_rc, stderr="forbidden")
        releases = {f"get secrets -n {self.chart_target or 'kube-system'} -l owner=helm,name={name} --field-selector "
                    "type=helm.sh/release.v1 -o json": name for name in self.charts}
        if read in releases:
            name = releases[read]
            records = [{"metadata": {"name": f"sh.helm.release.v1.{name}.v{version}",
                                     "labels": {"name": name, "owner": "helm", "status": status, "version": version}}}
                       for version, status in self.charts[name]]  # fmt: skip
            return completed(argv, {"items": records}, returncode=self.releases_rc, stderr="forbidden")
        if read == "get pods -A -o json":
            if self.pods_rc:
                return completed(argv, {"items": []}, returncode=self.pods_rc, stderr="forbidden")
            return completed(argv, {"items": self.pods})
        if read == "get replicasets -A -o json":
            return completed(argv, {"items": self.replicasets})
        if read == "get pvc -A -o json":
            items = [{"metadata": {"namespace": ns, "name": name, "annotations": self.claim_annotations},
                      "spec": {"volumeName": f"pv-{name}"}} for ns, name in self.pvcs]  # fmt: skip
            return completed(argv, {"items": items})
        # App hosting's reads (jarvis/features/app_hosting/verify.py): its bindings, and a namespace for each volume's.
        hosting = {"namespaces": [{"metadata": {"name": namespace}} for namespace in dict.fromkeys(ns for ns, _ in self.pvcs)],
                   "validatingadmissionpolicybindings": [{"metadata": {"name": name}} for name in ("app-file", "app-grants")],
                   "networkpolicies": [], "limitranges": [], "resourcequotas": [], "httproutes.gateway.networking.k8s.io": [],
                   "apps.hosting.jarvis.io": [],
                   "services": []}
        if argv[0] == "get" and argv[1] in hosting and argv[2:] == ["-A", "-o", "json"]:
            return completed(argv, {"items": hosting[argv[1]]})
        if read == "get replicationsource -A -o json":
            if self.bad_sources_json:
                return completed(argv, {"items": "unreadable"})
            source = {"metadata": {"namespace": self.source_of[0], "name": self.source_of[1], "creationTimestamp": self.source_created},
                      "spec": {"paused": self.source_paused, "restic": {"copyMethod": self.copy_method}}, "status": self.source_status}  # fmt: skip
            return completed(argv, {"items": [source] if self.source else []})
        cronjobs = {"etcd-snapshots": self.etcd, "restic-check": self.check, "restic-offsite": self.offsite}
        if argv[:2] == ["get", "cronjob"] and read == f"get cronjob {argv[2]} -n platform-backups -o json":
            return completed(argv, cronjobs[argv[2]])
        if read == "get cronjob app-grant-revoke -n platform-app-hosting -o json":
            return completed(argv, self.revoke)
        jobs = {"platform-backups": self.jobs, "platform-app-hosting": self.jobs, "app": self.movers}
        if argv[:2] == ["get", "jobs"] and read == f"get jobs -n {argv[3]} -o json":
            return completed(argv, {"items": jobs[argv[3]]})
        if read in ("get volumesnapshots -n app -o json", "get pods -n app -o json"):
            return completed(argv, {"items": self.snapshots if argv[1] == "volumesnapshots" else self.mover_pods})
        if read == "get configmap -n kube-system -l restore.jarvis.io/namespace -o json":
            return completed(argv, {"items": self.records})
        if read == f"get configmap {HOLD_NAME} -n kube-system -o json":
            if self.hold:
                return completed(argv, {"data": {"repos": "ns-app/pvc-data\n"}})
            return completed(argv, "", returncode=1, stderr=self.hold_error)
        return completed(argv, "", returncode=1, stderr=f"unexpected {argv}")


def _child(name: str, kind: str, owner: str, **status: object) -> dict:
    """An object in namespace app that owner controls."""
    return {"metadata": {"name": name, "ownerReferences": [{"kind": kind, "name": owner, "controller": True}]}, "status": status}


def _record(namespace: str, command: str | None, *, form: str = "1", core: str = "refs/tags/v0.2.0") -> dict:
    """The record of a restore of namespace that began at 09:00 on laptop."""
    return {"metadata": {"labels": {"restore.jarvis.io/namespace": namespace}},
            "data": {"format": form, "core": core, "started": "2026-10-31T09:00:00Z", "host": "laptop", "command": command}}  # fmt: skip


_STOPPED = "a restore that began at 2026-10-31T09:00:00Z on laptop is running, or stopped partway: if none runs"
# app/data synced last night, and its next sync has run since 10:59.
_RUNS_LONG = {"lastSyncTime": "2026-10-31T01:01:00Z", "nextSyncTime": "2026-11-01T01:00:00Z", "lastSyncStartTime": "2026-10-31T10:59:00Z",
              "latestMoverStatus": {"result": "Successful", "logs": "Restic completed in 6s"}}  # fmt: skip
_LONG_SYNC = "app/data: a sync has run since 2026-10-31T10:59:00Z"


def _run(root: Path, cluster: Cluster, monkeypatch: pytest.MonkeyPatch, *, kubectl=None, fetch=None, issuer=None,
         smoke: bool = False) -> int:
    """jarvis verify (--smoke if smoke) of env-test, its files written as the cluster's fields say."""
    # The kubeconfig a printed next step names is the env's own, under this home.
    monkeypatch.setenv("HOME", "/home/op")
    env_dir = write_env_marker(root, marker=cluster.repo_marker, dns_suffix="test.example", flux_git_ref="refs/heads/main",
                               flux_git_try_ref=cluster.try_ref)
    (env_dir / "ca.crt").write_text("fixture CA\n", encoding="utf-8")
    for name, text in (("switches", cluster.switches), ("apps", cluster.apps)):
        if text is not None:
            (env_dir / "values" / f"{name}.yaml").write_text(text, encoding="utf-8")
    if cluster.k3s_pin:
        with (env_dir / "values" / "cluster-vars.yaml").open("a", encoding="utf-8") as values:
            values.write(f"k3s_version: {cluster.k3s_pin}\nk3s_sha256: {'0' * 64}\n")
    monkeypatch.setattr(verify_tool, "_inventory", lambda _root, _env: {"n1": {"control_plane", "edge"}})

    def getaddrinfo(host: str, port: int, **_kwargs) -> list[tuple]:
        if host not in cluster.lan_dns:
            raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port)) for address in cluster.lan_dns[host]]

    monkeypatch.setattr(app_dns.socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(app_dns, "resolve", lambda server, name: cluster.app_dns[server] if name == "testapp.test.example" else [])
    return verify_tool.run(root, "env-test", kubectl or cluster.kubectl, fetch or cluster.fetch, issuer or cluster.issuer,
                           now=NOW, smoke=smoke)


# The line each check prints for a sound env, in verify's order; None: a check such an env does not run.
_LINES = {
    "flux": "PASS Flux Ready", "secret": "PASS backups-restic present", "roles": "PASS node roles and enablelb",
    "nodes": "PASS nodes Ready", "workloads": "PASS core workloads available", "charts": "PASS k3s charts deployed",
    "pods": "PASS pod health", "freshness": "PASS backup freshness", "check": "PASS repository integrity check",
    "offsite": None, "baseline": None, "volumes": None, "app_backups": None, "app_copies": None, "revoke": None,
    "app_dns": None,
    "https": "PASS LAN HTTPS and certificate issuer=CN = fixture-ca",
}


# What core says of a volume in a namespace it doesn't back up.
_NOT_CORES = ("app-shop/db: no ReplicationSource; core backs up only its own namespaces and listed apps: annotate the claim backup: none"
              " if that is meant, or run jarvis app remove <name> --env env-test if the env dropped the app")  # fmt: skip
# App hosting's own lines, with no app listed.
_HOSTING = {"baseline": "PASS hosted app baseline", "volumes": "PASS hosted app volumes", "app_backups": "PASS hosted app backups",
            "app_copies": "PASS hosted app LAN ports and needs", "revoke": "PASS hosted app revoked grants"}
_KUBECTL = kubectl_command(Path("/home/op/.kube/jarvis-env-test.yaml"))


def _out(**lines: str) -> str:
    """verify's whole output: each check's line for a sound env, or the line given in its place."""
    return "".join(f"{line}\n" for key, sound in _LINES.items() if (line := lines.get(key, sound)))


def test_smoke_runs_the_probes_of_each_feature_the_env_lists(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """verify --smoke skips a listed feature's probes, or runs those of a feature the env's switches don't list."""
    reported: list[list[str]] = []
    monkeypatch.setattr(verify_tool, "_report", lambda checks: reported.append([label for label, _ in checks]) or 0)
    monkeypatch.setattr(verify_tool._smoke, "open_scratch", lambda ctx: None)
    monkeypatch.setattr(verify_tool._smoke, "close_scratch", lambda ctx: None)
    assert _run(tmp_path, Cluster(switches="features: [app-dns]\n"), monkeypatch, smoke=True) == 0
    assert reported[-1] == ["smoke: Certificate from internal-ca Ready",
                            "smoke: core admission admits testapp's copy and refuses it unpinned or privileged",
                            "smoke: a new pod under default-deny is cut off from kube-dns's metrics port",
                            "smoke: a new HTTPRoute name answers at App DNS"]


def test_verify_passes_without_writes_or_secret_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """A sound env passes every check on reads alone, and the restic Secret is read for its key names only."""
    cluster = Cluster()
    assert _run(tmp_path, cluster, monkeypatch) == 0
    assert capsys.readouterr().out == _out()
    assert _verbs(cluster.calls) == {"get", "rollout status"}
    key_names = ["get", "secret", "backups-restic", "-n", "platform-backups", "-o", f"go-template={SECRET_KEYS_TEMPLATE}"]
    assert [call for call in cluster.calls if call[:3] == key_names[:3]] == [key_names] and "$k" in SECRET_KEYS_TEMPLATE


@pytest.mark.parametrize(
    ("switches", "out"),
    [
        pytest.param(None, _out(), id="no-app-dns"),
        pytest.param("features: [app-dns]\n", _out(app_dns="PASS App DNS names"), id="app-dns"),
    ],
)
def test_https_is_a_get_and_a_chain_check_on_the_env_ca_alone(tmp_path, monkeypatch, capsys, switches, out: str) -> None:
    """The canary isn't a plain GET verified on the env's CA alone at each of Traefik's addresses, with or without App DNS."""
    answers = {"curl": "testapp\n", "s_client": "CERT\n", "x509": "issuer=CN = fixture-ca\n"}
    runs: list[tuple[list[str], str | None]] = []
    monkeypatch.setattr(verify_platform, "_run", lambda argv, *, input=None, cwd=None: runs.append((list(argv), input))
                        or completed(argv, answers[argv[1] if argv[0] == "openssl" else argv[0]]))
    cluster = Cluster(switches=switches)
    assert _run(tmp_path, cluster, monkeypatch, fetch=verify_tool._fetch, issuer=verify_tool._issuer) == 0
    ca = str(tmp_path / "envs" / "env-test" / "ca.crt")
    assert runs == [run for address in ("192.0.2.10", "192.0.2.11") for run in (
        (["curl", "-fsS", "--max-time", str(verify_platform.HTTP_TIMEOUT_SECONDS), "--cacert", ca, "--resolve",
          f"testapp.test.example:443:{address}", "https://testapp.test.example/"], None),
        (["openssl", "s_client", "-connect", f"{address}:443", "-servername", "testapp.test.example", "-CAfile", ca, "-no-CApath",
          "-no-CAstore", "-verify_return_error"], ""),
        (["openssl", "x509", "-noout", "-issuer"], "CERT\n"),
    )]
    assert (capsys.readouterr().out, _verbs(cluster.calls)) == (out, {"get", "rollout status"})


# Each case: the fields it changes in a sound env, and verify's whole output.
_STATES = {
    "no-flux-objects": ({"flux_empty": True},
                        _out(flux="FAIL Flux Ready: kustomizations.kustomize.toolkit.fluxcd.io: none found")),
    "flux-not-ready": ({"flux_ready": False}, _out(flux="FAIL Flux Ready: Kustomization flux-system/flux-system: not "
                       "Ready; GitRepository flux-system/flux-system: not Ready; HelmRelease flux-system/flux-system: not Ready")),
    # A core pin move: the root source's new artifact keeps its revision, and the Kustomization
    # still reads Ready from before it.
    "flux-behind-its-artifact": ({"artifact_at": "2026-10-31T11:30:00Z"}, _out(flux="FAIL Flux Ready: Kustomization "
                                 "flux-system/flux-system: has not applied flux-system's artifact of 2026-10-31T11:30:00Z "
                                 "yet (it reconciles every 10m)")),
    # Right after core moves, the root source's artifact still holds the old core until its next interval. A new
    # tag on the same content moves only the revision; the same commit archived with other ignore rules moves only
    # the digest.
    "root-holds-old-core": ({"root_holds": {**_CORE, "revision": "v9.9.8@sha1:89abcdef0123456789abcdef0123456789abcdef"}},
                            _out(flux="FAIL Flux Ready: Kustomization flux-system/flux-system: its source "
                                 f"GitRepository/flux-system is not current: has not included core's artifact {_CORE['revision']} "
                                 f"yet; GitRepository flux-system/flux-system: has not included core's artifact {_CORE['revision']} yet")),
    "root-holds-old-core-archive": ({"root_holds": {**_CORE, "digest": "sha256:01d"}},
                                    _out(flux="FAIL Flux Ready: Kustomization flux-system/flux-system: its source "
                                         "GitRepository/flux-system is not current: has not included core's artifact "
                                         f"{_CORE['revision']} yet; GitRepository flux-system/flux-system: has not included "
                                         f"core's artifact {_CORE['revision']} yet")),
    # The root Kustomization has applied a new core ref, which the core source has not fetched yet.
    "core-source-behind-its-spec": ({"core_generation": 2}, _out(flux="FAIL Flux Ready: Kustomization flux-system/flux-system: "
                                    "its source GitRepository/flux-system is not current: its include core is not current: "
                                    "Ready for an older spec; reconciling; GitRepository flux-system/flux-system: its include core "
                                    "is not current: Ready for an older spec; reconciling; GitRepository flux-system/core: Ready "
                                    "for an older spec; reconciling")),
    # An env tried on a work branch, run from that branch's checkout, then from main's, Flux not Ready: Flux Ready names it,
    # and warns while merges to flux_git_ref's branch don't reach the env.
    "on-a-work-branch": ({"follows": "refs/heads/try", "try_ref": "refs/heads/try"},
                         _out(flux="WARN Flux Ready: the env follows refs/heads/try, not flux_git_ref refs/heads/main, so merges there,"
                              " Renovate's included, don't reach it until jarvis up --env env-test from that branch")),
    "on-a-work-branch-not-ready": ({"follows": "refs/heads/try", "flux_ready": False}, _out(flux="FAIL Flux Ready: Kustomization "
                                   "flux-system/flux-system: not Ready; GitRepository flux-system/flux-system: not Ready; HelmRelease "
                                   "flux-system/flux-system: not Ready; the env follows refs/heads/try, not flux_git_ref refs/heads/main")),
    "secret-forbidden": ({"secret_rc": 1}, _out(secret="FAIL backups-restic present: read backups-restic: forbidden")),
    "role-labels": ({"node_roles": {"control_plane"}}, _out(roles="FAIL node roles and enablelb: n1: role labels "
                    "['control_plane'] != node_roles ['control_plane', 'edge']")),
    "no-enablelb": ({"enablelb": False}, _out(roles="FAIL node roles and enablelb: enablelb nodes [] != edge nodes ['n1']")),
    # A role label that is not "true" is named, not shown as two equal lists.
    "role-label-not-true": ({"labels": {"node-role.jarvis.io/gpu": "false"}}, _out(roles="FAIL node roles and enablelb: n1: "
                            'role label node-role.jarvis.io/gpu=false, where a role\'s label is "true"')),
    "node-not-ready": ({"node_ready": False}, _out(nodes="FAIL nodes Ready: n1: not Ready")),
    "nodes-error": ({"nodes_rc": 1}, _out(roles="FAIL node roles and enablelb: list nodes: forbidden",
                    nodes="FAIL nodes Ready: list nodes: forbidden")),
    # A kubelet that has not renewed its Lease within its duration fails its node, judged by the cluster's clock,
    # kube-system's newest Lease: with none the check fails; in the last case it is a day behind, and passes.
    "kubelet-not-reported": ({"lease_renewed": "2026-10-31T11:59:00Z"}, _out(nodes="FAIL nodes Ready: n1: kubelet not "
                             "reporting since 2026-10-31T11:59:00Z, 58 s before the control plane")),
    "no-node-lease": ({"lease_renewed": None}, _out(nodes="FAIL nodes Ready: n1: kubelet has not reported")),
    "no-cluster-clock": ({"control_plane_renewed": None},
                         _out(nodes="FAIL nodes Ready: no Lease in kube-system to read the cluster's time from")),
    "no-cluster-clock-and-not-ready": ({"control_plane_renewed": None, "node_ready": False}, _out(nodes="FAIL nodes "
                                       "Ready: no Lease in kube-system to read the cluster's time from; n1: not Ready")),
    # A Lease kubectl can't read hides nothing else the check finds.
    "leases-error-and-not-ready": ({"leases_rc": 1, "node_ready": False}, _out(nodes="FAIL nodes Ready: list kube-system "
                                   "Leases: forbidden; n1: not Ready")),
    "cluster-clock-behind": ({"lease_renewed": "2026-10-30T11:59:50Z", "control_plane_renewed": "2026-10-30T12:00:00Z"},
                             _out()),
    # A node left on another k3s release, as after a core move nobody followed with jarvis up.
    "node-on-another-k3s": ({"k3s_running": "v1.35.9+k3s1"}, _out(nodes="FAIL nodes Ready: n1: runs k3s v1.35.9+k3s1, the "
                            f"env pins {verify_platform.release({})[0]}: run jarvis up --env env-test")),
    # An env that pins its own k3s release is judged by it.
    "env-pins-its-own-k3s": ({"k3s_pin": "v1.99.1+k3s1", "k3s_running": "v1.99.1+k3s1"}, _out()),
    "node-left-on-cores-k3s": ({"k3s_pin": "v1.99.1+k3s1"}, _out(nodes=f"FAIL nodes Ready: n1: runs k3s "
                               f"{verify_platform.release({})[0]}, the env pins v1.99.1+k3s1: run jarvis up --env env-test")),
    # kubectl rollout status's exit status is the verdict, and its lines say why; a workload outside core's layers is
    # not judged, and every core namespace's is.
    "core-workload-not-ready": ({"workloads": _rollouts(restic=(1, _WAITING_RESTIC, _TIMED_OUT))}, _out(workloads="FAIL core "
                                'workloads available: Deployment platform-backups/restic: Waiting for deployment "restic" '
                                "rollout to finish: 0 of 1 updated replicas are available... error: timed out waiting for "
                                "the condition")),
    "core-workloads-not-ready-in-two-namespaces": ({"workloads": _rollouts(**{"kyverno-admission-controller": (1, "Waiting "
                                                   'for deployment "kyverno-admission-controller" rollout to finish: 0 of 1 '
                                                   "updated replicas are available...\n", _TIMED_OUT)}, cache=(1, "Waiting "
                                                   "for 1 pods to be ready...\n", _TIMED_OUT))}, _out(workloads="FAIL core "
                                                   "workloads available: Deployment kyverno/kyverno-admission-controller: "
                                                   'Waiting for deployment "kyverno-admission-controller" rollout to finish: '
                                                   "0 of 1 updated replicas are available... error: timed out waiting for the "
                                                   "condition; StatefulSet platform-backups/cache: Waiting for 1 pods to be "
                                                   "ready... error: timed out waiting for the condition")),
    # kubectl refuses a workload that updates OnDelete, on stderr alone.
    "core-workload-on-delete": ({"workloads": _rollouts(cache=(1, "", "error: rollout status is only available for "
                                "RollingUpdate strategy type\n"))}, _out(workloads="FAIL core workloads available: "
                                "StatefulSet platform-backups/cache: error: rollout status is only available for "
                                "RollingUpdate strategy type")),
    # A core workload's pods are judged with it, not by pod health: its line names where and why each isn't Ready, at
    # once, as kubectl's verdict comes at once. A Deployment's are those of the ReplicaSets it owns.
    "core-workload-pods": ({"workloads": {**_rollouts(restic=(1, _WAITING_RESTIC, _TIMED_OUT), cache=(1, "Waiting for 1 pods to "
                                          "be ready...\n", _TIMED_OUT)), "agent": ("DaemonSet", "kyverno", (1, "Waiting for "
                                          'daemon set "agent" rollout to finish: 0 of 1 updated pods are available...\n',
                                          _TIMED_OUT))},
                            "replicasets": [_replicaset("restic-5d8f", "restic", namespace="platform-backups")],
                            "pods": [_pod("Pending", "2026-10-31T11:54:59Z", "ImagePullBackOff", namespace="platform-backups",
                                          name="restic-5d8f-a", node="n2", owner=("ReplicaSet", "restic-5d8f")),
                                     _pod("Pending", namespace="platform-backups", name="restic-5d8f-b",
                                          owner=("ReplicaSet", "restic-5d8f")),
                                     _pod("Running", "2026-10-30T11:00:00Z", ready="2026-10-30T11:01:00Z",
                                          namespace="platform-backups", name="restic-5d8f-c", node="n1",
                                          owner=("ReplicaSet", "restic-5d8f")),
                                     _pod("Running", waiting="CrashLoopBackOff", namespace="platform-backups", name="cache-0",
                                          node="n1", owner=("StatefulSet", "cache")),
                                     _pod("Running", unready="2026-10-31T11:54:59Z", name="agent-x", node="n1",
                                          owner=("DaemonSet", "agent"))]},
                           _out(workloads="FAIL core workloads available: Deployment platform-backups/restic: Waiting for "
                                'deployment "restic" rollout to finish: 0 of 1 updated replicas are available... error: timed '
                                "out waiting for the condition (n2: ImagePullBackOff, unscheduled: Pending); StatefulSet "
                                "platform-backups/cache: Waiting for 1 pods to be ready... error: timed out waiting for the "
                                "condition (n1: CrashLoopBackOff); DaemonSet kyverno/agent: Waiting for daemon set \"agent\" "
                                "rollout to finish: 0 of 1 updated pods are available... error: timed out waiting for the "
                                "condition (n1: not Ready since 2026-10-31T11:54:59Z)")),
    "core-namespaces-unreadable": ({"namespaces_rc": 1}, _out(workloads="FAIL core workloads available: list core "
                                   "namespaces: forbidden", pods="FAIL pod health: list core namespaces: forbidden",
                                   freshness="FAIL backup freshness: list core namespaces: forbidden")),
    # A chart's latest Helm release is judged, by its version as a number, and nothing else: under failurePolicy retry
    # its Job completes and the HelmChart reads not Failed while the upgrade fails. Its Job's logs say why.
    "k3s-chart-upgrade-failed": ({"charts": _charts(traefik=[("9", "deployed"), ("10", "failed")])}, _out(charts="FAIL k3s "
                                 "charts deployed: HelmChart kube-system/traefik: its Helm release's revision 10 is failed; "
                                 f"read its Job's logs: {_KUBECTL} logs job/helm-install-traefik -n kube-system")),
    "k3s-chart-older-revision-failed": ({"charts": _charts(traefik=[("9", "failed"), ("10", "deployed")])}, _out()),
    "k3s-chart-upgrading": ({"charts": _charts(traefik=[("2", "deployed"), ("3", "pending-upgrade")])}, _out(charts="FAIL "
                            "k3s charts deployed: HelmChart kube-system/traefik: its Helm release's revision 3 is "
                            f"pending-upgrade; read its Job's logs: {_KUBECTL} logs job/helm-install-traefik -n kube-system")),
    "k3s-charts-failed": ({"charts": _charts(traefik=[("2", "failed")], **{"traefik-crd": [("2", "failed")]})},
                          _out(charts="FAIL k3s charts deployed: HelmChart kube-system/traefik-crd: its Helm release's "
                               f"revision 2 is failed; read its Job's logs: {_KUBECTL} logs job/helm-install-traefik-crd -n "
                               "kube-system; HelmChart kube-system/traefik: its Helm release's revision 2 is failed; read "
                               f"its Job's logs: {_KUBECTL} logs job/helm-install-traefik -n kube-system")),
    "k3s-chart-not-installed": ({"charts": _charts(traefik=[])}, _out(charts="FAIL k3s charts deployed: HelmChart "
                                "kube-system/traefik: no Helm release yet; read its Job's logs: "
                                f"{_KUBECTL} logs job/helm-install-traefik -n kube-system")),
    # A new chart helm-controller has made no Job for yet: no release, and no Job to name.
    "k3s-chart-not-run-yet": ({"charts": _charts(traefik=[]), "chart_jobs": False}, _out(charts="FAIL k3s charts deployed: "
                              "HelmChart kube-system/traefik: no Helm release yet")),
    # A chart that installs into another namespace keeps its release there, and its Job in its own.
    "k3s-chart-in-its-target-namespace": ({"chart_target": "traefik-system"}, _out()),
    "k3s-chart-in-its-target-namespace-failed": ({"chart_target": "traefik-system", "charts": _charts(traefik=[("2", "failed")])},
                                                 _out(charts="FAIL k3s charts deployed: HelmChart kube-system/traefik: its "
                                                      "Helm release's revision 2 is failed; read its Job's logs: "
                                                      f"{_KUBECTL} logs job/helm-install-traefik -n kube-system")),
    "k3s-charts-unreadable": ({"charts_rc": 1}, _out(charts="FAIL k3s charts deployed: list HelmCharts: forbidden")),
    "k3s-chart-releases-unreadable": ({"releases_rc": 1}, _out(charts="FAIL k3s charts deployed: list kube-system/traefik-crd's Helm releases: forbidden")),
    "workloads-unreadable": ({"workloads_rc": 1}, _out(workloads="FAIL core workloads available: list deployments,statefulsets,daemonsets: forbidden",
                                                       pods="FAIL pod health: list deployments,statefulsets,daemonsets: forbidden")),
    "pods-error": ({"pods_rc": 1}, _out(pods="FAIL pod health: list pods: forbidden")),
    # A crash loop, or a pod not Ready for five minutes, fails in core's namespaces, k3s's and Flux's among them, and says
    # what its container waits on; a pull that failed a moment ago is tried again. Its spec is never printed.
    "crashloop": ({"pods": [_pod("Running", waiting="CrashLoopBackOff")]}, _out(pods="FAIL pod health: kyverno/web: CrashLoopBackOff")),
    "image-pull": ({"pods": [_pod("Pending", "2026-10-31T11:54:59Z", "ImagePullBackOff", namespace="kube-system")]},
                   _out(pods="FAIL pod health: kube-system/web: ImagePullBackOff")),
    "image-pull-just-failed": ({"pods": [_pod("Pending", waiting="ErrImagePull")]}, _out()),
    "container-config": ({"pods": [_pod("Pending", "2026-10-31T11:54:59Z", "CreateContainerConfigError", namespace="flux-system")]},
                         _out(pods="FAIL pod health: flux-system/web: CreateContainerConfigError")),
    # While an init container is stuck, the pod's own container only waits for it.
    "init-container": ({"pods": [_pod("Pending", "2026-10-31T11:54:59Z", "PodInitializing", init="ImagePullBackOff")]},
                       _out(pods="FAIL pod health: kyverno/web: ImagePullBackOff")),
    "pending-past-grace": ({"pods": [_pod("Pending", "2026-10-31T11:54:59Z")]}, _out(pods="FAIL pod health: kyverno/web: Pending")),
    "pending-in-grace": ({"pods": [_pod("Pending", "2026-10-31T11:56:00Z")]}, _out()),
    "pending-no-timestamp": ({"pods": [_pod("Pending", None)]}, _out(pods="FAIL pod health: kyverno/web: Pending")),
    "not-ready-past-grace": ({"pods": [_pod("Running", unready="2026-10-31T11:54:59Z")]},
                             _out(pods="FAIL pod health: kyverno/web: not Ready since 2026-10-31T11:54:59Z")),
    "not-ready-in-grace": ({"pods": [_pod("Running", "2026-10-30T11:00:00Z", unready="2026-10-31T11:56:00Z")]}, _out()),
    "ready-for-a-day": ({"pods": [_pod("Running", "2026-10-30T11:00:00Z", ready="2026-10-30T11:01:00Z")]}, _out()),
    # A finished Job's pod is never Ready again, and a deleted one is on its way out.
    "finished-or-going": ({"pods": [_pod("Succeeded", unready="2026-10-31T09:00:00Z"), _pod("Failed", unready="2026-10-31T09:00:00Z"),
                                    _pod("Running", unready="2026-10-31T09:00:00Z", deleted="2026-10-31T09:00:00Z")]}, _out()),
    # Anywhere else a pod is its app's own business: the same states warn, and so does a workload whose pods the API
    # server refuses, which leaves no pod to read. A Deployment between two replicas isn't refused.
    "app-pods": ({"pods": [_pod("Running", waiting="CrashLoopBackOff", namespace="app-shop", owner=("DaemonSet", "web")),
                           _pod("Running", unready="2026-10-31T11:54:59Z", namespace="by-hand")]},
                 _out(pods="WARN pod health: app-shop/web: CrashLoopBackOff; by-hand/web: not Ready since 2026-10-31T11:54:59Z")),
    "app-pods-refused": ({"app_workloads": [_workload("Deployment", 1, 1, 'pods "web-1" is forbidden:\n  exceeded quota: app')]},
                         _out(pods='WARN pod health: Deployment app-shop/web: pods "web-1" is forbidden: exceeded quota: app')),
    "app-set-without-its-pods": ({"app_workloads": [_workload("StatefulSet", 2, 1)]}, _out(
                                 pods="WARN pod health: StatefulSet app-shop/web: 1 of 2 pods made; its events say whether one was refused")),
    "app-workloads-sound": ({"app_workloads": [_workload("StatefulSet", 1, 1), _workload("Deployment", 2, 1),
                                               _workload("StatefulSet", 3, 1, created="2026-10-31T11:59:00Z")]}, _out()),
    # kubectl rollout status judges core's labelled namespaces; nothing else reads a refusal in the other two.
    "core-pods-refused": ({"app_workloads": [_workload("Deployment", 1, 0, "denied", namespace="flux-system")]},
                          _out(pods="FAIL pod health: Deployment flux-system/web: denied")),
    # Core's own problem is the line: an app's never turns into a FAIL beside it.
    "core-and-app-pods": ({"pods": [_pod("Running", waiting="CrashLoopBackOff", namespace="app-shop"),
                                    _pod("Running", waiting="CrashLoopBackOff")]},
                          _out(pods="FAIL pod health: kyverno/web: CrashLoopBackOff")),
    # Pod health still judges a pod no core workload owns: a bare one, a Job's, one of a ReplicaSet no Deployment owns, one
    # a workload owns but doesn't control, and a workload's in k3s's and Flux's namespaces, where kubectl rollout status
    # judges none.
    "pods-no-core-workload-owns": ({"replicasets": [_replicaset("web-6c4f"), _replicaset("web-6c4f", "web", namespace="app")],
                                    "pods": [_pod("Running", waiting="CrashLoopBackOff", name="web-6c4f-d",
                                                  owner=("ReplicaSet", "web-6c4f")),
                                             _pod("Running", waiting="CrashLoopBackOff", name="sync-1-e", owner=("Job", "sync-1")),
                                             _pod("Running", waiting="CrashLoopBackOff", namespace="kube-system",
                                                  name="svclb-traefik-f", owner=("DaemonSet", "svclb-traefik")),
                                             _pod("Running", waiting="CrashLoopBackOff", name="by-hand"),
                                             _pod("Running", waiting="CrashLoopBackOff", name="adopted",
                                                  owner=("DaemonSet", "agent"), controller=False)]},
                                   _out(pods="FAIL pod health: kube-system/svclb-traefik-f: CrashLoopBackOff; kyverno/adopted: "
                                        "CrashLoopBackOff; kyverno/by-hand: CrashLoopBackOff; kyverno/sync-1-e: CrashLoopBackOff; "
                                        "kyverno/web-6c4f-d: CrashLoopBackOff")),
    "no-source": ({"source": False}, _out(freshness="FAIL backup freshness: app/data: no ReplicationSource")),
    # Synced at 12:01 two days ago, due at 12:01 yesterday: stale a day after that, two scheduled starts after the
    # sync, VolSync's own deadline. A minute inside it passes; a minute past fails, naming the latest mover's result and
    # the last line of its log. A sync's own length counts: an hourly sync that took 41 minutes is due again 19 later.
    "source-one-run-behind": ({"source_status": {"lastSyncTime": "2026-10-29T12:01:00Z", "nextSyncTime": "2026-10-30T12:01:00Z"}},
                              _out()),
    "long-sync-counts-its-length": ({"source_status": {"lastSyncTime": "2026-10-31T10:41:00Z", "nextSyncTime":
                                     "2026-10-31T11:00:00Z", "lastSyncDuration": "41m0.5s"}}, _out()),
    "stale-source": ({"source_status": {"lastSyncTime": "2026-10-29T12:01:00Z", "nextSyncTime": "2026-10-30T12:00:00Z",
                                        "latestMoverStatus": {"result": "Failed", "logs": "Fatal: unable to open repository\n"}}},
                     _out(freshness="FAIL backup freshness: app/data: last sync 2026-10-29T12:01:00Z is stale; latest mover "
                          "Failed: Fatal: unable to open repository")),
    "no-next-sync": ({"source_status": {"lastSyncTime": "2026-10-31T01:01:00Z"}}, _out(freshness="FAIL backup freshness: "
                     "app/data: synced at 2026-10-31T01:01:00Z, and VolSync has no next sync scheduled")),
    "unreadable-sync-time": ({"source_status": {"lastSyncTime": "2026-10-31T01:01:00Z", "nextSyncTime": "soon"}},
                             _out(freshness="FAIL backup freshness: app/data: invalid timestamp 'soon'")),
    # VolSync starts a new source's first sync at once, as on a restored volume: it passes with a note until its mover
    # fails, or until a day after the source was made, since a first sync that never starts never fails either.
    "first-sync-pending": ({"source_status": {}, "source_created": "2026-10-30T12:01:00Z"},
                           _out(freshness="PASS backup freshness (app/data first sync pending)")),
    "first-sync-never-started": ({"source_status": {}}, _out(freshness="FAIL backup freshness: app/data: first sync not "
                                 "started, source made at 2026-10-30T11:59:00Z; latest mover no mover result yet")),
    # Its first sync passes while it runs, for up to a day; it fails once its mover failed, VolSync reports an error,
    # or a day has passed, a mover that is never admitted or placed being one that never fails.
    "first-sync-in-progress": ({"source_status": {"lastSyncStartTime": "2026-10-31T11:01:00Z"}},
                               _out(freshness="PASS backup freshness (app/data first sync in progress)")),
    # A mover that can't write its first backup retries for a while before VolSync calls it failed: each attempt so far warns.
    "first-sync-attempts-failing": ({"source_status": {"lastSyncStartTime": "2026-10-31T11:55:00Z"}, "movers": [
                                     _job("other", "volsync-src-other", "2026-10-31T11:59:00Z", kind="ReplicationSource", failed=9),
                                     _job("data", "volsync-src-data", "2026-10-31T11:55:00Z", kind="ReplicationSource", failed=6)]},
                                    _out(freshness="WARN backup freshness: app/data first sync in progress, 6 failed attempts so far; "
                                         f"read its logs: {_KUBECTL} logs job/volsync-src-data -n app")),
    "first-sync-first-attempt": ({"source_status": {"lastSyncStartTime": "2026-10-31T11:55:00Z"}, "movers": [
                                  _job("data", "volsync-src-data", "2026-10-31T11:55:00Z", kind="ReplicationSource")]},
                                 _out(freshness="PASS backup freshness (app/data first sync in progress)")),
    "first-sync-stalled": ({"source_status": {"lastSyncStartTime": "2026-10-30T11:59:00Z"}}, _out(freshness="FAIL backup "
                           "freshness: app/data: first sync running since 2026-10-30T11:59:00Z; latest mover no mover result yet")),
    "first-sync-failed": ({"source_status": {"lastSyncStartTime": "2026-10-31T11:00:00Z", "latestMoverStatus": {
                           "result": "Failed", "logs": "=== Starting backup ===\nFatal: wrong password or no key found\n"}}},
                          _out(freshness="FAIL backup freshness: app/data: first sync running since 2026-10-31T11:00:00Z; "
                               "latest mover Failed: Fatal: wrong password or no key found")),
    "first-sync-error": ({"source_status": {"lastSyncStartTime": "2026-10-31T11:00:00Z", "conditions": [{
                          "type": "Synchronizing", "status": "False", "reason": "Error",
                          "message": 'Secret "restic-data" not found'}]}},
                         _out(freshness="FAIL backup freshness: app/data: first sync running since 2026-10-31T11:00:00Z; "
                              'Synchronizing False: Secret "restic-data" not found; latest mover no mover result yet')),
    # Any sync that has run for over an hour warns, with the reason its snapshot or its mover's pod gives, if one does.
    "sync-over-an-hour": ({"source_status": _RUNS_LONG}, _out(freshness=(
                          f"WARN backup freshness: {_LONG_SYNC}: latest mover Successful: Restic completed in 6s"))),
    "sync-with-no-snapshot-controller": ({"source_status": _RUNS_LONG, "copy_method": "Snapshot", "snapshots": [_child(
                                          "volsync-data-src", "ReplicationSource", "data")]}, _out(freshness=(
                                         f"WARN backup freshness: {_LONG_SYNC}: VolumeSnapshot volsync-data-src has no status, so no snapshot"
                                         " controller runs"))),
    "sync-with-a-failed-snapshot": ({"source_status": _RUNS_LONG, "copy_method": "Snapshot", "snapshots": [_child(
                                     "volsync-data-src", "ReplicationSource", "data", error={"message": "no class for this driver"}),
                                     _child("volsync-other-src", "ReplicationSource", "other")]}, _out(freshness=(
                                    f"WARN backup freshness: {_LONG_SYNC}: VolumeSnapshot volsync-data-src: no class for this driver"))),
    "sync-with-an-unplaced-mover": ({"source_status": _RUNS_LONG, "movers": [
                                     _job("data", "volsync-src-data", "2026-10-31T10:59:00Z", kind="ReplicationSource")],
                                     "mover_pods": [_child("volsync-src-data-x", "Job", "volsync-src-data", conditions=[
                                         {"type": "PodScheduled", "status": "False", "message": "0/1 nodes are available"}])]},
                                    _out(freshness=(f"WARN backup freshness: {_LONG_SYNC}: pod volsync-src-data-x can't be scheduled: 0/1"
                                                    " nodes are available"))),
    # An empty volume's backup stores nothing and says Successful.
    "empty-volume": ({"source_status": {"lastSyncTime": "2026-10-31T01:01:00Z", "nextSyncTime": "2026-11-01T01:00:00Z", "latestMoverStatus": {
                      "result": "Successful", "logs": "== Directory is empty skipping backup ==="}}}, _out(freshness=(
                     "PASS backup freshness (app/data is empty, so its last backup stored nothing)"))),
    # A paused source fails at once, synced or not; one its claim's backup: paused annotation pauses, with no restore's record, names the undo.
    "paused-by-its-claim": ({"source_paused": True, "claim_annotations": {"backup": "paused"}}, _out(freshness=(
                            "FAIL backup freshness: app/data: backups paused by its claim's annotation backup: paused, "
                            f"and no restore's record lists it; to resume them, {_KUBECTL} annotate pvc data -n app backup-"))),
    # A restore's record comes first, so its paused claims are never told to resume.
    "stopped-restore": ({"source_paused": True, "claim_annotations": {"backup": "paused"}, "records": [_record("app", "--namespace app")]},
                        _out(freshness=f"FAIL backup freshness: app: {_STOPPED}, jarvis restore --namespace app --env env-test finishes it")),
    "stopped-restore-under-a-hold": ({"source_paused": True, "hold": True, "records": [_record("app", "--all"), _record("b", "--all")]}, _out(
                                     freshness=(f"FAIL backup freshness: app: {_STOPPED}, jarvis restore --all --env env-test finishes it; b:"
                                                f" {_STOPPED}, jarvis restore --all --env env-test finishes it; backup rebuild hold is present,"
                                                " so every source is paused: run jarvis restore --all --env env-test"))),
    "stopped-restore-of-another-core": ({"records": [_record("app", None, form="2", core="refs/tags/v9.0.0")]}, _out(
                                        freshness=(f"FAIL backup freshness: app: {_STOPPED}, finish it with core refs/tags/v9.0.0, which wrote its"
                                                   " record"))),
    "paused": ({"source_paused": True, "source_status": {}}, _out(freshness="FAIL backup freshness: app/data: backups paused")),
    "sources-not-json": ({"bad_sources_json": True}, _out(freshness="FAIL backup freshness: list ReplicationSources: invalid items")),
    # The hold is read first: it pauses every source, and its line says what lifts it.
    "rebuild-hold": ({"hold": True, "source_paused": True}, _out(freshness="FAIL backup freshness: backup rebuild hold is "
                     "present, so every source is paused: run jarvis restore --all --env env-test")),
    "hold-unreadable": ({"hold_error": "Error from server (Forbidden): configmaps is forbidden"},
                        _out(freshness="FAIL backup freshness: read backup rebuild hold: Error from server (Forbidden): "
                             "configmaps is forbidden")),
    # A listed feature's checks run, each on its own line, and app hosting's with no app listed; an app the env lists
    # but whose feature it doesn't adds none, and core judges its volumes.
    "app-hosting-with-no-app": ({"switches": "features: [app-hosting]\n"}, _out(**_HOSTING)),
    "an-app-without-app-hosting": ({"apps": "apps:\n  shop:\n    version: v1.0.0\n", "pvcs": [("app", "data"), ("app-shop", "db")]},
                                   _out(freshness=f"WARN backup freshness: {_NOT_CORES}")),
    # A namespace that is neither core's nor a listed app's is the operator's own, whatever its name: its volumes only warn, with
    # what core's say beside them, and a volume of core's that fails still fails.
    "hand-made-app-namespace": ({"switches": "features: [app-hosting]\n", "pvcs": [("app", "data"), ("app-shop", "db")],
                                 "source_status": {}, "source_created": "2026-10-30T12:01:00Z"},
                                _out(**_HOSTING, freshness=f"WARN backup freshness: {_NOT_CORES}; app/data first sync pending")),
    "hand-made-with-its-own-backups": ({"core": ("kyverno", "platform-backups"), "source_paused": True}, _out(freshness=(
                                       f"WARN backup freshness: app/data: backups paused; {_NOT_CORES.partition('; ')[2]}"))),
    # The warning holds back nothing: the etcd copy's failure is still the line.
    "hand-made-beside-a-failed-etcd-copy": ({"pvcs": [("app", "data"), ("app-shop", "db")], "etcd": _cronjob(
                                             "15 * * * *", "2026-10-31T10:16:00Z", "2026-10-31T11:15:00Z")},
                                            _out(freshness="FAIL backup freshness: etcd snapshot copy: its latest run failed; no Job of "
                                                 "etcd-snapshots is left to read; its next run's logs will say")),
    "hand-made-and-cores": ({"source": False, "pvcs": [("app-shop", "db"), ("app", "data")]},
                            _out(freshness="FAIL backup freshness: app/data: no ReplicationSource")),
    # The job that stops what a removed grant no longer admits is judged as a backup job is: every 5 minutes, now 12:00.
    "revoke-job-failed": ({"switches": "features: [app-hosting]\n", "revoke": _cronjob("*/5 * * * *", "2026-10-31T11:50:04Z",
                           "2026-10-31T11:55:00Z"), "jobs": [_job("app-grant-revoke", "app-grant-revoke-2", "2026-10-31T11:55:00Z")]},
                          _out(**{**_HOSTING, "revoke": "FAIL hosted app revoked grants: app-grant-revoke: its latest run failed; read its "
                                  f"logs: {_KUBECTL} logs job/app-grant-revoke-2 -n platform-app-hosting"})),
    "revoke-job-new": ({"switches": "features: [app-hosting]\n", "revoke": _cronjob("*/5 * * * *", None,
                        created="2026-10-31T11:58:00Z")}, _out(**{**_HOSTING, "revoke": "PASS hosted app revoked grants (app-grant-revoke "
                       "first run due at */5 * * * * (UTC))"})),
    # App DNS's check asks App DNS itself at every edge address: one that answers with no address or another one, or is
    # silent beside one that answers, fails. Silence at each only warns: a network that keeps this machine from port 53
    # looks the same.
    "app-dns-silent-at-one-edge": ({"switches": "features: [app-dns]\n", "app_dns": {"192.0.2.10": ["192.0.2.10"], "192.0.2.11": None}},
                                   _out(app_dns="FAIL App DNS names: no answer for testapp.test.example at 192.0.2.11: check the pods "
                                        "in platform-app-dns, and that this machine reaches port 53 there")),
    "app-dns-silent": ({"switches": "features: [app-dns]\n", "app_dns": {"192.0.2.10": None, "192.0.2.11": None}, "lan_dns": {}},
                       _out(app_dns="WARN App DNS names: no answer for testapp.test.example at 192.0.2.10, 192.0.2.11: check the pods "
                            "in platform-app-dns, and that this machine reaches port 53 there")),
    "app-dns-knows-no-name": ({"switches": "features: [app-dns]\n", "app_dns": {"192.0.2.10": [], "192.0.2.11": []}},
                              _out(app_dns="FAIL App DNS names: at 192.0.2.10, testapp.test.example is nothing, not Traefik's 192.0.2.10, "
                                   "192.0.2.11; at 192.0.2.11, testapp.test.example is nothing, not Traefik's 192.0.2.10, 192.0.2.11")),
    "app-dns-answers-elsewhere": ({"switches": "features: [app-dns]\n", "app_dns": {
                                   "192.0.2.10": ["192.0.2.10", "198.51.100.7"], "192.0.2.11": ["192.0.2.11"]}},
                                  _out(app_dns="FAIL App DNS names: at 192.0.2.10, testapp.test.example is 192.0.2.10, 198.51.100.7, "
                                       "not Traefik's 192.0.2.10, 192.0.2.11")),
    # What this controller's own resolver says is the network's, so it is a note: nothing yet, or another address.
    "app-dns-not-asked-from-here": ({"switches": "features: [app-dns]\n", "lan_dns": {}}, _out(app_dns="PASS App DNS names "
                                    "(testapp.test.example resolves to nothing on this machine, whose DNS doesn't ask App DNS)")),
    "app-dns-elsewhere-from-here": ({"switches": "features: [app-dns]\n", "lan_dns": {"testapp.test.example": {"198.51.100.7"}}},
                                    _out(app_dns="PASS App DNS names (testapp.test.example resolves to 198.51.100.7 on this "
                                         "machine, whose DNS doesn't ask App DNS)")),
    # Every note in the check's one line.
    "notes-together": ({"source_status": {}, "source_created": "2026-10-30T12:01:00Z", "etcd": _cronjob("15 * * * *", None)},
                       _out(freshness="PASS backup freshness "
                       "(app/data first sync pending; etcd snapshot copy first run due at 15 * * * * (UTC))")),
    "offsite-fresh": ({"switches": "features: [offsite-backup-copy]\n"}, _out(offsite="PASS off-host copy")),
    "certificate-rejected": ({"canary": (1, "certificate rejected")}, _out(https="FAIL LAN HTTPS and certificate: "
                             "testapp.test.example at 192.0.2.10: certificate rejected; testapp.test.example at 192.0.2.11: "
                             "certificate rejected")),
    # A second edge node that doesn't answer fails, whatever the first does.
    "one-edge-silent": ({"canary": (1, "timed out"), "broken": "192.0.2.11"},
                        _out(https="FAIL LAN HTTPS and certificate: testapp.test.example at 192.0.2.11: timed out")),
    "chain-unverified": ({"issued": (1, "verify error:num=19:self signed certificate"), "broken": "192.0.2.11"},
                         _out(https="FAIL LAN HTTPS and certificate: testapp.test.example at 192.0.2.11: certificate chain: verify "
                              "error:num=19:self signed certificate")),
    "wrong-canary": ({"canary": (0, "not-the-canary\n"), "broken": "192.0.2.10"},
                     _out(https="FAIL LAN HTTPS and certificate: testapp.test.example at 192.0.2.10: unexpected body")),
    "traefik-unreadable": ({"traefik_rc": 1}, _out(https="FAIL LAN HTTPS and certificate: Service kube-system/traefik: forbidden")),
    "no-edge-address": ({"edges": []}, _out(https="FAIL LAN HTTPS and certificate: Service kube-system/traefik has no LoadBalancer address")),
}


@pytest.mark.parametrize(("knobs", "out"), _STATES.values(), ids=_STATES)
def test_each_standing_state_prints_its_line(tmp_path, monkeypatch, capsys, knobs: dict, out: str) -> None:
    """A standing check prints other than its one PASS, WARN or FAIL line, writes, or a FAIL exits 0."""
    cluster = Cluster(**knobs)
    assert _run(tmp_path, cluster, monkeypatch) == int("FAIL " in out)
    assert capsys.readouterr().out == out
    assert _verbs(cluster.calls) <= {"get", "rollout status"}


@pytest.mark.parametrize(
    ("server", "answers"),
    [
        pytest.param("192.0.2.10", ["192.0.2.10"], id="an-address"),
        pytest.param(dns.rcode.NXDOMAIN, [], id="no-such-name"),
        pytest.param(dns.rcode.SERVFAIL, [], id="server-failure"),
        pytest.param(dns.rcode.REFUSED, [], id="refused"),
        pytest.param(dns.exception.Timeout(), None, id="nothing-answers"),
        pytest.param(OSError(errno.ENETUNREACH, "Network is unreachable"), None, id="no-route"),
    ],
)
def test_app_dns_that_answers_is_told_from_silence(monkeypatch, server, answers: list[str] | None) -> None:
    """An App DNS that answers without an address reads as a network that keeps this machine from it, or the other way round."""
    clock = [0.0]
    monkeypatch.setattr(dns.resolver, "time", SimpleNamespace(time=lambda: clock[0], sleep=lambda seconds: None))

    def udp(query, _where, timeout: float, **_kwargs):
        if isinstance(server, Exception):
            clock[0] += timeout
            raise server
        response = dns.message.make_response(query)
        if isinstance(server, str):
            response.answer.append(dns.rrset.from_text(query.question[0].name, 30, "IN", "A", server))
        else:
            response.set_rcode(server)
        return dns.message.from_wire(response.to_wire())

    monkeypatch.setattr(dns.query, "udp", udp)
    assert app_dns._answers("192.0.2.10", "testapp.test.example") == answers


@pytest.mark.parametrize(("checks", "label", "pvcs", "knobs", "outcome"), [
    pytest.param(verify_backups.backups_checks, "backup freshness", [("app", "data"), ("app-shop", "db")], {}, None, id="left-to-app-hosting"),
    # Once it has a source, a listed app's backup is core's to judge, and fails as core's own does.
    pytest.param(verify_backups.backups_checks, "backup freshness", [("app-shop", "db")], {"source_of": ("app-shop", "db"),
                 "source_paused": True}, "app-shop/db: backups paused", id="listed-app-failing"),
    pytest.param(verify_apps.apps_checks, "hosted app volumes", [("app", "data"), ("app-hand-made", "data")],
                 {"claim_annotations": {"backup": "none"}}, None, id="unlisted-namespace"),
    pytest.param(verify_apps.apps_checks, "hosted app volumes", [("app", "data"), ("app-shop", "data")], {"claim_annotations": {"backup": "none"}},
                 "app-shop/data: annotated backup: none, and the app file does not declare them backup: false", id="listed-app"),
])  # fmt: skip
def test_a_listed_apps_volumes_are_app_hostings_to_judge(tmp_path: Path, checks, label: str, pvcs: list[tuple[str, str]],
                                                        knobs: dict, outcome: str | None) -> None:
    """Core's backup check and hosted app volumes judge the wrong volumes: a listed app's goes to both or neither, its failing backup only warns, or an unlisted app- volume with no source passes."""
    env_dir = write_env_marker(tmp_path, dns_suffix="test.example")
    (env_dir / "values" / "switches.yaml").write_text("features: [app-hosting]\n", encoding="utf-8")
    (env_dir / "values" / "apps.yaml").write_text("repository: https://example.invalid/o/apps\napps:\n  shop:\n    version: v1.0.0\n",
                                                  encoding="utf-8")
    cluster = Cluster(pvcs=pvcs, **knobs)
    ctx = Context(tmp_path, "env-test", cluster.kubectl, {"dns_suffix": "test.example"}, NOW, {})
    [check] = [check for _order, name, check in checks(ctx) if name == label]
    try:
        judged = check()
    except CheckError as exc:
        judged = str(exc)
    assert judged == outcome


_FAILED = f"{{what}}: its latest run failed; read its logs: {_KUBECTL} logs job/restic-check-2 -n platform-backups"


@pytest.mark.parametrize(
    ("last", "scheduled", "active", "suspend", "jobs", "result"),
    [
        pytest.param("2026-10-31T10:05:00Z", "2026-10-31T10:00:00Z", False, False, 2, None, id="latest-run-succeeded"),
        # A manual run's success, with no scheduled run yet.
        pytest.param("2026-10-31T10:05:00Z", None, False, False, 2, None, id="manual-run-only"),
        # A run in progress passes: its activeDeadlineSeconds bounds it.
        pytest.param("2026-10-31T10:05:00Z", "2026-10-31T11:00:00Z", True, False, 2, None, id="next-run-in-progress"),
        pytest.param("2026-10-31T10:05:00Z", "2026-10-31T11:00:00Z", False, False, 2, _FAILED, id="latest-run-failed"),
        pytest.param(None, "2026-10-31T11:00:00Z", False, False, 2, _FAILED, id="first-run-failed"),
        pytest.param("2026-10-31T10:05:00Z", "2026-10-31T11:00:00Z", False, False, 0, "{what}: its latest run failed; no Job "
                     "of restic-check is left to read; its next run's logs will say", id="no-job-left"),
        pytest.param(None, None, False, False, 0, "note: {what} first run due at 30 6 * * 3 (UTC)", id="first-run-due"),
        pytest.param(None, "2026-10-31T11:00:00Z", True, False, 2, "note: {what} first run in progress",
                     id="first-run-in-progress"),
        pytest.param("2026-10-31T10:05:00Z", "2026-10-31T10:00:00Z", False, True, 2, "{what}: CronJob restic-check is "
                     f"suspended; resume it: {_KUBECTL} patch cronjob restic-check -n platform-backups --type merge -p "
                     "'{{\"spec\":{{\"suspend\":false}}}}'", id="suspended"),
    ],
)  # fmt: skip
def test_a_backup_job_is_judged_by_its_cronjob_status(monkeypatch, last, scheduled, active: bool, suspend: bool, jobs: int,
                                                       result: str | None) -> None:
    """A backup CronJob's verdict ignores its latest run, a failed or suspended one passes, or its line doesn't name the failed Job or the resume."""
    monkeypatch.setenv("HOME", "/home/op")
    owned = [_job("restic-check", f"restic-check-{n}", f"2026-10-31T{9 + n}:00:00Z") for n in range(1, jobs + 1)]
    cluster = Cluster(check=_cronjob("30 6 * * 3", last, scheduled, "restic-check" if active else None, suspend),
                      jobs=[*owned, _job("other", "other-3", "2026-10-31T11:30:00Z")])  # fmt: skip
    what = "repository check"
    if result is None or result.startswith("note: "):
        assert verify_backups.check_repository_integrity(cluster.kubectl, env="env-test", now=NOW) == (result and result[6:].format(
            what=what))
        return
    with pytest.raises(verify_backups.CheckError) as raised:
        verify_backups.check_repository_integrity(cluster.kubectl, env="env-test", now=NOW)
    assert str(raised.value) == result.format(what=what)


@pytest.mark.parametrize(
    ("schedule", "last", "scheduled", "active", "created", "since"),
    [
        # Hourly at :15, now 12:00. A success at 10:16 has one run due after it, and one at 09:16 two.
        pytest.param("15 * * * *", "2026-10-31T10:16:00Z", "2026-10-31T10:15:00Z", None, "2026-10-01T00:00:00Z", None,
                     id="one-run-due"),
        pytest.param("15 * * * *", "2026-10-31T09:16:00Z", "2026-10-31T09:15:00Z", None, "2026-10-01T00:00:00Z",
                     "2026-10-31T09:16:00Z", id="no-longer-scheduled"),
        pytest.param("15 * * * *", "2026-10-31T08:16:00Z", "2026-10-31T09:15:00Z", "etcd-snapshots", "2026-10-01T00:00:00Z",
                     "2026-10-31T08:16:00Z", id="a-run-that-hangs"),
        # A cluster that was off runs what it missed once it is back.
        pytest.param("15 * * * *", "2026-10-30T20:16:00Z", "2026-10-31T11:15:00Z", "etcd-snapshots", "2026-10-01T00:00:00Z",
                     None, id="catching-up"),
        # Weekly until today: the daily schedule had runs due that Kubernetes never planned.
        pytest.param("0 4 * * *", "2026-10-28T04:10:00Z", "2026-10-28T04:00:00Z", None, "2026-10-01T00:00:00Z",
                     "2026-10-28T04:10:00Z", id="schedule-made-more-frequent"),
        pytest.param("15 * * * *", None, None, None, "2026-10-31T10:14:00Z", "it was made at 2026-10-31T10:14:00Z",
                     id="never-scheduled"),
        # Kubernetes reads ? as *, and names; 31 February never comes, so only its last run can be judged.
        pytest.param("15 * ? * SUN-SAT", "2026-10-31T09:16:00Z", "2026-10-31T09:15:00Z", None, "2026-10-01T00:00:00Z",
                     "2026-10-31T09:16:00Z", id="kubernetes-spelling"),
        pytest.param("0 0 31 2 *", "2026-01-01T00:00:00Z", None, None, "2025-10-01T00:00:00Z", None, id="never-due"),
    ],
)  # fmt: skip
def test_a_backup_job_goes_stale_once_two_runs_were_due_since_its_last_success(monkeypatch, schedule: str, last, scheduled,
                                                                              active, created: str, since: str | None) -> None:
    """A backup CronJob that stopped being scheduled, or whose run hangs, passes, or one a single run behind or catching up fails."""
    monkeypatch.setenv("HOME", "/home/op")
    cluster = Cluster(etcd=_cronjob(schedule, last, scheduled, active, created=created))

    def judged() -> str | None:
        return verify_backups.scheduled_job(cluster.kubectl, "etcd-snapshots", "etcd snapshot copy", _KUBECTL, NOW)

    if since is None:
        assert judged() is None
        return
    with pytest.raises(CheckError) as raised:
        judged()
    assert str(raised.value) == (f"etcd snapshot copy: no run has succeeded since {since}, and two were due since: {_KUBECTL} "
                                 "describe cronjob etcd-snapshots -n platform-backups shows its runs. A schedule made more frequent reads "
                                 f"so until its next run; to run it now, if none is running or due: {_KUBECTL} -n platform-backups create "
                                 "job --from=cronjob/etcd-snapshots etcd-snapshots-$(date +%s)")


# Each backup CronJob verify reads: its key in _LINES, its line's label, its name in the line, its Cluster field and
# schedule, and an env that lists it.
_BACKUP_JOBS = {
    "etcd-snapshots": ("freshness", "backup freshness", "etcd snapshot copy", "etcd", "15 * * * *", None),
    "restic-check": ("check", "repository integrity check", "repository check", "check", "30 6 * * 3", None),
    "restic-offsite": ("offsite", "off-host copy", "off-host copy", "offsite", "0 4 * * *", "features: [offsite-backup-copy]\n"),
}


@pytest.mark.parametrize("name", sorted(_BACKUP_JOBS))
@pytest.mark.parametrize(
    ("last", "scheduled", "line"),
    [
        pytest.param(None, None, "PASS {label} ({what} first run due at {schedule} (UTC))", id="first-run-due"),
        pytest.param("2026-10-31T10:05:00Z", "2026-10-31T11:00:00Z", f"FAIL {{label}}: {{what}}: its latest run failed; "
                     f"read its logs: {_KUBECTL} logs job/{{name}}-1 -n platform-backups", id="latest-run-failed"),
    ],
)
def test_each_backup_job_prints_its_line(tmp_path, monkeypatch, capsys, name: str, last, scheduled, line: str) -> None:
    """verify leaves out a backup CronJob's line, or shows the off-host copy for an env that doesn't list it."""
    key, label, what, knob, schedule, switches = _BACKUP_JOBS[name]
    cluster = Cluster(switches=switches, jobs=[_job(name, f"{name}-1", "2026-10-31T11:00:00Z")])
    setattr(cluster, knob, _cronjob(schedule, last, scheduled))
    line = line.format(label=label, what=what, name=name, schedule=schedule)
    assert _run(tmp_path, cluster, monkeypatch) == int(line.startswith("FAIL"))
    assert capsys.readouterr().out == _out(**{key: line})


_MARKER_READ = ["get", "configmap", "cluster-vars", "-n", "flux-system", "-o", "json"]
_UNREADABLE = "features: [\n"


@pytest.mark.parametrize(
    ("knobs", "calls", "code", "out"),
    [
        pytest.param({"repo_marker": "wrong"}, [], 4, "FAIL environment: ENV=env-test does not match its repository marker\n",
                     id="repository-marker"),
        pytest.param({"marker": "wrong"}, [_MARKER_READ], 3,
                     "REFUSE environment: refusing cluster whose environment marker is not ENV=env-test\n", id="cluster-marker"),
        pytest.param({"marker": None}, [_MARKER_READ], 1, "FAIL environment: Flux has not applied the env's repository to this cluster yet"
                     " (it has no ConfigMap cluster-vars): jarvis up --env env-test waits for it, and says what Flux can't fetch\n",
                     id="flux-has-applied-nothing"),
        # A file verify cannot read never reads as an env that enables nothing.
        pytest.param({"switches": _UNREADABLE}, [_MARKER_READ], 1, "FAIL verify components: values/switches.yaml: invalid "
                     f"YAML: {yaml_error(_UNREADABLE)}\n", id="unreadable-switches"),
        pytest.param({"switches": "features: [app-hosting]\n", "apps": _UNREADABLE}, [_MARKER_READ], 1, "FAIL verify components: "
                     f"values/apps.yaml: invalid YAML: {yaml_error(_UNREADABLE)}\n", id="unreadable-apps"),
    ],
)
def test_verify_refuses_before_any_check(tmp_path, monkeypatch, capsys, knobs: dict, calls: list, code: int, out: str) -> None:
    """verify runs a standing check before reading both markers and the switches and apps files, reads on past a bad one, or gives another env's cluster or files the code of a failed check."""
    cluster = Cluster(**knobs)
    assert _run(tmp_path, cluster, monkeypatch) == code
    assert (cluster.calls, capsys.readouterr().out) == (calls, out)


def test_kubectl_uses_the_environment_kubeconfig_and_adds_timeouts(monkeypatch, tmp_path: Path) -> None:
    """kubectl runs on the env's kubeconfig, and verify's bound kubectl adds a request and a process timeout."""
    seen: list[tuple[list[str], object]] = []
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(subprocess, "run", lambda args, **kwargs: seen.append((list(args), kwargs["timeout"])) or completed(args))
    kubeconfig = verify_tool.kubeconfig_for("fixture")
    runtime.kubectl(["get", "nodes"], repo_root=REPO_ROOT, kubeconfig=kubeconfig)
    verify_tool.bound_kubectl(["get", "nodes"], repo_root=REPO_ROOT, kubeconfig=kubeconfig)
    assert kubeconfig == tmp_path / ".kube" / "jarvis-fixture.yaml"
    assert seen == [
        (["kubectl", "--kubeconfig", str(kubeconfig), "get", "nodes"], None),
        (["kubectl", "--kubeconfig", str(kubeconfig), "--request-timeout=30s", "get", "nodes"], 60.0),
    ]


def test_a_kubectl_that_times_out_is_a_clean_fail(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """A kubectl call past verify's timeout fails with a traceback, or a cluster out of reach as a failed check."""

    def run(argv: list[str], *, timeout: float | None, **kwargs: object) -> CompletedProcess[str]:
        # A call without a timeout answers at once, so only a timeout verify passes can expire.
        if timeout is None:
            return completed(argv, {})
        raise subprocess.TimeoutExpired(argv, timeout)

    def kubectl(args: Sequence[str], input: str | None = None) -> CompletedProcess[str]:
        return verify_tool.bound_kubectl(args, input=input, repo_root=tmp_path, kubeconfig=tmp_path / "kubeconfig")

    monkeypatch.setattr(subprocess, "run", run)
    assert _run(tmp_path, Cluster(), monkeypatch, kubectl=kubectl) == 4
    assert capsys.readouterr() == ("FAIL environment: read cluster environment marker: kubectl timed out\n", "")


def _kubeconfig(path: Path, expires: datetime | None) -> None:
    """A kubeconfig at path whose user holds a client certificate expiring at expires, or a token when None."""
    import base64

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    user: dict = {"token": "fixture"}
    if expires is not None:
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "system:admin")])
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                .serial_number(1).not_valid_before(expires - timedelta(days=365)).not_valid_after(expires).sign(key, hashes.SHA256()))
        user = {"client-certificate-data": base64.b64encode(cert.public_bytes(serialization.Encoding.PEM)).decode()}
    path.parent.mkdir(parents=True)
    path.write_text(yaml.safe_dump({"users": [{"name": "default", "user": user}]}), encoding="utf-8")


@pytest.mark.parametrize(
    ("days", "out"),
    [
        pytest.param(29, "WARN kubeconfig: its client certificate expires on {date}: run jarvis node update --env env-test,"
                     " which renews it and copies {path} again\n", id="under-a-month"),
        pytest.param(31, "", id="over-a-month"),
        pytest.param(None, "", id="no-client-certificate"),
    ],
)
def test_verify_warns_a_month_before_the_kubeconfig_expires(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys,
                                                            days: int | None, out: str) -> None:
    """verify doesn't warn of a kubeconfig certificate with under 30 days left, or warns of one with more."""
    monkeypatch.setenv("HOME", str(tmp_path))
    path = tmp_path / ".kube" / "jarvis-env-test.yaml"
    expires = None if days is None else (datetime.now(UTC) + timedelta(days=days)).replace(microsecond=0)
    _kubeconfig(path, expires)
    monkeypatch.setattr(verify_tool, "run", lambda *args, **kwargs: print("PASS checks") or 0)
    assert verify_tool.main(["--env", "env-test"]) == 0
    expected = out.format(date=f"{expires:%Y-%m-%d}" if expires else "", path=path)
    assert capsys.readouterr().out == f"{expected}PASS checks\n"


@pytest.mark.parametrize("text", [
    pytest.param(b"users: [\n", id="not-yaml"), pytest.param(b"just text\n", id="text-alone"), pytest.param(b"\xff\n", id="not-text"),
    pytest.param(b"users: [{user: {client-certificate-data: bm8gY2VydA==}}]\n", id="no-certificate"),
])  # fmt: skip
def test_a_kubeconfig_verify_cannot_read_is_kubectls_to_report(tmp_path: Path, text: bytes) -> None:
    """A broken kubeconfig ends verify with a traceback over a certificate's date, before kubectl can say what's wrong with it."""
    (path := tmp_path / "config").write_bytes(text)
    assert verify_tool.kubeconfig_expiry(path, "env-test", datetime.now(UTC)) is None


def test_verify_starts_from_its_real_entry_point(tmp_path: Path) -> None:
    """jarvis verify starts from the installed CLI, with no test's import path to lean on."""
    # Python 3.14's argparse colours its help under FORCE_COLOR or PYTHON_COLORS=1; PYTHON_COLORS=0 wins over both.
    env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"} | {"PYTHON_COLORS": "0"}
    done = subprocess.run(
        [str(Path(sys.executable).parent / "jarvis"), "--core", str(REPO_ROOT), "verify", "--help"],
        cwd=copy_sample(tmp_path), env=env, capture_output=True, text=True,
    )
    assert done.returncode == 0 and done.stdout.startswith("usage: jarvis verify "), done


def _gpu_slice(node: str, *devices: tuple[str, str, str], driver: str = "gpu.nvidia.com") -> dict:
    return {"kind": "ResourceSlice", "spec": {"driver": driver, "nodeName": node, "pool": {"name": node}, "devices": [
        {"name": name, "attributes": {"type": {"string": kind}, "productName": {"string": product},
                                      "driverVersion": {"version": "580.196.7"}}, "capacity": {"memory": {"value": "7680Mi"}}}
        for name, kind, product in devices]}}


def _plugin_pod(node: str, ready: str) -> dict:
    return {"spec": {"nodeName": node}, "status": {"conditions": [{"type": "Ready", "status": ready}]}}


_CARD = ("gpu-0", "gpu", "Example GPU 8G")
_NO_GPU = ("gpu node {} publishes no GPU: its driver isn't loaded (a reboot due since jarvis up, a kernel core installs no driver"
           " for, or a module that doesn't match its libraries)")


@pytest.mark.parametrize(("roles", "pods", "slices", "said"), [
    pytest.param({"node1": {"workers"}}, [], [], "no gpu node", id="no-gpu-node"),
    pytest.param({"node1": {"workers"}, "node2": {"gpu"}, "node3": {"workers", "gpu"}},
                 [_plugin_pod("node2", "True"), _plugin_pod("node3", "True")],
                 [_gpu_slice("node2", _CARD), _gpu_slice("node3", _CARD, ("gpu-1", "gpu", "Example GPU 8G"))],
                 "node2: Example GPU 8G, 7680Mi, driver 580.196.7; node3: Example GPU 8G, 7680Mi, driver 580.196.7;"
                 " Example GPU 8G, 7680Mi, driver 580.196.7", id="each-card"),
    # Another driver's slice, and a device of another type, name no GPU.
    pytest.param({"node2": {"gpu"}}, [_plugin_pod("node2", "True")],
                 [_gpu_slice("node2", _CARD, driver="other.example.com"), _gpu_slice("node2", ("mig-0", "mig", "Example GPU 8G"))],
                 CheckError(_NO_GPU.format("node2")), id="no-gpu-published"),
    pytest.param({"node2": {"gpu"}, "node3": {"gpu"}}, [_plugin_pod("node2", "True"), _plugin_pod("node3", "False")],
                 [_gpu_slice("node2", _CARD), _gpu_slice("node3", _CARD)],
                 CheckError("gpu node node3: its DRA plugin's pod isn't Ready"), id="plugin-not-ready"),
])
def test_gpus_names_each_card_and_fails_a_gpu_node_that_publishes_none(roles, pods, slices, said) -> None:
    """GPUs passes a gpu node with no card or no Ready plugin, names a card from another driver or of another type, or reads with no gpu node."""
    calls = []

    def kubectl(args, input=None):
        calls.append(list(args))
        return completed(args, {"items": pods if args[1] == "pods" else slices})

    if isinstance(said, CheckError):
        with pytest.raises(CheckError) as caught:
            verify_gpu.check_gpus(kubectl, roles)
        assert str(caught.value) == str(said)
    else:
        assert verify_gpu.check_gpus(kubectl, roles) == said
    assert calls == ([] if said == "no gpu node" else [
        ["get", "pods", "-n", "platform-gpu", "-l", "dra-driver-nvidia-gpu-component=kubelet-plugin", "-o", "json"],
        ["get", "resourceslices.resource.k8s.io", "-o", "json"]])
