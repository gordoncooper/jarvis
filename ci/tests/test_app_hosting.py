"""The env's apps in env-schema, the app wiring in policy flux-identity, and what the app-hosting switch renders."""

from __future__ import annotations

import ipaddress
import os
import shutil
from pathlib import Path

import pytest
import sample
import yaml

from jarvis import features as _features
from jarvis.apps import values as _apps
from jarvis.env import switches as _switches
from jarvis.schema import env as env_schema
from jarvis.schema import values as _values
from support import REPO_ROOT, copy_sample, sample_root


def _tree(tmp_path: Path) -> Path:
    """An instance holding env-00 with its apps."""
    return copy_sample(tmp_path / "instance", "app-hosting")


def _edit(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text, f"{old!r} not in {path}"
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def _env(**grants: list[str]) -> dict:
    return {app: {"version": "v0.1.0", "grants": lines} for app, lines in grants.items()}


_SETTINGS_SCHEMA = _features.folder("app-hosting") / _features.SETTINGS_SCHEMA
_FORMS = _values.schema(_SETTINGS_SCHEMA)["properties"]["apps"]["additionalProperties"]["properties"]["grants"]["items"]["allOf"]
_KNOWN = "is not one of ['privileged', 'root', 'host-network', 'host-path', 'internet', 'lan-all']"


@pytest.mark.parametrize(
    ("grant", "message"),
    [
        pytest.param("trust", f"'trust' {_KNOWN}", id="unknown-grant"),
        pytest.param("hostname photos.example.org", f"'hostname photos.example.org' {_KNOWN}", id="hostname-is-gone"),
        pytest.param("lan-port 70000/TCP", f"'lan-port 70000/TCP' does not match {_FORMS[0]['then']['pattern']!r}", id="bad-lan-port"),
        pytest.param("lan-port 0/TCP", f"'lan-port 0/TCP' does not match {_FORMS[0]['then']['pattern']!r}", id="port-zero"),
        pytest.param("lan-port 8080/SCTP", f"'lan-port 8080/SCTP' does not match {_FORMS[0]['then']['pattern']!r}", id="bad-protocol"),
        pytest.param("lan-target all 10.200.0.0/24 445/TCP", f"'lan-target all 10.200.0.0/24 445/TCP' does not match"
                     f" {_FORMS[1]['then']['pattern']!r}", id="lan-target-all"),
        pytest.param("lan-target nas 10.200.0.10/32", f"'lan-target nas 10.200.0.10/32' does not match {_FORMS[1]['then']['pattern']!r}",
                     id="lan-target-no-port"),
    ],
)  # fmt: skip
def test_the_schema_holds_each_grant_to_its_form(grant: str, message: str) -> None:
    """Rule: each grant is one known item in its kind's form (NET-5); the hostname grant is gone (NET-3)."""
    settings = {"repository": "https://example.invalid/o/apps", "apps": _env(web=[grant])}
    assert _values.problems(_SETTINGS_SCHEMA, settings, "apps.yaml") == [f"apps.yaml: apps.web.grants.0: {message}"]


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        (_env(web=["lan-target nas 10.99.0.10/32 445/TCP"]), "web: grants: lan-target nas 10.99.0.10/32 445/TCP: lan-target range"
                                                             " 10.99.0.10/32 is outside the env's lan_cidrs"),
        (_env(web=["lan-target nas 10.200.0.1/24 445/TCP"]), "web: grants: lan-target nas 10.200.0.1/24 445/TCP: 10.200.0.1/24 is not"
                                                             " a network address and prefix"),
        (_env(web=["lan-port 443/TCP"]), "web: grants: lan-port 443/TCP: 443/TCP is core's web door's; remap the app's listen port"),
        (_env(web=["lan-port 6443/TCP"]), "web: grants: lan-port 6443/TCP: 6443/TCP is the Kubernetes API's; remap the app's listen port"),
        (_env(web=["lan-port 8472/UDP"]), "web: grants: lan-port 8472/UDP: 8472/UDP is flannel's VXLAN's; remap the app's listen port"),
        (_env(web=["lan-port 8080/TCP"], db=["lan-port 8080/TCP"]), "db: grants: lan-port 8080/TCP: app web already holds 8080/TCP;"
                                                                    " remap one listen port"),
    ],
    ids=["lan-target-off-lan", "lan-target-host-bits", "core-port", "node-port", "node-udp-port", "port-held-twice"],
)  # fmt: skip
def test_env_grants_reject_what_they_do_not_hold(values: dict, expected: str) -> None:
    """Rule: a lan-target range sits inside the env's LAN ranges, so it cannot open the internet; a LAN port is no port
    core or the node holds, and one app's only."""
    assert _apps.validate(values, ["10.200.0.0/24"]) == [expected]


