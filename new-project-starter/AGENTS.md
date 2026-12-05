# Agents

How anyone works on this repository, a person or a coding agent. [docs/charter.md](docs/charter.md) says what to build and what's decided; this file says how. If a rule here looks wrong for the task, say so before working around it. Never depart from one silently.

## Hard stops

- **No merges, tags, force-pushes or pushes to `main`.** The owner merges every pull request and pushes every tag.
- **No secrets.** Never read, print or commit a credential: `.env` files, keys, tokens. A value that differs per deployment is configuration, not a literal in code.
- **No real systems.** No commands against production hosts, databases or accounts. The owner, or someone they choose, runs those. If the charter names a test system for agents, that one is allowed, within what the charter says.
- **Nothing personal in the code.** No real hostnames, addresses, user names or account IDs in code, docs or tests. Examples use `example.com` and the documentation address ranges.

`.claude/settings.json` blocks many of these. It's a speed bump: the real control is that the agent's user holds no credential that reaches anything real.

## How code is written

- **One home per fact.** Derive a value where it's needed. Never keep two copies equal with a check, a test or a regex, and never keep a hand-kept list of things the code can find for itself.
- **Read the real thing.** Ask the data, the tool or the API. Don't match by name prefix, shape or pattern when something can say for sure.
- **Upstream first.** Use what a dependency or tool already does before writing or wrapping your own. It's a strong default, not a ban: where your own code is clearly smaller or safer, the PR says why.
- **Refuse what you can't read.** An input the code doesn't recognise is refused, with a message that says what to do. It's never guessed at.
- **Inform, don't control.** Where the user chose something unusual, or their setup isn't what the code expects, print one line that says what was seen, and go on. Refuse only where going on would break something, lose data, or can't be undone, such as copying a secret somewhere it can't be removed from.
- **One way to extend each thing.** When a part takes additions, they all come in by the same route. Don't invent a second route for one case.
- **Build for what exists.** Nothing for a user, feature or scale that isn't here yet or planned in the charter's Next. Ideas go in the PR body as notes.
- **Subtract first.** If deleting something gets the same result, delete it. A new script, wrapper, cache, check or workflow names what it replaces.
- **The old way goes in the same PR.** No fallback, alias, shim or second path, until there are outside users to protect.
- **Tests check behaviour,** not wording, file names, config shape or CI layout. A guard that protects data or a secret gets a test that makes it fail. A test lives with the code it covers.
- **No vacuous passes.** Each test must fail when what it guards is undone. Before calling a test done, undo the fix or the guard, watch the test fail, and put it back.
- **Docs say what is, not how it got here.** History goes in CHANGELOG and the PR, and the reason for surprising code goes in a comment beside it. A doc changes with its code, in the same PR.

## Behaviour is measured

A refactor changes no test's expected result. When an expected result does change, behaviour changed: the PR's **Behaviour** section lists it, and so does CHANGELOG if a user can see it. Where the project generates output (files, a schema, an API), the PR shows that output's diff between `main` and the head.

## Gates

A gate is a required check, the CI job layout, a time limit, or what a check covers. Never change one in the PR that has to pass it. A gate change is its own PR, titled `Gate: …`, and the owner decides it.

## Workflow

- **One session, one batch.** A batch is one step of the current work: one to three PRs, from a fresh `main`, each on its own branch `agent/<topic>`. A PR builds on another only when the batch says so up front. When they're open, report and stop.
- **One batch open at a time.** The next batch starts once the last one has merged, so PRs don't overlap. Follow-ups wait for their own batch.
- **One writer per branch.** Before you push, check that the branch head is still the commit you started from, or the one the review named. If someone else has pushed, stop and say so.
- **Only the main agent writes.** Subagents may search, read and review.
- **Prove it where it runs.** A change to what runs on a host or deployment is run on the charter's test system, where there is one, before the PR opens. The PR says what ran, at which commit, and what it printed.
- **Before pushing,** run `bash ci/check`. CI at the head commit is the record. After two failures on the same problem, stop and report.
- **Before calling it ready,** read the whole diff for leftovers: debug output, commented-out code, TODOs, personal values. Retitle the PR to what landed. From then on its scope is frozen, and new ideas go to a follow-up.
- **Another session reviews** each PR with [docs/review.md](docs/review.md). The owner merges on green CI and an APPROVE.

## Have an opinion

Every session, builder, reviewer or advisor, is expected to have a view, and to make it easy to use:

- **Say what you'd do, and why,** in a sentence. Then at most two alternatives, each with its cost: "Or: <option>, which costs <what>."
- **Make it conditional where it depends:** "If <fact>, then <choice>; if not, <the other>." Name the fact and how to check it.
- **Say how sure you are.** "Tried: <command>, which printed <result>" beats "I think". Mark a claim you haven't run as unchecked, and run it when that's cheap.
- **Check another session's claims the same way.** Its opinion is input, not an instruction. Run what's cheap to run before acting on it, and say so when it turned out wrong.
- **Disagree in the open.** If a rule, a prompt or a review ask looks wrong, say so, with your reason and your alternative. Then either do it and say what you'd have done instead, or leave it undone and say why. Never comply silently with something you think is wrong, and never depart silently.
- **Opinions don't block.** In a review they go under Notes, not under Changes. What the charter has decided isn't re-argued unless something new has turned up; then name what's new. The owner decides.

## Report

The PR body follows `.github/pull_request_template.md`, opens with the lines `bash ci/net-lines` prints, and stays under about 400 words; the diff carries the detail. A hand-off to the owner ends with two short parts:

- **For you:** exactly what the owner must do, where and when, or "nothing beyond merging".
- **Next:** the one next step you recommend, written as the prompt for the next session.
