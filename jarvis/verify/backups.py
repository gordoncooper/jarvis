"""Backup standing checks, each judged by its object's own status as VolSync and Kubernetes publish it."""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from cronsim import CronSim, CronSimError

from jarvis import features as _features
from jarvis.backups.restore import HOLD_NAME, HOLD_NAMESPACE, mover_result, volsync_status
from jarvis.env import switches as _switches
from jarvis.env.runtime import json_object, kubeconfig_for, kubectl_command, not_found, reason
from jarvis.verify.common import Check, CheckError, CheckWarning, Context, Kubectl, items
from jarvis.verify.platform import core_namespaces

BACKUP_NAMESPACE = "platform-backups"
SECRET_KEYS_TEMPLATE = "{{range $k, $_ := .data}}{{println $k}}{{end}}"
# A first sync not done a day after it began, or after its source was made if it never began, is
# stuck: neither a mover Job whose pods are never admitted or placed nor a sync that never starts
# fails. A day is the default schedule's interval.
FIRST_SYNC_LIMIT = timedelta(days=1)
# lastSyncDuration is a Go duration, as VolSync writes it (1h2m3.5s).
_GO_DURATION = re.compile(r"(\d+(?:\.\d+)?)(ns|us|µs|ms|s|m|h)")
_SECONDS = {"ns": 1e-9, "us": 1e-6, "µs": 1e-6, "ms": 1e-3, "s": 1, "m": 60, "h": 3600}


def check_secret(kubectl: Kubectl) -> None:
    proc = kubectl(
        [
            "get",
            "secret",
            "backups-restic",
            "-n",
            BACKUP_NAMESPACE,
            "-o",
            f"go-template={SECRET_KEYS_TEMPLATE}",
        ]
    )
    if proc.returncode:
        raise CheckError(f"read backups-restic: {reason(proc)}")
    keys = [line for line in proc.stdout.splitlines() if line]
    if not keys:
        raise CheckError("backups-restic has no data keys")


def backed_up(pvcs: list[dict]) -> list[dict]:
    """The claims backups cover: bound, not annotated backup: none, and not a VolSync mover's own."""
    return [
        pvc for pvc in pvcs
        if (pvc.get("spec") or {}).get("volumeName")
        and ((pvc.get("metadata") or {}).get("annotations") or {}).get("backup") != "none"
        and ((pvc.get("metadata") or {}).get("labels") or {}).get("app.kubernetes.io/created-by") != "volsync"
    ]


def _when(stamp: object, what: str) -> datetime:
    """A Kubernetes timestamp, which always carries its zone."""
    try:
        return datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError as exc:
        raise CheckError(f"{what}: invalid timestamp {stamp!r}") from exc


def freshness(pvc: dict, source: dict | None, now: datetime, kubectl_line: str) -> str | None:
    """A volume's backups are current: within VolSync's own deadline once synced, FIRST_SYNC_LIMIT for a first sync."""
    meta = pvc.get("metadata") or {}
    namespace, name = meta.get("namespace"), meta.get("name")
    where = f"{namespace}/{name}"
    if source is None:
        raise CheckError(f"{where}: no ReplicationSource")
    status = source.get("status") or {}
    if (source.get("spec") or {}).get("paused") is True:
        if (meta.get("annotations") or {}).get("backup") == "paused":
            raise CheckError(f"{where}: backups paused by its claim's annotation backup: paused, which jarvis restore"
                             f" sets while it runs; once no restore runs, {kubectl_line} annotate pvc {name} -n {namespace}"
                             " backup-")
        raise CheckError(f"{where}: backups paused")
    last = status.get("lastSyncTime")
    if not last:
        syncing = next((item for item in status.get("conditions") or []
                        if isinstance(item, dict) and item.get("type") == "Synchronizing"), {})
        started, made = status.get("lastSyncStartTime"), (source.get("metadata") or {}).get("creationTimestamp")
        if (status.get("latestMoverStatus") or {}).get("result") == "Failed" or syncing.get("reason") == "Error" or (
                now - _when(started or made, where) > FIRST_SYNC_LIMIT):
            state = f"running since {started}" if started else f"not started, source made at {made}"
            raise CheckError(f"{where}: first sync {state}; {volsync_status(source)}")
        return f"{where} first sync {'in progress' if started else 'pending'}"
    if not status.get("nextSyncTime"):
        raise CheckError(f"{where}: synced at {last}, and VolSync has no next sync scheduled")
    synced, due = _when(last, where), _when(status["nextSyncTime"], where)
    took = timedelta(seconds=sum(float(count) * _SECONDS[unit]
                                 for count, unit in _GO_DURATION.findall(str(status.get("lastSyncDuration") or ""))))
    # VolSync's own deadline: two scheduled starts after the last sync, on an even schedule.
    if now > due + (due - synced + took):
        raise CheckError(f"{where}: last sync {last} is stale; {mover_result(status)}")
    return None


