"""The env's apps in env-schema, the app wiring in policy flux-identity, and what the app-hosting switch renders."""

from __future__ import annotations

import copy
import dataclasses
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import sample
import yaml

from jarvis import features as _features
from jarvis.checks.flux_build import env_tree
from jarvis.env import runtime
from jarvis.env import switches as _switches
from jarvis.features.app_hosting import network as _network
from jarvis.features.app_hosting import problems as _problems
from jarvis.features.app_hosting import render as _render
from jarvis.features.app_hosting import values as _apps
from jarvis.schema import env as env_schema
from jarvis.schema import values as _values
from support import REPO_ROOT, copy_sample, flux_envsubst, no_match, sample_root, yaml_docs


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
        pytest.param("lan-port 8080/TCP", no_match("lan-port 8080/TCP", _FORMS[0]["then"]), id="lan-port-unnamed"),
        pytest.param("lan-port http 70000", no_match("lan-port http 70000", _FORMS[0]["then"]), id="bad-lan-port"),
        pytest.param("lan-port http 0", no_match("lan-port http 0", _FORMS[0]["then"]), id="port-zero"),
        pytest.param("provide db postgres", no_match("provide db postgres", _FORMS[1]["then"]),
                     id="provider-without-named-port"),
        pytest.param("provide nas 10.200.0.10/32", no_match("provide nas 10.200.0.10/32", _FORMS[1]["then"]),
                     id="lan-address-without-port"),
        pytest.param("provide nas 10.200.0.10/32 445/SCTP", no_match("provide nas 10.200.0.10/32 445/SCTP", _FORMS[1]["then"]), id="bad-protocol"),
        pytest.param("gpu 16Gi", no_match("gpu 16Gi", _FORMS[2]["then"]), id="gpu-floor-in-gib"),
        pytest.param("gpu node1 16G", no_match("gpu node1 16G", _FORMS[2]["then"]), id="gpu-node-before-floor"),
        pytest.param("gpu 0G", no_match("gpu 0G", _FORMS[2]["then"]), id="gpu-floor-zero"),
    ],
)  # fmt: skip
def test_the_schema_holds_each_grant_to_its_form(grant: str, message: str) -> None:
    """A grant outside its kind's form, or a hostname or lan-target grant, passes app hosting's schema."""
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
    """A need's LAN address outside the env's LAN ranges, or a need from two places, passes."""
    assert _apps.validate(values, ["10.200.0.0/24"]) == [expected]


@pytest.mark.parametrize("grant", ["lan-all", "provide nas 10.200.0.10/32 445/TCP"])
def test_lan_grant_needs_the_env_lan_ranges(grant: str) -> None:
    """An env that grants a LAN item names its LAN ranges (lan_cidrs)."""
    assert _apps.validate(_env(web=[grant])) == [
        f"web: grants: {grant}: a LAN grant needs the env's LAN ranges: set lan_cidrs in values/apps.yaml"]


def test_a_lan_address_against_an_invalid_lan_range_is_reported_not_raised() -> None:
    """A lan_cidrs entry that is no network (reported as lan_cidrs) holds no need's address."""
    assert _apps.validate(_env(web=["provide nas 10.200.0.10/32 445/TCP"]), ["10.200.0.1/24"]) == [
        "web: grants: provide nas 10.200.0.10/32 445/TCP: 10.200.0.10/32 is outside the env's lan_cidrs"]


def test_env_grants_that_fit_pass() -> None:
    """Each known grant passes the schema and the env's rules."""
    lines = ["privileged", "root", "host-network", "host-path", "internet", "lan-port http 8443", "lan-all",
             "provide nas 10.200.0.10/32 445/TCP", "provide nas 10.200.0.10/32 137/UDP", "provide db postgres:sql"]
    data = {**_env(web=lines), **{f"web-{n}": {"app": "web", "version": "v0.1.0", "grants": [grant], "resources": {"cpu": "2", "memory": "4Gi"}}
                                  for n, grant in enumerate(["gpu", "gpu 16G", "gpu node1", "gpu 16G node-3.lan"])}}
    settings = {"repository": "https://example.invalid/o/apps", "apps": data}
    assert (_values.problems(_SETTINGS_SCHEMA, settings, "apps.yaml"), _apps.validate(data, ["10.200.0.0/24"])) == ([], [])


@pytest.mark.parametrize(
    ("grants", "expected"),
    [(["internet"], None), (["gpu"], ("", "")), (["gpu 16G"], ("16G", "")), (["gpu node1"], ("", "node1")),
     (["internet", "gpu 8G node1"], ("8G", "node1"))],
)
def test_the_gpu_grant_reads_as_its_floor_and_node(grants: list[str], expected: tuple[str, str] | None) -> None:
    """A gpu grant's floor reads as its node, or a node as its floor."""
    assert _apps.gpu_grant(grants) == expected


def test_a_copy_is_named_for_its_app() -> None:
    """A copy whose name doesn't start with its app's passes, so Flux's nameSuffix couldn't name its App."""
    data = {"model-big": {"app": "model", "version": "v0.1.0"}, "small": {"app": "model", "version": "v0.1.0"},
            "model": {"app": "model", "version": "v0.1.0"}}
    assert _apps.validate(data) == ["small: runs app model, so it is named model-<suffix>: a copy's name starts with its app's"]


