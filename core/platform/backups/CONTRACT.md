# CONTRACT: platform-backups

Every PVC in a core namespace is backed up by VolSync's restic mover to a rest-server on the backup-role node, and k3s's etcd snapshots are copied there too. Core's repositories share one credential; a feature whose volumes keep their own enrolls them itself. Runbooks: [docs/backups.md](../../../docs/backups.md).

## Offers

| What | Detail |
| --- | --- |
| Namespace `platform-backups` | Layer `platform`, Pod Security `privileged` (root on host paths); no mover runs here. |
| Service `restic`, port 8000 | rest-server on hostPath `backup_path/restic`, htpasswd auth, no `--append-only`, no `--private-repos`. Its only user is core's. No route. |
| Secret `backups-restic` | `RESTIC_PASSWORD`, `RESTIC_REPOSITORY` (`rest:http://restic.platform-backups.svc.cluster.local:8000/`), `RESTIC_REST_USERNAME`, `RESTIC_REST_PASSWORD`, bcrypt `htpasswd`. Minted once by `jarvis secrets`. |
| Enrollment: GeneratingPolicy `pvc-backup` | For each PVC, but one being deleted, in a namespace labelled `jarvis.io/layer` `platform` or `feature`: Secret `restic-<pvc>` from `backups-restic`, and once the claim binds, ReplicationSource `<pvc>` in its namespace. Repository `ns-<namespace>/pvc-<pvc>`. A StatefulSet volume gets one source per ordinal PVC. |
| ReplicationSource | As `enrollment.yaml` builds it: a restic mover on `backup_schedule`, with up to one CPU, keeping `backup_retention_*` and every restic snapshot of the last 7 days. |
| What a backup reads | A snapshot where the claim's volume was provisioned by a driver with a default VolumeSnapshotClass. Otherwise, a volume made by hand included, a live copy: file by file, while the app writes. The source's `copyMethod` says which, `Snapshot` or `Direct`. |
| CRDs `volumesnapshots`, `volumesnapshotclasses`, `volumesnapshotcontents` (`snapshot.storage.k8s.io`) | external-snapshotter's, at the release VolSync imports, for whichever driver the env brings. No snapshot controller, driver or class. |
| PVC annotation `backup: none` | Never enrolled. |
| PVC annotation `backup: paused`, ConfigMap `kube-system/backup-rebuild-hold` | Either one sets `spec.paused` on the source. `site.yml` creates the hold only on a new cluster (no `flux-system/flux-system` GitRepository) whose backup host already has `ns-*/pvc-*` repositories; `data.repos` lists them. |
| CronJob `etcd-snapshots` | Hourly (`15 * * * *`, `time_zone`) on the control-plane node: `restic unlock`, which clears only a killed run's lock, `restic backup --skip-if-unchanged` of `backup_path/etcd-snapshots` (read-only) into `host-etcd-snapshots`, then `forget --prune` with `backup_retention_*`. Host name `etcd-snapshots`. |
| CronJob `restic-check` | On `backup_check_schedule` on the backup node: `restic check --no-lock --read-data-subset=<n>/12` on every repository, read-only, printing `PASS` or `FAIL` for each; one matching `OWN_PASSWORD_REPOSITORIES` (empty in core, set by a feature's Component) with its own password, from `/credentials/<namespace>/`. |

## Expects

| What | From |
| --- | --- |
| `envs/<env>/secrets/backups-restic.sops.yaml`, decrypted with `flux-system/sops-age` | `jarvis secrets` |
| `backup_path`, `backup_schedule`, `backup_check_schedule`, `backup_retention_*`, `time_zone` | `values/cluster-vars.yaml` |
| A node labelled `node-role.jarvis.io/backup=true` (rest-server, `restic-check`) and one `control_plane` (`etcd-snapshots`). Each tolerates `node-role.jarvis.io/dedicated=true:NoSchedule`. | inventory |
| HelmRelease `flux-system/volsync` Ready before the policies apply | `platform-controllers`, which waits for what it applies |
| Kyverno's admission and background controllers may manage Secrets and ReplicationSources, and read ConfigMaps (the hold), PersistentVolumes and VolumeSnapshotClasses, cluster-wide | [kyverno](../kyverno/CONTRACT.md) |
| A driver with a default VolumeSnapshotClass has only that one, and a snapshot controller running, or its volumes' backups wait for ever | whoever installs the driver |
| Namespaces with enrolled PVCs set `volsync.backube/privileged-movers: "true"` (local-path ignores `fsGroup`) | the namespace's own manifest |
| `jarvis drill` runs the `restic/restic` image `etcd-snapshots.yaml` names in the env's pinned core, and finds CronJob `etcd-snapshots` | this component |
| `jarvis restore` lists snapshots in a pod shaped as CronJob `restic-check`'s | this component |

## Health

| Check | Pass |
| --- | --- |
| Service `restic` | a ready endpoint |
| `jarvis verify`'s `backup freshness`, before any volume's | no restore's record, ConfigMap `kube-system/jarvis-restore-<namespace>`: each says when a `jarvis restore` that runs, or that stopped partway, began and on which host, and names the command that finishes it |
| `jarvis verify`'s `backup freshness`: each bound PVC not `backup: none`, but one with no source in a namespace a listed feature's own checks judge | has ReplicationSource `<pvc>`, not paused and not past one more schedule interval after its `nextSyncTime`; before its first sync, a pass with a note for up to a day, a `WARN` naming the mover's logs while its attempts fail, and a `FAIL` once VolSync reports an error or the mover's retries run out. A sync that has run for over an hour is a `WARN`, with the reason its VolumeSnapshot or mover pod gives, and an empty volume, whose backup stores nothing, a note. A volume in a namespace that is neither core's nor a listed app's only warns |
| `jarvis verify`'s `repository integrity check` (`restic-check`) and `backup freshness` (`etcd-snapshots`) | not suspended, the latest scheduled run succeeded or is running, and fewer than two were due since the last success, or since the start of a run still going; before the first run, a pass with a note |
| `etcd-snapshots` | the newest k3s snapshot is in the latest restic snapshot (`jarvis drill`) |
| `jarvis drill` | a scratch volume restored with matching checksums, and the etcd copy matching the k3s file |

## Limits

- On the backup node, volumes share a host with their backups (and a disk, unless `backup_path` has its own) unless a feature copies them off-host ([features](../../feature/CONTRACT.md)).
- A live copy can mix a file's old and new content, so a database restored from one can be corrupt.
- A VolumeSnapshotClass marked default reaches a claim that's already there at the claim's next update, or Kyverno's hourly pass.
- A restore's record is `jarvis restore`'s own: its contents may change in any release, a core finishes only the format it writes, and Kubernetes deletes it with the namespace it names.
- No on-demand backup command ([Back up a volume now](../../../docs/backups.md#back-up-a-volume-now)).
- A repository that none of `restic-check`'s passwords opens (one a retired feature left on disk, or an app whose credential the env no longer seals) fails it until it is removed.
- Kyverno's admission and background controllers can read and write every Secret.
- Two `etcd-snapshots` copies at once on a repository that doesn't exist yet can leave it unreadable (each runs `restic init`): before the hourly job's first run, start one by hand only while none runs or is due.
