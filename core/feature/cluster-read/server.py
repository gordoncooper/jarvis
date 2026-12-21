"""Read-only cached Kubernetes topology and raw kubelet node/pod stats HTTP server."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import signal
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

SA_DIR = Path("/var/run/secrets/kubernetes.io/serviceaccount")
POLL_INTERVAL_SECONDS = 300
STATS_INTERVAL_SECONDS = 15
REFRESH_COOLDOWN_SECONDS = 30.0
KUBELET_PORT = 10250

# Candidate API paths per kind; first non-404 wins (handles optional CRD version differences).
RESOURCE_PATHS: tuple[tuple[str, ...], ...] = (
    ("/api/v1/nodes",),
    ("/api/v1/namespaces",),
    ("/api/v1/pods",),
    ("/api/v1/services",),
    ("/api/v1/events",),
    ("/apis/discovery.k8s.io/v1/endpointslices",),
    ("/apis/networking.k8s.io/v1/networkpolicies",),
    ("/apis/networking.k8s.io/v1/ingresses",),
    ("/apis/admissionregistration.k8s.io/v1/validatingwebhookconfigurations",),
    ("/apis/admissionregistration.k8s.io/v1/mutatingwebhookconfigurations",),
    ("/apis/admissionregistration.k8s.io/v1/validatingadmissionpolicies",),
    ("/apis/admissionregistration.k8s.io/v1/validatingadmissionpolicybindings",),
    ("/apis/apiregistration.k8s.io/v1/apiservices",),
    ("/apis/gateway.networking.k8s.io/v1/gateways",),
    ("/apis/gateway.networking.k8s.io/v1/httproutes",),
    ("/apis/gateway.networking.k8s.io/v1/grpcroutes",),
    ("/apis/gateway.networking.k8s.io/v1/tlsroutes",),
    ("/apis/gateway.networking.k8s.io/v1/tcproutes",),
    ("/apis/gateway.networking.k8s.io/v1/udproutes",),
    ("/apis/source.toolkit.fluxcd.io/v1/gitrepositories",),
    ("/apis/source.toolkit.fluxcd.io/v1/ocirepositories",),
    ("/apis/source.toolkit.fluxcd.io/v1/helmrepositories",),
    ("/apis/kustomize.toolkit.fluxcd.io/v1/kustomizations",),
    ("/apis/helm.toolkit.fluxcd.io/v2/helmreleases",),
    ("/apis/notification.toolkit.fluxcd.io/v1/providers", "/apis/notification.toolkit.fluxcd.io/v1beta3/providers"),
    ("/apis/notification.toolkit.fluxcd.io/v1/alerts", "/apis/notification.toolkit.fluxcd.io/v1beta3/alerts"),
    ("/apis/cert-manager.io/v1/certificates",),
    ("/apis/cert-manager.io/v1/issuers",),
    ("/apis/cert-manager.io/v1/clusterissuers",),
    ("/apis/traefik.io/v1alpha1/ingressroutes",),
    ("/apis/traefik.io/v1alpha1/ingressroutetcps",),
    ("/apis/traefik.io/v1alpha1/ingressrouteudps",),
    ("/apis/hosting.jarvis.io/v1alpha1/apps",),
    ("/apis/resource.k8s.io/v1/resourceslices",),
    ("/apis/resource.k8s.io/v1/resourceclaims",),
    ("/apis/volsync.backube/v1alpha1/replicationsources",),
)

COREDNS_PATHS: tuple[str, ...] = (
    "/api/v1/namespaces/kube-system/configmaps/coredns",
    "/api/v1/namespaces/kube-system/configmaps/coredns-custom",
)

_QTY_RE = re.compile(r"^([0-9]+(?:\.[0-9]+)?)(Ki|Mi|Gi|Ti|Pi|Ei|n|u|m|k|M|G|T|P|E)?$")
_BIN_MULT = {"Ki": 1024, "Mi": 1024**2, "Gi": 1024**3, "Ti": 1024**4, "Pi": 1024**5, "Ei": 1024**6}
_DEC_MULT = {"n": 1e-9, "u": 1e-6, "m": 1e-3, "k": 1e3, "M": 1e6, "G": 1e9, "T": 1e12, "P": 1e15, "E": 1e18}


def parse_quantity(raw: Any) -> float:
    """Parse a Kubernetes resource quantity string to base units (cores or bytes)."""
    if isinstance(raw, (int, float)):
        return float(raw)
    match = _QTY_RE.match(str(raw or "").strip())
    if not match:
        return 0.0
    value, suffix = float(match.group(1)), match.group(2)
    if not suffix:
        return value
    if suffix in _BIN_MULT:
        return value * _BIN_MULT[suffix]
    return value * _DEC_MULT.get(suffix, 1.0)


def sanitize_item(item: dict[str, Any], api_version: str = "", kind: str = "") -> dict[str, Any] | None:
    """Stamp missing apiVersion/kind, drop Secrets defensively, and strip last-applied annotations."""
    resolved_kind = str(item.get("kind") or kind)
    if resolved_kind == "Secret":
        return None
    out = dict(item)
    if api_version and not out.get("apiVersion"):
        out["apiVersion"] = api_version
    if resolved_kind and not out.get("kind"):
        out["kind"] = resolved_kind
    meta = out.get("metadata")
    if isinstance(meta, dict):
        ann = meta.get("annotations")
        if isinstance(ann, dict) and "kubectl.kubernetes.io/last-applied-configuration" in ann:
            clean_ann = {k: v for k, v in ann.items() if k != "kubectl.kubernetes.io/last-applied-configuration"}
            out["metadata"] = {**meta, "annotations": clean_ann}
    return out


def _node_internal_ip(node: dict[str, Any]) -> str:
    for addr in (node.get("status") or {}).get("addresses") or []:
        if isinstance(addr, dict) and addr.get("type") == "InternalIP" and addr.get("address"):
            return str(addr["address"])
    return ""


def _pack(body: dict[str, Any]) -> tuple[bytes, bytes, str]:
    raw = json.dumps(body, separators=(",", ":")).encode("utf-8")
    gz = gzip.compress(raw, compresslevel=6)
    etag = f'"{hashlib.sha256(raw).hexdigest()[:16]}"'
    return raw, gz, etag


class KubeClient:
    """Minimal in-cluster Kubernetes and kubelet HTTP client using only Python stdlib."""

    def __init__(self, api_base: str, token: str, ssl_ctx: ssl.SSLContext) -> None:
        self.api_base = api_base.rstrip("/")
        self.token = token
        self.ssl_ctx = ssl_ctx

    @classmethod
    def in_cluster(cls) -> KubeClient:
        host = os.environ.get("KUBERNETES_SERVICE_HOST", "kubernetes.default.svc")
        port = os.environ.get("KUBERNETES_SERVICE_PORT", "443")
        host_fmt = f"[{host}]" if ":" in host else host
        token = (SA_DIR / "token").read_text(encoding="utf-8").strip()
        ssl_ctx = ssl.create_default_context(cafile=str(SA_DIR / "ca.crt"))
        return cls(f"https://{host_fmt}:{port}", token, ssl_ctx)

    def get_json(self, url: str, timeout: float = 15.0) -> dict[str, Any] | None:
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {self.token}", "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, context=self.ssl_ctx, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return data if isinstance(data, dict) else None
        except urllib.error.HTTPError as exc:
            if exc.code in (403, 404, 410):
                return None
            raise

    def list_items(self, candidates: tuple[str, ...]) -> list[dict[str, Any]]:
        for path in candidates:
            payload = self.get_json(self.api_base + path)
            if payload is None:
                continue
            api_ver = str(payload.get("apiVersion") or "")
            raw_kind = str(payload.get("kind") or "")
            item_kind = raw_kind[:-4] if raw_kind.endswith("List") else raw_kind
            result: list[dict[str, Any]] = []
            for raw in payload.get("items") or []:
                if isinstance(raw, dict) and (clean := sanitize_item(raw, api_ver, item_kind)):
                    result.append(clean)
            return result
        return []

    def fetch_cluster_items(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for candidates in RESOURCE_PATHS:
            try:
                items.extend(self.list_items(candidates))
            except Exception as exc:
                print(f"warn: list {candidates[0]}: {exc}", file=sys.stderr, flush=True)
        for path in COREDNS_PATHS:
            try:
                obj = self.get_json(self.api_base + path)
                if obj and (clean := sanitize_item(obj, "v1", "ConfigMap")):
                    items.append(clean)
            except Exception as exc:
                print(f"warn: get {path}: {exc}", file=sys.stderr, flush=True)
        return items

    def fetch_node_stats(self, ip: str, timeout: float = 5.0) -> dict[str, Any] | None:
        if not ip:
            return None
        host_fmt = f"[{ip}]" if ":" in ip else ip
        try:
            return self.get_json(f"https://{host_fmt}:{KUBELET_PORT}/stats/summary", timeout=timeout)
        except Exception as exc:
            print(f"warn: kubelet stats {ip}: {exc}", file=sys.stderr, flush=True)
            return None


class ClusterState:
    """Thread-safe cache for raw Kubernetes topology snapshots and kubelet stats samples."""

    def __init__(
        self,
        client: KubeClient,
        *,
        poll_interval: int = POLL_INTERVAL_SECONDS,
        stats_interval: int = STATS_INTERVAL_SECONDS,
    ) -> None:
        self.client = client
        self.poll_interval = max(30, poll_interval)
        self.stats_interval = max(5, stats_interval)

        self._lock = threading.Lock()
        self._poll_lock = threading.Lock()
        self._items_count = 0
        self._nodes_meta: dict[str, dict[str, Any]] = {}
        self._node_gpus: dict[str, list[dict[str, str]]] = {}

        self._cluster_pack: tuple[bytes, bytes, str] = (b"", b"", "")
        self._stats_pack: tuple[bytes, bytes, str] = (b"", b"", "")
        self._fetched_at = ""
        self._last_poll_mono = 0.0

    def _index_nodes(self, items: list[dict[str, Any]]) -> None:
        nodes_meta: dict[str, dict[str, Any]] = {}
        node_gpus: dict[str, list[dict[str, str]]] = {}
        for obj in items:
            kind = obj.get("kind")
            meta = obj.get("metadata") or {}
            if kind == "Node":
                name = str(meta.get("name") or "")
                if not name:
                    continue
                status = obj.get("status") or {}
                cap = status.get("capacity") or {}
                ready = any(
                    c.get("type") == "Ready" and c.get("status") == "True"
                    for c in status.get("conditions") or []
                    if isinstance(c, dict)
                )
                nodes_meta[name] = {
                    "ip": _node_internal_ip(obj),
                    "ready": ready,
                    "cores": max(1.0, parse_quantity(cap.get("cpu") or "1")),
                    "memBytes": int(max(1.0, parse_quantity(cap.get("memory") or "1"))),
                }
            elif kind == "ResourceSlice":
                spec = obj.get("spec") or {}
                node_name = str(spec.get("nodeName") or "")
                if not node_name:
                    continue
                for dev in spec.get("devices") or []:
                    attrs = (dev.get("attributes") or {}) if isinstance(dev, dict) else {}
                    caps = (dev.get("capacity") or {}) if isinstance(dev, dict) else {}
                    if (attrs.get("type") or {}).get("string") == "gpu" or "productName" in attrs:
                        node_gpus.setdefault(node_name, []).append(
                            {
                                "product": str((attrs.get("productName") or {}).get("string") or "GPU"),
                                "memory": str((caps.get("memory") or {}).get("value") or ""),
                                "driver": str((attrs.get("driverVersion") or {}).get("version") or ""),
                            }
                        )
        self._nodes_meta = nodes_meta
        self._node_gpus = node_gpus

    def poll_cluster(self, *, force: bool = False) -> bool:
        """Refresh the cached Kubernetes object snapshot; returns True if a poll ran."""
        with self._poll_lock:
            now_mono = time.monotonic()
            if force and self._last_poll_mono and (now_mono - self._last_poll_mono) < REFRESH_COOLDOWN_SECONDS:
                return False
            items = self.client.fetch_cluster_items()
            fetched_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            packed = _pack({"fetchedAt": fetched_at, "ttlSeconds": self.poll_interval, "items": items})
            with self._lock:
                self._items_count = len(items)
                self._cluster_pack = packed
                self._fetched_at = fetched_at
                self._last_poll_mono = now_mono
                self._index_nodes(items)
            return True

    def poll_stats(self) -> dict[str, Any]:
        """Poll kubelet /stats/summary across all nodes and cache the raw sample + GPU inventory."""
        with self._lock:
            nodes_snap = dict(self._nodes_meta)
            gpus_snap = dict(self._node_gpus)

        stats_by_node: dict[str, dict[str, Any]] = {}
        if nodes_snap:
            with ThreadPoolExecutor(max_workers=min(8, len(nodes_snap))) as pool:
                futures = {name: pool.submit(self.client.fetch_node_stats, info["ip"]) for name, info in nodes_snap.items()}
                for name, fut in futures.items():
                    if data := fut.result():
                        stats_by_node[name] = data

        nodes_out: dict[str, dict[str, Any]] = {}
        pods_out: dict[str, dict[str, Any]] = {}

        for name, info in nodes_snap.items():
            summary = stats_by_node.get(name) or {}
            node_s = summary.get("node") or {}
            cpu_obj = node_s.get("cpu") or {}
            mem_obj = node_s.get("memory") or {}
            fs_obj = node_s.get("fs") or {}
            net_obj = node_s.get("network") or {}

            ifaces = [
                {
                    "name": str(iface.get("name") or ""),
                    "rxBytes": int(iface.get("rxBytes") or 0),
                    "txBytes": int(iface.get("txBytes") or 0),
                }
                for iface in net_obj.get("interfaces") or []
                if isinstance(iface, dict) and iface.get("name")
            ]
            nodes_out[name] = {
                "ip": info["ip"],
                "ready": info["ready"],
                "cores": info["cores"],
                "memBytes": info["memBytes"],
                "cpuTime": cpu_obj.get("time"),
                "cpuNanoSeconds": int(cpu_obj.get("usageCoreNanoSeconds") or 0),
                "cpuUsageNanoCores": int(cpu_obj.get("usageNanoCores") or 0),
                "memWorkingSetBytes": int(mem_obj.get("workingSetBytes") or 0),
                "fsUsedBytes": int(fs_obj.get("usedBytes") or 0),
                "fsCapacityBytes": int(fs_obj.get("capacityBytes") or 0),
                "interfaces": ifaces,
                "gpus": gpus_snap.get(name) or [],
            }
            for pod_s in summary.get("pods") or []:
                ref = pod_s.get("podRef") or {}
                pns, pname = ref.get("namespace"), ref.get("name")
                if not pns or not pname:
                    continue
                pcpu = pod_s.get("cpu") or {}
                pmem = pod_s.get("memory") or {}
                pnet = pod_s.get("network") or {}
                pods_out[f"{pns}/{pname}"] = {
                    "node": name,
                    "cpuTime": pcpu.get("time"),
                    "cpuNanoSeconds": int(pcpu.get("usageCoreNanoSeconds") or 0),
                    "cpuUsageNanoCores": int(pcpu.get("usageNanoCores") or 0),
                    "memWorkingSetBytes": int(pmem.get("workingSetBytes") or 0),
                    "rxBytes": int(pnet.get("rxBytes") or 0),
                    "txBytes": int(pnet.get("txBytes") or 0),
                }

        sample: dict[str, Any] = {
            "t": int(time.time()),
            "intervalSeconds": self.stats_interval,
            "nodes": nodes_out,
            "pods": pods_out,
        }
        packed = _pack(sample)
        with self._lock:
            self._stats_pack = packed
        return sample

    def cluster_pack(self) -> tuple[bytes, bytes, str]:
        with self._lock:
            return self._cluster_pack

    def stats_pack(self) -> tuple[bytes, bytes, str]:
        with self._lock:
            return self._stats_pack

    def health(self) -> dict[str, Any]:
        with self._lock:
            return {
                "ok": True,
                "ready": bool(self._fetched_at),
                "fetchedAt": self._fetched_at or None,
                "nodes": len(self._nodes_meta),
                "items": self._items_count,
            }


def make_handler(state: ClusterState) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_bytes(self, status: int, body: bytes, content_type: str, extra: dict[str, str] | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _serve_pack(self, pack: tuple[bytes, bytes, str], max_age: int) -> None:
            raw, gz, etag = pack
            if not raw:
                self._send_bytes(HTTPStatus.SERVICE_UNAVAILABLE, b'{"error":"initial poll pending"}', "application/json")
                return
            if self.headers.get("If-None-Match") == etag:
                self.send_response(HTTPStatus.NOT_MODIFIED)
                self.send_header("ETag", etag)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            headers = {"ETag": etag, "Cache-Control": f"public, max-age={max_age}", "Vary": "Accept-Encoding"}
            if "gzip" in (self.headers.get("Accept-Encoding") or ""):
                headers["Content-Encoding"] = "gzip"
                self._send_bytes(HTTPStatus.OK, gz, "application/json", headers)
            else:
                self._send_bytes(HTTPStatus.OK, raw, "application/json", headers)

        def do_HEAD(self) -> None:  # noqa: N802
            self.do_GET()

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path.rstrip("/") or "/"
            if path == "/healthz":
                self._send_bytes(HTTPStatus.OK, json.dumps(state.health()).encode("utf-8"), "application/json")
                return
            if path == "/cluster":
                if urllib.parse.parse_qs(parsed.query).get("refresh") == ["1"]:
                    try:
                        state.poll_cluster(force=True)
                    except Exception as exc:
                        print(f"warn: forced refresh failed: {exc}", file=sys.stderr, flush=True)
                self._serve_pack(state.cluster_pack(), state.poll_interval)
                return
            if path == "/stats":
                self._serve_pack(state.stats_pack(), state.stats_interval)
                return
            self._send_bytes(HTTPStatus.NOT_FOUND, b'{"error":"not found"}', "application/json")

    return Handler


def main() -> None:
    port = int(os.environ.get("PORT", "8080"))
    state = ClusterState(KubeClient.in_cluster())
    stop = threading.Event()

    def _cluster_loop() -> None:
        while not stop.is_set():
            try:
                state.poll_cluster()
            except Exception as exc:
                print(f"warn: cluster poll failed: {exc}", file=sys.stderr, flush=True)
            stop.wait(state.poll_interval)

    def _stats_loop() -> None:
        while not stop.is_set():
            try:
                state.poll_stats()
            except Exception as exc:
                print(f"warn: stats poll failed: {exc}", file=sys.stderr, flush=True)
            stop.wait(state.stats_interval)

    try:
        state.poll_cluster()
        state.poll_stats()
    except Exception as exc:
        print(f"warn: initial poll failed: {exc}", file=sys.stderr, flush=True)

    threading.Thread(target=_cluster_loop, daemon=True, name="cluster-poll").start()
    threading.Thread(target=_stats_loop, daemon=True, name="stats-poll").start()

    server = ThreadingHTTPServer(("0.0.0.0", port), make_handler(state))
    server.daemon_threads = True

    def _shutdown(_signum: int, _frame: Any) -> None:
        stop.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)
    print(f"cluster-read listening on :{port} (poll={state.poll_interval}s, stats={state.stats_interval}s)", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
