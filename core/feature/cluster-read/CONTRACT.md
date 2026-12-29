# CONTRACT: cluster-read

A read-only in-cluster HTTP service that caches cluster topology and kubelet node/pod stats for hosted apps granted a need for it. A feature: `cluster-read` under `features`.

## Offers

| What | Detail |
| --- | --- |
| Namespace `platform-cluster-read` | Layer `feature`, Pod Security `restricted`, default-deny ingress `NetworkPolicy` |
| Deployment and Service `cluster-read` | ClusterIP on port `8080`, exposed as named port `http` (`provide <need> cluster-read:http`) |
| `GET /cluster` | Cached, gzipped `{fetchedAt, ttlSeconds, items}` with `ETag` (`304`, `Cache-Control: no-cache`) and rate-limited `?refresh=1`; refreshed every minute; never reads Secrets. Each item is the API's own object without what Limits names, and nothing in it is renamed or computed |
| `GET /stats` | Cached raw kubelet `/stats/summary` counters per node and pod, gzipped for a client that takes it and refreshed every 5 seconds, combined with the node list (`ip`, `ready`, `cores`, `memBytes`) and `ResourceSlice` GPU inventory from the last `/cluster` snapshot; `ETag` (`304`, `Cache-Control: no-cache`). `cpuTime` is when the kubelet took a node's or a pod's CPU, and `netTime` a pod's network, which its traffic rate needs |
| `GET /stats/history` | Cached rolling 15-minute in-memory ring (`{intervalSeconds, samples}`) of `/stats` samples, one for each 15 seconds, oldest first, gzipped as `/stats` is; `ETag` (`304`, `Cache-Control: no-cache`), `503` before the first stats poll |
| `GET /healthz` | Readiness endpoint: `200` while `/cluster` polls are succeeding and fresh, `503` before the first poll or when stale (no successful poll for 15 minutes) |

## Expects

| What | From |
| --- | --- |
| Node kubelets answering `/stats/summary` on port `10250` with certs signed by the cluster CA | k3s nodes |
| `provide <need> cluster-read:http` in `values/apps.yaml` for each hosted app that reads it | [app-hosting](../app-hosting/CONTRACT.md) |

## Health

| Check | Pass |
| --- | --- |
| Kustomization `features` | Ready (`jarvis verify`'s `Flux Ready`) |
| Deployment `platform-cluster-read/cluster-read` | Ready (`/healthz` `200` on `8080`, checked by `jarvis verify`'s `core workloads available`) |

## Turn it on

1. List `cluster-read` under `features` in `values/switches.yaml`.
2. `jarvis render --env <env>`, commit and push, then `jarvis up --env <env>`.
3. Grant any hosted app that needs it `provide <need> cluster-read:http` in `values/apps.yaml`.

## Turn it off

Remove any `provide ... cluster-read:http` grant from `values/apps.yaml`, take `cluster-read` out of `features`, render, commit and push, then `jarvis up --env <env>`. The namespace, ServiceAccount, ClusterRole, Role, Deployment and Service all prune cleanly.

## Limits

- Read-only RBAC grants `get`/`list` on cluster topology kinds, `get` on `nodes/stats`, and `get` on `kube-system` ConfigMaps `coredns` and `coredns-custom`; `secrets`, `nodes/proxy`, `pods/exec`, `pods/log` and write verbs are never granted.
- `/cluster` returns every listed kind across all namespaces, without what a manifest sets: container environment values, commands, arguments, probes and lifecycle hooks; `HelmRelease` values and post-renderers; an `App`'s chart values; `Kustomization` patches; and the copy of the applied object that kubectl and k3s keep in an annotation. The name of an environment variable, and of the Secret or ConfigMap it reads, stays.
- What stays is still the whole cluster: names, addresses, events, policies, webhook configs and what a `Kustomization` substitutes. Grant `cluster-read:http` only to apps trusted with that cluster-wide view.
- `/stats` reports only what Kubernetes and kubelet expose (CPU, memory, filesystem, network interface byte counters, and DRA GPU inventory), not host hardware sensors or switch state. When a node's kubelet does not give a poll its whole answer within 4 seconds, its counter fields are omitted rather than zeroed, and its pods leave `pods`.
