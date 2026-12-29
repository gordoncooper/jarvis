# CONTRACT: features

Core pieces an env runs only once it lists them under `features` in `values/switches.yaml`. Each folder is named for its switch, and its Python in the CLI, if any, is `jarvis/features/<name>` (underscores for hyphens). Core's generic code reaches a feature only through its row in `jarvis/features/__init__.py`, and no feature imports another's; only the CLI names one, app hosting, for `jarvis app check`, `jarvis app remove` and `jarvis init --with-examples`.

## Offers

| What | Detail |
| --- | --- |
| A name under `features` | `alerts`, `app-dns`, `app-hosting`, `cluster-read`, `gpu` and `offsite-backup-copy` each turn on the folder of that name, whose contract says what it adds. Core knows a feature that has a row and whose folder holds a `kustomization.yaml`; any other name gets one line, `unknown name` |
| Switching one off | Everything below it goes on working, and its objects prune, but what its contract's **Turn it off** names. Its sealed and settings files stay in Git, not applied, so switching it back on needs no new seal |

## A feature's folder

| File | Rule |
| --- | --- |
| `kustomization.yaml` | `kind: Kustomization`: the feature's own objects. The env's Flux Kustomization `features` applies each listed feature's folder and sealed files, after `platform-configs`, as `flux-platform`, substituting from `cluster-vars`, the listed features' published settings and what their render hooks add |
| `patches/kustomization.yaml` | `kind: Component`, only where the feature changes a platform object: on `platform-configs` while the feature is listed, reading core's keys only |
| `values.schema.json` | Its settings file `values/<file>` (named in its row), if it has settings: validate holds a listed feature's file to it, with its defaults; an unlisted feature's file is not read, but the key its row `holds` (app hosting's `apps`) must be empty |
| `host.yml` | Ansible tasks, only where the feature changes hosts: `jarvis node apply` includes it on every host, listed or not, with `feature_listed`, so it undoes its change on a host that ran it once the feature is off |
| `CONTRACT.md` | [The template](../../docs/CONTRACT.template.md)'s |

## Expects

| What | From |
| --- | --- |
| Kustomization `platform-configs` Ready | core's Flux layers (`core/flux/layers/`) |
| Its row: its sealed files, its settings file, the named ports it provides a hosted app's need from, and the hooks core calls while it is listed | the feature; `Row` in `jarvis/features/__init__.py` says what each is |

## Health

| Check | Pass |
| --- | --- |
| Kustomization `features` | Ready (`jarvis verify`'s `Flux Ready`): every listed feature's objects are applied |
| `jarvis verify`, with `--smoke` its probes | Each listed feature's own lines, in its contract's Health |

## Limits

- Switching a feature on or off reaches the hosts only at the next `jarvis up` or `jarvis node apply`, and only hosts still in the inventory.
