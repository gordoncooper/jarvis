# Deploy

What lies beyond the [Quickstart](quickstart.md). Commands run from the instance repository; `--env <env>` names the env (cluster) when the repository holds several.

## Prerequisites

- Nodes ready as [nodes.md](nodes.md) says.
- Internet on the controller and on the nodes.
- Beyond the nodes' own ports ([nodes.md](nodes.md#what-a-node-needs)): the controller reaches every node on 22, the control plane on 6443 by its inventory name, and edge nodes on 443 for `jarvis verify`; LAN clients reach edge nodes on 80, 443 and each port a listed feature or app opens.
- An instance repository Flux reads over `ssh://` with a read-only deploy key (`flux_git_repo_url`), and core over `https://`. The controller pushes with your own credentials and reads `flux_git_repo_url` too: one that reaches the forge only over HTTPS rewrites the URL for itself, `git config --global url."https://github.com/".insteadOf "ssh://git@github.com/"`.
- A listed feature's own needs are in its contract ([the index](README.md#reference)).

## jarvis up

`jarvis up` runs doctor, validate (the render check included), `jarvis secrets mint` (only what is missing), `jarvis node apply`, a wait of up to 20 minutes for every Flux Kustomization and HelmRelease to be Ready, then `jarvis verify`. While it waits, it says what Flux can't fetch, and follows a push that lands. Each step must pass before the next; running it again is safe. Flux also applies a push on its own within minutes: `jarvis up` is how to wait for it and check it.

`jarvis verify` prints `PASS`, `WARN` or `FAIL` per check, and exits 1 on any `FAIL`, or with the code `jarvis --help` lists when it couldn't check at all, such as 4 with no kubeconfig. A `PASS` with a note in brackets needs nothing yet (a scheduled job's first run still due, a volume declared not backed up); a `WARN` is something to look at, such as an app's pod that isn't Ready. Right after a boot or a move it fails until the cluster is there, naming what it waits on. A listed feature's checks are in its contract's Health.

`jarvis describe` prints what the env is, from its values and its cluster, and judges nothing: that's verify's job. With no subject it prints the brief, the whole env in one view. `describe nodes`, `describe cluster` (core's namespaces) and, with app hosting on, `describe apps` print a table, or one item by name: `jarvis describe nodes node1`. `--json` prints the same model, whose keys aren't stable yet. It reaches no host.

## More envs

```bash
jarvis env add lab --domain lab.lan --node node5.home.lan
jarvis node prep node5.home.lan --env lab --login-user <user>
```

`<user>` is the node's login that can `sudo`. Add the deploy key `jarvis env add` prints to the repository, then commit, push and `jarvis up --env lab`. The new env is independent of the others: its own working and recovery keys (it prints the recovery key too, as `jarvis init` does), `.sops.yaml` rule, CA and secrets. More nodes: [nodes.md](nodes.md).

`jarvis env add` pins the release of the `jarvis` that runs it, or `--core-url` and `--core-ref`'s. Outside `envs/lab/` it changes only `.sops.yaml`, which it writes again whole, without its comments.

To bring back an env you removed, take its rule out of `.sops.yaml` and pass `--new-restic-password`: the new password opens none of its old backups. On its old nodes, [start over](operations.md#start-over) first.

## Address ranges

An env's pods take 10.42.0.0/16 and its services 10.43.0.0/16, k3s's own. If your LAN or a VPN uses either, set `pod_cidr` or `service_cidr` in `values/cluster-vars.yaml` before the first `jarvis up`: a running cluster keeps its ranges.

## k3s

Core pins the k3s release every env runs, unless an env sets both `k3s_version` and, after it, `k3s_sha256` (the `k3s` line of that release's `sha256sum-amd64.txt`). Renovate's k3s PR moves both.

## Renovate and CI

`renovate.json` extends core's instance preset: one PR per pin and env (the core release, k3s, each app's `version`, moving every copy of it), and one for the instance workflow and the preset together; none merges on its own. Renovate runs only where its GitHub App is installed.

`.github/workflows/ci.yml` calls core's instance workflow, which validates each env with its pinned core and, on a Renovate PR, renders and pushes the result. Its one check, `checks / ci`, is green only when every env passes: the one for a ruleset to require. For the push, create a GitHub App once: no webhook, Contents read and write, installed on the instance repository only. Set repository variable `RENDER_CLIENT_ID` to its client ID and secret `RENDER_PRIVATE_KEY` to a private key it generates. Without it, the check names the stale files and the render command.

## Another controller

Clone the instance repository, install the CLI as the Quickstart does, and put each env's working age key at its `age_key_file` ([secrets.md](secrets.md#age-key-custody)), with an SSH key the nodes accept; `jarvis up` writes the kubeconfig. Or open the repository in its devcontainer (`.devcontainer/`), which installs the same tools and mounts the age keys, kubeconfigs and SSH keys of the machine it runs on.
