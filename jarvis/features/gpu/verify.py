"""The gpu feature's standing check (its row in jarvis/features/__init__.py; core/feature/gpu/CONTRACT.md, Health). Read-only."""

from __future__ import annotations

from jarvis.env.runtime import Kubectl
from jarvis.verify.common import Check, CheckError, Context, items

NAMESPACE = "platform-gpu"
DRIVER = "gpu.nvidia.com"
PLUGIN = "dra-driver-nvidia-gpu-component=kubelet-plugin"


def cards(slices: list[dict]) -> dict[str, dict]:
    """Each GPU in the ResourceSlices from NVIDIA's driver, by <node>/<device>: its node, pool, name, memory and driver."""
    found = {}
    for each in slices:
        spec = each.get("spec") or {}
        if spec.get("driver") != DRIVER:
            continue
        for device in spec.get("devices") or []:
            attributes = device.get("attributes") or {}
            if (attributes.get("type") or {}).get("string") == "gpu":
                found[f"{spec.get('nodeName')}/{device.get('name')}"] = {
                    "node": spec.get("nodeName"), "pool": (spec.get("pool") or {}).get("name"), "device": device.get("name"),
                    "card": (attributes.get("productName") or {}).get("string"),
                    "memory": ((device.get("capacity") or {}).get("memory") or {}).get("value"),
                    "driver": (attributes.get("driverVersion") or {}).get("version")}
    return dict(sorted(found.items()))


def _ready(pod: dict) -> bool:
    return any(each.get("type") == "Ready" and each.get("status") == "True" for each in (pod.get("status") or {}).get("conditions") or [])


def check_gpus(kubectl: Kubectl, roles: dict[str, set[str]]) -> str:
    """Each gpu node, as the inventory gives them, runs a Ready DRA plugin and publishes at least one GPU."""
    nodes = sorted(name for name, assigned in roles.items() if "gpu" in assigned)
    if not nodes:
        return "no gpu node"
    pods = items(kubectl(["get", "pods", "-n", NAMESPACE, "-l", PLUGIN, "-o", "json"]), "list the DRA plugin's pods")
    slices = items(kubectl(["get", "resourceslices.resource.k8s.io", "-o", "json"]), "list ResourceSlices")
    ready = {(pod.get("spec") or {}).get("nodeName") for pod in pods if _ready(pod)}
    published = cards(slices).values()
    found = {node: [f"{card['card']}, {card['memory']}, driver {card['driver']}" for card in published if card["node"] == node]
             for node in nodes}
    problems = [f"gpu node {node} publishes no GPU: its driver isn't loaded (a reboot due since jarvis up, a kernel core"
                " installs no driver for, or a module that doesn't match its libraries)" if not found[node] else f"gpu node {node}: its DRA plugin's pod isn't Ready"
                for node in nodes if not found[node] or node not in ready]
    if problems:
        raise CheckError("; ".join(problems))
    return "; ".join(f"{node}: {'; '.join(found[node])}" for node in nodes)


def gpu_checks(ctx: Context) -> list[Check]:
    return [(85, "GPUs", lambda: check_gpus(ctx.kubectl, ctx.roles))]