@pytest.mark.parametrize(("grants", "refused"), [(["gpu", "gpu 16G node3"], True), (["gpu 16G node3", "internet"], False), ([], False)])
def test_the_schema_holds_an_entry_to_one_gpu_line(grants: list[str], refused: bool) -> None:
    """An entry with two gpu lines, whose floor and node would be ambiguous, passes; or one gpu line, or none, is refused."""
    grants_schema = _values.schema(_SETTINGS_SCHEMA)["properties"]["apps"]["additionalProperties"]["properties"]["grants"]
    expected = [f"apps.yaml: apps.web.grants: Too many items match the given schema (expected at most 1). {grants_schema['description']}"]
    settings = {"repository": "https://example.invalid/o/apps", "apps": _env(web=grants)}
    assert _values.problems(_SETTINGS_SCHEMA, settings, "apps.yaml") == (expected if refused else [])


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
        pytest.param({"gpu": {}}, "gpu", True, id="any-gpu-asked"),
        pytest.param({"gpu": {"memory": "16G"}}, "gpu", True, id="gpu-by-memory-asked"),
        pytest.param(_ASKS, "gpu", False, id="gpu-not-asked"),
    ],
)  # fmt: skip
def test_each_grant_matches_its_own_ask(spec: dict, grant: str, asked: bool) -> None:
    """A grant opens something the app's file doesn't ask for."""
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
        pytest.param({"gpu": {"memory": "16G"}}, ["gpu"], [], [], id="gpu-granted"),
        pytest.param({"gpu": {}}, [], ["asks for a GPU, which the env does not grant: add grant gpu, or pin a version that does not"
                                       " ask for one"], [], id="gpu-ungranted"),
    ],
)  # fmt: skip
def test_an_ask_with_no_grant_fails_if_risky_and_warns_if_it_stays_closed(spec: dict, grants: list[str], refused: list[str],
                                                                         closed: list[str]) -> None:
    """A risky ask with no grant passes though app-grants refuses its pods, or a closed internet, LAN or need ask fails instead of warning."""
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


def _resolver(objects: dict = _OBJECTS, provides: dict | None = None) -> _network.Providers:
    return _network.Providers({"web": _WEB, "db": _DB}, lambda app: objects.get(app, []), provides or {},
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
        pytest.param(_grants(web=["provide db db:sql"]), _OBJECTS, {"db": {}},
                     "web: grants: provide db db:sql: db is both a listed app and a listed feature", id="app-and-feature"),
        pytest.param(_grants(web=["provide db app-hosting:sql"]), _OBJECTS, _FEATURE,
                     "web: grants: provide db app-hosting:sql: feature app-hosting provides no named port sql", id="feature-without-the-port"),
    ],
)  # fmt: skip
def test_lan_ports_and_needs_open_only_a_service_that_exists(data: dict, objects: dict, provides: dict | None, problem: str) -> None:
    """A lan-port or provide line fails unless it opens a Service that exists, under a name and number free for it."""
    assert _network.resolve(data, {"web": _WEB, "db": _DB}, _resolver(objects, provides))[1] == [problem]


# Cluster ranges outside RFC 1918, so the internet allow's exclusion of them is seen.
_NOT_INTERNET = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "169.254.0.0/16", "198.18.0.0/16", "198.19.0.0/16",
                 "10.200.0.0/24"]
_RANGES = {"pod_cidr": "198.18.0.0/16", "service_cidr": "198.19.0.0/16", "dns_suffix": "lab.example"}
_LAN = {"lan_cidrs": ["10.200.0.0/24"]}
_LAN_NEEDS = ["provide nas 10.200.0.10/32 445/TCP", "provide nas 10.200.0.10/32 137/UDP", "provide db 10.200.0.20/32 5432/TCP"]


def _allow(name: str, rules: list[dict], origin: str | None = None) -> dict:
    meta = {"name": name, "namespace": "app-web", **({"annotations": {_network.COPIED_FROM: origin}} if origin else {})}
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
_LAN_HTTPS = [
    {"apiVersion": "v1", "kind": "Service",
     "metadata": {"name": "lan-https", "namespace": "app-web", "annotations": {"coredns.io/hostname": "web.apps.lab.example",
                                                                                 _network.COPIED_FROM: "app-web/web:8443/TCP"}},
     "spec": {"type": "LoadBalancer", "allocateLoadBalancerNodePorts": False, "selector": {"app": "web"},
              "ports": [{"name": "https", "port": 8443, "targetPort": "https", "protocol": "TCP"}]}},
    {"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy",
     "metadata": {"name": "lan-https", "namespace": "app-web", "annotations": {_network.COPIED_FROM: "app-web/web:8443/TCP"}},
     "spec": {"podSelector": {"matchLabels": {"app": "web"}}, "policyTypes": ["Ingress"],
              "ingress": [{"from": [{"ipBlock": {"cidr": "0.0.0.0/0"}}], "ports": [{"port": "https", "protocol": "TCP"}]}]}},
]  # fmt: skip
_BACKUPS = {"kind": "NetworkPolicy", "metadata": {"name": "env-backups"}}


