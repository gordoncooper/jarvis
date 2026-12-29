# CONTRACT: Env schema

What each env under an instance repository's `envs/<env>/` may set. Every key, its type, default and meaning: [docs/reference.md](../docs/reference.md), generated from the schemas.

## Offers

| What | Detail |
| --- | --- |
| Each values file's keys, types, patterns and defaults | `schema/cluster-vars.schema.json`, `switches.schema.json` and `hosts.schema.json`; a feature's settings file's, its folder's `values.schema.json` |
| Node labels and the dedicated taint | Each of a host's `node_roles` is its node's label `node-role.jarvis.io/<role>=true`. A node with neither `workers` nor `edge` gets the taint `node-role.jarvis.io/dedicated=true:NoSchedule` |

## Expects

`jarvis validate`'s `env-schema` check holds an env to every row, and `jarvis node apply` does before it reaches a host. `jarvis render` refuses what breaks the features' row before it writes.

| What | From |
| --- | --- |
| `values/cluster-vars.yaml`, `values/switches.yaml` and `inventory/hosts.yml` exist | the env's owner |
| `jarvis_env` is the env's folder name; `pod_cidr` and `service_cidr` are CIDRs; an `ssh://` root's host is among `flux_known_hosts` (by default GitHub's key) | `values/cluster-vars.yaml` |
| Each role on as many hosts as [concepts](../docs/concepts.md#nodes-and-roles) says | `inventory/hosts.yml` |
| Each feature listed is one core knows, and its settings hold to its schema and its contract's own rules; one not listed holds nothing that needs it on ([features](../core/feature/CONTRACT.md)) | `values/switches.yaml` and each feature's settings file |
| `secrets/` holds `k3s-token`, `cert-manager-ca`, `backups-restic`, with an `ssh://` root `flux-deploy-key`, and each file a listed feature's contract asks for | `jarvis init` and `jarvis secrets mint`, or the owner |
| `secrets/` holds sealed `*.sops.yaml` files and nothing else, each opening for exactly the env's recipients | the same |
| `.sops.yaml` has exactly one age creation rule per env, as jarvis writes it, to X25519 age keys (`age1…`), above any other rule that matches the env's `secrets/` | `jarvis init`, `jarvis env add` |
| Something reads each sealed file and each file under `values/`; one nothing reads is a `WARN` | the owner |

## Health

| Check | Pass |
| --- | --- |
| `jarvis validate` | `PASS env-schema` for the env, and `PASS render`: its committed `flux/` is the render of its values |
