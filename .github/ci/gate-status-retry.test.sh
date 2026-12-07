#!/usr/bin/env bash
# The test of the bounded retry of GitHub API reads (gr_api in gate-status.sh's shared lines), run through the gate's
# status job itself, its script read from gate-jobs.yml, against gh-standin.sh (the same file in the three
# repositories; each repository's tests run it):
#   gate-status-retry.test.sh <repository root> <GATE_REPO>
# Exit 0 when every case holds; each case that does not says so.
set -uo pipefail
root=${1:?repository root} repo=${2:?GATE_REPO}
jobs_file="$root/.github/workflows/gate-jobs.yml"
gs="$root/.github/ci/gate-status.sh"
failed=0
fail() { echo "FAIL: $*" >&2; failed=1; }

# 5 tries in all, the waits between them under a minute (about 2 minutes at most with the reads)
waits=$(grep -o 'GR_API_WAITS:-[0-9 ]*' "$gs" | head -n 1 | sed 's/GR_API_WAITS:-//')
set -- $waits
[ "$#" = 4 ] || fail "4 waits (5 tries), not $#: $waits"
total=0; for w in $waits; do total=$((total + w)); done
[ "$total" -le 60 ] || fail "the waits add up to $total s, over 60"

# the status job's script: the run block of its step "Each row from its job's conclusion"
script=$(awk '/- name: Each row from its job.s conclusion/ { on = 1; next }
  on == 1 && /^ *run: \|$/ { on = 2; next }
  on == 2 { if ($0 != "" && $0 !~ /^          /) exit; print substr($0, 11) }' "$jobs_file")
[ -n "$script" ] || { echo "FAIL: no status job script in $jobs_file" >&2; exit 1; }
env_block() { awk -v k="  $1: |" '$0 == k { on = 1; next } on && !/^    [^ ]/ { on = 0 } on { sub(/^ +/, ""); print }' "$jobs_file"; }
JOB_ROWS=$(env_block JOB_ROWS) REQUIRED_PARTS=$(env_block REQUIRED_PARTS)
labels=$(printf '%s\n' "$JOB_ROWS" | awk -F'|' 'NF > 1 { n = split($2, l, " "); for (i = 1; i <= n; i++) print l[i] }' | sort -u)
[ -n "$labels" ] && [ -n "$REQUIRED_PARTS" ] || { echo "FAIL: no JOB_ROWS or REQUIRED_PARTS in $jobs_file" >&2; exit 1; }

slug=o/r sha=$(printf 'a%.0s' $(seq 40)) jsha=$(printf 'b%.0s' $(seq 40)) msha=$(printf 'c%.0s' $(seq 40))
blob=$(printf 'd%.0s' $(seq 40))
work=$(mktemp -d) || exit 1
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/bin"
cp "$root/.github/ci/gh-standin.sh" "$work/bin/gh" && chmod 755 "$work/bin/gh"
JOBS_EP="repos/$slug/actions/runs/7/jobs?filter=all&per_page=100"
name_of() { printf '%s' "$1" | sed 's|[^A-Za-z0-9._/-]|_|g'; }

# A run of the gate at <sha>, every job of JOB_ROWS a success: the stamp is green when every read answers.
setup() { # <case>: a fresh answer folder, $api
  api="$work/$1"; mkdir -p "$api"
  put() { mkdir -p "$(dirname "$api/$(name_of "$1").json")"; printf '%s' "$2" > "$api/$(name_of "$1").json"; }
  put "repos/$slug/actions/runs?head_sha=$sha&per_page=100" '{"workflow_runs":[{"id":7,"path":".github/workflows/gate.yml"}]}'
  put "repos/$slug/actions/runs/7" "{\"path\":\".github/workflows/gate.yml\",\"head_sha\":\"$sha\",\"event\":\"push\",\"referenced_workflows\":[{\"path\":\"$slug/.github/workflows/gate-jobs.yml@refs/heads/main\",\"ref\":\"refs/heads/main\",\"sha\":\"$jsha\"}]}"
  put "repos/$slug/commits?sha=main&path=.github/workflows/gate.yml&per_page=100" "[{\"sha\":\"$msha\"}]"
  put "repos/$slug/contents/.github/workflows/gate.yml?ref=$msha" "{\"sha\":\"$blob\"}"
  put "repos/$slug/contents/.github/workflows/gate.yml?ref=$sha" "{\"sha\":\"$blob\"}"
  put "repos/$slug/contents/.github/workflows/gate-jobs.yml?ref=$jsha" "$(cat "$jobs_file")"
  put "repos/$slug/contents/.github/workflows/gate-jobs.yml?ref=main" "$(cat "$jobs_file")"
  put "repos/$slug/commits/$sha/statuses?per_page=100" '[]'
  put "$JOBS_EP" "$(printf '%s\n' "$JOB_ROWS" | jq -R -s 'split("\n") | map(select(length > 0) | split("|")[0])
    | {jobs: map({name: ("gate / " + .), run_attempt: 1, conclusion: "success"})}')"
}
fails_first() { printf '%s\n' "$@" > "$api/$(name_of "$JOBS_EP").fail"; } # the job list's first reads fail so
run_job() { # the status job, with no wait between tries: $code, $posted, $tries (reads of the job list)
  PATH="$work/bin:$PATH" GH_STANDIN="$api" GR_API_WAITS="0 0 0 0" GITHUB_REPOSITORY=$slug GITHUB_RUN_ID=7 \
    GITHUB_RUN_ATTEMPT=1 GITHUB_SHA=$sha GITHUB_SERVER_URL=https://github.com RUNNER_TEMP="$api/temp" GATE_REPO=$repo \
    JOB_ROWS="$JOB_ROWS" REQUIRED_PARTS="$REQUIRED_PARTS" bash -e -c "$script" > "$api/out" 2>&1
  code=$?
  posted=$(cat "$api/posted" 2>/dev/null)
  tries=$(grep -cxF "$JOBS_EP" "$api/calls" 2>/dev/null)
}
stamped() { printf '%s\n' "$posted" | grep -q "state=success context=gate/$repo description=checks green"; }
unreadable() { printf '%s\n' "$posted" | grep -q "state=failure context=gate/$repo description=NOT green at ${sha:0:12}: jobs API unreadable"; }
rows_once() { # every row posted once, a success
  local l n
  for l in $labels; do
    n=$(printf '%s\n' "$posted" | grep -cF "state=success context=gate/$repo/$l description=")
    [ "$n" = 1 ] || { echo "row $l posted $n times"; return 1; }
  done
}

setup clean; run_job
{ [ "$code" = 0 ] && stamped && rows_once >/dev/null && [ "$tries" = 2 ]; } \
  || fail "every read answers: green, each row once, two reads of the job list (exit $code, $tries reads)"

setup always-502; fails_first 502 502 502 502 502 502 502 502; run_job
{ [ "$code" = 1 ] && unreadable && ! stamped && [ "$tries" = 5 ]; } \
  || fail "502 every time: no stamp, a red 'jobs API unreadable', 5 tries (exit $code, $tries reads)"

setup 502-then-200; fails_first 502; run_job
{ [ "$code" = 0 ] && stamped && ! unreadable && rows_once >/dev/null && [ "$tries" = 3 ]; } \
  || fail "a 502, then 200: green, each row once (exit $code, $tries reads)"

setup partial-502-then-200; fails_first "502 partial"; run_job
{ [ "$code" = 0 ] && stamped && rows_once >/dev/null && [ "$tries" = 3 ]; } \
  || fail "a read cut off by a 502 after a page, then 200: green, each row once, nothing merged (exit $code, $tries reads; $(rows_once))"

setup network-then-200; fails_first net net; run_job
{ [ "$code" = 0 ] && stamped && [ "$tries" = 4 ]; } \
  || fail "two lost connections, then 200: green (exit $code, $tries reads)"

setup 403; fails_first 403 403 403 403 403 403; run_job
{ [ "$code" = 1 ] && unreadable && ! stamped && [ "$tries" = 1 ]; } \
  || fail "a 403: no stamp, a red 'jobs API unreadable', no second try (exit $code, $tries reads)"

[ "$failed" = 0 ] && echo "gate-status retry: every case holds"
exit "$failed"
