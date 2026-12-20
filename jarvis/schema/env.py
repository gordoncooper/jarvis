"""Env validation for envs/<env>/ (CONTRACT: schema/CONTRACT.md)."""

from __future__ import annotations

import ipaddress
import os
import re
import zoneinfo
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml

from jarvis import features as _features
from jarvis.apps import checkout as _apps_checkout
from jarvis.apps import values as _apps
from jarvis.apps.app_file import check_folder, web_labels
from jarvis.env import switches as _switches
from jarvis.env.k3s import release
from jarvis.env.runtime import instance_root  # noqa: F401  (the one INSTANCE resolver)
from jarvis.schema import values as _values
from jarvis.secrets import age as _age
from jarvis.secrets import recipients as _recipients

_DEFAULTS = _values.defaults(_values.CLUSTER_VARS)
DEFAULT_SSH_USER = _DEFAULTS["ssh_user"]
# The root GitRepository includes the core source at this directory, so env files
# reach core as <root>/core/... . In the product checkout, core is the checkout itself.
CORE_SOURCE_DIR = "core"
# The root source, and the file that declares it with the core source and the root Kustomization.
ROOT_SOURCE = "flux-system"
SYNC_FILE = "sync.yaml"
# The sealed read-only deploy key an ssh:// root reads with.
DEPLOY_KEY_FILE = "flux-deploy-key.sops.yaml"
# Sealed once jarvis secrets has run; platform-configs applies the last two.
_BOOTSTRAP_SEALED = ("k3s-token", "cert-manager-ca", "backups-restic")
# Each values file and the schema that holds its shape. switches_problems applies switches'.
_FILES = {
    "values/cluster-vars.yaml": _values.CLUSTER_VARS,
    "inventory/hosts.yml": "hosts",
}

# ENVS="<env> [<env>...]" limits validate_env_tree and the env-level checks to those envs, so an
# instance CI can check each env against the core tag that env pins. Unset, every env.
ENVS_VAR = "ENVS"

_K3S_VERSION = re.compile(r"^v(\d+\.\d+\.\d+)\+k3s\d+$")
_SINGLETON_ROLES = ("control_plane", "backup")


class ValidationError(Exception):
    """One or more env schema violations."""

    def __init__(self, messages: list[str]) -> None:
        self.messages = messages
        super().__init__("\n".join(messages))


def env_dirs(root: Path) -> list[Path]:
    """The env folders under root/envs/ the env-level checks act on."""
    base = Path(root) / "envs"
    found = sorted(path for path in base.iterdir() if path.is_dir()) if base.is_dir() else []
    wanted = os.environ.get(ENVS_VAR, "").replace(",", " ").split()
    return [path for path in found if path.name in wanted] if wanted else found


def kubernetes_version_from_k3s(value: str) -> str | None:
    """Return major.minor.0 for kubeconform schemas, or None when the pin does not match."""
    match = _K3S_VERSION.fullmatch(value.strip())
    if match is None:
        return None
    major, minor, _patch = match.group(1).split(".")
    return f"{major}.{minor}.0"


def resolve_cluster_vars(data: dict[str, Any]) -> dict[str, Any]:
    """cluster-vars with the schema's defaults for the keys it leaves out."""
    return {**_DEFAULTS, **data}


def validate_env_tree(repo_root: Path | str) -> dict[str, dict[str, Any]]:
    """Validate every env under envs/. Returns resolved cluster-vars per env name."""
    root = Path(repo_root).resolve()
    if not (root / "envs").is_dir():
        raise ValidationError(["missing envs directory: envs"])
    selected = env_dirs(root)
    if not selected:
        raise ValidationError(["no env directories under envs"])
    errors: list[str] = []
    resolved: dict[str, dict[str, Any]] = {}
    for env_dir in selected:
        env_errors, env_resolved = _validate_env(env_dir, root)
        errors.extend(env_errors)
        if env_resolved is not None:
            resolved[env_dir.name] = env_resolved
    errors.extend(_sops_problems(root, [path.name for path in selected]))
    if errors:
        raise ValidationError(errors)
    return resolved


