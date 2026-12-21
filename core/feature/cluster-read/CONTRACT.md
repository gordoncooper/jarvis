# CONTRACT: cluster-read

A read-only in-cluster HTTP service that caches cluster topology and live kubelet node/pod telemetry for hosted apps that declare a need for it. A feature: `cluster-read` under `features`.

## Offers

| What | Detail |
| --- | --- |
| Namespace `platform-cluster-read` | Layer `feature`, Pod Security `restricted`, default-deny ingress `NetworkPolicy` |
| Deployment and Service `cluster-read` | ClusterIP on port `8080`, exposed as named port `http` (`provide <need> cluster-read:http`) |
| `GET /cluster` | Cached, gzipped `{name, fetchedAt, ttlSeconds, items}` with `ETag` (`304`) and rate-limited `?refresh=1`; polled on `poll_interval_seconds` (default `300`); never reads Secrets |
| `GET /lab` | Optional `jarvis.lab/1` layout from `values/cluster-read.yaml`, or `404` when unset |
| `GET /metrics` | Server-Sent Events (`text/event-stream`) streaming live node CPU, memory, disk, physical NIC `rx`/`tx`, `flannel` east-west traffic, GPU presence, per-pod stats, and alerts from kubelet `:10250/stats/summary` (5-minute ring buffer), plus `event: cluster` on snapshot refresh |
| `GET /healthz` | Readiness and liveness probe endpoint (`200 {"ok": true, ...}`) |

## Expects

| What | From |
| --- | --- |
| Optional settings (`poll_interval_seconds`, `metrics_interval_seconds`, `lab`) | `values/cluster-read.yaml` ([reference](../../../docs/reference.md)); every key has a default |
| Node kubelets answering `/stats/summary` on port `10250` with certs signed by the cluster CA | k3s nodes |
| `provide <need> cluster-read:http` in `values/apps.yaml` for each hosted app that reads it | [app-hosting](../app-hosting/CONTRACT.md) |

## Health

| Check | Pass |
| --- | --- |
| Kustomization `features` | Ready (`jarvis verify`'s `Flux Ready`) |
| Deployment `platform-cluster-read/cluster-read` | Ready (`/healthz` on `8080`, checked by `jarvis verify`'s `core workloads available`) |

## Turn it on

1. List `cluster-read` under `features` in `values/switches.yaml` (and optionally configure `values/cluster-read.yaml`).
2. `jarvis render --env <env>`, commit and push, then `jarvis up --env <env>`.
3. Grant any hosted app that needs it `provide <need> cluster-read:http` in `values/apps.yaml`.

## Turn it off

Remove any `provide ... cluster-read:http` grant from `values/apps.yaml`, take `cluster-read` out of `features`, render, commit and push, then `jarvis up --env <env>`. The namespace, ServiceAccount, ClusterRole, Role, Deployment and Service all prune cleanly; `values/cluster-read.yaml` stays in Git, not applied.

## Limits

- Read-only RBAC grants `get`/`list` on cluster topology kinds, `get` on `nodes/stats`, and `get` on `kube-system` ConfigMaps `coredns` and `coredns-custom`; `secrets`, `nodes/proxy`, `pods/exec`, `pods/log` and write verbs are never granted.
- Metrics come from Kubernetes and kubelet alone: host hardware temperatures, wall power draw and live GPU utilization are omitted (`null`) unless a separate host collector is added later.
