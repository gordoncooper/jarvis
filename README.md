# Jarvis

A cluster foundation you run on day 1. Each cluster lives in a git repository you own (the instance repository) and pins one release of core (this repository); it moves when you merge the pull request that bumps the pin.

- **The platform:** k3s on Ubuntu Server nodes, with Flux applying everything from your repository; a Gateway API front door with certificates from the cluster's own CA; admission policies; sealed secrets (SOPS and age); and backups of each volume not opted out, with restore and a drill that proves it.
- **Features you switch on:** alerts, DNS for the cluster's names, hosted apps, GPUs, and an off-host copy of the backups.
- **Hosted apps:** anyone's software, each in its own namespace, held there by admission and opened only where your cluster grants it.

It is pre-1.0: each release's **Upgrading** in [CHANGELOG.md](CHANGELOG.md) says what a cluster must do to move to it, and [docs/releasing.md](docs/releasing.md#what-v100-promises) what v1.0.0 will promise.

## Requirements

- Nodes: as [docs/nodes.md](docs/nodes.md) says, with one control-plane node: there is no high-availability control plane.
- GPUs: NVIDIA cards on `gpu` nodes with Ubuntu's `-generic` kernel, with feature `gpu` ([its contract](core/feature/gpu/CONTRACT.md)); a hosted app asks for one by its memory.
- A controller: Linux on amd64, or macOS on Apple silicon, with `curl`, `git` and `openssl`.
- GitHub, for the instance repository's CI and Renovate.

## Start

- **Run a cluster:** the [Quickstart](docs/quickstart.md), one node to a verified cluster.
- **Write an app:** [Write a hosted app](docs/write-a-hosted-app.md).
- **Change core:** [CONTRIBUTING.md](CONTRIBUTING.md).

Every doc, by reader: [docs/README.md](docs/README.md).

## License

[Apache License 2.0](LICENSE). Security reports: [SECURITY.md](SECURITY.md).
