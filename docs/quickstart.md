# Quickstart

From nothing to a verified cluster on one node. Every command runs on your controller, the machine you work from. CI runs them as written on every release, so if one fails for you, it is a bug: please report it.

## You need

- **A node:** a fresh Ubuntu Server 26.04 machine (amd64) that you can SSH into as a user who can `sudo`. Give it any name that resolves on your controller, by DNS or `/etc/hosts`; its own hostname can differ. The rest it needs: [nodes.md](nodes.md).
- **A controller:** Linux on amd64, or macOS on Apple silicon, with `curl`, `git` and `openssl`, and git set up to push to GitHub as you.
- **An empty private repository on GitHub** for your clusters. Flux reads it with a read-only deploy key that `jarvis init` makes; you push with your own access. A controller that reaches GitHub only over HTTPS: [deploy.md](deploy.md#prerequisites).

## 1. Your choices

Set these once in your shell. Every command after uses them:

- `JARVIS_VERSION`: the core release to start from; this page's own is below.
- `REPO_URL`: your new, empty, private repository, with your GitHub account for `<you>`.
- `BRANCH`: the branch Flux follows.
- `NODE`: your node's name, as your controller resolves it.
- `LOGIN`: the user you log in to the node as.

```bash
JARVIS_VERSION=v0.16.0
REPO_URL=ssh://git@github.com/<you>/my-clusters
BRANCH=main
NODE=node1.home.lan
LOGIN=ubuntu
```

## 2. Install the tools

mise runs uv, which installs the jarvis CLI. The first `jarvis` command downloads the rest, for a few minutes.

```bash
curl -fsSL https://mise.run | sh
export PATH="$HOME/.local/bin:$PATH"
mise exec uv -- uv tool install "git+https://github.com/gordoncooper/jarvis@$JARVIS_VERSION"
```

Both live in `~/.local/bin`, which new shells need on their `PATH` too (on macOS, add the `export` line to `~/.zshrc`); mise needs no activation. uv lists the package as `jarvis==0`; `jarvis --version` names the release.

## 3. Write your repository

```bash
jarvis init my-clusters --env home --domain home.lan --repo-url "$REPO_URL" --branch "$BRANCH" --node "$NODE" --ssh-user "$LOGIN"
cd my-clusters
```

This writes a repository for one cluster, `home`, whose names end in `home.lan`, and makes two age keys that open its secrets: a working key on this machine, and a **recovery key**.

- The recovery key's private half is printed **once**. Store it offline now and prove your copy ([how](secrets.md#age-key-custody)): it opens every secret of this cluster if this machine is lost.
- A **deploy key** is printed for an `ssh://` repository, first in the **Next** list. Add it on GitHub before `jarvis up`, or Flux can't read the repository: **Settings → Deploy keys → Add deploy key**, with **Allow write access** off.
- The cluster takes the ranges `10.42.0.0/16` and `10.43.0.0/16`. If your network uses either, set others now: a running cluster keeps its own ([how](deploy.md#address-ranges)).

More nodes: [nodes.md](nodes.md#shapes). The rest of init's options: `jarvis init --help`.

## 4. Prepare the node

A login with no password needs your public key in its `~/.ssh/authorized_keys` first, and an SSH key with a passphrase works only from an SSH agent.

```bash
jarvis node prep "$NODE" --login-user "$LOGIN"
```

It gives `$LOGIN` your SSH key and passwordless `sudo`, and ends with `PASS`. Run it at a terminal, since it asks two things:

1. Whether to use `$LOGIN` as the Ansible user: press Enter.
2. Whether to add the node's SSH host key: compare the `SHA256:` of its `ED25519` line with what `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` prints at the node's console, then `y`.

It may also ask for `$LOGIN`'s password (once for your key, and as `BECOME password:` for `sudo`), offer to make you an SSH key, or to replace a host key it recorded before.

## 5. Push

```bash
git add -A
git commit -m "home: first cluster"
git remote add origin "$REPO_URL"
git push -u origin "$BRANCH"
```

The commit runs `jarvis validate` first, which downloads charts the first time, and stops on a `FAIL`.

## 6. Bring it up

```bash
jarvis up
jarvis verify --smoke
```

`jarvis up` installs k3s and Flux on the node and ends with `jarvis verify`, `PASS` on every line, in three to ten minutes. `jarvis verify --smoke` then gets a certificate issued and checks that admission refuses a bad pod. [A drill](backups.md#drill) proves the backups once the first hourly etcd copy is made. On one node they share its disk: only the [off-host copy](../core/feature/offsite-backup-copy/CONTRACT.md), a feature, outlives it. `jarvis up` also writes the cluster's kubeconfig, `~/.kube/jarvis-home.yaml`, for a `kubectl` of your own or [core's](backups.md).

## 7. Reach it

- Trust `envs/home/ca.crt` on your devices: it is the root of every certificate the cluster issues.
- Each web name, `testapp.home.lan` and a hosted app's `<app>.apps.home.lan`, must resolve to the node's address wherever you use it. App DNS, a feature, can answer those names from the node ([turn it on](../core/feature/app-dns/CONTRACT.md#turn-it-on)).
- `https://testapp.home.lan`, the cluster's canary, then answers.

## Next

- **Day 2:** install Renovate's GitHub App on the repository and set up the render App ([Renovate and CI](deploy.md#renovate-and-ci)), then keep the cluster current as [operations.md](operations.md) says.
- **More nodes or clusters:** [nodes.md](nodes.md), [deploy.md](deploy.md).
- **A hosted app:** [add-a-hosted-app.md](add-a-hosted-app.md), [write-a-hosted-app.md](write-a-hosted-app.md).
- **When something breaks:** [backups.md](backups.md), [secrets.md](secrets.md).
