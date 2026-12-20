"""jarvis doctor: is this controller ready to run the env? Changes nothing but a missing hook.

Checks the pinned CLIs, the age key's mode and owner, the repository Flux reads, and that every
inventory host resolves, and installs the pre-commit hook in a clone that lacks it or replaces an
older release's. Exit 0
when nothing fails, 4 when something does.
"""

from __future__ import annotations

import os
import shutil
import socket
import stat
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from jarvis.env.switches import root_ref
from jarvis.paths import git_env

# The commands jarvis runs on the controller: mise.toml's CLIs, Ansible from the venv, and the
# system's git and ssh.
TOOLS = (
    "sops", "age-keygen", "kubectl", "flux", "kustomize", "helm", "kubeconform", "kyverno",
    "gitleaks", "restic", "ansible-playbook", "git", "ssh", "ssh-keygen",
)  # fmt: skip


# How long the remote check waits on the forge before it calls it unreachable.
REMOTE_SECONDS = 60


def _values(env_dir: Path) -> dict:
    try:
        data = yaml.safe_load((env_dir / "values" / "cluster-vars.yaml").read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def _hosts(env_dir: Path) -> list[str]:
    try:
        data = yaml.safe_load((env_dir / "inventory" / "hosts.yml").read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return []
    hosts = ((data or {}).get("all") or {}).get("hosts") or {}
    return sorted(hosts) if isinstance(hosts, dict) else []


def check_tools() -> list[tuple[str, str]]:
    from jarvis.cli.core import pinned_tool_paths
    from jarvis.paths import PRODUCT_ROOT

    unpinned = [] if pinned_tool_paths(PRODUCT_ROOT) is not None else [(
        "WARN",
        "mise is missing or cannot list core's pinned CLIs, so this machine's own versions run: "
        "local results may differ from CI's, which run on mise.toml's",
    )]  # fmt: skip
    missing = [tool for tool in TOOLS if shutil.which(tool) is None]
    if missing:
        return [("FAIL", f"not on PATH: {', '.join(missing)} (git and ssh come from the system; the rest from mise)"), *unpinned]
    return [("PASS", "every CLI is on PATH"), *unpinned]


def check_age_key(env_dir: Path) -> list[tuple[str, str]]:
    from jarvis.secrets.age import AgeError, key_path

    try:
        path = key_path(_values(env_dir).get("age_key_file"))
    except AgeError as exc:
        return [("FAIL", str(exc))]
    try:
        info = path.stat()
    except OSError:
        return [("FAIL", f"age key {path} is missing; copy it from where you keep it (mode 0600)")]
    problems = []
    if info.st_uid != os.getuid():
        problems.append("is not yours")
    if stat.S_IMODE(info.st_mode) & 0o077:
        problems.append(f"is mode {stat.S_IMODE(info.st_mode):04o}, not 0600 (chmod 600 {path})")
    if problems:
        return [("FAIL", f"age key {path} {' and '.join(problems)}")]
    return [("PASS", f"age key {path} is yours and mode 0600")]


def check_remote(env_dir: Path) -> list[tuple[str, str]]:
    """This controller reads the repository Flux reads the env from, as jarvis up must."""
    values = _values(env_dir)
    url, ref = str(values.get("flux_git_repo_url") or ""), root_ref(values)
    if not url or not ref:
        return [("FAIL", f"{'flux_git_ref' if url else 'flux_git_repo_url'} is unset")]
    try:
        proc = subprocess.run(["git", "ls-remote", "--exit-code", url, ref], capture_output=True, text=True, check=False,
                              timeout=REMOTE_SECONDS, env=git_env())  # fmt: skip
    except subprocess.TimeoutExpired:
        return [("FAIL", f"cannot read flux_git_repo_url {url} from here: git ls-remote had no answer in {REMOTE_SECONDS} s")]
    if proc.returncode == 0:
        return [("PASS", f"flux_git_repo_url {url} is readable")]
    reason = " ".join(line.strip() for line in proc.stderr.splitlines() if line.strip())
    if not reason:
        # git ls-remote --exit-code read the repository and found no such ref.
        if values.get("flux_git_try_ref"):
            return [("FAIL", f"flux_git_repo_url {url} has no {ref}: push that branch, or delete flux_git_try_ref, render and jarvis up")]
        return [("FAIL", f"flux_git_repo_url {url} has no {ref} yet: push the env first")]
    where = urlsplit(url)
    # The controller needs no ssh key of its own: Flux reads with the env's deploy key.
    over_https = (f'. To read it over https here: git config --global url."https://{where.hostname}/".insteadOf'
                  f' "ssh://{where.netloc}/"' if where.scheme == "ssh" else "")  # fmt: skip
    return [("FAIL", f"cannot read flux_git_repo_url {url} from here: {reason.rstrip('.')}{over_https}")]


def check_hosts(env_dir: Path) -> list[tuple[str, str]]:
    results = []
    for host in _hosts(env_dir):
        try:
            socket.getaddrinfo(host, None)
        except OSError:
            results.append(("FAIL", f"{host} does not resolve on this machine, which reaches the node by that name"))
        else:
            results.append(("PASS", f"{host} resolves"))
    return results or [("WARN", "the inventory lists no host")]


def check_recovery(instance: Path, env_dir: Path) -> list[tuple[str, str]]:
    """An env's secrets open for the working key and an offline recovery key."""
    from jarvis.secrets.age import recipients

    keys = recipients(instance / ".sops.yaml", env_dir.name)
    if len(keys) >= 2:
        return [("PASS", f"envs/{env_dir.name}/secrets/ open for {len(keys)} age keys (working and recovery)")]
    message = f"envs/{env_dir.name}/secrets/ open for one age key only; add the recovery key: jarvis secrets --env {env_dir.name} --add-recovery-key"
    return [("WARN", message)]


def check_hook(instance: Path) -> list[tuple[str, str]]:
    """The pre-commit hook jarvis init installs, put in a clone that lacks it or in place of an older release's."""
    from jarvis.env.scaffold import HOOK_MARK, PRE_COMMIT, hook_path, install_hook

    hook = hook_path(instance)
    if hook is None:
        return [("WARN", f"{instance} is not a git repository; commits are not checked before they are made")]
    text = hook.read_text(encoding="utf-8", errors="ignore") if hook.is_file() else None
    if text == PRE_COMMIT:
        return [("PASS", "the pre-commit hook runs jarvis validate")]
    if text is not None and text.splitlines()[1:2] and text.splitlines()[1].startswith(HOOK_MARK):
        install_hook(instance)
        return [("PASS", f"replaced an older release's pre-commit hook at {hook}")]
    if not hook.exists():
        install_hook(instance)
        return [("PASS", f"installed the pre-commit hook at {hook} (a fresh clone or worktree has none)")]
    return [("WARN", f"{hook} is not jarvis's, so doctor leaves it; jarvis's hook would run jarvis validate before each commit")]


def run(instance: Path, env_dir: Path) -> int:
    results = (
        check_tools()
        + check_age_key(env_dir)
        + check_remote(env_dir)
        + check_hosts(env_dir)
        + check_recovery(instance, env_dir)
        + check_hook(instance)
    )
    for status, message in results:
        print(f"{status} doctor: {message}", flush=True)
    return 4 if any(status == "FAIL" for status, _ in results) else 0
