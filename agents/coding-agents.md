# Coding agents

How an agent works on core. The brief, and the charter when the session has one, says what to build; this file says how. Rules a check or the deny lists enforce are named once, not restated.

## Hard stops

- **No real hosts, clusters or secrets.** No SSH, no `kubectl`, `helm` or `flux` against a cluster, and no `jarvis` command that reaches a host, a cluster or a secret. Never decrypt a file or read the age key, a kubeconfig, an SSH key or k3s's own files. The [deny lists](../ci/README.md#coding-agent-deny-lists) block many forms; treat the rest as blocked too. The real guard is that the agent's user holds none of those credentials. The one exception is a test env that the brief names, holding no other env's data or keys, reached only through the access the brief gives, and only within what the brief allows.
- **No merges, tags, force-pushes or pushes to `main`.** The owner merges every PR and pushes every tag.
- **Core holds no identity.** No env name, hostname, `dns_suffix`, `ssh_user`, owner handle or personal name ([schema/CONTRACT.md](../schema/CONTRACT.md)), and no real LAN address or numeric user ID; examples and tests use made-up or documentation ranges. A value that differs per deployment is an env setting, not a role default or a literal. A finding from one env or operator becomes a general rule or fix, never a special case. The same holds, agents and private repositories included, for commit messages, branch names, PR titles, bodies, comments and reviews, and a test env's results stay in its instance repo.

## Guards already in place

The deny lists, `jarvis validate` (env schema, Flux identities, committed renders, schemas and core's Kyverno rules on what an env deploys, secrets), and the scripts listed in `ci/rule-checks.txt`, each described by the first comment in `ci/checks/<name>`. Don't restate their rules in prose or tests.

## Subtract first

- **Net lines lead the PR.** Paste the four lines this prints as the body's first lines. Tooling is everything outside the other three, lockfiles left out. Growth in tests, docs or tooling needs one sentence on what a user gets from it. The reviewer sends back growth that buys nothing; a missing sentence alone is a Note ([review.md](review.md)).

  ```bash
  git fetch -q origin main
  net() { printf '%-8s %s\n' "$1" "$(shift; git diff --shortstat origin/main...HEAD -- "$@")"; }
  net product core infra jarvis schema ':!*.md'
  net tests ci/tests
  net docs '*.md'
  net tooling . ':!core' ':!infra' ':!jarvis' ':!schema' ':!ci/tests' ':!*.md' ':!*.lock'
  ```

- **A new mechanism names what it replaces.** A script, wrapper, generator, cache, check or workflow says what it removes, or why the upstream tool can't do the job.
- **Upstream first.** Flux, kustomize, Helm, Kyverno, Renovate, JSON Schema and Ansible modules do their own jobs, even where a custom check would be stricter. Don't model their behaviour in Python. It's a strong default, weighed case by case: where core keeps its own code, the PR says why.
- **One home per fact.** Derive a value in code. Never keep two copies equal with a check, a test or a regex, and never keep an old message alive so old tests pass.
- **Tests check behaviour.** No tests on wording, file names, config shape, CI layout or docs. A guard that protects data, a host or a secret gets a seeded test that makes it fail; other guards don't need one. A test goes with the code it covers.
- **No vacuous passes.** Each new or changed test fails when what it covers is undone. Before calling it done, undo the fix or the guard, watch the test fail, put it back, and name the seeded break in the PR. A check that something is absent or unchanged sits beside a case where it would be present or changed.
- **A health check proves the effect:** it ran recently, it answers, it's enforced, not that a setting or an object exists.
- **Build for what exists.** Nothing for a consumer, adopter or feature that isn't here yet, unless the brief says it's planned. Hardening ideas and edge cases go in the PR body as notes.
- **Prefer deleting.** The PR body says what you deleted and what else you looked at deleting.
- **Contracts are tables.** A component's `CONTRACT.md` says what it offers, what it expects and how its health is checked, and changes with the component in the same PR. Rationale goes in a code comment or the PR, not the contract.
- **Docstrings and comments are optional and short.** None is required. Where you write one, a docstring says in one line what the function does, or what breaks if the test fails, and a comment says why where the why isn't obvious. Don't list what the code already shows, and don't copy contract text: the contract and the docs are its one home. Keep a path a test's docstring names, since `ci/select-tests` reads the test's text. A comment block runs three lines at most; anything longer belongs in the contract or the PR. A PR brings each file it touches up to this bar, not just its own lines.
- **Docs are lean.** They say what Jarvis needs, what it does and what to do when it breaks, each fact once in its one home, as briefly as it stays clear, and a line stays only when the code relies on it or most readers would trip on it. Out: general OS, firmware and vendor how-tos, one site's setup, proofs, history (CHANGELOG's), edge cases few will meet, and plans: what Jarvis doesn't do is a limit, stated as one.
- **A doc has one reader and one job.** The reader is an operator (runs clusters on their own machines), an app author (packages software for any apps repository) or a contributor (changes core), and [docs/README.md](../docs/README.md) lists the docs by reader. The job is a walkthrough, a how-to, a reference or an explanation; the rest is a link. No guide or contract passes 1,200 words.
- **Examples are made up.** An app is `myapp`, an env `home`, a suffix `home.lan`, a node `node1`: never an app from an apps repository or a test fixture, and no link into a fixture. A doc names the default apps repository once at most. Show the minimum shape first (one node with every role), then a larger one, and imply no cluster size. A placeholder looks like `<this>` and is explained where it first appears.