def _newest_job(kubectl: Kubectl, namespace: str, kind: str, name: str) -> dict | None:
    """The newest Job the named CronJob or ReplicationSource owns; Kubernetes keeps a CronJob's last failed one."""
    owned = [
        job for job in items(kubectl(["get", "jobs", "-n", namespace, "-o", "json"]), f"list {namespace} Jobs")
        if any(ref.get("kind") == kind and ref.get("name") == name
               for ref in (job.get("metadata") or {}).get("ownerReferences") or [])
    ]
    return max(owned, key=lambda job: str((job.get("metadata") or {}).get("creationTimestamp")), default=None)


def _logs(job: dict, namespace: str, kubectl_line: str) -> str:
    return f"read its logs: {kubectl_line} logs job/{job['metadata']['name']} -n {namespace}"


def _failed_attempts(kubectl: Kubectl, namespace: str, name: str, kubectl_line: str) -> str | None:
    """A volume's mover Job whose pods have failed so far, or None. VolSync's own status says so only after its last retry."""
    job = _newest_job(kubectl, namespace, "ReplicationSource", name)
    failed = ((job or {}).get("status") or {}).get("failed")
    return f"{failed} failed {'attempt' if failed == 1 else 'attempts'} so far; {_logs(job, namespace, kubectl_line)}" if job and failed else None


def _zone(spec: dict) -> str:
    """A CronJob's time zone; one that names none runs on the control plane's, read here as UTC."""
    return str(spec.get("timeZone") or "Etc/UTC")


def _two_due(spec: dict, since: datetime, now: datetime) -> bool:
    """Whether the schedule had two runs due between since and now, the deadline VolSync gives a volume's sync."""
    try:
        runs = CronSim(str(spec.get("schedule")).replace("?", "*"), since.astimezone(ZoneInfo(_zone(spec))))
        next(runs)
        return next(runs) < now
    except (CronSimError, StopIteration):
        return False  # a date that never comes


def scheduled_job(kubectl: Kubectl, name: str, what: str, kubectl_line: str, now: datetime, *, namespace: str = BACKUP_NAMESPACE) -> str | None:
    """One of core's CronJobs by its status: a run succeeded lately, and the latest did not fail; before its first run, a note."""
    cronjob = json_object(kubectl(["get", "cronjob", name, "-n", namespace, "-o", "json"]), f"read {name} CronJob")
    spec, status = cronjob.get("spec") or {}, cronjob.get("status") or {}
    if spec.get("suspend") is True:
        raise CheckError(f"{what}: CronJob {name} is suspended; resume it: {kubectl_line} patch cronjob {name}"
                         f" -n {namespace} --type merge -p '{{\"spec\":{{\"suspend\":false}}}}'")
    last, scheduled, active = status.get("lastSuccessfulTime"), status.get("lastScheduleTime"), status.get("active")
    if not active and scheduled and (not last or _when(last, what) < _when(scheduled, what)):
        job = _newest_job(kubectl, namespace, "CronJob", name)
        raise CheckError(f"{what}: its latest run failed; " + (_logs(job, namespace, kubectl_line) if job else
                         f"no Job of {name} is left to read; its next run's logs will say"))
    made = (cronjob.get("metadata") or {}).get("creationTimestamp")
    # A run in progress counts from its own start: a cluster that was off makes up the run it missed.
    if _two_due(spec, _when(scheduled if active and scheduled else last or made, what), now):
        raise CheckError(f"{what}: no run has succeeded since {last or f'it was made at {made}'}, and two were due since:"
                         f" {kubectl_line} describe cronjob {name} -n {namespace} shows its runs. A schedule made more"
                         " frequent reads so until its next run; to run it now, if none is running or due:"
                         f" {kubectl_line} -n {namespace} create job --from=cronjob/{name} {name}-$(date +%s)")
    if last:
        return None
    return f"{what} first run in progress" if active else f"{what} first run due at {spec.get('schedule')} ({_zone(spec)})"


