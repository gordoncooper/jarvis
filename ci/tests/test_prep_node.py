"""prep-node env edits, DNS fail-fast, host keys, and age keys."""

from __future__ import annotations

import importlib
import io
import os
import shutil
import subprocess
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from ansible_role_proof import fake_tool
from conftest import require_cli

from support import REPO_ROOT, RUN_MODULE, sample_root

_HOSTS = """\
# inventory header
all:
  hosts:
    cp-1: # primary
      node_roles: [control_plane]
      k3s_kubelet_kube_reserved: cpu=500m
    wk-1:
      # leave this comment
      node_roles: [workers, edge]
"""

_HOSTS_RENAMED = """\
# inventory header
all:
  hosts:
    node-a: # primary
      node_roles: [control_plane]
      k3s_kubelet_kube_reserved: cpu=500m
    wk-1:
      # leave this comment
      node_roles: [workers, edge]
"""

_CLUSTER = """\
# cluster header
time_zone: Etc/UTC
ssh_user: example # the login
backup_path: /var/lib/jarvis/backup
"""


def _load() -> ModuleType:
    return importlib.import_module("jarvis.node.prep")


def test_env_update_renames_host_and_keeps_comments(tmp_path: Path) -> None:
    """The rename keeps every comment and changes nothing else; a second run writes nothing."""
    module = _load()
    env = tmp_path / "envs" / "env-test"
    inventory = env / "inventory" / "hosts.yml"
    cluster = env / "values" / "cluster-vars.yaml"
    for path, text in ((inventory, _HOSTS), (cluster, _CLUSTER)):
        path.parent.mkdir(parents=True)
        path.write_text(text, encoding="utf-8")

    assert module.apply_env_edits(tmp_path, "env-test", "cp-1", "node-a", "example")

    after = {inventory: _HOSTS_RENAMED, cluster: _CLUSTER}
    assert {path: path.read_text(encoding="utf-8") for path in after} == after
    mtimes = {path: path.stat().st_mtime_ns for path in after}

    assert not module.apply_env_edits(tmp_path, "env-test", "node-a", "node-a", "example")

    assert {path: path.read_text(encoding="utf-8") for path in after} == after
    assert {path: path.stat().st_mtime_ns for path in after} == mtimes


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


def test_the_recorded_ssh_user_is_kept_on_every_node(tmp_path: Path) -> None:
    """jarvis init records ssh_user; prep keeps it, on the first node and each later one."""
    module = _load()
    cluster = _copy_example_env(tmp_path) / "values" / "cluster-vars.yaml"
    before = cluster.read_text(encoding="utf-8")
    module.apply_env_edits(tmp_path, "env-new", "cp-1", "cp-1", "example")
    module.apply_env_edits(tmp_path, "env-new", "wk-1", "wk-1", "example")
    assert cluster.read_text(encoding="utf-8") == before


@pytest.mark.parametrize(
    ("per_host", "refusal"), [(None, "set ssh_user on that host"), ("alice", "change ssh_user on that host")],
    ids=["env-record", "host-record"],
)
def test_apply_env_edits_refuses_a_different_ssh_user(tmp_path: Path, per_host, refusal: str) -> None:
    """Write-time backstop: a recorded ssh_user, the env's or the host's, is not overwritten."""
    module = _load()
    cluster = _ssh_user_env(tmp_path, "example", per_host)
    hosts = cluster.parents[1] / "inventory" / "hosts.yml"
    before = cluster.read_text(encoding="utf-8"), hosts.read_text(encoding="utf-8")
    with pytest.raises(module.PrepError, match=refusal):
        module.apply_env_edits(tmp_path, "env-new", "wk-1", "wk-1", "other")
    assert (cluster.read_text(encoding="utf-8"), hosts.read_text(encoding="utf-8")) == before


