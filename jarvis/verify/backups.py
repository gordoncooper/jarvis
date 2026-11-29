"""Backup standing checks. Each ReplicationSource and each backup CronJob is judged by its own
status, as VolSync and Kubernetes publish it. A check that passes may return a note: a state that
needs nothing yet, such as a first run not due."""

from __future__ import annotations

from datetime import datetime

from jarvis.backups.restore import HOLD_NAME, HOLD_NAMESPACE, mover_result
from jarvis.env.runtime import json_object, not_found, reason
from jarvis.schema.env import offsite_copy_listed
from jarvis.verify.common import CheckError, Context, Kubectl, items
from jarvis.verify.registry import Check, register

BACKUP_NAMESPACE = "platform-backups"
SECRET_KEYS_TEMPLATE = "{{range $k, $_ := .data}}{{println $k}}{{end}}"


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
    try:
        at = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError as exc:
        raise CheckError(f"{what}: invalid timestamp {stamp!r}") from exc
    if at.tzinfo is None:
        raise CheckError(f"{what}: timestamp {stamp!r} has no time zone")
    return at


def _source(pvc: dict, source: dict, now: datetime) -> str | None:
    """VolSync starts a new source's first sync at once, then sets nextSyncTime from its own
    schedule after each success. A synced source is stale once now is past nextSyncTime by more
    than the gap from its last sync to it, VolSync's own deadline. A paused source fails."""
    meta = pvc.get("metadata") or {}
    namespace, name = meta.get("namespace"), meta.get("name")
    where = f"{namespace}/{name}"
    status = source.get("status") or {}
    if (source.get("spec") or {}).get("paused") is True:
        if (meta.get("annotations") or {}).get("backup") == "paused":
            raise CheckError(f"{where}: backups paused by its claim's annotation backup: paused, which jarvis restore"
                             f" sets while it runs; once no restore runs, kubectl -n {namespace} annotate pvc {name} backup-")
        raise CheckError(f"{where}: backups paused")
    last = status.get("lastSyncTime")
    if not last:
        if (status.get("latestMoverStatus") or {}).get("result") == "Failed":
            raise CheckError(f"{where}: first sync failed; {mover_result(status)}")
        return f"{where} first sync {'in progress' if status.get('lastSyncStartTime') else 'pending'}"
    if not status.get("nextSyncTime"):
        raise CheckError(f"{where}: synced at {last}, and VolSync has no next sync scheduled")
    synced, due = _when(last, where), _when(status["nextSyncTime"], where)
    if now > due + (due - synced):
        raise CheckError(f"{where}: last sync {last} is stale; {mover_result(status)}")
    return None


def _cronjob(kubectl: Kubectl, name: str) -> dict:
    return json_object(
        kubectl(["get", "cronjob", name, "-n", BACKUP_NAMESPACE, "-o", "json"]),
        f"read {name} CronJob",
    )


def _latest_job(kubectl: Kubectl, cronjob: str) -> str:
    """The newest Job the CronJob owns; Kubernetes keeps the last failed one."""
    owned = [
        job for job in items(kubectl(["get", "jobs", "-n", BACKUP_NAMESPACE, "-o", "json"]), f"list {BACKUP_NAMESPACE} Jobs")
        if any(ref.get("kind") == "CronJob" and ref.get("name") == cronjob
               for ref in (job.get("metadata") or {}).get("ownerReferences") or [])
    ]
    if not owned:
        return f"no Job of {cronjob} is left to read; its next run's logs will say"
    newest = max(owned, key=lambda job: str((job.get("metadata") or {}).get("creationTimestamp")))
    return f"read its logs: kubectl -n {BACKUP_NAMESPACE} logs job/{newest['metadata']['name']}"


def _scheduled(kubectl: Kubectl, name: str, what: str) -> str | None:
    """A backup CronJob's status: its latest scheduled run succeeded, or one is running. Before
    its first run it passes with a note, and a run that ended without success fails at once."""
    cronjob = _cronjob(kubectl, name)
    spec, status = cronjob.get("spec") or {}, cronjob.get("status") or {}
    if spec.get("suspend") is True:
        raise CheckError(f"{what}: CronJob {name} is suspended; resume it: kubectl -n {BACKUP_NAMESPACE} patch cronjob"
                         f" {name} --type merge -p '{{\"spec\":{{\"suspend\":false}}}}'")
    last, scheduled = status.get("lastSuccessfulTime"), status.get("lastScheduleTime")
    if status.get("active"):
        return None if last else f"{what} first run in progress"
    if last and (not scheduled or _when(last, what) >= _when(scheduled, what)):
        return None
    if not last and not scheduled:
        return f"{what} first run due at {spec.get('schedule')} ({spec.get('timeZone')})"
    raise CheckError(f"{what}: its latest run failed; {_latest_job(kubectl, name)}")


def check_backups(kubectl: Kubectl, *, env: str, now: datetime) -> str | None:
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
    notes: list[str | None] = []
    for pvc in backed_up(pvcs):
        meta = pvc.get("metadata") or {}
        namespace, name = meta.get("namespace"), meta.get("name")
        if not namespace or not name:
            raise CheckError("PVC has no namespace or name")
        source = indexed.get((namespace, name))
        # A hosted app's volume without a source is the apps component's to report.
        if source is None and namespace.startswith("app-"):
            continue
        if source is None:
            raise CheckError(f"{namespace}/{name}: no ReplicationSource")
        notes.append(_source(pvc, source, now))
    notes.append(_scheduled(kubectl, "etcd-snapshots", "etcd snapshot copy"))
    return "; ".join(note for note in notes if note) or None


def check_repository_integrity(kubectl: Kubectl) -> str | None:
    return _scheduled(kubectl, "restic-check", "repository check")


def check_offsite_copy(kubectl: Kubectl) -> str | None:
    """Only for an env whose platform-configs list includes the off-host copy."""
    return _scheduled(kubectl, "restic-offsite", "off-host copy")


@register("backups")
def backups_checks(ctx: Context) -> list[Check]:
    env_dir = ctx.repo_root / "envs" / ctx.env
    checks: list[Check] = [
        (20, "backups-restic present", lambda: check_secret(ctx.kubectl)),
        (60, "backup freshness", lambda: check_backups(ctx.kubectl, env=ctx.env, now=ctx.now)),
        (65, "repository integrity check", lambda: check_repository_integrity(ctx.kubectl)),
    ]
    if offsite_copy_listed(env_dir):
        checks.append((66, "off-host copy", lambda: check_offsite_copy(ctx.kubectl)))
    return checks
