"""Short-lived probes for jarvis verify --smoke: each makes something, checks it, and removes it."""

from __future__ import annotations

import copy
import json
import secrets
import time
from collections.abc import Callable

from jarvis.apps import values as _apps
from jarvis.env.runtime import json_object, reason
from jarvis.verify import platform as _platform
from jarvis.verify.common import Check, CheckError, CheckWarning, Context, items

NAMESPACE = "platform-smoke"
OWNER_LABEL = "jarvis.io/owner"
OWNER = "jarvis-verify-smoke"
ISSUER = "internal-ca"
GATEWAY_NAMESPACE, GATEWAY_NAME = "platform-gateway", "jarvis"
TESTAPP_NAMESPACE = "platform-testapp"
WAIT_SECONDS = 180
POLL_SECONDS = 5

# Kept as module names so the tests can replace them.
_sleep: Callable[[float], None] = time.sleep
_clock: Callable[[], float] = time.monotonic


def _token() -> str:
    return secrets.token_hex(3)


def _apply(ctx: Context, body: dict, what: str) -> None:
    proc = ctx.kubectl(["apply", "-f", "-"], input=json.dumps(body))
    if proc.returncode:
        raise CheckError(f"{what}: {reason(proc)}")


def _until(what: str | Callable[[], str], done: Callable[[], bool]) -> None:
    deadline = _clock() + WAIT_SECONDS
    while not done():
        if _clock() >= deadline:
            raise CheckError(f"{what() if callable(what) else what} within {WAIT_SECONDS} s")
        _sleep(POLL_SECONDS)


def _namespace_owner(ctx: Context) -> str | None:
    """Who owns platform-smoke: its owner label, "" when unlabelled, None when it does not exist."""
    proc = ctx.kubectl(["get", "namespace", NAMESPACE, "-o", "json"])
    if proc.returncode:
        if "NotFound" in (proc.stderr or ""):
            return None
        raise CheckError(f"read namespace {NAMESPACE}: {reason(proc)}")
    labels = (json_object(proc, f"namespace {NAMESPACE}").get("metadata") or {}).get("labels") or {}
    return str(labels.get(OWNER_LABEL, ""))


def _remove_namespace(ctx: Context) -> None:
    proc = ctx.kubectl(["delete", "namespace", NAMESPACE, "--ignore-not-found", "--wait=false"])
    if proc.returncode:
        raise CheckError(f"delete namespace {NAMESPACE}: {reason(proc)}")
    _until(f"namespace {NAMESPACE} was not gone", lambda: _namespace_owner(ctx) is None)


