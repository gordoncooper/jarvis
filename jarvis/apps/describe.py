"""App hosting's subject in jarvis describe (its row in jarvis/features.py): each app the env lists, and its objects."""

from __future__ import annotations

from typing import Any

from jarvis.apps import values as _apps
from jarvis.describe.run import Context, View, area
from jarvis.env.runtime import EnvError
from jarvis.verify.common import CheckError, items

# What only app hosting's view reads.
KINDS = "apps.hosting.jarvis.io,httproutes.gateway.networking.k8s.io,kustomizations.kustomize.toolkit.fluxcd.io"
COLUMNS = ("version", "applied", "workloads", "web", "load_balancers", "volumes")


def _applied(ref: Any) -> Any:
    """An applied revision in the table: its tag's version and 12 hex of its commit (refs/tags/<app>/v1.2.3@sha1:<hex>)."""
    version, _, commit = str(ref).rpartition("/")[2].partition("@sha1:")
    return f"{version}@{commit[:12]}" if ref and commit else ref


def _in(found: list[dict[str, Any]], kind: str, namespace: str) -> list[dict[str, Any]]:
    return [obj for obj in found if obj.get("kind") == kind and (obj.get("metadata") or {}).get("namespace") == namespace]


def apps(ctx: Context) -> View:
    """Each listed app: its version and grants as the env writes them, and from the cluster what each one runs and opens."""
    data, errors = _apps.load_values(ctx.env_dir)
    if errors:
        return View("apps", {}, COLUMNS, {}, {"apps": f"{_apps.APPS_VALUES}: {'; '.join(each.splitlines()[0] for each in errors)}"})
    found = {app: {"version": data[app].get("version"), "grants": _apps.grants_for(data, app)} for app in _apps.app_names(data)}
    brief = {"apps": {app: item["version"] for app, item in found.items()}} if found else {}
    if not ctx.objects:
        return View("apps", brief, COLUMNS, found)
    try:
        own = items(ctx.kubectl(["get", KINDS, "-A", "-o", "json"]), "read the apps")
    except (CheckError, EnvError) as exc:
        return View("apps", brief, COLUMNS, found, {"apps": str(exc)})
    for app, item in found.items():
        namespace = f"app-{app}"
        lines = area(ctx, namespace)
        # An app is untrusted and an image is close to free text, so its workloads give only their ready counts.
        lines["workloads"] = [{key: value for key, value in each.items() if key != "images"} for each in lines["workloads"]]
        spec = next(iter(_in(own, "App", namespace)), {}).get("spec") or {}
        network = spec.get("network") or {}
        applied = [obj for obj in _in(own, "Kustomization", "flux-system") if obj["metadata"].get("name") == f"app-{app}-file"]
        item |= {
            "applied": next(((obj.get("status") or {}).get("lastAppliedRevision") for obj in applied), None),
            "web": [host for route in _in(own, "HTTPRoute", namespace) for host in (route.get("spec") or {}).get("hostnames") or []],
            "ports": [f"{port['name']} {port['service']}:{port['port']}/{port['protocol']}" for port in network.get("ports") or []],
            "needs": network.get("needs") or [],
            # The GPU its file asks for: its memory floor, or any card.
            "gpu": None if "gpu" not in spec else (spec["gpu"] or {}).get("memory", "any"),
            **lines,
        }
    return View("apps", brief, COLUMNS, found, {"apps": "ok"}, {"applied": _applied})
