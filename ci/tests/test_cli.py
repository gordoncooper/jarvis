"""The jarvis CLI: run from an instance repo, for the env it names or the only one, at the core release that env pins."""

from __future__ import annotations

import fnmatch
import importlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import types
from datetime import UTC, datetime
from pathlib import Path

import pytest
import sample
import yaml

from jarvis.backups import drill, restore
from jarvis.checks import flux_build
from jarvis.cli import core as cli_core
from jarvis.cli import doctor, up
from jarvis.cli import main as cli
from jarvis.env import runtime, scaffold, validate
from jarvis.env.pin import pin_problem
from jarvis.features.app_hosting import checkout, remove
from jarvis.node import site
from jarvis.secrets import age_key_check, encrypt, mint, recipients
from jarvis.verify import run as verify
from support import REPO_ROOT, copy_sample, git, render_switches, sample_root, serve_as


def _repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    git(root, "init", "-q")
    return root


def _env(instance: Path, env: str, ref: str | None = None, url: str | None = None) -> Path:
    """envs/<env> in instance, its cluster-vars.yaml pinning core at ref (from url) when given."""
    values = instance / "envs" / env / "values"
    values.mkdir(parents=True, exist_ok=True)
    if ref:
        text = f"core_git_ref: {ref}\n" + (f"core_git_repo_url: {url}\n" if url else "")
        (values / "cluster-vars.yaml").write_text(text, encoding="utf-8")
    return values.parent


def _instance(tmp_path: Path, *envs: str) -> Path:
    root = tmp_path / "instance"
    for env in envs:
        _env(root, env)
    return _repo(root)


@pytest.fixture
def handed(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Path, list[str]]]:
    """An installed CLI's hand-offs to a core checkout, each recorded (checkout, argv) and ending the run."""
    handed: list[tuple[Path, list[str]]] = []
    monkeypatch.delenv(cli_core.DELEGATED_VAR, raising=False)
    monkeypatch.delenv(cli_core.UNPINNED_VAR, raising=False)

    def hand_off(checkout: Path, argv: list[str]) -> None:
        handed.append((checkout, argv))
        raise SystemExit(0)

    monkeypatch.setattr(cli_core, "hand_off", hand_off)
    return handed


@pytest.fixture
def core(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A core checkout at annotated tag v1.0.0; the CLI's own checkout becomes a folder git knows nothing of, so an env pinned to it hands off whatever checkout the suite runs in."""
    monkeypatch.setattr(cli_core, "PRODUCT_ROOT", tmp_path)
    repo = tmp_path / "core"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "file").write_text("one\n", encoding="utf-8")
    for args in (("add", "file"), ("commit", "-q", "-m", "one"), ("tag", "-a", "v1.0.0", "-m", "v1.0.0")):
        git(repo, *args)
    return repo


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        pytest.param(["render", "--check"], (None, None, ["render", "--check"]), id="none"),
        pytest.param(["--env", "lab", "render"], ("lab", None, ["render"]), id="env-before"),
        pytest.param(["render", "--env=lab", "--check"], ("lab", None, ["render", "--check"]), id="env-equals-between"),
        pytest.param(["--core", "/c", "verify", "--env", "lab"], ("lab", "/c", ["verify"]), id="core-before-env-after"),
    ],
)
def test_env_and_core_may_come_before_or_after_the_command(argv, expected) -> None:
    """--env and --core may come before or after the command, with = or a separate value."""
    assert cli.split_globals(argv) == expected


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        pytest.param(["render", "--env"], "--env needs a value", id="missing"),
        pytest.param(["--env", "a", "--env", "b", "render"], "--env given twice", id="repeated"),
    ],
)
def test_a_missing_or_repeated_global_is_a_usage_error(argv: list[str], message: str) -> None:
    """--env without a value, or given twice, is a usage error."""
    with pytest.raises(cli.UsageError) as raised:
        cli.split_globals(argv)
    assert str(raised.value) == message


def test_the_instance_is_the_git_repository_holding_envs(tmp_path: Path, capsys) -> None:
    """A command takes a folder above its git repository that holds envs/ for the instance."""
    root = _instance(tmp_path, "home")
    assert cli.find_instance(root / "envs" / "home" / "values") == root
    assert capsys.readouterr() == ("", "")
    other = _repo(tmp_path / "project")
    (other / "tools" / "envs").mkdir(parents=True)
    for start in (tmp_path, other / "tools"):
        with pytest.raises(cli.UsageError) as raised:
            cli.find_instance(start)
        assert str(raised.value) == "run jarvis from inside an instance repo (a git repository that holds envs/)"


def test_a_folder_git_cannot_read_is_the_instance_when_it_holds_envs(tmp_path: Path, monkeypatch, capsys, handed) -> None:
    """Where git cannot read the folder, the command stops, or doesn't take the nearest folder holding envs/ with one WARN, or the checkout it hands off to warns again."""
    plain = tmp_path / "plain"
    _env(plain, "home", "refs/tags/v9.9.9", "https://github.com/example/jarvis")
    broken = _env(tmp_path / "broken", "home")
    (broken.parent.parent / ".git").write_text(f"gitdir: {tmp_path / 'gone'}\n", encoding="utf-8")
    monkeypatch.setattr(cli_core, "checkout", lambda env_dir, ref, url: tmp_path / "cached")

    def warned(instance: Path, start: Path) -> str:
        said = subprocess.run(["git", "-C", str(start), "rev-parse", "--show-toplevel"], capture_output=True, text=True).stderr
        return f"WARN jarvis: git cannot read {start} ({said.splitlines()[0]}); going on in {instance}, which holds envs/\n"

    # Each run is a process of its own, which starts with nothing said.
    for instance, start in ((plain, plain / "envs" / "home"), (broken.parent.parent, broken / "values")):
        monkeypatch.delenv(cli.WALKED_VAR, raising=False)
        assert cli.find_instance(start) == instance
        assert capsys.readouterr() == ("", warned(instance, start))
    monkeypatch.chdir(plain / "envs")
    for argv in (["render", "--check"], ["render", "--help"], ["--core", str(tmp_path / "other-core"), "render", "--check"]):
        monkeypatch.delenv(cli.WALKED_VAR, raising=False)
        with pytest.raises(SystemExit):
            cli.main(argv)
        assert capsys.readouterr() == ("", warned(plain, plain / "envs"))
        # The checkout it hands off to, with what it inherits.
        assert (cli.find_instance(plain / "envs"), capsys.readouterr()) == (plain, ("", ""))
    # A parent of an older release hands off having said nothing and set nothing, so the checkout says it.
    monkeypatch.setenv(cli_core.DELEGATED_VAR, "1")
    monkeypatch.delenv(cli.WALKED_VAR)
    assert (cli.find_instance(plain / "envs"), capsys.readouterr()) == (plain, ("", warned(plain, plain / "envs")))
    assert handed == [(tmp_path / "cached", ["render", "--check"]), (tmp_path / "cached", ["--env", "home", "render", "--help"]),
                      (tmp_path / "other-core", ["render", "--check"])]


def test_the_env_is_implicit_only_when_there_is_one(tmp_path: Path) -> None:
    """--env is needed only when the repo holds several envs, and must name one of them."""
    assert cli.choose_env(_instance(tmp_path / "one", "home"), None) == "home"
    two = _instance(tmp_path / "two", "home", "lab")
    assert cli.choose_env(two, "lab") == "lab"
    for name, message in ((None, "this repo holds several envs; pass --env (home, lab)"),
                          ("nope", f"no env 'nope' in {two / 'envs'} (envs: home, lab)")):  # fmt: skip
        with pytest.raises(cli.UsageError) as raised:
            cli.choose_env(two, name)
        assert str(raised.value) == message


_POINTER = "Its options are those of the core release an env pins: run jarvis {} --help from inside an instance repo\n"
_UP = """  up                     doctor, validate, secrets mint, node apply, wait for Flux, verify

""" + _POINTER.format("up")


def test_usage_errors_exit_2_and_help_needs_no_instance(tmp_path: Path) -> None:
    """A usage error exits other than 2, or a form of help (jarvis --help, jarvis <command> --help, jarvis help <command>) needs an instance."""
    usage = f"{cli.__doc__}\n"
    assert "Exit codes" in usage
    # As a shell runs the installed script: main() gets the words typed, no more, and exits with its code.
    outside = "jarvis: run jarvis from inside an instance repo (a git repository that holds envs/)\n"
    for argv, code, out, err in (([], 2, usage, ""), (["--help"], 0, usage, ""), (["up", "--help"], 0, _UP, ""),
                                 (["help", "up"], 0, _UP, ""), (["--env", "lab", "verify"], 2, "", outside),
                                 (["bogus", "--env", "lab"], 2, "", "jarvis: unknown command 'bogus'; see jarvis --help\n")):  # fmt: skip
        shell = subprocess.run([str(Path(sys.executable).parent / "jarvis"), *argv], cwd=tmp_path, capture_output=True, text=True)
        assert (shell.returncode, shell.stdout, shell.stderr) == (code, out, err), argv


def test_help_outside_an_instance_is_the_commands_line_and_loads_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """Outside an instance, a command's --help loads it, so what it prints depends on how jarvis was installed, or a command has no line in jarvis --help."""
    monkeypatch.chdir(tmp_path)

    def refused(name: str):
        raise AssertionError(f"loaded {name}")

    monkeypatch.setattr(cli.importlib, "import_module", refused)
    (listed,) = [part for part in str(cli.__doc__).split("\n\n") if part.startswith("Commands:")]
    groups = {name.partition(" ")[0] for name in cli.COMMANDS if " " in name}
    said = {}
    for name in {*cli.COMMANDS, *groups} - {"app check"}:
        assert cli.main([*name.split(), "--help"]) == 0
        said[name], pointer = capsys.readouterr().out.split("\n\n")
        assert pointer == _POINTER.format(name)
        assert said[name].startswith(f"  {name} ") and said[name] in listed
        assert (cli.main(["help", *name.split()]), capsys.readouterr().out) == (0, f"{said[name]}\n\n{pointer}")
    assert said["node update"] == ("  node update [--limit] [--check]\n"
                                   "                         OS updates and reboots, one node at a time, each verified")
    assert groups == {"secrets", "node", "app"}
    assert said["node"] == "\n".join(said[f"node {each}"] for each in ("prep", "apply", "update"))


def test_every_command_names_a_module_that_has_its_entry() -> None:
    """Each command's module exists and has the entry the CLI calls."""
    for name, command in cli.COMMANDS.items():
        assert hasattr(importlib.import_module(command.module), command.entry if command.takes_options else "run"), name


