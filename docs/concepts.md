# Concepts

The ideas behind Jarvis. For the commands, start with the [Quickstart](quickstart.md).

## Repositories and trust

| Repository | Holds | Trust |
| --- | --- | --- |
| **Core** (this one) | k3s and Flux setup, the platform, the features, the `jarvis` CLI and its checks | Trusted: the maintainer's |
| **Instance** (yours, made by `jarvis init`) | One folder per cluster (an env) under `envs/`: its values, inventory and sealed secrets, and the Flux wiring `jarvis render` writes from them | The owner's: every change is a decision they merge |
| **Apps** (your apps repository, such as `jarvis-apps`) | Hosted apps: anyone's software, one folder per app, released by tag | Untrusted: held to its app file by admission |

An env is decisions only: `values/` holds what the owner decides (the DNS suffix, features, apps and their grants), `inventory/hosts.yml` the nodes and their roles, and `secrets/` the sealed secrets. Everything under `flux/` is render output, which nobody edits.

## Layers

| Layer | Where | On when | Examples |
| --- | --- | --- | --- |
| Platform | `core/platform/` | Always | Flux, Traefik, cert-manager and the cluster CA, Kyverno, backups, the `testapp` canary |
| Feature | `core/feature/` | The env lists it under `features` | Alerts, App DNS, app hosting, GPUs, the off-host backup copy |
| Hosted app | the apps repository | The env lists it in `values/apps.yaml` | Anything, held by admission |

Dependencies point down only, and Flux applies them in that order: `platform-controllers`, `platform-configs`, `features`, then each app. Turning a feature off removes it from the cluster and leaves everything below it working.

## Hosted apps

An app's own file says what it serves (web entries and named ports) and what it needs: another app's service, the internet, the LAN, a GPU, and anything beyond Pod Security's restricted level. The env grants each of these in `values/apps.yaml`. An ask with no grant opens nothing, so a new app release opens nothing the env hasn't granted, except its own web names. Admission holds each app to its file, its grants and its quota, and it has no Kubernetes rights of its own. Inside that box the app is its operator's: core limits its own settings only where they would reach core or another app. See [add-a-hosted-app.md](add-a-hosted-app.md).

## Nodes and roles

Each host in `inventory/hosts.yml` takes one or more roles; no role implies another. Shapes: [nodes.md](nodes.md#shapes).

| Role | How many | What it does |
| --- | --- | --- |
| `control_plane` | exactly one | Runs the k3s server (the API and etcd) and its etcd snapshots |
| `backup` | exactly one | Keeps every restic repository on its disk, served by the backup servers |
| `edge` | at least one | Answers on its own address for every LoadBalancer: Traefik's 80 and 443, App DNS, each app's LAN port |
| `workers` | any | Runs pods: core's and the apps' |
| `gpu` | any | With feature `gpu`, gets NVIDIA's driver and offers its cards to apps ([nodes.md](nodes.md#a-gpu-node)); `jarvis site` warns when it has no NVIDIA device |

A node with neither `workers` nor `edge` is tainted `node-role.jarvis.io/dedicated`, so only the core pods its roles need, and the pods of apps that ask for a GPU, run there.

## Pins

Each env pins one core release, and each app one release of its own. Every `jarvis` command on an env runs the core release that env pins, from a cached checkout with that release's own tools when the installed CLI is another, so CI, the cluster and the operator run the same core. Moving is merging a pin bump: Renovate opens the pull request, and core's instance workflow renders and checks it. Flux follows the instance repository's branch that `flux_git_ref` names; while you try a change, it can follow a work branch instead ([operations.md](operations.md#try-a-change-before-merging)).

## Checks

1. **On commit:** the pre-commit hook `jarvis init` installs runs `jarvis validate`, render check included.
2. **Before any change to a cluster:** `jarvis up` refuses an env that fails validation, and `jarvis site` one that fails the env schema, whatever CI said.
3. **In the cluster:** a bad commit fails Flux's build, and Flux keeps the last good state applied.
4. **Once it runs:** `jarvis verify` reads the cluster's state. `--smoke` also runs short-lived probes: a certificate, core's admission, and App DNS and app hosting where listed.

CI runs the same `jarvis validate`: a convenience, never the only safety.

## Secrets

Secrets are sealed in git with SOPS and age, each to two keys: a **working key** on the controller, and a **recovery key** kept offline. Either opens every secret of its env, and no other env's. The cluster gets the working key once, as `flux-system/sops-age`, and decrypts at apply time. See [secrets.md](secrets.md).

## Backups

Every volume is backed up unless marked otherwise. VolSync copies each one with restic to the `backup` node, and an off-host copy can follow. `jarvis drill` restores a scratch volume to prove the chain, and `jarvis restore` puts real volumes back. See [backups.md](backups.md).
