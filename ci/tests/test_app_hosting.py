"""The env's apps in env-schema, the app wiring in policy flux-identity, and what the app-hosting switch renders."""

from __future__ import annotations

import dataclasses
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
        pytest.param("lan-target nas 10.200.0.10/32 445/TCP", f"'lan-target nas 10.200.0.10/32 445/TCP' {_KNOWN}", id="lan-target-is-gone"),
        pytest.param("lan-port 8080/TCP", f"'lan-port 8080/TCP' does not match {_FORMS[0]['then']['pattern']!r}", id="lan-port-unnamed"),
        pytest.param("lan-port http 70000", f"'lan-port http 70000' does not match {_FORMS[0]['then']['pattern']!r}", id="bad-lan-port"),
        pytest.param("lan-port http 0", f"'lan-port http 0' does not match {_FORMS[0]['then']['pattern']!r}", id="port-zero"),
        pytest.param("provide db postgres", f"'provide db postgres' does not match {_FORMS[1]['then']['pattern']!r}",
                     id="provider-without-named-port"),
        pytest.param("provide nas 10.200.0.10/32", f"'provide nas 10.200.0.10/32' does not match {_FORMS[1]['then']['pattern']!r}",
                     id="lan-address-without-port"),
        pytest.param("provide nas 10.200.0.10/32 445/SCTP", f"'provide nas 10.200.0.10/32 445/SCTP' does not match"
                     f" {_FORMS[1]['then']['pattern']!r}", id="bad-protocol"),
    ],
)  # fmt: skip
def test_the_schema_holds_each_grant_to_its_form(grant: str, message: str) -> None:
    """Rule: each grant is one known item in its kind's form, held by app hosting's schema; there is no hostname or
    lan-target grant."""
    settings = {"repository": "https://example.invalid/o/apps", "apps": _env(web=[grant])}
    assert _values.problems(_SETTINGS_SCHEMA, settings, "apps.yaml") == [f"apps.yaml: apps.web.grants.0: {message}"]


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        (_env(web=["provide nas 10.99.0.10/32 445/TCP"]), "web: grants: provide nas 10.99.0.10/32 445/TCP: 10.99.0.10/32 is outside"
                                                          " the env's lan_cidrs"),
        (_env(web=["provide nas 10.200.0.1/24 445/TCP"]), "web: grants: provide nas 10.200.0.1/24 445/TCP: 10.200.0.1/24 is not"
                                                          " a network address and prefix"),
        (_env(web=["provide nas 10.200.0.10/32 445/TCP", "provide nas files:smb"]), "web: need nas comes from both an app or feature"
                                                                                    " and a LAN address; give it lines of one form"),
        (_env(web=["provide db db:sql", "provide db app-hosting:rest"]), "web: need db comes from 2 providers; keep one provide db"
                                                                         " <provider>:<named port> line"),
    ],
    ids=["lan-address-off-lan", "lan-address-host-bits", "need-of-two-forms", "need-from-two-providers"],
)  # fmt: skip
def test_env_grants_reject_what_they_do_not_hold(values: dict, expected: str) -> None:
    """Rule: a need's LAN address sits inside the env's LAN ranges, so it cannot open the internet; a need comes from
    one place."""
    assert _apps.validate(values, ["10.200.0.0/24"]) == [expected]


@pytest.mark.parametrize("grant", ["lan-all", "provide nas 10.200.0.10/32 445/TCP"])
def test_lan_grant_needs_the_env_lan_ranges(grant: str) -> None:
    """Rule: an env that grants a LAN item names its LAN ranges (lan_cidrs)."""
    assert _apps.validate(_env(web=[grant])) == [
        f"web: grants: {grant}: a LAN grant needs the env's LAN ranges: set lan_cidrs in values/apps.yaml"]


def test_a_lan_address_against_an_invalid_lan_range_is_reported_not_raised() -> None:
    """Rule: a lan_cidrs entry that is no network (reported as lan_cidrs) holds no need's address."""
    assert _apps.validate(_env(web=["provide nas 10.200.0.10/32 445/TCP"]), ["10.200.0.1/24"]) == [
        "web: grants: provide nas 10.200.0.10/32 445/TCP: 10.200.0.10/32 is outside the env's lan_cidrs"]


