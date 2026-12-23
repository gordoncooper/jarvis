# Concepts

The ideas behind Jarvis. For the commands, start with the [Quickstart](quickstart.md).

Jarvis informs; it doesn't control. A command runs what your checkout holds, and where something is unusual it says so in one line and goes on. It refuses only where a step can't work, would lose data, or would copy a secret where it can't be taken back. `jarvis validate` and `jarvis verify` report what's broken, and you decide what to do.

## Repositories and trust

| Repository | Holds | Trust |
| --- | --- | --- |
| **Core** (this one) | k3s and Flux setup, the platform, the features, the `jarvis` CLI and its checks | Trusted: the maintainer's |
| **Instance** (yours, made by `jarvis init`) | One folder per cluster (an env) under `envs/`: its values, inventory and sealed secrets, and the Flux wiring `jarvis render` writes from them | The owner's: every change is a decision they merge |
| **Apps** (your apps repository, such as `jarvis-apps`) | Hosted apps: anyone's software, one folder per app, released by tag | Untrusted: held to its app file by admission |

An env is decisions only: `values/` holds what the owner decides (the DNS suffix, features, apps and their grants), `inventory/hosts.yml` the nodes and their roles, and `secrets/` the sealed secrets. Everything under `flux/` is render output, which nobody edits.

## How a change reaches the cluster

Each env pins one core release, and each app one release of its own, at the commit its tag named when `jarvis render` read it. A change starts in the instance repository: you edit an env's values, `jarvis render` writes its `flux/`, and `jarvis validate` checks the result, on commit through the hook `jarvis init` installs, and again in CI. Once it's merged, two paths apply it:

- **Flux applies the cluster.** It follows the instance repository's branch that `flux_git_ref` names, or a work branch while you [try a change](operations.md#try-a-change-before-merging), and applies each commit within minutes, putting back a hand edit to core's objects or what its charts set. A bad commit fails Flux's build, and Flux keeps the last good state applied.
- **`jarvis up` applies the hosts.** It runs `jarvis site`, which sets up each node with Ansible (k3s and its settings, a GPU node's driver), then waits for Flux and ends with `jarvis verify`. A host setting reaches the nodes only through `jarvis site`. `jarvis up` refuses an env that fails validation, and `jarvis site` one that fails the env schema.

Every `jarvis` command on an env runs the core release that env pins, from a cached checkout with its own tools, so CI, the cluster and the operator run one core. Moving is merging a pin bump: Renovate opens the pull request, and core's instance workflow renders and checks it.

`jarvis verify` reads the cluster's state, and `--smoke` also runs short-lived probes: a certificate, admission, a new pod under default-deny, and App DNS and app hosting where listed. CI runs the same `jarvis validate`: a convenience, never the only safety.

## Layers

| Layer | Where | On when | Examples |
| --- | --- | --- | --- |
| Platform | `core/platform/` | Always | Flux, Traefik, cert-manager and the cluster CA, Kyverno, backups, the `testapp` canary |
| Feature | `core/feature/` | The env lists it under `features` | Alerts, App DNS, app hosting, cluster-read, GPUs, the off-host backup copy |
| Hosted app | the apps repository | The env lists it in `values/apps.yaml` | Anything, held by admission |

Dependencies point down only, and Flux applies them in that order: `platform-controllers`, `platform-configs`, `features`, then each app. Turning a feature off removes it from the cluster and leaves everything below it working.

## Hosted apps

An app's own file says what it serves (web entries and named ports) and what it needs: another app's service, the internet, the LAN, a GPU, and anything beyond Pod Security's restricted level. The env grants each of these in `values/apps.yaml`, where its entry also sizes its namespace, fills a chart app's values and can run copies of it; its own Secrets the env seals. An ask with no grant opens nothing, so a new app release opens nothing the env hasn't granted, except its own web names. Admission holds each app to its file, its grants and its quota, and an app gets no Kubernetes rights of its own. Inside that box the app is its operator's: core limits its own settings only where they would reach core or another app. See [write-a-hosted-app.md](write-a-hosted-app.md) and [add-a-hosted-app.md](add-a-hosted-app.md).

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

## Names and certificates

Each env has its own DNS suffix (`dns_suffix`, such as `home.lan`). Core's web names are `<name>.<dns_suffix>`, and a hosted app's are `<app>.apps.<dns_suffix>`. Every certificate comes from the env's own CA, constrained to that suffix, whose root is `envs/<env>/ca.crt`. Two things must be true wherever you use those names: your devices trust that root, and the names resolve to an edge node's address. App DNS, a feature, can answer for the suffix on every edge node. How lookups reach it, or reach the names without it, is yours to choose: a router's forward or a hosts file ([Reach it](quickstart.md#7-reach-it)).

## Secrets

Secrets are sealed in git with SOPS and age, each to two keys: a **working key** on the controller, and a **recovery key** kept offline. Either opens every secret of its env, and no other env's. The cluster gets the working key once, as `flux-system/sops-age`, and decrypts at apply time; a hosted app's own, sealed under `secrets/app-<name>/`, only its wiring applies, in its namespace. See [secrets.md](secrets.md).

## Backups

Every volume in core's namespaces is backed up unless marked `backup: none`, and a hosted app's as its app file and its entry say; `jarvis verify` warns about one in any other namespace not so marked. VolSync copies each one with restic to the `backup` node, as live files on k3s's `local-path`, or from a snapshot where [your own storage class](nodes.md#your-own-storage-class) takes them. An off-host copy can follow. `jarvis drill` proves the chain on a scratch volume, and `jarvis restore` puts real ones back, on another node if theirs is gone. See [backups.md](backups.md).
