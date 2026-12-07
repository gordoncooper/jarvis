"""Env validation for envs/<env>/ (CONTRACT: schema/CONTRACT.md).

Each values file's shape is its JSON Schema's (schema/*.schema.json, applied by
jarvis.schema.values). What is here spans fields or files: names against core and the apps
repository, sealed files against what reads them, and the .sops.yaml rules. That the committed
flux/ is the render of the values is jarvis render --check's, which jarvis validate also runs.
"""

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
from jarvis.apps import backups as _app_backups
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
# Sealed once bootstrap-secrets has run; platform-configs applies the last two.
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
    """One age creation rule per checked env, encrypting only to core's kind of age key, and no rule
    but the ones jarvis writes for the env folders that exist."""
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
    errors.extend(_hosts_problems(docs["inventory/hosts.yml"], _rel(env_dir / "inventory" / "hosts.yml", repo_root)))
    switches = switches_problems(env_dir, repo_root)
    errors.extend(switches)
    if not switches:
        errors.extend(feature_problems(env_dir, cluster_vars))
    errors.extend(_apps_problems(env_dir, repo_root, cluster_vars))
    errors.extend(_sealed_problems(env_dir, repo_root, cluster_path))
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
    """An ssh:// root's host is among flux_known_hosts (by default GitHub's key), so Flux trusts
    the env repository's host."""
    host = urlparse(root_url).hostname if root_url.startswith("ssh://") else None
    hosts = {name for line in value.strip().splitlines() for name in line.split()[0].split(",")}
    return [] if host is None or host in hosts else [f"flux_known_hosts holds no key for {host}, the host of flux_git_repo_url"]


def _hosts_problems(data: dict[str, Any], rel: str) -> list[str]:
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


def app_registrations(env_dir: Path) -> list[str]:
    """The app namespaces an env registers a backup credential for: each app with backups on
    whose credential is sealed."""
    data, errors = _apps.load_values(env_dir)
    return [] if errors else _app_backups.registered(env_dir, data)


def switches_problems(env_dir: Path, repo_root: Path) -> list[str]:
    """Why the env's switches cannot render: a shape its schema refuses, or a feature core does not
    ship."""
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
    """Each listed feature's settings against its schema, then its own rules across the env's files.
    An unlisted feature's settings file is read only for what it holds, which must be empty."""
    listed = _switches.listed(env_dir)
    errors = []
    for name in _features.known():
        row = _features.ROWS[name]
        if name not in listed:
            errors.extend(_held(env_dir, name, row))
            continue
        if row.settings:
            errors.extend(_features.settings(env_dir, name)[1])
        if problems := _features.hook(name, "problems"):
            errors.extend(problems(env_dir, cluster_vars))
    return errors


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


def apps_problems(env_dir: Path, repo_root: Path, cluster_vars: dict[str, Any]) -> list[str]:
    """Why the env's apps cannot render, once values/apps.yaml passes its schema (feature_problems
    reports it): its LAN ranges and grants (values.validate), and each app, read at its pinned tag,
    passes core's app rules (a chart rendered with the env's values) and makes web names no other
    app makes."""
    if _features.settings(env_dir, _switches.APP_HOSTING)[1]:
        return []
    rel = _rel(env_dir / _apps.APPS_VALUES, repo_root)
    data, _ = _apps.load_values(env_dir)
    settings = _apps.hosting(env_dir)
    errors = [f"{rel}: {p}" for p in _apps.lan_cidrs_problems(settings.get(_apps.LAN_CIDRS), cluster_vars.get("pod_cidr"),
                                                              cluster_vars.get("service_cidr"))]
    errors += [f"{rel}: {p}" for p in _apps.validate(data, cluster_vars.get("dns_suffix"), _apps.lan_networks(settings))]
    apps = _apps.app_names(data)
    if not apps:
        return errors
    try:
        apps_root = _apps_checkout.apps_repo_root(env_dir)
    except _apps_checkout.AppsRepoError as exc:
        return [*errors, f"{rel}: {exc}"]
    makers: dict[str, str] = {}
    for app in apps:
        where = f"{rel}: {app} {data[app]['version']}"
        if not (apps_root / app / "app.yaml").is_file():
            errors.append(f"{where}: no {app}/app.yaml at tag {app}/{data[app]['version']}")
            continue
        env_values = data[app].get("values")
        problems = check_folder(apps_root / app, env_values, release(cluster_vars)[0])
        errors.extend(f"{where}: {problem}" for problem in problems)
        if problems:
            continue
        if env_values and app not in _apps.charts({app: data[app]}, apps_root):
            errors.append(f"{where}: sets values, and the app runs no chart to take them")
        for label in web_labels(apps_root / app):
            if label in makers:
                errors.append(f"{where}: web name {label}.apps.<dns suffix> is also app {makers[label]}'s; rename a web entry")
            makers.setdefault(label, app)
    return errors


