# Jarvis documentation

## Run a cluster

| Doc | For |
| --- | --- |
| [quickstart.md](quickstart.md) | One node to a verified cluster |
| [concepts.md](concepts.md) | How it fits together |
| [nodes.md](nodes.md) | What a node needs, shapes, a GPU node, adding and removing a node, a data disk, your own storage class |
| [deploy.md](deploy.md) | Beyond the quickstart: more envs, Renovate and CI, address ranges |
| [operations.md](operations.md) | Updates, the monthly and yearly routine, reboots, starting over, what ages |
| [backups.md](backups.md) | Restore, back up now, drill, reset, roll back, rebuild, rotate |
| [secrets.md](secrets.md) | The two keys, rotating, recovering |
| [add-a-hosted-app.md](add-a-hosted-app.md) | Turn an app on in an env: grants, size, a GPU, copies, credentials, backups, turning it off |

## Write an app

| Doc | For |
| --- | --- |
| [write-a-hosted-app.md](write-a-hosted-app.md) | Package an app: its file, its objects, the check and the release |
| [App hosting's contract](../core/feature/app-hosting/CONTRACT.md) | The app file, and [its grants and admission](../core/feature/app-hosting/GRANTS.md) |

## Change core

| Doc | For |
| --- | --- |
| [CONTRIBUTING.md](../CONTRIBUTING.md) | Sending a change |
| [ci/README.md](../ci/README.md) | The checks and the suite |
| [ci/tests/README.md](../ci/tests/README.md) | The bar each test meets |
| [infra/ansible/README.md](../infra/ansible/README.md) | What `jarvis node apply`, `node prep` and `node update` run |
| [releasing.md](releasing.md) | Cutting a release, and what v1.0.0 promises |
| [AGENTS.md](../AGENTS.md) | Coding agents |

## Reference

- [reference.md](reference.md): every key of an env's values files, generated from the schemas.
- Contracts, one per component: [features](../core/feature/CONTRACT.md) ([alerts](../core/feature/alerts/CONTRACT.md), [App DNS](../core/feature/app-dns/CONTRACT.md), [app hosting](../core/feature/app-hosting/CONTRACT.md), [cluster-read](../core/feature/cluster-read/CONTRACT.md), [GPUs](../core/feature/gpu/CONTRACT.md), [off-host copy](../core/feature/offsite-backup-copy/CONTRACT.md)); platform ([backups](../core/platform/backups/CONTRACT.md), [cert-manager](../core/platform/cert-manager/CONTRACT.md), [configs](../core/platform/configs/CONTRACT.md), [Flux Operator](../core/platform/flux-operator/CONTRACT.md), [Kyverno](../core/platform/kyverno/CONTRACT.md), [testapp](../core/platform/testapp/CONTRACT.md), [Traefik](../core/platform/traefik/CONTRACT.md)); [the env schema](../schema/CONTRACT.md); [the template](CONTRACT.template.md).
