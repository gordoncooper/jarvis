# Releasing core

Core ships as tags (`v<major>.<minor>.<patch>`). An env runs exactly one: `core_git_ref` in
`envs/<env>/values/cluster-vars.yaml` and the core `GitRepository` in `flux/sync.yaml` name
`refs/tags/<tag>`. Nothing an env runs follows `main`.

## Cut a release

1. On `main`, rename `## Unreleased` in `CHANGELOG.md` to `## <tag>` and open a new empty
   `## Unreleased` above it. A minor release lists every env change under **Upgrading**, and until
   v0.9.0 a patch release may list them too. In the
   same PR, set `JARVIS_VERSION` in [quickstart.md](quickstart.md)'s choices to `<tag>`.
2. Merge that, then tag the merge commit and push the tag:

   ```bash
   git tag -a <tag> <sha> -m "<tag>"
   git push origin <tag>
   ```

3. `.github/workflows/release.yml` publishes the GitHub release with that section as its notes.
   A tag with no section fails the workflow; add the section and re-run it.
4. The tag also runs `e2e` with the cluster's core source at the tag itself, and `quickstart`:
   the Quickstart's commands as written, installing the tag. A red run means the release is
   broken: fix it on `main` and cut a patch release.

## Move an env to a release

1. Follow the release's **Upgrading** notes in the instance repository, up to the move.
2. Set `core_git_ref` to `refs/tags/<tag>`, run `jarvis render`, which writes the core source's
   ref from it, and merge. Renovate's core PR does both.
3. On the controller, `git pull`, then `jarvis up --env <env>` for each env the merge moved. It
   applies the release's host side (k3s, its config, base-os), asks Flux to apply the new core
   at once rather than at its next interval, waits until every layer has, and ends with
   `jarvis verify`. An **Upgrading** step on the cluster comes after it.

Every jarvis command runs the release the env pins, from a cached checkout of the tag when the
installed CLI is not it. An env that follows a branch runs the branch's tip the same way, with a
warning. `jarvis --core <path>` runs a local checkout anyway, with a warning, for a deliberate run
of unreleased core.
