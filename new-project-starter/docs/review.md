# Reviewing a pull request

For a session that didn't build the PR. Read [the charter](charter.md), then [AGENTS.md](../AGENTS.md), then the whole diff. Answer each question yes or no, with one line of evidence (file and line).

1. **Size.** Does it have unexplained growth in tests, docs or tooling? Any net growth there needs one sentence in the body tying it to something a user gets.
2. **Second home.** Does any fact now live in two places, kept equal by a check, a test, a regex or a hand-kept list? Does the old way still exist beside the new one?
3. **Upstream copy.** Does it re-implement or wrap what a dependency or tool already does, without a reason that holds in the PR? Name the code.
4. **Guessing.** Does it match by name, prefix or shape where it could read the real thing, or guess where it could refuse?
5. **Control.** Does it refuse something where going on would break nothing and could be undone?
6. **Text tests.** Does a new or changed test check wording, file names, config shape or CI layout instead of behavior?
7. **Vacuous tests.** Undo each fix or guard the PR adds, one at a time: does every test still pass? Name the breaks you seeded and what failed.
8. **Gate moved.** Does it change a required check, the CI job layout, a time limit, or what a check covers?
9. **Speculative.** Does it build for a user, feature or scale that doesn't exist yet and isn't planned in Next?
10. **Behavior.** Does a test's expected result, an output, a flag or an API change without the PR's Behavior section listing it?
11. **Deviation.** Does it depart from the charter? If so, does the body say what was given up?
12. **Deletion.** Could the same result come from deleting something? Name it.
13. **Leftovers.** Debug output, commented-out code, TODOs, personal or environment-specific values.

**Verdict.** APPROVE only when 2 to 10 and 13 are "no", and 1, 11 and 12 are answered. A "yes" on 8 is fine only in a PR titled `Gate: …`. Otherwise CHANGES, in two parts:

- **Changes, smallest first:** what must change before you approve, each with file and line and the fix you'd make.
- **Notes, not send-backs:** your opinions and alternatives, in the style of [AGENTS.md](../AGENTS.md)'s Have an opinion. They never hold up an APPROVE.

A re-review checks that each asked change is done, then reviews only the commits since.

Post the verdict as a review comment that starts with APPROVE or CHANGES. When PRs are opened under the owner's account, GitHub won't let that account approve its own PR, so the comment is the record:

```bash
gh api repos/{owner}/{repo}/pulls/<number>/reviews -f event=COMMENT -F body=@verdict.md
```
