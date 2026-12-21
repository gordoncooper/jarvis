"""Read-only cached Kubernetes topology and kubelet telemetry HTTP server."""

from __future__ import annotations

import base64
import gzip
import hashlib
import json
import os
import queue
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
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

SA_DIR = Path("/var/run/secrets/kubernetes.io/serviceaccount")
REFRESH_COOLDOWN_SECONDS = 30.0
HISTORY_WINDOW_SECONDS = 300
KUBELET_PORT = 10250

# Candidate API paths per kind; first non-404 wins (handles Flux/optional CRD version differences).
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

VIRTUAL_IFACE_PREFIXES = ("lo", "flannel", "cni", "veth", "docker", "tailscale", "kube-ipvs", "cilium", "wg", "virbr", "br-", "cali")
SPEED_GBPS = {"100m": 0.1, "1g": 1.0, "2.5g": 2.5, "5g": 5.0, "10g": 10.0}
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


def is_physical_iface(name: str) -> bool:
    """True when an interface name looks like a host physical NIC rather than a virtual overlay."""
    return bool(name) and not any(name == p or name.startswith(p) for p in VIRTUAL_IFACE_PREFIXES)


def _node_internal_ip(node: dict[str, Any]) -> str:
    for addr in (node.get("status") or {}).get("addresses") or []:
        if isinstance(addr, dict) and addr.get("type") == "InternalIP" and addr.get("address"):
            return str(addr["address"])
    return ""


