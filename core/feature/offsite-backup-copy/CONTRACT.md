# CONTRACT: offsite-backup-copy

A copy of every local backup repository on a target off the backup host. A feature: `offsite-backup-copy` under `features`.

## Offers

| What | Detail |
| --- | --- |
| CronJob `platform-backups/restic-offsite` | Daily 04:00 UTC: `restic copy --no-lock` of every local repository into `<backups-offsite RESTIC_REPOSITORY><path>`, `init --copy-chunker-params` when missing. Skips `host-etcd-snapshots` until the hourly etcd copy has made it, `jarvis drill`'s repository, and an `ns-app-*` one whose app has no registered credential (a removed app's once its sealed file is deleted, or that of an app with `backups: false`). Never forgets or prunes. An `ns-app-*` repository is copied with that app's password on both sides. |

## Expects

| What | From |
| --- | --- |
| `secrets/backups-offsite.sops.yaml` with `RESTIC_REPOSITORY` (ending `/`; `rest:` or `s3:`, not `sftp:`), `RESTIC_PASSWORD` (not the local one), and the backend's login as restic reads it: `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` for `s3:`, `RESTIC_REST_USERNAME` and `RESTIC_REST_PASSWORD` for `rest:` | the owner |
| The local repositories, and a node labelled `node-role.jarvis.io/backup=true` | [backups](../../platform/backups/CONTRACT.md) |

## Health

