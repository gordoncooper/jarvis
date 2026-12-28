# CONTRACT: App DNS

A second CoreDNS with the k8s_gateway plugin answers `${dns_suffix}` from HTTPRoute hostnames, and cluster DNS forwards the zone to it. A feature: `app-dns` under `features`. Without it, the names resolve however the env's owner makes them ([traefik](../../platform/traefik/CONTRACT.md)).

## Offers

| What | Detail |
| --- | --- |
| Names | Each HTTPRoute hostname in `${dns_suffix}`, at its Gateway's `status.addresses` (Traefik's); each LoadBalancer Service at its own addresses, by its `coredns.io/hostname` (an app's LAN port) or, with none, `<service>.<namespace>.${dns_suffix}`; TTL 30s. Any other name in the zone, a node's included, gets `NXDOMAIN` |
| Service | LoadBalancer on UDP and TCP 53 at ClusterIP `service_cidr`'s 53rd address, published by ServiceLB on edge nodes; `patches/` lets it through core's `load-balancers` rule |
| `kube-system/coredns-custom` | Key `app-dns.server` forwards the zone to that address |
| HelmRelease `flux-system/k8s-gateway` | OCI chart `codeberg.org/k8s-gateway/charts/k8s-gateway` and its image, pinned by digest, in namespace `platform-app-dns` (layer `feature`, Pod Security `baseline`) |

## Expects

| What | From |
| --- | --- |
| `dns_suffix`; `service_cidr` of /22 or larger, so its 53rd address sits in Kubernetes' static ClusterIP band (validate) | `values/cluster-vars.yaml` |
| Clients that use App DNS reaching it at an edge node's address; the controller reaching port 53 at each, for `jarvis verify` | the env's owner |
| A node named inside `${dns_suffix}` still resolves wherever [its name must](../../../docs/nodes.md#what-a-node-needs): whatever holds that name there answers it before App DNS is asked | the env's owner |
| Gateway `platform-gateway/jarvis`, whose status carries Traefik's address | [traefik](../../platform/traefik/CONTRACT.md) |
| Edge nodes off the systemd-resolved stub (`DNSStubListener=no`, `/etc/resolv.conf` linked to resolved's upstream list), so their own lookups don't reach App DNS on port 53 | `host.yml`, run by `jarvis node apply` (tag `feature-hosts`); with the feature off, it puts a host back on the stub |

## Health

| Check | Pass |
| --- | --- |
| Deployment `k8s-gateway` | Ready (`/health` on 8080, `/ready` on 8181) |
| `jarvis verify` | `App DNS names`: App DNS answers `testapp.${dns_suffix}` with Traefik's addresses at every edge address; a `WARN` when none answers, which a network that keeps the controller from port 53 looks like too; a note where the controller's own DNS doesn't |
| `jarvis verify --smoke`'s `smoke: a new HTTPRoute name answers at App DNS` | a new HTTPRoute that the core door reads `Accepted` is answered at every edge address |

## Turn it on

1. Add `app-dns` to `features`, render and commit.
2. `jarvis node apply --env <env> --tags feature-hosts`: edge hosts leave the stub while nothing holds port 53 yet.
3. Push, then `jarvis up`. Clients can then ask App DNS for `<dns_suffix>`, at every edge node's address.

## Turn it off

1. Wherever clients use the names, make `*.<dns_suffix>` resolve to an edge node's address without App DNS. App DNS's answers stop at the next step, and `jarvis verify`, which reaches the cluster by address, stays green.
2. Take `app-dns` out of `features`, render, commit and push. Everything prunes, since it stores nothing; cluster DNS may forward the zone to nothing for a moment.
3. Wait until `kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml get namespace platform-app-dns` says NotFound: ServiceLB no longer holds port 53.
4. `jarvis up`: edge hosts go back on the stub.
