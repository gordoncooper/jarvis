"""App hosting's problems hook: what the env's apps get wrong, each against core's rules, its own file and the env's grants."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from jarvis import features as _features
from jarvis.env.k3s import release
from jarvis.env.runtime import warn
from jarvis.features.app_hosting import checkout as _apps_checkout
from jarvis.features.app_hosting import network as _network
from jarvis.features.app_hosting import render as _render
from jarvis.features.app_hosting import values as _apps
from jarvis.features.app_hosting.app_file import check_folder, web_labels


def apps_problems(env_dir: Path, cluster_vars: dict[str, Any]) -> list[str]:
    """App hosting's problems hook: its LAN ranges and grants, and each app at its pinned tag against core's rules and its grants."""
    rel = f"envs/{env_dir.name}/{_apps.APPS_VALUES}"
    settings = _features.settings(env_dir, "app-hosting")[0]
    data, _ = _apps.load_values(env_dir)
    errors = [f"{rel}: {p}" for p in _apps.lan_cidrs_problems(settings.get(_apps.LAN_CIDRS), cluster_vars.get("pod_cidr"),
                                                              cluster_vars.get("service_cidr"))]
    errors += [f"{rel}: {p}" for p in _apps.validate(data, _apps.lan_networks(settings))]
    apps = _apps.app_names(data)
    if not apps:
        return errors
    try:
        apps_root = _apps_checkout.apps_repo_root(env_dir)
    except _apps_checkout.AppsRepoError as exc:
        return [*errors, f"{rel}: {exc}"]
    specs: dict[str, dict[str, Any]] = {}
    for app in apps:
        if not (apps_root / app / "app.yaml").is_file():
            folder = _apps.folder(data, app)
            errors.append(f"{rel}: {app} {data[app]['version']}: no {folder}/app.yaml at tag {folder}/{data[app]['version']}")
            continue
        try:
            specs[app] = dict(_apps.app_spec(apps_root, app) or {})
        except (yaml.YAMLError, KeyError, TypeError):
            specs[app] = {}  # check_folder reports the file
    resolver = _render.providers(env_dir, data, specs, cluster_vars)
    makers: dict[str, str] = {}
    nodes = _inventory_roles(env_dir)
    for app, spec in specs.items():
        where = f"{rel}: {app} {data[app]['version']}"
        env_values, grants = data[app].get("values"), _apps.grants_for(data, app)
        network = _network.variables(grants, resolver)
        problems = check_folder(apps_root / app, env_values, release(cluster_vars)[0], network, _apps.folder(data, app))
        errors.extend(f"{where}: {problem}" for problem in problems)
        if problems:
            continue
        if env_values and not spec.get("chart"):
            errors.append(f"{where}: sets values, and the app runs no chart to take them")
        errors.extend(f"{where}: grants: {grant}: the app's file does not ask for it; remove the grant"
                      for grant in grants if not _apps.asks(spec, grant))
        refused, closed = _apps.unopened(spec, grants)
        errors.extend(f"{where}: {line}" for line in refused)
        too_big, too_small = _apps.size_problems(data, app, spec)
        off_card, no_role = _gpu_problems(spec, grants, nodes)
        errors.extend(f"{where}: {line}" for line in [*too_big, *off_card])
        for line in [*closed, *too_small, *no_role]:
            warn(f"{where}: {line}", "apps")
        for label in web_labels(apps_root / app):
            if label in makers:
                errors.append(f"{where}: web name {label}.apps.<dns suffix> is also app {makers[label]}'s; rename a web entry")
            makers.setdefault(label, app)
    # Only once every app passed: an app whose objects fail to build would read as missing its Services.
    return errors or [f"{rel}: {problem}" for problem in _network.resolve(data, specs, resolver)[1]]


def _inventory_roles(env_dir: Path) -> dict[str, list[str]]:
    """Each inventory host's roles; hosts_problems reports a broken inventory."""
    try:
        hosts = (yaml.safe_load((env_dir / "inventory" / "hosts.yml").read_text(encoding="utf-8")) or {})["all"]["hosts"]
        return {str(name): list((host or {}).get("node_roles") or []) for name, host in hosts.items()}
    except (OSError, yaml.YAMLError, KeyError, TypeError, AttributeError):
        return {}


def _gpu_problems(spec: dict[str, Any], grants: list[str], nodes: dict[str, list[str]]) -> tuple[list[str], list[str]]:
    """A gpu grant's floor below the file's or a node the inventory lacks (errors), and a node without the gpu role (warnings)."""
    gpu = _apps.gpu_grant(grants)
    if gpu is None or "gpu" not in spec:
        return [], []
    (floor, node), own = gpu, str((spec["gpu"] or {}).get("memory") or "")
    errors = [f"grants: gpu {floor}: below the app's own floor, {own}; grant gpu {own} or more"] if floor and own and int(floor[:-1]) < int(own[:-1]) else []
    if node and node not in nodes:
        errors.append(f"grants: gpu {node}: no node {node} in the inventory; name a host in inventory/hosts.yml")
    return errors, [f"grants: gpu {node}: node {node} has no gpu role, so NVIDIA's driver isn't there; add gpu to its node_roles"
                    ] if node in nodes and "gpu" not in nodes[node] else []
