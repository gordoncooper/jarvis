# CONTRACT: Env schema

What each env under `envs/<env>/` may set. Run from an instance repository, the jarvis CLI points every check at `<instance>/envs/<env>` and `<instance>/.sops.yaml` (`instance_root` in `jarvis/env/runtime.py`). Every key, its type, default and meaning: [docs/reference.md](../docs/reference.md), rendered from the schemas by `python -m jarvis.schema.reference`.

## Offers

| What | Where |
| --- | --- |
| The shape of each values file: keys, types, patterns, defaults. | `schema/cluster-vars.schema.json`, `hosts.schema.json`, `switches.schema.json`; a feature's settings file's (app hosting's `values/apps.yaml` among them), its folder's `values.schema.json` |
| The rules that span fields or files | `jarvis/schema/env.py`, the `env-schema` check of `jarvis validate` |
| That the committed `flux/` is the render of the values | `jarvis render --check`, the `render` check of `jarvis validate` |
| Resolved cluster-vars: the file with each schema `default` filled in | `resolve_cluster_vars` |
| Node roles: each is an Ansible group (with `infra/inventory/roles` as the second `-i`) and the label `node-role.jarvis.io/<role>=true`, set by the k3s role. A node with neither `workers` nor `edge` gets the taint `node-role.jarvis.io/dedicated=true:NoSchedule`; only `edge` nodes get `svccontroller.k3s.cattle.io/enablelb=true`. A role arrives with the first service that schedules by it. | `hosts.schema.json`, the k3s role |

## Expects

| Rule | Checked by |
| --- | --- |
| `values/cluster-vars.yaml`, `inventory/hosts.yml` and `values/switches.yaml` exist | env-schema |
| `jarvis_env` is the env's folder name; `time_zone` is an IANA zone | env-schema |
| `pod_cidr` and `service_cidr` are CIDRs | env-schema |
| An `ssh://` root's host is among `flux_known_hosts` (by default GitHub's key) | env-schema |
| Across hosts: exactly one `control_plane` and one `backup` host, at least one `edge` host | env-schema |
| Each feature in `switches.yaml` is one core knows: a row of `jarvis/features.py` whose folder holds a `kustomization.yaml` | env-schema, and the render refuses before it writes |
| Each listed feature's settings file holds to its schema, and its own rules (App DNS: `service_cidr` of /22 or larger) | env-schema |
| An unlisted feature's settings hold nothing that needs it on (app hosting: no app under `apps`) | env-schema, render |
| Each app in `apps.yaml`, read at its pinned tag from `APPS_REPO` (a git checkout) or the tags of the env's `repository`, has `<app>/app.yaml` and passes core's app rules; no two apps make one web name | env-schema, render |
| `lan_cidrs` are IPv4 CIDRs inside RFC 1918, clear of the cluster's ranges | env-schema |
| Each grant is one known item, in its kind's form (app hosting's schema); `lan-all` and a `provide` from a LAN address need `lan_cidrs`, and its range sits inside them; a need comes from one place; a `lan-port`'s named port is a Service with a selector in the app's objects, at a number no port core or the node holds and one app's only; a `provide` from `<provider>:<named port>` names a listed app or feature, not both, with that port's Service | env-schema, render |
| Each grant matches an ask in its app's file at its pinned tag, and each risky ask has its grant; an internet, LAN or need ask with no grant `WARN`s | env-schema, render |
| Each app with `backups` on and a `backup: true` volume has its credential sealed | env-schema |
| `k3s-token`, `cert-manager-ca`, `backups-restic` (`jarvis init` seals them); `alerts-notify` while alerts is listed, `backups-offsite` while the off-host copy is; an app credential only in its own `secrets/app-<name>/` | env-schema |
| An `ssh://` root has `secrets/flux-deploy-key.sops.yaml` | env-schema |
| Every sealed file has a reader (Ansible's k3s token, the deploy key, a feature's, listed or not, or one a Kustomization of the rendered `flux/` lists), and opens for exactly the env's recipients | env-schema |
| `.sops.yaml` has one age creation rule per env, and none for an env that does not exist | env-schema |
| Every `${…}` a manifest reads exists; Flux's strict substitution fails the reconcile otherwise | `jarvis validate` builds with `flux build kustomization … --strict-substitute` |
| Core holds no env name, hostname, `dns_suffix`, `ssh_user` or owner handle | review |

## Health

| Check | Pass |
| --- | --- |
| `jarvis validate` | `PASS env-schema` and `PASS render` for the env (`--env`, or the repository's only env); an instance's CI runs it for each env |
| `ci/checks/sample-instance` | the same checks on a sample instance written by `jarvis init`'s code |
