"""jarvis: run an instance repo's envs, at the core release each env pins.

  jarvis [--env <env>] [--core <path>] <command> [<args>]
  jarvis --version

Run it from inside an instance repo (the git repository that holds envs/). --env is needed only when
the repo holds more than one env; it may come before or after the command. A command runs at
the core release its env pins (core_git_ref): this checkout when it is that tag, otherwise a
checkout of the commit the env's render pins for it (the tag's own, when none is cached), cached
under ~/.cache/jarvis/core/<tag>-<commit> and set up from that release's own lockfiles.
An env that follows a branch runs the branch's tip the same way, with a warning. --core <path>
runs a local core checkout instead, whatever the env pins (core development).

Commands:
  init [<dir>]           Start an instance repo with its first env (jarvis init --help)
  env add <name>         Add another env (cluster) to this instance repo
  doctor                 Check this controller: CLIs, the age key, the remote, host names
  validate               Every env check: schema, wiring, committed files, secret scan
  render [--check]       Write the env's flux/ from its values; --check lists stale files
  secrets mint           Mint the env's missing secrets
  secrets rotate age|deploy-key
                         Put a new working key, or a new Flux deploy key, in place of the old
  secrets encrypt --name <n>
                         Encrypt a Secret manifest (a file or stdin) into the env's secrets/
  secrets check-key --key-file <file>
                         Prove an age key copy decrypts one of the env's secrets
  node prep <host>       Prepare a new node: the Ansible user, key login, passwordless sudo
  node apply [--tags] [--limit] [--check]
                         Apply the env's hosts with core's Ansible playbook
  node update [--limit] [--check]
                         OS updates and reboots, one node at a time, each verified
  up                     doctor, validate, secrets mint, node apply, wait for Flux, verify
  verify                 Standing checks of the running cluster; --smoke adds short-lived probes
  describe [<subject> [<name>]] [--json]
                         The env from its values and cluster, judging nothing: its brief, nodes, cluster or apps
  drill                  Scratch-volume and etcd restore drill
  restore (--namespace <ns> [--give-up] | --all) [--as-of <time>]
                         Restore backed-up volumes; run again, it finishes one that stopped
  app check <folder>...  Check hosted app folders against core's app rules; outside an instance
                         repo too, at the core release this CLI came from
  app remove <name> [--force]
                         Delete what a hosted app the env no longer lists left in the cluster

Each command's own options: jarvis <command> --help or jarvis help <command>, from inside the
instance repo (they are those of the release the env pins); init, env add and app check show
theirs anywhere. jarvis passes --env itself when the repo holds one env.

Exit codes: 0 ok, 1 a check or a step failed, 2 usage error, 3 refused for safety (nothing changed),
4 the environment is wrong (a missing tool, key or access), 130 stopped with Ctrl-C.
"""

from __future__ import annotations

import importlib
import os
import re
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

# Only what deciding which core runs needs: an installed CLI that is not the env's pin holds no
# core trees (schema, manifests), so nothing that reads them may load before it hands off.
from jarvis.cli import core as _core
from jarvis.env.pin import TAG_PREFIX, PinError, core_pin, pin_problem
from jarvis.paths import PRODUCT_ROOT, git_env

USAGE = 2
REFUSED = 3
ENVIRONMENT = 4
INTERRUPTED = 130
INSTANCE_VAR = "INSTANCE"
# The folder find_instance walked up to, once it has said so: a checkout a command hands off to,
# whatever its release, inherits it and says it no more.
WALKED_VAR = "JARVIS_WALKED_UP"


class UsageError(Exception):
    pass


def split_globals(argv: list[str]) -> tuple[str | None, str | None, list[str]]:
    """Take --env and --core out of argv, wherever they are. Returns (env, core, the rest)."""
    found: dict[str, str] = {}
    rest: list[str] = []
    i = 0
    while i < len(argv):
        arg = argv[i]
        name, sep, value = arg.partition("=")
        if name in ("--env", "--core"):
            if not sep:
                if i + 1 >= len(argv):
                    raise UsageError(f"{name} needs a value")
                value = argv[i + 1]
                i += 1
            if name in found:
                raise UsageError(f"{name} given twice")
            found[name] = value
        else:
            rest.append(arg)
        i += 1
    return found.get("--env"), found.get("--core"), rest