def test_lan_grant_needs_the_env_lan_ranges() -> None:
    """Rule: an env that grants a LAN item names its LAN ranges (lan_cidrs)."""
    assert _apps.validate(_env(web=["lan-all"])) == [
        "web: grants: lan-all: a LAN grant needs the env's LAN ranges: set lan_cidrs in values/apps.yaml"]


def test_lan_target_against_an_invalid_lan_range_is_reported_not_raised() -> None:
    """Rule: a lan_cidrs entry that is no network (reported as lan_cidrs) holds no lan-target."""
    assert _apps.validate(_env(web=["lan-target nas 10.200.0.10/32 445/TCP"]), ["10.200.0.1/24"]) == [
        "web: grants: lan-target nas 10.200.0.10/32 445/TCP: lan-target range 10.200.0.10/32 is outside the env's lan_cidrs"]


def test_env_grants_that_fit_pass() -> None:
    """Rule: each known grant passes the schema and the env's rules, and a protocol core does not hold on a port passes."""
    lines = ["privileged", "root", "host-network", "host-path", "internet", "lan-port 8443/TCP", "lan-port 443/UDP", "lan-all",
             "lan-target nas 10.200.0.10/32 445/TCP", "lan-target nas 10.200.0.10/32 137/UDP"]
    data = _env(web=lines)
    settings = {"repository": "https://example.invalid/o/apps", "apps": data}
    assert (_values.problems(_SETTINGS_SCHEMA, settings, "apps.yaml"), _apps.validate(data, ["10.200.0.0/24"])) == ([], [])


_ASKS = {"risky": {"privileged": True, "root": True, "hostNetwork": True, "hostPath": True},
         "network": {"ports": [{"listen": 8443, "target": 8443, "protocol": "TCP"}],
                     "egress": {"internet": True, "lan": ["nas"]}}}  # fmt: skip


@pytest.mark.parametrize(
    ("spec", "grant", "asked"),
    [
        *(pytest.param(_ASKS, grant, True, id=f"{grant}-asked") for grant in ("privileged", "root", "host-network", "host-path")),
        *(pytest.param({"risky": {**_ASKS["risky"], field: False}}, grant, False, id=f"{grant}-not-asked")
          for grant, field in _apps.RISKY.items()),
        pytest.param(_ASKS, "internet", True, id="internet-asked"),
        pytest.param({"network": {"egress": {"internet": False}}}, "internet", False, id="internet-not-asked"),
        pytest.param({"network": {"egress": {"lan": ["all"]}}}, "lan-all", True, id="lan-all-asked"),
        pytest.param(_ASKS, "lan-all", False, id="lan-all-not-asked"),
        pytest.param(_ASKS, "lan-target nas 10.200.0.10/32 445/TCP", True, id="lan-target-asked"),
        pytest.param(_ASKS, "lan-target printer 10.200.0.20/32 631/TCP", False, id="lan-target-not-asked"),
        pytest.param(_ASKS, "lan-port 8443/TCP", True, id="lan-port-asked"),
        pytest.param(_ASKS, "lan-port 8443/UDP", False, id="lan-port-other-protocol"),
        pytest.param({}, "internet", False, id="nothing-asked"),
    ],
)  # fmt: skip
def test_each_grant_matches_its_own_ask(spec: dict, grant: str, asked: bool) -> None:
    """Rule: a grant matches an ask only where the app's file asks for the item it opens."""
    assert _apps.asks(spec, grant) is asked