@pytest.mark.parametrize(
    ("grants", "settings", "backups", "expected"),
    [
        pytest.param(["internet"], _LAN, None, [_INTERNET], id="internet"),
        pytest.param(["lan-all"], _LAN, None, [_LAN_ALL], id="lan-all"),
        pytest.param(["lan-all"], {}, None, [], id="lan-all-with-no-ranges-opens-nothing"),
        pytest.param(_LAN_NEEDS, _LAN, None, [_DB_LAN, _NAS], id="needs-from-lan-addresses"),
        pytest.param(["provide db db:sql"], _LAN, None, [_DB_APP], id="need-from-an-app"),
        pytest.param(["lan-port https 443"], _LAN, None, [], id="reserved-lan-port-opens-nothing"),
        pytest.param(["lan-port https 8443"], _LAN, None, _LAN_HTTPS, id="named-port-on-the-lan"),
        pytest.param(["root", "lan-port https 8443", *_LAN_NEEDS[:2], "internet"], _LAN, _BACKUPS,
                     [_INTERNET, _NAS, *_LAN_HTTPS, _BACKUPS], id="all-of-it"),
        pytest.param(["privileged"], _LAN, None, [], id="nothing-to-open"),
        pytest.param([], _LAN, _BACKUPS, [_BACKUPS], id="backups-alone"),
    ],
)  # fmt: skip
def test_render_opens_what_the_env_grants(grants: list[str], settings: dict, backups: dict | None, expected: list[dict]) -> None:
    """render opens what each grant asks and nothing else; the whole LAN never opens with no ranges to name."""
    data = _grants(web=grants)
    opened = _network.resolve(data, {"web": _WEB, "db": _DB}, _resolver())[0]
    assert _network.network_documents("web", grants, _RANGES, settings, backups, opened["web"]) == expected


def test_a_provided_need_opens_its_provider_and_tells_a_deploy_app_where() -> None:
    """A provided need lets the caller in at the provider, and a deploy/ app reads its address (the first one on the LAN, none of a range) and each LAN port's number."""
    grants = ["provide db db:sql", "provide back-up app-hosting:rest", "provide nas 10.200.0.0/24 445/TCP", "provide nas 10.200.0.10/32 445/TCP",
              "provide nas 10.200.0.10/32 137/UDP", "provide printers 10.200.0.0/24 9100/TCP", "lan-port https 8443"]
    resolver = _resolver(_OBJECTS, _FEATURE)
    sql = resolver.port("db", "sql")
    assert isinstance(sql, _network.Port), sql
    assert _network.caller_allow("web", "db", sql) == {
        "apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy",
        "metadata": {"name": "env-from-web-db", "namespace": "app-db", "annotations": {_network.COPIED_FROM: "app-db/db:5432/TCP"}},
        "spec": {"podSelector": {"matchLabels": {"app": "db"}}, "policyTypes": ["Ingress"],
                 "ingress": [{"from": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "app-web"}}}],
                              "ports": [{"port": 5432, "protocol": "TCP"}]}]}}  # fmt: skip
    assert _network.variables(grants, resolver) == {"lan_port_https": "8443", "need_back_up": "restic-apps.platform-backups.svc.cluster.local:8000",
                                                 "need_db": "db.app-db.svc.cluster.local:5432", "need_nas": "10.200.0.10:445"}  # fmt: skip


