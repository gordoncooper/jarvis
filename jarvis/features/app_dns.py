"""App DNS's Python, which core reaches through its row: its address, its standing check and its probe (core/feature/app-dns/CONTRACT.md)."""

from __future__ import annotations

import socket
from collections.abc import Callable
from pathlib import Path
from typing import Any

from jarvis.env.runtime import Kubectl, json_object, reason
from jarvis.features import Rendered, service_range
from jarvis.verify import platform, smoke
from jarvis.verify.common import Check, CheckError, CheckWarning, Context, items

APP_DNS_NAMESPACE = "platform-app-dns"
# App DNS's address: service_cidr's 53rd, inside the band Kubernetes keeps for static ClusterIPs
# (its first 16 to 256 addresses, a sixteenth of the range), which it fills dynamically last.
_APP_DNS_HOST = 53
_STATIC_BAND_PREFIX = 22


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


def app_dns_addresses(kubectl: Kubectl) -> list[str]:
    """Where App DNS answers on port 53."""
    listed = items(kubectl(["get", "services", "-n", APP_DNS_NAMESPACE, "-o", "json"]), f"list {APP_DNS_NAMESPACE} services")
    balancer = next((item for item in listed if (item.get("spec") or {}).get("type") == "LoadBalancer"), {})
    return platform.published(balancer, f"App DNS's Service in {APP_DNS_NAMESPACE}")


def _answers(server: str, name: str) -> list[str] | None:
    """The A records server gives for name, empty when it answers with none (yet); None when nothing answers."""
    import dns.exception
    import dns.resolver

    resolver = dns.resolver.Resolver(configure=False)
    resolver.nameservers = [server]
    resolver.lifetime = 5
    try:
        return sorted(record.address for record in resolver.resolve(name, "A"))
    except dns.exception.Timeout:
        return None
    except dns.resolver.NoNameservers as exc:
        # Raised for an answer such as SERVFAIL, and with no route to server: only an answer carries a response.
        return [] if any(response is not None for *_, response in exc.kwargs["errors"]) else None
    except dns.exception.DNSException:
        return []


# Kept as a module name so the tests can replace it.
resolve: Callable[[str, str], list[str] | None] = _answers


def _addresses(host: str) -> set[str]:
    """What this controller's own resolver gives for host; empty when it gives nothing."""
    try:
        return {str(info[4][0]) for info in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)}
    except socket.gaierror:
        return set()


def check_app_dns_names(kubectl: Kubectl, dns_suffix: str) -> str | None:
    """App DNS answers testapp with Traefik's addresses at every edge address; no answer at any warns, and a note says when this machine's own DNS doesn't."""
    host, expected, found = f"testapp.{dns_suffix}", platform.traefik_addresses(kubectl), _addresses(f"testapp.{dns_suffix}")
    answers = {server: resolve(server, host) for server in app_dns_addresses(kubectl)}
    problems = [f"at {server}, {host} is {', '.join(given) or 'nothing'}, not Traefik's {', '.join(expected)}"
                for server, given in answers.items() if given is not None and (not given or set(given) - set(expected))]
    if silent := [server for server, given in answers.items() if given is None]:
        unanswered = (f"no answer for {host} at {', '.join(silent)}: check the pods in {APP_DNS_NAMESPACE}, and that this machine"
                      " reaches port 53 there")
        if len(silent) == len(answers):
            # The network between looks the same from here, and App DNS's pods have their own checks.
            raise CheckWarning(unanswered)
        problems.append(unanswered)
    if problems:
        raise CheckError("; ".join(problems))
    if found & set(expected):
        return None
    # How clients reach App DNS is the network's owner's, so verify only says what this machine sees.
    return f"{host} resolves to {', '.join(sorted(found)) or 'nothing'} on this machine, whose DNS doesn't ask App DNS"


def app_dns_checks(ctx: Context) -> list[Check]:
    """App DNS's standing check (its row in jarvis/features/__init__.py)."""
    return [(80, "App DNS names", lambda: check_app_dns_names(ctx.kubectl, str(ctx.values["dns_suffix"])))]


def _accepted(ctx: Context, name: str, seen: list[str]) -> bool:
    """Whether the route reads Accepted=True on the core door; seen keeps the last other answer."""
    proc = ctx.kubectl(["get", "httproute", name, "-n", smoke.NAMESPACE, "-o", "json"])
    if proc.returncode:
        raise CheckError(f"read HTTPRoute {smoke.NAMESPACE}/{name}: {reason(proc)}")
    for parent in (json_object(proc, f"HTTPRoute {name}").get("status") or {}).get("parents") or []:
        ref = parent.get("parentRef") or {}
        if (ref.get("name"), ref.get("namespace"), ref.get("sectionName")) != (smoke.GATEWAY_NAME, smoke.GATEWAY_NAMESPACE, "core"):
            continue
        for condition in parent.get("conditions") or []:
            if condition.get("type") == "Accepted":
                if condition.get("status") == "True":
                    return True
                seen[:] = [f"Accepted={condition.get('status')} ({condition.get('reason')})"]
    return False


def probe_app_dns(ctx: Context) -> None:
    host = f"smoke-{smoke.token()}.{ctx.values['dns_suffix']}"
    service = {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {"name": "smoke", "namespace": smoke.NAMESPACE},
        "spec": {"ports": [{"name": "http", "port": 80}]},
    }
    route = {
        "apiVersion": "gateway.networking.k8s.io/v1",
        "kind": "HTTPRoute",
        "metadata": {"name": "smoke", "namespace": smoke.NAMESPACE},
        "spec": {
            "parentRefs": [{"name": smoke.GATEWAY_NAME, "namespace": smoke.GATEWAY_NAMESPACE, "sectionName": "core"}],
            "hostnames": [host],
            "rules": [{"backendRefs": [{"name": "smoke", "port": 80}]}],
        },
    }
    smoke.apply(ctx, service, "create Service smoke")
    smoke.apply(ctx, route, "create HTTPRoute smoke")
    # App DNS answers a route's name whether or not the door serves it, so the name proves the
    # path only once the core door has accepted the route.
    seen = ["no status for it"]
    door = f"{smoke.GATEWAY_NAMESPACE}/{smoke.GATEWAY_NAME} section core"
    smoke.until(lambda: f"HTTPRoute {smoke.NAMESPACE}/smoke was not Accepted on {door} (last: {seen[0]})", lambda: _accepted(ctx, "smoke", seen))
    expected = platform.traefik_addresses(ctx.kubectl)
    for server in app_dns_addresses(ctx.kubectl):
        smoke.until(f"App DNS at {server} did not answer {host} with Traefik's {', '.join(expected)}",
                    lambda server=server: bool(set(expected) & set(resolve(server, host) or [])))


def app_dns_probes(ctx: Context) -> list[Check]:
    """App DNS's probe (its row in jarvis/features/__init__.py)."""
    return [(20, "smoke: a new HTTPRoute name answers at App DNS", lambda: probe_app_dns(ctx))]