def test_env_grants_that_fit_pass() -> None:
    """Rule: each known grant passes the schema and the env's rules."""
    lines = ["privileged", "root", "host-network", "host-path", "internet", "lan-port http 8443", "lan-all",
             "provide nas 10.200.0.10/32 445/TCP", "provide nas 10.200.0.10/32 137/UDP", "provide db postgres:sql"]
    data = _env(web=lines)
    settings = {"repository": "https://example.invalid/o/apps", "apps": data}
    assert (_values.problems(_SETTINGS_SCHEMA, settings, "apps.yaml"), _apps.validate(data, ["10.200.0.0/24"])) == ([], [])


_ASKS = {"risky": {"privileged": True, "root": True, "hostNetwork": True, "hostPath": True},
         "network": {"ports": [{"name": "https", "service": "web", "port": 8443, "protocol": "TCP"}], "needs": ["nas", "db"],
                     "egress": {"internet": True, "lan": True}}}  # fmt: skip


@pytest.mark.parametrize(
    ("spec", "grant", "asked"),
    [
        *(pytest.param(_ASKS, grant, True, id=f"{grant}-asked") for grant in ("privileged", "root", "host-network", "host-path")),
        *(pytest.param({"risky": {**_ASKS["risky"], field: False}}, grant, False, id=f"{grant}-not-asked")
          for grant, field in _apps.RISKY.items()),
        pytest.param(_ASKS, "internet", True, id="internet-asked"),
        pytest.param({"network": {"egress": {"internet": False}}}, "internet", False, id="internet-not-asked"),
        pytest.param(_ASKS, "lan-all", True, id="lan-all-asked"),
        pytest.param({"network": {"egress": {"lan": False}}}, "lan-all", False, id="lan-all-not-asked"),
        pytest.param(_ASKS, "provide nas 10.200.0.10/32 445/TCP", True, id="need-from-lan-asked"),
        pytest.param(_ASKS, "provide db postgres:sql", True, id="need-from-app-asked"),
        pytest.param(_ASKS, "provide printer 10.200.0.20/32 631/TCP", False, id="need-not-asked"),
        pytest.param(_ASKS, "lan-port https 8443", True, id="lan-port-asked"),
        pytest.param(_ASKS, "lan-port http 8080", False, id="lan-port-not-a-named-port"),
        pytest.param({}, "internet", False, id="nothing-asked"),
    ],
)  # fmt: skip
def test_each_grant_matches_its_own_ask(spec: dict, grant: str, asked: bool) -> None:
    """Rule: a grant matches an ask only where the app's file asks for the item it opens: a lan-port its named port,
    a provide its need."""
    assert _apps.asks(spec, grant) is asked


@pytest.mark.parametrize(
    ("spec", "grants", "refused", "closed"),
    [
        pytest.param(_ASKS, ["privileged", "root", "host-network", "host-path", "internet", "lan-all",
                             "provide nas 10.200.0.10/32 445/TCP", "provide db postgres:sql"], [], [], id="all-granted"),
        pytest.param({"risky": {"root": True, "hostPath": True}}, ["root"], [
            "asks for risky.hostPath, which the env does not grant: add grant host-path, or pin a version that does not ask for it"],
                     [], id="risky-ungranted"),
        pytest.param({"network": {"egress": {"internet": True}, "needs": ["nas", "db"]}}, ["provide nas 10.200.0.10/32 445/TCP"], [], [
            "asks for the internet (egress.internet), which stays closed until the env grants internet",
            "needs db, which nobody provides: grant provide db <app>:<named port>, or provide db <cidr> <port>/<TCP|UDP>"],
                     id="internet-and-a-need-closed"),
        pytest.param({"network": {"egress": {"lan": True}}}, [], [], [
            "asks for the whole LAN (egress.lan), which stays closed until the env grants lan-all"], id="lan-all-closed"),
        pytest.param({"network": {"ports": _ASKS["network"]["ports"]}}, [], [], [], id="named-port-off-the-lan"),
    ],
)  # fmt: skip
def test_an_ask_with_no_grant_fails_if_risky_and_warns_if_it_stays_closed(spec: dict, grants: list[str], refused: list[str],
                                                                         closed: list[str]) -> None:
    """Rule: a risky ask with no grant fails, since app-grants refuses the app's pods; an internet, LAN or need ask with
    no grant stays closed and warns; a named port the env keeps off the LAN is no ask."""
    assert _apps.unopened(spec, grants) == (refused, closed)


