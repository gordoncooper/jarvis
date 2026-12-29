# CONTRACT: features

Core pieces an env runs only once it lists them under `features` in `values/switches.yaml`. Each folder is named for its switch, and its Python in the CLI, if any, is `jarvis/features/<name>` (underscores for hyphens). Core's generic code reaches a feature only through its row in `jarvis/features/__init__.py` (its sealed files, its settings file, the named ports a hosted app's need may be provided from, the hooks core calls while it is listed), and no feature reaches another's; the one module core names is `jarvis app remove`'s, since the CLI lists its commands before it has a core checkout. Core knows a feature while its folder holds a `kustomization.yaml`: deleting the folder retires it, and an env that lists it then gets one line, `unknown name`.

## Offers

| Feature | What it adds |
| --- | --- |
| `alerts/` | Failed reconciles posted to the env's target: [CONTRACT.md](alerts/CONTRACT.md) |
| `app-hosting/` | Hosted apps and their backups: [CONTRACT.md](app-hosting/CONTRACT.md) |
| `app-dns/` | DNS for `<dns_suffix>`: [CONTRACT.md](app-dns/CONTRACT.md) |
| `cluster-read/` | Read-only cached cluster topology and kubelet telemetry for hosted apps: [CONTRACT.md](cluster-read/CONTRACT.md) |
| `gpu/` | NVIDIA's driver on `gpu` hosts, and its cards offered to pods: [CONTRACT.md](gpu/CONTRACT.md) |
| `offsite-backup-copy/` | Every local repository copied to the env's off-host target: [CONTRACT.md](offsite-backup-copy/CONTRACT.md) |

## A feature's folder

| File | Rule |
| --- | --- |
| `kustomization.yaml` | `kind: Kustomization`: the feature's own objects. The env's Flux Kustomization `features` applies each listed feature's folder and sealed files, after `platform-configs`, as `flux-platform`, substituting from `cluster-vars`, the listed features' published settings and what their render hooks add |
| `patches/kustomization.yaml` | `kind: Component`, only where the feature changes a platform object: on `platform-configs` while the feature is listed, reading core's keys only |
| `values.schema.json` | Its settings file `values/<file>` (named in its row), if it has settings: validate holds a listed feature's file to it, with its defaults; an unlisted feature's file is not read, but the key its row `holds` (app hosting's `apps`) must be empty |
| `host.yml` | Ansible tasks, only where the feature changes hosts: `jarvis node apply` includes it on every host, listed or not, with `feature_listed`, so it undoes its change on a host that ran it once the feature is off |
| `CONTRACT.md` | What it offers, expects and checks; **Turn it on** where that takes more than the switch; and **Turn it off**: what stays on the cluster once it is off, and why |

## Expects

| What | Rule |
| --- | --- |
| Always-on core | Lists no folder here; only an env's rendered wiring does |
| The backup pieces | `core/platform/backups` is up |

## Health

Each feature's own contract: `jarvis verify` runs a listed feature's checks, and `--smoke` its probes, through its row. An env that does not list a feature has none of its objects: switching one off prunes what the features stage applied (`flux-prune` holds no feature object but a CRD to `prune: disabled`), and only what holds data or a hold stays, each named in the feature's **Turn it off**. Its sealed and settings files stay in Git, not applied, so switching it back on needs no new seal. A feature whose row `holds` a key (app hosting's `apps`) needs that key empty while it is off.
