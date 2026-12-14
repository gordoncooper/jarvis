# Ansible (node bootstrap)

`jarvis site --env <env>` runs `site.yml` from the instance repository, after the env schema passes. Settings come from the env's `cluster-vars.yaml` as validation resolves it (the schema's defaults, the age key's path and the env's `.sops.yaml` recipients), passed once as one extra-vars file (`-e @…`); the inventory is the env's hosts file, then core's `infra/inventory/roles`, which turns each `node_roles` entry into a group.

1. The opening play (tag `always`) checks every host before any change: one control-plane host, amd64, no foreign or unmarked k3s, each declared data disk, and on a new cluster core's `core/flux/flux-instance.yaml` and the env's `flux/sync.yaml`. It warns, and goes on, of an age key file not mode `0600` and yours, a release outside `ubuntu_releases` (what CI proves), a `gpu` host with no NVIDIA device, and a running cluster's missing Flux file.
2. `base-os` on every host.
3. The k3s server on `control_plane`, then every other host as an agent, one at a time. Node role labels and the dedicated taint.
4. `kubeconfig` and `flux-operator` on `control_plane`. A new cluster's Flux Operator chart is installed from the controller, with its own Helm (`mise.toml`), by the digest core pins.

Before a run, every inventory hostname resolves on the controller and every node, `ssh_user` has key login and passwordless sudo, and `known_hosts` is seeded; `jarvis node prep` gets a node there. Any run that touches k3s (`--tags k3s`, untagged, `--check`, adding a node) decrypts `secrets/k3s-token.sops.yaml` on the controller, so it needs the age key file (`age_key_file`, or `SOPS_AGE_KEY_FILE`; mode `0600` and yours, or it warns). `--tags labels` needs none.

## Prepare a node

```bash
jarvis node prep <hostname> --env <env> --login-user <user>
```

The host name must be an inventory key and resolve on the controller. It settles the Ansible user first (a recorded one is kept; a different one is refused) and checks the env's age key. It asks before recording a node's first host keys, keeps recorded ones the node still offers, and asks before replacing one it no longer offers. `ssh-copy-id` gives the login user your public key, and asks for its password while key login doesn't work yet. It asks before renaming the host. Then `prep.yml` runs as the login user, with `BECOME password:` asked only when it needs one: `python3` if missing, the hostname, the Ansible user with your key and passwordless sudo, and the node's address, with a warning when it came from DHCP: keep it stable, since k3s breaks when it changes. prep then checks key login, can turn off password login, warns on an unsynced clock, shows `git diff` and commits nothing.

## Operator tags

| Tag | Purpose | Example |
| --- | --- | --- |
| `base-os` | Packages, journald, chrony, apt policy, timezone | `jarvis site --env <env> --tags base-os` |
| `node-disk` | Check a declared data disk. Never partitions, formats, wipes or mounts | `jarvis site --env <env> --tags node-disk` |
| `k3s` | k3s server, agents, node role labels, the dedicated taint | `jarvis site --env <env> --tags k3s` |
| `labels` | Only the node role labels and the taint; reads no sealed token | `jarvis site --env <env> --tags labels` |
| `flux-operator` | The kubeconfig, then Flux Operator, `sops-age` (the working key alone), the deploy key, FluxInstance and `sync.yaml` (once); the deploy key's `known_hosts` on every run | `jarvis site --env <env> --tags flux-operator` |
| `kubeconfig` | Write `~/.kube/jarvis-<jarvis_env>.yaml` (mode `0600`) for the runner; `~/.kube/config` is never touched | `jarvis site --env <env> --tags kubeconfig` |
| `time` | Chrony and timezone (after `base-os`) | `jarvis site --env <env> --tags time` |
| `apt-policy` | Apt refresh, upgrade timers, security-only unattended-upgrades | `jarvis site --env <env> --tags apt-policy` |
| `journald` | journald drop-in and restart | `jarvis site --env <env> --tags journald` |
| `feature-hosts` | Each feature's host step (`core/feature/<name>/host.yml`), told whether the env lists it | `jarvis site --env <env> --tags feature-hosts` |
| `resolved` | The same play: App DNS's, edge hosts off the resolved stub while it is listed, back on once it is off | `jarvis site --env <env> --tags resolved` |

The opening play checks every host, so a narrow run while a node is down needs `--limit` with the control plane or the target hosts.

