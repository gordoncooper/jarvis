# Project name

One paragraph: what this is, who it's for, and what it does for them.

## Quickstart

The fewest commands that take a clean machine to a working result. CI runs these same commands, so they can't drift.

## Working on it

- [docs/charter.md](docs/charter.md): what this project is, what's decided, and where it stands.
- [AGENTS.md](AGENTS.md): how anyone, a person or an agent, changes the code.
- [docs/review.md](docs/review.md): how a pull request is reviewed.
- [docs/prompts.md](docs/prompts.md): the prompts that start each kind of session.
- [docs/releasing.md](docs/releasing.md): how a release is cut.

Before pushing, run `bash ci/check`. CI runs the same script.

## License

Name the license here, with its text in `LICENSE`.

---

## Starting a project from this folder

Delete this section once the steps are done.

This folder is a blank repository's first commit, or an existing one's next: the rules, checks and templates that keep a codebase clean. It holds no code and assumes no language. It is built for long-lived repositories meant to stay clean under multi-agent work, not throwaway prototypes.

1. **Copy it in,** dot files included: `cp -R new-project-starter/. <new-repo>/`.
2. **Fill in the blanks:**
   - this README: the name, the paragraph and the Quickstart;
   - `docs/charter.md`: What this is, and Done when;
   - `ci/check`: your stack's format, lint and test commands (it fails until you do);
   - `ci/net-lines`: your product and test paths (it fails until a product path exists);
   - `renovate.json`: your time zone;
   - a `LICENSE` file.
3. **Set the repository up on GitHub:**
   - a ruleset on `main`: changes only through pull requests, the `ci` check required, branches up to date before merging, no force-pushes or deletion;
   - one merge method (merge commits keep each PR's reviewed commits);
   - auto-merge off, since Renovate merges its own PRs;
   - private vulnerability reporting on (Security tab), and secret scanning with push protection where your plan has it;
   - the Renovate app installed on the repository.
4. **Start the sessions** in [docs/prompts.md](docs/prompts.md), Getting started: the advisor fills in the charter with you, then the first builder sets the stack. That first PR holds your stack's tools, pinned, in `ci/check` and the workflow, with one real test, and nothing else.

### Adding it to an existing project

The same folder works in a repository that already has code. The rules apply to what each PR touches from then on; the code isn't rewritten to match them.

1. **Copy it in without overwriting:** `cp -Rn new-project-starter/. <repo>/`. Where a file already exists (this README, `.gitignore`, a CI workflow), keep yours and add what the starter's version guards against, from the table below.
2. **Set the repository up** as in step 3 above. If `main` already has required checks, add `ci` beside them in its own `Gate: …` PR.
3. **Start with the advisor's existing-project prompt** in [docs/prompts.md](docs/prompts.md), Getting started. It fills in the charter from the code. Its first batch makes `ci/check` run your existing commands and pass on today's code, changing no behavior. Any check that can't pass yet is listed under Watch with its reason, not skipped silently.

Using a coding agent other than Claude Code? Add its deny list beside `.claude/settings.json`, saying the same things, and change both in one PR.

Keep the charter in one place: here in `docs/charter.md`, where each batch updates Where things stand in its own last PR, or as an external planning doc if you keep plans out of the repository (then point the links in AGENTS.md and `docs/review.md` at it). Not both.

### What each file guards against

| File | What it keeps from going wrong |
| --- | --- |
| `AGENTS.md`, `CLAUDE.md` | Each session inventing its own rules; an agent merging, tagging or touching a secret; agents that comply silently instead of saying what they'd do |
| `docs/charter.md` | Decisions re-argued in every session; work drifting from the goal; follow-ups lost |
| `docs/review.md` | The builder grading its own work; growth, guessing, needless refusals and second copies slipping in; tests that pass whatever the code does |
| `docs/prompts.md` | Each session started a little differently, so steps get skipped |
| `.github/pull_request_template.md`, `ci/net-lines` | Unexplained growth; behavior changing without anyone saying so |
| `ci/check`, `.github/workflows/ci.yml` | Checks that differ between a laptop and CI; a secret committed, even one deleted later |
| `renovate.json` | Pins going stale, or dependencies changing under you unpinned |
| `.claude/settings.json` | An agent merging, force-pushing or reading a credential by accident |
| `CHANGELOG.md`, `docs/releasing.md` | Releases nobody can upgrade to safely; tags that move |
| `.editorconfig`, `.gitattributes`, `.gitignore` | Whitespace and line-ending noise in diffs; secrets and local files committed |
| `SECURITY.md` | Vulnerabilities reported in public |
