# CONTRACT: platform-flux-operator

The Flux Operator and the Flux controllers it installs, bootstrapped once by Ansible and then reconciled by Flux.

## Offers

| What | Detail |
| --- | --- |
| HelmRelease `flux-system/flux-operator` | OCI chart `ghcr.io/controlplaneio-fluxcd/charts/flux-operator`; pinned by `spec.ref.tag` and `spec.ref.digest` in `oci-repository.yaml`, and Flux checks its cosign keyless signature from the publisher's release workflow (`spec.verify`); the Ansible role installs it by that URL and digest |
| FluxInstance (`core/flux/flux-instance.yaml`) | The controllers only, no `sync`; `cluster.multitenant: true`, so a cross-namespace reference is refused and an object naming no account runs as its namespace's `default` |
| helm-controller | `--override-manager=helm`, so drift detection takes the fields the Helm CLI holds. Each core HelmRelease sets `driftDetection: enabled`: a reconcile, every 30 minutes, puts back a field its chart sets, changed by hand |
| Accounts (`core/flux/identities.yaml`) | `flux-platform` (`cluster-admin`) runs `platform-controllers`, `platform-configs`, `features`, their HelmReleases, and what a feature applies as the platform (its contract). A tenant account a feature makes holds Roles in its own namespace only, and no ClusterRoleBinding names one. The root Kustomization runs as `kustomize-controller`. Only `flux-system` decrypts. |
| `flux-system/flux-deploy-key` (an `ssh://` root) | `identity` from `secrets/flux-deploy-key.sops.yaml`; `known_hosts` from `flux_known_hosts` (the schema's default is GitHub's published key). Created once by Ansible, which sets `known_hosts` again on every run; not reconciled by Flux. Reads the env repository only. |
| Bootstrap (flux-operator role) | While the operator Deployment is absent: installs the chart with the controller's pinned Helm (`mise.toml`) and the HelmRelease's values, and the HelmRelease takes the release over, retrying a failure every minute, never uninstalling or rolling back the operator. While the root GitRepository is absent: sets the rebuild hold where [backups](../backups/CONTRACT.md) says, applies the FluxInstance, then the env's `sync.yaml`, as `kustomize-controller`. So Flux alone owns them all. Afterwards applies none. |

## Expects

| What | From |
| --- | --- |
| `flux/sync.yaml`: GitRepository `flux-system` (`flux_git_repo_url` at `flux_git_try_ref` while it is set, else `flux_git_ref`, including `core` at `core/`), GitRepository `core` (`core_git_repo_url` at `core_git_ref`, public; for a tag, at the commit the render's core holds for it, `ref.commit`, read hourly), root Kustomization `flux-system` applying `./envs/<env>/flux` with `postBuild.substitute: {jarvis_env: <env>}` | `jarvis render`; `jarvis up` applies its GitRepository `flux-system` as `kustomize-controller` when the cluster's root source follows another ref |
| Every other Kustomization and HelmRelease names `spec.serviceAccountName` | policy `flux-identity` (`jarvis validate`'s `policies`) |

## Health

| Check | Pass |
| --- | --- |
| HelmRelease `flux-operator`, Deployment `flux-operator` | Ready, Available |
| `jarvis verify`'s `Flux Ready` | GitRepositories `flux-system` and `core` Ready, as every Flux object; a `WARN` while `flux-system` follows another ref than `flux_git_ref` |

When GitHub rotates its SSH host key, the schema's default moves in a core release; an env that sets `flux_known_hosts` updates it. The next `jarvis site --tags flux-operator` writes it into `flux-deploy-key`, with no age key.
