# Atlas data contracts

Atlas draws three inputs. Only the first is needed; each of the others switches more of the world on.

| Input | What it is | Without it |
|---|---|---|
| **Cluster** | Kubernetes objects, as `kubectl get -o json` returns them | nothing to draw |
| **Lab layout** | `jarvis.lab/1`: which box is which and what is cabled where | the Hardware altitude is off; nodes stand on the Floor as generic machines |
| **Telemetry** | one sample per second: CPU, temperature, network, power, switch ports | no loads, heat colors, sparklines, alerts or replay |

All three reach Atlas through a **source** (`{ start(store), stop() }`), or directly through the controller
(`atlas.loadCluster(items)`, `atlas.setLab(layout)`, `atlas.pushMetrics(sample)`). See
[INTEGRATION.md](INTEGRATION.md) for how an app wires them up.

---

## 1. Cluster: Kubernetes objects

An array of Kubernetes objects (a `List`'s `items`). Kinds Atlas does not read are skipped, so a bigger dump
is harmless. Discovery is **k3s-universal**: everything below works on any k3s cluster, and the optional
add-ons (Flux, cert-manager, Traefik, Gateway API, Kyverno, k8s_gateway) are read only when their objects are
present.

### Getting it

`DUMP_COMMAND` (exported) is the one-line, read-only `kubectl` loop that dumps exactly what the analysis reads,
with `--show-managed-fields` (used to say which tool made each object). It **never reads Secrets**; a unit
test holds that line. `itemsOf(text)` parses its output: a `List`, an array, or several JSON documents back
to back.

A backend should use a service account bound to a read-only ClusterRole along these lines:

```yaml
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRole
metadata: { name: jarvis-atlas-read }
rules:
  - apiGroups: [""]
    resources: [nodes, namespaces, pods, services, events]
    verbs: [get, list, watch]
  - apiGroups: [""]
    resources: [configmaps]
    resourceNames: [coredns, coredns-custom]        # kube-system only, via a RoleBinding there if preferred
    verbs: [get]
  - apiGroups: [discovery.k8s.io]
    resources: [endpointslices]
    verbs: [get, list, watch]
  - apiGroups: [networking.k8s.io]
    resources: [networkpolicies, ingresses]
    verbs: [get, list, watch]
  - apiGroups: [admissionregistration.k8s.io]
    resources: [validatingwebhookconfigurations, mutatingwebhookconfigurations]
    verbs: [get, list, watch]
  - apiGroups: [apiregistration.k8s.io]
    resources: [apiservices]
    verbs: [get, list, watch]
  - apiGroups: [gateway.networking.k8s.io]
    resources: [gateways, httproutes, grpcroutes, tlsroutes, tcproutes, udproutes]
    verbs: [get, list, watch]
  - apiGroups: [source.toolkit.fluxcd.io]
    resources: [gitrepositories, ocirepositories, helmrepositories]
    verbs: [get, list, watch]
  - apiGroups: [kustomize.toolkit.fluxcd.io, helm.toolkit.fluxcd.io]
    resources: [kustomizations, helmreleases]
    verbs: [get, list, watch]
  - apiGroups: [notification.toolkit.fluxcd.io]
    resources: [providers, alerts]
    verbs: [get, list, watch]
  - apiGroups: [cert-manager.io]
    resources: [certificates, issuers, clusterissuers]
    verbs: [get, list, watch]
  - apiGroups: [traefik.io]
    resources: [ingressroutes, ingressroutetcps, ingressrouteudps]
    verbs: [get, list, watch]
  - apiGroups: [hosting.jarvis.io]
    resources: [apps]
    verbs: [get, list, watch]
```

No `secrets`, no write verbs, no `pods/exec` or `pods/log`. API groups that are not installed simply return
nothing.

### What the analysis reads

`data/analyze.js` turns the objects into the model the world draws. It is pure (no DOM, no three.js), so it
can move to a Web Worker or to the backend unchanged.

| Object | Read for |
|---|---|
| Node | name, InternalIP / ExternalIP, Ready and NetworkUnavailable, control-plane and etcd roles, kubelet port and version, k3s ServiceLB label, flannel backend |
| Namespace | labels (policy selectors match them), who made it |
| Pod | node, IP, hostNetwork, container and host ports, readiness, restarts, images, owner; k3s `svclb` pods are recognized as ServiceLB |
| Service, EndpointSlice | type, cluster IP, ports and node ports, load-balancer addresses, the ready pods behind it (from EndpointSlices, else from the selector) |
| NetworkPolicy | pod selectors, ingress and egress rules, peers (namespace, pod, ipBlock), ports and port ranges, named ports resolved |
| Ingress, Gateway, HTTP/GRPC/TLS/TCP/UDPRoute, Traefik IngressRoute(TCP/UDP) | hosts, listeners, addresses, backends, accepted and resolved state |
| Validating / MutatingWebhookConfiguration | the Service each webhook calls, failurePolicy |
| APIService | the Service behind an aggregated API, Available |
| Event | warnings, attached to their object |
| ConfigMap `kube-system/coredns`, `coredns-custom` | the zones CoreDNS serves and where it forwards |
| Flux sources, Kustomizations, HelmReleases, Providers, Alerts | where Flux pulls from and alerts to, Ready state, which Kustomization or HelmRelease applied each object |
| cert-manager Certificates, Issuers, ClusterIssuers | expiry, Ready, which listener uses which certificate, ACME endpoints |

### What it finds

| Finding | Meaning | Drawn as |
|---|---|---|
| Published ports (`pub`) | every port a node answers on from the LAN: LoadBalancer addresses on a node, NodePorts (on every node), hostNetwork and hostPort pods | pins on the node; the **Openings** paths |
| Outside addresses (`ext`) | load-balancer addresses that belong to no node | destinations beyond the cluster |
| System ports (`sys`) | the API server's port on the nodes that serve it | control-plane paths |
| Reach (`reach`, `openPairs`) | namespace to namespace, pod by pod: what the NetworkPolicies let through, on which ports, and which policy allows it; `openPairs` counts pairs with no policy at all | **Reach** paths |
| Egress (`egress`, `cidrs`) | per namespace: open to the internet (no egress policy), allowed to the internet, or allowed to private ranges (`cidrs`) | **Egress** paths, the red internet planet, gold LAN rings |
| Allowed from outside (`outIn`) | ingress rules that admit any source or an ipBlock | inbound paths |
| Health (`st`, `issues`) | ok / warn / bad per object, with a sentence for each problem: node not Ready, pod not ready or restarting, Service with no ready endpoints, route not accepted or pointing at a missing Service, certificate expiring (21 days) or expired, Gateway without an address, webhook whose Service is down (bad when failurePolicy is Fail), APIService not Available, warning Events | health colors, the Health lens, the Findings count |
| Who made it (`maker`) | Jarvis render, Kyverno, Flux, k3s, Helm, kubectl, Kubernetes or other, from labels, annotations and managedFields | the "Made by" color mode and inspector row |
| Detected add-ons (`detect`) | which of k3s, Gateway API, Flux, cert-manager, Kyverno, k8s_gateway, Traefik and Jarvis are present, and the evidence | the inspector's "Read from" notes; lenses that need them |

### Jarvis-specific reads (optional)

These are read only when present, and everything else works without them:

- `hosting.jarvis.io/v1 App` objects (the **Jarvis** lens and "Jarvis App" rows);
- namespace labels `jarvis.io/layer` and `hosting.jarvis.io/app` (the namespace's layer);
- node labels `node-role.jarvis.io/<role>=true` (node roles);
- annotations `jarvis.io/grant` and `jarvis.io/grant-app` on Services and NetworkPolicies (which grant rendered them).

### Ids

Every object has a stable id, used by `select()`, `flyTo()`, `describe()` and the `select` / `hover` events:

| Prefix | Object |
|---|---|
| `node:<name>` | Node (a lab device matched to it shares this id) |
| `dev:<key>` | lab device with no node (a switch, or a box the cluster does not report) |
| `ns:<name>` | Namespace |
| `pod:<ns>/<name>`, `svc:<ns>/<name>`, `pol:<ns>/<name>` | Pod, Service, NetworkPolicy |
| `gw:`, `rt:`, `ir:`, `ing:` + `<ns>/<name>` | Gateway, Gateway API route, Traefik IngressRoute, Ingress |
| `cert:<ns>/<name>`, `app:<ns>/<app>` | Certificate, Jarvis App |
| `fx:<Kind>/<ns>/<name>`, `flux:<ns>` | a Flux object; a namespace's Flux objects together |
| `hook:<Kind>/<name>`, `api:<name>` | admission webhook configuration, APIService |
| `ext:…`, `lab:…`, `cidr:…` | destinations outside the cluster (`describe()` kind `Destination`) |
| `phys\|…`, `seg:…`, `edge:…` | cables and paths (`describe()` kind `Path`) |

---

## 2. Lab layout: `jarvis.lab/1`

The one piece Atlas cannot discover from Kubernetes: which physical box is which, what is cabled to which port,
and where the router is. It comes from the operator, one file per env. The contract is
`schema/jarvis.lab.v1.schema.json` (JSON Schema) and `validateLab()` / `assertLab()` (exported), which also
check what a schema cannot (ports exist on the model, a port is cabled once, link ends make sense).

```json
{
  "schema": "jarvis.lab/1",
  "name": "home-ai-lab",
  "arrangement": "shelf-on-edge",
  "devices": [
    { "key": "node-1", "model": "minipc-1l", "node": { "ip": "192.168.50.21" },
      "extras": [{ "kind": "egpu", "via": "usb_c", "name": "eGPU (USB4)" }] },
    { "key": "node-2", "model": "minipc-1l", "node": { "ip": "192.168.50.22" } },
    { "key": "sw25", "model": "switch-8x2g5", "name": "2.5G switch", "capacityGbps": 20 },
    { "key": "sw1g", "model": "switch-8p", "name": "Gigabit switch", "capacityGbps": 8 }
  ],
  "links": [
    { "kind": "eth", "a": ["node-1", "eth0"], "b": ["sw25", "port_1"], "speed": "2.5g" },
    { "kind": "eth", "a": ["node-2", "eth0"], "b": ["sw25", "port_2"], "speed": "2.5g" },
    { "kind": "uplink", "a": ["sw25", "port_8"], "b": ["sw1g", "port_1"], "speed": "1g" },
    { "kind": "wan", "a": ["sw1g", "port_2"], "peer": "Router / LAN", "speed": "1g" }
  ]
}
```

| Field | Rule |
|---|---|
| `schema` | exactly `"jarvis.lab/1"` |
| `name` | optional string |
| `arrangement` | optional; only `"shelf-on-edge"` (nodes on edge in a row, switches stacked at the right) |
| `devices[].key` | unique; letters, digits, `-`, `_`; 1–63 characters. Telemetry is keyed by it |
| `devices[].model` | one of the drop-in models: `minipc-1l` (port `eth0`), `switch-8x2g5`, `switch-8p` (ports `port_1` … `port_8`) |
| `devices[].node` | mini PCs only: `{ ip }` (the node's InternalIP, unique) and/or `{ name }`. Matching is by IP, then by name; with no `node`, the key is tried as the node name |
| `devices[].name`, `capacityGbps`, `extras[]` | optional label, switch capacity (for throughput %), attached extras (`{ kind, via, name }`) |
| `links[].kind` | `eth`: node `eth0` → switch port. `uplink`: switch ↔ switch. `wan`: a switch port to the router (at most one; no `b`, name the far end with `peer`) |
| `links[].a`, `b` | `[device key, port]`; every port is cabled at most once |
| `links[].speed` | optional: `100m`, `1g`, `2.5g`, `5g`, `10g` |

A layout with any error is refused as a whole (Atlas will not draw a lab that is not there): `setLab()` throws
an `Error` whose `.errors` lists every problem by path (`links[8].b[1]: switch-8p has no port "port_9"`), and
`httpSource` reports it on the `error` event and carries on without the Hardware altitude.

---

## 3. Telemetry

One sample per second, pushed whole (`atlas.pushMetrics(sample)` or a source's `store.setMetrics(sample)`).
Device keys are the layout's. `src/data/sim.js` produces exactly this shape from the layout, so it doubles as a
worked example.

```js
{
  t: 1733300000,                 // seconds; +1 per sample (a counter or Unix seconds both work)
  simulated: false,              // optional; marks simulated data (informational)
  dev: {
    'node-1': { kind: 'node', cpu: 37, mem: 52, temp: 61, rx: 0.42, tx: 0.18, w: 28, gpu: true,
                h: { cpu: [...], temp: [...], net: [...], w: [...] } },
    'sw25':   { kind: 'switch', tput: 9, w: 3.6,
                ports: { 1: { link: '2.5g', util: 0.12, peer: 'node-1' }, 8: { link: '1g', util: 0.3, peer: 'sw1g' } },
                h: { tput: [...], w: [...] } },
  },
  alerts: { 'node-3': [{ sev: 'warn', t: 'CPU saturated: 96% for 20s' }] },
  totals: { watts: 212, cpu: 34, ew: 2.9 },   // all devices' power (W), mean node CPU (%), east-west traffic (Gb/s)
  uplink: { util: 0.31 },                     // the wan link's utilization, 0–1
}
```

| Field | Units |
|---|---|
| node `cpu`, `mem` | percent |
| node `temp` | °C |
| node `rx`, `tx` | Gb/s |
| node `w`, switch `w` | watts |
| switch `tput` | percent of `capacityGbps` |
| port `link` | `off`, `100m`, `1g`, `2.5g`, `fault` (drives the port LEDs) |
| port `util` | 0–1 |
| `h.*` | the last up to 300 values, oldest first, one per second (`h.net` is `rx + tx`). They feed sparklines and the timeline's replay, so keep them aligned with `t` |
| `alerts[key][]` | `sev`: `warn` or `bad`; `t`: one sentence |

Where real values come from is the backend's choice (node_exporter, kube-state-metrics, SNMP on managed
switches, the node side of each port on unmanaged ones); Atlas only needs the shape.

---

## 4. Reference backend

`httpSource(base)` (what `mountAtlas(el, { source: 'https://…' })` uses) is the contract a Jarvis backend
would serve. No backend exists yet; this is the shape to build to:

| Request | Answer |
|---|---|
| `GET <base>/cluster` | `{ "name": "my-env", "items": [ …Kubernetes objects… ] }` (read-only service account; Secrets never included) |
| `GET <base>/lab` | the env's `jarvis.lab/1` layout, or `404` for none |
| `GET <base>/metrics` | `text/event-stream`; each event's `data` is one telemetry sample as JSON |

The cluster is read once per `start()`. To refresh it, call `atlas.setSource()` again or push new objects with
`atlas.loadCluster(items)`; the world rebuilds in place.
