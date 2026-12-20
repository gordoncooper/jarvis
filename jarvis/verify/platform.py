"""Platform standing checks, which always run, and App DNS's, which runs while the env lists it."""

from __future__ import annotations

import json
import socket
import subprocess
from collections import defaultdict
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from subprocess import CompletedProcess

import yaml

from jarvis import paths as _paths
from jarvis.env import flux_state
from jarvis.env.k3s import release
from jarvis.env.runtime import EnvError, json_object, kubeconfig_for, kubectl_command, reason, tool_env
from jarvis.paths import PRODUCT_ROOT
from jarvis.schema.env import ROOT_SOURCE
from jarvis.verify.common import Check, CheckError, CheckWarning, Context, Fetch, Issuer, Kubectl, items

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
APP_DNS_NAMESPACE = "platform-app-dns"
# How long a pod may go without being Ready, or a new StatefulSet without its pods.
NOT_READY_SECONDS = 300
LAYER = "jarvis.io/layer"
# Core's own namespaces, by its layer label, as core's other namespace selectors pick them.
CORE_LAYERS = f"{LAYER} in (platform,feature)"
# The two core runs on and doesn't label.
UNLABELLED_CORE = {"kube-system", "flux-system"}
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


def check_flux(kubectl: Kubectl, flux_git_ref: str, env: str) -> None:
    """Every Flux object is Ready for its current spec, and each Kustomization has applied its source's current artifact; a WARN while the env follows another ref than flux_git_ref."""
    listed = kubectl(["get", flux_state.SOURCES, "-A", "-o", "json"])
    sources = flux_state.source_index(items(listed, "list Flux sources"))
    follows = flux_state.followed(sources.get(("GitRepository", "flux-system", ROOT_SOURCE)), flux_git_ref)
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
        raise CheckError("; ".join([*behind, *([f"the env follows {follows}"] if follows else [])]))
    if follows:
        raise CheckWarning(f"the env follows {follows}, so merges there, Renovate's included, don't reach it until jarvis up"
                           f" --env {env} from that branch")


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
    """Each named node whose kubelet has not renewed its Lease within the Lease's own duration, with since when."""
    # The node controller still shows such a node Ready for a minute after a control-plane restart. Now is the newest
    # kube-system Lease renewal, not this machine's clock. renewTime is the node's own: one that runs fast hides a stopped
    # kubelet for that long, and one slower than the Lease's duration reads as not reporting.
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
    """Every node is Ready, its kubelet reports, and it runs the env's k3s release."""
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


def core_namespaces(kubectl: Kubectl) -> set[str]:
    listed = items(kubectl(["get", "namespaces", "-l", CORE_LAYERS, "-o", "json"]), "list core namespaces")
    return {str((item.get("metadata") or {}).get("name")) for item in listed}


def _pods_by_workload(kubectl: Kubectl) -> dict[str | None, list[dict]]:
    """Every pod, by the workload that owns it as "<Kind> <namespace>/<name>" (its DaemonSet or StatefulSet, or the Deployment owning its ReplicaSet); None for the rest."""
    def controller(meta: dict) -> tuple[object, object]:
        ref = next((ref for ref in meta.get("ownerReferences") or [] if ref.get("controller")), {})
        return ref.get("kind"), ref.get("name")

    deployments = {}
    for replica_set in items(kubectl(["get", "replicasets", "-A", "-o", "json"]), "list replicasets"):
        meta = replica_set.get("metadata") or {}
        if (owner := controller(meta))[0] == "Deployment":
            deployments[(meta.get("namespace"), meta.get("name"))] = owner[1]
    pods: dict[str | None, list[dict]] = defaultdict(list)
    for pod in items(kubectl(["get", "pods", "-A", "-o", "json"]), "list pods"):
        meta = pod.get("metadata") or {}
        namespace, (kind, name) = meta.get("namespace"), controller(meta)
        if kind == "ReplicaSet" and (namespace, name) in deployments:
            kind, name = "Deployment", deployments[(namespace, name)]
        pods[f"{kind} {namespace}/{name}" if kind in ("Deployment", "DaemonSet", "StatefulSet") else None].append(pod)
    return pods


def check_workloads(kubectl: Kubectl) -> None:
    """Every Deployment, StatefulSet and DaemonSet in core's namespaces has rolled out, as kubectl rollout status judges it, naming each of its pods not Ready with its node."""
    core = core_namespaces(kubectl)
    pods, waiting = None, []
    for item in items(kubectl(["get", WORKLOADS, "-A", "-o", "json"]), f"list {WORKLOADS}"):
        meta = item.get("metadata") or {}
        namespace, name, kind = str(meta.get("namespace")), str(meta.get("name")), str(item.get("kind"))
        if namespace not in core:
            continue
        proc = kubectl(["rollout", "status", f"{kind.lower()}/{name}", "-n", namespace, f"--timeout={ROLLOUT_TIMEOUT}"])
        if proc.returncode:
            # Each workload is one "; "-separated part, so jarvis node update's gate (update-node.yml) compares only its name.
            lines = " ".join(line for line in f"{proc.stdout}\n{proc.stderr}".splitlines() if line.strip())
            pods = _pods_by_workload(kubectl) if pods is None else pods
            unready = sorted(f"{(pod.get('spec') or {}).get('nodeName') or 'unscheduled'}: {why}"
                             for pod in pods[f"{kind} {namespace}/{name}"] if (why := _unready(pod)[0]))
            detail = f" ({', '.join(unready)})" if unready else ""
            waiting.append(f"{kind} {namespace}/{name}: {lines}{detail}")
    if waiting:
        raise CheckError("; ".join(waiting))


