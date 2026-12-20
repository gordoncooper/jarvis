# CONTRACT: test app

The platform canary at `https://testapp.<dns_suffix>/`. It calls no service or app. `jarvis verify` fetches it, App DNS's check looks up its name, and `--smoke` copies its running pod.

## Offers

| What | Detail |
| --- | --- |
| Namespace `platform-testapp` | Layer `platform`, Pod Security `restricted`. Deployment, ClusterIP Service on 8080 and HTTPRoute `testapp` |
| `GET /` | ConfigMap `testapp` key `index.html`: `testapp` and a newline |
| Image | `nginxinc/nginx-unprivileged` (uid 101), digest-pinned, read-only root, `/tmp` emptyDir; its busybox `nc` runs `verify --smoke`'s default-deny probe |
| HTTPRoute | Hostname `testapp.${dns_suffix}` on the core door (`parentRefs` Gateway `platform-gateway/jarvis`, `sectionName: core`), no certificate of its own |

## Expects

| What | From |
| --- | --- |
| `dns_suffix` substituted by `platform-configs` | `values/cluster-vars.yaml` |
| The core door and its wildcard | [traefik](../traefik/CONTRACT.md) |

## Health

| Check | Pass |
| --- | --- |
| Deployment `testapp` | Ready (HTTP `GET /` on 8080) |
| `jarvis verify`'s `LAN HTTPS and certificate` | the body above over HTTPS at each of Traefik's addresses, chaining to `envs/<env>/ca.crt`; by hand, `curl -fsS --cacert envs/<env>/ca.crt --resolve testapp.<dns_suffix>:443:<edge address> https://testapp.<dns_suffix>/`, with an edge node's address for `<edge address>` |
| `jarvis verify --smoke`'s `smoke: a new pod under default-deny is cut off from kube-dns's metrics port` | a copy of its pod under a default-deny NetworkPolicy no longer reaches kube-dns's metrics port after 5 s; a first try that got through, the network plugin's gap, is a note |
