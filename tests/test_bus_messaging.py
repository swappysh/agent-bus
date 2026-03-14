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

    def run_bridge_python(self, code: str) -> subprocess.CompletedProcess[str]:
        """Run Python code importing bridge module."""
        return subprocess.run(
            ["python3", "-c", f"from bridge import *; {code}"],
            cwd=REPO_ROOT,
            text=True,
            capture_output=True,
        )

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

    def test_register_accepts_explicit_cli_identity_flags(self) -> None:
        env = self.base_env()
        result = subprocess.run(
            [
                str(BIN_DIR / "bus"),
                "register",
                "--bus-root",
                str(self.root),
                "--agent",
                "gemini",
                "--channel",
                "resume",
                "--instance-id",
                "gemini-managed",
            ],
            env=env,
            text=True,
            capture_output=True,
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr)

        registration_path = self.root / "agents" / "gemini-managed.json"
        self.assertTrue(registration_path.exists())
        registration = json.loads(registration_path.read_text(encoding="utf-8"))
        self.assertEqual(registration["name"], "gemini")
        self.assertEqual(registration["channel"], "resume")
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

    def test_send_message_accepts_explicit_cli_identity_flags(self) -> None:
        self.register_recipient("gemini", "gemini-managed")
        env = self.base_env()
        result = subprocess.run(
            [
                str(BIN_DIR / "send-message"),
                "--bus-root",
                str(self.root),
                "--agent",
                "codex",
                "--channel",
                "resume",
                "--instance-id",
                "codex-managed",
                "gemini",
                "review this diff",
            ],
            env=env,
            text=True,
            capture_output=True,
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr)

        inbox_files = sorted((self.root / "inbox" / "resume" / "gemini-managed").glob("*.json"))
        self.assertEqual(len(inbox_files), 1)
        payload = json.loads(inbox_files[0].read_text(encoding="utf-8"))
        self.assertEqual(payload["from"], "codex-managed")
        self.assertEqual(payload["from_name"], "codex")
        self.assertEqual(payload["to"], "gemini-managed")
        self.assertEqual(payload["type"], "request")
        self.assertEqual(payload["body"], "review this diff")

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
        result = self.run_bridge_python(
            "print(profile_ready('gemini', '... Type your message or @path/to/file ...'))"
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(result.stdout.strip(), "True")

    def test_codex_profile_detects_ready_prompt(self) -> None:
        result = self.run_bridge_python(
            "print(profile_ready('codex', '... ? for shortcuts   100% context left ...'))"
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(result.stdout.strip(), "True")

    def test_codex_profile_detects_ready_status_line(self) -> None:
        result = self.run_bridge_python(
            r"print(profile_ready('codex', '\x1b[38;5;12m  gpt-5.4 xhigh · 96% left · ~/Personal/Resume\x1b[39m'))"
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(result.stdout.strip(), "True")

    def test_codex_profile_does_not_treat_working_line_as_ready(self) -> None:
        result = self.run_bridge_python(
            "print(profile_ready('codex', '• Working (16s • esc to interrupt)'))"
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(result.stdout.strip(), "False")

    def test_agent_profile_detects_ready_prompt(self) -> None:
        result = self.run_bridge_python(
            "print(profile_ready('agent', '... / commands · @ files · ! shell ...'))"
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(result.stdout.strip(), "True")

    def test_bridge_renders_request_with_bridge_reply_hint(self) -> None:
        result = self.run_bridge_python(
            "bridge = ManagedBridge('gemini', 'resume', 'gemini', ['gemini'], 'gemini-managed'); "
            "payload = {'id':'req-1','type':'request','from_name':'codex','body':'review this'}; "
            "print(bridge._render_message(payload))"
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertIn("[AGENT REQUEST req-1 from codex]", result.stdout)
        self.assertIn("Reply using these exact markers:", result.stdout)
        self.assertIn("STRICT PROTOCOL:", result.stdout)
        self.assertIn('Line 1 must be exactly "[BUS-REPLY-BEGIN]"', result.stdout)
        self.assertIn('Line 3 must be exactly "[BUS-REPLY-END]"', result.stdout)
        self.assertNotIn("<your answer>", result.stdout)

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

    def test_extract_gemini_reply_prefers_bus_reply_marker(self) -> None:
        from bridge import extract_profile_reply

        reply = extract_profile_reply(
            "gemini",
            """
✦ Thinking...
[BUS-REPLY] GEMACK
shift+tab to accept edits
 >   Type your message or @path/to/file
""",
        )
        self.assertEqual(reply, "GEMACK")

    def test_extract_gemini_reply_prefers_bus_reply_block(self) -> None:
        from bridge import extract_profile_reply

        reply = extract_profile_reply(
            "gemini",
            """
[BUS-REPLY-BEGIN]
GEMACK
[BUS-REPLY-END]
 >   Type your message or @path/to/file
""",
        )
        self.assertEqual(reply, "GEMACK")

    def test_extract_gemini_reply_cleans_ui_noise_inside_bus_reply_block(self) -> None:
        from bridge import extract_profile_reply

        reply = extract_profile_reply(
            "gemini",
            """
[BUS-REPLY-BEGIN]
1. First finding
⠹ Enforce auth type for enterprise use (settings.json)… (esc to cancel, 1m 55s)
────────────────────────────────────────────────────────────────────────────────────
shift+tab to accept edits
>   Type your message or @path/to/file
~/Personal/Resume (feat/add-aleph-experience*)                   no sandbox (see /docs)                   /model Auto (Gemini 3)
2. Second finding
[BUS-REPLY-END]
""",
        )
        self.assertEqual(reply, "1. First finding\n2. Second finding")

    def test_extract_agent_reply_cleans_ui_noise_inside_bus_reply_block(self) -> None:
        from bridge import extract_profile_reply

        reply = extract_profile_reply(
            "agent",
            """
[BUS-REPLY-BEGIN]
1. First finding
Cursor Agent v2026.03.11-6dfa30c
~/.agent-bus · main
→ Plan, search, build anything
Kimi K2.5
/ commands · @ files · ! shell
2. Second finding
[BUS-REPLY-END]
""",
        )
        self.assertEqual(reply, "1. First finding\n2. Second finding")

    def test_extract_agent_reply_cleans_generation_ui_noise_inside_bus_reply_block(self) -> None:
        from bridge import extract_profile_reply

        reply = extract_profile_reply(
            "agent",
            """
[BUS-REPLY-BEGIN]
⬡ Generating.    8.65k tokens
│ → Add a follow-up                                                                                             ctrl+c to stop │
Kimi K2.5 · 6.9%
Add the new profile's ready marker string to READY_MARKERS dict
If needed, extend prepare_agent_command() for CLI-specific launch requirements
[BUS-REPLY-END]
""",
        )
        self.assertEqual(
            reply,
            "Add the new profile's ready marker string to READY_MARKERS dict\nIf needed, extend prepare_agent_command() for CLI-specific launch requirements",
        )

    def test_extract_gemini_reply_allows_prefixed_begin_marker(self) -> None:
        from bridge import extract_profile_reply

        reply = extract_profile_reply(
            "gemini",
            """
✦ [BUS-REPLY-BEGIN]
  GEM2
  [BUS-REPLY-END]
 >   Type your message or @path/to/file
""",
        )
        self.assertEqual(reply, "GEM2")

    def test_extract_gemini_reply_ignores_template_placeholder_block(self) -> None:
        from bridge import extract_profile_reply

        reply = extract_profile_reply(
            "gemini",
            """
Reply using these exact markers:
Line 1 must be exactly "[BUS-REPLY-BEGIN]"
Line 2 must be your answer only
Line 3 must be exactly "[BUS-REPLY-END]"

 >   Type your message or @path/to/file
""",
        )
        self.assertIsNone(reply)

    def test_bridge_extract_reply_candidate_requires_strict_marker_lines(self) -> None:
        from bridge import ManagedBridge

        bridge = ManagedBridge("gemini", "resume", "gemini", ["gemini"], "gemini-managed")
        bridge.reply_buffer = """
Line 1 must be exactly "[BUS-REPLY-BEGIN]"
Line 2 must be your answer only
Line 3 must be exactly "[BUS-REPLY-END]"

[BUS-REPLY-BEGIN]
GEM2
[BUS-REPLY-END]
"""
        self.assertEqual(bridge._extract_reply_candidate(), "GEM2")

    def test_extract_codex_reply(self) -> None:
        from bridge import extract_profile_reply

        reply = extract_profile_reply(
            "codex",
            """
› [AGENT REQUEST req-1 from gemini]
  Answer with exactly ACK.

• Explored
  └ Read SKILL.md

• Working (16s • esc to interrupt)

• ACK

› Use /skills to list available skills

gpt-5.4 xhigh · 60% left · ~/Personal/Resume
""",
        )
        self.assertEqual(reply, "ACK")

    def test_extract_codex_reply_prefers_bus_reply_marker(self) -> None:
        from bridge import extract_profile_reply

        reply = extract_profile_reply(
            "codex",
            """
› [AGENT REQUEST req-1 from gemini]
  Answer with exactly ACK.

• [BUS-REPLY] ACKng3

› Improve documentation in @filename

  gpt-5.4 xhigh · 97% left · ~/Personal/Resume
""",
        )
        self.assertEqual(reply, "ACKng3")

    def test_extract_codex_reply_prefers_bus_reply_block(self) -> None:
        from bridge import extract_profile_reply

        reply = extract_profile_reply(
            "codex",
            """
› [AGENT REQUEST req-1 from gemini]
  Answer with exactly ACK.

• [BUS-REPLY-BEGIN]
ACK
[BUS-REPLY-END] › Explain this codebase   gpt-5.4 xhigh · 96% left · ~/Personal/Resume
""",
        )
        self.assertEqual(reply, "ACK")

    def test_extract_codex_reply_allows_inline_begin_marker_noise(self) -> None:
        from bridge import extract_profile_reply

        reply = extract_profile_reply(
            "codex",
            """
• [BUS-REPLY-BEGIN] › Find and fix a bug in @filename   gpt-5.4 xhigh · 97% left · ~/Personal/Resume
  COD1
  [BUS-REPLY-END]6
""",
        )
        self.assertEqual(reply, "COD1")

    def test_extract_codex_reply_uses_last_completed_bus_reply_block(self) -> None:
        from bridge import extract_profile_reply

        reply = extract_profile_reply(
            "codex",
            """
› [AGENT REQUEST req-1 from gemini]
  Put exactly this token between the reply markers, with no punctuation or extra characters: COD7

  Reply using these exact markers:
  [BUS-REPLY-BEGIN]
  <your answer>
  [BUS-REPLY-END]

• [BUS-REPLY-BEGIN]
  COD7
  [BUS-REPLY-END]
""",
        )
        self.assertEqual(reply, "COD7")

    def test_codex_bridge_extract_reply_candidate_strips_prompt_noise_inside_block(self) -> None:
        from bridge import ManagedBridge

        bridge = ManagedBridge("codex", "resume", "codex", ["codex"], "codex-managed")
        bridge.reply_buffer = """
\x1b[39m[BUS-REPLY-BEGIN]
› Find and fix a bug in @filename   gpt-5.4 xhigh · 100% left · ~/Personal/Resume
COD1
[BUS-REPLY-END]\x1b[0m
"""
        self.assertEqual(bridge._extract_reply_candidate(), "COD1")

    def test_extract_codex_reply_block_strips_escape_noise(self) -> None:
        from bridge import extract_profile_reply

        reply = extract_profile_reply(
            "codex",
            """
• [BUS-REPLY-BEGIN]
ACK\x1bM
[BUS-REPLY-END]
""",
        )
        self.assertEqual(reply, "ACK")

    def test_extract_codex_reply_ignores_inline_prompt_redraw_noise(self) -> None:
        from bridge import extract_profile_reply

        reply = extract_profile_reply(
            "codex",
            """
› [AGENT REQUEST req-1 from gemini]
  Answer with exactly ACK.

• ACK•Working(23s • esc to interrupt) › Find and fix a bug in @filename   gpt-5.4 xhigh · 97% left · ~/Personal/Resume
""",
        )
        self.assertEqual(reply, "ACK")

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
            should_block = bridge._inject_message(message)

        self.assertEqual(
            write_mock.call_args_list,
            [
                mock.call(99, bridge._render_message(message.payload).encode("utf-8")),
                mock.call(99, b"\r"),
            ],
        )
        self.assertTrue(should_block)
        sleep_mock.assert_called_once()
        self.assertTrue((bridge.processed_dir / "msg.json").exists())

    def test_bridge_injects_reply_without_consuming_ready_state(self) -> None:
        from bridge import ManagedBridge, PendingMessage

        bridge = ManagedBridge("gemini", "resume", "gemini", ["gemini"], "gemini-managed")
        bridge.master_fd = 99
        bridge.processed_dir.mkdir(parents=True, exist_ok=True)
        message_path = self.root / "inbox" / "resume" / "gemini-managed" / "reply.json"
        message_path.parent.mkdir(parents=True, exist_ok=True)
        message_path.write_text("{}", encoding="utf-8")
        message = PendingMessage(
            path=message_path,
            payload={"id": "reply-1", "type": "reply", "from_name": "codex", "body": "done"},
        )

        with mock.patch("bridge.os.write") as write_mock, mock.patch("bridge.time.sleep") as sleep_mock:
            should_block = bridge._inject_message(message)

        self.assertEqual(
            write_mock.call_args_list,
            [mock.call(99, bridge._render_message(message.payload).encode("utf-8"))],
        )
        self.assertFalse(should_block)
        sleep_mock.assert_not_called()
        self.assertTrue((bridge.processed_dir / "reply.json").exists())

    def test_codex_bridge_clears_prompt_before_injecting_request(self) -> None:
        from bridge import ManagedBridge, PendingMessage

        bridge = ManagedBridge("codex", "resume", "codex", ["codex"], "codex-managed")
        bridge.master_fd = 99
        bridge.processed_dir.mkdir(parents=True, exist_ok=True)
        message_path = self.root / "inbox" / "resume" / "codex-managed" / "msg.json"
        message_path.parent.mkdir(parents=True, exist_ok=True)
        message_path.write_text("{}", encoding="utf-8")
        message = PendingMessage(
            path=message_path,
            payload={"id": "req-1", "type": "request", "from_name": "gemini", "body": "answer with ACK"},
        )

        with mock.patch("bridge.os.write") as write_mock, mock.patch("bridge.time.sleep") as sleep_mock:
            bridge._inject_message(message)

        self.assertEqual(
            write_mock.call_args_list,
            [
                mock.call(99, b"\x15"),
                mock.call(99, bridge._render_message(message.payload).encode("utf-8")),
                mock.call(99, b"\r"),
            ],
        )
        sleep_mock.assert_called_once()

    def test_codex_bridge_can_flush_reply_without_ready_flag(self) -> None:
        from bridge import ManagedBridge, REPLY_QUIESCENCE_SECONDS

        bridge = ManagedBridge("codex", "resume", "codex", ["codex"], "codex-managed")
        bridge.active_request = {"id": "req-1", "from_name": "gemini"}
        bridge.reply_buffer = """
• [BUS-REPLY-BEGIN]
ACK
[BUS-REPLY-END]

› Run /review on my current changes

  gpt-5.4 xhigh · 97% left · ~/Personal/Resume
"""
        bridge.ready = False
        bridge.last_output_at = 0.0

        with mock.patch("bridge.time.monotonic", return_value=REPLY_QUIESCENCE_SECONDS + 1):
            self.assertFalse(bridge._should_flush_reply())
        with mock.patch("bridge.time.monotonic", return_value=(REPLY_QUIESCENCE_SECONDS + 1) * 2):
            self.assertTrue(bridge._should_flush_reply())

    def test_codex_bridge_waits_for_stable_reply_candidate(self) -> None:
        from bridge import ManagedBridge, REPLY_QUIESCENCE_SECONDS

        bridge = ManagedBridge("codex", "resume", "codex", ["codex"], "codex-managed")
        bridge.active_request = {"id": "req-1", "from_name": "gemini"}
        bridge.ready = False

        bridge.reply_buffer = """
[BUS-REPLY-BEGIN]
CODACKWor
"""
        bridge.last_output_at = 0.0
        with mock.patch("bridge.time.monotonic", return_value=REPLY_QUIESCENCE_SECONDS + 1):
            self.assertFalse(bridge._should_flush_reply())

        bridge.reply_buffer = """
[BUS-REPLY-BEGIN]
CODACK
[BUS-REPLY-END]

› Improve documentation in @filename

  gpt-5.4 xhigh · 97% left · ~/Personal/Resume
"""
        with mock.patch("bridge.time.monotonic", return_value=(REPLY_QUIESCENCE_SECONDS + 1) * 2):
            self.assertFalse(bridge._should_flush_reply())
        with mock.patch("bridge.time.monotonic", return_value=(REPLY_QUIESCENCE_SECONDS + 1) * 3):
            self.assertTrue(bridge._should_flush_reply())

    def test_codex_bridge_requires_explicit_bus_reply_block(self) -> None:
        from bridge import ManagedBridge, REPLY_QUIESCENCE_SECONDS

        bridge = ManagedBridge("codex", "resume", "codex", ["codex"], "codex-managed")
        bridge.active_request = {"id": "req-1", "from_name": "gemini"}
        bridge.ready = False
        bridge.reply_buffer = """
› Implement {feature}   gpt-5.4 xhigh · 97% left · ~/Personal/Resume
COD1
"""
        bridge.last_output_at = 0.0

        with mock.patch("bridge.time.monotonic", return_value=REPLY_QUIESCENCE_SECONDS + 1):
            self.assertFalse(bridge._should_flush_reply())
        with mock.patch("bridge.time.monotonic", return_value=(REPLY_QUIESCENCE_SECONDS + 1) * 3):
            self.assertFalse(bridge._should_flush_reply())

    def test_gemini_bridge_can_flush_reply_without_ready_flag(self) -> None:
        from bridge import ManagedBridge, REPLY_QUIESCENCE_SECONDS

        bridge = ManagedBridge("gemini", "resume", "gemini", ["gemini"], "gemini-managed")
        bridge.active_request = {"id": "req-1", "from_name": "codex"}
        bridge.reply_buffer = """
[BUS-REPLY-BEGIN]
READY
[BUS-REPLY-END]
"""
        bridge.ready = False
        bridge.last_output_at = 0.0

        with mock.patch("bridge.time.monotonic", return_value=REPLY_QUIESCENCE_SECONDS + 1):
            self.assertFalse(bridge._should_flush_reply())
        with mock.patch("bridge.time.monotonic", return_value=(REPLY_QUIESCENCE_SECONDS + 1) * 2):
            self.assertTrue(bridge._should_flush_reply())

    def test_gemini_bridge_waits_for_stable_reply_candidate(self) -> None:
        from bridge import ManagedBridge, REPLY_QUIESCENCE_SECONDS

        bridge = ManagedBridge("gemini", "resume", "gemini", ["gemini"], "gemini-managed")
        bridge.active_request = {"id": "req-1", "from_name": "codex"}
        bridge.last_output_at = 0.0

        bridge.reply_buffer = """
[BUS-REPLY-BEGIN]
PARTIAL
"""
        with mock.patch("bridge.time.monotonic", return_value=REPLY_QUIESCENCE_SECONDS + 1):
            self.assertFalse(bridge._should_flush_reply())

        bridge.reply_buffer = """
[BUS-REPLY-BEGIN]
FINAL
[BUS-REPLY-END]
"""
        with mock.patch("bridge.time.monotonic", return_value=(REPLY_QUIESCENCE_SECONDS + 1) * 2):
            self.assertFalse(bridge._should_flush_reply())
        with mock.patch("bridge.time.monotonic", return_value=(REPLY_QUIESCENCE_SECONDS + 1) * 3):
            self.assertTrue(bridge._should_flush_reply())

    def test_gemini_bridge_can_inject_reply_reminder_after_returning_ready(self) -> None:
        from bridge import ManagedBridge

        bridge = ManagedBridge("gemini", "resume", "gemini", ["gemini"], "gemini-managed")
        bridge.active_request = {"id": "req-1", "from_name": "codex"}
        bridge.ready = True
        bridge.ready_at = 1.0
        bridge.last_output_at = 1.0
        bridge.reply_buffer = "no reply yet"

        self.assertTrue(bridge._can_inject_reply_reminder(2.0))

    def test_inject_reply_reminder_marks_request_and_clears_readiness(self) -> None:
        from bridge import ManagedBridge, REQUEST_SUBMIT_DELAY_SECONDS

        bridge = ManagedBridge("gemini", "resume", "gemini", ["gemini"], "gemini-managed")
        bridge.active_request = {"id": "req-1", "from_name": "codex"}
        bridge.ready = True

        with (
            mock.patch("bridge.os.write") as write_mock,
            mock.patch("bridge.time.sleep") as sleep_mock,
        ):
            bridge._inject_reply_reminder()
            bridge._clear_ready_state("reply-reminder")

        self.assertTrue(bridge.reply_reminder_sent)
        self.assertFalse(bridge.ready)
        sleep_mock.assert_called_once_with(REQUEST_SUBMIT_DELAY_SECONDS)
        rendered = bridge._render_reply_reminder().encode("utf-8")
        self.assertEqual(
            write_mock.call_args_list,
            [
                mock.call(bridge.master_fd, rendered),
                mock.call(bridge.master_fd, b"\r"),
            ],
        )

    def test_active_request_output_clears_stale_ready_state(self) -> None:
        from bridge import ManagedBridge

        bridge = ManagedBridge("gemini", "resume", "gemini", ["gemini"], "gemini-managed")
        bridge.active_request = {"id": "req-1", "from_name": "codex"}
        bridge.ready = True
        bridge.ready_candidate_at = 5.0
        bridge.buffer = "working..."

        bridge._update_ready_state_from_buffer()

        self.assertFalse(bridge.ready)
        self.assertIsNone(bridge.ready_candidate_at)

    def test_flush_reply_restores_ready_when_prompt_already_visible(self) -> None:
        from bridge import ManagedBridge

        bridge = ManagedBridge("codex", "resume", "codex", ["codex"], "codex-managed")
        bridge.active_request = {"id": "req-1", "from_name": "gemini"}
        bridge.reply_buffer = """
[BUS-REPLY-BEGIN]
COD1
[BUS-REPLY-END]
"""
        bridge.buffer = """
› Implement {feature}

  gpt-5.4 xhigh · 97% left · ~/Personal/Resume
"""
        bridge.ready = False
        bridge.last_output_at = 0.0

        with mock.patch("bridge.subprocess.run") as run_mock:
            bridge._flush_reply()

        run_mock.assert_called_once()
        self.assertTrue(bridge.ready)

    def test_flush_reply_failure_does_not_crash_bridge(self) -> None:
        from bridge import ManagedBridge, REPLY_RETRY_DELAY_SECONDS

        bridge = ManagedBridge("gemini", "resume", "gemini", ["gemini"], "gemini-managed")
        bridge.active_request = {"id": "req-1", "from_name": "referee"}
        bridge.reply_buffer = """
[BUS-REPLY-BEGIN]
READY
[BUS-REPLY-END]
"""
        bridge.last_output_at = 0.0

        with mock.patch("bridge.subprocess.run", side_effect=subprocess.CalledProcessError(1, ["reply-message"])):
            with mock.patch("bridge.time.monotonic", return_value=123.0):
                bridge._flush_reply()

        self.assertEqual(bridge.active_request, {"id": "req-1", "from_name": "referee"})
        self.assertEqual(bridge.reply_retry_at, 123.0 + REPLY_RETRY_DELAY_SECONDS)

    def test_flush_reply_restores_ready_even_without_prompt_marker(self) -> None:
        from bridge import ManagedBridge

        bridge = ManagedBridge("codex", "resume", "codex", ["codex"], "codex-managed")
        bridge.active_request = {"id": "req-1", "from_name": "gemini"}
        bridge.reply_buffer = """
[BUS-REPLY-BEGIN]
COD5
[BUS-REPLY-END]
"""
        bridge.buffer = "no prompt marker here"
        bridge.ready = False
        bridge.last_output_at = 0.0

        with mock.patch("bridge.subprocess.run") as run_mock:
            bridge._flush_reply()

        run_mock.assert_called_once()
        self.assertTrue(bridge.ready)

    def test_read_nonblocking_returns_none_on_false_positive_ready_event(self) -> None:
        from bridge import ManagedBridge

        bridge = ManagedBridge("gemini", "resume", "gemini", ["gemini"], "gemini-managed")
        with mock.patch("bridge.os.read", side_effect=BlockingIOError):
            self.assertIsNone(bridge._read_nonblocking(99, 1024))

    def test_write_all_retries_after_blocking_stdout(self) -> None:
        from bridge import ManagedBridge

        bridge = ManagedBridge("gemini", "resume", "gemini", ["gemini"], "gemini-managed")
        with (
            mock.patch("bridge.os.write", side_effect=[BlockingIOError, 3, 2]) as write_mock,
            mock.patch("bridge.time.sleep") as sleep_mock,
        ):
            bridge._write_all(88, b"hello")

        self.assertEqual(
            write_mock.call_args_list,
            [
                mock.call(88, b"hello"),
                mock.call(88, b"hello"),
                mock.call(88, b"lo"),
            ],
        )
        sleep_mock.assert_called_once()

    def test_bridge_requires_fresh_ready_after_user_interrupt_before_injecting(self) -> None:
        from bridge import ManagedBridge, USER_INPUT_COOLDOWN_SECONDS

        bridge = ManagedBridge("gemini", "resume", "gemini", ["gemini"], "gemini-managed")
        bridge._mark_ready(1.0)
        self.assertTrue(bridge._can_inject_request(1.1))

        bridge._record_user_input(b"\x03", 2.0)
        self.assertFalse(bridge._can_inject_request(2.1))

        bridge._mark_ready(2.2)
        self.assertFalse(bridge._can_inject_request(2.2 + USER_INPUT_COOLDOWN_SECONDS - 0.01))
        self.assertTrue(bridge._can_inject_request(2.2 + USER_INPUT_COOLDOWN_SECONDS + 0.01))

    def test_bridge_recovers_visible_ready_prompt_after_user_input_without_new_output(self) -> None:
        from bridge import ManagedBridge, READY_STABILITY_SECONDS, USER_INPUT_COOLDOWN_SECONDS

        bridge = ManagedBridge("agent", "resume", "agent", ["agent"], "agent-managed")
        bridge.buffer = f"Cursor Agent\n{bridge.profile and '/ commands · @ files · ! shell'}"

        bridge._record_user_input(b"\r", 1.0)
        self.assertFalse(bridge.ready)
        self.assertIsNone(bridge.ready_candidate_at)

        bridge._refresh_ready_candidate_from_buffer(1.05)
        self.assertEqual(bridge.ready_candidate_at, 1.05)

        if bridge.ready_candidate_at is not None and 1.05 + READY_STABILITY_SECONDS >= bridge.ready_candidate_at + READY_STABILITY_SECONDS:
            bridge._mark_ready(1.05 + READY_STABILITY_SECONDS)

        self.assertTrue(bridge.ready)
        self.assertTrue(
            bridge._can_inject_request(1.05 + READY_STABILITY_SECONDS + USER_INPUT_COOLDOWN_SECONDS + 0.01)
        )

    def test_terminal_response_escape_sequence_is_not_treated_as_user_input(self) -> None:
        from bridge import ManagedBridge

        bridge = ManagedBridge("gemini", "resume", "gemini", ["gemini"], "gemini-managed")
        bridge._mark_ready(1.0)
        self.assertFalse(bridge._should_treat_stdin_as_user_input(b"\x1b[12;34R"))
        self.assertFalse(bridge._should_treat_stdin_as_user_input(b"\x1b]11;rgb:0d0d/2a2a/3434\x1b\\"))
        self.assertFalse(
            bridge._should_treat_stdin_as_user_input(
                b"\x1b]11;rgb:0d0d/2a2a/3434\x1b\\\x1bP>|tmux 3.5a\x1b\\\x1b[?1;2;4c"
            )
        )

        if bridge._should_treat_stdin_as_user_input(b"\x1b[12;34R"):
            bridge._record_user_input(b"\x1b[12;34R", 2.0)

        self.assertTrue(bridge.ready)

    def test_bridge_uses_repo_bin_dir_not_bus_root_bin_dir(self) -> None:
        from bridge import BUS_BIN_DIR, ManagedBridge

        bridge = ManagedBridge("gemini", "resume", "gemini", ["gemini"], "gemini-managed")
        self.assertTrue(bridge.agent_env["PATH"].startswith(f"{BUS_BIN_DIR}:"))

    def test_infer_name_and_profile_from_command(self) -> None:
        from bridge import infer_name_and_profile

        name, profile = infer_name_and_profile(["codex", "-s", "workspace-write"], None, None)
        self.assertEqual(name, "codex")
        self.assertEqual(profile, "codex")

        name, profile = infer_name_and_profile(["/usr/local/bin/gemini"], None, None)
        self.assertEqual(name, "gemini")
        self.assertEqual(profile, "gemini")

        name, profile = infer_name_and_profile(["agent"], None, None)
        self.assertEqual(name, "agent")
        self.assertEqual(profile, "agent")

    def test_infer_name_and_profile_respects_explicit_overrides(self) -> None:
        from bridge import infer_name_and_profile

        name, profile = infer_name_and_profile(["codex"], "reviewer", "codex")
        self.assertEqual(name, "reviewer")
        self.assertEqual(profile, "codex")

    def test_prepare_agent_command_adds_codex_bus_access(self) -> None:
        from bridge import prepare_agent_command

        command = prepare_agent_command(["codex", "-s", "workspace-write"], "codex", self.root)
        self.assertEqual(
            command,
            ["codex", "-s", "workspace-write", "--add-dir", str(self.root)],
        )

    def test_prepare_agent_command_does_not_duplicate_codex_bus_access(self) -> None:
        from bridge import prepare_agent_command

        command = prepare_agent_command(
            ["codex", "-s", "workspace-write", "--add-dir", str(self.root)],
            "codex",
            self.root,
        )
        self.assertEqual(
            command,
            ["codex", "-s", "workspace-write", "--add-dir", str(self.root)],
        )

    def test_prepare_agent_command_leaves_non_codex_command_alone(self) -> None:
        from bridge import prepare_agent_command

        command = prepare_agent_command(["gemini"], "gemini", self.root)
        self.assertEqual(command, ["gemini"])

    def test_prepare_agent_command_rejects_gemini_resume_mode(self) -> None:
        from bridge import prepare_agent_command

        with self.assertRaisesRegex(ValueError, "does not support --resume"):
            prepare_agent_command(["gemini", "--resume"], "gemini", self.root)

    def test_managed_bridge_construction_does_not_call_fileno(self) -> None:
        """ManagedBridge construction must work even when stdin/stdout have no fileno().

        This is important for running under pytest with captured stdio, where
        sys.stdin/sys.stdout are StringIO objects without a fileno() method.
        """
        import io

        original_stdin = sys.stdin
        original_stdout = sys.stdout
        try:
            # Simulate pytest captured stdio - StringIO has no fileno()
            sys.stdin = io.StringIO()
            sys.stdout = io.StringIO()

            # This should succeed because fileno() is deferred to run()
            from bridge import ManagedBridge

            bridge = ManagedBridge("test", "test", "agent", ["agent"], "test-id")

            # Verify stdin_fd and stdout_fd are None until run() is called
            self.assertIsNone(bridge.stdin_fd)
            self.assertIsNone(bridge.stdout_fd)
        finally:
            sys.stdin = original_stdin
            sys.stdout = original_stdout

    def test_block_reply_preserves_indentation(self) -> None:
        """Explicit block replies should preserve indented code blocks."""
        from bridge import extract_profile_reply

        text = """
[BUS-REPLY-BEGIN]
Here is the fix:

    def foo():
        return 42

And some explanation.
[BUS-REPLY-END]
"""
        reply = extract_profile_reply("agent", text)
        self.assertIn("    def foo():", reply or "")
        self.assertIn("        return 42", reply or "")

    def test_block_reply_preserves_bullet_markers(self) -> None:
        """Explicit block replies should preserve bullet markers and nested bullets."""
        from bridge import extract_profile_reply

        text = """
[BUS-REPLY-BEGIN]
Key points:
• First bullet
• Second bullet
  • Nested bullet
• Third bullet
[BUS-REPLY-END]
"""
        reply = extract_profile_reply("agent", text)
        self.assertIn("• First bullet", reply or "")
        self.assertIn("  • Nested bullet", reply or "")

    def test_gemini_block_reply_preserves_formatting(self) -> None:
        """Gemini block replies should preserve code indentation."""
        from bridge import extract_profile_reply

        text = """
[BUS-REPLY-BEGIN]
1. First finding
    code block
2. Second finding
[BUS-REPLY-END]
"""
        reply = extract_profile_reply("gemini", text)
        self.assertIn("    code block", reply or "")

    def test_codex_block_reply_preserves_formatting(self) -> None:
        """Codex block replies should preserve code indentation."""
        from bridge import extract_profile_reply

        text = """
[BUS-REPLY-BEGIN]
Analysis:
    def bar():
        pass
Conclusion: done
[BUS-REPLY-END]
"""
        reply = extract_profile_reply("codex", text)
        self.assertIn("    def bar():", reply or "")

    def test_arrow_keys_treated_as_user_input(self) -> None:
        """Arrow key escape sequences should be treated as user input.

        This prevents queued messages from injecting while a human is
        navigating history or editing with arrow keys. OSC responses
        and cursor position reports should still be filtered as
        non-user-input.
        """
        from bridge import ManagedBridge

        bridge = ManagedBridge("test", "test", "agent", ["agent"], "test-id")

        # Arrow keys should be treated as user input
        self.assertTrue(bridge._should_treat_stdin_as_user_input(b"\x1b[A"))  # Up
        self.assertTrue(bridge._should_treat_stdin_as_user_input(b"\x1b[B"))  # Down
        self.assertTrue(bridge._should_treat_stdin_as_user_input(b"\x1b[C"))  # Right
        self.assertTrue(bridge._should_treat_stdin_as_user_input(b"\x1b[D"))  # Left

        # OSC/query responses and cursor position reports should NOT be user input
        self.assertFalse(bridge._should_treat_stdin_as_user_input(b"\x1b[12;34R"))
        self.assertFalse(bridge._should_treat_stdin_as_user_input(b"\x1b]11;rgb:0d0d/2a2a/3434\x1b\\"))


if __name__ == "__main__":
    unittest.main()
