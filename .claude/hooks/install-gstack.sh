#!/usr/bin/env bash
# Installs gstack (https://github.com/garrytan/gstack) with every skill pack
# so all gstack slash commands are available in Claude Code cloud sessions.
# Runs on SessionStart; does nothing on local machines or when already installed.
set -u
[ "${CLAUDE_CODE_REMOTE:-}" = "true" ] || exit 0

GSTACK_DIR="$HOME/.claude/skills/gstack"
LOG="/tmp/gstack-install.log"

if [ -x "$GSTACK_DIR/setup" ] && [ -e "$HOME/.claude/skills/office-hours" ] && [ -e "$HOME/.claude/skills/retro" ]; then
  exit 0
fi

{
  mkdir -p "$HOME/.claude/skills"
  if [ ! -d "$GSTACK_DIR/.git" ]; then
    git clone --single-branch --depth 1 https://github.com/garrytan/gstack.git "$GSTACK_DIR"
  fi
  cd "$GSTACK_DIR" && ./setup --yes --pack full --no-plan-tune-hooks --no-browser
} >"$LOG" 2>&1 || {
  echo "gstack install failed; see $LOG" >&2
  exit 0
}
echo "gstack installed (all skill packs). Browser-based skills need cdn.playwright.dev allowed in the environment's network settings."
