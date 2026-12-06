"""Platform standing checks: Flux, nodes, core's workloads, k3s's charts, pods and LAN HTTPS, which
always run; and App DNS's, which runs while the env lists it."""

from __future__ import annotations

import json
import socket
import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from subprocess import CompletedProcess

import yaml

from jarvis import paths as _paths
from jarvis.backups.restore import kubectl_command
from jarvis.env import flux_state
from jarvis.env.k3s import release
from jarvis.env.runtime import EnvError, json_object, kubeconfig_for, reason, tool_env
from jarvis.paths import PRODUCT_ROOT
from jarvis.verify.common import Check, CheckError, Context, Fetch, Issuer, Kubectl, items

REPO_ROOT = PRODUCT_ROOT
FLUX_RESOURCES = (
    "kustomizations.kustomize.toolkit.fluxcd.io",
    "gitrepositories.source.toolkit.fluxcd.io",
    "helmreleases.helm.toolkit.fluxcd.io",
)
ENABLELB = "svccontroller.k3s.cattle.io/enablelb"
HTTP_TIMEOUT_SECONDS = 30
# k3s's bundled Traefik, which ServiceLB serves on the edge hosts.
TRAEFIK_NAMESPACE = "kube-system"
TRAEFIK_SERVICE = "traefik"
PENDING_GRACE_SECONDS = 300
# Core's own namespaces, by its layer label, as core's other namespace selectors pick them.
CORE_LAYERS = "jarvis.io/layer in (platform,feature)"
WORKLOADS = "deployments,statefulsets,daemonsets"
# How long kubectl rollout status waits on a workload that isn't there yet. Verify judges the
# state now, so only long enough for a busy API server to answer; one there passes at once.
ROLLOUT_TIMEOUT = "5s"
# The charts k3s's helm-controller installs (Traefik and its CRDs), and Helm's record of a release.
HELM_CHARTS = "helmcharts.helm.cattle.io"
HELM_RELEASE = "helm.sh/release.v1"


def role_label_prefix() -> str:
    return "node-role.jarvis.io/"


