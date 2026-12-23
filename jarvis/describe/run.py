"""What an env is, from its values and its cluster, in Jarvis's terms. It only reads, and judges nothing: verify does.

With no subject it prints the brief. nodes, cluster (core's areas: kube-system, flux-system and each namespace with core's
layer label) and a listed feature's subject (app hosting's apps, gpu's gpus) print a table, or one item when it is named. Each fact
comes from one object or file, in its units. It exits 0 once it has printed, whatever answered: Sources names what didn't.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from subprocess import CompletedProcess
from typing import Any

from jarvis import features as _features
from jarvis.describe import render
from jarvis.env import flux_state
from jarvis.env import switches as _switches
from jarvis.env.pin import TAG_PREFIX, PinError, core_pin
from jarvis.env.runtime import EnvError, Kubectl, instance_root, kubeconfig_for, repository_values, validate_cluster
from jarvis.paths import PRODUCT_ROOT
from jarvis.schema.env import ROOT_SOURCE
from jarvis.verify.common import (
    LAYER,
    UNLABELLED_CORE,
    CheckError,
    bound_kubectl,
    core_namespaces,
    items,
    role_label_prefix,
)

# Every kind core's views read, in one call; core installs each one's CRD.
KINDS = ",".join(("nodes", "namespaces", "deployments", "statefulsets", "daemonsets", "cronjobs", "persistentvolumeclaims",
                  "services", "replicationsources.volsync.backube", "gateways.gateway.networking.k8s.io",
                  "gitrepositories.source.toolkit.fluxcd.io", "fluxreports.fluxcd.controlplane.io",
                  "etcdsnapshotfiles.k3s.cattle.io"))
GROUPS = {"Deployment": "workloads", "StatefulSet": "workloads", "DaemonSet": "workloads", "CronJob": "jobs",
          "PersistentVolumeClaim": "volumes", "Service": "load_balancers"}


@dataclass(frozen=True)
class Context:
    """What a view reads; objects, by kind, is empty when the cluster wasn't read."""

    objects: dict[str, list[dict[str, Any]]]
    areas: set[str]
    env_dir: Path
    kubectl: Kubectl


@dataclass(frozen=True)
class View:
    """A subject: its lines in the brief, the keys its table shows, its items by name, and any read of its own."""

    subject: str
    brief: dict[str, Any]
    columns: tuple[str, ...]
    items: dict[str, dict[str, Any]]
    sources: dict[str, str] = field(default_factory=dict)
    cells: dict[str, Callable[[Any], Any]] = field(default_factory=dict)  # a column's value as its table shows it


def _meta(obj: dict) -> dict:
    return obj.get("metadata") or {}


def _name(obj: dict, qualified: bool = False) -> str:
    meta = _meta(obj)
    return f"{meta.get('namespace')}/{meta.get('name')}" if qualified else str(meta.get("name"))


def objects(ctx: Context, kind: str, namespaces: set[str] | None = None) -> list[dict[str, Any]]:
    """The cluster's objects of kind, in namespaces when given; of Services, only LoadBalancers; of claims, none VolSync's cache."""
    return [obj for obj in ctx.objects.get(kind, []) if (namespaces is None or _meta(obj).get("namespace") in namespaces)
            and (kind != "Service" or (obj.get("spec") or {}).get("type") == "LoadBalancer")
            and not any(owner.get("kind") == "ReplicationSource" for owner in _meta(obj).get("ownerReferences") or [])]


def line(ctx: Context, obj: dict, *, qualified: bool = False) -> dict[str, Any]:
    """One object as its line: a workload, a CronJob, a claim or a LoadBalancer."""
    kind, spec, status = str(obj.get("kind")), obj.get("spec") or {}, obj.get("status") or {}
    found: dict[str, Any] = {"name": _name(obj, qualified)}
    if kind == "DaemonSet":
        found["ready"] = f"{status.get('numberReady', 0)}/{status.get('desiredNumberScheduled', 0)}"
    elif kind in ("Deployment", "StatefulSet"):
        found["ready"] = f"{status.get('readyReplicas', 0)}/{spec.get('replicas', 1)}"
    if GROUPS.get(kind) == "workloads":
        pods = (spec.get("template") or {}).get("spec") or {}
        # Each image's name and tag, its registry's path and its digest cut.
        found["images"] = [str(each.get("image")).split("@")[0].rsplit("/", 1)[-1] for each in pods.get("containers") or []]
    elif kind == "CronJob":
        found |= {"schedule": spec.get("schedule"), "last_success": status.get("lastSuccessfulTime")}
    elif kind == "PersistentVolumeClaim":
        # A ReplicationSource names a backed-up claim, and says how each backup reads it.
        sources = [source for source in ctx.objects.get("ReplicationSource", []) if _meta(source).get("namespace")
                   == _meta(obj).get("namespace") and (source.get("spec") or {}).get("sourcePVC") == _meta(obj).get("name")]
        copies = [((source.get("spec") or {}).get("restic") or {}).get("copyMethod") for source in sources]
        found |= {"size": (status.get("capacity") or {}).get("storage"),
                  "backup": next(("snapshot" if copy == "Snapshot" else "live copy" for copy in copies), None),
                  "last_sync": next(((source.get("status") or {}).get("lastSyncTime") for source in sources), None)}
    elif kind == "Service":
        found |= {"ports": [f"{port.get('port')}/{port.get('protocol', 'TCP')}" for port in spec.get("ports") or []],
                  "addresses": [str(each["ip"]) for each in (status.get("loadBalancer") or {}).get("ingress") or [] if each.get("ip")]}
    return found


