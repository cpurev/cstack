# cstack

Lightweight, fast Claude Code skills. One model, no subagents (with three stated exceptions),
a few KB each, plus a guard hook that stops destructive shell commands.

## Why cstack

Skill packs like pstack and gstack fan a single task out to several subagents and models
(Fable, Opus, Sonnet, Haiku) that review in parallel and then verify each other. A PR review
becomes slow and expensive.

cstack bets the other way. The model is already smart enough; it doesn't need to be told
to "act like a senior engineer" or handed a checklist of off-by-ones and race conditions.
What it gets wrong is the **angle**: it looks where the error shows up instead of where it
starts, reviews the diff instead of what the diff forgot, answers from code when the data
is one query away. A few precise questions fix that for almost no tokens.

So every skill is:

- **Angle**: the two to four questions the model wouldn't ask on its own. This is the
  skill's actual value.
- **Budget**: one model, this session, no subagents, read only what's needed, one pass.
- **Steps and output**: only what isn't obvious, plus a fixed output shape so results are
  consistent run to run.

One exception: `implement`. Building a feature is mostly volume, and volume is where a
cheaper model earns its keep. So the session model (Opus or Fable) keeps the judgment, which
means the contract and the review, and it writes small changes itself. Sonnet workers (`agents/implementer.md`)
write the code. It's still one level deep, with no reviewer swarms.

