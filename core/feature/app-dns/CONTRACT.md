# CONTRACT: App DNS

A second CoreDNS with the k8s_gateway plugin answers `<dns_suffix>` from the cluster's own routes. A feature: `app-dns` under `features`. Without it, the names resolve however the env's owner makes them ([traefik](../../platform/traefik/CONTRACT.md)).

## Offers

| What | Detail |
| --- | --- |
| DNS for `<dns_suffix>` on port 53 of every edge node | Each HTTPRoute hostname in the zone, at its Gateway's `status.addresses` (Traefik's); each LoadBalancer Service with the annotation `coredns.io/hostname` (an app's LAN port), by that name, at its own addresses |

## Expects

| What | From |
| --- | --- |
| `dns_suffix`; `service_cidr` of /22 or larger (`jarvis validate`) | `values/cluster-vars.yaml` |
| Clients that use App DNS reaching it at an edge node's address; the controller reaching port 53 at each, for `jarvis verify` | the env's owner |
| A node named inside `<dns_suffix>` still resolves wherever [its name must](../../../docs/nodes.md#what-a-node-needs): whatever holds that name there answers it before App DNS is asked | the env's owner |
| Gateway `platform-gateway/jarvis`, whose `status.addresses` are Traefik's | [traefik](../../platform/traefik/CONTRACT.md) |
| Edge nodes off the systemd-resolved stub (`DNSStubListener=no`, `/etc/resolv.conf` linked to resolved's upstream list) | `host.yml`, run by `jarvis node apply` (tag `feature-hosts`); with the feature off, it puts a host back on the stub |

## Health

| Check | Pass |
| --- | --- |
| Deployment `platform-app-dns/k8s-gateway` | Ready (`jarvis verify`'s `core workloads available`) |
| `jarvis verify`'s `App DNS names` | App DNS answers `testapp.<dns_suffix>` with Traefik's addresses at every edge address; a `WARN` when none answers, which a network that keeps the controller from port 53 looks like too; a note where the controller's own DNS doesn't |
| `jarvis verify --smoke`'s `smoke: a new HTTPRoute name answers at App DNS` | a new HTTPRoute that the core door reads `Accepted` is answered at every edge address |

## Limits

- The upstream plugin's other names for a LoadBalancer, such as `<service>.<namespace>.<dns_suffix>` for one with no annotation, are a side effect that core doesn't promise.
- Any other name under `<dns_suffix>`, a node's included, gets `NXDOMAIN`.
- Pods resolve the zone too, as cluster DNS forwards it (key `app-dns.server` of ConfigMap `kube-system/coredns-custom`), which core doesn't promise either. Turning the feature off deletes that ConfigMap, with any key the operator added to it.

## Turn it on

1. Add `app-dns` to `features`, render and commit.
2. `jarvis node apply --env <env> --tags feature-hosts`: edge hosts leave the stub while nothing holds port 53 yet.
3. Push, then `jarvis up`. Clients can then ask App DNS for `<dns_suffix>`, at every edge node's address.

## Turn it off

1. Wherever clients use the names, make `*.<dns_suffix>` resolve to an edge node's address without App DNS. App DNS's answers stop at the next step, and `jarvis verify`, which reaches Traefik by address, stays green.
2. Take `app-dns` out of `features`, render, commit and push. Everything prunes, since it stores nothing; cluster DNS may forward the zone to nothing for a moment.
3. Wait until `kubectl --kubeconfig ~/.kube/jarvis-<env>.yaml get namespace platform-app-dns` says NotFound: ServiceLB no longer holds port 53.
4. `jarvis up`: edge hosts go back on the stub.
