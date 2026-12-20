# CONTRACT: test app

The platform canary at `https://testapp.<dns_suffix>/`. It depends on no service or app, and nothing depends on it.

## Offers

| What | Detail |
| --- | --- |
| Namespace `platform-testapp` | Layer `platform`, Pod Security `restricted`. Deployment, ClusterIP Service on 8080 and HTTPRoute `testapp` |
| `GET /` | ConfigMap `testapp` key `index.html`: `testapp` and a newline |
| Image | `nginxinc/nginx-unprivileged` (uid 101), digest-pinned, read-only root, `/tmp` emptyDir; its busybox `nc` runs `verify --smoke`'s default-deny probe |
| HTTPRoute | Hostname `testapp.${dns_suffix}` on the core door (`parentRefs` Gateway `platform-gateway/jarvis`, `sectionName: core`), no certificate of its own: the pattern every core service follows; the core door's first user |

## Expects

| What | From |
| --- | --- |
| `dns_suffix` substituted by `platform-configs` | `values/cluster-vars.yaml` |
| The core door and its wildcard | [traefik](../traefik/CONTRACT.md) |

## Health

| Check | Pass |
| --- | --- |
| Deployment `testapp` | Ready (HTTP `GET /` on 8080) |
| `jarvis verify` | the body above over HTTPS, chaining to the internal CA; by hand, `curl -fsS --cacert envs/<env>/ca.crt https://testapp.<dns_suffix>/` |
| `jarvis verify --smoke` | a copy of its pod under a default-deny NetworkPolicy no longer reaches kube-dns's metrics port after 5 s; a first try that got through, the network plugin's gap, is a note |
