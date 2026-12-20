# app-hosting: grants and admission

Part of app hosting's [contract](CONTRACT.md).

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
| `gpu [<n>G] [<node>]` | `gpu` | One GPU of at least `<n>G` (the App's floor if none, never below it), on that inventory node if named: the namespace's quota `app-gpu` holds one claim of `gpu.nvidia.com` from template `env-gpu`, `app-gpu` sets the node, and admission passes a pod with core's claim |

## What admission holds

ValidatingAdmissionPolicies (`policies/admission.yaml`) on each namespace labelled `hosting.jarvis.io/app`; `python -m jarvis.apps.check` runs `app-tenant` and `app-file` offline, after `app-priority` and `app-gpu`, on the app's own objects (no pods); as the API server does, each policy reports its first refusal of an object.

| Rule | Policy |
| --- | --- |
| Namespace `app-<name>` exactly when labelled `<name>`; an App only in its own namespace | `app-identity` |
| The tenant writes only in `app-<name>`, and only ConfigMaps, Secrets, Services, PVCs, Deployments, StatefulSets, Jobs, CronJobs, HTTPRoutes, PodDisruptionBudgets, HorizontalPodAutoscalers and its App | `app-tenant` |
| Services are ClusterIP (headless included), with no `externalIPs`, hostname annotation (`coredns.io/hostname`, external-dns) or Traefik annotation; no Job owner, and no added finalizer | `app-tenant` |
| Pod Security `restricted`, and no root, host network, host port or `hostPath`, unless the App asks and the env grants the `risky` item | `app-file`, `app-grants` |
| Volumes only configMap, secret, emptyDir, PVC, projected, downwardAPI, csi or ephemeral | `app-file` |
| Each container's memory request equals its limit (or a limit alone) | `app-file` |
| PriorityClass `hosted-app` only, which MutatingPolicy `app-priority` sets on every workload | `app-file` |
| Each new pod (not a host-network one) starts with core's init container `network-hold`, unchanged, which MutatingPolicy `app-network-hold` puts first: it waits up to 60 s for the pod's NetworkPolicies to be in place | `app-file` |
| No pod reads a declared volume's backup credential (Secret `restic-<claim>`) or carries the backup movers' label `app.kubernetes.io/created-by: volsync` | `app-file` |
| Each PVC is a declared volume (a StatefulSet's `<volume>-<set>-<n>`), annotated `backup: none` exactly when declared `backup: false`, with no `volumeName`, `dataSource` or `dataSourceRef` | `app-file` |
| Each HTTPRoute hostname is a web entry's, and the tenant ships one only for an `ownRoute` entry | `app-file`, `app-grants` |
| A container asks for `nvidia.com/gpu` only where the App asks for `gpu`, and MutatingPolicy `app-gpu` makes that the claim from its template, tolerating the `dedicated` taint; no container asks for a device class's own resource | `app-file` |
| A pod with a resource claim needs the grant `gpu`, and runs on the node it names, if any | `app-grants` |
| A labelled namespace with no App refuses pods, claims, workloads and routes | `app-file`, `app-grants` |
