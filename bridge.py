#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import pathlib
import pty
import re
import selectors
import shutil
import signal
import subprocess
import sys
import termios
import time
import tty
from dataclasses import dataclass
from typing import Sequence


BUS_CODE_ROOT = pathlib.Path(__file__).resolve().parent
BUS_BIN_DIR = BUS_CODE_ROOT / "bin"
AGENT_BUS_ROOT = pathlib.Path(os.environ.get("AGENT_BUS_ROOT", pathlib.Path.home() / ".agent-bus"))
READY_MARKERS = {
    "gemini": "Type your message or @path/to/file",
    "codex": "Use /skills to list available skills",
    "agent": "/ commands · @ files · ! shell",
}
BUS_REPLY_PREFIX = "[BUS-REPLY]"
BUS_REPLY_BEGIN = "[BUS-REPLY-BEGIN]"
BUS_REPLY_END = "[BUS-REPLY-END]"
BUS_REPLY_LINE_PREFIXES = ("• ", "✦ ")
REQUEST_REPLY_INSTRUCTION_LINES = (
    "STRICT PROTOCOL: Emit only one bus-reply block. No extra text.",
    "Reply using these exact markers:",
    f'Line 1 must be exactly "{BUS_REPLY_BEGIN}"',
    "Line 2 must be your answer only",
    f'Line 3 must be exactly "{BUS_REPLY_END}"',
)
REPLY_REMINDER_BODY_LINES = (
    "The current agent request is still waiting for a bus reply.",
    *REQUEST_REPLY_INSTRUCTION_LINES,
)
READY_STABILITY_SECONDS = 0.05
REQUEST_SUBMIT_DELAY_SECONDS = 0.05
USER_INPUT_COOLDOWN_SECONDS = 0.3
VISIBLE_TAIL_LENGTH = 2000
REPLY_QUIESCENCE_SECONDS = 0.2
REPLY_RETRY_DELAY_SECONDS = 2.0
ANSI_PATTERN = re.compile(r"\x1b(?:\[[0-9;?]*[ -/]*[@-~]|[@-_])")
BOX_DRAWING_PATTERN = re.compile(r"^[\s▀▁▂▃▄▅▆▇█▉▊▋▌▍▎▏▐▔▕▖▗▘▙▚▛▜▝▞▟─━│┃┄┅┆┇┈┉┊┋┌┍┎┏┐┑┒┓└┕┖┗┘┙┚┛├┝┞┟┠┡┢┣┤┥┦┧┨┩┪┫┬┭┮┯┰┱┲┳┴┵┶┷┸┹┺┻┼┽┾┿╀╁╂╃╄╅╆╇╈╉╊╋╭╮╯╰╱╲╳╴╵╶╷╸╹╺╻╼╽╾╿]+$")
CODEX_STATUS_LINE_PATTERN = re.compile(r"^\s*[A-Za-z0-9._-]+(?:\s+[A-Za-z0-9._-]+)*\s+·\s+\d+% left\s+·\s+.+$", re.MULTILINE)
CODEX_CONTEXT_PATTERN = re.compile(r"\?\s+for shortcuts.*\d+% context left")
CODEX_INLINE_STATUS_PATTERN = re.compile(r"\s+[A-Za-z0-9._-]+(?:\s+[A-Za-z0-9._-]+)*\s+·\s+\d+% left\s+·\s+.+$")
TERMINAL_CONTROL_PATTERN = re.compile(
    r"(?:\x1b\][^\x1b\x07]*(?:\x07|\x1b\\)|\x1bP.*?\x1b\\|\x1b(?:\[[0-9;?]*[ -/]*[@-~]|[@-_]))",
    re.DOTALL,
)


def infer_name_and_profile(
    command: Sequence[str],
    explicit_name: str | None,
    explicit_profile: str | None,
) -> tuple[str | None, str | None]:
    if not command:
        return explicit_name, explicit_profile

    executable = pathlib.Path(command[0]).name
    inferred_name = explicit_name or executable
    inferred_profile = explicit_profile or (executable if executable in READY_MARKERS else None)
    return inferred_name, inferred_profile


