"""Prepare a fresh Ubuntu Server node for jarvis site: it changes the node only as far as site needs to log in."""

from __future__ import annotations

import argparse
import ipaddress
import json
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

from jarvis.env.runtime import instance_root
from jarvis.paths import PRODUCT_ROOT
from jarvis.schema.env import ValidationError, read_cluster_vars, validate_one_env
from jarvis.secrets import age as _age

REPO_ROOT = PRODUCT_ROOT

_TOOLS = ("ssh", "ssh-keygen", "ssh-keyscan", "ssh-copy-id", "ansible-playbook", "age-keygen")
_STRICT = ("-o", "StrictHostKeyChecking=yes")
PREP_PLAY = PRODUCT_ROOT / "infra" / "ansible" / "prep.yml"


class PrepError(Exception):
    """A prep step failed. Later steps must not run."""


def _input(text: str) -> str:
    try:
        return input(text)
    except EOFError as exc:
        raise PrepError(f"needs a terminal to ask: {text.strip()}") from exc


def prompt(label: str, default: str | None = None) -> str:
    if default is None:
        value = _input(f"{label}: ").strip()
        if not value:
            raise PrepError(f"{label} is required")
        return value
    value = _input(f"{label} [{default}]: ").strip()
    return value or default


def confirm(question: str, *, default_yes: bool = False) -> bool:
    suffix = " [Y/n] " if default_yes else " [y/N] "
    answer = _input(question + suffix).strip().lower()
    if not answer:
        return default_yes
    return answer in {"y", "yes"}


def require_token(value: str, label: str) -> None:
    if (
        not value
        or value.startswith("-")
        or "/" in value
        or "@" in value
        or any(char.isspace() for char in value)
    ):
        raise PrepError(f"invalid {label}")


def assert_host_resolves(host: str) -> None:
    """Fail if the controller cannot resolve host, as doctor asks. Does not write /etc/hosts."""
    try:
        socket.getaddrinfo(host, None)
    except OSError as exc:
        raise PrepError(f"{host} does not resolve on this machine, which reaches the node by that name. Nothing was changed.") from exc


def require_tools() -> None:
    missing = [name for name in _TOOLS if shutil.which(name) is None]
    if missing:
        raise PrepError("missing required tools: " + ", ".join(missing))


def require_env_dir(repo: Path, env: str) -> None:
    if not (repo / "envs" / env).is_dir():
        raise PrepError(f"env directory does not exist: envs/{env}")


def ssh_dir() -> Path:
    return Path.home() / ".ssh"


def known_hosts_path() -> Path:
    return ssh_dir() / "known_hosts"


def ensure_public_key(user: str, host: str) -> Path:
    """A key ssh offers for user@host (ssh -G, as Ansible logs in) with its .pub, ed25519 first, or a new ed25519 key."""
    shown = subprocess.run(["ssh", "-G", f"{user}@{host}"], capture_output=True, text=True, check=False)
    offered = [Path(line.split(None, 1)[1]).expanduser() for line in shown.stdout.splitlines() if line.startswith("identityfile ")]
    # ssh's own order has id_rsa first.
    for private in sorted(offered, key=lambda path: path.name != "id_ed25519"):
        public = private.with_name(private.name + ".pub")
        if private.is_file() and public.is_file():
            print(f"Using SSH public key {public}")
            return public
    if not offered:
        raise PrepError(shown.stderr.strip() or f"ssh -G {user}@{host} names no identity file")
    if not confirm("No SSH public key found. Create an ed25519 key?"):
        raise PrepError("an SSH public key is required")
    private = next((path for path in offered if path.name == "id_ed25519"), offered[0])
    private.parent.mkdir(mode=0o700, exist_ok=True)
    private.parent.chmod(0o700)
    result = subprocess.run(
        ["ssh-keygen", "-t", "ed25519", "-f", str(private), "-q"],
        check=False,
    )
    public = private.with_name(private.name + ".pub")
    if result.returncode != 0 or not public.is_file():
        raise PrepError("could not create an ed25519 key")
    print(f"Created SSH public key {public}")
    return public


def public_key_text(path: Path) -> str:
    line = path.read_text(encoding="utf-8").strip()
    if not line or "PRIVATE" in line:
        raise PrepError(f"not a public key: {path.name}")
    return line


def key_material(line: str) -> tuple[str, str] | None:
    parts = line.split()
    if not parts or parts[0].startswith("#"):
        return None
    if parts[0].startswith("@"):
        parts = parts[1:]
    if len(parts) < 3:
        return None
    return parts[1], parts[2]


def _materials(lines: list[str]) -> set[tuple[str, str]]:
    return {item for line in lines if (item := key_material(line)) is not None}


def _fingerprint(line: str) -> str:
    result = subprocess.run(
        ["ssh-keygen", "-lf", "-"],
        input=line.strip() + "\n",
        text=True,
        capture_output=True,
        check=False,
    )
    return result.stdout.strip() or line.strip()