def _service(name: str, namespace: str, selector: dict, port: int, target: object, protocol: str = "TCP") -> dict:
    return {"apiVersion": "v1", "kind": "Service", "metadata": {"name": name, "namespace": namespace},
            "spec": {"selector": selector, "ports": [{"port": port, "targetPort": target, "protocol": protocol}]}}  # fmt: skip


_WEB = {"network": {"ports": [{"name": "https", "service": "web", "port": 8443, "protocol": "TCP"},
                              {"name": "dns", "service": "web-dns", "port": 53, "protocol": "UDP"}], "needs": ["db", "nas"]}}
_DB = {"network": {"ports": [{"name": "sql", "service": "db", "port": 5432, "protocol": "TCP"}]}}
_OBJECTS = {"web": [_service("web", "app-web", {"app": "web"}, 8443, "https"), _service("web-dns", "app-web", {"app": "dns"}, 53, 5353, "UDP")],
            "db": [_service("db", "app-db", {"app": "db"}, 5432, 5432)]}  # fmt: skip
# A listed feature's named port, as its row would give it: app hosting's own apps rest-server, from its folder's build.
_FEATURE = {"app-hosting": {"rest": {"service": "restic-apps", "port": 8000, "protocol": "TCP"}}}
_FEATURE_OBJECTS = {"app-hosting": [_service("restic-apps", "platform-backups", {"app": "rest"}, 8000, "http")]}


def _resolver(objects: dict = _OBJECTS, provides: dict | None = None) -> _apps.Providers:
    return _apps.Providers({"web": _WEB, "db": _DB}, lambda app: objects.get(app, []), provides or {},
                           lambda feature: _FEATURE_OBJECTS.get(feature, []))


def _grants(**grants: list[str]) -> dict:
    return _env(**{"web": [], "db": [], **grants})


@pytest.mark.parametrize(
    ("data", "objects", "provides", "problem"),
    [
        pytest.param(_grants(web=["lan-port https 443"]), _OBJECTS, None,
                     "web: grants: lan-port https 443: 443/TCP is core's web door's; give the port another number", id="core-port"),
        pytest.param(_grants(web=["lan-port dns 53"]), _OBJECTS, None,
                     "web: grants: lan-port dns 53: 53/UDP is the edge nodes' stub resolver's; give the port another number", id="stub-resolver"),
        pytest.param(_grants(web=["lan-port https 8443"], db=["lan-port sql 8443"]), _OBJECTS, None,
                     "db: grants: lan-port sql 8443: app web already holds 8443/TCP; give one of them another number", id="port-held-twice"),
        pytest.param(_grants(web=["lan-port https 8443"]), {}, None,
                     "web: grants: lan-port https 8443: no Service web in the app's objects at its tag", id="no-service"),
        pytest.param(_grants(web=["lan-port https 8443"]), {"web": [_service("web", "app-web", {}, 8443, 8443)]}, None,
                     "web: grants: lan-port https 8443: Service web has no selector in the app's objects at its tag", id="no-selector"),
        pytest.param(_grants(web=["lan-port https 8443"]), {"web": [_service("web", "app-web", {"app": "web"}, 443, 8443)]}, None,
                     "web: grants: lan-port https 8443: Service web has no port 8443/TCP in the app's objects at its tag", id="no-port"),
        pytest.param(_grants(web=["lan-port https 8443"]), {"web": [*_OBJECTS["web"], _service("lan-https", "app-web", {"a": "b"}, 1, 1)]},
                     None, "web: grants: lan-port https 8443: the app's objects at its tag hold a Service lan-https, the name core gives"
                     " this port's LoadBalancer; rename the app's Service", id="loadbalancer-name-taken"),
        pytest.param(_grants(web=["provide db cache:redis"]), _OBJECTS, None,
                     "web: grants: provide db cache:redis: cache is no listed app or feature", id="provider-unlisted"),
        pytest.param(_grants(web=["provide db db:http"]), _OBJECTS, None,
                     "web: grants: provide db db:http: app db has no named port http", id="provider-without-the-port"),
        pytest.param(_grants(web=["provide db db:sql"]), {"db": [_service("db", "app-db", {}, 5432, 5432)]}, None,
                     "web: grants: provide db db:sql: Service db has no selector", id="provider-service-without-selector"),
        pytest.param(_grants(web=["provide db db:sql"]), _OBJECTS, {"db": {}},
                     "web: grants: provide db db:sql: db is both a listed app and a listed feature", id="app-and-feature"),
        pytest.param(_grants(web=["provide db app-hosting:sql"]), _OBJECTS, _FEATURE,
                     "web: grants: provide db app-hosting:sql: feature app-hosting provides no named port sql", id="feature-without-the-port"),
    ],
)  # fmt: skip
def test_lan_ports_and_needs_open_only_a_service_that_exists(data: dict, objects: dict, provides: dict | None, problem: str) -> None:
    """Rule: a lan-port opens its named port's Service, with a selector and that port, under a LoadBalancer name the app's
    objects leave free, at a number no port core or the node holds and one app's only; a provide line names a listed
    app or feature, not both, that has the named port's Service."""
    assert _apps.resolve(data, {"web": _WEB, "db": _DB}, _resolver(objects, provides))[1] == [problem]