def check_k3s_charts(kubectl: Kubectl, kubectl_line: str) -> None:
    """Each HelmChart's latest Helm release is deployed, read from the release Secret with the highest version label."""
    # Not the Job or the Failed condition: under failurePolicy retry a failed upgrade's Job still completes, and
    # Failed stays False.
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


def _unready(pod: dict) -> tuple[str, object]:
    """Why a pod that should be running isn't Ready, and since when; "" when it is, has finished or is going."""
    meta, status = pod.get("metadata") or {}, pod.get("status") or {}
    if meta.get("deletionTimestamp") or status.get("phase") in ("Succeeded", "Failed"):
        return "", None
    containers = [*(status.get("initContainerStatuses") or []), *(status.get("containerStatuses") or [])]
    waits = [str(reason) for each in containers if (reason := ((each.get("state") or {}).get("waiting") or {}).get("reason"))]
    ready = next((c for c in status.get("conditions") or [] if c.get("type") == "Ready"), {})
    since = ready.get("lastTransitionTime") or meta.get("creationTimestamp")
    if "CrashLoopBackOff" in waits:
        return "CrashLoopBackOff", since
    if ready.get("status") == "True":
        return "", since
    return waits[0] if waits else "Pending" if status.get("phase") == "Pending" else f"not Ready since {since}", since


def _pod_problem(pod: dict, now: datetime) -> str | None:
    """Why a pod that should be running isn't: a crash loop, or too long without being Ready."""
    why, since = _unready(pod)
    return why if why == "CrashLoopBackOff" or (why and _older_than(since, now, NOT_READY_SECONDS)) else None


def _unmade(workload: dict, now: datetime) -> str | None:
    """Why a Deployment or StatefulSet can't make its pods (a quota, admission), which leaves no pod to read."""
    meta, spec, status = (workload.get(key) or {} for key in ("metadata", "spec", "status"))
    refused = next((c for c in status.get("conditions") or [] if c.get("type") == "ReplicaFailure" and c.get("status") == "True"), None)
    if refused:
        return " ".join(str(refused.get("message")).split())
    wanted, made = spec.get("replicas", 1), status.get("replicas") or 0
    if workload.get("kind") == "StatefulSet" and made < wanted and _older_than(meta.get("creationTimestamp"), now, NOT_READY_SECONDS):
        return f"{made} of {wanted} pods made; its events say whether one was refused"
    return None


def check_pods(kubectl: Kubectl, now: datetime) -> None:
    """Every pod runs and every Deployment and StatefulSet can make its pods: core's that don't fail, and any other's warn. check_workloads judges the labelled namespaces' workloads and their pods."""
    labelled = core_namespaces(kubectl)
    core = labelled | UNLABELLED_CORE
    ours, others = [], []
    for owner, pods in _pods_by_workload(kubectl).items():
        for pod in pods:
            meta = pod.get("metadata") or {}
            if not (owner and meta.get("namespace") in labelled) and (why := _pod_problem(pod, now)):
                (ours if meta.get("namespace") in core else others).append(f"{meta.get('namespace')}/{meta.get('name')}: {why}")
    for workload in items(kubectl(["get", WORKLOADS, "-A", "-o", "json"]), f"list {WORKLOADS}"):
        meta = workload.get("metadata") or {}
        # check_workloads judges the labelled namespaces'.
        if meta.get("namespace") not in labelled and (why := _unmade(workload, now)):
            (ours if meta.get("namespace") in core else others).append(
                f"{workload.get('kind')} {meta.get('namespace')}/{meta.get('name')}: {why}")
    if ours:
        raise CheckError("; ".join(sorted(ours)))
    if others:
        raise CheckWarning("; ".join(sorted(others)))


def _published(service: dict, what: str) -> list[str]:
    """The addresses ServiceLB publishes a LoadBalancer at: each edge node's."""
    ingress = ((service.get("status") or {}).get("loadBalancer") or {}).get("ingress") or []
    addresses = [str(item["ip"]) for item in ingress if isinstance(item, dict) and item.get("ip")]
    if not addresses:
        raise CheckError(f"{what} has no LoadBalancer address")
    return addresses


