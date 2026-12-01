---
name: ship-ready
description: Same autonomous pipeline as ship, but stops with each PR ready for the user to merge. Never merges. Use for /ship-ready, "ship but don't merge", "full stop", "get it to ready".
---

# ship-ready

Run the `cstack:ship` skill: its Grant, Input, Steps, Proof, review loop, babysitting, and
Asking rules all apply. These overrides take precedence.

## No merging

Never merge, enable auto-merge, enter a merge queue, push to the default branch, or ask a
subagent to do any of those. If the PR already has auto-merge on or sits in a merge queue,
turn it off before work starts and check again before each push. If you can't prevent an
automatic merge, ask before going further.

## Stop at the gate

Replace ship's Merge step with a handoff. Use its merge gate as the readiness check: fetch,
then read the live PR's head, checks, reviews, and mergeability.

- **Ready:** gate passes. Leave the PR open.
- **Needs approval:** only a required human approval remains.
- **Blocked:** what prevents readiness, what you tried, what's needed.

## Output

Per task: PR link, final head sha, verdict (Ready / Needs approval / Blocked), proof,
review rounds and verdict, decisions made alone, follow-ups. State that the PR is open and
unmerged.
