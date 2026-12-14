# CONTRACT: platform-backups

Every PVC in a core namespace is backed up by VolSync's restic mover to a rest-server on the backup-role node, and k3s's etcd snapshots are copied there too. Core (core namespaces, `host-etcd-snapshots`) is one trusted zone with one credential; a feature whose volumes keep their own credentials enrolls them itself (its contract). Runbooks: [docs/backups.md](../../../docs/backups.md).

## Offers

| What | Detail |
| --- | --- |
| Namespace `platform-backups` | Layer `platform`, Pod Security `privileged` (its pods run as root on host paths). Does not set `volsync.backube/privileged-movers`; no mover runs here. |
| Service `restic`, port 8000 | rest-server on hostPath `backup_path/restic`, htpasswd auth, no `--append-only`, no `--private-repos`. Its only user is core's. No route. |
| Secret `backups-restic` | `RESTIC_PASSWORD`, `RESTIC_REPOSITORY` (`rest:http://restic.platform-backups.svc.cluster.local:8000/`), `RESTIC_REST_USERNAME`, `RESTIC_REST_PASSWORD`, bcrypt `htpasswd`. Minted once by `jarvis secrets`. |
| Enrollment: GeneratingPolicy `pvc-backup` | For each PVC in a namespace labelled `jarvis.io/layer` `platform` or `feature`: Secret `restic-<pvc>` from `backups-restic`, and once the claim binds, ReplicationSource `<pvc>` in its namespace. Repository `ns-<namespace>/pvc-<pvc>`. A StatefulSet volume gets one source per ordinal PVC. |
| ReplicationSource | As `enrollment.yaml` builds it: a restic mover on `backup_schedule`, keeping `backup_retention_*`. |
| PVC annotation `backup: none` | Never enrolled. |
| PVC annotation `backup: paused`, ConfigMap `kube-system/backup-rebuild-hold` | Either one sets `spec.paused` on the source. `site.yml` creates the hold only on a new cluster (no `flux-system/flux-system` GitRepository) whose backup host already has `ns-*/pvc-*` repositories; `data.repos` lists them. |
| CronJob `etcd-snapshots` | Hourly (`15 * * * *`, `time_zone`) on the control-plane node: `restic backup --skip-if-unchanged` of `backup_path/etcd-snapshots` (read-only) into `host-etcd-snapshots`, then `forget --prune` with `backup_retention_*`. Host name `etcd-snapshots`. |
| CronJob `restic-check` | On `backup_check_schedule` (default Wednesday 06:30) on the backup node: `restic check --no-lock --read-data-subset=<n>/12` on every repository, read-only; a repository matching `OWN_PASSWORD_REPOSITORIES` (empty in core; a feature whose repositories keep their own credentials sets it from its Component) only with its own password, mounted at `/credentials/<namespace>/`. Prints `PASS` or `FAIL` per repository. |

## Expects

| What | From |
| --- | --- |
| `envs/<env>/secrets/backups-restic.sops.yaml`, decrypted with `flux-system/sops-age` | `jarvis secrets` |
| `backup_path`, `backup_schedule`, `backup_check_schedule`, `backup_retention_*`, `time_zone` | `values/cluster-vars.yaml` |
| A node labelled `node-role.jarvis.io/backup=true` (rest-server, `restic-check`) and one `control_plane` (`etcd-snapshots`). Each tolerates `node-role.jarvis.io/dedicated=true:NoSchedule`. | inventory |
| HelmRelease `flux-system/volsync` Ready before the policies apply. Its chart comes from Helm repository `backube`, which has no digest, so it is pinned by its exact version, signature not checked. | `platform-controllers`, which waits for what it applies |
| Kyverno's background controller may list ConfigMaps (the hold) and Secrets in `platform-backups` | [kyverno](../kyverno/CONTRACT.md) |
| Namespaces with enrolled PVCs set `volsync.backube/privileged-movers: "true"` (local-path ignores `fsGroup`) | the namespace's own manifest |
| `jarvis drill` runs the `restic/restic` image `etcd-snapshots.yaml` names in the env's pinned core, and finds CronJob `etcd-snapshots` | this component |

## Health

| Check | Pass |
| --- | --- |
| Service `restic` | a ready endpoint |
| Each bound PVC not `backup: none`, but those a listed feature's own checks judge | has ReplicationSource `<pvc>`, not paused, and now is no later than its `nextSyncTime` plus the time from its last sync's start to that `nextSyncTime` (on an even schedule, VolSync's own deadline); before its first sync, a pass with a note for up to a day from that sync's start, or from the source's creation if it never starts, unless VolSync reports an error or its mover failed |
| `restic-check`, `etcd-snapshots` | not suspended, and the latest scheduled run succeeded or one is running; before the first run, a pass with a note |
| `etcd-snapshots` | the newest k3s snapshot is in the latest restic snapshot (`jarvis drill`) |
| `jarvis drill` | a scratch volume restored with matching checksums, and the etcd copy matching the k3s file |

## Limits

- Backups share a host with the data unless `backup_path` is on another disk, or a feature copies them off-host ([features](../../feature/CONTRACT.md)).
- No on-demand backup command: Kyverno puts back a change to a source, `trigger.manual` included. Deleting the source makes one that syncs at once ([Back up a volume now](../../../docs/backups.md#back-up-a-volume-now)).
- A repository that none of `restic-check`'s passwords opens (one a retired feature or app left on disk) fails it until it is removed.
- Kyverno's background controller can read every Secret.
- Two `etcd-snapshots` copies started at the same moment on a repository that doesn't exist yet can leave it unreadable (each runs `restic init`). Before the hourly job has run once, start a copy by hand only while none runs or is due.
