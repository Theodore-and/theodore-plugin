#!/usr/bin/env bash
# The test of the gate's timing-issues job (an issue per failure of the report-only timing row, deduplicated per test),
# run through the job's own script, read from gate-jobs.yml, against gh-standin.sh (the same files in the three
# repositories; each repository's tests run it):
#   timing-issues.test.sh <repository root> <owner label>
# Exit 0 when every case holds; each case that does not says so.
set -uo pipefail
root=${1:?repository root} owner=${2:?owner label}
jobs_file="$root/.github/workflows/gate-jobs.yml"
failed=0
fail() { echo "FAIL: $*" >&2; failed=1; }

# the job's script: the run block of its step "Open or comment on an issue per timing failure"
script=$(awk '/- name: Open or comment on an issue per timing failure/ { on = 1; next }
  on == 1 && /^ *run: \|$/ { on = 2; next }
  on == 2 { if ($0 != "" && $0 !~ /^          /) exit; print substr($0, 11) }' "$jobs_file")
[ -n "$script" ] || { echo "FAIL: no timing-issues script in $jobs_file" >&2; exit 1; }
grep -q "^          TIMING_OWNER: $owner\$" "$jobs_file" || fail "the step's TIMING_OWNER is not $owner"

slug=o/r sha=$(printf 'a%.0s' $(seq 40))
work=$(mktemp -d) || exit 1
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/bin"
cp "$root/.github/ci/gh-standin.sh" "$work/bin/gh" && chmod 755 "$work/bin/gh"
name_of() { printf '%s' "$1" | sed 's|[^A-Za-z0-9._/-]|_|g'; }
OPEN_EP="repos/$slug/issues?state=open&labels=timing&per_page=100"
owner_ep="repos/$slug/labels/$(jq -rn --arg s "$owner" '$s | @uri')"

setup() { # <case>: a fresh answer folder, $api; no open issue, both labels there
  api="$work/$1"; mkdir -p "$api/temp/timing-report"
  put "$OPEN_EP" '[]'; put "repos/$slug/labels/timing" '{"name":"timing"}'; put "$owner_ep" "{\"name\":\"$owner\"}"
}
put() { mkdir -p "$(dirname "$api/$(name_of "$1").json")"; printf '%s' "$2" > "$api/$(name_of "$1").json"; }
records() { printf '%s\n' "$@" > "$api/temp/timing-report/records.jsonl"; }
run_job() { # the job's script: $code, $posted, $out
  PATH="$work/bin:$PATH" GH_STANDIN="$api" GITHUB_REPOSITORY=$slug GITHUB_RUN_ID=7 GITHUB_SHA=$sha \
    GITHUB_SERVER_URL=https://github.com RUNNER_TEMP="$api/temp" TIMING_OWNER="$owner" bash -e -c "$script" > "$api/out" 2>&1
  code=$?
  posted=$(cat "$api/posted" 2>/dev/null)
  out=$(cat "$api/out")
}
opened() { printf '%s\n' "$posted" | grep -c "^repos/$slug/issues labels\[\]=timing labels\[\]=$owner title=" ; }
commented() { printf '%s\n' "$posted" | grep -c "^repos/$slug/issues/[0-9]*/comments body=" ; }

A=test_mod.Case.test_a B=test_mod.Case.test_b
# 1. two tests failed (one twice: subtests), no open issue: one issue each, with the test, the value, the bound, the run
setup first
records "{\"test\":\"$A\",\"measured\":0.4123,\"bound\":0.3,\"unit\":\"s\",\"factor\":1}" \
  "{\"test\":\"$A\",\"measured\":0.5,\"bound\":0.3,\"unit\":\"s\",\"factor\":1}" \
  "{\"test\":\"$B\",\"measured\":1.25,\"bound\":1,\"unit\":\"s\",\"factor\":1}"
run_job
{ [ "$code" = 0 ] && [ "$(opened)" = 2 ] && [ "$(commented)" = 0 ]; } || fail "two failed tests, none open: two issues, no comment (exit $code; $out)"
printf '%s\n' "$posted" | grep -q "title=timing: $A body=" || fail "the issue's title is 'timing: <test id>'"
for want in "- Test: \`$A\`" "- Measured: 0.412 s" "- Bound: 0.3 s" "- Run: https://github.com/$slug/actions/runs/7" "- Commit: $sha"; do
  printf '%s\n' "$posted" | grep -qF -- "$want" || fail "the issue says '$want'"
done
printf '%s\n' "$posted" | grep -q "0.5 s" && fail "one issue per test: the first record of a test only"

# 2. the same test fails again while its issue is open: a comment on it, no second issue; a pull request does not count
setup again
put "$OPEN_EP" "[{\"number\":12,\"title\":\"timing: $A\"},{\"number\":13,\"title\":\"timing: $B\",\"pull_request\":{}}]"
records "{\"test\":\"$A\",\"measured\":0.45,\"bound\":0.3,\"unit\":\"s\"}" "{\"test\":\"$B\",\"measured\":2,\"bound\":1,\"unit\":\"s\"}"
run_job
{ [ "$code" = 0 ] && [ "$(commented)" = 1 ] && [ "$(opened)" = 1 ]; } || fail "A open: a comment on #12; B's only match a pull request: one issue (exit $code; $out)"
printf '%s\n' "$posted" | grep -q "^repos/$slug/issues/12/comments body=Failed again" || fail "the comment is on #12"
printf '%s\n' "$posted" | grep -q "title=timing: $B body=" || fail "B gets its own issue"

# 3. the labels are made when the repository has none
setup labels
rm -f "$api/$(name_of "repos/$slug/labels/timing").json" "$api/$(name_of "$owner_ep").json"
records "{\"test\":\"$A\",\"measured\":0.45,\"bound\":0.3,\"unit\":\"s\"}"
run_job
{ [ "$code" = 0 ] && printf '%s\n' "$posted" | grep -q "^repos/$slug/labels name=timing color=" \
  && printf '%s\n' "$posted" | grep -q "^repos/$slug/labels name=$owner color="; } || fail "missing labels are made (exit $code; $out)"

# 4. a record written by the commit's code is data: no mention, no backquote, no new line, no command in the issue
setup hostile
records '{"test":"x @someone `$(touch /tmp/pwned-timing)` y\nz","measured":"$(id)","bound":null}' 'not json at all'
run_job
{ [ "$code" = 0 ] && [ "$(opened)" = 1 ]; } || fail "a hostile record: one issue (exit $code; $out)"
printf '%s\n' "$posted" | grep -q '@someone' && fail "a mention reached the issue"
printf '%s\n' "$posted" | grep "title=" | grep -q '`' && fail "a backquote reached the title"
printf '%s\n' "$posted" | grep -qF -- "- Measured: not measured" || fail "a value that is not a number is 'not measured'"
[ -e /tmp/pwned-timing ] && { rm -f /tmp/pwned-timing; fail "a record ran a command"; }

# 5. the row failed with no record (it did not start, say): one issue for the row
setup none
run_job
{ [ "$code" = 0 ] && [ "$(opened)" = 1 ] && printf '%s\n' "$posted" | grep -q "title=timing: the timing row (no test record)"; } \
  || fail "no record: one issue for the row (exit $code; $out)"

# 6. the open issues cannot be read: nothing is opened (never a second issue), the job fails
setup unreadable
printf '403\n403\n' > "$api/$(name_of "$OPEN_EP").fail"
records "{\"test\":\"$A\",\"measured\":0.45,\"bound\":0.3,\"unit\":\"s\"}"
run_job
{ [ "$code" != 0 ] && [ "$(opened)" = 0 ] && [ "$(commented)" = 0 ]; } || fail "open issues unreadable: nothing posted, a failure (exit $code; $out)"

[ "$failed" = 0 ] && echo "timing issues: every case holds"
exit "$failed"
