# Proposal: Targeted Modularization of High-Churn and Multi-Responsibility Files in `jarvis`

*Refreshed against `main` at `933fc80` (`v0.12.1`, 65 commits after the initial review).*

> **How to use this document (for a reviewing/implementing agent):**
> Treat this proposal as input, not an instruction (`agents/coding-agents.md`: *"Check another session's claims the same way"*). Verify line counts, imports, and invariants against current `main` before acting. Push back where a split doesn't earn its lines under *"Subtract first"*, and land approved changes as independent PRs (`agent/<topic>`, or `Gate: …` for CI workflow edits).

---

## 1. What Changed Since the Previous Audit

Between the prior snapshot and `933fc80`, the repo grew from **44,040 -> 50,735 tracked lines** (+186 files touched; Python product code grew from 10,586 -> **12,233 lines across 53 modules**).

- **Already resolved:** `kubectl_command` was moved out of `jarvis/backups/restore.py` into `jarvis/env/runtime.py`, removing the `verify/platform.py -> backups/restore.py` and `apps/remove.py -> backups/restore.py` dependencies.
- **Every remaining hotspot accelerated:**
  - `jarvis/backups/restore.py`: 1,143 -> **1,301 lines** (+158L; added dead-node PVC `_remake`/`_remake_only`; 69 top-level defs; `run()` is 155L, `_restore_one()` is 110L). `ci/tests/test_restore.py` crossed 1,000 lines (**1,006L**).
  - `.github/workflows/e2e.yml`: 1,025 -> **1,297 lines** (+272L; **54 commits in the last 14 days**; **953 inline `run:` lines** across 31 steps in the 3-leg `cluster` job).
  - `jarvis/apps/values.py`: 606 -> **727 lines** (+121L; **17 commits in 14 days**, now **16 importers** across 9 product modules + 7 test files; added GPU grants/claim templates, sizing/quotas, app copies, sealed app secrets, chart variable substitution, pinned commits).
  - `ci/tests/test_cli.py`: 1,144 -> **1,286 lines** (18 commits in 14d).
  - `ci/tests/test_verify.py`: 962 -> **1,134 lines** (14 commits in 14d).
  - `ci/tests/test_app_admission.py` (**914L**, 15 commits/14d) and `ci/tests/test_app_hosting.py` (**846L**, 22 commits/14d) surged into the top tier alongside `apps/values.py`.
