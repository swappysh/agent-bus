# Agent Bus v1

## Quick start
```
bus use <agent_name> [tmux_target] [--channel Z]   # set identity once per shell/pane and register
bus send <recipient> <message>        # send a message
bus read                              # read your inbox
bus register [tmux_target]           # (re)register with current channel
bus whoami                            # print current identity and routing info
```

## Identity resolution order
flags (--agent, --target, --channel) > session.TMUX_PANE > session.default > env vars

## Channel
Defaults to the current derived channel on first `bus use`, then stays pinned in `session.$TMUX_PANE`.
Use `--channel` to override when setting or sending.

## Delivery
Durable via `~/.agent-bus/inbox/<channel>/<instance_id>/` even when the sender cannot talk to tmux.
tmux wake-up is best-effort only.

## Session file
`bus use` writes `BUS_AGENT_NAME`, canonical `BUS_TMUX_TARGET`, pinned `BUS_CHANNEL`, and
stable `BUS_INSTANCE_ID` to
`~/.agent-bus/session.$TMUX_PANE` (tmux) or `session.default`.
Concurrent shells/panes are isolated automatically.

## Registration and routing
`bus use` canonicalizes tmux targets to exact panes and immediately registers the agent.
Only one live `<agent_name, channel>` registration is allowed at a time.
`send` delivers by stored registration data and only uses tmux when best-effort wake-up is available.
`nudge` requires a live tmux target.

## Proposals
Append improvement ideas to `~/.agent-bus/proposals/`. Humans promote to this file.
