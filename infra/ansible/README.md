# Ansible

The playbooks behind `jarvis site`, `jarvis node prep` and `jarvis node update`, run once the env schema passes, with the env's resolved `cluster-vars.yaml` as one extra-vars file. The inventory is the env's hosts file, then `infra/inventory/roles`, which makes each `node_roles` entry a group.

## site.yml

1. The opening play (tag `always`) checks every host before any change: one control-plane host, amd64, no foreign or unmarked k3s, and on a new cluster core's `core/flux/flux-instance.yaml` and the env's `flux/sync.yaml`.
2. `base-os` on every host.
3. The k3s server on `control_plane`, then each other host as an agent, one at a time; then the role labels and the dedicated taint.
4. `kubeconfig` and `flux-operator` on `control_plane`. A new cluster's Flux Operator chart is installed from the controller's Helm, by the digest core pins.

A run that touches k3s (`--tags k3s`, untagged, `--check`, a new node) decrypts `secrets/k3s-token.sops.yaml`, so it needs the age key; `--tags labels` doesn't. The k3s role creates `local_path_data`, `backup_path` and `backup_path/etcd-snapshots` at mode `0700`, with a `RequiresMountsFor=` drop-in on its unit, and restarts k3s only when it was running and its config, binary or unit changed. A server whose token differs from the sealed one stops before its config changes.

## Tags

`jarvis site --tags <tag>`; the opening play still checks every host, so a node that is down needs `--limit`.

| Tag | Runs |
| --- | --- |
| `base-os` | Packages, journald, chrony, apt policy, timezone |
| `k3s` | k3s server, agents, role labels, the dedicated taint |
| `labels` | Only the role labels and the taint |
| `flux-operator` | The kubeconfig, then the Flux Operator, `sops-age` (the working key alone), the deploy key, and FluxInstance and `sync.yaml` (once); the deploy key's `known_hosts` every run |
| `kubeconfig` | `~/.kube/jarvis-<env>.yaml` (mode `0600`) |
| `time`, `apt-policy`, `journald` | Those parts of `base-os` |
| `feature-hosts` | Each feature's `host.yml`, run on every host and told `feature_listed`, so switching the feature off undoes it |
| `resolved` | The same play, for App DNS's resolved stub on edge hosts |

In a role: a `#` comment in a host template reaches the node, so rewording it restarts the service (explain in a Jinja `{# #}` comment); and `jarvis site` prints a failed task's message even under `no_log`, so no assert or `fail` names a variable a `no_log` task sets.

## prep.yml

`jarvis node prep` records the node's host keys and Ansible user, asking first, and gives the login user your public key. Then `prep.yml` runs as that user: `python3`, the hostname, the Ansible user with your key and passwordless sudo, and a warning when DHCP set the address. prep can turn off password login, and shows `git diff` without committing.

## update.yml

`jarvis node update` takes one node at a time, agents first, stopping at a failure: the release's pending updates (`apt upgrade: safe`); where a reboot is pending, a drain (with more than one node; held past `update_drain_timeout`, it warns and goes on), the reboot, a wait for `Ready` and an uncordon; where none is, a k3s restart if a certificate is due for renewal; then `jarvis verify` every 15 s, up to `update_verify_timeout`, until it prints no new `FAIL`. Last, it copies the kubeconfig again.

## Recovery

- **Flux rollback:** revert the commit; the root Kustomization applies even when a Kustomization's identity is broken. If the FluxInstance or sources are broken, `kubectl apply -f` core's `core/flux/flux-instance.yaml` and the env's `flux/sync.yaml` with `~/.kube/jarvis-<env>.yaml`.
- **An unusable Flux Operator Deployment:** delete it and run `jarvis site --env <env> --tags flux-operator`.