Second exception: `ship`, the autonomous factory. It chains the other skills
(implement → prove → deslop → review loop → PR → fix-ci → merge) with nobody watching. An
author can't review their own work, so `ship` adds exactly one reviewer
(`agents/reviewer.md`): Opus in a fresh context, read-only, on a 3-round budget with a
findings ledger. Invoking `ship` is the git grant for its own task branches. It never
touches other branches, prod, or data without asking. The pipeline is adapted from
[tstack](https://github.com/t3dotgg/tstack)'s `full-send`. `ship` takes one task, or a
queue file (one `- [ ]` item per task) that it ticks off with PR links as it goes. `ship` and
`ship-ready` only run when you type them: casual "ship it" never starts an autonomous merge.

Third exception: `review --second`. gstack's published evals are the one place extra
reviewers clearly paid off: a second independent reviewer added +10 to +14 points of
planted-bug recall. So `review` can spawn the same fresh-context reviewer (and `codex`, if
installed) on request. It's opt-in because it roughly doubles the cost; on risky diffs the
review tells you to rerun with it.

| Skill | What it does |
|---|---|
| `/cstack:ship` | Autonomous: task or queue file → branch → build → prove → review loop → PR → babysit CI and bots → merge |
| `/cstack:ship-ready` | Same as `ship`, but stops with the PR ready for you to merge |
| `/cstack:implement` | Builds a feature: the session model designs and reviews; a Sonnet subagent writes the code (small changes it writes itself) |
| `/cstack:review` | Read-only branch review that looks at what the diff forgot: other callers, sibling paths, existing prod rows. `--second` adds an independent fresh-context reviewer |
| `/cstack:fix-it` | Fixes at the origin, not the symptom; proves correct / robust / upstream / not a band-aid; asks short concrete decisions when blocked |
| `/cstack:fix-ci` | Gets checks green: is it this branch, first error, test or code wrong, local vs CI difference |
| `/cstack:its-prod` | Read-only prod database investigation: try to disprove, watch the denominator, cite the queries. Read-only enforced by `scripts/q.py` |
| `/cstack:test-ui` | Drives a web UI in Lightpanda like an impatient user: wrong starts, empty submits, outcomes not absence of errors, unlabelled controls. Functional and semantic, not visual |
| `/cstack:deslop` | Removes slop the branch added: "would this file's author have written this line?" |
| `/cstack:not-ai` | Edits prose to say the specific thing in the author's voice, without inventing anything. Catches staged points, rhythm-by-rule, inflation, chat residue |

## Install (local)

In Claude Code:

```
/plugin marketplace add ~/code/cstack
/plugin install cstack@cstack
```

After editing a skill, run `/plugin marketplace update cstack` and reinstall to pick up changes.

## Adding a skill

Create `skills/<name>/SKILL.md`, ideally under 3 KB:

```markdown
---
name: <name>
description: What it does + when to use it (trigger phrases).
---

## Angle
The questions the model wouldn't ask by itself. Not a persona, not a generic checklist.

## Budget
One model, no subagents, what to read and what not to, when to stop.

## Steps / Output
Only the non-obvious steps, and a fixed output shape.
```

Test for each line: would the model do this anyway? If yes, delete it.

Bump `version` in `.claude-plugin/plugin.json` and `.claude-plugin/marketplace.json`.

## Guard hook

Installing the plugin turns on `hooks/guard.py`, a `PreToolUse` hook on every Bash call. It's
silent unless a command matches:

- **Denied:** recursive delete of `/`, `~`, a system folder or `~/.ssh`-style folder;
  force-push or remote delete of `main`, `master`, or the remote's default branch; `mkfs`;
  `dd` onto a device.
- **Asks first:** other recursive deletes (temp, scratch, and build dirs like
  `node_modules`/`dist` are exempt, including `cd`-into-scratch and `S=/tmp/x; rm -rf $S`),
  plain force-push, remote branch delete, `reset --hard`/`checkout --`/`restore` with
  uncommitted work, `clean -f`, `stash drop`, `branch -D`, history rewrites, SQL
  `DROP`/`TRUNCATE`/unscoped `DELETE` through a client, database resets, cloud and cluster
  deletes.

`--force-with-lease` to a non-default branch is allowed, so `ship` works unattended. Replayed
over 10,566 real Bash commands from past sessions, it flagged 6, all genuine. It's string
matching, not a sandbox. `CSTACK_GUARD=off` disables it. Tests:
`python3 -m unittest hooks/test_guard.py`. Idea from gstack's `/careful`; the code is new
and about 300 lines instead of 2,000.

## Evals

`evals/review/run.py` checks the README's core bet: does `/cstack:review` catch more than a
plain "review this branch" prompt, and does `--second` earn its cost? It runs each arm with
`claude -p` on throwaway clones carrying one planted bug, grades by file:line, and prints
catch rate, $/run and seconds/run. The seed case plants a bug in `its-prod`'s `q.py`; real
signal needs 15+ cases from your product repos (merged PRs plus the kind of bug that
reached prod). See the docstring for the case format. Each run costs real API money.

## its-prod setup

`its-prod` needs `asyncpg` in the Python env you run it from, and a short note in each
project's `CLAUDE.md` so the skill knows how to connect:

```markdown
## its-prod
- Prod DB URL env var: `MY_DATABASE_URL` (in `.env`; run `source .env` first)
- Needs the tunnel: `scripts/prod_db_tunnel.sh` running in another terminal
- No read replica: queries hit the primary
```

For a hard guarantee, point the env var at a Postgres role with only `SELECT` grants. The
script's read-only transaction already blocks writes; a read-only role is defense in depth.

## test-ui setup

`test-ui` drives [Lightpanda](https://lightpanda.io), a headless browser built for agents
(real JS and DOM, no rendering engine, starts in milliseconds). One-time setup:

```bash
# Lightpanda binary (Apple Silicon; see releases for x86_64 / Linux)
mkdir -p ~/.local/bin && curl -L -o ~/.local/bin/lightpanda \
  https://github.com/lightpanda-io/browser/releases/download/nightly/lightpanda-aarch64-macos \
  && chmod +x ~/.local/bin/lightpanda
# puppeteer-core for the runner (no Chrome download)
cd skills/test-ui/scripts && npm install
```

The runner spawns `lightpanda serve` per run and kills it after. `LIGHTPANDA_BIN` overrides
the binary path; `LIGHTPANDA_WS=ws://127.0.0.1:9222` connects to a server you started
yourself (useful with `--cookie` for authenticated sessions).

Lightpanda can't render, so `test-ui` covers flows, forms, text, semantics, and console or
network errors, not layout or screenshots. Web API coverage is still growing; if a client
side router or framework feature misbehaves, check https://perf.lightpanda.io/wpt before
blaming the app.

## Credits

`not-ai` is adapted from `not-ai` 3.0 by udaysharmadev, with patterns from blader/humanizer
and adewale/anti-slop-writing (all MIT). The guard and the eval idea come from
[gstack](https://github.com/garrytan/gstack); the rebase patch-id check, the comment-as-data
rule, and the failed-premise angle in `fix-it`/`fix-ci` from
[pstack](https://github.com/cursor/plugins/tree/main/pstack).
