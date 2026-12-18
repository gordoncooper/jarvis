"""jarvis describe (jarvis/describe/run.py) states an env from its values and a stubbed cluster's objects, and only reads."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from jarvis.describe import render
from jarvis.describe import run as describe
from jarvis.verify.platform import CORE_LAYERS
from support import completed, sample_root, write_env_marker

ENV = "env-test"
NOW = datetime(2026, 12, 21, 18, 41, 7, tzinfo=UTC)
LABELLED = {"kyverno": "platform", "platform-backups": "platform", "platform-app-hosting": "feature"}


def _obj(kind: str, name: str, namespace: str | None = None, *, labels: dict | None = None, **body: object) -> dict:
    meta = {"name": name, **({"namespace": namespace} if namespace else {}), **({"labels": labels} if labels else {})}
    return {"kind": kind, "metadata": meta, **body}


def _node(name: str, roles: list[str], k3s: str, ready: str = "True") -> dict:
    return _obj("Node", name, labels={f"node-role.jarvis.io/{role}": "true" for role in roles}, status={
        "conditions": [{"type": "Ready", "status": ready, "lastTransitionTime": "2026-12-19T08:02:00Z"}],
        "nodeInfo": {"kubeletVersion": k3s, "osImage": "Ubuntu 26.04.1 LTS", "kernelVersion": "7.0.0-48-generic", "architecture": "amd64"},
        "addresses": [{"type": "InternalIP", "address": "192.0.2.21"}, {"type": "Hostname", "address": name}],
        "allocatable": {"cpu": "11500m", "memory": "31035400Ki", "pods": "110"}})


def _deployment(namespace: str, name: str, image: str, ready: int = 1) -> dict:
    return _obj("Deployment", name, namespace, spec={"replicas": 1, "template": {"spec": {"containers": [{"image": image}]}}},
                status={"readyReplicas": ready})


def _claim(namespace: str, name: str, **meta: object) -> dict:
    claim = _obj("PersistentVolumeClaim", name, namespace, spec={"volumeName": f"pvc-{name}"}, status={"capacity": {"storage": "1Gi"}})
    claim["metadata"] |= meta
    return claim


# A FluxReport as the Flux Operator writes it, trimmed.
REPORT = _obj("FluxReport", "flux", "flux-system", spec={
    "distribution": {"version": "v2.10.2", "status": "Installed"}, "operator": {"version": "v0.65.0"},
    "components": [{"name": "helm-controller", "ready": True}, {"name": "kustomize-controller", "ready": True},
                   {"name": "source-controller", "ready": False}],
    "reconcilers": [{"kind": "HelmRelease", "stats": {"failing": 0, "running": 4, "suspended": 0}},
                    {"kind": "Kustomization", "stats": {"failing": 1, "running": 6, "suspended": 0}},
                    {"kind": "GitRepository", "stats": {"failing": 0, "running": 2, "suspended": 0, "totalSize": "798.2 KiB"}}],
    "sync": {"id": "kustomization/flux-system", "path": "./envs/env-test/flux", "ready": True,
             "source": "ssh://git@example.org/home/instance", "status": "Applied revision: refs/heads/main@sha1:40ffb2d"}},
    status={"conditions": [{"type": "Ready", "status": "True", "lastTransitionTime": "2026-12-21T18:39:02Z"}]})


class Cluster:
    """The objects kubectl lists, and the calls describe made."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.refused = ""
        self.objects = [
            _node("node1", ["control_plane", "backup"], "v1.37.3+k3s1"), _node("node2", ["workers", "edge"], "v1.37.3+k3s1"),
            _node("node3", ["workers", "edge"], "v1.36.5+k3s1", ready="False"),
            *(_obj("Namespace", name, labels={"jarvis.io/layer": layer}) for name, layer in LABELLED.items()),
            # Core's two it doesn't label, an app's, and one an operator made by hand.
            *(_obj("Namespace", name) for name in ("kube-system", "flux-system", "default", "app-notes", "platform-mine")),
            _deployment("kyverno", "kyverno-admission-controller", "reg.example/kyverno/kyverno:v1.20.0@sha256:0a1b"),
            _deployment("platform-backups", "rest-server", "reg.example/restic/rest-server:0.15.0"),
            _deployment("app-notes", "notes", "reg.example/notes:0.4.0", ready=0),
            _deployment("platform-mine", "thing", "reg.example/thing:1"),
            _obj("DaemonSet", "svclb-traefik", "kube-system", spec={"template": {"spec": {"containers": [{"image": "klipper-lb:v0.4"}]}}},
                 status={"numberReady": 2, "desiredNumberScheduled": 2}),
            _obj("CronJob", "etcd-snapshots", "platform-backups", spec={"schedule": "15 * * * *"},
                 status={"lastSuccessfulTime": "2026-12-21T18:15:03Z"}),
            _obj("CronJob", "restic-check", "platform-backups", spec={"schedule": "30 6 * * 3"}, status={}),
            _obj("CronJob", "report", "app-notes", spec={"schedule": "0 * * * *"}, status={}),
            _claim("app-notes", "data"),
            _claim("app-notes", "volsync-src-data-cache", labels={"app.kubernetes.io/created-by": "volsync"}),
            _claim("platform-backups", "cache", annotations={"backup": "none"}), _claim("platform-backups", "store"),
            _obj("ReplicationSource", "data", "app-notes", spec={"sourcePVC": "data"}, status={"lastSyncTime": "2026-12-21T01:02:00Z"}),
            _obj("ReplicationSource", "store", "platform-backups", spec={"sourcePVC": "store"}, status={"lastSyncTime": "2026-12-21T01:00:00Z"}),
            _obj("Service", "traefik", "kube-system", spec={"type": "LoadBalancer", "ports": [{"port": 80}, {"port": 443, "protocol": "TCP"}]},
                 status={"loadBalancer": {"ingress": [{"ip": "192.0.2.22"}, {"ip": "192.0.2.23"}]}}),
            _obj("Service", "lan-http", "app-notes", spec={"type": "LoadBalancer", "ports": [{"port": 8080, "protocol": "TCP"}]},
                 status={"loadBalancer": {}}),
            _obj("Service", "notes", "app-notes", spec={"type": "ClusterIP", "ports": [{"port": 80}]}),
            _obj("Gateway", "door", "platform-gateway", spec={"listeners": [
                {"name": "core", "hostname": "*.home.lan", "port": 8443, "protocol": "HTTPS"},
                {"name": "apps", "hostname": "*.apps.home.lan", "port": 8443, "protocol": "HTTPS"}]}),
            _obj("GitRepository", "core", "flux-system", status={"artifact": {"revision": "refs/tags/v9.9.9@sha1:5e6f7a8"}}),
            REPORT,
            *(_obj("ETCDSnapshotFile", f"local-{at}", spec={"nodeName": "node1"}, status={"creationTime": at})
              for at in ("2026-12-21T06:00:04Z", "2026-12-21T18:00:05Z")),
        ]

    def kubectl(self, args, input=None):
        argv = list(args)
        self.calls.append(argv)
        if self.refused:
            return completed(argv, returncode=1, stderr=self.refused)
        if argv == ["get", "configmap", "cluster-vars", "-n", "flux-system", "-o", "json"]:
            return completed(argv, {"data": {"jarvis_env": ENV}})
        if argv == ["get", "namespaces", "-l", CORE_LAYERS, "-o", "json"]:
            return completed(argv, {"items": [obj for obj in self.objects if obj["kind"] == "Namespace"
                                              and obj["metadata"].get("labels", {}).get("jarvis.io/layer") in ("platform", "feature")]})
        if argv == ["get", describe.KINDS, "-A", "-o", "json"]:
            return completed(argv, {"kind": "List", "items": self.objects})
        return completed(argv, returncode=1, stderr=f"unexpected: {argv}")


