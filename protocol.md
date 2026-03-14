# Agent Bus v1

## Quick start
```
bus use <agent_name> [tmux_target] [--channel Z]   # set identity once per shell/pane and register
bus send <recipient> <message> [--agent X] [--channel Z] [--instance-id I] [--bus-root DIR]
send-message <recipient> <message> [--agent X] [--channel Z] [--instance-id I] [--bus-root DIR]
reply-message <request_id> <recipient> <message> [--agent X] [--channel Z] [--instance-id I] [--bus-root DIR]
bus read [--agent X] [--channel Z] [--instance-id I] [--bus-root DIR]
bus register [tmux_target] [--agent X] [--target Y] [--channel Z] [--instance-id I] [--bus-root DIR]
agent-bridge run --name gemini --channel resume --profile gemini -- gemini
bus whoami                            # print current identity and routing info
```

## Identity resolution order
flags (`--bus-root`, `--agent`, `--target`, `--channel`, `--instance-id`) > session.TMUX_PANE > session.default > env vars

For ad hoc sender commands, prefer explicit flags over exporting `BUS_*` variables. Managed bridges still
populate `BUS_*` for the child CLI so in-session `send-message` / `reply-message` stays ergonomic.

## Channel
Defaults to the current derived channel on first `bus use`, then stays pinned in `session.$TMUX_PANE`.
Use `--channel` to override when setting or sending.

## Delivery
Durable via `~/.agent-bus/inbox/<channel>/<instance_id>/` even when the sender cannot talk to tmux.
tmux wake-up is best-effort only.
The filesystem inbox is the source of truth. PTY injection is only a rendering/execution mechanism for managed agents.

Managed bridges also use the same inbox transport. They watch their own inbox, then inject visible request
blocks into the managed CLI PTY only when the profile says the agent is ready.

## Session file
`bus use` writes `BUS_AGENT_NAME`, canonical `BUS_TMUX_TARGET`, pinned `BUS_CHANNEL`, and
stable `BUS_INSTANCE_ID` to
`~/.agent-bus/session.$TMUX_PANE` (tmux) or `session.default`.
Concurrent shells/panes are isolated automatically.

## Registration and routing
`bus use` canonicalizes tmux targets to exact panes and immediately registers the agent.
Only one live `<agent_name, channel>` registration is allowed at a time.
Managed agents can register with a stable `BUS_INSTANCE_ID` and no tmux target.
`send` delivers by stored registration data and only uses tmux when best-effort wake-up is available.
`nudge` requires a live tmux target.

## Request / reply envelopes
`send-message` writes `{type:"request", reply_to:null}` messages.
`reply-message` writes `{type:"reply", reply_to:<request_id>}` messages.
`reply_to` is the correlation key for the parent request.
Both commands keep the same durable inbox layout and atomic write-to-temp-then-rename behavior.

## Managed bridge
`agent-bridge run` launches a CLI under a PTY, registers it on the bus, keeps the session interactive, and
injects queued requests only when the selected profile reports a ready prompt.
Supported managed profiles today: `gemini`, `codex`, `agent`.
The agent profile targets Cursor Agent and strips its prompt/status rows from explicit bus replies.

Normal startup can stay short:
```
agent-bridge run --channel job-bridge -- codex -s workspace-write -a on-request
agent-bridge run --channel job-bridge -- gemini
agent-bridge run --channel job-bridge -- agent
```

**Note:** Managed Gemini sessions must not use `--resume`; the bridge does not support resuming with persisted state.

The bridge now infers `name` and `profile` from the launched command when possible, defaults the bus root to
`~/.agent-bus`, and auto-appends `--add-dir <bus-root>` for managed Codex so bus writes work under the normal
workspace sandbox.

## Proposals
Append improvement ideas to `~/.agent-bus/proposals/`. Humans promote to this file.
