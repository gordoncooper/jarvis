# Secrets

How an env's secrets are made, kept, rotated and recovered. Commands run from the instance repository; `<env>` is the env.

## The files

`jarvis init` and `jarvis env add` mint a new env's secrets into `envs/<env>/secrets/`; `jarvis secrets mint --env <env>` mints any that are missing. Commit them and `ca.crt`, never a private key.

| File | What | When it is missing |
| --- | --- | --- |
| `k3s-token` | `server_token` and `agent_token`, which `jarvis node apply` reads | Refused once any other file exists: the cluster has a token, which the owner seals ([Rebuild a dead node](backups.md#rebuild-a-dead-node)). Keep it as long as any etcd snapshot it encrypts. |
| `cert-manager-ca` | The internal CA, constrained to `dns_suffix`; its public root is `envs/<env>/ca.crt` | Refused while `ca.crt` exists: [Rotate the CA](#rotate-the-ca) |
| `backups-restic` | Core's restic password and rest-server login | Refused once git records it; `--new-restic-password` mints one that opens no existing repository |
| `flux-deploy-key` | The read-only deploy key of an `ssh://` repository | `jarvis secrets rotate deploy-key`, also when its printed half is lost |
| A feature's own | What its contract's Expects names, sealed with `jarvis secrets encrypt` or minted (an app's backup credential, under `app-<name>/`) | Its contract; an app's credential: [replace it](add-a-hosted-app.md#replace-its-backup-credential) |
| An app's own | A Secret its pods read, sealed under `app-<name>/` for namespace `app-<name>` ([its credentials](add-a-hosted-app.md#its-credentials)); its wiring applies it | Its pods start as they choose (`optional:`); [rotate it](add-a-hosted-app.md#its-credentials) |

`jarvis validate` warns of a sealed file nothing reads.

## Age-key custody

Each env's secrets are sealed to two age keys of its own (its rule in `.sops.yaml`): the **working key** on the controller, at the env's `age_key_file`, and the **recovery key**, offline only. Either opens every secret of the env, and no other env's. `jarvis init` and `jarvis env add` print the recovery key's private half once and keep no copy: store it on paper or in a password manager entry you don't use day to day. Or make it where you will keep it (`age-keygen -pq=false`) and pass its public half, `--recovery-recipient <age1…>`: no private key is printed then. `jarvis doctor` warns while an env has only one key; `jarvis secrets mint --add-recovery-key` adds one. To replace one, say after a missed print: delete its public key, the second on the env's rule, run `jarvis secrets mint --add-recovery-key`, then commit and push.

Prove a copy of either key (the recovery key yearly), its `AGE-SECRET-KEY` line in a temporary file of mode `0600`; it prints `PASS`, or `FAIL` and why:

```bash
jarvis secrets check-key --env <env> --key-file <path-to-that-copy>
```

### Keep-safe list

Keep these where a lost controller can't take them:

1. Each env's recovery key's private half.
2. With the [off-host copy](../core/feature/offsite-backup-copy/CONTRACT.md): the target's login and its restic password (`backups-offsite`).

## Changing recipients and rotating keys

| Command | What it does |
| --- | --- |
| `jarvis secrets mint --update-recipients` | Re-encrypts every file whose recipients are not the rule's, after a hand edit of the rule |
| `jarvis secrets rotate age` | A new working key first in the key file and in the rule (the recovery key kept), every file re-encrypted |
| `jarvis secrets rotate deploy-key` | A new read-only deploy key in place of the old; prints its public half |

After `rotate age`:

1. Commit and push.
2. `kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml -n flux-system delete secret sops-age && jarvis node apply --env <env> --tags flux-operator`, which makes it again from the new working key. Flux decrypts nothing between steps 1 and 2.
3. Once Flux is Ready, delete every other key's lines from the key file.

After `rotate deploy-key`: add the printed key to the forge (read-only), commit and push, then `kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml -n flux-system delete secret flux-deploy-key && jarvis node apply --env <env> --tags flux-operator`. Once Flux reads the repository, remove the old key from the forge.

Before the cluster's first `jarvis up`, that command takes the place of either rotation's `kubectl` and `jarvis node apply` step.

The restic password: [backups.md](backups.md#rotate-the-restic-password). The k3s server token: `k3s token rotate` on the server, then seal the new one with `--force` as [Rebuild a dead node](backups.md#rebuild-a-dead-node) says, commit, and run `jarvis node apply --env <env>` at once. Restoring an older snapshot needs the old token, which git history keeps.

## Rotate the CA

cert-manager does not reissue a leaf when its CA changes.

1. Delete `envs/<env>/secrets/cert-manager-ca.sops.yaml` and `envs/<env>/ca.crt`, then run `jarvis secrets mint --env <env>`.
2. Commit both and push. Wait until Secret `platform-cert-manager/cert-manager-ca`'s `tls.crt` matches `ca.crt`.
3. Delete each certificate Secret in `platform-gateway` (`wildcard-tls`, and one per door a listed feature adds): `kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml -n platform-gateway delete secret <name>`.
4. `jarvis verify --env <env>`, whose HTTPS check reads the new `ca.crt`, passes. Trust the new root on every client, and remove the old one.

## Recovery

1. **The working key is lost, the recovery key is not:** put the recovery key at `age_key_file` (mode `0600`), run `jarvis secrets rotate age`, then the steps after it above.
2. **A copy survives**, including Secret `flux-system/sops-age` key `age.agekey`: put it back at `age_key_file`, mode `0600`, and prove it with `jarvis secrets check-key`. Don't delete sealed files or run `jarvis secrets mint`.
3. **The cluster is up and every key is gone:** make a new key with the pinned core's `age-keygen -pq=false -o <file>`, put its public key on the env's rule in place of the lost ones, and reseal each live Secret from a mode `0600` manifest you hold: `jarvis secrets encrypt --env <env> [--folder <folder>] --name <name> --force <file>`, as each file sits under `secrets/`. Prove the key with `jarvis secrets check-key`, then replace `flux-system/sops-age`. Don't run `jarvis secrets mint`.
4. **The cluster is gone too:** `jarvis secrets mint` mints new values; rotate restic and the CA before treating them as live.
5. **`jarvis node apply` warns of a `sops-age` that holds another key too:** the recovery key has been in etcd and its snapshots. Make the Secret again (step 2 after `rotate age`, above), then [replace the recovery key](#age-key-custody).
