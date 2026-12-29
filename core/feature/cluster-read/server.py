"""Read-only cached Kubernetes topology and raw kubelet node/pod stats HTTP server."""

from __future__ import annotations

import gzip
import hashlib
import json
import math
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
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

SA_DIR = Path("/var/run/secrets/kubernetes.io/serviceaccount")
POLL_INTERVAL_SECONDS = 60
STALE_AFTER_SECONDS = 900.0
STATS_INTERVAL_SECONDS = 5
# The history holds fewer samples than are read: each page that opens fetches all of it.
STATS_HISTORY_SECONDS = 900
STATS_HISTORY_STEP_SECONDS = 15
REFRESH_COOLDOWN_SECONDS = 30.0
KUBELET_PORT = 10250

RESOURCE_PATHS: tuple[str, ...] = (
    "/api/v1/nodes",
    "/api/v1/namespaces",
    "/api/v1/pods",
    "/api/v1/services",
    "/api/v1/events",
    "/api/v1/persistentvolumes",
    "/api/v1/persistentvolumeclaims",
    "/api/v1/resourcequotas",
    "/apis/apps/v1/deployments",
    "/apis/apps/v1/statefulsets",
    "/apis/apps/v1/daemonsets",
    "/apis/batch/v1/cronjobs",
    "/apis/discovery.k8s.io/v1/endpointslices",
    "/apis/networking.k8s.io/v1/networkpolicies",
    "/apis/networking.k8s.io/v1/ingresses",
    "/apis/admissionregistration.k8s.io/v1/validatingwebhookconfigurations",
    "/apis/admissionregistration.k8s.io/v1/mutatingwebhookconfigurations",
    "/apis/admissionregistration.k8s.io/v1/validatingadmissionpolicies",
    "/apis/admissionregistration.k8s.io/v1/validatingadmissionpolicybindings",
    "/apis/apiregistration.k8s.io/v1/apiservices",
    "/apis/gateway.networking.k8s.io/v1/gateways",
    "/apis/gateway.networking.k8s.io/v1/httproutes",
    "/apis/gateway.networking.k8s.io/v1/grpcroutes",
    "/apis/gateway.networking.k8s.io/v1/tlsroutes",
    "/apis/gateway.networking.k8s.io/v1/tcproutes",
    "/apis/gateway.networking.k8s.io/v1/udproutes",
    "/apis/source.toolkit.fluxcd.io/v1/gitrepositories",
    "/apis/source.toolkit.fluxcd.io/v1/ocirepositories",
    "/apis/source.toolkit.fluxcd.io/v1/helmrepositories",
    "/apis/kustomize.toolkit.fluxcd.io/v1/kustomizations",
    "/apis/helm.toolkit.fluxcd.io/v2/helmreleases",
    "/apis/notification.toolkit.fluxcd.io/v1/providers",
    "/apis/notification.toolkit.fluxcd.io/v1/alerts",
    "/apis/cert-manager.io/v1/certificates",
    "/apis/cert-manager.io/v1/issuers",
    "/apis/cert-manager.io/v1/clusterissuers",
    "/apis/traefik.io/v1alpha1/ingressroutes",
    "/apis/traefik.io/v1alpha1/ingressroutetcps",
    "/apis/traefik.io/v1alpha1/ingressrouteudps",
    "/apis/hosting.jarvis.io/v1/apps",
    "/apis/resource.k8s.io/v1/resourceslices",
    "/apis/resource.k8s.io/v1/resourceclaims",
    "/apis/volsync.backube/v1alpha1/replicationsources",
)

COREDNS_PATHS: tuple[str, ...] = (
    "/api/v1/namespaces/kube-system/configmaps/coredns",
    "/api/v1/namespaces/kube-system/configmaps/coredns-custom",
)

# kubectl and k3s each keep a copy of the object they applied, settings included.
_APPLIED_COPIES = {"kubectl.kubernetes.io/last-applied-configuration", "objectset.rio.cattle.io/applied"}
# What a manifest sets rather than names, left out: an app may pass the feed on to a page without a login.
_POD_SPECS = {
    "Pod": "spec",
    "Deployment": "spec.template.spec",
    "StatefulSet": "spec.template.spec",
    "DaemonSet": "spec.template.spec",
    "CronJob": "spec.jobTemplate.spec.template.spec",
}
_CONTAINER_SETTINGS = ("env.value", "command", "args", "lifecycle", "livenessProbe", "readinessProbe", "startupProbe")
_SETTINGS: dict[str, tuple[str, ...]] = {
    "HelmRelease": ("spec.values", "spec.postRenderers"),
    "App": ("spec.chart.values",),
    "Kustomization": ("spec.patches",),
    **{
        kind: tuple(
            f"{spec}.{group}.{setting}"
            for group in ("containers", "initContainers", "ephemeralContainers")
            for setting in _CONTAINER_SETTINGS
        )
        for kind, spec in _POD_SPECS.items()
    },
}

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


