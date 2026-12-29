# CONTRACT: app-hosting

Hosted apps, each a folder in an apps repository, run in `app-<name>` and held there by admission. A feature, `app-hosting`, whose settings are `values/apps.yaml` ([reference](../../../docs/reference.md)). The how-to: [write an app](../../../docs/write-a-hosted-app.md), [add it to an env](../../../docs/add-a-hosted-app.md).

## The app file

`<name>/app.yaml`, an `App` (`hosting.jarvis.io/v1`, or until v1.0.0 its old name `v1alpha1`) named like its folder; types and defaults are the CRD's, `crd/app-crd.yaml`.

| Field | Meaning |
| --- | --- |
| `network.web[]` | `service`, `port` (plain HTTP) and an optional `name`: a route at `<app>[-<name>].apps.<dns_suffix>`, TLS from core. With `ownRoute: true` the app ships it at that entry's host (`${app_host}` for the unnamed one), `parentRefs: [{name: jarvis, namespace: platform-gateway, sectionName: apps}]` |
| `network.ports[]` | Named ports: `name`, `service` (with a selector), `port`, `protocol` |
| `network.needs[]` | What the app must reach, by names it picks |
| `network.egress` | `internet`, `lan`; default false |
| `volumes[]` (required) | Every PVC or claim template: `name`, `backup`. Name no StorageClass: each env has its own default, and sets another in a chart app's `values` |
| `resources` | `cpu`, `memory`: the cap on its pods' summed CPU requests and memory; default 500m, 512Mi, and above that the env's entry sets it |
| `gpu` | One GPU; `memory` (`<n>G`, in 10⁹ bytes) is the least it has, and `{}` takes any. Each container's `nvidia.com/gpu: 1`, no init container's, becomes core's claim |
| `risky` | `privileged`, `root`, `hostNetwork`, `hostPath` |
| `chart` | `url` (`oci://`), `version`, `values`, and an optional `digest` (`sha256:`), which the cluster pulls: an upstream chart in place of `deploy/` |

A `deploy/` app, and a chart's values and the env's, may read only these, with a default (`${name:=value}`) where an env may not set one; render substitutes a chart's, and a literal `${x}` is written `$${x}`, `$$` as `$$$$`.

| Variable | Value |
| --- | --- |
| `${app_host}` | `<app>.apps.<dns_suffix>`, the unnamed web entry's host |
| `${need_<need>}` | `<service>.<namespace>.svc.cluster.local:<port>` of the named port providing it, or `<address>:<port>` of its first line naming one LAN address (`/32`) |
| `${lan_port_<port>}` | The named port's LAN number |

A name's dashes are underscores in its variable.

## Grants and admission

What each grant opens, what admission holds every app to, and what neither holds: [GRANTS.md](GRANTS.md).

## Offers

| What | Detail |
| --- | --- |
| Per listed app | Namespace `app-<name>`, where the app's own account applies it at the commit its tag named when render read it. Its pods reach one another and cluster DNS, and Traefik them with a web entry; grants open the rest. A container that sets none gets requests 50m and 128Mi, and a memory limit of 128Mi. ResourceQuota `env-quota` holds its pods, no backup mover, to the entry's `resources` (else the App's) |
| A copy | An entry with `app: <folder>` and the key `<folder>-<suffix>` runs that folder at its tag: its Helm release name and Renovate's dependency are the folder's, and everything else, its App's name included, is the copy's |
| Backups | With the entry's `backups` on (the default) and a `backup: true` volume, its own credential, `secrets/app-<name>/backups-restic-app-<name>.sops.yaml`, made by `jarvis secrets mint`. Each such PVC backs up as core's do ([backups](../../platform/backups/CONTRACT.md)), to `ns-app-<name>/pvc-<pvc>`, by a login that reaches only that folder and that no pod of the app's reads. Left sealed when the env drops the app, it still opens them, for `restic-check`, the off-host copy, and the app if it's listed again |
| An app's own Secrets | Each `secrets/app-<name>/*.sops.yaml` but its backup credential, sealed with `jarvis secrets encrypt --folder app-<name>` for namespace `app-<name>`, where its wiring applies it; its pods name it |
| Revoking a grant | The Pods and unfinished Jobs a removed risky or `gpu` grant no longer admits are deleted within minutes |

## Expects

| What | From |
| --- | --- |
| The apps repository at `repository`, https with no credential; each app at tag `<folder>/v<x.y.z>` | the env |
| Its objects meet what `app-tenant` and `app-file` hold ([GRANTS.md](GRANTS.md#what-admission-holds)); a chart's host needs no credential; its values read only the variables above | the app, checked by `jarvis validate`, and by its author with `jarvis app check <folder>...` or the app-check Action (`.github/actions/app-check`) |
| Every risky or `gpu` ask has its grant; a need comes from one named port, or from LAN addresses; a `lan-port` number and protocol core and the node don't hold, and one app's only; `lan_cidrs` (IPv4, in RFC 1918, clear of the cluster's ranges) for `lan-all` or a provide from the LAN; `resources` for an app asking above the default (one below the ask warns); a `gpu` grant's floor no lower than the App's, and its node in the inventory (without the `gpu` role, a warning); `values` only for a chart app; its backup credential, and its own Secrets sealed for its namespace; no Service `lan-<port>` for a granted port, nor two apps' one web name; a copy named `<folder>-<suffix>` | the env, checked by `jarvis validate` |
| DeviceClass `gpu.nvidia.com` for a `gpu` ask, each card a device with capacity `memory` in a pool named for its node; without it, the app's pods wait | [gpu](../gpu/CONTRACT.md) |

## Health

| Check | Pass |
| --- | --- |
| `app-<name>-wiring`, `app-<name>-file`, and the app's Kustomization or HelmRelease | Ready (`jarvis verify`'s `Flux Ready`) |
| `jarvis verify`'s `hosted app` lines | Each app's namespace has its baseline and quota, the env's `gpu` and risky grants, and its web entries' routes and no others; where the entry's `backups` is on, each volume not declared `backup: false` has a ReplicationSource; each LAN port and need made from a Service still matches it; the job behind a revoke keeps succeeding; where a `gpu` grant names a node, each claim's card is there (a claim waiting while another namespace holds one there warns). A dropped app's namespace warns |
| `jarvis verify`'s `pod health` | An app's pod that isn't Ready or is refused warns |
| `jarvis verify --smoke` | A risky item the env doesn't grant is refused, and so are a pod's `nvidia.com/gpu` and a tenant's LoadBalancer |

## Limits

- Of the objects core makes for an app, only the names in Offers and in [GRANTS.md](GRANTS.md#grants)'s Grants are promised; any other may change in any release.
- Turning an app's `backups` off unregisters its credential, so `restic-check` fails on the backups it has until `<backup_path>/restic/ns-app-<name>` is deleted.
- What an app can still do: [GRANTS.md](GRANTS.md#limits).

## Turn it off

1. [Turn off](../../../docs/add-a-hosted-app.md#turn-it-off) each app.
2. To keep any of their backups, stop here: app hosting stays on with no app listed, and `restic-check` goes on opening them. Otherwise drop each app's as [Retire an app](../../../docs/add-a-hosted-app.md#retire-an-app) says.
3. Take `app-hosting` out of `features`, render, commit and push. Its objects prune but the App CRD, which would take every App with it. Once `kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml get apps.hosting.jarvis.io -A` lists none, `delete crd apps.hosting.jarvis.io` the same way.