# Cluster ranges outside RFC 1918, so the internet allow's exclusion of them is seen.
_NOT_INTERNET = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "169.254.0.0/16", "198.18.0.0/16", "198.19.0.0/16",
                 "10.200.0.0/24"]
_RANGES = {"pod_cidr": "198.18.0.0/16", "service_cidr": "198.19.0.0/16", "dns_suffix": "lab.example"}
_LAN = {"lan_cidrs": ["10.200.0.0/24"]}
_LAN_NEEDS = ["provide nas 10.200.0.10/32 445/TCP", "provide nas 10.200.0.10/32 137/UDP", "provide db 10.200.0.20/32 5432/TCP"]


def _allow(name: str, rules: list[dict], origin: str | None = None) -> dict:
    meta = {"name": name, "namespace": "app-web", **({"annotations": {_apps.COPIED_FROM: origin}} if origin else {})}
    return {"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy", "metadata": meta,
            "spec": {"podSelector": {}, "policyTypes": ["Egress"], "egress": rules}}  # fmt: skip


_INTERNET = _allow("env-internet", [{"to": [{"ipBlock": {"cidr": "0.0.0.0/0", "except": _NOT_INTERNET}}]}])
_LAN_ALL = _allow("env-lan-all", [{"to": [{"ipBlock": {"cidr": "10.200.0.0/24"}}]}])
_NAS = _allow("env-need-nas", [{"to": [{"ipBlock": {"cidr": "10.200.0.10/32"}}], "ports": [{"port": 137, "protocol": "UDP"}]},
                               {"to": [{"ipBlock": {"cidr": "10.200.0.10/32"}}], "ports": [{"port": 445, "protocol": "TCP"}]}])
_DB_LAN = _allow("env-need-db", [{"to": [{"ipBlock": {"cidr": "10.200.0.20/32"}}], "ports": [{"port": 5432, "protocol": "TCP"}]}])
_DB_APP = _allow("env-need-db", [{"to": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "app-db"}},
                                          "podSelector": {"matchLabels": {"app": "db"}}}], "ports": [{"port": 5432, "protocol": "TCP"}]}],
                 "app-db/db:5432/TCP")
_DB_FEATURE = _allow("env-need-db", [{"to": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "platform-backups"}},
                                              "podSelector": {"matchLabels": {"app": "rest"}}}],
                                      "ports": [{"port": "http", "protocol": "TCP"}]}], "platform-backups/restic-apps:8000/TCP")
_LAN_HTTPS = [
    {"apiVersion": "v1", "kind": "Service",
     "metadata": {"name": "lan-https", "namespace": "app-web", "annotations": {"coredns.io/hostname": "web.apps.lab.example",
                                                                                 _apps.COPIED_FROM: "app-web/web:8443/TCP"}},
     "spec": {"type": "LoadBalancer", "allocateLoadBalancerNodePorts": False, "selector": {"app": "web"},
              "ports": [{"name": "https", "port": 8443, "targetPort": "https", "protocol": "TCP"}]}},
    {"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy",
     "metadata": {"name": "lan-https", "namespace": "app-web", "annotations": {_apps.COPIED_FROM: "app-web/web:8443/TCP"}},
     "spec": {"podSelector": {"matchLabels": {"app": "web"}}, "policyTypes": ["Ingress"],
              "ingress": [{"from": [{"ipBlock": {"cidr": "0.0.0.0/0"}}], "ports": [{"port": "https", "protocol": "TCP"}]}]}},
]  # fmt: skip
_BACKUPS = {"kind": "NetworkPolicy", "metadata": {"name": "env-backups"}}


