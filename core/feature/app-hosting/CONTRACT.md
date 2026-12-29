# CONTRACT: app-hosting

Hosted apps, each a folder in an apps repository, run in `app-<name>` and held there by admission. A feature, `app-hosting`, whose settings are `values/apps.yaml` ([reference](../../../docs/reference.md)). The how-to: [write an app](../../../docs/write-a-hosted-app.md), [add it to an env](../../../docs/add-a-hosted-app.md).

## The app file

`<name>/app.yaml`, an `App` (`hosting.jarvis.io/v1`, or until v1.0.0 its old name `v1alpha1`) named like its folder; types and defaults are the CRD's, `crd/app-crd.yaml`.

| Field | Meaning |
| --- | --- |
| `network.web[]` | `service`, `port` (plain HTTP) and an optional `name`: route `app-web[-<name>]` at `<app>[-<name>].apps.<dns_suffix>`, TLS from core. With `ownRoute: true` the app ships it at that entry's host (`${app_host}` for the unnamed one), `parentRefs: [{name: jarvis, namespace: platform-gateway, sectionName: apps}]` |
| `network.ports[]` | Named ports: `name`, `service` (with a selector), `port`, `protocol` |
| `network.needs[]` | What the app must reach, by names it picks |
| `network.egress` | `internet`, `lan`; default false |
| `volumes[]` (required) | Every PVC or claim template: `name`, `backup`. Neither the file nor `deploy/` names a StorageClass; the env may, in a chart app's `values` |
| `resources` | `cpu`, `memory`: the namespace's cap the app asks; default 500m, 512Mi, and above that the env's entry sets it |
| `gpu` | One GPU; `memory` (`<n>G`, in 10⁹ bytes) is the least it has, and `{}` takes any. Each container's `nvidia.com/gpu: 1` becomes core's claim |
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
| Per listed app | Namespace `app-<name>`; tenant `flux-system/app-<name>`, which applies the app at the commit its tag named when render read it; NetworkPolicies `default-deny`, `same-namespace`, `cluster-dns`, and with a web entry `app-web` (from Traefik); LimitRange `app` (a container that sets none gets requests 50m and 128Mi, a memory limit of 128Mi, and no CPU limit); ResourceQuota `env-quota` at the entry's `resources` (else the App's), over the CPU requests and the memory of the pods at PriorityClass `hosted-app`: every one of the app's, no backup mover; ResourceQuota `app-nodeports` (none); ResourceQuota `app-gpu` (one `gpu.nvidia.com` device with the grant `gpu`, none without); with a granted `gpu` ask, ResourceClaimTemplate `env-gpu` at the grant's floor (else the App's), and the grant's node as the namespace's annotation `hosting.jarvis.io/gpu-node` |
| A copy | An entry with `app: <folder>` and the key `<folder>-<suffix>` runs that folder at its tag, its App renamed by Flux's `nameSuffix`: its sources read the folder, its Helm release name and Renovate's dependency are the folder's, and everything else is the copy's |
| Backups | With the entry's `backups` on (the default) and a `backup: true` volume, its own credential, `secrets/app-<name>/backups-restic-app-<name>.sops.yaml`, made by `jarvis secrets mint`. Each PVC backs up to `ns-app-<name>/pvc-<pvc>` on rest-server `platform-backups/restic-apps`, whose login `ns-app-<name>` reaches only that folder, and which only the app's backup movers reach (NetworkPolicy `env-backups`). Left sealed when the env drops the app, it still opens those backups: for `restic-check`, the off-host copy, and the app itself if it's listed again |
| An app's own Secrets | Each `secrets/app-<name>/*.sops.yaml` but its backup credential, sealed with `jarvis secrets encrypt --folder app-<name>` in namespace `app-<name>`, which its wiring decrypts and applies; its pods name it |
| Revoking a grant | CronJob `platform-app-hosting/app-grant-revoke`, every five minutes, deletes the Pods, unfinished Jobs and HTTPRoutes a removed grant no longer admits, or all of them once the App is gone, and writes nothing else (ValidatingAdmissionPolicy `app-grant-revoke`) |

## Expects

| What | From |
| --- | --- |
| The apps repository at `repository`, https with no credential; each app at tag `<folder>/v<x.y.z>` | the env |
| Its objects meet admission at its tag; a chart's host needs no credential; its values read only the variables above | the app, checked by `jarvis validate`, and by its author with `jarvis app check <folder>...` or the app-check Action (`.github/actions/app-check`) |
| Every risky or `gpu` ask has its grant; a need comes from one place; a `lan-port` number core and the node don't hold, and one app's only; `lan_cidrs` (IPv4, inside RFC 1918, clear of the cluster's ranges) for `lan-all` or a provide from the LAN; `resources` for an app asking above 500m or 512Mi (one below the ask warns); a `gpu` grant's floor at or above the App's, its node in the inventory (one without the `gpu` role warns); `values` only for a chart app; an app's own Secrets sealed for its namespace; no Service `lan-<port>` for a granted port, nor two apps' one web name; a copy named `<folder>-<suffix>` | the env, checked by `jarvis validate` |
| DeviceClass `gpu.nvidia.com` for a `gpu` ask, each card a device with capacity `memory` in a pool named for its node; without it, the app's pods wait | [gpu](../gpu/CONTRACT.md) |

## Health

| Check | Pass |
| --- | --- |
| `app-<name>-wiring`, `app-<name>-file`, and the app's Kustomization or HelmRelease | Ready |
| `jarvis verify`'s `hosted app` lines | Each app's namespace baseline and quota, risky and `gpu` grants, routes, LAN ports, needs and backups match the env; where a `gpu` grant names a node, each claim's card is there (a claim waiting while another namespace holds a card there warns); `app-grant-revoke` keeps succeeding; a dropped app's namespace is reported. `pod health` warns of an app's pod that isn't Ready or is refused |
| `jarvis verify --smoke` | A risky item the env doesn't grant is refused, and so are a pod's `nvidia.com/gpu` and a tenant's LoadBalancer |

## Limits

What neither the grants nor admission hold: [GRANTS.md](GRANTS.md#limits).

## Turn it off

1. [Turn off](../../../docs/add-a-hosted-app.md#turn-it-off) each app.
2. Choose what happens to the removed apps' backups. To keep them, stop here: app hosting stays on with no app listed, and `restic-check` goes on opening them. To drop them, delete each app's credential, `secrets/app-<name>/backups-restic-app-<name>.sops.yaml` (Git history keeps it), then render, commit and push; run `jarvis app remove <name>` again, which deletes its Secret; and as root on the backup node delete `<backup_path>/restic/ns-app-<name>`, or `restic-check` fails on it.
3. Take `app-hosting` out of `features`, render, commit and push. Its objects prune but the App CRD, whose deletion deletes every App. Once `kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml get apps.hosting.jarvis.io -A` lists none, `delete crd apps.hosting.jarvis.io` the same way.
