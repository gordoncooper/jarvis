"""jarvis init and jarvis env add: start an instance repo, or add a cluster to one.

  jarvis init [<dir>] --env <name> --domain <dns suffix> --repo-url <url> --node <host>[:<roles>] ...
  jarvis env add <name> --domain <dns suffix> --node <host>[:<roles>] ...

init makes <dir> (default: here; it must be empty) a git repo holding one env: its values, its
inventory, .sops.yaml, a README, and unless --no-ci the Renovate config and the CI caller. It
creates the working age key if there is none, makes the offline recovery key and prints its
private half once, mints the env's secrets (jarvis secrets), seals a read-only deploy key for an
ssh:// --repo-url, renders the env and installs a pre-commit hook. The env passes jarvis validate
as soon as init returns, once each listed feature's own sealed file is sealed (init names it). env add does the same for one more env in an existing repo. Each env is
independent: its own working key (env add's default: ~/.config/sops/age/<env>.txt), its own
recovery key and its own .sops.yaml rule, so no env's key opens another env's secrets.

The env pins the core release this command runs from. Omitted values are asked for when run
from a terminal.

Roles: control_plane, workers, backup, edge, gpu. A lone --node <host> gets every role but gpu.
"""

from __future__ import annotations

import argparse
import os
import shlex
import shutil
import sys
import tempfile
from pathlib import Path

import yaml

from jarvis import features as _features
from jarvis.env import scaffold
from jarvis.secrets import age as _age
from jarvis.secrets import mint
from jarvis.secrets import recipients as _recipients
from jarvis.secrets import sops as _sops


def parser(command: str) -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog=f"jarvis {command}", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
        # jarvis/cli/main.py takes these two out before this parser runs.
        epilog="--core-url <url> --core-ref <tag>: pin another core release than this CLI's own (both, from a core checkout)",
    )
    if command == "init":
        p.add_argument("dir", nargs="?", default=".", help="The new instance repo (default: here; must be empty)")
        p.add_argument("--env", dest="name", help="The first env's name (a DNS label)")
        p.add_argument("--repo-url", help="Where Flux reads this repo: ssh://git@<forge>/<owner>/<repo> or https://")
        p.add_argument("--branch", default="main", help="The branch Flux follows (default: main)")
        p.add_argument("--no-ci", action="store_true", help="Write no CI workflow or Renovate config")
        p.add_argument(
            "--with-agents",
            action="store_true",
            help="Add the coding-agent kit: AGENTS.md, CLAUDE.md and the deny lists in .claude/ and .cursor/",
        )
    else:
        p.add_argument("name", help="The new env's name (a DNS label)")
        p.add_argument(
            "--new-restic-password",
            action="store_true",
            help="Add an env of a name git already holds backup credentials for: mint new ones, which open none of its old backups",
        )
    p.add_argument(
        "--recovery-recipient",
        help="Use this age public key as the env's recovery key instead of making one (it must be offline)",
    )
    p.add_argument("--domain", help="The env's DNS suffix, e.g. home.arpa")
    p.add_argument("--node", action="append", default=[], help="<host> or <host>:<role>,<role> (repeat per node)")
    p.add_argument("--ssh-user", help="The user Ansible logs in as on the nodes (asked for from a terminal; default: the schema's)")
    p.add_argument("--time-zone", default="Etc/UTC", help="The nodes' time zone (default: Etc/UTC)")
    p.add_argument("--feature", action="append", default=[], choices=tuple(_features.ROWS), help="Turn a feature on (repeat)")
    p.add_argument(
        "--with-examples",
        action="store_true",
        help="Turn on app-hosting with the example apps (jarvis/kit/examples-apps.yaml), for a first-run tour",
    )
    default = f"SOPS_AGE_KEY_FILE, else {scaffold.DEFAULT_KEY_FILE}" if command == "init" else scaffold.env_key_file("<name>")
    p.add_argument(
        "--age-key-file",
        default="",
        help=f"The env's working age key, recorded as its age_key_file and made if missing (default: {default})",
    )
    return p


def _ask(value: str | None, question: str) -> str:
    if value:
        return value
    if not sys.stdin.isatty():
        raise scaffold.ScaffoldError(f"missing {question} (pass it as a flag, or run from a terminal)")
    answer = input(f"{question}: ").strip()
    if not answer:
        raise scaffold.ScaffoldError(f"missing {question}")
    return answer


def _ssh_user(given: str | None) -> str:
    """--ssh-user, or the answer from a terminal; blank or no terminal writes none, so the schema's default holds."""
    from jarvis.schema.env import DEFAULT_SSH_USER

    if given or not sys.stdin.isatty():
        return given or ""
    return input(f"the user Ansible logs in to the nodes as (--ssh-user; blank for {DEFAULT_SSH_USER}): ").strip()


