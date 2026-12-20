# CONTRACT: Exposure

A component is reachable at `<svc>.<dns_suffix>` by adding one HTTPRoute on the core door.

## Offers

| What | Detail |
| --- | --- |
| Traefik | k3s's bundled chart, configured by `kube-system/HelmChartConfig traefik`: Gateway API provider and GatewayClass `traefik` on; Ingress and Traefik CRD providers off, so an Ingress or IngressRoute routes nothing |
| Gateway `platform-gateway/jarvis` (`gateway/`, platform-configs) | Shared-address mode: every door is an HTTPS listener on Traefik's `websecure` entrypoint (`port: 8443`, published on 443), which reads a request, body included, for up to an hour |
| Core door | Listener `core`: `*.<dns_suffix>`, Certificate `wildcard` (Secret `wildcard-tls`, internal CA); routes from namespaces labelled `jarvis.io/layer` `platform` or `feature` |
| Ports 80 and 443 | The chart's LoadBalancer Service, published by ServiceLB on `edge` nodes; every env has at least one. On 80, listener `http` (`port: 8000`, Traefik's `web` entrypoint) takes routes from `platform-gateway` only, and HTTPRoute `https-redirect` answers every `*.<dns_suffix>` name with a 302 to the same URL on https |

## Expects

| What | From |
| --- | --- |
| Gateway API CRDs (standard channel) | k3s's `gateway-api-crd` chart, configured by `kube-system/HelmChartConfig gateway-api-crd` (`forceConflicts` off) |
| `dns_suffix` | `values/cluster-vars.yaml` |
| ClusterIssuer `internal-ca` | [cert-manager](../cert-manager/CONTRACT.md) |
| `*.<dns_suffix>` resolving to an edge node's address wherever it's used | the env's owner, or a listed feature ([App DNS](../../feature/app-dns/CONTRACT.md)) |
| Exposed workloads set probes, set a memory request and limit and a CPU request without a limit | `policies` (`jarvis validate`) |

## Health

| Check | Pass |
| --- | --- |
| Traefik Deployment | Ready, chart probes in place |
| k3s's HelmCharts (Traefik and its CRDs) | `jarvis verify`'s `k3s charts deployed`: each one's latest Helm release is `deployed` |
| `wildcard` | Ready, chaining to `envs/<env>/ca.crt` |
| `jarvis verify`'s `LAN HTTPS and certificate` | `testapp.<dns_suffix>` answers over HTTPS through the core door at each of Traefik's addresses, with a certificate chaining to `envs/<env>/ca.crt` |