def prepare_agent_command(command: Sequence[str], profile: str, bus_root: pathlib.Path) -> list[str]:
    prepared = list(command)
    if profile == "gemini" and any(arg == "--resume" or arg.startswith("--resume=") for arg in prepared[1:]):
        raise ValueError("agent-bridge does not support --resume for managed gemini sessions")
    if profile != "codex":
        return prepared
    if _command_has_add_dir(prepared, bus_root):
        return prepared
    prepared.extend(["--add-dir", str(bus_root)])
    return prepared


def _command_has_add_dir(command: Sequence[str], bus_root: pathlib.Path) -> bool:
    bus_root_text = str(bus_root)
    for index, arg in enumerate(command):
        if arg == "--add-dir" and index + 1 < len(command) and command[index + 1] == bus_root_text:
            return True
        if arg.startswith("--add-dir=") and arg.split("=", 1)[1] == bus_root_text:
            return True
    return False


def profile_ready(profile: str, text: str) -> bool:
    text = ANSI_PATTERN.sub("", text)
    if profile == "gemini":
        return READY_MARKERS["gemini"] in text
    if profile == "codex":
        return READY_MARKERS["codex"] in text or bool(CODEX_CONTEXT_PATTERN.search(text)) or bool(CODEX_STATUS_LINE_PATTERN.search(text))
    if profile == "agent":
        return READY_MARKERS["agent"] in text
    raise ValueError(f"unsupported profile: {profile}")


def extract_profile_reply(profile: str, text: str) -> str | None:
    text = ANSI_PATTERN.sub("", text)
    block_reply = _extract_bus_reply_block(text)
    if block_reply is not None:
        if profile == "gemini":
            return _clean_gemini_block_reply(block_reply)
        if profile == "agent":
            return _clean_agent_block_reply(block_reply)
        if profile == "codex":
            return _clean_codex_block_reply(block_reply)
        return block_reply
    marker_reply = _extract_bus_reply_marker(text)
    if marker_reply is not None:
        return marker_reply
    if profile == "gemini":
        return _extract_gemini_reply(text)
    if profile == "agent":
        return _extract_agent_reply(text)
    if profile == "codex":
        return _extract_codex_reply(text)
    raise ValueError(f"unsupported profile: {profile}")


def _extract_bus_reply_block(text: str) -> str | None:
    matches: list[str] = []
    capture = False
    raw_lines: list[str] = []
    for raw_line in text.replace("\r", "\n").splitlines():
        # Use normalized line only for marker detection
        normalized = _normalize_reply_line(raw_line)
        if normalized.startswith(BUS_REPLY_BEGIN):
            capture = True
            raw_lines = []
            continue
        if not capture:
            continue
        if normalized.startswith(BUS_REPLY_END):
            rendered = "\n".join(raw_lines).strip()
            if rendered and rendered != "<your answer>":
                matches.append(rendered)
            capture = False
            raw_lines = []
            continue
        # Preserve raw line (with original indentation/bullets) inside the block
        raw_lines.append(raw_line)
    if not matches:
        return None
    return matches[-1]


def _extract_bus_reply_marker(text: str) -> str | None:
    matches: list[str] = []
    for raw_line in text.replace("\r", "\n").splitlines():
        line = _normalize_reply_line(raw_line)
        if not line:
            continue
        if not line.startswith(BUS_REPLY_PREFIX):
            continue
        matches.append(_trim_codex_line(line[len(BUS_REPLY_PREFIX) :].strip()))
    if not matches:
        return None
    return matches[-1] or None


def _normalize_reply_line(raw_line: str) -> str:
    line = raw_line.strip()
    for prefix in BUS_REPLY_LINE_PREFIXES:
        if line.startswith(prefix):
            return line[len(prefix) :].strip()
    return line


def _extract_gemini_reply(text: str) -> str | None:
    if "✦" not in text:
        return None
    candidate = text.split("✦", 1)[1]
    candidate = candidate.split(READY_MARKERS["gemini"], 1)[0]
    lines = _clean_gemini_lines(candidate.splitlines())
    if not lines:
        return None
    return "\n".join(lines).strip()


