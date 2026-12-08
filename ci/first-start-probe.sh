#!/bin/sh
# Proof A of the first-start fix (8 Dec 2026), macOS and Linux: the same checks as first-start-probe.ps1 beside it
# (A1 initialize under 2,000 ms; A2 tools/list; A3 a call before the runtime: within 30 s, a set-up status that is
# not an error, or the client's own answer once the runtime came meanwhile; A4 the same
# call once it is there: the client's own answer; A5 ping after the hand-over; A6 the server ends with its input; A7 a
# warm second session: the same tools/list, byte for byte, and the same initialize but for the instructions). No model,
# no sign-in. The last line is "RESULT: PASS" or "RESULT: FAIL (<checks>)"; exit 0 on PASS.
#
# Usage: sh first-start-probe.sh <plugin folder> [code|codex|chat|all] [runs]
#   <plugin folder>  the folder holding scripts/theodore and .mcp.json, e.g. ~/.claude/plugins/cache/theodore/theodore/<version>
#   variant          code: as Claude Code starts it (scripts/theodore mcp --plugin-root <root>, CLAUDE_CODE_ENTRYPOINT set,
#                    client "claude-code"); codex: sh scripts/theodore mcp --for codex (client "codex-mcp-client");
#                    chat: the Claude app (no CLAUDE_CODE_ENTRYPOINT, client "claude-ai"); all (default): the three
#   runs             fresh-home runs per variant (default 1; each downloads Theodore's runtime again)
# Environment: PROBE_LOG (default $TMPDIR/theodore-first-start-probe-<time>.log), PROBE_HOME_BASE (where each run's
# fresh THEODORE_HOME is made; default a new folder in $TMPDIR; the real ~/.theodore is never touched),
# PROBE_READY_TIMEOUT (s, default 900), PROBE_INIT_TIMEOUT (s, default 120: the baseline on 0.5.31 shows its real time).
# Times are in ms where perl or GNU date gives them, else whole seconds * 1000.

set -u
ROOT=${1:?usage: sh first-start-probe.sh <plugin folder> [code|codex|chat|all] [runs]}
VARIANT=${2:-all}
RUNS=${3:-1}
ROOT=$(CDPATH= cd -- "$ROOT" && pwd -P) || exit 2
[ -f "$ROOT/scripts/theodore" ] || { echo "no scripts/theodore in $ROOT" >&2; exit 2; }
STAMP=$(date +%Y%m%d-%H%M%S)
TMP=${TMPDIR:-/tmp}
LOG=${PROBE_LOG:-$TMP/theodore-first-start-probe-$STAMP.log}
BASE=${PROBE_HOME_BASE:-$TMP/theodore-first-start-probe-$STAMP}
READY_TIMEOUT=${PROBE_READY_TIMEOUT:-900}
INIT_TIMEOUT=${PROBE_INIT_TIMEOUT:-120}
mkdir -p "$BASE" || exit 2
FAILED=

ms() {
  t=$(date +%s%3N 2>/dev/null)
  case "$t" in ''|*[!0-9]*) t=$(perl -MTime::HiRes=time -e 'printf "%d", time * 1000' 2>/dev/null) ;; esac
  case "$t" in ''|*[!0-9]*) t=$(( $(date +%s) * 1000 )) ;; esac
  printf '%s' "$t"
}
say() { printf '%s %s\n' "$(date +%H:%M:%S)" "$1" | tee -a "$LOG"; }
check() { # name ok(0|1) detail
  if [ "$2" = 0 ]; then say "PASS $1: $3"; else say "FAIL $1: $3"; FAILED="$FAILED; $1"; fi
}
sha() { if command -v shasum >/dev/null 2>&1; then shasum -a 256; else sha256sum; fi | cut -c1-16; }

