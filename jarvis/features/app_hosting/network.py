"""What the env's grants open for each app: named ports resolved to their Services, and the policies and LoadBalancers made from them."""

from __future__ import annotations

import ipaddress
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from jarvis.features.app_hosting.values import (
    PRIVATE_RANGES,
    app_names,
    from_lan,
    grants_for,
    lan_networks,
    needs,
    ports,
    provide_source,
)

# Where render writes what a named port's Service it copied from, for verify to compare with the live one.
COPIED_FROM = "hosting.jarvis.io/copied-from"
# Never the internet: private, shared and link-local ranges, and the env's own (added per env).
_NOT_INTERNET = (*PRIVATE_RANGES, "100.64.0.0/10", "169.254.0.0/16")
# Ports no lan-port grant takes: an app's LAN port shares each edge node's address with core's doors and what k3s opens
# there with core's config (infra/ansible/roles/k3s/templates). 53 is the node's stub resolver's, App DNS on or off:
# ServiceLB's hostPort would capture the node's own lookups at 127.0.0.53.
RESERVED_PORTS = {
    "53/TCP": "the edge nodes' stub resolver", "53/UDP": "the edge nodes' stub resolver",
    "80/TCP": "core's web door", "443/TCP": "core's web door",
    "22/TCP": "SSH", "6443/TCP": "the Kubernetes API", "10250/TCP": "the kubelet",
    "2379/TCP": "etcd", "2380/TCP": "etcd", "8472/UDP": "flannel's VXLAN",
}


@dataclass(frozen=True)
class Port:
    """A named port at its Service, as its provider's objects hold it: render copies its selector and targetPort."""

    namespace: str
    service: str
    port: int
    protocol: str
    selector: dict[str, str]
    target: int | str

    def origin(self) -> str:
        return f"{self.namespace}/{self.service}:{self.port}/{self.protocol}"


def service_port(objects: list[dict[str, Any]], namespace: str | None, service: str, port: int, protocol: str) -> Port | str:
    """The Service and port among objects (in namespace, when given), or what is wrong with them."""
    for doc in objects:
        meta = doc.get("metadata") or {}
        if doc.get("kind") != "Service" or meta.get("name") != service or (namespace and meta.get("namespace", namespace) != namespace):
            continue
        spec = doc.get("spec") or {}
        if not spec.get("selector"):
            return f"Service {service} has no selector"
        entry = next((item for item in spec.get("ports") or [] if item.get("port") == port and item.get("protocol", "TCP") == protocol), None)
        if entry is None:
            return f"Service {service} has no port {port}/{protocol}"
        return Port(str(meta.get("namespace") or namespace), service, port, protocol, dict(spec["selector"]), entry.get("targetPort", port))
    return f"no Service {service}"


@dataclass
class Providers:
    """The one resolver of <provider>:<named port>, for a listed app and a listed feature alike."""

    specs: dict[str, dict[str, Any]]
    app_objects: Callable[[str], list[dict[str, Any]]]
    provides: dict[str, dict[str, dict[str, Any]]]
    feature_objects: Callable[[str], list[dict[str, Any]]]

    def port(self, provider: str, name: str) -> Port | str:
        if provider in self.specs and provider in self.provides:
            return f"{provider} is both a listed app and a listed feature"
        if provider in self.specs:
            entry = ports(self.specs[provider]).get(name)
            if entry is None:
                return f"app {provider} has no named port {name}"
            return service_port(self.app_objects(provider), f"app-{provider}", entry["service"], entry["port"], entry["protocol"])
        if provider in self.provides:
            entry = self.provides[provider].get(name)
            if entry is None:
                return f"feature {provider} provides no named port {name}"
            return service_port(self.feature_objects(provider), None, entry["service"], entry["port"], entry["protocol"])
        return f"{provider} is no listed app or feature"

    def address(self, provider: str, name: str) -> str | None:
        """Where a deploy/ app reaches the named port: its Service's own name and port. An app's needs no build."""
        entry = ports(self.specs[provider]).get(name) if provider in self.specs and provider not in self.provides else None
        if entry and entry.get("service") and entry.get("port"):
            return f"{entry['service']}.app-{provider}.svc.cluster.local:{entry['port']}"
        port = self.port(provider, name)
        return f"{port.service}.{port.namespace}.svc.cluster.local:{port.port}" if isinstance(port, Port) else None