@pytest.mark.parametrize(
    ("spec", "grants", "refused", "closed"),
    [
        pytest.param(_ASKS, ["privileged", "root", "host-network", "host-path", "internet", "lan-target nas 10.200.0.10/32 445/TCP"],
                     [], [], id="all-granted"),
        pytest.param({"risky": {"root": True, "hostPath": True}}, ["root"], [
            "asks for risky.hostPath, which the env does not grant: add grant host-path, or pin a version that does not ask for it"],
                     [], id="risky-ungranted"),
        pytest.param({"network": {"egress": {"internet": True, "lan": ["nas", "printer"]}}}, ["lan-target nas 10.200.0.10/32 445/TCP"], [], [
            "asks for the internet (egress.internet), which stays closed until the env grants internet",
            "asks for LAN target printer (egress.lan), which stays closed until the env grants lan-target printer <cidr> <port>/<TCP|UDP>"],
                     id="internet-and-a-target-closed"),
        pytest.param({"network": {"egress": {"lan": ["all"]}}}, [], [], [
            "asks for the whole LAN (egress.lan: [all]), which stays closed until the env grants lan-all"], id="lan-all-closed"),
    ],
)  # fmt: skip
def test_an_ask_with_no_grant_fails_if_risky_and_warns_if_it_stays_closed(spec: dict, grants: list[str], refused: list[str],
                                                                         closed: list[str]) -> None:
    """Rule: a risky ask with no grant fails, since app-grants refuses the app's pods (P5-14); an internet or LAN ask with
    no grant stays closed and warns."""
    assert _apps.unopened(spec, grants) == (refused, closed)


_NOT_INTERNET = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "169.254.0.0/16", "10.80.0.0/16", "10.81.0.0/16",
                 "10.200.0.0/24"]
_RANGES = {"pod_cidr": "10.80.0.0/16", "service_cidr": "10.81.0.0/16"}
_LAN = {"lan_cidrs": ["10.200.0.0/24"]}
_LAN_TARGETS = ["lan-target nas 10.200.0.10/32 445/TCP", "lan-target nas 10.200.0.10/32 137/UDP", "lan-target scanner 10.200.0.20/32 80/TCP"]


def _allow(name: str, rules: list[dict]) -> dict:
    return {"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy", "metadata": {"name": name, "namespace": "app-web"},
            "spec": {"podSelector": {}, "policyTypes": ["Egress"], "egress": rules}}  # fmt: skip


_INTERNET = _allow("env-internet", [{"to": [{"ipBlock": {"cidr": "0.0.0.0/0", "except": _NOT_INTERNET}}]}])
_LAN_ALL = _allow("env-lan-all", [{"to": [{"ipBlock": {"cidr": "10.200.0.0/24"}}]}])
_NAS = _allow("env-need-nas", [{"to": [{"ipBlock": {"cidr": "10.200.0.10/32"}}], "ports": [{"port": 137, "protocol": "UDP"}]},
                               {"to": [{"ipBlock": {"cidr": "10.200.0.10/32"}}], "ports": [{"port": 445, "protocol": "TCP"}]}])
_BACKUPS = {"kind": "NetworkPolicy", "metadata": {"name": "env-backups"}}


