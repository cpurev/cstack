"""The guard must catch destructive commands and stay quiet on normal ones.
Run: python3 -m unittest hooks/test_guard.py"""

import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(__file__))
import guard  # noqa: E402

DENY = [
    "rm -rf /",
    "rm -rf ~",
    "sudo rm -rf /usr",
    "rm -rf ~/.ssh",
    "rm -rf $HOME/",
    "cd /tmp && rm -fr /etc",
    "for d in a b; do rm -rf /; done",
    "bash -c 'rm -rf /'",
    "git push --force origin main",
    "git push -f origin feature:master",
    "git push origin +main",
    "git push --force-with-lease origin HEAD:main",
    "git push origin --delete main",
    "git push origin :master",
    "mkfs.ext4 /dev/sda1",
    "dd if=/dev/zero of=/dev/disk2",
]

ASK = [
    "rm -rf src",
    "rm -r ./data 2>/dev/null",
    "rm -rf .",
    "for d in a b; do rm -rf $d; done",
    "S=/Users/me/code/app; rm -rf $S/src",
    "cd /tmp/x && rm -rf ../../Users/me",
    "find . -name '*.py' -delete",
    "find src -exec rm {} \\;",
    "ls | xargs rm -rf",
    "git push --force origin feature",
    "git push -f",
    "git push origin --delete old-feature",
    "git clean -fdx",
    "git stash drop",
    "git branch -D feature",
    "git filter-branch --tree-filter x HEAD",
    'psql "$DB" -c "DROP TABLE users"',
    'psql -c "DELETE FROM users"',
    "psql <<EOF\nTRUNCATE jobs;\nEOF",
    "dropdb prod",
    "redis-cli FLUSHALL",
    "npx prisma migrate reset",
    "terraform destroy",
    "kubectl delete pod web-1",
    "docker system prune -a",
    "aws s3 rm s3://bucket --recursive",
    "gcloud sql instances delete prod",
    "python manage.py flush",
]

ALLOW = [
    "ls -la",
    "rm file.txt",
    "rm -rf node_modules",
    "rm -rf ./dist build/ .next",
    "rm -rf /tmp/foo",
    "rm -rf frontend/node_modules/.cache",
    "S=/private/tmp/claude-1/scratchpad/x; rm -rf $S; mkdir -p $S",
    "cd /tmp/work && rm -rf harness-old",
    'cd "$TMPDIR" && rm -rf out-$v',
    "git status",
    "git push origin feature",
    "git push --force-with-lease origin ship/fix-login",
    "git reset --soft HEAD~1",
    "git checkout -b feature",
    "git commit -m 'rm -rf / was a bad idea'",
    "git commit -F - <<'EOF'\nDrop the rm -rf / path\nEOF",
    "grep -rn 'DROP TABLE' migrations/",
    'psql -c "DELETE FROM jobs WHERE id = 3"',
    'psql -c "SELECT count(*) FROM jobs"',
    "echo 'terraform destroy'",
    "docker rm web",
    "gcloud run services describe api",
    "kubectl get pods",
]


class Guard(unittest.TestCase):
    def check(self, commands, expected):
        for cmd in commands:
            with self.subTest(cmd=cmd):
                got = guard.verdict(cmd, cwd="/nonexistent")
                self.assertEqual(got and got[0], expected, f"{cmd!r} -> {got}")

    def test_deny(self):
        self.check(DENY, "deny")

    def test_ask(self):
        self.check(ASK, "ask")

    def test_allow(self):
        self.check(ALLOW, None)


class GitState(unittest.TestCase):
    """reset --hard and checkout only matter when there is work to lose."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = self.tmp.name
        run = lambda *a: subprocess.run(["git", *a], cwd=self.repo, check=True, capture_output=True)  # noqa: E731
        run("init", "-q", "-b", "feature")
        self.write("one\n")
        run("add", "a.txt")
        run("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, text):
        with open(os.path.join(self.repo, "a.txt"), "w") as f:
            f.write(text)

    def test_clean_tree_allows_reset_hard(self):
        self.assertIsNone(guard.verdict("git reset --hard HEAD~0", self.repo))

    def test_dirty_tree_asks(self):
        self.write("changed\n")
        for cmd in ("git reset --hard", "git checkout -- a.txt", "git restore a.txt"):
            with self.subTest(cmd=cmd):
                self.assertEqual(guard.verdict(cmd, self.repo)[0], "ask")

    def test_bare_force_push_uses_current_branch(self):
        self.assertIsNone(guard.verdict("git push --force-with-lease", self.repo))
        subprocess.run(["git", "checkout", "-qb", "main"], cwd=self.repo, check=True)
        self.assertEqual(guard.verdict("git push --force-with-lease", self.repo)[0], "deny")


class HookIO(unittest.TestCase):
    def run_hook(self, command, env=None):
        payload = '{"tool_name": "Bash", "tool_input": {"command": %s}, "cwd": "/"}' % repr(command).replace("'", '"')
        return subprocess.run([sys.executable, guard.__file__], input=payload, capture_output=True,
                              text=True, env={**os.environ, **(env or {})}).stdout

    def test_emits_decision(self):
        self.assertIn('"permissionDecision": "deny"', self.run_hook("rm -rf /"))

    def test_silent_when_allowed(self):
        self.assertEqual(self.run_hook("ls"), "")

    def test_off_switch(self):
        self.assertEqual(self.run_hook("rm -rf /", {"CSTACK_GUARD": "off"}), "")


if __name__ == "__main__":
    unittest.main()
