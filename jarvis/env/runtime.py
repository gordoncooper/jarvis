"""Shared environment binding for operator tools."""

from __future__ import annotations

import functools
import json
import os
import shlex
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from subprocess import CompletedProcess

import yaml

from jarvis.schema.values import env_name_ok

Kubectl = Callable[..., CompletedProcess[str]]
# Names an instance checkout. Its envs/<env> and .sops.yaml are the ones tools act on.
INSTANCE_VAR = "INSTANCE"


class EnvError(Exception):
    """Why a command stops, with how its line starts and its exit code (jarvis --help): here, a check or a step failed."""

    word, code = "FAIL", 1


class Misused(EnvError):
    """An option or input that can't be used: it doesn't fit another, or names nothing here."""

    code = 2


class Refused(EnvError):
    """Refused for safety, with nothing changed."""

    word, code = "REFUSE", 3


class WrongEnvironment(EnvError):
    """A missing tool, key or access."""

    code = 4


@functools.cache
def warn(line: str, what: str) -> None:
    """One WARN line per run, as the apps checkout prints its own: env-schema and render each check every app."""
    print(f"WARN {what}: {line}", file=sys.stderr, flush=True)


def instance_root(product_root: Path) -> Path:
    """The checkout that holds envs/<env> and its .sops.yaml: INSTANCE, or else the product checkout itself."""
    value = os.environ.get(INSTANCE_VAR, "")
    return Path(value).expanduser().resolve() if value else product_root


def ask(question: str) -> str:
    try:
        return input(question)
    except EOFError as exc:
        raise Misused(f"needs a terminal to ask: {question.strip()}") from exc


def tool(name: str) -> str:
    path = shutil.which(name)
    if path is None:
        raise WrongEnvironment(f"{name} is not on PATH (run jarvis doctor)")
    return path


def tool_env(repo_root: Path) -> dict[str, str]:
    env = os.environ.copy()
    # The CLIs come from mise (the jarvis CLI puts its bin paths on PATH); only the venv is ours to add.
    env["PATH"] = str(repo_root / ".venv" / "bin") + os.pathsep + env.get("PATH", "")
    return env


def kubeconfig_for(env: str) -> Path:
    return Path.home() / ".kube" / f"jarvis-{env}.yaml"


def kubectl_command(kubeconfig: Path) -> str:
    """kubectl on kubeconfig as a printed next step names it: by its path, since only jarvis has core's on its PATH."""
    return f"{shlex.quote(shutil.which('kubectl') or 'kubectl')} --kubeconfig {shlex.quote(str(kubeconfig))}"


def kubectl(
    args: Sequence[str],
    input: str | None = None,
    *,
    repo_root: Path,
    kubeconfig: Path,
    request_timeout: str | None = None,
    timeout: float | None = None,
) -> CompletedProcess[str]:
    argv = ["kubectl", "--kubeconfig", str(kubeconfig)]
    if request_timeout is not None:
        argv.append(f"--request-timeout={request_timeout}")
    argv.extend(args)
    try:
        return subprocess.run(
            argv,
            input=input,
            env=tool_env(repo_root),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError:
        # On stderr: jarvis node update takes a FAIL line on verify's stdout for a check that ran.
        print("FAIL kubectl is not on PATH (run jarvis doctor)", file=sys.stderr)
        raise SystemExit(4) from None
    except subprocess.TimeoutExpired:
        return CompletedProcess(argv, 1, "", "kubectl timed out")


def reason(proc: CompletedProcess[str]) -> str:
    text = (proc.stderr or proc.stdout or "kubectl failed").strip()
    return text.splitlines()[0] if text else "kubectl failed"


def not_found(proc: CompletedProcess[str]) -> bool:
    if proc.returncode == 0:
        return False
    text = f"{proc.stderr}\n{proc.stdout}".lower()
    return "notfound" in text or "not found" in text


def json_object(proc: CompletedProcess[str], what: str) -> dict:
    if proc.returncode != 0:
        raise EnvError(f"{what}: {reason(proc)}")
    try:
        value = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise EnvError(f"{what}: invalid kubectl JSON") from exc
    if not isinstance(value, dict):
        raise EnvError(f"{what}: invalid kubectl JSON")
    return value


def repository_values(repo_root: Path, env: str) -> dict:
    if not env_name_ok(env):
        raise EnvError(f"invalid ENV={env}")
    path = repo_root / "envs" / env / "values" / "cluster-vars.yaml"
    try:
        values = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise WrongEnvironment(f"ENV={env} is not a valid repository environment") from exc
    if not isinstance(values, dict) or values.get("jarvis_env") != env:
        raise WrongEnvironment(f"ENV={env} does not match its repository marker")
    return values


def validate_cluster(kubectl_: Kubectl, env: str) -> None:
    marker = kubectl_(["get", "configmap", "cluster-vars", "-n", "flux-system", "-o", "json"])
    if not_found(marker):
        raise EnvError("Flux has not applied the env's repository to this cluster yet (it has no ConfigMap cluster-vars):"
                       f" jarvis up --env {env} waits for it, and says what Flux can't fetch")
    # A command's first read of the cluster: one that fails has no access to it.
    if marker.returncode:
        raise WrongEnvironment(f"read cluster environment marker: {reason(marker)}")
    body = json_object(marker, "read cluster environment marker")
    if (body.get("data") or {}).get("jarvis_env") != env:
        raise Refused(f"refusing cluster whose environment marker is not ENV={env}")