def _spec(args: argparse.Namespace, *, name: str, repo_url: str, branch: str, core: tuple[str, str], key_file: str) -> scaffold.EnvSpec:
    domain = _ask(args.domain, "the env's DNS suffix (--domain)")
    raw_nodes = args.node or [_ask(None, "the first node's host name (--node)")]
    nodes = [scaffold.Node.parse(text, only=len(raw_nodes) == 1) for text in raw_nodes]
    features = list(dict.fromkeys(args.feature + (["app-hosting"] if args.with_examples else [])))
    age_key_file = args.age_key_file or key_file
    if _age.key_path(age_key_file) != Path(age_key_file).expanduser():
        # Every command reads SOPS_AGE_KEY_FILE before age_key_file, so the env must record that key.
        raise scaffold.ScaffoldError(
            f"SOPS_AGE_KEY_FILE ({os.environ['SOPS_AGE_KEY_FILE']}) is not the age_key_file the env would record "
            f"({age_key_file}); unset it, or pass the same path as --age-key-file"
        )
    return scaffold.EnvSpec(
        name=name,
        domain=domain,
        repo_url=repo_url,
        core_url=core[0],
        core_tag=core[1],
        nodes=nodes,
        branch=branch,
        ssh_user=_ssh_user(args.ssh_user),
        time_zone=args.time_zone,
        features=features,
        age_key_file=age_key_file,
        examples=args.with_examples,
    )


def _refuse_shared_keys(instance: Path, spec: scaffold.EnvSpec, given_recovery: str | None) -> None:
    """Before any key is made or printed: the env's keys are no other env's, and a given recovery key is an age public key."""
    taken = _age.every_recipient(instance / ".sops.yaml")
    path = _age.key_path(spec.age_key_file)
    if path.exists() and taken & set(_age.public_keys(path)):
        raise scaffold.ScaffoldError(
            f"the age key file {path} holds another env's key, a recipient of its rule in .sops.yaml; each env has its own: "
            f"pass another --age-key-file (default {scaffold.env_key_file(spec.name)})"
        )
    if given_recovery and not _age.PUBLIC_KEY.fullmatch(given_recovery):
        raise scaffold.ScaffoldError(f"--recovery-recipient {given_recovery!r} is not an X25519 age public key (age1...); {_age.KIND}")
    if given_recovery in taken:
        raise scaffold.ScaffoldError(f"--recovery-recipient {given_recovery} is another env's recipient in .sops.yaml; each env has its own")


def _working_key(spec: scaffold.EnvSpec) -> str:
    path = _age.key_path(spec.age_key_file)
    if path.exists():
        public = _age.public_key(path)
        print(f"PASS age key {path} (public key {public})")
        return public
    public = _age.create_key(path)
    print(f"PASS created the age key {path} (mode 0600, public key {public})")
    return public


def _recovery_key(given: str | None) -> str:
    if given:
        return given
    secret, public = _age.new_key_in_memory()
    _recipients.print_recovery_key(secret, public)
    return public


def _secrets(instance: Path, spec: scaffold.EnvSpec, *, new_restic_password: bool = False) -> None:
    """Mint the env's own secrets (k3s tokens, CA, restic login), so the new env is whole."""
    os.environ["INSTANCE"] = str(instance)
    for path in mint.bootstrap(spec.name, new_restic_password=new_restic_password):
        print(f"PASS minted {path}")


def _deploy_key(instance: Path, spec: scaffold.EnvSpec) -> str | None:
    if not spec.repo_url.startswith("ssh://"):
        return None
    private, public = scaffold.deploy_key(spec.name)
    _sops.encrypt_secret_to_file(
        repo_root=instance,
        env=spec.name,
        name="flux-deploy-key",
        document=yaml.safe_load(scaffold.deploy_key_secret(private)),
        sops_bin=_sops.require_sops(),
    )
    print(f"PASS sealed envs/{spec.name}/secrets/flux-deploy-key.sops.yaml")
    return public


def _finish(instance: Path, spec: scaffold.EnvSpec, deploy_public: str | None, skipped: list[str], *, push: str, flag: str = "") -> None:
    """Render the env and print the next steps. flag: the --env each command needs in a repo of several envs."""
    from jarvis.render import env as _render

    os.environ["INSTANCE"] = str(instance)
    _render.render_env(instance / "envs" / spec.name, instance)
    print(f"PASS rendered envs/{spec.name}/flux/")
    for line in skipped:
        print(f"WARN skipped {line}")
    steps = []
    if deploy_public:
        steps.append(f"Add this read-only deploy key to the repository on your forge (write access off):\n       {deploy_public}")
    steps += [
        f"Seal envs/{spec.name}/secrets/{file}, as core/feature/{name}/CONTRACT.md says:"
        f" jarvis encrypt --env {spec.name} --name {file.removesuffix('.sops.yaml')} <manifest>"
        for name in spec.features
        for file in _features.ROWS[name].sealed
    ]
    others = " (and each other node)" if len(spec.nodes) > 1 else ""
    steps.append(f"Prepare the node: jarvis node prep{flag} {spec.nodes[0].name}{others}")
    steps.append(f"Commit and push: git add -A && git commit -m '{spec.name}: first cluster' && {push}")
    steps.append(f"jarvis up{flag}")
    print("\nNext:")
    for number, step in enumerate(steps, start=1):
        print(f"  {number}. {step}")


