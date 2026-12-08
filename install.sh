#!/usr/bin/env bash
# Install the model policy into another project.
#
#   ./install.sh /path/to/your-project [--force]
#
# Copies agents, hook, proxy, report, launcher and tests; merges .claude/settings.json;
# adds "@AGENTS.md" to CLAUDE.md and "logs/" to .gitignore. Existing files are kept
# unless --force is given. Safe to run again to update.
set -euo pipefail

src="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
dst="${1:-}"; force="${2:-}"
[ -n "$dst" ] && [ -d "$dst" ] || { echo "usage: $0 /path/to/project [--force]" >&2; exit 1; }
dst="$(cd "$dst" && pwd)"
[ "$src" = "$dst" ] && { echo "install.sh: target is this repo" >&2; exit 1; }

copy() {  # copy <relative path>
  local f="$1"
  mkdir -p "$dst/$(dirname "$f")"
  if [ -e "$dst/$f" ] && [ "$force" != "--force" ] && ! cmp -s "$src/$f" "$dst/$f"; then
    echo "  kept     $f (exists and differs; use --force to overwrite)"
  else
    cp -p "$src/$f" "$dst/$f"; echo "  copied   $f"
  fi
}

echo "Installing agent model policy into $dst"
for f in AGENTS.md .claude/agents/*.md .claude/hooks/run-tests.sh \
         tools/cost_proxy.py tools/cost_report.py bin/claude-or \
         tests/test_openrouter_policy.py tests/test_claude_code_agents.py; do
  (cd "$src" && for g in $f; do echo "$g"; done) | while read -r g; do copy "$g"; done
done

# Merge settings.json: add our env vars and hook without touching the rest.
python3 - "$src/.claude/settings.json" "$dst/.claude/settings.json" <<'PY'
import json, sys
from pathlib import Path
ours = json.loads(Path(sys.argv[1]).read_text())
path = Path(sys.argv[2])
theirs = json.loads(path.read_text()) if path.exists() else {}
for k, v in ours["env"].items():
    theirs.setdefault("env", {}).setdefault(k, v)
groups = theirs.setdefault("hooks", {}).setdefault("SubagentStop", [])
cmd = ours["hooks"]["SubagentStop"][0]["hooks"][0]["command"]
if not any(h.get("command") == cmd for g in groups for h in g.get("hooks", [])):
    groups.extend(ours["hooks"]["SubagentStop"])
path.write_text(json.dumps(theirs, indent=2) + "\n")
print("  merged   .claude/settings.json")
PY

touch "$dst/CLAUDE.md"
grep -qx '@AGENTS.md' "$dst/CLAUDE.md" || { printf '\n@AGENTS.md\n' >> "$dst/CLAUDE.md"; echo "  updated  CLAUDE.md"; }
touch "$dst/.gitignore"
grep -qx 'logs/' "$dst/.gitignore" || { echo 'logs/' >> "$dst/.gitignore"; echo "  updated  .gitignore"; }

cat <<MSG

Done. Next:
  export OPENROUTER_API_KEY=sk-or-...
  cd $dst && bin/claude-or
  python3 -m unittest -v tests/test_openrouter_policy.py tests/test_claude_code_agents.py
MSG
