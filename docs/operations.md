# Operations

What keeps an env current once it runs. Bringing one up is [deploy.md](deploy.md); restoring and rebuilding are [backups.md](backups.md) and [secrets.md](secrets.md).

| When | Run | What it keeps current |
| --- | --- | --- |
| A Renovate PR on the instance repository | Read its notes and merge it once green, then on the controller `git pull` and `jarvis up --env <env>` for each env it moved ([releasing.md](releasing.md#move-an-env-to-a-release)) | Core, Flux, charts, images, k3s, the hosts' config, hosted apps |
| An env with its own `k3s_version` | Tick its k3s update in the Dependency Dashboard; Renovate then opens the PR, as above | That env's k3s |
| Monthly | `jarvis node update --env <env>`, then `jarvis drill --env <env>` | OS updates and reboots, k3s's certificates and the controller's kubeconfig; the drill proves a restore |
| Yearly | `jarvis age-key-check --env <env> --key-file <the offline recovery key>` | Proof that the recovery key still opens the env |
| Before the nodes' Ubuntu release leaves standard support (26.04: 2031) | Rebuild each node onto a newer release core supports (below) | The OS release |
| Any time | `jarvis verify --env <env>`, with `--smoke` to use each capability once | Nothing: it says what is wrong, and names the next step |

## Updates

Each env moves on its own PR. Core tests moving one release at a time; skipping releases means applying each skipped release's **Upgrading** in order ([releasing.md](releasing.md#move-an-env-to-a-release)). Kubernetes moves one minor at a time, and `jarvis site` warns of a k3s pin that skips one or goes back.

## Nodes

Nodes install security updates on their own and never reboot on their own. `jarvis node update` installs the rest one node at a time, reboots where needed, restarts k3s to renew a certificate, and waits for `jarvis verify` between nodes ([details](../infra/ansible/README.md#patching-and-reboots)).

### While a node reboots

`jarvis node update` drains a node first and waits for `jarvis verify` after; a reboot by hand does neither.

- **A workers or edge node:** its pods stop, and an app whose volume is on it waits for it, since a volume stays on its node. The other edge nodes go on serving the LAN, if its DNS points at each. If it ran a Flux controller, `verify` can fail `Flux Ready` for a minute or two after it's back.
- **The control plane:** the API is out until it's back, so `kubectl` and the `jarvis` commands that read the cluster fail; running pods go on serving. For about a minute after, `verify` can fail `nodes Ready` and `pod health`, and app hosting refuses new pods and routes in app namespaces, which their controllers retry.

## What ages

- k3s's certificates last a year; k3s renews one when it starts within 120 days of expiry, which `jarvis node update` sees to.
- The controller's kubeconfig, `~/.kube/jarvis-<env>.yaml`, holds a copy of k3s's admin certificate. `jarvis verify` warns once it has under 30 days left; `jarvis node update` copies it again.
- k3s's own CAs and the env's CA (`envs/<env>/ca.crt`) last ten years, and nothing renews them. The env's CA: [Rotate the CA](secrets.md#rotate-the-ca).
- Age keys, the deploy key, restic passwords and k3s tokens don't expire. Their rotations: [secrets.md](secrets.md#changing-recipients-and-rotating-keys).

## A new Ubuntu release

Core supports the releases in `ubuntu_releases` (`infra/ansible/group_vars/all.yml`); `jarvis site` warns of any other. Moving a node to a new release is a rebuild onto it ([Rebuild a dead node](backups.md#rebuild-a-dead-node)), not `do-release-upgrade` under a running k3s. A single node whose backups share its OS disk needs the off-host copy, or a data disk, first: the reinstall takes the local backups with it.

## The controller

Each command runs its env's pinned core from `~/.cache/jarvis/core/<tag>-<commit>`, a few hundred MB each. Nothing prunes it: delete the folder of a release no env on this controller pins. When a release adds a command the installed CLI doesn't know, install that release's CLI ([releasing.md](releasing.md#move-an-env-to-a-release)).