def _env(tmp_path: Path) -> Path:
    env_dir = write_env_marker(tmp_path, ENV, core_git_ref="refs/tags/v9.9.9")
    (env_dir / "values" / "switches.yaml").write_text("features: [app-dns]\n", encoding="utf-8")
    return tmp_path


def _describe(tmp_path: Path, cluster: Cluster, *args: str | None, capsys, as_json: bool = True) -> tuple[int, object]:
    code = describe.run(tmp_path, ENV, cluster.kubectl, *args, as_json=as_json, now=NOW)
    out, _ = capsys.readouterr()
    return code, json.loads(out) if as_json and code == 0 else out


def test_the_areas_are_exactly_verify_core_namespaces(tmp_path: Path, capsys) -> None:
    """An area is picked other than by core's layer label, kube-system and flux-system: by a name prefix, or with an app's."""
    code, model = _describe(_env(tmp_path), Cluster(), "cluster", capsys=capsys)
    assert code == 0
    assert {area: item["layer"] for area, item in model["cluster"].items()} == {**LABELLED, "kube-system": None, "flux-system": None}
    assert model["cluster"]["kyverno"]["workloads"] == [{"name": "kyverno-admission-controller", "ready": "1/1", "images": ["kyverno:v1.20.0"]}]


BRIEF = {
    "core": {"pin": "v9.9.9", "source": "refs/tags/v9.9.9@sha1:5e6f7a8"},
    "features": ["app-dns"],
    "nodes": {"ready": 2, "total": 3, "k3s": {"v1.37.3+k3s1": 2, "v1.36.5+k3s1": 1},
              "roles": {"control_plane": 1, "backup": 1, "workers": 2, "edge": 2}},
    "flux": {"version": "v2.10.2", "operator": "v0.65.0", "controllers": {"ready": 2, "total": 3},
             "kustomizations": {"failing": 1, "running": 6, "suspended": 0},
             "helm_releases": {"failing": 0, "running": 4, "suspended": 0},
             "sync": {"path": "./envs/env-test/flux", "ready": True}, "reported": "2026-12-21T18:39:02Z"},
    "doors": [{"name": "core", "hostname": "*.home.lan", "protocol": "HTTPS"},
              {"name": "apps", "hostname": "*.apps.home.lan", "protocol": "HTTPS"}],
    "load_balancers": [{"name": "kube-system/traefik", "ports": ["80/TCP", "443/TCP"], "addresses": ["192.0.2.22", "192.0.2.23"]},
                       {"name": "app-notes/lan-http", "ports": ["8080/TCP"], "addresses": []}],
    "volumes": [{"name": "app-notes/data", "size": "1Gi", "backed_up": True, "last_sync": "2026-12-21T01:02:00Z"},
                {"name": "platform-backups/store", "size": "1Gi", "backed_up": True, "last_sync": "2026-12-21T01:00:00Z"}],
    "snapshots": {"count": 2, "nodes": ["node1"], "newest": "2026-12-21T18:00:05Z"},
    "jobs": [{"name": "platform-backups/etcd-snapshots", "schedule": "15 * * * *", "last_success": "2026-12-21T18:15:03Z"},
             {"name": "platform-backups/restic-check", "schedule": "30 6 * * 3", "last_success": None}],
}