**node-disk** (only on `data_disk: true` hosts): `/var/lib/jarvis` is a mount of its own filesystem. An empty mount is refused once k3s has state, since data would be missing. `local_path_data` and `backup_path` belong each in a folder under the mount, not the mount itself, and the mount's top-level entries are only their first directories (and `lost+found`): it warns of anything else, and goes on (the mount is `node_disk_mount` in the role's vars, the one place it is set).

**k3s** creates `local_path_data`, `backup_path` and `backup_path/etcd-snapshots` at mode `0700` on every host, with a `RequiresMountsFor=` drop-in on its unit. It restarts k3s only when it was already running and its config, binary or unit changed. The server gets `token` and `agent-token` from the sealed file, agents the agent token only. A server whose token differs from the sealed one stops before its config changes, printing neither value.

**Feature host steps:** a feature that changes hosts keeps its tasks in its folder's `host.yml`. `jarvis site` includes each on every host with `feature_listed`, so a change undoes itself on a host that ran it once the feature is off. App DNS's turns edge hosts' stub listener off (`DNSStubListener=no`, `/etc/resolv.conf` → `/run/systemd/resolve/resolv.conf`); its contract gives the order to switch it on and off ([CONTRACT.md](../../core/feature/app-dns/CONTRACT.md)).

A `#` comment in a host template reaches the node, so rewording it restarts the service; explain in a Jinja `{# #}` comment.

`no_log` hides a task's result, but `jarvis site` still prints a failed task's message. So no assert or `fail` sets `no_log`, and none names a variable a `no_log` task sets.

## Patching and reboots

Nodes install updates from their distro's `-security` origin only, remove nothing but unused kernels, and never reboot on their own. Each `jarvis site` run prints `REBOOT PENDING on <host>` for a host with `/var/run/reboot-required`. Monthly, `jarvis node update --env <env>` (`update.yml`), one node at a time, the agents and then each control-plane host, stopping at the first failure:

1. the release's pending updates (`apt upgrade: safe`, from its security and updates pockets; nothing is removed);
2. where a reboot is pending, a drain (with more than one node; after about half of `update_drain_timeout` of a PodDisruptionBudget's refusals, or all of it with a pod still terminating, it warns, naming each budget that allows no disruption, and goes on), the reboot, a wait for the node to be `Ready` from its new boot on whatever k3s release it runs, and an uncordon; where none is, a k3s restart if `k3s certificate check` shows a certificate inside k3s's renewal window, which renews it (the boot is the same, so step 3 judges the node);
3. `jarvis verify` until it prints no `FAIL` line it didn't print before the first node, asked again every 15 s up to `update_verify_timeout` / 15 times, before the next node. A `FAIL` that reads as it did before gets a `WARN`, and the run goes on.

A node that is also the controller (`/proc/sys/kernel/random/boot_id` the same on both) can't wait for its own reboot: on a single node it reboots a minute after the run, which ends there, and you run `jarvis verify` once it is back. Among other nodes its reboot would end the run while they wait, so it warns and leaves that node, its updates installed, neither drained nor rebooted, and goes on with the others: reboot it after the run, or run the update from a machine that isn't a node. Then it copies `~/.kube/jarvis-<env>.yaml` again, so it carries any certificate k3s renewed; `jarvis verify` warns once that file's certificate has under 30 days left. `--check` lists each node's pending updates and whether it needs a reboot, and changes nothing. The single control plane's reboot is an API outage.

## Recovery

- **node-disk refuses an empty data path after k3s has run:** restore the data onto the mount, or wipe the node and prepare the disk again ([deploy.md](../../docs/deploy.md#prepare-a-data-disk)).
- **The node's address changed** (etcd member URL mismatch): `systemctl stop k3s`, `/usr/local/bin/k3s server --cluster-reset` once, `systemctl start k3s`.
- **Flux rollback:** revert the commit; the root Kustomization runs as kustomize-controller itself, so it applies even when a Kustomization's identity is broken. If the FluxInstance, sources or operator are broken: `kubectl apply -f` core's `core/flux/flux-instance.yaml` and the env's `flux/sync.yaml` (and `core/flux/identities.yaml` if the accounts are gone) with `KUBECONFIG=~/.kube/jarvis-<env>.yaml`. An unusable operator Deployment: delete it and `jarvis site --env <env> --tags flux-operator`.
- **Age keys:** [secrets.md](../../docs/secrets.md#recovery).
- **Flux stuck fetching git with a working network:** check `timedatectl`. Set `chrony_nts: false` for a LAN time source without NTS.
- **Rebuild hold:** `site.yml` creates `kube-system/backup-rebuild-hold` on a new cluster whose backup host holds repositories ([backups.md](../../docs/backups.md#rebuild-a-dead-node)).
