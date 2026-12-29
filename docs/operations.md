# Operations

What keeps a running env current; `<env>` is its name. Restoring and rebuilding: [backups.md](backups.md) and [secrets.md](secrets.md).

| When | Run | What it keeps current |
| --- | --- | --- |
| A Renovate PR on the instance repository | [Updates](#updates) | Core, Flux, charts, images, k3s, the hosts' config, hosted apps |
| An env with its own `k3s_version` | Tick its k3s update in the Dependency Dashboard; Renovate then opens the PR | That env's k3s |
| Monthly | `jarvis node update --env <env>`, then `jarvis drill --env <env>` | [Nodes](#nodes), and a proven restore |
| Yearly | `jarvis secrets check-key --env <env> --key-file <the offline recovery key>` | Proof the recovery key still opens the env |
| Before the nodes' Ubuntu release leaves standard support (26.04: 2031) | Rebuild each node onto a newer release in `ubuntu_releases` ([Rebuild a dead node](backups.md#rebuild-a-dead-node)), never `do-release-upgrade` under a running k3s | The OS release |
| Any time | `jarvis verify --env <env>`, or with `--smoke`; `jarvis describe --env <env>` | Nothing: both only read, but for `--smoke`'s probes |

## Updates

Each env moves on its own PR, one release at a time.

1. Read the release's **Upgrading** in `CHANGELOG.md`, and do its steps that come before the move.
2. Merge the PR once green; [one that stays red](#a-renovate-pr-that-stays-red) waits for you. Renovate's core PR sets `core_git_ref` and renders; by hand, set `core_git_ref` to `refs/tags/<tag>` and run `jarvis render`.
3. On the controller, `git pull`, then `jarvis up --env <env>` for each env the merge moved. It applies the hosts' side and the new core, and verifies. **Upgrading**'s steps on the cluster come after it.

Skipping releases means applying each skipped release's **Upgrading**, oldest first, and k3s one minor at a time. The installed `jarvis` hands each command on an env to the release that env pins. Its own release counts only for `jarvis init`, `jarvis env add` and, outside an instance repository, `jarvis app check`: move it with the Quickstart's `uv tool install` at the tag.

### A Renovate PR that stays red

A PR waits for you when its release needs a decision CI can't make. The failing check names what is missing:

| The PR brings | What makes it green |
| --- | --- |
| A core release that changes a value your env sets | The changes its **Upgrading** lists for the env's files |
| An app release that asks for something risky or a GPU, reads a need or a LAN port with no default, or drops what a grant names | That grant, added to or dropped from `values/apps.yaml` ([Turn it on in an env](add-a-hosted-app.md#turn-it-on-in-an-env)) |
| An app release asking above 500m CPU or 512Mi, or a GPU floor above its grant's | The `resources` line the check names ([Size it](add-a-hosted-app.md#size-it)), or the grant's floor raised |
| An app release whose chart no longer takes the entry's `values` | Those `values`, changed to suit it ([Chart values](add-a-hosted-app.md#chart-values)) |
| An app release with a new `backup: true` volume | The credential `jarvis secrets mint --env <env>` seals ([Its backups](add-a-hosted-app.md#its-backups)) |
| An app release whose file holds a field your core doesn't know | Nothing on this PR: merge the env's core PR first, then tick this one's rebase box |

Commit on the PR's own branch: `git fetch`, `git switch <branch>`, make the change, then `jarvis render --env <env>`, commit and push. Renovate leaves a branch alone once you've pushed to it.

Without the [render App](deploy.md#renovate-and-ci), every core or app PR waits for that render too.

## Try a change before merging

An env follows the branch `flux_git_ref` names. To try changes first, point the env at a work branch:

1. On a new branch, set `flux_git_try_ref: refs/heads/<branch>` in `envs/<env>/values/cluster-vars.yaml`, run `jarvis render --env <env>`, commit and push, then `jarvis up --env <env>`.
2. Each try is a commit and a push, which Flux applies; a host setting also needs `jarvis up`.
3. When the tries are done, branch again from the work branch, delete `flux_git_try_ref` there, render, commit, push, and open the one PR from it. Its diff holds only the tries, which the env keeps while the PR waits.
4. Once it's merged, or to drop the tries, switch to `flux_git_ref`'s branch, `git pull` and `jarvis up`: the env follows `flux_git_ref` again. Then delete both branches: Flux can't fetch a deleted branch the env still follows.

Until step 4, `describe` and `verify` name the branch, and merges to `flux_git_ref`'s branch don't reach the env. Any `jarvis up` from a checkout without the key is step 4.

## Nodes

Nodes install security updates as Ubuntu is set to ([what a node needs](nodes.md#what-a-node-needs)); `jarvis node apply` prints `REBOOT PENDING on <host>` where a reboot is due, as after each k3s move (its AppArmor profile loads at boot). `jarvis node update` installs pending updates one node at a time, drains and reboots where needed, renews k3s's certificates, and waits for `jarvis verify` between nodes. On a `gpu` node it alone moves the NVIDIA driver and the kernel, held between runs; `jarvis node apply` names their updates waiting.

### While a node reboots

A reboot by hand neither drains the node nor waits for `jarvis verify`.

- **A workers or edge node:** its pods stop, and an app whose volume is on it waits, since a volume stays on its node. The other edge nodes go on serving the LAN, but Traefik and App DNS run one replica each: with the node that holds one down, HTTPS or App DNS stops env-wide until it's back, or about six minutes, when the pod starts elsewhere.
- **The control plane:** the API is out until it's back, so `kubectl` and the `jarvis` commands that read the cluster fail; running pods go on serving.

## Start over

To build an env again on the same nodes, or retire it:

1. As root on each agent, then on the server, get k3s's uninstall script as [Rebuild a dead node](backups.md#rebuild-a-dead-node) does, adding `INSTALL_K3S_EXEC=agent` on an agent, and run it: `/usr/local/bin/k3s-agent-uninstall.sh`, or `k3s-uninstall.sh` on the server. Reboot the node: the script leaves its AppArmor profile loaded.
2. Empty the env's `local_path_data` and `backup_path` on every node, backups and all: with repositories left, `jarvis node apply` takes the new cluster for a rebuild and holds its backups until a restore.
3. `jarvis up --env <env>` builds it again. To retire it, stop before this.

## What ages

- k3s's certificates last a year; k3s renews one when it starts within 120 days of expiry, which `jarvis node update` sees to.
- The controller's kubeconfig, `~/.kube/jarvis-<env>.yaml`, holds a copy of k3s's admin certificate. `jarvis verify` warns once it has under 30 days left; `jarvis node update` copies it again.
- k3s's own CAs and the env's CA (`envs/<env>/ca.crt`) last ten years, and nothing renews them: [Rotate the CA](secrets.md#rotate-the-ca).
- Age keys, the deploy key, restic passwords and k3s tokens don't expire: [secrets.md](secrets.md#changing-recipients-and-rotating-keys).
- Each core release an env pins is cached in `~/.cache/jarvis/core/<tag>-<commit>`, a few hundred MB, unpruned: delete one once no env here pins it.
