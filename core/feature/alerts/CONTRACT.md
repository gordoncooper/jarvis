# CONTRACT: alerts

Flux's notification-controller posts each failed reconcile to one target the env owner picks. A feature: `alerts` under `features`.

## Offers

| What | Detail |
| --- | --- |
| Alert `flux-system/alerts` | Every Kustomization and HelmRelease in `flux-system`, hosted apps' included; `error` events only |
| Provider `flux-system/alerts` | Type `${alerts_provider}`, address from Secret `alerts-notify` |

## Expects

| What | From |
| --- | --- |
| `alerts_provider` | `values/alerts.yaml`, optional ([reference](../../../docs/reference.md); default `generic`): a [Flux Provider type](https://fluxcd.io/flux/components/notification/providers/) whose whole target is its `address` |
| Secret `flux-system/alerts-notify`, key `address` | `secrets/alerts-notify.sops.yaml`, sealed by the owner with `jarvis encrypt` |
| notification-controller | The FluxInstance ([flux-operator](../../platform/flux-operator/CONTRACT.md)) |

## Health

| Check | Pass |
| --- | --- |
| Kustomization `features` | Ready: the Provider, the Alert and Secret `alerts-notify` are applied |
| e2e | A failed reconcile reaches the alerts target |

## Turn it off

Take `alerts` out of `features` and render. The Provider, the Alert and Secret `alerts-notify` prune; a Secret sealed with `prune: disabled` (as these docs once said) stays until deleted by hand. `secrets/alerts-notify.sops.yaml` and `values/alerts.yaml` stay in Git, unread.
