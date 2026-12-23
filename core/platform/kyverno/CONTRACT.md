# CONTRACT: kyverno

Kyverno generates core's backup objects and admits core's workloads by core's rules; a feature brings its own policies (its contract). CEL policies only (`policies.kyverno.io/v1`); no ClusterPolicy or PolicyException.

## Offers

| What | Detail |
| --- | --- |
| HelmRelease `flux-system/kyverno` (`targetNamespace: kyverno`) | OCI chart `ghcr.io/kyverno/charts/kyverno`, pinned by tag and digest in `oci-repository.yaml`, signature not checked; admission and background controllers only; reports and cleanup off; images digest-pinned |
| Core's rules, `rules/` on `platform-configs` | ValidatingPolicies `images-pinned`, `resources`, `probes`, `load-balancers` (`rules/rules.yaml`), Deny, failure policy Fail. At admission they hold in namespaces labelled `jarvis.io/layer` `platform` or `feature`. `images-pinned`, `resources` and `probes` skip an object with an owner, and `probes` a pod that does not restart (`rules/kustomization.yaml`) and three upstream Deployments whose charts ship without both probes (`rules/rules.yaml`); `load-balancers` skips neither. A feature adds its own exception from its Component. `jarvis validate` applies the rules as the env's build makes them, owner and restart conditions included, without the namespace scope, to every object Flux builds from the env's root source and every chart a `flux-platform` HelmRelease installs, with the Git-only rules (`jarvis/checks/git-rules.yaml`: `backups`; `flux-prune`, which keeps Flux from pruning what its Kustomizations apply of the protected kinds; and `flux-identity`, which holds each Kustomization and HelmRelease to the account it may run as, and each tenant's bindings to a narrow role outside `flux-system`) |
| Aggregated ClusterRoles | `kyverno:backup-generate` manages Secrets and ReplicationSources, and reads ConfigMaps (the rebuild hold), PersistentVolumes and VolumeSnapshotClasses, cluster-wide. A feature's policies get their rights from its own aggregated role. The chart's own roles are not edited, and no role core defines updates a Namespace. |

## Expects

| What | From |
| --- | --- |
| Reconciled in `platform-controllers`, before the policies in `platform-configs` | core's Flux layers |
| Each core namespace labelled `jarvis.io/layer` and `pod-security.kubernetes.io/enforce` in its own manifest | the components |

## Health

| Check | Pass |
| --- | --- |
| Deployment `kyverno-admission-controller` | Ready |
| `jarvis verify --smoke`'s `smoke: core admission admits testapp's copy and refuses it unpinned or privileged` | a copy of testapp's running pod is admitted, refused by `images-pinned` once unpinned and by Pod Security once privileged |