# One server, as the host starts it: input from a pipe (a FIFO this shell holds open), output to a file.
start_server() { # kind home
  W=$2/.probe-$$-$(ms)
  mkdir -p "$W" && mkfifo "$W/in" || exit 2
  case "$1" in
    code) ( cd "$2" && CLAUDE_CODE_ENTRYPOINT=cli CLAUDE_PLUGIN_ROOT=$ROOT THEODORE_HOME=$2 exec "$ROOT/scripts/theodore" mcp --plugin-root "$ROOT" ) ;;
    codex) ( cd "$ROOT" && unset CLAUDE_CODE_ENTRYPOINT && THEODORE_HOME=$2 exec sh ./scripts/theodore mcp --for codex ) ;;
    chat) ( cd "$2" && unset CLAUDE_CODE_ENTRYPOINT && CLAUDE_PLUGIN_ROOT=$ROOT THEODORE_HOME=$2 exec "$ROOT/scripts/theodore" mcp --plugin-root "$ROOT" ) ;;
  esac < "$W/in" > "$W/out" 2> "$W/err" &
  SERVER=$!
  exec 3> "$W/in"
  T0=$(ms)
}
send() { printf '%s\n' "$1" >&3; }
# The answer to id within timeout s: its line in ANSWER, ms since the server started in AT; false when none came.
answer() { # id timeout
  deadline=$(( $(date +%s) + $2 ))
  while :; do
    ANSWER=$(grep -m 1 "^{\"jsonrpc\":\"2.0\",\"id\":$1," "$W/out" 2>/dev/null)
    if [ -n "$ANSWER" ]; then AT=$(( $(ms) - T0 )); return 0; fi
    [ "$(date +%s)" -lt "$deadline" ] || return 1
    kill -0 "$SERVER" 2>/dev/null || { ANSWER=$(grep -m 1 "^{\"jsonrpc\":\"2.0\",\"id\":$1," "$W/out" 2>/dev/null); [ -n "$ANSWER" ] && return 0; return 1; }
    sleep 0.05 2>/dev/null || sleep 1
  done
}
stop_server() {
  exec 3>&-
  n=0
  while kill -0 "$SERVER" 2>/dev/null && [ "$n" -lt 300 ]; do sleep 0.1 2>/dev/null || sleep 1; n=$((n + 1)); done
  if kill -0 "$SERVER" 2>/dev/null; then kill "$SERVER" 2>/dev/null; ENDED=1; else ENDED=0; fi
  wait "$SERVER" 2>/dev/null; CODE=$?
}
ready() { # home
  rt=$(cat "$1/runtime/current.txt" 2>/dev/null) && cv=$(cat "$1/client/current.txt" 2>/dev/null) &&
    [ -x "$1/runtime/$rt/python/bin/python3" ] && [ -f "$1/client/$cv/__main__.py" ]
}
result_of() { printf '%s' "$1" | sed 's/^{"jsonrpc":"2.0","id":[^,]*,"result"://'; }
first_text() { printf '%s' "$1" | sed -n 's/.*"text":"\([^"]*\).*/\1/p' | sed 's/\\n.*//' | cut -c1-160; }

