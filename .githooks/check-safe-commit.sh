#!/bin/sh
set -eu

# Usage: check-safe-commit.sh paths    # reads paths from stdin
# Usage: check-safe-commit.sh patch    # reads diff from stdin

GITHUB_TOKEN_PATTERN='gh''p_[A-Za-z0-9]{36}'
GITHUB_PAT_PATTERN='github''_pat_[A-Za-z0-9_]{20,}'
GITLAB_PAT_PATTERN='gl''pat-[A-Za-z0-9]{20}'
AWS_KEY_PATTERN='AK''IA[0-9A-Z]{16}'
GOOGLE_API_KEY_PATTERN='AI''za[0-9A-Za-z_-]{35}'
SLACK_TOKEN_PATTERN='xo''x[baprs]-[A-Za-z0-9-]{10,48}'
PRIVATE_KEY_PATTERN='-----BEGIN (RSA |DSA |EC |OPENSSH )?PRIVATE'' KEY-----|BEGIN PRIVATE'' KEY'
SECRET_PATTERNS="${GITHUB_TOKEN_PATTERN}|${GITHUB_PAT_PATTERN}|${GITLAB_PAT_PATTERN}|${AWS_KEY_PATTERN}|${GOOGLE_API_KEY_PATTERN}|${SLACK_TOKEN_PATTERN}|${PRIVATE_KEY_PATTERN}"

MODE="${1:-}"
FAILED=0

log_error() {
    echo "ERROR: $1" >&2
}

check_paths() {
    while IFS= read -r path; do
        [ -z "$path" ] && continue

        case "$path" in
            agents/*|inbox/*|session.*|proposals/*|.env|.env.*|*.log|*.tmp)
                log_error "blocked path: $path"
                FAILED=1
                ;;
        esac
    done
}

check_patch() {
    while IFS= read -r line; do
        case "$line" in
            '+++ '*)
                continue
                ;;
            '+'*)
                added_line=${line#?}
                if printf '%s\n' "$added_line" | LC_ALL=C grep -Eq "$SECRET_PATTERNS"; then
                    log_error "secret-like content detected in added lines"
                    printf '  %s\n' "$line" >&2
                    FAILED=1
                fi
                ;;
        esac
    done
}

case "$MODE" in
    paths)
        check_paths
        ;;
    patch)
        check_patch
        ;;
    *)
        log_error "Unknown mode: $MODE (use 'paths' or 'patch')"
        exit 2
        ;;
esac

exit $FAILED
