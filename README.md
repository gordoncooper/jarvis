# Jarvis

A cluster foundation you clone and run on day 1. Each cluster lives in a git repository you own and pins one core release; it moves when you merge the pull request that bumps the pin.

- **The platform:** k3s on Ubuntu Server nodes, with Flux applying everything from your repository; a Gateway API front door with certificates from the cluster's own CA; admission policies; sealed secrets (SOPS and age); and backups of every volume, with restore and a drill that proves it.
- **Features you switch on:** alerts, DNS for the cluster's names, hosted apps, and an off-host copy of the backups.
- **Hosted apps:** anyone's software, each in its own namespace, held there by admission and opened only where your cluster grants it.

It is pre-1.0: each release's **Upgrading** in [CHANGELOG.md](CHANGELOG.md) says what a cluster must do to move to it.

- **Start here:** [Quickstart](docs/quickstart.md), one node to a verified cluster.
- **How it fits together:** [Concepts](docs/concepts.md).
- **Everything else:** [docs/README.md](docs/README.md).

## Requirements

- Nodes: Ubuntu Server 26.04, amd64, with one control-plane host (no high-availability control plane yet).
- GPUs: not yet; a `gpu` host is labelled, with nothing to run on it.
- A controller: macOS or Linux, with `curl` and `git`.
- GitHub for the instance repository's CI and Renovate.

What a node needs: [docs/nodes.md](docs/nodes.md).

## License

[Apache License 2.0](LICENSE). Contributing: [CONTRIBUTING.md](CONTRIBUTING.md). Security reports: [SECURITY.md](SECURITY.md).
