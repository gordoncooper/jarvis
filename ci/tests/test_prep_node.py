"""jarvis node prep: its questions, what it refuses before any host step, host keys, its proof and the age key."""

from __future__ import annotations

import importlib
import io
import json
import os
import shutil
import subprocess
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from ansible_role_proof import fake_tool
from conftest import require_cli

from jarvis.env import runtime
from jarvis.env.runtime import EnvError, Misused, Refused, WrongEnvironment
from support import REPO_ROOT, sample_root


def _load() -> ModuleType:
    return importlib.import_module("jarvis.node.prep")


def _copy_example_env(root: Path, name: str = "env-new") -> Path:
    """A sample instance at root holding one env, as jarvis init writes it (ssh_user: example)."""
    import sample

    sample.build(root, name)
    return root / "envs" / name


def _ssh_user_env(tmp_path: Path, recorded: str | None, per_host: str | None = None) -> Path:
    """The sample env with ssh_user recorded as given (None: the key is gone), and wk-1's own."""
    dest = _copy_example_env(tmp_path)
    cluster = dest / "values" / "cluster-vars.yaml"
    line = "" if recorded is None else f"ssh_user: {recorded}\n"
    cluster.write_text(cluster.read_text(encoding="utf-8").replace("ssh_user: example\n", line), encoding="utf-8")
    if per_host:
        hosts = dest / "inventory" / "hosts.yml"
        text = hosts.read_text(encoding="utf-8").replace("    wk-1:\n", f"    wk-1:\n      ssh_user: {per_host}\n")
        hosts.write_text(text, encoding="utf-8")
    return cluster


def _ssh_snapshot() -> tuple[tuple[str, ...], bytes | None, int | None]:
    directory = Path.home() / ".ssh"
    if not directory.exists():
        return tuple(), None, None
    names = tuple(sorted(path.name for path in directory.iterdir()))
    known = directory / "known_hosts"
    if not known.is_file():
        return names, None, None
    return names, known.read_bytes(), known.stat().st_mtime_ns


def _host_state() -> tuple:
    etc_hosts = Path("/etc/hosts")
    envs = {path: path.read_bytes() for path in (sample_root() / "envs").rglob("*") if path.is_file()}
    git = subprocess.check_output(["git", "status", "--porcelain"], cwd=REPO_ROOT, text=True)
    return etc_hosts.read_bytes(), etc_hosts.stat().st_mtime_ns, _ssh_snapshot(), git, envs


@pytest.mark.parametrize(
    ("host", "error", "message"),
    [
        pytest.param("wk-1", WrongEnvironment, "wk-1 does not resolve on this machine, which reaches the node by that name."
                     " Nothing was changed.", id="does-not-resolve"),
        pytest.param("wk-11", Misused, "wk-11 is not a host in the inventory. Add it with node_roles first.", id="not-in-inventory"),
    ],
)
def test_a_host_that_does_not_resolve_or_is_not_listed_exits_before_any_change(monkeypatch: pytest.MonkeyPatch, host: str,
                                                                               error: type[EnvError], message: str) -> None:
    """prep changes something for a host whose name doesn't resolve or the env doesn't list, or sends a mistyped name to the operator's DNS."""
    module = _load()

    def unresolved(*_args: object) -> None:
        raise OSError("Name or service not known")

    monkeypatch.setattr(module.socket, "getaddrinfo", unresolved)
    monkeypatch.setenv("INSTANCE", str(sample_root()))
    monkeypatch.setenv("SOPS_AGE_KEY_FILE", str(sample_root() / ".age" / "keys.txt"))
    monkeypatch.setattr("sys.stdin", io.StringIO("\n"))
    before = _host_state()
    with pytest.raises(error) as raised:
        module.run(["--env", "env-00", host, "--login-user", "tester"])
    assert (str(raised.value), _host_state()) == (message, before)


