# CI

Before you push: `bash ci/run-checks`, `bash ci/lint` and the tests near your change (`.venv/bin/pytest ci/tests/<file>`). CI at the head commit is the record.

## The checks and the suite

`ci/run-checks` runs every check listed in `ci/rule-checks.txt`, each described by the first comment in `ci/checks/<name>`, and fails if any fails. `ci/tests/` holds the pytest suite. Core holds no env: the tests and the env-level checks run on a sample instance written by `jarvis init`'s own code (`ci/tests/sample.py`), so they check exactly what a new env is. The env-level checks live in `jarvis/env/validate.py`; `jarvis validate` runs them on an instance, and `ci/checks/sample-instance` on the sample.

The suite runs in three jobs side by side: `suite (checks)` (the rule checks, lint, and every test but the Ansible role proofs), and the role proofs (`-m roles`, the files in `ROLE_PROOFS` in `ci/tests/conftest.py`) in two halves, `suite (roles_k3s)` and `suite (roles_others)`. The `ci` check passes only when all three do. pytest runs on every CPU (`-n auto`). Each test gets its own `tmp_path`, so tests never share a fixed path; where the temp dir must sit inside a worktree, use `pytest --basetemp=.scratch/tmp`.

A command that reads an app file fetches the env's apps `repository`'s tags (`jarvis/features/app_hosting/checkout.py`); `APPS_REPO`, a checkout with the tags, stands in for it, and the tests tag a copy of the fixture apps repository.

## What a change runs

`ci/select-tests` decides for `ci`, `e2e` and `quickstart` alike, from the files a pull request changes and, for a lock or pin, what moved in it:

| A change to | Tests | e2e | quickstart |
| --- | --- | --- | --- |
| A `release/*` PR touching only `CHANGELOG.md`, `docs/quickstart.md` and `.github/workflows/e2e.yml` | none (the rule checks run) | `upgrade` only | no |
| Any other `release/*` PR with a diff | normal selection | normal selection + `upgrade` | normal selection |
| `*.md` and `LICENSE`, `docs/quickstart.md` aside | none (the rule checks run) | no | no |
| `docs/quickstart.md` | none (the rule checks run) | no | yes |
| `ci/quickstart/` | all | no | yes |
| `ci/e2e/`, `ci/tests/sample.py` | all | yes | no |
| `core/`, `jarvis/`, `schema/`, `infra/inventory/`, Ansible's `ansible.cfg`, `group_vars/` and its `flux-operator`, `backups` and `k3s` roles | all | yes | yes |
| Any other `infra/` file | all | no | yes |
| A package the CLI runs (`[project]`'s dependencies, Ansible, what they pull in), a tool in `mise.toml`, the Python version | all | yes | yes |
| `k3d`, the `kubernetes` package | all | yes | no |
| Any other package or tool (pytest, ruff, etcd), or a setting of pytest or ruff | all | no | no |
| A push to `main` | all | not run | not run |
| Nightly, a `v*` tag, by hand | not run | yes | yes |

A Renovate PR (`renovate/*`) runs only the tests that name its changed files, or every test when it can't place one. A workflow's own file starts it, and `ci/select-tests` starts both.

## End to end

`.github/workflows/e2e.yml` brings up a k3d cluster from the commit under test and runs an operator's checks on it; its scenario steps live in `ci/e2e/` (`platform`, `apps`, `backups`). Its env is written by `jarvis init`'s code (`ci/e2e/make-env`) and sealed to a key that lives only on the runner; Flux reads it from a repository the runner serves (`ci/e2e/env-repo`), and core from this repository at the commit, so the job pushes nothing and runs on a fork's pull request too. Three legs run side by side:

- **every feature on**, on three nodes (a dedicated control plane with the `backup` role, two agents with `workers` and `edge`), with the example apps (`jarvis/kit/examples-apps.yaml`): each step's name says what it proves;
- **rebuilt from the off-host copy**, on the same nodes and features: once an app's volume is backed up, the etcd copy taken and the off-host copy made, the cluster is rebuilt from that copy, its backup folder lost and the restore stopped once as it lifts the hold, as [Rebuild a dead node](../docs/backups.md#rebuild-a-dead-node) says;
- **core only**, on one node: one app's two volumes, one made by hand, backed up and restored (`ci/e2e/two-volumes`), the restore stopped between them and run again, `jarvis verify --smoke`, `jarvis describe` and `jarvis drill`, then App DNS switched on and off again.

It runs nightly, by hand, on every `v*` tag and on every pull request; one whose change reaches no cluster (above) runs no cluster leg. A leg's wait ends as soon as Flux reports a stalled resource, and prints each not-ready pod's waiting reason and message (`ci/e2e/stalled`). Another job, `upgrade (from the last release)`, runs on every `release/*` PR with a diff (a pure one touching only the release files skips the cluster legs, `quickstart` and pytest) as well as on tags, nightly and by hand: it brings the env up at the newest `v*` tag below the commit, with that tag's own code, moves it to the commit as **Upgrading** says, with `jarvis validate` before the push and `jarvis up`'s steps but the host ones after it, and runs `jarvis verify --smoke` ([releasing](../docs/releasing.md#cut-a-release)); where it runs, `e2e` passes only when it does too.

## Quickstart

`.github/workflows/quickstart.yml` runs [docs/quickstart.md](../docs/quickstart.md)'s `bash` blocks as written (`ci/quickstart/script`), with CI's own choices. The `node` job's runner is both controller and node: it runs every command through `jarvis verify --smoke`, turns App DNS on and off, and runs the [etcd cluster reset](../docs/backups.md#etcd-cluster-reset) once. The `controller (macos)` job runs the controller's half on macOS. It installs the pushed tag, or a throwaway tag at the commit, into a throwaway branch as the instance repository; `cleanup` deletes both.

The push includes the instance's CI caller, which a workflow's token may not push, so `node` uses a GitHub App (no webhook; Contents and Workflows read and write; this repository only): variable `QUICKSTART_CLIENT_ID`, secret `QUICKSTART_PRIVATE_KEY`. It runs on every `v*` tag, nightly, by hand, and on a pull request that touches what the Quickstart runs, but not a fork's; it isn't a required check.

## Coding-agent deny lists

`.claude/settings.json` and `.cursor/cli.json` link to the agent kit's deny lists (`jarvis/kit/agents/`), one list in each client's syntax. What they block, and why they are a speed bump: [agents/README.md](../agents/README.md#what-the-kit-relies-on). Keep the two files in step by hand.

## Known weak spots

- **The rendered checks need the network once:** `kubeconform` and `policies` pull each chart and the Kubernetes schemas into `~/.cache/jarvis/`, so a PR that moves a chart pin needs its host up. Helm renders without the release's `postRenderers`, and k3s's own Traefik chart isn't rendered.
- **Flux's offline build isn't the controller:** a `substituteFrom` source must be in the env's tree, and a Kustomization on another source (a hosted app's) is listed but not built.
- **Host steps run in parts:** the k3s role's `main.yml` and `token.yml`'s read of the node token need a real server, and role tests fake `systemctl` and `findmnt`.
- **Renovate isn't run in CI:** after an edit to `renovate.json` or to how a pin is written, run `renovate-config-validator` and `renovate --platform=local --dry-run=extract`, and compare the dependencies it lists.
- **Tests skip a missing tool** (`sops`, `kustomize`, `ansible-playbook`, the API server), except in CI, where it fails: a green local run proves less.