def var(kind: str, name: str) -> str:
    """The variable a deploy/ app reads for one of its needs (kind need) or named ports (lan_port)."""
    return f"{kind}_{name.replace('-', '_')}"


def variables(grants: list[str], providers: Providers) -> dict[str, str]:
    """What a deploy/ app reads from its network ConfigMap: each need's address, each LAN port's number."""
    found: dict[str, str] = {}
    for grant in grants:
        kind, _, value = grant.partition(" ")
        if kind == "provide":
            need, source, port = provide_source(value)
            if from_lan(value):
                # A range is no address to call.
                host, _, length = source.partition("/")
                address = f"{host}:{port.partition('/')[0]}" if length == "32" else None
            else:
                address = providers.address(source, port)
            if address:
                found.setdefault(var("need", need), address)
        elif kind == "lan-port":
            name, number = value.split(" ")
            found[var("lan_port", name)] = number
    return dict(sorted(found.items()))


@dataclass
class Openings:
    """What the env opens for one app that needs another's Service or the LAN's addresses."""

    lan: list[tuple[str, int, Port]]
    needs: list[tuple[str, str, Port]]
    lan_needs: dict[str, list[dict[str, Any]]]


def resolve(data: dict[str, Any], specs: dict[str, dict[str, Any]], providers: Providers) -> tuple[dict[str, Openings], list[str]]:
    """Each app's lan-port and provide lines resolved to the Services they open, and what is wrong with them."""
    found, errors, held = {}, [], {}
    for app in app_names(data):
        spec, opened = specs[app], Openings([], [], {})
        for grant in grants_for(data, app):
            kind, _, value = grant.partition(" ")
            where = f"{app}: grants: {grant}"
            if kind == "lan-port" and (entry := ports(spec).get(value.split(" ")[0])):
                name, number = value.split(" ")
                key, port = f"{number}/{entry['protocol']}", providers.port(app, name)
                if isinstance(port, str):
                    errors.append(f"{where}: {port} in the app's objects at its tag")
                elif any(doc.get("kind") == "Service" and (doc.get("metadata") or {}).get("name") == f"lan-{name}"
                         for doc in providers.app_objects(app)):
                    errors.append(f"{where}: the app's objects at its tag hold a Service lan-{name}, the name core gives this"
                                  " port's LoadBalancer; rename the app's Service")
                elif key in RESERVED_PORTS:
                    errors.append(f"{where}: {key} is {RESERVED_PORTS[key]}'s; give the port another number")
                elif key in held:
                    errors.append(f"{where}: app {held[key]} already holds {key}; give one of them another number")
                else:
                    held[key] = app
                    opened.lan.append((name, int(number), port))
            elif kind == "provide" and value.split(" ")[0] in needs(spec):
                need, source, rest = provide_source(value)
                if from_lan(value):
                    number, _, protocol = rest.partition("/")
                    opened.lan_needs.setdefault(need, []).append(
                        {"to": [{"ipBlock": {"cidr": source}}], "ports": [{"port": int(number), "protocol": protocol}]})
                elif isinstance(port := providers.port(source, rest), str):
                    errors.append(f"{where}: {port}")
                else:
                    opened.needs.append((need, source, port))
        found[app] = opened
    return found, errors


def _policy(namespace: str, name: str, spec: dict[str, Any], origin: str | None = None) -> dict[str, Any]:
    meta = {"name": name, "namespace": namespace, **({"annotations": {COPIED_FROM: origin}} if origin else {})}
    return {"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy", "metadata": meta, "spec": spec}