def _host_keys(tmp_path: Path, count: int) -> list[str]:
    """count new ed25519 host key lines for node.example, as ssh-keyscan prints them."""
    lines = []
    for index in range(count):
        key = tmp_path / f"host-key-{index}"
        subprocess.run([require_cli("ssh-keygen"), "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
        lines.append("node.example " + " ".join(key.with_suffix(".pub").read_text(encoding="utf-8").split()[:2]))
    return lines


@pytest.mark.parametrize(
    ("recorded", "offered", "answer", "kept", "refusal"),
    [
        pytest.param([], [0, 1], True, [0, 1], None, id="first-meeting-accepted"),
        pytest.param([], [0, 1], False, [], "host key was not accepted", id="first-meeting-refused"),
        # A node offers more than one key type, and ssh recorded the one it logged in with.
        pytest.param([1], [0, 1, 2], None, [1], None, id="recorded-and-still-offered"),
        pytest.param([0, 1], [0, 1], None, [0, 1], None, id="recorded-all"),
        pytest.param([0], [1], True, [1], None, id="no-longer-offered-replaced"),
        pytest.param([0], [1], False, [0], "host key was not replaced", id="no-longer-offered-kept"),
    ],
)
def test_host_key_is_asked_only_when_new_or_no_longer_offered(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recorded,
                                                              offered, answer, kept, refusal) -> None:
    """prep records a node's first host keys, or replaces one it no longer offers, without asking, asks about keys already recorded, or changes something on a no."""
    module = _load()
    keys = _host_keys(tmp_path, 3)
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    if recorded:
        module.known_hosts_path().parent.mkdir(parents=True)
        module.known_hosts_path().write_text("".join(f"{keys[i]}\n" for i in recorded), encoding="utf-8")
    monkeypatch.setattr(module, "scan_host_keys", lambda host: [keys[i] for i in offered])
    asked: list[str] = []
    monkeypatch.setattr(module, "confirm", lambda question, **_: asked.append(question) or answer)
    if refusal:
        with pytest.raises(Refused, match=refusal):
            module.ensure_host_key("node.example")
    else:
        module.ensure_host_key("node.example")
    held = module.known_hosts_path().read_text(encoding="utf-8").splitlines() if module.known_hosts_path().exists() else []
    expected = [] if answer is None else ["Add this host key to known_hosts?" if not recorded else "Replace the recorded host key?"]
    assert (asked, sorted(held)) == (expected, sorted(keys[i] for i in kept))


@pytest.fixture
def node(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """batch_ssh runs its remote command here, with the fake tools a test puts in the folder returned, sudo among them."""
    fake_tool(tmp_path / "node", "sudo", '#!/bin/sh\nshift\nexec "$@"\n')
    env = {"PATH": f"{tmp_path / 'node'}:{os.environ['PATH']}"}
    monkeypatch.setattr(_load(), "batch_ssh", lambda _user, _host, remote: subprocess.run(
        ["bash", "-c", remote], env=env, capture_output=True, text=True, check=False))
    return tmp_path / "node"


@pytest.mark.parametrize(
    ("server", "getent", "passes"),
    [
        # An agent joins its control plane by name: from DNS or a hosts line, at an address that isn't the agent's own.
        pytest.param("cp-1.example", "192.0.2.10 STREAM cp-1.example", True, id="resolves"),
        pytest.param("cp-1.example", "", False, id="does-not-resolve"),
        pytest.param("cp-1.example", "127.0.1.1 STREAM cp-1.example", False, id="resolves-to-the-node-itself"),
        # Nothing on the control plane looks its own name up, so a node with no DNS for it passes.
        pytest.param(None, "", True, id="the-control-plane-itself"),
    ],
)
def test_the_proof_wants_the_control_planes_name_on_an_agent_alone(node: Path, capsys, server: str | None, getent: str, passes: bool) -> None:
    """prep passes an agent that can't find its control plane, or refuses a control plane whose own name doesn't resolve on it."""
    module = _load()
    fake_tool(node, "getent", f'#!/bin/sh\n[ "$1 $2" = "ahosts cp-1.example" ] && [ -n "{getent}" ] && echo "{getent}"\n')
    if passes:
        module.proof("ops", "wk-1.example", server)
    else:
        with pytest.raises(EnvError, match="proof failed") as raised:
            module.proof("ops", "wk-1.example", server)
        assert type(raised.value) is EnvError
    named = [line for line in capsys.readouterr().out.splitlines() if "cp-1.example" in line]
    assert named == ([] if server is None else [f"{'PASS' if passes else 'FAIL'}  cp-1.example resolves on the node, and not to itself"])


@pytest.mark.parametrize(
    ("clock", "warns"),
    [pytest.param("echo yes", False, id="synced"), pytest.param("echo no", True, id="unsynced"), pytest.param("exit 1", True, id="unread")],
)
def test_prep_warns_of_an_unsynced_clock_and_goes_on(node: Path, capsys, clock: str, warns: bool) -> None:
    """prep asks about a clock that isn't synced or can't be read, stops for it or says nothing, or warns of a synced one."""
    fake_tool(node, "timedatectl", f"#!/bin/sh\n{clock}\n")
    runtime.warn.cache_clear()
    _load().check_clock("ops", "node1.example")
    assert capsys.readouterr() == ("", "WARN node prep: node1.example's clock isn't synced, and certificates, tokens and backups go by it: timedatectl"
                                       " on the node says whether a time service runs there\n" if warns else "")


def test_a_question_asked_with_no_terminal_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    """prep run with no terminal stops without saying what it wanted to ask."""
    module = _load()
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    with pytest.raises(Misused) as raised:
        module.confirm("Add this host key to known_hosts?")
    assert str(raised.value) == "needs a terminal to ask: Add this host key to known_hosts? [y/N]"


@pytest.mark.parametrize(
    ("argv", "typed", "message"),
    [
        pytest.param(["node1"], "\n", "Login user is required", id="no-login-user"),
        pytest.param(["me@node1", "--login-user", "ubuntu"], "", "invalid host", id="not-a-host-name"),
    ],
)
def test_an_answer_or_argument_it_cannot_use_is_a_usage_error(monkeypatch: pytest.MonkeyPatch, argv: list[str], typed: str, message: str) -> None:
    """prep goes on with a blank or impossible name, or exits for one as for a failed step."""
    monkeypatch.setattr("sys.stdin", io.StringIO(typed))
    with pytest.raises(Misused, match=f"^{message}$"):
        _load().run(["--env", "env-00", *argv])


@pytest.mark.parametrize(
    ("offered", "message"),
    [
        pytest.param("", "ssh -G ops@node1 names no identity file", id="ssh-offers-none"),
        pytest.param("identityfile {folder}/id_ed25519", "an SSH public key is required", id="none-made"),
        pytest.param("identityfile {folder}/private", "not a public key: private.pub", id="not-a-public-key"),
    ],
)
def test_a_missing_or_wrong_ssh_key_is_the_environments(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, offered: str, message: str) -> None:
    """prep takes a private key for the public one, or exits for a key it lacks as for a failed step."""
    module = _load()
    for name in ("private", "private.pub"):
        (tmp_path / name).write_text("a PRIVATE key\n", encoding="utf-8")
    fake_tool(tmp_path / "bin", "ssh", f"#!/bin/sh\necho '{offered.format(folder=tmp_path)}'\n")
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr("sys.stdin", io.StringIO("n\n"))
    with pytest.raises(WrongEnvironment, match=f"^{message}$"):
        module.public_key_text(module.ensure_public_key("ops", "node1"))


def test_age_key_create_does_not_overwrite(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Creating an age key replaces an existing file, or ignores the env's path or SOPS_AGE_KEY_FILE."""
    require_cli("age-keygen")
    from jarvis.secrets import age

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("SOPS_AGE_KEY_FILE", raising=False)
    with pytest.raises(age.AgeError):
        age.key_path(None)
    path = age.key_path("~/.config/sops/age/keys.txt")
    assert path == tmp_path / ".config" / "sops" / "age" / "keys.txt"
    public = age.create_key(path)
    assert public.startswith("age1")
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700
    original = path.read_bytes()
    with pytest.raises(age.AgeError):
        age.create_key(path)
    assert path.read_bytes() == original
    override = tmp_path / "other-key.txt"
    monkeypatch.setenv("SOPS_AGE_KEY_FILE", str(override))
    assert age.key_path("~/.config/sops/age/keys.txt") == override


def _keyed_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, recipients: str) -> tuple[Path, Path, str]:
    """An env whose cluster-vars name a key path, and a key at SOPS_AGE_KEY_FILE, which overrides it."""
    require_cli("age-keygen")
    from jarvis.secrets import age

    key = tmp_path / "age" / "keys.txt"
    public = age.create_key(key)
    monkeypatch.setenv("SOPS_AGE_KEY_FILE", str(key))
    repo = tmp_path / "repo"
    env = repo / "envs" / "env-test"
    (env / "values").mkdir(parents=True)
    (env / "values" / "cluster-vars.yaml").write_text("age_key_file: ~/.config/sops/age/keys.txt\n", encoding="utf-8")
    age.write_creation_rules(repo / ".sops.yaml", [age.creation_rule("env-test", recipients.format(public=public).split(","))])
    return repo, key, public


def test_a_key_among_the_recipients_passes_and_changes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The working key is one of the env's recipients (with the recovery key beside it)."""
    module = _load()
    repo, _key, _public = _keyed_env(tmp_path, monkeypatch, recipients="{public},age1" + "q" * 58)
    before = {path: path.read_bytes() for path in repo.rglob("*") if path.is_file()}
    module.check_age_key(repo, "env-test")
    assert {path: path.read_bytes() for path in repo.rglob("*") if path.is_file()} == before


def test_a_key_that_is_not_a_recipient_is_refused_and_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A mismatched age key deletes nothing and edits nothing, and points at the recovery."""
    module = _load()
    repo, _key, _public = _keyed_env(tmp_path, monkeypatch, recipients="age1" + "q" * 58)
    before = {path: path.read_bytes() for path in repo.rglob("*") if path.is_file()}
    with pytest.raises(WrongEnvironment, match="docs/secrets.md"):
        module.check_age_key(repo, "env-test")
    assert {path: path.read_bytes() for path in repo.rglob("*") if path.is_file()} == before


def test_a_missing_key_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load()
    repo, key, _public = _keyed_env(tmp_path, monkeypatch, recipients="{public}")
    key.unlink()
    with pytest.raises(WrongEnvironment, match="is missing; copy it here"):
        module.check_age_key(repo, "env-test")


def test_env_schema_checks_only_the_env_it_prepares(tmp_path: Path) -> None:
    """prep fails on another env's problems, such as its apps repository out of reach."""
    module = _load()
    shutil.copytree(sample_root(), tmp_path, dirs_exist_ok=True)
    shutil.copytree(tmp_path / "envs" / "env-00", tmp_path / "envs" / "other")
    module.run_env_schema(tmp_path, "env-00")
    with pytest.raises(Refused, match="jarvis_env must match the env directory name"):
        module.run_env_schema(tmp_path, "other")


def test_env_schema_rejects_a_seeded_bad_copy(tmp_path: Path) -> None:
    """A seeded invalid copy of env-00 is refused, not a traceback."""
    module = _load()
    dest = tmp_path / "envs" / "env-00"
    shutil.copytree(sample_root() / "envs" / "env-00", dest)
    cluster = dest / "values" / "cluster-vars.yaml"
    original = cluster.read_text(encoding="utf-8")
    seeded = original + "pod_cidr: not-a-range\n"
    cluster.write_text(seeded, encoding="utf-8")

    with pytest.raises(Refused) as excinfo:
        module.run_env_schema(tmp_path, "env-00")
    message = str(excinfo.value)
    assert "pod_cidr" in message
    assert "Traceback" not in message
    assert "FileNotFoundError" not in message


def test_env_schema_oserror_is_one_line(tmp_path: Path) -> None:
    """An unreadable values file is a message, not a traceback."""
    if os.geteuid() == 0:
        pytest.skip("root bypasses file mode 000")
    module = _load()
    shutil.copytree(sample_root() / "envs" / "env-00", tmp_path / "envs" / "env-00")
    values = tmp_path / "envs" / "env-00" / "values" / "cluster-vars.yaml"
    values.chmod(0)
    with pytest.raises(WrongEnvironment) as excinfo:
        module.run_env_schema(tmp_path, "env-00")
    message = str(excinfo.value)
    assert "env schema check failed" in message
    assert "Permission denied" in message
    assert "Traceback" not in message
    assert isinstance(excinfo.value.__cause__, OSError)


def _block_host_calls(module: ModuleType, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    host_calls: list[str] = []

    def record(name: str):
        def _blocked(*_args: object, **_kwargs: object) -> object:
            host_calls.append(name)
            raise AssertionError(f"{name} called")

        return _blocked

    real_run = module.subprocess.run

    def guarded_run(argv: list[str], *args: Any, **kwargs: Any) -> object:
        command = argv[0] if argv else ""
        if command in {"ssh", "ssh-keyscan", "ssh-copy-id", "ansible-playbook"}:
            host_calls.append(str(command))
            raise AssertionError(f"{command} called")
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(module, "assert_host_resolves", record("assert_host_resolves"))
    monkeypatch.setattr(module, "ensure_public_key", record("ensure_public_key"))
    monkeypatch.setattr(module, "ensure_host_key", record("ensure_host_key"))
    monkeypatch.setattr(module, "scan_host_keys", record("scan_host_keys"))
    monkeypatch.setattr(module, "copy_login_key", record("copy_login_key"))
    monkeypatch.setattr(module, "run_prep_play", record("run_prep_play"))
    monkeypatch.setattr(module, "batch_ssh", record("batch_ssh"))
    monkeypatch.setattr(module.subprocess, "run", guarded_run)
    return host_calls


def test_schema_error_makes_zero_host_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A schema error exits before SSH, ssh-keyscan, or other host calls."""
    module = _load()
    dest = tmp_path / "envs" / "env-00"
    shutil.copytree(sample_root() / "envs" / "env-00", dest)
    cluster = dest / "values" / "cluster-vars.yaml"
    original = cluster.read_text(encoding="utf-8")
    seeded = original.replace("dns_suffix: env-00.example", "dns_suffix: Home_Lab", 1)
    assert seeded != original
    cluster.write_text(seeded, encoding="utf-8")
    host_calls = _block_host_calls(module, monkeypatch)
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)

    with pytest.raises(Refused) as excinfo:
        module.run(["--env", "env-00", "cp-1", "--login-user", "ubuntu"])
    assert "dns_suffix" in str(excinfo.value)
    assert host_calls == []


# ssh as the node answers it: key login and sudo work, the control plane's name is found, the clock is synced. ssh -G lists
# the keys it offers, in its own order. Each remote command is logged after its user and host.
_SSH = """#!/bin/sh
[ "$1" = -G ] && { echo "identityfile $HOME/.ssh/id_rsa"; echo "identityfile $HOME/.ssh/id_ed25519"; exit 0; }
while [ $# -gt 2 ]; do shift; done
echo "$1 $2" >> "$HOME/ssh.log"
case "$2" in getent*) echo "192.0.2.10 STREAM cp-1" ;; timedatectl*) echo yes ;; esac
"""


@pytest.mark.parametrize(
    ("host", "recorded", "per_host", "keys", "user", "key"),
    [
        pytest.param("cp-1", None, None, ["id_rsa"], "ubuntu", "id_rsa", id="control-plane-by-the-schemas-default"),
        pytest.param("wk-1", "ops", None, ["id_rsa", "id_ed25519"], "ops", "id_ed25519", id="agent-by-the-envs-user"),
        pytest.param("wk-1", "ops", "alice", ["id_ed25519"], "alice", "id_ed25519", id="agent-by-its-own-user"),
    ],
)
def test_prep_asks_for_the_user_and_the_host_key_alone_and_writes_nothing_to_the_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, host: str, recorded: str | None, per_host: str | None, keys: list[str],
    user: str, key: str
) -> None:
    """prep asks or does more on the node than jarvis node apply needs, writes to the env, or readies another user, key or control plane than the env and ssh name."""
    module = _load()
    _ssh_user_env(tmp_path / "lab", recorded, per_host)
    home, bin_dir = tmp_path / "home", tmp_path / "bin"
    (home / ".ssh").mkdir(parents=True)
    for name in keys:
        (home / ".ssh" / name).write_text("private\n", encoding="utf-8")
        (home / ".ssh" / f"{name}.pub").write_text(f"ssh-test {name}\n", encoding="utf-8")
    fake_tool(bin_dir, "ssh", _SSH)
    fake_tool(bin_dir, "ssh-keyscan", '#!/bin/sh\necho "$3 ssh-ed25519 AAAA"\n')
    fake_tool(bin_dir, "ssh-copy-id", '#!/bin/sh\necho "$4 $5" > "$HOME/copied"\n')
    fake_tool(bin_dir, "ansible-playbook", '#!/bin/sh\ncp "${5#@}" "$HOME/play-vars.json"\n')
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SOPS_AGE_KEY_FILE", str(tmp_path / "lab" / ".age" / "keys.txt"))
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path / "lab")
    monkeypatch.setattr(module, "assert_host_resolves", lambda _host: None)
    asked, answers = [], ["", "y"]
    monkeypatch.setattr("builtins.input", lambda text: asked.append(text) or answers.pop(0))
    before = {path: path.read_bytes() for path in (tmp_path / "lab").rglob("*") if path.is_file()}

    module.run(["--env", "env-new", host, "--login-user", "login"])

    assert asked == [f"Use {user} as the Ansible user? [Y/n] ", "Add this host key to known_hosts? [y/N] "]
    assert (home / "copied").read_text(encoding="utf-8") == f"{home}/.ssh/{key}.pub login@{host}\n"
    assert json.loads((home / "play-vars.json").read_text(encoding="utf-8")) == {
        "ansible_user": "login", "prep_user": user, "prep_key": f"ssh-test {key}"}
    server = [] if host == "cp-1" else ["getent ahosts cp-1"]
    assert (home / "ssh.log").read_text(encoding="utf-8").splitlines() == [f"login@{host} sudo -n true", *(f"{user}@{host} {command}" for command in (
        "true", "sudo -n true", *server, "timedatectl show -p NTPSynchronized --value"))]
    assert {path: path.read_bytes() for path in (tmp_path / "lab").rglob("*") if path.is_file()} == before
    assert capsys.readouterr().out.splitlines()[-1] == f"PASS {host} is ready for jarvis node apply."


def test_a_no_to_the_host_key_leaves_no_new_ssh_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """On a machine with no SSH key, prep makes one before the operator has said no to the node's host key, so its refusal comes after a change."""
    module = _load()
    _ssh_user_env(tmp_path / "lab", None)
    (home := tmp_path / "home").mkdir()
    fake_tool(tmp_path / "bin", "ssh", _SSH)
    fake_tool(tmp_path / "bin", "ssh-keyscan", '#!/bin/sh\necho "$3 ssh-ed25519 AAAA"\n')
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SOPS_AGE_KEY_FILE", str(tmp_path / "lab" / ".age" / "keys.txt"))
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path / "lab")
    monkeypatch.setattr(module, "assert_host_resolves", lambda _host: None)
    monkeypatch.setattr("builtins.input", lambda text: "n" if "host key" in text else "y")
    with pytest.raises(Refused, match="^host key was not accepted$"):
        module.run(["--env", "env-new", "wk-1", "--login-user", "login"])
    assert list(home.iterdir()) == []


@pytest.mark.parametrize(
    ("recorded", "per_host", "refusal"),
    [
        pytest.param("ops", None, "ssh_user is ops; for another, set ssh_user on that host in inventory/hosts.yml", id="recorded"),
        pytest.param(None, None, "ssh_user is ubuntu; for another, set ssh_user on that host in inventory/hosts.yml", id="schema-default"),
        pytest.param("ops", "alice", "ssh_user is alice; for another, change ssh_user on that host in inventory/hosts.yml", id="per-host"),
    ],
)
def test_run_refuses_a_different_ansible_user_before_any_host_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recorded: str | None, per_host: str | None, refusal: str
) -> None:
    """A no to the env's Ansible user is asked more, or stops prep after a host step or without saying where to set another."""
    module = _load()
    _ssh_user_env(tmp_path, recorded, per_host)
    host_calls = _block_host_calls(module, monkeypatch)
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)
    monkeypatch.setattr("sys.stdin", io.StringIO("n\n"))

    with pytest.raises(Refused) as raised:
        module.run(["--env", "env-new", "wk-1", "--login-user", "other"])
    assert (str(raised.value), host_calls) == (refusal, [])


