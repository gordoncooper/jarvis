"""Short-lived probes for jarvis verify --smoke: each makes something, checks it, and removes it."""

from __future__ import annotations

import copy
import json
import secrets
import time
from collections.abc import Callable

from jarvis.env.runtime import json_object, reason
from jarvis.verify.common import Check, CheckError, Context, items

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


def token() -> str:
    return secrets.token_hex(3)


def apply(ctx: Context, body: dict, what: str) -> None:
    proc = ctx.kubectl(["apply", "-f", "-"], input=json.dumps(body))
    if proc.returncode:
        raise CheckError(f"{what}: {reason(proc)}")


def until(what: str | Callable[[], str], done: Callable[[], bool]) -> None:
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
    until(f"namespace {NAMESPACE} was not gone", lambda: _namespace_owner(ctx) is None)


def open_scratch(ctx: Context) -> None:
    owner = _namespace_owner(ctx)
    if owner not in (None, OWNER):
        raise CheckError(f"namespace {NAMESPACE} exists and is not jarvis verify's (label {OWNER_LABEL}); nothing was changed")
    if owner == OWNER:
        _remove_namespace(ctx)
    # jarvis.io/layer: platform is why the core door takes the probe's route and core's rules hold here.
    labels = {OWNER_LABEL: OWNER, "jarvis.io/layer": "platform"}
    body = {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": NAMESPACE, "labels": labels}}
    apply(ctx, body, f"create namespace {NAMESPACE}")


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
    name = f"smoke-{token()}"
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
    apply(ctx, body, "create Certificate smoke")
    until(f"Certificate {NAMESPACE}/smoke from {ISSUER} was not Ready", lambda: _ready(ctx, "certificate", "smoke"))


def privileged(spec: dict) -> None:
    # The API server rejects privileged with allowPrivilegeEscalation false before any policy
    # sees it; with both true the pod is valid, so only admission can refuse it.
    spec["containers"][0].setdefault("securityContext", {}).update(privileged=True, allowPrivilegeEscalation=True)


def running_pod(ctx: Context, namespace: str) -> dict | None:
    """A Running pod a Deployment or StatefulSet made: no Job's, no backup mover's."""
    for pod in items(ctx.kubectl(["get", "pods", "-n", namespace, "-o", "json"]), f"list {namespace} pods"):
        owners = {o.get("kind") for o in (pod.get("metadata") or {}).get("ownerReferences") or [] if isinstance(o, dict)}
        if (pod.get("status") or {}).get("phase") == "Running" and owners & {"ReplicaSet", "StatefulSet"}:
            return pod
    return None


def pod_copy(pod: dict, name: str) -> dict:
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


def dry_run(ctx: Context, body: dict):
    answer = []

    def evaluated() -> bool:
        answer[:] = [ctx.kubectl(["create", "--dry-run=server", "-o", "name", "-f", "-"], input=json.dumps(body))]
        return UNSET_POLICY not in (answer[0].stderr or "")

    until(lambda: f"the API server had not set up admission (last: {reason(answer[0])})", evaluated)
    return answer[0]


def _unpinned(spec: dict) -> None:
    container = spec["containers"][0]
    container["image"] = container["image"].split("@")[0]


def probe_core_admission(ctx: Context) -> None:
    pod = running_pod(ctx, TESTAPP_NAMESPACE)
    if pod is None:
        raise CheckError(f"{TESTAPP_NAMESPACE} has no running pod to copy")
    plain = pod_copy(pod, f"smoke-{token()}")
    proc = dry_run(ctx, plain)
    if proc.returncode:
        raise CheckError(f"a copy of running pod {TESTAPP_NAMESPACE}/{pod['metadata'].get('name')} was refused: {reason(proc)}")
    for what, change, because in (("unpinned", _unpinned, "images-pinned"), ("privileged", privileged, "PodSecurity")):
        bad = copy.deepcopy(plain)
        change(bad["spec"])

        def refused(bad: dict = bad, what: str = what, because: str = because) -> bool:
            proc = dry_run(ctx, bad)
            if proc.returncode and because not in (proc.stderr or ""):
                raise CheckError(f"{TESTAPP_NAMESPACE} refused the {what} copy, but not for it: {reason(proc)}")
            return proc.returncode != 0

        # Kyverno may still be loading a policy platform-configs has just applied.
        until(f"{TESTAPP_NAMESPACE} still admitted the {what} copy", refused)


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
    pod = running_pod(ctx, TESTAPP_NAMESPACE)
    if pod is None:
        raise CheckError(f"{TESTAPP_NAMESPACE} has no running pod to copy")
    deny = {"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy", "metadata": {"name": "default-deny", "namespace": NAMESPACE},
            "spec": {"podSelector": {}, "policyTypes": ["Ingress", "Egress"]}}
    apply(ctx, deny, "create NetworkPolicy default-deny")
    probe = pod_copy(pod, f"smoke-{token()}")
    probe["metadata"].update(namespace=NAMESPACE, labels={"app.kubernetes.io/name": "smoke"})
    container = probe["spec"]["containers"][0]
    # testapp's volumes are its namespace's; the probe writes nothing.
    for key in ("livenessProbe", "readinessProbe", "startupProbe", "ports", "args", "volumeMounts"):
        container.pop(key, None)
    container["command"] = ["sh", "-c", _TRIES, "sh", address, str(port)]
    probe["spec"].pop("volumes", None)
    probe["spec"].update(restartPolicy="Never", containers=[container])
    apply(ctx, probe, "create the default-deny probe pod")
    name = probe["metadata"]["name"]
    until(f"Pod {NAMESPACE}/{name} did not finish", lambda: _phase(ctx, name) in ("Succeeded", "Failed"))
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