def _missing_tools(spec: scaffold.EnvSpec) -> list[str]:
    needed = ["git", "age-keygen", "sops"] + (["ssh-keygen"] if spec.repo_url.startswith("ssh://") else [])
    return [tool for tool in needed if shutil.which(tool) is None]


def _refuse_missing_tools(command: str, spec: scaffold.EnvSpec) -> bool:
    """Check the tools before the first write, so a missing one leaves nothing half made."""
    missing = _missing_tools(spec)
    if missing:
        print(f"FAIL {command}: not on PATH: {', '.join(missing)} (run jarvis doctor)", flush=True)
    return bool(missing)


def _render_first(spec: scaffold.EnvSpec) -> None:
    """Render the env once in a scratch folder: what stops a render (the examples' repository or a chart out of reach) stops here, before the first write."""
    from jarvis.render import env as _render

    with tempfile.TemporaryDirectory(prefix="jarvis-init-") as scratch:
        _render.render_env(scaffold.write_env(Path(scratch), spec), Path(scratch))


def run_init(argv: list[str], core: tuple[str, str]) -> int:
    args = parser("init").parse_args(argv)
    instance = Path(args.dir).expanduser().resolve()
    if instance.exists() and any(instance.iterdir()):
        print(f"REFUSE init: {instance} is not empty", flush=True)
        return 3
    name = _ask(args.name, "the first env's name (--env)")
    repo_url = _ask(args.repo_url, "the URL Flux reads this repo from (--repo-url)")
    key_file = os.environ.get("SOPS_AGE_KEY_FILE") or scaffold.DEFAULT_KEY_FILE
    spec = _spec(args, name=name, repo_url=repo_url, branch=args.branch, core=core, key_file=key_file)
    spec.check()
    if _refuse_missing_tools("init", spec):
        return 4
    _refuse_shared_keys(instance, spec, args.recovery_recipient)
    _render_first(spec)
    instance.mkdir(parents=True, exist_ok=True)
    scaffold.git_init(instance, spec.branch)
    working = _working_key(spec)
    recovery = _recovery_key(args.recovery_recipient)
    scaffold.write_env(instance, spec)
    scaffold.write_sops_rule(instance, spec.name, [working, recovery])
    skipped = scaffold.write_repo_files(instance, spec, ci=not args.no_ci, agents=args.with_agents)
    _secrets(instance, spec)
    deploy_public = _deploy_key(instance, spec)
    print(f"PASS installed the pre-commit hook {scaffold.install_hook(instance).relative_to(instance)}")
    push = f"git remote add origin {shlex.quote(spec.repo_url)} && git push -u origin {shlex.quote(spec.branch)}"
    _finish(instance, spec, deploy_public, skipped, push=push)
    return 0


def run_env_add(instance: Path, argv: list[str], core: tuple[str, str]) -> int:
    args = parser("env add").parse_args(argv)
    existing = sorted(path.name for path in (instance / "envs").iterdir() if path.is_dir())
    if not existing:
        print("REFUSE env add: envs/ holds no env to add to; run jarvis init first", flush=True)
        return 3
    # The repository Flux reads, and its branch, are the repo's: the first env's.
    cluster_vars = (instance / "envs" / existing[0] / "values" / "cluster-vars.yaml").read_text(encoding="utf-8")
    first = yaml.safe_load(cluster_vars) or {}
    branch = str(first.get("flux_git_ref", "refs/heads/main")).removeprefix("refs/heads/")
    spec = _spec(args, name=args.name, repo_url=str(first.get("flux_git_repo_url", "")), branch=branch, core=core,
                 key_file=scaffold.env_key_file(args.name))  # fmt: skip
    spec.check()
    if _refuse_missing_tools("env add", spec):
        return 4
    scaffold.refuse_taken(instance, spec.name)
    _refuse_shared_keys(instance, spec, args.recovery_recipient)
    os.environ["INSTANCE"] = str(instance)
    if not args.new_restic_password:
        mint.refuse_recorded(f"envs/{spec.name}/secrets/backups-restic.sops.yaml", "this again with --new-restic-password")
    _render_first(spec)
    working = _working_key(spec)
    recovery = _recovery_key(args.recovery_recipient)
    scaffold.write_env(instance, spec)
    scaffold.write_sops_rule(instance, spec.name, [working, recovery])
    _secrets(instance, spec, new_restic_password=args.new_restic_password)
    _finish(instance, spec, _deploy_key(instance, spec), [], push="git push", flag=f" --env {spec.name}")
    return 0
