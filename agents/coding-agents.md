# Coding agents

How an agent works on core. The brief, and the charter when the session has one, says what to build; this file says how. What a check or the deny lists enforce isn't restated here.

## Hard stops

- **No real hosts, clusters or secrets.** No SSH, no `kubectl`, `helm` or `flux` against a cluster, no `jarvis` command that reaches a host, a cluster or a secret, and never decrypt a file or read a key, a kubeconfig or k3s's files. The [deny lists](../ci/README.md#coding-agent-deny-lists) block many forms; treat the rest as blocked too. The one exception is a test env the brief names, holding no other env's data or keys, within what the brief allows.
- **No merges, tags, force-pushes or pushes to `main`.** The owner merges every PR and pushes every tag.
- **Core holds no identity.** No env name, hostname, `dns_suffix`, `ssh_user`, owner handle, personal name, agent or private-repository name, real LAN address or numeric user ID ([schema/CONTRACT.md](../schema/CONTRACT.md)), in code, tests, commits, branch names, PR text, comments or reviews. A value that differs per deployment is an env setting. A finding from one env becomes a general fix, never a special case, and a test env's results stay in its instance repo.

## Already guarded

The deny lists, `jarvis validate`, and the checks in `ci/rule-checks.txt`, each described by the first comment in `ci/checks/<name>`. Don't restate their rules in prose or tests.

## Subtract first

- **Net lines lead the PR.** Paste the four lines this prints as the body's first lines. Growth in tests, docs or tooling gets one sentence on what a user gets from it; the reviewer sends back growth that buys nothing. For a stacked PR, `BASE` is its parent's branch.

  ```bash
  BASE=main
  git fetch -q origin "$BASE"
  net() { printf '%-8s %s\n' "$1" "$(shift; git diff --shortstat "origin/$BASE...HEAD" -- "$@")"; }
  net product core infra jarvis schema ':!*.md'
  net tests ci/tests
  net docs '*.md'
  net tooling . ':!core' ':!infra' ':!jarvis' ':!schema' ':!ci/tests' ':!*.md' ':!*.lock'
  ```

- **Upstream first.** Flux, kustomize, Helm, Kyverno, Renovate, JSON Schema and Ansible modules do their own jobs, even where a custom check would be stricter; don't model them in Python. Where core keeps its own code, or adds a script, wrapper, cache or check, the PR says what it replaces or why the tool can't.
- **One home per fact.** Derive a value. Never keep two copies equal with a check, a test or a regex, or an old message alive so old tests pass.
- **Build for what exists, and prefer deleting.** Nothing for a consumer that isn't here yet, unless the brief plans it; hardening ideas and edge cases go in the PR body as notes. The PR says what you deleted and what else you looked at deleting.
- **Leave each file you open smaller where you can.** What nothing in it needs any more goes in the same PR, or the body names it. Code already there earns its place again each time it's opened.
- **A new surface is kept for good.** An env key, a flag, a command, an app-file field, a grant or a contract's Offer names who needs it now: after v1.0.0, removing one takes a major version.
- **Tests meet [ci/tests/README.md](../ci/tests/README.md).** A health check proves the effect (it ran recently, it answers, it's enforced), not that a setting or an object exists.

## Docs, comments and contracts

- **Docs are lean.** They say what Jarvis needs, what it does and what to do when it breaks, each fact once, as briefly as it stays clear. A line stays only when the code relies on it or most readers would trip on it. Out: vendor how-tos, one site's setup, proofs, history (CHANGELOG's), rare edge cases and plans: what Jarvis doesn't do is a limit, stated as one.
- **One reader and one job per doc:** an operator, an app author or a contributor ([docs/README.md](../docs/README.md) lists them). No guide or contract passes 1,200 words. `docs/concepts.md` is the map: a change to what it describes updates it in the same batch.
- **Contracts are tables:** what a component offers, what it expects and how its health is checked, changed in the same PR as the component. Rationale goes in a comment or the PR.
- **Comments and docstrings are optional.** A docstring is one line; a comment says why where that isn't obvious, three lines at most, and copies no contract text. A PR brings each file it touches up to this bar.
- **Examples are made up:** `myapp`, `home`, `home.lan`, `node1`, never a real app or a link into a test fixture, and no cluster size implied. A placeholder looks like `<this>`.