@pytest.mark.parametrize(
    ("asks", "grants", "backups", "expected"),
    [
        pytest.param({"internet": True}, ["internet"], None, [_INTERNET], id="internet"),
        pytest.param({"internet": True}, [], None, [], id="internet-ungranted"),
        pytest.param({}, ["internet"], None, [], id="internet-unasked"),
        pytest.param({"lan": ["all"]}, ["lan-all"], None, [_LAN_ALL], id="lan-all"),
        pytest.param({"lan": ["all"]}, _LAN_TARGETS, None, [], id="lan-all-ungranted"),
        pytest.param({"lan": ["nas", "printer"]}, [*_LAN_TARGETS, "lan-all"], None, [_NAS], id="lan-targets-as-asked"),
        pytest.param({"internet": True, "lan": ["nas"]}, ["internet", *_LAN_TARGETS], _BACKUPS, [_INTERNET, _NAS, _BACKUPS],
                     id="all-of-it"),
        pytest.param({}, [], _BACKUPS, [_BACKUPS], id="backups-alone"),
    ],
)  # fmt: skip
def test_render_opens_what_the_app_asks_for_and_the_env_grants(asks: dict, grants: list[str], backups: dict | None,
                                                              expected: list[dict]) -> None:
    """Rule: the internet, the whole LAN and each named LAN target open only where the app's file asks and the env
    grants, each under a name apart from Kyverno's app-*; the backups allow comes with the credential's registration."""
    spec = {"network": {"egress": asks}}
    assert _apps.network_documents("web", spec, grants, _RANGES, _LAN, backups) == expected


def test_each_wiring_applies_the_apps_own_folder() -> None:
    """Rule: the render gives each listed app a folder under flux/apps/ that its wiring applies: core's template for a
    chart or deploy/ app, and what the env opens for it (hello-web's internet, notes' backups while its credential is
    registered; lan-demo, granted only its LAN port, nothing)."""
    flux = sample_root("app-hosting") / "envs" / "env-00" / "flux"
    wirings = {doc["metadata"]["name"]: doc["spec"]["path"] for doc in yaml.safe_load_all((flux / _apps.GENERATED_REL).read_text(encoding="utf-8"))
               if doc and doc["kind"] == "Kustomization"}
    assert wirings == {f"app-{app}-wiring": f"./envs/env-00/flux/apps/{app}" for app in ("hello-web", "notes", "lan-demo")}
    folders = {}
    for app in ("hello-web", "notes", "lan-demo"):
        listing = yaml.safe_load((flux / "apps" / app / "kustomization.yaml").read_text(encoding="utf-8"))["resources"]
        opened = yaml.safe_load_all((flux / "apps" / app / "network.yaml").read_text(encoding="utf-8")) if "network.yaml" in listing else []
        folders[app] = (listing[0], [doc["metadata"]["name"] for doc in opened])
    template = "../../../../../core/feature/app-hosting/"
    assert folders == {"hello-web": (template + "app-deploy", ["env-internet"]), "notes": (template + "app-deploy", ["env-backups"]),
                       "lan-demo": (template + "app", [])}


def _allows(policy: dict, address: str, port: int, protocol: str) -> bool:
    """Whether a NetworkPolicy's egress lets a pod reach address:port/protocol."""
    ip = ipaddress.ip_address(address)
    for rule in policy["spec"].get("egress") or []:
        ports = rule.get("ports")
        if ports and not any(p["port"] == port and p.get("protocol", "TCP") == protocol for p in ports):
            continue
        for peer in rule.get("to") or []:
            block = peer.get("ipBlock")
            if block and ip in ipaddress.ip_network(block["cidr"]) and not any(
                    ip in ipaddress.ip_network(cidr) for cidr in block.get("except") or []):
                return True
    return False


