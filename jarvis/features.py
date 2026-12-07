"""Core's features, one row each, which core's generic code reads (core/feature/CONTRACT.md).

A row is what a feature brings beyond its folder: the sealed files it applies, its settings file
and the keys of it the features stage substitutes, and the hooks core calls while an env lists
it. Its folder says the rest (CONTRACT.md there): its objects, the patches/ Component it puts on
platform-configs, its settings' schema. A feature is known while its folder holds a
kustomization.yaml, so deleting the folder retires it.
"""

from __future__ import annotations

import functools
import importlib
import ipaddress
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from jarvis import paths as _paths
from jarvis.schema import values as _values

FOLDER = "core/feature"
# A feature's own patches to platform objects, its settings' schema and its host step, in its folder.
PATCHES = "patches"
SETTINGS_SCHEMA = "values.schema.json"
HOST = "host.yml"


@dataclass(frozen=True)
class Row:
    sealed: tuple[str, ...] = ()  # files under secrets/ it applies; required while listed
    settings: str = ""  # its values file under values/; its schema is its folder's values.schema.json
    publish: tuple[str, ...] = ()  # settings keys the features stage substitutes
    holds: str = ""  # a settings key that must be empty while the feature is off
    # Hooks, as "module:function", resolved on first call: their modules read this table.
    problems: str = ""  # (env_dir, cluster_vars) -> lines: env-schema's rules that span its files
    render: str = ""  # (cluster_vars) -> values the features stage substitutes beyond its settings
    verify: str = ""  # (Context) -> checks: its standing checks (jarvis verify)
    smoke: str = ""  # (Context) -> checks: its probes (jarvis verify --smoke)
    namespaces: str = ""  # (env_dir) -> the namespaces whose volumes its own checks judge, not core's


ROWS: dict[str, Row] = {
    "alerts": Row(sealed=("alerts-notify.sops.yaml",), settings="alerts.yaml", publish=("alerts_provider",)),
    "app-dns": Row(problems="jarvis.features:app_dns_problems", render="jarvis.features:app_dns_address",
                   verify="jarvis.verify.platform:app_dns_checks", smoke="jarvis.verify.smoke:app_dns_probes"),
    "app-hosting": Row(settings="apps.yaml", holds="apps", verify="jarvis.verify.apps:apps_checks",
                       smoke="jarvis.verify.smoke:admission_probes", namespaces="jarvis.verify.apps:app_namespaces"),
    "offsite-backup-copy": Row(sealed=("backups-offsite.sops.yaml",), verify="jarvis.verify.backups:offsite_checks"),
}


def folder(name: str) -> Path:
    return _paths.core_root() / FOLDER / name


def known() -> tuple[str, ...]:
    """The features this core ships: each row whose folder holds a kustomization.yaml."""
    return tuple(name for name in ROWS if (folder(name) / "kustomization.yaml").is_file())


def has_patches(name: str) -> bool:
    return (folder(name) / PATCHES / "kustomization.yaml").is_file()


@functools.cache
def hook(name: str, field: str) -> Callable[..., Any] | None:
    """The row's hook for field, or None."""
    target = getattr(ROWS[name], field)
    if not target:
        return None
    module, _, function = target.partition(":")
    return getattr(importlib.import_module(module), function)


def settings(env_dir: Path, name: str) -> tuple[dict[str, Any], list[str]]:
    """A listed feature's settings with its schema's defaults, or the file's problems. A missing
    or empty file holds no setting."""
    path = env_dir / "values" / ROWS[name].settings
    rel = f"envs/{env_dir.name}/values/{ROWS[name].settings}"
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.is_file() else None
    except yaml.YAMLError as exc:
        return {}, [f"{rel}: invalid YAML: {exc}"]
    data = {} if data is None else data
    schema = folder(name) / SETTINGS_SCHEMA
    problems = _values.problems(schema, data, rel)
    return ({} if problems else {**_values.defaults(schema), **data}), problems


def substitute(env_dir: Path, listed: list[str], cluster_vars: dict[str, Any]) -> dict[str, str]:
    """What the features stage substitutes: each listed feature's published settings, and what
    its render hook gives."""
    values: dict[str, str] = {}
    for name in listed:
        row = ROWS[name]
        if row.settings:
            data, _ = settings(env_dir, name)
            values.update({key: str(data[key]) for key in row.publish if key in data})
        if render := hook(name, "render"):
            values.update(render(cluster_vars))
    return values


# App DNS's address: service_cidr's 53rd, inside the band Kubernetes keeps for static ClusterIPs
# (its first 16 to 256 addresses, a sixteenth of the range), which it fills dynamically last.
_APP_DNS_HOST = 53
_STATIC_BAND_PREFIX = 22


def _service_range(cluster_vars: dict[str, Any]) -> ipaddress.IPv4Network | ipaddress.IPv6Network | None:
    try:
        return ipaddress.ip_network(str(cluster_vars.get("service_cidr", "")).strip(), strict=True)
    except ValueError:
        return None  # env-schema reports service_cidr


def app_dns_address(cluster_vars: dict[str, Any]) -> dict[str, str]:
    network = _service_range(cluster_vars)
    return {"app_dns_cluster_ip": str(network.network_address + _APP_DNS_HOST)} if network else {}


def app_dns_problems(env_dir: Path, cluster_vars: dict[str, Any]) -> list[str]:
    network = _service_range(cluster_vars)
    if network is None or network.prefixlen <= _STATIC_BAND_PREFIX:
        return []
    return [
        f"envs/{env_dir.name}/values/cluster-vars.yaml: service_cidr {network} is smaller than /{_STATIC_BAND_PREFIX}: App DNS"
        f" takes its address {network.network_address + _APP_DNS_HOST}, which must sit in Kubernetes' static ClusterIP band"
    ]
