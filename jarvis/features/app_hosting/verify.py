"""Hosted apps' standing checks, which only read, and their admission probe (core/feature/app-hosting/CONTRACT.md, Health)."""

from __future__ import annotations

import copy
import json
from pathlib import Path

from jarvis.env.runtime import Kubectl, kubeconfig_for, kubectl_command, reason
from jarvis.features.app_hosting import network as _network
from jarvis.features.app_hosting import values as _apps
from jarvis.verify import smoke
from jarvis.verify.backups import backed_up, scheduled_job
from jarvis.verify.common import Check, CheckError, CheckWarning, Context, items

BASELINE_POLICIES = ("default-deny", "cluster-dns", "same-namespace")


def _list(kubectl: Kubectl, kind: str, what: str) -> list[dict]:
    return items(kubectl(["get", kind, "-A", "-o", "json"]), what)


def _key(item: dict) -> tuple[str, str]:
    meta = item.get("metadata") or {}
    return str(meta.get("namespace") or ""), str(meta.get("name") or "")


def check_app_baseline(kubectl: Kubectl, *, env: str, data: dict, dns_suffix: str) -> None:
    """The cluster-wide admission bindings exist, and each listed app's namespace holds what the env gives it."""
    namespaces = {_key(item)[1]: item for item in _list(kubectl, "namespaces", "list namespaces")}
    policies = {_key(item) for item in _list(kubectl, "networkpolicies", "list NetworkPolicies")}
    ranges = {_key(item) for item in _list(kubectl, "limitranges", "list LimitRanges")}
    quotas = {_key(item) for item in _list(kubectl, "resourcequotas", "list ResourceQuotas")}
    bindings = {_key(item)[1] for item in _list(kubectl, "validatingadmissionpolicybindings", "list admission bindings")}
    routes = _list(kubectl, "httproutes.gateway.networking.k8s.io", "list HTTPRoutes")
    web = {_key(app)[0]: ((app.get("spec") or {}).get("network") or {}).get("web") or []
           for app in _list(kubectl, "apps.hosting.jarvis.io", "list Apps")}
    problems = [f"no ValidatingAdmissionPolicyBinding {policy}" for policy in ("app-file", "app-grants") if policy not in bindings]
    listed = _apps.app_names(data)
    for app in listed:
        namespace = f"app-{app}"
        found = namespaces.get(namespace)
        if found is None:
            problems.append(f"{namespace}: no namespace")
            continue
        meta = found.get("metadata") or {}
        if (meta.get("labels") or {}).get("hosting.jarvis.io/app") != app:
            problems.append(f"{namespace}: label hosting.jarvis.io/app is not {app}")
        problems.extend(f"{namespace}: no NetworkPolicy {name}" for name in BASELINE_POLICIES if (namespace, name) not in policies)
        if (namespace, "app") not in ranges:
            problems.append(f"{namespace}: no LimitRange app")
        if (namespace, _apps.QUOTA) not in quotas:
            problems.append(f"{namespace}: no ResourceQuota {_apps.QUOTA}, so nothing caps the app")
        annotations = meta.get("annotations") or {}
        for key, value in _apps.grant_annotations(data, app, dns_suffix).items():
            if annotations.get(key) != value:
                problems.append(f"{namespace}: annotation {key} is {annotations.get(key)!r}, not the env's {value!r}")
        entries = web.get(namespace, [])
        suffixes = [f"-{entry['name']}" if entry.get("name") else "" for entry in entries]
        allowed = {f"{app}{suffix}.apps.{dns_suffix}" for suffix in suffixes}
        names = {_key(route)[1] for route in routes if _key(route)[0] == namespace}
        problems.extend(f"{namespace}: no HTTPRoute app-web{suffix}" for entry, suffix in zip(entries, suffixes, strict=True)
                        if not entry.get("ownRoute") and f"app-web{suffix}" not in names)
        for route in routes:
            if _key(route)[0] != namespace:
                continue
            for host in (route.get("spec") or {}).get("hostnames") or []:
                if host not in allowed:
                    problems.append(f"{namespace}/{_key(route)[1]}: hostname {host!r} is not a web entry's")
    if problems:
        raise CheckError("; ".join(problems))
    labelled = {name: ((item.get("metadata") or {}).get("labels") or {}).get("hosting.jarvis.io/app") for name, item in namespaces.items()}
    leftover = sorted(name for name, app in labelled.items() if app is not None and app not in listed)
    if leftover:
        raise CheckWarning(
            f"{', '.join(leftover)}: the env no longer lists these apps; delete what each left with "
            f"{', '.join(f'jarvis app remove {labelled[name]} --env {env}' for name in leftover)} (docs/add-a-hosted-app.md, Turn it off)"
        )


