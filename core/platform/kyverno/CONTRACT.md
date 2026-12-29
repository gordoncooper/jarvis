# CONTRACT: kyverno

Kyverno generates core's backup objects and admits core's workloads by core's rules, all in CEL policies (`policies.kyverno.io/v1`); a feature brings its own policies (its contract).

## Offers

| What | Detail |
| --- | --- |
| Core's rules at admission (`rules/`) | In namespaces labelled `jarvis.io/layer` `platform` or `feature`: every image by digest (`images-pinned`); CPU and memory requests and a memory limit on every container, and no CPU limit on a long-running one (`resources`); both probes on a long-running one (`probes`), but for the upstream Deployments `rules.yaml` names; no LoadBalancer Service (`load-balancers`). What a controller made from an admitted object isn't asked again. A feature adds its own exception from its `patches/` |
| Core's rules in `jarvis validate` | The same, over every object Flux builds from the env's root source and every chart core's HelmReleases install, with the Git-only rules `backups`, `flux-prune` and `flux-identity`; `jarvis/checks/git-rules.yaml` says what each holds |
| Rights for generated backups | Kyverno's admission and background controllers manage Secrets and ReplicationSources, and read ConfigMaps, PersistentVolumes and VolumeSnapshotClasses, cluster-wide |

## Expects

| What | From |
| --- | --- |
| Each core namespace labelled `jarvis.io/layer` and `pod-security.kubernetes.io/enforce` in its own manifest | the components |

## Health

| Check | Pass |
| --- | --- |
| Deployments `kyverno-admission-controller` and `kyverno-background-controller` | Ready (`jarvis verify`'s `core workloads available`) |
| `jarvis verify --smoke`'s `smoke: core admission admits testapp's copy and refuses it unpinned or privileged` | a copy of testapp's running pod is admitted, refused by `images-pinned` once unpinned and by Pod Security once privileged |

## Limits

- Its admission and background controllers can read and write every Secret.
- It runs for core's policies: no policy reports, cleanup policies or PolicyExceptions.
- Core pins the chart by digest, and nothing checks its signature.
