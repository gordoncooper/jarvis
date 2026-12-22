"""Tests for core/feature/cluster-read: RBAC safety, raw /cluster and /stats endpoints, failure handling, and provide wiring."""

from __future__ import annotations

import gzip
import importlib.util
import json
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
import yaml

from jarvis import features as _features
from jarvis.features.app_hosting import network as _network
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
        self.fail_cluster: Exception | None = None

    def fetch_cluster_items(self) -> list[dict[str, Any]]:
        self.cluster_calls += 1
        if self.fail_cluster is not None:
            raise self.fail_cluster
        return list(self.items)

    def fetch_node_stats(self, ip: str, timeout: float = 5.0) -> dict[str, Any] | None:
        del timeout
        return self.stats.get(ip)


def _reaches(rule: dict[str, Any], groups: set[str], resources: set[str], verbs: set[str]) -> bool:
    return bool(
        {"*", *groups} & set(rule.get("apiGroups") or [])
        and {"*", *resources} & set(rule.get("resources") or [])
        and {"*", *verbs} & set(rule.get("verbs") or [])
    )


def test_rbac_is_strictly_read_only_and_never_reads_secrets() -> None:
    docs = [doc for doc in yaml.safe_load_all(MANIFEST_PATH.read_text(encoding="utf-8")) if isinstance(doc, dict)]
    roles = [doc for doc in docs if doc.get("kind") in ("ClusterRole", "Role")]
    assert roles
    forbidden_resources = {"secrets", "nodes/proxy", "pods/exec", "pods/log"}
    for role in roles:
        for rule in role.get("rules") or []:
            verbs = set(rule.get("verbs") or [])
            resources = set(rule.get("resources") or [])
            groups = set(rule.get("apiGroups") or [])
            assert verbs <= {"get", "list"}, f"{role['metadata']['name']} grants non-read verbs: {verbs}"
            assert "*" not in groups and "*" not in resources, f"{role['metadata']['name']} uses wildcard RBAC"
            assert not _reaches(rule, {""}, forbidden_resources, {"get", "list"})
            if _reaches(rule, {""}, {"configmaps"}, {"get", "list"}):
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
    assert clean == {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": "pod1", "annotations": {"keep": "yes"}},
    }


def test_raw_stats_includes_exact_counters_and_omits_missing_kubelet_samples() -> None:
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
            "apiVersion": "v1",
            "kind": "Node",
            "metadata": {"name": "node2"},
            "status": {
                "addresses": [{"type": "InternalIP", "address": "192.0.2.12"}],
                "capacity": {"cpu": "8", "memory": "32Gi"},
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
        # 192.0.2.12 intentionally absent (simulating kubelet 500/timeout)
    }

    state = srv.ClusterState(_FakeClient(items, stats))
    state.poll_cluster()
    sample = state.poll_stats()

    assert sample["nodes"]["node1"] == {
        "ip": "192.0.2.11",
        "ready": True,
        "cores": 4.0,
        "memBytes": 16 * 1024**3,
        "gpus": [{"product": "Test GPU 16GB", "memory": "16384Mi", "driver": "580.1.0"}],
        "cpuTime": "2026-01-01T00:00:00Z",
        "cpuNanoSeconds": 10_000_000_000,
        "cpuUsageNanoCores": 500_000_000,
        "memWorkingSetBytes": 8 * 1024**3,
        "fsUsedBytes": 20 * 1024**3,
        "fsCapacityBytes": 100 * 1024**3,
        "interfaces": [{"name": "eno1", "rxBytes": 1_000_000, "txBytes": 500_000}],
    }
    # When kubelet gives no summary, counters are omitted rather than zeroed
    assert sample["nodes"]["node2"] == {
        "ip": "192.0.2.12",
        "ready": True,
        "cores": 8.0,
        "memBytes": 32 * 1024**3,
        "gpus": [],
    }
    assert sample["pods"] == {
        "app-myapp/myapp-0": {
            "node": "node1",
            "cpuTime": "2026-01-01T00:00:00Z",
            "cpuNanoSeconds": 1_000_000_000,
            "cpuUsageNanoCores": 50_000_000,
            "memWorkingSetBytes": 256 * 1024**2,
            "rxBytes": 100_000,
            "txBytes": 50_000,
        }
    }


