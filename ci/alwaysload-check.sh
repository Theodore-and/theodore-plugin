#!/bin/sh
# No-model check that a Claude Code version accepts the plugin's server entry with "alwaysLoad": true: the macOS and
# Linux form of alwaysload-check.ps1 beside it, which says what is checked and why. Last line: RESULT: PASS|FAIL.
#
# Usage: sh alwaysload-check.sh <plugin folder> <claude command> [<claude command> ...]
#   e.g. sh alwaysload-check.sh ~/.claude/plugins/cache/theodore/theodore/0.5.32 claude "npx -y @anthropic-ai/claude-code@2.1.98"
# (npx downloads the version it names: on a rig only, never on the release Mac.)
set -u
ROOT=$(CDPATH= cd -- "${1:?usage: sh alwaysload-check.sh <plugin folder> <claude command>...}" && pwd -P) || exit 2
shift
[ $# -gt 0 ] || { echo "name at least one claude command" >&2; exit 2; }
WORK=$(mktemp -d "${TMPDIR:-/tmp}/theodore-alwaysload-XXXXXX") || exit 2
LOG=${CHECK_LOG:-$WORK/check.log}
THEODORE_HOME=$WORK/theodore-home
export THEODORE_HOME
FAILED=
say() { printf '%s\n' "$1" | tee -a "$LOG"; }
say "alwaysLoad check: plugin $ROOT; log $LOG"
i=0
for cc in "$@"; do
  i=$((i + 1))
  config=$WORK/config-$i project=$WORK/project-$i
  mkdir -p "$config" "$project"
  printf '{"enableAllProjectMcpServers": true}\n' > "$config/settings.json"
  run() { ( cd "$project" && CLAUDE_CONFIG_DIR=$config sh -c "$1" 2>&1 ); }
  say "=== $cc"
  say "version: $(run "$cc --version")"
  plugin=$(run "$cc --plugin-dir \"$ROOT\" mcp list")
  say "--plugin-dir mcp list:"; say "$plugin"
  printf '%s' "$plugin" | grep -q '^plugin:theodore:theodore:.*Connected' && plugin_ok=1 || plugin_ok=0
  cat > "$project/.mcp.json" <<EOF
{"mcpServers": {"theodore": {"command": "$ROOT/scripts/theodore", "args": ["mcp", "--plugin-root", "$ROOT"], "alwaysLoad": true}}}
EOF
  project_out=$(run "$cc mcp list")
  say "project .mcp.json mcp list:"; say "$project_out"
  printf '%s' "$project_out" | grep -q '^theodore:.*Connected' && project_ok=1 || project_ok=0
  validate=$(run "$cc plugin validate \"$ROOT\"")
  say "plugin validate:"; say "$validate"
  printf '%s\n%s\n%s' "$plugin" "$project_out" "$validate" | grep -qi alwaysload && named=1 || named=0
  if { [ "$plugin_ok" = 1 ] || [ "$project_ok" = 1 ]; } && [ "$named" = 0 ]; then verdict=PASS; else verdict=FAIL; FAILED="$FAILED; $cc"; fi
  say "$verdict $cc: as a plugin $plugin_ok, in .mcp.json $project_ok, alwaysLoad named in a message $named"
done
if [ -z "$FAILED" ]; then say "RESULT: PASS"; exit 0; fi
say "RESULT: FAIL (${FAILED#; })"
exit 1
