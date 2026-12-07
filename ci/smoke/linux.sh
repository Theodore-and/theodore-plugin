#!/usr/bin/env bash
# smoke-linux (pipeline design A.3), run by .github/workflows/staging-smoke.yml on a fresh Linux runner:
#   1. install: the environment's install.sh (its sha256 checked against /install.sha256) with a one-time code for the
#      smoke account (canary on production) into an empty THEODORE_HOME; client and plugin are the candidate;
#   2. sign-in: the code redeemed by the installer; status says signed in; doctor --json exits 0;
#   3. one deck build: the committed fixture ci/smoke/deck/ through the engine's build verbs (when present);
#   4. routing probe: the routing block in CLAUDE_CONFIG_DIR/CLAUDE.md; `theodore mcp` answers initialize and
#      tools/list with the plugin's tools.
# Prints versions and exit codes only (public logs).
#   TARGET_ENV=staging|production EXPECT=<version> SMOKE_CODE_TOKEN=... ROLE=smoke|canary ci/smoke/linux.sh
source "$(dirname "$0")/../release/lib.sh"
origins "${TARGET_ENV:?}"
EXPECT="${EXPECT:?}"
work="${RUNNER_TEMP:-$(mktemp -d)}/smoke"
mkdir -p "$work"
export THEODORE_HOME="$work/home" CLAUDE_CONFIG_DIR="$work/claude" CLAUDE_CODE_SESSION_ID=smoke-1
mkdir -p "$CLAUDE_CONFIG_DIR"
t0=$(date +%s)

# 1. install
[ -n "${SMOKE_CODE_TOKEN:-}" ] || die "no SMOKE_CODE_TOKEN in this job"
code="$(printf 'Authorization: Bearer %s\n' "$SMOKE_CODE_TOKEN" | curl --silent --fail --max-time 30 -H @- -H 'Content-Type: application/json' \
  --data "{\"role\":\"${ROLE:-smoke}\"}" "$PUBLIC/api/release/smoke-code" | jq -r '.code // empty')" || die "the smoke-code route refused"
[ -n "$code" ] || die "the smoke-code route answered no code"
echo "::add-mask::$code"
curl --silent --fail --max-time 60 -o "$work/install.sh" "$PUBLIC/install.sh" || die "GET $PUBLIC/install.sh failed"
curl --silent --fail --max-time 30 "$PUBLIC/install.sha256" | grep -q "$(sha256_of "$work/install.sh")" || die "install.sh does not match /install.sha256"
sh "$work/install.sh" --code "$code" >"$work/install.log" 2>&1 || { tail -n 3 "$work/install.log" | grep -E '^[A-Z_]+:' >&2 || true; die "install.sh failed"; }
unset code
T="$THEODORE_HOME/bin/theodore"
status="$("$T" status --json 2>/dev/null)" || die "status --json failed"
client="$(jq -r .client_version <<<"$status")"; plugin="$(jq -r .plugin_version <<<"$status")"
[ "$client" = "$EXPECT" ] || die "1. client $client, expected $EXPECT"
[ "$plugin" = "$EXPECT" ] || die "1. plugin $plugin, expected $EXPECT"
t1=$(date +%s)
note "1. installed client $client, plugin $plugin, engine $(jq -r .engine <<<"$status") ($((t1 - t0)) s)"

# 2. sign-in
[ "$(jq -r .signed_in <<<"$status")" = true ] || die "2. not signed in after the installer redeemed the code"
"$T" doctor --json >/dev/null 2>&1 || die "2. doctor --json exited $?"
note "2. signed in; doctor OK"

# 3. one deck build
if [ -x "$(dirname "$0")/deck/run.sh" ]; then
  "$(dirname "$0")/deck/run.sh" "$T" "$work/deck" || die "3. the one-slide build failed"
  note "3. one-slide deck built"
else
  echo "::warning::3. deck build not run: ci/smoke/deck/run.sh is not written yet (stub)"
fi
t2=$(date +%s)

# 4. routing probe
grep -q '<!-- theodore:begin -->' "$CLAUDE_CONFIG_DIR/CLAUDE.md" 2>/dev/null || die "4. no routing block in CLAUDE_CONFIG_DIR/CLAUDE.md"
tools="$(printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"smoke","version":"1"}}}' \
  '{"jsonrpc":"2.0","method":"notifications/initialized"}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' | timeout 60 "$T" mcp 2>/dev/null | jq -r 'select(.id == 2) | .result.tools[].name' | sort | tr '\n' ' ')"
for want in pptx guide; do case " $tools " in *" $want "*) ;; *) die "4. theodore mcp tools/list lacks $want (has: $tools)" ;; esac; done
note "4. routing block present; mcp tools: $tools"
summary "smoke $TARGET_ENV $EXPECT: install $((t1 - t0)) s, deck $((t2 - t1)) s, total $(( $(date +%s) - t0 )) s"
