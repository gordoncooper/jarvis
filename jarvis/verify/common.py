"""Shared types and helpers for standing-state checks."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from subprocess import CompletedProcess

from jarvis.env.runtime import json_object

Kubectl = Callable[..., CompletedProcess[str]]
# (host, ca_file, address): the call connects to address in place of resolving host.
Fetch = Callable[..., tuple[int, str]]
Issuer = Callable[..., tuple[int, str]]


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
