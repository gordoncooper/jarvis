# Secrets

How an env's secrets are made, kept and recovered. `jarvis init` and `jarvis env add` mint a new env's secrets; `jarvis secrets` mints any that are missing later.

## Bootstrap

```bash
jarvis secrets --env <env>
```

Encryption uses the public recipients in `.sops.yaml`. Decryption (only to restore a missing `ca.crt`) uses the private key at `SOPS_AGE_KEY_FILE`, else the env's `age_key_file`. It creates missing files only; a second run changes nothing. `SOPS_AGE_KEY_FILE` holds for every env, so unset it before you work on another. Commit the `*.sops.yaml` files and `ca.crt`, never the private key.

| File | What | When it is missing |
| --- | --- | --- |
| `k3s-token` | `server_token`, `agent_token`; read by `site.yml`, not applied | Refused once any other file exists: the cluster already has a token, which the owner seals ([backups.md](backups.md#rebuild-a-dead-node)). Keep it as long as any etcd snapshot it encrypts. |
| `cert-manager-ca` | The internal CA, constrained to `dns_suffix`; public root `envs/<env>/ca.crt` | Refused while `ca.crt` exists; delete both only to rotate ([Rotate the CA](#rotate-the-ca)) |
| `backups-restic` | Core's restic password and rest-server login | Refused once git records it; `--new-restic-password` mints a new one, which opens no existing repository ([backups.md](backups.md#rotate-the-restic-password)) |
| `app-<name>/backups-restic-app-<name>` | A hosted app's own password and `ns-app-<name>` login, minted by `jarvis secrets --env <env>` while the app's backups are on and it keeps a `backup: true` volume | Refused once git records it ([backups.md](backups.md#app-credentials)) |
| `flux-deploy-key` | The read-only deploy key of an `ssh://` root | `jarvis secrets --rotate deploy-key` |
| `backups-offsite` | The off-host target, sealed by the owner with `jarvis encrypt` | ([backups.md](backups.md#off-host-copy)) |
| `alerts-notify` | The alerts target's webhook URL, sealed by the owner with `jarvis encrypt` | ([deploy.md](deploy.md#alerts)) |

Every sealed file needs a reader; one nothing reads fails `jarvis validate`.

## Age-key custody

Every env's secrets are encrypted to two recipients of its own (its rule in `.sops.yaml`): the **working key** on the controller at `age_key_file`, and the **recovery key**, offline only. Each env in a repository is independent: no env's key opens another env's secrets, so a controller holds only the keys of the envs it runs. `jarvis init` and `jarvis env add` print the new env's recovery key's private half once and keep no copy; store it on paper or in a password manager entry you do not use day to day. Either key opens every secret of its env. `jarvis env add` makes the env's working key at `~/.config/sops/age/<env>.txt` unless `--age-key-file` names another, and takes `--recovery-recipient` as `init` does; it refuses a key another env holds. `jarvis validate` fails a sealed file that does not open for exactly those recipients, and `jarvis doctor` warns while an env has only one; `jarvis secrets --add-recovery-key` adds it (prints it once, re-encrypts everything; commit and push).

Prove each copy as the owner, never as a coding-agent user:

```bash
jarvis age-key-check --env <env> --key-file <path-to-that-copy>
```

It test-decrypts one secret and prints `PASS`, or `FAIL` and why: the file is missing, not yours, not mode `0600`, the env has no secret to open, or the key does not open it. It prints nothing of the secret, nor sops's own words.

### Keep-safe list

Keep these where a lost controller cannot take them:

1. Each env's recovery key's private half.
2. With the off-host copy: the target's login and its restic password (`backups-offsite`).

The working key and the deploy key are not on the list: each can be replaced (below). Add a line only when something new cannot be brought back from a key in git.

## Changing recipients and rotating keys

Each needs a key that opens the env's files, changes only the instance repository, and prints no secret value except the recovery key, once.

| Command | What it does |
| --- | --- |
| `jarvis secrets --update-recipients` | Re-encrypts every file whose recipients are not the rule's, after a hand edit of the rule |
| `jarvis secrets --add-recovery-key` | Adds the recovery key to a one-recipient env |
| `jarvis secrets --rotate age` | New working key first in the key file and in the rule (recovery key kept), every file re-encrypted |
| `jarvis secrets --rotate deploy-key` | New read-only deploy key in place of the old; prints its public half |

After `--rotate age`:

1. Commit and push.
2. `kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml -n flux-system delete secret sops-age && jarvis site --tags flux-operator`, which makes it again with the new working key alone. Flux decrypts nothing between steps 1 and 2.
3. Once Flux is Ready, delete every other key's lines from the key file.

After `--rotate deploy-key`: add the printed key to the forge (read-only), commit and push, then `kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml -n flux-system delete secret flux-deploy-key && jarvis site --tags flux-operator`. Once Flux reads the repository, remove the old key from the forge.

The restic passwords, the CA and the k3s tokens live in running systems too, so no command rotates them: [backups.md](backups.md#rotate-the-restic-password) and [Rotate the CA](#rotate-the-ca). The k3s server token is the datastore passphrase and does not change.

## Rotate the CA

`jarvis secrets` never writes over an existing `ca.crt`, and cert-manager does not reissue a leaf when its CA changes.

1. Delete `envs/<env>/secrets/cert-manager-ca.sops.yaml` and `envs/<env>/ca.crt`, then run `jarvis secrets --env <env>`.
2. Commit both and push. Wait until Secret `platform-cert-manager/cert-manager-ca`'s `tls.crt` matches `ca.crt`.
3. `KUBECONFIG=~/.kube/jarvis-<env>.yaml kubectl delete secret -n platform-gateway wildcard-tls` (and `wildcard-apps-tls`), so cert-manager issues new leaves.
4. Check: `openssl s_client -connect <svc>.<dns_suffix>:443 -servername <svc>.<dns_suffix> -CAfile envs/<env>/ca.crt -verify_return_error </dev/null >/dev/null` exits 0.
5. Record `openssl x509 -noout -fingerprint -sha256 -in envs/<env>/ca.crt` in the env's README, trust the new root on every client, and remove the old one.

## Recovery

1. **The working key is lost, the recovery key is not:** put the recovery key at `age_key_file` (mode `0600`), run `jarvis secrets --rotate age`, then the steps after it above; the last one takes the recovery key off the controller again.
2. **A copy survives**, including Secret `flux-system/sops-age` key `age.agekey`: put it back at `age_key_file`, mode `0600`, and prove it with `jarvis age-key-check`. Do not delete sealed files or run `jarvis secrets`.
3. **The cluster is up and every key is gone:** make a new age key (`age-keygen -pq=false -o <file>`, core's X25519 kind), put its public key on the env's rule in place of the lost keys, and reseal each live Secret from a mode `0600` manifest the owner holds, from the instance repository:
   - `secrets/<name>.sops.yaml`: `jarvis encrypt --env <env> --name <name> --force <file>`.
   - `secrets/app-<name>/backups-restic-app-<name>.sops.yaml`: `jarvis encrypt --env <env> --folder app-<name> --name backups-restic-app-<name> --force <file>`.

   A replaced file's Secret keeps its namespace (an app credential's is `platform-backups`); for a missing file the manifest gives it, so an app credential's names `metadata.namespace: platform-backups`. Never print a value. Prove the new key with `jarvis age-key-check` before replacing `flux-system/sops-age`. Do not run `jarvis secrets`.
4. **The cluster is gone too:** `jarvis secrets` mints new values; rotate restic and the CA before treating them as live.
5. **`jarvis site` warns of a `sops-age` that holds another key too:** step 1, run with an older core, put the recovery key in the cluster beside the working key, so it is in etcd and every snapshot since. Make the Secret again from the working key: `kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml -n flux-system delete secret sops-age && jarvis site --tags flux-operator`. Then replace the recovery key: take its public key off the env's rule in `.sops.yaml`, run `jarvis secrets --update-recipients`, then `jarvis secrets --add-recovery-key`, and commit and push.

`jarvis node prep` only checks that the key at `age_key_file` is one of the env's recipients; one that is not changes nothing and points here.