@pytest.mark.parametrize(("written", "recorded"), [('"ops"', "ops"), ("", None)], ids=["quoted", "empty"])
def test_recorded_ssh_user_is_the_scalar_or_none(tmp_path: Path, written: str, recorded) -> None:
    """A quoted ssh_user is the user, not the quotes; an empty one is the schema default."""
    module = _load()
    _ssh_user_env(tmp_path, written)
    assert module.recorded_ssh_user(tmp_path, "env-new") == recorded
    assert module.effective_ssh_user(tmp_path, "env-new") == (recorded or module.DEFAULT_SSH_USER)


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
    ("host", "message"),
    [
        ("prep-node-does-not-resolve.invalid", "does not resolve on this machine\nNothing was changed."),
        ("localhost", "not a host in the inventory"),
    ],
    ids=["does-not-resolve", "not-in-inventory"],
)
def test_a_host_that_does_not_resolve_or_is_not_listed_exits_before_any_change(host: str, message: str) -> None:
    before = _host_state()
    result = subprocess.run(
        [*RUN_MODULE, "jarvis.node.prep", "--env", "env-00", host, "--login-user", "tester"],
        cwd=REPO_ROOT,
        env={**os.environ, "INSTANCE": str(sample_root()), "SOPS_AGE_KEY_FILE": str(sample_root() / ".age" / "keys.txt")},
        input="\n", capture_output=True, text=True, timeout=30, check=False,
    )  # fmt: skip
    assert result.returncode != 0
    assert all(line in result.stderr for line in message.splitlines())
    assert _host_state() == before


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
        with pytest.raises(module.PrepError, match=refusal):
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
    monkeypatch.setattr(_load(), "batch_ssh", lambda _user, _host, remote, *, stdin=None: subprocess.run(
        ["bash", "-c", remote], env=env, input=stdin, capture_output=True, text=True, check=False))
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
        with pytest.raises(module.PrepError, match="proof failed"):
            module.proof("ops", "wk-1.example", server)
    named = [line for line in capsys.readouterr().out.splitlines() if "cp-1.example" in line]
    assert named == ([] if server is None else [f"{'PASS' if passes else 'FAIL'}  cp-1.example resolves on the node, and not to itself"])


@pytest.mark.parametrize(("host", "server"), [("wk-1", "cp-1"), ("cp-1", None)], ids=["agent", "control-plane"])
def test_run_proves_the_control_planes_name_on_every_other_node(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host: str,
                                                                server: str | None) -> None:
    """prep checks no agent for its control plane's name, or asks the control plane for its own."""
    module = _load()
    _ssh_user_env(tmp_path, "ops")
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)
    _accept_default_ansible_user(module, monkeypatch)
    _stub_host_steps(module, monkeypatch, hostname=host)
    proven: list[tuple] = []
    monkeypatch.setattr(module, "proof", lambda *args: proven.append(args))
    module.run(["--env", "env-new", host, "--login-user", "ops"])
    assert proven == [("ops", host, server)]


@pytest.mark.parametrize(
    ("password", "keyboard", "asks"),
    [("no", "no", False), ("no", "yes", True), ("yes", "no", True)], ids=["both-off", "keyboard-on", "password-on"],
)
def test_ssh_passwords_are_off_only_when_sshd_takes_neither_kind(node: Path, monkeypatch: pytest.MonkeyPatch, password: str,
                                                                 keyboard: str, asks: bool) -> None:
    """prep calls SSH password login off while sshd still takes passwords, by either name."""
    module = _load()
    fake_tool(node, "sshd", f"#!/bin/sh\necho port 22\necho passwordauthentication {password}\necho kbdinteractiveauthentication {keyboard}\n")
    asked: list[str] = []
    monkeypatch.setattr(module, "confirm", lambda question, **_: bool(asked.append(question)))
    module.offer_ssh_passwords_off("ops", "wk-1.example")
    assert asked == (["Turn off SSH password login?"] if asks else [])


def test_sshd_dropin_turns_off_password_login_only() -> None:
    assert _load().sshd_password_off() == "PasswordAuthentication no\nKbdInteractiveAuthentication no\n"


