import pathlib
import subprocess
import tempfile
import unittest


REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
HOOKS_DIR = REPO_ROOT / ".githooks"
HELPER = HOOKS_DIR / "check-safe-commit.sh"
PRE_COMMIT = HOOKS_DIR / "pre-commit"
PRE_PUSH = HOOKS_DIR / "pre-push"
GITHUB_TOKEN = "gh" "p_" "abcdefghijklmnopqrstuvwxyz1234567890"
PRIVATE_KEY_HEADER = "-----BEGIN PRIVATE" " KEY-----"
PRIVATE_KEY_FOOTER = "-----END PRIVATE" " KEY-----"


class GitHookHelperTests(unittest.TestCase):
    def run_helper(self, mode: str, payload: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(HELPER), mode],
            input=payload,
            text=True,
            capture_output=True,
            cwd=REPO_ROOT,
            check=False,
        )

    def test_helper_rejects_runtime_paths(self) -> None:
        result = self.run_helper("paths", "inbox/job-bridge/x.json\nagents/foo.json\nsession.9\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("blocked path", result.stderr.lower())

    def test_helper_rejects_local_env_and_logs(self) -> None:
        result = self.run_helper("paths", ".env\nnotes/debug.log\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("blocked path", result.stderr.lower())

    def test_helper_allows_normal_repo_files(self) -> None:
        result = self.run_helper("paths", "bridge.py\nbin/bus\ntests/test_bus_messaging.py\n")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_helper_rejects_added_secret_patterns(self) -> None:
        patch = f"""diff --git a/example b/example
+++ b/example
@@
+token = \"{GITHUB_TOKEN}\"
"""
        result = self.run_helper("patch", patch)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("secret-like content", result.stderr.lower())

    def test_helper_ignores_removed_secret_patterns(self) -> None:
        patch = f"""diff --git a/example b/example
--- a/example
+++ b/example
@@
-token = \"{GITHUB_TOKEN}\"
+token = \"public-placeholder\"
"""
        result = self.run_helper("patch", patch)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_helper_rejects_private_key_blocks(self) -> None:
        patch = f"""diff --git a/key.pem b/key.pem
+++ b/key.pem
@@
+{PRIVATE_KEY_HEADER}
+abc
+{PRIVATE_KEY_FOOTER}
"""
        result = self.run_helper("patch", patch)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("secret-like content", result.stderr.lower())

    def test_helper_ignores_diff_header_filenames(self) -> None:
        patch = f"""diff --git a/example b/example
+++ b/{GITHUB_TOKEN}
@@
+public = "ok"
"""
        result = self.run_helper("patch", patch)
        self.assertEqual(result.returncode, 0, result.stderr)


class GitHookEntrypointTests(unittest.TestCase):
    def test_pre_commit_hook_exists_and_uses_helper(self) -> None:
        script = PRE_COMMIT.read_text()
        self.assertIn("check-safe-commit.sh", script)
        self.assertIn("git diff --cached", script)

    def test_pre_push_hook_exists_and_uses_helper(self) -> None:
        script = PRE_PUSH.read_text()
        self.assertIn("check-safe-commit.sh", script)
        self.assertIn("while read -r local_ref", script)
        self.assertIn("git rev-list", script)


if __name__ == "__main__":
    unittest.main()
