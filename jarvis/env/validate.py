"""Every env-level check on an instance repo: its schema, wiring and committed files.

jarvis validate runs these for the instance it is run from; core's own CI runs each one by name
on core's own envs. Each check reads every env under envs/.

  jarvis validate
  python -m jarvis.env.validate [--only <name>]...   (core's own tests: one check by name)

Exit 0 when every check passes, 1 when one fails, 4 when a tool they run is missing.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from jarvis.checks.rendered import scan_kubeconform, scan_policies
from jarvis.env.runtime import EnvError, Refused, instance_root, tool
from jarvis.paths import PRODUCT_ROOT, git_env
from jarvis.render import env as _render
from jarvis.schema.env import ENVS_VAR, ValidationError, env_dirs, validate_env_tree


def _env_schema(instance: Path) -> list[str]:
    try:
        validate_env_tree(instance)
    except ValidationError as exc:
        return list(exc.messages)
    return []


def _render_check(instance: Path) -> list[str]:
    """Each env's committed flux/ is the render of its values: jarvis render --check."""
    problems = []
    for env_dir in env_dirs(instance):
        try:
            if stale := _render.stale(env_dir, instance):
                problems += [*(f"envs/{env_dir.name}/{line}" for line in stale), f"re-render with jarvis render --env {env_dir.name}"]
        except Refused as exc:
            problems.append(str(exc))  # a refusal names the env's own file
    return problems


def _secret_scan(instance: Path) -> list[str]:
    """gitleaks over the instance's whole git history, then over what is staged, with a WARN for what it could not scan."""
    gitleaks = tool("gitleaks")
    probe = subprocess.run(["git", "-C", str(instance), "rev-parse", "--is-shallow-repository"],
                           capture_output=True, text=True, check=False, env=git_env())  # fmt: skip
    scans = [["git"], ["git", "--pre-commit", "--staged"]]
    if probe.returncode:
        why = (probe.stderr.strip().splitlines() or [f"git exited {probe.returncode}"])[0]
        print(f"WARN secret-scan: only the files in {instance} were scanned, not its history or what is staged,"
              f" since git cannot read it: {why}", flush=True)  # fmt: skip
        scans = [["dir"]]
    elif probe.stdout.strip() == "true":
        print(f"WARN secret-scan: {instance} is a shallow clone, so its history before its oldest commit was not"
              " scanned; git fetch --unshallow scans it", flush=True)  # fmt: skip
    problems = []
    for scan in scans:
        # The environment the hook gave, GIT_INDEX_FILE included: --staged reads the index the commit makes.
        proc = subprocess.run([gitleaks, *scan, "--redact", "--verbose", "--no-banner", str(instance)],
                              capture_output=True, text=True, check=False)  # fmt: skip
        if proc.returncode:
            problems += [line for line in (proc.stdout + proc.stderr).splitlines() if line.strip()] or ["gitleaks found a leak"]
    return problems


# Name, then the check. Core's CI runs each under the same name, so a failure reads the same everywhere.
CHECKS: dict[str, Callable[[Path], list[str]]] = {
    "env-schema": _env_schema,
    "render": _render_check,
    # Flux's build and the rendered charts, read by kubeconform and the Kyverno CLI.
    "kubeconform": scan_kubeconform,
    "policies": scan_policies,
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
    """jarvis validate and jarvis up: the env's own checks only, since each env is checked by the core release it pins."""
    os.environ[ENVS_VAR] = env
    return run(instance)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--only", action="append", choices=list(CHECKS), help="Run only this check (repeatable)")
    args = parser.parse_args(argv)
    try:
        return run(instance_root(PRODUCT_ROOT), args.only)
    except EnvError as exc:
        print(f"{exc.word} validate: {exc}", file=sys.stderr)
        return exc.code


if __name__ == "__main__":
    sys.exit(main())
