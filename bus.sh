AGENT_BUS_ROOT="${AGENT_BUS_ROOT:-$HOME/.agent-bus}"

_bus_channel() {
  if [ -n "${BUS_CHANNEL:-}" ]; then
    printf '%s\n' "$BUS_CHANNEL"
    return
  fi
  local root
  root=$(git rev-parse --show-toplevel 2>/dev/null) || {
    printf 'default\n'
    return
  }
  basename "$root"
}

_bus_slug() {
  printf '%s' "$1" | tr -cs '[:alnum:]' '-'
}

_bus_target_info() {
  local target info count
  target="${1:-${TMUX_PANE:-}}"
  [ -n "$target" ] || return 1
  command -v tmux >/dev/null 2>&1 || return 1

  case "$target" in
    %*)
      tmux list-panes -a -F '#{session_name}:#{window_name}.#{pane_index}|#{pane_id}' 2>/dev/null |
        awk -F'|' -v pane_id="$target" '$2 == pane_id { print; found = 1; exit } END { exit found ? 0 : 1 }'
      ;;
    *:*.*)
      tmux list-panes -a -F '#{session_name}:#{window_name}.#{pane_index}|#{pane_id}' 2>/dev/null |
        awk -F'|' -v pane_target="$target" '$1 == pane_target { print; found = 1; exit } END { exit found ? 0 : 1 }'
      ;;
    *:*)
      info=$(tmux list-panes -t "$target" -F '#{session_name}:#{window_name}.#{pane_index}|#{pane_id}' 2>/dev/null) || return 1
      count=$(printf '%s\n' "$info" | sed '/^$/d' | wc -l | tr -d ' ')
      [ "$count" -eq 1 ] || {
        echo "ambiguous tmux target: $target" >&2
        return 1
      }
      printf '%s\n' "$info"
      ;;
    *)
      echo "tmux target must be a pane id or session:window[.pane]" >&2
      return 1
      ;;
  esac
}

_bus_canonical_target() {
  local info
  info=$(_bus_target_info "$1") || return 1
  printf '%s\n' "${info%%|*}"
}

_bus_pane_id_for_target() {
  local info
  info=$(_bus_target_info "$1") || return 1
  printf '%s\n' "${info#*|}"
}

_bus_target_exists() {
  [ -n "${1:-}" ] || return 1
  _bus_target_info "$1" >/dev/null 2>&1
}

_bus_instance_id_for_target() {
  local agent_name tmux_target
  agent_name="$1"
  tmux_target="$2"
  [ -n "$agent_name" ] || { echo 'BUS_AGENT_NAME is required' >&2; return 1; }
  [ -n "$tmux_target" ] || { echo 'Set BUS_TMUX_TARGET or BUS_INSTANCE_ID' >&2; return 1; }
  printf '%s-%s\n' "$agent_name" "$(_bus_slug "$tmux_target")"
}

_bus_instance_id() {
  [ -n "${BUS_AGENT_NAME:-}" ] || { echo 'BUS_AGENT_NAME is required' >&2; return 1; }
  if [ -n "${BUS_INSTANCE_ID:-}" ]; then
    printf '%s\n' "$BUS_INSTANCE_ID"
    return
  fi
  _bus_instance_id_for_target "$BUS_AGENT_NAME" "${BUS_TMUX_TARGET:-}"
}

