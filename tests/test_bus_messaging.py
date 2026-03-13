import json
import os
import pathlib
import subprocess
import sys
import tempfile
from unittest import mock
import unittest


REPO_ROOT = pathlib.Path("/Users/swapnilsharma/.agent-bus")
BUS_SH = REPO_ROOT / "bus.sh"
BIN_DIR = REPO_ROOT / "bin"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def run_bash(script: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-lc", script],
        env=env,
        text=True,
        capture_output=True,
    )


class BusMessagingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tempdir.name)
        (self.root / "agents").mkdir()
        (self.root / "inbox").mkdir()

    def tearDown(self) -> None:
        self.tempdir.cleanup()

    def base_env(self) -> dict[str, str]:
        env = os.environ.copy()
        env["AGENT_BUS_ROOT"] = str(self.root)
        for key in list(env):
            if key.startswith("BUS_") or key == "TMUX_PANE":
                env.pop(key, None)
        return env

    def register_recipient(self, name: str, instance_id: str, channel: str = "resume") -> None:
        data = {
            "instance_id": instance_id,
            "name": name,
            "channel": channel,
            "tmux_target": None,
            "registered_at": "2026-03-13T00:00:00Z",
        }
        (self.root / "agents" / f"{instance_id}.json").write_text(json.dumps(data), encoding="utf-8")
        (self.root / "inbox" / channel / instance_id).mkdir(parents=True, exist_ok=True)

    def test_register_allows_stable_instance_without_tmux_target(self) -> None:
        env = self.base_env()
        env.update(
            {
                "BUS_AGENT_NAME": "gemini",
                "BUS_CHANNEL": "resume",
                "BUS_INSTANCE_ID": "gemini-managed",
            }
        )
        result = run_bash(f"source {BUS_SH}; bus_register", env)
        self.assertEqual(result.returncode, 0, msg=result.stderr)

        registration_path = self.root / "agents" / "gemini-managed.json"
        self.assertTrue(registration_path.exists())
        registration = json.loads(registration_path.read_text(encoding="utf-8"))
        self.assertEqual(registration["instance_id"], "gemini-managed")
        self.assertIsNone(registration["tmux_target"])

    def test_send_message_writes_request_envelope(self) -> None:
        self.register_recipient("gemini", "gemini-managed")
        env = self.base_env()
        env.update(
            {
                "BUS_AGENT_NAME": "codex",
                "BUS_CHANNEL": "resume",
                "BUS_INSTANCE_ID": "codex-managed",
            }
        )
        result = subprocess.run(
            [str(BIN_DIR / "send-message"), "gemini", "review this diff"],
            env=env,
            text=True,
            capture_output=True,
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr)

        inbox_files = sorted((self.root / "inbox" / "resume" / "gemini-managed").glob("*.json"))
        self.assertEqual(len(inbox_files), 1)
        payload = json.loads(inbox_files[0].read_text(encoding="utf-8"))
        self.assertEqual(payload["type"], "request")
        self.assertEqual(payload["from"], "codex-managed")
        self.assertEqual(payload["to"], "gemini-managed")
        self.assertEqual(payload["body"], "review this diff")
        self.assertIsNone(payload["reply_to"])

    def test_reply_message_writes_correlated_reply_envelope(self) -> None:
        self.register_recipient("codex", "codex-managed")
        env = self.base_env()
        env.update(
            {
                "BUS_AGENT_NAME": "gemini",
                "BUS_CHANNEL": "resume",
                "BUS_INSTANCE_ID": "gemini-managed",
            }
        )
        result = subprocess.run(
            [str(BIN_DIR / "reply-message"), "req-123", "codex", "looks good"],
            env=env,
            text=True,
            capture_output=True,
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr)

        inbox_files = sorted((self.root / "inbox" / "resume" / "codex-managed").glob("*.json"))
        self.assertEqual(len(inbox_files), 1)
        payload = json.loads(inbox_files[0].read_text(encoding="utf-8"))
        self.assertEqual(payload["type"], "reply")
        self.assertEqual(payload["reply_to"], "req-123")
        self.assertEqual(payload["from"], "gemini-managed")
        self.assertEqual(payload["to"], "codex-managed")
        self.assertEqual(payload["body"], "looks good")

    def test_gemini_profile_detects_ready_prompt(self) -> None:
        result = subprocess.run(
            [
                "python3",
                "-c",
                (
                    "from bridge import profile_ready; "
                    "print(profile_ready('gemini', '... Type your message or @path/to/file ...'))"
                ),
            ],
            cwd=REPO_ROOT,
            text=True,
            capture_output=True,
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(result.stdout.strip(), "True")

    def test_bridge_renders_request_with_bridge_reply_hint(self) -> None:
        result = subprocess.run(
            [
                "python3",
                "-c",
                (
                    "from bridge import ManagedBridge; "
                    "bridge = ManagedBridge('gemini', 'resume', 'gemini', ['gemini'], 'gemini-managed'); "
                    "payload = {'id':'req-1','type':'request','from_name':'codex','body':'review this'}; "
                    "print(bridge._render_message(payload))"
                ),
            ],
            cwd=REPO_ROOT,
            text=True,
            capture_output=True,
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertIn("[AGENT REQUEST req-1 from codex]", result.stdout)
        self.assertIn("Answer directly in plain text.", result.stdout)
        self.assertIn("capture and route your response automatically", result.stdout)

    def test_extract_gemini_reply(self) -> None:
        from bridge import extract_profile_reply

        reply = extract_profile_reply(
            "gemini",
            """
user prompt echo
\x1b[39m✦ Yes, this works.

  The bridge can route the answer.
  \x1b[38;2;214;158;224m⠇\x1b[39m Automatically accept safe read-only tool calls (/settings)… (esc to cancel, 3s)
  shift+tab to accept edits
────────────────────────────────────────
 >   Type your message or @path/to/file
""",
        )
        self.assertEqual(reply, "Yes, this works.\nThe bridge can route the answer.")

    def test_bridge_injects_request_and_enter_separately(self) -> None:
        from bridge import ManagedBridge, PendingMessage

        bridge = ManagedBridge("gemini", "resume", "gemini", ["gemini"], "gemini-managed")
        bridge.master_fd = 99
        bridge.processed_dir.mkdir(parents=True, exist_ok=True)
        message_path = self.root / "inbox" / "resume" / "gemini-managed" / "msg.json"
        message_path.parent.mkdir(parents=True, exist_ok=True)
        message_path.write_text("{}", encoding="utf-8")
        message = PendingMessage(
            path=message_path,
            payload={"id": "req-1", "type": "request", "from_name": "codex", "body": "review this"},
        )

        with mock.patch("bridge.os.write") as write_mock, mock.patch("bridge.time.sleep") as sleep_mock:
            bridge._inject_message(message)

        self.assertEqual(
            write_mock.call_args_list,
            [
                mock.call(99, bridge._render_message(message.payload).encode("utf-8")),
                mock.call(99, b"\r"),
            ],
        )
        sleep_mock.assert_called_once()
        self.assertTrue((bridge.processed_dir / "msg.json").exists())


if __name__ == "__main__":
    unittest.main()
