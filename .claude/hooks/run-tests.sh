#!/usr/bin/env bash
# SubagentStop hook: after a subagent that changed files finishes, run the project's
# tests. On failure, exit 2 so Claude Code sends the output back to the subagent,
# which must fix the problem before it can finish.
#
# Override the detected command with AGENT_POLICY_TEST_CMD, e.g. "npm run test:unit".
# Set AGENT_POLICY_SKIP_TESTS=1 to turn the hook off.
set -uo pipefail

input=$(cat)
field() { python3 -c 'import json,sys; print(json.loads(sys.argv[1]).get(sys.argv[2], ""))' "$input" "$1" 2>/dev/null; }

[ "${AGENT_POLICY_SKIP_TESTS:-}" = "1" ] && exit 0
# Second stop after we already blocked once: don't loop forever.
[ "$(field stop_hook_active)" = "True" ] && exit 0
# Read-only agents change nothing.
case "$(field agent_type)" in code-reviewer|architect|Explore|Plan) exit 0 ;; esac

cd "${CLAUDE_PROJECT_DIR:-.}" || exit 0
# Nothing changed in the working tree: nothing to test.
if git rev-parse --is-inside-work-tree >/dev/null 2>&1 && [ -z "$(git status --porcelain)" ]; then
  exit 0
fi

cmd="${AGENT_POLICY_TEST_CMD:-}"
if [ -z "$cmd" ]; then
  if [ -f package.json ] && grep -q '"test"[[:space:]]*:' package.json; then cmd="npm test --silent"
  elif [ -f composer.json ] && grep -q '"test"[[:space:]]*:' composer.json; then cmd="composer test"
  elif [ -f go.mod ]; then cmd="go test ./..."
  elif [ -f Cargo.toml ]; then cmd="cargo test --quiet"
  elif { [ -f pyproject.toml ] || [ -f pytest.ini ] || [ -f setup.cfg ]; } && command -v pytest >/dev/null; then cmd="pytest -q"
  elif [ -d tests ] && ls tests/test_*.py >/dev/null 2>&1; then cmd="python3 -m unittest discover -s tests -q"
  else exit 0  # no test suite found
  fi
fi

out=$(bash -c "$cmd" 2>&1)
status=$?
[ $status -eq 0 ] && exit 0

{
  echo "Tests failed after your changes (\`$cmd\`, exit $status). Fix them before finishing,"
  echo "or begin your reply with 'ESCALATE: <reason>' if the fix is beyond your task."
  echo "$out" | tail -60
} >&2
exit 2
