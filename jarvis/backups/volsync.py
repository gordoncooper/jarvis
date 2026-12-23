"""What verify, the drill and app remove read of the restore command: the rebuild hold, a restore's record, the claims backups cover, and VolSync's own status."""

from __future__ import annotations

# The rebuild hold (core/platform/backups/CONTRACT.md).
HOLD_NAMESPACE = "kube-system"
HOLD_NAME = "backup-rebuild-hold"
# A restore's record, one ConfigMap for each namespace it restores, labelled with it. A core reads only its own format.
RECORD_NAMESPACE = "kube-system"
RECORD_LABEL = "restore.jarvis.io/namespace"
RECORD_FORMAT = "1"
LIST_RECORDS = ["get", "configmap", "-n", RECORD_NAMESPACE, "-l", RECORD_LABEL, "-o", "json"]


def record_name(namespace: str) -> str:
    return f"jarvis-restore-{namespace}"


def record_origin(record: dict) -> str:
    data = record.get("data") or {}
    return f"began at {data.get('started')} on {data.get('host')}"


def other_format(record: dict) -> str:
    """Why this core can't read a record, or ""."""
    data = record.get("data") or {}
    return "" if data.get("format") == RECORD_FORMAT else f"finish it with core {data.get('core')}, which wrote its record"


def unfinished(record: dict, env: str) -> str:
    """What a record means to whoever finds it, and what finishes its restore."""
    return (f"{record['metadata']['labels'][RECORD_LABEL]}: a restore that {record_origin(record)} is running, or stopped partway: if none runs, "
            + (other_format(record) or f"jarvis restore {record['data'].get('command')} --env {env} finishes it"))


def movers_own(item: dict) -> bool:
    """Whether a claim is a VolSync mover's own."""
    return ((item.get("metadata") or {}).get("labels") or {}).get("app.kubernetes.io/created-by") == "volsync"


def eligible(item: dict) -> bool:
    """Whether backups cover a claim once it is bound: not annotated backup: none, and not a mover's own."""
    annotations = (item.get("metadata") or {}).get("annotations") or {}
    return annotations.get("backup") != "none" and not movers_own(item)


def mover_result(status: dict) -> str:
    """A VolSync object's latest mover result and the last line of its log, as VolSync keeps them."""
    latest = status.get("latestMoverStatus") or {}
    lines = [line.strip() for line in str(latest.get("logs") or "").splitlines() if line.strip()]
    result = str(latest.get("result") or "no mover result yet")
    return f"latest mover {result}: {lines[-1]}" if lines else f"latest mover {result}"


def volsync_status(body: dict | None) -> str:
    """A ReplicationSource's or ReplicationDestination's conditions and latest mover, printed before a wait gives up."""
    if body is None:
        return "it does not exist"
    status = body.get("status") or {}
    conditions = [f"{item.get('type')} {item.get('status')}: {item.get('message') or item.get('reason')}"
                  for item in status.get("conditions") or [] if isinstance(item, dict)]
    return "; ".join([*conditions, mover_result(status)])