def find_instance(start: Path) -> Path:
    """The git repository start is in, or else the nearest folder at or above it that holds envs/, with one WARN."""
    proc = subprocess.run(["git", "-C", str(start), "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=False,
                          env=git_env())
    if proc.returncode == 0:
        found = Path(proc.stdout.strip())
    else:
        found = next((folder for folder in (start.resolve(), *start.resolve().parents) if (folder / "envs").is_dir()), None)
        if found is not None and os.environ.get(WALKED_VAR) != str(found):
            said = next((line.strip() for line in proc.stderr.splitlines() if line.strip()), "no output")
            print(f"WARN jarvis: git cannot read {start} ({said}); going on in {found}, which holds envs/", file=sys.stderr)
            os.environ[WALKED_VAR] = str(found)
    if found is None or not (found / "envs").is_dir():
        raise UsageError("run jarvis from inside an instance repo (a git repository that holds envs/)")
    return found


def choose_env(instance: Path, name: str | None) -> str:
    envs = sorted(path.name for path in (instance / "envs").iterdir() if path.is_dir())
    if name is not None:
        if name not in envs:
            raise UsageError(f"no env {name!r} in {instance / 'envs'} (envs: {', '.join(envs) or 'none'})")
        return name
    if len(envs) == 1:
        return envs[0]
    if not envs:
        raise UsageError(f"{instance / 'envs'} holds no env")
    raise UsageError(f"this repo holds several envs; pass --env ({', '.join(envs)})")


def activate_toolchain(core: Path) -> None:
    """Put the core checkout's pinned CLIs (mise) and its venv first on PATH; without mise, the machine's own CLIs run."""
    paths = _core.pinned_tool_paths(core) or []
    paths.append(str(Path(sys.executable).parent))
    os.environ["PATH"] = os.pathsep.join([*paths, os.environ.get("PATH", "")])


@dataclass(frozen=True)
class Command:
    """A command: the module that holds it, and how it runs for one env of an instance."""

    module: str
    run: Callable[[Path, str, list[str]], int]
    # Options of its own (jarvis <command> --help shows them); otherwise its docstring is the help.
    takes_options: bool = True
    # The module's function that parses them.
    entry: str = "main"


def _module_main(module: str, entry: str = "main", *, takes_env: bool = True) -> Command:
    """A command that is its module's entry, given the env unless it takes none."""

    def command(instance: Path, env: str, args: list[str]) -> int:
        return getattr(importlib.import_module(module), entry)(["--env", env, *args] if takes_env else args)

    return Command(module, command, entry=entry)


def _plain(module: str, run: Callable[[Path, str], int]) -> Command:
    """A command that takes no options."""

    def command(instance: Path, env: str, args: list[str]) -> int:
        if args:
            raise UsageError(f"this command takes no arguments: {' '.join(args)}")
        return run(instance, env)

    return Command(module, command, takes_options=False)


def _doctor(instance: Path, env: str) -> int:
    from jarvis.cli import doctor

    return doctor.run(instance, instance / "envs" / env)


def _validate(instance: Path, env: str) -> int:
    from jarvis.env import validate

    return validate.run_env(instance, env)


def _up(instance: Path, env: str) -> int:
    from jarvis.cli import up

    return up.run(instance, env)


# Each command by the words that name it: a first word shared by several is a group.
COMMANDS: dict[str, Command] = {
    "doctor": _plain("jarvis.cli.doctor", _doctor),
    "validate": _plain("jarvis.env.validate", _validate),
    "render": _module_main("jarvis.render.env"),
    "secrets mint": _module_main("jarvis.secrets.mint"),
    "secrets rotate": _module_main("jarvis.secrets.mint", "rotate_main"),
    "secrets encrypt": _module_main("jarvis.secrets.encrypt"),
    "secrets check-key": _module_main("jarvis.secrets.age_key_check"),
    "node prep": _module_main("jarvis.node.prep"),
    "node apply": _module_main("jarvis.node.site"),
    "node update": _module_main("jarvis.node.site", "update_main"),
    "up": _plain("jarvis.cli.up", _up),
    "verify": _module_main("jarvis.verify.run"),
    "describe": _module_main("jarvis.describe.run"),
    "drill": _module_main("jarvis.backups.drill"),
    "restore": _module_main("jarvis.backups.restore"),
    "app check": _module_main("jarvis.features.app_hosting.check", takes_env=False),
    "app remove": _module_main("jarvis.features.app_hosting.remove"),
}


def _listed(name: str) -> str:
    """The lines jarvis --help gives a command, or each command of a group; an unknown name is a usage error."""
    if name not in {word for known in COMMANDS for word in (known, known.partition(" ")[0])}:
        raise UsageError(f"unknown command {name!r}; see jarvis --help")
    commands = (__doc__ or "").partition("\nCommands:\n")[2].partition("\n\n")[0]
    return "\n".join(re.findall(rf"^  {name}\b.*(?:\n {{3,}}.*)*", commands, re.MULTILINE))


def _help(name: str) -> int:
    """A command's own help: its options, or its docstring when it takes none."""
    command = COMMANDS[name]
    module = importlib.import_module(command.module)
    if not command.takes_options:
        print(module.__doc__)
        return 0
    try:
        getattr(module, command.entry)(["--help"])
    except SystemExit as exc:
        return int(exc.code or 0)
    return 0


def _version() -> int:
    """The release this CLI came from and, inside an instance repo, the release each env pins."""
    own = _core.own_release()
    print(f"jarvis {own[1]} ({own[0]})" if own else "jarvis: release unknown (not installed from git+<url>@<tag>)")
    try:
        instance = find_instance(Path.cwd())
    except UsageError:
        return 0
    for env_dir in sorted(path for path in (instance / "envs").iterdir() if path.is_dir()):
        try:
            ref, _ = core_pin(env_dir)
        except PinError as exc:
            print(f"{env_dir.name}: {exc}")
        else:
            print(f"{env_dir.name} pins {ref.removeprefix(TAG_PREFIX)}" if ref.startswith(TAG_PREFIX) else f"{env_dir.name} follows {ref}")
    return 0


def _take(args: list[str], name: str) -> tuple[str | None, list[str]]:
    """Take one --<name> <value> option out of args."""
    for i, arg in enumerate(args):
        if arg == name and i + 1 < len(args):
            return args[i + 1], args[:i] + args[i + 2 :]
        if arg.startswith(name + "="):
            return arg.partition("=")[2], args[:i] + args[i + 1 :]
    return None, args


def _at_core(core: str | None, argv: list[str]) -> None:
    """--core: that checkout runs argv as it is, whatever an env pins."""
    if core is not None:
        os.environ[_core.UNPINNED_VAR] = "1"
        checkout = Path(core).expanduser().resolve()
        if checkout != PRODUCT_ROOT:
            _core.hand_off(checkout, argv)


def _run(name: str, command: Callable[[], int]) -> int:
    """command's exit code; an EnvError that stops it prints one line and gives its own."""
    from jarvis.env.runtime import EnvError

    try:
        return command()
    except EnvError as exc:
        print(f"{exc.word} {name}: {exc}", file=sys.stderr)
        return exc.code


def _start(command: str, args: list[str], core: str | None, env_name: str | None) -> int:
    """jarvis init and jarvis env add: the new env pins the core release this CLI came from, or --core-url and --core-ref's."""
    from jarvis.cli import init

    if command == "env" and (not args or args[0] != "add"):
        raise UsageError("usage: jarvis env add <name> --domain <dns suffix> --node <host>[:<roles>] ...")
    if "-h" in args or "--help" in args:
        init.parser("init" if command == "init" else "env add").print_help()
        return 0
    url, args = _take(args, "--core-url")
    tag, args = _take(args, "--core-ref")
    if env_name is not None:
        args = ["--env", env_name, *args] if command == "init" else args
    _at_core(core, [command, *args, *(["--core-url", url] if url else []), *(["--core-ref", tag] if tag else [])])
    if not (url and tag):
        own = _core.own_release()
        if own is None:
            raise UsageError(f"jarvis {command} cannot tell which core release it is; pass --core-url and --core-ref")
        url, tag = url or own[0], tag or own[1]
    tag = tag.removeprefix(TAG_PREFIX)
    if not os.environ.get(_core.UNPINNED_VAR) and not _core.at_tag(PRODUCT_ROOT, tag):
        if os.environ.get(_core.DELEGATED_VAR):
            raise _core.CoreError(f"{PRODUCT_ROOT} is not core {tag}")
        _core.hand_off(_core.checkout_tag(url, tag), [command, *args, "--core-url", url, "--core-ref", tag])
    activate_toolchain(PRODUCT_ROOT)
    return _run(command, lambda: init.run_init(args, (url, tag)) if command == "init"
                else init.run_env_add(find_instance(Path.cwd()), args[1:], (url, tag)))


def _app_check(args: list[str], core: str | None, wants_help: bool) -> int:
    """jarvis app check outside an instance repo: at the core release this CLI came from, or --core's checkout."""
    argv = ["app", "check", *args]
    _at_core(core, argv)
    if wants_help:
        return _help("app check")
    if not (os.environ.get(_core.UNPINNED_VAR) or os.environ.get(_core.DELEGATED_VAR)):
        own = _core.own_release()
        if own is None:
            raise UsageError("jarvis app check cannot tell which core release it is; run it from inside an instance repo, or pass --core")
        try:
            checkout = _core.checkout_tag(*own)
        except _core.CoreError as unread:
            checkout = _core.newest(own[1], unread)
        _core.hand_off(checkout, argv)
    activate_toolchain(PRODUCT_ROOT)
    return _run("app check", lambda: COMMANDS["app check"].run(Path.cwd(), "", args))


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        return _main(argv)
    except UsageError as exc:
        print(f"jarvis: {exc}", file=sys.stderr)
        return USAGE
    except PinError as exc:
        print(f"REFUSE jarvis: {exc}", file=sys.stderr)
        return REFUSED
    except _core.CoreError as exc:
        print(f"FAIL jarvis: {exc}", file=sys.stderr)
        return ENVIRONMENT
    except FileNotFoundError as exc:
        if exc.filename is None or os.sep in str(exc.filename):
            raise
        # A program jarvis runs by its name: git, age-keygen, ssh-keygen.
        print(f"FAIL jarvis: {exc.filename} is not on PATH (run jarvis doctor)", file=sys.stderr)
        return ENVIRONMENT
    except KeyboardInterrupt:
        print("\njarvis: stopped with Ctrl-C", file=sys.stderr)
        return INTERRUPTED


def _main(argv: list[str]) -> int:
    env_name, core, rest = split_globals(argv)
    if rest[:1] == ["--version"]:
        return _version()
    if rest[:1] == ["help"] and rest[1:]:
        rest = [*rest[1:], "--help"]
    if not rest or rest[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0 if rest else USAGE
    if rest[0] in ("init", "env"):
        return _start(rest[0], rest[1:], core, env_name)
    name, args = (" ".join(rest[:2]), rest[2:]) if " ".join(rest[:2]) in COMMANDS else (rest[0], rest[1:])
    wants_help = "-h" in args or "--help" in args
    try:
        # Before any hand-off, so a WARN of where it runs is said here, once.
        instance = find_instance(Path.cwd())
    except UsageError:
        listed = _listed(name)
        if name == "app check" and env_name is None:
            return _app_check(args, core, wants_help)
        if not wants_help:
            raise
        print(f"{listed}\n\nIts options are those of the core release an env pins: run jarvis {name} --help from inside an instance repo")
        return 0
    if wants_help and env_name is None:
        # Any env's release shows the options; with several, the first stands in for --env.
        envs = sorted(path.name for path in (instance / "envs").iterdir() if path.is_dir())
        env_name = envs[0] if envs else None
    _at_core(core, [*(["--env", env_name] if env_name else []), *rest])
    env = choose_env(instance, env_name)
    env_dir = instance / "envs" / env
    ref, url = core_pin(env_dir)
    if not _core.runs_here(instance, env, ref):
        if os.environ.get(_core.DELEGATED_VAR):
            raise _core.CoreError(f"{PRODUCT_ROOT} is not {env}'s pinned core: {pin_problem(PRODUCT_ROOT, env, ref)}")
        _core.hand_off(_core.checkout(env_dir, ref, url), ["--env", env, *rest] if wants_help else argv)
    if os.environ.get(_core.UNPINNED_VAR) and instance != PRODUCT_ROOT:
        problem = pin_problem(PRODUCT_ROOT, env, ref)
        if problem:
            print(f"WARN jarvis: unpinned run with --core: {problem}", file=sys.stderr)
    # Judged here, by the release the env pins, whose commands may not be the installed CLI's.
    listed = _listed(name)
    if name not in COMMANDS:
        if not wants_help:
            raise UsageError(f"usage: jarvis {name} <command>, one of:\n{listed}")
        print(listed)
        return 0
    if wants_help:
        return _help(name)
    activate_toolchain(PRODUCT_ROOT)
    if instance != PRODUCT_ROOT:
        os.environ[INSTANCE_VAR] = str(instance)
    return _run(name, lambda: COMMANDS[name].run(instance, env, args))


if __name__ == "__main__":
    sys.exit(main())