def validate_one_env(repo_root: Path | str, name: str) -> dict[str, Any]:
    """Validate one env and its .sops.yaml creation rules. jarvis site runs this first."""
    if not _values.env_name_ok(name):
        raise ValidationError([f"invalid env name: {name}"])
    root = Path(repo_root).resolve()
    env_dir = root / "envs" / name
    if not env_dir.is_dir():
        raise ValidationError([f"unknown env: {name}"])
    errors, resolved = _validate_env(env_dir, root)
    errors.extend(_sops_problems(root, [name]))
    if errors or resolved is None:
        raise ValidationError(errors or [f"{name}: invalid env"])
    return resolved


def _sops_problems(root: Path, checked: list[str]) -> list[str]:
    """One age creation rule per checked env, to core's kind of age key, and no rule but the ones jarvis writes."""
    path = root / ".sops.yaml"
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except yaml.YAMLError as exc:
        return [f".sops.yaml: invalid YAML: {exc}"]
    rules = (data or {}).get("creation_rules", []) if isinstance(data or {}, dict) else None
    if not isinstance(rules, list):
        return [".sops.yaml: creation_rules must be a list"]
    errors = []
    for name in checked:
        count = sum(_age.is_rule_for(rule, name) for rule in rules)
        if count != 1:
            errors.append(f".sops.yaml: expected exactly one creation rule for envs/{name}/secrets/, found {count}")
            continue
        # A key of another kind (set on the rule by hand, the files re-sealed with jarvis secrets --update-recipients)
        # seals, but jarvis secrets --rotate age refuses it on the day the working key is lost.
        errors.extend(f".sops.yaml: the rule for envs/{name}/secrets/ encrypts to {key[:16]}..., not an X25519 age public"
                      f" key (age1...), the kind core reads; {_age.KIND}"
                      for key in _age.recipients(path, name) if not _age.PUBLIC_KEY.fullmatch(key))
    existing = [p.name for p in (root / "envs").iterdir() if p.is_dir()]
    for rule in rules:
        if not any(_age.is_rule_for(rule, name) for name in existing):
            where = rule.get("path_regex") if isinstance(rule, dict) else rule
            errors.append(f".sops.yaml: creation rule {where!r} is not the rule jarvis writes for an env folder under envs/; remove it")
    return errors


def _rel(path: Path, repo_root: Path) -> str:
    try:
        return str(path.resolve().relative_to(repo_root))
    except ValueError:
        return str(path)


def _load(path: Path, repo_root: Path, errors: list[str]) -> Any:
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        errors.append(f"{_rel(path, repo_root)}: invalid YAML: {exc}")
        return None


def _validate_env(env_dir: Path, repo_root: Path) -> tuple[list[str], dict[str, Any] | None]:
    name = env_dir.name
    secrets = env_dir / "secrets"
    cluster_path = env_dir / "values" / "cluster-vars.yaml"
    # jarvis init and env add seal the bootstrap secrets before they return.
    required = [cluster_path, env_dir / "inventory" / "hosts.yml", env_dir / _switches.SWITCHES_FILE]
    minted = [secrets / f"{item}.sops.yaml" for item in _BOOTSTRAP_SEALED]
    required += minted
    if cluster_path.is_file() and _ssh_root(cluster_path):
        required.append(secrets / DEPLOY_KEY_FILE)
    # What makes each sealed file: jarvis init made them, and jarvis secrets makes them again.
    makes = {**dict.fromkeys(minted, f"jarvis secrets --env {name} mints it"),
             secrets / DEPLOY_KEY_FILE: f"jarvis secrets --env {name} --rotate deploy-key makes one"}  # fmt: skip
    errors = [
        f"{name}: missing required file {_rel(path, repo_root)}" + (f"; {makes[path]}" if path in makes else "")
        for path in required
        if not path.is_file()
    ]
    if errors:
        return errors, None

    docs: dict[str, Any] = {}
    for rel, schema in _FILES.items():
        path = env_dir / rel
        doc = _load(path, repo_root, errors) if path.is_file() else {}
        docs[rel] = {} if doc is None else doc
        errors.extend(_values.problems(schema, docs[rel], _rel(path, repo_root)))
    if errors:
        return errors, None
    cluster_vars = docs["values/cluster-vars.yaml"]
    cluster_rel = _rel(cluster_path, repo_root)

    errors.extend(f"{cluster_rel}: {problem}" for problem in _cluster_vars_problems(cluster_vars, name))
    errors.extend(hosts_problems(docs["inventory/hosts.yml"], _rel(env_dir / "inventory" / "hosts.yml", repo_root)))
    switches = switches_problems(env_dir, repo_root)
    errors.extend(switches)
    if not switches:
        errors.extend(feature_problems(env_dir, cluster_vars))
    errors.extend(_sealed_problems(env_dir, repo_root, cluster_path))
    _warn_unread_values(env_dir)
    # Every sealed file opens for exactly the env's recipients: the working and recovery keys.
    errors.extend(_recipients.problems(repo_root, env_dir))
    if errors:
        return errors, None
    return [], resolve_cluster_vars(cluster_vars)


