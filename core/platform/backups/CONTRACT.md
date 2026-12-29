# CONTRACT: platform-backups

VolSync (`controller/`) backs up every PVC in a core namespace with restic, to a rest-server on the backup-role node, and k3s's etcd snapshots are copied there too. Core's repositories share one password; a feature whose volumes keep their own enrolls them itself. Runbooks: [docs/backups.md](../../../docs/backups.md).

## Offers

| What | Detail |
| --- | --- |
| Each PVC in a namespace labelled `jarvis.io/layer` `platform` or `feature` is backed up | Once the claim binds, by ReplicationSource `<pvc>` in its namespace: on `backup_schedule` (UTC), keeping `backup_retention_*`, into repository `ns-<namespace>/pvc-<pvc>` under `<backup_path>/restic`. A StatefulSet's claims get one each |
| What a backup reads | A snapshot where the claim's volume was provisioned by a driver with a default VolumeSnapshotClass. Otherwise, a volume made by hand included, a live copy: file by file, while the app writes. The source's `copyMethod` says which, `Snapshot` or `Direct` |
| PVC annotation `backup: none` | Never backed up |
| CRDs `volumesnapshots`, `volumesnapshotclasses`, `volumesnapshotcontents` (`snapshot.storage.k8s.io`) | For whichever driver and snapshot controller the env brings; core brings neither |
| k3s's etcd snapshots are copied | By CronJob `platform-backups/etcd-snapshots`, into repository `host-etcd-snapshots` |
| Every repository is checked | On `backup_check_schedule` (UTC), by CronJob `platform-backups/restic-check`, which only reads: each week another part of the data |
| `RESTIC_PASSWORD` in Secret `platform-backups/backups-restic`, and in `restic-<pvc>` beside each core claim | Opens every core repository |
| The rebuild hold | A new cluster (no GitRepository `flux-system/flux-system`) whose backup node already holds `ns-*/pvc-*` repositories starts with every volume's backups paused, until `jarvis restore --all` lifts it. ConfigMap `kube-system/backup-rebuild-hold` lists them |

## Expects

| What | From |
| --- | --- |
| `envs/<env>/secrets/backups-restic.sops.yaml` | `jarvis secrets mint` |
| `backup_path`, `backup_schedule`, `backup_check_schedule`, `backup_retention_*` | `values/cluster-vars.yaml` |
| One node labelled `node-role.jarvis.io/backup=true` and one `node-role.jarvis.io/control_plane=true` | the inventory ([env schema](../../../schema/CONTRACT.md)) |
| etcd snapshots in `<backup_path>/etcd-snapshots` on the control plane | the k3s role |
| Kyverno's rights to make each claim's Secret and ReplicationSource, and to read what decides them | [kyverno](../kyverno/CONTRACT.md) |
| A driver with a default VolumeSnapshotClass has only that one, and a snapshot controller running, or its volumes' backups wait for ever | whoever installs the driver |
| Namespaces whose volumes hold files only their owner can read set `volsync.backube/privileged-movers: "true"` (local-path ignores `fsGroup`) | the namespace's own manifest |

## Health

| Check | Pass |
| --- | --- |
| Deployment `platform-backups/restic`, the rest-server | Ready (`jarvis verify`'s `core workloads available`) |
| `jarvis verify`'s `backup freshness`, before any volume's | no rebuild hold, and no restore's record, ConfigMap `kube-system/jarvis-restore-<namespace>`, whose line says when and where a `jarvis restore` that runs, or that stopped partway, began, and what finishes it |
| `jarvis verify`'s `backup freshness`: each bound PVC not `backup: none`, but one with no source in a namespace a listed feature's own checks judge | has ReplicationSource `<pvc>`, not paused and not past its `nextSyncTime` by longer than that came after its last sync began; before its first sync, a pass with a note for up to a day, a `WARN` naming the mover's logs while its attempts fail, and a `FAIL` once VolSync reports an error or the mover's retries run out. A sync that has run for over an hour is a `WARN`, with the reason its VolumeSnapshot or mover pod gives, and an empty volume, whose backup stores nothing, a note. A volume in a namespace that is neither core's nor a listed app's only warns |
| `jarvis verify`'s `repository integrity check` (`restic-check`) and `backup freshness` (`etcd-snapshots`) | not suspended, the latest scheduled run succeeded or is running, and fewer than two were due since the last success, or since the start of a run still going; before the first run, a pass with a note |
| `jarvis drill` | a scratch volume restored with matching checksums, and the newest k3s snapshot in the latest etcd copy, matching the k3s file |

## Limits

- On the backup node, volumes share a host with their backups (and a disk, unless `backup_path` has its own) unless a feature copies them off-host ([features](../../feature/CONTRACT.md)).
- A live copy can mix a file's old and new content, so a database restored from one can be corrupt.
- Every backup of a volume from the last 7 days is kept too, beyond `backup_retention_*`, and no setting changes that.
- The etcd copy runs hourly, which no setting moves, and keeps what `backup_retention_*` says.
- No PVC in core's or a feature's manifests opts out, and no ReplicationSource or ReplicationDestination comes from Git: `jarvis validate` refuses `backup: none` and either kind there.
- A VolumeSnapshotClass marked default reaches a claim that's already there at the claim's next update, or Kyverno's hourly pass.
- What `jarvis restore` writes is its own, and may change in any release: a restore's record, which a core finishes only in the format it writes and Kubernetes deletes with the namespace it names, and the PVC annotation `backup: paused`, which pauses a claim's backups.
- No on-demand backup command ([Back up a volume now](../../../docs/backups.md#back-up-a-volume-now)).
- A repository that none of `restic-check`'s passwords opens (one a retired feature left on disk, or an app whose credential the env no longer seals) fails it until it is removed.
- Two `etcd-snapshots` copies at once on a repository that doesn't exist yet can leave it unreadable (each runs `restic init`): before the hourly job's first run, start one by hand only while none runs or is due.