def open_scratch(ctx: Context) -> None:
    owner = _namespace_owner(ctx)
    if owner not in (None, OWNER):
        raise CheckError(f"namespace {NAMESPACE} exists and is not jarvis verify's (label {OWNER_LABEL}); nothing was changed")
    if owner == OWNER:
        _remove_namespace(ctx)
    # jarvis.io/layer: platform is why the core door takes the probe's route and core's rules hold here.
    labels = {OWNER_LABEL: OWNER, "jarvis.io/layer": "platform"}
    body = {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": NAMESPACE, "labels": labels}}
    _apply(ctx, body, f"create namespace {NAMESPACE}")


def close_scratch(ctx: Context) -> None:
    if _namespace_owner(ctx) == OWNER:
        _remove_namespace(ctx)


def _ready(ctx: Context, kind: str, name: str) -> bool:
    proc = ctx.kubectl(["get", kind, name, "-n", NAMESPACE, "-o", "json"])
    if proc.returncode:
        raise CheckError(f"read {kind} {NAMESPACE}/{name}: {reason(proc)}")
    conditions = (json_object(proc, f"{kind} {name}").get("status") or {}).get("conditions") or []
    return any(c.get("type") == "Ready" and c.get("status") == "True" for c in conditions if isinstance(c, dict))


def probe_certificate(ctx: Context) -> None:
    name = f"smoke-{_token()}"
    body = {
        "apiVersion": "cert-manager.io/v1",
        "kind": "Certificate",
        "metadata": {"name": "smoke", "namespace": NAMESPACE},
        "spec": {
            "secretName": "smoke-tls",
            "dnsNames": [f"{name}.{ctx.values['dns_suffix']}"],
            "issuerRef": {"name": ISSUER, "kind": "ClusterIssuer"},
        },
    }
    _apply(ctx, body, "create Certificate smoke")
    _until(f"Certificate {NAMESPACE}/smoke from {ISSUER} was not Ready", lambda: _ready(ctx, "certificate", "smoke"))


def _accepted(ctx: Context, name: str, seen: list[str]) -> bool:
    """Whether the route reads Accepted=True on the core door; seen keeps the last other answer."""
    proc = ctx.kubectl(["get", "httproute", name, "-n", NAMESPACE, "-o", "json"])
    if proc.returncode:
        raise CheckError(f"read HTTPRoute {NAMESPACE}/{name}: {reason(proc)}")
    for parent in (json_object(proc, f"HTTPRoute {name}").get("status") or {}).get("parents") or []:
        ref = parent.get("parentRef") or {}
        if (ref.get("name"), ref.get("namespace"), ref.get("sectionName")) != (GATEWAY_NAME, GATEWAY_NAMESPACE, "core"):
            continue
        for condition in parent.get("conditions") or []:
            if condition.get("type") == "Accepted":
                if condition.get("status") == "True":
                    return True
                seen[:] = [f"Accepted={condition.get('status')} ({condition.get('reason')})"]
    return False


def probe_app_dns(ctx: Context) -> None:
    host = f"smoke-{_token()}.{ctx.values['dns_suffix']}"
    service = {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {"name": "smoke", "namespace": NAMESPACE},
        "spec": {"ports": [{"name": "http", "port": 80}]},
    }
    route = {
        "apiVersion": "gateway.networking.k8s.io/v1",
        "kind": "HTTPRoute",
        "metadata": {"name": "smoke", "namespace": NAMESPACE},
        "spec": {
            "parentRefs": [{"name": GATEWAY_NAME, "namespace": GATEWAY_NAMESPACE, "sectionName": "core"}],
            "hostnames": [host],
            "rules": [{"backendRefs": [{"name": "smoke", "port": 80}]}],
        },
    }
    _apply(ctx, service, "create Service smoke")
    _apply(ctx, route, "create HTTPRoute smoke")
    # App DNS answers a route's name whether or not the door serves it, so the name proves the
    # path only once the core door has accepted the route.
    seen = ["no status for it"]
    door = f"{GATEWAY_NAMESPACE}/{GATEWAY_NAME} section core"
    _until(lambda: f"HTTPRoute {NAMESPACE}/smoke was not Accepted on {door} (last: {seen[0]})", lambda: _accepted(ctx, "smoke", seen))
    expected = _platform.traefik_addresses(ctx.kubectl)
    for server in _platform.app_dns_addresses(ctx.kubectl):
        _until(f"App DNS at {server} did not answer {host} with Traefik's {', '.join(expected)}",
               lambda server=server: bool(set(expected) & set(_platform.resolve(server, host) or [])))


# One risky item each, and the env exception that grants it (core/feature/app-hosting, Config).
def _privileged(spec: dict) -> None:
    # The API server rejects privileged with allowPrivilegeEscalation false before any policy
    # sees it; with both true the pod is valid, so only admission can refuse it.
    spec["containers"][0].setdefault("securityContext", {}).update(privileged=True, allowPrivilegeEscalation=True)


def _host_network(spec: dict) -> None:
    spec["hostNetwork"] = True


def _host_path(spec: dict) -> None:
    spec.setdefault("volumes", []).append({"name": "smoke-host", "hostPath": {"path": "/tmp"}})


RISKY = (("privileged", _privileged), ("host-network", _host_network), ("host-path", _host_path))


def _granted(data: dict, app: str) -> set[str]:
    return {grant.split()[0] for grant in _apps.grants_for(data, app)}


def _running_pod(ctx: Context, namespace: str) -> dict | None:
    """A Running pod a Deployment or StatefulSet made: no Job's, no backup mover's."""
    for pod in items(ctx.kubectl(["get", "pods", "-n", namespace, "-o", "json"]), f"list {namespace} pods"):
        owners = {o.get("kind") for o in (pod.get("metadata") or {}).get("ownerReferences") or [] if isinstance(o, dict)}
        if (pod.get("status") or {}).get("phase") == "Running" and owners & {"ReplicaSet", "StatefulSet"}:
            return pod
    return None


def _copy(pod: dict, name: str) -> dict:
    meta = pod.get("metadata") or {}
    spec = copy.deepcopy(pod.get("spec") or {})
    spec.pop("nodeName", None)
    labels = {key: value for key, value in (meta.get("labels") or {}).items() if key != "pod-template-hash"}
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": name, "namespace": meta.get("namespace"), "labels": labels, "annotations": dict(meta.get("annotations") or {})},
        "spec": spec,
    }


# The API server's answer while it can't evaluate a policy yet: app-file's, until it has read the App kind
# in the minute after it starts (core/feature/app-hosting/policies/admission.yaml).
UNSET_POLICY = "failed to configure policy"


def _dry_run(ctx: Context, body: dict):
    answer = []

    def evaluated() -> bool:
        answer[:] = [ctx.kubectl(["create", "--dry-run=server", "-o", "name", "-f", "-"], input=json.dumps(body))]
        return UNSET_POLICY not in (answer[0].stderr or "")

    _until(lambda: f"the API server had not set up admission (last: {reason(answer[0])})", evaluated)
    return answer[0]


