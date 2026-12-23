#!/usr/bin/env bash
# Stop hook for cloud sessions: Claude may not finish while the fast checks fail.
# Exit 0 lets the session stop; exit 2 sends the output back to Claude to fix.
# Local sessions are left to each developer's own setup.
[ "${CLAUDE_CODE_REMOTE:-}" = "true" ] || exit 0
cd "${CLAUDE_PROJECT_DIR:-$(dirname "$0")/../..}" || exit 0

tries_file="${TMPDIR:-/tmp}/check.tries"
if out=$(bash scripts/check.sh --fast 2>&1); then
  rm -f "$tries_file"
  exit 0
fi

# Give up after three failures in a row so an impossible check cannot hang the
# session. CI still runs the full script on the pull request.
tries=$(( $(cat "$tries_file" 2>/dev/null || echo 0) + 1 ))
if [ "$tries" -ge 3 ]; then
  rm -f "$tries_file"
  exit 0
fi
echo "$tries" > "$tries_file"
{ echo "scripts/check.sh --fast failed (try $tries of 3). Fix it before finishing:"; echo "$out" | tail -n 60; } >&2
exit 2
