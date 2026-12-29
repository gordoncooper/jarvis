# CONTRACT: test app

The platform canary. It calls no service or app. `jarvis verify` fetches it, App DNS's check looks up its name, and `--smoke` copies its running pod.

## Offers

| What | Detail |
| --- | --- |
| `https://testapp.<dns_suffix>/` | `testapp` and a newline, through the core door on core's wildcard certificate |

## Expects

| What | From |
| --- | --- |
| `dns_suffix` | `values/cluster-vars.yaml` |
| The core door and its wildcard | [traefik](../traefik/CONTRACT.md) |

## Health

| Check | Pass |
| --- | --- |
| Deployment `platform-testapp/testapp` | Ready (`jarvis verify`'s `core workloads available`) |
| `jarvis verify`'s `LAN HTTPS and certificate` | The body above, as [traefik](../traefik/CONTRACT.md#health)'s says |
| `jarvis verify --smoke`'s `smoke: a new pod under default-deny is cut off from kube-dns's metrics port` | a copy of its pod under a default-deny NetworkPolicy no longer reaches kube-dns's metrics port after 5 s; a first try that got through, the network plugin's gap, is a note |
