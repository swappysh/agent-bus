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


AGENT_BUS_ROOT = pathlib.Path(os.environ.get("AGENT_BUS_ROOT", pathlib.Path.home() / ".agent-bus"))
READY_MARKERS = {
    "gemini": "Type your message or @path/to/file",
}
REQUEST_SUBMIT_DELAY_SECONDS = 0.05
VISIBLE_TAIL_LENGTH = 2000
ANSI_PATTERN = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
BOX_DRAWING_PATTERN = re.compile(r"^[\s▀▁▂▃▄▅▆▇█▉▊▋▌▍▎▏▐▔▕▖▗▘▙▚▛▜▝▞▟─━│┃┄┅┆┇┈┉┊┋┌┍┎┏┐┑┒┓└┕┖┗┘┙┚┛├┝┞┟┠┡┢┣┤┥┦┧┨┩┪┫┬┭┮┯┰┱┲┳┴┵┶┷┸┹┺┻┼┽┾┿╀╁╂╃╄╅╆╇╈╉╊╋╭╮╯╰╱╲╳╴╵╶╷╸╹╺╻╼╽╾╿]+$")


def profile_ready(profile: str, text: str) -> bool:
    marker = READY_MARKERS.get(profile)
    if not marker:
        raise ValueError(f"unsupported profile: {profile}")
    return marker in text


def extract_profile_reply(profile: str, text: str) -> str | None:
    if profile != "gemini":
        raise ValueError(f"unsupported profile: {profile}")

    text = ANSI_PATTERN.sub("", text)
    if "✦" not in text:
        return None
    candidate = text.split("✦", 1)[1]
    candidate = candidate.split(READY_MARKERS[profile], 1)[0]
    lines: list[str] = []
    for raw_line in candidate.splitlines():
        line = raw_line.rstrip()
        stripped = line.strip()
        if not stripped:
            continue
        if BOX_DRAWING_PATTERN.fullmatch(stripped):
            continue
        if re.match(r"^[⠁-⣿]\s", stripped):
            continue
        if stripped in {">", "!"} or stripped.startswith(">   Type your message") or stripped.startswith("!   Type your shell command"):
            continue
        if stripped.startswith("Automatically accept "):
            continue
        if stripped.startswith("shift+tab to accept edits"):
            continue
        if stripped.startswith("? for shortcuts"):
            continue
        lines.append(stripped)

    if not lines:
        return None
    return "\n".join(lines).strip()


@dataclass
class PendingMessage:
    path: pathlib.Path
    payload: dict[str, object]


