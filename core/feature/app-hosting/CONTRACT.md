# CONTRACT: app-hosting

Hosted apps, each a folder in an apps repository, run in `app-<name>` and held there by admission. A feature, `app-hosting`, whose settings are `values/apps.yaml` ([reference](../../../docs/reference.md)). The how-to: [docs/add-a-hosted-app.md](../../../docs/add-a-hosted-app.md).

## The app file

`<name>/app.yaml`, an `App` (`hosting.jarvis.io/v1alpha1`) named like its folder; types and defaults are the CRD's, `crd/app-crd.yaml`.

| Field | Meaning |
| --- | --- |
| `network.web[]` | `service`, `port` (plain HTTP) and an optional `name`: route `app-web[-<name>]` at `<app>[-<name>].apps.<dns_suffix>`, TLS from core. With `ownRoute: true` the app ships it: `hostnames: [${app_host}]`, `parentRefs: [{name: jarvis, namespace: platform-gateway, sectionName: apps}]` |
| `network.ports[]` | Named ports: `name`, `service` (with a selector), `port`, `protocol` |
| `network.needs[]` | What the app must reach, by names it picks |
| `network.egress` | `internet`, `lan`; default false |
| `volumes[]` (required) | Every PVC or claim template: `name`, `backup` |
| `resources` | `cpu`, `memory`: the namespace's cap the app asks (summed requests, and summed limits, a rollout's extra pod and a backup's mover included); default 500m, 512Mi, and above that the env's entry sets it |
| `gpu` | One GPU; `memory` (`<n>G`, in 10⁹ bytes) is the least it has, and `{}` takes any. Each container's `nvidia.com/gpu: 1` becomes core's claim |
| `risky` | `privileged`, `root`, `hostNetwork`, `hostPath` |
| `chart` | `url` (`oci://`), `version`, `values`, and an optional `digest` (`sha256:`), which the cluster pulls: an upstream chart in place of `deploy/` |

A `deploy/` app, and a chart's values and the env's, may read only these, with a default (`${name:=value}`) where an env may not set one; render substitutes a chart's, and a literal `${x}` is written `$${x}`, `$$` as `$$$$`.

| Variable | Value |
| --- | --- |
| `${app_host}` | `<app>.apps.<dns_suffix>`, for an `ownRoute` entry's route |
| `${need_<need>}` | `<service>.<namespace>.svc.cluster.local:<port>` of the named port providing it; unset from a LAN address |
| `${lan_port_<port>}` | The named port's LAN number |

A name's dashes are underscores in its variable.

## Grants and admission

What each grant opens, and what admission holds every app to: [GRANTS.md](GRANTS.md).

## Offers

| What | Detail |
| --- | --- |
| Per listed app | Namespace `app-<name>`; tenant `flux-system/app-<name>`, which applies the app at the commit its tag named when render read it; NetworkPolicies `default-deny`, `same-namespace`, `cluster-dns`, and with a web entry `app-web` (from Traefik); LimitRange `app` (a container that sets none gets limits 100m and 128Mi, requests 50m and 128Mi, so a larger CPU request needs its own limit); ResourceQuota `env-quota`, the entry's `resources` (else the App's), and `app-gpu` (one claim of `gpu.nvidia.com` with the grant `gpu`, none without); with a granted `gpu` ask, ResourceClaimTemplate `env-gpu` at the grant's floor (else the App's), and the grant's node on the namespace |
| A copy | An entry with `app: <folder>` and the key `<folder>-<suffix>` runs that folder at its tag, its App renamed by Flux's `nameSuffix`: its sources, Helm release name and Renovate's dependency are the folder's; everything else is the copy's |
| Backups | With the entry's `backups` on (the default) and a `backup: true` volume, its own credential, `secrets/app-<name>/backups-restic-app-<name>.sops.yaml`, minted by `jarvis secrets`. Each PVC backs up to `ns-app-<name>/pvc-<pvc>` on rest-server `platform-backups/restic-apps`, whose login `ns-app-<name>` reaches only that folder, and which only the app's backup movers reach (NetworkPolicy `env-backups`) |
| An app's own Secrets | Each `secrets/app-<name>/*.sops.yaml` but its backup credential, sealed with `jarvis encrypt --folder app-<name>` in namespace `app-<name>`, which its wiring decrypts and applies; its pods name it. After re-sealing one, restart the pods that read it |
| Revoking a grant | CronJob `platform-app-hosting/app-grant-revoke`, every five minutes, deletes the Pods, unfinished Jobs and HTTPRoutes a removed grant no longer admits, and writes nothing else (ValidatingAdmissionPolicy `app-grant-revoke`) |

