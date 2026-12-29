"""jarvis init and jarvis env add: a new instance repo, and a new env in one, valid as written."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
import yaml
from ansible_role_proof import fake_tool

from jarvis.cli import core as cli_core
from jarvis.cli import init
from jarvis.cli import main as cli
from jarvis.env import scaffold, validate
from jarvis.env.runtime import EnvError, Misused, Refused
from jarvis.schema import values as _values
from jarvis.secrets import age
from support import REPO_ROOT, checks_without_charts, git, marker_sops, no_match

CORE = ("https://github.com/example-owner/example-core", "v0.5.0")
_DNS_SUFFIX = _values.schema(_values.CLUSTER_VARS)["properties"]["dns_suffix"]
_HOST_NAME = _values.schema("hosts")["properties"]["all"]["properties"]["hosts"]["propertyNames"]


@pytest.fixture
def controller(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A controller home with no age key yet; init's environment changes are undone after."""
    home = tmp_path / "home"
    home.mkdir()
    # The download cache stays the real one, so the chart renders reuse it.
    monkeypatch.setenv("XDG_CACHE_HOME", os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache"))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("SOPS_AGE_KEY_FILE", raising=False)
    monkeypatch.chdir(tmp_path)
    return home


def _init(tmp_path: Path, *extra: str) -> tuple[int, Path]:
    dest = tmp_path / "lab"
    code = init.run_init(
        [str(dest), "--env", "home", "--domain", "home.lan", "--repo-url", "ssh://git@github.com/me/lab",
         "--node", "node1.home.lan", "--ssh-user", "ops", *extra],
        CORE,
    )  # fmt: skip
    return code, dest


def _validate(instance: Path, env: str, *, charts: bool = True) -> int:
    """jarvis validate's checks of one env, in this process."""
    os.environ.update(INSTANCE=str(instance), ENVS=env)
    return validate.main([] if charts else [f"--only={name}" for name in checks_without_charts()])


def test_init_writes_an_instance_that_passes_every_check(tmp_path: Path, controller: Path, capsys) -> None:
    """An instance fresh from init fails jarvis validate, sets a key core has a default for, or the devcontainer or agent kit is written other than as asked."""
    code, dest = _init(tmp_path)
    out = capsys.readouterr().out
    assert set(yaml.safe_load((dest / "envs" / "home" / "values" / "cluster-vars.yaml").read_text(encoding="utf-8"))) == {
        "jarvis_env", "dns_suffix", "ssh_user", "age_key_file", "flux_git_repo_url", "flux_git_ref", "core_git_repo_url", "core_git_ref"}
    assert code == 0 and "jarvis node prep node1.home.lan" in out and "ssh-ed25519 " in out
    git(dest, "add", "-A")
    git(dest, "commit", "--no-verify", "-qm", "home")
    assert _validate(dest, "home") == 0, capsys.readouterr().out
    for path in (".sops.yaml", "README.md", "renovate.json", ".github/workflows/ci.yml", "envs/home/ca.crt",
                 "envs/home/secrets/k3s-token.sops.yaml", "envs/home/secrets/flux-deploy-key.sops.yaml",
                 "envs/home/flux/sync.yaml", ".git/hooks/pre-commit", ".devcontainer/devcontainer.json"):  # fmt: skip
        assert (dest / path).is_file(), path
    assert os.access(dest / ".devcontainer/setup.sh", os.X_OK)
    assert [name for name in ("AGENTS.md", "CLAUDE.md", ".claude", ".cursor") if (dest / name).exists()] == []


def test_init_names_each_feature_file_to_seal(tmp_path: Path, controller: Path, capsys) -> None:
    """init's next steps miss a listed feature's file to seal and its command, or name one for an unlisted feature."""
    code, dest = _init(tmp_path, "--feature", "alerts", "--feature", "app-dns")
    steps = capsys.readouterr().out.split("\nNext:\n", 1)[1].splitlines()
    assert code == 0 and steps == [
        "  1. Add this read-only deploy key to the repository on your forge (write access off):", steps[1],
        "  2. Seal envs/home/secrets/alerts-notify.sops.yaml, as core/feature/alerts/CONTRACT.md says:"
        " jarvis secrets encrypt --env home --name alerts-notify <manifest>",
        "  3. Prepare the node: jarvis node prep node1.home.lan",
        "  4. Commit and push: git add -A && git commit -m 'home: first cluster'"
        " && git remote add origin ssh://git@github.com/me/lab && git push -u origin main",
        "  5. jarvis up"]
    assert _validate(dest, "home", charts=False) == 1
    assert [line for line in capsys.readouterr().out.splitlines() if line.startswith("  ")] == [
        "  home: values/switches.yaml lists alerts, missing required file envs/home/secrets/alerts-notify.sops.yaml;"
        " seal it with jarvis secrets encrypt --env home --name alerts-notify <manifest>"]


def test_secrets_open_with_the_working_key_and_the_recovery_key(tmp_path: Path, controller: Path, capsys) -> None:
    """A secret doesn't open with both the working and recovery keys, or the recovery key's private half is written somewhere."""
    code, dest = _init(tmp_path)
    assert code == 0
    out = capsys.readouterr().out
    secret = next(line.strip() for line in out.splitlines() if line.strip().startswith("AGE-SECRET-KEY-"))
    working = age.public_key(controller / ".config" / "sops" / "age" / "keys.txt")
    keys = age.recipients(dest / ".sops.yaml", "home")
    assert keys[0] == working and len(keys) == 2
    on_disk = [path for path in dest.rglob("*") if path.is_file() and secret in path.read_text(errors="ignore")]
    assert on_disk == []
    recovery = tmp_path / "recovery.txt"
    recovery.write_text(secret + "\n", encoding="utf-8")
    recovery.chmod(0o600)
    (tmp_path / "empty").mkdir()
    token = dest / "envs" / "home" / "secrets" / "k3s-token.sops.yaml"
    assert [_opens(key_file, token, tmp_path / "empty") for key_file in (controller / ".config" / "sops" / "age" / "keys.txt", recovery)] == [True, True]


def test_init_refuses_a_folder_that_is_not_empty(tmp_path: Path, controller: Path, capsys) -> None:
    """init makes a new instance repo in a folder that holds something, gives a traceback for a file, or touches either."""
    (tmp_path / "file").write_text("mine\n", encoding="utf-8")
    assert (init.run_init([str(tmp_path / "file")], CORE), capsys.readouterr().out) == (
        3, f"REFUSE init: {tmp_path / 'file'} is not an empty folder\n")
    (tmp_path / "lab").mkdir()
    (tmp_path / "lab" / "notes.txt").write_text("mine\n", encoding="utf-8")
    code, dest = _init(tmp_path)
    assert (code, capsys.readouterr().out) == (3, f"REFUSE init: {dest} is not an empty folder\n")
    assert sorted(path.name for path in dest.iterdir()) == ["notes.txt"]


@pytest.mark.parametrize("question", [pytest.param(lambda: init._ask(None, "the first env's name (--env)"), id="a-value-it-needs"),
                                      pytest.param(lambda: init._ssh_user(None), id="the-ssh-user")])
def test_ctrl_d_at_a_question_is_a_usage_error(monkeypatch: pytest.MonkeyPatch, question) -> None:
    """Ctrl-D at one of init's questions gives a traceback."""
    monkeypatch.setattr("sys.stdin", typed := io.StringIO(""))
    monkeypatch.setattr(typed, "isatty", lambda: True, raising=False)
    with pytest.raises(Misused, match="^needs a terminal to ask: the "):
        question()


def test_init_writes_nothing_when_a_tool_is_missing(tmp_path: Path, controller: Path, monkeypatch, capsys) -> None:
    """The tools are checked before the first write, so a missing one leaves nothing half made."""
    monkeypatch.setenv("PATH", str(tmp_path / "empty-bin"))
    code, dest = _init(tmp_path)
    assert (code, capsys.readouterr().out) == (4, "FAIL init: not on PATH: git, age-keygen, sops, ssh-keygen (run jarvis doctor)\n")
    assert not dest.exists()
    assert not (controller / ".config").exists()


def test_a_failed_sops_run_stops_init_with_one_fail_line(tmp_path: Path, controller: Path, monkeypatch, capsys) -> None:
    """A failed sops run makes init print a traceback or exit other than 4, or not name the file and sops's reason."""
    bin_dir, marker = marker_sops(tmp_path)
    # The fake sops stays first on PATH: the CLI would put the pinned CLIs before it.
    monkeypatch.setattr(cli, "activate_toolchain", lambda _core: None)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    code = cli.main(
        ["--core", str(REPO_ROOT), "init", str(tmp_path / "lab"), "--env", "home", "--domain", "home.lan", "--repo-url",
         "ssh://git@github.com/me/lab", "--node", "node1.home.lan", "--ssh-user", "ops", "--core-url", CORE[0], "--core-ref", CORE[1]],
    )  # fmt: skip
    assert (code, capsys.readouterr().err, marker.exists()) == (
        4, "FAIL init: sops could not encrypt envs/home/secrets/k3s-token.sops.yaml: exit status 99\n", True)


def test_a_given_recovery_recipient_is_used_and_nothing_is_printed(tmp_path: Path, controller: Path, capsys) -> None:
    """--recovery-recipient seals to that key and prints no private half; --no-ci writes no CI files."""
    _secret, public = age.new_key_in_memory()
    code, dest = _init(tmp_path, "--recovery-recipient", public, "--no-ci")
    assert code == 0
    assert age.recipients(dest / ".sops.yaml", "home")[1] == public
    assert "AGE-SECRET-KEY-" not in capsys.readouterr().out
    assert not (dest / "renovate.json").exists() and not (dest / ".github").exists()


def _files(*roots: Path) -> dict[Path, bytes]:
    """Every file under roots, by path."""
    return {path: path.read_bytes() for root in roots for path in root.rglob("*") if path.is_file()}


def _opens(key_file: Path, sealed: Path, empty: Path) -> bool:
    """sops opens sealed with key_file alone: sops also reads the key at its default path, so HOME is an empty folder."""
    env = {**os.environ, "SOPS_AGE_KEY_FILE": str(key_file), "HOME": str(empty), "XDG_CONFIG_HOME": str(empty)}
    return subprocess.run(["sops", "decrypt", str(sealed)], env=env, capture_output=True).returncode == 0


def _lab(dest: Path, *extra: str) -> int:
    return init.run_env_add(dest, ["lab", "--domain", "lab.lan", "--node", "n1.lab.lan", *extra], CORE)


def test_env_add_gives_the_env_its_own_keys_and_passes_the_env_checks(tmp_path: Path, controller: Path, capsys) -> None:
    """env add shares a working or recovery key with another env, writes the recovery key somewhere, seals by an operator's own rule, or fails the env checks."""
    code, dest = _init(tmp_path)
    assert code == 0
    rules = dest / ".sops.yaml"
    age.write_creation_rules(rules, [*age.creation_rules(rules), {"path_regex": ".*", "age": age.new_key_in_memory()[1]}])
    capsys.readouterr()
    assert _lab(dest) == 0
    out = capsys.readouterr().out
    # With several envs each command needs its --env.
    assert "jarvis node prep --env lab n1.lab.lan\n" in out and out.endswith("jarvis up --env lab\n")
    keys = controller / ".config" / "sops" / "age"
    values = yaml.safe_load((dest / "envs" / "lab" / "values" / "cluster-vars.yaml").read_text(encoding="utf-8"))
    assert (values["age_key_file"], oct((keys / "lab.txt").stat().st_mode & 0o777)) == ("~/.config/sops/age/lab.txt", "0o600")
    (secret,) = [line.strip() for line in out.splitlines() if line.strip().startswith("AGE-SECRET-KEY-")]
    lab, home = age.recipients(dest / ".sops.yaml", "lab"), age.recipients(dest / ".sops.yaml", "home")
    assert len(lab) == 2 and lab[0] == age.public_key(keys / "lab.txt") and not set(lab) & set(home)
    assert [path for path, data in _files(dest, controller).items() if secret.encode() in data] == []
    tokens = {env: dest / "envs" / env / "secrets" / "k3s-token.sops.yaml" for env in ("home", "lab")}
    (tmp_path / "empty").mkdir()
    (tmp_path / "recovery.txt").write_text(secret + "\n", encoding="utf-8")
    assert _opens(tmp_path / "recovery.txt", tokens["lab"], tmp_path / "empty")
    assert {(key, env): _opens(keys / key, tokens[env], tmp_path / "empty") for key in ("keys.txt", "lab.txt") for env in tokens} == {
        ("keys.txt", "home"): True, ("keys.txt", "lab"): False, ("lab.txt", "home"): False, ("lab.txt", "lab"): True}
    assert values["flux_git_repo_url"] == "ssh://git@github.com/me/lab" and values["flux_git_ref"] == "refs/heads/main"
    git(dest, "add", "-A")
    git(dest, "commit", "--no-verify", "-qm", "two")
    # The second env renders the same charts as the first, which test_init_writes_an_instance_that_passes_every_check checks.
    assert _validate(dest, "lab", charts=False) == 0, capsys.readouterr().out


@pytest.mark.parametrize(
    ("setup", "message"),
    [
        pytest.param(lambda dest, home: (["home"], {}), "envs/home already exists", id="name-taken"),
        pytest.param(lambda dest, home: scaffold.write_sops_rule(dest, "lab", age.recipients(dest / ".sops.yaml", "home")) or (["lab"], {}),
                     ".sops.yaml already has a creation rule for envs/lab/secrets/", id="rule-taken"),
        pytest.param(lambda dest, home: (["lab", "--age-key-file", str(home)], {}),
                     "the age key file {home} holds another env's key, a recipient of its rule in .sops.yaml; each env has its"
                     " own: pass another --age-key-file (default ~/.config/sops/age/lab.txt)", id="another-envs-working-key"),
        pytest.param(lambda dest, home: (["lab", "--recovery-recipient", "age1nope"], {}),
                     "--recovery-recipient 'age1nope' is not an X25519 age public key (age1...); age-keygen -pq=false makes one",
                     id="recovery-not-a-key"),
        pytest.param(lambda dest, home: (["lab", "--recovery-recipient", age.recipients(dest / ".sops.yaml", "home")[1]], {}),
                     "--recovery-recipient {recovery} is another env's recipient in .sops.yaml; each env has its own",
                     id="another-envs-recovery-key"),
        pytest.param(lambda dest, home: (["lab"], {"SOPS_AGE_KEY_FILE": str(home)}),
                     "SOPS_AGE_KEY_FILE ({home}) is not the age_key_file the env would record (~/.config/sops/age/lab.txt);"
                     " unset it, or pass the same path as --age-key-file", id="sops-age-key-file-set"),
        pytest.param(lambda dest, home: (["lab", "--domain", "lan"], {}),
                     "the schema refuses the env's values: values/cluster-vars.yaml: dns_suffix: {lan}",
                     id="domain-the-schema-refuses"),
    ],
)  # fmt: skip
def test_env_add_refuses_a_taken_name_or_another_envs_key_before_any_change(
    tmp_path: Path, controller: Path, monkeypatch: pytest.MonkeyPatch, capsys, setup, message: str
) -> None:
    """env add makes a key, prints one or writes a file before refusing a taken name, another env's key or a value the schema refuses, or exits for a taken name as for a value."""
    code, dest = _init(tmp_path)
    assert code == 0
    home = controller / ".config" / "sops" / "age" / "keys.txt"
    name_and_flags, environ = setup(dest, home)
    for key, value in environ.items():
        monkeypatch.setenv(key, value)
    before = _files(dest, controller)
    capsys.readouterr()
    # A row's flags come after the shared ones, so its --domain wins (argparse keeps the last).
    with pytest.raises(Refused if " already " in message else Misused) as raised:
        init.run_env_add(dest, ["--domain", "lab.lan", "--node", "n1.lab.lan", *name_and_flags], CORE)
    assert str(raised.value) == message.format(home=home, recovery=age.recipients(dest / ".sops.yaml", "home")[1],
                                               lan=no_match("lan", _DNS_SUFFIX))  # fmt: skip
    assert (_files(dest, controller), capsys.readouterr().out) == (before, "")


def test_env_add_of_a_removed_env_needs_the_flag_before_any_change(tmp_path: Path, controller: Path, capsys) -> None:
    """env add of an env git still holds secrets of makes a key or prints one before it refuses, or can't go on with --new-restic-password."""
    code, dest = _init(tmp_path)
    assert (code, _lab(dest)) == (0, 0)
    for args in (("add", "-A"), ("commit", "--no-verify", "-qm", "two"), ("rm", "-rq", "envs/lab"), ("commit", "--no-verify", "-qm", "one")):
        git(dest, *args)
    rules = yaml.safe_load((dest / ".sops.yaml").read_text(encoding="utf-8"))["creation_rules"]
    (dest / ".sops.yaml").write_text(yaml.safe_dump({"creation_rules": [rule for rule in rules if "envs/lab/" not in rule["path_regex"]]}), encoding="utf-8")
    (controller / ".config" / "sops" / "age" / "lab.txt").unlink()
    before = _files(dest, controller)
    capsys.readouterr()
    # A new command starts without it: init set it in this process.
    os.environ.pop("INSTANCE")
    with pytest.raises(Refused) as refused:
        _lab(dest)
    assert str(refused.value).endswith(", or run this again with --new-restic-password: the new password opens no existing repository")
    assert (_files(dest, controller), capsys.readouterr().out) == (before, "")
    assert _lab(dest, "--new-restic-password") == 0
    assert (dest / "envs" / "lab" / "secrets" / "backups-restic.sops.yaml").is_file()


def test_an_ssh_keygen_that_fails_is_a_failed_step(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A deploy key ssh-keygen can't make is told as a bad option, or without its reason."""
    fake_tool(tmp_path / "bin", "ssh-keygen", "#!/bin/sh\necho 'no space left' >&2\nexit 1\n")
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    with pytest.raises(EnvError) as failed:
        scaffold.deploy_key("home")
    assert (type(failed.value), str(failed.value)) == (EnvError, "ssh-keygen failed: no space left")


_REFUSED = "the schema refuses the env's values: inventory/hosts.yml: "


@pytest.mark.parametrize(
    ("nodes", "message"),
    [
        pytest.param(["cp:control_plane", "wk:workers,edge"], _REFUSED + "expected exactly one backup host, found 0", id="no-backup"),
        pytest.param(["a:control_plane,backup,edge,workers", "b:control_plane"],
                     _REFUSED + "expected exactly one control_plane host, found 2", id="two-control-planes"),
        pytest.param(["a:control_plane,backup,workers"], _REFUSED + "expected at least one edge host", id="no-edge"),
        pytest.param(["a", "b:workers"], "a: give its roles, <name>:<role>,<role> (--help lists them)", id="no-roles-beside-another"),
        pytest.param(["a:master"], _REFUSED + "all.hosts.a.node_roles.0: 'master' is not one of"
                     " ['backup', 'control_plane', 'edge', 'gpu', 'workers']", id="unknown-role"),
        pytest.param(["192.168.1.10"], _REFUSED + f"all.hosts: {no_match('192.168.1.10', _HOST_NAME)}", id="an-address"),
        pytest.param(["node_1"], _REFUSED + f"all.hosts: {no_match('node_1', _HOST_NAME)}", id="not-a-host-name"),
        pytest.param(["node1:control_plane,workers,backup,edge", "node1:control_plane,workers,backup,edge"],
                     "--node names node1 more than once", id="one-name-twice"),
        pytest.param(["#node"], _REFUSED + f"all.hosts: {no_match('#node', _HOST_NAME)}", id="yaml-of-its-own"),
    ],
)  # fmt: skip
def test_init_refuses_nodes_validate_refuses(nodes: list[str], message: str) -> None:
    """init writes nodes jarvis validate then refuses: a name that is none, an unknown role, or no whole cluster."""
    with pytest.raises(scaffold.ScaffoldError) as raised:
        spec = scaffold.EnvSpec(
            name="home", domain="home.lan", repo_url="https://github.com/me/lab", core_url=CORE[0], core_tag=CORE[1],
            nodes=[scaffold.Node.parse(text, only=len(nodes) == 1) for text in nodes],
        )  # fmt: skip
        spec.check()
    assert str(raised.value) == message


def test_a_lone_node_gets_every_role_but_gpu() -> None:
    """A lone node given no roles holds the whole cluster; gpu is never assumed."""
    assert scaffold.Node.parse("n1", only=True).roles == ("control_plane", "workers", "backup", "edge")


def test_a_key_path_sops_would_not_read_is_refused_before_anything_is_written(
    tmp_path: Path, controller: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """init seals to one key and records another when SOPS_AGE_KEY_FILE names a different file."""
    monkeypatch.setenv("SOPS_AGE_KEY_FILE", str(tmp_path / "other.txt"))
    with pytest.raises(scaffold.ScaffoldError) as raised:
        _init(tmp_path, "--age-key-file", str(tmp_path / "recorded.txt"))
    assert str(raised.value) == (
        f"SOPS_AGE_KEY_FILE ({tmp_path / 'other.txt'}) is not the age_key_file the env would record "
        f"({tmp_path / 'recorded.txt'}); unset it, or pass the same path as --age-key-file"
    )
    assert not any(path.exists() for path in (tmp_path / "lab", tmp_path / "other.txt", tmp_path / "recorded.txt"))


@pytest.mark.parametrize("domain", ["lan", "home.local"])
def test_init_refuses_a_domain_the_schema_refuses_before_anything_is_written(tmp_path: Path, controller: Path, domain: str) -> None:
    """init writes something before refusing a domain the schema refuses (mint would refuse its CA midway)."""
    with pytest.raises(scaffold.ScaffoldError) as raised:
        init.run_init([str(tmp_path / "lab"), "--env", "home", "--domain", domain, "--repo-url", "ssh://git@github.com/me/lab",
                       "--node", "node1.home.lan", "--ssh-user", "ops"], CORE)  # fmt: skip
    assert str(raised.value) == (
        f"the schema refuses the env's values: values/cluster-vars.yaml: dns_suffix: {no_match(domain, _DNS_SUFFIX)}")
    assert not (tmp_path / "lab").exists() and not (controller / ".config").exists()


def test_the_installed_cli_knows_its_own_release(monkeypatch: pytest.MonkeyPatch) -> None:
    """init pins a release other than the one the CLI was installed from (uv's PEP 610 record)."""

    class Dist:
        def read_text(self, name: str) -> str:
            assert name == "direct_url.json"
            return json.dumps({"url": "https://github.com/o/jarvis.git", "vcs_info": {"vcs": "git", "requested_revision": "v9.1.0"}})

    monkeypatch.setattr(cli_core, "distribution", lambda name: Dist())
    assert cli_core.own_release() == ("https://github.com/o/jarvis", "v9.1.0")


def test_with_examples_turns_on_the_example_apps_and_passes_the_env_checks(tmp_path: Path, controller: Path, capsys) -> None:
    """--with-examples leaves out app-hosting or an example app, reads them from another repository, or fails validate."""
    code, dest = _init(tmp_path, "--with-examples")
    assert code == 0
    switches = yaml.safe_load((dest / "envs/home/values/switches.yaml").read_text())
    assert "app-hosting" in switches["features"]
    assert (dest / "envs/home/values/apps.yaml").read_text() == scaffold.EXAMPLE_APPS.read_text()
    assert (dest / "envs/home/flux/generated/apps.yaml").is_file()
    # The sample instance turns on the same apps and renders their charts (ci/checks/sample-instance).
    assert _validate(dest, "home", charts=False) == 0, capsys.readouterr().out


def test_examples_that_do_not_render_stop_init_and_env_add_before_any_change(tmp_path: Path, controller: Path, monkeypatch: pytest.MonkeyPatch,
                                                                             capsys) -> None:
    """With the examples' repository out of reach, init or env add makes a key, prints one or writes a file before it fails."""
    code, dest = _init(tmp_path)
    assert code == 0
    before = _files(dest, controller)
    capsys.readouterr()
    empty = tmp_path / "apps"
    empty.mkdir()
    git(empty, "init", "-q")
    monkeypatch.setenv("APPS_REPO", str(empty))
    for run in (lambda: _lab(dest, "--with-examples"), lambda: _init(tmp_path / "second", "--with-examples")):
        with pytest.raises(Refused) as stopped:
            run()
        assert "no tag hello-web/" in str(stopped.value)
    assert (_files(dest, controller), (tmp_path / "second").exists(), capsys.readouterr().out) == (before, False, "")


def test_the_agent_kit_is_opt_in(tmp_path: Path, controller: Path) -> None:
    """--with-agents writes the kit without core's deny lists, or ignores an age key already on the controller."""
    working = age.create_key(controller / ".config" / "sops" / "age" / "keys.txt")
    code, dest = _init(tmp_path / "new", "--with-agents")
    assert code == 0 and age.recipients(dest / ".sops.yaml", "home")[0] == working
    assert (dest / "CLAUDE.md").read_text() == "@AGENTS.md\n" and (dest / "AGENTS.md").is_file()
    assert (dest / ".claude/settings.json").read_bytes() == (REPO_ROOT / ".claude/settings.json").read_bytes()
    assert (dest / ".cursor/cli.json").read_bytes() == (REPO_ROOT / ".cursor/cli.json").read_bytes()
    assert json.loads((dest / ".claude/settings.json").read_text())["permissions"]["deny"]


def test_the_wheel_builds_offline_and_holds_what_runs_outside_an_instance(tmp_path: Path) -> None:
    """The wheel needs the network to build, or leaves out something init copies or a command that runs outside an instance needs to show its options."""
    source = tmp_path / "src"
    for rel in filter(None, git(REPO_ROOT, "ls-files", "-z").split("\0")):
        if (REPO_ROOT / rel).is_file() and not (REPO_ROOT / rel).is_symlink():
            (source / rel).parent.mkdir(parents=True, exist_ok=True)
            (source / rel).write_bytes((REPO_ROOT / rel).read_bytes())
    offline = {**os.environ, "UV_OFFLINE": "1", "UV_CACHE_DIR": str(tmp_path / "cache")}
    built = subprocess.run(["uv", "build", "--wheel", "-q", "-o", str(tmp_path / "dist")], cwd=source, env=offline, capture_output=True, text=True)
    assert built.returncode == 0, built.stderr
    (wheel,) = (tmp_path / "dist").glob("*.whl")
    names = set(zipfile.ZipFile(wheel).namelist())
    installed = tmp_path / "installed"
    zipfile.ZipFile(wheel).extractall(installed)
    for command in ("init", "env add", "app check"):
        shown = subprocess.run([sys.executable, "-m", "jarvis.cli.main", *command.split(), "--help"], cwd=tmp_path, capture_output=True,
                               text=True, env={**os.environ, "PYTHONPATH": str(installed), "PYTHON_COLORS": "0"})  # fmt: skip
        assert (shown.returncode, shown.stderr) == (0, "") and shown.stdout.startswith(f"usage: jarvis {command} [-h]"), shown
    kit = {path.relative_to(REPO_ROOT).as_posix() for path in scaffold.KIT.rglob("*") if path.is_file() and "__pycache__" not in path.parts}
    assert kit and kit <= names, sorted(kit - names)


@pytest.mark.parametrize(
    ("tag", "moved_on", "uses"),
    [
        pytest.param("v1.0.0", False, "owner/core/.github/workflows/instance.yml@{commit} # v1.0.0", id="the-tag-init-runs"),
        pytest.param("v1.0.0", True, "owner/core/.github/workflows/instance.yml@{commit} # v1.0.0", id="a-commit-past-the-tag"),
        pytest.param("v2.0.0", False, "owner/core/.github/workflows/instance.yml@v2.0.0", id="a-tag-the-core-lacks"),
    ],
)
def test_the_ci_caller_pins_the_commit_its_tag_names_beside_the_tag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tag: str,
                                                                    moved_on: bool, uses: str) -> None:  # fmt: skip
    """The instance's CI caller follows the tag's name, so a moved tag changes its CI with no PR, or pins a commit the tag doesn't name."""
    core = tmp_path / "core"
    core.mkdir()
    for args in (("init", "-q", "-b", "main"), ("commit", "-q", "--allow-empty", "-m", "one"), ("tag", "-a", "v1.0.0", "-m", "v1.0.0")):
        git(core, *args)
    if moved_on:
        git(core, "commit", "-q", "--allow-empty", "-m", "two")
    monkeypatch.setattr(scaffold, "core_root", lambda: core)
    spec = scaffold.EnvSpec(name="home", domain="home.example", repo_url="https://github.com/owner/instance",
                            core_url="https://github.com/owner/core", core_tag=tag, nodes=[])  # fmt: skip
    called = [line.strip() for line in scaffold.ci_workflow(spec).splitlines() if line.strip().startswith("uses:")]
    assert called == ["uses: " + uses.format(commit=git(core, "rev-parse", "v1.0.0^{commit}"))]
