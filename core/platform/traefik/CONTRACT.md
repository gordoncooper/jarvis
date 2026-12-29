# CONTRACT: Exposure

A component is reachable at `<svc>.<dns_suffix>` by adding one HTTPRoute on the core door.

## Offers

| What | Detail |
| --- | --- |
| Gateway `platform-gateway/jarvis` | Each door is one of its HTTPS listeners, reached on port 443; its `status.addresses` are Traefik's, each edge node's |
| Core door | Listener `core`: `*.<dns_suffix>`, on a wildcard certificate from the internal CA; routes from namespaces labelled `jarvis.io/layer` `platform` or `feature` |
| Ports 80 and 443 | On every edge node's address. Port 80 answers every `*.<dns_suffix>` name with a 302 to the same URL on https, and takes no other route |

## Expects

| What | From |
| --- | --- |
| Traefik, ServiceLB and the Gateway API CRDs (standard channel) | k3s, which bundles all three; the k3s role labels `edge` nodes for ServiceLB |
| `dns_suffix` | `values/cluster-vars.yaml` |
| ClusterIssuer `internal-ca` | [cert-manager](../cert-manager/CONTRACT.md) |
| `*.<dns_suffix>` resolving to an edge node's address wherever it's used | the env's owner, or a listed feature ([App DNS](../../feature/app-dns/CONTRACT.md)) |

## Health

| Check | Pass |
| --- | --- |
| Traefik's pod | Ready (`jarvis verify`'s `pod health`) |
| `jarvis verify`'s `k3s charts deployed` | each of k3s's HelmCharts (Traefik and its CRDs) has its latest Helm release `deployed` |
| `jarvis verify`'s `LAN HTTPS and certificate` | `testapp.<dns_suffix>` answers over HTTPS through the core door at each of Traefik's addresses, with a certificate chaining to `envs/<env>/ca.crt` |

## Limits

- Routes are Gateway API's alone: an Ingress or IngressRoute routes nothing.
- Traefik reads a request, body included, for an hour at most.
- An edge node's own ports 80 and 443 go to ServiceLB, so nothing else on the node answers there.