def _cluster_vars_problems(data: dict[str, Any], env_name: str) -> list[str]:
    """The rules that span fields, or need more than a pattern."""
    errors = []
    if data["jarvis_env"] != env_name:
        errors.append(f"jarvis_env must match the env directory name ({env_name})")
    try:
        zoneinfo.ZoneInfo(data["time_zone"].strip())
    except (zoneinfo.ZoneInfoNotFoundError, ValueError):
        errors.append("time_zone must be an IANA time zone")
    networks = {}
    for key in ("pod_cidr", "service_cidr"):
        try:
            networks[key] = ipaddress.ip_network(data[key].strip(), strict=True)
        except ValueError:
            errors.append(f"{key} must be a CIDR")
    errors.extend(_known_hosts_problems(resolve_cluster_vars(data)["flux_known_hosts"], data["flux_git_repo_url"]))
    return errors


def _known_hosts_problems(value: str, root_url: str) -> list[str]:
    """An ssh:// root's host is among flux_known_hosts (by default GitHub's key), so Flux trusts it."""
    host = urlparse(root_url).hostname if root_url.startswith("ssh://") else None
    hosts = {name for line in value.strip().splitlines() for name in line.split()[0].split(",")}
    return [] if host is None or host in hosts else [f"flux_known_hosts holds no key for {host}, the host of flux_git_repo_url"]


def hosts_problems(data: dict[str, Any], rel: str) -> list[str]:
    """Across hosts: exactly one control_plane and one backup host, and at least one edge host."""
    roles = [role for host in data["all"]["hosts"].values() for role in host["node_roles"]]
    errors = [
        f"{rel}: expected exactly one {role} host, found {roles.count(role)}"
        for role in _SINGLETON_ROLES
        if roles.count(role) != 1
    ]
    if "edge" not in roles:
        errors.append(f"{rel}: expected at least one edge host")
    return errors


def _ssh_root(cluster_vars_path: Path) -> bool:
    try:
        data = yaml.safe_load(cluster_vars_path.read_text(encoding="utf-8"))
    except yaml.YAMLError:
        return False
    url = data.get("flux_git_repo_url") if isinstance(data, dict) else None
    return isinstance(url, str) and url.startswith("ssh://")


def _feature_sealed(env_dir: Path) -> list[tuple[str, str]]:
    """(feature, file name) for each sealed file a listed feature applies."""
    data, errors = _switches.load(env_dir)
    return [] if errors else _switches.sealed_files(data)


def switches_problems(env_dir: Path, repo_root: Path) -> list[str]:
    """Why the env's switches cannot render: a shape its schema refuses, or a feature core does not ship."""
    rel = _rel(env_dir / _switches.SWITCHES_FILE, repo_root)
    data, errors = _switches.load(env_dir)
    errors = [f"{rel}: {problem}" for problem in errors] or _values.problems("switches", data, rel)
    if errors:
        return errors
    known = _features.known()
    return [
        f"{rel}: {_switches.FEATURES}: unknown name {name!r} (known: {', '.join(known)})"
        for name in _switches.names(data)
        if name not in known
    ]


def feature_problems(env_dir: Path, cluster_vars: dict[str, Any]) -> list[str]:
    """Each listed feature's settings against its schema, then its own rules; an unlisted one's file holds nothing."""
    listed = _switches.listed(env_dir)
    errors = []
    for name in _features.known():
        row = _features.ROWS[name]
        if name not in listed:
            errors.extend(_held(env_dir, name, row))
            continue
        if row.settings and (settings := _features.settings(env_dir, name)[1]):
            errors.extend(settings)
            continue
        if problems := _features.hook(name, "problems"):
            errors.extend(problems(env_dir, cluster_vars))
    return errors


