# CONTRACT: Env schema

What each env under `envs/<env>/` may set. Run from an instance repository, the jarvis CLI points every check at `<instance>/envs/<env>` and `<instance>/.sops.yaml` (`instance_root` in `jarvis/env/runtime.py`). Every key, its type, default and meaning: [docs/reference.md](../docs/reference.md), rendered from the schemas by `python -m jarvis.schema.reference`.

## Offers

| What | Where |
| --- | --- |
| The shape of each values file: keys, types, patterns, defaults. | `schema/cluster-vars.schema.json`, `hosts.schema.json`, `switches.schema.json`; a feature's settings file's (app hosting's `values/apps.yaml` among them), its folder's `values.schema.json` |
| The rules that span fields or files | `jarvis/schema/env.py`, the `env-schema` check of `jarvis validate` |
| That the committed `flux/` is the render of the values | `jarvis render --check`, the `render` check of `jarvis validate` |
| Resolved cluster-vars: the file with each schema `default` filled in | `resolve_cluster_vars` |
| Node roles: each is an Ansible group (with `infra/inventory/roles` as the second `-i`) and the label `node-role.jarvis.io/<role>=true`, set by the k3s role. A node with neither `workers` nor `edge` gets the taint `node-role.jarvis.io/dedicated=true:NoSchedule`; only `edge` nodes get `svccontroller.k3s.cattle.io/enablelb=true`. | `hosts.schema.json`, the k3s role |

## Expects

| Rule | Checked by |
| --- | --- |
| `values/cluster-vars.yaml`, `inventory/hosts.yml` and `values/switches.yaml` exist | env-schema |
| `jarvis_env` is the env's folder name | env-schema |
| `pod_cidr` and `service_cidr` are CIDRs | env-schema |
| An `ssh://` root's host is among `flux_known_hosts` (by default GitHub's key) | env-schema |
| Across hosts: exactly one `control_plane` and one `backup` host, at least one `edge` host | env-schema, and `jarvis init` before it writes |
| Each feature in `switches.yaml` is one core knows: a row of `jarvis/features/__init__.py` whose folder holds a `kustomization.yaml` | env-schema, and the render refuses before it writes |
| Each listed feature's settings file holds to its schema, and its own rules (App DNS: `service_cidr` of /22 or larger) | env-schema |
| An unlisted feature's settings hold nothing that needs it on (app hosting: no app under `apps`) | env-schema, render |
| Hosted apps: each app at its pinned tag, its grants, `lan_cidrs` and its backup credential are app hosting's rules, in its Expects ([app-hosting](../core/feature/app-hosting/CONTRACT.md#expects)) | env-schema, render |
| `k3s-token`, `cert-manager-ca`, `backups-restic` (`jarvis init` seals them); `alerts-notify` while alerts is listed, `backups-offsite` while the off-host copy is; an app credential only in its own `secrets/app-<name>/` | env-schema |
| An `ssh://` root has `secrets/flux-deploy-key.sops.yaml` | env-schema |
| Every sealed file has a reader (Ansible's k3s token, the deploy key, a feature's, listed or not, or one a Kustomization of the rendered `flux/` lists) | env-schema, a `WARN`; render, where a stale `flux/` is why it has none |
| Every sealed file opens for exactly the env's recipients | env-schema |
| `secrets/` holds sealed `*.sops.yaml` files and nothing else | env-schema |
| Each file under `values/` is core's or a feature's, listed or not | env-schema, a `WARN` |
| `.sops.yaml` has exactly one age creation rule per env, as jarvis writes it, to X25519 age keys (`age1…`), above any other rule that matches the env's `secrets/` | env-schema |
| Every `${…}` a manifest reads exists; Flux's strict substitution fails the reconcile otherwise | `jarvis validate` builds with `flux build kustomization … --strict-substitute` |
| Core holds no env name, hostname, `dns_suffix`, `ssh_user` or owner handle | review |

## Health

| Check | Pass |
| --- | --- |
| `jarvis validate` | `PASS env-schema` and `PASS render` for the env (`--env`, or the repository's only env); an instance's CI runs it for each env |
| `ci/checks/sample-instance` | the same checks on a sample instance written by `jarvis init`'s code |
