# CONTRACT: App DNS

A second CoreDNS with the k8s_gateway plugin answers `${dns_suffix}` from HTTPRoute hostnames, and cluster DNS forwards the zone to it. A feature: `app-dns` under `features`. Without it, the LAN's own DNS names services (a wildcard for `${dns_suffix}` at the edge hosts).

## Offers

| What | Detail |
| --- | --- |
| Names | Each HTTPRoute hostname in `${dns_suffix}`, at its Gateway's `status.addresses` (Traefik's); each LoadBalancer Service's `coredns.io/hostname` (an app's LAN port) and `<service>.<namespace>.${dns_suffix}`, at its own addresses; TTL 30s |
| Service | LoadBalancer on UDP and TCP 53 at ClusterIP `service_cidr`'s 53rd address, published by ServiceLB on edge nodes; `patches/` lets it through core's `load-balancers` rule |
| `kube-system/coredns-custom` | Key `app-dns.server` forwards the zone to that address |
| HelmRelease `flux-system/k8s-gateway` | OCI chart `codeberg.org/k8s-gateway/charts/k8s-gateway` and its image, pinned by digest, in namespace `platform-app-dns` (layer `feature`, Pod Security `baseline`) |

## Expects

| What | From |
| --- | --- |
| `dns_suffix`; `service_cidr` of /22 or larger, so its 53rd address sits in Kubernetes' static ClusterIP band (validate) | `values/cluster-vars.yaml` |
| The LAN's DNS (the router, say) forwarding `${dns_suffix}` to every edge node, so names resolve while one is down | the env's owner, once `jarvis up` has passed with the feature on |
| Gateway `platform-gateway/jarvis`, whose status carries Traefik's address | [traefik](../../platform/traefik/CONTRACT.md) |
| Edge nodes off the systemd-resolved stub (`DNSStubListener=no`), so their own lookups don't reach App DNS on port 53 | `host.yml`, run by `jarvis site` (tags `feature-hosts`, `resolved`); with the feature off, it puts a host back on the stub |

## Health

| Check | Pass |
| --- | --- |
| Deployment `k8s-gateway` | Ready (`/health` on 8080, `/ready` on 8181) |
| `jarvis verify` | `App DNS names`: `testapp.${dns_suffix}` resolves on the controller to Traefik's address, so the LAN's DNS forwards the zone here |
| `jarvis verify --smoke` | a new HTTPRoute that the core door reads `Accepted` answers at Traefik's address |

## Turn it on

1. Add `app-dns` to `features`, render and commit.
2. `jarvis site --env <env> --tags resolved`: edge hosts leave the stub while nothing holds port 53 yet.
3. Push, then `jarvis up`.

## Turn it off

1. Take `app-dns` out of `features`, render, commit and push. Everything prunes, since it stores nothing; cluster DNS may forward the zone to nothing for a moment.
2. Wait until `kubectl get namespace platform-app-dns` says NotFound: ServiceLB no longer holds port 53.
3. `jarvis up`: edge hosts go back on the stub.
