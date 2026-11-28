# CONTRACT: add-ons

An add-on is a namespaced, swappable service on top of core (a chat bot, the code factory), off until an env lists it under `addons` in `values/switches.yaml`. Core and add-ons are one trusted zone; hosted apps are not add-ons. None ships yet, so this is the stage alone: what an add-on meets (its namespaces, tenant, secrets, checks and exposure) is written with the first one.

## Offers

| What | Detail |
| --- | --- |
| The services stage | Flux Kustomization `flux-system/services`, as the platform account, applies `addons/` with each listed add-on as one of its `spec.components`. With none listed it applies nothing |

## Expects

| In `addons/<name>/` | Rule |
| --- | --- |
| `kustomization.yaml` | A kustomize `Component`; a listed name with none is refused (`jarvis validate`, `jarvis render`) |
| Workloads | `policies` (`jarvis validate`) |

## Health

| Check | Pass |
| --- | --- |
| `services` | Ready (`jarvis verify` waits on every Kustomization) |