def _run(
    argv: Sequence[str], *, input: str | None = None, cwd: Path | None = None
) -> CompletedProcess[str]:
    try:
        return subprocess.run(
            list(argv),
            input=input,
            cwd=cwd,
            env=tool_env(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=HTTP_TIMEOUT_SECONDS,
            check=False,
        )
    except FileNotFoundError:
        print(f"{argv[0]} is not on PATH (run jarvis doctor)", flush=True)
        raise SystemExit(1) from None
    except subprocess.TimeoutExpired:
        return CompletedProcess(list(argv), 1, "", f"{argv[0]} timed out")


def _fetch(host: str, ca_file: Path, address: str) -> tuple[int, str]:
    """GET https://host/ at address."""
    proc = _run(
        [
            "curl",
            "-fsS",
            "--max-time",
            str(HTTP_TIMEOUT_SECONDS),
            "--cacert",
            str(ca_file),
            "--resolve",
            f"{host}:443:{address}",
            f"https://{host}/",
        ]
    )
    if proc.returncode:
        return 1, reason(proc)
    return 0, proc.stdout


def _issuer(host: str, ca_file: Path, address: str) -> tuple[int, str]:
    proc = _run(
        [
            "openssl",
            "s_client",
            "-connect",
            f"{address}:443",
            "-servername",
            host,
            "-CAfile",
            str(ca_file),
            "-no-CApath",
            "-no-CAstore",
            "-verify_return_error",
        ],
        input="",
    )
    if proc.returncode:
        lines = (proc.stderr or proc.stdout).strip().splitlines()
        useful = next(
            (
                line.strip()
                for line in lines
                if "verify error:" in line.lower()
                or "verify return code:" in line.lower()
            ),
            lines[0].strip() if lines else "certificate verify failed",
        )
        return 1, useful
    cert = _run(["openssl", "x509", "-noout", "-issuer"], input=proc.stdout)
    if cert.returncode or not cert.stdout.strip():
        return 1, "no certificate issuer"
    return 0, cert.stdout.strip()


def _inventory(repo_root: Path, env: str) -> dict[str, set[str]]:
    proc = _run(
        ["ansible-inventory", "-i", f"envs/{env}/inventory", "--list"],
        cwd=repo_root,
    )
    if proc.returncode:
        raise CheckError(f"inventory: {reason(proc)}")
    try:
        hostvars = json.loads(proc.stdout)["_meta"]["hostvars"]
        return {name: set(host["node_roles"]) for name, host in hostvars.items()}
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise CheckError("inventory: invalid node_roles") from exc


def check_flux(kubectl: Kubectl) -> None:
    """Every Flux object is Ready for its current spec, and each Kustomization has applied its
    source's current artifact (jarvis/env/flux_state.py): a Ready left from before an upgrade fails."""
    listed = kubectl(["get", flux_state.SOURCES, "-A", "-o", "json"])
    sources = flux_state.source_index(items(listed, "list Flux sources"))
    behind = []
    for resource in FLUX_RESOURCES:
        found = items(kubectl(["get", resource, "-A", "-o", "json"]), f"list {resource}")
        if not found:
            raise CheckError(f"{resource}: none found")
        for item in found:
            why = flux_state.lag(item, sources)
            if why:
                metadata = item.get("metadata") or {}
                behind.append(f"{item.get('kind')} {metadata.get('namespace')}/{metadata.get('name')}: {why}")
    if behind:
        raise CheckError("; ".join(behind))


def check_nodes(kubectl: Kubectl, roles: dict[str, set[str]]) -> None:
    listed = items(kubectl(["get", "nodes", "-o", "json"]), "list nodes")
    try:
        nodes = {
            item["metadata"]["name"]: item["metadata"].get("labels") or {}
            for item in listed
        }
    except (KeyError, TypeError) as exc:
        raise CheckError("nodes: invalid metadata") from exc
    if set(nodes) != set(roles):
        raise CheckError(
            f"node names: inventory={sorted(roles)} cluster={sorted(nodes)}"
        )
    prefix = role_label_prefix()
    for name, expected in sorted(roles.items()):
        labels = nodes[name]
        stray = sorted(f"{key}={value}" for key, value in labels.items() if key.startswith(prefix) and value != "true")
        if stray:
            raise CheckError(f"{name}: role label {', '.join(stray)}, where a role's label is \"true\"")
        got = {key.removeprefix(prefix) for key in labels if key.startswith(prefix)}
        if got != expected:
            raise CheckError(
                f"{name}: role labels {sorted(got)} != node_roles {sorted(expected)}"
            )
    edge = {name for name, assigned in roles.items() if "edge" in assigned}
    present = {
        name
        for name, labels in nodes.items()
        if labels.get(ENABLELB) == "true"
    }
    malformed = {
        name for name, labels in nodes.items() if ENABLELB in labels and name not in present
    }
    if present != edge or malformed:
        raise CheckError(f"enablelb nodes {sorted(present)} != edge nodes {sorted(edge)}")


def _node_ready(item: dict) -> bool:
    for condition in (item.get("status") or {}).get("conditions") or []:
        if isinstance(condition, dict) and condition.get("type") == "Ready":
            return condition.get("status") == "True"
    return False


def _renewed(spec: dict) -> datetime | None:
    try:
        at = datetime.fromisoformat(str(spec.get("renewTime")).replace("Z", "+00:00"))
    except ValueError:
        return None
    return at if at.tzinfo else None


def _leases(kubectl: Kubectl, namespace: str) -> dict[str, dict]:
    listed = items(kubectl(["get", "leases", "-n", namespace, "-o", "json"]), f"list {namespace} Leases")
    return {str((lease.get("metadata") or {}).get("name")): lease.get("spec") or {} for lease in listed}


def _unreported(kubectl: Kubectl, names: list[str]) -> dict[str, str]:
    """Each named node whose kubelet has not renewed its Lease within the Lease's own duration
    (the node controller's rule), with since when. In the minute after a control-plane restart,
    the node controller still shows such a node Ready. Now is the cluster's: the newest renewal
    among kube-system's Leases, which the API server (its identity Lease) and any leader-elected
    controller renew every few seconds, so the clock of the machine running verify plays no part.
    A kubelet's renewTime is its node's clock: a node whose clock is off by more than the Lease's
    duration reads as fresh."""
    clock = [at for spec in _leases(kubectl, "kube-system").values() if (at := _renewed(spec))]
    if not clock:
        raise CheckError("no Lease in kube-system to read the cluster's time from")
    now = max(clock)
    leases = _leases(kubectl, "kube-node-lease")
    stale = {}
    for name in names:
        spec = leases.get(name) or {}
        at = _renewed(spec)
        if at is None:
            stale[name] = "kubelet has not reported"
        elif now - at > timedelta(seconds=int(spec.get("leaseDurationSeconds") or 40)):
            stale[name] = (f"kubelet not reporting since {spec['renewTime']}, {int((now - at).total_seconds())} s"
                           " before the control plane")
    return stale


def check_nodes_ready(kubectl: Kubectl, *, env: str, k3s_version: str) -> None:
    """Every node is Ready, its kubelet reports, and it runs the env's k3s release (core's, or the
    env's own k3s_version)."""
    listed = sorted(items(kubectl(["get", "nodes", "-o", "json"]), "list nodes"),
                    key=lambda node: str((node.get("metadata") or {}).get("name")))  # fmt: skip
    names = [str((item.get("metadata") or {}).get("name") or "") for item in listed]
    if not all(names):
        raise CheckError("node has no name")
    problems: list[str] = []
    try:
        unreported = _unreported(kubectl, names)
    except (CheckError, EnvError) as exc:
        problems.append(str(exc))
        unreported = {}
    for name, item in zip(names, listed, strict=True):
        if not _node_ready(item):
            problems.append(f"{name}: not Ready")
        if name in unreported:
            problems.append(f"{name}: {unreported[name]}")
        running = ((item.get("status") or {}).get("nodeInfo") or {}).get("kubeletVersion")
        if running != k3s_version:
            problems.append(f"{name}: runs k3s {running}, the env pins {k3s_version}: run jarvis up --env {env}")
    if problems:
        raise CheckError("; ".join(problems))


def check_workloads(kubectl: Kubectl) -> None:
    """Every Deployment, StatefulSet and DaemonSet in core's namespaces (labelled jarvis.io/layer
    platform or feature) has rolled out, as kubectl rollout status judges it, one call each: its
    exit status is the verdict, and its own lines say what the workload waits on."""
    core = {
        str((item.get("metadata") or {}).get("name"))
        for item in items(kubectl(["get", "namespaces", "-l", CORE_LAYERS, "-o", "json"]), "list core namespaces")
    }
    waiting = []
    for item in items(kubectl(["get", WORKLOADS, "-A", "-o", "json"]), f"list {WORKLOADS}"):
        meta = item.get("metadata") or {}
        namespace, name, kind = str(meta.get("namespace")), str(meta.get("name")), str(item.get("kind"))
        if namespace not in core:
            continue
        proc = kubectl(["rollout", "status", f"{kind.lower()}/{name}", "-n", namespace, f"--timeout={ROLLOUT_TIMEOUT}"])
        if proc.returncode:
            lines = [line for line in f"{proc.stdout}\n{proc.stderr}".splitlines() if line.strip()]
            waiting.append(f"{kind} {namespace}/{name}: {'; '.join(lines)}")
    if waiting:
        raise CheckError("; ".join(waiting))


def check_k3s_charts(kubectl: Kubectl, kubectl_line: str) -> None:
    """Each HelmChart's latest Helm release is deployed: the release Secret with the highest version
    label, which helm-controller itself reads to judge a chart installed. Under failurePolicy retry,
    a failed upgrade's Job still completes and the HelmChart's Failed condition stays False, so
    neither says so, and helm-controller runs the Job again every few seconds."""
    failing = []
    for chart in items(kubectl(["get", HELM_CHARTS, "-A", "-o", "json"]), "list HelmCharts"):
        meta, spec = chart.get("metadata") or {}, chart.get("spec") or {}
        namespace, name = str(meta.get("namespace")), str(meta.get("name"))
        target = str(spec.get("targetNamespace") or namespace)
        records = items(kubectl(["get", "secrets", "-n", target, "-l", f"owner=helm,name={name}", "--field-selector",
                                 f"type={HELM_RELEASE}", "-o", "json"]), f"list {target}/{name}'s Helm releases")
        labels = [(record.get("metadata") or {}).get("labels") or {} for record in records]
        versions = {int(found["version"]): found.get("status") for found in labels if str(found.get("version")).isdigit()}
        if not versions:
            why = "no Helm release yet"
        elif versions[latest := max(versions)] != "deployed":
            why = f"its Helm release's revision {latest} is {versions[latest]}"
        else:
            continue
        job = (chart.get("status") or {}).get("jobName")
        logs = f"; read its Job's logs: {kubectl_line} logs job/{job} -n {namespace}" if job else ""
        failing.append(f"HelmChart {namespace}/{name}: {why}{logs}")
    if failing:
        raise CheckError("; ".join(failing))


def _crash_loop(status: dict) -> bool:
    for key in ("containerStatuses", "initContainerStatuses"):
        for container in status.get(key) or []:
            if not isinstance(container, dict):
                continue
            waiting = (container.get("state") or {}).get("waiting") or {}
            if waiting.get("reason") == "CrashLoopBackOff":
                return True
    return False


def _older_than(stamp: object, now: datetime, seconds: int) -> bool:
    if not isinstance(stamp, str):
        return True
    try:
        created = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return True
    if created.tzinfo is None:
        return True
    return (now.astimezone(UTC) - created.astimezone(UTC)).total_seconds() > seconds


def check_pods(kubectl: Kubectl, now: datetime) -> None:
    listed = items(kubectl(["get", "pods", "-A", "-o", "json"]), "list pods")
    stuck: list[str] = []
    for pod in listed:
        meta = pod.get("metadata") or {}
        namespace, name = meta.get("namespace"), meta.get("name")
        if not namespace or not name:
            raise CheckError("pod has no namespace or name")
        status = pod.get("status") or {}
        if _crash_loop(status):
            stuck.append(f"{namespace}/{name}: CrashLoopBackOff")
            continue
        if status.get("phase") == "Pending" and _older_than(
            meta.get("creationTimestamp"), now, PENDING_GRACE_SECONDS
        ):
            stuck.append(f"{namespace}/{name}: Pending")
    if stuck:
        raise CheckError("; ".join(sorted(stuck)))


def traefik_address(kubectl: Kubectl) -> str:
    """The address ServiceLB gives Traefik: where the LAN reaches every web name."""
    proc = kubectl(["get", "service", "-n", TRAEFIK_NAMESPACE, TRAEFIK_SERVICE, "-o", "json"])
    if proc.returncode:
        raise CheckError(f"Traefik Service: {reason(proc)}")
    ingress = ((json_object(proc, "Traefik Service").get("status") or {}).get("loadBalancer") or {}).get("ingress") or []
    address = next((item.get("ip") for item in ingress if isinstance(item, dict) and item.get("ip")), None)
    if not address:
        raise CheckError("Traefik Service has no LoadBalancer address")
    return str(address)


def canary_body() -> str:
    """What the canary serves: ConfigMap testapp's index.html in the env's pinned core."""
    path = _paths.core_root() / "core" / "platform" / "testapp" / "testapp.yaml"
    config = next(doc for doc in yaml.safe_load_all(path.read_text(encoding="utf-8")) if doc and doc["kind"] == "ConfigMap")
    return config["data"]["index.html"]


def check_https(repo_root: Path, env: str, dns_suffix: str, fetch: Fetch, issuer: Issuer, *, address: str) -> str:
    """The canary over HTTPS on the cluster CA, at Traefik's address, whatever names it on the LAN."""
    host = f"testapp.{dns_suffix}"
    ca_file = repo_root / "envs" / env / "ca.crt"
    if not ca_file.is_file():
        raise CheckError(f"missing envs/{env}/ca.crt")
    code, body = fetch(host, ca_file, address)
    if code or not body:
        raise CheckError(f"LAN HTTPS {host}: {body or 'empty body'}")
    if body != canary_body():
        raise CheckError(f"LAN HTTPS {host}: unexpected body")
    code, cert_issuer = issuer(host, ca_file, address)
    if code or not cert_issuer:
        raise CheckError(f"certificate chain {host}: {cert_issuer or 'empty issuer'}")
    return cert_issuer


def _addresses(host: str) -> set[str]:
    """What this controller's own resolver gives for host; empty when it gives nothing."""
    try:
        return {str(info[4][0]) for info in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)}
    except socket.gaierror:
        return set()


