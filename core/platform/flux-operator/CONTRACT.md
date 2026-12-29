# CONTRACT: platform-flux-operator

The Flux Operator and the Flux controllers it installs, bootstrapped once by Ansible and then reconciled by Flux.

## Offers

| What | Detail |
| --- | --- |
| `jarvis node apply --tags flux-operator` | Makes what the cluster lacks: the operator while its Deployment is absent, `sops-age` and `flux-deploy-key`, and on a new cluster the rebuild hold ([backups](../backups/CONTRACT.md)), the FluxInstance and the env's `flux/sync.yaml` |
| Secret `flux-system/sops-age` | Made with the env's working key alone, with which Flux decrypts every sealed file it applies. One already there is left as it is |
| Secret `flux-system/flux-deploy-key` (an `ssh://` root) | `identity` from `secrets/flux-deploy-key.sops.yaml`, which reads the env repository only; `known_hosts` from `flux_known_hosts`, set again on every run, with no age key, as when a forge's host key changes |
| Tenancy | Each Kustomization and HelmRelease runs as the account it names: core's stages and all they apply as `flux-platform` (`cluster-admin`), an app's own objects as that app's. A reference to another namespace is refused, and only `flux-system` decrypts |
| Drift correction | Each core HelmRelease puts back a field its chart sets, changed by hand, at its next reconcile |

## Expects

| What | From |
| --- | --- |
| `flux/sync.yaml`: the root source, at `flux_git_try_ref` while it is set, else `flux_git_ref`; core's, for a tag at the commit the render's core holds for it; and the root Kustomization | `jarvis render` |
| The env's working key at `age_key_file`, while `sops-age` or an `ssh://` root's `flux-deploy-key` is absent | the owner |

## Health

| Check | Pass |
| --- | --- |
| The operator's pod and Flux's controllers | Ready (`jarvis verify`'s `pod health`) |
| `jarvis verify`'s `Flux Ready` | Every Kustomization, GitRepository and HelmRelease Ready for its current spec, each Kustomization at its source's current revision; a `WARN` while the root source follows another ref than `flux_git_ref` |

## Limits

- A `${…}` with no default that nothing sets fails the reconcile, as it fails `jarvis validate`'s build.