say "first-start probe: plugin $ROOT, variant $VARIANT, runs $RUNS, log $LOG"
say "plugin version: $(sed -n 's/.*"version": *"\([^"]*\)".*/\1/p' "$ROOT/.claude-plugin/plugin.json" | head -n 1); $(uname -srm)"
case "$VARIANT" in all) KINDS="code codex chat" ;; code|codex|chat) KINDS=$VARIANT ;; *) echo "unknown variant $VARIANT" >&2; exit 2 ;; esac
for kind in $KINDS; do
  case "$kind" in code) client=claude-code ;; codex) client=codex-mcp-client ;; *) client=claude-ai ;; esac
  case "$kind" in code) call='{"name":"theodore","arguments":{"args":["version"]}}' ;; *) call='{"name":"theodore","arguments":{"action":"check"}}' ;; esac
  init='{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"'$client'","version":"probe"}}}'
  run=1
  while [ "$run" -le "$RUNS" ]; do
    name="$kind run $run"
    home=$BASE/run-$kind-$run
    mkdir -p "$home"
    say "=== $name (THEODORE_HOME $home)"
    start_server "$kind" "$home"
    send "$init"
    if ! answer 1 "$INIT_TIMEOUT"; then
      check "$name A1 initialize" 1 "no answer in $INIT_TIMEOUT s"; stop_server; say "  stderr: $(tail -c 1500 "$W/err")"; run=$((run + 1)); continue
    fi
    INIT=$ANSWER
    instructions=$(printf '%s' "$INIT" | sed -n 's/.*"instructions":"\(.*\)"}}$/\1/p')
    [ "$AT" -lt 2000 ]; check "$name A1 initialize" $? "$AT ms; instructions ${#instructions} chars: $(printf '%s' "$instructions" | cut -c1-80)"
    send '{"jsonrpc":"2.0","method":"notifications/initialized"}'
    sent=$(( $(ms) - T0 ))
    send '{"jsonrpc":"2.0","id":2,"method":"tools/list"}'
    if answer 2 30; then
      LIST=$(result_of "$ANSWER")
      check "$name A2 tools/list" 0 "$((AT - sent)) ms after it was sent; tools $(printf '%s' "$LIST" | grep -o '{"name":"[a-z]*"' | sed 's/.*:"//; s/"$//' | tr '\n' ',' ); sha256 $(printf '%s' "$LIST" | sha)"
    else LIST=; check "$name A2 tools/list" 1 "no answer in 30 s"; fi
    if ! ready "$home"; then
      sent=$(( $(ms) - T0 ))
      send '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":'"$call"'}'
      if answer 3 60; then
        # The responder's answer (a set-up status) is never an error; once the runtime came during the wait, the answer
        # is the client's own (signed out: its sign-in status), which this check takes as it is.
        took=$((AT - sent)); bad=0 by="the client's own answer"
        case "$(first_text "$ANSWER")" in "THEODORE SETUP_"*)
          by="the set-up's status"; case "$ANSWER" in *'"isError":true'*) bad=1 ;; esac ;; esac
        [ "$took" -le 30000 ] || bad=1
        check "$name A3 call before ready" "$bad" "$took ms, $by; $(first_text "$ANSWER")"
      else check "$name A3 call before ready" 1 "no answer in 60 s"; fi
    else say "  A3 skipped: the runtime was there before the first call"; fi
    deadline=$(( $(date +%s) + READY_TIMEOUT ))
    while ! ready "$home" && [ "$(date +%s)" -lt "$deadline" ]; do sleep 1; done
    say "  runtime's first part there after $(( $(ms) - T0 )) ms"
    sent=$(( $(ms) - T0 ))
    send '{"jsonrpc":"2.0","id":4,"method":"tools/call","params":'"$call"'}'
    if answer 4 120; then
      case "$(first_text "$ANSWER")" in "THEODORE SETUP_"*) bad=1 ;; *) bad=0 ;; esac
      check "$name A4 call after ready" "$bad" "$((AT - sent)) ms; $(first_text "$ANSWER")"
    else check "$name A4 call after ready" 1 "no answer in 120 s"; fi
    send '{"jsonrpc":"2.0","id":5,"method":"ping"}'
    answer 5 30; check "$name A5 ping after the hand-over" $? ""
    stop_server
    check "$name A6 ends with its input" "$ENDED" "exit $CODE"
    [ -s "$W/err" ] && say "  stderr: $(tail -c 1500 "$W/err")"
    # A7: the next session, warm
    start_server "$kind" "$home"
    send "$init"
    if answer 1 60; then WINIT=$ANSWER; else WINIT=; fi
    send '{"jsonrpc":"2.0","method":"notifications/initialized"}'
    send '{"jsonrpc":"2.0","id":2,"method":"tools/list"}'
    if answer 2 30; then WLIST=$(result_of "$ANSWER"); else WLIST=; fi
    stop_server
    if [ -n "$WINIT" ] && [ -n "$WLIST" ] && [ -n "$LIST" ]; then
      [ "$WLIST" = "$LIST" ]; check "$name A7 warm tools/list equals the first" $? "warm sha256 $(printf '%s' "$WLIST" | sha), first $(printf '%s' "$LIST" | sha)"
      strip() { printf '%s' "$1" | sed 's/,"instructions":".*"}}$/}}/'; }
      [ "$(strip "$WINIT")" = "$(strip "$INIT")" ]; check "$name A7 warm initialize equals the first but for instructions" $? "warm initialize in $AT ms"
    else check "$name A7 warm session" 1 "no answer"; fi
    for f in first-start.log client.log; do
      if [ -f "$home/logs/$f" ]; then say "  --- $f (last 40 lines)"; tail -n 40 "$home/logs/$f" | sed 's/^/  | /' | tee -a "$LOG"; fi
    done
    run=$((run + 1))
  done
done
if [ -z "$FAILED" ]; then say "RESULT: PASS"; exit 0; fi
say "RESULT: FAIL (${FAILED#; })"
exit 1