def test_clock_synced_is_yes_only() -> None:
    module = _load()
    assert module.clock_synced("yes\n")
    assert not module.clock_synced("no\n")
    assert not module.clock_synced("")


def test_unsynced_clock_prompt_defaults_to_no(monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load()
    prompts: list[tuple[str, bool]] = []

    def fake_batch(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess([], 0, "no\n", "")

    def fake_confirm(question: str, default_yes: bool = False) -> bool:
        prompts.append((question, default_yes))
        return False

    monkeypatch.setattr(module, "batch_ssh", fake_batch)
    monkeypatch.setattr(module, "confirm", fake_confirm)
    with pytest.raises(module.PrepError, match="clock is not synced"):
        module.check_clock("user", "host.example")
    assert prompts == [("Continue with the clock unsynced?", False)]


def test_a_question_asked_with_no_terminal_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    """prep run with no terminal stops without saying what it wanted to ask."""
    module = _load()
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    with pytest.raises(module.PrepError) as raised:
        module.confirm("Add this host key to known_hosts?")
    assert str(raised.value) == "needs a terminal to ask: Add this host key to known_hosts? [y/N]"


def test_inventory_name_keeps_the_connected_domain() -> None:
    module = _load()
    assert module.inventory_name("node.example", "other") == "other.example"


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


def test_show_git_diff_does_not_page(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    module = _load()
    seen: dict[str, list[str]] = {}
    real_run = subprocess.run

    def fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        # module.subprocess is the shared module: git_env's cached probe of git's variables runs through it too.
        if argv[:2] == ["git", "rev-parse"]:
            return real_run(argv, **kwargs)
        seen["argv"] = list(argv)
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    module.show_git_diff(tmp_path, "env-test")
    assert seen["argv"][:3] == ["git", "--no-pager", "diff"]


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


def test_a_key_among_the_recipients_passes_and_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The working key is one of the env's recipients (with the recovery key beside it)."""
    module = _load()
    repo, _key, public = _keyed_env(tmp_path, monkeypatch, recipients="{public},age1" + "q" * 58)
    before = {path: path.read_bytes() for path in repo.rglob("*") if path.is_file()}
    module.check_age_key(repo, "env-test")
    assert f"Age public key: {public}" in capsys.readouterr().out
    assert {path: path.read_bytes() for path in repo.rglob("*") if path.is_file()} == before


def test_a_key_that_is_not_a_recipient_is_refused_and_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A mismatched age key deletes nothing and edits nothing, and points at the recovery."""
    module = _load()
    repo, _key, _public = _keyed_env(tmp_path, monkeypatch, recipients="age1" + "q" * 58)
    before = {path: path.read_bytes() for path in repo.rglob("*") if path.is_file()}
    with pytest.raises(module.PrepError, match="docs/secrets.md"):
        module.check_age_key(repo, "env-test")
    assert {path: path.read_bytes() for path in repo.rglob("*") if path.is_file()} == before


def test_a_missing_key_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load()
    repo, key, _public = _keyed_env(tmp_path, monkeypatch, recipients="{public}")
    key.unlink()
    with pytest.raises(module.PrepError, match="is missing; copy it here"):
        module.check_age_key(repo, "env-test")


def test_env_schema_checks_only_the_env_it_prepares(tmp_path: Path) -> None:
    """prep fails on another env's problems, such as its apps repository out of reach."""
    module = _load()
    shutil.copytree(sample_root(), tmp_path, dirs_exist_ok=True)
    shutil.copytree(tmp_path / "envs" / "env-00", tmp_path / "envs" / "other")
    module.run_env_schema(tmp_path, "env-00")
    with pytest.raises(module.PrepError, match="jarvis_env must match the env directory name"):
        module.run_env_schema(tmp_path, "other")


def test_env_schema_rejects_a_seeded_bad_copy(tmp_path: Path) -> None:
    """A seeded invalid copy of env-00 fails as PrepError, not a traceback."""
    module = _load()
    dest = tmp_path / "envs" / "env-00"
    shutil.copytree(sample_root() / "envs" / "env-00", dest)
    cluster = dest / "values" / "cluster-vars.yaml"
    original = cluster.read_text(encoding="utf-8")
    seeded = original.replace("time_zone: Etc/UTC", "time_zone: Not/A_Zone", 1)
    assert seeded != original
    cluster.write_text(seeded, encoding="utf-8")

    with pytest.raises(module.PrepError) as excinfo:
        module.run_env_schema(tmp_path, "env-00")
    message = str(excinfo.value)
    assert "time_zone" in message
    assert "Traceback" not in message
    assert "FileNotFoundError" not in message


def test_env_schema_oserror_is_prep_error(tmp_path: Path) -> None:
    """An unreadable values file is a PrepError message, not a traceback."""
    if os.geteuid() == 0:
        pytest.skip("root bypasses file mode 000")
    module = _load()
    shutil.copytree(sample_root() / "envs" / "env-00", tmp_path / "envs" / "env-00")
    values = tmp_path / "envs" / "env-00" / "values" / "cluster-vars.yaml"
    values.chmod(0)
    with pytest.raises(module.PrepError) as excinfo:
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


def _stub_host_steps(
    module: ModuleType, monkeypatch: pytest.MonkeyPatch, *, hostname: str = "cp-1"
) -> list[str]:
    """Replace every host-touching run() step. Returns the names that were called."""
    called: list[str] = []

    def track(name: str, ret: object = None):
        def _fn(*_args: object, **_kwargs: object) -> object:
            called.append(name)
            return ret

        return _fn

    real_schema = module.run_env_schema

    def schema(repo: Path, env: str) -> None:
        called.append("run_env_schema")
        if called.count("run_env_schema") == 1:
            real_schema(repo, env)

    monkeypatch.setattr(module, "run_env_schema", schema)
    monkeypatch.setattr(module, "assert_host_resolves", track("assert_host_resolves"))
    monkeypatch.setattr(module, "ensure_public_key", track("ensure_public_key", Path("/tmp/id.pub")))
    monkeypatch.setattr(module, "public_key_text", track("public_key_text", "ssh-ed25519 AAAA"))
    monkeypatch.setattr(module, "ensure_host_key", track("ensure_host_key"))
    monkeypatch.setattr(module, "copy_login_key", track("copy_login_key"))
    monkeypatch.setattr(module, "choose_hostname", track("choose_hostname", (hostname, None)))
    monkeypatch.setattr(module, "run_prep_play", track("run_prep_play"))
    monkeypatch.setattr(module, "proof", track("proof"))
    monkeypatch.setattr(module, "offer_ssh_passwords_off", track("offer_ssh_passwords_off"))
    monkeypatch.setattr(module, "check_clock", track("check_clock"))
    monkeypatch.setattr(module, "check_age_key", track("check_age_key"))
    monkeypatch.setattr(module, "show_git_diff", track("show_git_diff"))
    return called


def _accept_default_ansible_user(module: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, "confirm", lambda *_args, **_kwargs: True)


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

    with pytest.raises(module.PrepError) as excinfo:
        module.run(["--env", "env-00", "cp-1", "--login-user", "ubuntu"])
    assert "dns_suffix" in str(excinfo.value)
    assert host_calls == []


@pytest.mark.parametrize(
    ("recorded", "per_host", "host", "login", "kept"),
    [
        ("example", None, "cp-1", "ubuntu", "example"),  # first node: init's record, whatever the login
        ("ops", "alice", "wk-1", "ubuntu", "ops"),  # a per-host ssh_user is that host's user
        ("ops", None, "wk-1", "ubuntu", "ops"),  # a later node keeps the record when the login differs
        ("ops", None, "wk-1", "ops", "ops"),
        (None, None, "cp-1", "ops", "ubuntu"),  # a missing key is the schema default, and is kept
    ],
    ids=["init-record", "per-host", "later-node", "same-login", "schema-default"],
)
def test_run_keeps_the_recorded_ansible_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, recorded, per_host, host: str, login: str, kept: str
) -> None:
    """prep changes a recorded Ansible user, or says it recorded the host where the env already held everything."""
    module = _load()
    cluster = _ssh_user_env(tmp_path, recorded, per_host)
    before = cluster.read_text(encoding="utf-8")
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)
    _accept_default_ansible_user(module, monkeypatch)
    called = _stub_host_steps(module, monkeypatch, hostname=host)

    module.run(["--env", "env-new", host, "--login-user", login])

    assert module.recorded_ssh_user(tmp_path, "env-new") == kept
    assert module.host_ssh_user(tmp_path, "env-new", host) == per_host
    if recorded is not None:
        assert cluster.read_text(encoding="utf-8") == before
    ended = capsys.readouterr().out.splitlines()[-1]
    assert ended == (f"PASS {host} is ready. Nothing to record: the env already lists it." if recorded else
                     "Recorded the host in the env. Not committed.")  # fmt: skip
    assert "assert_host_resolves" in called


@pytest.mark.parametrize(
    ("recorded", "host", "asked"), [("ops", "wk-1", "other"), (None, "cp-1", "ops")],
    ids=["recorded", "schema-default"],
)
def test_run_refuses_a_different_ansible_user_before_any_host_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recorded, host: str, asked: str
) -> None:
    module = _load()
    cluster = _ssh_user_env(tmp_path, recorded)
    before = cluster.read_text(encoding="utf-8")
    host_calls = _block_host_calls(module, monkeypatch)
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(module, "confirm", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(module, "prompt", lambda *_args, **_kwargs: asked)

    with pytest.raises(module.PrepError, match="set ssh_user on that host"):
        module.run(["--env", "env-new", host, "--login-user", asked])
    assert host_calls == []
    assert cluster.read_text(encoding="utf-8") == before


def test_a_new_env_reaches_the_host_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An env as init writes it does not refuse a real login; host checks are what run next."""
    module = _load()
    _copy_example_env(tmp_path)
    monkeypatch.setenv("SOPS_AGE_KEY_FILE", str(tmp_path / ".age" / "keys.txt"))
    host_calls: list[str] = []

    def stop(*_args: object, **_kwargs: object) -> None:
        host_calls.append("assert_host_resolves")
        raise module.PrepError("stopped after pre-host")

    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)
    _accept_default_ansible_user(module, monkeypatch)
    monkeypatch.setattr(module, "assert_host_resolves", stop)

    with pytest.raises(module.PrepError, match="stopped after pre-host"):
        module.run(["--env", "env-new", "cp-1", "--login-user", "ubuntu"])
    assert host_calls == ["assert_host_resolves"]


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

    with pytest.raises(module.PrepError, match="age-keygen"):
        module.run(["--env", "env-00", "cp-1", "--login-user", "ubuntu"])
    assert host_calls == []


def test_run_calls_full_schema_after_host_steps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After host edits, run() still applies the full env schema."""
    module = _load()
    _copy_example_env(tmp_path, "env-00")
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)
    _accept_default_ansible_user(module, monkeypatch)
    _stub_host_steps(module, monkeypatch)
    schema_runs: list[Path] = []

    def track_schema(repo: Path, env: str) -> None:
        schema_runs.append(repo)
        if len(schema_runs) == 1:
            module.validate_one_env(repo, env)
            return
        raise module.PrepError("full schema failed")

    monkeypatch.setattr(module, "run_env_schema", track_schema)
    monkeypatch.setattr(module, "apply_env_edits", lambda *_a, **_k: True)

    with pytest.raises(module.PrepError, match="full schema failed"):
        module.run(["--env", "env-00", "cp-1", "--login-user", "ubuntu"])
    assert len(schema_runs) == 2