def test_a_listed_feature_provides_a_need_through_the_render(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A listed feature's row provides a need through render as an app's named port does, its way in with the caller."""
    monkeypatch.setitem(_features.ROWS, "app-hosting", dataclasses.replace(_features.ROWS["app-hosting"], provides=_FEATURE["app-hosting"]))
    env_dir = _tree(tmp_path) / "envs" / "env-00"
    _edit(env_dir / _apps.APPS_VALUES, "provide files notes:http", "provide files app-hosting:rest")
    files = _render.rendered(env_dir, env_schema.read_cluster_vars(env_dir)).files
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
    # Only the backup movers reach the apps server: app-file keeps their label off an app's own pods.
    backups = docs["notes"][0]["spec"]
    assert (backups["podSelector"], backups["egress"][0]["to"][0]["podSelector"]) == (
        {"matchLabels": {"app.kubernetes.io/created-by": "volsync"}}, pods)


def test_core_reads_apps_at_the_version_they_are_stored_at() -> None:
    """Core reads Apps at a version it may drop, where a 404 fails nothing: cluster-read's feed holds no App, and app-grant-revoke takes each for gone."""
    crd = REPO_ROOT / "core" / "feature" / "app-hosting" / "crd" / "app-crd.yaml"
    [stored] = [version["name"] for version in yaml.safe_load(crd.read_text(encoding="utf-8"))["spec"]["versions"] if version["storage"]]
    assert {(path.name, version) for path in (REPO_ROOT / "core").rglob("*") if path.suffix in (".yaml", ".py")
            for version in re.findall(r"hosting\.jarvis\.io/(v\d\w*)", path.read_text(encoding="utf-8"))} == {
        (name, stored) for name in ("admission.yaml", "gpu.yaml", "grant-revoke.yaml", "server.py")}


def test_network_hold_waits_on_k3s_cluster_dns(tmp_path: Path) -> None:
    """The features stage gives network-hold another address than k3s's cluster DNS, service_cidr's tenth, which kubelet hands pods."""
    env_dir = _tree(tmp_path) / "envs" / "env-00"
    cluster_vars = {**env_schema.read_cluster_vars(env_dir), "service_cidr": "10.96.0.0/12"}
    assert _render.rendered(env_dir, cluster_vars).substitute == {"cluster_dns_ip": "10.96.0.10"}


@pytest.mark.parametrize("entry", ["model", "model-big"])
def test_a_copys_app_file_applies_as_the_copys_app(tmp_path: Path, entry: str) -> None:
    """A copy's App keeps its folder's name, something else is renamed, a copy reads another folder, a source follows its tag past the rendered commit or clones the apps repository every hour, or an app gets an empty nameSuffix, which Flux refuses."""
    from jarvis.checks import flux_build
    from support import _kustomize_build

    data = {entry: {"app": "model", "version": "v0.1.0"}}
    shutil.copytree(REPO_ROOT / "core" / "feature" / "app-hosting", tmp_path / "core" / "feature" / "app-hosting")
    for rel, text in _render.app_files("env-00", entry, True, [], [], entry.removeprefix("model")).items():
        (tmp_path / "envs" / "env-00" / "flux" / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "envs" / "env-00" / "flux" / rel).write_text(text, encoding="utf-8")
    built = yaml.safe_load_all(_kustomize_build(f"envs/env-00/flux/apps/{entry}", root=tmp_path))
    wiring = flux_envsubst([doc for doc in built if doc["kind"] in ("GitRepository", "Kustomization")],
                           {**_apps.substitutes(data, entry, {"repository": "https://example.invalid/apps"}, "c0ffee"), "dns_suffix": "x"})
    pinned = ({"name": "refs/tags/model/v0.1.0", "commit": "c0ffee"}, "24h", "10m")
    assert {doc["metadata"]["name"]: tuple(doc["spec"].get(key) for key in ("ref", "interval", "timeout"))
            for doc in wiring if doc["kind"] == "GitRepository"} == {f"app-{entry}": pinned, f"app-{entry}-file": pinned}
    source, kustomization = (next(doc for doc in wiring if doc["kind"] == kind and doc["metadata"]["name"].endswith("-file"))
                             for kind in ("GitRepository", "Kustomization"))
    assert source["spec"]["ignore"].split()[-1] == "!/model/app.yaml"
    assert kustomization["spec"].get("nameSuffix", "none") == ("-big" if entry == "model-big" else "none")
    (tmp_path / "model").mkdir()
    (tmp_path / "model" / "app.yaml").write_text(yaml.safe_dump(
        {"apiVersion": "hosting.jarvis.io/v1", "kind": "App", "metadata": {"name": "model"}, "spec": {"volumes": []}}), encoding="utf-8")
    docs, error = flux_build.build(tmp_path, kustomization, {})
    assert error is None and [(doc["kind"], doc["metadata"]["namespace"], doc["metadata"]["name"]) for doc in docs] == [("App", f"app-{entry}", entry)]


def test_a_chart_copys_release_keeps_its_folders_name() -> None:
    """A chart copy's Helm release takes the copy's name, so its objects' names would no longer match its file's services."""
    data = {"wiki-two": {"app": "wiki", "version": "v0.1.0"}}
    chart = {"url": "oci://example.invalid/wiki", "version": "1.0.0"}
    files = _render.render("env-00", data, {**_RANGES, "dns_suffix": "env-00.example"}, {"repository": "https://example.invalid/apps"},
                         {"wiki-two": {"chart": chart, "volumes": []}}, {}, _resolver())
    release = next(doc for doc in yaml.safe_load_all(files[_render.GENERATED_REL]) if doc["kind"] == "HelmRelease")
    assert (release["metadata"]["name"], release["spec"]["releaseName"], release["spec"]["targetNamespace"]) == ("app-wiki-two", "wiki", "app-wiki-two")


def test_render_pins_each_source_to_the_commit_its_tag_names(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An app's sources follow its tag, or a commit other than the one its tag names when render reads it, so a moved tag reaches the cluster unrendered."""
    instance = _tree(tmp_path)
    apps = sample.apps_repo(tmp_path / "apps")
    git = ["git", "-C", str(apps), "-c", "user.email=t@example.invalid", "-c", "user.name=t"]
    tagged = subprocess.run([*git, "rev-parse", "hello-web/v0.4.0^{commit}"], check=True, capture_output=True, text=True).stdout.strip()
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "after the tag"], check=True, capture_output=True)
    monkeypatch.setenv("APPS_REPO", str(apps))
    env_dir = instance / "envs" / "env-00"
    path = env_dir / _apps.APPS_VALUES
    values = yaml.safe_load(path.read_text(encoding="utf-8"))
    values["apps"]["hello-web-two"] = {**values["apps"]["hello-web"], "app": "hello-web"}
    path.write_text(yaml.safe_dump(values, sort_keys=False), encoding="utf-8")
    files = _render.rendered(env_dir, env_schema.read_cluster_vars(env_dir)).files
    wirings = {doc["metadata"]["name"]: doc for doc in yaml.safe_load_all(files[_render.GENERATED_REL]) if doc["kind"] == "Kustomization"}
    assert {name: wirings[f"app-{name}-wiring"]["spec"]["postBuild"]["substitute"]["app_commit"] for name in ("hello-web", "hello-web-two")} == {
        "hello-web": tagged, "hello-web-two": tagged}


_DIGEST = "sha256:" + "a" * 64