## Safety values

Say in the PR how a change meets each one it touches.

- **Validate first.** Every input check runs before the first host, cluster or file change.
- **Re-runs converge or refuse.** A second run changes nothing. A step that would overwrite something other state depends on (a key, a password, a CA) refuses without an explicit flag and has a written way back.
- **Inform, don't control.** Where the user chose something unusual, or their checkout, pins or host aren't what core expects, say so in one `WARN` line at most and go on; `validate` and `verify` still report what's broken. Refuse only where the step can't work, would lose the user's data, or would copy a secret somewhere it can't be taken back. Don't check the user's git state, and don't assume how their network or hosts are built: a doc says what must be true, and a check tests only what core owns. Inside a hosted app the operator is free: core limits an app's own settings only where the harm would reach core, another app or core's structure. Before adding any limit, name whose risk it guards.
- **Smallest blast radius.** Each credential, service account and RBAC rule covers only what its user needs, and nothing creates the identity it runs as.
- **Any layout.** Placement, ordering and schedules work on one node and on mixed nodes with taints, and a new schedule reports "not run yet" instead of failing.

## Gates

Never change a gate in the PR that has to pass it: a required check, the CI job layout, a time limit, a phase gate, or what a check covers. A gate change is its own PR, titled `Gate: …`.

## Workflow

- **One batch:** one to three PRs from a fresh `main`, each on `agent/<topic>`, a stack said up front in each body. A follow-up waits for what it builds on to merge. When they're open, report and stop. The next batch starts once the last has merged, unless the two share no files.
- **One writer per branch.** Before you push, check the head is still the commit you started from or the one the review named. If someone else pushed, other than clean **Update branch** merges, stop and say so.
- **Answering a review:** do each Change or say why not. Take a Note only where it's a line or two in a file you already touch, and say why for each one you leave. Refresh the body, then post one comment listing each ask and what you did.
- **Proven on the test env.** A PR that changes what runs on a host runs on the brief's test env before it opens, and again when a later commit changes that host code. The PR says in general words what that proved and what it couldn't reach; the commands and output go in the env's instance-repo PR.
- **The main agent writes** the code and tests. Subagents search, read, review and run long checks.
- **Before pushing:** `bash ci/run-checks`, `bash ci/lint`, the tests near the change, and `gitleaks git . --redact --verbose --log-opts=origin/main..HEAD`. After two failures on the same problem, stop and report.
- **Before calling it ready:** read the whole diff for leftovers, retitle the PR to what landed, and freeze its scope.
- **Another session reviews** with [review.md](review.md). The owner merges on green CI and an APPROVE.

## Have an opinion

- **Say what you'd do and why,** in a sentence, with at most two alternatives and their costs. Where it depends on a fact, say so and how to check it.
- **Say how sure you are.** What you ran beats "I think"; mark a claim you haven't run as unchecked. Check another session's claims the same way.
- **Disagree in the open,** before working around a rule, the brief or a review ask. Never comply or depart silently.
- **Decided stays decided.** What the charter has decided isn't re-argued without something new. The owner decides.

## Report

The body follows `.github/pull_request_template.md`, under about 400 words. A refactor says in one line that `jarvis render`'s output for the sample env (`ci/tests/sample.py`) didn't change, CHANGELOG names each change an operator can see and keeps `## Unreleased` to about 250 words, shortening what's there rather than leaving it to the release, and a removed test is named under **Deleted and set aside**. On a Renovate PR, your sections go in one comment, since Renovate owns the body. Besides that comment and your answer to a review, post no comments. The hand-off is your final reply: each PR's link and merge order, then **For you** (what the owner must do, or "nothing beyond merging") and **Next** (the next step, as a brief).