## Expects

| What | From |
| --- | --- |
| The apps repository at `repository`, https with no credential; each app at tag `<name>/v<x.y.z>` | the env |
| Its objects meet admission at its tag; a chart's host needs no credential; no Service named `lan-<port>`; no two listed apps make one web name | the app, checked by `jarvis validate` and the app-check Action (`.github/actions/app-check`) |
| Every risky or `gpu` ask has its grant; a need comes from one place; a `lan-port` number core and the node don't hold, and one app's only; `lan_cidrs` (IPv4, inside RFC 1918, clear of the cluster's ranges) for `lan-all` or a provide from the LAN; `resources` for an app asking above 500m or 512Mi (one below the ask warns); a `gpu` grant's floor at or above the App's, its node in the inventory (one without the `gpu` role warns); a copy named `<folder>-<suffix>` | the env, checked by `jarvis validate` |
| DeviceClass `gpu.nvidia.com` for a `gpu` ask; without it, the app's pods wait | [gpu](../gpu/CONTRACT.md) |

## Health

| Check | Pass |
| --- | --- |
| `app-<name>-wiring`, `app-<name>-file`, and the app's Kustomization or HelmRelease | Ready |
| `jarvis verify`'s `hosted app` lines | Each app's namespace baseline and quota, risky and `gpu` grants, routes, LAN ports, needs and backups match the env; each claim holds a card on its grant's node (a claim waiting while another namespace holds a card there warns); `app-grant-revoke` keeps succeeding; a dropped app's namespace is reported. `pod health` warns of an app's pod that isn't Ready or is refused |
| `jarvis verify --smoke` | A risky item the env doesn't grant is refused, and so are a pod's `nvidia.com/gpu` and a tenant's LoadBalancer |

## Limits

- A chart renders as its tenant, so its templates can read a volume's backup credential with Helm's `lookup`; its pods still can't reach the backup server.
- local-path ignores a claim's size, so an app can fill its node's disk through its own volume.
- While Kyverno is down, a new pod of an app's Job starts without `network-hold`: admission leaves Job pods to their Job.
- Traefik reaches an app's pods on any port once it has a web entry.
- source-controller pulls an app's chart outside the app's egress policy.
- ServiceLB binds one LoadBalancer per number and protocol: `lan-<port>` waits while an old one holds its number.
- Cluster DNS forwards any name, so an app with no `internet` grant can still send data out, or take commands, through lookups.
- `host-network` voids every NetworkPolicy on the app's node, so the app reaches every pod there and the node's own ports; `lan-all`, or a LAN range holding a node, reaches those ports as any LAN device can.
- Movers in app namespaces run privileged, and core's backup login can delete an app's repository, not read it.
- A busy app can slow core: both doors share Traefik.
- A card is held by whichever claim gets it first, since DRA doesn't preempt: a copy keeps its card from other apps only where every `gpu` grant names a node.

## Turn it off

1. [Turn off](../../../docs/add-a-hosted-app.md#turn-it-off) each app.
2. Take `app-hosting` out of `features`, render, commit and push. Its objects prune but the App CRD, whose deletion deletes every App. Once `kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml get apps.hosting.jarvis.io -A` lists none, `delete crd apps.hosting.jarvis.io` the same way.
