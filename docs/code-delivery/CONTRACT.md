# CONTRACT: Code delivery

What core needs from its Git host. The only one is GitHub; no env setting selects it.

## Offers

| What | Detail |
| --- | --- |
| Git remotes Flux reads | The env repository (`flux_git_repo_url`: `ssh://`, its host's key in `flux_known_hosts`, or `https://`); core and the apps repository over `https://` |
| Instance CI and Renovate | GitHub Actions and Renovate's GitHub App: `jarvis init` writes the CI caller and `renovate.json` only when `core_git_repo_url` is a GitHub repository ([deploy.md](../deploy.md#renovate-and-ci)) |

## Expects

| What | From |
| --- | --- |
| The env repository holds `flux_git_ref` before `jarvis up` | the operator; `jarvis doctor` names a missing one |

## Health

| Check | Pass |
| --- | --- |
| `jarvis verify`'s `Flux Ready` | every GitRepository Ready for its current spec |
