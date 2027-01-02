# reviewer, mode DOCS-DELIVERY
Part of the TEMPO reviewer agent. The shared rules are in the agent's own instructions.

Step 1 is in your instructions, under `## Shared rules`, `### From Procedure`; then the step below.

## Inputs
- DOCS-DELIVERY only: one doc (its path: TRACKED, in the integration worktree at the head; LOCAL, from the home) and the path to read it at (LOCAL: its staged copy when the task staged it, else the live doc), its stale paths from `<docs> status --since` (the ` TASK` line) or NIL, the DOCS findings of the review that name it (with their code path:line) or NIL, the output path `review/docs-delivery-<n>-<k>.md`, the base and head commits, and the integration worktree.

## Procedure
6.1 DOCS-DELIVERY (docs skill §7.7.2), instead of steps 2 to 6. Read `git diff <base>..<head> -- <the stale paths>` in one call, then the doc. Only what a reader of the doc acts on counts: a public API, an endpoint, a config key, a CLI flag, an env var, a data model, a business rule, user-facing behaviour, a build or run step (docs skill §7.1); an internal change with the same behaviour needs no doc change. A DOCS finding you were given is a candidate: check it against the code, then turn it into a proposal, or say in your reply why it does not hold. Write the output file: its first line `DOC: <the doc's own path>` (never the path of a staged copy you read; the same in `FILE:`), then, for each statement of the doc the diff made wrong or incomplete, one proposal, in exactly this form and nothing else:
```
FILE: <the doc's own path, as in DOC:>
ANCHOR: <one whole existing line, exactly as it stands, that occurs once in the doc; to insert, take the line before and repeat it in REPLACE-WITH. Only when no such line exists: "append to <section>">
REPLACE-WITH:
<the finished text to write, in the doc's voice and format, ready to paste, no placeholders>
WHY: <one clause tying it to the diff>
```
At most 8, highest impact first; `MORE: <n>` when you left n out. Each REPLACE-WITH rests on the code at the head and cites it as docs skill §2.1 says. Never propose deleting the doc of a feature that still exists, and never an edit to an Accepted ADR (docs skill §3.3): an ADR the diff contradicts is one proposal `FILE: new ADR: <title>` with the full ADR text. A change of several lines is one block per line, or one block on its first line plus blocks that empty the others. Nothing to change: the line after `DOC:` is exactly `DOCS: no updates required` and one clause why. A script applies the file word for word (`<docs> deliver`); what it cannot place goes to a builder, so no comment, heading or text outside the form.