def _tenant_service(ctx: Context, app: str, kind: str):
    body = {"apiVersion": "v1", "kind": "Service", "metadata": {"name": f"smoke-{_token()}", "namespace": f"app-{app}"},
            "spec": {"type": kind, "selector": {"smoke": _token()}, "ports": [{"port": 8080}]}}
    return ctx.kubectl(["create", "--dry-run=server", "-o", "name", f"--as=system:serviceaccount:flux-system:app-{app}", "-f", "-"],
                       input=json.dumps(body))


def probe_admission(ctx: Context) -> None:
    data, errors = _apps.load_values(ctx.repo_root / "envs" / ctx.env)
    if errors:
        raise CheckError(f"values: {'; '.join(errors)}")
    # The ClusterIP body admitted, app-tenant refusing the LoadBalancer refuses its type.
    for app in _apps.app_names(data)[:1]:
        proc = _tenant_service(ctx, app, "ClusterIP")
        if proc.returncode:
            raise CheckError(f"app-{app}'s tenant was refused a ClusterIP Service: {reason(proc)}")
        proc = _tenant_service(ctx, app, "LoadBalancer")
        if not proc.returncode:
            raise CheckError(f"app-{app}'s tenant was admitted a LoadBalancer, which only core makes")
        if "'app-tenant'" not in (proc.stderr or ""):
            raise CheckError(f"app-{app} refused its tenant's LoadBalancer, but not for its type: {reason(proc)}")
    for app in _apps.app_names(data):
        pod = _running_pod(ctx, f"app-{app}")
        if pod is None:
            continue
        risky = next(((grant, change) for grant, change in RISKY if grant not in _granted(data, app)), None)
        if risky is None:
            raise CheckWarning(f"app {app} holds every risky grant; no refusal to prove")
        grant, change = risky
        plain = _copy(pod, f"smoke-{_token()}")
        proc = _dry_run(ctx, plain)
        if proc.returncode:
            raise CheckError(f"a copy of running pod app-{app}/{pod['metadata'].get('name')} was refused: {reason(proc)}")
        bad = copy.deepcopy(plain)
        change(bad["spec"])
        proc = _dry_run(ctx, bad)
        if not proc.returncode:
            raise CheckError(f"app-{app} admitted a pod with {grant}, which the env does not grant it")
        if "grant:" not in (proc.stderr or ""):
            raise CheckError(f"app-{app} refused the {grant} pod, but not for the grant: {reason(proc)}")
        # A GPU only through core's claim: app-gpu turns a workload's nvidia.com/gpu into one, never a pod's.
        gpu = copy.deepcopy(plain)
        gpu["spec"]["containers"][0].setdefault("resources", {}).setdefault("limits", {})["nvidia.com/gpu"] = "1"
        proc = _dry_run(ctx, gpu)
        if not proc.returncode:
            raise CheckError(f"app-{app} admitted a pod asking for nvidia.com/gpu outside core's claim")
        if "'app-file'" not in (proc.stderr or ""):
            raise CheckError(f"app-{app} refused the nvidia.com/gpu pod, but not app-file: {reason(proc)}")
        return
    raise CheckWarning("no listed app has a running pod to copy")


def _unpinned(spec: dict) -> None:
    container = spec["containers"][0]
    container["image"] = container["image"].split("@")[0]


def probe_core_admission(ctx: Context) -> None:
    pod = _running_pod(ctx, TESTAPP_NAMESPACE)
    if pod is None:
        raise CheckError(f"{TESTAPP_NAMESPACE} has no running pod to copy")
    plain = _copy(pod, f"smoke-{_token()}")
    proc = _dry_run(ctx, plain)
    if proc.returncode:
        raise CheckError(f"a copy of running pod {TESTAPP_NAMESPACE}/{pod['metadata'].get('name')} was refused: {reason(proc)}")
    for what, change, because in (("unpinned", _unpinned, "images-pinned"), ("privileged", _privileged, "PodSecurity")):
        bad = copy.deepcopy(plain)
        change(bad["spec"])

        def refused(bad: dict = bad, what: str = what, because: str = because) -> bool:
            proc = _dry_run(ctx, bad)
            if proc.returncode and because not in (proc.stderr or ""):
                raise CheckError(f"{TESTAPP_NAMESPACE} refused the {what} copy, but not for it: {reason(proc)}")
            return proc.returncode != 0

        # Kyverno may still be loading a policy platform-configs has just applied.
        _until(f"{TESTAPP_NAMESPACE} still admitted the {what} copy", refused)