- **One new cross-package coupling appeared:** The new `jarvis/describe/run.py` imports `LAYER`, `UNLABELLED_CORE`, `core_namespaces`, and `role_label_prefix` from `jarvis/verify/platform.py` (532L), `items` from `jarvis/verify/common.py`, and `bound_kubectl` from `jarvis/verify/run.py`.
- **One new positive pattern emerged:** `jarvis/describe/` (`run.py` 245L, `render.py` 80L, `gpu.py` 30L) + `jarvis/apps/describe.py` (56L) shows the exact modular pattern to follow — keeping `app-hosting`'s `describe` hook inside `jarvis/apps/` rather than leaking it into core modules.
- **New repo rules to respect:** `ci/tests/README.md` (explicitly governs shared test helpers and `ci/select-tests` literal paths), expanded `ci/select-tests` (246L, now decides `suite`, `e2e`, `upgrade`, `quickstart`), and the updated refactor requirement in `agents/coding-agents.md` (every refactor PR confirms `jarvis render` on `ci/tests/sample.py` didn't change).

---

## 2. Current Hotspot Inventory (`933fc80`)

| File | Lines | Commits (6mo / 14d) | Core issue |
|---|---:|---:|---|
| `.github/workflows/e2e.yml` | 1,297 | 71 / 54 | Highest churn in repo; 953 inline Bash/Python/YAML lines in `cluster` despite `ci/e2e/` already existing for setup (`cluster`, `env-repo`, `make-env`, `stalled`). |
| `jarvis/apps/values.py` | 727 | 26 / 17 | 16 importers; mixes `values/apps.yaml` schema/sizing/grants, service/port network resolution, and Flux/Helm/quota rendering; relies on function-local lazy imports to break cycles. |
| `jarvis/backups/restore.py` | 1,301 | 11 / 10 | Largest Python file (69 defs); mixes VolSync/hold helpers imported by `drill.py` and `verify/backups.py`, workload quiescing + placement, dead-node PVC remake, and rebuild-hold orchestration. |
| `jarvis/verify/platform.py` | 532 | 14 / 12 | Now imported by `jarvis/describe/run.py` and `jarvis/verify/backups.py` for generic cluster-namespace/role/kubectl primitives (`LAYER`, `UNLABELLED_CORE`, `core_namespaces`, `role_label_prefix`). |
| `jarvis/secrets/mint.py` | 654 | 11 / 5 | Mixes bootstrap secret minting, `app-hosting`'s `secrets` hook (`app_credentials`), and key/recipient rotation CLI (`_lifecycle`, `_rotate_deploy_key`) with lazy imports. |
| `ci/tests/test_cli.py` | 1,286 | 34 / 18 | Bundles 4 distinct modules (`main`, `doctor`, `up`, `core` pin cache). |
| `ci/tests/test_verify.py` | 1,134 | 26 / 14 | Bundles `platform`, `backups`, `run`, and `env/runtime` checks, while `test_verify_apps.py` and `test_verify_smoke.py` are already split 1:1. |

---

## 3. Proposed Solutions & Reasonable Alternatives (6 Independent PRs)

Each PR is standalone, keeps net lines near zero (or negative where boilerplate/lazy imports disappear), and preserves all observable CLI and `jarvis render` outputs.

### PR 1 — Split `jarvis/apps/values.py` (727L) & move `apps_problems` out of `jarvis/schema/env.py`
- **Recommended solution (3-way split + hook relocation):**
  - `jarvis/apps/values.py` (~260L): `values/apps.yaml` loading (`load_values`), CIDR/grant/sizing/copy validation (`lan_cidrs_problems`, `gpu_grant`, `quantity`, `size`, `size_problems`, `validate`, `asks`, `unopened`), and accessors (`app_names`, `folder`, `grants_for`, `backups_on`, `app_ref`, `grant_data`, `grant_annotations`, `substitutes`, `sealed_files`, `app_folder`).
  - `jarvis/apps/network.py` (~210L): `Port`, `service_port`, `Providers`, `providers`, `Openings`, `resolve`, `var`, `variables`, `network_documents`, `caller_allow`, `network_config`.
  - `jarvis/apps/render.py` (~220L): `wiring_documents`, `resources_documents`, `chart_documents`, `app_files`, `app_spec`, `_Dumper`, `render`, and the `rendered` feature hook.
  - Move `apps_problems` (53L) from `jarvis/schema/env.py` (437L, 24 commits/6mo) into `jarvis/apps/` (e.g., `jarvis/apps/validate.py` or `values.py`) and update `ROWS["app-hosting"]` in `jarvis/features.py` (`problems` and `render`). Mirrors the newly established `jarvis/apps/describe.py` convention.
- **What it gains:** Eliminates circular lazy imports inside `values.py` (`chart_documents`, `rendered`, `providers`), removes 3 `jarvis.apps.*` imports from `schema/env.py`, and isolates the highest-churn Python feature package by layer.
- **Reasonable alternatives:**
  - *Or: 2-way split (`values.py` + `render.py`, keeping `network` resolution in `render.py` or `values.py`)* — touches fewer imports across the 16 callers, which costs keeping one ~430–470L module that still mixes port resolution with either validation or YAML rendering.
  - *Or: Move only `apps_problems` out of `schema/env.py` and keep `values.py` whole until another major app-hosting feature lands* — avoids a 16-file import touch today, which costs continuing merge conflicts and circular lazy imports in `values.py` (17 commits in the last 14 days).

### PR 2 — Split `jarvis/backups/restore.py` (1,301L) into shared VolSync helpers + quiescing + restore
- **Recommended solution (3 modules):**
  - `jarvis/backups/volsync.py` (~80L): `HOLD_NAME`, `HOLD_NAMESPACE`, `parse_repo`, `eligible`, `destination_body`, `mover_result`, `volsync_status`. Update `jarvis/backups/drill.py`, `jarvis/verify/backups.py`, and `ci/tests/test_verify.py` to import from `volsync.py` instead of `restore.py`.
  - `jarvis/backups/quiesce.py` (~330L): `_Quiesce` (`QuiesceState`), workload ownership checks (`_sts_owns`, `_cronjob_owns`, `volume_holders`), Flux/CronJob suspension, Deployment/StatefulSet scaling, `_print_left`, and unbound `mover_placement` / `_workload_placement` / `_node_placement`.
  - `jarvis/backups/restore.py` (~850L): PVC selection, dead-node `_gone_nodes`/`_remake`/`_remake_only`, `_restore_one`, rebuild-hold lifecycle (`_hold_repos`, `_restore_hold`, `_print_hold_recovery`, `_lift_hold`), `run`, `main`.
- **What it gains:** Removes remaining non-test imports from the restore CLI module (`drill.py`, `verify/backups.py`), cuts `restore.py` by ~35%, and isolates the Kubernetes workload quiescing/placement state machine from restore/remake/hold orchestration.
- **Reasonable alternatives:**
  - *Or: Also extract `jarvis/backups/hold.py` (~120L) or `remake.py` (~150L) to bring `restore.py` down to ~600L* — smaller final `restore.py`, which costs passing `_Quiesce`, `_wait`, and `_load` helpers across more module boundaries (since `_remake` and `_restore_one` share `_Quiesce` rollback state).
  - *Or: Only extract `volsync.py` (~80L) and leave `restore.py` (~1,220L) intact* — minimal diff and keeps all restore state-machine code in one file, which costs leaving a 1,220L / 65-function module with a 155L `run()` and 110L `_restore_one()`.

### PR 3 — Move shared cluster-read primitives out of `jarvis/verify/` into `jarvis/env/runtime.py`
- **Recommended solution (zero new files):**
  - Move `bound_kubectl` (from `jarvis/verify/run.py`), `items` (from `jarvis/verify/common.py`, generalizing its error type to `EnvError` or a thin wrapper in `verify/common.py`), and `LAYER`, `CORE_LAYERS`, `UNLABELLED_CORE`, `core_namespaces`, `role_label_prefix` (from `jarvis/verify/platform.py`) into `jarvis/env/runtime.py` (currently 123L, already owns `Kubectl`, `kubectl`, `kubectl_command`, `json_object`, `validate_cluster`).
  - Update `jarvis/describe/run.py`, `jarvis/verify/platform.py`, `jarvis/verify/backups.py`, `jarvis/verify/run.py`, and `ci/tests/test_describe.py`.
- **What it gains:** Removes the inverted `jarvis/describe -> jarvis/verify` dependency, eliminates `verify/backups -> verify/platform`, brings `verify/platform.py` back under 500 lines, and adds zero new files.
- **Reasonable alternatives:**
  - *Or: Create `jarvis/env/cluster.py` (~70L) for cluster-object queries and labels, keeping `runtime.py` strictly for local env/kubeconfig/subprocess setup* — cleaner separation inside `jarvis/env/`, which costs one extra small module.
  - *Or: Leave `describe -> verify` as-is* — zero churn, which costs coupling read-only `describe` to `verify`'s module layout and `CheckError` exception type.

### PR 4 — Relocate misplaced hooks & lifecycle CLI out of `jarvis/secrets/mint.py` (654L)
- **Recommended solution (zero new files):**
  - Move `app_credentials` + `_apps_needing_credentials` into `jarvis/apps/backups.py` (currently 132L, already owns all other app backup credential logic) and update `ROWS["app-hosting"].secrets` in `jarvis/features.py`.
  - Move `_lifecycle`, `_snapshot`, `_restore`, `_display`, and `_rotate_deploy_key` into `jarvis/secrets/recipients.py` (currently 181L).
- **What it gains:** Drops `mint.py` from 654L to ~470L focused solely on secret creation and bootstrap safety guards; removes lazy imports of `recipients`, `scaffold`, and `apps.checkout` from `mint.py`; finishes consolidating `app-hosting` hooks inside `jarvis/apps/`.
- **Reasonable alternatives:**
  - *Or: Put `_lifecycle` and `_rotate_deploy_key` in a new `jarvis/secrets/lifecycle.py` (~100L)* — keeps `recipients.py` purely about age recipients (since deploy-key rotation isn't an age recipient operation), which costs one extra module.
  - *Or: Move only `app_credentials` to `jarvis/apps/backups.py` and keep `_lifecycle` in `mint.py`* — smaller diff and keeps all `jarvis secrets` CLI flags in one file, which costs keeping `mint.py` around ~590L with lazy imports of `recipients` and `scaffold`.

### PR 5 — Split the two monolithic, highest-churn test files (`test_cli.py` & `test_verify.py`)
- **Recommended solution (compliant with `ci/tests/README.md` & `ci/select-tests`):**
  - Split `ci/tests/test_cli.py` (1,286L, 34 commits/6mo, 18 in 14d) into:
    - `ci/tests/test_cli.py` (dispatch, globals, help, version, instance discovery, entry-point import isolation)
    - `ci/tests/test_doctor.py` (`doctor` checks and pre-commit hook management)
    - `ci/tests/test_up.py` (`up` orchestration, `flux_git_try_ref`, and Flux readiness wait)
    - `ci/tests/test_core_pin.py` (`core.py` pin caching, tag/branch resolution, release notes)
  - Split `ci/tests/test_verify.py` (1,134L, 26 commits/6mo, 14 in 14d) into:
    - `ci/tests/test_verify_platform.py` (Flux, nodes, workloads, k3s charts, pods, HTTPS, App DNS, `kubectl`/kubeconfig checks)
    - `ci/tests/test_verify_backups.py` (backup secret, PVC freshness, backup CronJobs, rebuild hold)
    - Move the shared `Cluster` fake (205L) into `ci/tests/support.py` (or a `conftest.py` fixture) — per `ci/tests/README.md` (*"A helper two test files need moves there... No new helper module unless it removes more lines than it adds"*) and so `ci/select-tests`'s `_EVERYTHING` list doesn't need a Gate edit.
- **What it gains:** Mirrors the existing 1:1 test layout (`test_verify_apps.py`, `test_verify_smoke.py`), cuts merge contention on the two highest-churn test files, and speeds targeted `pytest` runs.
- **Reasonable alternatives:**
  - *Or: Split only `test_cli.py` now and defer `test_verify.py`* — zero growth in `support.py` (already 624L) and zero shared-fake plumbing, which costs leaving `test_verify.py` at 1,134L (14 commits in 14d).
  - *Or: Also split `test_app_hosting.py` (846L, 22 commits/14d) in tandem with PR 1, and `test_restore.py` (1,006L) in tandem with PR 2* — keeps test files aligned 1:1 with the newly split modules (`test_app_values.py`, `test_app_network.py`, `test_app_render.py`; `test_restore.py`, `test_quiesce.py`), which costs slightly larger diffs in PRs 1 and 2.

### PR 6 (Dedicated `Gate:` PR) — Extract inline scenario scripts out of `.github/workflows/e2e.yml` (1,297L)
- **Recommended solution (subcommand scripts matching `ci/e2e/cluster`):**
  - Group the ~950 lines of inline `cluster` steps into **4–5 cohesive subcommand scripts** under `ci/e2e/` (following the exact style of `ci/e2e/cluster create|bootstrap|wait`):
    - `ci/e2e/check-core` (`drift`, `app-dns-toggle`, `alerts`, `describe`)
    - `ci/e2e/check-apps` (`pinned`, `placement`, `grants`, `secrets-and-vars`, `tenant`, `routes`, `lan-port`, `gpu`, `network-hold`, `remove`)
    - `ci/e2e/check-backups` (`offsite-target`, `app-backup`, `app-restore`, `etcd-snapshot`, `offsite-check`, `rebuild`)
  - Keep `.github/workflows/e2e.yml` as a clean ~250–300L workflow outline, and **keep the `upgrade` job's release tag pin inside `e2e.yml`** (since `ci/select-tests` lists `.github/workflows/e2e.yml` in `RELEASE_FILES`).
  - Keep cross-step `GITHUB_ENV` outputs (`OFFSITE_*`, `WORKERS`, `EDGE_ADDRESSES`) explicit at the call sites or documented at the top of each script.
- **What it gains:** Cuts `e2e.yml` by ~75%, eliminates repeated `fail()`/`reconcile()`/`role()` boilerplate across 20 steps, ends YAML->Bash->Python triple-nesting, makes scenarios locally syntax-checkable/runnable against `k3d`, and dramatically reduces conflict churn on the repo's #1 most-edited code file (54 commits in 14 days).
- **Reasonable alternatives:**
  - *Or: One standalone script per step under `ci/e2e/checks/<name>`* — simpler individual files with no subcommand dispatcher, which costs creating ~18 small files and repeating shared helper snippets across them.
  - *Or: Keep steps inline in `e2e.yml` and only factor shared shell helpers into `ci/e2e/lib.sh`* — keeps the entire scenario sequence readable directly in GitHub Actions UI without jumping files, which costs staying at ~1,150+ lines in a single high-churn YAML file.

---

## 4. Explicit Non-Goals (What NOT to Split)

| File | Lines | Commits (6mo / 14d) | Why to leave it intact |
|---|---:|---:|---|
| `core/feature/cluster-read/server.py` | 504 | 1 / 1 | Mounted directly into the container via `configMapGenerator: files: [server.py]` in `core/feature/cluster-read/kustomization.yaml`. Single self-contained stdlib file is the right deployment shape. |
| `jarvis/backups/drill.py` | 841 | 7 / 6 | Single linear end-to-end procedure with zero external importers. Inline Pod specs sit directly beside the log parsers that read them (`_etcd_pod` <-> `_raise_for_etcd_pod`); splitting adds indirection and mismatch risk. |
| `jarvis/node/prep.py` | 626 | 8 / 4 | Single linear interactive workflow with zero external importers; top-to-bottom readability beats file splitting. |
| `core/feature/app-hosting/policies/admission.yaml` | 577 | 16 / 12 | Four `ValidatingAdmissionPolicy` + Binding pairs where `app-file` and `app-grants` share match conditions and carve-outs word-for-word. One file keeps security audits and lockstep edits safe. |
| `jarvis/cli/main.py` & `jarvis/env/scaffold.py` | 388 / 381 | 11 / 8 & 11 / 7 | Both under 400L and cohesive; `main.py` enforces a strict startup import boundary (`test_the_entry_point_loads_nothing_that_reads_core_trees`). |
| `jarvis/verify/smoke.py` | 371 | 11 / 10 | Compact, focused set of short-lived probes. |
| `ci/tests/support.py` | 624 | 14 / 7 | Explicitly designated shared test helper home in `ci/tests/README.md` and hardcoded in `ci/select-tests` `_EVERYTHING`. |
| `ci/tests/test_app_admission.py` | 914 | 21 / 15 | High churn, but tests one tightly-coupled policy file (`admission.yaml`) against one shared admission harness; leave intact unless `admission.yaml` itself splits. |
| Vendored schemas / locks / changelog | — | — | `httproute_v1.json`, `gateway_v1.json`, `volumesnapshot-crd.yaml`, `uv.lock`, `CHANGELOG.md`. |

Also **do not** add a max-line-count lint rule or combine multiple proposals into one mega-PR.

---

## 5. Repo Invariants & Checklist for Every PR

1. **Sample render invariance (`agents/coding-agents.md`):** Every refactor PR body must confirm in one line that `jarvis render`'s output for `ci/tests/sample.py` did not change.
2. **`ci/select-tests` & `ci/tests/README.md` traps:**
   - Never hide tested repo paths inside helpers or build them dynamically: Renovate PRs grep `test_*.py` for whole literal paths (including in docstrings).
   - Never add a new non-`test_*.py` helper module under `ci/tests/` unless it removes more lines than it adds *and* is accounted for in `ci/select-tests` `_EVERYTHING`.
   - Never move the release-tag pin out of `.github/workflows/e2e.yml`, which is in `RELEASE_FILES`.
3. **CLI startup import boundary:** `test_the_entry_point_loads_nothing_that_reads_core_trees` must stay green; `jarvis/cli/main.py` must not transitively import `schema/` or `core/` readers at import time.
4. **Feature hook registry (`jarvis/features.py`):** Keep `ROWS["app-hosting"]` `"module:function"` paths in sync with moved hooks (`problems`, `render`, `secrets`) and update tests importing them directly.
5. **Gate separation (`agents/coding-agents.md`):** PR 6 (`e2e.yml`) must be its own `Gate: …` PR changing only structure (no changes to job layout, timeouts, or assertions).
6. **Core holds no identity (`agents/coding-agents.md`):** No agent names, owner handles, or real env details in commits, branch names, or PR text.
7. **Pre-push checks:** `bash ci/run-checks`, `bash ci/lint` (`ruff` + `pyright`), full `pytest` (or targeted + full for structural splits), and `gitleaks git . --redact --verbose --log-opts=origin/main..HEAD`.

---

## 6. Recommended Execution Order & Questions for Second Opinion

If adopting incrementally, highest ROI first: **PR 1 (`apps/values.py`) -> PR 6 (`Gate: e2e.yml`) -> PR 3 (`describe`/`verify` shared runtime) -> PR 2 (`backups/restore.py`) -> PR 5 (`test_cli.py` / `test_verify.py`) -> PR 4 (`secrets/mint.py`)**.

Key tradeoffs for the reviewing agent to challenge before coding:
1. **PR 1 (`apps/values.py`):** 3-way split (`values.py`, `network.py`, `render.py`) vs. 2-way split (`values.py`, `render.py`) — which gives the cleanest import graph across the 16 callers?
2. **PR 2 (`backups/restore.py`):** Extract `volsync.py` + `quiesce.py` (recommended), or also pull out `remake.py`, or *only* `volsync.py`?
3. **PR 3 (`describe -> verify`):** Move cluster-query primitives into `jarvis/env/runtime.py` (zero new files) vs. a dedicated `jarvis/env/cluster.py`?
4. **PR 6 (`e2e.yml`):** 3–5 subcommand scripts (`check-core`, `check-apps`, `check-backups`, matching `ci/e2e/cluster`) vs. 1-script-per-step vs. keeping inline with a shared `lib.sh`?
5. **PR 4 (`secrets/mint.py`) & PR 5 (`test_verify.py`):** Do both clear *"Subtract first"*, or would you drop PR 4 (lower churn: 5 commits/14d) and split only `test_cli.py` (avoiding growing `support.py` for `Cluster`)?