def _apps_problems(env_dir: Path, repo_root: Path, cluster_vars: dict[str, Any]) -> list[str]:
    """apps_problems, and each app that needs a backup credential (backups on, a backup: true
    volume) has it sealed."""
    errors = apps_problems(env_dir, repo_root, cluster_vars)
    data, _ = _apps.load_values(env_dir)
    if errors or not _apps.app_names(data) or _features.settings(env_dir, _switches.APP_HOSTING)[1]:
        return errors
    rel = _rel(env_dir / _apps.APPS_VALUES, repo_root)
    needing = _app_backups.needing_credentials(data, _apps_checkout.apps_repo_root(env_dir))
    return [
        f"{rel}: {app}: backups are on and it keeps a backup: true volume, so its credential is sealed: "
        f"jarvis secrets --env {env_dir.name} (or set backups: false)"
        for app in needing
        if not (repo_root / _app_backups.sealed_rel(env_dir.name, f"app-{app}")).is_file()
    ]


def sealed_readers(env_dir: Path, repo_root: Path, cluster_vars_path: Path) -> set[Path]:
    """Every sealed file something reads: the bootstrap secrets, the deploy key of an ssh://
    root, each feature's sealed files, listed or not (switching one off keeps its file for when
    it comes back), and each registered app credential."""
    secrets = env_dir / "secrets"
    read = {secrets / f"{name}.sops.yaml" for name in _BOOTSTRAP_SEALED}
    if _ssh_root(cluster_vars_path):
        read.add(secrets / DEPLOY_KEY_FILE)
    read.update(secrets / file for row in _features.ROWS.values() for file in row.sealed)
    for namespace in app_registrations(env_dir):
        read.add(repo_root / _app_backups.sealed_rel(env_dir.name, namespace))
    return read


def _sealed_problems(env_dir: Path, repo_root: Path, cluster_path: Path) -> list[str]:
    """Each listed feature has its sealed files. An app credential is sealed only in its own folder. A sealed file nothing reads is a
    credential with no owner, so it fails."""
    name = env_dir.name
    secrets = env_dir / "secrets"
    errors = [
        f"{name}: {_switches.SWITCHES_FILE} lists {feature}, missing required file {_rel(secrets / file, repo_root)};"
        f" seal it with jarvis encrypt --env {name} --name {file.removesuffix('.sops.yaml')} <manifest>"
        for feature, file in _feature_sealed(env_dir)
        if not (secrets / file).is_file()
    ]
    for path in sorted(secrets.rglob(f"{_app_backups.secret_name('app-')}*.sops.yaml")):
        namespace = path.name.removeprefix(_app_backups.secret_name("")).removesuffix(".sops.yaml")
        if path.parent != secrets / namespace:
            errors.append(f"{_rel(path, repo_root)}: an app credential is sealed only in its own folder, {_rel(secrets / namespace, repo_root)}/")
    if errors or not secrets.is_dir():
        return errors
    read = {path.resolve() for path in sealed_readers(env_dir, repo_root, cluster_path)}
    return [
        f"{name}: {_rel(path, repo_root)} is sealed but nothing reads it; delete it, or enable what uses it"
        for path in sorted(secrets.rglob("*.sops.yaml"))
        if path.resolve() not in read
    ]