@pytest.mark.parametrize(
    ("grants", "settings", "provides", "backups", "expected"),
    [
        pytest.param(["internet"], _LAN, None, None, [_INTERNET], id="internet"),
        pytest.param(["lan-all"], _LAN, None, None, [_LAN_ALL], id="lan-all"),
        pytest.param(["lan-all"], {}, None, None, [], id="lan-all-with-no-ranges-opens-nothing"),
        pytest.param(_LAN_NEEDS, _LAN, None, None, [_DB_LAN, _NAS], id="needs-from-lan-addresses"),
        pytest.param(["provide db db:sql"], _LAN, None, None, [_DB_APP], id="need-from-an-app"),
        pytest.param(["provide db app-hosting:rest"], _LAN, _FEATURE, None, [_DB_FEATURE], id="need-from-a-feature"),
        pytest.param(["lan-port https 443"], _LAN, None, None, [], id="reserved-lan-port-opens-nothing"),
        pytest.param(["lan-port https 8443"], _LAN, None, None, _LAN_HTTPS, id="named-port-on-the-lan"),
        pytest.param(["root", "lan-port https 8443", *_LAN_NEEDS[:2], "internet"], _LAN, None, _BACKUPS,
                     [_INTERNET, _NAS, *_LAN_HTTPS, _BACKUPS], id="all-of-it"),
        pytest.param(["privileged"], _LAN, None, None, [], id="nothing-to-open"),
        pytest.param([], _LAN, None, _BACKUPS, [_BACKUPS], id="backups-alone"),
    ],
)  # fmt: skip
def test_render_opens_what_the_env_grants(grants: list[str], settings: dict, provides: dict | None, backups: dict | None,
                                          expected: list[dict]) -> None:
    """Rule: the internet, the whole LAN, each need and each named port on the LAN open from the env's grants, each under
    a name apart from Kyverno's app-*; a need from an app or a feature, and a LAN port, copy the selector and targetPort
    of the named port's Service and name it, the LoadBalancer at the env's number and named for App DNS as the app's
    web name; the whole LAN never opens with no ranges to name; the backups allow comes with the credential's
    registration."""
    data = _grants(web=grants)
    opened = _apps.resolve(data, {"web": _WEB, "db": _DB}, _resolver(_OBJECTS, provides))[0]
    assert _apps.network_documents("web", grants, _RANGES, settings, backups, opened["web"]) == expected


def test_a_provided_need_opens_its_provider_and_tells_a_deploy_app_where() -> None:
    """Rule: each provide line from an app or feature lets the caller's namespace in to the named port's pods on its
    targetPort; a deploy/ app reads each such need's address (the Service's own name and port) and each LAN port's
    number, dashes as underscores, and nothing for a need from a LAN address."""
    grants = ["provide db db:sql", "provide back-up app-hosting:rest", "provide nas 10.200.0.10/32 445/TCP", "lan-port https 8443"]
    resolver = _resolver(_OBJECTS, _FEATURE)
    assert _apps.caller_allow("web", "db", resolver.port("db", "sql")) == {
        "apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy",
        "metadata": {"name": "env-from-web-db", "namespace": "app-db", "annotations": {_apps.COPIED_FROM: "app-db/db:5432/TCP"}},
        "spec": {"podSelector": {"matchLabels": {"app": "db"}}, "policyTypes": ["Ingress"],
                 "ingress": [{"from": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "app-web"}}}],
                              "ports": [{"port": 5432, "protocol": "TCP"}]}]}}  # fmt: skip
    assert _apps.variables(grants, resolver) == {"lan_port_https": "8443", "need_back_up": "restic-apps.platform-backups.svc.cluster.local:8000",
                                                 "need_db": "db.app-db.svc.cluster.local:5432"}  # fmt: skip