def _is_gemini_ui_noise(stripped: str) -> bool:
    """Check if a line is Gemini UI noise that should be filtered out."""
    if BOX_DRAWING_PATTERN.fullmatch(stripped):
        return True
    if re.match(r"^[⠁-⣿]\s", stripped):
        return True
    if stripped in {">", "!"} or stripped.startswith(">   Type your message") or stripped.startswith("!   Type your shell command"):
        return True
    if stripped.startswith("Automatically accept "):
        return True
    if stripped.startswith("shift+tab to accept edits"):
        return True
    if stripped.startswith("? for shortcuts"):
        return True
    if stripped.startswith("Queued (press"):
        return True
    if "no sandbox (see /docs)" in stripped and "/model " in stripped:
        return True
    return False


def _is_agent_ui_noise(stripped: str) -> bool:
    """Check if a line is Agent UI noise that should be filtered out."""
    if BOX_DRAWING_PATTERN.fullmatch(stripped):
        return True
    if stripped.startswith("Cursor Agent v"):
        return True
    if stripped.startswith("Kimi K2.5"):
        return True
    if stripped == READY_MARKERS["agent"]:
        return True
    if stripped.startswith("→ Plan, search, build anything"):
        return True
    if stripped.startswith("⬡ Generating") or stripped.startswith("⬢ Generating") or stripped.startswith("⬣ Generating"):
        return True
    if stripped.startswith("│ → Add a follow-up") or stripped.endswith("ctrl+c to stop │"):
        return True
    if stripped.endswith("· main") and (stripped.startswith("~") or stripped.startswith("/")):
        return True
    return False


def _clean_gemini_block_reply(reply: str) -> str | None:
    # For explicit block replies, preserve formatting while removing UI noise
    lines: list[str] = []
    for raw_line in reply.splitlines():
        cleaned = ANSI_PATTERN.sub("", raw_line)
        line = cleaned.rstrip()
        if not line or _is_gemini_ui_noise(line.strip()):
            continue
        lines.append(line)
    if not lines:
        return None
    return "\n".join(lines).strip()


def _extract_agent_reply(text: str) -> str | None:
    if READY_MARKERS["agent"] not in text:
        return None
    candidate = text.split(READY_MARKERS["agent"], 1)[0]
    lines = _clean_agent_lines(candidate.splitlines())
    if not lines:
        return None
    return "\n".join(lines).strip()


def _clean_agent_block_reply(reply: str) -> str | None:
    # For explicit block replies, preserve formatting while removing UI noise
    lines: list[str] = []
    for raw_line in reply.splitlines():
        cleaned = ANSI_PATTERN.sub("", raw_line)
        line = cleaned.rstrip()
        if not line or _is_agent_ui_noise(line.strip()):
            continue
        lines.append(line)
    if not lines:
        return None
    return "\n".join(lines).strip()


def _clean_gemini_lines(raw_lines: Sequence[str]) -> list[str]:
    lines: list[str] = []
    for raw_line in raw_lines:
        line = raw_line.rstrip()
        stripped = line.strip()
        if not stripped or _is_gemini_ui_noise(stripped):
            continue
        lines.append(stripped)
    return lines


def _clean_agent_lines(raw_lines: Sequence[str]) -> list[str]:
    lines: list[str] = []
    for raw_line in raw_lines:
        stripped = raw_line.strip()
        if not stripped or _is_agent_ui_noise(stripped):
            continue
        lines.append(stripped)
    return lines


def _extract_codex_reply(text: str) -> str | None:
    text = text.replace("\r", "\n")
    sections: list[list[str]] = []
    current: list[str] = []

    for raw_line in text.splitlines():
        line = _trim_codex_line(raw_line.rstrip())
        stripped = line.strip()
        if not stripped:
            continue
        if BOX_DRAWING_PATTERN.fullmatch(stripped):
            continue
        if stripped.startswith("›"):
            if current:
                sections.append(current)
            current = []
            continue
        if stripped.startswith("? for shortcuts") or CODEX_STATUS_LINE_PATTERN.fullmatch(stripped):
            if current:
                sections.append(current)
            current = []
            continue
        bullet_match = re.match(r"^\s*•\s+(.*)$", line)
        if bullet_match:
            if current:
                sections.append(current)
            current = [bullet_match.group(1).strip()]
            continue
        if current:
            current.append(stripped)

    if current:
        sections.append(current)

    filtered = []
    for section in sections:
        first = section[0]
        if first.startswith("Explored") or first.startswith("Working (") or first.startswith("Bypassing Permissions"):
            continue
        filtered.append(section)

    if not filtered:
        return None
    return "\n".join(filtered[-1]).strip()