def area(ctx: Context, namespace: str) -> dict[str, list[dict[str, Any]]]:
    """A namespace's lines by group: its workloads, CronJobs, claims and LoadBalancers."""
    found: dict[str, list[dict[str, Any]]] = {group: [] for group in GROUPS.values()}
    for kind, group in GROUPS.items():
        found[group] += [line(ctx, obj) for obj in objects(ctx, kind, {namespace})]
    return found


def nodes(ctx: Context) -> View:
    """Each node as its Node object holds it, its roles from core's role labels."""
    prefix, found = role_label_prefix(), {}
    for node in ctx.objects.get("Node", []):
        status = node.get("status") or {}
        info, room = status.get("nodeInfo") or {}, status.get("allocatable") or {}
        ready = next((each for each in status.get("conditions") or [] if each.get("type") == "Ready"), {})
        found[_name(node)] = {
            "roles": sorted(key.removeprefix(prefix) for key in _meta(node).get("labels") or {} if key.startswith(prefix)),
            "ready": ready.get("status"), "since": ready.get("lastTransitionTime"), "k3s": info.get("kubeletVersion"),
            "system": info.get("osImage"), "kernel": info.get("kernelVersion"), "arch": info.get("architecture"),
            "addresses": [each.get("address") for each in status.get("addresses") or [] if each.get("type") == "InternalIP"],
            "cpu": room.get("cpu"), "memory": room.get("memory"), "pods": room.get("pods"),
        }
    brief = {"ready": sum(node["ready"] == "True" for node in found.values()), "total": len(found),
             "k3s": dict(Counter(node["k3s"] for node in found.values())),
             "roles": dict(Counter(role for node in found.values() for role in node["roles"]))}
    return View("nodes", {"nodes": brief} if found else {}, ("roles", "ready", "k3s", "cpu", "memory"), found)


def _flux(report: dict) -> dict[str, Any]:
    """The Flux Operator's own report: versions, its controllers' ready flags, two reconcilers' counts, and the sync."""
    spec = report.get("spec") or {}
    components = spec.get("components") or []
    stats = {each.get("kind"): each.get("stats") for each in spec.get("reconcilers") or []}
    sync = spec.get("sync") or {}
    reported = next((each for each in (report.get("status") or {}).get("conditions") or [] if each.get("type") == "Ready"), {})
    return {"version": (spec.get("distribution") or {}).get("version"), "operator": (spec.get("operator") or {}).get("version"),
            "controllers": {"ready": sum(each.get("ready") is True for each in components), "total": len(components)},
            "kustomizations": stats.get("Kustomization"), "helm_releases": stats.get("HelmRelease"),
            "sync": {"path": sync.get("path"), "ready": sync.get("ready")}, "reported": reported.get("lastTransitionTime")}


def cluster(ctx: Context) -> View:
    """Core's areas, each with its lines; and the brief's cluster-wide lines."""
    layers = {_name(each): (_meta(each).get("labels") or {}).get(LAYER) for each in ctx.objects.get("Namespace", [])}
    found = {name: {"layer": layers.get(name), **area(ctx, name)} for name in sorted(ctx.areas)}
    columns = ("layer", *dict.fromkeys(GROUPS.values()))
    if not ctx.objects:
        return View("cluster", {}, columns, found)
    snapshots = ctx.objects.get("ETCDSnapshotFile", [])
    reports = [obj for obj in ctx.objects.get("FluxReport", []) if _name(obj, True) == "flux-system/flux"]
    return View("cluster", {
        "flux": _flux(reports[0]) if reports else None,
        "doors": [{key: each.get(key) for key in ("name", "hostname", "protocol")}
                  for gateway in ctx.objects.get("Gateway", []) for each in (gateway.get("spec") or {}).get("listeners") or []],
        "load_balancers": [line(ctx, obj, qualified=True) for obj in objects(ctx, "Service")],
        "volumes": [each for claim in ctx.objects.get("PersistentVolumeClaim", []) if (each := line(ctx, claim, qualified=True))["backup"]],
        "snapshots": {"count": len(snapshots), "nodes": sorted({str((each.get("spec") or {}).get("nodeName")) for each in snapshots}),
                      "newest": max(filter(None, ((each.get("status") or {}).get("creationTime") for each in snapshots)), default=None)},
        "jobs": [line(ctx, obj, qualified=True) for obj in objects(ctx, "CronJob", ctx.areas)],
    }, columns, found)


