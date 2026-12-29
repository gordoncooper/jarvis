# Releasing core

Core ships as tags, `v<major>.<minor>.<patch>`. An env runs exactly one: `core_git_ref` in `envs/<env>/values/cluster-vars.yaml` and the core `GitRepository` in its `flux/sync.yaml` name `refs/tags/<tag>`, and the render pins the tag's commit beside it. Nothing an env runs follows `main`.

## Cut a release

1. On `main`, open a release PR from a `release/*` branch (for example `release/<tag>`): rename `## Unreleased` in `CHANGELOG.md` to `## <tag>`, open a new empty `## Unreleased` above it, and set `JARVIS_VERSION` in [quickstart.md](quickstart.md)'s choices to `<tag>`. Each PR has kept the section to about 250 words of what an operator or an env sees ([coding-agents.md](../agents/coding-agents.md)), so it moves as it is; it lists every step an env needs beyond the pin and a render under **Upgrading**.
2. Every `release/*` PR runs `e2e`'s `upgrade` job ([End to end](../ci/README.md#end-to-end)); a pure one touching only the release files ([What a change runs](../ci/README.md#what-a-change-runs)) skips the cluster legs, `quickstart` and pytest. Its `upgrade` job must be green before the tag. A step **Upgrading** adds beyond the pin and a render goes into that job's move in the same PR, and comes out in the next release's, since the job always moves from the release before.
3. Merge it, then tag the merge commit and push the tag:

   ```bash
   git tag -a <tag> <sha> -m "<tag>"
   git push origin <tag>
   ```

4. `.github/workflows/release.yml` publishes the GitHub release with that section as its notes. A tag with no section fails the workflow, and a re-run checks out the same tag: add the section on `main` and cut the next patch release.
5. The tag also runs `e2e`, with the cluster's core at the tag, and `quickstart`, which installs the tag. A red run means the release is broken: fix it on `main` and cut a patch release.

## What v1.0.0 promises

From v1.0.0, no upgrade breaks an env without a new major version. Until then, none of this applies: each release's **Upgrading** covers what changed.

**Where it holds,** which is what CI tests on every release:

- **Nodes:** Ubuntu Server 26.04 LTS on amd64.
- **Controllers:** Linux on amd64, and macOS on Apple silicon.
- **k3s:** the release core pins. An env with its own `k3s_version` is outside the promise.

The next Ubuntu LTS (28.04, due April 2028), and arm64 for nodes and Linux controllers, each join in a minor release once CI runs on them. 26.04 leaves only in a major version, and not before its standard support ends in April 2031.

### What is frozen

| Surface | Defined in |
| --- | --- |
| The app file, `hosting.jarvis.io/v1`, and its fields | [`app-crd.yaml`](../core/feature/app-hosting/crd/app-crd.yaml) |
| An env's keys: `values/cluster-vars.yaml`, `switches.yaml`, `apps.yaml` and each feature's own file, and `inventory/hosts.yml` | [`schema/`](../schema/), and each feature's `values.schema.json` |
| A grant's words | [GRANTS.md](../core/feature/app-hosting/GRANTS.md) |
| An instance repository's layout, and the names of the sealed files core reads | [concepts.md](concepts.md#repositories-and-trust), [secrets.md](secrets.md#the-files) |
| Commands, subcommands and flags, the exit codes, and the prefixes `PASS`, `FAIL`, `WARN` and `REFUSE` | `jarvis --help`, `jarvis <command> --help` |
| Two tags of `jarvis node apply --tags`: `feature-hosts` and `flux-operator` | `jarvis node apply --help` |
| At a core tag: the instance workflow's inputs, its secret and its job's name, `ci`, the Renovate preset, and the app-check Action's `path` and `exclude` | [`instance.yml`](../.github/workflows/instance.yml), [`instance.json`](../renovate/instance.json), [`action.yml`](../.github/actions/app-check/action.yml) |
| Each contract's Offers, `GET /cluster` of `cluster-read` among them | [the contracts](README.md#reference) |
| The agent kit's deny lines, and the module paths they name | [`jarvis/kit/agents/`](../jarvis/kit/agents/) |

Not frozen: what `jarvis render` writes into `flux/`, any other tag or module path, the words after a line's prefix, and `jarvis describe --json`.

### How a frozen surface changes

- **Within a major version,** only by an addition, or by loosening a refusal. A default that changes what a running env does is a breaking change.
- **To rename or drop something,** a minor release marks it Deprecated in `CHANGELOG.md`, with what replaces it, and the CLI or `jarvis validate` prints a `WARN` naming the release that drops it. It keeps working for at least two minor releases, and goes only in a major version, with its **Upgrading**.

## Move an env to a release

An operator moves an env as [operations.md](operations.md#updates) says, following the release's **Upgrading**.

## Unreleased core

`jarvis --core <path>` runs a local core checkout, whatever the env pins, with a warning: for a deliberate run of unreleased core.
