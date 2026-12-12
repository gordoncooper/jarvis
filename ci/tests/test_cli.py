"""The jarvis CLI: one entry point, run from an instance repo, for the env it names or the only one,
at the core release that env pins."""

from __future__ import annotations

import importlib
import json
import os
import stat
import subprocess
import sys
import types
from datetime import UTC, datetime
from pathlib import Path

import pytest
import sample
import yaml

from jarvis.apps import checkout
from jarvis.cli import core as cli_core
from jarvis.cli import doctor, up
from jarvis.cli import main as cli
from jarvis.env import scaffold, validate
from jarvis.env.pin import pin_problem
from jarvis.node import site
from support import REPO_ROOT, copy_sample, git, sample_root, serve_as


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
    """A core checkout whose HEAD is annotated tag v1.0.0. The CLI's own checkout is a folder git knows nothing of, so an
    env pinned to it hands off whatever checkout the suite runs in."""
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
    """Rule: --env and --core may come before or after the command, with = or a separate value."""
    assert cli.split_globals(argv) == expected


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        pytest.param(["render", "--env"], "--env needs a value", id="missing"),
        pytest.param(["--env", "a", "--env", "b", "render"], "--env given twice", id="repeated"),
    ],
)
def test_a_missing_or_repeated_global_is_a_usage_error(argv: list[str], message: str) -> None:
    """Rule: --env without a value, or given twice, is a usage error."""
    with pytest.raises(cli.UsageError) as raised:
        cli.split_globals(argv)
    assert str(raised.value) == message


def test_the_instance_is_the_git_repository_holding_envs(tmp_path: Path, capsys) -> None:
    """Rule: the instance is the git repository the command runs in, with nothing said, not any folder above it that
    holds envs/."""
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
    """Rule: where git cannot read the folder a command runs in, or it is in no repository, the nearest folder at or above
    it that holds envs/ is the instance, with one WARN a run of what git said, help and --core included, and the command
    goes on; the checkout it hands off to inherits that it was said, and says nothing more."""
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
    """Rule: --env is needed only when the repo holds several envs, and must name one of them."""
    assert cli.choose_env(_instance(tmp_path / "one", "home"), None) == "home"
    two = _instance(tmp_path / "two", "home", "lab")
    assert cli.choose_env(two, "lab") == "lab"
    for name, message in ((None, "this repo holds several envs; pass --env (home, lab)"),
                          ("nope", f"no env 'nope' in {two / 'envs'} (envs: home, lab)")):  # fmt: skip
        with pytest.raises(cli.UsageError) as raised:
            cli.choose_env(two, name)
        assert str(raised.value) == message


