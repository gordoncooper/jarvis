"""Tests for core/feature/cluster-read: RBAC safety, /cluster and /stats endpoints, failure handling, and provide wiring."""

from __future__ import annotations

import gzip
import importlib.util
import json
import ssl
import subprocess
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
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


def test_its_role_lists_every_kind_it_asks_for_and_no_other() -> None:
    """A path without its right is a 403 that fails every poll; a right without its path is one nobody uses."""
    srv = _load_server_module()
    docs = [doc for doc in yaml.safe_load_all(MANIFEST_PATH.read_text(encoding="utf-8")) if isinstance(doc, dict)]
    [role] = [doc for doc in docs if doc["kind"] == "ClusterRole"]
    listed = {(group, kind) for rule in role["rules"] if "list" in rule["verbs"] for group in rule["apiGroups"] for kind in rule["resources"]}
    asked = {("" if path.startswith("/api/") else path.split("/")[2], path.rsplit("/", 1)[1]) for path in srv.RESOURCE_PATHS}
    assert listed == asked


def _pod(**settings: Any) -> dict[str, Any]:
    named = [{"name": "TOKEN", "valueFrom": {"secretKeyRef": {"name": "app", "key": "token"}}}]
    env = [{"name": "MODE", **({"value": "typed"} if settings else {})}, *named]
    container = {"name": "web", "image": "web:1", "ports": [{"containerPort": 80}], "env": env, "envFrom": [{"secretRef": {"name": "app"}}]}
    return {"nodeName": "node1", **{group: [{**container, **settings}] for group in ("containers", "initContainers", "ephemeralContainers")}}


def _workload(pod: dict[str, Any]) -> dict[str, Any]:
    return {"replicas": 0, "template": {"metadata": {"labels": {"app": "web"}}, "spec": pod}}


def _cron(pod: dict[str, Any]) -> dict[str, Any]:
    return {"schedule": "0 1 * * *", "jobTemplate": {"spec": {"template": {"spec": pod}}}}


_PROBE = {"exec": {"command": ["check", "typed"]}}
_TYPED = _pod(command=["run"], args=["--password=typed"], lifecycle={"preStop": _PROBE}, livenessProbe=_PROBE, readinessProbe=_PROBE, startupProbe=_PROBE)


@pytest.mark.parametrize(
    ("kind", "spec", "kept"),
    [
        pytest.param("Pod", _TYPED, _pod(), id="Pod"),
        *(pytest.param(kind, _workload(_TYPED), _workload(_pod()), id=kind) for kind in ("Deployment", "StatefulSet", "DaemonSet")),
        pytest.param("CronJob", _cron(_TYPED), _cron(_pod()), id="CronJob"),
        pytest.param("HelmRelease", {"interval": "1h", "values": {"password": "typed"}, "postRenderers": [{"kustomize": {}}]}, {"interval": "1h"}, id="HelmRelease"),
        pytest.param("App", {"chart": {"url": "oci://charts/web", "values": {"password": "typed"}}, "network": {}}, {"chart": {"url": "oci://charts/web"}, "network": {}}, id="App"),
        # What an env's render fills in stays: it names the app, its folder and its grants.
        pytest.param("Kustomization", {"patches": [{"patch": "typed"}], "postBuild": {"substitute": {"app_name": "web"}}}, {"postBuild": {"substitute": {"app_name": "web"}}}, id="Kustomization"),
        pytest.param("NetworkPolicy", {"podSelector": {}, "patches": "its own"}, {"podSelector": {}, "patches": "its own"}, id="another kind"),
    ],
)
def test_sanitize_leaves_out_what_a_manifest_sets_and_keeps_what_it_names(kind: str, spec: dict[str, Any], kept: dict[str, Any]) -> None:
    """Built-in kinds' items come from a list without their own `kind`, so it is passed in."""
    item = {"metadata": {"name": "web"}, "spec": spec}
    before = json.dumps(item)
    clean = _load_server_module().sanitize_item(item, "v1", kind)
    assert clean == {"apiVersion": "v1", "kind": kind, "metadata": {"name": "web"}, "spec": kept}
    assert json.dumps(item) == before


def test_sanitize_drops_secrets_stamps_kind_and_strips_applied_copies() -> None:
    srv = _load_server_module()
    assert srv.sanitize_item({"kind": "Secret", "metadata": {"name": "s"}}) is None
    assert srv.sanitize_item({"metadata": {"name": "s"}}, "v1", "Secret") is None
    clean = srv.sanitize_item(
        {
            "metadata": {
                "name": "pod1",
                "annotations": {
                    "kubectl.kubernetes.io/last-applied-configuration": '{"secret":"x"}',
                    "objectset.rio.cattle.io/applied": "H4sIAAAA",
                    "objectset.rio.cattle.io/id": "keep",
                    "keep": "yes",
                },
            }
        },
        "v1",
        "Pod",
    )
    assert clean == {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": "pod1", "annotations": {"objectset.rio.cattle.io/id": "keep", "keep": "yes"}},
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
                    "network": {"time": "2026-01-01T00:00:07Z", "rxBytes": 100_000, "txBytes": 50_000},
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
            "netTime": "2026-01-01T00:00:07Z",
            "rxBytes": 100_000,
            "txBytes": 50_000,
        }
    }


