# CONTRACT: offsite-backup-copy

A copy of every local backup repository on a target off the backup host. A feature: `offsite-backup-copy` under `features`. Runbook: [docs/backups.md](../../../docs/backups.md#off-host-copy).

## Offers

| What | Detail |
| --- | --- |
| CronJob `platform-backups/restic-offsite` | Daily 04:00: `restic copy --no-lock` of every local repository into `<backups-offsite RESTIC_REPOSITORY><path>`, `init --copy-chunker-params` when missing. Never forgets or prunes. An `ns-app-*` repository is copied with that app's password on both sides. |

## Expects

| What | From |
| --- | --- |
| `secrets/backups-offsite.sops.yaml` with `RESTIC_REPOSITORY` (ending `/`; `rest:` or `s3:`, not `sftp:`), `RESTIC_PASSWORD` (not the local one), and the backend's login variables | the owner |
| The local repositories, and a node labelled `node-role.jarvis.io/backup=true` | [backups](../../platform/backups/CONTRACT.md) |

## Health

| Check | Pass |
| --- | --- |
| `restic-offsite` | not suspended, and the latest scheduled run succeeded or one is running; before the first run, a pass with a note |

## Turn it off

Take `offsite-backup-copy` out of `features` and render. CronJob `restic-offsite` and Secret `backups-offsite` prune; a Secret sealed with `prune: disabled` (as these docs once said) stays until deleted by hand. `secrets/backups-offsite.sops.yaml` stays in Git, unread. The off-host repositories stay where they are.

## Limits

- The off-host side only grows; its owner prunes it.