def _warn_unread_values(env_dir: Path) -> None:
    """A WARN for each file under values/ that is neither core's nor a feature's, listed or not: a mistyped name, say."""
    read = {*_FILES, _switches.SWITCHES_FILE, *(f"values/{row.settings}" for row in _features.ROWS.values())}
    for path in sorted((env_dir / "values").rglob("*")):
        if path.is_file() and (rel := path.relative_to(env_dir).as_posix()) not in read:
            _apps.warn(f"envs/{env_dir.name}/{rel}: neither core nor any feature reads it", "env-schema")


def _held(env_dir: Path, name: str, row: _features.Row) -> list[str]:
    path = env_dir / "values" / row.settings
    if not row.holds or not path.is_file():
        return []
    rel = f"envs/{env_dir.name}/values/{row.settings}"
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        return [f"{rel}: invalid YAML: {exc}"]
    held = data.get(row.holds) if isinstance(data, dict) else None
    if not held:
        return []
    return [f"{rel}: {row.holds} lists {', '.join(map(str, held if isinstance(held, (dict, list)) else [held]))}, but {name}"
            f" is off; list {name} under {_switches.FEATURES} in {_switches.SWITCHES_FILE}, or empty {row.holds}"]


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
    resolver = _apps.providers(env_dir, data, specs, cluster_vars)
    makers: dict[str, str] = {}
    nodes = _inventory_roles(env_dir)
    for app, spec in specs.items():
        where = f"{rel}: {app} {data[app]['version']}"
        env_values, grants = data[app].get("values"), _apps.grants_for(data, app)
        network = {} if spec.get("chart") else _apps.variables(grants, resolver)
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
            _apps.warn(f"{where}: {line}")
        for label in web_labels(apps_root / app):
            if label in makers:
                errors.append(f"{where}: web name {label}.apps.<dns suffix> is also app {makers[label]}'s; rename a web entry")
            makers.setdefault(label, app)
    # Only once every app passed: an app whose objects fail to build would read as missing its Services.
    return errors or [f"{rel}: {problem}" for problem in _apps.resolve(data, specs, resolver)[1]]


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


def sealed_readers(env_dir: Path, cluster_vars_path: Path) -> set[Path]:
    secrets = env_dir / "secrets"
    read = {secrets / "k3s-token.sops.yaml", *(secrets / file for row in _features.ROWS.values() for file in row.sealed)}
    if _ssh_root(cluster_vars_path):
        read.add(secrets / DEPLOY_KEY_FILE)
    for path in (env_dir / "flux").rglob("kustomization.yaml"):
        try:
            resources = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("resources") or []
        except (yaml.YAMLError, AttributeError):
            continue  # render --check reports the file
        read.update(path.parent / str(item) for item in resources if str(item).endswith(".sops.yaml"))
    return read


def _sealed_problems(env_dir: Path, repo_root: Path, cluster_path: Path) -> list[str]:
    """Each listed feature's sealed files and what its secrets hook says it lacks; a file that isn't sealed, or that nothing reads, fails."""
    name = env_dir.name
    secrets = env_dir / "secrets"
    errors = [
        f"{name}: {_rel(path, repo_root)} is not a sealed *.sops.yaml, and a secret can't be taken back once it is pushed:"
        f" move it out of secrets/, and if it is a secret, seal it with jarvis encrypt --env {name} --name <name> <manifest>"
        for path in sorted(secrets.rglob("*"))
        if not path.is_dir() and not path.name.endswith(".sops.yaml")
    ]
    errors += [
        f"{name}: {_switches.SWITCHES_FILE} lists {feature}, missing required file {_rel(secrets / file, repo_root)};"
        f" seal it with jarvis encrypt --env {name} --name {file.removesuffix('.sops.yaml')} <manifest>"
        for feature, file in _feature_sealed(env_dir)
        if not (secrets / file).is_file()
    ]
    for feature in _switches.listed(env_dir):
        if lacks := _features.hook(feature, "secrets"):
            errors.extend(lacks(env_dir))
    if errors or not secrets.is_dir():
        return errors
    read = {path.resolve() for path in sealed_readers(env_dir, cluster_path)}
    return [
        f"{name}: {_rel(path, repo_root)} is sealed but nothing reads it: no rendered Kustomization lists it; run jarvis render"
        f" --env {name}, then delete it if it is still unread, or enable what uses it"
        for path in sorted(secrets.rglob("*.sops.yaml"))
        if path.resolve() not in read
    ]
