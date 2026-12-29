# CONTRACT: cluster-read

A read-only in-cluster HTTP service that caches cluster topology and kubelet node/pod stats for hosted apps granted a need for it. A feature: `cluster-read` under `features`.

## Offers

| What | Detail |
| --- | --- |
| Named port `http` | Service `platform-cluster-read/cluster-read` on port 8080, plain HTTP, for each app the env grants `provide <need> cluster-read:http` |
| `GET /cluster` | Cached `{fetchedAt, ttlSeconds, items}` with `ETag` (`304`, `Cache-Control: no-cache`) and rate-limited `?refresh=1`, gzipped for a client that takes it, and refreshed every minute. `items` is every object of each kind its ClusterRole lists (`cluster-read.yaml`), and ConfigMaps `coredns` and `coredns-custom`; never a Secret. Each is the API's own object without what Limits names, and nothing in it is renamed or computed |
| `GET /stats` | Cached raw kubelet `/stats/summary` counters per node and pod, gzipped for a client that takes it and refreshed every 5 seconds, combined with the node list (`ip`, `ready`, `cores`, `memBytes`) and `ResourceSlice` GPU inventory from the last `/cluster` snapshot; `ETag` (`304`, `Cache-Control: no-cache`). `cpuTime` is when the kubelet took a node's or a pod's CPU, and `netTime` a pod's network, which its traffic rate needs |
| `GET /stats/history` | Cached rolling 15-minute in-memory ring (`{intervalSeconds, samples}`) of `/stats` samples, one for each 15 seconds, oldest first, gzipped as `/stats` is; `ETag` (`304`, `Cache-Control: no-cache`), `503` before the first stats poll |

## Expects

| What | From |
| --- | --- |
| Node kubelets answering `/stats/summary` on port `10250` with certs signed by the cluster CA | k3s nodes |
| `provide <need> cluster-read:http` in `values/apps.yaml` for each hosted app that reads it | the env ([app-hosting](../app-hosting/CONTRACT.md)) |

## Health

| Check | Pass |
| --- | --- |
| Deployment `platform-cluster-read/cluster-read` | Ready (`jarvis verify`'s `core workloads available`): `GET /healthz` gives `200` once `/cluster` has been read, and `503` after 15 minutes without a read that worked |

## Turn it on

List `cluster-read` under `features`, and grant each hosted app that reads it `provide <need> cluster-read:http` in `values/apps.yaml`. Then `jarvis render --env <env>`, commit and push, and `jarvis up --env <env>`.

## Turn it off

Take each `provide … cluster-read:http` grant out of `values/apps.yaml` and `cluster-read` out of `features`, render, commit and push, then `jarvis up --env <env>`. Nothing of it stays on the cluster.

## Limits

- Read-only RBAC grants `get`/`list` on cluster topology kinds, `get` on `nodes/stats`, and `get` on `kube-system` ConfigMaps `coredns` and `coredns-custom`; `secrets`, `nodes/proxy`, `pods/exec`, `pods/log` and write verbs are never granted.
- `/cluster` returns every listed kind across all namespaces, without what a manifest sets: container environment values, commands, arguments, probes and lifecycle hooks; `HelmRelease` values and post-renderers; an `App`'s chart values; `Kustomization` patches; and the copy of the applied object that kubectl and k3s keep in an annotation. The name of an environment variable, and of the Secret or ConfigMap it reads, stays.
- What stays is still the whole cluster: names, addresses, events, policies, webhook configs and what a `Kustomization` substitutes. Grant `cluster-read:http` only to apps trusted with that cluster-wide view.
- `/stats` reports only what Kubernetes and kubelet expose (CPU, memory, filesystem, network interface byte counters, and DRA GPU inventory), not host hardware sensors or switch state. When a node's kubelet does not give a poll its whole answer within 4 seconds, its counter fields are omitted rather than zeroed, and its pods leave `pods`.
