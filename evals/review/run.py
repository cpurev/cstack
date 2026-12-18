#!/usr/bin/env python3
"""Planted-bug eval: does /cstack:review catch more than asking plainly, and at what cost?

Each case is a JSON file in cases/: a repo, a base commit, and a patch that makes a
realistic change with one bug planted in it. For every case the harness makes a throwaway
clone in a temp dir (your repo is never touched), puts the patch on a `feature` branch off
`main`, then runs each arm with `claude -p` in that clone, read-only:

  plain          "Review this branch's changes against main for bugs." (skills disabled)
  cstack         /cstack:review
  cstack-second  /cstack:review --second

A run catches the bug if its output cites the expected file at a line within the case's
window. Grading is deterministic; extra findings are counted but not scored.

Usage:
  python3 evals/review/run.py                      # all cases, all arms, 3 trials
  python3 evals/review/run.py --arms plain,cstack --trials 5 --jobs 4
  python3 evals/review/run.py --cases evals/review/cases/q-explain-analyze.json --dry-run

Case format (paths relative to the case file; "repo" may use ~):
  {"repo": "~/code/app", "base": "<sha>", "patch": "x.patch",
   "message": "commit message the reviewer sees (don't describe the bug)",
   "expect": {"file": "src/x.py", "line": 120, "window": 8}}

Real signal needs real cases: take merged PRs from your product repos and plant the kind of
bug that actually reached prod. Small or toy diffs saturate, and every arm catches them.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import glob
import json
import os
import re
import statistics
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
READ_ONLY = ("Read,Grep,Glob,Agent,Bash(git diff *),Bash(git log *),Bash(git status *),"
             "Bash(git merge-base *),Bash(git branch --show-current),Bash(grep *)")
ARMS = {
    "plain": ("Review this branch's changes against main for bugs. For each finding give path:line.",
              "Skill,Edit,Write,NotebookEdit"),
    "cstack": ("/cstack:review", "Edit,Write,NotebookEdit"),
    "cstack-second": ("/cstack:review --second", "Edit,Write,NotebookEdit"),
}
CITE = re.compile(r"([\w./-]+\.\w+):(\d+)(?:-(\d+))?")


def git(repo: str, *args: str) -> None:
    subprocess.run(["git", "-C", repo, *args], check=True, capture_output=True, text=True)


def prepare(case: dict, case_path: str, work: str) -> str:
    repo = os.path.join(work, "repo")
    src = os.path.expanduser(case["repo"])
    subprocess.run(["git", "clone", "--quiet", "--shared", src, repo], check=True, capture_output=True)
    git(repo, "remote", "remove", "origin")
    git(repo, "checkout", "-q", "-B", "main", case["base"])
    git(repo, "checkout", "-q", "-b", "feature")
    git(repo, "apply", os.path.join(os.path.dirname(case_path), case["patch"]))
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=eval", "-c", "user.email=eval@example.com", "commit", "-qm", case["message"])
    return repo


def caught(text: str, expect: dict) -> bool:
    want, line, window = expect["file"], expect["line"], expect.get("window", 8)
    for path, start, end in CITE.findall(text):
        if not (want.endswith(path) or path.endswith(want)):
            continue
        lo, hi = int(start), int(end or start)
        if lo - window <= line <= hi + window:
            return True
    return False


def run_arm(arm: str, repo: str, timeout: int) -> dict:
    prompt, disallowed = ARMS[arm]
    started = time.time()
    try:
        out = subprocess.run(
            ["claude", "-p", prompt, "--output-format", "json",
             "--allowedTools", READ_ONLY, "--disallowedTools", disallowed],
            cwd=repo, capture_output=True, text=True, timeout=timeout)
        data = json.loads(out.stdout or "{}")
    except (subprocess.TimeoutExpired, ValueError) as exc:
        data = {"result": "", "error": type(exc).__name__}
    return {"text": data.get("result") or "", "cost": data.get("total_cost_usd") or 0.0,
            "seconds": round(time.time() - started, 1), "error": data.get("error") or data.get("is_error")}


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--cases", nargs="*", default=sorted(glob.glob(os.path.join(HERE, "cases", "*.json"))))
    p.add_argument("--arms", default=",".join(ARMS))
    p.add_argument("--trials", type=int, default=3)
    p.add_argument("--jobs", type=int, default=3)
    p.add_argument("--timeout", type=int, default=900, help="seconds per run")
    p.add_argument("--dry-run", action="store_true", help="set up the clones and stop")
    args = p.parse_args()
    arms = args.arms.split(",")
    if unknown := set(arms) - set(ARMS):
        sys.exit(f"unknown arms: {sorted(unknown)}")

    work = tempfile.mkdtemp(prefix="cstack-review-eval-")
    jobs = []
    for path in args.cases:
        with open(path) as f:
            case = json.load(f)
        case_id = os.path.splitext(os.path.basename(path))[0]
        repo = prepare(case, path, os.path.join(work, case_id))
        print(f"prepared {case_id}: {repo}")
        jobs += [(case_id, case, arm, t, repo) for arm in arms for t in range(args.trials)]
    if args.dry_run:
        return

    os.makedirs(os.path.join(HERE, "results"), exist_ok=True)
    out_path = os.path.join(HERE, "results", time.strftime("%Y%m%d-%H%M%S") + ".jsonl")
    rows = []
    with concurrent.futures.ThreadPoolExecutor(args.jobs) as pool, open(out_path, "w") as out:
        futures = {pool.submit(run_arm, arm, repo, args.timeout): (cid, case, arm, t)
                   for cid, case, arm, t, repo in jobs}
        for fut in concurrent.futures.as_completed(futures):
            cid, case, arm, t = futures[fut]
            r = fut.result()
            row = {"case": cid, "arm": arm, "trial": t, "caught": caught(r["text"], case["expect"]),
                   "citations": len(set(CITE.findall(r["text"]))), **r}
            rows.append(row)
            out.write(json.dumps(row) + "\n")
            out.flush()
            print(f"{cid:28} {arm:14} t{t}  {'CAUGHT' if row['caught'] else 'missed'}  ${r['cost']:.2f}  {r['seconds']}s")

    print(f"\n{'arm':14} {'caught':>9} {'rate':>6} {'$/run':>7} {'s/run':>6} {'cites':>6}")
    for arm in arms:
        rs = [r for r in rows if r["arm"] == arm]
        if not rs:
            continue
        hit = sum(r["caught"] for r in rs)
        print(f"{arm:14} {hit:>4}/{len(rs):<4} {hit / len(rs):>6.0%} {statistics.mean(r['cost'] for r in rs):>7.2f} "
              f"{statistics.mean(r['seconds'] for r in rs):>6.0f} {statistics.mean(r['citations'] for r in rs):>6.1f}")
    print(f"\nraw results: {out_path}\nclones: {work}")


if __name__ == "__main__":
    main()
