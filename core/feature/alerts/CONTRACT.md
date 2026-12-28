# CONTRACT: alerts

Flux's notification-controller posts each failed Kustomization or HelmRelease reconcile to one target the env owner picks. A feature: `alerts` under `features`.

## Offers

| What | Detail |
| --- | --- |
| Alert `flux-system/alerts` | Every Kustomization and HelmRelease in `flux-system`, hosted apps' included; `error` events only |
| Provider `flux-system/alerts` | Type `${alerts_provider}`, address from Secret `alerts-notify` |

## Expects

| What | From |
| --- | --- |
| `alerts_provider` | `values/alerts.yaml`, optional ([reference](../../../docs/reference.md); default `generic`): a [Flux Provider type](https://fluxcd.io/flux/components/notification/providers/) whose whole target is its `address` |
| Secret `flux-system/alerts-notify`, key `address` | `secrets/alerts-notify.sops.yaml`, sealed by the owner with `jarvis secrets encrypt` |
| notification-controller | The FluxInstance ([flux-operator](../../platform/flux-operator/CONTRACT.md)) |

## Health

| Check | Pass |
| --- | --- |
| Kustomization `features` | Ready (`jarvis verify`'s `Flux Ready`): the Provider, the Alert and Secret `alerts-notify` are applied |

## Turn it on

1. Make the target: a Discord or Slack webhook, a Teams or Google Chat one, or any URL that takes a JSON POST (an ntfy topic, with `alerts_provider` left at `generic`). Set `alerts_provider` in `values/alerts.yaml` to its Flux type.
2. Write a mode `0600` manifest outside the repo:

   ```yaml
   apiVersion: v1
   kind: Secret
   metadata:
     name: alerts-notify
     namespace: flux-system
   stringData:
     address: <webhook URL>
   ```

3. `jarvis secrets encrypt --env <env> --name alerts-notify <manifest>`, then delete the manifest.
4. List `alerts` under `features`, `jarvis render --env <env>`, commit and push, then `jarvis up --env <env>`.

## Turn it off

Take `alerts` out of `features`, render, commit and push, then `jarvis up --env <env>`: the Provider, the Alert and Secret `alerts-notify` are gone once it ends; a Secret sealed with `prune: disabled` stays until deleted by hand. `secrets/alerts-notify.sops.yaml` and `values/alerts.yaml` stay in Git, not applied.

## Limits

- Delivery isn't tested: a target that refuses the post, or a wrong `address`, shows nowhere in `jarvis verify`.
