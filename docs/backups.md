# Backups: runbooks

What backs up: [the backups contract](../core/platform/backups/CONTRACT.md). Commands run from the instance repository; `<env>` is the env, `<backup_path>` its `backup_path` on the backup node. Merge no core release until a restore has finished.

On the controller, core's own `sops`, `restic`, `kubectl` or `flux` is `"$(mise -C ~/.cache/jarvis/core/<tag>-<commit> which sops)"`: `<tag>` is the env's `core_git_ref` tag, `<commit>` the core source's in `flux/sync.yaml`. A backup node that isn't the controller needs that restic too: a Linux amd64 controller's, or its `linux_amd64` release checked against `SHA256SUMS`.

## Restore one namespace

```bash
jarvis restore --env <env> --namespace <namespace> [--as-of <RFC3339>] [--node <node>]
```

`--node` is where an unbound claim's volume is made, and where one whose node was deleted is made again and restored; the namespace's other claims stay as they are.

Each claim goes back to its newest backup from before it was made, or as of `--as-of <time>`. Restore refuses before anything stops where a claim has none that old, or where one made again (by a rebuild, `--node` or a move) has newer ones too, which needs `--as-of`. `--accept-empty <namespace>/<pvc>` leaves the first kind as it is, and with `--as-of` any claim.

A restore that stopped partway leaves the app down and its Flux objects suspended, which `jarvis up` waits on after a push. Run the command `jarvis verify` gives to finish it; `--namespace <namespace> --give-up` instead starts the app on its volumes as they are.

Done: `PASS restore <namespace>/<pvc>: …`, exit 0.

## Restore every enrolled PVC

```bash
jarvis restore --all --env <env> [--retire ns-<namespace>/pvc-<name>,…] [--accept-empty <namespace>/<pvc>,…] [--node <node>]
```

Every PVC not `backup: none`. The rebuild hold goes once each repository it holds is restored, accepted empty or retired.

Done: `HOLD lifted` (when there was one), exit 0.

## Drill

```bash
jarvis drill --env <env>
```

It backs up and restores a scratch volume, and restores the newest etcd snapshot from its hourly copy, comparing checksums. Done: `PASS drill cleanup complete`; a failure, as before a cluster's first copy, names its next step.

## Back up a volume now

Delete the claim's ReplicationSource while it isn't syncing (the first command prints `False`): Kyverno makes a new one, which syncs at once.

```bash
kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml -n <namespace> get replicationsource <pvc> -o jsonpath='{.status.conditions[?(@.type=="Synchronizing")].status}'
kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml -n <namespace> delete replicationsource <pvc>
kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml -n <namespace> get replicationsource <pvc> -o jsonpath='{.status.lastSyncTime}'
```

Repeat the last until it prints a time.

## A backup that fails on a lock

A mover killed as it ran leaves a lock: each later backup fails with `repository is already locked`. Once the lock is 30 minutes old, print the password on the controller, and give it to `unlock` as root on the backup node:

```bash
kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml -n <namespace> get secret restic-<pvc> -o jsonpath='{.data.RESTIC_PASSWORD}' | base64 -d
restic -r <backup_path>/restic/ns-<namespace>/pvc-<pvc> unlock
```

## etcd cluster reset

As root on the server:

1. Choose a file in `<backup_path>/etcd-snapshots`.
2. `systemctl stop k3s`, then once `/usr/local/bin/k3s server --cluster-reset --cluster-reset-restore-path=<backup_path>/etcd-snapshots/<file>`, then `systemctl start k3s`.
3. From the controller, `jarvis up --env <env>`.

Done: `jarvis up` exits 0. Delete the replaced datastore, `/var/lib/rancher/k3s/server/db/etcd-old-<time>`. Step 2 without the restore path fixes a server whose address changed.

## Roll back k3s

Before `jarvis node apply` moves a server to another k3s release, it takes the snapshot `pre-<release>-<node>-<time>` in `<backup_path>/etcd-snapshots`. To go back:

