# Reviewing a pull request

For a session that did not build the PR. Read the brief or charter you were given, then [coding-agents.md](coding-agents.md), then the whole diff. Answer each question yes or no, with one line of evidence (file and line).

1. **Size.** Does it add more lines than it removes in tests, docs, tooling or Python? If yes, does the body tie the growth to something a user gets?
2. **Second home.** Does any fact now live in two places, kept equal by a check, a test or a regex?
3. **Upstream copy.** Does it re-implement or wrap what git or one of the tools under "Upstream first" in coding-agents.md already does, without a reason in the body that holds? Name the code.
4. **Control.** Does it refuse, or check the user's git state, where "Inform, don't control" in coding-agents.md says to warn and go on? Does it take a choice from the operator that the cluster doesn't need, or rely on how their DNS or network is set up, beyond what the docs say must be true? Does it limit a hosted app's own settings where the harm wouldn't reach core, another app or core's structure?
5. **Tests' bar.** Does a new or changed test fall short of [ci/tests/README.md](../ci/tests/README.md)? Name the rule.
6. **Vacuous tests.** For each new or changed test, undo what it covers: does it still pass? Name the breaks you seeded and what failed. CI has run the whole suite at the head: when it is green there, run the tests the PR touches and your seeded breaks, not the whole suite again.
7. **Gate moved.** Does it change a required check, the CI job layout, a time limit, a phase gate, or what a check covers?
8. **Speculative.** Does it build for a consumer, adopter or feature that does not exist yet and isn't planned? Does it add a surface (an env key, flag, command, app-file field, grant or contract Offer) without naming who needs it now?
9. **Deviation.** Does it depart from the brief or charter? If so, does the body say what was given up?
10. **Deletion.** Could the same result come from deleting something? In the files it opens, is anything left that nothing needs? Name it.
11. **Operator steps.** After this PR, does a new env, a node, or a Renovate merge take more steps than before?
12. **Leftovers.** Plan or rule codes, env-specific literals, dead code, commented-out experiments, and docstrings or comments the PR adds or changes that restate the code or a contract. Judge comments and docs in every file the PR touches, not only its own lines. An env, person, agent or private repo named in the diff, a commit message, the title, the body or a comment, or a test env's results outside its instance repo. A line of `docs/concepts.md` the change makes false, unless a docs PR in its batch fixes it.

**Verdict.** APPROVE only when 2 to 8 are "no" and 1 and 9 are answered. A "yes" on 7 is fine only in a PR titled `Gate: …`. Otherwise CHANGES, in two parts:

- **Changes, smallest first:** what must change before you approve, each with file and line and the fix you'd make.
- **Notes, not send-backs:** your opinions and alternatives ([coding-agents.md](coding-agents.md), Have an opinion). They never hold up an APPROVE.

An ask only about the PR's description, its wording or its numbers goes under Notes, and the PR is approved: it's fixed without a re-check. In docs, comments and docstrings, an ask about wording, style or polish is a Note; a line that's false, or that would lead a reader or a tool to a wrong result, is a Change. Anything else that changes a file in the repository is a Change.

**A PR with an earlier review:** check that each change it asked for is done, then review only the commits since. A PR whose only commits since an APPROVE are clean **Update branch** merges of `main` (committer GitHub, no conflict resolved) needs no new review.

The PRs are opened under the owner's account, and GitHub does not let an account approve its own PR, so post the verdict as a review comment. Write it to a file, starting with APPROVE or CHANGES, then post it through the REST API, which works where `gh pr review` (GraphQL) is blocked:

```bash
gh api repos/{owner}/{repo}/pulls/<number>/reviews -f event=COMMENT -F body=@verdict.md
```