_bus_find_recipient() {
  local recipient channel mode file name file_channel file_instance tmux_target canonical_target match match_key match_keys key candidates
  recipient="$1"
  channel="$2"
  mode="${3:-deliver}"
  [ -n "$recipient" ] || { echo 'recipient is required' >&2; return 1; }
  [ -n "$channel" ] || { echo 'channel is required' >&2; return 1; }
  match=''
  match_key=''
  match_keys=''
  candidates=''
  for file in "$AGENT_BUS_ROOT"/agents/*.json; do
    [ -f "$file" ] || continue
    file_instance=$(jq -r '.instance_id' "$file")
    name=$(jq -r '.name' "$file")
    file_channel=$(jq -r '.channel' "$file")
    [ "$name" = "$recipient" ] || continue
    [ "$file_channel" = "$channel" ] || continue

    tmux_target=$(jq -r '.tmux_target // empty' "$file")
    key="instance:$file_instance"
    if [ -n "$tmux_target" ]; then
      canonical_target=$(_bus_canonical_target "$tmux_target" 2>/dev/null || true)
      if [ "$mode" = "wake" ]; then
        [ -n "$canonical_target" ] || continue
        key="target:$canonical_target"
      elif [ -n "$canonical_target" ]; then
        key="target:$canonical_target"
      fi
    fi

    case " $match_keys " in
      *" $key "*) continue ;;
    esac
    match_keys="$match_keys $key"

    if [ -z "$match" ]; then
      match="$file"
      match_key="$key"
      continue
    fi

    if [ -z "$candidates" ]; then
      candidates="$match_key, $key"
    else
      candidates="$candidates, $key"
    fi
  done

  [ -n "$match" ] || {
    echo "no recipient named $recipient in channel $channel" >&2
    return 1
  }
  [ -z "$candidates" ] || {
    echo "multiple recipients named $recipient in channel $channel: $candidates" >&2
    return 1
  }
  printf '%s\n' "$match"
}

_bus_write_message() {
  local channel from_instance from_name to_instance to_name body message_type reply_to dir ts id tmp
  channel="$1"
  from_instance="$2"
  from_name="$3"
  to_instance="$4"
  to_name="$5"
  body="$6"
  message_type="$7"
  reply_to="$8"
  dir="$AGENT_BUS_ROOT/inbox/$channel/$to_instance"
  mkdir -p "$dir"
  ts=$(date -u +%FT%TZ)
  id="$(printf '%s-%s' "$ts" "$RANDOM" | tr -cd '[:alnum:]-')"
  tmp=$(mktemp "$dir/.${id}.XXXXXX") || return 1
  jq -n \
    --arg id "$id" \
    --arg ts "$ts" \
    --arg from "$from_instance" \
    --arg from_name "$from_name" \
    --arg to "$to_instance" \
    --arg to_name "$to_name" \
    --arg body "$body" \
    --arg type "$message_type" \
    --arg reply_to "$reply_to" \
    '{id:$id,ts:$ts,from:$from,from_name:$from_name,to:$to,to_name:$to_name,body:$body,type:$type,reply_to:(if $reply_to == "" then null else $reply_to end)}' > "$tmp" || {
      rm -f "$tmp"
      return 1
    }
  mv "$tmp" "$dir/$id.json" || {
    rm -f "$tmp"
    return 1
  }
  printf '%s\n' "$id"
}

_bus_wake_target() {
  local target prompt
  target="$1"
  prompt="$2"
  [ -n "$target" ] || return 0
  tmux send-keys -t "$target" "$prompt" >/dev/null 2>&1 || true
  sleep 0.5
  tmux send-keys -t "$target" "" Enter >/dev/null 2>&1 || true
}

bus_register() {
  local channel raw_target tmux_target instance_id tmp target_file file file_instance name file_channel existing_target existing_canonical matched_target
  channel=$(_bus_channel) || return 1
  raw_target="${1:-${BUS_TMUX_TARGET:-}}"
  instance_id="${BUS_INSTANCE_ID:-}"
  matched_target=''
  if [ -n "$raw_target" ]; then
    tmux_target=$(_bus_canonical_target "$raw_target") || {
      echo "unable to resolve tmux target: ${raw_target:-<current-pane>}" >&2
      return 1
    }
  else
    tmux_target=''
    [ -n "$instance_id" ] || {
      echo 'Set BUS_TMUX_TARGET or BUS_INSTANCE_ID' >&2
      return 1
    }
  fi

  mkdir -p "$AGENT_BUS_ROOT/agents"
  for file in "$AGENT_BUS_ROOT"/agents/*.json; do
    [ -f "$file" ] || continue
    file_instance=$(jq -r '.instance_id' "$file")
    name=$(jq -r '.name' "$file")
    file_channel=$(jq -r '.channel' "$file")
    [ "$name" = "$BUS_AGENT_NAME" ] || continue
    [ "$file_channel" = "$channel" ] || continue

    existing_target=$(jq -r '.tmux_target // empty' "$file")
    if [ -n "$existing_target" ]; then
      existing_canonical=$(_bus_canonical_target "$existing_target" 2>/dev/null || true)
      if [ "$existing_canonical" = "$tmux_target" ]; then
        if [ -z "$matched_target" ]; then
          instance_id="$file_instance"
          matched_target=1
        elif [ "$file_instance" != "$instance_id" ]; then
          rm -f "$file"
        fi
        continue
      fi
      if ! _bus_target_exists "$existing_target"; then
        rm -f "$file"
        continue
      fi
      echo "agent $BUS_AGENT_NAME is already registered in channel $channel at $existing_canonical" >&2
      return 1
    fi

    if [ -n "$instance_id" ] && [ "$file_instance" = "$instance_id" ]; then
      matched_target=1
      continue
    fi
    echo "agent $BUS_AGENT_NAME is already registered in channel $channel" >&2
    return 1
  done

  [ -n "$instance_id" ] || instance_id=$(_bus_instance_id_for_target "$BUS_AGENT_NAME" "$tmux_target") || return 1
  BUS_INSTANCE_ID="$instance_id"
  export BUS_INSTANCE_ID
  target_file="$AGENT_BUS_ROOT/agents/$instance_id.json"
  mkdir -p "$AGENT_BUS_ROOT/inbox/$channel/$instance_id"
  tmp=$(mktemp "$AGENT_BUS_ROOT/agents/.${instance_id}.XXXXXX") || return 1
  jq -n \
    --arg instance_id "$instance_id" \
    --arg name "$BUS_AGENT_NAME" \
    --arg channel "$channel" \
    --arg tmux_target "$tmux_target" \
    --arg registered_at "$(date -u +%FT%TZ)" \
    '{instance_id:$instance_id,name:$name,channel:$channel,tmux_target:(if $tmux_target == "" then null else $tmux_target end),registered_at:$registered_at}' > "$tmp" &&
    mv "$tmp" "$AGENT_BUS_ROOT/agents/$instance_id.json"
}

bus_send_typed() {
  local recipient body channel from_instance from_name match to_instance tmux_target message_type reply_to message_id
  recipient="$1"
  message_type="$2"
  reply_to="$3"
  shift 3
  body="$*"
  [ -n "$recipient" ] || { echo 'usage: bus_send_typed <agent_name> <type> <reply_to> <message>' >&2; return 1; }
  [ -n "$message_type" ] || { echo 'message type is required' >&2; return 1; }
  [ -n "$body" ] || { echo 'message is required' >&2; return 1; }
  channel=$(_bus_channel) || return 1
  from_instance=$(_bus_instance_id) || return 1
  from_name="${BUS_AGENT_NAME:-$from_instance}"
  match=$(_bus_find_recipient "$recipient" "$channel" deliver) || return 1
  to_instance=$(jq -r '.instance_id' "$match")
  tmux_target=$(jq -r '.tmux_target // empty' "$match")
  message_id=$(_bus_write_message "$channel" "$from_instance" "$from_name" "$to_instance" "$recipient" "$body" "$message_type" "$reply_to") || return 1
  echo "→ sent $message_type to $to_instance ($message_id)"
  [ -z "$tmux_target" ] || _bus_wake_target "$tmux_target" "run: bus read — then action the latest message from $from_instance"
}

bus_send() {
  local recipient
  recipient="$1"
  shift
  bus_send_typed "$recipient" "message" "" "$@"
}

bus_send_message() {
  local recipient
  recipient="$1"
  shift
  bus_send_typed "$recipient" "request" "" "$@"
}

bus_reply_message() {
  local request_id recipient
  request_id="$1"
  recipient="$2"
  shift 2
  [ -n "$request_id" ] || { echo 'usage: bus_reply_message <request_id> <recipient> <message>' >&2; return 1; }
  [ -n "$recipient" ] || { echo 'usage: bus_reply_message <request_id> <recipient> <message>' >&2; return 1; }
  bus_send_typed "$recipient" "reply" "$request_id" "$@"
}

bus_nudge() {
  local recipient channel match target
  recipient="$1"
  [ -n "$recipient" ] || { echo "usage: bus nudge <recipient>" >&2; return 1; }
  channel=$(_bus_channel) || return 1
  match=$(_bus_find_recipient "$recipient" "$channel" wake) || return 1
  target=$(jq -r '.tmux_target // empty' "$match")
  [ -n "$target" ] || { echo "$recipient has no tmux_target registered" >&2; return 1; }
  _bus_wake_target "$target" "run: bus read — then action the latest message"
  echo "nudged $recipient ($target)"
}

bus_read() {
  local channel instance_id dir processed file
  channel=$(_bus_channel) || return 1
  instance_id=$(_bus_instance_id) || return 1
  dir="$AGENT_BUS_ROOT/inbox/$channel/$instance_id"
  processed="$dir/processed"
  [ -d "$dir" ] || return 0
  mkdir -p "$processed"
  for file in $(ls "$dir"/*.json 2>/dev/null | sort); do
    [ -f "$file" ] || continue
    jq -r '"\(.ts) [\(.type // "message")]\(.reply_to // "" | if . == "" then "" else " reply_to=" + . end) \(.from_name // .from): \(.body)"' "$file"
    mv "$file" "$processed/"
  done
}

bus_whoami() {
  local channel pane_id
  channel=$(_bus_channel) || return 1
  printf 'agent=%s\n' "${BUS_AGENT_NAME:-}"
  printf 'channel=%s\n' "$channel"
  printf 'tmux_target=%s\n' "${BUS_TMUX_TARGET:-}"
  if pane_id=$(_bus_pane_id_for_target "${BUS_TMUX_TARGET:-}"); then
    printf 'pane_id=%s\n' "$pane_id"
  fi
  printf 'instance_id=%s\n' "$(_bus_instance_id 2>/dev/null || true)"
  [ -n "${BUS_SESSION_FILE:-}" ] && printf 'session_file=%s\n' "$BUS_SESSION_FILE"
}