def test_render_allows_reach_only_what_they_open() -> None:
    """Rule: internet is any port to a public address, never the LAN or the cluster; the whole LAN is the env's ranges; a
    named target is its addresses on its ports; none reaches another app's pod (the env's pod range)."""
    internet, lan_all, nas = _apps.network_documents("web", {"network": {"egress": {"internet": True, "lan": ["all", "nas"]}}},
                                                     ["internet", "lan-all", *_LAN_TARGETS], _RANGES, _LAN, None)
    assert _allows(internet, "203.0.113.7", 22, "TCP") and _allows(internet, "198.51.100.9", 5000, "UDP")
    for address in ("10.200.0.10", "192.168.1.1", "10.80.0.5", "10.81.0.1", "169.254.169.254", "100.64.0.1"):
        assert not _allows(internet, address, 443, "TCP"), address
    assert _allows(lan_all, "10.200.0.99", 8123, "TCP") and not _allows(lan_all, "203.0.113.7", 443, "TCP")
    assert _allows(nas, "10.200.0.10", 445, "TCP") and _allows(nas, "10.200.0.10", 137, "UDP")
    assert not _allows(nas, "10.200.0.10", 22, "TCP") and not _allows(nas, "10.200.0.20", 80, "TCP")
    for allow in (internet, lan_all, nas):
        assert not _allows(allow, "10.80.3.4", 8443, "TCP")


def _schema_errors(instance: Path) -> list[str]:
    try:
        env_schema.validate_one_env(instance, "env-00")
    except env_schema.ValidationError as error:
        return error.messages
    return []


_APP_PIECES = {
    ("CustomResourceDefinition", "apps.hosting.jarvis.io"),
    ("ClusterRole", "kyverno:app-derive"),
    ("ValidatingAdmissionPolicy", "app-identity"),
    ("ValidatingAdmissionPolicy", "app-tenant"),
    ("ValidatingAdmissionPolicy", "app-file"),
    ("ValidatingAdmissionPolicy", "app-grants"),
    ("ValidatingAdmissionPolicyBinding", "app-identity"),
    ("ValidatingAdmissionPolicyBinding", "app-tenant"),
    ("ValidatingAdmissionPolicyBinding", "app-file"),
    ("ValidatingAdmissionPolicyBinding", "app-grants"),
    ("GeneratingPolicy", "app-derive"),
    ("GeneratingPolicy", "pvc-backup-app"),
    ("Deployment", "restic-apps"),
    ("Service", "restic-apps"),
    ("MutatingPolicy", "app-priority"),
    ("MutatingPolicy", "app-lan-name"),
    ("PriorityClass", "hosted-app"),
    ("Certificate", "wildcard-apps"),
    ("Namespace", "platform-app-hosting"),
    ("ServiceAccount", "app-grant-revoke"),
    ("ClusterRole", "app-grant-revoke"),
    ("ClusterRole", "app-grant-revoke-namespaces"),
    ("ClusterRoleBinding", "app-grant-revoke-namespaces"),
    ("ConfigMap", "app-grant-revoke"),
    ("CronJob", "app-grant-revoke"),
}


def render_platform(tmp_path: Path, *, hosting: bool) -> dict[tuple[str, str], dict]:
    """What platform-controllers and platform-configs render, with or without app hosting's patches."""
    from support import _kustomize_build

    work = tmp_path / ("on" if hosting else "off")
    work.mkdir(parents=True)
    rel = lambda path: os.path.relpath(REPO_ROOT / path, work)  # noqa: E731
    listing = {"apiVersion": "kustomize.config.k8s.io/v1beta1", "kind": "Kustomization",
               "resources": [rel("core/platform"), rel("core/platform/configs")]}
    if hosting:
        listing["components"] = [rel("core/feature/app-hosting/patches")]
    (work / "kustomization.yaml").write_text(yaml.safe_dump(listing), encoding="utf-8")
    return _keyed(_kustomize_build(str(work), root=work))


def _keyed(text: str) -> dict[tuple[str, str], dict]:
    return {(doc["kind"], doc["metadata"]["name"]): doc for doc in yaml.safe_load_all(text) if isinstance(doc, dict)}


def test_app_hosting_off_renders_none_of_it(tmp_path: Path) -> None:
    """Rule: without the switch, an env gets no app-hosting object and no apps door: the Gateway
    has core's listeners only."""
    off = render_platform(tmp_path, hosting=False)
    assert not _APP_PIECES & set(off)
    assert [listener["name"] for listener in off[("Gateway", "jarvis")]["spec"]["listeners"]] == ["core", "http"]


