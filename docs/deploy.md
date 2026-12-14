# Deploy

The [Quickstart](quickstart.md) is this path in seven steps; this page is the detail. Commands run from the instance repository. Contracts are indexed in [docs/README.md](README.md).

## Prerequisites

- Nodes ready as [nodes.md](nodes.md) says, exactly one with the `control_plane` role.
- A controller (Linux or macOS, amd64 or arm64) with [mise](https://mise.jdx.dev/getting-started.html), and internet on it and on the nodes.
- Beyond the nodes' own ports ([nodes.md](nodes.md#what-a-node-needs)): the controller reaches every node on 22, the control plane on 6443 by its inventory name, and edge nodes on 443 for `jarvis verify`; LAN clients reach edge nodes on 80, 443 and each port a listed feature or app opens.
- An empty private instance repository. Flux reads it over `ssh://` with a read-only deploy key, or `https://` with no credential (`flux_git_repo_url`), and reads core over `https://`. The controller pushes with your own credentials and also reads `flux_git_repo_url`: one that reaches the forge only over HTTPS rewrites the URL for itself, `git config --global url."https://github.com/".insteadOf "ssh://git@github.com/"`.
- The env's working age key on the controller (`age_key_file`, which `jarvis init` and `jarvis env add` write; `SOPS_AGE_KEY_FILE` overrides), mode `0600` and yours. The recovery key stays offline ([secrets.md](secrets.md#age-key-custody)).
- k3s is core's release unless the env sets both `k3s_version` and, after it, `k3s_sha256` (the `k3s` line of that release's `sha256sum-amd64.txt`); Renovate's k3s PR moves both.
- A listed feature's own needs are in its contract ([features](../core/feature/CONTRACT.md)).

## Install tools

```bash
mise exec uv -- uv tool install git+https://github.com/<owner>/jarvis@<core tag>
jarvis --help
```

Each command runs at the core release its env pins (`core_git_ref`), cloned once into `~/.cache/jarvis/core/<tag>-<commit>` with its pinned tools. `jarvis doctor` checks the controller, and `--env <env>` picks an env when the repository holds several. `jarvis --core <path> <command>` runs a core checkout instead of the pin, once `make deps` has run there.

## New env

Create an empty private repository on your forge, then:

```bash
jarvis init my-clusters --env home --domain home.lan \
  --repo-url ssh://git@github.com/<you>/my-clusters --node node1.home.lan
cd my-clusters
```

`--node <host>` gives one node every role but `gpu`; for more, give `--node <host>:<role>,<role>` per node ([nodes.md](nodes.md#three-nodes)). `jarvis init --help` lists the rest (features, the example apps, the agent kit), and from a terminal init asks for what's left out.

init writes the repository (values, inventory, `.sops.yaml` rule, README, devcontainer, and unless `--no-ci` the Renovate config and CI caller), creates the working age key if there is none, prints the **recovery key**'s private half once (store it offline now: [secrets.md](secrets.md#age-key-custody)), mints the secrets and `ca.crt`, seals a deploy key for an `ssh://` URL and prints its public half, renders `flux/`, and installs a pre-commit hook that runs `jarvis validate`. The env passes validate at once, unless a listed feature needs a file you seal (init names it). Its `pod_cidr` 10.42.0.0/16 and `service_cidr` 10.43.0.0/16 are k3s's own: if your LAN or a VPN uses either, change them before the first `jarvis site`, since a running cluster keeps its ranges. Then:

1. Add the printed deploy key to the repository, read-only.
2. Set up the render App ([Renovate and CI](#renovate-and-ci)).
3. `jarvis node prep <host>` for each host.
4. `git add -A && git commit -m "home: first cluster" && git remote add origin <url> && git push -u origin main`.
5. `jarvis up`: doctor, validate, render check, secrets, site, a wait for Flux, then verify. It fails if Flux isn't Ready within 20 minutes; running it again is safe.

`jarvis env add <name> --domain <suffix> --node <host>` adds another cluster to the repository, independent of the others: its own working and recovery keys, `.sops.yaml` rule, deploy key, CA and secrets.

Everything under `flux/` is render output, replaced whole by `jarvis render`; a change goes in `values/`. `jarvis validate` runs every env-level check, as the instance CI does.

### Renovate and CI

`renovate.json` extends core's instance preset: one PR per pin and env (the core release, k3s, each app's `version`), and one for the instance workflow and the preset together; none merges on its own. Renovate runs only where its GitHub App is installed. An env with its own `k3s_version` gets its k3s PR once that is ticked in the Dependency Dashboard issue. `.github/workflows/ci.yml` calls core's instance workflow, which validates each env with its pinned core and, on a Renovate PR, renders and pushes the result. For that push, create a GitHub App once: no webhook, Contents read and write, installed on the instance repository only. Set repository variable `RENDER_CLIENT_ID` to its client ID and secret `RENDER_PRIVATE_KEY` to a private key it generates. Without it, the check names the stale files and the render command.

### Deploy key

An `ssh://` root reads with one read-only deploy key, sealed in `secrets/flux-deploy-key.sops.yaml`; `jarvis site` creates `flux-system/flux-deploy-key` from it once. A lost or leaked key: `jarvis secrets --rotate deploy-key` ([secrets.md](secrets.md#changing-recipients-and-rotating-keys)).

## Prepare a node

```bash
jarvis node prep <hostname> --env <env> --login-user <user>
```

It leaves the host with key login and passwordless sudo for the Ansible user, and records the host name and `ssh_user` in the env ([infra/ansible/README.md](../infra/ansible/README.md#prepare-a-node)).

## Secrets, commit, push

`jarvis secrets --env <env>` mints what is missing and changes nothing on a second run. Commit all of `envs/<env>/` and `.sops.yaml`, never the age private key, and push to the branch `flux_git_ref` names before `jarvis site`. What each file is: [secrets.md](secrets.md).

## Bootstrap the cluster

```bash
jarvis site --env <env>
```

It validates the env, installs k3s and node labels, writes `~/.kube/jarvis-<env>.yaml`, installs the Flux Operator, and applies the FluxInstance and `sync.yaml` once. Tags and recovery: [infra/ansible/README.md](../infra/ansible/README.md).

## Verify

```bash
jarvis verify --env <env> [--smoke]
```

Each check prints `PASS`, `WARN` or `FAIL`; any `FAIL` exits 1 and names its next step. Core's checks always run, and each listed feature's, as its contract's Health says. A `PASS` with a note in brackets needs nothing yet (a scheduled job's first run still due, a volume declared not backed up); a `WARN` is something to tidy. Right after a boot or a move, verify fails until the cluster is there, naming what it waits on. `--smoke` adds short-lived probes (a certificate from the internal CA, core admission, and each listed feature's own) and removes what it made. Two `--smoke` runs against one cluster at once collide: they share `platform-smoke`.

## Features

Each feature's steps to turn it on and off are in its contract; [core/feature/CONTRACT.md](../core/feature/CONTRACT.md) lists them.

## Drill and restore

`jarvis drill`, `jarvis restore --namespace <namespace>` and `jarvis restore --all`: [backups.md](backups.md).

## Running it

Updates, the monthly and yearly routine, and what ages: [operations.md](operations.md).
