"""Tests for core/feature/cluster-read: RBAC safety, raw /cluster and /stats endpoints, and feature provide wiring."""

from __future__ import annotations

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

    def __init__(self, items: list[dict[str, Any]], stats: dict[str, dict[str, Any]]) -> None:
        self.items = items
        self.stats = stats
        self.cluster_calls = 0

    def fetch_cluster_items(self) -> list[dict[str, Any]]:
        self.cluster_calls += 1
        return list(self.items)

    def fetch_node_stats(self, ip: str, timeout: float = 5.0) -> dict[str, Any] | None:
        del timeout
        return self.stats.get(ip)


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


def test_raw_stats_includes_kubelet_counters_pods_and_gpu_inventory() -> None:
    srv = _load_server_module()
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
    stats = {
        "192.0.2.11": {
            "node": {
                "cpu": {"time": "2026-01-01T00:00:00Z", "usageCoreNanoSeconds": 10_000_000_000, "usageNanoCores": 500_000_000},
                "memory": {"workingSetBytes": 8 * 1024**3},
                "fs": {"usedBytes": 20 * 1024**3, "capacityBytes": 100 * 1024**3},
                "network": {"interfaces": [{"name": "eno1", "rxBytes": 1_000_000, "txBytes": 500_000}]},
            },
            "pods": [
                {
                    "podRef": {"namespace": "app-myapp", "name": "myapp-0"},
                    "cpu": {"time": "2026-01-01T00:00:00Z", "usageCoreNanoSeconds": 1_000_000_000, "usageNanoCores": 50_000_000},
                    "memory": {"workingSetBytes": 256 * 1024**2},
                    "network": {"rxBytes": 100_000, "txBytes": 50_000},
                }
            ],
        }
    }

    state = srv.ClusterState(_FakeClient(items, stats))
    state.poll_cluster()
    sample = state.poll_stats()

    node = sample["nodes"]["node1"]
    assert node["ip"] == "192.0.2.11"
    assert node["ready"] is True
    assert node["cores"] == 4.0
    assert node["memBytes"] == 16 * 1024**3
    assert node["cpuNanoSeconds"] == 10_000_000_000
    assert node["memWorkingSetBytes"] == 8 * 1024**3
    assert node["interfaces"] == [{"name": "eno1", "rxBytes": 1_000_000, "txBytes": 500_000}]
    assert node["gpus"] == [{"product": "Test GPU 16GB", "memory": "16384Mi", "driver": "580.1.0"}]

    pod = sample["pods"]["app-myapp/myapp-0"]
    assert pod["node"] == "node1"
    assert pod["memWorkingSetBytes"] == 256 * 1024**2
    assert pod["rxBytes"] == 100_000


def test_http_endpoints_etag_gzip_and_refresh_cooldown() -> None:
    srv = _load_server_module()
    client = _FakeClient([{"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "default"}}], {})
    state = srv.ClusterState(client)
    state.poll_cluster()
    state.poll_stats()

    server = ThreadingHTTPServer(("127.0.0.1", 0), srv.make_handler(state))
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{port}"
        with urllib.request.urlopen(f"{base}/healthz") as resp:
            health = json.loads(resp.read())
            assert health["ok"] is True
            assert health["ready"] is True
            assert health["items"] == 1

        for endpoint in ("/cluster", "/stats"):
            req = urllib.request.Request(f"{base}{endpoint}", headers={"Accept-Encoding": "gzip"})
            with urllib.request.urlopen(req) as resp:
                assert resp.headers.get("Content-Encoding") == "gzip"
                etag = resp.headers.get("ETag")
                assert etag
                body = json.loads(gzip.decompress(resp.read()))
                assert isinstance(body, dict)
            with pytest.raises(urllib.error.HTTPError) as exc:
                urllib.request.urlopen(urllib.request.Request(f"{base}{endpoint}", headers={"If-None-Match": etag}))
            assert exc.value.code == 304

        with urllib.request.urlopen(f"{base}/cluster?refresh=1"):
            pass
        assert client.cluster_calls == 1
    finally:
        server.shutdown()
        server.server_close()


def test_feature_provides_port_and_sample_validates(tmp_path: Path) -> None:
    from ci.tests import sample

    assert "cluster-read" in _features.known()
    resolver = _apps.Providers({}, lambda _: [], {"cluster-read": _features.ROWS["cluster-read"].provides}, _features.objects)
    port = resolver.port("cluster-read", "http")
    assert isinstance(port, _apps.Port)
    assert port.namespace == "platform-cluster-read"
    assert port.service == "cluster-read"
    assert port.port == 8080
    assert port.target == 8080
    assert resolver.address("cluster-read", "http") == "cluster-read.platform-cluster-read.svc.cluster.local:8080"

    repo = tmp_path / "instance"
    sample.build(repo, features=("cluster-read",))
    assert _validate.run(repo, only=["env-schema", "render", "kubeconform", "policies"]) == 0
