#!/usr/bin/env python3
"""PreToolUse hook: ask before destructive shell commands, deny the unrecoverable ones.

Runs on every Bash call while cstack is installed. Silent (allow) unless a command matches:
  deny  recursive delete of /, ~, or a system folder; force-push or delete of main, master,
        or the remote's default branch; mkfs; dd onto a device
  ask   other recursive deletes (scratch and build dirs exempt), plain force-push, remote
        branch delete, reset --hard / checkout -- / restore / clean -f with work to lose,
        stash drop, branch -D, history rewrites, SQL DROP / TRUNCATE / unscoped DELETE
        through a client, database resets, cloud and cluster deletes

`--force-with-lease` to a non-default branch is allowed: it's how /cstack:ship updates its
task branches. Best-effort string matching, not a sandbox: a command built at runtime gets
through. CSTACK_GUARD=off disables it.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys

SEPARATORS = {"&&", "||", ";", "|", "&", "(", ")"}
PREFIXES = {"sudo", "env", "nohup", "time", "command", "exec", "nice", "doas", "npx", "bunx", "uv",
            "do", "then", "else", "if", "while", "until", "!", "{"}
SHELLS = {"bash", "sh", "zsh", "dash"}
SQL_CLIENTS = {"psql", "mysql", "mariadb", "sqlite3", "duckdb", "cockroach", "clickhouse-client"}
PROTECTED_BRANCHES = {"main", "master"}

CATASTROPHIC = {"/", "/*", "~", "~/", "~/*", "$HOME", "${HOME}", "$HOME/", "${HOME}/"}
SYSTEM_DIRS = {"/bin", "/boot", "/etc", "/lib", "/opt", "/sbin", "/usr", "/var", "/home",
               "/Users", "/System", "/Library", "/Applications", "/private"}
PERSONAL_DIRS = {".ssh", ".gnupg", ".aws", ".config", ".kube", "Documents", "Desktop", "code"}
SCRATCH_ROOTS = ("/tmp/", "/private/tmp/", "/var/folders/", "/private/var/folders/",
                 "/var/tmp/", "$TMPDIR", "${TMPDIR}")
SCRATCH_DIRS = {"node_modules", "dist", "build", "out", ".next", ".nuxt", ".turbo", ".venv",
                "venv", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".cache",
                "coverage", "target", ".parcel-cache", ".svelte-kit"}

SQL_DANGER = [
    (re.compile(r"\bdrop\s+(table|database|schema)\b", re.I), "SQL DROP"),
    (re.compile(r"\btruncate\b", re.I), "SQL TRUNCATE"),
    (re.compile(r"\bdelete\s+from\s+[\w.\"]+\s*(;|$|['\"])", re.I | re.M), "DELETE with no WHERE"),
    (re.compile(r"\balter\s+table\b[^;]*\bdrop\s+column\b", re.I), "SQL DROP COLUMN"),
]
HEREDOC = re.compile(r"<<-?\s*['\"]?(\w+)['\"]?[^\n]*\n.*?\n\s*\1\b", re.S)


def verdict(command: str, cwd: str | None = None) -> tuple[str, str] | None:
    """Return ("deny"|"ask", reason) for a dangerous command, or None to allow."""
    found: list[tuple[str, str]] = []
    shell_vars: dict[str, str] = {}
    in_scratch = False  # after `cd` into a scratch dir, relative paths are scratch too
    segments = []
    for raw in split_segments(HEREDOC.sub(" ", command)):
        for word in raw:
            if not re.fullmatch(r"\w+=.*", word):
                break
            name, value = word.split("=", 1)
            shell_vars[name] = expand(value, shell_vars)
        seg = [expand(a, shell_vars) for a in strip_prefixes(raw)]
        segments.append(seg)
        if seg[:1] == ["cd"]:
            in_scratch = len(seg) > 1 and is_scratch(seg[1].rstrip("/") + "/")
        found += check_rm(seg[1:], in_scratch) if seg[:1] == ["rm"] else check_segment(seg, cwd)
    if any(os.path.basename(s[0]) in SQL_CLIENTS for s in segments if s):
        found += [("ask", label) for rx, label in SQL_DANGER if rx.search(command)]
    for level in ("deny", "ask"):
        reasons = [r for lv, r in found if lv == level]
        if reasons:
            return level, "; ".join(dict.fromkeys(reasons))
    return None


def split_segments(command: str) -> list[list[str]]:
    lexer = shlex.shlex(command.replace("\n", " ; "), posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError:
        tokens = command.split()
    segments, current, skip = [], [], False
    for tok in tokens:
        if skip:
            skip = False
        elif set(tok) <= set("<>&|") and set(tok) & set("<>"):  # redirect: drop fd and target
            if current and current[-1].isdigit():
                current.pop()
            skip = True
        elif tok in SEPARATORS or set(tok) <= set("&|;()"):
            segments.append(current)
            current = []
        else:
            current.append(tok)
    segments.append(current)
    return [s for s in segments if s]


def expand(word: str, shell_vars: dict[str, str]) -> str:
    """Substitute a leading $NAME or ${NAME} set earlier in the same command."""
    m = re.match(r"\$(\w+)|\$\{(\w+)\}", word)
    name = m and (m.group(1) or m.group(2))
    return shell_vars[name] + word[m.end():] if name in shell_vars else word


def strip_prefixes(argv: list[str]) -> list[str]:
    while argv:
        head = os.path.basename(argv[0])
        if re.fullmatch(r"\w+=.*", argv[0]):
            argv = argv[1:]
        elif head in PREFIXES:
            argv = argv[1:]
            while argv and argv[0].startswith("-"):
                argv = argv[1:]
        elif head == "xargs":
            argv = argv[1:]
            while argv and argv[0].startswith("-"):
                argv = argv[2:] if argv[0] in ("-I", "-n", "-P", "-L", "-d", "-E") else argv[1:]
        else:
            break
    return argv


def check_segment(argv: list[str], cwd: str | None) -> list[tuple[str, str]]:
    if not argv:
        return []
    cmd, args = os.path.basename(argv[0]), argv[1:]
    if cmd in SHELLS and "-c" in args and args.index("-c") + 1 < len(args):
        inner = verdict(args[args.index("-c") + 1], cwd)
        return [inner] if inner else []
    if cmd == "rm":
        return check_rm(args, False)
    if cmd == "git":
        return check_git(args, cwd)
    if cmd == "find" and ("-delete" in args or any(
            a in ("-exec", "-execdir") and i + 1 < len(args) and os.path.basename(args[i + 1]) == "rm"
            for i, a in enumerate(args))):
        roots = [a for a in args if not a.startswith(("-", "(", "!"))][:1] or ["."]
        return [] if all(is_scratch(r) for r in roots) else [("ask", "find -delete outside scratch")]
    if cmd.startswith("mkfs") or (cmd == "dd" and any(a.startswith("of=/dev/") for a in args)):
        return [("deny", "disk wipe")]
    if cmd == "shred" or (cmd == "rsync" and any(a.startswith("--delete") for a in args)):
        return [("ask", f"{cmd} deletes files")]
    return check_tools(cmd, args)


def check_rm(args: list[str], in_scratch: bool) -> list[tuple[str, str]]:
    flags = [a for a in args if a.startswith("-") and a != "--"]
    recursive = any(re.fullmatch(r"-[a-zA-Z]*[rR][a-zA-Z]*", f) or f == "--recursive" for f in flags)
    if not recursive:
        return []
    targets = [a for a in args if not a.startswith("-")] or ["."]
    for t in targets:
        norm = t.rstrip("/") or "/"
        home_rel = re.sub(r"^(~|\$HOME|\$\{HOME\})/", "", t).rstrip("/")
        if t in CATASTROPHIC or norm in SYSTEM_DIRS or norm == os.path.expanduser("~") \
                or (home_rel != t and home_rel in PERSONAL_DIRS):
            return [("deny", f"rm -r {t}")]
    risky = [t for t in targets if not is_scratch(t) and not (
        in_scratch and not t.startswith(("/", "~", "$")) and ".." not in t.split("/"))]
    return [("ask", "rm -r " + " ".join(risky))] if risky else []


def is_scratch(path: str) -> bool:
    if ".." in path.split("/"):
        return False
    tmp = os.environ.get("TMPDIR")
    if path.startswith(SCRATCH_ROOTS) or (tmp and path.startswith(tmp.rstrip("/") + "/")):
        return True
    return bool(SCRATCH_DIRS & set(path.strip("/").split("/")))


def check_git(args: list[str], cwd: str | None) -> list[tuple[str, str]]:
    while args and args[0].startswith("-"):
        if args[0] in ("-C", "-c", "--git-dir", "--work-tree") and len(args) > 1:
            if args[0] == "-C":
                cwd = os.path.join(cwd or ".", args[1])
            args = args[2:]
        else:
            args = args[1:]
    if not args:
        return []
    sub, rest = args[0], args[1:]
    flags = {a.split("=")[0] for a in rest if a.startswith("-")}
    positional = [a for a in rest if not a.startswith("-")]

    if sub == "push":
        return check_push(rest, flags, positional, cwd)
    if sub == "reset" and "--hard" in flags and is_dirty(cwd):
        return [("ask", "git reset --hard discards uncommitted work")]
    if sub == "clean" and not flags & {"-n", "--dry-run"} and any(
            re.fullmatch(r"-[a-zA-Z]*f[a-zA-Z]*", f) or f == "--force" for f in flags):
        return [("ask", "git clean -f deletes untracked files")]
    if sub == "checkout" and ("--" in rest or "." in positional or flags & {"-f", "--force"}) \
            and is_dirty(cwd):
        return [("ask", "git checkout overwrites uncommitted work")]
    if sub == "restore" and not flags & {"--staged", "-S"} and is_dirty(cwd):
        return [("ask", "git restore discards uncommitted work")]
    if sub == "stash" and positional[:1] in (["drop"], ["clear"]):
        return [("ask", f"git stash {positional[0]}")]
    if sub == "branch" and ("-D" in flags or {"-d", "--delete"} & flags and {"-f", "--force"} & flags):
        return [("ask", "git branch -D deletes unmerged work")]
    if sub in ("filter-branch", "filter-repo") or (sub == "reflog" and positional[:1] == ["expire"]):
        return [("ask", f"git {sub} rewrites history")]
    if sub == "worktree" and positional[:1] == ["remove"] and flags & {"-f", "--force"}:
        return [("ask", "git worktree remove --force")]
    return []


def check_push(rest: list[str], flags: set[str], positional: list[str], cwd: str | None):
    lease = bool(flags & {"--force-with-lease", "--force-if-includes"})
    force = bool(flags & {"-f", "--force"}) or any(re.fullmatch(r"-[a-zA-Z]*f[a-zA-Z]*", a) for a in rest)
    delete = bool(flags & {"-d", "--delete"})
    refspecs = positional[1:]
    force = force or any(r.startswith("+") for r in refspecs)
    deletes = [r[1:] for r in refspecs if r.startswith(":")]
    if delete:
        deletes += refspecs
    if not (force or lease or deletes):
        return []
    dests = [r.lstrip("+").split(":")[-1] for r in refspecs if not r.startswith(":")] or ["HEAD"]
    dests = [current_branch(cwd) if d == "HEAD" else d.removeprefix("refs/heads/") for d in dests]
    protected = PROTECTED_BRANCHES | {default_branch(cwd)}
    if deletes:
        hit = [d for d in deletes if d.removeprefix("refs/heads/") in protected]
        return [("deny", f"deleting {hit[0]} on the remote")] if hit else [("ask", "deleting a remote branch")]
    if hit := [d for d in dests if d in protected]:
        return [("deny", f"force-push to {hit[0]}")]
    if None in dests:
        return [("ask", "force-push to an unknown branch")]
    return [] if lease and not force else [("ask", "plain force-push; --force-with-lease is safer")]


def git_out(cwd: str | None, *args: str) -> str | None:
    try:
        out = subprocess.run(["git", *args], cwd=cwd or None, capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def current_branch(cwd: str | None) -> str | None:
    return git_out(cwd, "branch", "--show-current") or None


def default_branch(cwd: str | None) -> str:
    ref = git_out(cwd, "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD") or ""
    return ref.removeprefix("refs/remotes/origin/") or "main"


def is_dirty(cwd: str | None) -> bool:
    status = git_out(cwd, "status", "--porcelain", "--untracked-files=no")
    return status is None or status != ""


def check_tools(cmd: str, args: list[str]) -> list[tuple[str, str]]:
    joined = " ".join(args)
    rules = {
        "dropdb": True,
        "redis-cli": re.search(r"\bflush(all|db)\b", joined, re.I),
        "prisma": "migrate reset" in joined or "db push --force-reset" in joined,
        "supabase": "db reset" in joined,
        "terraform": args[:1] == ["destroy"] or "-destroy" in args,
        "tofu": args[:1] == ["destroy"] or "-destroy" in args,
        "pulumi": args[:1] == ["destroy"],
        "kubectl": args[:1] == ["delete"],
        "helm": args[:1] in (["uninstall"], ["delete"]),
        "docker": args[:2] in (["system", "prune"], ["volume", "rm"], ["volume", "prune"])
        or (args[:1] == ["rm"] and ("-f" in args or "--force" in args)),
        "aws": (args[:2] == ["s3", "rm"] and "--recursive" in args) or args[:2] == ["s3", "rb"]
        or any(a.startswith(("delete-", "terminate-")) for a in args[1:2]),
        "gcloud": "delete" in args and "--dry-run" not in args,
        "gsutil": args[:1] == ["rb"] or (args[:1] == ["rm"] and "-r" in args),
        "az": "delete" in args,
        "fly": "destroy" in args, "flyctl": "destroy" in args,
        "heroku": args[:1] in (["apps:destroy"], ["pg:reset"]),
        "gh": args[:2] == ["repo", "delete"],
    }
    if rules.get(cmd):
        return [("ask", f"{cmd} {' '.join(args[:2])} deletes data or infrastructure")]
    if cmd in ("python", "python3") and "manage.py" in args and "flush" in args:
        return [("ask", "manage.py flush empties the database")]
    if cmd in ("rails", "rake", "bin/rails") and re.search(r"\bdb:(drop|reset|purge)\b", joined):
        return [("ask", "rails db:drop/reset")]
    return []


def main() -> None:
    if os.environ.get("CSTACK_GUARD", "").lower() in ("off", "0", "false"):
        return
    try:
        event = json.load(sys.stdin)
    except ValueError:
        return
    command = (event.get("tool_input") or {}).get("command")
    if not isinstance(command, str):
        return
    result = verdict(command, event.get("cwd"))
    if result:
        decision, reason = result
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": decision,
            "permissionDecisionReason": f"cstack guard: {reason}",
        }}))


if __name__ == "__main__":
    main()