@pytest.mark.parametrize(
    ("tool", "exits", "error"),
    [
        pytest.param("ssh-keyscan", 1, WrongEnvironment, id="no-host-key"),
        pytest.param("ssh-copy-id", 1, WrongEnvironment, id="login-refused"),
        pytest.param("ansible-playbook", 4, WrongEnvironment, id="play-cannot-reach-it"),
        pytest.param("ansible-playbook", 2, EnvError, id="play-fails"),
    ],
)
def test_a_node_out_of_reach_is_no_failed_step(node: Path, monkeypatch: pytest.MonkeyPatch, tool: str, exits: int, error: type[EnvError]) -> None:
    """prep exits for a node it can't reach or log in to as for a step that failed there, or the other way round."""
    module = _load()
    fake_tool(node, tool, f"#!/bin/sh\nexit {exits}\n")
    monkeypatch.setenv("PATH", f"{node}{os.pathsep}{os.environ['PATH']}")
    step = {"ssh-keyscan": lambda: module.scan_host_keys("node1"),
            "ssh-copy-id": lambda: module.copy_login_key("login", "node1", Path("id.pub")),
            "ansible-playbook": lambda: module.run_prep_play("login", "node1", user="ops", pubkey="ssh-test key")}[tool]
    with pytest.raises(EnvError) as raised:
        step()
    assert type(raised.value) is error


def test_missing_age_keygen_exits_before_host_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """age-keygen is required before any host call."""
    module = _load()
    real_which = module.shutil.which

    def which(name: str) -> str | None:
        if name == "age-keygen":
            return None
        return real_which(name)

    host_calls = _block_host_calls(module, monkeypatch)
    monkeypatch.setattr(module.shutil, "which", which)

    with pytest.raises(WrongEnvironment, match="age-keygen"):
        module.run(["--env", "env-00", "cp-1", "--login-user", "ubuntu"])
    assert host_calls == []