class ManagedBridge:
    def __init__(self, name: str, channel: str, profile: str, command: Sequence[str], instance_id: str | None):
        self.name = name
        self.channel = channel
        self.profile = profile
        self.command = list(command)
        self.instance_id = instance_id or f"{name}-{channel}-managed"
        self.ready = False
        self.ready_candidate_at: float | None = None
        self.buffer = ""
        self.reply_buffer = ""
        self.agent_env = os.environ.copy()
        self.agent_env["AGENT_BUS_ROOT"] = str(AGENT_BUS_ROOT)
        self.agent_env["BUS_AGENT_NAME"] = name
        self.agent_env["BUS_CHANNEL"] = channel
        self.agent_env["BUS_INSTANCE_ID"] = self.instance_id
        self.agent_env["PATH"] = f"{AGENT_BUS_ROOT / 'bin'}:{self.agent_env.get('PATH', '')}"
        self.stdin_fd = sys.stdin.fileno()
        self.stdout_fd = sys.stdout.fileno()
        self.master_fd: int | None = None
        self.child_pid: int | None = None
        self.active_request: dict[str, object] | None = None
        self.inbox_dir = AGENT_BUS_ROOT / "inbox" / channel / self.instance_id
        self.processed_dir = self.inbox_dir / "processed"

    def register(self) -> None:
        subprocess.run(
            [str(AGENT_BUS_ROOT / "bin" / "bus"), "register"],
            env=self.agent_env,
            check=True,
            stdout=subprocess.DEVNULL,
        )
        self.processed_dir.mkdir(parents=True, exist_ok=True)

    def run(self) -> int:
        self.register()
        self.child_pid, self.master_fd = pty.fork()
        if self.child_pid == 0:
            os.execvpe(self.command[0], self.command, self.agent_env)

        old_tty = termios.tcgetattr(self.stdin_fd)
        tty.setraw(self.stdin_fd)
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
                        data = os.read(self.stdin_fd, 1024)
                        if not data:
                            continue
                        self.ready = False
                        self.ready_candidate_at = None
                        os.write(self.master_fd, data)
                        continue

                    data = os.read(self.master_fd, 4096)
                    if not data:
                        return exit_code
                    os.write(self.stdout_fd, data)
                    chunk = data.decode("utf-8", errors="ignore")
                    self.buffer = (self.buffer + chunk)[-12000:]
                    if self.active_request is not None:
                        self.reply_buffer = (self.reply_buffer + chunk)[-24000:]
                    if profile_ready(self.profile, self.buffer[-VISIBLE_TAIL_LENGTH:]):
                        self.ready_candidate_at = time.monotonic()

                if self.ready_candidate_at is not None and time.monotonic() - self.ready_candidate_at >= 0.05:
                    self.ready = True

                if self.active_request is not None and self.ready:
                    self._flush_reply()

                if self.ready and self.active_request is None:
                    message = self._next_message()
                    if message is not None:
                        self._inject_message(message)
                        self.ready = False
                        self.ready_candidate_at = None

                pid, status = os.waitpid(self.child_pid, os.WNOHANG)
                if pid == self.child_pid:
                    if os.WIFEXITED(status):
                        exit_code = os.WEXITSTATUS(status)
                    elif os.WIFSIGNALED(status):
                        exit_code = 128 + os.WTERMSIG(status)
                    return exit_code
        finally:
            selector.close()
            termios.tcsetattr(self.stdin_fd, termios.TCSADRAIN, old_tty)

    def _next_message(self) -> PendingMessage | None:
        for path in sorted(self.inbox_dir.glob("*.json")):
            payload = json.loads(path.read_text(encoding="utf-8"))
            return PendingMessage(path=path, payload=payload)
        return None

    def _inject_message(self, message: PendingMessage) -> None:
        rendered = self._render_message(message.payload)
        request = message.payload.get("type") == "request"
        if request:
            self.active_request = message.payload
            self.reply_buffer = ""
        os.write(self.master_fd, rendered.encode("utf-8"))
        if request:
            time.sleep(REQUEST_SUBMIT_DELAY_SECONDS)
            os.write(self.master_fd, b"\r")
        shutil.move(str(message.path), self.processed_dir / message.path.name)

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
            lines.append("Answer directly in plain text.")
            lines.append("The bridge will capture and route your response automatically.")
            lines.append("")
        rendered = "\n".join(lines)
        return rendered

    def _flush_reply(self) -> None:
        if self.active_request is None:
            return
        reply = extract_profile_reply(self.profile, self.reply_buffer)
        if not reply:
            return
        request_id = str(self.active_request.get("id") or "")
        recipient = str(self.active_request.get("from_name") or self.active_request.get("from") or "")
        subprocess.run(
            [str(AGENT_BUS_ROOT / "bin" / "reply-message"), request_id, recipient, reply],
            env=self.agent_env,
            check=True,
            stdout=subprocess.DEVNULL,
        )
        self.active_request = None
        self.reply_buffer = ""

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
    run.add_argument("--name", required=True)
    run.add_argument("--channel", required=True)
    run.add_argument("--profile", default="gemini")
    run.add_argument("--instance-id")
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

    bridge = ManagedBridge(
        name=args.name,
        channel=args.channel,
        profile=args.profile,
        command=command,
        instance_id=args.instance_id,
    )
    return bridge.run()


if __name__ == "__main__":
    raise SystemExit(main())
