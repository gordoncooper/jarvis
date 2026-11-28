"""Every env-level check on an instance repo: its schema, wiring and committed files.

jarvis validate runs these for the instance it is run from; core's own CI runs each one by name
on core's own envs. Each check reads every env under envs/.

  jarvis validate
  python -m jarvis.env.validate [--only <name>]...   (core's own tests: one check by name)

Exit 0 when every check passes, 1 when one fails.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from jarvis import paths as _paths
from jarvis.checks import addons, app_hosting, flux_identity
from jarvis.checks.rendered import scan_kubeconform, scan_policies
from jarvis.env.runtime import instance_root
from jarvis.paths import PRODUCT_ROOT
from jarvis.render import env as _render
from jarvis.schema.env import ENVS_VAR, ValidationError, env_dirs, validate_env_tree


def _env_schema(instance: Path) -> list[str]:
    try:
        validate_env_tree(instance)
    except ValidationError as exc:
        return list(exc.messages)
    return []


def _render_check(instance: Path) -> list[str]:
    """Each env's committed flux/ is the render of its values: jarvis render --check. A refusal
    already names the env's own file."""
    problems = []
    for env_dir in env_dirs(instance):
        try:
            problems += [f"envs/{env_dir.name}/{line}" for line in _render.stale(env_dir, instance)]
        except SystemExit as exc:
            problems.append(str(exc))
    return problems


def _secret_scan(instance: Path) -> list[str]:
    """gitleaks over the instance's whole git history, then over what is staged (the pre-commit
    hook's commit, before it is made). A folder git cannot read, or a shallow clone, has no whole
    history, and gitleaks would pass it having scanned nothing, so it fails."""
    gitleaks = shutil.which("gitleaks")
    if gitleaks is None:
        return ["gitleaks is not on PATH (run jarvis doctor)"]
    probe = subprocess.run(["git", "-C", str(instance), "rev-parse", "--is-shallow-repository"],
                           capture_output=True, text=True, check=False)  # fmt: skip
    if probe.returncode:
        return [f"git cannot read {instance}'s history, so there is nothing to scan:", *probe.stderr.strip().splitlines()]
    if probe.stdout.strip() == "true":
        return [f"{instance} is a shallow clone, so its history cannot be scanned whole; run git fetch --unshallow"]
    problems = []
    for scope in ([], ["--pre-commit", "--staged"]):
        proc = subprocess.run([gitleaks, "git", *scope, "--redact", "--verbose", "--no-banner", str(instance)],
                              capture_output=True, text=True, check=False)  # fmt: skip
        if proc.returncode:
            problems += [line for line in (proc.stdout + proc.stderr).splitlines() if line.strip()] or ["gitleaks found a leak"]
    return problems


def _scan(module) -> Callable[[Path], list[str]]:
    """A check whose module has scan_<name>(instance) and format_violations."""
    name = module.__name__.rsplit(".", 1)[1]
    scan = getattr(module, f"scan_{name}")
    return lambda instance: module.format_violations(scan(instance))


# Name, then the check. Core's CI runs each under the same name, so a failure reads the same everywhere.
CHECKS: dict[str, Callable[[Path], list[str]]] = {
    "env-schema": _env_schema,
    "render": _render_check,
    # Flux's build and the rendered charts, read by kubeconform and the Kyverno CLI.
    "kubeconform": scan_kubeconform,
    "policies": scan_policies,
    "addons": lambda instance: addons.format_violations(addons.scan_addons(_paths.core_root(), instance)),
    "app-hosting": _scan(app_hosting),
    "flux-identity": _scan(flux_identity),
    "secret-scan": _secret_scan,
}


# Every other check reads the env's values or its Flux build, so once env-schema fails it would
# only repeat env-schema's problems as Flux's or the render's errors. The secret scan reads git alone.
NEED_NO_VALID_ENV = ("env-schema", "secret-scan")


def run(instance: Path, only: list[str] | None = None) -> int:
    """Run the checks (all, or the ones named), printing PASS, FAIL or SKIP for each."""
    failed = []
    for name in only or list(CHECKS):
        if name not in NEED_NO_VALID_ENV and "env-schema" in failed:
            print(f"SKIP {name}: env-schema failed", flush=True)
            continue
        # The checks read core's trees relative to the core checkout.
        with contextlib.chdir(PRODUCT_ROOT):
            problems = CHECKS[name](instance)
        if problems:
            failed.append(name)
            print(f"FAIL {name}", flush=True)
            for line in problems:
                print(f"  {line}", flush=True)
        else:
            print(f"PASS {name}", flush=True)
    return 1 if failed else 0


def run_env(instance: Path, env: str) -> int:
    """jarvis validate and jarvis up: the env's own checks only, since each env is checked by the
    core release it pins."""
    os.environ[ENVS_VAR] = env
    return run(instance)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--only", action="append", choices=list(CHECKS), help="Run only this check (repeatable)")
    args = parser.parse_args(argv)
    return run(instance_root(PRODUCT_ROOT), args.only)


if __name__ == "__main__":
    sys.exit(main())