def _parse_iso(stamp: Any) -> float | None:
    if not isinstance(stamp, str) or not stamp:
        return None
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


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
    """Thread-safe cache for cluster snapshots, optional lab layout, and live telemetry."""

    def __init__(
        self,
        client: KubeClient,
        *,
        cluster_name: str,
        poll_interval: int,
        metrics_interval: int,
        lab: dict[str, Any] | None,
    ) -> None:
        self.client = client
        self.cluster_name = cluster_name
        self.poll_interval = max(30, poll_interval)
        self.metrics_interval = max(5, metrics_interval)
        self.lab = lab
        self.lab_bytes = json.dumps(lab, separators=(",", ":")).encode("utf-8") if lab is not None else None

        self._lock = threading.Lock()
        self._poll_lock = threading.Lock()
        self._items: list[dict[str, Any]] = []
        self._nodes_meta: dict[str, dict[str, Any]] = {}
        self._node_gpus: dict[str, list[dict[str, str]]] = {}
        self._alerts: dict[str, list[dict[str, str]]] = {}
        self._cluster_json = b""
        self._cluster_gzip = b""
        self._etag = ""
        self._fetched_at = ""
        self._last_poll_mono = 0.0

        self._prev_node: dict[str, tuple[float, float, float, float, float, float]] = {}
        self._prev_pod: dict[str, tuple[float, float, float, float]] = {}
        max_points = max(1, HISTORY_WINDOW_SECONDS // self.metrics_interval)
        self._hist_node: dict[str, dict[str, deque[float]]] = {}
        self._hist_sw: dict[str, dict[str, deque[float]]] = {}
        self._max_points = max_points
        self._latest_metrics: bytes | None = None

        self._sub_lock = threading.Lock()
        self._subscribers: set[queue.Queue[str]] = set()

    def subscribe(self) -> queue.Queue[str]:
        q: queue.Queue[str] = queue.Queue(maxsize=16)
        with self._sub_lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q: queue.Queue[str]) -> None:
        with self._sub_lock:
            self._subscribers.discard(q)

    def _broadcast(self, frame: str) -> None:
        with self._sub_lock:
            subs = list(self._subscribers)
        for q in subs:
            try:
                q.put_nowait(frame)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(frame)
                except queue.Empty:
                    pass

    def _device_key_for_node(self, name: str, ip: str) -> str:
        if not self.lab:
            return name
        devices = self.lab.get("devices") or []
        for dev in devices:
            node_ref = dev.get("node") or {}
            if ip and node_ref.get("ip") == ip:
                return str(dev["key"])
        for dev in devices:
            node_ref = dev.get("node") or {}
            if node_ref.get("name") == name or (not node_ref and dev.get("key") == name):
                return str(dev["key"])
        return name

    def _index_cluster(self, items: list[dict[str, Any]]) -> None:
        nodes_meta: dict[str, dict[str, Any]] = {}
        node_gpus: dict[str, list[dict[str, str]]] = {}
        alerts: dict[str, list[dict[str, str]]] = {}
        now_s = time.time()

        for obj in items:
            kind = obj.get("kind")
            meta = obj.get("metadata") or {}
            if kind == "Node":
                name = str(meta.get("name") or "")
                if not name:
                    continue
                status = obj.get("status") or {}
                cap = status.get("capacity") or {}
                ip = _node_internal_ip(obj)
                ready = any(
                    c.get("type") == "Ready" and c.get("status") == "True"
                    for c in status.get("conditions") or []
                    if isinstance(c, dict)
                )
                key = self._device_key_for_node(name, ip)
                nodes_meta[name] = {
                    "name": name,
                    "ip": ip,
                    "key": key,
                    "cores": max(1.0, parse_quantity(cap.get("cpu") or "1")),
                    "mem_bytes": max(1.0, parse_quantity(cap.get("memory") or "1")),
                    "ready": ready,
                }
                if not ready:
                    alerts.setdefault(key, []).append({"sev": "bad", "t": f"Node {name} is NotReady"})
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

        for obj in items:
            kind = obj.get("kind")
            meta = obj.get("metadata") or {}
            if kind == "Pod":
                node_name = str((obj.get("spec") or {}).get("nodeName") or "")
                key = nodes_meta.get(node_name, {}).get("key", node_name)
                if not key:
                    continue
                ns, pod_name = meta.get("namespace", ""), meta.get("name", "")
                for cs in (obj.get("status") or {}).get("containerStatuses") or []:
                    waiting = ((cs.get("state") or {}).get("waiting") or {}).get("reason")
                    if waiting == "CrashLoopBackOff":
                        alerts.setdefault(key, []).append({"sev": "bad", "t": f"Pod {ns}/{pod_name} is in CrashLoopBackOff"})
            elif kind == "Certificate":
                not_after = _parse_iso((obj.get("status") or {}).get("notAfter"))
                if not_after is not None and (not_after - now_s) < 21 * 86400:
                    ns, name = meta.get("namespace", ""), meta.get("name", "")
                    days = int((not_after - now_s) // 86400)
                    sev = "bad" if days <= 0 else "warn"
                    msg = f"Certificate {ns}/{name} expired" if days <= 0 else f"Certificate {ns}/{name} expires in {days}d"
                    alerts.setdefault("_cluster", []).append({"sev": sev, "t": msg})

        self._nodes_meta = nodes_meta
        self._node_gpus = node_gpus
        self._alerts = alerts

    def poll_cluster(self, *, force: bool = False) -> bool:
        """Refresh the cached Kubernetes snapshot; returns True if a poll ran."""
        with self._poll_lock:
            now_mono = time.monotonic()
            if force and self._last_poll_mono and (now_mono - self._last_poll_mono) < REFRESH_COOLDOWN_SECONDS:
                return False
            items = self.client.fetch_cluster_items()
            fetched_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            body = {
                "name": self.cluster_name,
                "fetchedAt": fetched_at,
                "ttlSeconds": self.poll_interval,
                "items": items,
            }
            raw = json.dumps(body, separators=(",", ":")).encode("utf-8")
            gz = gzip.compress(raw, compresslevel=6)
            etag = f'"{hashlib.sha256(raw).hexdigest()[:16]}"'
            with self._lock:
                self._items = items
                self._cluster_json = raw
                self._cluster_gzip = gz
                self._etag = etag
                self._fetched_at = fetched_at
                self._last_poll_mono = now_mono
                self._index_cluster(items)
            self._broadcast(f"event: cluster\ndata: {json.dumps({'fetchedAt': fetched_at, 'etag': etag})}\n\n")
            return True

    def poll_metrics(self) -> dict[str, Any]:
        """Poll kubelet /stats/summary on all discovered nodes and build one telemetry sample."""
        with self._lock:
            nodes_snap = dict(self._nodes_meta)
            gpus_snap = dict(self._node_gpus)
            alerts_snap = {k: list(v) for k, v in self._alerts.items()}

        stats_by_node: dict[str, dict[str, Any]] = {}
        if nodes_snap:
            with ThreadPoolExecutor(max_workers=min(8, len(nodes_snap))) as pool:
                futures = {name: pool.submit(self.client.fetch_node_stats, info["ip"]) for name, info in nodes_snap.items()}
                for name, fut in futures.items():
                    data = fut.result()
                    if data:
                        stats_by_node[name] = data

        now_s = int(time.time())
        dev_out: dict[str, dict[str, Any]] = {}
        pods_out: dict[str, dict[str, float]] = {}
        cpu_vals: list[float] = []
        ew_gbps = 0.0

        for name, info in nodes_snap.items():
            key = info["key"]
            summary = stats_by_node.get(name) or {}
            node_s = summary.get("node") or {}
            cpu_obj = node_s.get("cpu") or {}
            mem_obj = node_s.get("memory") or {}
            fs_obj = node_s.get("fs") or {}
            net_obj = node_s.get("network") or {}

            sample_t = _parse_iso(cpu_obj.get("time")) or float(now_s)
            cpu_ns = float(cpu_obj.get("usageCoreNanoSeconds") or 0.0)
            mem_ws = float(mem_obj.get("workingSetBytes") or 0.0)
            mem_pct = round(min(100.0, max(0.0, (mem_ws / info["mem_bytes"]) * 100.0)), 1) if mem_ws else 0.0

            fs_cap = float(fs_obj.get("capacityBytes") or 0.0)
            fs_used = float(fs_obj.get("usedBytes") or 0.0)
            disk_pct = round(min(100.0, max(0.0, (fs_used / fs_cap) * 100.0)), 1) if fs_cap > 0 else None

            phys_rx = phys_tx = fl_rx = fl_tx = 0.0
            for iface in net_obj.get("interfaces") or []:
                if not isinstance(iface, dict):
                    continue
                iname = str(iface.get("name") or "")
                rx_b = float(iface.get("rxBytes") or 0.0)
                tx_b = float(iface.get("txBytes") or 0.0)
                if iname.startswith("flannel"):
                    fl_rx += rx_b
                    fl_tx += tx_b
                elif is_physical_iface(iname):
                    phys_rx += rx_b
                    phys_tx += tx_b

            prev = self._prev_node.get(name)
            cpu_pct = 0.0
            rx_gbps = tx_gbps = fl_gbps = 0.0
            if prev is not None and sample_t > prev[0]:
                dt = sample_t - prev[0]
                if cpu_ns >= prev[1]:
                    cpu_pct = round(min(100.0, max(0.0, ((cpu_ns - prev[1]) / 1e9) / (dt * info["cores"]) * 100.0)), 1)
                if phys_rx >= prev[2]:
                    rx_gbps = round(((phys_rx - prev[2]) * 8.0) / (dt * 1e9), 4)
                if phys_tx >= prev[3]:
                    tx_gbps = round(((phys_tx - prev[3]) * 8.0) / (dt * 1e9), 4)
                if fl_rx >= prev[4] and fl_tx >= prev[5]:
                    fl_gbps = ((fl_rx - prev[4]) + (fl_tx - prev[5])) * 8.0 / (dt * 1e9)
            elif cpu_obj.get("usageNanoCores"):
                cpu_pct = round(min(100.0, (float(cpu_obj["usageNanoCores"]) / 1e9) / info["cores"] * 100.0), 1)
            self._prev_node[name] = (sample_t, cpu_ns, phys_rx, phys_tx, fl_rx, fl_tx)

            cpu_vals.append(cpu_pct)
            ew_gbps += fl_gbps

            hist = self._hist_node.setdefault(
                key,
                {
                    "cpu": deque(maxlen=self._max_points),
                    "mem": deque(maxlen=self._max_points),
                    "net": deque(maxlen=self._max_points),
                },
            )
            hist["cpu"].append(cpu_pct)
            hist["mem"].append(mem_pct)
            hist["net"].append(round(rx_gbps + tx_gbps, 4))

            gpus = gpus_snap.get(name) or []
            dev_out[key] = {
                "kind": "node",
                "cpu": cpu_pct,
                "mem": mem_pct,
                "disk": disk_pct,
                "temp": None,
                "rx": rx_gbps,
                "tx": tx_gbps,
                "w": None,
                "gpu": bool(gpus),
                "gpus": gpus,
                "h": {"cpu": list(hist["cpu"]), "mem": list(hist["mem"]), "net": list(hist["net"])},
            }

            for pod_s in summary.get("pods") or []:
                ref = pod_s.get("podRef") or {}
                pns, pname = ref.get("namespace"), ref.get("name")
                if not pns or not pname:
                    continue
                pid = f"{pns}/{pname}"
                pcpu_obj = pod_s.get("cpu") or {}
                pt = _parse_iso(pcpu_obj.get("time")) or float(now_s)
                pcpu_ns = float(pcpu_obj.get("usageCoreNanoSeconds") or 0.0)
                pmem_mi = round(float((pod_s.get("memory") or {}).get("workingSetBytes") or 0.0) / (1024**2), 1)
                pnet = pod_s.get("network") or {}
                prx = float(pnet.get("rxBytes") or 0.0)
                ptx = float(pnet.get("txBytes") or 0.0)
                pprev = self._prev_pod.get(pid)
                cpu_m = 0.0
                rx_kbps = tx_kbps = 0.0
                if pprev is not None and pt > pprev[0]:
                    pdt = pt - pprev[0]
                    if pcpu_ns >= pprev[1]:
                        cpu_m = round(((pcpu_ns - pprev[1]) / 1e6) / pdt, 1)
                    if prx >= pprev[2]:
                        rx_kbps = round(((prx - pprev[2]) * 8.0) / (pdt * 1000.0), 1)
                    if ptx >= pprev[3]:
                        tx_kbps = round(((ptx - pprev[3]) * 8.0) / (pdt * 1000.0), 1)
                elif pcpu_obj.get("usageNanoCores"):
                    cpu_m = round(float(pcpu_obj["usageNanoCores"]) / 1e6, 1)
                self._prev_pod[pid] = (pt, pcpu_ns, prx, ptx)
                pods_out[pid] = {"cpu_m": cpu_m, "mem_mi": pmem_mi, "rx_kbps": rx_kbps, "tx_kbps": tx_kbps}

        # Derive unmanaged switch port activity from connected nodes' real NIC counters.
        if self.lab:
            links = self.lab.get("links") or []
            for dev in self.lab.get("devices") or []:
                if not str(dev.get("model", "")).startswith("switch-"):
                    continue
                skey = str(dev["key"])
                cap_gbps = float(dev.get("capacityGbps") or 16.0)
                ports: dict[str, dict[str, Any]] = {}
                total_gbps = 0.0
                for link in links:
                    ends = [link.get("a"), link.get("b")]
                    for idx, end in enumerate(ends):
                        if not isinstance(end, list) or len(end) != 2 or end[0] != skey:
                            continue
                        pnum = str(end[1]).removeprefix("port_")
                        speed = str(link.get("speed") or "1g")
                        other = ends[1 - idx]
                        peer = str(other[0]) if isinstance(other, list) and other else str(link.get("peer") or "")
                        util = 0.0
                        if peer in dev_out and dev_out[peer].get("kind") == "node":
                            link_gbps = float(dev_out[peer]["rx"]) + float(dev_out[peer]["tx"])
                            total_gbps += link_gbps
                            util = round(min(1.0, link_gbps / SPEED_GBPS.get(speed, 1.0)), 3)
                        ports[pnum] = {"link": speed, "util": util, "peer": peer}
                tput = round(min(100.0, (total_gbps / cap_gbps) * 100.0), 1) if cap_gbps > 0 else 0.0
                shist = self._hist_sw.setdefault(skey, {"tput": deque(maxlen=self._max_points)})
                shist["tput"].append(tput)
                dev_out[skey] = {"kind": "switch", "tput": tput, "w": None, "ports": ports, "h": {"tput": list(shist["tput"])}}

        sample: dict[str, Any] = {
            "t": now_s,
            "simulated": False,
            "dev": dev_out,
            "pods": pods_out,
            "alerts": alerts_snap,
            "totals": {
                "watts": None,
                "cpu": round(sum(cpu_vals) / len(cpu_vals), 1) if cpu_vals else 0.0,
                "ew": round(ew_gbps, 4),
            },
        }
        payload = json.dumps(sample, separators=(",", ":")).encode("utf-8")
        with self._lock:
            self._latest_metrics = payload
        self._broadcast(f"data: {payload.decode('utf-8')}\n\n")
        return sample

    def snapshot(self) -> tuple[bytes, bytes, str, str]:
        with self._lock:
            return self._cluster_json, self._cluster_gzip, self._etag, self._fetched_at

    def health(self) -> dict[str, Any]:
        with self._lock:
            return {
                "ok": True,
                "ready": bool(self._fetched_at),
                "fetchedAt": self._fetched_at or None,
                "nodes": len(self._nodes_meta),
                "items": len(self._items),
            }

    def latest_metrics(self) -> bytes | None:
        with self._lock:
            return self._latest_metrics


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

        def do_HEAD(self) -> None:  # noqa: N802
            self.do_GET()

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path.rstrip("/") or "/"
            if path == "/healthz":
                h = state.health()
                self._send_bytes(HTTPStatus.OK, json.dumps(h).encode("utf-8"), "application/json")
                return
            if path == "/cluster":
                qs = urllib.parse.parse_qs(parsed.query)
                if qs.get("refresh") == ["1"]:
                    try:
                        state.poll_cluster(force=True)
                    except Exception as exc:
                        print(f"warn: forced refresh failed: {exc}", file=sys.stderr, flush=True)
                raw, gz, etag, _ = state.snapshot()
                if not raw:
                    self._send_bytes(HTTPStatus.SERVICE_UNAVAILABLE, b'{"error":"initial poll pending"}', "application/json")
                    return
                if self.headers.get("If-None-Match") == etag:
                    self.send_response(HTTPStatus.NOT_MODIFIED)
                    self.send_header("ETag", etag)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                headers = {"ETag": etag, "Cache-Control": f"public, max-age={state.poll_interval}", "Vary": "Accept-Encoding"}
                if "gzip" in (self.headers.get("Accept-Encoding") or ""):
                    headers["Content-Encoding"] = "gzip"
                    self._send_bytes(HTTPStatus.OK, gz, "application/json", headers)
                else:
                    self._send_bytes(HTTPStatus.OK, raw, "application/json", headers)
                return
            if path == "/lab":
                if state.lab_bytes is None:
                    self._send_bytes(HTTPStatus.NOT_FOUND, b'{"error":"no lab layout configured"}', "application/json")
                else:
                    self._send_bytes(HTTPStatus.OK, state.lab_bytes, "application/json", {"Cache-Control": "public, max-age=300"})
                return
            if path == "/metrics":
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("X-Accel-Buffering", "no")
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                if self.command == "HEAD":
                    return
                q = state.subscribe()
                try:
                    latest = state.latest_metrics()
                    if latest:
                        self.wfile.write(b"data: " + latest + b"\n\n")
                        self.wfile.flush()
                    while True:
                        try:
                            frame = q.get(timeout=25.0)
                            self.wfile.write(frame.encode("utf-8"))
                        except queue.Empty:
                            self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                finally:
                    state.unsubscribe(q)
                return
            self._send_bytes(HTTPStatus.NOT_FOUND, b'{"error":"not found"}', "application/json")

    return Handler


def load_lab_from_env(raw_b64: str) -> dict[str, Any] | None:
    """Decode optional base64-encoded jarvis.lab/1 JSON from LAB_B64."""
    text = raw_b64.strip()
    if not text:
        return None
    data = json.loads(base64.b64decode(text).decode("utf-8"))
    return data if isinstance(data, dict) else None


def main() -> None:
    cluster_name = os.environ.get("CLUSTER_NAME", "cluster")
    poll_interval = int(os.environ.get("POLL_INTERVAL_SECONDS", "300").rstrip("s") or "300")
    metrics_interval = int(os.environ.get("METRICS_INTERVAL_SECONDS", "15").rstrip("s") or "15")
    port = int(os.environ.get("PORT", "8080"))
    lab = load_lab_from_env(os.environ.get("LAB_B64", ""))

    state = ClusterState(
        KubeClient.in_cluster(),
        cluster_name=cluster_name,
        poll_interval=poll_interval,
        metrics_interval=metrics_interval,
        lab=lab,
    )
    stop = threading.Event()

    def _cluster_loop() -> None:
        while not stop.is_set():
            try:
                state.poll_cluster()
            except Exception as exc:
                print(f"warn: cluster poll failed: {exc}", file=sys.stderr, flush=True)
            stop.wait(state.poll_interval)

    def _metrics_loop() -> None:
        while not stop.is_set():
            try:
                state.poll_metrics()
            except Exception as exc:
                print(f"warn: metrics poll failed: {exc}", file=sys.stderr, flush=True)
            stop.wait(state.metrics_interval)

    try:
        state.poll_cluster()
        state.poll_metrics()
    except Exception as exc:
        print(f"warn: initial poll failed: {exc}", file=sys.stderr, flush=True)

    threading.Thread(target=_cluster_loop, daemon=True, name="cluster-poll").start()
    threading.Thread(target=_metrics_loop, daemon=True, name="metrics-poll").start()

    server = ThreadingHTTPServer(("0.0.0.0", port), make_handler(state))
    server.daemon_threads = True

    def _shutdown(_signum: int, _frame: Any) -> None:
        stop.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)
    print(f"cluster-read listening on :{port} (poll={poll_interval}s, metrics={metrics_interval}s)", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