def check_declared_unbacked(kubectl: Kubectl, namespaces: set[str]) -> str | None:
    declared = {
        (_key(app)[0], volume.get("name"))
        for app in _list(kubectl, "apps.hosting.jarvis.io", "list Apps")
        for volume in (app.get("spec") or {}).get("volumes") or []
        if volume.get("backup") is False
    }
    reported, problems = [], []
    for pvc in _list(kubectl, "pvc", "list PVCs"):
        namespace, name = _key(pvc)
        if namespace not in namespaces or ((pvc.get("metadata") or {}).get("annotations") or {}).get("backup") != "none":
            continue
        if (pvc.get("metadata") or {}).get("labels", {}).get("app.kubernetes.io/created-by") == "volsync":
            continue
        # A StatefulSet's claim is <volume>-<set>-<n>.
        ok = any(ns == namespace and (name == volume or name.startswith(f"{volume}-")) for ns, volume in declared)
        (reported if ok else problems).append(f"{namespace}/{name}")
    if problems:
        raise CheckError(f"{', '.join(problems)}: annotated backup: none, and the app file does not declare them backup: false")
    return f"declared not backed up by the app file: {', '.join(reported)}" if reported else None


def check_app_backups(kubectl: Kubectl, *, on: list[str]) -> None:
    """Each volume backups cover in a namespace of an app with backups on has a ReplicationSource."""
    sources = {_key(item) for item in _list(kubectl, "replicationsource", "list ReplicationSources")}
    problems = [
        f"{namespace}/{name}"
        for namespace, name in map(_key, backed_up(_list(kubectl, "pvc", "list PVCs")))
        if namespace in on and (namespace, name) not in sources
    ]
    if problems:
        raise CheckError(f"{', '.join(problems)}: the app's backups are on, and no ReplicationSource")


def _copied(kind: str, item: dict) -> tuple[dict, object]:
    """The selector and target port render copied into a LoadBalancer, a need's egress allow or an ingress allow."""
    spec = item.get("spec") or {}
    if kind == "Service":
        return spec.get("selector") or {}, ((spec.get("ports") or [{}])[0]).get("targetPort")
    rule = ((spec.get("egress") or spec.get("ingress") or [{}])[0]) or {}
    pods = ((rule.get("to") or [{}])[0]).get("podSelector") if spec.get("egress") else spec.get("podSelector")
    return (pods or {}).get("matchLabels") or {}, ((rule.get("ports") or [{}])[0]).get("port")


def check_copies(kubectl: Kubectl) -> None:
    """Each LoadBalancer and allow the render copied from a named port's Service still matches it; each LoadBalancer has an address."""
    services = _list(kubectl, "services", "list Services")
    problems, waiting = [], []
    # Only core makes a LoadBalancer or a NetworkPolicy in an app namespace; a tenant's own Service can carry any annotation.
    for kind, item in [*(("Service", item) for item in services if (item.get("spec") or {}).get("type") == "LoadBalancer"),
                       *(("NetworkPolicy", item) for item in _list(kubectl, "networkpolicies", "list NetworkPolicies"))]:
        origin = ((item.get("metadata") or {}).get("annotations") or {}).get(_network.COPIED_FROM)
        if not origin:
            continue
        where = f"{kind} {'/'.join(_key(item))}"
        namespace, _, rest = origin.partition("/")
        service, _, port = rest.partition(":")
        number, _, protocol = port.partition("/")
        live = _network.service_port(services, namespace, service, int(number), protocol)
        selector, target = _copied(kind, item)
        if isinstance(live, str):
            problems.append(f"{where}: copied from {origin}, where the cluster has {live}")
        elif (selector, target) != (live.selector, live.target):
            problems.append(f"{where}: selects {selector} on {target}, and Service {namespace}/{service} selects {live.selector}"
                            f" on {live.target}; run jarvis render, and if they still differ, the app's chart renders"
                            " differently on the cluster")
        elif kind == "Service" and not ((item.get("status") or {}).get("loadBalancer") or {}).get("ingress"):
            waiting.append(f"{where} has no address yet: ServiceLB places port {(item['spec']['ports'][0])['port']}/{protocol}"
                           " once no other LoadBalancer holds it")
    if problems:
        raise CheckError("; ".join(problems))
    if waiting:
        raise CheckWarning("; ".join(waiting))


def check_gpu_nodes(kubectl: Kubectl, data: dict) -> str:
    """Each listed app's claim holds a card on the node its gpu grant names; a claim left waiting while another namespace holds a card there warns."""
    placed = {f"app-{app}": gpu[1] for app in _apps.app_names(data) if (gpu := _apps.gpu_grant(_apps.grants_for(data, app))) and gpu[1]}
    claims = _list(kubectl, "resourceclaims.resource.k8s.io", "list ResourceClaims")
    held = {(_key(claim), result.get("pool")) for claim in claims
            for result in (((claim.get("status") or {}).get("allocation") or {}).get("devices") or {}).get("results") or []
            if result.get("driver") == "gpu.nvidia.com"}  # fmt: skip
    problems = [f"{'/'.join(claim)} holds a card on {pool}, not {placed[claim[0]]}, which the env's grant names;"
                " restart its workload so app-gpu sets the node"
                for claim, pool in sorted(held) if claim[0] in placed and pool != placed[claim[0]]]
    if problems:
        raise CheckError("; ".join(problems))
    allocated, waiting = {claim for claim, _pool in held}, []
    for claim in map(_key, claims):
        if claim[0] not in placed or claim in allocated:
            continue
        others = sorted({other[0] for other, pool in held if pool == placed[claim[0]] and other[0] != claim[0]})
        if others:
            waiting.append(f"{'/'.join(claim)} waits for a card on {placed[claim[0]]}, which {', '.join(others)} holds (DRA doesn't preempt)")
    if waiting:
        raise CheckWarning("; ".join(waiting))
    return ", ".join(f"{namespace} on {node}" for namespace, node in sorted(placed.items()))


