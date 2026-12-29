# Changelog

One section per release, newest first. A minor release lists what an env must do to upgrade
under **Upgrading**. An env pins core with `core_git_ref: refs/tags/<tag>` in
`values/cluster-vars.yaml` and the core `GitRepository` in `flux/sync.yaml`; moving the pin, with
the render it needs, is the upgrade ([Updates](docs/operations.md#updates)).

## Unreleased

## v0.16.0

v1.0.0's release candidate: an env runs it for 30 days, and v1.0.0 then follows with nothing new.

### Changed

- **Every command exits with the code for the kind of failure it met,** where many exited 1. `jarvis --help` lists them:
  - **1, a check or a step failed.** Everything not below.
  - **2, usage.** `restore` options that can't go together or name nothing, a `--limit` that leaves no host, a host that
    isn't in the inventory, a manifest `secrets encrypt` can't use, and an `app check` folder that isn't there.
  - **3, refused with nothing changed,** on a line that starts with `REFUSE`. `render`, `secrets mint` and `secrets encrypt`;
    `restore` and `drill` before they start; `app remove` with an unreadable `values/apps.yaml`; `env add` with a taken name
    (was 2); `node prep` with an invalid env, or a no to its Ansible user or host key; and `verify`, `drill`, `restore` and
    `app remove` on another env's cluster.
  - **4, the environment.** No kubeconfig, a cluster or the env's repository out of reach, a missing tool, an age key that is
    missing or isn't the env's (`secrets check-key` keeps 1 for a key that opens nothing), and a node that `node prep` can't
    reach or log in to.
- **An instance's CI is one job with one check, `checks / ci`,** green only when every env passes. It was up to four
  jobs and one more per env, and a private repository is billed at least a minute for each.

### Removed

- **`hosting.jarvis.io/v1alpha1`.** `jarvis app check` and `jarvis validate` refuse an app file that isn't at
  `hosting.jarvis.io/v1`. The example apps `jarvis init --with-examples` pins are at versions that are.

### Upgrading

**Where app hosting is on, before the pin moves,** while the env runs v0.15.0 (one on an older release moves there first):

1. Move each app to a version whose app file says `hosting.jarvis.io/v1`, and wait until Flux has applied it.
2. Take `v1alpha1` out of what the cluster stores:

   ```bash
   export KUBECONFIG=~/.kube/jarvis-<env>.yaml
   # Kyverno reads which versions the API serves only when it starts.
   kubectl -n kyverno rollout restart deployment kyverno-background-controller
   kubectl -n kyverno rollout status deployment kyverno-background-controller
   # Each App, and the version Flux applied it at, or Flux cannot apply it again. The patch runs only once all are done.
   (set -o pipefail; kubectl get apps.hosting.jarvis.io -A -o json --show-managed-fields \
     | sed 's|hosting.jarvis.io/v1[a-z0-9]*|hosting.jarvis.io/v1|' | kubectl replace -f -) \
     && kubectl patch crd apps.hosting.jarvis.io --subresource=status --type=merge -p '{"status": {"storedVersions": ["v1"]}}'
   ```

If the pin has already moved, run them then: until they have run, Flux fails on the App CRD or on each app's file.

In an instance repository whose `.github/workflows/ci.yml` calls core's instance workflow, any time from v0.15.0 on:

1. If a ruleset requires `ci`, or any other check whose name starts with `checks /`, require `checks / ci` in its place.
2. Then delete the `ci` job from `.github/workflows/ci.yml`. Left there it still works, but it's a job of its own.

## v0.15.0

### Added

- **`jarvis app check <folder>...`** validates an app against core's rules (at the env's pin inside an instance repo, or
  the installed CLI's release outside). The app-check Action runs it.

### Changed

- **The app file is `hosting.jarvis.io/v1`** (`v1alpha1` works until v1.0.0). Move an app to `v1` only once every env
  that runs it is on this release. Probes and lifecycle hooks naming a `host` are refused; a `Host` header in
  `httpHeaders` still works.
- **An app's CPU is shared by its requests:** a container without a CPU limit gets none (was `100m`), and an app's CPU
  cap counts requests. A limit a container sets still holds.
- **`cluster-read`** lists `v1` Apps, polls kubelets every 5 seconds (was 15) and leaves out the counters of a node that
  takes over 4, holds 15 minutes of `/stats/history`, and adds `netTime` per pod.
- **Env config and time:** `values/cluster-vars.yaml` requires only seven keys; `k3s_kubelet_eviction_hard` leaves
  `memory.available` to `node_memory_reserve_percent` (dropping an env's old line restarts k3s once); core drops
  `chrony.conf` and time-zone management, running schedules in UTC and warning on unsynced clocks.
- **CLI and contracts:** commands are regrouped (see **Upgrading**); `node apply`/`update`/`up` exit with jarvis's codes
  (1 failed host, 4 unreachable; `drill` exits 1 when a signal other than Ctrl-C stops it); `node prep` no longer edits
  the env or asks about hostname/SSH/clock; `validate` allows user `.sops.yaml` rules and `ansible_*` host vars (warns
  on unused sealed files); and each contract's Offers now promises only v1.0.0 guarantees (other behaviours moved to
  Limits in the [contracts](docs/README.md#reference), and off-host copy restore uses a single `restic restore`).

### Removed

- `time_zone`, `ntp_pools` and `chrony_nts` in `values/cluster-vars.yaml`, `--time-zone` on `init`/`env add`, and the
  `time` and `resolved` tags.

### Fixed

- `restic-check` passes before the first etcd copy; `${need_<need>}` sets `<address>:<port>` for `/32` LAN providers;
  `validate`/`render` no longer crash on container text starting with an empty line.

### Upgrading

In the commit that moves the pin, in `values/cluster-vars.yaml`:

1. If `time_zone` isn't UTC, rewrite `backup_schedule` and `backup_check_schedule` in UTC. The off-host copy's 04:00 is
   now UTC too.
2. Delete `time_zone`, `ntp_pools` and `chrony_nts`: `jarvis validate` refuses them.

For about a minute after the push, Flux says `time_zone` isn't set, which clears itself. A node keeps its time zone and
the `chrony.conf` core wrote; both are now yours.

From then on, these commands have new names, which an older installed CLI runs too:

| Was | Now |
| --- | --- |
| `jarvis site` | `jarvis node apply` |
| `jarvis site --tags resolved` | `jarvis node apply --tags feature-hosts` |
| `jarvis secrets` | `jarvis secrets mint` |
| `jarvis secrets --rotate age`, `--rotate deploy-key` | `jarvis secrets rotate age`, `rotate deploy-key` |
| `jarvis encrypt` | `jarvis secrets encrypt` |
| `jarvis age-key-check` | `jarvis secrets check-key` |
| `python -m jarvis.features.app_hosting.check` | `jarvis app check` |

Reinstall the CLI for `jarvis app check` outside an instance repository. Once every env there has moved, a repository with
the agent kit copies its files again (`agents/README.md`), `AGENTS.md` included: the old deny lists block
`jarvis secrets encrypt`. Where App DNS is on, `jarvis up` restarts `systemd-resolved` once on each edge node.

Apps run on through the move. A pod keeps the CPU limit it started with until it's replaced.

To go back to v0.14.x, revert the commit that moved the pin, and any app's move to a version that says `v1`. Once Flux's
`features` fails on the App CRD, take `v1` out of its stored versions:

```bash
export KUBECONFIG=~/.kube/jarvis-<env>.yaml
kubectl patch crd apps.hosting.jarvis.io --type=json -p '[{"op": "replace", "path": "/spec/versions/0/storage", "value": false},
  {"op": "replace", "path": "/spec/versions/1/storage", "value": true}]'
kubectl get apps.hosting.jarvis.io -A -o json | kubectl replace -f -
kubectl patch crd apps.hosting.jarvis.io --subresource=status --type=merge -p '{"status": {"storedVersions": ["v1alpha1"]}}'
```

## v0.14.2

### Fixed

- **The hourly etcd copy** may use 1 GiB of memory, as the other restic jobs do. At 256 MiB, a run could be killed partway
  through a prune, and the lock it left failed every run after it with `repository is already locked` until someone ran
  `restic unlock`. A run now clears a killed one's lock itself, once it's 30 minutes old at the latest.
- **Flux's sources at a pinned commit,** two for each hosted app and core's own, are cloned once a day, not every hour, and
  may take 10 minutes, not one. With many apps, the hourly clones could pile up until every fetch, the env repository's
  included, timed out for hours.

### Upgrading

No steps beyond the pin and its render, and an installed `v0.14.0` CLI needs no reinstall. As the move lands, Flux clones
each app's sources once more. An etcd copy that fails on a lock mends itself at its next run.

## v0.14.1

### Added

- **`cluster-read`:** `GET /cluster` holds volumes and their claims, Deployments, StatefulSets, DaemonSets, CronJobs and
  ResourceQuotas.

### Changed

- **`cluster-read`:** `GET /cluster` is refreshed every minute (was 5), and leaves out what a manifest sets: environment
  values, commands, arguments, probes, chart values and patches. An app that read them from the feed no longer gets them
  ([CONTRACT.md](core/feature/cluster-read/CONTRACT.md)).

### Upgrading

No steps beyond the pin and its render, and an installed `v0.14.0` CLI needs no reinstall.

## v0.14.0

### Added

- **Backups read a snapshot** where the volume's CSI driver has a default VolumeSnapshotClass; `jarvis describe` says
  which do (`--json`: `backup`, replacing `backed_up`).

### Changed

- **`jarvis restore`** refuses before it stops an app where it would fail partway, delete a volume or put an older
  backup over newer data (choose with `--as-of`). The same command finishes a stopped one, or
  `--namespace <namespace> --give-up` ends it. `--accept-empty` works with `--namespace`.
- **`jarvis verify`** fails on an unfinished restore, warns of a backup over an hour long, and notes an empty volume.
- **Backup and restore movers** may use a whole CPU, outside an app's `resources`.
- **A k3s move prints `REBOOT PENDING`:** `jarvis node update` gives that reboot.
- **A removed app's backups still open** while the env keeps `secrets/app-<name>/backups-restic-app-<name>.sops.yaml`
  ([Retire an app](docs/add-a-hosted-app.md#retire-an-app)).

### Fixed

- **`jarvis restore`** keeps Flux from starting the app or its backups midway, and finds a lost volume on a GPU-only
  node.
- **A claim deleted and made again** gets its own backups; where one still has the old claim's, `jarvis restore` refuses
  with the steps that mend it.
- **A hosted app's StatefulSet** can start.
- **`jarvis init --with-examples`** and `jarvis env add` write nothing if an example fails.

### Upgrading

- Finish any stopped `jarvis restore` before the move: this release can't.
- Core now owns the `snapshot.storage.k8s.io` CRDs. If your chart installs them, before the move annotate each
  `helm.sh/resource-policy: keep`, then turn them off in the chart; without the annotation, that deletes every snapshot.
- An app removed before this release still fails `restic-check`: restore its credential file from Git history and render,
  or delete `<backup_path>/restic/ns-app-<name>` on the backup node.
- A node whose k3s moved since its last boot keeps the old AppArmor profile. Where
  `find /usr/local/bin/k3s -newermt "$(uptime -s)"` prints the path, run `sudo touch /var/run/reboot-required`, then
  `jarvis node update --env <env>`. A node installed since its last boot prints it too, and needs nothing.

## v0.13.0

### Added

- **`cluster-read` (`GET /stats/history`):** serves the last 5 minutes of `/stats` samples in memory, oldest first,
  with `ETag` and gzip ([CONTRACT.md](core/feature/cluster-read/CONTRACT.md)).

### Changed

- **Feature modules live under `jarvis/features/<name>`** (app hosting moved from `jarvis/apps/`). The move changes no
  command's output and nothing `jarvis render` writes ([CONTRACT.md](core/feature/CONTRACT.md)).
- **`jarvis restore --namespace --node`** restores only claims that need a node (unbound, on a gone node, or left
  unfinished by a stopped run) and names any it leaves; without `--node`, a stopped run's claims go first.

### Fixed

- **`jarvis secrets`** writes nothing when it refuses, `--rotate` points to `jarvis up` when no kubeconfig is
  present, and `--rotate age` restores every file on Ctrl-C.
- **A stopped `jarvis restore`** no longer tells you to run it again over data that is already back; re-running `--namespace --node`
  finishes only what was left.
- **The Quickstart's choices block** pastes cleanly into interactive zsh on macOS (comments moved above the block).

### Upgrading

- **An app author's local check** is `python -m jarvis.features.app_hosting.check` (was `python -m jarvis.apps.check`).
  The app-check Action follows its tag.
- **An instance that copied the agent kit** (`jarvis init --with-agents`) changes `jarvis.apps.remove` to
  `jarvis.features.app_hosting.remove` in the deny lists of `.claude/settings.json` and `.cursor/cli.json`.
  `jarvis app remove` stays denied as it was.

## v0.12.1

### Added

- **Opt-in `cluster-read` feature (`core/feature/cluster-read/`):** read-only in-cluster HTTP cache serving raw cluster
  topology (`GET /cluster`, 5-minute poll, never reads Secrets) and raw kubelet `/stats/summary` node/pod counters plus
  `ResourceSlice` GPU inventory (`GET /stats`, 15-second counter poll) to hosted apps granted
  `provide <need> cluster-read:http`. Runs pure stdlib Python on core's pinned image under Pod Security `restricted`,
  with read-only RBAC (no Secrets, no `nodes/proxy`, no exec/logs, no writes) and `/healthz` readiness checking poll
  freshness ([CONTRACT.md](core/feature/cluster-read/CONTRACT.md)).

### Docs

- Clarified hosted chart-app authoring, onboarding and operations (`docs/write-a-hosted-app.md`,
  `docs/add-a-hosted-app.md`, `docs/operations.md`).

### Upgrading

No steps beyond the pin and its render: `cluster-read` is opt-in, so an env that doesn't list it under `features`
renders only the new core pin in `flux/sync.yaml`, and an installed `v0.12.0` CLI needs no reinstall.

## v0.12.0

### Added

- **App-pod network hold:** MutatingPolicy `app-network-hold` puts core's init container `network-hold` (32Mi) first on
  every new hosted-app pod (not backup movers or host-network pods), waiting up to 60 s until its NetworkPolicies take
  effect (kube-dns answers on 53 and refuses metrics port 9153); `app-file` refuses new app pods without it, and
  `verify --smoke` checks default-deny on 9153.
- **Hosted-app copies, sizing and GPU placement:** an entry in `values/apps.yaml` may name its app's folder with `app:`
  (entry key `<app>-<suffix>`) to run an independent copy with its own namespace, web names and backups. An entry's
  `resources` (`cpu`, `memory`) writes ResourceQuota `env-quota` (required when an app asks above 500m CPU or 512Mi
  memory). A `gpu` grant now accepts an optional memory floor and node (`gpu [<n>G] [<node>]`), writing
  ResourceClaimTemplate `env-gpu` and pinning GPU workloads to that node.
- **Pinned app commits, chart digests, chart variables and app-owned sealed Secrets:** `jarvis render` pins each app's
  sources to its tag's commit; `spec.chart.digest` (`sha256:`) pins a chart by OCI digest; chart `values` (in `app.yaml`
  and `values/apps.yaml`) now substitute `${app_host}`, `${need_<need>}` and `${lan_port_<port>}` (escape literal `${x}`
  as `$${x}` and `$$` as `$$$$`); and `secrets/app-<name>/*.sops.yaml` (apart from its backup credential) is decrypted
  and applied into `app-<name>` by its wiring.
- **Restore onto another node:** `jarvis restore --node <node>` remakes a PVC whose volume's node is gone (or unbound /
  previously remade) on `<node>` and restores from the latest backup (`backup: none` claims are only remade).

### Changed

- Core's HelmReleases enable drift correction (`driftDetection: enabled`), reverting hand-edited chart fields on their
  30-minute reconcile.
- `app-file` refuses app pods or workloads that read a declared volume's `restic-<claim>` Secret or carry
  `app.kubernetes.io/created-by: volsync`; NetworkPolicy `env-backups` limits rest-server access to movers, and
  `app-grant-revoke`'s account writes only by dry run.
- `env-quota` and `env-gpu` come from `jarvis render` instead of `app-derive`.
- Off-host backup copies skip removed apps' repositories and `jarvis drill`'s repository with a `SKIP` line; `cert-manager`
  moves to `v1.22.0`; app-check notes that each policy reports its first refusal per object.

### Upgrading

Before `jarvis render` and `jarvis validate`:

- **App `resources` and `gpu` grants (`values/apps.yaml`):** any listed app whose `app.yaml` asks above `500m` CPU or
  `512Mi` memory (such as a model server) fails `jarvis validate` until its entry sets `resources: {cpu: ..., memory: ...}`
  (the failure prints the exact line). A `gpu` grant keeps working as `gpu` or may now add a floor and/or node:
  `gpu [<n>G] [<node>]` (floor at or above the app's ask). Renaming an entry into a copy (`<app>-<suffix>` with `app:`)
  creates a new namespace with empty volumes.
- **Literal `${…}` / `$$` in chart values:** escape any literal `${…}` as `$${…}` and `$$` as `$$$$` in chart `values`
  (`app.yaml` and `values/apps.yaml`).
- **First render:** `jarvis render` adds `cluster_dns_ip` to `features` and pins each listed app's sources to its tag's
  commit, updating every app's wiring.

On the cluster during and after `jarvis up`:

- **Chart apps with a `gpu` ask:** Kyverno removes each app's old `app` ResourceQuota and `gpu` / `gpu-<n>g`
  ResourceClaimTemplate (replaced by `env-quota` and `env-gpu`). A chart app with a `gpu` ask still names the old
  template until `helm-controller` next upgrades it; force that reconcile right after `jarvis up` with
  `flux reconcile helmrelease -n flux-system app-<name> --force`. If Kyverno restarts during the move and leaves an old
  quota behind, `kubectl get resourcequota -A --field-selector metadata.name=app` lists it and deleting it is safe.
- **Pods and drift correction:** running app pods keep running; new app pods start with `network-hold` (each node pulls
  its image once) and are refused if they read `restic-<claim>` or carry `app.kubernetes.io/created-by: volsync`. Any
  hand-edited field on a core HelmRelease is put back at its next reconcile.
- **CLI:** an installed `v0.10.0` or newer CLI hands every command (including `jarvis restore --node`) to `v0.12.0` with
  no reinstall needed.

## v0.11.1

### Added

- `flux_git_try_ref` tries changes on an env before merging them: while it is set, the env's root source follows that
  work branch in place of `flux_git_ref`. When the cluster's root source follows another ref than `flux/sync.yaml`
  names, `jarvis up` applies that GitRepository alone server-side as `kustomize-controller`, then waits for Flux as
  before, so one `up` switches the env onto the branch and, once the key is deleted, back. While the env follows another
  ref than `flux_git_ref`, `describe`'s brief shows `Follows`, and `verify`'s `Flux Ready` WARNs with the way back,
  since merges to `flux_git_ref`'s branch, Renovate's included, don't reach the env. `doctor` checks the ref `up` reads,
  and names both ways out when it isn't on the remote.
  [Try a change before merging](docs/operations.md#try-a-change-before-merging) walks through it.

### Upgrading

No steps beyond the pin and its render: an env without `flux_git_try_ref` renders only the new core pin in
`flux/sync.yaml`, and an installed `v0.10.0` or `v0.11.0` CLI needs no reinstall.

## v0.11.0

### Added

- Feature `gpu`: on `gpu` hosts (`-generic` kernel), `jarvis site` installs Ubuntu's open NVIDIA driver (`580-server`,
  `nvidia-smi`, no container toolkit) and holds it with the kernel (`/etc/jarvis/holds`); `jarvis node update` lifts and
  restores holds around upgrades (`--check` lists held updates). Until `node update` reboots them, `jarvis up` fails on
  `GPUs` and `core workloads available`. Off, or without the role, `site` purges the driver (unloading on reboot).
  NVIDIA's DRA driver (`0.5.1`) publishes cards under `gpu.nvidia.com`; `verify` adds `GPUs` and `describe gpus` lists
  each card's memory, driver and holder.
- Hosted app GPUs: an app asks `gpu: {memory: 16G}` (`gpu: {}` for any), granted with `gpu`. Core rewrites
  `nvidia.com/gpu: 1` to a derived claim template (`gpu-16g`), tolerates `gpu`-only nodes, caps each granted app to one
  card (`app-gpu` quota; none without), refuses ungranted or raw asks (`validate`, admission, `verify --smoke`), and
  shows asks in `describe apps`.

### Changed

- k3s moves to `v1.37.4+k3s1` on `jarvis up`.
- `verify`'s `pod health` leaves Deployment, DaemonSet and StatefulSet pods in `jarvis.io/layer` namespaces to
  `core workloads available`, which appends each unready pod's node and reason in brackets
  (`(node1: CrashLoopBackOff, unscheduled: Pending)`). `node update` no longer stops mid-run when a pre-existing unready
  core workload pod passes five minutes.
- `describe` prints memory in GiB (`--json` keeps raw quantities), omits VolSync cache claims and shortens
  `describe apps`'s applied revision to `<version>@<12 hex>`.

### Upgrading

No cluster or env-file steps beyond the pin and a render:

- `jarvis render` adds `app_grant_gpu` and `app_gpu_devices` per app; on `jarvis up`, app objects can briefly race
  `features` as Flux applies updated policies and namespace annotations.
- A `v0.10.0` CLI hands `jarvis describe gpus` to `v0.11.0`'s core without reinstalling (an earlier CLI still needs
  reinstalling for `describe`).

## v0.10.0

### Added

- `jarvis describe` prints what an env is, from its values and its cluster, and judges nothing (`verify` does). With no
  subject it prints the brief: the core pin and the cluster's core source, the features, the nodes, Flux from the Flux
  Operator's report, the Gateway's listeners, every LoadBalancer, the backed-up volumes, the etcd snapshots and core's
  CronJobs. `describe nodes` and `describe cluster` (core's namespaces) print a table, or one node or namespace when it
  is named. It reads the cluster through the kubeconfig and reaches no host. `--json` prints the same model; its keys
  aren't stable yet, and a release that changes one says so here. The agent kit's deny lists block it, as they block
  `verify`.
- With app hosting on, `jarvis describe apps` prints each app the env lists: its version and grants as the env writes
  them, the revision its app file was applied at, and its web names, named ports, needs, workloads, CronJobs, claims and
  LoadBalancers. The brief lists each app's version.

### Upgrading

No cluster or env-file steps beyond the pin and a render:

- `jarvis describe` is a new command, so an installed `jarvis` from an earlier release rejects it with
  `unknown command 'describe'` before handing off to the env's pinned core. Reinstall the controller's CLI at
  `v0.10.0` (the [Quickstart](docs/quickstart.md#2-install-the-tools)'s `uv tool install`, with `--force`) before
  running `jarvis describe`; existing commands keep working without reinstalling.
- An instance repository with the agent kit (`jarvis init --with-agents`) takes the new `describe` deny rules by
  copying the kit's `AGENTS.md` and two deny lists again ([agents/README.md](agents/README.md)).

## v0.9.1

### Fixed

- `jarvis verify --smoke`'s app admission probe waits while the API server hasn't set up a policy yet, as in the minute
  after it starts, where it failed on a pod `app-file` couldn't judge yet. A real refusal still fails at once.

### Removed

- `jarvis up` no longer takes the Flux Operator's fields from the Helm CLI: v0.9.0's did, on each env it ran on.

### Upgrading

- An env on v0.8.11 or older runs `jarvis up` on v0.9.0 before it moves past it, or the Helm CLI keeps owning the
  Flux Operator's fields beside Flux.

## v0.9.0

The first public release.

### Changed

- `jarvis verify` warns while a volume's first backup keeps failing, naming the command that reads the mover's logs; it
  passed until VolSync's retries ran out. It only warns of a volume core doesn't back up in a namespace you made or one a
  dropped app left, where it failed. It reads app hosting's `app-grant-revoke` like the backup jobs, and that job now
  retries a failed run and makes up one a short outage missed.
- `jarvis validate` refuses a file under an env's `secrets/` that isn't a sealed `*.sops.yaml`, since a pushed secret
  can't be taken back, and an eviction threshold only `jarvis site` or the kubelet refused (`memory.available<500mb`). It
  warns of a file under `values/` that nothing reads, such as a mistyped `alert.yaml`.
- `jarvis init` and `jarvis env add` refuse a node `validate` would (`--node 192.168.1.10`) before they write anything.
  `env add` of a removed env refuses before it makes a key, and goes on with `--new-restic-password`, which also mints an
  app's backup credential that git records and nobody can open.
- `jarvis up` follows a push that lands while it waits, where it waited 20 minutes for the commit before it.
- Messages name the next step, and the commands they print carry `--env` and the path of core's `kubectl`. Ctrl-C ends a
  command with exit code 130.
- The app check (`jarvis validate`'s, and the app-check Action) builds an app's `deploy/` as Flux does. A patch in a file
  named `Kustomization` is read, where it went unseen and the cluster refused the pod. A file or folder outside
  `deploy/`, such as `../base`, or a link isn't there to read, as Flux's source holds neither. `kustomization.yml`, a
  kustomization in a folder below, and `${…}` in an object annotated `kustomize.toolkit.fluxcd.io/substitute: disabled`
  pass, as on the cluster. Two shapes the cluster takes are still refused: a kustomization below `deploy/` that names a
  file above its own folder, and `transformers:` or `generators:` that name a folder.

### Fixed

- A field the Flux Operator's chart or its values drop leaves the cluster: the Helm CLI, which installed the chart, owned
  each one beside Flux, so the operator kept the 2 CPU limit core's values take out. Flux alone owns them now, and a
  failed first install of the operator's HelmRelease retries, where it uninstalled the running operator.
- The off-host copy skips `host-etcd-snapshots` until the hourly etcd copy has made it. An env first brought up in the 45
  minutes before 04:00 failed that night's run, and `jarvis verify` with it until the next night's.

### Removed

- `jarvis site` no longer writes the journal's size cap or the unattended-upgrades policy, nor installs that package, and
  its tags `journald` and `apt-policy` are gone: Ubuntu 26.04 caps the journal and installs security updates, with no
  automatic reboot, by itself.

### Upgrading

Before the move, fix what `jarvis validate` now refuses:

- keep only sealed `*.sops.yaml` files in `envs/<env>/secrets/`. One that was ever pushed unsealed is known: replace
  what it holds;
- write each `k3s_kubelet_eviction_hard` entry as `<signal><<threshold>`, the threshold a Kubernetes quantity (`500Mi`)
  or a percent (`10%`);
- name each host in `inventory/hosts.yml` with letters, digits, dots and dashes only, as Kubernetes does;
- pin no app release whose `deploy/` needs a file or folder outside it, or a link, which its cluster never had.

After it:

- The next `jarvis up` takes the Flux Operator's fields from the Helm CLI, and the operator's pod restarts once.
- A node keeps the files core wrote, and nothing rewrites them: `/etc/systemd/journald.conf.d/jarvis.conf` (a 2 GB
  journal), and `/etc/apt/apt.conf.d/20auto-upgrades` and `50unattended-upgrades` (security updates only, no automatic
  reboot). Change them, or go back to Ubuntu's: delete the first and restart `systemd-journald`, and copy the other two
  from `/usr/share/unattended-upgrades/`.
- An env made by v0.8.10 or earlier runs `jarvis up` on v0.8.11 before it moves past it: this release hands Flux no
  field a render dropped from `flux/sync.yaml`, nor a release dropped from the FluxInstance.

## v0.8.11

### Changed

- `jarvis verify` proves more:
  - a backup job (`etcd-snapshots`, `restic-check`, the off-host copy) fails once two runs were due since
    its last success;
  - `pod health` reads a pod not Ready for five minutes, and a workload whose pods a quota or admission
    refuses. Core's fail, `kube-system` and `flux-system` too; an app's only warn, a crash loop included
    (it failed before), so `jarvis node update` goes on;
  - `LAN HTTPS`, `App DNS names` and `--smoke`'s App DNS probe ask every edge node's address, not the first;
  - `App DNS names` asks App DNS itself, so `jarvis up` passes with it on before any client's DNS does, and
    notes in brackets where the controller's doesn't; no answer at any edge address warns.
- The controller's kubeconfig names its cluster, context and user after the env, not `default`.
- `jarvis init` writes Ubuntu's NTS time pools, and `jarvis site` warns of a node whose clock reaches none.
- `jarvis node prep` checks that an agent resolves its control plane's name, not its own, and counts SSH
  passwords off only with keyboard-interactive login off too.
- `jarvis up` says at once why Flux can't fetch a repository, where it waited 20 minutes.
- Messages name the next step: `jarvis init`'s first push, `validate`'s render, `drill`'s etcd copy,
  `encrypt`'s missing namespace, a controller's first command.
- Flux is 2.10.2, from 2.10.1.

### Fixed

- `jarvis node update --check` refreshes apt's lists, so it names what a run would install.
- A field a render drops from `flux/sync.yaml`, or a release from the FluxInstance, leaves the cluster. It stayed, since
  Ansible's client, which created those objects, still owned it: an env moved from a tag to a branch kept the tag's
  commit. Flux alone owns them now; an env made before needs only its next `jarvis up`.

### Upgrading

- `ntp_pools: [ntp.ubuntu.com]`, which `jarvis init` wrote, lacks the NTS `chrony_nts` asks for: clocks run
  free. In `values/cluster-vars.yaml` set `ntp_pools` to `1.ntp.ubuntu.com` to `4.ntp.ubuntu.com` or your own NTS
  pools, or `chrony_nts: false`. No render: `jarvis up` applies it.
- `jarvis up` restarts k3s on the control plane once for the kubeconfig's new names: a script passing
  `--context default` needs the env's name. An env whose own `k3s_version` is below 1.37 keeps `default`.

## v0.8.10

### Changed

- `jarvis render` pins core by the commit its tag names, beside the tag (`commit:` in `flux/sync.yaml`),
  and each command runs its core from `~/.cache/jarvis/core/<tag>-<commit>`. `jarvis init` pins the
  instance's CI caller by commit too.
- The instance preset takes core releases from published GitHub releases, one PR per minor, oldest first.
- Flux checks the Flux Operator chart's signature.
- `jarvis node update`'s drain runs for its whole `update_drain_timeout` (300 s), where it gave up at about
  half, and a pod a budget holds no longer keeps others on the node. Held past it, the run warns, naming
  each budget that allows no disruption, and goes on with that pod still there.
- `REBOOT PENDING` names `jarvis node update`; `restic-check` the command that removes a repository a
  retired app or feature left; and `jarvis verify`'s `App DNS names` every edge node's address.

### Fixed

- `jarvis drill` no longer races its volume's first backup, nor `jarvis restore --all` Flux's resume of an app.
- For a minute after an API server starts, `app-file` refuses only in app namespaces.
- `jarvis node update --help` shows its own options.

### Removed

- The host flag `data_disk` and the `node-disk` role ([docs/nodes.md](docs/nodes.md)).

### Upgrading

An env on v0.8.9 installs this release's CLI first (the Quickstart's `uv tool install` at `v0.8.10`): an older one
caches core in `~/.cache/jarvis/core/<tag>`, not where the runbooks look. Then `data_disk` comes off each
host in `inventory/hosts.yml`, since `jarvis validate` now refuses it, before the pin and a render
([docs/operations.md](docs/operations.md#updates)).

## v0.8.9

### Changed

- `jarvis secrets` starts its lines with `secrets:` where it said `bootstrap-secrets:`, the pre-CLI
  name, and its `--help` says it never overwrites a sealed file, except under `--rotate`, where it
  said it never overwrites.
- `jarvis encrypt --help`'s `--force` reads "Replace an existing file, to rotate it", where it named
  `bootstrap-secrets` and `seal`.
- `jarvis render --help` no longer carries its paragraph on why the app wiring is a render and not a
  Flux ResourceSet.
- `jarvis site --check` tells an operator to run `jarvis site --check --tags flux-operator` to
  include the Flux Operator play, where it said "run with TAGS=flux-operator".
- `jarvis app remove`, when it refuses for a volume with no fresh backup, points at
  `docs/add-a-hosted-app.md`'s Retire an app, where it pointed at `docs/backups.md`.
- Runbooks an operator follows changed. [Rebuild a dead node](docs/backups.md#rebuild-a-dead-node)
  restores the repositories from the off-host copy when the data disk is lost, where it said to
  restore one etcd snapshot file. [etcd cluster reset](docs/backups.md#etcd-cluster-reset) ends with
  `jarvis up --env <env>`. The off-host
  restore into the drill namespace (`core/feature/offsite-backup-copy/CONTRACT.md`)
  opens a hosted app's repository with that app's password, where it used the off-host copy's for
  every repository. [docs/operations.md](docs/operations.md) is new: what to run each month and each
  year.

### Upgrading

An env on v0.8.8 needs only the pin and a render (`docs/releasing.md`, "Move an env to a release");
an env on an earlier release first applies each release's steps in this file, in order.

## v0.8.8

### Added

- Port 80 redirects to https: core's Gateway gains listener `http`, which takes routes from
  `platform-gateway` only, and HTTPRoute `https-redirect` answers every `*.<dns_suffix>` name with a
  302 to the same URL on https. An app's LAN port is untouched.
- `jarvis app remove <name> [--force]`: once `values/apps.yaml` no longer lists an app and Flux has
  pruned its App, it deletes what the app left: its namespace with its volumes, its tenant account,
  its Git and chart sources and its backup credential, never its backups. It replaces **Turn it
  off**'s `kubectl` steps. It refuses, `--force` or not, while the env lists the app, its App
  exists, its namespace lacks the label `hosting.jarvis.io/app=<name>` or another listed app's
  `provide` line names the app. Without `--force` it also refuses while a volume backups cover has
  no backup `jarvis verify` judges fresh, so run it soon after the App goes: about two backup
  intervals later that backup reads stale.
- Named ports and needs. An app's file names what it serves, `network.ports` (`name`, `service`,
  `port`, `protocol`: a Service of its own and that Service's port), and what it must reach,
  `network.needs`, each under a name it picks; neither opens anything. The env places a named port
  on the LAN with `lan-port <named port> <number>`: the render writes LoadBalancer
  `lan-<named port>` at the env's number, named `<app>.apps.<dns_suffix>` for App DNS, with
  NetworkPolicy `lan-<named port>`. The env provides a need with `provide <need> <app>:<named port>`
  (NetworkPolicy `env-need-<need>`, and `env-from-<caller>-<need>` in the provider's namespace) or
  `provide <need> <cidr> <port>/<protocol>`. Each copies the named port's Service selector and
  targetPort from the provider's objects at its tag, and `jarvis verify`'s `hosted app LAN ports and
  needs` compares each copy with the live Service. A core feature can provide too, through a
  `provides` field in its row; none does yet.
- A `deploy/` app reads `${need_<need>}` (its provider's address) and `${lan_port_<named port>}`
  (the env's number) from ConfigMap `flux-system/app-<app>-network`, which the render writes for
  every `deploy/` app and its Kustomization requires; `${name:=default}` gives one a default. The
  app check fills a stand-in for each need and named port the file declares, so `deploy/` reading
  any other variable fails there.
- `jarvis verify --smoke` also proves an app's tenant is refused a LoadBalancer.

### Changed

- App hosting's settings live in its own file, `values/apps.yaml`, held to
  `core/feature/app-hosting/values.schema.json`: the apps `repository` (was cluster-vars'
  `apps_git_repo_url`), the LAN's `lan_cidrs` (was cluster-vars'), and each app under `apps`.
  `validate` says `'repository' is a required property` where it said `lists apps, so
  values/cluster-vars.yaml sets apps_git_repo_url`, and, while app hosting is off, `apps lists
  <apps>, but app-hosting is off` where it said `lists apps, but app hosting is off`. The instance
  preset's Renovate manager reads each app's package from `repository`, so an instance's
  `renovate.json` needs no `jarvis-app` rule.
- The apps checkout fetches only the tags of the env's own `repository`, on the first read of one
  of its app files, from any command or library call with no `APPS_REPO`. With the repository out
  of reach it goes on from the tags fetched before, with one `WARN`; a pin those tags lack is
  refused with `it is not cached, and <repository> could not be reached`, and what to do. Commands
  that read app files no longer print `jarvis: apps repository at <sha>`. An env that lists no app
  fetches nothing, and `jarvis node prep` validates only its own env, so a core-only env's
  commands never fetch another env's apps repository. Envs may read different apps repositories.
- `jarvis init --with-examples` copies `jarvis/kit/examples-apps.yaml` as `values/apps.yaml`, and
  reads the apps before it mints their credentials.
- Core's commands reach app hosting only through its row, while the env lists it: `render` (its
  wiring and its credentials' registrations), env-schema (its rules; its credentials, as its
  secrets hook says) and `jarvis secrets` (each app credential). With app hosting off, `jarvis
  secrets` mints no app credential, and mints app credentials before core's. A sealed file counts
  as read when a Kustomization of the rendered `flux/` lists it, so a credential minted and not yet
  rendered fails env-schema, whose line says to run `jarvis render`. An app credential sealed with
  a namespace other than `platform-backups` fails env-schema.
- App hosting finds its namespaces by its label `hosting.jarvis.io/app`, not by the `app-` prefix:
  `app-priority`, `app-derive` and `pvc-backup-app` select labelled namespaces, and `app-grants` and
  the revoker read the app's name from the label. A namespace named `app-<x>` without the label gets
  no priority class, derived objects or backup enrollment, and `verify` no longer reports it as a
  dropped app. `verify`'s `hosted app volumes` judges only listed apps' namespaces, so a `backup:
  none` volume in a dropped app's namespace or an unlabelled `app-<x>` no longer fails it; the
  dropped namespace is still reported, and core's backup check still fails any volume there not
  marked `backup: none`.
- `jarvis encrypt` always takes `--name`. With `--force` it keeps the replaced Secret in the
  namespace its sealed file names, and refuses a manifest that names another with `<file> holds a
  Secret in namespace <namespace>; to seal it in <other>, delete the file and seal it again`, where
  it said `metadata.namespace must be <namespace>`.
- What the env opens for a hosted app is the render's: `jarvis render` writes each app's folder,
  `flux/apps/<app>/` (core's app template and `network.yaml`), and the app's wiring applies it.
  NetworkPolicies `env-internet`, `env-lan-all`, `env-need-<need>` and `env-backups` replace
  Kyverno's `app-internet`, `app-lan-all`, `app-lan` and `app-backups`, and render's `lan-*` and
  `env-from-*` replace `app-ports`, `app-apps` and `app-callers`, named apart so no object has two
  owners. Adding or removing a grant opens or closes it on Flux's next
  reconcile, with no new app tag, and an app's backups allow comes with its credential's
  registration, in the same apply as its namespace. `egress.internet` in an app's file only asks:
  the new grant `internet` opens it.
- Taking an app out of `values/apps.yaml` keeps its volumes until `jarvis app remove`: core gives
  each claim a `deploy/` app ships `kustomize.toolkit.fluxcd.io/prune: disabled`, and each a chart
  ships `helm.sh/resource-policy: keep`. Before, Flux's prune deleted a `deploy/` app's claims, which
  then waited, terminating, until their namespace went. The keep also holds a claim a new release of
  the app stops shipping: it stays, unused, until `jarvis app remove` or a hand-made delete. Each
  chart app's HelmRelease upgrades once, in place, for the new post-render step.
- Every grant matches an ask in the app's file at its tag, and every risky ask has its grant:
  `validate` fails `grants: <grant>: the app's file does not ask for it; remove the grant` and
  `asks for risky.<field>, which the env does not grant: add grant <grant>, or pin a version that
  does not ask for it`. An internet, LAN or need ask with no grant stays closed, with one
  `WARN apps:` line per run.
- Each grant's form is app hosting's schema's: `validate` says `'<grant>' is not one of [...]` or
  `does not match '<pattern>'` where it said `unknown grant (known: ...)`, `lan-port takes ...` or
  `lan-target takes ...`. A LAN port's number is checked against the named port's protocol: `<n>/<protocol>
  is <holder>'s; give the port another number`, and 53's holder is the edge nodes' stub resolver.
- An app namespace's annotations hold only what admission reads: `apps-domain` and the four risky
  grants, so the annotation `lan-ports` is gone. The grant reconciler re-admits Pods, Jobs and
  HTTPRoutes, and no longer Services or NetworkPolicies. A route hostname that is no web entry's is
  refused without the `grant: ` mark, so the reconciler leaves such a route to its owner's prune.
- An app's file changes shape, in place on `v1alpha1`: `network.ports` is named ports (keyed by
  `name`, was `listen` and `protocol`), `egress.lan` is a boolean (was `[all]` or target names), and
  `network.needs` replaces `egress.apps`, `callers` and LAN targets. The example apps move to
  hello-web v0.4.0, notes v0.4.0 and lan-demo v0.3.0.
- `app-tenant` holds the tenant's Services: ClusterIP only (headless included), no `externalIPs`, no
  `coredns.io/hostname` or external-dns hostname, no Traefik annotation. `app-file` and `app-grants`
  no longer read Services, so core's LoadBalancer, and the cloud controller's cleanup of one once
  it is pruned, pass even with the App gone. ResourceQuota `app` drops `services.loadbalancers`.
- Core's `load-balancers` rule holds an empty `matchConditions` list, which each feature's
  Component appends to: App DNS's and app hosting's exceptions stand side by side.
- App DNS's Deployment keeps its serving pod until the new one is Ready (`rollingUpdate`
  `maxUnavailable: 0`, `maxSurge: 1`): an image the node can't pull no longer takes App DNS off the
  LAN until Helm rolls the upgrade back. Its release upgrades once at the move, for these values.
- `platform-configs` sets `wait: true`: it reads Ready, and `features` and each app's wiring start,
  only once everything it applies is Ready, and they hold while it isn't: new apps and grant changes
  wait out a backup host that is down or an image the node can't pull.
- A chart app's ConfigMap `app-<app>-values` carries the label `reconcile.fluxcd.io/watch: Enabled`,
  so helm-controller upgrades the release as soon as a new tag changes the app file's values, not at
  the release's 10-minute interval.
- The coding-agent kit's hard stops and both deny lists name `jarvis app remove`, and its address
  rule names the `provide` line where it named `lan-target`. An instance that copied the kit keeps
  its old lists.

### Removed

- The `hostname <name>` grant, the web entry field `hostnames`, listener `apps-granted` and route
  `app-hostnames`: no name a client trusts came with them. An app's web names are
  `<app>.apps.<dns_suffix>` and `<app>-<entry>.apps.<dns_suffix>`, under the env's own CA, and no
  other.
- GeneratingPolicy `app-derive-backups`.
- MutatingPolicy `app-lan-name`: the render names each LoadBalancer. App DNS still answers
  `<app>.apps.<dns_suffix>` with a LAN port's address.
- The grant `lan-target`: `provide <need> <cidr> <port>/<protocol>` replaces it.
- `jarvis init --apps-repo-url`: write `repository` in `values/apps.yaml` with the first app.
- `jarvis encrypt --app app-<name>`: `--folder app-<name> --name backups-restic-app-<name>` seals
  an app credential.

### Upgrading

An env on v0.8.7 moves straight to this release; an env on an earlier one first applies each
release's steps in this file, in order. An env that lists no app needs only the pin and a render:
step 1's apps, Renovate and grant bullets don't apply to it.

In this order, in the instance repository. The move is the env's core PR (`docs/releasing.md`, "Move
an env to a release"). Make step 1's changes on that PR's branch, not before it: the new shape fails
v0.8.7's `validate` (`expected one entry per app, <app>: {version: v<x.y.z>}`), the old shape fails
this release's, and the app pins move in the same PR.

1. **On the core PR's branch,** for each env:
   - In `values/apps.yaml`, indent each app under `apps:`, and move `apps_git_repo_url` from
     `values/cluster-vars.yaml` there as `repository`, and `lan_cidrs` as it is. Both leave
     `cluster-vars.yaml`, which now refuses either (`Additional properties are not allowed`).
   - Delete the `jarvis-app` packageRule from the instance's `renovate.json`: the preset reads each
     app's package from `repository`. The preset moves in Renovate's PR for the instance workflow
     and the preset; the earlier one finds no app in the new file and this one none in the old, so
     the env's app PRs wait until both have moved.
   - Add `internet` to the grants of each app whose file asks for it (`egress.internet: true`) and
     should keep it, as the examples' hello-web does. Without the grant its internet stays closed,
     with one `WARN` from `validate`. Drop any `hostname` grant, and any grant the app's file does
     not ask for: `validate` names each.
   - Move each app to a tag in the new shape (the examples: hello-web v0.4.0, notes v0.4.0, lan-demo
     v0.3.0), and rewrite its grants. `lan-port <port>/<protocol>` becomes `lan-port <named port>
     <number>`, `lan-target <name> <cidr> <port>/<protocol>` becomes `provide <need> <cidr>
     <port>/<protocol>`, and each pair of `egress.apps` and `callers` becomes a `provide <need>
     <app>:<named port>` line on the caller. hello-web's is `provide files notes:http`, and
     lan-demo's `lan-port http 8080` keeps its number.
   - Run `jarvis render --env <env>`, commit and push. The render adds `flux/apps/<app>/` for each
     app and moves each wiring's `path` there.
2. **The move:** merge the core PR, then on the controller `git pull` and `jarvis up --env <env>`.
   App DNS's release upgrades once, and `up` waits on `platform-configs` before `features` and the
   apps' wirings start.
   - For each app step 3 names (the examples: lan-demo), `up` then waits on `app-<app>-file` until
     step 3's first bullet has run and, for a chart app that had a LAN port, on its HelmRelease
     `app-<app>` until the second bullet has. If the release upgrades before `features` applies the
     new `app-tenant`, it isn't held, and the annotation waits for the app's next apply.
3. **While `up` waits,** in another shell:
   - For each app whose file at its old tag declares `network.ports` or lists targets under
     `egress.lan` (the examples: lan-demo), Flux's apply of the stored App fails: `associative list
     with keys has an element that omits all key fields ["name"]` for `ports`,
     `.spec.network.egress.lan: expected boolean` for `egress.lan`. Delete it, `kubectl -n app-<app>
     delete app <app>`, and its file Kustomization applies the new one within a minute. Meanwhile
     `app-file` refuses every write in that namespace and the grant reconciler may stop the app's
     pods; its volumes stay. Without the delete, `up` holds on `app-<app>-file` for 20 minutes, then
     fails.
   - For each app that had a LAN port, remove the hostname the old `app-lan-name` gave the app's own
     LoadBalancer, `kubectl -n app-<app> annotate service <its Service> coredns.io/hostname-`
     (lan-demo's: `kubectl -n app-lan-demo annotate service lan-demo coredns.io/hostname-`). No
     field manager owns it, so the app's next apply keeps it and `app-tenant` refuses that apply
     (`an app's Service names no hostname`), leaving the old LoadBalancer on its number.
4. **Once `jarvis verify` passes,** delete what Kyverno made before and the new core did not remove.
   Kyverno deletes those allows as it reaches the new policies and the new tags reach each App, so
   this is a check:

   ```sh
   for name in app-internet app-lan-all app-lan app-backups app-ports app-apps app-callers; do
     kubectl delete networkpolicy -A --field-selector metadata.name=$name
   done
   ```

   - A LAN port can go unanswered until the app's next apply makes its own Service ClusterIP and
     `lan-<named port>` takes the number; `verify` warns meanwhile.
5. **Your own scripts and runbooks,** at any time:
   - `jarvis app remove` is a new command, so an installed `jarvis` from an earlier release says
     `unknown command 'app'`: install this release's (`mise exec uv -- uv tool install --force
     git+https://github.com/<owner>/jarvis@<tag>`) before you first remove an app.
   - `jarvis encrypt --app app-<name>` becomes `--folder app-<name> --name
     backups-restic-app-<name>`, and `jarvis init --apps-repo-url` is gone.

## v0.8.7

### Changed

- A feature's objects apply on a stage of their own: each env gets Flux Kustomization `features`,
  after `platform-configs`, applying each listed feature's folder and sealed files as
  `flux-platform`. What a feature changes on a platform object (App DNS's exception to
  `load-balancers`; app hosting's apps door and `OWN_PASSWORD_REPOSITORIES`) stays on
  `platform-configs` as the feature's `patches/` Component. Switching a feature off now removes it
  from the cluster: `flux-prune` holds no object `features` applies to `prune: disabled` but a CRD,
  and App DNS's 4 objects and app hosting's 21 drop the annotation. Only the App CRD stays (each
  feature's contract says what stays under **Turn it off**). Each app's wiring, and each app
  credential's half that mounts it in `restic-apps` and `restic-offsite`, follow `features`;
  `restic-check`'s half stays on `platform-configs`. `jarvis up` and `verify` wait on `features`
  where they waited on `services`.
- Each feature has a row in `jarvis/features.py`: its sealed files, its settings file and the hooks
  core calls while an env lists it. A feature is known while its folder holds a
  `kustomization.yaml`: with one deleted, an env that lists it gets one line, `unknown name`. A
  feature's sealed file counts as read whether or not it is listed, so switching alerts or the
  off-host copy off is one edit, and back on needs no new seal.
- A feature's settings live in its own file: alerts' `alerts_provider` moves from
  `values/cluster-vars.yaml` to `values/alerts.yaml` (optional; default `generic`), held to
  `core/feature/alerts/values.schema.json` by validate and render. App DNS needs none: its address
  is `service_cidr`'s 53rd, and validate and render require `service_cidr` of /22 or larger while it
  is listed, so that address sits in Kubernetes' static ClusterIP band. Neither key is in the
  `cluster-vars` ConfigMap: only the features stage substitutes them, so a platform manifest that
  names one fails Flux's strict substitution.
- The add-on stage is gone: the `services` Kustomization, the `addons:` switch, `addons/` and the
  root source's include of it. User-facing services are hosted apps.
- `flux-identity` lets the Kustomizations the root applies (its tree is render output) and what
  `platform-controllers`, `platform-configs` and `features` apply run as `flux-platform`, where it
  matched an app's wiring by name, path and fields. The `kubeconform` and `policies` checks render
  every chart released as `flux-platform`, where they recognised an app's release by its shape.
- `jarvis init --feature` names each feature's file the owner seals, with its `jarvis encrypt`
  line, among the next steps.
- `jarvis verify` runs core's checks, then each listed feature's through its row. `LAN HTTPS and
  certificate` always fetches the canary at Traefik's address; with App DNS listed, a new line,
  `App DNS names`, checks that the controller resolves `testapp.<dns_suffix>` there, as the LAN's
  DNS forwarding the zone makes it. The hosted-app lines follow app hosting's switch, so they
  print with no app listed, and `--smoke` then WARNs that no app has a pod to copy. Core's backup
  check leaves only the listed apps' namespaces to them: a volume with no ReplicationSource in any
  other `app-` namespace now fails.
- App DNS's host step moves from base-os to `core/feature/app-dns/host.yml`, which `jarvis site`
  runs on every host, told whether the env lists App DNS. With it off, a host that ran it goes
  back on the resolved stub. App DNS's contract gives the order to switch it on and off.
- `jarvis validate` has no `app-hosting` check: it compared each app's wiring with a Python copy of
  core's own template, which `jarvis render --check` already holds to the env's values. e2e now
  proves what that copy stood for, on a cluster: acting as each example app's tenant, its rights are
  the kinds an app ships in its own namespace, and in `flux-system`, `platform-backups`,
  `kube-system` and another app's namespace (where any ClusterRoleBinding shows) nothing beyond what
  an unbound service account holds; `app-tenant` refuses a NetworkPolicy, a RoleBinding and another
  app's namespace even where RBAC would allow them; its Kustomizations and chart release run as it
  from its own sources with no decryption and no substitution but `app_host`; those sources hold
  only its app file and `deploy/`; and the four app policies are bound to deny.
- `jarvis validate` fails a recipient on an env's `.sops.yaml` rule that isn't an X25519 age key
  (`age1…`), such as a post-quantum or plugin key set on the rule by hand and sealed to with `jarvis
  secrets --update-recipients`, which `jarvis secrets --rotate age` would refuse on the day the
  working key is lost.
- A review of a core PR (`agents/review.md`) approves when its only asks are about the PR's
  description, and runs the tests the PR touches rather than the whole suite again when CI is
  green at the head.

### Fixed

- A hosted app turned off as `docs/add-a-hosted-app.md` says no longer leaves its namespace
  Terminating: with its App gone, `app-file` refused every write there, the PVC protection
  controller's and the load balancer's cleanup included. **Turn it off**'s step 2 now takes the
  namespace's label off once its delete has begun, which `app-identity` allows only for a
  namespace being deleted, so the app policies let it go.
- `jarvis up` waits for every HelmRelease in the env's tree to be Ready, a feature's chart and a
  chart app's included, so its `verify` no longer meets App DNS's chart still installing (`FAIL
  Flux Ready`). App DNS's **Turn it on** no longer says to run `jarvis verify` again.
- App DNS's host step restarts systemd-resolved after it points `resolv.conf` at resolved's upstream
  list, not before, so an edge host resolves throughout the switch.
- A commit in a linked worktree of an instance repository no longer re-makes the repository bare,
  and a partial or `-a` commit in its main checkout no longer fails: the pre-commit hook's `jarvis
  validate` inherited git's `GIT_DIR` and `GIT_INDEX_FILE` for the commit, so its git for core's
  cached checkout and the apps checkout acted on the instance's own repository and the index the
  commit makes, as did kustomize's for an app's remote resource. Every git call the CLI makes in a
  repository of its own, and the git kustomize and `flux build` run, now go without the variables
  `git rev-parse --local-env-vars` names but the config ones; the secret scan keeps the hook's, so
  `--staged` still reads the index the commit makes.
- Making an age key with an `age-keygen` older than 1.3.0 fails with its own words (`flag provided
  but not defined: -pq`), not only `age-keygen failed`.
- `jarvis doctor` no longer requires `age`, which core never runs; `age-keygen` stays.
- A `--core` checkout without its CLI names the fix with its venv in the checkout,
  `UV_PROJECT_ENVIRONMENT=<core>/.venv mise -C <core> run deps`, so a shell that exports the
  variable doesn't put it elsewhere.
- `jarvis node update`'s drain names each budget that allows no disruption without a space before
  the full stop.
- An env that follows a core branch runs the branch's tip, fetched into the cache with its `WARN`,
  also when `jarvis` runs from a core checkout on a branch of that name, which ran itself as it
  was, however far behind the tip; `--core` still runs its checkout, now always with `WARN jarvis:
  unpinned run with --core: <env> follows <ref>, whose tip this checkout may not be`.

### Upgrading

An env on v0.8.6 moves straight to this release. An env on v0.8.4 first applies v0.8.5's and then
v0.8.6's **Upgrading** in this file, each release's steps in its own order (step 1 below holds for
their commits too), and moves here once `jarvis verify` passes on v0.8.6. v0.8.6's k3s 1.37
crossing is in `jarvis up`'s `site` step, and Flux applies HelmChartConfig `gateway-api-crd` only
in the step after it, so expect a short run of failed `gateway-api-crd` installs in between, until
Flux has applied it. If `k3s charts deployed` still reads one failed at the end of `up`, run
`jarvis verify` again.

In this order, in the instance repository. The move is the env's core PR (`docs/releasing.md`,
"Move an env to a release"). Step 2's changes fail v0.8.6's `validate`, so make them on that PR's
branch, not before it.

1. **Committing:** until both the `jarvis` you run and the env's pin are at this release, commit to
   the instance repository from the main checkout, with `git add` then `git commit` (no `-a`, no
   paths): the pre-commit hook runs the `jarvis` on PATH, which hands `validate` to the pinned core,
   and an older one of either still runs its git with the hook's `GIT_DIR` and `GIT_INDEX_FILE`.
2. **On the core PR's branch:**
   - Delete `app_dns_cluster_ip` from `values/cluster-vars.yaml`. App DNS's address is now
     `service_cidr`'s network address + 53 (`10.43.0.53` on k3s's default range), and `validate`
     and `render` need `service_cidr` of /22 or larger while App DNS is listed: with a smaller
     range, switch App DNS off first ([Turn it off](core/feature/app-dns/CONTRACT.md#turn-it-off))
     or rebuild the env with a larger one.
   - Delete the `addons:` line from `values/switches.yaml`.
   - Move `alerts_provider`, if set, from `values/cluster-vars.yaml` to `values/alerts.yaml`.
   - A recipient on `.sops.yaml`'s rule that isn't an X25519 key (`age1…`) now fails `validate`,
     such as a recovery key made with a bare `age-keygen`: replace it the way
     [Recovery](docs/secrets.md#recovery) 5's last sentence replaces the recovery key.
   - Run `jarvis render --env <env>`, commit and push.
3. **Sealed Secrets:** the move keeps one on the cluster only if its file carries
   `kustomize.toolkit.fluxcd.io/prune: disabled`, which v0.8.6's docs told you to put on the two
   you seal yourself and `jarvis secrets` puts on what it makes. The annotation is in the clear:
   `grep -L 'kustomize.toolkit.fluxcd.io/prune: disabled' <file>` lists a file without it. Check
   `envs/<env>/secrets/alerts-notify.sops.yaml` and `backups-offsite.sops.yaml` while their
   features are listed, and each app's
   `envs/<env>/secrets/app-<name>/backups-restic-app-<name>.sops.yaml`. One without it is deleted
   at the move and made again a moment later, which fails what reads it in between: step 4 says
   when to move. None needs the annotation any more; one that carries it stays on the cluster
   after its feature is switched off, until deleted by hand.
4. **The move:** merge the core PR, then on the controller `git pull` and `jarvis up --env <env>`.
   - With App DNS listed, `site` restarts systemd-resolved once on each edge host: App DNS's host
     step moved out of base-os and its drop-in's comment line changed.
   - `platform-configs` keeps every feature object that carries `prune: disabled` (App DNS's, app
     hosting's, the App CRD and step 3's Secrets), and `features` takes them over and drops the
     annotation, so App DNS and the apps don't restart. It deletes the rest once and `features`
     makes them again a moment later: the Provider and the Alert, Certificate `wildcard-apps`,
     Service `restic-apps`, the revoker's ConfigMap and CronJob, and CronJob `restic-offsite`.
   - Service `restic-apps` comes back with a new ClusterIP, so a mover mid-backup fails one run,
     and a copy Job running when its CronJob `restic-offsite` is deleted goes with it: move
     outside `backup_schedule` (in `time_zone`) and the copy's 04:00 run.
   - If your `app_dns_cluster_ip` wasn't that address, `HelmRelease/k8s-gateway` can't change its
     Service's ClusterIP in place, and `up` waits on it: delete Service
     `platform-app-dns/k8s-gateway` once, and the release makes it again.
   - In the first minute `platform-configs` may fail one build (`core/feature/<name>/patches: no
     such file or directory`) while the root source still includes the old core; its retry passes.
5. **Once Flux has applied this release:** a hosted app's namespace that an earlier removal left
   Terminating, once its App is gone, is freed by the `kubectl label namespace app-<name>
   hosting.jarvis.io/app-` that [Turn it off](docs/add-a-hosted-app.md#turn-it-off)'s step 2 runs,
   as the cluster admin. `up`'s `verify` fails `backup freshness` on such a namespace's volume
   (`no ReplicationSource`) until it is freed: run `jarvis verify` again after.
6. **Your own scripts and runbooks,** at any time:
   - A script that ran `jarvis site --tags base-os` to take edge hosts off the resolved stub runs
     `jarvis site --tags resolved`.
   - A script that waits on Kustomization `services` waits on `features`.
   - `python -m jarvis.env.validate --only app-hosting` is refused: the check is gone.
   - A script that reads `jarvis verify`'s output: with App DNS listed there is a line `App DNS
     names`, and the hosted-app lines print with no app listed. One that reads `jarvis up`'s
     output: `PASS up: every Flux Kustomization is Ready at <revision>` now says `every Flux
     Kustomization and HelmRelease`.

## v0.8.6

### Changed

- The rules for agents working on core (`agents/coding-agents.md`, `agents/review.md`) say what the
  project now does: one batch open at a time, one writer per branch, a named test env for host
  changes, inform rather than refuse, no vacuous test passes, and a view with alternatives from
  every session; a review gains questions on needless refusals and on tests that can't fail.
- `jarvis verify` judges each backup by the status VolSync and Kubernetes publish, and runs no cron
  parser of its own:
  - a ReplicationSource is stale once now is past its `nextSyncTime` by more than the gap from
    that sync's start, which on an even schedule is VolSync's own deadline; verify no longer
    reads `time_zone`. A stale or failed source names its latest mover's result and the last
    line of its log;
  - a paused source fails at once, synced or not, and one its claim's `backup: paused` pauses
    names the `kubectl annotate` that lifts it, where it passed until stale. A first sync fails at
    once when its mover failed or VolSync reports an error (a missing `restic-<pvc>`, say), and
    a day after it started, or after its source was made if it never started, where it failed
    after one interval;
  - `etcd-snapshots`, `restic-check` and `restic-offsite` fail once their latest scheduled run
    ends without success, naming its Job's logs, where they failed up to an interval (12 hours
    for the weekly check) later; a run in progress passes, and a suspended CronJob fails with its
    resume. A schedule that never fires (30 February), or one Kubernetes stops starting after a
    success, passes, where it failed one interval on; nothing in a CronJob's status says when its
    next run is due.
  - each next step it prints runs kubectl on the env's kubeconfig.
- A state that needs nothing yet passes with a note in brackets, where it warned: a source's
  first sync pending or running, a backup CronJob's first run due (its schedule named) or
  running, and a hosted app's volume its app file declares `backup: false`. A standing check
  now warns only of what a hosted app the env no longer lists left behind.
- `jarvis verify` reads the rebuild hold first, and its line, like the drill's refusal, says to
  run `jarvis restore --all --env <env>`.
- `jarvis verify` has a new check, `k3s charts deployed`: it fails each chart k3s installs (Traefik,
  its CRDs) whose latest Helm release isn't `deployed`, and names the chart's Job, whose logs say
  why. Under `failurePolicy: retry`, which core's HelmChartConfigs keep, a failed upgrade's Job
  completes and the HelmChart doesn't read Failed, so verify passed while k3s retried it every few
  seconds. Its HTTPS line prints openssl's `issuer=` once: `PASS LAN HTTPS and certificate
  issuer=…`.
- `jarvis restore` runs no pod of its own to bind an unbound PVC: its ReplicationDestination
  places VolSync's mover where the PVC's workloads run, or on `--node`, and the mover, the claim's
  first consumer, binds the volume there. A workload's `nodeSelector` becomes a node-affinity term,
  since the mover takes none, and its PriorityClass is not carried, since admission lets VolSync's
  pods in as VolSync's. The "PVC did not bind" and "binder pod did not exit" failures go; a mover
  that can't be placed shows as the destination not finishing.
- Core's and app hosting's backup enrollment make Secret `restic-<pvc>` for an unbound PVC too,
  and its ReplicationSource once it binds, so a restore's mover can read the repository before the
  claim has a volume.
- App hosting's `pvc-backup-app` takes its conditions, the hold, its Secret, its source and when
  each is made from core's `pvc-backup`, and the apps rest-server takes core's image, both through
  app hosting's Component: an edit to core's changes both, and there is one rest-server pin.
- `jarvis restore`'s pause wait names what it still waits on (no source, an unpaused one, its
  mover, a pod that mounts the claim, or no `restic-<pvc>`), and a destination that does not
  finish prints its conditions and latest mover. The drill's waits on its writer, reader and
  etcd pods and on its fresh backup print what they showed when they time out, before cleanup
  deletes them.
- `jarvis restore` always runs kubectl, and prints its undo plan, with the env's kubeconfig.
- `etcd-snapshots` reads its repository's config without a lock, so a manual run started while
  the schedule prunes no longer exits 11.
- `jarvis verify` judges whether core runs, not only whether Flux applied it:
  - a new check, `core workloads available`, runs `kubectl rollout status` on each Deployment,
    StatefulSet and DaemonSet in a namespace labelled `jarvis.io/layer` `platform` or
    `feature`, giving each one not rolled out 5 s. Where kubectl fails, the check fails, naming
    the workload with kubectl's own lines (`Waiting for deployment "<name>" rollout to finish:
    …; error: timed out waiting for the condition`): a workload whose current spec hasn't
    rolled out, with fewer available pods than it wants (ready ones, for a StatefulSet), or
    past its progress deadline. kubectl refuses one that updates `OnDelete`, so that fails too;
  - `nodes Ready` fails a node whose kubelet has not renewed its Lease within the Lease's
    duration, naming since when, and a node that runs another k3s release than the env pins,
    naming `jarvis up --env <env>`. The boot gate goes: verify no longer prints
    `FAIL too freshly started to judge` and skips every check, and its `kubelets reporting`
    line goes, its failures now under `nodes Ready`;
  - `node roles and enablelb` names a role label whose value is not `"true"`, where it printed
    two equal lists.
- `jarvis up` runs what the checkout holds, and assumes a difference from Git is intended: its
  `pushed` step goes, so a checkout with commits or changes that `flux_git_ref` lacks no longer
  stops it (`REFUSE up: …`), and `PASS up: Flux reads what this checkout holds` goes with it. Its
  wait fetches what Flux reads, the tip of `flux_git_ref` at `flux_git_repo_url`, into a folder of
  its own, and waits for the Kustomizations that commit applies, not this checkout's; when it
  can't, it names git's reason: `FAIL up: cannot read <ref> from <url>: <git's first line>`.
- `jarvis verify` and `up`'s wait read the root source as current only once it holds what each
  source it includes has now, so right after a core move they no longer pass on the old core's
  content: `GitRepository flux-system/flux-system: has not included core's artifact <revision>
  yet`, and each Kustomization that reads it says its source is not current. Where an include
  is itself behind, or missing from the cluster, the line says so: `its include core is not
  current: <why>`, or `its include <name> is not listed`.
- `jarvis up` asks Flux to reconcile a Kustomization that is Ready but hasn't applied its source's
  newest artifact, once each time the source archives one, the root first, rather than waiting up
  to its 10-minute interval. Its wait prints `up: waiting on <names>` whenever that set changes,
  stops after three failed kubectl reads in a row (`FAIL up: kubectl with <kubeconfig> cannot
  read Flux's objects at <server>, 3 times in a row: <kubectl's reason>`), and its timeout line
  ends with kubectl's last error when its last read failed.
- `platform-controllers` sets `wait: true` in place of its list of three health checks, so it is
  Ready only once everything it applies is, the Flux Operator's HelmRelease included.
- age is 1.4.0, whose `age-keygen` makes a post-quantum hybrid key (`age1pq1…`) unless told
  otherwise. Core's key checks and the Flux Operator role read only the X25519 kind (`age1…`), so
  `jarvis init`, `env add`, `secrets --add-recovery-key` and `--rotate age` ask for it
  (`age-keygen -pq=false`), as they got it before. A key made by hand for `--recovery-recipient`
  or [Recovery](docs/secrets.md#recovery) step 3 takes the same flag, and a refusal of another
  kind of key says so.
- A k3s pin more than one minor above a node's k3s, or below its minor, gets a `WARN` from
  `site.yml`'s opening play, in check mode too, that names the risk and the new runbook
  [Roll back k3s](docs/backups.md#roll-back-k3s), and the run goes on: `WARN <node> runs k3s
  <release>, and the env pins <release>, which skips a minor: …`. The next minor, or a patch
  either way, says nothing.
- Before k3s moves to another release, a running server takes an etcd snapshot,
  `pre-<release>-<node>-<time>`, on the release it leaves. After a restart, each node, the agents
  one at a time, waits up to 5 minutes for its Node to be Ready on the pinned release. A node that
  isn't stops the run, so no later node changes: `<node> is not Ready on k3s <release> 300 s after
  k3s started, so no later host was changed. Read journalctl -u <unit> on it.`
- The server takes the first snapshot of a cluster whenever the run started k3s, not only when
  the snapshot folder is empty, so a cluster rebuilt over an old cluster's snapshots gets one of
  its own.
- The k3s role writes `/etc/jarvis/env` after the sealed token's refusals, which say nothing was
  changed.
- `site.yml`'s opening play warns of a node that is not Ubuntu on a release core supports
  (`ubuntu_releases` in `infra/ansible/group_vars/all.yml`: 26.04), and goes on: `WARN <node> runs
  <distribution> <release>; core supports Ubuntu 26.04. Going on.`
- base-os refreshes apt's package lists only when they are older than a day, so an Ubuntu mirror
  that is down stops no `jarvis site` whose packages are installed.
- `jarvis node update [--limit <hosts>] [--check]` installs each node's pending OS updates
  (apt's safe upgrade, from the release's security and updates pockets, removing nothing), then
  reboots a node with a pending reboot, or restarts k3s where `k3s certificate check` shows a
  certificate inside its renewal window, which renews it. It goes one node at a time, agents
  first, and stops at the first failure. With more than one node, it drains each first; a drain
  refused by a PodDisruptionBudget stops the run after about 2.5 minutes of tries, and one with a
  pod still terminating after 5 minutes, naming each budget that allows no disruption. Each node
  must be Ready from its new boot, on whatever k3s release it runs (it installs no k3s), and
  `jarvis verify` must print no `FAIL` line it didn't print before the first node (it runs once
  first), asked again every 15 s up to 40 times, before the next; a `FAIL` that reads as it did
  before gets `WARN jarvis verify still fails after <node> as it did before the first node:
  <checks>. Going on: …`.
  After a certificate restart the boot is the same, so its Ready can be from before the restart,
  and `jarvis verify` alone judges the node. A single node that is also the
  controller can't wait for its own reboot: it reboots a minute after the run, which ends there,
  and you run `jarvis verify` once it is back. Among other nodes, the controller's own node gets
  `WARN <node> is this controller and needs a reboot, which would end this run while other nodes
  wait: its updates are installed, and it is neither drained nor rebooted. Going on with the other
  nodes. …`, where the run stopped there, and you reboot it after the run. It then copies the
  kubeconfig again. `--check` lists each node's pending updates and whether it needs a reboot.
- `jarvis verify` warns before its checks once the kubeconfig's client certificate has under 30
  days left: `WARN kubeconfig: its client certificate expires on <date>: run jarvis node update
  --env <env>, which renews it and copies <kubeconfig> again`.
- `jarvis node prep`'s host steps are one Ansible play, `infra/ansible/prep.yml`, after
  `ssh-copy-id` gives the login user your key. The play installs python3 if it is missing, sets
  the hostname, makes the Ansible user with your key and passwordless sudo, and reports the node's
  address. Ansible asks for the sudo password as `BECOME password:`, and only when the login user
  needs one; `ssh-copy-id` asks for its login password while key login doesn't work yet. A node that
  reports no primary address gets a `WARN`, and prep goes on, where it stopped. prep no
  longer installs `openssh-server` or `sudo`, which a node it can log in to and `sudo` on has.
  It keeps the recorded host keys the node still offers rather than asking to replace them; it
  still asks before replacing a key the node no longer offers.
- `local_path_data` takes any absolute path, as `backup_path` does. On a `data_disk` host,
  node-disk warns of either one that isn't a folder under the data mount, the mount itself
  included, or that is on another mount, and of entries on the mount that aren't Jarvis data,
  and goes on (`WARN backup_path (<path>) is not a folder under <mount>. Going on.`), where it
  refused the last two. An empty mount on a node where k3s has run is still refused, where a data
  path is under it.
- A new cluster's Flux Operator chart is installed from the controller, with the Helm `mise.toml`
  pins, on the env's kubeconfig, and pulled by the digest core's `oci-repository.yaml` pins, as the
  Git HelmRelease reconciles it. The node no longer downloads its own Helm: `helm_version`, its
  sha256 and the Helm CLI's approval in the dependency dashboard go. The install takes the fields
  helm-controller holds, so [Recovery](infra/ansible/README.md#recovery)'s step for an unusable
  operator Deployment (delete it, then `jarvis site --tags flux-operator`) works; under Helm 4 it
  failed on a conflict with helm-controller. `--tags flux-operator` writes the kubeconfig first.
- `flux-system/sops-age` holds the env's working key alone (its rule's first recipient), never the
  recovery key, wherever the key file holds it. A key file without the working key, the recovery
  key alone included, is refused, naming the key and `jarvis secrets --rotate age`. An existing
  `sops-age` that holds another key beside the working key, or that lacks the key file's, gets a
  `WARN` naming its Recovery step and is left as it is, where a different one was refused.
- The flux-operator role sets `flux-deploy-key`'s `known_hosts` to `flux_known_hosts` on every run,
  which needs no age key, so a host key GitHub rotates reaches a running cluster.
- Each refusal in core's Ansible shows its message: the asserts that set `no_log` (the age key's
  file and identity, the deploy key, the kubeconfig) printed only their names in the JSON result.
- An age key file that is not mode `0600` and the runner's gets one `WARN` a run, from the opening
  play, naming the file and the `chmod`, and the run goes on, where the k3s and Flux Operator
  plays refused it.
- The kubeconfig play refuses a node with no `/etc/rancher/k3s/k3s.yaml`, naming the k3s play,
  where the hidden read failed; its rewrite refusal names the file and the server line.
- The opening play checks core's FluxInstance and the env's `flux/sync.yaml` apart, and refuses
  a missing one only on a new cluster, whose control plane has no k3s yet; a missing `sync.yaml`
  names `jarvis render --env <env>`, then commit and push. On a running cluster, a missing one gets
  a `WARN`, once, and the run goes on: Flux reads its sources from Git, and only a cluster Flux has
  never bootstrapped stops at the file.
- An env that follows a core branch (`core_git_ref: refs/heads/<branch>`) runs the branch's tip,
  from a cached checkout as a tag does, with `WARN jarvis: <env> follows <ref>, not a tag: running
  its tip, <commit>`, where every command refused it; each tip is set up once in the cache. An env
  with no `core_git_repo_url` runs its tag from the cache with a `WARN`, and is refused only when
  the tag must be fetched.
- `jarvis` in a folder git cannot read, or in no git repository, runs in the nearest folder above
  that holds `envs/`, with `WARN jarvis: git cannot read <folder> (<git's line>); going on in
  <instance>, which holds envs/`, where it stopped with exit 2.
- Both need the release the command runs to have them: an env pinned to an older release still
  stops in that release's CLI, as does a branch whose tip predates them.
- `jarvis --version` names an env that follows a branch as `<env> follows <ref>`, where it printed
  the refusal.
- `jarvis --core <checkout>` on a checkout that isn't set up says to run its deps task, `mise -C
  <checkout> run deps`, where it said to delete the checkout and run again, which suits only the
  cache's.
- Core's k3s is v1.37.3+k3s1 (Kubernetes 1.37), the next minor from v1.36.5+k3s1, so `jarvis up`
  moves each env that doesn't set its own `k3s_version`, taking the etcd snapshot
  `pre-v1.37.3-k3s1-<node>-<time>` first. v1.37.3 bundles Traefik 3.7.19 (chart 42.4.1), and
  installs the Gateway API CRDs (v1.7.0, standard channel) from its own `gateway-api-crd` chart,
  which takes over the ones its `traefik-crd` chart installed. Core turns that chart's
  `forceConflicts` off (`kube-system/HelmChartConfig gateway-api-crd`): as k3s sets it, Helm 4
  refuses the take-over and every upgrade of the chart, and k3s retries every few seconds, each
  try writing a release Secret of about 900 KB. Core's Traefik values are unchanged. The kubectl
  the jarvis CLI runs is 1.37.3, on k3s's minor.
- Core's HelmChartConfigs keep k3s's `failurePolicy: retry` for their charts. A HelmChartConfig
  defaults it to `reinstall`, which overrides the chart's, so a failed Traefik upgrade uninstalled
  Traefik, and both doors with it, before installing it again.
- A `gpu` host with no NVIDIA device gets a `WARN` from the opening play, and the run goes on.
- [Move an env to a release](docs/releasing.md#move-an-env-to-a-release) ends with `git pull`,
  then `jarvis up --env <env>`, which applies the host side and waits for the cluster, rather than
  a wait for `jarvis verify`.
- `jarvis validate`'s secret scan warns where it failed, and scans what is there: a shallow clone
  as the history it holds (`WARN secret-scan: <folder> is a shallow clone, so its history before
  its oldest commit was not scanned; git fetch --unshallow scans it`). A secret it finds still
  fails. Core's own `ci/checks/secret-scan` also scans a folder git cannot read as its files
  (`WARN secret-scan: only the files in <folder> were scanned, not its history or what is staged,
  since git cannot read it: <git's line>`), as `jarvis validate` now does too.
- A run of Ansible (`jarvis site`, which `jarvis up` runs) prints `CryptographyDeprecationWarning:
  DSA is deprecated and support will be removed in a future release` once, from Ansible's own
  ssh-agent module under cryptography 51.0.0. Core uses no DSA key, and the run is unchanged.

### Upgrading

An env on v0.8.5 moves straight to this release. In this order, in the instance repository; the
move is the env's core PR (`docs/releasing.md`, "Move an env to a release").

1. **Before the move:** a recovery key you make by hand takes `age-keygen -pq=false`. v0.8.5's
   step 5 below says bare `age-keygen`, which from age 1.4.0 (core's pin) makes a post-quantum key
   (`age1pq1…`), the kind core doesn't read: `--recovery-recipient` refuses it. One already on
   `.sops.yaml`'s rule is replaced the way [Recovery](docs/secrets.md#recovery) 5's last
   sentence replaces the recovery key.
2. **The move:** merge the env's core PR, then on the controller `git pull` and
   `jarvis up --env <env>`. It crosses k3s 1.36 to 1.37 on each node that doesn't set its own
   `k3s_version`, after the etcd snapshot `pre-v1.37.3-k3s1-<node>-<time>` (the way back is
   [Roll back k3s](docs/backups.md#roll-back-k3s)), and ends with `jarvis verify`. An env that
   sets `k3s_version` with `k3s_sha256` stays on its own: move it one minor at a time, since a
   pin that skips one gets a `WARN`.
3. **Once `jarvis up` passes:**
   - An env recovered with its recovery key (Recovery 1 in `docs/secrets.md`) holds that key in
     `flux-system/sops-age` too, and `jarvis site` warns of it: Recovery 5 there takes it out.
   - The first control-plane node's `/usr/local/bin/helm` is no longer used; `sudo rm
     /usr/local/bin/helm` there removes it.
4. **Your own scripts and runbooks,** at any time:
   - A script that reads `jarvis verify`'s output: a first run's line is `PASS <check> (<note>)`,
     not `WARN`, and a backup `FAIL` line carries its next step after a semicolon. A
     `k3s charts deployed` line follows `core workloads available`, the HTTPS line has one
     `issuer=`, and `kubelets reporting` and `FAIL too freshly started to judge` are gone. A
     script that reads `jarvis up`'s output no longer sees `PASS up: Flux reads what this
     checkout holds`.
   - `jarvis node prep` needs `ssh-copy-id` and `ssh-keyscan` on the controller (OpenSSH's, in
     `/usr/bin` on Ubuntu and on macOS), and names either one that is missing before it changes
     anything.

## v0.8.5

### Changed

- Core's OCI charts (cert-manager, Kyverno, the Flux Operator, App DNS's k8s-gateway) are pinned
  by digest beside their tag. Flux pulls the digest, so a tag pushed again at its registry
  changes no env until a core PR moves both, and Renovate moves both in one PR. `jarvis validate`
  renders each chart from that digest, and refuses an OCI chart source without
  `spec.ref.digest`. VolSync's chart comes from a Helm repository, which has no digest, and stays
  pinned by its exact version.
- `jarvis validate` checks Gateway, HTTPRoute and HelmChartConfig (kinds k3s ships) against
  schemas in core, so it no longer asks raw.githubusercontent.com for them on every run.
- An instance's Renovate opens each env's pins (its core tag, k3s, each app) in PRs of that
  env's own, on branches `renovate/<env>-…` with titles ending `(<env>)`, so one env can move
  before another. The instance workflow and the preset move together in one PR of their own.
- Renovate writes `k3s_sha256` with `k3s_version`, in core's k3s PR and in an env's, from the
  release's `sha256sum-amd64.txt`. The pin is named `k3s_version` in Renovate's PRs and in the
  dependency dashboard, where it was `k3s-io/k3s`.
- What core's Renovate merges on its own waits until its release is three days old, where the
  datasource gives a release time (PyPI, GitHub, Docker Hub). Charts and images on ghcr.io,
  quay.io and codeberg.org have none and don't wait, and nor do VolSync's chart and the Kyverno
  CLI, so their groups still move in one PR. `uv.lock` takes no package released in the last
  three days (uv's `exclude-newer`), so a lock refresh waits too, and so does every PyPI update,
  a major or a 0.x minor included, since a sooner one could not lock.
- App DNS's chart and image move in one Renovate PR when both have a release, as do VolSync's
  chart and images. App DNS's image is often released before its chart, so it may still move alone.
- The jarvis package builds with uv's own backend (`uv_build`), so installing it at core's uv
  fetches nothing outside `uv.lock`. Its package version is always `0`: `jarvis --version` names
  the release, from the install record, and `uv tool list` shows `0`.
- `jarvis validate`'s Flux identity rules are ValidatingPolicy `flux-identity`, beside `flux-prune`
  in `jarvis/checks/git-rules.yaml`, and report under `policies`: validate prints six lines, not
  eight. They now read every object the env applies, its charts' included: a chart that binds
  `system:authenticated`, or an account it puts in `flux-system`, cluster-wide fails validate.
  Three rules go: a health check may name another namespace, as Flux allows; an object's account
  need not be declared in the env's tree (Flux reports a missing account as not Ready, which
  `verify` reads); and a Kustomization's path may declare an account (`app-tenant` refuses a
  tenant's ServiceAccounts and RBAC at admission).
- `jarvis encrypt --app` refuses a manifest that names another namespace with
  `metadata.namespace must be platform-backups`, where it said
  `metadata.namespace must match --namespace`.
- `jarvis env add` gives the new env keys of its own, as `jarvis init` does for the first: a
  working key at `~/.config/sops/age/<env>.txt` unless `--age-key-file` names another, a recovery
  key printed once (or `--recovery-recipient`), and its own `.sops.yaml` rule. It no longer
  reuses the first env's keys, so no env's key opens another's secrets. It refuses a key another
  env holds, and an exported `SOPS_AGE_KEY_FILE` that names another file, before it writes.
- `dns_suffix` takes two or more labels and nothing under `.local`; `core_git_repo_url` takes no
  trailing slash. `jarvis init` and `env add` hold the values they would write to the schema
  before their first write, so `--domain lan` no longer leaves a half-made repository.
- `jarvis validate` prints `SKIP <check>: env-schema failed` for every check that reads the env
  once env-schema fails, instead of repeating its problem as Flux's or the render's; the secret
  scan still runs. A missing bootstrap or feature sealed file names the command that makes it.
- A refused `jarvis render` names the env's own file, not its working copy's.
- The secret scan fails a folder git cannot read and a shallow clone, shows each finding
  (redacted), and also reads what is staged. The pre-commit hook runs `jarvis validate` for a
  commit that touches no env too (the first env's), so every commit's staged files are scanned
  once that env pins this release. `jarvis doctor` replaces a hook whose second line is an older
  release's mark, edits to it included, and leaves any other hook, with a WARN.
- An app's `deploy/` builds with remote resources off, as the cluster builds it: git takes no
  transport and HTTP goes to a proxy that refuses it. A loopback address (`localhost`,
  `127.0.0.1`) is still fetched, since Go sends none to a proxy.
- A tool's failure is one line that names what failed and the tool's own reason, not a
  traceback or a bare `FAIL`:
  - a failed sops run (`jarvis encrypt`, `secrets`, `init`, `env add`) prints
    `FAIL <command>: sops could not encrypt <file>: <sops's reason>` and exits 4;
  - `jarvis encrypt` names a manifest it cannot read, or one that is not YAML (its line and
    column, never its text);
  - a core release the cache cannot fetch names the tag, the URL and `core_git_ref`, and a failed
    `mise run deps` keeps the reason from its first error line on;
  - `jarvis age-key-check` says why it fails (the key file missing, not a file, not yours or not
    mode `0600`, no secret to open, no sops that runs, or the key does not open it), and never
    sops's words;
  - `jarvis doctor` gives git's reason when it cannot read `flux_git_repo_url`, and says so when
    the forge gives no answer in 60 s;
  - a missing tool is named: `<tool> is not on PATH (run jarvis doctor)`.

### Removed

- The add-on machinery, written ahead of any add-on: validate's `addons` check, slots, the
  add-on rules in env-schema, `addons/<name>/verify.py` and `jarvis encrypt --namespace`, with
  `docs/add-an-addon.md`. The add-on stage stays: the `services` Kustomization and the `addons:`
  switch, which still refuses a name core doesn't hold. The contract comes with the first add-on.

### Fixed

- `docs/backups.md`'s restic password rotation seals the new password with
  `SOPS_AGE_KEY_FILE=<age_key_file> sops set`: a bare `sops set` looks for sops's default key
  file, which an env with its own key doesn't use.

### Upgrading

In this order, in the instance repository. The move is the env's core PR (`docs/releasing.md`,
"Move an env to a release").

1. **Before the preset moves:**
   - An instance Renovate rule that names k3s with `matchDepNames: ["k3s-io/k3s"]` switches to
     `matchPackageNames`, which works under both presets: this one names the dep `k3s_version`.
   - An instance with more than one env: the first core PR to this release still comes from the
     old preset, which moves every env, the CI caller and the preset in one PR. To move the envs
     apart, leave it unmerged and first merge a PR that moves only `renovate.json`'s `#<tag>` to
     this release. Renovate then reads this preset, closes its grouped PR and opens one per env,
     each changing only its env's folder, and one for the CI caller, which may merge before or
     after any env's: the instance workflow checks each env with the core that env pins. A hold
     rule the old preset suggested (`enabled: false` on `envs/<env>/**`) can go: that env's PR
     waits unmerged instead.
2. **Before the env moves:**
   - A `dns_suffix` of one label or under `.local` fails validate, so the env's core PR stays
     red: pick a new zone, then rebuild the env (its CA is constrained to the old one).
   - A `core_git_repo_url` ending in `/` fails validate, and Renovate reads no core pin from
     it, so no core PR opens for the env: drop the slash first, then run `jarvis render`.
   - An env that sets its own `k3s_version`: keep `k3s_sha256` after it in
     `values/cluster-vars.yaml`, or Renovate's k3s PR fails to update the file.
   - A job or clone that runs `jarvis validate` fetches the whole history (`fetch-depth: 0`):
     once the env pins this release, its validate (in CI, `jarvis up` or the pre-commit hook)
     fails a shallow clone. Core's instance workflow already does.
3. **The move:** merge the env's core PR, then wait until `jarvis verify` passes on this release.
   No role changes, so the `jarvis up` after it changes nothing on the nodes.
4. **Each clone of the instance repository:** run `jarvis --env <env> doctor`, naming an env that
   pins this release (`jarvis up` runs it in its own clone). It replaces the pre-commit hook an
   older release installed, edited or not, with this release's, which also checks a commit that
   touches no env. `doctor` for an env on an older release leaves either hook as it is.
5. **An env that `jarvis env add` made before this release,** once `verify` passes: it shares the
   first env's keys, and its cluster's `sops-age` holds the first env's working key. To split it:
   copy the shared key file to `~/.config/sops/age/<env>.txt`, point the env's `age_key_file` at
   it (and unset an exported `SOPS_AGE_KEY_FILE`, which overrides every env's), run
   `jarvis secrets --env <env> --rotate age`, replace the recovery key on its rule in `.sops.yaml`
   with a new one's public key (`age-keygen`, kept offline), and run
   `jarvis secrets --env <env> --update-recipients`. Then take `docs/secrets.md`'s steps after
   `--rotate age`: commit and push, apply the new working key to the cluster, and once Flux is
   Ready delete the shared identity's lines from the new file. Then rotate the first env's working
   key the same way, since the second env's cluster and its backups held it, and delete the shared
   key file from any controller that runs only the second env. The second env's old values stay
   readable in git history with the first env's keys.
6. **Your own scripts and runbooks,** at any time:
   - `python -m jarvis.env.validate --only flux-identity` is `--only policies`; `--only addons`
     goes with its rules.
   - `jarvis encrypt --namespace` is gone: it sealed only into an add-on's folder.
   - A script that reads `jarvis age-key-check`'s output reads its exit status, or the first
     word: a `FAIL` line now carries its cause.

## v0.8.4

### Changed

- `jarvis site` hands Ansible what validation resolved, as one extra-vars file: the env's
  cluster-vars with the schema's defaults, the instance, the working age key's path and the env's
  `.sops.yaml` recipients. The roles no longer work these out or restate the schema's defaults
  and checks, so an `ansible-playbook site.yml` run by hand with `-e @cluster-vars.yaml` stops
  at the first value it lacks. Run `jarvis site`.
- `flux_known_hosts` defaults to GitHub's published key in the schema, where the flux-operator
  role kept it. For an `ssh://` root on another host without it, `jarvis validate` now prints
  `flux_known_hosts holds no key for <host>, the host of flux_git_repo_url`.
- A `lan-port` grant may take 5001/TCP and 51820-51821/UDP: core turns on neither k3s's
  embedded registry nor flannel's WireGuard backend, so nothing on the node holds them.
- `jarvis restore` finds VolSync's mover Job by its controller owner, the ReplicationSource,
  rather than by working out VolSync's Job name.
- An instance's Renovate reads `values/cluster-vars.yaml` and `values/apps.yaml` as YAML (core's
  preset now uses JSONata managers), so it finds the core pin whatever the order of
  `core_git_repo_url` and `core_git_ref`, and takes no pin from a comment. It opens the same PRs.
- `jarvis init --with-examples` sets `apps_git_repo_url` to the repository
  `jarvis/kit/examples-apps.yaml` names, not a `jarvis-apps` beside core's URL.
- `jarvis validate` and the app-check Action hold each app folder to app hosting's own admission,
  run by the Kyverno CLI as the app's tenant applies it (`app-priority`, then `app-tenant` and
  `app-file`, with the App as the param), and the App to its CRD with kubeconform. Each problem
  is the policy's or kubeconform's own message, one per policy and object. `app-grants` (the
  env's grants) stays the cluster's, as before.
  - Now passes, as on the cluster: a `deploy/` object that sets `metadata.namespace` (Flux puts
    it in `app-<name>`), and a workload with another `priorityClassName` (`app-priority` sets
    `hosted-app`).
  - Now refused, as on the cluster: a `deploy/` file that uses a variable other than
    `${app_host}` (Flux's strict substitution).
  - Now refused only by the API server, when Flux applies the App: `network.egress.lan` naming
    both `all` and a target (the CRD's CEL rule, which kubeconform does not run).
- `app-file` refuses an app Service that is not ClusterIP or LoadBalancer, or that sets
  `externalIPs`, where `app-grants` did; the cluster's refusal now names `app-file`.
- The app-check Action installs flux, kubeconform and kyverno at the core pins.
- Both rest-servers (`restic`, `restic-apps`) are probed on `/healthz`, which needs no login, not
  on their open port, so one that takes connections but stops answering leaves its Service and
  restarts. Each restarts once when an env moves.
- Nodes' unattended-upgrades removes the kernels apt no longer needs, and nothing else, so old
  security kernels no longer fill `/boot`. A node gets it at its next `jarvis site`, which
  `jarvis up` runs.
- Core's lock file maintenance PR merges on its own once green, overnight Pacific, like its patch
  PRs, and can open any night instead of once a week.

### Upgrading

- Nodes change. Once `jarvis verify` passes on v0.8.4, `git pull` the instance repository, run
  `jarvis site --env <env> --check` to see each node's `/etc/apt/apt.conf.d/50unattended-upgrades`
  change, then `jarvis up --env <env>`. No value changes for `jarvis site`'s extra-vars file:
  each default the roles kept, `flux_known_hosts` among them, is now the schema's, with the same
  value.
- In your own scripts and runbooks, `ansible-playbook site.yml -e @cluster-vars.yaml` is
  `jarvis site`.

## v0.8.3

### Changed

- Each command's help names it (`usage: jarvis render …`) and no longer lists `--env`, which is
  still taken as before; its errors start `jarvis <command>:`. `jarvis help <command>` shows that
  command's help, and `init --help` and `env add --help` name `--core-url` and `--core-ref`.
  `jarvis node prep <host>` is unchanged.
- `jarvis secrets --rotate-restic` is `jarvis secrets --new-restic-password`, which is what it
  does: it mints a new password for a lost `backups-restic` file, and that password opens no
  existing repository. The restic rotation is still `docs/backups.md`'s procedure.
- `jarvis restore` no longer reads `AS_OF` from the environment; `--as-of` is the one way.
- `jarvis init` and `env add` write no `$schema` editor hint at the top of each values file. It
  named the release `init` ran from, and nothing moved it. A hint in an existing file is a
  comment: delete it or leave it.
- `python -m jarvis.render.apps`, `jarvis.render.cluster_vars` and `jarvis.render.switches` no
  longer run: `jarvis render` writes the whole `flux/`, where `jarvis.render.switches` wrote part of it.
- `jarvis validate` holds every env to what `jarvis init` and `env add` make: `values/switches.yaml`,
  the sealed `k3s-token`, `cert-manager-ca` and `backups-restic`, one `.sops.yaml` rule, and each
  feature's, add-on's and app's sealed files. It no longer checks less for an env with no sealed
  file. `jarvis node prep` runs that whole check before it touches the host, not a lighter one.
- `APPS_REPO` must be a git checkout holding each pinned tag, as the one the CLI fetches is: every
  app is read at its tag, never as the folder holds it.
- `jarvis restore` and `jarvis drill` run the restic image that `etcd-snapshots.yaml` names in the
  env's pinned core. Restore no longer reads the live CronJob, and neither checks the image's shape.
- The `addons` check no longer guesses an object's scope from its kind; the tenant's namespaced
  Roles keep an add-on from anything cluster-scoped.
- `age_key_file` is required, with no default: `jarvis init` writes the path of the key it used,
  and `jarvis env add` the first env's. `SOPS_AGE_KEY_FILE` still overrides it, in `doctor` too,
  and `init` and `env add` refuse when it names another file than the one they would record.
- `jarvis validate` checks that `jarvis_env` is a DNS label, as `init` required, and fails any
  `.sops.yaml` creation rule that is not exactly the one jarvis writes for an env folder. jarvis
  writes `.sops.yaml` as plain YAML, so the next `env add` or recipient change re-lays it out.
- A quoted `dns_suffix` or `age_key_file`, or one with a comment, works in `secrets` and
  `node prep`.
- `jarvis node prep` installs the key ssh offers for the Ansible user (`ssh -G`), proves login as
  Ansible makes it, resolves the host without `getent`, and leaves `flux/` alone.
- `jarvis up` and `jarvis doctor` read `flux_git_repo_url`, not the clone's `origin`.
- `jarvis` runs only inside a git repository with `envs/` at its top.
- `jarvis init` and `env add` run from a core checkout need `--core-url` and `--core-ref`.
- `jarvis init` asks for `ssh_user` at a terminal, else writes none (the schema's `ubuntu`).
- `jarvis doctor` warns when mise is missing.
- A controller installs only the CLIs and Python packages the jarvis CLI runs, about 440 MB less
  for each core release it caches: core's test tools (rest-server, k3d, kube-apiserver, etcd) and
  test packages move to `mise.dev.toml` and uv.lock's dev group, which `make deps` installs. An
  instance's CI installs the same set as a controller. actionlint, which nothing ran, is no longer
  pinned.
- The Quickstart installs the CLI with `mise exec uv --` and no longer adds uv to your global mise
  config or asks for `mise activate`; `~/.local/bin` on `PATH` is enough.
- The internal CA is made by the `cryptography` package, not the controller's `openssl`, with the
  same extensions.
- `jarvis validate` has no `flux-prune` check. Its rule is now ValidatingPolicy `flux-prune`
  among the Git-only rules, so a miss prints under `FAIL policies`: what a Flux Kustomization
  applies of a kind Flux keeps carries `kustomize.toolkit.fluxcd.io/prune: disabled`, as before.
  A HelmRelease is exempt when it runs as any account but `flux-platform` (a tenant's). The five
  objects the check also named (the root Kustomization, ClusterRole `kyverno:backup-generate`,
  ConfigMap `coredns-custom`, Deployment `platform-backups/restic`, Traefik's HelmChartConfig)
  keep their annotation where they are written, and are no longer checked by name.
- Core's admission rule `stdout-logs` is gone. It guessed from five flag spellings whether a
  container logs to a file, and could refuse a flag that means something else.
- `jarvis up` validates only its own env, as `jarvis validate` does, so in a repo with envs on
  different core tags each env is checked by the release it pins.
- `jarvis secrets --rotate age` and `--rotate deploy-key` print their `kubectl` step with
  `--kubeconfig ~/.kube/jarvis-<env>.yaml`, so a pasted step reaches the env's cluster, not the
  controller's default one.
- Traefik reads a request on 443 for up to an hour (`readTimeout: 1h` on `websecure`), not
  Traefik 3's 60 s, which cut off an upload that took longer.
- `restic-check` prints `core's password does not open it` for a repository restic can't open
  with core's password (restic's exit 12), such as an app's left on the backup disk once app
  hosting is off. Other failures still print `restic check exited <code>`.

### Upgrading

- An env without `age_key_file`: add your working key's path (the old default was
  `~/.config/sops/age/keys.txt`).
- The controller that runs `jarvis up` must read `flux_git_repo_url` with git, as Flux does (for
  `ssh://`, with a key the forge accepts). `jarvis doctor` checks it.
- In your own scripts and runbooks: `jarvis secrets --rotate-restic` is
  `jarvis secrets --new-restic-password`, `AS_OF=<time> jarvis restore` is
  `jarvis restore --as-of <time>`, and `python -m jarvis.render.apps`, `.cluster_vars` or
  `.switches` is `jarvis render`.

## v0.8.2

### Changed

- Core acts only on its own namespaces, those labelled `jarvis.io/layer` `platform` or
  `feature`: the core door admits routes only from them, and core's backups (`pvc-backup`)
  enroll only their volumes. A namespace with neither that label nor a hosted app's (one made by
  hand) no longer reaches the core door or gets core's backups, and `jarvis verify` fails each of
  its volumes (`no ReplicationSource`) unless it is marked `backup: none`. `jarvis drill` labels
  its own namespace, `platform-drill`.
- `jarvis restore --app <namespace>` is `jarvis restore --namespace <namespace>`. Its pod that
  binds an unbound volume runs at the PriorityClass of the workloads that mount it, so a restore
  into a hosted app's namespace works with `--node` too.
- `jarvis validate` checks core's admission rules as the env's build makes them, so it holds
  what the cluster runs, a feature's exception included. App DNS brings its own exception to the
  `load-balancers` rule, whose message for any other LoadBalancer is now `not a LoadBalancer
  Service: core publishes through Traefik's`.
- `restic-check` prints `no backup credential registered for it` (was `for its app`) for an
  app repository with no registered credential.
- `jarvis verify --smoke` labels its namespace, `platform-smoke`, `jarvis.io/layer: platform`,
  and its App DNS probe waits for its route to read `Accepted` on the core door before it asks
  the name, failing `was not Accepted on platform-gateway/jarvis section core` otherwise.

### Upgrading

- Before moving the pin, list any namespace of yours that is neither core's nor a hosted app's:
  `kubectl get ns -L jarvis.io/layer,hosting.jarvis.io/app`, the ones with both columns empty,
  leaving out k3s's (`kube-*`, `default`) and Flux's (`flux-system`). Move each one's workload
  in as a hosted app, or mark each of its volumes `backup: none`; nothing else is needed.
- Use `jarvis restore --namespace` where a script or runbook says `--app`.

## v0.8.1

### Fixed

- `jarvis site` and `jarvis node prep` work on an env that lists hosted apps. The CLI fetched the
  apps repository only for a fixed list of commands, and their validation reads the app files;
  now the first read of an app file fetches it, whichever command makes it.
- A granted LAN port has a name: App DNS answers `<app>.apps.<dns_suffix>` with the address of
  the app's LoadBalancer Service. Core names each app LoadBalancer (MutatingPolicy
  `app-lan-name`), and admission refuses an app Service that is unnamed or names any other
  hostname. An app LoadBalancer made before this release gets its name the next time it is
  written; for a chart app, once `jarvis verify` passes on this release,
  `flux reconcile helmrelease app-<name> -n flux-system --force`. Run before that, the reconcile
  writes the Service before `app-lan-name` exists, and it stays unnamed.
- `jarvis verify` warns, instead of failing, while a restored volume's backup waits for its
  first scheduled sync.
- `jarvis verify` right after a boot: while a node's kubelet has not renewed its Lease, it prints
  `FAIL too freshly started to judge` and runs no check, instead of passing them on status left
  from before the boot.

## v0.8.0

### Changed

- Core makes each hosted app's web routes. An app file's `network.web` is a list of entries,
  each a Service and its port: HTTPRoute `app-web` serves `<app>.apps.<dns_suffix>`, and a
  named entry's `app-web-<entry>` serves `<app>-<entry>.apps.<dns_suffix>`. An entry's custom
  `hostnames` (in place of `risky.hostnames`) get route `app-hostnames[-<entry>]` once the env
  grants them. An app ships no route; one whose routing a Service and port cannot express marks
  its entry `ownRoute: true` and ships that entry's route, and admission refuses any other route
  an app ships. The example apps are hello-web v0.3.0, notes v0.3.0 and lan-demo v0.2.0.
- A hosted app can run an upstream Helm chart as it is, in place of `deploy/`: its app file's
  `chart` names an `oci://` chart, a version and values, and the env entry's `values` lay over
  them. `jarvis render` reads the app file at its pinned tag and commits the chart source,
  ConfigMap `app-<name>-values` and HelmRelease `app-<name>`, which helm-controller installs as
  the app's tenant into `app-<name>`. The app check and `jarvis validate` render the chart with
  `helm template` and hold its output to the app rules, not core's Kyverno rules; the app-check
  Action installs helm. Dropping the app uninstalls the chart. An image with no chart runs from a
  generic one, such as bjw-s app-template, as lan-demo v0.2.0 now does.
- `values/apps.yaml` holds one entry per app the env runs, keyed by its name: `version`, its
  `grants`, and `backups` (default on). It replaces `apps:` in `values/switches.yaml` and the
  `versions:` and `exceptions:` lists.
- `jarvis validate` and `jarvis render` read each app at its pinned tag and hold it to the app
  rules of the core the env pins, so a core pin move past an app fails the instance's CI. They
  also refuse a web name two apps would both make, a `lan-port` grant on a port core or the node
  holds (22, 53, 80, 443, 2379-2380, 5001, 6443, 8472/UDP, 10250, 51820-51821/UDP), and one
  port granted to two apps.
- An app with `backups` on and a `backup: true` volume needs its own credential: `jarvis secrets
  --env <env>` mints it, `jarvis validate` requires it once the env is bootstrapped, and `jarvis
  verify` fails a volume of it with no ReplicationSource. With `backups: false` nothing is sealed
  or reported.
- The env checks read the apps repository only from `APPS_REPO`, which the jarvis CLI sets; they
  no longer look for a checkout beside the instance.
- `jarvis restore`'s binder pod meets core's rules and an app namespace's baseline (sized, Pod
  Security restricted, PriorityClass `hosted-app`), so it can bind a hosted app's claim.
- `jarvis up` and the pre-commit hook `jarvis init` installs no longer run `jarvis render --check`
  beside `jarvis validate`, which already runs it. A hook installed before keeps working as it is.
- The instance workflow restores the chart and schema cache, as core's CI does, so an instance's
  `jarvis validate` reaches a chart host only for a chart version no earlier run pulled.

### Fixed

- `jarvis node prep` waits up to 10 minutes for apt's lock, so it no longer fails on a new node
  still running unattended-upgrades after boot.
- The flux-operator role's first API call reads no secret, so a wrong kubeconfig shows its error.

### Removed

- An app file's `network.web.healthPath` and `envs.<env>`, and the `no-uptime-check` grant: no
  uptime check read them. The namespace annotations `hosting.jarvis.io/host` and `env` go with
  them; `hosting.jarvis.io/apps-domain` names the apps domain.
- `jarvis secrets --app`: `jarvis secrets` already mints each listed app's missing credential.

### Upgrading

In each env that hosts apps, in one commit:

- Move the core pin and each app's pin together: this core refuses an app file whose `web` is
  not a list of entries. For the example apps that is hello-web v0.3.0, notes v0.3.0 and
  lan-demo v0.1.1 (or v0.2.0, below). Their own routes `hello-web` and `notes` are pruned by each app's
  Kustomization, and core's `app-web` serves the same names.
- Rewrite `values/apps.yaml` as one entry per app: its `versions:` pin as `version`, and its
  `exceptions:` lines as `grants` without the `<app>:` prefix. Delete `apps:` from
  `values/switches.yaml`, and any `no-uptime-check` grant.
- For each app with a `backup: true` volume and no sealed credential (its backups were off),
  run `jarvis secrets --env <env>` to seal one, or set its `backups: false`. A credential sealed
  under an earlier release stays as it is.
- Move the instance's Renovate preset (`renovate/instance.json#<tag>` in `renovate.json`) with
  the core pin, as Renovate's "jarvis core" PR does. The earlier preset reads app pins from
  `versions:`, and in the new `values/apps.yaml` it reads each `version:` line as an app named
  `version`.
- An app that moves from `deploy/` to a chart, as lan-demo v0.2.0 does, moves in its own pair of
  commits: drop it from `values/apps.yaml`, and list it at the new tag once its objects are gone.
  In one commit, its old Kustomization's prune and the chart's install act on the same objects.

Then `jarvis render` and `jarvis validate`. An env that moved the core pin alone fails its app
Kustomizations on the new App schema; move the app pins, or rebuild it.

## v0.7.0

### Changed

- Routes are Gateway API. Core's Gateway `platform-gateway/jarvis` has a core door (listener
  `core`, `*.<dns_suffix>`, for every namespace that is not a hosted app's), and app-hosting
  adds the apps door (`apps`, `*.apps.<dns_suffix>`, and `apps-granted` for granted custom
  hostnames) for app namespaces only. Both share Traefik's address on 443 (shared-address mode).
  Traefik's Ingress and CRD providers are off, so an Ingress routes nothing; testapp, the smoke
  probe and App DNS (`resources HTTPRoute`) use HTTPRoutes. The wildcard Certificates move to
  `platform-gateway`, and TLSStore `default` is gone.
- A hosted app ships an HTTPRoute instead of an Ingress: `hostnames` its own `${app_host}` (or a
  granted custom hostname), `parentRefs` Gateway `platform-gateway/jarvis` section `apps`
  ([add-a-hosted-app.md](docs/add-a-hosted-app.md)). Admission refuses a route with no
  hostnames. The example apps are hello-web v0.2.0 and notes v0.2.0.

### Upgrading

- Move each hosted app to a release that ships an HTTPRoute in the same commit as the core pin,
  never after it: once the core pin moves, the app's account can no longer touch Ingresses, so
  the app's Kustomization fails. For the example apps that is `hello-web: v0.2.0` and
  `notes: v0.2.0` in `values/apps.yaml`; `lan-demo` has no web address and stays.
- An env whose apps shipped an Ingress then sticks: each app Kustomization fails `PruneFailed`,
  because Flux reads each stale Ingress in its inventory as the app's account, which can no
  longer read Ingresses. Rebuild the env, or for each app set `deletionPolicy: Orphan` on
  Kustomization `flux-system/app-<name>` and delete it; its wiring `app-<name>-wiring` makes it
  again with a fresh inventory, which adopts the app's objects.
- An add-on's Ingress becomes an HTTPRoute on the core door, as `core/platform/testapp` shows.

## v0.6.1

### Fixed

- `jarvis verify`'s Flux Ready, and the wait in `jarvis up`, no longer pass on a Ready left from
  before a core upgrade. A new core tag reaches an env's root `GitRepository` as a new included
  artifact under the same revision, and Flux reconciles at once only on a new revision. So each
  Kustomization applies the new core on its next interval (10 minutes for core's layers) and reads
  Ready until then. Both now need every Kustomization to have applied its source's current
  artifact (`status.history`, Flux 2.7 and later), and every HelmRelease and source to be Ready
  for its current spec. Right after a core pin moves, `verify` fails on Flux Ready, naming each
  Kustomization that is behind, until Flux catches up; run it again then.

## v0.6.0

### Added

- The `alerts` feature: one Flux Alert posts every failed Kustomization or HelmRelease reconcile
  to a target the env owner seals in `secrets/alerts-notify.sops.yaml` (key `address`), with
  the Provider type from `alerts_provider` in `values/cluster-vars.yaml` (default `generic`)
  ([Turn it on](core/feature/alerts/CONTRACT.md#turn-it-on)). Every env's cluster-vars ConfigMap now carries
  `alerts_provider`.

### Changed

- Hosted apps' backups belong to app-hosting. The apps rest-server (`restic-apps`) and the
  `pvc-backup-app` policy move to `core/feature/app-hosting/backups/` and come with
  `app-hosting`; core's `pvc-backup` enrolls only the trusted zone. An app's backups are on once
  its credential is sealed (`jarvis secrets --app app-<name>`): the render registers the
  credential of each listed app that has one, and `jarvis secrets` no longer writes it. `jarvis verify` reports an
  app volume without a credential as a warning, from the `apps` component.
- The CLI needs Python 3.13 or later, which uv installs when the controller has an older one.
  Ansible is 15 (ansible-core 2.22).
- Core's rules hold at admission too. `core/platform/kyverno/rules/rules.yaml` is installed on
  `platform-configs` for namespaces labelled `jarvis.io/layer` `platform` or `feature`, and
  `jarvis validate` applies the same file to everything an env deploys. The Git-only backup rule
  stays in `jarvis/checks/git-rules.yaml`. Each core namespace sets its layer and Pod Security
  `enforce` level.
- `jarvis validate` checks what an env deploys with the upstream tools. Two new checks read
  Flux's build of every env path plus each HelmRelease's chart, rendered with `helm template`
  (Helm 4, pinned in `mise.toml`): `kubeconform` checks every object against its schema, and
  `policies` applies core's rules (images pinned by digest, requests and a memory limit, probes,
  stdout logs, LoadBalancer Services, backups) with the Kyverno CLI.
  Both need the network to pull charts and schemas. kubeconform reads custom kinds from the CRDs
  the objects carry and those the pinned flux CLI installs.
- cert-manager, Kyverno and k8s-gateway charts come from OCIRepositories (`chartRef`), like
  flux-operator. VolSync publishes no OCI chart and keeps its HelmRepository.
- The flux-operator image, Kyverno's hook images and cert-manager's startupapicheck resources are
  now set, which the rendered charts showed were missing.
- The node bootstrap installs Helm 4.3.2 (was 3.16.4).
- `jarvis validate` pulls each chart version once into `~/.cache/jarvis/charts` and renders it
  from there, so a second run reaches no chart host. kubeconform reads the CRDs the objects carry
  before Kubernetes' own schemas, so only k3s's Traefik kinds still ask a schema host.
- Core's Renovate reads chart and image pins with its own `flux` and `kubernetes` managers. Regex
  managers stay only where no manager exists: k3s, Flux, the Helm host CLI, mise in the
  devcontainers, the quickstart's release and the example apps.
- Each values file is checked against its own JSON Schema (`schema/*.schema.json`), and the
  messages are the validator's own: `<file>: <key>: <message>`. `inventory/hosts.yml`,
  `values/switches.yaml` and `values/apps.yaml` were checked by hand-written Python that copied
  their schemas; `cluster-vars.schema.json` now also holds the DNS name, URL, path, NTP pool and
  known-hosts patterns. A required key set to `null` is reported as the wrong type.
- `jarvis validate` runs `jarvis render --check` as its `render` check, and env-schema no longer
  compares rendered files itself. A hand-edited file under `flux/` is reported as differing from
  the render.
- The env checks read Flux's own build: each Kustomization an env applies is built with
  `flux build kustomization --dry-run --strict-substitute --in-memory-build`, from the root in
  `flux/sync.yaml` down, its `substituteFrom` ConfigMaps and Secrets read from what is already
  built. Python no longer resolves paths or substitutes variables itself, so the checks see what
  the reconcile applies. A variable with no value and no default now fails `jarvis validate` as it
  fails the reconcile.
- One tree layout: an env is always read against the core running the checks (the env's pin, as
  the CLI and instance CI run it). A `core/` or `addons/` folder in an instance repo is no longer
  looked for, and nothing guesses where core is.
- Whether an env runs the off-host copy comes from `values/switches.yaml`, the decision, not
  from its rendered platform-configs list. The env-schema message names the switch.
- `jarvis up` waits for every Kustomization Flux's build of the env says the cluster gets (add-ons
  and hosted apps included), each Ready for its current spec and, if it reads the env repository,
  at the pushed commit. It no longer reads core's layer files itself or waits for two Ready polls
  in a row, and a Ready left from before the push no longer counts.
- `jarvis site` (Ansible) has no default instance repository: it stops, saying to run
  `jarvis site --env <env>` from the instance, instead of reading envs from the core checkout.
- Core's Renovate moves the release `docs/quickstart.md` starts from (on each core tag) and the
  example apps `jarvis init --with-examples` pins (on each jarvis-apps release).
- `site.yml` reads the env's cluster-vars once, as extra vars: `jarvis site` passes
  `-e @envs/<env>/values/cluster-vars.yaml`, and a hand-run `ansible-playbook site.yml` needs
  the same in place of `-e jarvis_cluster_vars=…`. The flux-operator role talks to the cluster
  with `kubernetes.core` instead of `k3s kubectl`; base-os installs `python3-kubernetes` on every
  node. The rebuild hold is its own `backups` role. `values/switches.yaml`'s old `optional`
  key no longer turns App DNS on.

### Removed

- The `apps-backup-server` feature: app-hosting brings the apps server.
- `backups:` in `values/apps.yaml` (`mode`, `selected`, `exclude`, `overrides`). The sealed
  credential is the one record of which apps back up, so env-schema no longer compares a
  selection against it or reads app files for eligibility. Per-app schedule and retention had no
  user and are gone with it; every volume uses the env's.
- The `flux-substitute` check: Flux's strict substitution in the build above does its job.
- The `digest-pin`, `loadbalancer`, `manifest-lint` and `pvc-backup` checks, which read YAML as
  written and missed what kustomize and Helm render. Their rules are Kyverno policies that
  `jarvis validate` applies to what an env deploys (`policies`). Not carried over: the
  observability exception to `backup: none` (no such add-on exists), the check that the
  `pvc-backup` policy is listed (e2e's backup and restore proves it), the scan of `addons/`
  for restic URLs, and the requests and memory limit in Traefik's HelmChartConfig (k3s ships
  Traefik's chart, so the rendered checks do not see it).
- The `backup-isolation` check (`jarvis validate`) and `jarvis verify`'s `app backup isolation`
  check. The first read Kyverno's CEL expressions with a regex; the second re-read on the
  cluster what core's own manifests fix. Core's tests prove both by behaviour: the pinned
  rest-server and restic, run as the manifests configure them, keep each app login to its own
  repositories, and the Kyverno CLI shows each volume gets only its own zone's credential.

### Fixed

- `jarvis secrets --add-recovery-key`, `--update-recipients` and `--rotate age` undo themselves
  when re-encrypting fails partway: `.sops.yaml`, the sealed files already re-encrypted and the key
  file (a rotation's new identity) are put back as they were. There is nothing left to delete or
  `git checkout` by hand.
- The package version is the release tag (hatch-vcs): `uv tool list` and pip show `0.5.2` for an
  install from `v0.5.2`, where they showed `0`. Nothing is bumped by hand at a release.
- The etcd copy's restic commands wait for the repository lock instead of failing when another
  restic run holds it. Two `restic init`s at once on a new repository can still delete its
  config, so a first copy started by hand in a new cluster's first hour can race the schedule
  (a Limit in `core/platform/backups/CONTRACT.md`).
- `jarvis site`'s apt tasks wait up to 600 s for the dpkg lock (`apt_lock_timeout` in
  `infra/ansible/group_vars/all.yml`) instead of failing on a node still running
  unattended-upgrades.

### Upgrading

- In each env that hosts apps: delete `backups:` from `values/apps.yaml` and `apps-backup-server`
  from `features` in `values/switches.yaml`, then `jarvis render`. Make these edits on the core
  release's Renovate PR, which stays red until they are there. An app whose credential is sealed
  keeps its backups; the old selection is not read.
- Every env's render gains `alerts_provider` in its cluster-vars ConfigMap; the instance workflow
  commits it to the Renovate PR, so there is nothing to edit. To turn alerts on, see
  [Turn it on](core/feature/alerts/CONTRACT.md#turn-it-on).
- Hosts: nothing to run. (Corrected in v0.6.1; this said to run `jarvis site` for Helm 4.3.2
  and `python3-kubernetes`.) On an existing cluster that run changes nothing: the flux-operator
  role installs Helm only to bootstrap Flux Operator on a new cluster, and the k3s role already
  installed `python3-kubernetes` on control-plane nodes.
- Right after the pin moves, `jarvis verify` can pass on state from before the upgrade for up to
  10 minutes; v0.6.1 fixes it. Wait 10 minutes after the Renovate PR merges before you verify.

## v0.5.2

### Added

- `jarvis --version`: the release this CLI came from, and inside an instance repo the release
  each env pins.

### Fixed

- `jarvis <command> --help` from an installed CLI crashed for commands that read core's trees
  (`validate`, `render`, `site`, `verify`: `FileNotFoundError …/schema/cluster-vars.schema.json`).
  Inside an instance repo it is now handed to the release the env pins, as the command itself is,
  so it shows that release's options; outside one it says where to run it.
- `jarvis doctor` called a git worktree's pre-commit hook someone else's (in a worktree `.git` is a
  file). doctor and init now ask git where the hook is, and doctor installs it there.

### Upgrading

- Nothing to do: merge the core release's Renovate PR. Reinstall the CLI to get `--version` and
  the help fix: `mise exec -- uv tool install --force "git+https://github.com/<owner>/jarvis@v0.5.2"`.

## v0.5.1

### Fixed

- `jarvis secrets --add-recovery-key`, `--update-recipients` and `--rotate age` check that the
  working key exists and opens every sealed file of the env before they change anything. A wrong
  or missing key used to get as far as printing a recovery key and adding it to `.sops.yaml`, then
  stop at the first file with sops's last line ("but none were."). Now it is refused first, naming
  the key file and saying nothing was changed. If re-encrypting still fails partway, the rule is
  put back and the files already re-encrypted are named, with the `git checkout` that undoes them.

### Upgrading

- Nothing to do: merge the core release's Renovate PR.

## v0.5.0

### Added

- [docs/reference.md](docs/reference.md): every key of an env's values files, with its type,
  default, when it is required and what it means, generated from the JSON Schemas
  (`python -m jarvis.schema.reference`, kept current by a test). Each key's description now lives
  in its schema, so editors show it as you type; `schema/CONTRACT.md` keeps only the rules that span
  keys.
- [docs/quickstart.md](docs/quickstart.md): one node to a verified cluster in seven steps, and
  [docs/concepts.md](docs/concepts.md). The README starts there. CI runs the Quickstart's
  commands as written (`.github/workflows/quickstart.yml`) on every release tag, nightly and on
  changes that reach them: on Ubuntu with the runner as both controller and node, through
  `jarvis up` and `jarvis verify --smoke`, and the controller's half on macOS.
- `jarvis init [<dir>] --env <name> --domain <suffix> --repo-url <url> --node <host>[:<roles>]`
  writes a whole instance repository: the env's values and inventory, `.sops.yaml`, a README,
  the Renovate config and CI caller (`--no-ci` skips them), its minted secrets and `ca.crt`, a
  sealed read-only deploy key for an `ssh://` root (its public half printed for the forge), the
  rendered `flux/`, and a pre-commit hook. The env passes `jarvis validate` as soon as init
  returns, and pins the core release init ran from. `jarvis env add <name>` adds another env to
  the same repository. Omitted values are asked for at a terminal.
- An offline **recovery key**. init encrypts every secret to two age recipients, the working key
  on the controller and a recovery key whose private half it prints once and keeps nowhere
  (docs/secrets.md). Losing the working key is no longer fatal.
- `jarvis doctor` installs the pre-commit hook in a clone that lacks it, and warns while an env's
  secrets open for one age key only.
- The age recipients over an env's life (docs/secrets.md, Changing recipients and rotating keys):
  `jarvis secrets --add-recovery-key` gives an env made before v0.5.0 its recovery key;
  `--update-recipients` re-encrypts every sealed file to the rule's recipients after a change;
  `--rotate age` makes a new working key in place of the old or lost one (from the recovery key,
  when the working key is gone); `--rotate deploy-key` seals a new Flux deploy key. Each changes
  only the instance repository and prints the cluster steps that follow.
- `jarvis validate` fails when a sealed file is not SOPS-encrypted with age, or does not open for
  exactly the recipients its env's rule names.
- `jarvis verify --smoke`: after the standing checks, one short-lived probe per enabled capability,
  each making something, checking it and removing it (docs/deploy.md, Verify). A Certificate from
  the internal CA becomes Ready; with App DNS, a new Ingress name answers at App DNS's address; with
  hosted apps, a copy of a running app pod is admitted and the same copy with an ungranted risk is
  refused, both as server-side dry runs. An add-on brings its own with `register_smoke`. e2e runs it.
- `jarvis init --with-examples` turns on app hosting with the example apps, from `jarvis-apps`
  beside core (`jarvis/kit/examples-apps.yaml`, which core's tests and e2e also run), for a
  first-run tour. `jarvis env add` takes it too.
- `jarvis init --with-agents` adds the coding-agent kit to the new repository: `AGENTS.md`,
  `CLAUDE.md`, and the deny lists in `.claude/settings.json` and `.cursor/cli.json`
  (agents/README.md). Core's own deny lists are links to the same files.
- A devcontainer in every repository `jarvis init` writes (`.devcontainer/`): opened on a machine
  with only a container runtime, it installs mise, uv and the jarvis CLI at the env's core
  release, and mounts the age key, kubeconfigs and SSH keys from the machine. Core has its own for
  working on core, which runs `mise run deps`.

- The `jarvis` CLI, one command for an instance repository, replacing the Makefile's operator
  targets and `tools/`. Run it from inside the instance repository: `jarvis doctor`, `validate`,
  `render`, `secrets`, `encrypt`, `age-key-check`, `node prep <host>`, `site`, `up`, `verify`,
  `drill` and `restore`. `--env` is needed only when the repository holds more than one env, and
  `INSTANCE=` is gone. Each command runs at the core release its env pins: this checkout when it
  is that tag, otherwise a checkout of the tag cached in `~/.cache/jarvis/core/<tag>`, set up from
  that release's own lockfiles. So the pin check is no longer a refusal to work around:
  `ALLOW_UNPINNED=1` is gone, and `--core <path>` runs a local checkout on purpose. Exit codes:
  0 ok, 1 a check failed, 2 usage, 3 refused for safety, 4 the environment is wrong.
- `jarvis up`: doctor, validate, render --check, secrets, a refusal while the env's files are not
  what Flux reads, site, a wait for every Flux Kustomization to be Ready, then verify.
- `jarvis doctor`: the pinned CLIs, the age key's mode and owner, the instance remote, and that
  every inventory host resolves.
- `mise run deps` (mise.toml's `deps` task) is the one way a core checkout installs itself:
  `make deps` and the CLI's cached checkouts both run it.

- One pinned toolchain for operators, CI and the app-check Action. `mise.toml` pins every CLI
  (sops, age, kubectl, flux, kustomize, kubeconform, kyverno, gitleaks, restic, rest-server, uv,
  and CI's k3d, actionlint, kube-apiserver and etcd), and `mise.lock` holds each one's checksum for
  Linux and macOS on amd64 and arm64. `pyproject.toml` and `uv.lock` pin every Python package with
  hashes. Renovate updates each lock in the same PR as the pin, so no checksum is bumped by hand.
  CI fails when a lock does not match its pins. `make deps` needs only mise; it installs Python
  3.12 for Ansible too, so a macOS or arm64 controller works. The flux CLI is the cluster's
  Flux release (a test checks they match), so `flux` commands no longer warn about a version skew.

- `make site` takes the first etcd snapshot on a new cluster (`k3s etcd-snapshot save`, when
  the snapshot directory is empty), so the backup chain and a drill have something to use
  before k3s's first scheduled snapshot (00:00 or 12:00 by default).

### Fixed

- A core-only env without `app-dns` passes the flux-prune check: app-dns's CoreDNS forward is
  required to be guarded when present, not to be present. Found by the first env init wrote.
- A drill on a cluster k3s has not snapshotted yet, or whose snapshot the restic copy does not
  hold yet (no repository, or no snapshot in it), says so instead of failing with
  `pod platform-backups/drill-etcd-restore failed`. Any other failure of that pod prints its
  log before cleanup deletes it.
- A pinned app tag newer than the local apps checkout's last fetch no longer stops prep-node,
  render or the checks: they fetch that checkout's tags once and read the app at the tag.

### Removed

- `envs/env-00`. Core ships no env: its tests and env-level rule checks run on a sample
  instance written by init's own code (`ci/tests/sample.py`), and e2e makes its env the same
  way. The example env's special cases in the schema and the checks are gone with it (it had to
  set every key and role, and needed no creation rule and no secrets). Its secrets README is
  `docs/secrets.md`.
- `ci/checks/env-schema`, `app-hosting`, `backup-isolation`, `flux-identity`, `flux-prune` and
  `flux-substitute`: `ci/checks/sample-instance` runs all of `jarvis validate` on the sample.
- `tools/`, the Makefile's operator targets (`site`, `verify`, `drill`, `drill-cleanup`, `restore`,
  `restore-all`, `bootstrap-secrets`, `encrypt`, `age-key-check`, `render`), `ALLOW_UNPINNED`,
  `ci/run-env-checks` and `ci/checkout-apps-for-instance.sh`: the jarvis CLI replaces them. The
  Makefile keeps `deps`, `venv` and `ci-verify` for core development.
- `tools/install-deps`, `tools/versions.env`, `requirements-dev.txt`, `ci/fetch-test-apiserver`
  and the `python-pins` check: mise, uv and their lockfiles replace them.

### Changed

- An env's `apps_git_repo_url` may name another owner's repository than its `flux_git_repo_url`
  (the example apps beside core, another team's apps): the rule that they share an owner handle is
  gone. Hosted apps are untrusted and held by admission wherever they come from.

- `jarvis node prep` no longer creates the age key or writes `.sops.yaml` (init does both). It
  checks, before it touches the host, that the key at `age_key_file` is one of the env's
  recipients, and refuses otherwise. The example env's placeholder `ssh_user` is gone with
  env-00: the user init records is the Ansible user.
- The manifest checks require `core/` and `addons/` and scan `envs/`
  when it is there.
- The jarvis package is grouped by domain: `jarvis.env`, `apps`, `backups`, `render`, `secrets`,
  `node`, `schema`, `verify`, `checks` and `cli`. `jarvis/lib/` is gone.
- The instance workflow runs `jarvis validate` for each env with the core it pins, and the render
  on a Renovate PR is `jarvis render`. The CLI checks out the apps repository itself. An instance
  workflow at this release needs every env at this release or later, which the grouped core PR
  does.
- Generated files say `Generated by jarvis render`; the next render rewrites them.
- The coding-agent deny lists name the jarvis commands that reach hosts, a cluster or secrets.
- The k3s role reads the node's memory from `ansible_facts['memtotal_mb']`, not the injected
  `ansible_memtotal_mb` variable that ansible-core 2.24 drops (the `INJECT_FACTS_AS_VARS`
  deprecation warning in `make site`).
- The etcd snapshot copy (CronJob `platform-backups/etcd-snapshots`) runs hourly on its own
  schedule instead of five minutes after k3s's default snapshot time, so it no longer depends
  on k3s's snapshot schedule. `restic backup --skip-if-unchanged` makes a restic snapshot only
  when k3s wrote a new one, and `forget --prune` prunes only when `forget` removed one.
  `make verify` now expects a successful copy within about two hours.
- The instance preset makes a core release one PR: every env's `core_git_ref`, the instance
  workflow and the preset's own ref (group `jarvis core`). An app release still opens one PR
  per env, now named after the env (`renovate/<env>-notes-0.x`), not its `values` folder.
- The instance workflow's header adds `workflow_dispatch:` to the caller, to re-check on
  demand.

### Upgrading

In this order, on the controller, for each instance repository:

1. Install mise (https://mise.jdx.dev/getting-started.html), then delete the binaries the old
   installer left in `~/.local/bin` (`sops age age-keygen kubectl kustomize kubeconform kyverno
   gitleaks restic rest-server`; keep `mise`): a shell finds them before mise's, so after the next
   version bump a hand-typed command would run the old one. A service started from one of them
   (an off-host rest-server, say) needs a copy of its own first (core/platform/backups/CONTRACT.md,
   off-host copy).
2. Install the jarvis CLI, once, as docs/quickstart.md does:
   `mise use -g uv`, then
   `mise exec -- uv tool install "git+https://github.com/<owner>/jarvis@v0.5.0"`.
   From then on run `jarvis` from inside the instance repository, in place of
   `make … ENV=… INSTANCE=…` from a core checkout: `make site ENV=<env> INSTANCE=<path>` is
   `jarvis site`, `make restore APP=<ns>` is `jarvis restore --app <ns>`, `make bootstrap-secrets`
   is `jarvis secrets`, and so on (`jarvis --help`). The core checkout on the controller is no
   longer needed for operating an env.
3. Merge the core release's Renovate PR (the grouped `jarvis core` one): it moves every env's
   `core_git_ref`, the instance workflow and the preset, and core's instance workflow renders each
   env's `flux/` at the new tag. Flux then applies v0.5.0's manifests; nothing on the hosts changes,
   so no `jarvis site` is needed.
4. Pull, then run `jarvis doctor` once: it installs the pre-commit hook (`jarvis render --check`
   and `jarvis validate` on every commit) in a clone that lacks it.
5. Give each env its recovery key, with the working key at `age_key_file`:
   `jarvis secrets --add-recovery-key`. Store the key it prints, once, offline; then commit and push
   the re-encrypted files. Until then `jarvis doctor` warns. The keep-safe list in docs/secrets.md
   is now two items, and the working key copy in a password manager is no longer one of them.
6. In the instance CI caller, add `workflow_dispatch:` under `on:`.
7. Optional, what `jarvis init` now writes for a new repository: copy `jarvis/kit/devcontainer/`
   to `.devcontainer/` for the devcontainer, and the files in `jarvis/kit/agents/` for the agent
   kit (agents/README.md).

## v0.4.0

### Added

- `.github/workflows/instance.yml`, CI for instance repositories, called with
  `uses: <owner>/jarvis/.github/workflows/instance.yml@<tag>`, so an instance carries no CI
  logic of its own. It checks each env with the core its `core_git_ref` pins, checked out at
  `.core/`. On a Renovate PR it renders each env at that core and pushes the result with a
  GitHub App's token (`RENDER_CLIENT_ID`, `RENDER_PRIVATE_KEY`), so a core, app or k3s bump
  arrives with its generated files and CI runs on the complete PR. GITHUB_TOKEN cannot do this
  push: a push made with it starts no workflow. Without the App, the check names the stale files.
- `make venv`: only the Python venv with the jarvis package, enough for `make render`.

### Changed

- Core's Python is one package, `jarvis/` (`jarvis.lib`, `jarvis.checks`, `jarvis.schema`,
  `jarvis.verify`), described by `pyproject.toml`. `make deps` installs it editable into the
  venv; no module edits `sys.path`.
- CI lints with ruff and type-checks the package with pyright (`ci/lint`, pinned in
  `requirements-dev.txt`, configured in `pyproject.toml`).
- Core ships the Flux wiring every env runs: `core/flux` holds the FluxInstance (Flux's version
  pin), the Flux identities and the `platform-controllers` and `platform-configs` layers, paths
  by `${jarvis_env}`. An env's `flux/kustomization.yaml` lists it as `../../../core/flux`.
  Renovate bumps Flux in core; the instance preset no longer reads a FluxInstance.
- `tools/render --env <env>` (or `make render ENV=<env>`) renders an env's whole `flux/` from
  its values and replaces it, so a file core moved or retired leaves on the next render. It
  works on a copy: values it refuses change nothing. `--check` (`CHECK=1`) lists each file under
  `flux/` that is missing, extra or different, and writes nothing. It replaces
  `tools/lib/render_*.py`, and `flux/sync.yaml` is now rendered from `cluster-vars.yaml` too.
- e2e builds its env from only `values/`, `inventory/hosts.yml` and `.sops.yaml`: bootstrap-secrets
  and `tools/render` generate the rest, so a new env is its hand-written files plus encrypted secrets.
- Names: the `optional` section of `values/switches.yaml` is `features`, and `tools/seal` /
  `make seal` are `tools/encrypt` / `make encrypt`. The old names are gone, not aliased.
- Layout: core's universal part is `core/` (`core/flux`, `core/platform`, and `core/feature` for
  the features, which were `platform/optional/`), and add-ons are top-level `addons/` (was
  `services/`). The root source includes the core repository twice, `fromPath: core` and
  `fromPath: addons`, so Flux paths are `./core/...` and `./addons/...`.
- The add-on contract states the feature-or-add-on rule: an add-on ships nothing cluster-scoped
  but its own Namespaces (`ci/checks/addons`); one that needs more is a feature.
- The `hello` sample add-on is a test fixture (`ci/tests/fixtures/addons/hello/`), not part of the
  product: `addons/` ships no add-on, and env-00 lists none.
- JSON Schemas for the four values files under `schema/` (cluster-vars, switches, apps, hosts),
  each named by a `# yaml-language-server: $schema=` line for editors. env-schema validates
  `cluster-vars.yaml`'s keys, types and patterns with its schema (`jsonschema`, pinned), with the
  same messages; cross-field rules stay in Python.
- App DNS is a feature, `app-dns` under `features` in `values/switches.yaml`
  (`core/feature/app-dns/`). Off, the LAN's own DNS names apps: edge hosts keep the resolved
  stub, `app_dns_cluster_ip` is not required, and `make verify` reaches the canary at Traefik's
  address. e2e runs core both ways.
- Core sets the k3s release every env runs (`k3s_version` and `k3s_sha256` in
  `infra/ansible/group_vars/all.yml`); an env overrides it by setting both in `cluster-vars.yaml`.
  Renovate bumps core's.
- The instance preset reads `core_git_ref` only, not `flux/sync.yaml` (rendered from it), and
  lists the render commit's author in `gitIgnoredAuthors`, so Renovate keeps rebasing a PR the
  workflow rendered.
- Checks read core from a tree laid out like the root artifact (core/ beside envs/), else from
  the core running them. A core checked out at an instance's `core/` is no longer looked for.

### Fixed

- Backup selection with no apps checkout fails with the missing-checkout error instead of a
  `TypeError`.

### Upgrading

- Run `make deps` again in the core checkout, so the venv has the package.
- In `values/switches.yaml`, rename `optional:` to `features:`; the old name is refused. To keep
  App DNS, add `app-dns` under `features`. Use `make encrypt` where you used `make seal`.
- Move the env's `core_git_ref` to `refs/tags/v0.4.0` and run `tools/render --env <env>` from a
  checkout of the tag, in one commit: the render replaces `flux/` whole, so
  `flux/flux-instance.yaml`, `flux/identities.yaml` and the two platform layer files leave, and
  `sync.yaml` gains the two includes.
- Replace the instance's CI workflow with the call to core's (the header of
  `.github/workflows/instance.yml`), move `renovate.json`'s preset to `#v0.4.0`, and, for
  rendered Renovate PRs, create the GitHub App described in `docs/deploy.md`.
- To run core's k3s release, delete `k3s_version` and `k3s_sha256` from `cluster-vars.yaml`;
  to keep your own, leave both.
- Optional: add `# yaml-language-server: $schema=https://raw.githubusercontent.com/<owner>/jarvis/<tag>/schema/<name>.schema.json`
  as the first line of each values file, for editor checks.

## v0.3.0

### Added

- `core_git_ref` pins a tag. `make site`, `verify`, `drill` and `restore` refuse a checkout that is
  not the env's tag (another commit, uncommitted changes, or a branch ref); `ALLOW_UNPINNED=1`
  warns instead.
- A pushed `v*` tag publishes a GitHub release whose notes are that tag's section here.
- Hosted apps run at a pinned tag: `versions:` in `values/apps.yaml` pins each listed app
  (`<app>: v<x.y.z>` for the apps repository's tag `<app>/v<x.y.z>`). The wiring deploys that tag,
  and eligibility and app checks read the app at it. A merge to the apps repository changes no env
  until its pin moves.
- `renovate/instance.json`, a Renovate preset for instance repositories: one PR per core tag, k3s,
  Flux and app pin.
- The app-check Action (`.github/actions/app-check`): an apps repository checks every app folder
  against a core tag's rules with `uses: <owner>/jarvis/.github/actions/app-check@<tag>`.
  `tools/app-check --repo <dir>` and `tools/install-deps <tool>...` back it.
- `flux_known_hosts` in `cluster-vars.yaml`: the SSH host keys Flux trusts for an `ssh://` root
  (unset: GitHub's published key).
- `ENVS=<env>...` limits the env-level checks to those envs.
- An e2e job brings a k3d cluster up with Flux from the PR's commit (on a release tag, core at the
  tag), runs env-00's hosted apps at their pinned tags, `make verify` and `make drill`, and is a
  required check.

### Upgrading

- Set `core_git_ref` (cluster-vars) and the core `GitRepository` `spec.ref.name` (`flux/sync.yaml`)
  to `refs/tags/<tag>`, and run tools from a checkout of that tag.
- An env that lists apps adds `versions:` to `values/apps.yaml` with a pin for each, then renders
  again (`tools/lib/render_switches.py`). The instance's apps checkout needs the apps repository's
  tags (`ci/checkout-apps-for-instance.sh` fetches them).
- An instance using the Renovate preset adds a rule naming its apps repository for the app pins
  ([docs/deploy.md](docs/deploy.md), step 9).

## v0.2.0

### Changed

- Kyverno policies are CEL types (`policies.kyverno.io/v1`): GeneratingPolicies `pvc-backup`,
  `pvc-backup-app`, `app-derive`, `app-derive-backups` and MutatingPolicy `app-priority`. No
  ClusterPolicy remains, so Kyverno 1.20 needs no port.
- App namespaces set `volsync.backube/privileged-movers` themselves; `kyverno:backup-namespaces` is gone.
- The agent rulebook is `agents/coding-agents.md`; the deny lists are one short list per client.
- pytest runs on every CPU (`pytest-xdist`).

### Removed

- The `apps` Flux layer (`core/apps`, `kustomizations/apps.yaml`, `flux-apps`) and the placeholder
  ConfigMaps.
- `llm_provider_host`, the chat-bot slot contract, and the planned code-delivery rows.
- `ci/checks/core-names`, `plan-codes` and `cli-deny`, and `tools/make-plan`. CI no longer needs `OWNER_NAME`.

### Upgrading

- Delete `flux/kustomizations/apps.yaml`, the `flux-apps` objects in `flux/identities.yaml` and
  `llm_provider_host`, then re-render (`tools/lib/render_switches.py --env <env>`).
- Delete any sealed file nothing reads; env-schema now fails one.
