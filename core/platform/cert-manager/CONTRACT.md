# CONTRACT: internal CA

cert-manager signs certificates from the env's internal CA, every one the Gateway serves included ([traefik](../traefik/CONTRACT.md)). Rotating the CA: [docs/secrets.md](../../../docs/secrets.md#rotate-the-ca).

## Offers

| What | Detail |
| --- | --- |
| ClusterIssuer `internal-ca` | Signs a Certificate for any name under `dns_suffix` |

## Expects

| What | From |
| --- | --- |
| Secret `platform-cert-manager/cert-manager-ca` (`tls.crt`, `tls.key`), a CA constrained to `dns_suffix`, and its public root `envs/<env>/ca.crt` | `jarvis secrets mint` |

## Health

| Check | Pass |
| --- | --- |
| controller, webhook, cainjector | Ready (`jarvis verify`'s `core workloads available`) |
| `jarvis verify --smoke`'s `smoke: Certificate from internal-ca Ready` | `internal-ca` issues a new Certificate under `dns_suffix` |

## Limits

- A certificate holds only for names under the suffix its CA was minted for: a changed `dns_suffix` needs [a new CA](../../../docs/secrets.md#rotate-the-ca).
- Core pins the chart by digest, and nothing checks its signature.
