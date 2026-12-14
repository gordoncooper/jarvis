# Backups: runbooks

What backs up and how: [the backups contract](../core/platform/backups/CONTRACT.md). Commands run from the instance repository and check the env's markers before any change. Never print a Secret value.

A runbook that runs `sops` or `restic` by hand takes it from the pinned core on the controller, `"$(mise -C ~/.cache/jarvis/core/<tag>-<commit> which sops)"`, where `<tag>` is the env's `core_git_ref` tag and `<commit>` the core source's `commit` in `flux/sync.yaml`. A backup node that isn't the controller needs restic at core's pinned version (`mise.toml`): the controller's binary, or restic's release binary checked against its `SHA256SUMS`.

Don't merge a change to the `pvc-backup` policies during a restore: Kyverno regenerates every Secret and ReplicationSource they own.

## Restore one namespace

```bash
jarvis restore --env <env> --namespace <namespace> [--as-of <RFC3339>]
```

The default `--as-of`, one second before the PVC's `creationTimestamp`, suits a claim deleted and made again. For each PVC, restore stops its Flux Kustomization, CronJobs and writers, pauses its backup, restores it (an unbound PVC's volume is made where its workload runs, or on `--node <node>`), then undoes each step but the pause while the rebuild hold exists. On failure it leaves them stopped and prints one command per undo step.

Done: `PASS restore <namespace>/<pvc> snapshot <id>`, `SUMMARY …`, exit 0.

## Restore every enrolled PVC

```bash
jarvis restore --all --env <env> [--retire ns-<namespace>/pvc-<name>,…] [--accept-empty <namespace>/<pvc>,…] [--node <node>]
```

Every PVC not `backup: none` and not VolSync's own. `--accept-empty` accepts an empty result for that PVC; `--retire` drops a held repository that has no PVC any more. The hold is deleted only once every listed repository is restored, accepted empty or retired; then the pauses are lifted.

Done: `HOLD lifted` (when there was one), `SUMMARY …`, exit 0. A fresh env prints `nothing to restore: no rebuild hold and no PVC`.

## Drill

```bash
jarvis drill --env <env>
```

It backs up and restores a scratch volume in `platform-drill`, and restores the newest etcd snapshot from its copy, comparing checksums. It refuses a rebuild hold or drill leftovers, and always cleans up; if cleanup can't finish, run `jarvis drill --cleanup-only --env <env>`.

Done: `PASS drill cleanup complete`, exit 0. `newest etcd snapshot <file> is not yet in the restic copy` means the hourly copy (at a quarter past) hasn't run since k3s's newest snapshot, as on a new cluster or after a k3s move. Wait for it, or start one, `kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml -n platform-backups create job --from=cronjob/etcd-snapshots etcd-snapshots-now`, and drill once it completes; before the first scheduled copy, only while none runs or is due, since two copies making the repository can leave it unreadable.

## Back up a volume now

Kyverno puts back any change to a claim's ReplicationSource, so delete the source instead, while it isn't syncing (the first command prints `False`): Kyverno makes it again, and a new source syncs at once. A paused claim, or one under the rebuild hold, doesn't sync.

```bash
kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml -n <namespace> get replicationsource <pvc> -o jsonpath='{.status.conditions[?(@.type=="Synchronizing")].status}'
kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml -n <namespace> delete replicationsource <pvc>
kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml -n <namespace> get replicationsource <pvc> -o jsonpath='{.status.lastSyncTime}'
```

Done once the last command prints a time.

## etcd cluster reset

Owner-run, as root on the server node, never as a drill on the live env. It uses a k3s snapshot file, not restic.

1. `ls -l <backup_path>/etcd-snapshots` and choose a file. k3s writes one every 12 hours and keeps 5; `jarvis site` adds a `pre-<release>` one before it moves k3s.
2. `systemctl stop k3s`, then once `/usr/local/bin/k3s server --cluster-reset --cluster-reset-restore-path=<backup_path>/etcd-snapshots/<file>`, then `systemctl start k3s`.
3. From the controller, `jarvis up --env <env>`: it waits for the cluster, and Flux applies what Git holds now over what the snapshot held.

