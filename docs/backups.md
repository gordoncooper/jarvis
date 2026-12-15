# Backups: runbooks

What backs up and how: [the backups contract](../core/platform/backups/CONTRACT.md). Commands run from the instance repository; `<env>` is the env, and `<backup_path>` its `backup_path` on the backup node. Merge no core release during a restore.

Run `sops` and `restic` from the pinned core on the controller, `"$(mise -C ~/.cache/jarvis/core/<tag>-<commit> which sops)"`: `<tag>` is the env's `core_git_ref` tag, `<commit>` the core source's `commit` in `flux/sync.yaml`. A backup node that isn't the controller needs restic at that version: the controller's binary from a Linux amd64 controller, otherwise restic's `linux_amd64` release binary checked against its `SHA256SUMS`.

## Restore one namespace

```bash
jarvis restore --env <env> --namespace <namespace> [--as-of <RFC3339>] [--node <node>]
```

`--node` is where an unbound claim's volume is made. On failure, restore leaves the writers stopped and prints each undo command.

Done: `PASS restore <namespace>/<pvc> snapshot <id>`, exit 0.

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

It backs up and restores a scratch volume, and restores the newest etcd snapshot from its hourly copy, comparing checksums. Done: `PASS drill cleanup complete`; a failure names its next step.

## Back up a volume now

Delete the claim's ReplicationSource while it isn't syncing (the first command prints `False`): Kyverno makes a new one, which syncs at once.

```bash
kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml -n <namespace> get replicationsource <pvc> -o jsonpath='{.status.conditions[?(@.type=="Synchronizing")].status}'
kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml -n <namespace> delete replicationsource <pvc>
kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml -n <namespace> get replicationsource <pvc> -o jsonpath='{.status.lastSyncTime}'
```

Done when the last prints a time.

## etcd cluster reset

As root on the server node.

1. Choose a file in `ls -l <backup_path>/etcd-snapshots`. k3s writes one every 12 hours and keeps 5.
2. `systemctl stop k3s`, then once `/usr/local/bin/k3s server --cluster-reset --cluster-reset-restore-path=<backup_path>/etcd-snapshots/<file>`, then `systemctl start k3s`.
3. From the controller, `jarvis up --env <env>`: Flux applies what Git holds now.

Done: `jarvis up` exits 0. Then delete `/var/lib/rancher/k3s/server/db/etcd-old-<time>`, the replaced datastore. Step 2 without the restore path fixes a server whose address changed.

## Roll back k3s

Before `jarvis site` moves a server to another k3s release, it takes the snapshot `pre-<release>-<node>-<time>` in `<backup_path>/etcd-snapshots`. To go back:

