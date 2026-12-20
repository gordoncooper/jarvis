# CONTRACT: platform configs

The one list of core components on the `platform-configs` Flux stage, joined once rather than once per env.

## Offers

| What | Detail |
| --- | --- |
| `kustomization.yaml` | `backups`, `cert-manager/config`, `traefik/gateway`, `testapp`, `kyverno/rules` |

## Expects

| What | From |
| --- | --- |
| Each env's `flux/platform-configs/kustomization.yaml` lists `core/platform/configs`, the env's bootstrap secrets, each listed feature's `patches/` Component and the Components its render adds, nothing else; a feature's own objects are the `features` stage's ([features](../../feature/CONTRACT.md)) | `jarvis render` |
| Kustomization `platform-configs` decrypts with `sops-age`, substitutes from `cluster-vars`, and depends on `platform-controllers`, which is Ready once everything it applies is (`wait: true`, 15m); it too is Ready only once everything it applies is (`wait: true`) | core's Flux layers |
| The CRDs these objects use: Gateway API's from k3s's `gateway-api-crd` chart ([traefik](../traefik/CONTRACT.md)), the rest from `platform-controllers`; nothing here is also on that path | k3s; `core/platform/kustomization.yaml` |

## Health

| Check | Pass |
| --- | --- |
| Kustomization `platform-configs` | Ready |

Moving an object between this list and another Flux path takes two commits: add and reconcile, then remove.