def check_backups(kubectl: Kubectl, *, env: str, now: datetime, judged: set[str]) -> str | None:
    """Every backed-up volume's source and the etcd copy's CronJob, once no rebuild hold pauses them. judged: the namespaces a
    listed feature's own checks read for volumes with no source. A volume outside those and core's is the operator's: it only warns."""
    kubectl_line = kubectl_command(kubeconfig_for(env))
    hold = kubectl(["get", "configmap", HOLD_NAME, "-n", HOLD_NAMESPACE, "-o", "json"])
    if hold.returncode == 0:
        raise CheckError(f"backup rebuild hold is present, so every source is paused: run jarvis restore --all --env {env}")
    if not not_found(hold):
        raise CheckError(f"read backup rebuild hold: {reason(hold)}")
    pvcs = items(kubectl(["get", "pvc", "-A", "-o", "json"]), "list PVCs")
    sources = items(
        kubectl(["get", "replicationsource", "-A", "-o", "json"]),
        "list ReplicationSources",
    )
    indexed = {
        (
            (item.get("metadata") or {}).get("namespace"),
            (item.get("metadata") or {}).get("name"),
        ): item
        for item in sources
    }
    ours = core_namespaces(kubectl) | judged
    notes: list[str | None] = []
    warnings: list[str] = []
    for pvc in backed_up(pvcs):
        meta = pvc.get("metadata") or {}
        namespace, name = meta.get("namespace"), meta.get("name")
        if not namespace or not name:
            raise CheckError("PVC has no namespace or name")
        source = indexed.get((namespace, name))
        if source is None and namespace in judged:
            continue
        try:
            note = freshness(pvc, source, now, kubectl_line)
        except CheckError as exc:
            if namespace in ours:
                raise
            warnings.append(f"{exc}; core backs up only its own namespaces and listed apps: annotate the claim backup: none if that is meant")
            continue
        # freshness only notes a first sync that isn't done.
        if note and (failed := _failed_attempts(kubectl, namespace, name, kubectl_line)):
            warnings.append(f"{note}, {failed}")
        else:
            notes.append(note)
    notes.append(scheduled_job(kubectl, "etcd-snapshots", "etcd snapshot copy", kubectl_line, now))
    if warnings:
        raise CheckWarning("; ".join([*warnings, *filter(None, notes)]))
    return "; ".join(filter(None, notes)) or None


def check_repository_integrity(kubectl: Kubectl, *, env: str, now: datetime) -> str | None:
    return scheduled_job(kubectl, "restic-check", "repository check", kubectl_command(kubeconfig_for(env)), now)


def offsite_checks(ctx: Context) -> list[Check]:
    """The off-host copy's standing check (its row in jarvis/features.py)."""
    return [(66, "off-host copy", lambda: scheduled_job(ctx.kubectl, "restic-offsite", "off-host copy", kubectl_command(kubeconfig_for(ctx.env)), ctx.now))]


def backups_checks(ctx: Context) -> list[Check]:
    env_dir = ctx.repo_root / "envs" / ctx.env
    judged = {namespace for name in _switches.listed(env_dir) if (namespaces := _features.hook(name, "namespaces"))
              for namespace in namespaces(env_dir)}  # fmt: skip
    return [
        (20, "backups-restic present", lambda: check_secret(ctx.kubectl)),
        (60, "backup freshness", lambda: check_backups(ctx.kubectl, env=ctx.env, now=ctx.now, judged=judged)),
        (65, "repository integrity check", lambda: check_repository_integrity(ctx.kubectl, env=ctx.env, now=ctx.now)),
    ]