def test_render_writes_a_charts_digest_its_variables_and_an_apps_own_secrets() -> None:
    """A chart's source loses its digest, its values keep an app's variable or lose a literal one, an app's own sealed Secret isn't in its wiring alone, or a wiring with none decrypts."""
    chart = {"url": "oci://example.invalid/web", "version": "1.0.0", "digest": _DIGEST,
             "values": {"db": "${need_db}", "host": "${app_host}", "literal": "$${HOME}", "unset": "${need_nas:=none}"}}
    data = {"web": {"version": "v0.1.0", "grants": ["provide db db:sql"], "values": {"env": "${app_host}"}}, "db": {"version": "v0.1.0"}}
    files = _render.render("env-00", data, _RANGES, {"repository": "https://example.invalid/apps"}, {"web": {**_WEB, "chart": chart}, "db": _DB},
                         {}, _resolver(), {"web": "c1", "db": "c2"}, {"web": ["web-keys.sops.yaml"], "db": []})
    docs = {(doc["kind"], doc["metadata"]["name"]): doc for doc in yaml.safe_load_all(files[_render.GENERATED_REL])}
    assert docs[("OCIRepository", "app-web")]["spec"]["ref"] == {"tag": "1.0.0", "digest": _DIGEST}
    assert yaml.safe_load(docs[("ConfigMap", "app-web-values")]["data"]["values.yaml"]) == {
        "db": "db.app-db.svc.cluster.local:5432", "host": "web.apps.lab.example", "literal": "${HOME}", "unset": "none"}
    assert docs[("HelmRelease", "app-web")]["spec"]["values"] == {"env": "web.apps.lab.example"}
    assert [(name, docs[("Kustomization", f"app-{name}-wiring")]["spec"].get("decryption")) for name in ("web", "db")] == [
        ("web", {"provider": "sops", "secretRef": {"name": "sops-age"}}), ("db", None)]
    listing = yaml.safe_load(files["apps/web/kustomization.yaml"])["resources"]
    assert listing[-1] == "../../../secrets/app-web/web-keys.sops.yaml"
    assert not any(item.endswith(".sops.yaml") for item in yaml.safe_load(files["apps/db/kustomization.yaml"])["resources"])


def test_an_apps_own_sealed_secrets_are_its_wirings_but_for_its_backup_credential(tmp_path: Path) -> None:
    """Render lists an app's backup credential in its wiring (backups register it), leaves its other sealed files out, or reads a copy's from its folder's."""
    env_dir = _tree(tmp_path) / "envs" / "env-00"
    (env_dir / "secrets" / "app-notes" / "notes-keys.sops.yaml").write_text("kind: Secret\n", encoding="utf-8")
    assert (env_dir / "secrets" / "app-notes" / "backups-restic-app-notes.sops.yaml").is_file()
    # A copy's are under its own name, as its backup credential is.
    (env_dir / "secrets" / "app-notes-two").mkdir()
    for name in ("backups-restic-app-notes-two.sops.yaml", "two-keys.sops.yaml"):
        (env_dir / "secrets" / "app-notes-two" / name).write_text("kind: Secret\n", encoding="utf-8")
    path = env_dir / _apps.APPS_VALUES
    values = yaml.safe_load(path.read_text(encoding="utf-8"))
    values["apps"]["notes-two"] = {**values["apps"]["notes"], "app": "notes"}
    path.write_text(yaml.safe_dump(values, sort_keys=False), encoding="utf-8")
    files = _render.rendered(env_dir, env_schema.read_cluster_vars(env_dir)).files
    assert {app: [item for item in yaml.safe_load(files[f"apps/{app}/kustomization.yaml"])["resources"] if item.endswith(".sops.yaml")]
            for app in ("notes", "notes-two")} == {"notes": ["../../../secrets/app-notes/notes-keys.sops.yaml"],
                                                   "notes-two": ["../../../secrets/app-notes-two/two-keys.sops.yaml"]}


_TEMPLATE = {"apiVersion": "resource.k8s.io/v1", "kind": "ResourceClaimTemplate",
             "metadata": {"name": "env-gpu", "namespace": "app-model", "annotations": {"kustomize.toolkit.fluxcd.io/force": "Enabled"}},
             "spec": {"spec": {"devices": {"requests": [{"name": "gpu", "exactly": {"deviceClassName": "gpu.nvidia.com", "selectors": [
                 {"cel": {"expression": "device.capacity['gpu.nvidia.com'].memory.compareTo(quantity('16G')) >= 0"}}]}}]}}}}  # fmt: skip


@pytest.mark.parametrize(
    ("entry", "spec", "cap", "floor"),
    [
        pytest.param({}, {}, ("500m", "512Mi"), None, id="default"),
        pytest.param({}, {"resources": {"cpu": "250m", "memory": "1Gi"}}, ("250m", "1Gi"), None, id="the-files-ask"),
        pytest.param({"resources": {"cpu": "6", "memory": "12Gi"}}, {"resources": {"cpu": "1"}}, ("6", "12Gi"), None, id="the-entrys"),
        pytest.param({"grants": ["gpu 16G node3"]}, {"gpu": {"memory": "8G"}}, ("500m", "512Mi"), "16G", id="the-grants-floor"),
        pytest.param({"grants": ["gpu node1"]}, {"gpu": {"memory": "8G"}}, ("500m", "512Mi"), "8G", id="the-files-floor"),
        pytest.param({"grants": ["gpu"]}, {"gpu": {}}, ("500m", "512Mi"), "", id="any-card"),
        pytest.param({"grants": ["gpu"]}, {}, ("500m", "512Mi"), None, id="no-ask"),
    ],
)  # fmt: skip
def test_render_sizes_each_app_and_its_gpu(entry: dict, spec: dict, cap: tuple[str, str], floor: str | None) -> None:
    """An app's quota isn't its entry's, else its file's, else core's default; or its claim template's floor isn't its grant's, else its file's."""
    data = {"model": {"version": "v0.1.0", **entry}}
    quota, *template = _render.resources_documents(data, "model", spec)
    cpu, memory = cap
    assert quota == {"apiVersion": "v1", "kind": "ResourceQuota", "metadata": {"name": "env-quota", "namespace": "app-model"}, "spec": {
        "hard": {"limits.memory": memory, "requests.cpu": cpu, "requests.memory": memory},
        "scopeSelector": {"matchExpressions": [{"scopeName": "PriorityClass", "operator": "In", "values": ["hosted-app"]}]}}}
    expected = copy.deepcopy(_TEMPLATE)
    selector = expected["spec"]["spec"]["devices"]["requests"][0]["exactly"]
    selector["selectors"][0]["cel"]["expression"] = selector["selectors"][0]["cel"]["expression"].replace("16G", floor or "")
    if floor == "":
        selector.pop("selectors")
    assert template == ([] if floor is None else [expected])


