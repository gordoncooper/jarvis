"""Shared types and helpers for standing-state checks."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from subprocess import CompletedProcess

from jarvis.env.runtime import json_object
from jarvis.env.runtime import kubectl as run_kubectl

Kubectl = Callable[..., CompletedProcess[str]]
# (host, ca_file, address): the call connects to address in place of resolving host.
Fetch = Callable[..., tuple[int, str]]
Issuer = Callable[..., tuple[int, str]]
REQUEST_TIMEOUT = "30s"
KUBECTL_TIMEOUT = 60.0
LAYER = "jarvis.io/layer"
# Core's own namespaces, by its layer label, as core's other namespace selectors pick them.
CORE_LAYERS = f"{LAYER} in (platform,feature)"
# The two core runs on and doesn't label.
UNLABELLED_CORE = {"kube-system", "flux-system"}


class CheckError(Exception):
    pass


class CheckWarning(Exception):
    pass


@dataclass(frozen=True)
class Context:
    repo_root: Path
    env: str
    kubectl: Kubectl
    values: dict
    now: datetime
    roles: dict[str, set[str]]


# One check: its order, its label, and the call that raises CheckError or CheckWarning, or returns a note.
Check = tuple[int, str, Callable[[], object]]


def items(proc: CompletedProcess[str], what: str) -> list[dict]:
    body = json_object(proc, what)
    listed = body.get("items")
    if not isinstance(listed, list) or any(not isinstance(item, dict) for item in listed):
        raise CheckError(f"{what}: invalid items")
    return listed


def role_label_prefix() -> str:
    return "node-role.jarvis.io/"


def core_namespaces(kubectl: Kubectl) -> set[str]:
    listed = items(kubectl(["get", "namespaces", "-l", CORE_LAYERS, "-o", "json"]), "list core namespaces")
    return {str((item.get("metadata") or {}).get("name")) for item in listed}


def bound_kubectl(
    args: Sequence[str],
    input: str | None = None,
    *,
    repo_root: Path,
    kubeconfig: Path,
) -> CompletedProcess[str]:
    return run_kubectl(
        args,
        input=input,
        repo_root=repo_root,
        kubeconfig=kubeconfig,
        request_timeout=REQUEST_TIMEOUT,
        timeout=KUBECTL_TIMEOUT,
    )
