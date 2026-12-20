# CONTRACT: [name]

One or two sentences: what the component is, and where its runbooks live if it has any.

## Offers

| What | Detail |
| --- | --- |
| A name a caller may rely on | What it is, in the fewest words that let a caller use it |

## Expects

| What | From |
| --- | --- |
| What it needs from elsewhere; from the operator, what must be true, not how to make it so | Who provides it |

## Health

| Check | Pass |
| --- | --- |
| A probe, or a `jarvis verify` / `--smoke` line, named as it prints | What passing looks like |

## Limits

Optional: what it deliberately does not do.

## Turn it on

A [feature](../core/feature/CONTRACT.md)'s, where that takes more than the switch.

## Turn it off

A feature's: what stays on the cluster once it is off, and why.

A contract changes with its component. Offers list what something outside the component relies on, not how it's built: the manifests say that, and what a reader should know about it is a Limit. Each fact has one home, which a contract links to rather than repeats. Rationale goes in a code comment or the PR, history in CHANGELOG, runbooks in `docs/` (a feature's own, to turn it on, off or restore from it, in its contract), and rules in the tests that check them.
