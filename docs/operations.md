# Operations

What keeps a running env current; `<env>` is its name. Restoring and rebuilding: [backups.md](backups.md) and [secrets.md](secrets.md).

| When | Run | What it keeps current |
| --- | --- | --- |
| A Renovate PR on the instance repository | [Updates](#updates) | Core, Flux, charts, images, k3s, the hosts' config, hosted apps |
| An env with its own `k3s_version` | Tick its k3s update in the Dependency Dashboard; Renovate then opens the PR | That env's k3s |
| Monthly | `jarvis node update --env <env>`, then `jarvis drill --env <env>` | [Nodes](#nodes), and a proven restore |
| Yearly | `jarvis age-key-check --env <env> --key-file <the offline recovery key>` | Proof the recovery key still opens the env |
| Before the nodes' Ubuntu release leaves standard support (26.04: 2031) | Rebuild each node onto a newer release in `ubuntu_releases` ([Rebuild a dead node](backups.md#rebuild-a-dead-node)), never `do-release-upgrade` under a running k3s | The OS release |
| Any time | `jarvis verify --env <env>`, or with `--smoke` | Nothing: it exits 1 on any `FAIL`, and changes nothing but `--smoke`'s own short-lived objects |

## Updates

Each env moves on its own PR, one release at a time.

1. Read the release's **Upgrading** in `CHANGELOG.md`, and do its steps that come before the move.
2. Merge the PR once green. Renovate's core PR sets `core_git_ref` and renders; by hand, set `core_git_ref` to `refs/tags/<tag>` and run `jarvis render`.
3. On the controller, `git pull`, then `jarvis up --env <env>` for each env the merge moved. It applies the hosts' side, asks Flux to apply the new core at once, and verifies. **Upgrading**'s steps on the cluster come after it.

Skipping releases means applying each skipped release's **Upgrading**, oldest first, and k3s one minor at a time. The installed `jarvis` needn't move with the pin, since it hands each command on an env to the release that env pins; only a release that adds a command needs its own CLI installed (the Quickstart's `uv tool install` at the tag).

## Nodes

Nodes install security updates as Ubuntu is set to ([what a node needs](nodes.md#what-a-node-needs)); `jarvis site` prints `REBOOT PENDING on <host>` where a reboot is due. `jarvis node update` installs each node's pending updates one node at a time, drains and reboots where needed, renews k3s's certificates, and waits for `jarvis verify` between nodes; `--check` lists what it would do.

### While a node reboots

A reboot by hand neither drains the node nor waits for `jarvis verify`.

- **A workers or edge node:** its pods stop, and an app whose volume is on it waits for it, since a volume stays on its node. The other edge nodes go on serving the LAN, with one gap: Traefik and App DNS run one replica each, so with the node that holds one down, HTTPS or App DNS stops for the whole env until the node is back, or for about six minutes, when the pod starts elsewhere. `jarvis node update` drains the node first.
- **The control plane:** the API is out until it's back, so `kubectl` and the `jarvis` commands that read the cluster fail; running pods go on serving.

## Start over

To build an env from nothing on the same nodes, or to retire it:

1. As root on each agent, then on the server, get k3s's uninstall script as [Rebuild a dead node](backups.md#rebuild-a-dead-node) does, adding `INSTALL_K3S_EXEC=agent` on an agent, and run it: `/usr/local/bin/k3s-agent-uninstall.sh`, or `k3s-uninstall.sh` on the server.
2. Empty the env's `local_path_data` and `backup_path` on every node, backups and all: with repositories left there, `jarvis site` takes the new cluster for a rebuild and holds its backups until a restore.
3. `jarvis up --env <env>` builds it again. To retire it, stop before this.

## What ages

- k3s's certificates last a year; k3s renews one when it starts within 120 days of expiry, which `jarvis node update` sees to.
- The controller's kubeconfig, `~/.kube/jarvis-<env>.yaml`, holds a copy of k3s's admin certificate. `jarvis verify` warns once it has under 30 days left; `jarvis node update` copies it again.
- k3s's own CAs and the env's CA (`envs/<env>/ca.crt`) last ten years, and nothing renews them: [Rotate the CA](secrets.md#rotate-the-ca).
- Age keys, the deploy key, restic passwords and k3s tokens don't expire: [secrets.md](secrets.md#changing-recipients-and-rotating-keys).
- Each core release an env pins is cached in `~/.cache/jarvis/core/<tag>-<commit>`, a few hundred MB each. Nothing prunes it: delete a release's folder once no env on this controller pins it.