def test_in_an_instance_a_group_lists_its_commands_and_help_is_a_commands_own(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """A group alone, or with a word it doesn't know, runs a command, exits other than 2 or doesn't name its commands; or a command's --help isn't its own."""
    monkeypatch.chdir(_repo(copy_sample(tmp_path / "instance")))
    monkeypatch.setenv(cli_core.UNPINNED_VAR, "1")
    commands = """  secrets mint           Mint the env's missing secrets
  secrets rotate age|deploy-key
                         Put a new working key, or a new Flux deploy key, in place of the old
  secrets encrypt --name <n>
                         Encrypt a Secret manifest (a file or stdin) into the env's secrets/
  secrets check-key --key-file <file>
                         Prove an age key copy decrypts one of the env's secrets
"""
    for argv in (["secrets"], ["secrets", "--rotate", "age"]):
        assert cli.main(argv) == 2
        said = capsys.readouterr()
        assert (said.out, said.err.splitlines()[1:]) == ("", ["jarvis: usage: jarvis secrets <command>, one of:", *commands.splitlines()])
    assert (cli.main(["secrets", "--help"]), capsys.readouterr().out) == (0, commands)
    for command, words in (("secrets rotate", "usage: jarvis secrets rotate [-h] {age,deploy-key}"), ("secrets mint", "usage: jarvis secrets mint "),
                           ("node apply", "usage: jarvis node apply "), ("node update", "usage: jarvis node update "), ("up", up.__doc__)):  # fmt: skip
        assert (cli.main([*command.split(), "--help"]), capsys.readouterr().out.startswith(words)) == (0, True), command


def test_core_runs_this_checkout_unpinned_and_says_so(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """--core <this checkout> runs it for an env pinned elsewhere, with a warning."""
    instance = _repo(copy_sample(tmp_path / "instance"))
    monkeypatch.chdir(instance / "envs")
    assert cli.main(["--core", str(REPO_ROOT), "render", "--check"]) == 0
    assert "WARN jarvis: unpinned run with --core: env-00 pins core v0.2.0" in capsys.readouterr().err
    assert os.environ["INSTANCE"] == str(instance)


def test_node_apply_validates_an_env_with_hosted_apps_from_its_apps_repository(tmp_path: Path, monkeypatch, capsys) -> None:
    """jarvis node apply runs without the apps checkout for an env that lists apps, or not at their pinned tags."""
    values = copy_sample(instance := tmp_path / "instance", "app-hosting") / "envs" / "env-00" / "values"
    remote = sample.apps_repo(tmp_path / "remote")
    # The env's https URL, served from the local repository.
    serve_as(monkeypatch, remote, yaml.safe_load((values / "apps.yaml").read_text())["repository"])
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.delenv("APPS_REPO", raising=False)
    monkeypatch.setattr(checkout, "_FETCHED", {})
    monkeypatch.setattr(site, "shutil", types.SimpleNamespace(which=lambda name: name))
    monkeypatch.setattr(site, "playbook_command", lambda *a, **k: ["true"])
    monkeypatch.chdir(_repo(instance))
    assert cli.main(["--core", str(REPO_ROOT), "node", "apply"]) == 0, capsys.readouterr()


def test_validate_checks_only_the_named_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """jarvis validate limits the schema to its env, so each env is checked by the core it pins."""
    seen: list[str | None] = []
    monkeypatch.setattr(validate, "run", lambda instance: seen.append(os.environ.get("ENVS")) or 0)
    assert cli.COMMANDS["validate"].run(tmp_path, "lab", []) == 0
    assert seen == ["lab"]
    with pytest.raises(cli.UsageError) as raised:
        cli.COMMANDS["validate"].run(tmp_path, "lab", ["--extra"])
    assert str(raised.value) == "this command takes no arguments: --extra"


def test_app_remove_runs_for_the_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """jarvis app remove hands its arguments to the command without the env."""
    from jarvis.features.app_hosting import remove

    seen: list[list[str]] = []
    monkeypatch.setattr(remove, "main", lambda argv: seen.append(argv) or 0)
    assert cli.COMMANDS["app remove"].run(Path("."), "lab", ["notes", "--force"]) == 0
    assert seen == [["--env", "lab", "notes", "--force"]]


def test_doctor_fails_an_age_key_others_can_read(tmp_path: Path) -> None:
    """The age key must be yours and mode 0600; a missing one says where it goes."""
    env_dir = tmp_path / "envs" / "home"
    (env_dir / "values").mkdir(parents=True)
    key = tmp_path / "keys.txt"
    (env_dir / "values" / "cluster-vars.yaml").write_text(f"age_key_file: {key}\n", encoding="utf-8")
    assert doctor.check_age_key(env_dir) == [("FAIL", f"age key {key} is missing; copy it from where you keep it (mode 0600)")]
    key.write_text("AGE-SECRET-KEY-1\n", encoding="utf-8")
    key.chmod(0o644)
    assert doctor.check_age_key(env_dir) == [("FAIL", f"age key {key} is mode 0644, not 0600 (chmod 600 {key})")]
    key.chmod(stat.S_IRUSR | stat.S_IWUSR)
    assert doctor.check_age_key(env_dir) == [("PASS", f"age key {key} is yours and mode 0600")]


def test_doctor_names_a_host_that_does_not_resolve(tmp_path: Path) -> None:
    """doctor checks that every inventory host resolves, and names each one that does not."""
    env_dir = tmp_path / "envs" / "home"
    (env_dir / "inventory").mkdir(parents=True)
    (env_dir / "inventory" / "hosts.yml").write_text(
        "all:\n  hosts:\n    localhost: {}\n    nothing.invalid: {}\n", encoding="utf-8"
    )
    assert doctor.check_hosts(env_dir) == [
        ("PASS", "localhost resolves"),
        ("FAIL", "nothing.invalid does not resolve on this machine, which reaches the node by that name"),
    ]


def _git_reason(*command: str) -> str:
    """git's own reason for a failed command: all it printed, on one line, in its wording."""
    done = subprocess.run(["git", *command], capture_output=True, text=True, check=False)
    assert done.returncode != 0
    return " ".join(line.strip() for line in done.stderr.splitlines() if line.strip())


def _hangs(*_args, **kwargs):
    raise subprocess.TimeoutExpired(["git"], kwargs["timeout"])


@pytest.mark.parametrize(
    ("url", "try_ref", "run", "result"),
    [
        pytest.param("file://{remote}", "", None, ("PASS", "flux_git_repo_url {url} is readable"), id="readable"),
        # up reads the work branch the env names in place of flux_git_ref; deleting the key is the other way out.
        pytest.param("file://{remote}", "refs/heads/try", None,
                     ("FAIL", "flux_git_repo_url {url} has no refs/heads/try: push that branch, or delete flux_git_try_ref, render"
                      " and jarvis up"), id="work-branch-not-pushed"),
        pytest.param("", "", None, ("FAIL", "flux_git_repo_url is unset"), id="unset"),
        pytest.param("file:///nonexistent/instance", "", None, ("FAIL", "cannot read flux_git_repo_url {url} from here: {git}"),
                     id="unreadable"),
        # git ls-remote --exit-code says nothing when the repository has no such ref: up reads the env's, not the default branch.
        pytest.param("file://{unborn}", "", None, ("PASS", "flux_git_repo_url {url} is readable"), id="unborn-default-branch"),
        pytest.param("file://{empty}", "", None, ("FAIL", "flux_git_repo_url {url} has no refs/heads/main yet: push the env first"), id="empty"),
        pytest.param("https://forge.example/o/r", "", _hangs,
                     ("FAIL", "cannot read flux_git_repo_url {url} from here: git ls-remote had no answer in 60 s"), id="no-answer"),
        # A controller may reach the forge over https only: the line names the setting that makes git do so.
        pytest.param("ssh://git@forge.invalid:2222/o/r", "", None,
                     ("FAIL", "cannot read flux_git_repo_url {url} from here: {git}. To read it over https here: git config --global"
                      ' url."https://forge.invalid/".insteadOf "ssh://git@forge.invalid:2222/"'), id="ssh"),
    ],
)  # fmt: skip
def test_doctor_says_why_it_cannot_read_the_remote(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, url: str, try_ref: str, run,
                                                    result: tuple[str, str]) -> None:
    """doctor's remote check fails a readable repository, passes a work branch up can't read, or gives a bare FAIL or a traceback instead of git's reason."""
    remote = _repo(tmp_path / "remote")
    git(remote, "commit", "-q", "--allow-empty", "-m", "one")
    git(remote, "branch", "-M", "main")
    git(remote, "clone", "-q", "--bare", ".", str(tmp_path / "unborn"))
    git(tmp_path / "unborn", "symbolic-ref", "HEAD", "refs/heads/master")
    url = url.format(remote=remote, unborn=tmp_path / "unborn", empty=_repo(tmp_path / "empty"))
    env_dir = tmp_path / "envs" / "home"
    (env_dir / "values").mkdir(parents=True)
    values = f"flux_git_repo_url: '{url}'\nflux_git_ref: refs/heads/main\n" + (f"flux_git_try_ref: {try_ref}\n" if try_ref else "")
    (env_dir / "values" / "cluster-vars.yaml").write_text(values, encoding="utf-8")
    status, message = result
    if "{git}" in message:
        message = message.replace("{git}", _git_reason("ls-remote", "--exit-code", url, "refs/heads/main").rstrip("."))
    if run is not None:
        monkeypatch.setattr(doctor.subprocess, "run", run)
    assert doctor.check_remote(env_dir) == [(status, message.format(url=url))]


@pytest.mark.parametrize(
    ("where", "message"),
    [
        pytest.param("{source}", "core v9.9.9: {url} has no refs/tags/v9.9.9; check core_git_ref and core_git_repo_url",
                     id="no-such-tag"),
        pytest.param("{tmp}/no-such-repository", "core v9.9.9: cannot read refs/tags/v9.9.9 from {url}: {reason};"
                     " check core_git_repo_url", id="no-such-repository"),
    ],
)  # fmt: skip
def test_a_core_that_cannot_be_fetched_names_its_pin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str,
                                                     message: str) -> None:  # fmt: skip
    """A core release the cache cannot find fails without its tag, URL and git's reason, or leaves a checkout behind."""
    source = _repo(tmp_path / "core")
    git(source, "commit", "-q", "--allow-empty", "-m", "one")
    url = where.format(source=source, tmp=tmp_path)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    with pytest.raises(cli_core.CoreError) as failed:
        cli_core.checkout_tag(url, "v9.9.9")
    reason = "{reason}" not in message or _git_reason("ls-remote", url, "refs/tags/v9.9.9", "refs/tags/v9.9.9^{}")
    assert str(failed.value) == message.format(url=url, reason=reason)
    assert not (tmp_path / "cache" / "jarvis" / "core").exists()


# mise run deps as it fails: it echoes each step, the failing tool prints its error, and mise closes the task.
_MISE_INSTALL_FAILS = """[deps] $ mise install --locked
mise ERROR Failed to install aqua:kubernetes/kubectl@1.36.6: checksum mismatch
mise ERROR Run with --verbose or MISE_VERBOSE=1 for more information
[deps] ERROR task failed
"""
_UV_SYNC_FAILS = """[deps] $ mise install --locked
[deps] $ uv sync --frozen
Using CPython 3.14.0
error: Failed to fetch: `https://pypi.org/simple/ruff/`
  Caused by: Could not connect, are you offline?
[deps] ERROR task failed
"""


@pytest.mark.parametrize(
    ("output", "reason"),
    [
        pytest.param(_MISE_INSTALL_FAILS, "mise ERROR Failed to install aqua:kubernetes/kubectl@1.36.6: checksum mismatch mise ERROR Run"
                     " with --verbose or MISE_VERBOSE=1 for more information [deps] ERROR task failed", id="a-cli"),
        pytest.param(_UV_SYNC_FAILS, "error: Failed to fetch: `https://pypi.org/simple/ruff/` Caused by: Could not connect, are you"
                     " offline? [deps] ERROR task failed", id="the-packages"),
    ],
)  # fmt: skip
def test_a_core_whose_tools_do_not_install_keeps_the_tools_reason(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, output: str,
                                                                  reason: str) -> None:
    """A core is set up for minutes with nothing said, or one whose tools fail to install hides the tool's reason behind mise's step echoes."""
    core = tmp_path / "core"
    (core / "jarvis" / "cli").mkdir(parents=True)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (tmp_path / "output").write_text(output, encoding="utf-8")
    (bin_dir / "mise").write_text(f'#!/bin/sh\n[ "$1" = trust ] && exit 0\ncat {tmp_path / "output"} >&2\nexit 1\n', encoding="utf-8")
    (bin_dir / "mise").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    with pytest.raises(cli_core.CoreError) as failed:
        cli_core.setup(core)
    assert str(failed.value) == f"{core}: its pinned CLIs and packages did not install (mise run deps): {reason}"
    assert capsys.readouterr().err == f"jarvis: setting up core in {core}, once: this downloads for a few minutes\n"


def test_a_missing_tool_is_named(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """A command that needs a CLI the controller lacks doesn't name it, exits as if a check had failed, or puts its FAIL on stdout, where jarvis node update takes it for a check that ran."""
    from jarvis.verify import platform

    monkeypatch.setenv("PATH", str(tmp_path / "empty-bin"))
    with pytest.raises(SystemExit) as stopped:
        runtime.kubectl(["get", "nodes"], repo_root=tmp_path, kubeconfig=tmp_path / "kubeconfig")
    with pytest.raises(SystemExit) as stopped_too:
        platform._run(["curl", "--version"])
    assert (stopped.value.code, stopped_too.value.code, capsys.readouterr()) == (
        4, 4, ("", "FAIL kubectl is not on PATH (run jarvis doctor)\nFAIL curl is not on PATH (run jarvis doctor)\n"))


@pytest.mark.parametrize(
    ("tool", "needs"),
    [
        pytest.param("gitleaks", lambda root: validate.CHECKS["secret-scan"](root), id="validate"),
        pytest.param("flux", lambda root: flux_build.build(root, {}, {}), id="validate-app-check-and-up"),
        pytest.param("sops", lambda root: encrypt.seal("env-00", "myapp-token", "kind: Secret\n"), id="secrets-encrypt"),
        pytest.param("sops", lambda root: mint.bootstrap("env-00"), id="secrets-mint"),
        pytest.param("sops", lambda root: recipients.unopened(root, "env-00", root / ".age" / "keys.txt"), id="secrets-rotate"),
        pytest.param("sops", lambda root: age_key_check.check("env-00", root / ".age" / "keys.txt"), id="secrets-check-key"),
    ],
)
def test_a_tool_a_command_lacks_is_the_environments(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str, needs) -> None:
    """A command that lacks a tool goes on, or reports it as a failed check, a refusal or a bad option."""
    root = copy_sample(tmp_path / "instance")
    monkeypatch.setenv("INSTANCE", str(root))
    monkeypatch.setenv("SOPS_AGE_KEY_FILE", str(root / ".age" / "keys.txt"))
    monkeypatch.setenv("PATH", str(tmp_path / "empty-bin"))
    with pytest.raises(runtime.WrongEnvironment) as stopped:
        needs(root)
    assert str(stopped.value) == f"{tool} is not on PATH (run jarvis doctor)"


def test_a_printed_kubectl_command_runs_where_only_jarvis_finds_kubectl(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A printed next step names a kubectl the operator's shell can't find, since only jarvis has core's on its PATH."""
    from jarvis.env.runtime import kubectl_command

    (tmp_path / "a tool's").mkdir()
    pinned = tmp_path / "a tool's" / "kubectl"
    pinned.write_text('#!/bin/sh\necho "$@"\n', encoding="utf-8")
    pinned.chmod(0o755)
    monkeypatch.setenv("PATH", f"{pinned.parent}{os.pathsep}/usr/bin:/bin")
    printed = kubectl_command(tmp_path / "config")
    shell = subprocess.run(["sh", "-c", f"{printed} get nodes"], env={"PATH": "/usr/bin:/bin"}, capture_output=True, text=True, check=False)
    assert (shell.stdout, shell.stderr) == (f"--kubeconfig {tmp_path / 'config'} get nodes\n", "")


def test_ctrl_c_stops_a_command_with_one_line(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """Ctrl-C at a question, or in a program jarvis runs, prints a traceback or exits as if the command had passed or failed."""

    def interrupted(_argv: list[str]) -> int:
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "_main", interrupted)
    assert (cli.main(["node", "prep", "node1"]), capsys.readouterr()) == (130, ("", "\njarvis: stopped with Ctrl-C\n"))


@pytest.mark.parametrize("argv", [pytest.param(["render"], id="in-an-instance"), pytest.param(["app", "check", "myapp"], id="app-check-outside-one")])
@pytest.mark.parametrize(
    ("stop", "code", "line"),
    [
        pytest.param(runtime.EnvError("no luck"), 1, "FAIL {command}: no luck", id="a-failed-step"),
        pytest.param(runtime.Misused("no luck"), 2, "FAIL {command}: no luck", id="misused"),
        pytest.param(runtime.Refused("no luck"), 3, "REFUSE {command}: no luck", id="refused"),
        pytest.param(runtime.WrongEnvironment("no luck"), 4, "FAIL {command}: no luck", id="the-environment"),
        pytest.param(FileNotFoundError(2, "No such file or directory", "age-keygen"), 4, "FAIL jarvis: age-keygen is not on PATH (run jarvis doctor)",
                     id="a-program-it-runs-by-name"),
    ],
)
def test_a_command_exits_with_the_code_of_what_stopped_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, argv: list[str],
                                                          stop: Exception, code: int, line: str) -> None:
    """A command that stops itself prints a traceback, or exits with a code or starts its line with a word that means something else."""

    def run(instance: Path, env: str, args: list[str]) -> int:
        raise stop

    command = " ".join(argv[:2])
    monkeypatch.setitem(cli.COMMANDS, command, cli.Command("jarvis.render.env", run))
    monkeypatch.setenv(cli_core.UNPINNED_VAR, "1")
    monkeypatch.chdir(tmp_path if command == "app check" else _env(_repo(tmp_path), "home", "refs/tags/v1.0.0"))
    assert cli.main(argv) == code
    assert capsys.readouterr().err.splitlines()[-1] == line.format(command=command)


def test_a_file_that_is_missing_is_no_missing_program(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A bug that reads a file that isn't there is told as a program to install."""
    monkeypatch.setattr(cli, "_main", lambda _argv: (tmp_path / "gone").read_text())
    with pytest.raises(FileNotFoundError):
        cli.main(["validate"])


@pytest.mark.parametrize(
    ("module", "argv", "line"),
    [
        pytest.param(verify, [], "FAIL kubeconfig does not exist: {}", id="verify"),
        pytest.param(drill, [], "FAIL kubeconfig does not exist: {}", id="drill"),
        pytest.param(restore, ["--namespace", "demo"], "FAIL kubeconfig does not exist: {}", id="restore"),
        pytest.param(remove, ["myapp"], "FAIL app remove: kubeconfig does not exist: {}", id="app-remove"),
    ],
)
def test_a_missing_kubeconfig_is_the_environments_before_any_kubectl_call(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, module,
                                                                          argv: list[str], line: str) -> None:
    """With no ~/.kube/jarvis-<env>.yaml, a command that needs the cluster calls kubectl, or exits as if a check had failed."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(subprocess, "run", lambda *_args, **_kwargs: pytest.fail("ran a program"))
    assert module.main(["--env", "env-00", *argv]) == 4
    assert capsys.readouterr().out == line.format(tmp_path / ".kube" / "jarvis-env-00.yaml") + "\n"


def test_a_failed_sops_run_is_one_fail_line(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """A failed sops run prints a traceback, exits other than 4, or writes something."""
    instance = _repo(copy_sample(tmp_path / "instance"))
    (instance / ".sops.yaml").write_text("creation_rules: []\n", encoding="utf-8")
    plain = tmp_path / "plain.yaml"
    plain.write_text("apiVersion: v1\nkind: Secret\nmetadata: {name: sample-secret}\nstringData: {token: x}\n", encoding="utf-8")
    monkeypatch.chdir(instance)
    before = sorted(path for path in instance.rglob("*") if ".git" not in path.parts)
    assert cli.main(["--core", str(REPO_ROOT), "secrets", "encrypt", "--name", "sample-secret", str(plain)]) == 4
    # Before it, --core's own WARN that the env pins another release.
    *warned, failed = capsys.readouterr().err.splitlines()
    assert (failed, [line for line in warned if not line.startswith("WARN jarvis: unpinned run with --core: ")]) == (
        "FAIL secrets encrypt: sops could not encrypt envs/env-00/secrets/sample-secret.sops.yaml: error loading config: no matching"
        " creation rules found", [])
    assert sorted(path for path in instance.rglob("*") if ".git" not in path.parts) == before


@pytest.mark.parametrize("worktree", [pytest.param(False, id="clone"), pytest.param(True, id="worktree")])
def test_doctor_installs_the_hook_where_git_runs_it_and_keeps_anyone_elses(tmp_path: Path, worktree: bool) -> None:
    """doctor installs the pre-commit hook where git doesn't run it (a worktree's hooks are the main repository's), or replaces someone else's."""
    instance = main = _repo(tmp_path / "main")
    if worktree:
        git(main, "commit", "-q", "--allow-empty", "-m", "one")
        git(main, "worktree", "add", "-q", "--detach", str(instance := tmp_path / "wt"))
    hook = main / ".git" / "hooks" / "pre-commit"
    assert doctor.check_hook(instance) == [("PASS", f"installed the pre-commit hook at {hook} (a fresh clone or worktree has none)")]
    assert doctor.check_hook(instance) == [("PASS", "the pre-commit hook runs jarvis validate")]
    # jarvis's mark anywhere but its second line, after #!/bin/sh, is the owner's own words.
    own = "#!/bin/sh\nmy own\n# Installed by jarvis init once, and since made my own\njarvis validate\n"
    hook.write_text(own, encoding="utf-8")
    assert doctor.check_hook(instance) == [
        ("WARN", f"{hook} is not jarvis's, so doctor leaves it; jarvis's hook would run jarvis validate before each commit")]
    assert hook.read_text(encoding="utf-8") == own


# The hook v0.8.4's jarvis init installed: it checked only the envs a commit touches.
_OLDER_HOOK = """#!/bin/sh
# Installed by jarvis init: before each commit, the checks CI runs, for each env it touches.
envs=$(git diff --cached --name-only -- envs | cut -d/ -f2 | sort -u)
for env in $envs; do
  [ -d "envs/$env" ] || continue
  jarvis --env "$env" validate || exit 1
done
"""


def test_doctor_replaces_an_older_releases_hook(tmp_path: Path) -> None:
    """doctor replaces the pre-commit hook an older release installed with this release's, once."""
    instance = _repo(tmp_path / "main")
    hook = instance / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(_OLDER_HOOK, encoding="utf-8")
    assert doctor.check_hook(instance) == [("PASS", f"replaced an older release's pre-commit hook at {hook}")]
    assert doctor.check_hook(instance) == [("PASS", "the pre-commit hook runs jarvis validate")]
    assert hook.read_text(encoding="utf-8") != _OLDER_HOOK and os.access(hook, os.X_OK)


def _commit_all(instance: Path) -> None:
    git(instance, "add", "-A")
    git(instance, "commit", "-q", "--no-verify", "-m", "envs")


@pytest.mark.parametrize(
    ("stage", "validated"),
    [
        pytest.param(lambda repo: git(repo, "add", "envs/lab/values/a.yaml", "envs/home/values/b.yaml"), ["home", "lab"],
                     id="each-env-touched"),
        pytest.param(lambda repo: git(repo, "add", "README.md"), ["home"], id="no-env-touched"),
        pytest.param(lambda repo: git(repo, "add", "envs/README.md"), ["home"], id="only-a-file-under-envs"),
        pytest.param(lambda repo: (_commit_all(repo), git(repo, "rm", "-rq", "envs/lab")), ["home"], id="an-env-deleted"),
    ],
)  # fmt: skip
def test_the_hook_validates_each_env_a_commit_touches_or_the_first(tmp_path: Path, stage, validated: list[str]) -> None:
    """The pre-commit hook skips an env a commit stages a file in, or a commit touching no env escapes the secret scan."""
    instance = _repo(tmp_path / "instance")
    for rel in ["envs/home/values/b.yaml", "envs/lab/values/a.yaml", "envs/README.md", "README.md"]:
        (instance / rel).parent.mkdir(parents=True, exist_ok=True)
        (instance / rel).write_text("x\n", encoding="utf-8")
    stage(instance)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "jarvis").write_text(f'#!/bin/sh\necho "$*" >> {tmp_path / "ran"}\n', encoding="utf-8")
    (bin_dir / "jarvis").chmod(0o755)
    hook = scaffold.install_hook(instance)
    done = subprocess.run([str(hook)], cwd=instance, env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"},
                          capture_output=True, text=True, check=False)  # fmt: skip
    assert (done.returncode, (tmp_path / "ran").read_text().splitlines()) == (0, [f"--env {env} validate" for env in validated])


def test_the_hook_in_a_linked_worktree_checks_out_core_beside_the_instance(tmp_path: Path) -> None:
    """The pre-commit hook in a linked worktree writes core's checkout into the instance's repository through the exported GIT_DIR and GIT_INDEX_FILE."""
    core = _repo(tmp_path / "core")
    (core / "jarvis" / "cli").mkdir(parents=True)
    (core / "jarvis" / "cli" / "__init__.py").write_text("", encoding="utf-8")
    (core / "mise.toml").write_text("", encoding="utf-8")
    for args in (("add", "-A"), ("commit", "-q", "-m", "core"), ("tag", "v9.9.9")):
        git(core, *args)
    instance = _repo(tmp_path / "instance")
    _env(instance, "home", "refs/tags/v9.9.9", str(core))
    _commit_all(instance)
    scaffold.install_hook(instance)
    worktree = tmp_path / "worktree"
    git(instance, "worktree", "add", "-q", "-b", "wt", str(worktree))
    (worktree / "envs" / "home" / "values" / "apps.yaml").write_text("{}\n", encoding="utf-8")
    git(worktree, "add", "-A")
    # The real CLI on PATH; mise sets the cached checkout up with a jarvis that records what it was handed.
    bin_dir, ran = tmp_path / "bin", tmp_path / "ran"
    bin_dir.mkdir()
    (bin_dir / "jarvis").symlink_to(Path(sys.executable).with_name("jarvis"))
    (bin_dir / "mise").write_text(f'#!/bin/sh\n[ "$1" = -C ] || exit 0\nmkdir -p "$2/.venv/bin"\n'
                                  f'printf \'#!/bin/sh\\necho "$*" >> {ran}\\n\' > "$2/.venv/bin/jarvis"\n'
                                  'chmod +x "$2/.venv/bin/jarvis"\n', encoding="utf-8")
    (bin_dir / "mise").chmod(0o755)
    environment = {key: value for key, value in os.environ.items() if key not in (cli_core.DELEGATED_VAR, cli_core.UNPINNED_VAR)}
    committed = subprocess.run(["git", "-C", str(worktree), "commit", "-q", "-m", "home: no apps"], capture_output=True, text=True,
                               env={**environment, "PATH": f"{bin_dir}:{os.environ['PATH']}", "XDG_CACHE_HOME": str(tmp_path / "cache")})
    cached = tmp_path / "cache" / "jarvis" / "core" / f"v9.9.9-{git(core, 'rev-parse', 'HEAD')}"
    assert committed.returncode == 0, committed.stderr
    assert ran.read_text(encoding="utf-8") == "--env home validate\n"
    assert git(instance, "config", "--get", "core.bare") == "false"
    assert git(cached, "rev-parse", "--absolute-git-dir") == str(cached / ".git")
    assert git(cached, "rev-parse", "HEAD") == git(core, "rev-parse", "HEAD")
    assert git(worktree, "show", "--name-only", "--format=", "HEAD") == "envs/home/values/apps.yaml"


def _pushed_instance(tmp_path: Path) -> Path:
    """An instance clone whose env is committed and pushed to its origin's main."""
    origin, clone = tmp_path / "origin.git", tmp_path / "clone"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "clone", "-q", str(origin), str(clone))
    values = clone / "envs" / "home" / "values"
    values.mkdir(parents=True)
    (values / "cluster-vars.yaml").write_text(f"flux_git_repo_url: {origin}\nflux_git_ref: refs/heads/main\n", encoding="utf-8")
    for args in (("add", "-A"), ("commit", "-q", "-m", "home"), ("push", "-q", "origin", "HEAD:main")):
        git(clone, *args)
    return clone


def _commit_here(clone: Path) -> None:
    (clone / "envs" / "home" / "values" / "here.yaml").write_text("{}\n", encoding="utf-8")
    git(clone, "add", "-A")
    git(clone, "commit", "-q", "-m", "here")


def _forge_gone(clone: Path) -> None:
    values = clone / "envs" / "home" / "values" / "cluster-vars.yaml"
    values.write_text(f"flux_git_repo_url: {clone.parent / 'gone.git'}\nflux_git_ref: refs/heads/main\n", encoding="utf-8")


def _onto_a_work_branch(clone: Path) -> None:
    """The env names a work branch one commit past main as the one Flux follows, pushed."""
    values = clone / "envs" / "home" / "values" / "cluster-vars.yaml"
    values.write_text(values.read_text(encoding="utf-8") + "flux_git_try_ref: refs/heads/try\n", encoding="utf-8")
    _commit_here(clone)
    git(clone, "push", "-q", "origin", "HEAD:try")


def _clone_state(clone: Path) -> tuple[str, str, str, bool]:
    """What a checkout, commit or fetch in the clone would change: its HEAD, status, refs and FETCH_HEAD."""
    return (git(clone, "rev-parse", "HEAD"), git(clone, "status", "--porcelain"), git(clone, "for-each-ref"),
            (clone / ".git" / "FETCH_HEAD").exists())  # fmt: skip


@pytest.mark.parametrize(
    ("change", "branch", "unread"),
    [
        pytest.param(lambda clone: None, "main", "", id="at-the-tip"),
        pytest.param(_commit_here, "main", "", id="a-local-commit"),
        pytest.param(lambda clone: (_commit_here(clone), git(clone, "push", "-q", "origin", "HEAD:main"),
                                    git(clone, "checkout", "-q", "--detach", "HEAD~1")), "main", "", id="behind"),
        pytest.param(_forge_gone, "main", "cannot read refs/heads/main from {gone}: {why}", id="forge-gone"),
        pytest.param(_onto_a_work_branch, "try", "", id="a-work-branch"),
    ],
)
def test_up_waits_for_the_commit_flux_reads_whatever_the_checkout_holds(tmp_path: Path, change, branch: str, unread: str) -> None:
    """up waits for this checkout's commit instead of the tip of the branch Flux follows, changes the checkout, or fails without git's reason."""
    clone = _pushed_instance(tmp_path)
    change(clone)
    left = _clone_state(clone)
    origin, gone, tip = tmp_path / "origin.git", tmp_path / "gone.git", tmp_path / "tip"
    (tmp_path / "oracle").mkdir()
    git(tmp_path / "oracle", "init", "-q")
    why = subprocess.run(["git", "-C", str(tmp_path / "oracle"), "fetch", "-q", "--depth", "1", str(gone), "refs/heads/main"],
                         capture_output=True, text=True, check=False).stderr.splitlines()[0]  # fmt: skip
    pushed = [Path(path).name for path in git(origin, "ls-tree", "--name-only", branch, "envs/home/values/").splitlines()]
    expected = (("", unread.format(gone=gone, why=why)), None) if unread else ((git(origin, "rev-parse", branch), ""), pushed)
    tip.mkdir()
    read = up.read_tip(clone, "home", tip)
    values = tip / "envs" / "home" / "values"
    files = sorted(path.name for path in values.iterdir()) if values.is_dir() else None
    assert (read, files, _clone_state(clone)) == (*expected, left)


def test_up_stops_at_the_first_failing_step(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """up goes on past a failing step or exits with another code, or validates an env other than its own."""
    ran: list[str] = []

    def step(name: str, code: int = 0):
        return lambda *args, **kwargs: ran.append(name) or code

    monkeypatch.setattr(up.doctor, "run", step("doctor"))
    monkeypatch.setattr(up.validate, "run", lambda instance: ran.append(f"validate {os.environ['ENVS']}") or 0)
    monkeypatch.setattr(up.mint, "main", step("secrets mint"))
    monkeypatch.setattr(up.site, "main", step("node apply", 3))
    monkeypatch.setattr(up, "wait_for_flux", step("flux"))
    assert up.run(tmp_path, "home") == 3
    assert ran == ["doctor", "validate home", "secrets mint", "node apply"]
    banners = "".join(f"== up: {name}\n" for name in ("doctor", "validate", "secrets mint", "node apply"))
    assert capsys.readouterr().out == banners + "FAIL up: stopped at node apply (exit 3)\n"


_SHA = "0123456789abcdef0123456789abcdef01234567"


def _listing(*items: tuple[str, bool, int, str], archived: str = "2026-11-19T08:00:00Z",
             releases: tuple[tuple[str, bool, int], ...] = (), sources: tuple[dict, ...] = (), follows: str = "refs/heads/main"):
    """up's two kubectl lists for one poll: the Kustomizations and HelmReleases at generation 2, and the root source following follows, Ready at the newest revision unless sources are given."""

    def revision(sha: str) -> str:
        return f"refs/heads/main@sha1:{sha}"

    body = [
        {"kind": "Kustomization", "metadata": {"name": name, "namespace": "flux-system", "generation": 2},
         "spec": {"interval": "10m", "sourceRef": {"kind": "GitRepository", "name": "flux-system"}},
         "status": {"observedGeneration": observed, "lastAppliedRevision": revision(sha),
                    "history": [{"lastReconciled": "2026-11-19T08:30:00Z"}],
                    "conditions": [{"type": "Ready", "status": str(ok), "message": "working"}]}}
        for name, ok, observed, sha in items
    ] + [
        {"kind": "HelmRelease", "metadata": {"name": name, "namespace": "flux-system", "generation": 2},
         "status": {"observedGeneration": observed, "conditions": [{"type": "Ready", "status": str(ok), "message": "installing"}]}}
        for name, ok, observed in releases
    ]  # fmt: skip
    newest = revision(_SHA if any(sha == _SHA for *_, sha in items) else items[-1][3])
    source = {"kind": "GitRepository", "metadata": {"name": "flux-system", "namespace": "flux-system", "generation": 1},
              "spec": {"ref": {"name": follows}},
              "status": {"observedGeneration": 1, "conditions": [{"type": "Ready", "status": "True"}],
                         "artifact": {"revision": newest, "lastUpdateTime": archived}}}  # fmt: skip
    return [subprocess.CompletedProcess([], 0, json.dumps({"items": listed}), "") for listed in (body, sources or [source])]


_RESOURCES = {"Kustomization": "kustomizations.kustomize.toolkit.fluxcd.io", "HelmRelease": "helmreleases.helm.toolkit.fluxcd.io",
              "GitRepository": "gitrepositories.source.toolkit.fluxcd.io"}


def _polls(*listings, calls: list | None = None, refused: str = ""):
    """A kubectl for up answering each poll from the next listing (a CompletedProcess fails that poll), keeping each annotation, and each apply with what it sent, in calls."""
    queue = list(listings)

    def kubectl(args, input=None, **_kwargs):
        if args[0] in ("annotate", "apply"):
            assert calls is not None
            calls.append(" ".join(args) if input is None else (" ".join(args), list(yaml.safe_load_all(input))))
            return subprocess.CompletedProcess(args, int(bool(refused)), "", refused)
        if args[0] == "config":
            return subprocess.CompletedProcess(args, 0, "https://cp-1:6443", "")
        poll = queue[0]
        if isinstance(poll, subprocess.CompletedProcess):
            answer = poll
        else:
            # Only the kinds kubectl is asked for.
            listed = json.loads((poll[0] if args[1].startswith("kustomizations") else poll[1]).stdout)["items"]
            asked = [item for item in listed if _RESOURCES[item["kind"]] in args[1].split(",")]
            answer = subprocess.CompletedProcess(args, 0, json.dumps({"items": asked}), "")
        if not args[1].startswith("kustomizations") and len(queue) > 1:
            queue.pop(0)
        return answer

    return kubectl


def test_up_waits_for_everything_the_env_tree_applies() -> None:
    """up waits on a list of its own instead of everything Flux's build of the env applies."""
    expected, error = up.expected_objects(sample_root("app-hosting", "app-dns"), "env-00")
    assert error is None, error
    assert {"flux-system", "platform-controllers", "platform-configs", "features", "app-notes-wiring"} <= set(expected)
    # A hosted app's own Kustomizations read the apps repository, so they are not held to the env's commit.
    assert expected["app-notes"] is False and expected["features"] is True
    # One release per level (core's, a listed feature's, a chart app's), and an object beside one that isn't a release.
    assert {"HelmRelease/cert-manager", "HelmRelease/k8s-gateway", "HelmRelease/app-lan-demo"} <= set(expected)
    assert "HelmRelease/app-lan-demo-values" not in expected


def _wait(monkeypatch: pytest.MonkeyPatch, expected: dict[str, bool], *listings, calls: list | None = None,
          pushes: tuple[tuple[str, dict[str, bool], str | None], ...] = (), instance: Path | None = None, refused: str = "") -> int:
    """up's Flux wait for expected at _SHA, kubectl answering from listings (_polls) and its clock moving only as it sleeps."""
    tips = iter([(_SHA, expected, None), *(pushes or ((_SHA, expected, None),))])
    monkeypatch.setattr(up, "_target", lambda instance, env: next(tips))
    monkeypatch.setattr(up, "kubectl", _polls(*listings, calls=calls, refused=refused))
    if instance is None:
        monkeypatch.setattr(up, "_follow", lambda *_args: None)
    monkeypatch.setattr(up, "_now", lambda: datetime(2026, 11, 19, 8, 50, tzinfo=UTC))
    monkeypatch.setenv("HOME", "/home/op")
    now = [0.0]
    monkeypatch.setattr(up, "_clock", lambda: now[0])
    monkeypatch.setattr(up, "_sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))
    return up.wait_for_flux(instance or Path("."), sample.NAME if instance else "home")


def test_up_is_done_only_when_each_is_ready_for_its_spec_at_the_pushed_commit(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """up calls the cluster done before each Kustomization is Ready for its spec at the pushed commit, or asks Flux more than once per archive."""
    old = "f" * 40
    current = (("flux-system", True, 2, _SHA), ("platform-configs", True, 2, _SHA), ("app-x", True, 2, _SHA))
    calls: list[str] = []
    code = _wait(
        monkeypatch, {"flux-system": True, "platform-configs": True, "app-x": False},
        _listing(("flux-system", True, 2, old)),
        _listing(("flux-system", True, 2, _SHA), ("platform-configs", True, 1, _SHA), ("app-x", True, 2, _SHA)),
        _listing(("flux-system", True, 2, _SHA), ("platform-configs", False, 2, _SHA), ("app-x", True, 2, _SHA)),
        # A new core tag: the root source's new artifact keeps its revision, so each still reads Ready, twice; then the
        # root archives again, as when core's ref moves back, maybe to the same content (and digest).
        _listing(*current, archived="2026-11-19T08:45:00Z"),
        _listing(*current, archived="2026-11-19T08:45:00Z"),
        _listing(*current, archived="2026-11-19T08:48:00Z"),
        _listing(*current),
        calls=calls,
    )  # fmt: skip
    assert code == 0
    request = ("annotate --field-manager=flux-client-side-apply --overwrite -n flux-system kustomizations.kustomize.toolkit"
               ".fluxcd.io/{} reconcile.fluxcd.io/requestedAt=2026-11-19T08:50:00+00:00")
    assert calls == [request.format(name) for name in ("flux-system", "app-x", "platform-configs")] * 2
    assert capsys.readouterr().out == (
        "up: waiting on app-x, flux-system, platform-configs\n"
        "up: waiting on platform-configs\n"
        "up: waiting on app-x, flux-system, platform-configs\n"
        "PASS up: every Flux Kustomization and HelmRelease is Ready at 0123456789ab (3)\n"
    )


def test_up_waits_for_each_helmrelease_to_be_ready(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """up's verify meets a HelmRelease still installing."""
    root = ("flux-system", True, 2, _SHA)
    code = _wait(
        monkeypatch, {"flux-system": True, "features": True, "HelmRelease/k8s-gateway": False},
        _listing(root, ("features", False, 2, _SHA)),
        _listing(root, ("features", True, 2, _SHA), releases=(("k8s-gateway", True, 1),)),
        _listing(root, ("features", True, 2, _SHA), releases=(("k8s-gateway", False, 2),)),
        _listing(root, ("features", True, 2, _SHA), releases=(("k8s-gateway", True, 2),)),
    )  # fmt: skip
    assert (code, capsys.readouterr().out) == (0, (
        "up: waiting on HelmRelease/k8s-gateway, features\n"
        "up: waiting on HelmRelease/k8s-gateway\n"
        "PASS up: every Flux Kustomization and HelmRelease is Ready at 0123456789ab (3)\n"
    ))


_TRY = "refs/heads/try"
_FOLLOW = "up: Flux follows {}; applying GitRepository flux-system from envs/env-00/flux/sync.yaml, which names {}\n"
_WAITED = "up: waiting on flux-system\nPASS up: every Flux Kustomization and HelmRelease is Ready at 0123456789ab (1)\n"
_FORBIDDEN = 'Error from server (Forbidden): gitrepositories.source.toolkit.fluxcd.io "flux-system" is forbidden'
_REFUSED = subprocess.CompletedProcess([], 1, "", "The connection to the server cp-1:6443 was refused\n")


@pytest.mark.parametrize(
    ("try_ref", "follows", "first", "refused", "out"),
    [
        pytest.param(_TRY, "refs/heads/main", [], "", _FOLLOW.format("refs/heads/main", _TRY) + _WAITED, id="onto-a-work-branch"),
        pytest.param(_TRY, "refs/heads/main", [_REFUSED], "", _FOLLOW.format("refs/heads/main", _TRY) + _WAITED,
                     id="onto-after-a-failed-read"),
        pytest.param(None, _TRY, [], "", _FOLLOW.format(_TRY, "refs/heads/main") + _WAITED, id="back"),
        pytest.param(None, "refs/heads/main", [], "", _WAITED, id="already-there"),
        pytest.param(_TRY, "refs/heads/main", [], _FORBIDDEN, _FOLLOW.format("refs/heads/main", _TRY)
                     + f"FAIL up: cannot apply GitRepository flux-system from envs/env-00/flux/sync.yaml: {_FORBIDDEN}\n", id="refused"),
    ],
)  # fmt: skip
def test_up_moves_flux_onto_the_ref_the_envs_sync_yaml_names(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, try_ref: str | None,
                                                             follows: str, first: list, refused: str, out: str) -> None:
    """up leaves Flux's root source on another ref than the env's flux/sync.yaml names, applies more than that source, other than as Flux does or more than once, or waits past a refused apply."""
    instance = copy_sample(tmp_path)
    env_dir = instance / "envs" / sample.NAME
    if try_ref:
        values = env_dir / "values" / "cluster-vars.yaml"
        values.write_text(values.read_text(encoding="utf-8") + f"flux_git_try_ref: {try_ref}\n", encoding="utf-8")
        render_switches(env_dir, instance)
    calls: list = []
    # Flux reads the new spec only after a poll, then fetches the tip of the ref it names.
    code = _wait(monkeypatch, {"flux-system": True}, *first, *[_listing(("flux-system", True, 2, "f" * 40), follows=follows)] * 2,
                 _listing(("flux-system", True, 2, _SHA), follows=try_ref or "refs/heads/main"), calls=calls, instance=instance,
                 refused=refused)  # fmt: skip
    # The root source alone, so a checkout behind its branch can't move the core source.
    root = [doc for doc in yaml.safe_load_all((env_dir / "flux" / "sync.yaml").read_text(encoding="utf-8"))
            if (doc["kind"], doc["metadata"]["name"]) == ("GitRepository", "flux-system")]  # fmt: skip
    applied = ("apply --server-side --field-manager=kustomize-controller --force-conflicts -f -", root)
    assert (code, calls, capsys.readouterr().out) == (int(bool(refused)), [applied] if out != _WAITED else [], out)


_POLLS = up.FLUX_READY_TIMEOUT_SECONDS // up.POLL_SECONDS


@pytest.mark.parametrize(
    ("polls", "last"),
    [
        pytest.param([*[_listing(("flux-system", True, 2, "f" * 40))] * (_POLLS - 1), _REFUSED],
                     "; kubectl's last error: The connection to the server cp-1:6443 was refused", id="last-read-failed"),
        pytest.param([_REFUSED, *[_listing(("flux-system", True, 2, "f" * 40))] * (_POLLS - 1)], "", id="a-failed-read-before"),
    ],
)
def test_up_names_what_is_not_ready_when_the_wait_runs_out(monkeypatch: pytest.MonkeyPatch, capsys, polls: list, last: str) -> None:
    """When up's wait runs out, it doesn't name each Kustomization still waited for and why."""
    assert _wait(monkeypatch, {"flux-system": True, "platform-configs": True}, *polls) == 1
    assert capsys.readouterr().out == (
        "up: waiting on flux-system, platform-configs\n"
        f"FAIL up: Flux is not Ready after 20 minutes: flux-system: not yet at 0123456789ab; platform-configs: not created yet{last}\n"
    )


def _repository(name: str, url: str, ready: str, message: str, *, failed: bool = False, include: str = "", fetched: str = "") -> dict:
    """A GitRepository, with an artifact only of the revision fetched; failed: source-controller couldn't fetch it now."""
    conditions = [{"type": "Ready", "status": ready, "message": message}]
    if failed:
        conditions.append({"type": "FetchFailed", "status": "True", "message": message})
    return {"kind": "GitRepository", "metadata": {"name": name, "namespace": "flux-system", "generation": 1},
            "spec": {"url": url, **({"include": [{"repository": {"name": include}}]} if include else {})},
            "status": {"conditions": conditions, **({"artifact": {"revision": fetched}} if fetched else {})}}


_SSH, _HTTPS = "ssh://git@forge.example/me/lab", "https://forge.example/them/core"
_REFUSED_FETCH = "failed to checkout and determine revision: unable to clone: no supported methods remain"
_NO_INCLUDE = "no artifact available for include 'core'"


@pytest.mark.parametrize(
    ("sources", "said"),
    [
        pytest.param((_repository("flux-system", _SSH, "False", _REFUSED_FETCH, failed=True),),
                     f"GitRepository/flux-system can't be fetched: {_REFUSED_FETCH}; is the deploy key jarvis printed on the repository?"
                     " Flux goes on once it is. If the key is lost, jarvis secrets rotate deploy-key --env home makes a new one",
                     id="no-deploy-key"),
        # It was fetched before, so its deploy key works.
        pytest.param((_repository("flux-system", _SSH, "False", _REFUSED_FETCH, failed=True, fetched=f"refs/heads/main@sha1:{'f' * 40}"),),
                     f"GitRepository/flux-system can't be fetched: {_REFUSED_FETCH}", id="fetched-before"),
        pytest.param((_repository("flux-system", _HTTPS, "False", _REFUSED_FETCH, failed=True),),
                     f"GitRepository/flux-system can't be fetched: {_REFUSED_FETCH}", id="private-over-https"),
        # The root source includes core: it has no artifact until core's is fetched, whatever its deploy key.
        pytest.param((_repository("flux-system", _SSH, "False", _NO_INCLUDE, include="core"),
                      _repository("core", _HTTPS, "False", _REFUSED_FETCH, failed=True)),
                     f"GitRepository/core can't be fetched: {_REFUSED_FETCH}", id="core-fails"),
        pytest.param((_repository("flux-system", _SSH, "False", _NO_INCLUDE, include="core"),
                      _repository("core", _HTTPS, "Unknown", "building artifact")), None, id="core-still-cloning"),
    ],
)  # fmt: skip
def test_up_says_at_once_what_flux_cannot_fetch(monkeypatch: pytest.MonkeyPatch, capsys, sources: tuple[dict, ...], said: str | None) -> None:
    """A repository Flux can't fetch leaves up waiting 20 minutes, then names only the Kustomization, or one still on its way is blamed."""
    assert _wait(monkeypatch, {"flux-system": True}, _listing(("flux-system", False, 2, "f" * 40), sources=sources)) == 1
    assert capsys.readouterr().out == ("up: waiting on flux-system\n" + (f"up: {said}\n" if said else "")
                                       + f"FAIL up: Flux is not Ready after 20 minutes: flux-system: {said or 'not yet at 0123456789ab'}\n")


def test_up_passes_once_a_failed_fetch_recovers(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """up holds back why a repository can't be fetched until its wait runs out, or fails on a fetch that a later one mends."""
    failed = _repository("flux-system", _HTTPS, "False", _REFUSED_FETCH, failed=True)
    assert _wait(monkeypatch, {"flux-system": True}, _listing(("flux-system", False, 2, "f" * 40), sources=(failed,)),
                 _listing(("flux-system", True, 2, _SHA))) == 0  # fmt: skip
    assert capsys.readouterr().out == (
        "up: waiting on flux-system\n"
        f"up: GitRepository/flux-system can't be fetched: {_REFUSED_FETCH}\n"
        "PASS up: every Flux Kustomization and HelmRelease is Ready at 0123456789ab (1)\n"
    )


@pytest.mark.parametrize(
    ("in_a_row", "out"),
    [
        pytest.param(False, "up: waiting on flux-system\nPASS up: every Flux Kustomization and HelmRelease is Ready at 0123456789ab (1)\n",
                     id="a-read-between"),
        pytest.param(True, "FAIL up: kubectl with /home/op/.kube/jarvis-home.yaml cannot read Flux's objects at https://cp-1:6443,"
                     " 3 times in a row: The connection to the server cp-1:6443 was refused\n", id="three-in-a-row"),
    ],
)
def test_up_stops_when_kubectl_fails_three_times_in_a_row(monkeypatch: pytest.MonkeyPatch, capsys, in_a_row: bool, out: str) -> None:
    """up waits out its 20 minutes on a kubectl that fails every read, or stops on failures with reads between them."""
    refused = subprocess.CompletedProcess([], 1, "", "The connection to the server cp-1:6443 was refused\n")
    between = [refused] if in_a_row else [_listing(("flux-system", True, 2, "f" * 40))]
    code = _wait(monkeypatch, {"flux-system": True}, refused, *between, refused, refused, _listing(("flux-system", True, 2, _SHA)))
    assert (code, capsys.readouterr().out) == (4 if in_a_row else 0, out)


@pytest.mark.parametrize(
    ("tip", "code"),
    [
        pytest.param(("", {}, "cannot read refs/heads/main from ssh://git@forge/me/lab: timed out"), 4, id="no-access"),
        pytest.param((_SHA, {}, "flux build flux-system failed: no such file"), 1, id="the-tree-does-not-build"),
    ],
)
def test_up_tells_a_repository_it_cannot_read_from_a_tree_that_does_not_build(monkeypatch: pytest.MonkeyPatch, capsys, tip: tuple, code: int) -> None:
    """up exits for a repository out of reach as for a commit that doesn't build, or the other way round."""
    monkeypatch.setattr(up, "_target", lambda instance, env: tip)
    assert (up.wait_for_flux(Path(), "home"), capsys.readouterr().out) == (code, f"FAIL up: {tip[2]}\n")


def test_up_waits_on_the_env_tree_flux_reads_not_this_checkouts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """A local commit that breaks this checkout's env tree stops up's wait."""
    origin, clone = tmp_path / "origin.git", tmp_path / "clone"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "clone", "-q", str(origin), str(clone))
    values = copy_sample(clone) / "envs" / "env-00" / "values" / "cluster-vars.yaml"
    pinned = {**yaml.safe_load(values.read_text()), "flux_git_repo_url": str(origin), "flux_git_ref": "refs/heads/main"}
    values.write_text(yaml.safe_dump(pinned), encoding="utf-8")
    for args in (("add", "-A"), ("commit", "-q", "-m", "env-00"), ("push", "-q", "origin", "HEAD:main"),
                 ("rm", "-q", "envs/env-00/flux/sync.yaml"), ("commit", "-q", "-m", "a local commit that breaks the tree")):
        git(clone, *args)
    monkeypatch.setattr(up, "kubectl", _polls(_REFUSED, _REFUSED, _REFUSED))
    monkeypatch.setattr(up, "_sleep", lambda seconds: None)
    monkeypatch.setenv("HOME", "/home/op")
    assert up.wait_for_flux(clone, "env-00") == 4
    assert capsys.readouterr().out == ("FAIL up: kubectl with /home/op/.kube/jarvis-env-00.yaml cannot read Flux's objects at"
                                       " https://cp-1:6443, 3 times in a row: The connection to the server cp-1:6443 was refused\n")


def test_up_waits_for_a_push_that_lands_while_it_waits(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """A push made while up waits leaves it waiting 20 minutes for a commit Flux has passed, or for what the old commit applied."""
    newer = "a" * 40
    code = _wait(
        monkeypatch, {"flux-system": True, "features": True},
        _listing(("flux-system", True, 2, _SHA)),
        # Flux holds the push: the first read of the tip fails, the next one answers.
        _listing(("flux-system", True, 2, newer)),
        _listing(("flux-system", True, 2, newer), ("platform-configs", True, 2, newer)),
        pushes=(("", {}, "cannot read refs/heads/main"), (newer, {"flux-system": True, "platform-configs": True}, None)),
    )  # fmt: skip
    assert code == 0
    assert capsys.readouterr().out == (
        "up: waiting on features\nup: waiting on features, flux-system\n"
        "up: a push moved the branch Flux reads to aaaaaaaaaaaa; waiting for it, not 0123456789ab\n"
        "PASS up: every Flux Kustomization and HelmRelease is Ready at aaaaaaaaaaaa (2)\n")


def test_up_follows_a_branch_moved_back_to_a_commit_flux_held(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """A force push back to a commit Flux already held leaves up waiting 20 minutes for the one it undid."""
    older = "a" * 40
    code = _wait(
        monkeypatch, {"flux-system": True, "features": True},
        _listing(("flux-system", False, 2, older)),
        _listing(("flux-system", False, 2, _SHA)),
        _listing(("flux-system", True, 2, older)),
        pushes=((_SHA, {}, None), (older, {"flux-system": True}, None)),
    )  # fmt: skip
    assert code == 0
    assert capsys.readouterr().out.splitlines()[-2:] == [
        "up: a push moved the branch Flux reads to aaaaaaaaaaaa; waiting for it, not 0123456789ab",
        "PASS up: every Flux Kustomization and HelmRelease is Ready at aaaaaaaaaaaa (1)",
    ]


def test_up_stops_at_a_push_whose_tree_does_not_build(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """A push that breaks the env's tree while up waits leaves it waiting 20 minutes for what Flux can't build."""
    newer = "a" * 40
    assert _wait(monkeypatch, {"flux-system": True}, _listing(("flux-system", False, 2, newer)),
                 pushes=((newer, {}, "flux build features failed: boom"),)) == 1  # fmt: skip
    assert capsys.readouterr().out == (
        "up: a push moved the branch Flux reads to aaaaaaaaaaaa; waiting for it, not 0123456789ab\n"
        "FAIL up: flux build features failed: boom\n")


def test_a_git_that_hangs_ends_its_read_of_the_tip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A fetch that never answers holds up past its own 20 minutes."""
    monkeypatch.setattr(up, "flux_source", lambda instance, env: ("https://forge.example/o/r", "refs/heads/main"))
    monkeypatch.setattr(up.subprocess, "run", _hangs)
    assert up.read_tip(tmp_path, "home", tmp_path) == (
        "", "cannot read refs/heads/main from https://forge.example/o/r: git init had no answer in 60 s")


def test_up_stops_when_the_tree_does_not_build(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """An env tree Flux cannot build fails up before it waits, with the build's error."""
    monkeypatch.setattr(up, "expected_objects", lambda instance, env: ({}, "flux build features failed: boom"))
    monkeypatch.setattr(up, "read_tip", lambda instance, env, dest: (_SHA, ""))
    assert up.wait_for_flux(Path("."), "home") == 1
    assert capsys.readouterr().out == "FAIL up: flux build features failed: boom\n"


def test_the_entry_point_loads_nothing_that_reads_core_trees() -> None:
    """The installed entry point imports what reads core trees (schema, manifests) before handing off."""
    probe = "import json, sys, jarvis.cli.main; print(json.dumps(sorted(m for m in sys.modules if m.startswith('jarvis.'))))"
    loaded = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, check=True).stdout
    assert json.loads(loaded) == ["jarvis.cli", "jarvis.cli.core", "jarvis.cli.main", "jarvis.env", "jarvis.env.pin", "jarvis.paths"]


def test_version_names_this_release_and_each_envs_pin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """--version names this CLI's release and, inside an instance repo, the release each env pins."""
    monkeypatch.setattr(cli._core, "own_release", lambda: ("https://github.com/example/jarvis", "v9.9.9"))
    monkeypatch.chdir(_repo(tmp_path))
    assert cli.main(["--version"]) == 0
    assert capsys.readouterr().out == "jarvis v9.9.9 (https://github.com/example/jarvis)\n"
    _env(tmp_path, "home", "refs/tags/v9.9.8")
    _env(tmp_path, "lab", "refs/heads/main")
    assert cli.main(["--version"]) == 0
    assert capsys.readouterr().out == "jarvis v9.9.9 (https://github.com/example/jarvis)\nhome pins v9.9.8\nlab follows refs/heads/main\n"


def test_help_in_an_instance_is_the_pinned_releases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, handed) -> None:
    """--help in an instance shows the installed CLI's options instead of the env's release's."""
    for env in ("home", "lab"):
        _env(tmp_path, env, "refs/tags/v9.9.9", "https://github.com/example/jarvis")
    monkeypatch.chdir(_repo(tmp_path))
    monkeypatch.setattr(cli_core, "checkout", lambda env_dir, ref, url: tmp_path / "cached")
    with pytest.raises(SystemExit):
        cli.main(["validate", "--help"])
    assert handed == [(tmp_path / "cached", ["--env", "home", "validate", "--help"])]


def test_a_command_this_cli_does_not_know_is_the_pinned_releases_to_judge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, handed) -> None:
    """A CLI refuses a command that only the release an env pins has, as one from before or after a rename does, or that release takes one it lacks."""
    _env(tmp_path, "home", "refs/tags/v9.9.9", "https://github.com/example/jarvis")
    monkeypatch.chdir(_repo(tmp_path))
    monkeypatch.setattr(cli_core, "checkout", lambda env_dir, ref, url: tmp_path / "cached")
    for argv in (["site", "--tags", "k3s"], ["secrets"]):
        with pytest.raises(SystemExit):
            cli.main(argv)
    assert handed == [(tmp_path / "cached", ["site", "--tags", "k3s"]), (tmp_path / "cached", ["secrets"])]
    monkeypatch.setenv(cli_core.UNPINNED_VAR, "1")
    assert cli.main(["site", "--tags", "k3s"]) == 2
    assert capsys.readouterr().err.splitlines()[-1] == "jarvis: unknown command 'site'; see jarvis --help"


def test_app_check_outside_an_instance_runs_at_the_installed_release(tmp_path: Path, core: Path, monkeypatch: pytest.MonkeyPatch, capsys, handed) -> None:
    """Outside an instance, app check runs other than a cached checkout of the installed release, needs the network once it's cached, or guesses a release it can't tell; or init takes the cached one for a URL it can't read."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr(cli_core, "setup", lambda checkout: (checkout / ".jarvis-ready").touch())
    (tmp_path / "apps").mkdir()
    monkeypatch.chdir(tmp_path / "apps")
    url, commit = f"file://{core}", git(core, "rev-parse", "v1.0.0^{commit}")
    monkeypatch.setattr(cli_core, "own_release", lambda: (url, "v1.0.0"))
    with pytest.raises(SystemExit):
        cli.main(["app", "check", "myapp"])
    assert capsys.readouterr() == ("", "")
    core.rename(tmp_path / "gone")
    with pytest.raises(SystemExit):
        cli.main(["app", "check", "myapp"])
    said = capsys.readouterr()
    assert said.out == "" and said.err.startswith("WARN jarvis: core v1.0.0: cannot read refs/tags/v1.0.0 from")
    assert said.err.endswith(f"; core v1.0.0 runs from its cached checkout at {commit[:12]}\n")
    # init pins the URL it's given, so a cached checkout doesn't stand in for one it can't read.
    assert cli.main(["init", "--core-url", url, "--core-ref", "v1.0.0"]) == 4
    assert capsys.readouterr().err.startswith("FAIL jarvis: core v1.0.0: cannot read refs/tags/v1.0.0 from")
    assert handed == [(tmp_path / "cache" / "jarvis" / "core" / f"v1.0.0-{commit}", ["app", "check", "myapp"])] * 2
    assert cli.main(["--env", "home", "app", "check", "myapp"]) == 2
    monkeypatch.setattr(cli_core, "own_release", lambda: None)
    assert cli.main(["app", "check", "myapp"]) == 2
    assert capsys.readouterr().err == (
        "jarvis: run jarvis from inside an instance repo (a git repository that holds envs/)\n"
        "jarvis: jarvis app check cannot tell which core release it is; run it from inside an instance repo, or pass --core\n")


def test_app_check_in_an_instance_runs_at_the_envs_pin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, handed) -> None:
    """In an instance, app check runs at the installed release instead of the env's."""
    _env(tmp_path, "home", "refs/tags/v9.9.9", "https://github.com/example/jarvis")
    monkeypatch.chdir(_repo(tmp_path))
    monkeypatch.setattr(cli_core, "checkout", lambda env_dir, ref, url: tmp_path / "pinned")
    monkeypatch.setattr(cli_core, "own_release", lambda: ("https://github.com/example/jarvis", "v9.9.8"))
    with pytest.raises(SystemExit):
        cli.main(["app", "check", "myapp"])
    assert handed == [(tmp_path / "pinned", ["app", "check", "myapp"])]


def test_app_check_says_which_core_ran_and_judges_each_folder(tmp_path: Path, core: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """app check doesn't say which core ran (its tag, how far past it, or the folder of a copy without its repository), stops at the first bad app, passes one, takes a folder that isn't there for a bad app, or won't run in the checkout an installed jarvis handed it to."""
    copy = tmp_path / "jarvis" / "v1.0.0"
    copy.mkdir(parents=True)
    assert (cli_core.release(core), cli_core.release(copy)) == ("v1.0.0", str(copy))
    git(core, "commit", "-q", "--allow-empty", "-m", "two")
    assert cli_core.release(core) == f"v1.0.0-1-g{git(core, 'rev-parse', '--short', 'HEAD')}"
    (tmp_path / "apps" / "empty").mkdir(parents=True)
    shutil.copytree(sample.FIXTURE_APPS_REPO / "notes", tmp_path / "apps" / "notes")
    monkeypatch.chdir(tmp_path / "apps" / "notes" / "deploy")
    monkeypatch.setenv(cli_core.DELEGATED_VAR, "1")
    with pytest.raises(SystemExit) as misused:
        cli.main(["app", "check", "..", "../../gone"])
    assert (misused.value.code, capsys.readouterr().err.splitlines()[-1]) == (
        2, f"jarvis app check: error: not a folder: {tmp_path / 'apps' / 'gone'}")
    assert cli.main(["app", "check", "../../empty", ".."]) == 1
    assert capsys.readouterr().out == (
        f"app check: core {cli_core.release(REPO_ROOT)}\n"
        "FAIL empty\n  empty: missing app.yaml; nothing of an app deploys without its app file\nPASS notes\n"
        "app check: each policy reports its first refusal per object; fix it and run again for the next\n")
    assert cli.main(["--core", str(REPO_ROOT), "app", "check", ".."]) == 0


@pytest.mark.parametrize(
    ("ref", "edit", "message"),
    [
        pytest.param("refs/tags/v1.0.0", None, None, id="the-tag"),
        pytest.param("refs/tags/v1.0.0", "untracked", None, id="untracked-file"),
        pytest.param("refs/tags/v1.0.0", "commit", "env-x pins core v1.0.0 ({tagged}), but this checkout is at {head}",
                     id="another-commit"),
        pytest.param("refs/tags/v1.0.0", "edit", "this checkout has uncommitted changes to tracked files, so it is not v1.0.0",
                     id="uncommitted"),
        pytest.param("refs/heads/main", None, "env-x follows refs/heads/main, whose tip this checkout may not be",
                     id="a-branch-at-its-local-tip"),
        pytest.param("refs/tags/v9.9.9", None, "env-x pins core v9.9.9, which this checkout does not have", id="missing-tag"),
    ],
)  # fmt: skip
def test_only_a_clean_checkout_at_the_envs_tag_is_its_pin(tmp_path: Path, core: Path, ref: str, edit: str | None,
                                                          message: str | None) -> None:  # fmt: skip
    """A checkout that isn't clean at the env's tag, or at a branch the env follows, runs as the pin instead of the cache."""
    if edit:
        (core / ("new" if edit == "untracked" else "file")).write_text("two\n", encoding="utf-8")
    if edit == "commit":
        git(core, "commit", "-q", "-am", "two")
    expected = message and message.format(tagged=git(core, "rev-parse", "v1.0.0^{commit}")[:12], head=git(core, "rev-parse", "HEAD")[:12])
    assert pin_problem(core, "env-x", ref) == expected


def test_an_env_pinned_elsewhere_runs_from_a_cached_checkout_of_its_tag(
    tmp_path: Path, core: Path, monkeypatch: pytest.MonkeyPatch, handed
) -> None:
    """An env pinned elsewhere runs from this checkout, or its cached checkout is set up more than once or not from its own lockfiles."""
    _env(instance := _repo(tmp_path / "instance"), "env-x", "refs/tags/v1.0.0", f"file://{core}")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.chdir(instance)
    set_up: list[Path] = []
    monkeypatch.setattr(cli_core, "setup", lambda checkout: set_up.append(checkout) or (checkout / ".jarvis-ready").touch())
    for _ in range(2):
        with pytest.raises(SystemExit):
            cli.main(["render", "--check"])
    cached = tmp_path / "cache" / "jarvis" / "core" / f"v1.0.0-{git(core, 'rev-parse', 'v1.0.0^{commit}')}"
    assert (cached / "file").read_text(encoding="utf-8") == "one\n"
    assert set_up == [cached]
    assert handed == [(cached, ["render", "--check"])] * 2


def test_a_tag_with_slashes_has_its_own_cached_checkout(tmp_path: Path, core: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A tag with slashes shares a cached checkout with another tag, or resolves to a branch of its name."""
    for args in (("tag", "release/1.0"), ("tag", "release/1.1"), ("checkout", "-q", "-b", "release/1.0")):
        git(core, *args)
    (core / "file").write_text("branch\n", encoding="utf-8")
    git(core, "commit", "-qam", "branch")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr(cli_core, "setup", lambda checkout: (checkout / ".jarvis-ready").touch())
    first = cli_core.checkout_tag(f"file://{core}", "release/1.0")
    second = cli_core.checkout_tag(f"file://{core}", "release/1.1")
    commit = git(core, "rev-parse", "release/1.0^{commit}")
    assert first == tmp_path / "cache" / "jarvis" / "core" / "release" / f"1.0-{commit}" and second.name == f"1.1-{commit}"
    assert (first / "file").read_text(encoding="utf-8") == (second / "file").read_text(encoding="utf-8") == "one\n"
    assert sorted(path.name for path in first.parent.iterdir()) == [f"1.0-{commit}", f"1.1-{commit}"]
    # at_tag, which decides whether init runs here: the checkout is the tag, the branch's tip is not.
    assert cli_core.at_tag(first, "release/1.0") and not cli_core.at_tag(core, "release/1.0")
    (first / "file").write_text("edited\n", encoding="utf-8")
    assert not cli_core.at_tag(first, "release/1.0")


def test_an_env_that_follows_a_branch_runs_its_tip_from_the_cache(
    tmp_path: Path, core: Path, monkeypatch: pytest.MonkeyPatch, capsys, handed
) -> None:
    """An env that follows a branch runs other than its fetched tip, without a WARN, or hands off again from the cached checkout."""
    _env(instance := _repo(tmp_path / "instance"), "env-x", "refs/heads/main", f"file://{core}")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    # As on a machine whose git names a new repository's branch main: the cache's clone then starts on the branch it fetches.
    count = int(os.environ.get("GIT_CONFIG_COUNT", "0"))
    for name, value in ((f"GIT_CONFIG_KEY_{count}", "init.defaultBranch"), (f"GIT_CONFIG_VALUE_{count}", "main"),
                        ("GIT_CONFIG_COUNT", str(count + 1))):
        monkeypatch.setenv(name, value)
    # As on main's push runs, the CLI's own checkout is on the branch, at its tip.
    monkeypatch.setattr(cli_core, "PRODUCT_ROOT", core)
    monkeypatch.chdir(instance)
    set_up: list[Path] = []
    monkeypatch.setattr(cli_core, "setup", lambda checkout: set_up.append(checkout) or (checkout / ".jarvis-ready").touch())
    tips: list[str] = []
    for text in ("one\n", "one\n", "two\n"):
        if (core / "file").read_text(encoding="utf-8") != text:
            (core / "file").write_text(text, encoding="utf-8")
            git(core, "commit", "-qam", "two")
        tips.append(git(core, "rev-parse", "HEAD"))
        with pytest.raises(SystemExit):
            cli.main(["render", "--check"])
        assert capsys.readouterr() == ("", f"WARN jarvis: env-x follows refs/heads/main, not a tag: running its tip, {tips[-1][:12]}\n")
    cached = [tmp_path / "cache" / "jarvis" / "core" / tip for tip in tips]
    assert handed == [(checkout, ["render", "--check"]) for checkout in cached]
    assert set_up == [cached[0], cached[2]]
    assert [(checkout / "file").read_text(encoding="utf-8") for checkout in cached] == ["one\n", "one\n", "two\n"]
    monkeypatch.setenv(cli_core.DELEGATED_VAR, "1")
    assert cli_core.runs_here(instance, "env-x", "refs/heads/main")


def _pins_commit(env_dir: Path, ref: str, commit: str) -> None:
    """envs/<env>/flux/sync.yaml as a render writes its core source: ref, pinned to commit."""
    (env_dir / "flux").mkdir(exist_ok=True)
    (env_dir / "flux" / "sync.yaml").write_text(yaml.safe_dump({"apiVersion": "source.toolkit.fluxcd.io/v1", "kind": "GitRepository",
                                                                "metadata": {"name": "core", "namespace": "flux-system"},
                                                                "spec": {"ref": {"name": ref, "commit": commit}}}), encoding="utf-8")  # fmt: skip


_RUNS_CACHED = (0, "WARN jarvis: {values}: core_git_repo_url is not set; core v1.0.0 runs from its cached checkout at {commit}\n")
_UNSET = (3, "REFUSE jarvis: {values}: core_git_repo_url is not set\n")


@pytest.mark.parametrize(
    ("ref", "rendered", "cached", "out"),
    [
        pytest.param("refs/tags/v1.0.0", True, True, _RUNS_CACHED, id="the-commit-the-render-pins"),
        pytest.param("refs/tags/v1.0.0", False, True, _RUNS_CACHED, id="the-tags-cached-checkout"),
        pytest.param("refs/tags/v1.0.0", False, False, _UNSET, id="nothing-cached"),
        pytest.param("refs/heads/main", True, True, _UNSET, id="a-branch"),
    ],
)
def test_without_core_git_repo_url_a_cached_checkout_of_the_tag_runs(tmp_path: Path, core: Path, monkeypatch: pytest.MonkeyPatch,
                                                                    capsys, handed, ref: str, rendered: bool, cached: bool,
                                                                    out: tuple[int, str]) -> None:  # fmt: skip
    """An env with no core_git_repo_url refuses a tag it has cached, or runs one it can't fetch or a branch's tip, without a WARN or REFUSE."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr(cli_core, "setup", lambda checkout: (checkout / ".jarvis-ready").touch())
    commit = git(core, "rev-parse", "v1.0.0^{commit}")
    checkout = cli_core.checkout_tag(f"file://{core}", "v1.0.0") if cached else None
    env_dir = _env(instance := _repo(tmp_path / "instance"), "env-x", ref)
    if rendered:
        _pins_commit(env_dir, ref, commit)
    monkeypatch.chdir(instance)
    try:
        code = cli.main(["render", "--check"])
    except SystemExit as stop:
        code = stop.code
    status, err = out
    assert (code, capsys.readouterr()) == (status, ("", err.format(values=env_dir / "values" / "cluster-vars.yaml", commit=commit[:12])))
    assert handed == ([(checkout, ["render", "--check"])] if status == 0 else [])


def test_a_moved_tag_runs_only_where_no_cached_checkout_holds_the_commit_the_render_pins(
    tmp_path: Path, core: Path, monkeypatch: pytest.MonkeyPatch, capsys, handed
) -> None:
    """A tag moved upstream reaches a controller whose cache holds the render's commit, or reaches one without a WARN naming both."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr(cli_core, "setup", lambda checkout: (checkout / ".jarvis-ready").touch())
    url = f"file://{core}"
    env_dir = _env(instance := _repo(tmp_path / "instance"), "env-x", "refs/tags/v1.0.0", url)
    first = cli_core.checkout_tag(url, "v1.0.0")
    pinned = git(core, "rev-parse", "v1.0.0^{commit}")
    _pins_commit(env_dir, "refs/tags/v1.0.0", pinned)
    (core / "file").write_text("two\n", encoding="utf-8")
    git(core, "commit", "-qam", "two")
    git(core, "tag", "-f", "-a", "v1.0.0", "-m", "v1.0.0 again")
    moved = git(core, "rev-parse", "v1.0.0^{commit}")
    monkeypatch.chdir(instance)
    with pytest.raises(SystemExit):
        cli.main(["render", "--check"])
    assert capsys.readouterr() == ("", "")
    shutil.rmtree(first)
    with pytest.raises(SystemExit):
        cli.main(["render", "--check"])
    second = tmp_path / "cache" / "jarvis" / "core" / f"v1.0.0-{moved}"
    assert capsys.readouterr() == ("", f"WARN jarvis: core v1.0.0 at {url} is {moved[:12]} now, but env-x's render pins {pinned[:12]}:"
                                       f" running {moved[:12]}, which a render would pin\n")  # fmt: skip
    assert handed == [(first, ["render", "--check"]), (second, ["render", "--check"])]
    assert (first.name, (second / "file").read_text(encoding="utf-8")) == (f"v1.0.0-{pinned}", "two\n")


def test_a_tag_whose_commit_cant_be_read_runs_its_newest_cached_checkout(tmp_path: Path, core: Path, monkeypatch: pytest.MonkeyPatch,
                                                                         capsys, handed) -> None:  # fmt: skip
    """A tag the controller has cached fails offline, runs an older cached commit than the newest, or runs without a WARN naming why and which commit."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr(cli_core, "setup", lambda checkout: (checkout / ".jarvis-ready").touch())
    older = cli_core.checkout_tag(f"file://{core}", "v1.0.0")
    git(core, "commit", "-q", "--allow-empty", "-m", "two")
    git(core, "tag", "-f", "-a", "v1.0.0", "-m", "v1.0.0 again")
    newest = cli_core.checkout_tag(f"file://{core}", "v1.0.0")
    for cached, when in ((older, 1_000_000_000), (newest, 1_000_000_100)):
        os.utime(cached / ".jarvis-ready", (when, when))
    url = str(tmp_path / "no-such-repository")
    _env(instance := _repo(tmp_path / "instance"), "env-x", "refs/tags/v1.0.0", url)
    monkeypatch.chdir(instance)
    with pytest.raises(SystemExit):
        cli.main(["render", "--check"])
    reason = _git_reason("ls-remote", url, "refs/tags/v1.0.0", "refs/tags/v1.0.0^{}")
    assert capsys.readouterr() == ("", f"WARN jarvis: core v1.0.0: cannot read refs/tags/v1.0.0 from {url}: {reason}; check"
                                       f" core_git_repo_url; core v1.0.0 runs from its cached checkout at {git(core, 'rev-parse', 'HEAD')[:12]}\n")  # fmt: skip
    assert handed == [(newest, ["render", "--check"])]


@pytest.mark.parametrize("cached", [pytest.param(False, id="first-fetch"), pytest.param(True, id="its-commit-already-cached")])
def test_a_tag_moved_mid_fetch_is_cached_under_the_commit_fetched(tmp_path: Path, core: Path, monkeypatch: pytest.MonkeyPatch,
                                                                  cached: bool) -> None:  # fmt: skip
    """A tag that moves between its read and its fetch is cached under the commit it named before, or fails to take the folder its commit already has."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    set_up: list[Path] = []
    monkeypatch.setattr(cli_core, "setup", lambda checkout: (set_up.append(checkout), (checkout / ".jarvis-ready").touch()))
    read = git(core, "rev-parse", "v1.0.0^{commit}")
    (core / "file").write_text("two\n", encoding="utf-8")
    git(core, "commit", "-qam", "two")
    git(core, "tag", "-f", "-a", "v1.0.0", "-m", "v1.0.0 again")
    fetched = tmp_path / "cache" / "jarvis" / "core" / f"v1.0.0-{git(core, 'rev-parse', 'v1.0.0^{commit}')}"
    if cached:
        cli_core.checkout_tag(f"file://{core}", "v1.0.0")
    monkeypatch.setattr(cli_core, "remote_commit", lambda _url, _ref: read)
    assert cli_core.checkout_tag(f"file://{core}", "v1.0.0") == fetched
    assert (fetched / "file").read_text(encoding="utf-8") == "two\n"
    assert [path.name for path in fetched.parent.iterdir()] == [fetched.name]
    assert set_up == [fetched]


def test_a_render_of_another_tag_pins_nothing_for_the_new_one(tmp_path: Path, core: Path, monkeypatch: pytest.MonkeyPatch,
                                                              capsys, handed) -> None:  # fmt: skip
    """A pin moved before its render runs the old tag's commit, or warns that the new tag moved."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr(cli_core, "setup", lambda checkout: (checkout / ".jarvis-ready").touch())
    old = cli_core.checkout_tag(f"file://{core}", "v1.0.0")
    git(core, "commit", "-q", "--allow-empty", "-m", "two")
    git(core, "tag", "-a", "v1.1.0", "-m", "v1.1.0")
    env_dir = _env(instance := _repo(tmp_path / "instance"), "env-x", "refs/tags/v1.1.0", f"file://{core}")
    _pins_commit(env_dir, "refs/tags/v1.0.0", old.name.rpartition("-")[2])
    monkeypatch.chdir(instance)
    with pytest.raises(SystemExit):
        cli.main(["render", "--check"])
    assert capsys.readouterr() == ("", "")
    assert handed == [(tmp_path / "cache" / "jarvis" / "core" / f"v1.1.0-{git(core, 'rev-parse', 'HEAD')}", ["render", "--check"])]


@pytest.mark.parametrize(
    ("where", "fix"),
    [
        pytest.param("core", "run UV_PROJECT_ENVIRONMENT={checkout}/.venv mise -C {checkout} run deps", id="a-core-checkout"),
        pytest.param("cache", "delete {checkout} and run again", id="a-cached-checkout"),
    ],
)
def test_a_checkout_without_its_cli_names_its_fix(tmp_path: Path, core: Path, monkeypatch: pytest.MonkeyPatch, capsys,
                                                  where: str, fix: str) -> None:
    """A core checkout without its CLI fails without naming its fix."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.delenv(cli_core.DELEGATED_VAR, raising=False)
    monkeypatch.setattr(cli_core, "setup", lambda checkout: (checkout / ".jarvis-ready").touch())
    _env(instance := _repo(tmp_path / "instance"), "env-x", "refs/tags/v1.0.0", f"file://{core}")
    monkeypatch.chdir(instance)
    tagged = git(core, "rev-parse", "v1.0.0^{commit}")
    checkout = core.resolve() if where == "core" else tmp_path / "cache" / "jarvis" / "core" / f"v1.0.0-{tagged}"
    assert cli.main(["--core", str(core), "render"] if where == "core" else ["render"]) == 4
    program = checkout / ".venv" / "bin" / "jarvis"
    assert capsys.readouterr() == ("", f"FAIL jarvis: {program} is missing; {fix.format(checkout=checkout)}\n")


# What the agent kit denies by module, for each command: frozen, since a kit someone copied can't follow a move.
_DENIED_MODULES = {
    "node": "jarvis.node.*",
    "drill": "jarvis.backups.drill*",
    "restore": "jarvis.backups.restore*",
    "app remove": "jarvis.features.app_hosting.remove*",
    "secrets mint": "jarvis.secrets.mint*",
    "verify": "jarvis.verify.run*",
    "describe": "jarvis.describe.run*",
}
_KIT = ["claude-settings.json", "cursor-cli.json"]


def _denies(kit: str, line: str) -> bool:
    """Whether kit's deny list blocks a shell line, as its client matches one."""
    program, _, args = line.partition(" ")
    for rule in json.loads((scaffold.KIT / "agents" / kit).read_text(encoding="utf-8"))["permissions"]["deny"]:
        client, _, pattern = rule.removesuffix(")").partition("(")
        if client == "Bash" and fnmatch.fnmatchcase(line, pattern):
            return True
        if client == "Shell" and fnmatch.fnmatchcase(program, pattern.partition(":")[0]) and fnmatch.fnmatchcase(args, pattern.partition(":")[2] or "*"):
            return True
    return False


@pytest.mark.parametrize("kit", _KIT)
def test_the_agent_kit_denies_the_module_each_command_runs(kit: str) -> None:
    """A denied command's module moved, or a kit's line names another, so python -m runs what the kit denies by name."""
    deny = (scaffold.KIT / "agents" / kit).read_text(encoding="utf-8")
    assert re.findall(r"\*(jarvis\..+)\)", deny) == list(_DENIED_MODULES.values())
    for denied, module in _DENIED_MODULES.items():
        run = {command.module for name, command in cli.COMMANDS.items() if name == denied or name.startswith(f"{denied} ")}
        assert run and not [each for each in run if not fnmatch.fnmatchcase(each, module)], denied


@pytest.mark.parametrize("kit", _KIT)
def test_the_agent_kit_denies_the_commands_that_reach_a_host_a_cluster_or_a_key(kit: str) -> None:
    """The kit lets an agent run a command that reaches a host, a cluster or a key, wherever --env stands, or denies one that only reads or writes the repository."""
    allowed = {"doctor", "validate", "render", "secrets encrypt", "app check"}
    for name in cli.COMMANDS:
        group, _, own = name.partition(" ")
        for line in (f"jarvis {name} --env home", f"jarvis --env home {name}", f"bin/jarvis {group} --env home {own}".rstrip()):
            assert _denies(kit, line) == (name not in allowed), line


def test_release_notes_are_the_tags_changelog_section() -> None:
    """A release's notes are its CHANGELOG.md section; a tag with none fails the release."""
    notes = subprocess.run([sys.executable, str(REPO_ROOT / "ci" / "release-notes"), "v0.2.0"],
                           capture_output=True, text=True, check=False)
    assert notes.returncode == 0 and "### Upgrading" in notes.stdout and "## " not in notes.stdout.replace("### ", "")
    missing = subprocess.run([sys.executable, str(REPO_ROOT / "ci" / "release-notes"), "v0.0.0-none"],
                             capture_output=True, text=True, check=False)
    assert (missing.returncode, missing.stderr) == (1, "CHANGELOG.md has no '## v0.0.0-none' section; add it before tagging\n")
