# Operations

What keeps an env current once it runs. Bringing one up is [deploy.md](deploy.md); restoring and rebuilding are [backups.md](backups.md) and [secrets.md](secrets.md).

| When | Run | What it keeps current |
| --- | --- | --- |
| A Renovate PR on the instance repository | Read its notes, merge it once green. Then, on the controller, `git pull` and `jarvis up --env <env>` for each env it moved ([releasing.md](releasing.md#move-an-env-to-a-release)) | Core, Flux, charts, images, k3s, the hosts' config, hosted apps |
| An env that sets its own `k3s_version`: k3s waits in the Dependency Dashboard | Tick it there; Renovate then opens its PR, as above | That env's k3s |
| Monthly | `jarvis node update --env <env>`, then `jarvis drill --env <env>` | OS updates and reboots, k3s's certificates and the controller's kubeconfig; the drill proves a restore |
| Yearly | `jarvis age-key-check --env <env> --key-file <the offline recovery key>` | Proof that the recovery key still opens the env |
| Before the nodes' Ubuntu release leaves standard support (26.04: 2031) | Rebuild each node onto a newer release core supports (below) | The OS release |
| Any time | `jarvis verify --env <env>`, with `--smoke` to use each capability once | Nothing: it says what is wrong, and names the next step |

## Updates

Renovate opens one PR per pin and env: the core release, which brings its k3s, each hosted app's version, and the k3s of an env that sets its own `k3s_version`, which waits for approval in the repository's Dependency Dashboard issue. Kubernetes moves one minor at a time: `jarvis site` warns of a pin that skips one. None merges on its own. Each env moves on its own PR, so one env can move before another. Moving one release at a time is what core tests; skipping releases means applying every skipped release's **Upgrading** in order ([releasing.md](releasing.md#move-an-env-to-a-release)).

## Nodes

`jarvis node update` installs each node's pending OS updates, one node at a time, reboots a node that needs it, restarts k3s where a certificate is inside its renewal window, waits until `jarvis verify` fails nothing it passed before, and copies the controller's kubeconfig again. Nodes install security updates daily on their own and never reboot on their own. Details: [infra/ansible/README.md](../infra/ansible/README.md#patching-and-reboots).

### While a node reboots

`jarvis node update` drains a node before its reboot and waits for `jarvis verify` after it; a reboot by hand does neither. On a dedicated control plane with two `workers` and `edge` nodes:

- **An agent:** its pods stop, and an app whose volume is on it waits for it, since a volume stays on its node. The other edge node goes on serving the LAN, when the router forwards the DNS suffix to every edge node. The agent is `Ready` about two minutes after the reboot. If it ran a Flux controller, Flux reconciles once more when that controller starts again, and `verify` fails `Flux Ready` for a minute or two until it settles.
- **The control plane:** the API is out until it is back, so `kubectl` and the `jarvis` commands that read the cluster fail until then; running pods go on serving. For about a minute after the API server starts, `verify` can fail `nodes Ready` (a kubelet's lease not yet renewed) and `pod health` (a controller restarting), and app hosting refuses a new pod or route in an app's namespace until the API server has discovered the App kind; controllers try again. `verify --smoke` passes two to three minutes after the boot.

## What ages

- k3s's certificates last a year. k3s renews one when it starts within 120 days of its expiry; the monthly `jarvis node update` restarts k3s for that.
- The controller's kubeconfig, `~/.kube/jarvis-<env>.yaml`, holds a copy of k3s's admin certificate. `jarvis verify` warns once it has under 30 days left; `jarvis node update` copies it again.
- k3s's own CAs and the env's CA (`envs/<env>/ca.crt`) last ten years, and nothing renews them. The env's CA: [Rotate the CA](secrets.md#rotate-the-ca).
- Age keys, the deploy key, restic passwords and k3s tokens don't expire. Their rotations: [secrets.md](secrets.md#changing-recipients-and-rotating-keys).

## A new Ubuntu release

Core supports the releases in `ubuntu_releases` (`infra/ansible/group_vars/all.yml`, 26.04 today); `jarvis site` warns of any other. Moving a node to a new release is a rebuild onto it, as [Rebuild a dead node](backups.md#rebuild-a-dead-node) says. An in-place `do-release-upgrade` under a running k3s isn't something core has proven. A single node whose backups share its OS disk needs the off-host copy, or a data disk, first: the reinstall takes the local backups with it.

## The controller

Each command runs the core release its env pins, from `~/.cache/jarvis/core/<tag>-<commit>`: one checkout per release, each with its own Python packages (a few hundred MB), and the pinned tools in mise's own store. Nothing prunes it: delete the folder of a release no env on this controller pins. When a release adds a command the installed CLI doesn't know, install that release's CLI ([releasing.md](releasing.md#move-an-env-to-a-release)).