def read_cluster(kubectl: Kubectl, env: str) -> tuple[dict[str, list[dict[str, Any]]], set[str]]:
    """The env's cluster's objects by kind, and core's areas, as verify picks core's namespaces."""
    validate_cluster(kubectl, env)
    areas = core_namespaces(kubectl) | UNLABELLED_CORE
    found: dict[str, list[dict[str, Any]]] = {}
    for obj in items(kubectl(["get", KINDS, "-A", "-o", "json"]), "read the cluster"):
        found.setdefault(str(obj.get("kind")), []).append(obj)
    return found, areas


def run(repo_root: Path, env: str, kubectl: Kubectl, subject: str | None = None, name: str | None = None, *,
        as_json: bool = False, now: datetime | None = None) -> int:
    env_dir = repo_root / "envs" / env
    try:
        values = repository_values(repo_root, env)
        switches, errors = _switches.load(env_dir)
        if errors:
            raise EnvError(f"{_switches.SWITCHES_FILE}: {'; '.join(errors)}")
        pin = core_pin(env_dir)[0]
    except (EnvError, PinError) as exc:
        print(f"jarvis describe: {exc}", file=sys.stderr)
        return 4
    sources = {"git": "ok"}
    try:
        found, areas = read_cluster(kubectl, env)
        sources["cluster"] = "ok"
    except (CheckError, EnvError) as exc:
        found, areas, sources["cluster"] = {}, set(), str(exc)
    ctx = Context(found, areas, env_dir, kubectl)
    views = [nodes(ctx), cluster(ctx), *(hook(ctx) for feature in _switches.listed(env_dir)
                                         if (hook := _features.hook(feature, "describe")))]
    for view in views:
        sources |= view.sources
    model: dict[str, Any] = {"env": env, "read_at": f"{(now or datetime.now(UTC)):%Y-%m-%dT%H:%M:%SZ}"}
    columns: tuple[str, ...] = ()
    cells: dict[str, Callable[[Any], Any]] = {}
    if subject is None:
        repositories = {_name(obj, True): obj for obj in found.get("GitRepository", [])}
        core = repositories.get("flux-system/core")
        follows = flux_state.followed(repositories.get(f"flux-system/{ROOT_SOURCE}"), str(values.get("flux_git_ref") or ""))
        model |= {"core": {"pin": pin.removeprefix(TAG_PREFIX),
                           **({"source": ((core.get("status") or {}).get("artifact") or {}).get("revision")} if core else {})},
                  **({"follows": follows} if follows else {}), "features": _switches.names(switches)}
        for view in views:
            model |= view.brief
    else:
        chosen = next((view for view in views if view.subject == subject), None)
        if chosen is None:
            print(f"jarvis describe: no subject {subject!r}; subjects: {', '.join(view.subject for view in views)}", file=sys.stderr)
            return 2
        if name is not None and name not in chosen.items and {sources["cluster"], *chosen.sources.values()} == {"ok"}:
            print(f"jarvis describe: no {subject} {name!r}; {subject}: {', '.join(chosen.items) or 'none'}", file=sys.stderr)
            return 2
        model[subject] = chosen.items if name is None else {key: item for key, item in chosen.items.items() if key == name}
        columns, cells = (chosen.columns, chosen.cells) if name is None else ((), {})
    model["sources"] = sources
    print(json.dumps(model, indent=2) if as_json else render.text(model, subject, columns, cells), flush=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="jarvis describe", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--env", required=True, help=argparse.SUPPRESS)
    parser.add_argument("subject", nargs="?", help="nodes, cluster, or a listed feature's (apps, gpus); none prints the brief")
    parser.add_argument("name", nargs="?", help="one of the subject's items, named exactly")
    parser.add_argument("--json", action="store_true", help="the view's model as JSON, whose keys aren't stable yet")
    args = parser.parse_args(argv)
    kubeconfig = kubeconfig_for(args.env)

    def bound(args_: list[str], input: str | None = None) -> CompletedProcess[str]:
        return bound_kubectl(args_, input=input, repo_root=PRODUCT_ROOT, kubeconfig=kubeconfig)

    return run(instance_root(PRODUCT_ROOT), args.env, bound, args.subject, args.name, as_json=args.json)


if __name__ == "__main__":
    sys.exit(main())
