"""Tests for core/feature/cluster-read: RBAC safety, server endpoints, telemetry math, and env render/provide."""

from __future__ import annotations

import base64
import gzip
import importlib.util
import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml

from jarvis import features as _features
from jarvis.apps import values as _apps
from jarvis.env import validate as _validate
from jarvis.paths import PRODUCT_ROOT

SERVER_PATH = PRODUCT_ROOT / "core" / "feature" / "cluster-read" / "server.py"
MANIFEST_PATH = PRODUCT_ROOT / "core" / "feature" / "cluster-read" / "cluster-read.yaml"


def _load_server_module() -> Any:
    spec = importlib.util.spec_from_file_location("cluster_read_server", SERVER_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeClient:
    """In-memory stand-in for KubeClient returning canned cluster objects and kubelet stats."""

    def __init__(self, items: list[dict[str, Any]], stats_seq: list[dict[str, dict[str, Any]]]) -> None:
        self.items = items
        self.stats_seq = stats_seq
        self.cluster_calls = 0
        self.metrics_calls = 0

    def fetch_cluster_items(self) -> list[dict[str, Any]]:
        self.cluster_calls += 1
        return list(self.items)

    def fetch_node_stats(self, ip: str, timeout: float = 5.0) -> dict[str, Any] | None:
        del timeout
        idx = min(self.metrics_calls, len(self.stats_seq) - 1)
        return self.stats_seq[idx].get(ip)


def test_rbac_is_strictly_read_only_and_never_reads_secrets() -> None:
    docs = [doc for doc in yaml.safe_load_all(MANIFEST_PATH.read_text(encoding="utf-8")) if isinstance(doc, dict)]
    roles = [doc for doc in docs if doc.get("kind") in ("ClusterRole", "Role")]
    assert roles
    for role in roles:
        for rule in role.get("rules") or []:
            verbs = set(rule.get("verbs") or [])
            resources = set(rule.get("resources") or [])
            assert verbs <= {"get", "list"}, f"{role['metadata']['name']} grants non-read verbs: {verbs}"
            assert "secrets" not in resources
            assert "nodes/proxy" not in resources
            assert "pods/exec" not in resources
            assert "pods/log" not in resources
            if "configmaps" in resources:
                assert role["kind"] == "Role"
                assert role["metadata"]["namespace"] == "kube-system"
                assert set(rule.get("resourceNames") or []) == {"coredns", "coredns-custom"}


def test_sanitize_drops_secrets_stamps_kind_and_strips_last_applied() -> None:
    srv = _load_server_module()
    assert srv.sanitize_item({"kind": "Secret", "metadata": {"name": "s"}}) is None
    assert srv.sanitize_item({"metadata": {"name": "s"}}, "v1", "Secret") is None
    clean = srv.sanitize_item(
        {
            "metadata": {
                "name": "pod1",
                "annotations": {"kubectl.kubernetes.io/last-applied-configuration": '{"secret":"x"}', "keep": "yes"},
            }
        },
        "v1",
        "Pod",
    )
    assert clean is not None
    assert clean["apiVersion"] == "v1"
    assert clean["kind"] == "Pod"
    assert clean["metadata"]["annotations"] == {"keep": "yes"}


def test_telemetry_rates_gpus_pods_and_unmanaged_switch_derivation() -> None:
    srv = _load_server_module()
    lab = {
        "schema": "jarvis.lab/1",
        "name": "home",
        "arrangement": "shelf-on-edge",
        "devices": [
            {"key": "node1", "model": "minipc-1l", "node": {"ip": "192.0.2.11"}},
            {"key": "sw1", "model": "switch-8x2g5", "capacityGbps": 20},
        ],
        "links": [
            {"kind": "eth", "a": ["node1", "eth0"], "b": ["sw1", "port_1"], "speed": "2.5g"},
            {"kind": "wan", "a": ["sw1", "port_8"], "peer": "Router / LAN", "speed": "1g"},
        ],
    }
    items = [
        {
            "apiVersion": "v1",
            "kind": "Node",
            "metadata": {"name": "node1"},
            "status": {
                "addresses": [{"type": "InternalIP", "address": "192.0.2.11"}],
                "capacity": {"cpu": "4", "memory": "16Gi"},
                "conditions": [{"type": "Ready", "status": "True"}],
            },
        },
        {
            "apiVersion": "resource.k8s.io/v1",
            "kind": "ResourceSlice",
            "metadata": {"name": "node1-gpu"},
            "spec": {
                "nodeName": "node1",
                "devices": [
                    {
                        "name": "gpu-0",
                        "attributes": {
                            "type": {"string": "gpu"},
                            "productName": {"string": "Test GPU 16GB"},
                            "driverVersion": {"version": "580.1.0"},
                        },
                        "capacity": {"memory": {"value": "16384Mi"}},
                    }
                ],
            },
        },
    ]
    stats_t1 = {
        "192.0.2.11": {
            "node": {
                "cpu": {"time": "2026-01-01T00:00:00Z", "usageCoreNanoSeconds": 10_000_000_000},
                "memory": {"workingSetBytes": 8 * 1024**3},
                "fs": {"usedBytes": 20 * 1024**3, "capacityBytes": 100 * 1024**3},
                "network": {
                    "interfaces": [
                        {"name": "eno1", "rxBytes": 1_000_000, "txBytes": 500_000},
                        {"name": "flannel.1", "rxBytes": 100_000, "txBytes": 100_000},
                        {"name": "cni0", "rxBytes": 9_000_000, "txBytes": 9_000_000},
                    ]
                },
            },
            "pods": [
                {
                    "podRef": {"namespace": "app-myapp", "name": "myapp-0"},
                    "cpu": {"time": "2026-01-01T00:00:00Z", "usageCoreNanoSeconds": 1_000_000_000},
                    "memory": {"workingSetBytes": 256 * 1024**2},
                    "network": {"rxBytes": 100_000, "txBytes": 50_000},
                }
            ],
        }
    }
    stats_t2 = {
        "192.0.2.11": {
            "node": {
                "cpu": {"time": "2026-01-01T00:00:10Z", "usageCoreNanoSeconds": 30_000_000_000},
                "memory": {"workingSetBytes": 8 * 1024**3},
                "fs": {"usedBytes": 20 * 1024**3, "capacityBytes": 100 * 1024**3},
                "network": {
                    "interfaces": [
                        {"name": "eno1", "rxBytes": 126_000_000, "txBytes": 125_500_000},
                        {"name": "flannel.1", "rxBytes": 12_600_000, "txBytes": 12_600_000},
                        {"name": "cni0", "rxBytes": 99_000_000, "txBytes": 99_000_000},
                    ]
                },
            },
            "pods": [
                {
                    "podRef": {"namespace": "app-myapp", "name": "myapp-0"},
                    "cpu": {"time": "2026-01-01T00:00:10Z", "usageCoreNanoSeconds": 3_000_000_000},
                    "memory": {"workingSetBytes": 256 * 1024**2},
                    "network": {"rxBytes": 225_000, "txBytes": 175_000},
                }
            ],
        }
    }

    client = _FakeClient(items, [stats_t1, stats_t2])
    state = srv.ClusterState(client, cluster_name="home", poll_interval=300, metrics_interval=10, lab=lab)
    state.poll_cluster()
    state.poll_metrics()
    client.metrics_calls = 1
    sample = state.poll_metrics()

    node = sample["dev"]["node1"]
    assert node["cpu"] == 50.0  # 20 core-s / (10s * 4 cores)
    assert node["mem"] == 50.0
    assert node["disk"] == 20.0
    assert node["rx"] == 0.1  # 125MB * 8 / 10s = 0.1 Gb/s
    assert node["tx"] == 0.1
    assert node["temp"] is None
    assert node["w"] is None
    assert node["gpu"] is True
    assert node["gpus"][0]["product"] == "Test GPU 16GB"
    assert sample["totals"]["ew"] == 0.02  # 25MB flannel * 8 / 10s
    assert sample["pods"]["app-myapp/myapp-0"] == {"cpu_m": 200.0, "mem_mi": 256.0, "rx_kbps": 100.0, "tx_kbps": 100.0}

    sw = sample["dev"]["sw1"]
    assert sw["ports"]["1"] == {"link": "2.5g", "util": 0.08, "peer": "node1"}
    assert sw["tput"] == 1.0  # 0.2 Gb/s / 20 Gbps


def test_http_endpoints_etag_gzip_lab_and_refresh_cooldown() -> None:
    srv = _load_server_module()
    client = _FakeClient([{"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "default"}}], [{}])
    state = srv.ClusterState(client, cluster_name="home", poll_interval=300, metrics_interval=15, lab=None)
    state.poll_cluster()
    state.poll_metrics()

    server = ThreadingHTTPServer(("127.0.0.1", 0), srv.make_handler(state))
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{port}"
        with urllib.request.urlopen(f"{base}/healthz") as resp:
            health = json.loads(resp.read())
            assert health["ok"] is True
            assert health["ready"] is True
            assert health["items"] == 1

        req = urllib.request.Request(f"{base}/cluster", headers={"Accept-Encoding": "gzip"})
        with urllib.request.urlopen(req) as resp:
            assert resp.headers.get("Content-Encoding") == "gzip"
            etag = resp.headers.get("ETag")
            assert etag
            body = json.loads(gzip.decompress(resp.read()))
            assert body["name"] == "home"
            assert body["ttlSeconds"] == 300
            assert len(body["items"]) == 1

        req_304 = urllib.request.Request(f"{base}/cluster", headers={"If-None-Match": etag})
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(req_304)
        assert exc.value.code == 304

        # Rate-limited refresh within cooldown does not trigger a second poll.
        with urllib.request.urlopen(f"{base}/cluster?refresh=1"):
            pass
        assert client.cluster_calls == 1

        # No lab layout -> 404.
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(f"{base}/lab")
        assert exc.value.code == 404
    finally:
        server.shutdown()
        server.server_close()


def test_feature_provides_port_and_renders_lab_substitute(tmp_path: Path) -> None:
    assert "cluster-read" in _features.known()
    env_dir = tmp_path / "home"
    (env_dir / "values").mkdir(parents=True)
    lab = {
        "schema": "jarvis.lab/1",
        "name": "home",
        "arrangement": "shelf-on-edge",
        "devices": [{"key": "node1", "model": "minipc-1l", "node": {"ip": "192.0.2.11"}}],
        "links": [],
    }
    (env_dir / "values" / "cluster-read.yaml").write_text(
        yaml.safe_dump({"poll_interval_seconds": 120, "metrics_interval_seconds": 10, "lab": lab}),
        encoding="utf-8",
    )
    rendered = _features.rendered(env_dir, ["cluster-read"], {})
    assert rendered.substitute["poll_interval_seconds"] == "120"
    assert rendered.substitute["metrics_interval_seconds"] == "10"
    assert rendered.substitute["cluster_read_env"] == "home"
    assert json.loads(base64.b64decode(rendered.substitute["cluster_read_lab_b64"])) == lab

    # Verify app-hosting's Providers resolves cluster-read:http from the feature's kustomize build.
    resolver = _apps.Providers({}, lambda _: [], {"cluster-read": _features.ROWS["cluster-read"].provides}, _features.objects)
    port = resolver.port("cluster-read", "http")
    assert isinstance(port, _apps.Port)
    assert port.namespace == "platform-cluster-read"
    assert port.service == "cluster-read"
    assert port.port == 8080
    assert port.target == 8080
    assert resolver.address("cluster-read", "http") == "cluster-read.platform-cluster-read.svc.cluster.local:8080"


def test_sample_instance_validates_with_cluster_read_enabled(tmp_path: Path) -> None:
    from ci.tests import sample

    repo = tmp_path / "instance"
    sample.build(repo, features=("cluster-read",))
    assert _validate.run(repo, only=["env-schema", "render", "kubeconform", "policies"]) == 0