def traefik_addresses(kubectl: Kubectl) -> list[str]:
    """Where the LAN reaches every web name."""
    what = f"Service {TRAEFIK_NAMESPACE}/{TRAEFIK_SERVICE}"
    return _published(json_object(kubectl(["get", "service", "-n", TRAEFIK_NAMESPACE, TRAEFIK_SERVICE, "-o", "json"]), what), what)


def app_dns_addresses(kubectl: Kubectl) -> list[str]:
    """Where App DNS answers on port 53."""
    listed = items(kubectl(["get", "services", "-n", APP_DNS_NAMESPACE, "-o", "json"]), f"list {APP_DNS_NAMESPACE} services")
    balancer = next((item for item in listed if (item.get("spec") or {}).get("type") == "LoadBalancer"), {})
    return _published(balancer, f"App DNS's Service in {APP_DNS_NAMESPACE}")


def canary_body() -> str:
    """What the canary serves: ConfigMap testapp's index.html in the env's pinned core."""
    path = _paths.core_root() / "core" / "platform" / "testapp" / "testapp.yaml"
    config = next(doc for doc in yaml.safe_load_all(path.read_text(encoding="utf-8")) if doc and doc["kind"] == "ConfigMap")
    return config["data"]["index.html"]


def check_https(repo_root: Path, env: str, dns_suffix: str, fetch: Fetch, issuer: Issuer, *, addresses: Sequence[str]) -> str:
    """The canary over HTTPS on the cluster CA, at each of Traefik's addresses, whatever names them on the LAN."""
    host = f"testapp.{dns_suffix}"
    ca_file = repo_root / "envs" / env / "ca.crt"
    if not ca_file.is_file():
        raise CheckError(f"missing envs/{env}/ca.crt")
    problems, cert_issuer = [], ""
    for address in addresses:
        code, body = fetch(host, ca_file, address)
        if code or body != canary_body():
            problems.append(f"{host} at {address}: {(code and body) or 'unexpected body'}")
            continue
        code, cert_issuer = issuer(host, ca_file, address)
        if code or not cert_issuer:
            problems.append(f"{host} at {address}: certificate chain: {cert_issuer or 'empty issuer'}")
    if problems:
        raise CheckError("; ".join(problems))
    return cert_issuer


def _answers(server: str, name: str) -> list[str] | None:
    """The A records server gives for name, empty when it answers with none (yet); None when nothing answers."""
    import dns.exception
    import dns.resolver

    resolver = dns.resolver.Resolver(configure=False)
    resolver.nameservers = [server]
    resolver.lifetime = 5
    try:
        return sorted(record.address for record in resolver.resolve(name, "A"))
    except dns.exception.Timeout:
        return None
    except dns.resolver.NoNameservers as exc:
        # Raised for an answer such as SERVFAIL, and with no route to server: only an answer carries a response.
        return [] if any(response is not None for *_, response in exc.kwargs["errors"]) else None
    except dns.exception.DNSException:
        return []


# Kept as a module name so the tests can replace it.
resolve: Callable[[str, str], list[str] | None] = _answers


def _addresses(host: str) -> set[str]:
    """What this controller's own resolver gives for host; empty when it gives nothing."""
    try:
        return {str(info[4][0]) for info in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)}
    except socket.gaierror:
        return set()


def check_app_dns_names(kubectl: Kubectl, dns_suffix: str) -> str | None:
    """App DNS answers testapp with Traefik's addresses at every edge address; no answer at any warns, and a note says when this machine's own DNS doesn't."""
    host, expected, found = f"testapp.{dns_suffix}", traefik_addresses(kubectl), _addresses(f"testapp.{dns_suffix}")
    answers = {server: resolve(server, host) for server in app_dns_addresses(kubectl)}
    problems = [f"at {server}, {host} is {', '.join(given) or 'nothing'}, not Traefik's {', '.join(expected)}"
                for server, given in answers.items() if given is not None and (not given or set(given) - set(expected))]
    if silent := [server for server, given in answers.items() if given is None]:
        unanswered = (f"no answer for {host} at {', '.join(silent)}: check the pods in {APP_DNS_NAMESPACE}, and that this machine"
                      " reaches port 53 there")
        if len(silent) == len(answers):
            # The network between looks the same from here, and App DNS's pods have their own checks.
            raise CheckWarning(unanswered)
        problems.append(unanswered)
    if problems:
        raise CheckError("; ".join(problems))
    if found & set(expected):
        return None
    # How clients reach App DNS is the network's owner's, so verify only says what this machine sees.
    return f"{host} resolves to {', '.join(sorted(found)) or 'nothing'} on this machine, whose DNS doesn't ask App DNS"


def app_dns_checks(ctx: Context) -> list[Check]:
    """App DNS's standing check (its row in jarvis/features.py)."""
    return [(80, "App DNS names", lambda: check_app_dns_names(ctx.kubectl, str(ctx.values["dns_suffix"])))]


def platform_checks(ctx: Context) -> list[Check]:
    return [
        (10, "Flux Ready", lambda: check_flux(ctx.kubectl, str(ctx.values["flux_git_ref"]), ctx.env)),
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
