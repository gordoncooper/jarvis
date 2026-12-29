# Tests

This is the bar for every test a change adds or changes; a file's other tests meet it when they're next changed. Docstrings and comments are the exception: [agents/coding-agents.md](../../agents/coding-agents.md) brings every file a change touches up to its bar. [ci/README.md](../README.md) says how the suite runs.

## What a test checks

- **Behaviour,** not wording, file names, config shape, CI layout or docs, in the same pull request as the code it covers. A refusal or check in the product that protects data, a host or a secret gets a test that fails when it's undone; others need none.
- **No vacuous passes.** Undo what a new or changed test covers, watch it fail, put it back, and name that seeded break in the pull request. A check that something is absent, unread or unchanged sits beside a case where it is present, read or changed. Where no such case can exist, the test also checks that the words it searches for still appear in the product file, so a rename can't empty it.

## Stays, goes or is rewritten

A test **stays** if it would catch a bug an operator would hit, or holds a decision in place: a row of a `CONTRACT.md`, a Kyverno or schema rule, a CLI behaviour, a refusal before any change.

It **goes** if it checks only that a mock got what the code passed it, tests Flux, Helm, Kyverno, Ansible or another upstream tool doing its own job (one that proves jarvis passes it the right flag or file stays), tests a test helper, repeats another test, or keeps two copies of a fact equal ([one home per fact](../../agents/coding-agents.md#subtract-first)). One rerun that changes nothing proves idempotence: a third identical run goes, unless the second leaves state the third reads. A `--check` run after an apply proves something else, and stays unless another test holds that.

It is **rewritten** if it passes for the wrong reason, or has:

- a fixed sleep (a bounded poll on a real condition, with a deadline and a loud failure, is fine) or a broad `except`;
- a regex over human output where the tool prints JSON, or a hand-copied manifest where the product file can be read;
- a child process where the process boundary isn't what's tested; for a module's `__main__`, `runpy.run_path(module.__file__, run_name="__main__")`;
- several cases through the real entry point (validate, render, a playbook) for one path through it: keep one per path, and table the rest at the function that decides them.

## Every check survives a delete, merge or rewrite

- **List** every assertion each old test makes, negative ones included, with the input that drives it. Afterwards each of those failures is still caught, by the same check or a stronger one: a merged case asserts its whole output or structure in one assert, never just its last lines.
- **Seed a break** for each test deleted or merged, and each assertion dropped or reshaped: patch the product file it guarded, one break at a time, in scratch copies of `main` and the head. The patch fails the old test on `main` and the remaining test at the head; if the remaining test passes, the pull request names the lost check and why, for the reviewer to agree. That the check sat on a comment line or in a message's wording is not a reason on its own. Only a test that goes for a reason above may guard no real break, and the pull request says so.
- **A fix's proof stays** unless another test, named, catches the same failure. `git log -S '<test name>' --reverse -- ci/tests` finds the commit that added a test.
- **A filter before the assert** (skipping lines, dropping tasks tagged `always`) loses what it took out: check that part too, unless all it drops is calls nothing checks (a fake's reads, say).
- **A dropped parametrized case is a deletion:** name the refusal that makes it unreachable, or the case that covers it.
- **An expected value read from the product file under test follows any patch to that file.** Where a rule must hold whatever the file says, add a check that doesn't read it. Likewise, write out an expected message rather than build it with the product's own function.

## Style

- **Order:** setup, action, check.
- **Tables:** a case repeated with other inputs is one parametrized test with readable ids (`pytest.param(..., id="no-port")`). A case that feeds in a broken object breaks one field, so one rule can't hide another's failure.
- **Asserts:** the exact thing. A whole structure beats its pieces, an exact message beats a fragment, and a set beats a sorted list where order doesn't matter (a fake's log from two hosts).
- **Helpers:** use those in `support.py`, `sample.py`, `apiserver.py`, `ansible_role_proof.py` and `conftest.py` before writing one. A helper two test files need moves there; no test file imports another's private helper or copies its setup. No new helper module unless it removes more lines than it adds, and no base classes or fixture frameworks.
- **Format:** don't run `ruff format`; the repository uses no formatter.

## Traps

Each breaks something silently, or only on another machine.

- **`ci/select-tests` reads the tests' text:** a Renovate pull request runs the `test_*.py` files that name a changed file's path, or for a file under `core/` its folder, and every test when none does. So a path a test names, docstrings included, stays one whole string in that file, not built from pieces or held in a helper. Read an `infra/ansible` file through `ansible_role_proof.load_ansible`, never by its whole path: a change to any of them runs every test today, and naming one whole would narrow its pull requests to one test file.
- **`ci/checks/sample-instance` validates what `sample.py --validate` builds,** so changing what it builds changes what that check covers: [a gate](../../agents/coding-agents.md#gates).
- **`conftest.py`'s `ROLE_PROOFS`** lists exactly the test files that run `ansible-playbook`, in two halves of about equal time. A file left out slows `suite (checks)`.
- **The secret scan reads every commit on every branch.** Gitleaks' private-key rule runs from a `BEGIN … PRIVATE KEY` line to any later `KEY-----`, however far: keep one PEM literal per file and reuse it by name, and make age keys at run time.
- **Ansible's JSON output** (`playbook(..., json=True)`) has no banners and escapes its values, so check with `ran`, `plays`, `changed`, `failed_task` or `said`, and a multi-line leak in its escaped form too. It also hides a failed `no_log` task's `fail_msg`, which Ansible's default output, the one `jarvis node apply` prints, shows on its `[ERROR]` line: a leak check reads both.
- **System tools:** CI's git and openssl are newer than most machines', and mise pins neither, so their wording differs. Check the product's own text exactly, but take a system tool's words from the tool, run on the same input in the product's environment. A tool mise pins prints the same everywhere, so its whole output can stay checked.
