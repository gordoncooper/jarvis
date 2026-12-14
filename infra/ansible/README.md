# Ansible (node bootstrap)

`jarvis site --env <env>` runs `site.yml` from the instance repository once the env schema passes. Its settings are the env's `cluster-vars.yaml` as validation resolves it, passed as one extra-vars file; its inventory is the env's hosts file, then core's `infra/inventory/roles`, which makes each `node_roles` entry a group.

1. The opening play (tag `always`) checks every host before any change: one control-plane host, amd64, no foreign or unmarked k3s, each declared data disk, and on a new cluster core's `core/flux/flux-instance.yaml` and the env's `flux/sync.yaml`. It warns and goes on for an age key file not mode `0600` and yours, an Ubuntu release outside `ubuntu_releases`, a `gpu` host with no NVIDIA device, and a running cluster's missing Flux file.
2. `base-os` on every host.
3. The k3s server on `control_plane`, then each other host as an agent, one at a time; node role labels and the dedicated taint.
4. `kubeconfig` and `flux-operator` on `control_plane`. A new cluster's Flux Operator chart is installed from the controller's Helm, by the digest core pins.

Before a run, every inventory hostname resolves on the controller and every node, `ssh_user` has key login and passwordless sudo, and `known_hosts` is seeded: `jarvis node prep` does that. A run that touches k3s (`--tags k3s`, untagged, `--check`, a new node) decrypts `secrets/k3s-token.sops.yaml`, so it needs the age key file (`age_key_file`, or `SOPS_AGE_KEY_FILE`); `--tags labels` doesn't.

## Prepare a node

```bash
jarvis node prep <hostname> --env <env> --login-user <user>
```

The hostname must be an inventory key that resolves on the controller. A recorded Ansible user is kept, and a different one refused. prep asks before recording a node's host keys, replacing one, or renaming the host, and gives the login user your public key (asking its password once). Then `prep.yml` runs as that user: `python3`, the hostname, the Ansible user with your key and passwordless sudo, and the node's address, with a warning when DHCP set it, since k3s breaks when it changes. prep checks key login, can turn off password login, warns on an unsynced clock, and shows `git diff` without committing.

## Operator tags

Run one with `jarvis site --env <env> --tags <tag>`. The opening play checks every host, so a narrow run while a node is down needs `--limit` with the control plane or the target hosts.

| Tag | Runs |
| --- | --- |
| `base-os` | Packages, journald, chrony, apt policy, timezone |
| `node-disk` | Checks a declared data disk; never partitions, formats, wipes or mounts |
| `k3s` | k3s server, agents, node role labels, the dedicated taint |
| `labels` | Only the node role labels and the taint; reads no sealed token |
| `flux-operator` | The kubeconfig, then the Flux Operator, `sops-age` (the working key alone), the deploy key, FluxInstance and `sync.yaml` (once); the deploy key's `known_hosts` every run |
| `kubeconfig` | `~/.kube/jarvis-<env>.yaml` (mode `0600`); `~/.kube/config` is never touched |
| `time` | Chrony and timezone |
| `apt-policy` | Apt refresh, upgrade timers, security-only unattended-upgrades |
| `journald` | journald drop-in and restart |
| `feature-hosts` | Each feature's host step, told whether the env lists it |
| `resolved` | The same play: App DNS's resolved stub change on edge hosts |

**node-disk** (hosts with `data_disk: true`): `/var/lib/jarvis` must be its own mounted filesystem, and an empty one is refused once k3s has state. `local_path_data` and `backup_path` each sit in a folder under it; anything else at its top level gets a `WARN`.

**k3s** creates `local_path_data`, `backup_path` and `backup_path/etcd-snapshots` at mode `0700`, with a `RequiresMountsFor=` drop-in on its unit. It restarts k3s only when it was running and its config, binary or unit changed. A server whose token differs from the sealed one stops before its config changes.

**Feature host steps:** a feature that changes hosts keeps its tasks in its folder's `host.yml`, which `jarvis site` runs on every host with `feature_listed`, so switching the feature off undoes them. App DNS's turns edge hosts' resolved stub listener off; [its contract](../../core/feature/app-dns/CONTRACT.md) gives the order to switch it on and off.

In a role: a `#` comment in a host template reaches the node, so rewording it restarts the service (explain in a Jinja `{# #}` comment); and `jarvis site` prints a failed task's message even under `no_log`, so no assert or `fail` sets `no_log` or names a variable a `no_log` task sets.

## Patching and reboots

Nodes install security updates on their own, remove nothing but unused kernels, and never reboot on their own; `jarvis site` prints `REBOOT PENDING on <host>` where one is due. Monthly, `jarvis node update --env <env>` (`update.yml`) takes one node at a time, agents first, stopping at the first failure:

1. the release's pending updates (`apt upgrade: safe`; nothing is removed);
2. where a reboot is pending, a drain (with more than one node; one that a PodDisruptionBudget or a terminating pod holds up to `update_drain_timeout` warns, naming each budget that allows no disruption, and goes on), the reboot, a wait for the node to be `Ready`, and an uncordon; where none is, a k3s restart if `k3s certificate check` shows a certificate due for renewal;
3. `jarvis verify` every 15 s, up to `update_verify_timeout`, until it prints no `FAIL` it didn't print before the first node; an old `FAIL` only warns.

A node that is also the controller can't wait for its own reboot. Alone, it reboots a minute after the run, and you run `jarvis verify` once it's back; among other nodes, it gets its updates but no drain or reboot, with a `WARN`: reboot it after the run, or update from a machine that isn't a node. The run then copies `~/.kube/jarvis-<env>.yaml` again, with any certificate k3s renewed; `jarvis verify` warns when it has under 30 days left. `--check` lists each node's pending updates and reboot, and changes nothing. A single control plane's reboot is an API outage.

## Recovery

- **node-disk refuses an empty data path after k3s has run:** restore the data onto the mount, or wipe the node and prepare the disk again ([deploy.md](../../docs/deploy.md#prepare-a-data-disk)).
- **The node's address changed** (etcd member URL mismatch): `systemctl stop k3s`, `/usr/local/bin/k3s server --cluster-reset` once, `systemctl start k3s`.
- **Flux rollback:** revert the commit; the root Kustomization runs as kustomize-controller itself, so it applies even when a Kustomization's identity is broken. If the FluxInstance, sources or operator are broken, `kubectl apply -f` core's `core/flux/flux-instance.yaml` and the env's `flux/sync.yaml` (and `core/flux/identities.yaml` if the accounts are gone) with `KUBECONFIG=~/.kube/jarvis-<env>.yaml`. An unusable operator Deployment: delete it and run `jarvis site --env <env> --tags flux-operator`.
- **Age keys:** [secrets.md](../../docs/secrets.md#recovery).
- **Flux stuck fetching git with a working network:** check `timedatectl`; set `chrony_nts: false` for a LAN time source without NTS.
- **A rebuilt backup host:** [backups.md](../../docs/backups.md#rebuild-a-dead-node).