def test_http_endpoints_refresh_past_cooldown_and_failed_poll_keeps_snapshot() -> None:
    srv = _load_server_module()
    now = [100.0]
    client = _FakeClient([{"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "default"}}], {})
    state = srv.ClusterState(client, refresh_cooldown=30.0, clock=lambda: now[0])

    server = ThreadingHTTPServer(("127.0.0.1", 0), srv.make_handler(state))
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{port}"
        # Before initial poll: /healthz, /cluster, /stats and /stats/history all return 503
        for path in ("/healthz", "/cluster", "/stats", "/stats/history"):
            with pytest.raises(urllib.error.HTTPError) as exc:
                urllib.request.urlopen(f"{base}{path}")
            assert exc.value.code == 503

        state.poll_cluster()
        state.poll_stats()

        with urllib.request.urlopen(f"{base}/healthz") as resp:
            assert json.loads(resp.read())["ready"] is True

        for endpoint, pack in (
            ("/cluster", state.cluster_pack),
            ("/stats", state.stats_pack),
            ("/stats/history", state.stats_history_pack),
        ):
            req = urllib.request.Request(f"{base}{endpoint}", headers={"Accept-Encoding": "gzip"})
            with urllib.request.urlopen(req) as resp:
                assert resp.headers.get("Content-Encoding") == "gzip"
                assert resp.headers.get("Cache-Control") == "no-cache"
                etag = resp.headers.get("ETag")
                assert etag
                assert gzip.decompress(resp.read()) == pack()[0]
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


def test_a_few_failed_polls_keep_it_ready_and_a_quarter_of_an_hour_of_them_does_not() -> None:
    srv = _load_server_module()
    now = [0.0]
    state = srv.ClusterState(_FakeClient([], {}), clock=lambda: now[0])
    state.poll_cluster()
    now[0] = 14 * 60.0
    assert state.health()[0]
    now[0] = 16 * 60.0
    assert not state.health()[0]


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


def test_a_kubelet_slow_with_its_whole_answer_is_left_out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A kubelet whose answer trickles in, no one wait too long, holds up every machine's numbers; or one that answers in time is left out."""
    srv = _load_server_module()
    hung_up = threading.Event()

    class Kubelet(BaseHTTPRequestHandler):
        trickles = 200

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            self.send_response(200)
            self.end_headers()
            try:
                for _ in range(self.trickles):
                    self.wfile.write(b" ")
                    hung_up.wait(0.05)
                self.wfile.write(b'{"node": {}}')
            except OSError:
                hung_up.set()

    cert, key = str(tmp_path / "cert.pem"), str(tmp_path / "key.pem")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=kubelet", "-addext", "subjectAltName=IP:127.0.0.1",
                    "-out", cert, "-keyout", key], check=True, capture_output=True)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    kubelet = ThreadingHTTPServer(("127.0.0.1", 0), Kubelet)
    kubelet.socket = context.wrap_socket(kubelet.socket, server_side=True)
    threading.Thread(target=kubelet.serve_forever, daemon=True).start()
    monkeypatch.setattr(srv, "KUBELET_PORT", kubelet.server_address[1])
    client = srv.KubeClient("", "token", ssl.create_default_context(cafile=cert))
    try:
        assert client.fetch_node_stats("127.0.0.1", timeout=0.5) is None
        assert hung_up.wait(5), "it went on reading"
        Kubelet.trickles = 1
        assert client.fetch_node_stats("127.0.0.1") == {"node": {}}
    finally:
        kubelet.shutdown()
        kubelet.server_close()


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


def test_stats_are_read_every_five_seconds_and_history_keeps_fifteen_minutes() -> None:
    """The history holds a sample for each 15 seconds, oldest first: every one would triple what each new page fetches."""
    srv = _load_server_module()
    node = {"kind": "Node", "metadata": {"name": "node1"}, "status": {"addresses": [{"type": "InternalIP", "address": "192.0.2.1"}]}}
    client = _FakeClient([node], {})
    now = [0.0]
    state = srv.ClusterState(client, clock=lambda: now[0])
    state.poll_cluster()

    polled = []
    for tick in range(200):
        client.stats["192.0.2.1"] = {"node": {"cpu": {"usageCoreNanoSeconds": tick * 1_000_000_000}}}
        now[0] = tick * 5 + (0.3 if tick % 2 else 0.0)  # one poll takes longer than the next
        state.poll_stats()
        polled.append(json.loads(state.stats_pack()[0]))

    assert polled[-1]["intervalSeconds"] == 5
    history = json.loads(state.stats_history_pack()[0])
    assert history == {"intervalSeconds": 15, "samples": polled[::3][-60:]}
