"""Core's features, one row each, which core's generic code reads (core/feature/CONTRACT.md)."""

from __future__ import annotations

import base64
import functools
import importlib
import ipaddress
import json
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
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
    provides: dict[str, dict[str, Any]] = field(default_factory=dict)  # {name: {service, port, protocol}}, in its folder's build
    # Hooks, as "module:function", resolved on first call: their modules read this table.
    problems: str = ""  # (env_dir, cluster_vars) -> lines: its rules across the env's files, once its settings pass
    render: str = ""  # (env_dir, cluster_vars) -> Rendered: what jarvis render writes for it beyond its folder
    verify: str = ""  # (Context) -> checks: its standing checks (jarvis verify)
    smoke: str = ""  # (Context) -> checks: its probes (jarvis verify --smoke)
    secrets: str = ""  # (env_dir, sops=None, *, new_restic_password=False) -> lines: with sops, mints what the env lacks, by path (jarvis secrets); without, what it lacks (env-schema)
    namespaces: str = ""  # (env_dir) -> the namespaces whose volumes its own checks judge, not core's
    describe: str = ""  # (Context) -> View: its subject in jarvis describe


@dataclass(frozen=True)
class Rendered:
    files: dict[str, str] = field(default_factory=dict)  # under flux/, by path
    root: tuple[str, ...] = ()  # of those, what the root Kustomization lists
    platform: tuple[str, ...] = ()  # Components on platform-configs, from its folder
    features: tuple[str, ...] = ()  # Components on the features stage, from its folder
    substitute: dict[str, str] = field(default_factory=dict)  # values the features stage substitutes


ROWS: dict[str, Row] = {
    "alerts": Row(sealed=("alerts-notify.sops.yaml",), settings="alerts.yaml", publish=("alerts_provider",)),
    "app-dns": Row(problems="jarvis.features:app_dns_problems", render="jarvis.features:app_dns_address",
                   verify="jarvis.verify.platform:app_dns_checks", smoke="jarvis.verify.smoke:app_dns_probes"),
    "app-hosting": Row(settings="apps.yaml", holds="apps", problems="jarvis.schema.env:apps_problems",
                       render="jarvis.apps.values:rendered", verify="jarvis.verify.apps:apps_checks",
                       smoke="jarvis.verify.smoke:admission_probes", secrets="jarvis.secrets.mint:app_credentials",
                       namespaces="jarvis.verify.apps:app_namespaces", describe="jarvis.apps.describe:apps"),
    "cluster-read": Row(
        settings="cluster-read.yaml",
        publish=("poll_interval_seconds", "metrics_interval_seconds"),
        provides={"http": {"service": "cluster-read", "port": 8080, "protocol": "TCP"}},
        render="jarvis.features:cluster_read_render",
    ),
    "gpu": Row(verify="jarvis.verify.gpu:gpu_checks", describe="jarvis.describe.gpu:gpus"),
    "offsite-backup-copy": Row(sealed=("backups-offsite.sops.yaml",), verify="jarvis.verify.backups:offsite_checks"),
}


def folder(name: str) -> Path:
    return _paths.core_root() / FOLDER / name


def known() -> tuple[str, ...]:
    """The features this core ships: each row whose folder holds a kustomization.yaml."""
    return tuple(name for name in ROWS if (folder(name) / "kustomization.yaml").is_file())


@functools.cache
def objects(name: str) -> list[dict[str, Any]]:
    """The feature folder's build, where render finds the Services it provides; one that fails builds nothing."""
    from jarvis.checks.rendered import _tool

    proc = subprocess.run([_tool("kustomize"), "build", str(folder(name))], capture_output=True, text=True, check=False)
    return [doc for doc in yaml.safe_load_all(proc.stdout) if isinstance(doc, dict)] if proc.returncode == 0 else []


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
    """A listed feature's settings with its schema's defaults, or the file's problems."""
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


def rendered(env_dir: Path, listed: list[str], cluster_vars: dict[str, Any]) -> Rendered:
    """What the listed features add to the render: each one's render hook and its published settings."""
    parts = []
    for name in listed:
        row = ROWS[name]
        if row.publish:
            parts.append(Rendered(substitute={key: str(value) for key, value in settings(env_dir, name)[0].items() if key in row.publish}))
        if render := hook(name, "render"):
            parts.append(render(env_dir, cluster_vars))
    return Rendered(
        files={path: text for part in parts for path, text in part.files.items()},
        root=tuple(entry for part in parts for entry in part.root),
        platform=tuple(entry for part in parts for entry in part.platform),
        features=tuple(entry for part in parts for entry in part.features),
        substitute={key: value for part in parts for key, value in part.substitute.items()},
    )


# App DNS's address: service_cidr's 53rd, inside the band Kubernetes keeps for static ClusterIPs
# (its first 16 to 256 addresses, a sixteenth of the range), which it fills dynamically last.
_APP_DNS_HOST = 53
_STATIC_BAND_PREFIX = 22


def service_range(cluster_vars: dict[str, Any]) -> ipaddress.IPv4Network | ipaddress.IPv6Network | None:
    try:
        return ipaddress.ip_network(str(cluster_vars.get("service_cidr", "")).strip(), strict=True)
    except ValueError:
        return None  # env-schema reports service_cidr


def app_dns_address(env_dir: Path, cluster_vars: dict[str, Any]) -> Rendered:
    network = service_range(cluster_vars)
    return Rendered(substitute={"app_dns_cluster_ip": str(network.network_address + _APP_DNS_HOST)} if network else {})


def app_dns_problems(env_dir: Path, cluster_vars: dict[str, Any]) -> list[str]:
    network = service_range(cluster_vars)
    if network is None or network.prefixlen <= _STATIC_BAND_PREFIX:
        return []
    return [
        f"envs/{env_dir.name}/values/cluster-vars.yaml: service_cidr {network} is smaller than /{_STATIC_BAND_PREFIX}: App DNS"
        f" takes its address {network.network_address + _APP_DNS_HOST}, which must sit in Kubernetes' static ClusterIP band"
    ]


def cluster_read_render(env_dir: Path, _cluster_vars: dict[str, Any]) -> Rendered:
    """Substitute the env name and optional base64-encoded lab layout into cluster-read's ConfigMap."""
    cfg, _ = settings(env_dir, "cluster-read")
    lab = cfg.get("lab")
    lab_b64 = base64.b64encode(json.dumps(lab, separators=(",", ":"), sort_keys=True).encode("utf-8")).decode("ascii") if lab else ""
    return Rendered(substitute={"cluster_read_env": env_dir.name, "cluster_read_lab_b64": lab_b64})
