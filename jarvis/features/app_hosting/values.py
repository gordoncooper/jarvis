"""An env's hosted apps: its values/apps.yaml, the rules that span its entries, and what each app's wiring and namespace read of them."""

from __future__ import annotations

import ipaddress
import re
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml

APPS_VALUES = "values/apps.yaml"
REPOSITORY = "repository"
APPS = "apps"
# Each app's folder the render writes, flux/apps/<app>/, which its wiring applies (render.py).
APPS_REL = "apps"
# The app's ResourceQuota, which the render writes and verify looks for.
QUOTA = "env-quota"
# An app's namespace cap when neither its entry nor its file sets one.
DEFAULT_SIZE = {"cpu": "500m", "memory": "512Mi"}

# The risky grants, each opening the app file's risky field of the same meaning.
RISKY = {"privileged": "privileged", "root": "root", "host-network": "hostNetwork", "host-path": "hostPath"}
LAN_CIDRS = "lan_cidrs"
PRIVATE_RANGES = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
_PRIVATE = tuple(ipaddress.IPv4Network(net) for net in PRIVATE_RANGES)


def wiring_name(app: str) -> str:
    return f"app-{app}-wiring"


def _file(env_dir: Path) -> tuple[dict[str, Any], list[str]]:
    path = env_dir / APPS_VALUES
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.is_file() else None
    except yaml.YAMLError as exc:
        return {}, [f"invalid YAML: {exc}"]
    return (data, []) if isinstance(data, dict) else ({}, [] if data is None else [f"expected a mapping with {APPS}"])


def load_values(env_dir: Path) -> tuple[dict[str, Any], list[str]]:
    """The env's apps (the file's apps) as {app: entry}, or errors; their shape is the schema's to check."""
    data, errors = _file(env_dir)
    apps = data.get(APPS) or {}
    if errors or not isinstance(apps, dict) or not all(isinstance(entry, dict) for entry in apps.values()):
        return {}, errors or [f"expected one entry per app under {APPS}, <app>: {{version: v<x.y.z>}}"]
    return apps, []


def lan_cidrs_problems(value: Any, pod_cidr: Any, service_cidr: Any) -> list[str]:
    """lan_cidrs is a list of RFC 1918 ranges clear of the cluster's own, so no LAN grant opens the internet or the cluster."""
    if value is None:
        return []
    if not isinstance(value, list) or not value:
        return [f"{LAN_CIDRS} must be a non-empty list of CIDRs"]
    cluster = []
    for cidr in (pod_cidr, service_cidr):
        try:
            cluster.append(ipaddress.ip_network(str(cidr), strict=True))
        except ValueError:
            pass  # reported as pod_cidr or service_cidr
    errors: list[str] = []
    seen: set[str] = set()
    for item in value:
        try:
            network = ipaddress.ip_network(item, strict=True) if isinstance(item, str) else None
        except ValueError:
            network = None
        if not isinstance(network, ipaddress.IPv4Network):
            errors.append(f"{LAN_CIDRS}: {item!r} is not an IPv4 CIDR")
        elif not any(network.subnet_of(private) for private in _PRIVATE):
            errors.append(f"{LAN_CIDRS}: {item} is outside the private ranges 10/8, 172.16/12 and 192.168/16")
        elif any(network.overlaps(other) for other in cluster):
            errors.append(f"{LAN_CIDRS}: {item} overlaps pod_cidr or service_cidr")
        elif item in seen:
            errors.append(f"{LAN_CIDRS}: {item} is listed twice")
        else:
            seen.add(item)
    return errors


def folder(data: dict[str, Any], app: str) -> str:
    """The apps-repository folder an entry runs: its app, or its own name."""
    return str((data.get(app) or {}).get("app") or app)


def gpu_grant(grants: list[str]) -> tuple[str, str] | None:
    """The env's gpu grant as (floor, node), each '' where it names none; None without one."""
    for grant in grants:
        kind, _, rest = grant.partition(" ")
        if kind == "gpu":
            words = rest.split()
            floor = next((word for word in words if re.fullmatch(r"[1-9][0-9]*G", word)), "")
            return floor, next((word for word in words if word != floor), "")
    return None


_UNITS = {"m": Decimal("0.001"), "": Decimal(1), "Ki": Decimal(2**10), "Mi": Decimal(2**20), "Gi": Decimal(2**30)}


def quantity(value: str) -> Decimal:
    """A CPU or memory quantity in the forms the app file and the entry take (500m, 2, 1.5, 512Mi)."""
    number, unit = re.fullmatch(r"([0-9.]+)(m|Ki|Mi|Gi)?", str(value)).groups()  # type: ignore[union-attr]
    return Decimal(number) * _UNITS[unit or ""]