Delete the replaced datastore, `/var/lib/rancher/k3s/server/db/etcd-old-<time>`, once `jarvis verify` passes. A rebuilt node also needs the original server token ([Rebuild a dead node](#rebuild-a-dead-node)).

Done: `jarvis up` exits 0.

## Roll back k3s

Before `jarvis site` moves a running server to another k3s release, it takes the snapshot `pre-<release>-<node>-<time>` in `<backup_path>/etcd-snapshots`. To go back to the release it left:

1. In the instance repository, revert the move (the core release, or the env's own `k3s_version` and `k3s_sha256`), and push.
2. As root on every node, stop k3s (`systemctl stop k3s`, or `k3s-agent` on an agent) and put the old release's binary at `/usr/local/bin/k3s` (`https://github.com/k3s-io/k3s/releases/download/<k3s_version>/k3s`, `+` as `%2B`, checked against its `sha256sum-amd64.txt`). Then on the server, once: `/usr/local/bin/k3s server --cluster-reset --cluster-reset-restore-path=<backup_path>/etcd-snapshots/<the pre-… file>`.
3. `jarvis up --env <env>` starts k3s on every node and waits for the cluster.

What the cluster wrote after the snapshot is lost; backed-up volumes keep their newer data.

## Rebuild a dead node

`envs/<env>/secrets/k3s-token.sops.yaml` must hold this cluster's server token, which encrypts its datastore and snapshots. `jarvis secrets` mints tokens only for a new env, so for an existing cluster seal it before any loss: a mode `0600` Secret manifest with `stringData.server_token` (the passphrase after `::server:` in `/var/lib/rancher/k3s/server/token`, not the full `K10…` form) and `stringData.agent_token`, then `jarvis encrypt --env <env> --name k3s-token <manifest>`.

**Server.**

1. Reinstall the node, mount the surviving data disk ([nodes.md](nodes.md#a-data-disk)), and run `jarvis node prep`. If the disk is lost too, restore the repositories from the off-host copy first (below).
2. `jarvis site --env <env>`. With repositories on the backup host and no Flux yet, it creates the rebuild hold.
3. Once Flux has reconciled: `jarvis restore --all --env <env>`.

**Data disk lost: restore the repositories from the off-host copy first**, before `jarvis site`, which holds only the `ns-*/pvc-*` repositories already in `<backup_path>/restic`.

1. On the controller, read each password with the env's working key: `SOPS_AGE_KEY_FILE=<age_key_file> "$(mise -C ~/.cache/jarvis/core/<tag>-<commit> which sops)" -d --extract '["stringData"]["RESTIC_PASSWORD"]' <file>` for core's (`secrets/backups-restic.sops.yaml`), the off-host copy's (`secrets/backups-offsite.sops.yaml`, which also holds its `RESTIC_REPOSITORY`, the `<target>` below, and its login) and each app's (`secrets/app-<name>/backups-restic-app-<name>.sops.yaml`). Put each in a mode `0600` file on the backup node.
2. As root on the backup node, with the target's login exported, for `host-etcd-snapshots` and the `ns-<namespace>/pvc-<pvc>` of each PVC the env still has that isn't `backup: none` (not the drill's or a retired app's, or `restore --all` keeps the hold):

   ```bash
   restic --repo <backup_path>/restic/<repo> init --from-repo <target><repo> --copy-chunker-params --password-file <local> --from-password-file <off-host>
   restic --repo <backup_path>/restic/<repo> copy --from-repo <target><repo> --password-file <local> --from-password-file <off-host>
   ```

   `<local>` is core's password and `<off-host>` the copy's; for an `ns-app-*` repository both are that app's own.
3. To keep an etcd snapshot too, pick one from `restic --repo <backup_path>/restic/host-etcd-snapshots --password-file <local> ls latest` and write it to the server node with `umask 077; install -d -m 0700 <backup_path>/etcd-snapshots` and `restic --repo <backup_path>/restic/host-etcd-snapshots --password-file <local> dump latest /snapshots/<file> > <backup_path>/etcd-snapshots/<file>`. Delete the password files.

**Rebuild in place (OS kept).** As root on a single node whose backups share the OS disk:

1. Record `restic snapshots` counts for each local repository.
2. For k3s's uninstall script, fetch `install.sh` at the pinned tag (`https://raw.githubusercontent.com/k3s-io/k3s/<k3s_version>/install.sh`, `+` as `%2B`) and run `INSTALL_K3S_SKIP_DOWNLOAD=true INSTALL_K3S_SKIP_ENABLE=true INSTALL_K3S_SKIP_START=true INSTALL_K3S_BIN_DIR=/usr/local/bin sh install.sh`.
3. `/usr/local/bin/k3s-uninstall.sh`, which leaves `/var/lib/jarvis` alone.
4. Check that `<backup_path>/restic` and `<backup_path>/etcd-snapshots` are intact and the counts match step 1.
5. `jarvis site --env <env>`, then `jarvis restore --all --env <env>`.

**Agents.** A reinstalled agent with the same hostname is refused by its stored node password: `kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml delete node <host>` first, then `jarvis site --env <env> --limit <host>`.

Done: `jarvis site` and `jarvis restore --all` exit 0, then `jarvis verify --env <env>` passes.

## Rotate the restic password

Core repositories only: skip every `ns-app-*` one, every PVC in an `app-` namespace, and the drill's `ns-platform-drill/pvc-drill`. `jarvis secrets` never replaces an existing `backups-restic` file. Keep the old key until the last step. Run `restic` and `find` as root on the backup node.

1. Save both passwords, list core's repositories (each directory holding `config`), and add the new key to each, recording its current key id:

   ```bash
   umask 077
   kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml get secret -n platform-backups backups-restic -o jsonpath='{.data.RESTIC_PASSWORD}' | base64 -d > old-password
   test -s old-password
   openssl rand -base64 32 | tr -d '\n' > new-password
   find <backup_path>/restic -type f -name config ! -path '*/ns-app-*' ! -path '*/ns-platform-drill/pvc-drill/*' -printf '%h\n'
   RESTIC_PASSWORD_FILE=old-password restic -r <repo> key list
   RESTIC_PASSWORD_FILE=old-password restic -r <repo> key add --new-password-file new-password
   ```

2. Seal the new password with the env's working key (its `age_key_file`), then commit and push:

   ```bash
   python3 -c 'import json, pathlib, sys; pathlib.Path(sys.argv[2]).write_text(json.dumps(pathlib.Path(sys.argv[1]).read_text()))' new-password new-password.json
   SOPS_AGE_KEY_FILE=<age_key_file> "$(mise -C ~/.cache/jarvis/core/<tag>-<commit> which sops)" set --value-file envs/<env>/secrets/backups-restic.sops.yaml '["stringData"]["RESTIC_PASSWORD"]' new-password.json
   ```

3. Check that `backups-restic` and every core `restic-<pvc>` Secret now hold it, comparing hashes only:

   ```bash
   sha256sum new-password
   KUBECONFIG=~/.kube/jarvis-<env>.yaml python3 -c 'import base64, hashlib, json, subprocess
   def get(*args):
       return json.loads(subprocess.check_output(["kubectl", *args]))
   def emit(ns, name):
       raw = (get("get", "secret", "-n", ns, name, "-o", "json").get("data") or {}).get("RESTIC_PASSWORD")
       print(f"{ns}/{name} MISSING" if raw is None else f"{ns}/{name} {hashlib.sha256(base64.b64decode(raw)).hexdigest()}")
   emit("platform-backups", "backups-restic")
   for pvc in get("get", "pvc", "-A", "-o", "json")["items"]:
       meta = pvc["metadata"]
       if meta["namespace"].startswith("app-") or (meta.get("annotations") or {}).get("backup") == "none":
           continue
       if (meta.get("labels") or {}).get("app.kubernetes.io/created-by") == "volsync":
           continue
       emit(meta["namespace"], "restic-" + meta["name"])'
   ```

   A hash still old: `kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml annotate pvc -n <namespace> <name> restic-password-generation=<token> --overwrite` on each enrolled PVC and check again. Never edit a generated Secret.

4. Prove it on existing repositories (`jarvis verify` doesn't): run `kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml -n platform-backups create job --from=cronjob/etcd-snapshots restic-password-rotation` until it completes, wait for one ReplicationSource's `status.lastSyncTime` to move past the hash check, then `RESTIC_PASSWORD_FILE=new-password restic -r <backup_path>/restic/ns-<namespace>/pvc-<pvc> cat config`.

5. List the repositories again and open each with the new password; stop on any failure, add the key there, and repeat:

   ```bash
   find <backup_path>/restic -type f -name config ! -path '*/ns-app-*' ! -path '*/ns-platform-drill/pvc-drill/*' -printf '%h\n' > repos.txt
   while IFS= read -r repo; do
     RESTIC_PASSWORD_FILE=new-password restic -r "$repo" cat config >/dev/null || exit 1
   done < repos.txt
   ```

   Then `restic key remove <old-id>` with the id step 1 recorded; a repository not on step 1's list with one key is new, so leave it, and one with more keys and no recorded id means stop. Delete `old-password`, `new-password`, `new-password.json` and `repos.txt`.

## App credentials

A hosted app's volumes back up with its own credential, on app hosting's rest-server: [add-a-hosted-app.md](add-a-hosted-app.md#backups-and-app-credentials).

## Off-host copy

The `offsite-backup-copy` feature copies every repository off the backup host: [its contract](../core/feature/offsite-backup-copy/CONTRACT.md#turn-it-on). Restoring every repository onto a new disk: [Data disk lost](#rebuild-a-dead-node), above.
