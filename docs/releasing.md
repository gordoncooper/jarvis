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

## Move an env to a release

An operator moves an env as [operations.md](operations.md#updates) says, following the release's **Upgrading**.

## Unreleased core

`jarvis --core <path>` runs a local core checkout, whatever the env pins, with a warning: for a deliberate run of unreleased core. The installed CLI refuses a command it doesn't know before it hands off, so run a new command through the checkout's own `<path>/.venv/bin/jarvis --core <path>`.