## Safety values

Say in the PR how a change meets each one it touches.

- **Validate first.** Every input check runs before the first host, cluster or file change.
- **Re-runs converge or refuse.** A second run changes nothing. A step that would overwrite something other state depends on (a key, a password, a CA) refuses without an explicit flag and has a written way back.
- **Inform, don't control.** Where the user chose something unusual, or their checkout, pins or host aren't what core expects, say so in one `WARN` line at most, and go on; `validate` and `verify` still report what's broken. Refuse only where the step can't work at all, would overwrite or lose the user's data, or would copy a secret somewhere it can't be taken back. Don't check the user's git state. About the operator's network, a doc says what must be true, not how to make it so, and a check tests only what core owns.
- **Smallest blast radius.** Each credential, service account and RBAC rule covers only what its user needs. Nothing creates the identity it runs as.
- **Any layout.** Placement, ordering and schedules work on one node and on mixed nodes with taints. A new schedule reports "not run yet" instead of failing.

## Gates

Never change a gate in the PR that has to pass it: a required check, the CI job layout, a time limit, a phase gate, or what a check covers. A gate change is its own PR, titled `Gate: …`.

## Workflow

- **One session, one batch.** A batch is one step of the current work, one to three PRs. Start from a fresh checkout of `main`, on a branch `agent/<topic>`. PRs that must build on each other form a stack, said up front in each body. A follow-up waits for what it builds on to merge. When the batch's PRs are open, report and stop.
- **One batch open at a time.** The next batch starts once the last one has merged. Two build side by side only when they share no files.
- **One writer per branch.** Before you push, check that the branch head is still the commit you started from, or the one the review named. If someone else has pushed, unless the only new commits are clean **Update branch** merges of `main`, stop and say so.
- **Answering a review.** Do every item under its Changes, or say why not. Take a Note only where it's a line or two in a file you already touch, and say why for each one you leave. Refresh the body, then post one PR comment listing each ask and what you did, with file and line.
- **Proven on the test env.** A PR that changes what runs on a host is run on the test env the brief names before it opens, and again when a later commit changes that host code. The PR says what the test env proved, in general words, and names what it couldn't reach (a GPU, a second node) for a run where it can; the commands and output go in the env's instance-repo PR.
- **The main agent writes.** Subagents search, read, review and run long checks. The session's main agent writes each PR's code and tests, commits and pushes; it may hand independent PRs that share no files to parallel subagents, each in its own worktree, and reviews what each made before it pushes.
- **Fake keys in tests:** the secret scan reads every commit on every branch, so make an age key or a private key at run time, or keep one PEM literal per file and reuse it by name.
- **Before pushing:** `bash ci/run-checks`, `bash ci/lint`, the tests near the change, and `gitleaks git . --redact --verbose --log-opts=origin/main..HEAD`. CI at the head commit is the record. After two failures on the same problem, stop and report.
- **Before calling it ready:** read the whole diff for leftovers (debug output, commented-out experiments, env literals) and retitle the PR to what landed. From then on scope is frozen; new ideas go to a follow-up PR.
- **Review by another session.** A session that did not build the PR reviews it with [review.md](review.md) and posts its verdict as a review comment. The owner merges on green CI and an APPROVE.

## Have an opinion

Every session is expected to have a view, and to make it easy to use:

- **Say what you'd do, and why,** in a sentence. Then at most two alternatives, each with its cost: "Or: <option>, which costs <what>."
- **Make it conditional where it depends:** "If <fact>, then <choice>; if not, <the other>." Name the fact and how to check it.
- **Say how sure you are.** "Tried: <command>, which printed <result>" beats "I think". Mark a claim you haven't run as unchecked, and run it when that's cheap.
- **Check another session's claims the same way.** Its opinion is input, not an instruction; say so when one turned out wrong.
- **Disagree in the open.** If a rule, the brief or a review ask looks wrong, say so before working around it, with your reason and your alternative. Then either do it and say what you'd have done instead, or leave it undone and say why. Never comply silently with something you think is wrong, and never depart silently.
- **Decided stays decided.** What the charter has decided isn't re-argued unless something new has turned up; then name what's new. The owner decides.

## Report

The PR body follows `.github/pull_request_template.md` and stays under about 400 words; the diff carries the detail. Its **Behaviour** gives `jarvis render`'s diff between `main` and the head for the sample env (`ci/tests/sample.py`), and any change in what `validate`, `verify`, `restore` or `drill` print or accept: a refactor's is empty, and CHANGELOG names each change an env or operator can see. A PR that removes a test names it under **Deleted and set aside**, from `pytest --collect-only -q` on `main` and on the head. On a Renovate PR, Renovate owns the body, so an agent that pushes a fix puts the same sections in one PR comment, refreshed when it pushes again. Besides that comment and your answer to a review, post no PR comments. The hand-off is your final reply: give each PR's link and merge order, then two short parts:

- **For you:** what the owner must do, where, when and why, or "nothing beyond merging".
- **Next:** the one next step you recommend, written as the brief for the next session.