def _show_keys(title: str, lines: list[str]) -> None:
    print(title)
    for line in lines:
        print(f"  {_fingerprint(line)}")


def scan_host_keys(host: str) -> list[str]:
    result = subprocess.run(
        ["ssh-keyscan", "-T", "5", host],
        capture_output=True,
        text=True,
        check=False,
    )
    lines = [line.strip() for line in result.stdout.splitlines() if key_material(line)]
    if not lines:
        raise PrepError(result.stderr.strip() or f"could not scan a host key for {host}")
    return lines


def recorded_keys(host: str) -> list[str]:
    path = known_hosts_path()
    if not path.is_file():
        return []
    result = subprocess.run(
        ["ssh-keygen", "-F", host, "-f", str(path)],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return []
    return [line.strip() for line in result.stdout.splitlines() if key_material(line)]


def _append_keys(lines: list[str]) -> None:
    path = known_hosts_path()
    directory = path.parent
    created = not directory.exists()
    directory.mkdir(mode=0o700, exist_ok=True)
    if created:
        directory.chmod(0o700)
    new_file = not path.exists()
    with path.open("a", encoding="utf-8") as handle:
        for line in lines:
            if key_material(line) is not None:
                handle.write(line.strip() + "\n")
    if new_file:
        path.chmod(0o600)


def ensure_host_key(host: str) -> None:
    """Record host's keys on a first meeting, after a yes; ask before replacing one the node no longer offers."""
    scanned = scan_host_keys(host)
    existing = recorded_keys(host)
    if existing and _materials(existing) <= _materials(scanned):
        print(f"Host key for {host} already recorded.")
        return
    if not existing:
        _show_keys(f"Host key for {host}:", scanned)
        if not confirm("Add this host key to known_hosts?"):
            raise PrepError("host key was not accepted")
        _append_keys(scanned)
        print(f"Host key for {host} added.")
        return
    _show_keys(f"Recorded host key for {host}:", existing)
    _show_keys(f"Scanned host key for {host}:", scanned)
    if not confirm("Replace the recorded host key?"):
        raise PrepError("host key was not replaced")
    path = known_hosts_path()
    result = subprocess.run(
        ["ssh-keygen", "-R", host, "-f", str(path)],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise PrepError(result.stderr.strip() or "could not remove the recorded host key")
    _append_keys(scanned)
    print(f"Host key for {host} replaced.")


def batch_ssh(user: str, host: str, remote: str) -> subprocess.CompletedProcess[str]:
    """ssh as Ansible will log in: keys only, with whatever ssh offers (the agent, ~/.ssh/config)."""
    options = ("BatchMode=yes", "PreferredAuthentications=publickey", "PasswordAuthentication=no",
               "KbdInteractiveAuthentication=no", "PubkeyAuthentication=yes")  # fmt: skip
    command = ["ssh", *_STRICT, *(arg for option in options for arg in ("-o", option)), f"{user}@{host}", remote]
    return subprocess.run(command, text=True, capture_output=True, check=False)


def copy_login_key(login: str, host: str, public: Path) -> None:
    """The login user gets the key with ssh-copy-id, which asks for that user's password while key login does not work."""
    sys.stdout.flush()
    if subprocess.run(["ssh-copy-id", *_STRICT, "-i", str(public), f"{login}@{host}"], check=False).returncode:
        raise PrepError(f"ssh-copy-id could not give {login}@{host} the key {public}")


def _hosts(repo: Path, env: str) -> dict:
    """The inventory's hosts; the env schema has passed them."""
    return yaml.safe_load((repo / "envs" / env / "inventory" / "hosts.yml").read_text(encoding="utf-8"))["all"]["hosts"]


def settle_ansible_user(repo: Path, env: str, host: str) -> str:
    """The Ansible user the env names for host, once the operator agrees; another is refused before any host step."""
    own = (_hosts(repo, env).get(host) or {}).get("ssh_user")
    recorded = own or read_cluster_vars(repo / "envs" / env)["ssh_user"]
    if confirm(f"Use {recorded} as the Ansible user?", default_yes=True):
        return recorded
    user = prompt("New user name")
    require_token(user, "user")
    if user != recorded:
        raise PrepError(f"ssh_user is already {recorded}; {'change' if own else 'set'} ssh_user on that host in inventory/hosts.yml")
    return recorded


def run_prep_play(login: str, host: str, *, user: str, pubkey: str) -> None:
    """infra/ansible/prep.yml on the node, logged in as login; Ansible asks for its sudo password only when it needs one."""
    asks = ["--ask-become-pass"] if batch_ssh(login, host, "sudo -n true").returncode else []
    values = {"ansible_user": login, "prep_user": user, "prep_key": pubkey}
    with tempfile.TemporaryDirectory() as work:
        extra = Path(work) / "prep-vars.json"
        extra.write_text(json.dumps(values), encoding="utf-8")
        command = ["ansible-playbook", PREP_PLAY.name, "-i", f"{host},", "-e", f"@{extra}", *asks]
        sys.stdout.flush()
        if subprocess.run(command, cwd=PREP_PLAY.parent, check=False).returncode:
            raise PrepError(f"{PREP_PLAY.name} failed on {host}")


def control_plane(repo: Path, env: str, host: str) -> str | None:
    """The control plane host joins, by its inventory name; None when it is host itself."""
    return next((name for name, each in _hosts(repo, env).items() if name != host and "control_plane" in ((each or {}).get("node_roles") or [])), None)


def proof(user: str, host: str, server: str | None) -> None:
    """The host is ready for jarvis site. server: the control plane an agent joins by name; None on the control plane itself."""
    login = batch_ssh(user, host, "true")
    sudo = batch_ssh(user, host, "sudo -n true")
    checks = [("key login works", login.returncode == 0, login), ("passwordless sudo", sudo.returncode == 0, sudo)]
    if server:
        found = batch_ssh(user, host, "getent ahosts " + shlex.quote(server))
        elsewhere = any(not ipaddress.ip_address(line.split()[0]).is_loopback for line in found.stdout.splitlines() if line.strip())
        checks.append((f"{server} resolves on the node, and not to itself", elsewhere, found))
    failed = False
    for label, ok, result in checks:
        print(f"{'PASS' if ok else 'FAIL'}  {label}")
        if ok:
            continue
        failed = True
        detail = (result.stderr or result.stdout).strip()
        if detail:
            print(detail, file=sys.stderr)
    if failed:
        raise PrepError("proof failed")


def clock_synced(value: str) -> bool:
    return value.strip() == "yes"


def check_clock(user: str, host: str) -> None:
    result = batch_ssh(user, host, "timedatectl show -p NTPSynchronized --value")
    if result.returncode != 0:
        raise PrepError(result.stderr.strip() or "could not read whether the clock is synced")
    if clock_synced(result.stdout):
        return
    print("Warning: the clock is not synced. k3s and SOPS need a correct clock.")
    if not confirm("Continue with the clock unsynced?"):
        raise PrepError("stopped because the clock is not synced")


def require_inventory_host(repo: Path, env: str, host: str) -> None:
    if host not in _hosts(repo, env):
        raise PrepError(f"{host} is not a host in the inventory. Add it with node_roles first.")


def check_age_key(repo: Path, env: str) -> None:
    """The env's working age key is on this controller and one of its .sops.yaml recipients; changes nothing."""
    try:
        path = _age.key_path(read_cluster_vars(repo / "envs" / env)["age_key_file"])
    except _age.AgeError as exc:
        raise PrepError(str(exc)) from exc
    if not path.is_file():
        raise PrepError(f"age key {path} is missing; copy it here from where you keep it (mode 0600)")
    try:
        held = _age.public_keys(path)
    except _age.AgeError as exc:
        raise PrepError(str(exc)) from exc
    if not set(held) & set(_age.recipients(repo / ".sops.yaml", env)):
        raise PrepError(
            f"age key {path} is not one of envs/{env}/secrets/'s recipients in .sops.yaml; "
            "nothing was changed. Use the env's key, or follow the age key recovery in docs/secrets.md."
        )


def run_env_schema(repo: Path, env: str) -> None:
    """Validate this env alone, in-process: another env is checked by the core it pins. Failures are a PrepError."""
    try:
        validate_one_env(repo, env)
    except ValidationError as exc:
        detail = str(exc).strip() or "env schema check failed"
        raise PrepError(detail) from exc
    except OSError as exc:
        raise PrepError(f"env schema check failed: {exc}") from exc


def _fill_args(args: argparse.Namespace) -> tuple[str, str, str]:
    env, host = args.env, args.host
    login = args.login_user or prompt("Login user")
    require_token(env, "env")
    require_token(host, "host")
    require_token(login, "login user")
    return env, host, login


def run(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="jarvis node prep",
        description="Prepare a fresh Ubuntu Server node for jarvis site.",
    )
    parser.add_argument("--env", required=True, help=argparse.SUPPRESS)
    parser.add_argument("host", help="inventory hostname; must resolve on this machine")
    parser.add_argument("--login-user", help="existing user on the node")
    env, host, login = _fill_args(parser.parse_args(argv))

    require_tools()
    repo = instance_root(REPO_ROOT)
    require_env_dir(repo, env)
    run_env_schema(repo, env)
    ansible_user = settle_ansible_user(repo, env, host)
    # The key site needs, checked before any host is touched.
    check_age_key(repo, env)
    assert_host_resolves(host)
    require_inventory_host(repo, env, host)

    public = ensure_public_key(ansible_user, host)
    pubkey = public_key_text(public)
    ensure_host_key(host)
    copy_login_key(login, host, public)
    run_prep_play(login, host, user=ansible_user, pubkey=pubkey)
    proof(ansible_user, host, control_plane(repo, env, host))
    check_clock(ansible_user, host)
    print(f"PASS {host} is ready for jarvis site.")


def main(argv: list[str] | None = None) -> int:
    try:
        run(argv)
    except PrepError as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