def size(data: dict[str, Any], app: str, spec: dict[str, Any]) -> dict[str, str]:
    """The app's namespace cap: its entry's resources, else its file's, else core's default."""
    asked = {**DEFAULT_SIZE, **{key: str(value) for key, value in (spec.get("resources") or {}).items()}}
    return {key: str(value) for key, value in ((data.get(app) or {}).get("resources") or asked).items()}


def size_problems(data: dict[str, Any], app: str, spec: dict[str, Any]) -> tuple[list[str], list[str]]:
    """An app asking above core's default with no resources in its entry (errors), and an entry below the app's ask (warnings)."""
    asked = {**DEFAULT_SIZE, **{key: str(value) for key, value in (spec.get("resources") or {}).items()}}
    entry = (data.get(app) or {}).get("resources")
    above = [key for key, value in asked.items() if quantity(value) > quantity(DEFAULT_SIZE[key])]
    if not entry:
        line = ", ".join(f"{key}: {asked[key]!r}" for key in DEFAULT_SIZE)
        return ([f"its file asks for {' and '.join(f'{key} {asked[key]}' for key in above)}, above core's default"
                 f" {' and '.join(DEFAULT_SIZE.values())}: add resources: {{{line}}} to its entry"] if above else []), []
    below = [key for key, value in asked.items() if quantity(entry[key]) < quantity(value)]
    return [], ([f"resources give it {' and '.join(f'{key} {entry[key]}' for key in below)}, below its file's ask of"
                 f" {' and '.join(asked[key] for key in below)}"] if below else [])


def lan_networks(settings: dict[str, Any]) -> list[str]:
    value = settings.get(LAN_CIDRS)
    return [str(item) for item in value] if isinstance(value, list) else []


def provide_source(value: str) -> tuple[str, str, str]:
    """(need, provider, named port) from <provider>:<named port>, or (need, cidr, '<port>/<protocol>'); the schema holds them apart."""
    need, _, source = value.partition(" ")
    provider, colon, port = source.partition(":")
    return (need, provider, port) if colon else (need, *source.split(" "))  # type: ignore[return-value]


def from_lan(value: str) -> bool:
    return ":" not in value


def validate(data: dict[str, Any], lan_cidrs: list[str] | None = None) -> list[str]:
    """What is wrong with the env's LAN grants against its lan_cidrs, and with a need that comes from more than one place."""
    errors: list[str] = []
    lan = _networks(lan_cidrs or [])
    for app in app_names(data):
        if app != (name := folder(data, app)) and not app.startswith(f"{name}-"):
            errors.append(f"{app}: runs app {name}, so it is named {name}-<suffix>: a copy's name starts with its app's")
        forms: dict[str, list[bool]] = {}
        for grant in grants_for(data, app):
            kind, _, value = grant.partition(" ")
            if kind == "provide":
                forms.setdefault(value.split(" ")[0], []).append(from_lan(value))
            if (kind == "lan-all" or (kind == "provide" and from_lan(value))) and not lan_cidrs:
                errors.append(f"{app}: grants: {grant}: a LAN grant needs the env's LAN ranges: set {LAN_CIDRS} in {APPS_VALUES}")
            elif kind == "provide" and from_lan(value):
                cidr = provide_source(value)[1]
                try:
                    network = ipaddress.ip_network(cidr, strict=True)
                except ValueError:
                    errors.append(f"{app}: grants: {grant}: {cidr} is not a network address and prefix")
                    continue
                if not any(network.version == 4 and network.subnet_of(range_) for range_ in lan):
                    errors.append(f"{app}: grants: {grant}: {cidr} is outside the env's {LAN_CIDRS}")
        errors += [f"{app}: need {need} comes from both an app or feature and a LAN address; give it lines of one form"
                   if len(set(kinds)) > 1 else f"{app}: need {need} comes from {kinds.count(False)} providers; keep one"
                   f" provide {need} <provider>:<named port> line" for need, kinds in forms.items()
                   if len(set(kinds)) > 1 or kinds.count(False) > 1]
    return errors


