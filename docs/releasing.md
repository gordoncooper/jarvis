# Releasing core

Core ships as tags (`v<major>.<minor>.<patch>`). An env runs exactly one: `core_git_ref` in
`envs/<env>/values/cluster-vars.yaml` and the core `GitRepository` in `flux/sync.yaml` name
`refs/tags/<tag>`. Nothing an env runs follows `main`.

## Cut a release

1. On `main`, rename `## Unreleased` in `CHANGELOG.md` to `## <tag>` and open a new empty
   `## Unreleased` above it. A minor release lists every env change under **Upgrading**, and until
   v0.9.0 a patch release may list them too. In the
   same PR, set `JARVIS_VERSION` in [quickstart.md](quickstart.md)'s choices to `<tag>`.
2. Run the `e2e` workflow on the release PR's branch (**Actions**, **e2e**, **Run workflow**). Its
   `upgrade` job brings an env with every feature on up at the newest release, with that
   release's own code, moves it to the branch as **Upgrading** says, waits as `jarvis up` does,
   and runs `jarvis verify --smoke`. It must be green before the tag; a step **Upgrading** adds
   beyond the pin and a render goes into that job's move in the same PR.
3. Merge that, then tag the merge commit and push the tag:

   ```bash
   git tag -a <tag> <sha> -m "<tag>"
   git push origin <tag>
   ```

4. `.github/workflows/release.yml` publishes the GitHub release with that section as its notes.
   A tag with no section fails the workflow, and a re-run checks out the same tag: add the section
   on `main` and cut the next patch release.
5. The tag also runs `e2e` with the cluster's core source at the tag itself (its `upgrade` job
   moving from the release before), and `quickstart`:
   the Quickstart's commands as written, installing the tag. A red run means the release is
   broken: fix it on `main` and cut a patch release.

## Move an env to a release

Moving one release at a time is what core tests. Skipping releases is at the operator's own risk:
apply each skipped release's **Upgrading** in `CHANGELOG.md`, oldest first, k3s one minor at a time.

1. Follow the release's **Upgrading** notes in the instance repository, up to the move.
2. Set `core_git_ref` to `refs/tags/<tag>`, run `jarvis render`, which writes the core source's
   ref from it and the tag's commit beside it, and merge. Renovate's core PR does both. Flux
   checks out that commit, so a tag moved since reaches the cluster only through a render.
3. On the controller, `git pull`, then `jarvis up --env <env>` for each env the merge moved. It
   applies the release's host side (k3s, its config, base-os), asks Flux to apply the new core
   at once rather than at its next interval, waits until every layer has, and ends with
   `jarvis verify`. An **Upgrading** step on the cluster comes after it. A release that moves k3s
   takes an etcd snapshot first, so `jarvis drill` fails its etcd check until the next hourly copy
   ([Drill](backups.md#drill)).

Every jarvis command runs the release the env pins, from a cached checkout of the commit its
render pins when the installed CLI is not it, or of the tag's commit now when none is cached, with
a warning naming both when the two differ; offline, the tag's newest cached checkout, with a
warning. A release that adds a command needs that release's CLI installed (the
Quickstart's `uv tool install`, at the tag), since the installed CLI refuses a command it doesn't
know before it hands off. An env that follows a branch runs the branch's tip the same way, with a
warning. `jarvis --core <path>` runs a local checkout anyway, with a warning, for a deliberate run
of unreleased core.
