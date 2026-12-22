"""The off-host copy's Python, which core reaches through its row: its standing check (core/feature/offsite-backup-copy/CONTRACT.md)."""

from __future__ import annotations

from jarvis.env.runtime import kubeconfig_for, kubectl_command
from jarvis.verify.backups import scheduled_job
from jarvis.verify.common import Check, Context


def offsite_checks(ctx: Context) -> list[Check]:
    """The off-host copy's standing check (its row in jarvis/features/__init__.py)."""
    return [(66, "off-host copy", lambda: scheduled_job(ctx.kubectl, "restic-offsite", "off-host copy", kubectl_command(kubeconfig_for(ctx.env)), ctx.now))]