def test_app_hosting_on_renders_all_of_it(tmp_path: Path) -> None:
    """Rule: with the switch, the features stage applies every app-hosting object and no platform object
    (core's backups, which app hosting copies from, are read and dropped), PriorityClass hosted-app is below every
    other class, preempts nothing and is no default, and its patches on platform-configs
    add the apps door beside the core one and restic-check opening app repositories only with their own
    passwords; nothing else of the platform changes."""
    from support import _kustomize_build

    folder = REPO_ROOT / "core/feature/app-hosting"
    built = _keyed(_kustomize_build(str(folder), root=folder))
    assert set(built) == _APP_PIECES
    # Apps run below everything, preempt nothing, and no pod without a class gets theirs (P5-24).
    priority = built[("PriorityClass", "hosted-app")]
    assert (priority["value"] < 0, priority["preemptionPolicy"], priority["globalDefault"]) == (True, "Never", False)
    on, off = render_platform(tmp_path, hosting=True), render_platform(tmp_path, hosting=False)
    assert set(on) == set(off)
    gateway, check = ("Gateway", "jarvis"), ("CronJob", "restic-check")
    assert on[gateway]["spec"]["listeners"][0] == off[gateway]["spec"]["listeners"][0]
    assert [listener["name"] for listener in on[gateway]["spec"]["listeners"]] == ["core", "http", "apps"]
    envs = [{item["name"]: item for item in doc[check]["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0].pop("env")}
            for doc in (on, off)]  # fmt: skip
    assert envs[0].pop("OWN_PASSWORD_REPOSITORIES") == {"name": "OWN_PASSWORD_REPOSITORIES", "value": "ns-app-*/*"}
    envs[1].pop("OWN_PASSWORD_REPOSITORIES")
    assert envs[0] == envs[1]
    for key in set(off) - {gateway}:
        assert on[key] == off[key], key


def test_env_schema_rejects_apps_while_hosting_is_off(tmp_path: Path) -> None:
    """Rule: an env that lists apps turns app hosting on; the list is not silently ignored."""
    instance = _tree(tmp_path)
    env_dir = instance / "envs" / "env-00"
    cluster_vars = yaml.safe_load((env_dir / "values" / "cluster-vars.yaml").read_text(encoding="utf-8"))
    assert env_schema.feature_problems(env_dir, cluster_vars) == []
    _edit(env_dir / _switches.SWITCHES_FILE, "  - app-hosting\n", "")
    assert env_schema.feature_problems(env_dir, cluster_vars) == [
        "envs/env-00/values/apps.yaml: apps lists hello-web, notes, lan-demo, but app-hosting is off; list app-hosting under"
        " features in values/switches.yaml, or empty apps"]


_HTTPS = _values.schema(_features.folder("app-hosting") / _features.SETTINGS_SCHEMA)["properties"]["repository"]["pattern"]
_NONE_NAMED = "envs/env-00/values/apps.yaml: (top level): 'repository' is a required property"
_SSH = f"envs/env-00/values/apps.yaml: repository: 'ssh://git@example.invalid/o/apps' does not match {_HTTPS!r}"


@pytest.mark.parametrize(
    ("change", "problems", "refusal"),
    [
        pytest.param({"repository": None}, [_NONE_NAMED], _NONE_NAMED, id="none-named"),
        pytest.param({"repository": "ssh://git@example.invalid/o/apps"}, [_SSH], _SSH, id="ssh"),
        pytest.param({"repository": None, "apps": None}, [], "envs/env-00/values/apps.yaml: no repository to read the apps from",
                     id="no-app"),
    ],
)  # fmt: skip
def test_an_env_that_lists_an_app_names_its_https_apps_repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                  change: dict, problems: list[str], refusal: str) -> None:
    """Rule: an env that lists an app names the apps repository it reads, over https; validate refuses the file, and
    the checkout refuses one it reads no repository from whoever asks (jarvis secrets too), before either fetches."""
    from jarvis.apps import checkout

    monkeypatch.delenv("APPS_REPO", raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr(checkout, "_FETCHED", {})
    root = copy_sample(tmp_path / "instance", "app-hosting")
    env_dir = root / "envs" / "env-00"
    shutil.rmtree(env_dir / "secrets" / "app-notes")  # unread once no app is listed
    path = env_dir / _apps.APPS_VALUES
    values = {**yaml.safe_load(path.read_text(encoding="utf-8")), **change}
    path.write_text(yaml.safe_dump({key: value for key, value in values.items() if value is not None}), encoding="utf-8")
    try:
        env_schema.validate_one_env(root, "env-00")
        found = []
    except env_schema.ValidationError as error:
        found = error.messages
    with pytest.raises(checkout.AppsRepoError) as refused:
        checkout.apps_repo_root(env_dir)
    assert (found, str(refused.value), (tmp_path / "cache" / "jarvis" / "apps").exists()) == (problems, refusal, False)


@pytest.mark.parametrize(
    ("lan_cidrs", "problem"),
    [
        pytest.param(["10.200.0.1/24"], "lan_cidrs: '10.200.0.1/24' is not an IPv4 CIDR", id="lan-host-bits"),
        pytest.param(["198.51.100.0/24"], "lan_cidrs: 198.51.100.0/24 is outside the private ranges 10/8, 172.16/12 and 192.168/16",
                     id="lan-public"),
        pytest.param(["10.42.0.0/24"], "lan_cidrs: 10.42.0.0/24 overlaps pod_cidr or service_cidr", id="lan-cluster-range"),
    ],
)
def test_lan_ranges_stay_private_and_clear_of_the_cluster(tmp_path: Path, lan_cidrs: list[str], problem: str) -> None:
    """Rule: the env's LAN ranges are IPv4, inside RFC 1918 and clear of the cluster's, so no LAN grant opens the
    internet or the cluster."""
    instance = _tree(tmp_path)
    env_dir = instance / "envs" / "env-00"
    cluster_vars = yaml.safe_load((env_dir / "values" / "cluster-vars.yaml").read_text(encoding="utf-8"))
    (env_dir / _apps.APPS_VALUES).write_text(yaml.safe_dump({"lan_cidrs": lan_cidrs}), encoding="utf-8")
    assert env_schema.apps_problems(env_dir, cluster_vars) == [f"envs/env-00/values/apps.yaml: {problem}"]


def test_each_app_is_checked_at_its_pinned_tag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Rule: validate reads each listed app as the env pins it and holds it to core's app rules:
    an app that core's release refuses fails the env, so a core pin move past an app fails CI."""
    instance = _tree(tmp_path)
    apps = sample.apps_repo(tmp_path / "apps")
    monkeypatch.setenv("APPS_REPO", str(apps))
    assert _schema_errors(instance) == []
    # A new release of hello-web that core refuses, and the env's pin moved to it.
    _edit(apps / "hello-web" / "app.yaml", "        port: 80\n", "")
    sample.tag_apps(apps, {"hello-web": "v0.3.1"})
    _edit(instance / "envs" / "env-00" / _apps.APPS_VALUES, "  hello-web:\n    version: v0.3.0\n", "  hello-web:\n    version: v0.3.1\n")
    assert any("hello-web v0.3.1: hello-web/app.yaml:" in error and "missing property 'port'" in error for error in _schema_errors(instance))


def test_two_apps_making_one_web_name_fail(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Rule: no two apps make the same web name: app notes' entry admin and an app notes-admin both
    make notes-admin.apps.<dns suffix>."""
    instance = _tree(tmp_path)
    apps = sample.apps_repo(tmp_path / "apps")
    shutil.copytree(apps / "hello-web", apps / "notes-admin")
    _edit(apps / "notes-admin" / "app.yaml", "name: hello-web", "name: notes-admin")
    _edit(apps / "notes" / "app.yaml", "        port: 80\n", "        port: 80\n      - name: admin\n        service: notes\n        port: 80\n")
    sample.tag_apps(apps, {"notes": "v0.3.0", "notes-admin": "v0.3.0"})
    monkeypatch.setenv("APPS_REPO", str(apps))
    _edit(instance / "envs" / "env-00" / _apps.APPS_VALUES, "      - lan-port 8080/TCP\n", "      - lan-port 8080/TCP\n  notes-admin:\n    version: v0.3.0\n")
    errors = _schema_errors(instance)
    assert any("notes-admin v0.3.0: web name notes-admin.apps.<dns suffix> is also app notes's" in error for error in errors), errors


def test_an_app_with_backups_on_needs_its_credential(tmp_path: Path) -> None:
    """Rule: an app whose backups are on and that keeps a backup: true volume has its credential
    sealed; with backups off it needs none."""
    instance = _tree(tmp_path)
    values = instance / "envs" / "env-00" / _apps.APPS_VALUES
    assert _schema_errors(instance) == []
    (instance / "envs" / "env-00" / "secrets" / "app-notes" / "backups-restic-app-notes.sops.yaml").unlink()
    assert any("notes: backups are on" in error for error in _schema_errors(instance))
    _edit(values, "  notes:\n    version: v0.3.0\n", "  notes:\n    version: v0.3.0\n    backups: false\n")
    assert _schema_errors(instance) == []


@pytest.mark.parametrize(
    ("app", "grants", "risky", "errors", "warned"),
    [
        pytest.param("hello-web", [], None, [], "WARN apps: envs/env-00/values/apps.yaml: hello-web v0.3.1: asks for the internet"
                     " (egress.internet), which stays closed until the env grants internet\n", id="internet-ask-closed"),
        pytest.param("notes", ["internet"], None, ["envs/env-00/values/apps.yaml: notes v0.3.1: grants: internet: the app's file does"
                     " not ask for it; remove the grant"], "", id="grant-without-ask"),
        pytest.param("notes", [], {"root": True}, ["envs/env-00/values/apps.yaml: notes v0.3.1: asks for risky.root, which the env"
                     " does not grant: add grant root, or pin a version that does not ask for it"], "", id="risky-ask-ungranted"),
        pytest.param("notes", ["root"], {"root": True}, [], "", id="risky-ask-granted"),
    ],
)  # fmt: skip
def test_a_new_tag_is_held_to_the_envs_grants(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture,
                                              app: str, grants: list[str], risky: dict | None, errors: list[str], warned: str) -> None:
    """Rule: at an app's pinned tag every grant matches an ask and a risky ask has its grant, or validate fails; an
    internet or LAN ask with no grant stays closed and warns once."""
    instance = _tree(tmp_path)
    env_dir = instance / "envs" / "env-00"
    apps = sample.apps_repo(tmp_path / "apps")
    if risky:
        _edit(apps / app / "app.yaml", "  volumes:", f"  risky: {risky}\n  volumes:")
    sample.tag_apps(apps, {app: "v0.3.1"})
    monkeypatch.setenv("APPS_REPO", str(apps))
    path = env_dir / _apps.APPS_VALUES
    values = yaml.safe_load(path.read_text(encoding="utf-8"))
    values["apps"][app] = {"version": "v0.3.1", **({"grants": grants} if grants else {})}
    path.write_text(yaml.safe_dump(values, sort_keys=False), encoding="utf-8")
    cluster_vars = yaml.safe_load((env_dir / "values" / "cluster-vars.yaml").read_text(encoding="utf-8"))
    _apps.warn.cache_clear()
    capsys.readouterr()
    assert env_schema.apps_problems(env_dir, cluster_vars) == errors
    assert env_schema.apps_problems(env_dir, cluster_vars) == errors
    assert capsys.readouterr().err == warned