def _trim_codex_line(line: str) -> str:
    cut_points: list[int] = []
    for marker in ("• Working(", "•Working(", "› ", READY_MARKERS["codex"]):
        index = line.find(marker)
        if index > 0:
            cut_points.append(index)
    status_match = CODEX_INLINE_STATUS_PATTERN.search(line)
    if status_match and status_match.start() > 0:
        cut_points.append(status_match.start())
    if not cut_points:
        return line
    return line[: min(cut_points)].rstrip()


def _clean_codex_block_reply(reply: str) -> str | None:
    lines: list[str] = []
    for raw_line in reply.splitlines():
        # Trim inline UI noise from the end of the line
        trimmed = _trim_codex_line(raw_line)
        # Remove terminal control sequences (ANSI escapes)
        cleaned = ANSI_PATTERN.sub("", trimmed)
        # Skip empty lines after cleaning
        if not cleaned.strip():
            continue
        # Skip UI-only lines
        if cleaned.strip().startswith("›"):
            continue
        if CODEX_STATUS_LINE_PATTERN.fullmatch(cleaned.strip()):
            continue
        if CODEX_CONTEXT_PATTERN.search(cleaned):
            continue
        # Preserve original line content (with formatting intact)
        lines.append(cleaned.rstrip())
    if not lines:
        return None
    return "\n".join(lines)


@dataclass
class PendingMessage:
    path: pathlib.Path
    payload: dict[str, object]


