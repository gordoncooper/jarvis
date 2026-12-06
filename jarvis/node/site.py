"""Apply an env's hosts with core's Ansible playbook (infra/ansible/site.yml).

  jarvis site [--tags <tags>] [--limit <hosts>] [--check]
  jarvis node update [--limit <hosts>] [--check]   (infra/ansible/update.yml: OS updates and reboots)

The env schema runs first and refuses before Ansible on any error. The playbook reads the
env's inventory from the instance repo (INSTANCE, default this checkout), and what validation
resolved as one extra-vars file (site_vars).
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from jarvis import features as _features
from jarvis.env import switches as _switches
from jarvis.env.runtime import instance_root, kubeconfig_for
from jarvis.paths import PRODUCT_ROOT
from jarvis.schema.env import ValidationError, validate_one_env
from jarvis.secrets import age


def site_vars(instance: Path, env: str, cluster_vars: dict[str, Any]) -> dict[str, Any]:
    """What every play reads of the env, resolved once: its cluster-vars with the schema's
    defaults (validate_one_env's result), the instance, the controller's kubeconfig for the env,
    the working age key's path, the age recipients of the env's .sops.yaml rule, and each known
    feature's host step with whether the env lists it, so a step undoes itself once its feature is off."""
    listed = _switches.listed(instance / "envs" / env)
    return {
        **cluster_vars,
        "jarvis_instance_root": str(instance),
        "controller_kubeconfig_path": str(kubeconfig_for(env)),
        "sops_age_key_file": str(age.key_path(cluster_vars["age_key_file"])),
        "sops_age_recipients": age.recipients(instance / ".sops.yaml", env),
        "jarvis_feature_hosts": [{"path": str(_features.folder(name) / _features.HOST), "listed": name in listed}
                                 for name in _features.known() if (_features.folder(name) / _features.HOST).is_file()],
    }


def write_vars(instance: Path, env: str, path: Path) -> None:
    """Validate the env, then write its site_vars to path as JSON. ValidationError on any error."""
    path.write_text(json.dumps(site_vars(instance, env, validate_one_env(instance, env))), encoding="utf-8")


def playbook_command(instance: Path, env: str, vars_file: Path, *, tags: str | None, limit: str | None, check: bool,
                     playbook: str = "site.yml") -> list[str]:
    """The ansible-playbook command line, run from infra/ansible."""
    env_dir = instance / "envs" / env
    command = [
        "ansible-playbook",
        playbook,
        "-i",
        str(env_dir / "inventory" / "hosts.yml"),
        "-i",
        "../inventory/roles",
        "-e",
        f"@{vars_file}",
    ]
    if tags:
        command += ["--tags", tags]
    if limit:
        command += ["--limit", limit]
    if check:
        command += ["--check", "--diff"]
    return command


def run(env: str, *, name: str, playbook: str, tags: str | None, limit: str | None, check: bool) -> int:
    """playbook on the env's hosts, after its validation."""
    instance = instance_root(PRODUCT_ROOT)
    with tempfile.TemporaryDirectory() as work:
        vars_file = Path(work) / "site-vars.json"
        try:
            write_vars(instance, env, vars_file)
        except ValidationError as exc:
            print(f"REFUSE {name}: {env} fails validation", flush=True)
            print(exc, flush=True)
            return 3
        if shutil.which("ansible-playbook") is None:
            print(f"FAIL {name}: ansible-playbook is not on PATH (run jarvis doctor)", flush=True)
            return 4
        command = playbook_command(instance, env, vars_file, tags=tags, limit=limit, check=check, playbook=playbook)
        return subprocess.run(command, cwd=PRODUCT_ROOT / "infra" / "ansible", check=False).returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="jarvis site", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--env", required=True, help=argparse.SUPPRESS)
    parser.add_argument("--tags", help="Run only these play tags (comma-separated)")
    parser.add_argument("--limit", help="Run only on these hosts")
    parser.add_argument("--check", action="store_true", help="Dry run: show what would change")
    args = parser.parse_args(argv)
    return run(args.env, name="site", playbook="site.yml", tags=args.tags, limit=args.limit, check=args.check)


def update_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="jarvis node update",
        description="Install each node's pending OS updates and reboot it where one is pending, or restart k3s where a "
        "certificate is due for renewal: one node at a time, agents first, each Ready and jarvis verify failing nothing it "
        "did not fail before the first node, before the next (infra/ansible/update.yml).",
    )  # fmt: skip
    parser.add_argument("--env", required=True, help=argparse.SUPPRESS)
    parser.add_argument("--limit", help="Run only on these hosts")
    parser.add_argument("--check", action="store_true", help="List the pending updates and what each node needs; change nothing")
    args = parser.parse_args(argv)
    return run(args.env, name="node update", playbook="update.yml", tags=None, limit=args.limit, check=args.check)


if __name__ == "__main__":
    sys.exit(main())
