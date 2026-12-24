"""Backup enrollment as the env's Flux build makes it (core/platform/backups/enrollment.yaml, core/feature/app-hosting/backups/policies.yaml)."""

from __future__ import annotations

import base64
from pathlib import Path

import sample
import yaml

from jarvis.env import scaffold
from support import REPO_ROOT, flux_built, kyverno_generated, sample_root

# The env's backup values, as jarvis init writes them.
_ENV = {key: str(value) for key, value in yaml.safe_load(scaffold.cluster_vars(sample.spec())).items() if key.startswith("backup_")}

_SNAPSHOT_CRDS = REPO_ROOT / "core/platform/backups/controller/volumesnapshot-crd.yaml"
# A volume's own node rule, by a CSI driver's own label.
_NODE_RULE = {"nodeSelectorTerms": [{"matchExpressions": [{"key": "topology.example/node", "operator": "In", "values": ["node1"]}]}]}


def _claim(name: str, namespace: str, *, bound: bool = True, **annotations: str) -> dict:
    claim = {"apiVersion": "v1", "kind": "PersistentVolumeClaim",
             "metadata": {"name": name, "namespace": namespace, "annotations": annotations},
             "spec": {"accessModes": ["ReadWriteOnce"], "resources": {"requests": {"storage": "1Gi"}}}}
    if bound:
        claim["spec"].update(volumeName=f"pv-{namespace}-{name}", storageClassName="its-class")
    return claim


def _volume(claim: dict, *, driver: str = "", by_hand: bool = False, anywhere: bool = False) -> dict:
    """The volume claim is bound to: made by local-path, or by CSI driver, on node1."""
    made_by = {} if by_hand else {"pv.kubernetes.io/provisioned-by": driver or "rancher.io/local-path"}
    return {"apiVersion": "v1", "kind": "PersistentVolume",
            "metadata": {"name": claim["spec"]["volumeName"], "annotations": made_by},
            "spec": {**({"csi": {"driver": driver, "volumeHandle": "v"}} if driver else {"local": {"path": "/v"}}),
                     **({} if anywhere else {"nodeAffinity": {"required": _NODE_RULE}})}}


def _snapshot_class(driver: str, **annotations: str) -> dict:
    return {"apiVersion": "snapshot.storage.k8s.io/v1", "kind": "VolumeSnapshotClass", "driver": driver, "deletionPolicy": "Delete",
            "metadata": {"name": f"class-{driver}", "annotations": {f"snapshot.storage.kubernetes.io/{key}": value for key, value in annotations.items()}}}


def _values(repository: str, password: str) -> dict[str, str]:
    """A restic credential's keys: the repository, and a password and login told apart by password."""
    return {"RESTIC_REPOSITORY": repository, "RESTIC_PASSWORD": password,
            "RESTIC_REST_USERNAME": f"user-{password}", "RESTIC_REST_PASSWORD": f"rest-{password}"}


def _credential(name: str, repository: str, password: str) -> dict:
    data = {key: base64.b64encode(value.encode()).decode() for key, value in _values(repository, password).items()}
    return {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": name, "namespace": "platform-backups"}, "data": data}


def _cluster(*extra: dict) -> list[dict]:
    # A core layer's namespace, two apps', core's own, k3s's, and one made by hand with an app's name and credential.
    namespaces = {"monitoring": {"jarvis.io/layer": "feature"}, "app-notes": {"hosting.jarvis.io/app": "notes"},
                  "app-web-demo": {"hosting.jarvis.io/app": "web-demo"}, "platform-backups": {"jarvis.io/layer": "platform"},
                  "kube-system": {}, "app-by-hand": {}}  # fmt: skip
    return [*({"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": name, "labels": labels}} for name, labels in namespaces.items()),
            _credential("backups-restic", "rest:http://restic:8000/", "core"),
            _credential("backups-restic-app-notes", "rest:http://restic-apps:8000/", "notes"),
            _credential("backups-restic-app-by-hand", "rest:http://restic-apps:8000/", "by-hand"),
            # Every cluster has this one; the CLI cannot list a kind its context holds none of.
            {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "kube-root-ca.crt", "namespace": "kube-system"}},
            _snapshot_class("snap.example", **{"is-default-class": "true"}), _snapshot_class("unmarked.example"),
            _snapshot_class("off.example", **{"is-default-class": "false"}),
            *extra]


def _generated(tmp_path: Path, claims: list[dict], cluster: list[dict]) -> dict[tuple[str, str, str], dict]:
    policies = [doc for stage in ("platform-configs", "features") for doc in flux_built(sample_root("app-hosting"), "env-00", stage)
                if doc["kind"] == "GeneratingPolicy" and doc["metadata"]["name"] in ("pvc-backup", "pvc-backup-app")]
    assert len(policies) == 2
    made = kyverno_generated(tmp_path, policies, claims, cluster, _SNAPSHOT_CRDS)
    return {(doc["kind"], doc["metadata"]["namespace"], doc["metadata"]["name"]): doc for doc in made}


def _decided(doc: dict) -> dict:
    """A generated Secret's data, decoded, or a source's spec less the cache, prune and within settings it may tune."""
    if doc["kind"] == "Secret":
        return {key: base64.b64decode(value).decode() for key, value in doc["data"].items()}
    restic = {key: value for key, value in doc["spec"]["restic"].items() if key not in ("cacheCapacity", "pruneIntervalDays")}
    return {**doc["spec"], "restic": {**restic, "retain": {key: value for key, value in restic["retain"].items() if key != "within"}}}


