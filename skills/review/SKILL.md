---
name: review
description: Review the current branch's diff for real bugs, CLAUDE.md rule breaks, and missing tests. Read-only. Use for /review, "review my branch", "check this before I open a PR". Add --second (or "with a second reviewer") for an independent fresh-context reviewer on risky diffs.
disallowed-tools: Edit Write NotebookEdit
allowed-tools: Bash(git branch --show-current) Bash(git log *) Bash(git diff *) Bash(git status *) Bash(git merge-base *) Bash(grep *) Bash(command -v codex) Bash(codex exec -s read-only *)
---

# review

Read-only. Report findings, change nothing.

## Context

```!
git branch --show-current
git log --oneline -15
git status --short
```

## Angle

You'll spot bugs inside the diff without help. The ones you miss sit at its edges:

- **What should have changed but didn't?** Other callers of a changed function, the
  sibling code path (create vs update, sync vs async, v1 vs v2 route), the model change
  with no migration, the behavior change with no test.
- **Existing data.** A new assumption (non-null, new enum value, new uniqueness, changed
  default) is false for rows already in prod until proven otherwise.
- **Does it do what it set out to do?** Read the commit messages or PR title, then check
  the diff actually achieves that, not just that the code is clean.
- **Is it already handled?** Before reporting a missing check, look one level up. A finding
  that upstream validation already prevents is noise.

## Budget

One pass, this session, no subagents unless `--second` was asked for. Start from `git diff -U5`; `grep -rn` for callers
instead of reading files; read beyond a hunk only to confirm a specific finding. Over
~1,500 changed lines, do the risky files first (migrations, auth, billing, deletes) and say
what you skipped.

## Steps

1. Diff: `git diff -U5 $(git merge-base HEAD main)` plus uncommitted changes, or the PR,
   file, or commit the user named. The recent commits above say what the branch set out
   to do; ignore them if they come from a different repo than the one under review.
2. Read `CLAUDE.md` once; note the rules that touch the changed files.
3. Go hunk by hunk with the angle above. Confirm each finding by tracing its one code path.

## Second reviewer (only with `--second`)

A second, independent read catches what one pass misses; gstack measured +10 to +14 points
of planted-bug recall from adding one. It costs about 2x, so it's opt-in.

1. Before your own pass, write the diff to `<scratchpad>/review.patch` and spawn the
   `cstack:reviewer` agent in the background with: repo path, patch path, intent in one line
   (from the commits), "no check results, first round". If `command -v codex` succeeds, also
   run `codex exec -s read-only "<same brief>"` in parallel: a different model misses
   different things. Don't share your findings with either; independence is the point.
2. Do your own pass as usual.
3. Merge: verify each of their findings against the source the same way as yours; drop what
   doesn't hold, merge duplicates. Tag every kept finding with who found it: `[you]`,
   `[reviewer]`, `[codex]`, or `[both]`.

## Output

Most severe first:

- **`path/file.py:123`: one-line summary.** Concrete input or state, then the wrong result.
  Fix in one line.

No linter-level nits, no "consider maybe". End with one line: "ship it", "ship after
fixing N", or "needs rework". Without `--second`, if the diff touches auth, billing,
migrations, deletes, or concurrency, add: "Risky diff: rerun with --second."

Then stop. Don't fix or offer to start fixing; the user picks which findings to fix.