@pytest.mark.parametrize(
    ("entry", "asked", "errors", "warnings"),
    [
        pytest.param({}, {"cpu": "500m", "memory": "512Mi"}, [], [], id="at-the-default"),
        pytest.param({}, {"cpu": "2", "memory": "512Mi"}, ["its file asks for cpu 2, above core's default 500m and 512Mi: add resources:"
                                                           " {cpu: '2', memory: '512Mi'} to its entry"], [], id="above-the-default"),
        pytest.param({"resources": {"cpu": "2", "memory": "4Gi"}}, {"cpu": "2", "memory": "8Gi"}, [],
                     ["resources give it memory 4Gi, below its file's ask of 8Gi"], id="below-the-ask"),
        pytest.param({"resources": {"cpu": "100m", "memory": "64Mi"}}, {}, [], ["resources give it cpu 100m and memory 64Mi, below its"
                                                                                  " file's ask of 500m and 512Mi"], id="below-the-default-asking-nothing"),
    ],
)  # fmt: skip
def test_an_app_asking_above_the_default_needs_its_entrys_resources(entry: dict, asked: dict, errors: list[str], warnings: list[str]) -> None:
    """An app asking above core's default passes with no entry resources, or an entry below the app's ask goes unwarned."""
    data = {"model": {"version": "v0.1.0", **entry}}
    assert _apps.size_problems(data, "model", {"resources": asked} if asked else {}) == (errors, warnings)


@pytest.mark.parametrize(
    ("grant", "ask", "errors", "warnings"),
    [
        pytest.param("gpu 16G node3", {"memory": "8G"}, [], [], id="fits"),
        pytest.param("gpu 8G", {"memory": "16G"}, ["grants: gpu 8G: below the app's own floor, 16G; grant gpu 16G or more"], [], id="floor-below"),
        pytest.param("gpu node9", {}, ["grants: gpu node9: no node node9 in the inventory; name a host in inventory/hosts.yml"], [], id="node-not-in-inventory"),
        pytest.param("gpu node1", {}, [], ["grants: gpu node1: node node1 has no gpu role, so NVIDIA's driver isn't there; add gpu to its node_roles"], id="node-not-gpu"),
    ],
)  # fmt: skip
def test_a_gpu_grant_holds_its_floor_and_node_to_the_app_and_inventory(grant: str, ask: dict, errors: list[str], warnings: list[str]) -> None:
    """A floor below the app's own, or a node the inventory lacks, passes; a node without the gpu role goes unwarned."""
    nodes = {"node1": ["workers"], "node3": ["gpu"]}
    assert _problems._gpu_problems({"gpu": ask}, [grant], nodes) == (errors, warnings)


def test_each_wiring_applies_the_apps_own_folder() -> None:
    """An app's wiring under flux/apps/ applies the wrong folder, or leaves out what the env opens for it."""
    flux = sample_root("app-hosting") / "envs" / "env-00" / "flux"
    wirings = {doc["metadata"]["name"]: doc["spec"]["path"] for doc in env_tree(flux.parents[2], "envs/env-00/flux").env_docs
               if doc["kind"] == "Kustomization" and doc["metadata"]["name"].startswith("app-")}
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


@pytest.mark.parametrize(("grants", "devices"), [pytest.param(["gpu"], "1", id="granted"), pytest.param(["internet"], "0", id="not-granted")])
def test_the_gpu_grant_is_one_claim_in_the_namespaces_quota(grants: list[str], devices: str) -> None:
    """An app without the grant gpu may hold a claim of NVIDIA's class, or one with it more than one."""
    substitutes = _apps.substitutes({"model": {"version": "v0.1.0", "grants": grants}}, "model", {"repository": "https://example.invalid/o/apps"})
    [quota] = flux_envsubst(yaml_docs(REPO_ROOT / "core/feature/app-hosting/app/gpu-quota.yaml"), substitutes)
    assert (quota["metadata"], quota["spec"]) == (
        {"name": "app-gpu", "namespace": "app-model"}, {"hard": {"gpu.nvidia.com.deviceclass.resource.k8s.io/devices": devices}})


def test_no_service_in_an_apps_namespace_takes_a_node_port() -> None:
    """A Service in an app's namespace may take a node port, or the quota that refuses it counts only pods (a scoped one can't hold it)."""
    [quota] = [doc for doc in yaml_docs(REPO_ROOT / "core/feature/app-hosting/app/baseline.yaml") if doc["kind"] == "ResourceQuota"]
    assert quota["spec"] == {"hard": {"services.nodeports": "0"}}


