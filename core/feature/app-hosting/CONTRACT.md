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
| `resources` | `cpu`, `memory`: the cap on the namespace's summed requests, and on its summed limits, a rollout's extra pod and a backup's mover included; default 500m, 512Mi |
| `risky` | `privileged`, `root`, `hostNetwork`, `hostPath` |
| `chart` | `url` (`oci://`), `version`, `values`: an upstream chart in place of `deploy/` |

A `deploy/` app may read only these, with a default (`${name:=value}`) where an env may not set one; a chart reads none.

| Variable | Value |
| --- | --- |
| `${app_host}` | `<app>.apps.<dns_suffix>`, for an `ownRoute` entry's route |
| `${need_<need>}` | `<service>.<namespace>.svc.cluster.local:<port>` of the named port providing it; unset from a LAN address |
| `${lan_port_<port>}` | The named port's LAN number |

A name's dashes are underscores in its variable.

## Grants

Each of an app's `grants` in `values/apps.yaml` matches an ask in its file at its tag.

| Grant | Asked by | Opens |
| --- | --- | --- |
| `internet` | `egress.internet` | NetworkPolicy `env-internet`: any port to public addresses, never RFC 1918, `100.64.0.0/10`, link-local or the env's ranges |
| `lan-all` | `egress.lan` | `env-lan-all`: the env's `lan_cidrs` |
| `lan-port <port> <number>` | a named port | LoadBalancer and NetworkPolicy `lan-<port>` at that number on each edge node, named `<app>.apps.<dns_suffix>`; selector and targetPort copied from the port's Service |
| `provide <need> <app>:<port>` | a need | `env-need-<need>` in the caller and `env-from-<caller>-<need>` in the provider, to that port only |
| `provide <need> <cidr> <port>/<protocol>` | a need | `env-need-<need>` to that range and port, inside `lan_cidrs` |
| `privileged`, `root`, `host-network`, `host-path` | its `risky` item | Admission passes it |

## What admission holds

ValidatingAdmissionPolicies (`policies/admission.yaml`) on each namespace labelled `hosting.jarvis.io/app`; `python -m jarvis.apps.check` runs `app-tenant` and `app-file` offline.

| Rule | Policy |
| --- | --- |
| Namespace `app-<name>` exactly when labelled `<name>`; an App only in its own namespace | `app-identity` |
| The tenant writes only in `app-<name>`, and only ConfigMaps, Secrets, Services, PVCs, Deployments, StatefulSets, Jobs, CronJobs, HTTPRoutes, PodDisruptionBudgets, HorizontalPodAutoscalers and its App | `app-tenant` |
| Services are ClusterIP (headless included), with no `externalIPs`, hostname annotation (`coredns.io/hostname`, external-dns) or Traefik annotation; no Job owner, and no added finalizer | `app-tenant` |
| Pod Security `restricted`, and no root, host network, host port or `hostPath`, unless the App asks and the env grants the `risky` item | `app-file`, `app-grants` |
| Volumes only configMap, secret, emptyDir, PVC, projected, downwardAPI, csi or ephemeral | `app-file` |
| Each container's memory request equals its limit (or a limit alone) | `app-file` |
| PriorityClass `hosted-app` only, which MutatingPolicy `app-priority` sets on every workload | `app-file` |
| Each PVC is a declared volume (a StatefulSet's `<volume>-<set>-<n>`), annotated `backup: none` exactly when declared `backup: false`, with no `volumeName`, `dataSource` or `dataSourceRef` | `app-file` |
| Each HTTPRoute hostname is a web entry's, and the tenant ships one only for an `ownRoute` entry | `app-file`, `app-grants` |
| A labelled namespace with no App refuses pods, claims, workloads and routes | `app-file`, `app-grants` |

## Offers

| What | Detail |
| --- | --- |
| Per listed app | Namespace `app-<name>`; tenant `flux-system/app-<name>`, which applies the app at its tag; NetworkPolicies `default-deny`, `same-namespace`, `cluster-dns`, and with a web entry `app-web` (from Traefik); LimitRange `app` (a container that sets none gets limits 100m and 128Mi, requests 50m and 128Mi, so a larger CPU request needs its own limit); ResourceQuota `app` |
| Backups | With the entry's `backups` on (the default) and a `backup: true` volume, its own credential, `secrets/app-<name>/backups-restic-app-<name>.sops.yaml`, minted by `jarvis secrets`. Each PVC backs up to `ns-app-<name>/pvc-<pvc>` on rest-server `platform-backups/restic-apps`, whose login `ns-app-<name>` reaches only that folder |
| Revoking a grant | CronJob `platform-app-hosting/app-grant-revoke`, every five minutes, deletes the Pods, unfinished Jobs and HTTPRoutes a removed grant no longer admits |

## Expects

| What | From |
| --- | --- |
| The apps repository at `repository`, https with no credential; each app at tag `<name>/v<x.y.z>` | the env |
| Its objects meet admission at its tag; a chart's host needs no credential; no Service named `lan-<port>`; no two listed apps make one web name | the app, checked by `jarvis validate` and the app-check Action (`.github/actions/app-check`) |
| Every risky ask has its grant; a need comes from one place; a `lan-port` number core and the node don't hold, and one app's only; `lan_cidrs` (IPv4, inside RFC 1918, clear of the cluster's ranges) for `lan-all` or a provide from the LAN | the env, checked by `jarvis validate` |

## Health

| Check | Pass |
| --- | --- |
| `app-<name>-wiring`, `app-<name>-file`, and the app's Kustomization or HelmRelease | Ready |
| `jarvis verify`'s `hosted app` lines | Each app's namespace baseline, risky grants, routes, LAN ports, needs and backups match the env; `app-grant-revoke` keeps succeeding; a dropped app's namespace is reported. `pod health` warns of an app's pod that isn't Ready or is refused |
| `jarvis verify --smoke` | A risky item the env doesn't grant is refused, and so is a tenant's LoadBalancer |

## Limits

- A new pod can connect anywhere for a fraction of a second, before k3s's network policies reach it.
- Traefik reaches an app's pods on any port once it has a web entry.
- source-controller pulls an app's chart outside the app's egress policy.
- ServiceLB binds one LoadBalancer per number and protocol: `lan-<port>` waits while an old one holds its number.
- Cluster DNS forwards any name, so an app with no `internet` grant can still send data out, or take commands, through lookups.
- `host-network` voids every NetworkPolicy on the app's node, so the app reaches every pod there and the node's own ports; `lan-all`, or a LAN range holding a node, reaches those ports as any LAN device can.
- Movers in app namespaces run privileged, and core's backup login can delete an app's repository, not read it.
- A busy app can slow core: both doors share Traefik.

## Turn it off

1. [Turn off](../../../docs/add-a-hosted-app.md#turn-it-off) each app.
2. Take `app-hosting` out of `features`, render, commit and push. Its objects prune but the App CRD, whose deletion deletes every App. Once `kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml get apps.hosting.jarvis.io -A` lists none, `delete crd apps.hosting.jarvis.io` the same way.
