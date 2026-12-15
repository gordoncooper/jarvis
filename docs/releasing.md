# Releasing core

Core ships as tags, `v<major>.<minor>.<patch>`. An env runs exactly one: `core_git_ref` in `envs/<env>/values/cluster-vars.yaml` and the core `GitRepository` in its `flux/sync.yaml` name `refs/tags/<tag>`, and the render pins the tag's commit beside it. Nothing an env runs follows `main`.

## Cut a release

1. On `main`, open a release PR: rename `## Unreleased` in `CHANGELOG.md` to `## <tag>`, open a new empty `## Unreleased` above it, and set `JARVIS_VERSION` in [quickstart.md](quickstart.md)'s choices to `<tag>`. A release lists every step an env needs beyond the pin and a render under **Upgrading**.
2. Run the `e2e` workflow on the release PR's branch (**Actions**, **e2e**, **Run workflow**). Its `upgrade` job brings an env with every feature on up at the newest release, with that release's own code, moves it to the branch as **Upgrading** says, waits as `jarvis up` does, and runs `jarvis verify --smoke`. It must be green before the tag. A step **Upgrading** adds beyond the pin and a render goes into that job's move in the same PR.
3. Merge it, then tag the merge commit and push the tag:

   ```bash
   git tag -a <tag> <sha> -m "<tag>"
   git push origin <tag>
   ```

4. `.github/workflows/release.yml` publishes the GitHub release with that section as its notes. A tag with no section fails the workflow, and a re-run checks out the same tag: add the section on `main` and cut the next patch release.
5. The tag also runs `e2e`, with the cluster's core at the tag and its `upgrade` job moving from the release before, and `quickstart`, which installs the tag. A red run means the release is broken: fix it on `main` and cut a patch release.

## Move an env to a release

An operator moves an env as [operations.md](operations.md#updates) says, following the release's **Upgrading**.

## Unreleased core

`jarvis --core <path>` runs a local core checkout, whatever the env pins, with a warning: for a deliberate run of unreleased core. The installed CLI refuses a command it doesn't know before it hands off, so run a new command through the checkout's own `<path>/.venv/bin/jarvis --core <path>`.