def test_a_listed_feature_provides_a_need_through_the_render(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Rule: a need may come from a listed feature's row: its egress and its way in (in the caller's folder, since the
    feature's namespace is there before any wiring) copy the Service in the feature's build, whose address a deploy/
    app reads."""
    monkeypatch.setitem(_features.ROWS, "app-hosting", dataclasses.replace(_features.ROWS["app-hosting"], provides=_FEATURE["app-hosting"]))
    env_dir = _tree(tmp_path) / "envs" / "env-00"
    _edit(env_dir / _apps.APPS_VALUES, "provide files notes:http", "provide files app-hosting:rest")
    files = _apps.rendered(env_dir, yaml.safe_load((env_dir / "values" / "cluster-vars.yaml").read_text(encoding="utf-8"))).files
    docs = {app: list(yaml.safe_load_all(files[f"apps/{app}/network.yaml"])) for app in ("hello-web", "notes")}
    rest = next(doc["spec"] for doc in _features.objects("app-hosting") if doc["kind"] == "Service" and doc["metadata"]["name"] == "restic-apps")
    pods, port = {"matchLabels": rest["selector"]}, [{"port": rest["ports"][0]["targetPort"], "protocol": "TCP"}]
    assert [(doc["kind"], doc["metadata"]["namespace"], doc["metadata"]["name"]) for doc in docs["hello-web"]] == [
        ("NetworkPolicy", "app-hello-web", "env-internet"), ("NetworkPolicy", "app-hello-web", "env-need-files"),
        ("NetworkPolicy", "platform-backups", "env-from-hello-web-files"), ("ConfigMap", "flux-system", "app-hello-web-network")]
    need, way_in, config = docs["hello-web"][1:]
    assert need["spec"]["egress"] == [{"to": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "platform-backups"}},
                                               "podSelector": pods}], "ports": port}]
    assert (way_in["spec"]["podSelector"], way_in["spec"]["ingress"]) == (
        pods, [{"from": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "app-hello-web"}}}], "ports": port}])
    assert config["data"] == {"need_files": "restic-apps.platform-backups.svc.cluster.local:8000"}
    assert [doc["metadata"]["name"] for doc in docs["notes"]] == ["env-backups", "app-notes-network"]


def test_each_wiring_applies_the_apps_own_folder() -> None:
    """Rule: the render gives each listed app a folder under flux/apps/ that its wiring applies: core's template for a
    chart or deploy/ app, and what the env opens for it (hello-web's internet and files need, with the network ConfigMap
    every deploy/ app reads; notes' backups while its credential is registered, and hello-web's way in, which lands with
    the provider; lan-demo's LAN port)."""
    flux = sample_root("app-hosting") / "envs" / "env-00" / "flux"
    wirings = {doc["metadata"]["name"]: doc["spec"]["path"] for doc in yaml.safe_load_all((flux / _apps.GENERATED_REL).read_text(encoding="utf-8"))
               if doc and doc["kind"] == "Kustomization"}
    assert wirings == {f"app-{app}-wiring": f"./envs/env-00/flux/apps/{app}" for app in ("hello-web", "notes", "lan-demo")}
    folders = {}
    for app in ("hello-web", "notes", "lan-demo"):
        listing = yaml.safe_load((flux / "apps" / app / "kustomization.yaml").read_text(encoding="utf-8"))["resources"]
        opened = yaml.safe_load_all((flux / "apps" / app / "network.yaml").read_text(encoding="utf-8")) if "network.yaml" in listing else []
        folders[app] = (listing[0], [(doc["kind"], doc["metadata"]["namespace"], doc["metadata"]["name"]) for doc in opened])
    template = "../../../../../core/feature/app-hosting/"
    assert folders == {
        "hello-web": (template + "app-deploy", [("NetworkPolicy", "app-hello-web", "env-internet"), ("NetworkPolicy", "app-hello-web", "env-need-files"),
                                                ("ConfigMap", "flux-system", "app-hello-web-network")]),
        "notes": (template + "app-deploy", [("NetworkPolicy", "app-notes", "env-backups"), ("NetworkPolicy", "app-notes", "env-from-hello-web-files"),
                                            ("ConfigMap", "flux-system", "app-notes-network")]),
        "lan-demo": (template + "app", [("Service", "app-lan-demo", "lan-http"), ("NetworkPolicy", "app-lan-demo", "lan-http")])}  # fmt: skip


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
    add the apps door beside the core one, restic-check opening app repositories only with their own
    passwords, and core's load-balancers rule letting each app's LAN port through; nothing else of the platform changes."""
    from support import _kustomize_build

    folder = REPO_ROOT / "core/feature/app-hosting"
    built = _keyed(_kustomize_build(str(folder), root=folder))
    assert set(built) == _APP_PIECES
    # Apps run below everything, preempt nothing, and no pod without a class gets theirs.
    priority = built[("PriorityClass", "hosted-app")]
    assert (priority["value"] < 0, priority["preemptionPolicy"], priority["globalDefault"]) == (True, "Never", False)
    on, off = render_platform(tmp_path, hosting=True), render_platform(tmp_path, hosting=False)
    assert set(on) == set(off)
    gateway, check, balancers = ("Gateway", "jarvis"), ("CronJob", "restic-check"), ("ValidatingPolicy", "load-balancers")
    assert [[condition["name"] for condition in doc[balancers]["spec"].pop("matchConditions")] for doc in (on, off)] == [["not-an-app-lan-port"], []]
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
    sample.tag_apps(apps, {"hello-web": "v0.4.1"})
    _edit(instance / "envs" / "env-00" / _apps.APPS_VALUES, "  hello-web:\n    version: v0.4.0\n", "  hello-web:\n    version: v0.4.1\n")
    assert any("hello-web v0.4.1: hello-web/app.yaml:" in error and "missing property 'port'" in error for error in _schema_errors(instance))


def test_two_apps_making_one_web_name_fail(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Rule: no two apps make the same web name: app notes' entry admin and an app notes-admin both
    make notes-admin.apps.<dns suffix>."""
    instance = _tree(tmp_path)
    apps = sample.apps_repo(tmp_path / "apps")
    shutil.copytree(apps / "hello-web", apps / "notes-admin")
    _edit(apps / "notes-admin" / "app.yaml", "name: hello-web", "name: notes-admin")
    _edit(apps / "notes" / "app.yaml", "        port: 80\n", "        port: 80\n      - name: admin\n        service: notes\n        port: 80\n")
    sample.tag_apps(apps, {"notes": "v0.4.0", "notes-admin": "v0.4.0"})
    monkeypatch.setenv("APPS_REPO", str(apps))
    _edit(instance / "envs" / "env-00" / _apps.APPS_VALUES, "      - lan-port http 18080\n", "      - lan-port http 18080\n  notes-admin:\n    version: v0.4.0\n")
    errors = _schema_errors(instance)
    assert any("notes-admin v0.4.0: web name notes-admin.apps.<dns suffix> is also app notes's" in error for error in errors), errors


def test_an_app_with_backups_on_needs_its_credential(tmp_path: Path) -> None:
    """Rule: an app whose backups are on and that keeps a backup: true volume has its credential
    sealed; with backups off it needs none."""
    instance = _tree(tmp_path)
    values = instance / "envs" / "env-00" / _apps.APPS_VALUES
    assert _schema_errors(instance) == []
    (instance / "envs" / "env-00" / "secrets" / "app-notes" / "backups-restic-app-notes.sops.yaml").unlink()
    assert any("notes: backups are on" in error for error in _schema_errors(instance))
    _edit(values, "  notes:\n    version: v0.4.0\n", "  notes:\n    version: v0.4.0\n    backups: false\n")
    assert _schema_errors(instance) == []


@pytest.mark.parametrize(
    ("app", "grants", "risky", "errors", "warned"),
    [
        pytest.param("hello-web", [], None, [], "WARN apps: envs/env-00/values/apps.yaml: hello-web v0.3.1: asks for the internet"
                     " (egress.internet), which stays closed until the env grants internet\nWARN apps: envs/env-00/values/apps.yaml:"
                     " hello-web v0.3.1: needs files, which nobody provides: grant provide files <app>:<named port>, or provide files"
                     " <cidr> <port>/<TCP|UDP>\n", id="internet-and-need-closed"),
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
    internet, LAN or need ask with no grant stays closed and warns once, and a deploy/ app reads a need nobody
    provides at its own default."""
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