1. In the instance repository, revert the move (the core release, or the env's own `k3s_version` and `k3s_sha256`), and push.
2. As root on every node, stop k3s (`k3s-agent` on an agent) and put the old release's binary at `/usr/local/bin/k3s` (`https://github.com/k3s-io/k3s/releases/download/<k3s_version>/k3s`, `+` as `%2B`, checked against its `sha256sum-amd64.txt`). Then on the server, once: `/usr/local/bin/k3s server --cluster-reset --cluster-reset-restore-path=<backup_path>/etcd-snapshots/<the pre-… file>`.
3. `jarvis up --env <env>` starts k3s on every node.

What the cluster wrote since is lost; volumes keep their newer data.

## Repair Flux

A bad commit: revert it and push; the root Kustomization still applies. A broken FluxInstance: `kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml apply -f` the pinned core's `core/flux/flux-instance.yaml` and the env's `flux/sync.yaml`. An unusable Flux Operator: delete its Deployment and run `jarvis site --env <env> --tags flux-operator`.

## Rebuild a dead node

A rebuilt server needs the server token `jarvis init` sealed in `envs/<env>/secrets/k3s-token.sops.yaml`, which encrypts the datastore and its snapshots. To seal a running cluster's own: a mode `0600` Secret manifest with `stringData.server_token` (the passphrase after `::server:` in `/var/lib/rancher/k3s/server/token`, not the full `K10…` form) and `stringData.agent_token`, then `jarvis encrypt --env <env> --name k3s-token <manifest>`.

**Server.**

1. Reinstall the node, mount the surviving data disk ([nodes.md](nodes.md#a-data-disk)), and run `jarvis node prep`. A reinstall erases backups on the OS disk, so with the OS sound, rebuild in place instead: as root, fetch k3s's `install.sh` at the env's `k3s_version` (`https://raw.githubusercontent.com/k3s-io/k3s/<k3s_version>/install.sh`, `+` as `%2B`), run `INSTALL_K3S_SKIP_DOWNLOAD=true INSTALL_K3S_SKIP_ENABLE=true INSTALL_K3S_SKIP_START=true INSTALL_K3S_BIN_DIR=/usr/local/bin sh install.sh` for its uninstall script, then `/usr/local/bin/k3s-uninstall.sh`, which leaves `<backup_path>` alone.
2. `jarvis site --env <env>`: with repositories there and no Flux yet, it makes the rebuild hold.
3. Once Flux has reconciled: `jarvis restore --all --env <env>`.

**Data disk lost: restore the repositories from the off-host copy first**, before `jarvis site`, which holds only the repositories already in `<backup_path>/restic`.

1. On the controller, read each password with the env's working key, `SOPS_AGE_KEY_FILE=<age_key_file> sops -d --extract '["stringData"]["RESTIC_PASSWORD"]' <file>`: core's (`secrets/backups-restic.sops.yaml`), the off-host copy's (`secrets/backups-offsite.sops.yaml`, which also holds its login and `RESTIC_REPOSITORY`, the `<target>` below) and each app's (`secrets/app-<name>/backups-restic-app-<name>.sops.yaml`). Put each in a mode `0600` file on the backup node.
2. As root there, with the target's login exported, for `host-etcd-snapshots` and the `ns-<namespace>/pvc-<pvc>` of each PVC the env still has that isn't `backup: none` (not the drill's or a retired app's, or `restore --all` keeps the hold):

   ```bash
   restic --repo <backup_path>/restic/<repo> init --from-repo <target><repo> --copy-chunker-params --password-file <local> --from-password-file <off-host>
   restic --repo <backup_path>/restic/<repo> copy --from-repo <target><repo> --password-file <local> --from-password-file <off-host>
   ```

   `<local>` is core's password and `<off-host>` the copy's; for an `ns-app-*` repository both are that app's own. Then delete the password files.

**Agents.** A reinstalled agent with the same hostname is refused by its stored node password: `kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml delete node <host>` first, then `jarvis site --env <env> --limit <control plane>,<host>`. Volumes it held come back empty under the same claims: `jarvis restore --namespace <namespace> --as-of <time before the loss>` for each.

Done: `jarvis verify --env <env>` passes.

## Rotate the restic password

Core repositories only: not `ns-app-*`, an `app-` namespace's PVCs, or the drill's. `kubectl` and `sops` run on the controller, `restic` and `find` as root on the backup node; copy the password files between them, mode `0600`.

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

2. Seal it with the env's working key, then commit and push:

   ```bash
   python3 -c 'import json, pathlib, sys; pathlib.Path(sys.argv[2]).write_text(json.dumps(pathlib.Path(sys.argv[1]).read_text()))' new-password new-password.json
   SOPS_AGE_KEY_FILE=<age_key_file> sops set --value-file envs/<env>/secrets/backups-restic.sops.yaml '["stringData"]["RESTIC_PASSWORD"]' new-password.json
   ```

3. Check that `backups-restic` and every core `restic-<pvc>` Secret hold it, by hash:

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

   A hash still old: `kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml annotate pvc -n <namespace> <name> restic-password-generation=<token> --overwrite` on each enrolled PVC (`<token>` any new value), and check again.

4. Prove it: run `kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml -n platform-backups create job --from=cronjob/etcd-snapshots restic-password-rotation` to completion, and wait for one ReplicationSource's `status.lastSyncTime` to pass the hash check.

5. List core's repositories again and open each with the new password (`RESTIC_PASSWORD_FILE=new-password restic -r <repo> cat config`); where one fails, add the key there. Then `restic key remove <old-id>` on each repository step 1 listed, and delete the password files.