def test_no_role_core_defines_updates_a_namespace() -> None:
    """A role core defines lets its holder update a Namespace, where an app's grants live, mint a service account's token or grant itself more, or a binding names a role core doesn't define but flux-platform's own."""
    tree = env_tree(sample_root(*sample.ALL_FEATURES), "envs/env-00/flux")
    docs = tree.env_docs + [doc for path in tree.paths for doc in path.docs]
    roles = {(doc["kind"], doc["metadata"]["name"]): doc for doc in docs if doc["kind"] in ("ClusterRole", "Role")}

    def reaches(rule: dict, groups: set[str], kinds: set[str], verbs: set[str]) -> bool:
        return bool({"*", *groups} & set(rule.get("apiGroups") or []) and {"*", *kinds} & set(rule.get("resources") or [])
                    and {"*", *verbs} & set(rule.get("verbs") or []))

    rbac = {"roles", "rolebindings", "clusterroles", "clusterrolebindings"}
    # An update of a subresource writes its object's metadata too, where the grants are.
    granting = [key for key, role in roles.items() if role.get("aggregationRule") or any(
        reaches(rule, {""}, {"namespaces", "namespaces/status", "namespaces/finalize", "*/status", "*/finalize"}, {"update", "patch"})
        or reaches(rule, {""}, {"serviceaccounts/token"}, {"create"})
        or reaches(rule, {"rbac.authorization.k8s.io"}, rbac, {"create", "update", "patch", "escalate", "bind"})
        or reaches(rule, {"", "authentication.k8s.io"}, {"users", "groups", "serviceaccounts", "userextras"}, {"impersonate"})
        for rule in role.get("rules") or [])]
    bound = {(doc["roleRef"]["kind"], doc["roleRef"]["name"], doc["metadata"]["name"])
             for doc in docs if doc["kind"] in ("ClusterRoleBinding", "RoleBinding")}  # fmt: skip
    assert (sorted(roles), granting, {key for key in bound if key[:2] not in roles}) == (
        [("ClusterRole", "app-grant-revoke"), ("ClusterRole", "app-grant-revoke-namespaces"), ("ClusterRole", "jarvis-cluster-read"),
         ("ClusterRole", "kyverno:app-derive"), ("ClusterRole", "kyverno:backup-generate"), ("Role", "app"),
         ("Role", "jarvis-cluster-read-coredns")], [], {("ClusterRole", "cluster-admin", "flux-platform")})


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
    ("MutatingPolicy", "app-gpu"),
    ("PriorityClass", "hosted-app"),
    ("Certificate", "wildcard-apps"),
    ("Namespace", "platform-app-hosting"),
    ("ServiceAccount", "app-grant-revoke"),
    ("ClusterRole", "app-grant-revoke"),
    ("ClusterRole", "app-grant-revoke-namespaces"),
    ("ClusterRoleBinding", "app-grant-revoke-namespaces"),
    ("ConfigMap", "app-grant-revoke"),
    ("CronJob", "app-grant-revoke"),
    ("ValidatingAdmissionPolicy", "app-grant-revoke"),
    ("ValidatingAdmissionPolicyBinding", "app-grant-revoke"),
    ("MutatingPolicy", "app-network-hold"),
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
    """App-hosting objects or the apps door render without the switch."""
    off = render_platform(tmp_path, hosting=False)
    assert not _APP_PIECES & set(off)
    assert [listener["name"] for listener in off[("Gateway", "jarvis")]["spec"]["listeners"]] == ["core", "http"]


def test_app_hosting_on_renders_all_of_it(tmp_path: Path) -> None:
    """The switch leaves out an app-hosting object, changes the platform beyond its patches, or lets hosted-app preempt or outrank another class."""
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
    """An env that lists apps turns app hosting on; the list is not silently ignored."""
    instance = _tree(tmp_path)
    env_dir = instance / "envs" / "env-00"
    cluster_vars = env_schema.read_cluster_vars(env_dir)
    assert env_schema.feature_problems(env_dir, cluster_vars) == []
    _edit(env_dir / _switches.SWITCHES_FILE, "  - app-hosting\n", "")
    assert env_schema.feature_problems(env_dir, cluster_vars) == [
        "envs/env-00/values/apps.yaml: apps lists hello-web, notes, lan-demo, but app-hosting is off; list app-hosting under"
        " features in values/switches.yaml, or empty apps"]


_HTTPS = _values.schema(_features.folder("app-hosting") / _features.SETTINGS_SCHEMA)["properties"]["repository"]
_NONE_NAMED = "envs/env-00/values/apps.yaml: (top level): 'repository' is a required property"
_SSH = f"envs/env-00/values/apps.yaml: repository: {no_match('ssh://git@example.invalid/o/apps', _HTTPS)}"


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
    """An env that lists an app passes without an https apps repository, or the checkout fetches before refusing."""
    from jarvis.features.app_hosting import checkout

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
    """A LAN range outside RFC 1918 or overlapping the cluster's lets a LAN grant open the internet or the cluster."""
    instance = _tree(tmp_path)
    env_dir = instance / "envs" / "env-00"
    cluster_vars = env_schema.read_cluster_vars(env_dir)
    (env_dir / _apps.APPS_VALUES).write_text(yaml.safe_dump({"lan_cidrs": lan_cidrs}), encoding="utf-8")
    assert _problems.apps_problems(env_dir, cluster_vars) == [f"envs/env-00/values/apps.yaml: {problem}"]


def test_each_app_is_checked_at_its_pinned_tag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A core pin move past a listed app's tag passes though core's release refuses that app."""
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
    """Two apps make one web name, as notes' admin entry and an app notes-admin would."""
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


