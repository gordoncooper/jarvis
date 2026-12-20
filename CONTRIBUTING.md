# Contributing

Changes come as pull requests against `main`. The repository owner reviews and merges every one.

## Before you start

- Read [docs/concepts.md](docs/concepts.md) for how core fits together, and the `CONTRACT.md` of each component you touch ([docs/README.md](docs/README.md#reference) lists them).
- Install [mise](https://mise.jdx.dev/getting-started.html), then run `make deps` once. It installs the pinned CLIs (`mise.toml`, and the test tools in `mise.dev.toml`, checksums in their locks) and every Python package (`uv.lock`) into `.venv`. Outside `make`, run a tool with `mise exec -- <command>`.

## Making a change

- Branch from current `main`. One pull request per change; keep unrelated changes apart.
- Docs move with the code: what a component offers, expects and how its health is checked goes in its `CONTRACT.md`, in the same pull request.
- Prefer deleting to adding, and use the upstream tool (Flux, kustomize, Helm, Kyverno, Renovate) as it is rather than wrapping it.
- Each test you add or change meets [ci/tests/README.md](ci/tests/README.md).
- Core names no deployment: no env name, hostname, LAN address or numeric user ID, and no secret in the clear. Examples use made-up names and documentation ranges.
- Pin what you add (chart versions, image digests, binary checksums) and let Renovate move it.

## Before you push

Run the checks and the tests near your change, as [ci/README.md](ci/README.md) says. Then fill in the pull request template, starting with its net lines, which [agents/coding-agents.md](agents/coding-agents.md#subtract-first) prints.

## Review and CI

Every pull request runs `ci` (the rule checks and the unit suite), `e2e` (a cluster brought up from the change, when it reaches the cluster) and `quickstart` (the Quickstart's commands as written, when the change reaches them): [ci/README.md](ci/README.md). `ci` and `e2e` are required, on a branch up to date with `main`, and run on a fork's pull request too. `quickstart` needs a key a fork's run can't have, so for a fork the owner runs it on a copy of the branch before merging.

## Coding agents

Agents start at [AGENTS.md](AGENTS.md) and follow [agents/coding-agents.md](agents/coding-agents.md). A second session reviews each of their pull requests with [agents/review.md](agents/review.md).

## License

Contributions are licensed under the [Apache License 2.0](LICENSE), the license of this repository.
