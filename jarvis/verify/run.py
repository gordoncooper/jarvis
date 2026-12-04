"""Fail-closed verification of one environment: read-only standing checks, and with --smoke the
short-lived probes (jarvis/verify/smoke.py), which make their objects in namespace platform-smoke
and delete them again."""

from __future__ import annotations

import argparse
import base64
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from subprocess import CompletedProcess

import yaml
from cryptography import x509

from jarvis.apps import values as _apps
from jarvis.env import checkout
from jarvis.env import switches as _switches
from jarvis.env.runtime import (
    EnvError,
    instance_root,
    json_object,
    kubeconfig_for,
    repository_values,
    validate_cluster,
)
from jarvis.env.runtime import (
    kubectl as run_kubectl,
)
from jarvis.paths import PRODUCT_ROOT
from jarvis.schema.env import ROOT_SOURCE
from jarvis.verify import apps as _apps_checks  # noqa: F401  (importing it registers its checks)
from jarvis.verify import backups as _backups  # noqa: F401  (importing it registers its checks)
from jarvis.verify import platform as _platform
from jarvis.verify import smoke as _smoke
from jarvis.verify.common import CheckError, CheckWarning, Context
from jarvis.verify.platform import (
    _fetch,
    _inventory,
    _issuer,
    check_https,
    traefik_address,
)
from jarvis.verify.registry import collect, enabled_components

REPO_ROOT = PRODUCT_ROOT

REQUEST_TIMEOUT = "30s"
# k3s renews its certificates, the kubeconfig's admin one too, when it starts within 120 days of
# their expiry, and jarvis node update copies the kubeconfig again; this warns once a month is left.
KUBECONFIG_WARN = timedelta(days=30)
KUBECTL_TIMEOUT = 60.0
Kubectl = _platform.Kubectl
Fetch = _platform.Fetch
Issuer = _platform.Issuer


def _line(text: str) -> None:
    print(text, flush=True)


def bound_kubectl(
    args: Sequence[str],
    input: str | None = None,
    *,
    repo_root: Path,
    kubeconfig: Path,
) -> CompletedProcess[str]:
    return run_kubectl(
        args,
        input=input,
        repo_root=repo_root,
        kubeconfig=kubeconfig,
        request_timeout=REQUEST_TIMEOUT,
        timeout=KUBECTL_TIMEOUT,
    )


def run(
    repo_root: Path,
    env: str,
    kubectl: Kubectl,
    fetch: Fetch,
    issuer: Issuer,
    *,
    now: datetime | None = None,
    enabled: Sequence[str] | None = None,
    smoke: bool = False,
) -> int:
    try:
        values = repository_values(repo_root, env)
        validate_cluster(kubectl, env)
    except EnvError as exc:
        _line(f"FAIL environment: {exc}")
        return 1
    try:
        check_checkout(repo_root, env, kubectl)
    except EnvError as exc:
        _line(f"FAIL checkout: {exc}")
        return 1

    try:
        roles = _inventory(repo_root, env)
    except CheckError as exc:
        _line(f"FAIL inventory: {exc}")
        return 1

    ctx = Context(
        repo_root=repo_root,
        env=env,
        kubectl=kubectl,
        values=values,
        now=now or datetime.now(UTC),
        roles=roles,
    )
    try:
        # A file verify cannot read fails; it never reads as an env that enables nothing.
        switches, switches_errors = _switches.load(repo_root / "envs" / env)
        if switches_errors:
            raise CheckError(f"{_switches.SWITCHES_FILE}: {'; '.join(switches_errors)}")
        if enabled is None:
            # Hosted-app checks only for an env that lists an app.
            apps_data, apps_errors = _apps.load_values(repo_root / "envs" / env)
            if apps_errors:
                raise CheckError(f"values: {'; '.join(apps_errors)}")
            enabled = ("apps",) if _apps.app_names(apps_data) else ()
        names = enabled_components(enabled)
        checks = collect(names, ctx)
    except CheckError as exc:
        _line(f"FAIL verify components: {exc}")
        return 1

    failed = _report(checks)
    app_dns = _switches.APP_DNS in _switches.names(switches, _switches.FEATURES)
    try:
        # With App DNS off, the LAN's own DNS names apps; verify reaches Traefik's address directly.
        address = None if app_dns else traefik_address(kubectl)
        cert_issuer = check_https(
            repo_root, env, str(values["dns_suffix"]), fetch, issuer, address=address
        )
    except (CheckError, KeyError, TypeError) as exc:
        _line(f"FAIL LAN HTTPS and certificate: {exc}")
        failed += 1
    else:
        _line(f"PASS LAN HTTPS and certificate issuer={cert_issuer}")
    if smoke:
        failed += _run_smoke(ctx, (*names, _switches.APP_DNS) if app_dns else names)
    return int(bool(failed))


