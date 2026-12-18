# my-clusters

Clusters run by [Jarvis](https://github.com/gordoncooper/jarvis). Each folder under `envs/` is
one cluster: its values, its inventory and its sealed secrets. Everything under an env's `flux/`
is written by `jarvis render`; change `values/` instead.

Run `jarvis --help` from this folder. Each env's age keys, which open its `secrets/`, are not in
this repository, and no env's key opens another env's secrets.

No tools on this machine? Open the folder in its devcontainer (`.devcontainer/`): it installs
mise, uv and the jarvis CLI, and mounts your age keys, kubeconfigs and SSH keys from the machine.
