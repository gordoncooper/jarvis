"""jarvis app remove <name> [--force]: what a hosted app left in the cluster, once Git no longer lists it.

Git decides that an app is gone: take its entry out of values/apps.yaml, render and push, and Flux
stops the app and keeps its namespace and volumes. This deletes the rest, as the cluster admin:
namespace app-<name> with its volumes, tenant account flux-system/app-<name>, and the app's Git and chart
sources. Its backups, local and off-host, stay, and so does the credential that opens them while the env
seals it (secrets/app-<name>/backups-restic-app-<name>.sops.yaml): they are the way back.

It refuses while values/apps.yaml lists the app or provides another app's need from it, while its App
exists, while namespace app-<name> lacks the label hosting.jarvis.io/app=<name>, and while a volume
backups cover has no backup that jarvis verify judges fresh. --force only removes the app without that backup; once the namespace is being
deleted (a run cut short), its volumes are going already and neither is checked.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from subprocess import CompletedProcess

from jarvis.backups.volsync import RECORD_NAMESPACE, record_name, unfinished
from jarvis.cli.main import REFUSED
from jarvis.env.runtime import (
    EnvError,
    Kubectl,
    instance_root,
    kubeconfig_for,
    kubectl,
    kubectl_command,
    not_found,
    reason,
    validate_cluster,
)
from jarvis.features.app_hosting import backups as _backups
from jarvis.features.app_hosting import values as _apps
from jarvis.features.app_hosting.app_file import name_problem
from jarvis.paths import PRODUCT_ROOT
from jarvis.verify.backups import backed_up, freshness
from jarvis.verify.common import CheckError, items

LABEL = "hosting.jarvis.io/app"
# How long the namespace may take to go, its volumes' finalizers included.
NAMESPACE_TIMEOUT = "5m"
# Kept as a module name so the tests can replace it.
_now: Callable[[], datetime] = lambda: datetime.now(UTC)  # noqa: E731


class Refused(Exception):
    pass


class Failed(Exception):
    pass


def _found(proc: CompletedProcess[str], what: str) -> bool:
    """Whether kubectl found the object; a missing kind (the App CRD once app hosting is gone) finds none."""
    if proc.returncode == 0:
        return True
    if not_found(proc) or "the server doesn't have a resource type" in proc.stderr:
        return False
    raise Failed(f"{what}: {reason(proc)}")


def unbacked(kubectl_: Kubectl, namespace: str, now: datetime, kubectl_line: str, env: str) -> list[str]:
    """Each volume in namespace that backups cover and that has no fresh backup, with why; or the restore that holds them."""
    record = kubectl_(["get", "configmap", record_name(namespace), "-n", RECORD_NAMESPACE, "-o", "json"])
    if _found(record, f"read the restore record of {namespace}"):
        return [unfinished(json.loads(record.stdout), env)]
    pvcs = backed_up(items(kubectl_(["get", "pvc", "-n", namespace, "-o", "json"]), f"list {namespace} PVCs"))
    sources = {(source.get("metadata") or {}).get("name"): source
               for source in items(kubectl_(["get", "replicationsource", "-n", namespace, "-o", "json"]),
                                   f"list {namespace} ReplicationSources")}  # fmt: skip
    found = []
    for pvc in pvcs:
        try:
            found.append(freshness(pvc, sources.get((pvc.get("metadata") or {}).get("name")), now, kubectl_line))
        except CheckError as exc:
            found.append(str(exc))
    return [line for line in found if line]


def run(kubectl_: Kubectl, say: Callable[[str], None], *, env_dir: Path, name: str, force: bool, now: datetime,
        kubectl_line: str) -> None:
    """Remove what app name left, saying each step: refused before any change, and a second run picks up where one failed."""
    namespace = f"app-{name}"
    data, errors = _apps.load_values(env_dir)
    if errors:
        raise Failed(f"{_apps.APPS_VALUES}: {'; '.join(errors)}")
    if name in data:
        raise Refused(f"{_apps.APPS_VALUES} lists {name}: take its entry out, run jarvis render, commit and push, then run this again")
    if needed := [f"{app} ({grant})" for app in _apps.app_names(data) for grant in _apps.grants_for(data, app)
                  if grant.startswith("provide ") and grant.split(" ")[2].partition(":")[0] == name]:
        raise Refused(f"{_apps.APPS_VALUES} still provides another app's need from {name}: {', '.join(needed)}. Take each line out,"
                      " run jarvis render, commit and push, then run this again")
    if _found(kubectl_(["get", "apps.hosting.jarvis.io", name, "-n", namespace, "-o", "name"]), f"read App {namespace}/{name}"):
        raise Refused(f"App {namespace}/{name} still exists: once Flux applies the push that took {name} out, it goes; run this again then")
    found = kubectl_(["get", "namespace", namespace, "-o", "json"])
    exists = _found(found, f"read namespace {namespace}")
    meta = (json.loads(found.stdout).get("metadata") or {}) if exists else {}
    if exists and not meta.get("deletionTimestamp"):
        if (meta.get("labels") or {}).get(LABEL) != name:
            raise Refused(f"namespace {namespace} is not an app's: it has no label {LABEL}={name}. If nothing in it is needed,"
                          " delete it by hand, then run this again")
        if not force and (missing := unbacked(kubectl_, namespace, now, kubectl_line, env_dir.name)):
            raise Refused(f"no fresh backup: {'; '.join(missing)}. Its data goes with {namespace}: to keep it, list {name} again"
                          f" and back it up (docs/add-a-hosted-app.md, Retire an app), or add --force to remove it without one")
    removed = False
    # Flux applies the credential for as long as the env seals it; once it doesn't, the Secret is a leftover too.
    credential = _backups.sealed_rel(env_dir.name, namespace)
    sealed = (env_dir.parents[1] / credential).is_file()
    if exists:
        _step(kubectl_(["delete", "namespace", namespace, "--wait=false"]), f"delete namespace {namespace}")
        # With the App gone, app-file refuses every write in a labelled namespace, the volumes' last ones
        # included; app-identity lets a namespace being deleted lose the label.
        _step(kubectl_(["label", "namespace", namespace, f"{LABEL}-"]), f"take label {LABEL} off {namespace}")
        say(f"DELETE namespace {namespace}, its volumes with it")
        removed = True
    for kind, where, names in (
        ("serviceaccount", "flux-system", [namespace]),
        ("gitrepositories.source.toolkit.fluxcd.io", "flux-system", [namespace, f"{namespace}-file"]),
        ("ocirepositories.source.toolkit.fluxcd.io", "flux-system", [namespace]),
        *(() if sealed else (("secret", _backups.SECRET_NAMESPACE, [_backups.secret_name(namespace)]),)),
    ):
        proc = kubectl_(["delete", kind, "-n", where, *names, "--ignore-not-found", "-o", "name"])
        _step(proc, f"delete {kind} {', '.join(names)} in {where}")
        for line in filter(None, map(str.strip, proc.stdout.splitlines())):
            say(f"DELETE {where}/{line}")
            removed = True
    if removed:
        _step(kubectl_(["wait", "--for=delete", f"namespace/{namespace}", f"--timeout={NAMESPACE_TIMEOUT}"]),
              f"namespace {namespace} is still deleting after {NAMESPACE_TIMEOUT}; {kubectl_line} get namespace {namespace} -o yaml"
              " says what holds it")
    say(f"PASS {name} removed; its backups stay" + (f", and {credential} opens them" if sealed else "") if removed else f"PASS {name}: nothing left to remove")


def _step(proc: CompletedProcess[str], what: str) -> None:
    if proc.returncode != 0 and not not_found(proc):
        raise Failed(f"{what}: {reason(proc)}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="jarvis app remove", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--env", required=True, help=argparse.SUPPRESS)
    parser.add_argument("name", help="The app: its entry's name, which values/apps.yaml no longer lists")
    parser.add_argument("--force", action="store_true", help="Remove it though a volume has no fresh backup")
    args = parser.parse_args(argv)
    if problem := name_problem(args.name):
        parser.error(f"{args.name!r}: {problem}")
    repo_root = instance_root(PRODUCT_ROOT)
    config = kubeconfig_for(args.env)

    def kubectl_(cmd: Sequence[str], input: str | None = None) -> CompletedProcess[str]:
        return kubectl(cmd, input=input, repo_root=repo_root, kubeconfig=config)

    try:
        if not config.is_file():
            raise Failed(f"kubeconfig does not exist: {config}")
        validate_cluster(kubectl_, args.env)
        run(kubectl_, lambda line: print(line, flush=True), env_dir=repo_root / "envs" / args.env, name=args.name,
            force=args.force, now=_now(), kubectl_line=kubectl_command(config))
    except Refused as exc:
        print(f"REFUSE app remove: {exc}", flush=True)
        return REFUSED
    except (CheckError, EnvError, Failed) as exc:
        print(f"FAIL app remove: {exc}", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
