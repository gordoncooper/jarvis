# Deploy

The [Quickstart](quickstart.md) is the same path in seven steps; this page is the detail. Commands run from the instance repository with the jarvis CLI. Contracts are indexed in [docs/README.md](README.md).

## Prerequisites

- amd64 Ubuntu Server nodes, exactly one with the `control_plane` role, which `site.yml`'s opening play checks before it changes a node. It warns of a release core doesn't support (`ubuntu_releases` in `infra/ansible/group_vars/all.yml`: 26.04) or a `gpu` host with no NVIDIA device, and goes on.
- Internet on the nodes and the controller (Linux or macOS, amd64 or arm64) with [mise](https://mise.jdx.dev/getting-started.html).
- Inventory hostnames resolve from the controller and every node.
- One network interface up on each node: k3s registers the address of the default route's interface (core sets no `node-ip`), and pod traffic between nodes uses it, so a second link up (Wi-Fi beside Ethernet) can register the wrong one.
- Core sets up no host firewall. Nodes reach each other on 8472/udp (flannel's VXLAN) and 10250/tcp (the kubelet), and agents reach the control plane on 6443/tcp. The controller reaches every node on 22, the control plane on 6443 by its inventory name, and edge nodes on 443 for `jarvis verify`. LAN clients reach edge nodes on 80 and 443, and on each port a listed feature or app opens there. Nodes reach their time servers on 123/udp, and on 4460/tcp too with NTS on (`chrony_nts`, the default).
- An empty private instance repository. Flux reads it over `ssh://` with a read-only deploy key, or `https://` with no credential (`flux_git_repo_url`), and reads core over `https://` (`core_git_repo_url`). The controller pushes to it with your own credentials, and its git also reads `flux_git_repo_url` (`jarvis doctor`, `jarvis up`): a controller that reaches the forge only over HTTPS rewrites the URL for itself, `git config --global url."https://github.com/".insteadOf "ssh://git@github.com/"`, and Flux keeps its deploy key.
- The env's working age key on the controller (`age_key_file`, one per env, which `jarvis init` and `jarvis env add` write; `SOPS_AGE_KEY_FILE` overrides), mode `0600` and yours (it warns otherwise): `jarvis secrets`, `jarvis encrypt` and any `jarvis site` that touches k3s read it. A label-only run (`--tags labels`) needs none. The recovery key stays offline ([secrets.md](secrets.md#age-key-custody)).
- k3s: core's release (`infra/ansible/group_vars/all.yml`) unless the env sets both `k3s_version` and `k3s_sha256` (the `k3s` line of `https://github.com/k3s-io/k3s/releases/download/<k3s_version>/sha256sum-amd64.txt`, `+` as `%2B`), `k3s_sha256` after `k3s_version`: Renovate's k3s PR moves both.
- A listed feature's own needs are in its contract ([features](../core/feature/CONTRACT.md)).

## Install tools

```bash
mise exec uv -- uv tool install git+https://github.com/<owner>/jarvis@<core tag>
jarvis --help
```

Each command runs at the core release its env pins (`core_git_ref`): jarvis clones that release into `~/.cache/jarvis/core/<tag>-<commit>` once and installs its pinned CLIs and Python packages; `<commit>` is the tag's, which `jarvis render` writes beside the tag in `flux/sync.yaml`. `jarvis doctor` checks the controller; `--env <env>` picks an env when the repository holds several. In a core checkout, `make deps` installs the same toolchain (`mise run deps` installs the operator's set alone, and needs no make), and `jarvis --core <path> <command>` runs that checkout instead of the pin.

## New env

Create an empty private repository on your forge, then:

```bash
jarvis init my-clusters --env home --domain home.lan \
  --repo-url ssh://git@github.com/<you>/my-clusters --node node1.home.lan
cd my-clusters
```

`--node <host>` gives one node every role but `gpu`; `--node <host>:<role>,<role>` per node for more. `--feature <name>` turns a feature on, `--with-examples` turns on the example apps, `--with-agents` adds the agent kit ([agents/README.md](../agents/README.md)), `--ssh-user` and `--time-zone` set those values. From a terminal, init asks for `--env`, `--repo-url`, `--domain`, `--node` and `--ssh-user` when they are left out; `--time-zone` defaults to `Etc/UTC` and `--branch` to `main`. `jarvis init --help` lists every flag.

`jarvis init` makes the git repository, creates the working age key if there is none, prints the **recovery key**'s private half once (store it offline now: [secrets.md](secrets.md#age-key-custody)), writes the env's values, inventory, `.sops.yaml` rule, README, devcontainer, Renovate config and CI caller (unless `--no-ci`), mints the secrets and `ca.crt`, seals a deploy key for an `ssh://` URL and prints its public half, renders `flux/`, and installs a pre-commit hook running `jarvis validate`, whose secret scan also reads what each commit stages (`jarvis doctor` replaces an older release's hook). The env passes `jarvis validate` at once, unless a feature it lists needs a file the owner seals (init names it). It writes k3s's own ranges, `pod_cidr` 10.42.0.0/16 and `service_cidr` 10.43.0.0/16: if your LAN or a VPN uses either, change them before the first `jarvis site`, since a running cluster keeps its ranges. Then:

1. Add the printed deploy key to the repository, read-only.
2. Set up the render App ([Renovate and CI](#renovate-and-ci)).
3. `jarvis node prep <host>` for each host.
4. `git add -A && git commit -m "home: first cluster" && git remote add origin <url> && git push -u origin main`.
5. `jarvis up`: doctor, validate, render check, secrets, site, a wait for Flux, then verify. It fails if Flux isn't Ready within 20 minutes; running it again is safe, since each step changes only what differs.

`jarvis env add <name> --domain <suffix> --node <host>` adds another cluster to the same repository, independent of the others: its own working key (`~/.config/sops/age/<name>.txt` unless `--age-key-file`), its own recovery key, printed once (or `--recovery-recipient`), and its own `.sops.yaml` rule, deploy key, CA and secrets. No env's key opens another's secrets.

Everything under `flux/` is render output, replaced whole by `jarvis render`; a change goes in `values/`. `jarvis validate` runs every env-level check, and the instance CI runs the same command.

### Renovate and CI

`renovate.json` extends core's instance preset at a core tag (`#<tag>`): one PR per pin and env (the core tag, k3s, each app's `version` in `values/apps.yaml`), so each env moves on its own, and one for the instance workflow and the preset together; none merges on its own. Renovate runs only on a repository where its GitHub App is installed. k3s moves with the core release, unless an env sets its own `k3s_version`; that env's k3s PR waits until it is ticked in the repository's Dependency Dashboard issue. `.github/workflows/ci.yml` calls core's instance workflow, which validates each env with its pinned core and, on a Renovate PR, renders and pushes the result. For that push, create a GitHub App once: no webhook, Contents read and write, installed on the instance repository only. Set repository variable `RENDER_CLIENT_ID` to its client ID and secret `RENDER_PRIVATE_KEY` to a private key it generates. Without it, the check names the stale files and the render command.

### Deploy key

An `ssh://` root reads with one read-only deploy key, sealed in `secrets/flux-deploy-key.sops.yaml`. `site.yml` creates `flux-system/flux-deploy-key` from it once. A lost or leaked key: `jarvis secrets --rotate deploy-key` ([secrets.md](secrets.md#changing-recipients-and-rotating-keys)).

## Prepare a data disk

Jarvis never partitions, formats or mounts disks. To keep a host's data off its root disk, mount a filesystem at `/var/lib/jarvis` and set `data_disk: true` on that host:

```bash
ls -l /dev/disk/by-id/
lsblk -o NAME,SIZE,MODEL,SERIAL,MOUNTPOINT /dev/disk/by-id/<disk-id>
sudo mkfs.ext4 -L jarvis-data /dev/disk/by-id/<disk-id>
sudo mkdir -p /var/lib/jarvis
printf '%s\n' 'LABEL=jarvis-data /var/lib/jarvis ext4 defaults,nofail 0 2' | sudo tee -a /etc/fstab
sudo mount /var/lib/jarvis
```

`<disk-id>` is the whole-disk name under `/dev/disk/by-id/`. `mkfs.ext4` erases it: check the `lsblk` line first.

## Prepare a node

```bash
jarvis node prep <hostname> --env <env> --login-user <user>
```

It gives the login user your key with `ssh-copy-id`, then runs `infra/ansible/prep.yml`, which leaves the host with key login and passwordless sudo for the Ansible user; it records the host name and `ssh_user` in the env; a recorded `ssh_user` is kept. What it changes and refuses: [infra/ansible/README.md](../infra/ansible/README.md).

## Secrets, commit, push

`jarvis secrets --env <env>` mints what is missing and changes nothing on a second run. Commit all of `envs/<env>/` and `.sops.yaml`, never the age private key, and push to the branch `flux_git_ref` names before `jarvis site`. What each file is: [secrets.md](secrets.md).

## Bootstrap the cluster

```bash
jarvis site --env <env>
```

It validates the env first. It installs k3s and node labels, writes `~/.kube/jarvis-<env>.yaml`, installs the Flux Operator, and applies the FluxInstance and `sync.yaml` once. Tags and recovery: [infra/ansible/README.md](../infra/ansible/README.md).

## Verify

```bash
jarvis verify --env <env> [--smoke]
```

Each standing check prints `PASS`, `WARN` or `FAIL`; any `FAIL` exits 1. Core's checks always run, and each listed feature's, as its contract's Health says. `LAN HTTPS and certificate` fetches the canary at Traefik's address whatever names it. A `PASS` with a note in brackets is a state that needs nothing yet: a backup or a scheduled job whose first run is still due or running, or a volume its app file declares not backed up. `WARN` is something to tidy, such as what an app the env no longer lists left behind. A backup `FAIL` names its next step. `nodes Ready` fails a node whose kubelet has stopped reporting, and one that runs another k3s release than the env pins (`jarvis up` moves it); `core workloads available` fails until `kubectl rollout status` passes for every Deployment, StatefulSet and DaemonSet in core's namespaces, and names each one that doesn't with kubectl's own lines; `k3s charts deployed` fails a chart k3s installs (Traefik, its CRDs) whose latest Helm release isn't `deployed`, though its Job may read complete, and names that Job, whose logs say why. So right after a boot or a move, verify fails until the cluster is there, and names what it waits on. `--smoke` adds short-lived probes, then removes what it made: a Certificate from the internal CA in namespace `platform-smoke`, and core admission, a dry-run copy of testapp's running pod admitted and refused once unpinned or privileged; each listed feature adds its own, as its contract's Health says. Two `--smoke` runs against one cluster at once collide: they share `platform-smoke`.

## Features

Each feature's steps to turn it on and off are in its contract; [core/feature/CONTRACT.md](../core/feature/CONTRACT.md) lists them.

## Drill and restore

`jarvis drill --env <env>`, `jarvis restore --env <env> --namespace <namespace>` and `jarvis restore --all --env <env>`: [backups.md](backups.md).

## Running it

Updates, the monthly and yearly routine, and what ages: [operations.md](operations.md).