1. In the instance repository, revert the move (the core release, or the env's own `k3s_version` and `k3s_sha256`), and push.
2. As root on every node, stop k3s (`k3s-agent` on an agent) and put the old release's binary at `/usr/local/bin/k3s` (`https://github.com/k3s-io/k3s/releases/download/<k3s_version>/k3s`, `+` as `%2B`, checked against its `sha256sum-amd64.txt`; the env's own `k3s_version`, or the one in the old core's `infra/ansible/group_vars/all.yml`). Then on the server, once: `/usr/local/bin/k3s server --cluster-reset --cluster-reset-restore-path=<backup_path>/etcd-snapshots/<the pre-… file>`.
3. `jarvis up --env <env>` starts k3s on every node.

What the cluster wrote since is lost; volumes keep their newer data.

## Repair Flux

A bad commit: revert it and push. A broken FluxInstance: `kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml apply -f` the pinned core's `core/flux/flux-instance.yaml` and the env's `flux/sync.yaml`. An unusable Flux Operator: delete its Deployment and run `jarvis node apply --env <env> --tags flux-operator`.

## Rebuild a dead node

A rebuilt server needs the server token `jarvis init` sealed in `envs/<env>/secrets/k3s-token.sops.yaml`, which encrypts the datastore and its snapshots. To seal a running cluster's: a mode `0600` Secret manifest with `stringData.server_token` (the passphrase after `::server:` in `/var/lib/rancher/k3s/server/token`) and `stringData.agent_token`, then `jarvis secrets encrypt --env <env> --name k3s-token <manifest>`.

**Server.**

1. Reinstall the node, mount the surviving data disk ([nodes.md](nodes.md#a-data-disk)), and run `jarvis node prep`. A reinstall erases backups on the OS disk, so with the OS sound, rebuild in place instead: as root, fetch k3s's `install.sh` at the release `k3s --version` prints (`https://raw.githubusercontent.com/k3s-io/k3s/<release>/install.sh`, `+` as `%2B`), run `INSTALL_K3S_SKIP_DOWNLOAD=true INSTALL_K3S_SKIP_ENABLE=true INSTALL_K3S_SKIP_START=true INSTALL_K3S_BIN_DIR=/usr/local/bin sh install.sh` for its uninstall script, then `/usr/local/bin/k3s-uninstall.sh`, which leaves `<backup_path>` alone.
2. `jarvis node apply --env <env>`: with repositories there and no Flux yet, it makes the rebuild hold.
3. Once Flux has reconciled: `jarvis restore --all --env <env>`.

**Data disk lost:** before `jarvis node apply`, which holds only the repositories already in `<backup_path>/restic`, restore them all from the off-host copy ([its contract](../core/feature/offsite-backup-copy/CONTRACT.md#restore-every-repository-onto-a-new-disk)).

**Agents.** A reinstalled agent with the same hostname is refused by its stored node password: `kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml delete node <host>` first, then `jarvis node apply --env <env> --limit <control plane>,<host>`. Volumes it held come back empty under the same claims: `jarvis restore --env <env> --namespace <namespace> --as-of <time before the loss>` for each.

Done: `jarvis verify --env <env>` passes.

## Rotate the restic password

Core repositories only, not the drill's or [an app's](add-a-hosted-app.md#replace-its-backup-credential). `kubectl` and `sops` run on the controller, `restic` and `find` as root on the backup node; copy the password files between them, mode `0600`.

1. Save both passwords, list core's repositories, and add the new key to each, recording the old key's id:

   ```bash
   umask 077
   kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml get secret -n platform-backups backups-restic -o jsonpath='{.data.RESTIC_PASSWORD}' | base64 -d > old-password
   test -s old-password
   openssl rand -base64 32 | tr -d '\n' > new-password
   find <backup_path>/restic -type f -name config ! -path '*/ns-app-*' ! -path '*/ns-platform-drill/pvc-drill/*' -printf '%h\n'
   RESTIC_PASSWORD_FILE=old-password restic -r <repo> key list
   RESTIC_PASSWORD_FILE=old-password restic -r <repo> key add --new-password-file new-password
   ```

2. Seal it with the working key, commit and push:

   ```bash
   python3 -c 'import json; json.dump(open("new-password").read(), open("new-password.json", "w"))'
   SOPS_AGE_KEY_FILE=<age_key_file> sops set --value-file envs/<env>/secrets/backups-restic.sops.yaml '["stringData"]["RESTIC_PASSWORD"]' new-password.json
   ```

3. Check that every core Secret holds it, by hash:

   ```bash
   sha256sum new-password
   kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml get secret -A -o jsonpath='{range .items[?(@.data.RESTIC_PASSWORD)]}{.metadata.namespace}/{.metadata.name} {.data.RESTIC_PASSWORD}{"\n"}{end}' | grep -E '/(backups-restic|restic-[^ ]*) ' | grep -v '^app-' |
     while read -r name value; do echo "$(printf %s "$value" | base64 -d | sha256sum) $name"; done
   ```

   A hash still old: `kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml annotate pvc -n <namespace> <name> restic-password-generation=<token> --overwrite` on each enrolled PVC (`<token>` any new value), and check again.

4. Prove it: run `kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml -n platform-backups create job --from=cronjob/etcd-snapshots restic-password-rotation` to completion, and [back up a volume](#back-up-a-volume-now).

5. List core's repositories again and open each with the new password (`RESTIC_PASSWORD_FILE=new-password restic -r <repo> cat config`); where one fails, add the key there. Then `restic key remove <old-id>` on each step 1 listed, and delete the password files.