def check_app_dns_names(kubectl: Kubectl, dns_suffix: str) -> None:
    """App DNS's half of LAN HTTPS: the LAN's DNS forwards the zone to App DNS, so testapp resolves
    here to Traefik's address."""
    host, expected = f"testapp.{dns_suffix}", traefik_address(kubectl)
    found = _addresses(host)
    if expected not in found:
        raise CheckError(f"{host} resolves here to {', '.join(sorted(found)) or 'nothing'}, not Traefik's {expected}:"
                         f" make the LAN's DNS forward {dns_suffix} to App DNS at that address")


def app_dns_checks(ctx: Context) -> list[Check]:
    """App DNS's standing check (its row in jarvis/features.py)."""
    return [(80, "App DNS names", lambda: check_app_dns_names(ctx.kubectl, str(ctx.values["dns_suffix"])))]


def platform_checks(ctx: Context) -> list[Check]:
    return [
        (10, "Flux Ready", lambda: check_flux(ctx.kubectl)),
        (
            30,
            "node roles and enablelb",
            lambda: check_nodes(ctx.kubectl, ctx.roles),
        ),
        (40, "nodes Ready", lambda: check_nodes_ready(ctx.kubectl, env=ctx.env, k3s_version=release(ctx.values)[0])),
        (45, "core workloads available", lambda: check_workloads(ctx.kubectl)),
        (47, "k3s charts deployed", lambda: check_k3s_charts(ctx.kubectl, kubectl_command(kubeconfig_for(ctx.env)))),
        (50, "pod health", lambda: check_pods(ctx.kubectl, ctx.now)),
    ]