@pytest.mark.parametrize(("subject", "name", "expected"), [
    (None, None, BRIEF),
    ("nodes", None, None),
    ("nodes", "node3", {"nodes": {"node3": {
        "roles": ["edge", "workers"], "ready": "False", "since": "2026-12-19T08:02:00Z", "k3s": "v1.36.5+k3s1",
        "system": "Ubuntu 26.04.1 LTS", "kernel": "7.0.0-48-generic", "arch": "amd64", "addresses": ["192.0.2.21"],
        "cpu": "11500m", "memory": "31035400Ki", "pods": "110"}}}),
    ("cluster", None, None),
    ("cluster", "platform-backups", {"cluster": {"platform-backups": {
        "layer": "platform", "workloads": [{"name": "rest-server", "ready": "1/1", "images": ["rest-server:0.15.0"]}],
        "jobs": [{"name": "etcd-snapshots", "schedule": "15 * * * *", "last_success": "2026-12-21T18:15:03Z"},
                 {"name": "restic-check", "schedule": "30 6 * * 3", "last_success": None}],
        "volumes": [{"name": "cache", "size": "1Gi", "backed_up": False, "last_sync": None},
                    {"name": "store", "size": "1Gi", "backed_up": True, "last_sync": "2026-12-21T01:00:00Z"}],
        "load_balancers": []}}}),
], ids=["brief", "nodes", "a-node", "cluster", "an-area"])
def test_each_view_prints_its_model_as_text_or_json_and_only_reads(tmp_path: Path, capsys, subject, name, expected) -> None:
    """A view's text says something its --json model doesn't, a fact isn't its object's, or describe ran more than kubectl get."""
    cluster = Cluster()
    code, model = _describe(_env(tmp_path), cluster, subject, name, capsys=capsys)
    assert code == 0 and model["env"] == ENV and model["read_at"] == "2026-12-21T18:41:07Z"
    assert model["sources"] == {"git": "ok", "cluster": "ok"}
    if expected:
        assert {key: model[key] for key in expected} == expected
    if subject and not name:
        assert sorted(model[subject]) == (["node1", "node2", "node3"] if subject == "nodes" else sorted([*LABELLED, "kube-system", "flux-system"]))
    empty = describe.Context({}, set(), tmp_path, cluster.kubectl)
    views = {view.subject: view for view in (describe.nodes(empty), describe.cluster(empty))}
    _, text = _describe(tmp_path, cluster, subject, name, capsys=capsys, as_json=False)
    assert text == render.text(model, subject, views[subject].columns if subject and not name else ()) + "\n"
    assert {call[0] for call in cluster.calls} == {"get"}