def _egress_allow(app: str, name: str, rules: list[dict[str, Any]], origin: str | None = None) -> dict[str, Any]:
    return _policy(f"app-{app}", name, {"podSelector": {}, "policyTypes": ["Egress"], "egress": rules}, origin)


def _pods(port: Port) -> dict[str, Any]:
    return {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": port.namespace}},
            "podSelector": {"matchLabels": port.selector}}  # fmt: skip


def _lan_port(app: str, name: str, number: int, port: Port, dns_suffix: str) -> list[dict[str, Any]]:
    """The named port on the LAN at the env's number: core's LoadBalancer, and the allow to its pods."""
    meta = {"name": f"lan-{name}", "namespace": f"app-{app}"}
    service = {"apiVersion": "v1", "kind": "Service",
               "metadata": {**meta, "annotations": {"coredns.io/hostname": f"{app}.apps.{dns_suffix}", COPIED_FROM: port.origin()}},
               "spec": {"type": "LoadBalancer", "allocateLoadBalancerNodePorts": False, "selector": port.selector,
                        "ports": [{"name": name, "port": number, "targetPort": port.target, "protocol": port.protocol}]}}  # fmt: skip
    # From any address: ServiceLB's paths rewrite the source (to its own pod's, or a node's on kube-proxy's).
    allow = _policy(f"app-{app}", f"lan-{name}", {"podSelector": {"matchLabels": port.selector}, "policyTypes": ["Ingress"], "ingress": [
        {"from": [{"ipBlock": {"cidr": "0.0.0.0/0"}}], "ports": [{"port": port.target, "protocol": port.protocol}]}]}, port.origin())
    return [service, allow]


def network_documents(app: str, grants: list[str], cluster_vars: dict[str, Any], settings: dict[str, Any],
                      backups_allow: dict[str, Any] | None, opened: Openings) -> list[dict[str, Any]]:
    """What the app's grants open in its namespace, then backups_allow if given."""
    lan = lan_networks(settings)
    cluster = [str(ipaddress.ip_network(str(cluster_vars[key]), strict=True)) for key in ("pod_cidr", "service_cidr")]
    docs = []
    if "internet" in grants:
        docs.append(_egress_allow(app, "env-internet", [{"to": [{"ipBlock": {"cidr": "0.0.0.0/0", "except": [*_NOT_INTERNET, *cluster, *lan]}}]}]))
    # An egress rule with no peers opens every address, so the whole LAN opens only with ranges to name.
    if "lan-all" in grants and lan:
        docs.append(_egress_allow(app, "env-lan-all", [{"to": [{"ipBlock": {"cidr": cidr}} for cidr in lan]}]))
    allows = {need: _egress_allow(app, f"env-need-{need}", sorted(rules, key=str)) for need, rules in opened.lan_needs.items()}
    allows.update({need: _egress_allow(app, f"env-need-{need}", [{"to": [_pods(port)], "ports": [{"port": port.target, "protocol": port.protocol}]}],
                                       port.origin()) for need, _provider, port in opened.needs})  # fmt: skip
    docs += [doc for _need, doc in sorted(allows.items())]
    for name, number, port in opened.lan:
        docs += _lan_port(app, name, number, port, str(cluster_vars["dns_suffix"]))
    return [*docs, *([backups_allow] if backups_allow else [])]


def caller_allow(caller: str, need: str, port: Port) -> dict[str, Any]:
    """The provider's side of one provide line: the caller's namespace in, to the named port's pods on its targetPort."""
    return _policy(port.namespace, f"env-from-{caller}-{need}", {
        "podSelector": {"matchLabels": port.selector}, "policyTypes": ["Ingress"],
        "ingress": [{"from": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": f"app-{caller}"}}}],
                     "ports": [{"port": port.target, "protocol": port.protocol}]}]}, port.origin())  # fmt: skip


def network_config(app: str, values: dict[str, str]) -> dict[str, Any]:
    return {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": f"app-{app}-network", "namespace": "flux-system"}, "data": values}
