# Quickstart

From nothing to a verified cluster on one node. Every command below runs on your controller, the machine you work from. CI runs these commands as written on every release (`.github/workflows/quickstart.yml`), so if one fails for you, it is a bug: please report it.

## You need

- **A node:** a fresh Ubuntu Server 26.04 machine (amd64) that you can SSH into as a user who can `sudo`. Give it a name that your DNS resolves, from the controller and from the node itself. [nodes.md](nodes.md) has the recommended setup: firmware, install, a data disk and the network.
- **A controller:** macOS or Linux, with `curl` and `git`, and git set up to push to GitHub as you (`user.name`, `user.email`, and an SSH key or credential GitHub accepts).
- **An empty private repository on GitHub** for your clusters. Flux reads it with a read-only deploy key that `jarvis init` makes; you push with your own access. A controller that reaches GitHub only over HTTPS: [deploy.md](deploy.md#prerequisites).

## 1. Your choices

Set these once in your shell. Every command after uses them.

```bash
# Your choices: every command below reads them.
JARVIS_VERSION=v0.8.9                            # the core release to start from
REPO_URL=ssh://git@github.com/<you>/my-clusters  # your new, empty, private repository
BRANCH=main                                      # the branch Flux follows
NODE=node1.home.lan                              # your node's name; your DNS resolves it
LOGIN=ubuntu                                     # the user you log in to the node as
```

## 2. Install the tools

mise runs uv, uv installs the jarvis CLI, and jarvis installs everything else it needs at the versions your cluster's core release pins, on first use.

```bash
curl -fsSL https://mise.run | sh
export PATH="$HOME/.local/bin:$PATH"
mise exec uv -- uv tool install "git+https://github.com/gordoncooper/jarvis@$JARVIS_VERSION"
```

`jarvis` and `mise` both live in `~/.local/bin`. Ubuntu puts it on your `PATH` at login; on macOS, add `export PATH="$HOME/.local/bin:$PATH"` to `~/.zshrc`.

## 3. Write your repository

```bash
jarvis init my-clusters --env home --domain home.lan --repo-url "$REPO_URL" --branch "$BRANCH" --node "$NODE" --ssh-user "$LOGIN"
cd my-clusters
```

This writes a whole repository for one cluster, `home`, whose services are named under `home.lan`. It holds the cluster's values, its inventory, its sealed secrets and its Flux wiring, plus CI and Renovate setup. It also makes two age keys, which open the secrets: a working key on this machine, and a **recovery key**.

- The recovery key's private half is printed **once**. Store it offline now, on paper or in a password manager entry you don't use day to day. It opens every secret of this cluster if this machine is lost.
- A **deploy key** is printed for an `ssh://` repository. Add it on GitHub: the repository's **Settings → Deploy keys → Add deploy key**, with **Allow write access** off.

`jarvis init --help` lists the rest: more nodes (`--node` per host, with roles), features (`--feature app-dns`), the example apps (`--with-examples`), and the coding-agent kit (`--with-agents`).

## 4. Prepare the node

```bash
jarvis node prep "$NODE" --login-user "$LOGIN"
```

It gives `$LOGIN`, the user Ansible will use too (`--ssh-user` above), your SSH key (`ssh-copy-id`) and passwordless `sudo`, and installs `python3` if it is missing. It asks four things:

1. Whether to use the recorded Ansible user: press Enter.
2. Whether to add the node's SSH host key: check the fingerprint against the node's console, then `y`.
3. The node's short hostname: press Enter to keep it.
4. Whether to turn SSH password login off: your choice (`y` is safer).

`ssh-copy-id` asks for `$LOGIN`'s password once if your key isn't on the node yet, and Ansible asks for it as `BECOME password:` if `$LOGIN` needs one for `sudo`. It may also offer to make you an SSH key if you have none, to replace a host key it recorded before, or to go on with the node's clock unsynced. A new short hostname is written into `envs/home/inventory/hosts.yml`.

## 5. Push

```bash
git add -A
git commit -m "home: first cluster"
git remote add origin "$REPO_URL"
git push -u origin "$BRANCH"
```

The commit runs the pre-commit hook `jarvis init` installed: `jarvis validate`.

## 6. Bring it up

```bash
jarvis up
jarvis verify --smoke
```

`jarvis up` checks this machine, the values and the render, and installs k3s and Flux on the node. It then waits for every Flux Kustomization and HelmRelease to be Ready, and ends with `jarvis verify`: `PASS` on every line, with a note in brackets for scheduled jobs that have not run yet. It takes three to ten minutes, depending on the node's CPUs and download speed. `jarvis verify --smoke` then uses each capability once (a certificate from the cluster's CA and core admission, plus each listed feature's own probe) and cleans up after itself.

## 7. Reach it

- Trust `envs/home/ca.crt` on your devices: it is the root of every certificate the cluster issues.
- Point `*.home.lan` at the node in your DNS (a wildcard record). Or turn App DNS on ([its steps](../core/feature/app-dns/CONTRACT.md#turn-it-on)), and once `jarvis up` has passed with it, have your router forward `home.lan` to the node (to every `edge` node, once there are more).
- `https://testapp.home.lan` then answers. It is the cluster's canary.

## Next

- **Another cluster in the same repository:** `jarvis env add lab --domain lab.lan --node <host>`. It prints lab's own recovery key once (store it offline as in step 3) and, for an `ssh://` repository, lab's own deploy key: add it on GitHub as in step 3. Then `jarvis node prep <host> --env lab --login-user "$LOGIN"`, commit and push, and `jarvis up --env lab` and `jarvis verify --env lab --smoke`.
- **Day 2:** install Renovate's GitHub App on the repository. It opens a pull request for each new core or app release; CI renders and checks each one, so you review and merge, then `git pull` and `jarvis up`. Monthly, `jarvis node update` patches and reboots the node. The whole routine: [operations.md](operations.md).
- **A hosted app, or recovery:** [deploy.md](deploy.md), [add-a-hosted-app.md](add-a-hosted-app.md), [backups.md](backups.md), [secrets.md](secrets.md).
- **Another machine, or a teammate:** open the repository in its devcontainer (`.devcontainer/`). It installs the same tools in a container and mounts your age keys, kubeconfigs and SSH keys. It needs the repository, so it cannot run `jarvis init` itself.
