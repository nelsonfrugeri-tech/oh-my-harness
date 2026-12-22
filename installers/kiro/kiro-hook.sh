#!/usr/bin/env bash
# Kiro adapter for the portable hooks in core/hooks/.
#
# Usage: kiro-hook.sh <kb-pointer|kb-write-guard|quality-gate>
#
# Kiro CLI v3 sends {hook_event_name, cwd, session_id, tool_name, tool_input} on stdin, with native
# tool ids (execute_bash, fs_write, fs_append, str_replace, mcp_<server>_<tool>) and native input
# fields (fs_write/str_replace use `path`). The core hooks keep one canonical contract
# (tool_name Bash|Write|Edit|mcp__github__create_pull_request, tool_input.file_path|command) and
# answer with {"hookSpecificOutput":{"permissionDecision":...}}. This wrapper maps the input to the
# canonical contract and maps a `deny` decision to Kiro's documented block: exit 2 with the reason
# on stderr, which Kiro returns to the model. `allow`/`ask` are dropped on purpose so a hook can
# never relax the user's permissions.yaml. Anything the wrapper cannot interpret defers (exit 0),
# except the knowledge-base guard, whose core already denies on unparseable input.
set -uo pipefail

HOOK="${1:-}"
HOOKS_DIR="$(cd "$(dirname "$0")" && pwd)"
# Installed layout: ~/.kiro/omh/hooks/kiro-hook.sh and ~/.kiro/omh/source -> repository root.
CORE="${OMH_SOURCE:-$HOOKS_DIR/../source}/core/hooks"

case "$HOOK" in
  kb-pointer|kb-write-guard|quality-gate) ;;
  *) printf 'kiro-hook: hook desconhecido: %s\n' "$HOOK" >&2; exit 0 ;;
esac
[ -x "$CORE/$HOOK.sh" ] || exit 0

PAYLOAD="$(cat)"

if [ "$HOOK" = "kb-pointer" ]; then
  # SessionStart: Kiro injects stdout into the context; the payload already carries cwd.
  printf '%s' "$PAYLOAD" | "$CORE/kb-pointer.sh"
  exit 0
fi

command -v python3 >/dev/null 2>&1 || exit 0

MAPPED="$(printf '%s' "$PAYLOAD" | python3 -c '
import json, sys
hook = sys.argv[1]
try:
    payload = json.load(sys.stdin)
except ValueError:
    payload = {}
tool = payload.get("tool_name") or ""
data = payload.get("tool_input") or {}
if hook == "kb-write-guard":
    payload["tool_name"] = "Edit" if tool == "str_replace" else "Write"
    payload["tool_input"] = {"file_path": data.get("path") or data.get("file_path")}
elif tool == "execute_bash":
    payload["tool_name"] = "Bash"
    payload["tool_input"] = {"command": data.get("command") or ""}
elif tool == "mcp_github_create_pull_request":
    payload["tool_name"] = "mcp__github__create_pull_request"
else:
    sys.exit(0)
print(json.dumps(payload))
' "$HOOK")"
[ -n "$MAPPED" ] || exit 0

OUT="$(printf '%s' "$MAPPED" | "$CORE/$HOOK.sh")"
[ -n "$OUT" ] || exit 0
REASON="$(printf '%s' "$OUT" | python3 -c '
import json, sys
try:
    out = json.load(sys.stdin).get("hookSpecificOutput") or {}
except ValueError:
    sys.exit(0)
if out.get("permissionDecision") == "deny":
    print(out.get("permissionDecisionReason") or "Bloqueado pelo oh-my-harness.")
')"
[ -n "$REASON" ] || exit 0
printf '%s\n' "$REASON" >&2
exit 2