def check_checkout(repo_root: Path, env: str, kubectl: Kubectl) -> None:
    """envs/<env> and .sops.yaml here are as the commit Flux applied holds them, since verify picks
    its checks from them (jarvis/env/checkout.py); a commit this checkout lacks is fetched first."""
    root = json_object(kubectl(["get", "kustomizations.kustomize.toolkit.fluxcd.io", ROOT_SOURCE, "-n", "flux-system",
                                "-o", "json"]), "read the root Kustomization")  # fmt: skip
    applied = str((root.get("status") or {}).get("lastAppliedRevision") or "").rpartition(":")[2]
    if not applied:
        raise EnvError(f"Flux has applied no commit of envs/{env} yet")
    state = checkout.compare(repo_root, env, applied)
    if state == "missing":
        checkout.fetch(repo_root, env)
        state = checkout.compare(repo_root, env, applied)
    if state is None:
        return
    here, at = checkout.head(repo_root)[:12], applied[:12]
    raise EnvError({
        "uncommitted": f"envs/{env} or .sops.yaml has uncommitted changes, and Flux applied {at}",
        "missing": f"Flux applied {at}, which this checkout ({here}) lacks: git pull",
        "behind": f"Flux applied {at}, and this checkout ({here}) is behind it: git pull",
        "ahead": f"this checkout ({here}) holds changes to envs/{env} that Flux has not applied ({at}): push them, then"
                 f" jarvis up --env {env}",
        "apart": f"this checkout ({here}) and the commit Flux applied ({at}) each have commits the other lacks",
    }[state])  # fmt: skip


def _report(checks: Sequence[tuple[str, Callable[[], object]]]) -> int:
    """Run each check and print its line; returns how many failed. A check that passes may return
    a note, a state that needs nothing yet, which its PASS line shows in brackets."""
    failed = 0
    for label, check in checks:
        try:
            note = check()
        except CheckWarning as exc:
            _line(f"WARN {label}: {exc}")
        except (CheckError, EnvError, KeyError, TypeError) as exc:
            _line(f"FAIL {label}: {exc}")
            failed += 1
        else:
            _line(f"PASS {label} ({note})" if isinstance(note, str) and note else f"PASS {label}")
    return failed


def _run_smoke(ctx: Context, names: Sequence[str]) -> int:
    """The enabled components' probes, between creating platform-smoke and deleting it."""
    try:
        probes = collect(names, ctx, smoke=True)
        _smoke.open_scratch(ctx)
    except (CheckError, EnvError) as exc:
        _line(f"FAIL smoke: {exc}")
        return 1
    try:
        failed = _report(probes)
    finally:
        try:
            _smoke.close_scratch(ctx)
        except (CheckError, EnvError) as exc:
            _line(f"FAIL smoke: {exc}; delete namespace {_smoke.NAMESPACE} by hand")
            failed = 1
        else:
            _line(f"PASS smoke: namespace {_smoke.NAMESPACE} removed")
    return failed


def kubeconfig_expiry(kubeconfig: Path, env: str, now: datetime) -> str | None:
    """A WARN line when the kubeconfig's client certificate expires within KUBECONFIG_WARN, else None."""
    users = (yaml.safe_load(kubeconfig.read_text(encoding="utf-8")) or {}).get("users") or []
    data = next((user["user"]["client-certificate-data"] for user in users if "client-certificate-data" in user.get("user", {})), None)
    if data is None:
        return None
    expires = x509.load_pem_x509_certificate(base64.b64decode(data)).not_valid_after_utc
    if expires - now > KUBECONFIG_WARN:
        return None
    return (f"WARN kubeconfig: its client certificate expires on {expires:%Y-%m-%d}: run jarvis node update --env {env},"
            f" which renews it and copies {kubeconfig} again")  # fmt: skip


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="jarvis verify", description=__doc__)
    parser.add_argument("--env", required=True, help=argparse.SUPPRESS)
    parser.add_argument(
        "--smoke",
        action="store_true",
        help="Also run the short-lived probes: each makes its objects in namespace platform-smoke, checks them and deletes them",
    )
    args = parser.parse_args(argv)
    kubeconfig = kubeconfig_for(args.env)
    if not kubeconfig.is_file():
        _line(f"FAIL kubeconfig does not exist: {kubeconfig}")
        return 1
    if warning := kubeconfig_expiry(kubeconfig, args.env, datetime.now(UTC)):
        _line(warning)

    def bound(args_: Sequence[str], input: str | None = None) -> CompletedProcess[str]:
        return bound_kubectl(
            args_,
            input=input,
            repo_root=REPO_ROOT,
            kubeconfig=kubeconfig,
        )

    return run(instance_root(REPO_ROOT), args.env, bound, _fetch, _issuer, smoke=args.smoke)


if __name__ == "__main__":
    sys.exit(main())