def app_namespaces(env_dir: Path) -> set[str]:
    """The listed apps' namespaces, whose volumes these checks judge."""
    return {f"app-{app}" for app in _apps.app_names(_apps.load_values(env_dir)[0])}


def apps_checks(ctx: Context) -> list[Check]:
    """App hosting's standing checks (its row in jarvis/features/__init__.py), with an app listed or none."""
    env_dir = ctx.repo_root / "envs" / ctx.env
    data, errors = _apps.load_values(env_dir)
    if errors:
        raise CheckError(f"values/apps.yaml: {'; '.join(errors)}")
    on = [f"app-{app}" for app in _apps.app_names(data) if _apps.backups_on(data, app)]
    return [
        (70, "hosted app baseline", lambda: check_app_baseline(ctx.kubectl, env=ctx.env, data=data, dns_suffix=str(ctx.values["dns_suffix"]))),
        (71, "hosted app volumes", lambda: check_declared_unbacked(ctx.kubectl, app_namespaces(env_dir))),
        (72, "hosted app backups", lambda: check_app_backups(ctx.kubectl, on=on)),
        (73, "hosted app LAN ports and needs", lambda: check_copies(ctx.kubectl)),
        (74, "hosted app revoked grants", lambda: scheduled_job(ctx.kubectl, "app-grant-revoke", "app-grant-revoke", kubectl_command(
            kubeconfig_for(ctx.env)), ctx.now, namespace="platform-app-hosting")),
        *([(75, "hosted app GPU nodes", lambda: check_gpu_nodes(ctx.kubectl, data))]
          if any((_apps.gpu_grant(_apps.grants_for(data, app)) or ("", ""))[1] for app in _apps.app_names(data)) else []),
    ]


# One risky item each, and the grant that opens it (core/feature/app-hosting/GRANTS.md).
def _host_network(spec: dict) -> None:
    spec["hostNetwork"] = True


def _host_path(spec: dict) -> None:
    spec.setdefault("volumes", []).append({"name": "smoke-host", "hostPath": {"path": "/tmp"}})


RISKY = (("privileged", smoke.privileged), ("host-network", _host_network), ("host-path", _host_path))


def _granted(data: dict, app: str) -> set[str]:
    return {grant.split()[0] for grant in _apps.grants_for(data, app)}


def _tenant_service(ctx: Context, app: str, kind: str):
    body = {"apiVersion": "v1", "kind": "Service", "metadata": {"name": f"smoke-{smoke.token()}", "namespace": f"app-{app}"},
            "spec": {"type": kind, "selector": {"smoke": smoke.token()}, "ports": [{"port": 8080}]}}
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
        pod = smoke.running_pod(ctx, f"app-{app}")
        if pod is None:
            continue
        risky = next(((grant, change) for grant, change in RISKY if grant not in _granted(data, app)), None)
        if risky is None:
            raise CheckWarning(f"app {app} holds every risky grant; no refusal to prove")
        grant, change = risky
        plain = smoke.pod_copy(pod, f"smoke-{smoke.token()}")
        proc = smoke.dry_run(ctx, plain)
        if proc.returncode:
            raise CheckError(f"a copy of running pod app-{app}/{pod['metadata'].get('name')} was refused: {reason(proc)}")
        bad = copy.deepcopy(plain)
        change(bad["spec"])
        proc = smoke.dry_run(ctx, bad)
        if not proc.returncode:
            raise CheckError(f"app-{app} admitted a pod with {grant}, which the env does not grant it")
        if "grant:" not in (proc.stderr or ""):
            raise CheckError(f"app-{app} refused the {grant} pod, but not for the grant: {reason(proc)}")
        # A GPU only through core's claim: app-gpu turns a workload's nvidia.com/gpu into one, never a pod's.
        gpu = copy.deepcopy(plain)
        gpu["spec"]["containers"][0].setdefault("resources", {}).setdefault("limits", {})["nvidia.com/gpu"] = "1"
        proc = smoke.dry_run(ctx, gpu)
        if not proc.returncode:
            raise CheckError(f"app-{app} admitted a pod asking for nvidia.com/gpu outside core's claim")
        if "'app-file'" not in (proc.stderr or ""):
            raise CheckError(f"app-{app} refused the nvidia.com/gpu pod, but not app-file: {reason(proc)}")
        return
    raise CheckWarning("no listed app has a running pod to copy")


def admission_probes(ctx: Context) -> list[Check]:
    """App hosting's probe (its row in jarvis/features/__init__.py)."""
    return [(30, "smoke: app admission admits a running pod's copy and refuses an ungranted risk, a GPU outside a claim and a"
                 " tenant LoadBalancer",
             lambda: probe_admission(ctx))]