def _without(value: Any, path: list[str]) -> Any:
    """A copy of value without the key at path, looked for in each item of a list on the way."""
    if isinstance(value, list):
        return [_without(item, path) for item in value]
    if not isinstance(value, dict) or path[0] not in value:
        return value
    if len(path) == 1:
        return {key: kept for key, kept in value.items() if key != path[0]}
    return {**value, path[0]: _without(value[path[0]], path[1:])}


def sanitize_item(item: dict[str, Any], api_version: str = "", kind: str = "") -> dict[str, Any] | None:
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
        if isinstance(ann, dict) and _APPLIED_COPIES & ann.keys():
            clean_ann = {k: v for k, v in ann.items() if k not in _APPLIED_COPIES}
            out["metadata"] = {**meta, "annotations": clean_ann}
    for setting in _SETTINGS.get(resolved_kind, ()):
        out = _without(out, setting.split("."))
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


def _set_int(dest: dict[str, Any], dest_key: str, src: dict[str, Any], src_key: str) -> None:
    val = src.get(src_key)
    if val is not None:
        dest[dest_key] = int(val)


class KubeClient:
    """Minimal in-cluster Kubernetes and kubelet HTTP client using only Python stdlib."""

    def __init__(self, api_base: str, token: str | Callable[[], str], ssl_ctx: ssl.SSLContext | None) -> None:
        self.api_base = api_base.rstrip("/")
        self._token = token if callable(token) else (lambda t=token: t)
        self.ssl_ctx = ssl_ctx

    @classmethod
    def in_cluster(cls) -> KubeClient:
        host = os.environ["KUBERNETES_SERVICE_HOST"]
        port = os.environ.get("KUBERNETES_SERVICE_PORT", "443")
        host_fmt = f"[{host}]" if ":" in host else host
        token_path = SA_DIR / "token"
        ssl_ctx = ssl.create_default_context(cafile=str(SA_DIR / "ca.crt"))
        return cls(f"https://{host_fmt}:{port}", lambda: token_path.read_text(encoding="utf-8").strip(), ssl_ctx)

    def get_json(self, url: str, timeout: float = 15.0, whole: float = math.inf) -> dict[str, Any] | None:
        """The answer, or None on a 404; timeout is for each wait on the socket, whole for all of the answer."""
        deadline = time.monotonic() + whole
        req = urllib.request.Request(
            url,
            headers={"Authorization": f"Bearer {self._token()}", "Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, context=self.ssl_ctx, timeout=timeout) as resp:
                body = bytearray()
                while chunk := resp.read1(65536):
                    body += chunk
                    if time.monotonic() > deadline:
                        raise TimeoutError(f"no whole answer within {whole:g} s")
                data = json.loads(body)
                return data if isinstance(data, dict) else None
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise

    def list_items(self, path: str) -> list[dict[str, Any]]:
        payload = self.get_json(self.api_base + path)
        if payload is None:
            return []
        api_ver = str(payload.get("apiVersion") or "")
        raw_kind = str(payload.get("kind") or "")
        item_kind = raw_kind[:-4] if raw_kind.endswith("List") else raw_kind
        result: list[dict[str, Any]] = []
        for raw in payload.get("items") or []:
            if isinstance(raw, dict) and (clean := sanitize_item(raw, api_ver, item_kind)):
                result.append(clean)
        return result

    def fetch_cluster_items(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for path in RESOURCE_PATHS:
            items.extend(self.list_items(path))
        for path in COREDNS_PATHS:
            obj = self.get_json(self.api_base + path)
            if obj and (clean := sanitize_item(obj, "v1", "ConfigMap")):
                items.append(clean)
        return items

    def fetch_node_stats(self, ip: str, timeout: float = 5.0) -> dict[str, Any] | None:
        if not ip:
            return None
        host_fmt = f"[{ip}]" if ":" in ip else ip
        try:
            return self.get_json(f"https://{host_fmt}:{KUBELET_PORT}/stats/summary", timeout=timeout, whole=timeout)
        except Exception as exc:
            print(f"warn: kubelet stats {ip}: {exc}", file=sys.stderr, flush=True)
            return None


class ClusterState:
    """Thread-safe cache for Kubernetes topology snapshots and kubelet stats samples."""

    def __init__(
        self,
        client: KubeClient,
        *,
        poll_interval: int = POLL_INTERVAL_SECONDS,
        stats_interval: int = STATS_INTERVAL_SECONDS,
        refresh_cooldown: float = REFRESH_COOLDOWN_SECONDS,
        stale_after: float = STALE_AFTER_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.client = client
        self.poll_interval = max(30, poll_interval)
        self.stats_interval = max(5, stats_interval)
        self.refresh_cooldown = max(0.0, refresh_cooldown)
        self.stale_after = stale_after
        self._clock = clock

        self._lock = threading.Lock()
        self._poll_lock = threading.Lock()
        self._items_count = 0
        self._nodes_meta: dict[str, dict[str, Any]] = {}
        self._node_gpus: dict[str, list[dict[str, str]]] = {}

        self._cluster_pack: tuple[bytes, bytes, str] = (b"", b"", "")
        self._stats_pack: tuple[bytes, bytes, str] = (b"", b"", "")
        self._stats_history: deque[dict[str, Any]] = deque(maxlen=STATS_HISTORY_SECONDS // STATS_HISTORY_STEP_SECONDS)
        self._history_mono: float | None = None
        self._stats_history_pack: tuple[bytes, bytes, str] = (b"", b"", "")
        self._fetched_at = ""
        self._last_attempt_mono: float | None = None
        self._last_success_mono: float | None = None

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
        """Refresh the cached Kubernetes snapshot; on failure keeps the last good snapshot."""
        with self._poll_lock:
            now_mono = self._clock()
            if (
                force
                and self._last_attempt_mono is not None
                and (now_mono - self._last_attempt_mono) < self.refresh_cooldown
            ):
                return False
            self._last_attempt_mono = now_mono
            items = self.client.fetch_cluster_items()
            fetched_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            packed = _pack({"fetchedAt": fetched_at, "ttlSeconds": self.poll_interval, "items": items})
            with self._lock:
                self._items_count = len(items)
                self._cluster_pack = packed
                self._fetched_at = fetched_at
                self._last_success_mono = self._clock()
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
            entry: dict[str, Any] = {
                "ip": info["ip"],
                "ready": info["ready"],
                "cores": info["cores"],
                "memBytes": info["memBytes"],
                "gpus": gpus_snap.get(name) or [],
            }
            summary = stats_by_node.get(name)
            if summary is not None:
                node_s = summary.get("node") or {}
                cpu_obj = node_s.get("cpu") or {}
                mem_obj = node_s.get("memory") or {}
                fs_obj = node_s.get("fs") or {}
                net_obj = node_s.get("network") or {}

                if cpu_obj.get("time") is not None:
                    entry["cpuTime"] = cpu_obj["time"]
                _set_int(entry, "cpuNanoSeconds", cpu_obj, "usageCoreNanoSeconds")
                _set_int(entry, "cpuUsageNanoCores", cpu_obj, "usageNanoCores")
                _set_int(entry, "memWorkingSetBytes", mem_obj, "workingSetBytes")
                _set_int(entry, "fsUsedBytes", fs_obj, "usedBytes")
                _set_int(entry, "fsCapacityBytes", fs_obj, "capacityBytes")

                if isinstance(net_obj.get("interfaces"), list):
                    ifaces: list[dict[str, Any]] = []
                    for iface in net_obj["interfaces"]:
                        if not isinstance(iface, dict) or not iface.get("name"):
                            continue
                        row: dict[str, Any] = {"name": str(iface["name"])}
                        _set_int(row, "rxBytes", iface, "rxBytes")
                        _set_int(row, "txBytes", iface, "txBytes")
                        ifaces.append(row)
                    entry["interfaces"] = ifaces

                for pod_s in summary.get("pods") or []:
                    ref = pod_s.get("podRef") or {}
                    pns, pname = ref.get("namespace"), ref.get("name")
                    if not pns or not pname:
                        continue
                    pcpu = pod_s.get("cpu") or {}
                    pmem = pod_s.get("memory") or {}
                    pnet = pod_s.get("network") or {}
                    pod_entry: dict[str, Any] = {"node": name}
                    if pcpu.get("time") is not None:
                        pod_entry["cpuTime"] = pcpu["time"]
                    _set_int(pod_entry, "cpuNanoSeconds", pcpu, "usageCoreNanoSeconds")
                    _set_int(pod_entry, "cpuUsageNanoCores", pcpu, "usageNanoCores")
                    _set_int(pod_entry, "memWorkingSetBytes", pmem, "workingSetBytes")
                    # Taken at another moment than the pod's CPU, so a rate needs its own time.
                    if pnet.get("time") is not None:
                        pod_entry["netTime"] = pnet["time"]
                    _set_int(pod_entry, "rxBytes", pnet, "rxBytes")
                    _set_int(pod_entry, "txBytes", pnet, "txBytes")
                    pods_out[f"{pns}/{pname}"] = pod_entry
            nodes_out[name] = entry

        sample: dict[str, Any] = {
            "t": int(time.time()),
            "intervalSeconds": self.stats_interval,
            "nodes": nodes_out,
            "pods": pods_out,
        }
        packed = _pack(sample)
        with self._lock:
            self._stats_pack = packed
        now_mono = self._clock()
        # Half a read early still counts: polls take unequal time.
        if self._history_mono is None or now_mono - self._history_mono >= STATS_HISTORY_STEP_SECONDS - self.stats_interval / 2:
            self._history_mono = now_mono
            self._stats_history.append(sample)
            history_packed = _pack({"intervalSeconds": STATS_HISTORY_STEP_SECONDS, "samples": list(self._stats_history)})
            with self._lock:
                self._stats_history_pack = history_packed
        return sample

    def cluster_pack(self) -> tuple[bytes, bytes, str]:
        with self._lock:
            return self._cluster_pack

    def stats_pack(self) -> tuple[bytes, bytes, str]:
        with self._lock:
            return self._stats_pack

    def stats_history_pack(self) -> tuple[bytes, bytes, str]:
        with self._lock:
            return self._stats_history_pack

    def health(self) -> tuple[bool, dict[str, Any]]:
        with self._lock:
            ready = (
                self._last_success_mono is not None
                and (self._clock() - self._last_success_mono) <= self.stale_after
            )
            return ready, {
                "ready": ready,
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

        def _serve_pack(self, pack: tuple[bytes, bytes, str]) -> None:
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
            headers = {"ETag": etag, "Cache-Control": "no-cache", "Vary": "Accept-Encoding"}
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
                ready, payload = state.health()
                status = HTTPStatus.OK if ready else HTTPStatus.SERVICE_UNAVAILABLE
                self._send_bytes(status, json.dumps(payload).encode("utf-8"), "application/json")
                return
            if path == "/cluster":
                if urllib.parse.parse_qs(parsed.query).get("refresh") == ["1"]:
                    try:
                        state.poll_cluster(force=True)
                    except Exception as exc:
                        print(f"warn: forced refresh failed: {exc}", file=sys.stderr, flush=True)
                self._serve_pack(state.cluster_pack())
                return
            if path == "/stats":
                self._serve_pack(state.stats_pack())
                return
            if path == "/stats/history":
                self._serve_pack(state.stats_history_pack())
                return
            self._send_bytes(HTTPStatus.NOT_FOUND, b'{"error":"not found"}', "application/json")

    return Handler


def main() -> None:
    port = int(os.environ.get("PORT", "8080"))
    state = ClusterState(KubeClient.in_cluster())
    stop = threading.Event()
    first_cluster = threading.Event()

    server = ThreadingHTTPServer(("0.0.0.0", port), make_handler(state))
    server.daemon_threads = True

    def _shutdown(_signum: int, _frame: Any) -> None:
        stop.set()
        first_cluster.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    def _cluster_loop() -> None:
        while not stop.is_set():
            try:
                state.poll_cluster()
                first_cluster.set()
            except Exception as exc:
                print(f"warn: cluster poll failed: {exc}", file=sys.stderr, flush=True)
            stop.wait(state.poll_interval)

    def _stats_loop() -> None:
        first_cluster.wait()
        while not stop.is_set():
            began = time.monotonic()
            try:
                state.poll_stats()
            except Exception as exc:
                print(f"warn: stats poll failed: {exc}", file=sys.stderr, flush=True)
            # A node that is down holds up a read by seconds: the wait makes up for it, so the others' numbers stay as fresh.
            stop.wait(max(1.0, state.stats_interval - (time.monotonic() - began)))

    threading.Thread(target=_cluster_loop, daemon=True, name="cluster-poll").start()
    threading.Thread(target=_stats_loop, daemon=True, name="stats-poll").start()

    print(f"cluster-read listening on :{port} (poll={state.poll_interval}s, stats={state.stats_interval}s)", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