| Check | Pass |
| --- | --- |
| `jarvis verify`'s `off-host copy` | CronJob `restic-offsite`, judged as core's own backup jobs ([backups](../../platform/backups/CONTRACT.md#health)) |

## Turn it on

Needs the age public key only.

1. Set up the target: an empty bucket, or a rest-server path only this env writes, whose login may create repositories under `RESTIC_REPOSITORY`.
2. Write a mode `0600` manifest outside the repo, with a new password (`openssl rand -base64 32`) and the backend's login:

   ```yaml
   apiVersion: v1
   kind: Secret
   metadata:
     name: backups-offsite
     namespace: platform-backups
   stringData:
     RESTIC_REPOSITORY: s3:https://<host>/<bucket>/
     RESTIC_PASSWORD: <password>
     AWS_ACCESS_KEY_ID: <key id>
     AWS_SECRET_ACCESS_KEY: <secret key>
   ```

3. `jarvis secrets encrypt --env <env> --name backups-offsite <manifest>`, then delete the manifest.
4. List `offsite-backup-copy` under `features`, `jarvis render --env <env>`, commit and push, then `jarvis up --env <env>`.
5. `kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml -n platform-backups create job --from=cronjob/restic-offsite restic-offsite-first`; its log has one `PASS` per repository, or a `SKIP` with its reason. A target that does not answer, or refuses the login, fails every repository at once with `off-host target not reachable or refused the login`.

Put the off-host restic password on the offline keep-safe list ([secrets.md](../../../docs/secrets.md#keep-safe-list)).

## Restore every repository onto a new disk

Part of [Rebuild a dead node](../../../docs/backups.md#rebuild-a-dead-node), with `sops` and `restic` from the pinned core ([backups.md](../../../docs/backups.md)).

1. On the controller, read each password with the env's working key, `SOPS_AGE_KEY_FILE=<age_key_file> sops -d --extract '["stringData"]["RESTIC_PASSWORD"]' <file>`: core's (`envs/<env>/secrets/backups-restic.sops.yaml`), the off-host copy's (`envs/<env>/secrets/backups-offsite.sops.yaml`, which also holds its login and `RESTIC_REPOSITORY`, the `<target>` below) and each app's (`envs/<env>/secrets/app-<name>/backups-restic-app-<name>.sops.yaml`). Put each in a mode `0600` file on the backup node.
2. As root there, with the target's login exported, for `host-etcd-snapshots` and the `ns-<namespace>/pvc-<pvc>` of each PVC the env still has that isn't `backup: none` (not the drill's or a retired app's, or `restore --all` keeps the hold):

   ```bash
   restic --repo <backup_path>/restic/<repo> init --from-repo <target><repo> --copy-chunker-params --password-file <local> --from-password-file <off-host>
   restic --repo <backup_path>/restic/<repo> copy --from-repo <target><repo> --password-file <local> --from-password-file <off-host>
   ```

   `<local>` is core's password and `<off-host>` the copy's; for an `ns-app-*` repository both are that app's own. Then delete the password files.

## Restore from it into the drill namespace

To read one repository back, only while no drill runs:

1. Create namespace `platform-drill` labelled `jarvis.io/layer=platform`, as `jarvis drill` makes it, so core's backups give it Secret `restic-drill`; then PVC `drill` in it, annotated `backup: paused`, sized like the source.
2. Apply this Job, with `<image>` from CronJob `restic-offsite`, `<source>` the repository (`ns-<namespace>/pvc-<pvc>`) and `<from>` the Secret that encrypts it off-host: `backups-offsite` for a core repository, `backups-restic-app-<app>` for a hosted app's (`ns-app-<app>/pvc-<pvc>`). The copy is written with core's password, which `restic-drill` holds.

   ```yaml
   apiVersion: batch/v1
   kind: Job
   metadata:
     name: restic-offsite-restore
     namespace: platform-backups
   spec:
     backoffLimit: 0
     template:
       spec:
         restartPolicy: Never
         automountServiceAccountToken: false
         affinity:
           nodeAffinity:
             requiredDuringSchedulingIgnoredDuringExecution:
               nodeSelectorTerms:
                 - matchExpressions:
                     - {key: node-role.jarvis.io/backup, operator: In, values: ["true"]}
         tolerations:
           - {key: node-role.jarvis.io/dedicated, operator: Equal, value: "true", effect: NoSchedule}
         containers:
           - name: restic
             image: <image>
             securityContext: {runAsUser: 0}
             resources:
               requests: {cpu: 100m, memory: 256Mi}
               limits: {memory: 1Gi}
             envFrom:
               - secretRef: {name: backups-offsite}
             env:
               - name: RESTIC_FROM_PASSWORD
                 valueFrom: {secretKeyRef: {name: <from>, key: RESTIC_PASSWORD}}
               - name: RESTIC_PASSWORD
                 valueFrom: {secretKeyRef: {name: backups-restic, key: RESTIC_PASSWORD}}
               - {name: SOURCE, value: <source>}
             command:
               - /bin/sh
               - -c
               - |
                 dest=/repositories/ns-platform-drill/pvc-drill
                 if restic --repo "$dest" init --from-repo "$RESTIC_REPOSITORY$SOURCE" --copy-chunker-params >/dev/null 2>&1 &&
                   restic --repo "$dest" copy --from-repo "$RESTIC_REPOSITORY$SOURCE" >/dev/null 2>&1; then
                   echo "PASS $SOURCE"
                 else
                   echo "FAIL $SOURCE"; exit 1
                 fi
             volumeMounts:
               - {name: repositories, mountPath: /repositories}
         volumes:
           - name: repositories
             hostPath: {path: <backup_path>/restic, type: Directory}
   ```

3. On `PASS`, delete the Job and run `jarvis restore --env <env> --namespace platform-drill --node <node>`.
4. Compare PVC `drill`'s files with the source, then `jarvis drill --cleanup-only --env <env>`.

## Turn it off

Take `offsite-backup-copy` out of `features`, render, commit and push, then `jarvis up --env <env>`: CronJob `restic-offsite` and Secret `backups-offsite` are gone once it ends; a Secret sealed with `prune: disabled` stays until deleted by hand. `secrets/backups-offsite.sops.yaml` stays in Git, not applied, and the off-host repositories stay where they are.

## Limits

- The off-host side only grows; its owner prunes it.
