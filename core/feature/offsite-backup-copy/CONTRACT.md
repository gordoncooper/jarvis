# CONTRACT: offsite-backup-copy

A copy of every local backup repository on a target off the backup host. A feature: `offsite-backup-copy` under `features`.

## Offers

| What | Detail |
| --- | --- |
| The daily copy | CronJob `platform-backups/restic-offsite` copies each local repository to `<RESTIC_REPOSITORY><repository>`, but the drill's and an `ns-app-*` one whose app has no registered credential (a removed app's once its sealed file is deleted, or that of an app with `backups: false`) |
| What opens it | The copy's own `RESTIC_PASSWORD`; an `ns-app-*` repository opens with that app's, as it does locally |

## Expects

| What | From |
| --- | --- |
| `secrets/backups-offsite.sops.yaml` with `RESTIC_REPOSITORY` (ending `/`; `rest:` or `s3:`, not `sftp:`), `RESTIC_PASSWORD` (not the local one), and the backend's login as restic reads it: `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` for `s3:`, `RESTIC_REST_USERNAME` and `RESTIC_REST_PASSWORD` for `rest:` | the owner |
| The target answers from the backup node | the owner |
| The local repositories in `<backup_path>/restic`, core's password for them and a node labelled `node-role.jarvis.io/backup=true` | [backups](../../platform/backups/CONTRACT.md) |
| Each hosted app's backup credential, registered | [app-hosting](../app-hosting/CONTRACT.md) |

## Health

| Check | Pass |
| --- | --- |
| `jarvis verify`'s `off-host copy` | CronJob `restic-offsite`, judged as core's own backup jobs ([backups](../../platform/backups/CONTRACT.md#health)) |

## Turn it on

1. Set up the target: an empty bucket, or a rest-server only this env writes, whose login may create repositories under `RESTIC_REPOSITORY`. For rest-server, that's its root, such as `rest:http://<host>:8000/`: it takes a repository at most two folders deep, and a claim's is already two, `ns-<namespace>/pvc-<pvc>`.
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

Put the target's login and the off-host password on the [keep-safe list](../../../docs/secrets.md#keep-safe-list).

## Restore every repository onto a new disk

Part of [Rebuild a dead node](../../../docs/backups.md#rebuild-a-dead-node), with `sops` and `restic` from the pinned core ([backups.md](../../../docs/backups.md)).

1. On the controller, read each password with the env's working key, `SOPS_AGE_KEY_FILE=<age_key_file> sops -d --extract '["stringData"]["RESTIC_PASSWORD"]' <file>`: core's (`envs/<env>/secrets/backups-restic.sops.yaml`), the off-host copy's (`envs/<env>/secrets/backups-offsite.sops.yaml`, which also holds its login and `RESTIC_REPOSITORY`, the `<target>` below) and each app's (`envs/<env>/secrets/app-<name>/backups-restic-app-<name>.sops.yaml`). Put each in a mode `0600` file on the backup node.
2. As root there, with the target's login exported, for `host-etcd-snapshots` and the `ns-<namespace>/pvc-<pvc>` of each PVC the env still has that isn't `backup: none` (not the drill's or a retired app's, or `restore --all` keeps the hold):

   ```bash
   restic --repo <backup_path>/restic/<repo> init --from-repo <target><repo> --copy-chunker-params --password-file <local> --from-password-file <off-host>
   restic --repo <backup_path>/restic/<repo> copy --from-repo <target><repo> --password-file <local> --from-password-file <off-host>
   ```

   `<local>` is core's password and `<off-host>` the copy's; for an `ns-app-*` repository both are that app's own. Then delete the password files.

One lost or corrupt repository comes back the same way, alone, once what is left of it is moved out of `<backup_path>/restic`.

## Read a repository back

To check that the copy opens, on any machine that reaches the target and has `restic`, with the target's login exported and `RESTIC_PASSWORD` set to what opens the repository (read as in step 1 above):

```bash
restic --repo <target>ns-<namespace>/pvc-<pvc> restore latest --target <empty folder>
```

## Turn it off

Take `offsite-backup-copy` out of `features`, render, commit and push, then `jarvis up --env <env>`. Nothing of it stays on the cluster, its Secret sealed as above included, and the off-host repositories stay where they are.

## Limits

- It runs at 04:00 UTC, and no setting moves it.
- The off-host side only grows: the copy never forgets or prunes, so its owner does.
- Two copies at once on a repository the target doesn't have yet can leave it unreadable (each runs `restic init`): start one by hand only while none runs or is due.
