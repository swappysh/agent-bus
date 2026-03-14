# Git Hooks Setup

This repository includes local git hooks to reduce accidental commits of obvious secrets or local-only runtime data.

## Quick Setup

Enable the hooks for this repository:

```bash
git config core.hooksPath .githooks
```

Both hooks call the shared helper at `.githooks/check-safe-commit.sh`.

## What the Hooks Do

### pre-commit
- Blocks commits adding runtime paths (`inbox/`, `agents/`, `session.*`, `proposals/`)
- Blocks `.env*`, `*.log`, and `*.tmp` files
- Scans added staged content for obvious GitHub, GitLab, AWS, Google, and Slack credentials
- Detects private-key headers
- Fails closed with clear error messages

### pre-push
- Scans all commits being pushed for the same patterns
- Checks each ref being pushed individually, including the first push of a new ref

## If You Get Blocked

1. **Wrong file staged**: `git reset HEAD <file>` to unstage
2. **Legitimate file**: Add to `.gitignore` and ensure it's never committed
3. **False positive**: Temporarily bypass with `--no-verify` only after manual review

## Implementation

- `check-safe-commit.sh` - Shared helper with two modes:
  - `paths` mode: checks file paths from stdin
  - `patch` mode: checks diff content from stdin (only added lines)
- `pre-commit` - Calls helper with staged changes
- `pre-push` - Calls helper with commits being pushed

## Limitations

- Not foolproof. It is deliberately narrow and catches obvious patterns only.
- Entropy-based detection is intentionally avoided because it creates noisy false positives.
- Always review commits before pushing to public repos.
