# CONTRACT: platform configs

The one list of core components on the `platform-configs` Flux stage (`kustomization.yaml`). It offers an env nothing to build on: the stage and its list are core's to change in any release.

## Expects

| What | From |
| --- | --- |
| Each env's `flux/platform-configs/kustomization.yaml` lists `core/platform/configs`, the env's bootstrap secrets, each listed feature's `patches/` Component and the Components its render adds, nothing else; a feature's own objects are the `features` stage's ([features](../../feature/CONTRACT.md)) | `jarvis render` |
| Secret `flux-system/sops-age`, and ConfigMap `flux-system/cluster-vars` | [flux-operator](../flux-operator/CONTRACT.md); `jarvis render` |
| The CRDs these objects use, and the webhooks that check them | k3s's `gateway-api-crd` chart for Gateway API's ([traefik](../traefik/CONTRACT.md)); the `platform-controllers` stage, applied first, for the rest |

## Health

| Check | Pass |
| --- | --- |
| Kustomization `platform-configs` | Ready (`jarvis verify`'s `Flux Ready`): everything it applies is |

## Limits

- While it isn't Ready, `features` and every hosted app's wiring wait, so no change to either reaches the cluster.
