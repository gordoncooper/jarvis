# Ansible

The playbooks behind `jarvis site`, `jarvis node prep` and `jarvis node update`, run once the env schema passes, with the env's resolved `cluster-vars.yaml` as one extra-vars file. The inventory is the env's hosts file, then `infra/inventory/roles`, which makes each `node_roles` entry a group.

## site.yml

1. The opening play (tag `always`) checks every host before any change: one control-plane host, amd64, no foreign or unmarked k3s, and on a new cluster core's `core/flux/flux-instance.yaml` and the env's `flux/sync.yaml`.
2. `base-os` on every host, and a warning where chrony reaches no time source.
3. The k3s server on `control_plane`, then each other host as an agent, one at a time; then the role labels and the dedicated taint.
4. `kubeconfig` and `flux-operator` on `control_plane`. A new cluster's Flux Operator chart is rendered by the controller's Helm, by the digest core pins, and applied as Flux applies it.

A run that touches k3s (`--tags k3s`, untagged, `--check`, a new node) decrypts `secrets/k3s-token.sops.yaml`, so it needs the age key; `--tags labels` doesn't. The k3s role creates `local_path_data`, `backup_path` and `backup_path/etcd-snapshots` at mode `0700`, with a `RequiresMountsFor=` drop-in on its unit, and restarts k3s only when it was running and its config, binary or unit changed. Where it installs another release and k3s's AppArmor profile is already loaded, it marks the node for a reboot, since containerd keeps the loaded one. A server whose token differs from the sealed one stops before its config changes.

## Tags

`jarvis site --tags <tag>`; the opening play still checks every host, so a node that is down needs `--limit`.

| Tag | Runs |
| --- | --- |
| `base-os` | Packages, chrony, the time zone, and a warning where a reboot is due |
| `k3s` | k3s server, agents, role labels, the dedicated taint |
| `labels` | Only the role labels and the taint |
| `flux-operator` | The Flux Operator, `sops-age` (the working key alone), the deploy key, and FluxInstance and `sync.yaml` (once); the deploy key's `known_hosts` every run |
| `kubeconfig` | `~/.kube/jarvis-<env>.yaml` (mode `0600`), its context named after the env |
| `time` | chrony and the time zone alone |
| `feature-hosts` | Each feature's `host.yml`, run on every host and told `feature_listed`, so switching the feature off undoes it ([features](../../core/feature/CONTRACT.md)) |
| `resolved` | The same play, for App DNS's resolved stub on edge hosts |

In a role: a `#` comment in a host template reaches the node, so rewording it restarts the service (explain in a Jinja `{# #}` comment); and `jarvis site` prints a failed task's message even under `no_log`, so no assert or `fail` names a variable a `no_log` task sets.

## prep.yml

`jarvis node prep` records the node's host keys and Ansible user, asking first, and gives the login user your public key. Then `prep.yml` runs as that user: `python3`, the hostname, the Ansible user with your key and passwordless sudo, and a warning when DHCP set the address. prep can turn off password login, and shows `git diff` without committing.

## Patching and reboots

`update.yml`: `jarvis node update` takes one node at a time, agents first, stopping at a failure: the release's pending updates (`apt upgrade: safe`); where a reboot is pending or `k3s certificate check` shows a certificate due: a drain (with more than one node; held past `update_drain_timeout`, it warns and goes on), the reboot or a k3s restart, a wait for `Ready` and an uncordon; after either, `jarvis verify` every 15 s, up to `update_verify_timeout`, until it prints no new `FAIL`. Last, it copies the kubeconfig again.

## Recovery

A broken cluster's runbooks are the operator's: [backups.md](../../docs/backups.md).