def test_validate_checks_each_copy_as_its_folders_app_with_its_size_and_gpu_node(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                                  capsys: pytest.CaptureFixture) -> None:
    """A copy fails as its own folder's App, or its entry's size, floor and node go unchecked against the file and inventory."""
    instance = _tree(tmp_path)
    env_dir = instance / "envs" / "env-00"
    apps = sample.apps_repo(tmp_path / "apps")
    sample.tag_apps(apps, {"gpu-demo": "v0.3.1"})
    monkeypatch.setenv("APPS_REPO", str(apps))
    path = env_dir / _apps.APPS_VALUES
    values = yaml.safe_load(path.read_text(encoding="utf-8"))
    values["apps"] |= {"notes-two": {"app": "notes", "version": "v0.4.0", "backups": False, "resources": {"cpu": "100m", "memory": "64Mi"}},
                       "gpu-demo-big": {"app": "gpu-demo", "version": "v0.3.1", "grants": ["gpu wk-2"]},
                       "gpu-demo-small": {"app": "gpu-demo", "version": "v0.3.1", "grants": ["gpu 8G wk-9"]}}
    path.write_text(yaml.safe_dump(values, sort_keys=False), encoding="utf-8")
    cluster_vars = env_schema.read_cluster_vars(env_dir)
    runtime.warn.cache_clear()
    capsys.readouterr()
    where = "envs/env-00/values/apps.yaml"
    assert _problems.apps_problems(env_dir, cluster_vars) == [
        f"{where}: gpu-demo-small v0.3.1: grants: gpu 8G: below the app's own floor, 16G; grant gpu 16G or more",
        f"{where}: gpu-demo-small v0.3.1: grants: gpu wk-9: no node wk-9 in the inventory; name a host in inventory/hosts.yml"]
    assert capsys.readouterr().err == (
        f"WARN apps: {where}: notes-two v0.4.0: resources give it cpu 100m and memory 64Mi, below its file's ask of 500m and 512Mi\n"
        f"WARN apps: {where}: gpu-demo-big v0.3.1: grants: gpu wk-2: node wk-2 has no gpu role, so NVIDIA's driver isn't there;"
        " add gpu to its node_roles\n")


def test_an_app_with_backups_on_needs_its_credential(tmp_path: Path) -> None:
    """An app with backups on and a backup: true volume passes without its sealed credential, or one with backups off needs one."""
    instance = _tree(tmp_path)
    values = instance / "envs" / "env-00" / _apps.APPS_VALUES
    assert _schema_errors(instance) == []
    (instance / "envs" / "env-00" / "secrets" / "app-notes" / "backups-restic-app-notes.sops.yaml").unlink()
    assert any("notes: backups are on" in error for error in _schema_errors(instance))
    _edit(values, "  notes:\n    version: v0.4.0\n", "  notes:\n    version: v0.4.0\n    backups: false\n")
    assert _schema_errors(instance) == []


_ASKS_ROOT = ("notes/app.yaml", "  volumes:", "  risky: {root: true}\n  volumes:")
_NO_DEFAULT = ("hello-web/deploy/hello-web.yaml", "${need_files:=files.invalid}", "${need_files}")


@pytest.mark.parametrize(
    ("app", "grants", "edit", "errors", "warned"),
    [
        pytest.param("hello-web", [], None, [], "WARN apps: envs/env-00/values/apps.yaml: hello-web v0.3.1: asks for the internet"
                     " (egress.internet), which stays closed until the env grants internet\nWARN apps: envs/env-00/values/apps.yaml:"
                     " hello-web v0.3.1: needs files, which nobody provides: grant provide files <app>:<named port>, or provide files"
                     " <cidr> <port>/<TCP|UDP>\n", id="internet-and-need-closed"),
        pytest.param("hello-web", ["internet"], _NO_DEFAULT, ["envs/env-00/values/apps.yaml: hello-web v0.3.1: hello-web/deploy: flux build"
                     " app-hello-web failed: ✗ var substitution failed for 'hello-web': envsubst error: variable substitution failed:"
                     ' variable not set (strict mode): "need_files"'], "", id="need-read-with-no-default"),
        pytest.param("notes", ["internet"], None, ["envs/env-00/values/apps.yaml: notes v0.3.1: grants: internet: the app's file does"
                     " not ask for it; remove the grant"], "", id="grant-without-ask"),
        pytest.param("notes", [], _ASKS_ROOT, ["envs/env-00/values/apps.yaml: notes v0.3.1: asks for risky.root, which the env"
                     " does not grant: add grant root, or pin a version that does not ask for it"], "", id="risky-ask-ungranted"),
        pytest.param("notes", ["root"], _ASKS_ROOT, [], "", id="risky-ask-granted"),
        pytest.param("notes", ["lan-port http 443"], None, ["envs/env-00/values/apps.yaml: notes: grants: lan-port http 443: 443/TCP is"
                     " core's web door's; give the port another number"], "", id="lan-port-at-a-reserved-number"),
    ],
)  # fmt: skip
def test_a_new_tag_is_held_to_the_envs_grants(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture, app: str,
                                              grants: list[str], edit: tuple[str, str, str] | None, errors: list[str], warned: str) -> None:
    """validate fails a pinned tag the env's grants don't fit, and only warns, once, for an ask left closed."""
    instance = _tree(tmp_path)
    env_dir = instance / "envs" / "env-00"
    apps = sample.apps_repo(tmp_path / "apps")
    if edit:
        _edit(apps / edit[0], *edit[1:])
    sample.tag_apps(apps, {app: "v0.3.1"})
    monkeypatch.setenv("APPS_REPO", str(apps))
    path = env_dir / _apps.APPS_VALUES
    values = yaml.safe_load(path.read_text(encoding="utf-8"))
    values["apps"][app] = {"version": "v0.3.1", **({"grants": grants} if grants else {})}
    path.write_text(yaml.safe_dump(values, sort_keys=False), encoding="utf-8")
    cluster_vars = env_schema.read_cluster_vars(env_dir)
    runtime.warn.cache_clear()
    capsys.readouterr()
    assert _problems.apps_problems(env_dir, cluster_vars) == errors
    assert _problems.apps_problems(env_dir, cluster_vars) == errors
    assert capsys.readouterr().err == warned
