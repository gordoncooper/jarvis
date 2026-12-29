# app-hosting: grants, admission and limits

Part of app hosting's [contract](CONTRACT.md).

## Grants

Each of an app's `grants` in `values/apps.yaml` matches an ask in its file at its tag.

| Grant | Asked by | Opens |
| --- | --- | --- |
| `internet` | `egress.internet` | NetworkPolicy `env-internet`: any port to public addresses, never RFC 1918, `100.64.0.0/10`, link-local or the env's ranges |
| `lan-all` | `egress.lan` | `env-lan-all`: the env's `lan_cidrs` |
| `lan-port <port> <number>` | a named port | LoadBalancer and NetworkPolicy `lan-<port>`: the port's Service at that number on each edge node, open to any address; App DNS, where it's on, names it `<app>.apps.<dns_suffix>` |
| `provide <need> <app or feature>:<port>` | a need | `env-need-<need>` in the caller: the provider's port, and no other |
| `provide <need> <cidr> <port>/<protocol>` | a need | `env-need-<need>`: that range and port, inside `lan_cidrs` |
| `privileged`, `root`, `host-network`, `host-path` | its `risky` item | Admission passes it |
| `gpu [<n>G] [<node>]` | `gpu` | One GPU of at least `<n>G` (the App's floor if none, never below it), on that inventory node if named (the namespace's annotation `hosting.jarvis.io/gpu-node`) |

## What admission holds

ValidatingAdmissionPolicies in `policies/admission.yaml`; `jarvis app check` runs `app-tenant` and `app-file` offline, after `app-priority` and `app-gpu`, on the app's own objects (no pods).

| Rule | Policy |
| --- | --- |
| Namespace `app-<name>` exactly when labelled `<name>`; an App only in its own namespace | `app-identity` |
| The tenant writes only in `app-<name>`, and only ConfigMaps, Secrets, Services, PVCs, Deployments, StatefulSets, Jobs, CronJobs, HTTPRoutes, PodDisruptionBudgets, HorizontalPodAutoscalers and its App | `app-tenant` |
| Services are ClusterIP (headless included), with no `externalIPs`, hostname annotation (`coredns.io/hostname`, external-dns) or Traefik annotation; a Job names no owner; Jobs, Services and HTTPRoutes gain no finalizer | `app-tenant` |
| Pod Security `restricted`, but for a probe's or hook's `host`, with no sysctl, root, host network, host port or `hostPath`, unless the App asks and the env grants the `risky` item | `app-file`, `app-grants` |
| Volumes only configMap, secret, emptyDir, PVC, projected, downwardAPI, csi or a granted hostPath; an `ephemeral` one passes, but its claim is refused as undeclared | `app-file` |
| Each container's memory request equals its limit (or a limit alone, or neither, which takes the default) | `app-file` |
| PriorityClass `hosted-app` only, which MutatingPolicy `app-priority` sets on every workload | `app-file` |
| Each new pod but a Job's or a host-network one starts with core's init container `network-hold`, with core's image and command, which MutatingPolicy `app-network-hold` puts first (in a Job's pods too): it waits up to 60 s for the pod's NetworkPolicies to be in place | `app-file` |
| No pod reads a declared volume's backup credential (Secret `restic-<claim>`) or carries the backup movers' label `app.kubernetes.io/created-by: volsync` | `app-file` |
| Each PVC is a declared volume (or a StatefulSet's `<volume>-<set>-<n>`, which the tenant itself never writes), annotated `backup: none` exactly when declared `backup: false`, with no `volumeName`, `dataSource` or `dataSourceRef` | `app-file` |
| Each HTTPRoute names its hostnames, each a web entry's, one label under `apps.<dns_suffix>`; the tenant ships one only for an `ownRoute` entry | `app-file`, `app-grants` |
| A container asks for `nvidia.com/gpu` only where the App asks for `gpu`, and MutatingPolicy `app-gpu` makes that the claim from its template, tolerating the `dedicated` taint; no container asks for a device class's own resource | `app-file` |
| A pod with a resource claim needs the grant `gpu`, and runs on the node it names, if any | `app-grants` |
| A labelled namespace with no App refuses pods, claims, workloads and routes | `app-file` |

## Limits

- A chart renders as its tenant, so its templates can read a volume's backup credential with Helm's `lookup`; its pods, but on `host-network`, still can't reach the backup server.
- local-path ignores a claim's size, so an app can fill its node's disk through its own volume.
- While Kyverno is down, a new pod of an app's Job starts without `network-hold`: admission leaves Job pods to their Job.
- Traefik reaches an app's pods on any port once it has a web entry.
- source-controller pulls an app's chart outside the app's egress policy.
- ServiceLB binds one LoadBalancer per number and protocol: `lan-<port>` waits while an old one holds its number.
- Cluster DNS forwards any name, so an app with no `internet` grant can still send data out, or take commands, through lookups.
- `host-network` voids every NetworkPolicy on the app's node, so the app reaches every pod there and the node's own ports; `lan-all`, or a LAN range holding a node, reaches those ports as any LAN device can.
- Movers in app namespaces run privileged, and core's backup login can delete an app's repository, not read it.
- A busy app can slow core: its CPU requests are capped, not its use, and both doors share Traefik.
- A probe or lifecycle hook that names a `host` has the node's kubelet call it, past the app's NetworkPolicies.
- A card is held by whichever claim gets it first: an app keeps a node's card only where every `gpu` grant names a node.