class ManagedBridge:
    def __init__(
        self,
        name: str,
        channel: str,
        profile: str,
        command: Sequence[str],
        instance_id: str | None,
        debug_log_path: str | None = None,
    ):
        self.name = name
        self.channel = channel
        self.profile = profile
        self.command = prepare_agent_command(command, profile, AGENT_BUS_ROOT)
        self.instance_id = instance_id or f"{name}-{channel}-managed"
        self.ready = False
        self.ready_candidate_at: float | None = None
        self.ready_at: float | None = None
        self.last_user_input_at: float | None = None
        self.buffer = ""
        self.reply_buffer = ""
        self.last_output_at = 0.0
        self.reply_candidate: str | None = None
        self.reply_candidate_at: float | None = None
        self.reply_retry_at = 0.0
        self.reply_reminder_sent = False
        self.agent_env = os.environ.copy()
        self.agent_env["AGENT_BUS_ROOT"] = str(AGENT_BUS_ROOT)
        self.agent_env["BUS_AGENT_NAME"] = name
        self.agent_env["BUS_CHANNEL"] = channel
        self.agent_env["BUS_INSTANCE_ID"] = self.instance_id
        self.agent_env["PATH"] = f"{BUS_BIN_DIR}:{self.agent_env.get('PATH', '')}"
        self.debug_log_path = debug_log_path or self.agent_env.get("AGENT_BRIDGE_DEBUG_LOG")
        self.stdin_fd: int | None = None
        self.stdout_fd: int | None = None
        self.master_fd: int | None = None
        self.child_pid: int | None = None
        self.active_request: dict[str, object] | None = None
        self.inbox_dir = AGENT_BUS_ROOT / "inbox" / channel / self.instance_id
        self.processed_dir = self.inbox_dir / "processed"

    def register(self) -> None:
        subprocess.run(
            [str(BUS_BIN_DIR / "bus"), "register"],
            env=self.agent_env,
            check=True,
            stdout=subprocess.DEVNULL,
        )
        self.processed_dir.mkdir(parents=True, exist_ok=True)

    def run(self) -> int:
        self.stdin_fd = sys.stdin.fileno()
        self.stdout_fd = sys.stdout.fileno()
        self.register()
        self.child_pid, self.master_fd = pty.fork()
        if self.child_pid == 0:
            os.execvpe(self.command[0], self.command, self.agent_env)

        old_tty = termios.tcgetattr(self.stdin_fd)
        tty.setraw(self.stdin_fd)
        os.set_blocking(self.stdin_fd, False)
        os.set_blocking(self.stdout_fd, True)
        os.set_blocking(self.master_fd, False)
        selector = selectors.DefaultSelector()
        selector.register(self.stdin_fd, selectors.EVENT_READ)
        selector.register(self.master_fd, selectors.EVENT_READ)
        signal.signal(signal.SIGWINCH, self._on_resize)
        self._resize_child()

        exit_code = 0
        try:
            while True:
                events = selector.select(timeout=0.1)
                for key, _ in events:
                    if key.fileobj == self.stdin_fd:
                        data = self._read_nonblocking(self.stdin_fd, 1024)
                        if not data:
                            continue
                        if self._should_treat_stdin_as_user_input(data):
                            self._debug(
                                "stdin-user-input "
                                + data.decode("utf-8", errors="backslashreplace").encode("unicode_escape").decode("ascii")
                            )
                            self._record_user_input(data, time.monotonic())
                        os.write(self.master_fd, data)
                        continue

                    data = self._read_nonblocking(self.master_fd, 4096)
                    if data is None:
                        continue
                    if data == b"":
                        return exit_code
                    self._write_all(self.stdout_fd, data)
                    chunk = data.decode("utf-8", errors="ignore")
                    self.buffer = (self.buffer + chunk)[-12000:]
                    self.last_output_at = time.monotonic()
                    if self.active_request is not None:
                        self.reply_buffer = (self.reply_buffer + chunk)[-24000:]
                    self._update_ready_state_from_buffer()

                now = time.monotonic()
                self._refresh_ready_candidate_from_buffer(now)
                if self.ready_candidate_at is not None and now - self.ready_candidate_at >= READY_STABILITY_SECONDS:
                    self._mark_ready(now)

                if self._should_flush_reply():
                    self._flush_reply()

                if self._can_inject_reply_reminder(now):
                    self._inject_reply_reminder()
                    self._clear_ready_state("reply-reminder")

                if self._can_inject_request(now):
                    message = self._next_message()
                    if message is not None:
                        blocked_until_ready = self._inject_message(message)
                        if blocked_until_ready:
                            self._clear_ready_state("request-injected")

                pid, status = os.waitpid(self.child_pid, os.WNOHANG)
                if pid == self.child_pid:
                    if os.WIFEXITED(status):
                        exit_code = os.WEXITSTATUS(status)
                    elif os.WIFSIGNALED(status):
                        exit_code = 128 + os.WTERMSIG(status)
                    return exit_code
        finally:
            selector.close()
            os.set_blocking(self.stdin_fd, True)
            os.set_blocking(self.master_fd, True)
            termios.tcsetattr(self.stdin_fd, termios.TCSADRAIN, old_tty)

    def _next_message(self) -> PendingMessage | None:
        for path in sorted(self.inbox_dir.glob("*.json")):
            payload = json.loads(path.read_text(encoding="utf-8"))
            self._debug(f"pending-message type={payload.get('type')} id={payload.get('id')}")
            return PendingMessage(path=path, payload=payload)
        return None

    def _inject_message(self, message: PendingMessage) -> bool:
        rendered = self._render_message(message.payload)
        request = message.payload.get("type") == "request"
        self._debug(f"inject-message type={message.payload.get('type')} id={message.payload.get('id')}")
        if request:
            self.active_request = message.payload
            self.reply_buffer = ""
            self.reply_candidate = None
            self.reply_candidate_at = None
            self.reply_retry_at = 0.0
            self.reply_reminder_sent = False
            self._debug(f"inject-request {message.payload.get('id')}")
        if request and self.profile == "codex":
            os.write(self.master_fd, b"\x15")
        os.write(self.master_fd, rendered.encode("utf-8"))
        if request:
            time.sleep(REQUEST_SUBMIT_DELAY_SECONDS)
            os.write(self.master_fd, b"\r")
        shutil.move(str(message.path), self.processed_dir / message.path.name)
        return request

    def _render_message(self, payload: dict[str, object]) -> str:
        message_type = str(payload.get("type") or "message").upper()
        request_id = str(payload.get("id") or "")
        sender = str(payload.get("from_name") or payload.get("from") or "unknown")
        body = str(payload.get("body") or "")
        lines = [
            "",
            f"[AGENT {message_type} {request_id} from {sender}]",
            body,
            "",
        ]
        if payload.get("type") == "request":
            lines.extend(REQUEST_REPLY_INSTRUCTION_LINES)
            lines.append("")
        rendered = "\n".join(lines)
        return rendered

    def _render_reply_reminder(self) -> str:
        request_id = ""
        if self.active_request is not None:
            request_id = str(self.active_request.get("id") or "")
        lines = [
            "",
            f"[AGENT REMINDER {request_id}]",
            *REPLY_REMINDER_BODY_LINES,
            "",
        ]
        return "\n".join(lines)

    def _inject_reply_reminder(self) -> None:
        request_id = ""
        if self.active_request is not None:
            request_id = str(self.active_request.get("id") or "")
        self._debug(f"inject-reply-reminder request_id={request_id}")
        os.write(self.master_fd, self._render_reply_reminder().encode("utf-8"))
        time.sleep(REQUEST_SUBMIT_DELAY_SECONDS)
        os.write(self.master_fd, b"\r")
        self.reply_reminder_sent = True

    def _flush_reply(self) -> None:
        if self.active_request is None:
            return
        reply = self._extract_reply_candidate()
        if not reply:
            return
        if time.monotonic() - self.last_output_at < REPLY_QUIESCENCE_SECONDS:
            return
        request_id = str(self.active_request.get("id") or "")
        recipient = str(self.active_request.get("from_name") or self.active_request.get("from") or "")
        self._debug(f"flush-reply request_id={request_id} recipient={recipient} body={reply!r}")
        try:
            subprocess.run(
                [str(BUS_BIN_DIR / "reply-message"), request_id, recipient, reply],
                env=self.agent_env,
                check=True,
                stdout=subprocess.DEVNULL,
            )
        except (subprocess.CalledProcessError, OSError) as exc:
            self.reply_retry_at = time.monotonic() + REPLY_RETRY_DELAY_SECONDS
            self._debug(f"flush-reply-failed request_id={request_id} error={exc!r}")
            return
        self._debug("flush-reply-sent")
        self.active_request = None
        self.reply_buffer = ""
        self.reply_candidate = None
        self.reply_candidate_at = None
        self.reply_retry_at = 0.0
        self.reply_reminder_sent = False
        self._mark_ready(time.monotonic())

    def _should_flush_reply(self) -> bool:
        if self.active_request is None:
            self.reply_candidate = None
            self.reply_candidate_at = None
            return False
        reply = self._extract_reply_candidate()
        if not reply:
            self.reply_candidate = None
            self.reply_candidate_at = None
            return False
        now = time.monotonic()
        if reply != self.reply_candidate:
            self.reply_candidate = reply
            self.reply_candidate_at = now
            return False
        if now < self.reply_retry_at:
            return False
        if now - self.last_output_at < REPLY_QUIESCENCE_SECONDS:
            return False
        if self.reply_candidate_at is None:
            return False
        return now - self.reply_candidate_at >= REPLY_QUIESCENCE_SECONDS

    def _extract_reply_candidate(self) -> str | None:
        clean = ANSI_PATTERN.sub("", self.reply_buffer)
        block_reply = _extract_bus_reply_block(clean)
        if block_reply is not None:
            if self.profile == "codex":
                return _clean_codex_block_reply(block_reply)
            if self.profile == "gemini":
                return _clean_gemini_block_reply(block_reply)
            if self.profile == "agent":
                return _clean_agent_block_reply(block_reply)
            return block_reply
        return _extract_bus_reply_marker(clean)

    def _debug(self, message: str) -> None:
        if not self.debug_log_path:
            return
        pathlib.Path(self.debug_log_path).parent.mkdir(parents=True, exist_ok=True)
        with open(self.debug_log_path, "a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {message}\n")

    def _read_nonblocking(self, fd: int, size: int) -> bytes | None:
        try:
            return os.read(fd, size)
        except BlockingIOError:
            return None

    def _clear_ready_state(self, reason: str = "cleared") -> None:
        if self.ready or self.ready_candidate_at is not None:
            self._debug(f"ready-cleared reason={reason}")
        self.ready = False
        self.ready_candidate_at = None
        self.ready_at = None

    def _record_user_input(self, _data: bytes, now: float) -> None:
        self.last_user_input_at = now
        self._clear_ready_state("user-input")

    def _should_treat_stdin_as_user_input(self, data: bytes) -> bool:
        if not data:
            return False
        # Arrow keys are real user input even though they're escape sequences
        if b"\x1b[A" in data or b"\x1b[B" in data or b"\x1b[C" in data or b"\x1b[D" in data:
            return True
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            return True
        stripped = TERMINAL_CONTROL_PATTERN.sub("", text)
        return bool(stripped)

    def _update_ready_state_from_buffer(self) -> None:
        if profile_ready(self.profile, self.buffer[-VISIBLE_TAIL_LENGTH:]):
            self._refresh_ready_candidate_from_buffer(time.monotonic())
            return
        if self.active_request is not None:
            self._clear_ready_state("agent-output")

    def _refresh_ready_candidate_from_buffer(self, now: float) -> None:
        if self.ready or self.ready_candidate_at is not None:
            return
        if not profile_ready(self.profile, self.buffer[-VISIBLE_TAIL_LENGTH:]):
            return
        self._debug("ready-candidate")
        self.ready_candidate_at = now

    def _mark_ready(self, now: float) -> None:
        if not self.ready:
            self._debug("ready")
        self.ready = True
        self.ready_candidate_at = None
        self.ready_at = now

    def _ready_for_injection(self, now: float) -> bool:
        if not self.ready:
            return False
        if self.last_user_input_at is None:
            return True
        if self.ready_at is None or self.ready_at < self.last_user_input_at:
            return False
        return now - self.ready_at >= USER_INPUT_COOLDOWN_SECONDS

    def _can_inject_request(self, now: float) -> bool:
        if self.active_request is not None:
            return False
        return self._ready_for_injection(now)

    def _can_inject_reply_reminder(self, now: float) -> bool:
        if self.active_request is None or self.reply_reminder_sent:
            return False
        if not self._ready_for_injection(now):
            return False
        if self._extract_reply_candidate() is not None:
            return False
        return now - self.last_output_at >= REPLY_QUIESCENCE_SECONDS

    def _write_all(self, fd: int, data: bytes) -> None:
        pending = data
        while pending:
            try:
                written = os.write(fd, pending)
            except BlockingIOError:
                time.sleep(0.01)
                continue
            pending = pending[written:]

    def _on_resize(self, _signum: int, _frame: object) -> None:
        self._resize_child()

    def _resize_child(self) -> None:
        if self.master_fd is None:
            return
        try:
            size = shutil.get_terminal_size()
            packed = termios.tcgetwinsize(self.stdin_fd)
            rows, cols = packed
        except Exception:
            rows, cols = 24, 80
        try:
            termios.tcsetwinsize(self.master_fd, (rows, cols))
        except Exception:
            _ = size


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agent-bridge")
    subparsers = parser.add_subparsers(dest="command", required=True)

    run = subparsers.add_parser("run")
    run.add_argument("--name")
    run.add_argument("--channel", required=True)
    run.add_argument("--profile")
    run.add_argument("--instance-id")
    run.add_argument("--debug", action="store_true")
    run.add_argument("--debug-log")
    run.add_argument("agent_command", nargs=argparse.REMAINDER)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command != "run":
        parser.error("unsupported command")

    command = list(args.agent_command)
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        parser.error("agent command is required after --")
    name, profile = infer_name_and_profile(command, args.name, args.profile)
    if not name:
        parser.error("unable to infer agent name; pass --name")
    if not profile:
        parser.error("unable to infer profile; pass --profile")
    debug_log_path = args.debug_log
    if args.debug and not debug_log_path:
        debug_log_path = f"/tmp/agent-bridge-{name}-{args.channel}.log"

    bridge = ManagedBridge(
        name=name,
        channel=args.channel,
        profile=profile,
        command=command,
        instance_id=args.instance_id,
        debug_log_path=debug_log_path,
    )
    return bridge.run()


if __name__ == "__main__":
    raise SystemExit(main())