# kube-dns's metrics port, which no NetworkPolicy of core's or grant opens (k3s's manifests/coredns.yaml).
DNS_METRICS = "metrics"
DENY_SECONDS = 5
# Busybox's nc in testapp's image: the first try at once, then each 200 ms until DENY_SECONDS have passed.
_TRIES = (f'try() {{ nc -z -w 1 "$1" "$2" && echo open || echo closed; }}; echo "first $(try "$1" "$2")"; '
          f'end=$(($(date +%s) + {DENY_SECONDS})); while [ "$(date +%s)" -lt "$end" ]; do sleep 0.2; last=$(try "$1" "$2"); done; '
          'echo "last $last"')


def _dns_metrics(ctx: Context) -> tuple[str, int]:
    proc = ctx.kubectl(["get", "service", "kube-dns", "-n", "kube-system", "-o", "json"])
    if proc.returncode:
        raise CheckError(f"read Service kube-system/kube-dns: {reason(proc)}")
    spec = json_object(proc, "Service kube-dns").get("spec") or {}
    port = next((item.get("port") for item in spec.get("ports") or [] if item.get("name") == DNS_METRICS), None)
    if not spec.get("clusterIP") or not port:
        raise CheckError(f"Service kube-system/kube-dns has no port {DNS_METRICS}")
    return str(spec["clusterIP"]), int(port)


def _phase(ctx: Context, name: str) -> str:
    proc = ctx.kubectl(["get", "pod", name, "-n", NAMESPACE, "-o", "json"])
    if proc.returncode:
        raise CheckError(f"read Pod {NAMESPACE}/{name}: {reason(proc)}")
    return str((json_object(proc, f"Pod {name}").get("status") or {}).get("phase") or "")


def probe_default_deny(ctx: Context) -> str | None:
    """A new pod under default-deny is cut off from kube-dns's metrics port; a note if its first try got through."""
    address, port = _dns_metrics(ctx)
    pod = _running_pod(ctx, TESTAPP_NAMESPACE)
    if pod is None:
        raise CheckError(f"{TESTAPP_NAMESPACE} has no running pod to copy")
    deny = {"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy", "metadata": {"name": "default-deny", "namespace": NAMESPACE},
            "spec": {"podSelector": {}, "policyTypes": ["Ingress", "Egress"]}}
    _apply(ctx, deny, "create NetworkPolicy default-deny")
    probe = _copy(pod, f"smoke-{_token()}")
    probe["metadata"].update(namespace=NAMESPACE, labels={"app.kubernetes.io/name": "smoke"})
    container = probe["spec"]["containers"][0]
    # testapp's volumes are its namespace's; the probe writes nothing.
    for key in ("livenessProbe", "readinessProbe", "startupProbe", "ports", "args", "volumeMounts"):
        container.pop(key, None)
    container["command"] = ["sh", "-c", _TRIES, "sh", address, str(port)]
    probe["spec"].pop("volumes", None)
    probe["spec"].update(restartPolicy="Never", containers=[container])
    _apply(ctx, probe, "create the default-deny probe pod")
    name = probe["metadata"]["name"]
    _until(f"Pod {NAMESPACE}/{name} did not finish", lambda: _phase(ctx, name) in ("Succeeded", "Failed"))
    logs = ctx.kubectl(["logs", name, "-n", NAMESPACE])
    tries = dict(line.split(" ", 1) for line in (logs.stdout or "").splitlines() if line.startswith(("first ", "last ")))
    if logs.returncode or set(tries) != {"first", "last"}:
        raise CheckError(f"the default-deny probe gave no answer: {reason(logs) if logs.returncode else logs.stdout.strip()!r}")
    if tries["last"] != "closed":
        raise CheckError(f"a pod under default-deny still reached kube-dns {address}:{port} after {DENY_SECONDS} s: the network"
                         " plugin enforces no NetworkPolicy")
    if tries["first"] != "closed":
        return "its first try got through before default-deny reached it, the network plugin's gap; app pods wait in network-hold"
    return None


def platform_probes(ctx: Context) -> list[Check]:
    return [
        (10, f"smoke: Certificate from {ISSUER} Ready", lambda: probe_certificate(ctx)),
        (15, "smoke: core admission admits testapp's copy and refuses it unpinned or privileged", lambda: probe_core_admission(ctx)),
        (17, f"smoke: a new pod under default-deny is cut off from kube-dns's {DNS_METRICS} port", lambda: probe_default_deny(ctx)),
    ]


def app_dns_probes(ctx: Context) -> list[Check]:
    """App DNS's probe (its row in jarvis/features.py)."""
    return [(20, "smoke: a new HTTPRoute name answers at App DNS", lambda: probe_app_dns(ctx))]


def admission_probes(ctx: Context) -> list[Check]:
    """App hosting's probe (its row in jarvis/features.py)."""
    return [(30, "smoke: app admission admits a running pod's copy and refuses an ungranted risk, a GPU outside a claim and a"
                 " tenant LoadBalancer",
             lambda: probe_admission(ctx))]