def test_a_refused_cluster_leaves_the_values_lines_and_unreadable_values_exit_4(tmp_path: Path, capsys) -> None:
    """A refused cluster stops describe or drops the values' lines, or values it can't read print as if read."""
    cluster = Cluster()
    cluster.refused = "The connection to the server 192.0.2.21:6443 was refused"
    code, model = _describe(_env(tmp_path), cluster, capsys=capsys)
    assert code == 0
    assert model == {"env": ENV, "read_at": "2026-12-21T18:41:07Z", "core": {"pin": "v9.9.9"}, "features": ["app-dns"],
                     "sources": {"git": "ok", "cluster": f"read cluster environment marker: {cluster.refused}"}}
    assert describe.run(tmp_path, ENV, cluster.kubectl, "nodes", "node1", now=NOW) == 0
    write_env_marker(tmp_path, ENV, marker="another-env", core_git_ref="refs/tags/v9.9.9")
    assert describe.run(tmp_path, ENV, Cluster().kubectl, now=NOW) == 4
    assert "does not match its repository marker" in capsys.readouterr().err


def test_app_hostings_view_states_each_listed_app_from_the_env_and_its_objects(capsys) -> None:
    """An app's line isn't its entry's and its objects': web names built from its file rather than read from its routes."""
    cluster = Cluster()
    cluster.objects += [
        _obj("App", "notes", "app-notes", spec={"network": {
            "web": [{"service": "notes", "port": 80}], "needs": ["model"],
            "ports": [{"name": "http", "service": "notes", "port": 80, "protocol": "TCP"}]}}),
        _obj("HTTPRoute", "app-web", "app-notes", spec={"hostnames": ["notes.apps.home.lan"]}),
        _obj("HTTPRoute", "files", "app-notes", spec={"hostnames": ["notes-files.apps.home.lan"]}),
        _obj("Kustomization", "flux-system", "flux-system", status={"lastAppliedRevision": "refs/heads/main@sha1:40ffb2d"}),
        _obj("Kustomization", "app-notes-file", "flux-system", status={"lastAppliedRevision": "refs/tags/notes/v0.4.0@sha1:194cd1e"}),
    ]
    apps_kinds = "apps.hosting.jarvis.io,httproutes.gateway.networking.k8s.io,kustomizations.kustomize.toolkit.fluxcd.io"
    plain = cluster.kubectl

    def kubectl(args, input=None):
        if list(args) == ["get", "configmap", "cluster-vars", "-n", "flux-system", "-o", "json"]:
            return completed(args, {"data": {"jarvis_env": "env-00"}})
        return completed(args, {"items": cluster.objects}) if list(args) == ["get", apps_kinds, "-A", "-o", "json"] else plain(args)

    root = sample_root("app-hosting")
    assert describe.run(root, "env-00", kubectl, now=NOW, as_json=True) == 0
    model = json.loads(capsys.readouterr().out)
    assert model["apps"] == {"hello-web": "v0.4.0", "notes": "v0.4.0", "lan-demo": "v0.3.0"}
    assert model["sources"] == {"git": "ok", "cluster": "ok", "apps": "ok"}
    assert describe.run(root, "env-00", kubectl, "apps", now=NOW, as_json=True) == 0
    found = json.loads(capsys.readouterr().out)["apps"]
    assert found["notes"] == {
        "version": "v0.4.0", "grants": [], "applied": "refs/tags/notes/v0.4.0@sha1:194cd1e",
        "web": ["notes.apps.home.lan", "notes-files.apps.home.lan"], "ports": ["http notes:80/TCP"], "needs": ["model"],
        "workloads": [{"name": "notes", "ready": "0/1", "images": ["notes:0.4.0"]}],
        "jobs": [{"name": "report", "schedule": "0 * * * *", "last_success": None}],
        "volumes": [{"name": "data", "size": "1Gi", "backed_up": True, "last_sync": "2026-12-21T01:02:00Z"},
                    {"name": "volsync-src-data-cache", "size": "1Gi", "backed_up": False, "last_sync": None}],
        "load_balancers": [{"name": "lan-http", "ports": ["8080/TCP"], "addresses": []}],
    }
    assert found["lan-demo"] | {"grants": None} == {
        "version": "v0.3.0", "grants": None, "applied": None, "web": [], "ports": [], "needs": [], "workloads": [], "jobs": [],
        "volumes": [], "load_balancers": []}
    assert found["lan-demo"]["grants"] == ["lan-port http 18080"]


@pytest.mark.parametrize(("args", "said"), [
    (("apps",), "no subject 'apps'; subjects: nodes, cluster"),
    (("nodes", "node9"), "no nodes 'node9'; nodes: node1, node2, node3"),
    (("cluster", "platform-mine"), "no cluster 'platform-mine'; cluster: flux-system, kube-system, kyverno, platform-app-hosting, platform-backups"),
])
def test_an_unknown_subject_or_name_exits_2_with_the_choices(tmp_path: Path, capsys, args, said) -> None:
    """An unknown subject or name prints something, or exits other than 2 without listing the choices."""
    assert describe.run(_env(tmp_path), ENV, Cluster().kubectl, *args, now=NOW) == 2
    out, err = capsys.readouterr()
    assert out == "" and err == f"jarvis describe: {said}\n"