def _source(name: str, *, paused: bool = False, cache: str = "its-class", **snapshot: object) -> dict:
    """A claim's source: the env's schedule and retention, its own Secret, its mover's CPU request below its limit, and a live copy unless snapshot says otherwise."""
    retain = {key: int(_ENV[f"backup_retention_{key}"]) for key in ("daily", "weekly", "monthly")}
    mover = {"requests": {"cpu": "50m", "memory": "256Mi"}, "limits": {"cpu": "1", "memory": "256Mi"}}
    return {"paused": paused, "sourcePVC": name, "trigger": {"schedule": _ENV["backup_schedule"]},
            "restic": {"repository": f"restic-{name}", "copyMethod": "Direct", "moverResources": mover, "retain": retain,
                       **({"cacheStorageClassName": cache} if cache else {}), **snapshot}}


def test_enrollment_generates_a_secret_per_claim_and_a_source_once_it_binds(tmp_path: Path) -> None:
    """A claim misses its restic-<pvc> Secret or, once bound, its source on the env's schedule, or a claim outside a core layer or a credentialed app, or one being deleted, gets either."""
    claims = [
        _claim("data", "monitoring"),
        _claim("held", "monitoring", backup="paused"),
        _claim("db", "app-notes"),
        _claim("held", "app-notes", backup="paused"),
        _claim("db", "app-web-demo"),
        _claim("waiting", "monitoring", bound=False),
        _claim("waiting", "app-notes", bound=False),
        _claim("scratch", "monitoring", backup="none"),
        _claim("scratch", "app-notes", backup="none"),
        _claim("data", "app-by-hand"),
        _claim("going", "monitoring"),
        _claim("going", "app-notes"),
    ]
    for claim in claims[-2:]:
        claim["metadata"] |= {"deletionTimestamp": "2026-10-29T00:00:00Z", "finalizers": ["kubernetes.io/pvc-protection"]}
    movers = [_claim("volsync-cache", namespace) for namespace in ("monitoring", "app-notes")]
    for mover in movers:
        mover["metadata"]["labels"] = {"app.kubernetes.io/created-by": "volsync"}
    made = _generated(tmp_path, [*claims, *movers], _cluster(*(_volume(claim) for claim in claims if "volumeName" in claim["spec"])))
    assert {key: _decided(doc) for key, doc in made.items()} == {
        ("Secret", "monitoring", "restic-data"): _values("rest:http://restic:8000/ns-monitoring/pvc-data", "core"),
        ("ReplicationSource", "monitoring", "data"): _source("data"),
        ("Secret", "monitoring", "restic-held"): _values("rest:http://restic:8000/ns-monitoring/pvc-held", "core"),
        ("ReplicationSource", "monitoring", "held"): _source("held", paused=True),
        ("Secret", "app-notes", "restic-db"): _values("rest:http://restic-apps:8000/ns-app-notes/pvc-db", "notes"),
        ("ReplicationSource", "app-notes", "db"): _source("db"),
        ("Secret", "app-notes", "restic-held"): _values("rest:http://restic-apps:8000/ns-app-notes/pvc-held", "notes"),
        ("ReplicationSource", "app-notes", "held"): _source("held", paused=True),
        ("Secret", "monitoring", "restic-waiting"): _values("rest:http://restic:8000/ns-monitoring/pvc-waiting", "core"),
        ("Secret", "app-notes", "restic-waiting"): _values("rest:http://restic-apps:8000/ns-app-notes/pvc-waiting", "notes"),
    }


def test_rebuild_hold_pauses_every_source(tmp_path: Path) -> None:
    """While kube-system/backup-rebuild-hold exists, every generated source is paused, core's and an app's."""
    hold = {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "backup-rebuild-hold", "namespace": "kube-system"}}
    claims = [_claim("data", "monitoring"), _claim("db", "app-notes")]
    made = _generated(tmp_path, claims, _cluster(hold, *map(_volume, claims)))
    assert {key: doc["spec"]["paused"] for key, doc in made.items() if key[0] == "ReplicationSource"} == {
        ("ReplicationSource", "monitoring", "data"): True, ("ReplicationSource", "app-notes", "db"): True}


def test_a_backup_reads_a_snapshot_where_the_volumes_driver_has_a_default_snapshot_class(tmp_path: Path) -> None:
    """A backup waits for ever, on a snapshot where the driver has no VolumeSnapshotClass marked default or the volume was made by hand, or on a mover its volume's node refuses; or a volume that could be read by snapshot gets a live copy."""
    on_its_node = {"moverAffinity": {"nodeAffinity": {"requiredDuringSchedulingIgnoredDuringExecution": _NODE_RULE}},
                   "moverTolerations": [{"key": "node-role.jarvis.io/dedicated", "operator": "Exists", "effect": "NoSchedule"}]}
    cases: dict[str, tuple[dict, dict]] = {
        "snapshots": ({"driver": "snap.example"}, {"copyMethod": "Snapshot", **on_its_node}),
        "snapshots-anywhere": ({"driver": "snap.example", "anywhere": True}, {"copyMethod": "Snapshot"}),
        "unmarked": ({"driver": "unmarked.example"}, {}),
        "off": ({"driver": "off.example"}, {}),
        "no-snapshots": ({"driver": "other.example"}, {}),
        "by-hand": ({"by_hand": True}, {"cache": ""}),
        "by-hand-snapshots": ({"driver": "snap.example", "by_hand": True}, {"cache": ""}),
    }
    for namespace in ("monitoring", "app-notes"):
        claims = {name: _claim(name, namespace) for name in cases}
        made = _generated(tmp_path / namespace, list(claims.values()),
                          _cluster(*(_volume(claims[name], **volume) for name, (volume, _) in cases.items())))
        assert {name: _decided(doc) for (kind, _, name), doc in made.items() if kind == "ReplicationSource"} == {
            name: _source(name, **source) for name, (_, source) in cases.items()}
