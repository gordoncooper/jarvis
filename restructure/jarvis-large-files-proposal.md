# Jarvis Codebase Audit & Large-File Refactoring Proposal

**Baseline:** `main` at `933fc80c` (`v0.12.1` + PR #485) — **50,735 tracked lines** across the repository, up **+7,242 lines (+16.6%)** from `v0.8.10` (43,493 lines).

> [!NOTE]
> Most files in `jarvis` are already compact (<250 lines). This report separates the files that are long for good mechanical, deployment, or upstream-tool reasons from the **four hotspots** where splitting improves day-to-day maintainability, and gives concrete alternatives and trade-offs for each.

---

## 1. Growth Snapshot (`v0.8.10` → `v0.12.1`)

| File | `v0.8.10` | `v0.12.1` | Delta | Primary Driver |
| --- | ---: | ---: | ---: | --- |
| [jarvis/backups/restore.py](../jarvis/backups/restore.py) | 1,143 | **1,301** | +158 | Stranded-PVC detection & remaking when a node is gone |
| [.github/workflows/e2e.yml](../.github/workflows/e2e.yml) | 1,025 | **1,297** | +272 | Chart drift, app sealed Secrets/vars, GPU DRA, network-hold, `describe` |
| [ci/tests/test_cli.py](../ci/tests/test_cli.py) | 1,090 | **1,286** | +196 | `up` branch-try (`flux_git_try_ref`) & push/recovery polling tests |
| [ci/tests/test_verify.py](../ci/tests/test_verify.py) | 787 | **1,134** | +347 | Expanded `_STATES` parametrized table (330L), GPU, work-branch, App DNS |
| [ci/tests/test_restore.py](../ci/tests/test_restore.py) | 771 | **1,006** | +235 | Stranded-claim remake & interrupted-restore resume tests |
| [ci/tests/test_app_admission.py](../ci/tests/test_app_admission.py) | 622 | **914** | +292 | Network-hold, GPU DRA marker, copies/sizing admission tests |
| [ci/tests/test_app_hosting.py](../ci/tests/test_app_hosting.py) | 563 | **846** | +283 | Copies, sizing, GPU placement, pinned commits, chart vars, sealed Secrets |
| [jarvis/backups/drill.py](../jarvis/backups/drill.py) | 839 | **841** | +2 | Unchanged |
| [jarvis/apps/values.py](../jarvis/apps/values.py) | 606 | **727** | +121 | Copies, sizing/quotas, GPU grants, pinned commits, chart vars, sealed Secrets |
| [core/feature/app-hosting/policies/admission.yaml](../core/feature/app-hosting/policies/admission.yaml) | 501 | **577** | +76 | GPU DRA & network-hold admission rules |
| [jarvis/verify/platform.py](../jarvis/verify/platform.py) | 421 | **532** | +111 | Work-branch status, kubelet lease clock, App DNS, pod readiness |
| [core/feature/cluster-read/server.py](../core/feature/cluster-read/server.py) | — | **504** | *new* | Opt-in read-only cluster & kubelet stats HTTP server (ConfigMap-mounted) |

*(Note: `kubectl_command` was already decoupled from [jarvis/backups/restore.py](../jarvis/backups/restore.py) since `v0.8.10`.)*

---

## 2. Recommended Refactorings (Ordered by Payoff)

Each item below is designed as an independent, strictly behavior-preserving PR on an `agent/<topic>` branch, keeping net lines roughly flat or negative per [agents/coding-agents.md](../agents/coding-agents.md).

### Candidate 1: [.github/workflows/e2e.yml](../.github/workflows/e2e.yml) (1,297 lines) — *Highest payoff*

**Why it’s long and hurts:**
The `cluster` job ([L47–L1167](../.github/workflows/e2e.yml#L47-L1167)) embeds **~22 multi-step scenarios across 1,020 lines** ([L133–L1152](../.github/workflows/e2e.yml#L133-L1152)) as indented bash, inline `python -c`, and YAML heredocs — including 117L for tenant isolation ([L407–L523](../.github/workflows/e2e.yml#L407-L523)), 92L for App DNS toggling ([L935–L1026](../.github/workflows/e2e.yml#L935-L1026)), 82L for GPU DRA ([L595–L676](../.github/workflows/e2e.yml#L595-L676)), 80L for off-host rebuild ([L1027–L1106](../.github/workflows/e2e.yml#L1027-L1106)), and 66L for volume restore ([L720–L785](../.github/workflows/e2e.yml#L720-L785)). Every new cluster feature appends another 30–90 lines directly into the workflow YAML.

**Recommended solution:**
Extract the inline `cluster` test bodies into a few subcommand-style scripts under `ci/e2e/` — matching the existing pattern of [ci/e2e/cluster](../ci/e2e/cluster), [ci/e2e/env-repo](../ci/e2e/env-repo), and [ci/e2e/make-env](../ci/e2e/make-env) — grouped by domain (e.g. `ci/e2e/apps`, `ci/e2e/backups`, `ci/e2e/platform`) rather than creating 20 tiny wrapper files. Leave [.github/workflows/e2e.yml](../.github/workflows/e2e.yml) as a ~200-line declarative stage list.

**Reasonable alternatives:**
- **Extract only the biggest steps (>50 lines):** Pull out only the ~6 largest blocks (tenant isolation, App DNS toggle, GPU DRA, off-host rebuild, volume restore, placement/edge). Cuts ~500 lines with a smaller diff, at the cost of a mixed style (half inline YAML, half scripts).
- **Leave everything inline:** Keeps failing Actions logs 100% self-contained without jumping to another file, at the cost of a growing ~1,300–1,600L YAML wall of unlinted shell scripts.

**Guardrails:**
- Preserve job layout, triggers, matrix, timeouts, path filters, and assertions identically so this stays a pure refactor and not a gate change ([agents/coding-agents.md](../agents/coding-agents.md#L51-L53)).
- Keep the `upgrade` job / `LAST_RELEASE` in `e2e.yml` so `release/*` handling in [ci/select-tests](../ci/select-tests#L34) continues unchanged (`ci/e2e/` is already in `PATHS["e2e"]`).

---

### Candidate 2: [jarvis/backups/restore.py](../jarvis/backups/restore.py) (1,301 lines) & [jarvis/backups/drill.py](../jarvis/backups/drill.py) (841 lines)

**Why they’re long and hurt:**
Unlike `jarvis/verify/` (cleanly split into 7 focused modules of 46–532L), `jarvis/backups/` puts almost everything into two monoliths plus a 14-line [jarvis/backups/etcd_image.py](../jarvis/backups/etcd_image.py):
- `restore.py` packs **66 top-level functions across six distinct concerns**:
  1. Workload, CronJob, and Flux Kustomization quiesce, resume & undo-plan printing ([L233–L550](../jarvis/backups/restore.py#L233-L550))
  2. Unbound-PVC mover placement ([L553–L627](../jarvis/backups/restore.py#L553-L627))
  3. Stranded-PVC detection & remaking when a node is gone ([L630–L696](../jarvis/backups/restore.py#L630-L696), [L880–L911](../jarvis/backups/restore.py#L880-L911))
  4. VolSync source/destination status & single-PVC restore (`_restore_one`, 110L, [L768–L877](../jarvis/backups/restore.py#L768-L877))
  5. Rebuild-hold ConfigMap lifecycle & recovery ([L971–L1091](../jarvis/backups/restore.py#L971-L1091))
  6. Top-level orchestration `run()` (155L, [L1094–L1248](../jarvis/backups/restore.py#L1094-L1248)) + CLI `main()` (47L)
- `drill.py` embeds ~200 lines of Pod spec dicts + inline `/bin/sh` scripts ([L259–L463](../jarvis/backups/drill.py#L259-L463)) and drives both the PVC restore drill and the etcd snapshot drill sequentially inside a single 169-line `_run()` ([L623–L791](../jarvis/backups/drill.py#L623-L791)).

**Recommended solution:**
Split `restore.py` along its natural seams inside `jarvis/backups/`:
- `jarvis/backups/quiesce.py` — workload/Flux discovery, suspend/scale, resume, `_print_left`.
- `jarvis/backups/hold.py` — `HOLD_NAME`, `HOLD_NAMESPACE`, rebuild-hold body/lift/recovery (re-exported from `restore.py` or callers updated cleanly).
- `jarvis/backups/claims.py` (or `placement.py`) — unbound-PVC mover placement + stranded-claim detection/remaking.
- Keep `jarvis/backups/restore.py` focused on VolSync single-PVC restore, `run()`, and `main()`.
- In `drill.py`, break `_run()` into `_run_volume_drill()` and `_run_etcd_drill()` (keep pod builders inside `drill.py` unless a sibling module stays net-neutral and avoids awkward plumbing).

**Reasonable alternatives:**
- **Smaller 2-way split:** Extract only `quiesce.py` and `hold.py` from `restore.py`, and split `_run()` in-place inside `drill.py`. Halves diff churn and keeps `test_restore.py` changes minimal, at the cost of leaving `restore.py` around ~700L.
- **In-file refactor only:** Keep `restore.py` and `drill.py` single-file and only break up `run()` (155L), `_restore_one()` (110L), and `drill._run()` (169L) into phase functions. Avoids all cross-module imports, at the cost of keeping 1,300 lines and six subsystems interleaved in one file.

**Guardrails:**
- Keep `jarvis.backups.restore` and `jarvis.backups.drill` as the runnable module entry points — they are dispatched by [jarvis/cli/main.py](../jarvis/cli/main.py#L209-L210) and matched by the agent deny lists in [jarvis/kit/agents/claude-settings.json](../jarvis/kit/agents/claude-settings.json#L61-L62) and [jarvis/kit/agents/cursor-cli.json](../jarvis/kit/agents/cursor-cli.json#L62-L63).
- Audit all cross-module imports: [jarvis/backups/drill.py](../jarvis/backups/drill.py#L19), [jarvis/verify/backups.py](../jarvis/verify/backups.py#L12), [ci/tests/test_verify.py](../ci/tests/test_verify.py#L26), [ci/tests/test_restore.py](../ci/tests/test_restore.py#L15), and [ci/tests/test_drill.py](../ci/tests/test_drill.py#L21).

---

### Candidate 3: [jarvis/apps/values.py](../jarvis/apps/values.py) (727 lines) — *Newly promoted since `v0.8.10`*

**Why it’s long and hurts:**
Grew +121 lines in 5 days to **49 functions + 4 classes** — more than 2.5× larger than any sibling in `jarvis/apps/` (`app_file.py` 292L, `remove.py` 169L, `backups.py` 132L, `checkout.py` 114L, `check.py` 56L, `describe.py` 56L). Every new app-hosting capability lands here, interleaving three distinct stages:
1. Values & grant parsing/validation (`load_values`, `lan_cidrs_problems`, `gpu_grant`, `size`/`size_problems`, `validate`, `asks`/`unopened`)
2. Provider & network resolution (`Port`, `service_port`, `Providers`, `Openings`, `resolve`, `providers`)
3. Flux/Kustomize/Helm YAML document generation (`wiring_documents`, `network_documents`, `resources_documents`, `app_files`, `chart_documents`, `rendered`, `render`)

**Recommended solution:**
Split into a clear three-stage pipeline inside `jarvis/apps/`:
- `values.py` — values loading, grant/sizing/LAN validation, app metadata accessors.
- `network.py` — `Port`, `Providers`, `Openings`, `resolve()`, and network policy / LoadBalancer document builders.
- `render.py` — Flux/Kustomize/Helm document builders (`wiring_documents`, `resources_documents`, `chart_documents`, `app_files`, `rendered`, `render`).

**Reasonable alternatives:**
- **2-way split:** Move only document rendering (`wiring_documents`, `chart_documents`, `app_files`, `rendered`, `render`) into `jarvis/apps/render.py` (~450L + ~280L). Smaller diff, lower review cost.
- **Defer for now:** Individual functions are still short (max 36L), at the cost of `values.py` likely passing 900–1,000L as app-hosting evolves.

**Guardrail:**
Verify `jarvis render` output for the sample env ([ci/tests/sample.py](../ci/tests/sample.py)) is byte-for-byte unchanged ([agents/coding-agents.md](../agents/coding-agents.md#L75)).

---

### Candidate 4: [ci/tests/test_cli.py](../ci/tests/test_cli.py) (1,286 lines)

**Why it’s long and hurts:**
`jarvis/cli/` is already cleanly split (`main.py`, `up.py`, `core.py`, `doctor.py`, `init.py`), and [ci/tests/test_init.py](../ci/tests/test_init.py) (390L) is already separate, while `test_cli.py` remains a catch-all for four separate domains:
- `doctor` + git hook tests: ~305L ([L245–L550](../ci/tests/test_cli.py#L245-L550))
- `up` + branch-try + Flux polling tests: ~430L ([L553–L982](../ci/tests/test_cli.py#L553-L982))
- `core` pin/cache hand-off tests: ~250L ([L1030–L1276](../ci/tests/test_cli.py#L1030-L1276))
- Dispatch / globals / `--help` / `--version` / entry-point isolation: ~240L

**Recommended solution:**
Split `test_up.py` (~430L) and `test_cli_core.py` (~250L) — and optionally `test_doctor.py` (~305L) — out of `test_cli.py` so the tests mirror `jarvis/cli/`. This also narrows Renovate test runs via [ci/select-tests](../ci/select-tests).

**Reasonable alternatives:**
- **Extract only `test_up.py`:** Moves the largest self-contained block (~430L) with almost no shared fixture overlap. Costs leaving `doctor` + `core` + `main` together (~850L), with zero helper duplication.
- **Leave as one file:** Avoids any small fixture repetition (`_repo`, `_env`, `_instance`), at the cost of a ~1,300L catch-all test file.

**Guardrails:**
- Per [ci/tests/README.md](../ci/tests/README.md#L37), do **not** add a new helper module unless it removes more lines than it adds, and avoid adding CLI-only helpers to [ci/tests/support.py](../ci/tests/support.py) (changing `support.py` triggers `_EVERYTHING` in [ci/select-tests](../ci/select-tests#L56)).
- Keep referenced repo paths as single literal strings inside each test file so `ci/select-tests` still maps them ([ci/tests/README.md](../ci/tests/README.md#L44)).

---

## 3. Long, But Justified — Explicitly Leave Alone

| File(s) | Lines | Why it should stay as-is |
| --- | ---: | --- |
| [httproute_v1.json](../jarvis/checks/schemas/gateway.networking.k8s.io/httproute_v1.json), [gateway_v1.json](../jarvis/checks/schemas/gateway.networking.k8s.io/gateway_v1.json), [volumesnapshot-crd.yaml](../core/platform/backups/controller/volumesnapshot-crd.yaml) | 2,314 / 1,072 / 356 | Upstream schemas/CRDs vendored for offline `kubeconform -strict` validation. |
| [CHANGELOG.md](../CHANGELOG.md), [uv.lock](../uv.lock), [mise.lock](../mise.lock) | 1,894 / 1,656 / 306 | Cumulative release/upgrade history and dependency lockfiles. |
| [core/feature/cluster-read/server.py](../core/feature/cluster-read/server.py) *(new)* | 504 | Mounted directly as a single-file ConfigMap via [kustomization.yaml](../core/feature/cluster-read/kustomization.yaml) with zero custom image build. Clean internal layout (`KubeClient` 63L, `ClusterState` 198L, `make_handler` 60L, `main` 40L). Splitting adds packaging friction for no win. |
| [ci/tests/test_verify.py](../ci/tests/test_verify.py) & [ci/tests/test_restore.py](../ci/tests/test_restore.py) | 1,134 / 1,006 | Each centers on one fake cluster harness (`Cluster` 206L / `_Cluster` 137L). `test_verify.py` has only 15 tests driven by a single 330L `_STATES` parametrized table ([L464–L792](../ci/tests/test_verify.py#L464-L792)) — the exact table-driven style [ci/tests/README.md](../ci/tests/README.md#L35) recommends. *(Only split `test_restore.py` if Candidate 2 produces unit tests independent of `_Cluster`.)* |
| [ci/tests/test_app_admission.py](../ci/tests/test_app_admission.py) & [ci/tests/test_app_hosting.py](../ci/tests/test_app_hosting.py) | 914 / 846 | Dense feature coverage with short functions (max 39L). If `test_app_admission.py` crosses ~1,000L later, its clean seam is peeling off `jarvis app check` / `app_file.py` tests ([L720–L914](../ci/tests/test_app_admission.py#L720-L914)) into `test_app_file.py`. |
| [core/feature/app-hosting/policies/admission.yaml](../core/feature/app-hosting/policies/admission.yaml) | 577 | Kubernetes native `ValidatingAdmissionPolicy` CEL has no include mechanism, so `app-file` and `app-grants` intentionally repeat `matchConstraints`, `matchConditions`, and helper variables. Adding a YAML generator violates "upstream first", and one file makes keeping both synced easier. |
| [jarvis/secrets/mint.py](../jarvis/secrets/mint.py), [jarvis/node/prep.py](../jarvis/node/prep.py), [jarvis/verify/platform.py](../jarvis/verify/platform.py), [ci/tests/support.py](../ci/tests/support.py) | 654 / 626 / 532 / 624 | Stable, cohesive modules with short functions (max 35–46L) and healthy package boundaries (`verify/gpu.py` was already split cleanly when GPU checks landed). |

---

## 4. Execution Plan & Verification Checklist

Per [agents/coding-agents.md](../agents/coding-agents.md) (**One batch: 1–3 PRs**), execute in one or two small batches — all four PRs are independent and share no files:

1. **PR 1 (Tooling):** Extract inline `cluster` steps from `.github/workflows/e2e.yml` into `ci/e2e/` scripts.
2. **PR 2 (Product):** Split `jarvis/backups/restore.py` (`quiesce.py`, `hold.py`, optionally `claims.py`) and break up `_run()` in `jarvis/backups/drill.py`.
3. **PR 3 (Product):** Split `jarvis/apps/values.py` into values/validation, network resolution, and rendering.
4. **PR 4 (Tests):** Split `test_up.py` and `test_cli_core.py` (and optionally `test_doctor.py`) out of `ci/tests/test_cli.py`.

> [!IMPORTANT]
> **Required checks before pushing each PR:**
> 1. `bash ci/run-checks`
> 2. `bash ci/lint` (`ruff` + `pyright`)
> 3. Relevant `pytest` suite under `ci/tests/`
> 4. `gitleaks git . --redact --verbose --log-opts=origin/main..HEAD`
> 5. Paste the four-line `net` diff summary at the top of the PR body, confirm `jarvis render` output for `ci/tests/sample.py` is unchanged on refactor PRs, and include no session links or agent footers in anything posted to GitHub.

---

## 5. Questions for a Second Opinion / Implementing Agent

1. **PR 1 (`e2e.yml`) scope:** Is extracting all large `cluster` steps into grouped `ci/e2e/` scripts worth the extra indirection when debugging a red Actions step, or is extracting only the >50L scenarios (or leaving `e2e.yml` inline) better?
2. **PR 2 (`restore.py`) granularity:** Do you prefer the 3-way split (`quiesce.py` + `hold.py` + `claims.py` + `restore.py`) or the smaller 2-way split (`quiesce.py` + `hold.py` + `restore.py`), and is there any shared kubectl/polling boilerplate between `restore.py` and `drill.py` worth unifying without net line growth?
3. **PR 3 (`values.py`) timing:** Is splitting `jarvis/apps/values.py` now (at 727L) worth the review cost, or would you wait until the next app-hosting feature touches it?
4. **PR 4 (`test_cli.py`) cut:** Split `test_up.py` + `test_cli_core.py` + `test_doctor.py`, or pull out `test_up.py` alone to avoid repeating small `_repo`/`_env` helpers?