def test_http_endpoints_refresh_past_cooldown_and_failed_poll_keeps_snapshot() -> None:
    srv = _load_server_module()
    now = [100.0]
    client = _FakeClient([{"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "default"}}], {})
    state = srv.ClusterState(client, refresh_cooldown=30.0, stale_after=900.0, clock=lambda: now[0])

    server = ThreadingHTTPServer(("127.0.0.1", 0), srv.make_handler(state))
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{port}"
        # Before initial poll: /healthz and /cluster both return 503
        for path in ("/healthz", "/cluster", "/stats"):
            with pytest.raises(urllib.error.HTTPError) as exc:
                urllib.request.urlopen(f"{base}{path}")
            assert exc.value.code == 503

        state.poll_cluster()
        state.poll_stats()

        with urllib.request.urlopen(f"{base}/healthz") as resp:
            assert json.loads(resp.read())["ready"] is True

        for endpoint in ("/cluster", "/stats"):
            req = urllib.request.Request(f"{base}{endpoint}", headers={"Accept-Encoding": "gzip"})
            with urllib.request.urlopen(req) as resp:
                assert resp.headers.get("Content-Encoding") == "gzip"
                assert resp.headers.get("Cache-Control") == "no-cache"
                etag = resp.headers.get("ETag")
                assert etag
                assert isinstance(json.loads(gzip.decompress(resp.read())), dict)
            with pytest.raises(urllib.error.HTTPError) as exc:
                urllib.request.urlopen(urllib.request.Request(f"{base}{endpoint}", headers={"If-None-Match": etag}))
            assert exc.value.code == 304

        # Inside cooldown: ?refresh=1 does not re-poll
        with urllib.request.urlopen(f"{base}/cluster?refresh=1") as resp:
            first_body = json.loads(resp.read())
        assert client.cluster_calls == 1

        # Past cooldown: ?refresh=1 actually polls again and returns new items
        now[0] += 35.0
        client.items.append({"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "second"}})
        with urllib.request.urlopen(f"{base}/cluster?refresh=1") as resp:
            refreshed = json.loads(resp.read())
        assert client.cluster_calls == 2
        assert len(refreshed["items"]) == 2
        assert refreshed["fetchedAt"]

        # Failed poll preserves the last good snapshot and starts the refresh cooldown
        now[0] += 35.0
        client.fail_cluster = RuntimeError("apiserver 500")
        with pytest.raises(RuntimeError):
            state.poll_cluster()
        assert client.cluster_calls == 3

        # Inside cooldown after a failed poll: ?refresh=1 must NOT poll again
        now[0] += 5.0
        with urllib.request.urlopen(f"{base}/cluster?refresh=1") as resp:
            preserved = json.loads(resp.read())
        assert client.cluster_calls == 3
        assert preserved == refreshed

        # Once stale past stale_after without a successful poll, /healthz fails readiness (503)
        now[0] += 950.0
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(f"{base}/healthz")
        assert exc.value.code == 503
        assert json.loads(exc.value.read())["ready"] is False
        assert first_body["items"][0]["metadata"]["name"] == "default"
    finally:
        server.shutdown()
        server.server_close()


def test_kube_client_ignores_only_404_and_failed_list_keeps_snapshot() -> None:
    srv = _load_server_module()
    tokens_seen: list[str] = []
    fail_pods = [False]
    node_list = json.dumps(
        {"apiVersion": "v1", "kind": "NodeList", "items": [{"metadata": {"name": "node1"}}]}
    ).encode("utf-8")

    class FakeAPI(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            tokens_seen.append(self.headers.get("Authorization") or "")
            if self.path == "/api/v1/nodes":
                code, body = 200, node_list
            elif self.path == "/api/v1/pods" and fail_pods[0]:
                code, body = 500, b"{}"
            elif self.path in ("/403", "/500"):
                code, body = int(self.path[1:]), b"{}"
            elif self.path == "/ok":
                code, body = 200, b'{"ok":true}'
            else:
                code, body = 404, b"{}"
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    api = ThreadingHTTPServer(("127.0.0.1", 0), FakeAPI)
    threading.Thread(target=api.serve_forever, daemon=True).start()
    try:
        tok = ["tok-1"]
        client = srv.KubeClient(f"http://127.0.0.1:{api.server_address[1]}", lambda: tok[0], None)
        assert client.get_json(f"{client.api_base}/404") is None
        tok[0] = "tok-2"
        assert client.get_json(f"{client.api_base}/ok") == {"ok": True}
        assert tokens_seen == ["Bearer tok-1", "Bearer tok-2"]
        for bad in ("/403", "/500"):
            with pytest.raises(urllib.error.HTTPError):
                client.get_json(f"{client.api_base}{bad}")

        # Drive ClusterState through real KubeClient: one list returning 500 must fail the poll
        # and leave the previous snapshot intact (catches per-list except swallowing errors).
        state = srv.ClusterState(client)
        assert state.poll_cluster() is True
        raw_before = state.cluster_pack()[0]
        assert json.loads(raw_before)["items"] == [{"apiVersion": "v1", "kind": "Node", "metadata": {"name": "node1"}}]

        fail_pods[0] = True
        with pytest.raises(urllib.error.HTTPError) as exc:
            state.poll_cluster()
        assert exc.value.code == 500
        assert state.cluster_pack()[0] == raw_before
    finally:
        api.shutdown()
        api.server_close()


def test_feature_provides_port() -> None:
    assert "cluster-read" in _features.known()
    resolver = _network.Providers({}, lambda _: [], {"cluster-read": _features.ROWS["cluster-read"].provides}, _features.objects)
    port = resolver.port("cluster-read", "http")
    assert isinstance(port, _network.Port)
    assert port.namespace == "platform-cluster-read"
    assert port.service == "cluster-read"
    assert port.port == 8080
    assert port.target == 8080
    assert resolver.address("cluster-read", "http") == "cluster-read.platform-cluster-read.svc.cluster.local:8080"


def test_stats_history_returns_503_before_first_poll_then_bounded_chronological_ring() -> None:
    """GET /stats/history returns 503 before the first poll, then a bounded ring with ETag/304 and gzip."""
    srv = _load_server_module()
    tick = [100]

    class FakeClient(srv.KubeClient):
        def __init__(self) -> None:
            super().__init__("http://unused", lambda: "tok", None)

        def fetch_cluster_items(self) -> list[dict[str, Any]]:
            return [
                {
                    "kind": "Node",
                    "metadata": {"name": "node-1"},
                    "status": {
                        "addresses": [{"type": "InternalIP", "address": "192.0.2.1"}],
                        "conditions": [{"type": "Ready", "status": "True"}],
                        "capacity": {"cpu": "4", "memory": "8Gi"},
                    },
                }
            ]

        def fetch_node_stats(self, ip: str, timeout: float = 5.0) -> dict[str, Any] | None:
            tick[0] += 1
            return {"node": {"cpu": {"usageCoreNanoSeconds": tick[0] * 1_000_000_000}}}

    state = srv.ClusterState(FakeClient(), stats_interval=15, history_seconds=30)
    state.poll_cluster()

    server = ThreadingHTTPServer(("127.0.0.1", 0), srv.make_handler(state))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(f"{base}/stats/history")
        assert exc.value.code == 503

        # maxlen is 30 // 15 == 2; polling 3 times must keep only the newest 2 samples in order.
        for _ in range(3):
            state.poll_stats()

        req = urllib.request.Request(f"{base}/stats/history", headers={"Accept-Encoding": "gzip"})
        with urllib.request.urlopen(req) as resp:
            assert resp.status == 200
            assert resp.headers.get("Content-Encoding") == "gzip"
            assert resp.headers.get("Cache-Control") == "no-cache"
            etag = resp.headers.get("ETag")
            assert etag
            body = json.loads(gzip.decompress(resp.read()))

        assert body["intervalSeconds"] == 15
        assert [s["nodes"]["node-1"]["cpuNanoSeconds"] for s in body["samples"]] == [
            102_000_000_000,
            103_000_000_000,
        ]

        req304 = urllib.request.Request(f"{base}/stats/history", headers={"If-None-Match": etag})
        with pytest.raises(urllib.error.HTTPError) as exc304:
            urllib.request.urlopen(req304)
        assert exc304.value.code == 304
    finally:
        server.shutdown()
        server.server_close()