def ports(spec: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The app file's named ports, by name."""
    return {str(port.get("name")): port for port in (spec.get("network") or {}).get("ports") or []}


def needs(spec: dict[str, Any]) -> list[str]:
    return [str(need) for need in (spec.get("network") or {}).get("needs") or []]


def asks(spec: dict[str, Any], grant: str) -> bool:
    """Whether the app's file (its spec) asks for what grant opens."""
    kind, _, value = grant.partition(" ")
    egress = (spec.get("network") or {}).get("egress") or {}
    if kind in RISKY:
        return (spec.get("risky") or {}).get(RISKY[kind]) is True
    if kind == "internet":
        return egress.get("internet") is True
    if kind == "lan-all":
        return egress.get("lan") is True
    if kind == "lan-port":
        return value.split(" ")[0] in ports(spec)
    if kind == "provide":
        return value.split(" ")[0] in needs(spec)
    if kind == "gpu":
        return "gpu" in spec
    return False


def unopened(spec: dict[str, Any], grants: list[str]) -> tuple[list[str], list[str]]:
    """What the app's file asks for and the env leaves closed: risky items admission refuses, then what it runs without."""
    risky = spec.get("risky") or {}
    refused = [f"asks for risky.{field}, which the env does not grant: add grant {grant}, or pin a version that does not ask for it"
               for grant, field in RISKY.items() if risky.get(field) is True and grant not in grants]
    if "gpu" in spec and gpu_grant(grants) is None:
        refused.append("asks for a GPU, which the env does not grant: add grant gpu, or pin a version that does not ask for one")
    egress = (spec.get("network") or {}).get("egress") or {}
    closed = ["asks for the internet (egress.internet), which stays closed until the env grants internet"] if (
        egress.get("internet") is True and "internet" not in grants) else []
    if egress.get("lan") is True and "lan-all" not in grants:
        closed.append("asks for the whole LAN (egress.lan), which stays closed until the env grants lan-all")
    provided = {grant.split(" ")[1] for grant in grants if grant.startswith("provide ")}
    closed += [f"needs {need}, which nobody provides: grant provide {need} <app>:<named port>, or provide {need} <cidr>"
               " <port>/<TCP|UDP>" for need in needs(spec) if need not in provided]
    return refused, closed


def _networks(cidrs: list[str]) -> list[ipaddress.IPv4Network]:
    """The valid IPv4 ranges among cidrs; lan_cidrs_problems reports the others."""
    found = []
    for cidr in cidrs:
        try:
            network = ipaddress.ip_network(cidr, strict=True)
        except ValueError:
            continue
        if network.version == 4:
            found.append(network)
    return found


def app_names(data: dict[str, Any]) -> list[str]:
    return [str(app) for app in data]


def grants_for(data: dict[str, Any], app: str) -> list[str]:
    return [str(grant) for grant in (data.get(app) or {}).get("grants") or []]


def backups_on(data: dict[str, Any], app: str) -> bool:
    """Whether the env backs up the app's backup: true volumes (schema default: on)."""
    return (data.get(app) or {}).get("backups", True) is not False


def app_ref(data: dict[str, Any], app: str) -> str:
    """The apps-repository ref Flux reads the app at: its folder's pinned tag."""
    return f"refs/tags/{folder(data, app)}/{data[app]['version']}"


def substitutes(data: dict[str, Any], app: str, settings: dict[str, Any], commit: str = "") -> dict[str, str]:
    """The inline values one app's wiring reads: its name, its grants and where the apps repository holds it, at commit."""
    grants = grant_data(data, app, "")
    return {
        "app_name": app,
        "quote": '"',
        **{f"app_grant_{key.replace('-', '_')}": value for key, value in grants.items() if key not in ("apps-domain", "gpu-node")},
        "app_gpu_devices": "1" if grants["gpu"] == "true" else "0",
        "app_gpu_node": grants["gpu-node"],
        "apps_git_repo_url": str(settings[REPOSITORY]),
        "app_ref": app_ref(data, app),
        "app_commit": commit,
        "app_folder": folder(data, app),
    }


def grant_annotations(data: dict[str, Any], app: str, dns_suffix: str) -> dict[str, str]:
    """The annotations the app's wiring writes on its namespace from the env's grants."""
    return {f"hosting.jarvis.io/{key}": value for key, value in grant_data(data, app, dns_suffix).items()}


def grant_data(data: dict[str, Any], app: str, dns_suffix: str) -> dict[str, str]:
    """The env's apps domain and the grants admission reads for the app, by grant."""
    grants, gpu = grants_for(data, app), gpu_grant(grants_for(data, app))
    return {
        "apps-domain": f"apps.{dns_suffix}",
        **{grant: _flag(grant in grants) for grant in RISKY},
        "gpu": _flag(gpu is not None),
        "gpu-node": gpu[1] if gpu else "",
    }


def _flag(value: bool) -> str:
    return "true" if value else "false"


def app_folder(env: str, app: str) -> str:
    """The app's folder the render writes, from the env's root source."""
    return f"envs/{env}/flux/{APPS_REL}/{app}"


def app_spec(apps_root: Path, app: str) -> dict[str, Any]:
    """The app file's spec, where apps_root holds it at the app's pin."""
    return yaml.safe_load((apps_root / app / "app.yaml").read_text(encoding="utf-8"))["spec"]