def test_usage_errors_exit_2_and_help_needs_no_instance(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """Rule: exit 2 for a usage error; jarvis --help, and a command's help as jarvis <command> --help
    or jarvis help <command>, work anywhere."""
    monkeypatch.chdir(tmp_path)
    usage = cli.__doc__ + "\n"
    assert "Exit codes" in usage
    # Each word is in the usage too, so each form must print the command's own help, and both the same.
    for command, words in (("restore", "--as-of"), ("site", "--tags"), ("up", "doctor, validate")):
        assert cli.main([command, "--help"]) == 0
        own = capsys.readouterr()
        assert cli.main(["help", command]) == 0
        assert capsys.readouterr() == own and words in own.out and own.out != usage and own.err == "", own
    # As a shell runs the installed script (own is up's help): main() gets the words typed, no more, and exits with its code.
    outside = "jarvis: run jarvis from inside an instance repo (a git repository that holds envs/)\n"
    for argv, code, out, err in (([], 2, usage, ""), (["--help"], 0, usage, ""), (["up", "--help"], 0, own.out, ""),
                                 (["help", "up"], 0, own.out, ""), (["--env", "lab", "verify"], 2, "", outside),
                                 (["bogus", "--env", "lab"], 2, "", "jarvis: unknown command 'bogus'; see jarvis --help\n")):  # fmt: skip
        shell = subprocess.run([str(Path(sys.executable).parent / "jarvis"), *argv], cwd=tmp_path, capture_output=True, text=True)
        assert (shell.returncode, shell.stdout, shell.stderr) == (code, out, err), argv


def test_every_command_names_a_module_that_has_its_entry(tmp_path: Path) -> None:
    """Rule: each command's module exists and has the entry the CLI calls."""
    for name, command in cli.COMMANDS.items():
        module = importlib.import_module(command.module)
        assert hasattr(module, "main" if command.takes_options else "run"), name


def test_core_runs_this_checkout_unpinned_and_says_so(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """Rule: --core <this checkout> runs it for an env pinned elsewhere, with a warning."""
    instance = _repo(copy_sample(tmp_path / "instance"))
    monkeypatch.chdir(instance / "envs")
    assert cli.main(["--core", str(REPO_ROOT), "render", "--check"]) == 0
    assert "WARN jarvis: unpinned run with --core: env-00 pins core v0.2.0" in capsys.readouterr().err
    assert os.environ["INSTANCE"] == str(instance)


def test_site_validates_an_env_with_hosted_apps_from_its_apps_repository(tmp_path: Path, monkeypatch, capsys) -> None:
    """Rule: every command whose run reads app files gets the apps checkout, with no APPS_REPO set:
    jarvis site validates an env that lists apps, at their pinned tags, then runs the playbook."""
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
    assert cli.main(["--core", str(REPO_ROOT), "site"]) == 0, capsys.readouterr()


def test_validate_checks_only_the_named_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Rule: jarvis validate limits the schema to its env, so each env is checked by the core it pins."""
    seen: list[str | None] = []
    monkeypatch.setattr(validate, "run", lambda instance: seen.append(os.environ.get("ENVS")) or 0)
    assert cli.COMMANDS["validate"].run(tmp_path, "lab", []) == 0
    assert seen == ["lab"]
    with pytest.raises(cli.UsageError) as raised:
        cli.COMMANDS["validate"].run(tmp_path, "lab", ["--extra"])
    assert str(raised.value) == "this command takes no arguments: --extra"


def test_app_remove_runs_for_the_env_and_any_other_app_command_is_a_usage_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """Rule: jarvis app remove hands its arguments to the command with the env; app with no or another subcommand is a usage error."""
    from jarvis.apps import remove

    seen: list[list[str]] = []
    monkeypatch.setattr(remove, "main", lambda argv: seen.append(argv) or 0)
    assert cli.COMMANDS["app"].run(Path("."), "lab", ["remove", "notes", "--force"]) == 0
    assert seen == [["--env", "lab", "notes", "--force"]]
    for args in ([], ["rm", "notes"]):
        with pytest.raises(cli.UsageError) as raised:
            cli.COMMANDS["app"].run(Path("."), "lab", args)
        assert str(raised.value) == "usage: jarvis app remove <name> [--force]"


def test_doctor_fails_an_age_key_others_can_read(tmp_path: Path) -> None:
    """Rule: the age key must be yours and mode 0600; a missing one says where it goes."""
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
    """Rule: doctor checks that every inventory host resolves, and names each one that does not."""
    env_dir = tmp_path / "envs" / "home"
    (env_dir / "inventory").mkdir(parents=True)
    (env_dir / "inventory" / "hosts.yml").write_text(
        "all:\n  hosts:\n    localhost: {}\n    nothing.invalid: {}\n", encoding="utf-8"
    )
    assert doctor.check_hosts(env_dir) == [
        ("PASS", "localhost resolves"),
        ("FAIL", "nothing.invalid does not resolve; add it on the router or in your DNS"),
    ]


def _git_reason(*command: str) -> str:
    """git's own reason for a failed command: all it printed, on one line, in its wording."""
    done = subprocess.run(["git", *command], capture_output=True, text=True, check=False)
    assert done.returncode != 0
    return " ".join(line.strip() for line in done.stderr.splitlines() if line.strip())


def _hangs(*_args, **kwargs):
    raise subprocess.TimeoutExpired(["git"], kwargs["timeout"])


@pytest.mark.parametrize(
    ("url", "run", "result"),
    [
        pytest.param("file://{remote}", None, ("PASS", "flux_git_repo_url {url} is readable"), id="readable"),
        pytest.param("", None, ("FAIL", "flux_git_repo_url is unset"), id="unset"),
        pytest.param("file:///nonexistent/instance", None, ("FAIL", "cannot read flux_git_repo_url {url} from here: {git}"),
                     id="unreadable"),
        # git ls-remote --exit-code says nothing when the repository has no HEAD.
        pytest.param("file://{empty}", None, ("FAIL", "cannot read flux_git_repo_url {url} from here: git ls-remote exit 2"),
                     id="empty"),
        pytest.param("https://forge.example/o/r", _hangs,
                     ("FAIL", "cannot read flux_git_repo_url {url} from here: git ls-remote had no answer in 60 s"), id="no-answer"),
    ],
)  # fmt: skip
def test_doctor_says_why_it_cannot_read_the_remote(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, url: str, run,
                                                    result: tuple[str, str]) -> None:
    """Rule: doctor's remote check passes a repository git can read, and otherwise names git's whole reason, or the
    wait it gave up on, rather than a bare FAIL or a traceback."""
    remote = _repo(tmp_path / "remote")
    git(remote, "commit", "-q", "--allow-empty", "-m", "one")
    url = url.format(remote=remote, empty=_repo(tmp_path / "empty"))
    env_dir = tmp_path / "envs" / "home"
    (env_dir / "values").mkdir(parents=True)
    (env_dir / "values" / "cluster-vars.yaml").write_text(f"flux_git_repo_url: '{url}'\n", encoding="utf-8")
    status, message = result
    if "{git}" in message:
        message = message.replace("{git}", _git_reason("ls-remote", "--exit-code", url, "HEAD"))
    if run is not None:
        monkeypatch.setattr(doctor.subprocess, "run", run)
    assert doctor.check_remote(env_dir) == [(status, message.format(url=url))]


@pytest.mark.parametrize(
    "where",
    [pytest.param("{source}", id="no-such-tag"), pytest.param("{tmp}/no-such-repository", id="no-such-repository")],
)
def test_a_core_that_cannot_be_fetched_names_its_pin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str) -> None:
    """Rule: a core release the cache cannot fetch names the tag, the URL and the settings to check, with git's
    whole reason, and leaves no checkout behind."""
    source = _repo(tmp_path / "core")
    git(source, "commit", "-q", "--allow-empty", "-m", "one")
    url = where.format(source=source, tmp=tmp_path)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    # The same fetch the cache makes, from a remote named origin.
    oracle = _repo(tmp_path / "oracle")
    git(oracle, "remote", "add", "origin", url)
    reason = _git_reason("-C", str(oracle), "fetch", "--quiet", "--update-head-ok", "--depth", "1", "--no-tags", "origin",
                         "refs/tags/v9.9.9:refs/tags/v9.9.9")
    with pytest.raises(cli_core.CoreError) as failed:
        cli_core.checkout_tag(url, "v9.9.9")
    assert str(failed.value) == f"core v9.9.9: cannot fetch refs/tags/v9.9.9 from {url}: {reason}; check core_git_ref and core_git_repo_url"
    assert not (tmp_path / "cache" / "jarvis" / "core" / "v9.9.9").exists()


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
def test_a_core_whose_tools_do_not_install_keeps_the_tools_reason(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, output: str,
                                                                  reason: str) -> None:
    """Rule: when a cached core's deps do not install, the error keeps the failing tool's reason, from its first
    error line on, not mise's step echoes before it nor only its closing line."""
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


def test_a_missing_tool_is_named(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """Rule: a command that needs a CLI the controller lacks names it, then stops."""
    from jarvis.env import runtime
    from jarvis.verify import platform

    monkeypatch.setenv("PATH", str(tmp_path / "empty-bin"))
    with pytest.raises(SystemExit) as stopped:
        runtime.kubectl(["get", "nodes"], repo_root=tmp_path, kubeconfig=tmp_path / "kubeconfig")
    with pytest.raises(SystemExit) as stopped_too:
        platform._run(["curl", "--version"])
    assert (stopped.value.code, stopped_too.value.code, capsys.readouterr().out) == (
        1, 1, "kubectl is not on PATH (run jarvis doctor)\ncurl is not on PATH (run jarvis doctor)\n")


def test_a_failed_sops_run_is_one_fail_line(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """Rule: a command whose sops run fails prints one FAIL line with sops's own reason and exits 4, with no
    traceback, and writes nothing."""
    instance = _repo(copy_sample(tmp_path / "instance"))
    (instance / ".sops.yaml").write_text("creation_rules: []\n", encoding="utf-8")
    plain = tmp_path / "plain.yaml"
    plain.write_text("apiVersion: v1\nkind: Secret\nmetadata: {name: sample-secret}\nstringData: {token: x}\n", encoding="utf-8")
    monkeypatch.chdir(instance)
    before = sorted(path for path in instance.rglob("*") if ".git" not in path.parts)
    assert cli.main(["--core", str(REPO_ROOT), "encrypt", "--name", "sample-secret", str(plain)]) == 4
    # Before it, --core's own WARN that the env pins another release.
    *warned, failed = capsys.readouterr().err.splitlines()
    assert (failed, [line for line in warned if not line.startswith("WARN jarvis: unpinned run with --core: ")]) == (
        "FAIL encrypt: sops could not encrypt envs/env-00/secrets/sample-secret.sops.yaml: error loading config: no matching"
        " creation rules found", [])
    assert sorted(path for path in instance.rglob("*") if ".git" not in path.parts) == before


@pytest.mark.parametrize("worktree", [pytest.param(False, id="clone"), pytest.param(True, id="worktree")])
def test_doctor_installs_the_hook_where_git_runs_it_and_keeps_anyone_elses(tmp_path: Path, worktree: bool) -> None:
    """Rule: doctor installs the pre-commit hook a fresh clone or worktree lacks where git runs it (a
    worktree's .git is a file and its hooks are the main repository's), and keeps anyone else's."""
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
    """Rule: doctor replaces the pre-commit hook an older release installed with this release's, once."""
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
    """Rule: the pre-commit hook runs jarvis validate for each env folder the commit stages a file in, and the first
    env's for a commit that touches none, so the secret scan reads every commit's staged files."""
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
    """Rule: the CLI's git calls name their own repository, so the pre-commit hook in a linked worktree, which git gives
    the worktree's GIT_DIR and GIT_INDEX_FILE, checks the pinned core out into the cache, a repository of its own, and
    leaves the instance's as it was: not bare, the commit holding only what was staged."""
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
    cached = tmp_path / "cache" / "jarvis" / "core" / "v9.9.9"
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


def _clone_state(clone: Path) -> tuple[str, str, str, bool]:
    """What a checkout, commit or fetch in the clone would change: its HEAD, status, refs and FETCH_HEAD."""
    return (git(clone, "rev-parse", "HEAD"), git(clone, "status", "--porcelain"), git(clone, "for-each-ref"),
            (clone / ".git" / "FETCH_HEAD").exists())  # fmt: skip


@pytest.mark.parametrize(
    ("change", "unread"),
    [
        pytest.param(lambda clone: None, "", id="at-the-tip"),
        pytest.param(_commit_here, "", id="a-local-commit"),
        pytest.param(lambda clone: (_commit_here(clone), git(clone, "push", "-q", "origin", "HEAD:main"),
                                    git(clone, "checkout", "-q", "--detach", "HEAD~1")), "", id="behind"),
        pytest.param(_forge_gone, "cannot read refs/heads/main from {gone}: {why}", id="forge-gone"),
    ],
)
def test_up_waits_for_the_commit_flux_reads_whatever_the_checkout_holds(tmp_path: Path, change, unread: str) -> None:
    """Rule: up waits for the tip of flux_git_ref at flux_git_repo_url and the env tree it holds, read from the forge,
    whatever this checkout holds, which is the user's and is left as it is; when it can't read the tip it says why, in
    git's words."""
    clone = _pushed_instance(tmp_path)
    change(clone)
    left = _clone_state(clone)
    origin, gone, tip = tmp_path / "origin.git", tmp_path / "gone.git", tmp_path / "tip"
    (tmp_path / "oracle").mkdir()
    git(tmp_path / "oracle", "init", "-q")
    why = subprocess.run(["git", "-C", str(tmp_path / "oracle"), "fetch", "-q", "--depth", "1", str(gone), "refs/heads/main"],
                         capture_output=True, text=True, check=False).stderr.splitlines()[0]  # fmt: skip
    pushed = [Path(path).name for path in git(origin, "ls-tree", "--name-only", "main", "envs/home/values/").splitlines()]
    expected = (("", unread.format(gone=gone, why=why)), None) if unread else ((git(origin, "rev-parse", "main"), ""), pushed)
    tip.mkdir()
    read = up.read_tip(clone, "home", tip)
    values = tip / "envs" / "home" / "values"
    files = sorted(path.name for path in values.iterdir()) if values.is_dir() else None
    assert (read, files, _clone_state(clone)) == (*expected, left)


def test_up_stops_at_the_first_failing_step(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """Rule: each step must pass before the next; the first failure's exit code is up's. Validate
    checks up's env only, as jarvis validate does, so each env is checked by the core it pins."""
    ran: list[str] = []

    def step(name: str, code: int = 0):
        return lambda *args, **kwargs: ran.append(name) or code

    monkeypatch.setattr(up.doctor, "run", step("doctor"))
    monkeypatch.setattr(up.validate, "run", lambda instance: ran.append(f"validate {os.environ['ENVS']}") or 0)
    monkeypatch.setattr(up.mint, "main", step("secrets"))
    monkeypatch.setattr(up.site, "main", step("site", 3))
    monkeypatch.setattr(up, "wait_for_flux", step("flux"))
    assert up.run(tmp_path, "home") == 3
    assert ran == ["doctor", "validate home", "secrets", "site"]
    banners = "".join(f"== up: {name}\n" for name in ("doctor", "validate", "secrets", "site"))
    assert capsys.readouterr().out == banners + "FAIL up: stopped at site (exit 3)\n"


_SHA = "0123456789abcdef0123456789abcdef01234567"


def _listing(*items: tuple[str, bool, int, str], archived: str = "2026-11-19T08:00:00Z",
             releases: tuple[tuple[str, bool, int], ...] = ()):
    """up's two kubectl lists for one poll: Kustomizations (name, Ready, observed generation,
    applied revision), each at generation 2 and last reconciled at 08:30 from the root source, with
    HelmReleases (name, Ready, observed generation) at generation 2; and that source, Ready, whose
    artifact is at the newest applied revision and was archived at archived."""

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
              "status": {"observedGeneration": 1, "conditions": [{"type": "Ready", "status": "True"}],
                         "artifact": {"revision": newest, "lastUpdateTime": archived}}}  # fmt: skip
    return [subprocess.CompletedProcess([], 0, json.dumps({"items": listed}), "") for listed in (body, [source])]


_RESOURCES = {"Kustomization": "kustomizations.kustomize.toolkit.fluxcd.io", "HelmRelease": "helmreleases.helm.toolkit.fluxcd.io",
              "GitRepository": "gitrepositories.source.toolkit.fluxcd.io"}


def _polls(*listings, calls: list[str] | None = None):
    """A kubectl for up that answers each poll from the next listing, the last one from then on; a
    listing that is a CompletedProcess fails that poll's reads. Each annotation is kept in calls."""
    queue = list(listings)

    def kubectl(args, **_kwargs):
        if args[0] == "annotate":
            assert calls is not None
            calls.append(" ".join(args))
            return subprocess.CompletedProcess(args, 0, "", "")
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
    """Rule: up waits for what Flux's build of the env says the cluster gets: the root, core's
    layers, the features stage and every app's wiring and own Kustomizations, and every HelmRelease
    (core's, a listed feature's, a chart app's), not a list of its own."""
    expected, error = up.expected_objects(sample_root("app-hosting", "app-dns"), "env-00")
    assert error is None, error
    assert {"flux-system", "platform-controllers", "platform-configs", "features", "app-notes-wiring"} <= set(expected)
    # A hosted app's own Kustomizations read the apps repository, so they are not held to the env's commit.
    assert expected["app-notes"] is False and expected["features"] is True
    # One release per level (core's, a listed feature's, a chart app's), and an object beside one that isn't a release.
    assert {"HelmRelease/cert-manager", "HelmRelease/k8s-gateway", "HelmRelease/app-lan-demo"} <= set(expected)
    assert "HelmRelease/app-lan-demo-values" not in expected


def _wait(monkeypatch: pytest.MonkeyPatch, expected: dict[str, bool], *listings, calls: list[str] | None = None) -> int:
    """up's Flux wait for expected at _SHA, kubectl answering from listings (_polls), its clock moving only as it sleeps."""
    monkeypatch.setattr(up, "expected_objects", lambda instance, env: (expected, None))
    monkeypatch.setattr(up, "read_tip", lambda instance, env, dest: (_SHA, ""))
    monkeypatch.setattr(up, "kubectl", _polls(*listings, calls=calls))
    monkeypatch.setattr(up, "_now", lambda: datetime(2026, 11, 19, 8, 50, tzinfo=UTC))
    monkeypatch.setenv("HOME", "/home/op")
    now = [0.0]
    monkeypatch.setattr(up, "_clock", lambda: now[0])
    monkeypatch.setattr(up, "_sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))
    return up.wait_for_flux(Path("."), "home")


def test_up_is_done_only_when_each_is_ready_for_its_spec_at_the_pushed_commit(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """Rule: a Ready root is not a Ready cluster: each expected Kustomization must exist, be Ready for its
    generation and, if it reads the root source, have applied the pushed commit (an older Ready is not). up says what
    it waits on whenever that changes, and asks Flux once per archive to apply one it would apply at its interval."""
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
    """Rule: up waits for each HelmRelease the env's tree holds to exist and be Ready for its spec, as verify's Flux Ready
    reads it, so its verify never meets a chart still installing (App DNS just switched on, a chart app)."""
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


_REFUSED = subprocess.CompletedProcess([], 1, "", "The connection to the server cp-1:6443 was refused\n")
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
    """Rule: when the wait runs out, up fails and names each Kustomization still waited for, with why, and kubectl's
    last error only when its last read failed."""
    assert _wait(monkeypatch, {"flux-system": True, "platform-configs": True}, *polls) == 1
    assert capsys.readouterr().out == (
        "up: waiting on flux-system, platform-configs\n"
        f"FAIL up: Flux is not Ready after 20 minutes: flux-system: not yet at 0123456789ab; platform-configs: not created yet{last}\n"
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
    """Rule: up's wait stops once kubectl fails three reads in a row, naming the kubeconfig, its server and kubectl's
    reason, rather than waiting 20 minutes; three failures with a read between them go on."""
    refused = subprocess.CompletedProcess([], 1, "", "The connection to the server cp-1:6443 was refused\n")
    between = [refused] if in_a_row else [_listing(("flux-system", True, 2, "f" * 40))]
    code = _wait(monkeypatch, {"flux-system": True}, refused, *between, refused, refused, _listing(("flux-system", True, 2, _SHA)))
    assert (code, capsys.readouterr().out) == (int(in_a_row), out)


def test_up_waits_on_the_env_tree_flux_reads_not_this_checkouts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """Rule: up's wait takes what to wait for from the env tree of the commit Flux reads, so a local commit that breaks
    this checkout's tree doesn't stop it before it reads Flux's objects."""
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
    assert up.wait_for_flux(clone, "env-00") == 1
    assert capsys.readouterr().out == ("FAIL up: kubectl with /home/op/.kube/jarvis-env-00.yaml cannot read Flux's objects at"
                                       " https://cp-1:6443, 3 times in a row: The connection to the server cp-1:6443 was refused\n")


def test_up_stops_when_the_tree_does_not_build(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """Rule: an env tree Flux cannot build fails up before it waits, with the build's error."""
    monkeypatch.setattr(up, "expected_objects", lambda instance, env: ({}, "flux build features failed: boom"))
    monkeypatch.setattr(up, "read_tip", lambda instance, env, dest: (_SHA, ""))
    assert up.wait_for_flux(Path("."), "home") == 1
    assert capsys.readouterr().out == "FAIL up: flux build features failed: boom\n"


def test_the_entry_point_loads_nothing_that_reads_core_trees() -> None:
    """Rule: an installed jarvis holds no core trees until it hands off to the pinned checkout, so
    its entry point imports only what choosing that checkout needs (no schema, no manifests)."""
    probe = "import json, sys, jarvis.cli.main; print(json.dumps(sorted(m for m in sys.modules if m.startswith('jarvis.'))))"
    loaded = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, check=True).stdout
    assert json.loads(loaded) == ["jarvis.cli", "jarvis.cli.core", "jarvis.cli.main", "jarvis.env", "jarvis.env.pin", "jarvis.paths"]


def test_version_names_this_release_and_each_envs_pin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """Rule: --version names this CLI's release and, inside an instance repo, the release each env pins."""
    monkeypatch.setattr(cli._core, "own_release", lambda: ("https://github.com/example/jarvis", "v9.9.9"))
    monkeypatch.chdir(_repo(tmp_path))
    assert cli.main(["--version"]) == 0
    assert capsys.readouterr().out == "jarvis v9.9.9 (https://github.com/example/jarvis)\n"
    _env(tmp_path, "home", "refs/tags/v9.9.8")
    _env(tmp_path, "lab", "refs/heads/main")
    assert cli.main(["--version"]) == 0
    assert capsys.readouterr().out == "jarvis v9.9.9 (https://github.com/example/jarvis)\nhome pins v9.9.8\nlab follows refs/heads/main\n"


def test_help_in_an_instance_is_the_pinned_releases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, handed) -> None:
    """Rule: a command's options are its env's release's; an installed CLI, which holds no core
    trees, hands --help off to that release like the command itself, with the env it chose."""
    for env in ("home", "lab"):
        _env(tmp_path, env, "refs/tags/v9.9.9", "https://github.com/example/jarvis")
    monkeypatch.chdir(_repo(tmp_path))
    monkeypatch.setattr(cli_core, "checkout", lambda env_dir, ref, url: tmp_path / "cached")
    with pytest.raises(SystemExit):
        cli.main(["validate", "--help"])
    assert handed == [(tmp_path / "cached", ["--env", "home", "validate", "--help"])]


def test_help_outside_an_instance_says_where_to_ask_when_this_cli_cannot_load_it(tmp_path: Path, monkeypatch, capsys) -> None:
    """Rule: an installed CLI without core trees answers --help outside an instance repo with where
    to run it, not a traceback."""
    monkeypatch.chdir(tmp_path)

    def missing(name: str):
        raise FileNotFoundError(f"{name}: schema/cluster-vars.schema.json")

    monkeypatch.setattr(cli.importlib, "import_module", missing)
    assert cli.main(["validate", "--help"]) == 0
    assert capsys.readouterr().out == (
        "jarvis validate: run jarvis validate --help from inside an instance repo; a command's options are"
        " those of the core release its env pins\n"
    )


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
    """Rule: a clean checkout at the env's tag is its pin, annotated or with untracked files; another commit, a changed
    tracked file, a tag the checkout lacks, or a branch the env follows, even at the tip of the checkout's own branch of
    that name, is not: a branch moves, so only its tip fetched into the cache runs."""
    if edit:
        (core / ("new" if edit == "untracked" else "file")).write_text("two\n", encoding="utf-8")
    if edit == "commit":
        git(core, "commit", "-q", "-am", "two")
    expected = message and message.format(tagged=git(core, "rev-parse", "v1.0.0^{commit}")[:12], head=git(core, "rev-parse", "HEAD")[:12])
    assert pin_problem(core, "env-x", ref) == expected


def test_an_env_pinned_elsewhere_runs_from_a_cached_checkout_of_its_tag(
    tmp_path: Path, core: Path, monkeypatch: pytest.MonkeyPatch, handed
) -> None:
    """Rule: when this checkout is not the env's pin, the command runs from a checkout of the
    pinned tag in the cache, cloned once and set up from its own lockfiles, with the same argv."""
    _env(instance := _repo(tmp_path / "instance"), "env-x", "refs/tags/v1.0.0", f"file://{core}")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.chdir(instance)
    set_up: list[Path] = []
    monkeypatch.setattr(cli_core, "setup", lambda checkout: set_up.append(checkout) or (checkout / ".jarvis-ready").touch())
    for _ in range(2):
        with pytest.raises(SystemExit):
            cli.main(["render", "--check"])
    cached = tmp_path / "cache" / "jarvis" / "core" / "v1.0.0"
    assert (cached / "file").read_text(encoding="utf-8") == "one\n"
    assert set_up == [cached]
    assert handed == [(cached, ["render", "--check"])] * 2


def test_a_tag_with_slashes_has_its_own_cached_checkout(tmp_path: Path, core: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Rule: a tag may hold slashes (release/1.0): its cached checkout nests, a second tag gets its own,
    and each is the tag even beside a branch of its name (an instance repository pushed under it)."""
    for args in (("tag", "release/1.0"), ("tag", "release/1.1"), ("checkout", "-q", "-b", "release/1.0")):
        git(core, *args)
    (core / "file").write_text("branch\n", encoding="utf-8")
    git(core, "commit", "-qam", "branch")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr(cli_core, "setup", lambda checkout: (checkout / ".jarvis-ready").touch())
    first = cli_core.checkout_tag(f"file://{core}", "release/1.0")
    second = cli_core.checkout_tag(f"file://{core}", "release/1.1")
    assert first == tmp_path / "cache" / "jarvis" / "core" / "release" / "1.0" and second.name == "1.1"
    assert (first / "file").read_text(encoding="utf-8") == (second / "file").read_text(encoding="utf-8") == "one\n"
    assert sorted(path.name for path in first.parent.iterdir()) == ["1.0", "1.1"]
    # at_tag, which decides whether init runs here: the checkout is the tag, the branch's tip is not.
    assert cli_core.at_tag(first, "release/1.0") and not cli_core.at_tag(core, "release/1.0")
    (first / "file").write_text("edited\n", encoding="utf-8")
    assert not cli_core.at_tag(first, "release/1.0")


def test_an_env_that_follows_a_branch_runs_its_tip_from_the_cache(
    tmp_path: Path, core: Path, monkeypatch: pytest.MonkeyPatch, capsys, handed
) -> None:
    """Rule: an env that follows a branch runs as a tag does, from a cached checkout of the branch's tip, set up once per
    tip, with a WARN naming the tip, whatever this checkout's own branch of that name holds; handed off to, that checkout
    runs the command without handing off again."""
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
        tips.append(git(core, "rev-parse", "HEAD")[:12])
        with pytest.raises(SystemExit):
            cli.main(["render", "--check"])
        assert capsys.readouterr() == ("", f"WARN jarvis: env-x follows refs/heads/main, not a tag: running its tip, {tips[-1]}\n")
    cached = [tmp_path / "cache" / "jarvis" / "core" / tip for tip in tips]
    assert handed == [(checkout, ["render", "--check"]) for checkout in cached]
    assert set_up == [cached[0], cached[2]]
    assert [(checkout / "file").read_text(encoding="utf-8") for checkout in cached] == ["one\n", "one\n", "two\n"]
    monkeypatch.setenv(cli_core.DELEGATED_VAR, "1")
    assert cli_core.runs_here(instance, "env-x", "refs/heads/main")


@pytest.mark.parametrize(
    ("ref", "cached", "out"),
    [
        pytest.param("refs/tags/v1.0.0", True, (0, "WARN jarvis: {values}: core_git_repo_url is not set; core v1.0.0 runs from"
                     " its cached checkout\n"), id="a-cached-tag"),
        pytest.param("refs/tags/v1.0.0", False, (3, "REFUSE jarvis: {values}: core_git_repo_url is not set\n"), id="a-tag-to-fetch"),
        pytest.param("refs/heads/main", True, (3, "REFUSE jarvis: {values}: core_git_repo_url is not set\n"), id="a-branch"),
    ],
)
def test_without_core_git_repo_url_only_a_cached_tag_runs(tmp_path: Path, core: Path, monkeypatch: pytest.MonkeyPatch,
                                                         capsys, handed, ref: str, cached: bool, out: tuple[int, str]) -> None:
    """Rule: an env with no core_git_repo_url runs its tag from the cache with a WARN; with nothing to fetch from, a tag
    the cache lacks or a branch's tip is refused (exit 3) before anything runs."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr(cli_core, "setup", lambda checkout: (checkout / ".jarvis-ready").touch())
    if cached:
        cli_core.checkout_tag(f"file://{core}", "v1.0.0")
    env_dir = _env(instance := _repo(tmp_path / "instance"), "env-x", ref)
    monkeypatch.chdir(instance)
    try:
        code = cli.main(["render", "--check"])
    except SystemExit as stop:
        code = stop.code
    status, err = out
    assert (code, capsys.readouterr()) == (status, ("", err.format(values=env_dir / "values" / "cluster-vars.yaml")))
    assert handed == ([(tmp_path / "cache" / "jarvis" / "core" / "v1.0.0", ["render", "--check"])] if status == 0 else [])


@pytest.mark.parametrize(
    ("where", "fix"),
    [
        pytest.param("core", "run UV_PROJECT_ENVIRONMENT={checkout}/.venv mise -C {checkout} run deps", id="a-core-checkout"),
        pytest.param("cache", "delete {checkout} and run again", id="a-cached-checkout"),
    ],
)
def test_a_checkout_without_its_cli_names_its_fix(tmp_path: Path, core: Path, monkeypatch: pytest.MonkeyPatch, capsys,
                                                  where: str, fix: str) -> None:
    """Rule: a core checkout without its CLI stops the run (exit 4), naming its fix: --core's checkout is set up with
    its deps task, which needs only mise, its venv where the CLI looks whatever the shell exports, and a cached one is
    made again."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.delenv(cli_core.DELEGATED_VAR, raising=False)
    monkeypatch.setattr(cli_core, "setup", lambda checkout: (checkout / ".jarvis-ready").touch())
    _env(instance := _repo(tmp_path / "instance"), "env-x", "refs/tags/v1.0.0", f"file://{core}")
    monkeypatch.chdir(instance)
    checkout = core.resolve() if where == "core" else tmp_path / "cache" / "jarvis" / "core" / "v1.0.0"
    assert cli.main(["--core", str(core), "render"] if where == "core" else ["render"]) == 4
    program = checkout / ".venv" / "bin" / "jarvis"
    assert capsys.readouterr() == ("", f"FAIL jarvis: {program} is missing; {fix.format(checkout=checkout)}\n")


def test_release_notes_are_the_tags_changelog_section() -> None:
    """Rule: a release's notes are its CHANGELOG.md section; a tag with none fails the release."""
    notes = subprocess.run([sys.executable, str(REPO_ROOT / "ci" / "release-notes"), "v0.2.0"],
                           capture_output=True, text=True, check=False)
    assert notes.returncode == 0 and "### Upgrading" in notes.stdout and "## " not in notes.stdout.replace("### ", "")
    missing = subprocess.run([sys.executable, str(REPO_ROOT / "ci" / "release-notes"), "v0.0.0-none"],
                             capture_output=True, text=True, check=False)
    assert (missing.returncode, missing.stderr) == (1, "CHANGELOG.md has no '## v0.0.0-none' section; add it before tagging\n")
