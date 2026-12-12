#!/usr/bin/env bash
# The test of reuse by inputs (gate_reused in gate-status.sh's shared lines), run through the gate's status job itself,
# its script read from gate-jobs.yml, against gh-standin.sh (the same file in the three repositories; each repository's
# tests run it):
#   gate-status-reuse.test.sh <repository root> <GATE_REPO>
# A run of the gate at A in which one job did not run (the plan job left it out); an earlier run of the gate at B passed
# it. The rows of that job are posted as reused, and A is green, only when every input of the rows is the same object at
# A and B, B's run is the gate at main with main's gate-jobs.yml, and B has no test-failure mark for them.
# Exit 0 when every case holds; each case that does not says so.
set -uo pipefail
root=${1:?repository root} repo=${2:?GATE_REPO}
jobs_file="$root/.github/workflows/gate-jobs.yml"
failed=0
fail() { echo "FAIL: $*" >&2; failed=1; }

# the status job's script: the run block of its step "Each row from its job's conclusion"
script=$(awk '/- name: Each row from its job.s conclusion/ { on = 1; next }
  on == 1 && /^ *run: \|$/ { on = 2; next }
  on == 2 { if ($0 != "" && $0 !~ /^          /) exit; print substr($0, 11) }' "$jobs_file")
[ -n "$script" ] || { echo "FAIL: no status job script in $jobs_file" >&2; exit 1; }
env_block() { awk -v k="  $1: |" '$0 == k { on = 1; next } on && !/^    [^ ]/ { on = 0 } on { sub(/^ +/, ""); print }' "${2:-$jobs_file}"; }
JOB_ROWS=$(env_block JOB_ROWS) REQUIRED_PARTS=$(env_block REQUIRED_PARTS)
[ -n "$JOB_ROWS" ] && [ -n "$REQUIRED_PARTS" ] || { echo "FAIL: no JOB_ROWS or REQUIRED_PARTS in $jobs_file" >&2; exit 1; }
# the job left out: the first in JOB_ROWS; its rows
skipped=$(printf '%s\n' "$JOB_ROWS" | head -n 1 | cut -d'|' -f1)
labels=$(printf '%s\n' "$JOB_ROWS" | head -n 1 | cut -d'|' -f2)

slug=o/r
A=$(printf 'a%.0s' $(seq 40)) B=$(printf 'b%.0s' $(seq 40)) jsha=$(printf 'c%.0s' $(seq 40)) msha=$(printf 'd%.0s' $(seq 40))
blob=$(printf 'e%.0s' $(seq 40)) mref=$(printf 'f%.0s' $(seq 40))
work=$(mktemp -d) || exit 1
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/bin"
cp "$root/.github/ci/gh-standin.sh" "$work/bin/gh" && chmod 755 "$work/bin/gh"
name_of() { printf '%s' "$1" | sed 's|[^A-Za-z0-9._/-]|_|g'; }
sha_of() { printf '%s' "$1" | shasum | cut -c1-40; }

# main's gate-jobs.yml with a ROW_INPUTS of the case's own (every row reads src, the given line)
jobs_with() { # <ROW_INPUTS lines>: gate-jobs.yml with that block in place of its own
  awk -v rows="$1" 'BEGIN { n = split(rows, r, "\n") }
    /^  ROW_INPUTS: \|$/ { skip = 1; next } skip && /^    [^ ]/ { next } { skip = 0 }
    /^  JOB_ROWS: \|$/ { print "  ROW_INPUTS: |"; for (i = 1; i <= n; i++) if (r[i] != "") print "    " r[i] }
    { print }' "$jobs_file"
}

setup() { # <case> <ROW_INPUTS>: a fresh answer folder, $api, with the case's trees to change after
  api="$work/$1"; mkdir -p "$api"
  put() { mkdir -p "$(dirname "$api/$(name_of "$1").json")"; printf '%s' "$2" > "$api/$(name_of "$1").json"; }
  main_jobs=$(jobs_with "$2")
  put "repos/$slug/actions/runs?head_sha=$A&per_page=100" '{"workflow_runs":[{"id":7,"path":".github/workflows/gate.yml"}]}'
  put "repos/$slug/actions/workflows/gate.yml/runs?per_page=10" "{\"workflow_runs\":[{\"id\":7,\"path\":\".github/workflows/gate.yml\",\"head_sha\":\"$A\"},{\"id\":5,\"path\":\".github/workflows/gate.yml\",\"head_sha\":\"$B\"}]}"
  for r in 7:$A 5:$B; do
    put "repos/$slug/actions/runs/${r%%:*}" "{\"path\":\".github/workflows/gate.yml\",\"head_sha\":\"${r#*:}\",\"event\":\"push\",\"referenced_workflows\":[{\"path\":\"$slug/.github/workflows/gate-jobs.yml@refs/heads/main\",\"ref\":\"refs/heads/main\",\"sha\":\"$jsha\"}]}"
    put "repos/$slug/contents/.github/workflows/gate.yml?ref=${r#*:}" "{\"sha\":\"$blob\"}"
    put "repos/$slug/commits/${r#*:}/statuses?per_page=100" '[]'
  done
  put "repos/$slug/commits?sha=main&path=.github/workflows/gate.yml&per_page=100" "[{\"sha\":\"$msha\"}]"
  put "repos/$slug/contents/.github/workflows/gate.yml?ref=$msha" "{\"sha\":\"$blob\"}"
  put "repos/$slug/commits/main" "{\"sha\":\"$mref\"}"
  for ref in "$jsha" main "$mref"; do put "repos/$slug/contents/.github/workflows/gate-jobs.yml?ref=$ref" "$main_jobs"; done
  # run 7 at A: every job a success but the one left out (skipped); run 5 at B: every job a success
  put "repos/$slug/actions/runs/7/jobs?filter=all&per_page=100" "$(printf '%s\n' "$JOB_ROWS" | jq -R -s --arg s "$skipped" 'split("\n")
    | map(select(length > 0) | split("|")[0]) | {jobs: map({name: ("gate / " + .), run_attempt: 1, conclusion: (if . == $s then "skipped" else "success" end)})}')"
  put "repos/$slug/actions/runs/5/jobs?filter=all&per_page=100" "$(printf '%s\n' "$JOB_ROWS" | jq -R -s 'split("\n")
    | map(select(length > 0) | split("|")[0]) | {jobs: map({name: ("gate / " + .), run_attempt: 1, conclusion: "success"})}')"
  # the trees: the same at A and B but for docs (no row's input in most cases); a case changes B's after
  tree "$A" src s1 docs d1 ci c1 workflows w1
  tree "$B" src s1 docs d2 ci c1 workflows w1
}
tree() { # <commit> src <x> docs <x> ci <x> workflows <x>: the commit's trees (each <x> names that folder's one file)
  local c=$1 src=$3 docs=$5 ci=$7 wf=$9 t_src t_docs t_ci t_wf t_gh t_root
  t_src=$(sha_of "src $src") t_docs=$(sha_of "docs $docs") t_ci=$(sha_of "ci $ci") t_wf=$(sha_of "wf $wf")
  t_gh=$(sha_of "gh $ci $wf") t_root=$(sha_of "root $src $docs $ci $wf")
  put "repos/$slug/git/trees/$t_src" "{\"tree\":[{\"path\":\"main.py\",\"mode\":\"100644\",\"type\":\"blob\",\"sha\":\"$(sha_of "$src")\"}]}"
  put "repos/$slug/git/trees/$t_docs" "{\"tree\":[{\"path\":\"a.md\",\"mode\":\"100644\",\"type\":\"blob\",\"sha\":\"$(sha_of "$docs")\"}]}"
  put "repos/$slug/git/trees/$t_ci" "{\"tree\":[{\"path\":\"gate-status.sh\",\"mode\":\"100755\",\"type\":\"blob\",\"sha\":\"$(sha_of "$ci")\"}]}"
  put "repos/$slug/git/trees/$t_wf" "{\"tree\":[{\"path\":\"gate.yml\",\"mode\":\"100644\",\"type\":\"blob\",\"sha\":\"$blob\"},{\"path\":\"gate-jobs.yml\",\"mode\":\"100644\",\"type\":\"blob\",\"sha\":\"$(sha_of "$wf")\"}]}"
  put "repos/$slug/git/trees/$t_gh" "{\"tree\":[{\"path\":\"ci\",\"mode\":\"040000\",\"type\":\"tree\",\"sha\":\"$t_ci\"},{\"path\":\"workflows\",\"mode\":\"040000\",\"type\":\"tree\",\"sha\":\"$t_wf\"}]}"
  put "repos/$slug/git/trees/$t_root" "{\"tree\":[{\"path\":\".github\",\"mode\":\"040000\",\"type\":\"tree\",\"sha\":\"$t_gh\"},{\"path\":\"docs\",\"mode\":\"040000\",\"type\":\"tree\",\"sha\":\"$t_docs\"},{\"path\":\"src\",\"mode\":\"040000\",\"type\":\"tree\",\"sha\":\"$t_src\"}]}"
  put "repos/$slug/git/commits/$c" "{\"tree\":{\"sha\":\"$t_root\"}}"
}
run_job() { # the status job at A: $code, $posted
  PATH="$work/bin:$PATH" GH_STANDIN="$api" GR_API_WAITS="0 0 0 0" GITHUB_REPOSITORY=$slug GITHUB_RUN_ID=7 \
    GITHUB_RUN_ATTEMPT=1 GITHUB_SHA=$A GITHUB_SERVER_URL=https://github.com RUNNER_TEMP="$api/temp" GATE_REPO=$repo \
    JOB_ROWS="$JOB_ROWS" REQUIRED_PARTS="$REQUIRED_PARTS" GATE_REUSE="${reuse:-}" bash -e -c "$script" > "$api/out" 2>&1
  code=$?
  posted=$(cat "$api/posted" 2>/dev/null)
}
stamped() { printf '%s\n' "$posted" | grep -q "state=success context=gate/$repo description=checks green"; }
reused() { # every row of the job left out posted as reused from B, once
  local l
  for l in $labels; do
    [ "$(printf '%s\n' "$posted" | grep -cF "state=success context=gate/$repo/$l description=reused: passed at ${B:0:12}")" = 1 ] || return 1
    printf '%s\n' "$posted" | grep -qF "target_url=https://github.com/$slug/actions/runs/5" || return 1
  done
}
refused() { # no row of the job left out posted, no stamp, and the red stamp names them
  local l
  for l in $labels; do printf '%s\n' "$posted" | grep -qF "context=gate/$repo/$l " && return 1; done
  ! stamped && [ "$code" = 1 ] && printf '%s\n' "$posted" | grep -qF "context=gate/$repo description=NOT green at ${A:0:12}: no successful job for"
}
says() { echo "exit $code; posted: $(printf '%s\n' "$posted" | grep -c .) statuses; $(tail -n 3 "$api/out" | tr '\n' ' ')"; }

setup equal '*|src'; run_job
{ [ "$code" = 0 ] && reused && stamped; } || fail "the inputs the same at A and B: the rows reused, green ($(says))"

setup docs-only '*|.'; run_job
{ refused; } || fail "the whole tree an input, docs changed: not reused ($(says))"

setup docs-left-out '*|. !docs'; run_job
{ [ "$code" = 0 ] && reused && stamped; } || fail "docs left out of the whole tree: the rows reused ($(says))"

setup src-changed '*|src'; tree "$B" src s2 docs d2 ci c1 workflows w1; run_job
{ refused; } || fail "an input changed (src): not reused ($(says))"

setup ci-changed '*|src'; tree "$B" src s1 docs d2 ci c2 workflows w1; run_job
{ refused; } || fail ".github/ci changed (an input of every row): not reused ($(says))"

setup workflow-file-changed '*|src'; tree "$B" src s1 docs d2 ci c1 workflows w2; run_job
{ refused; } || fail "gate-jobs.yml in the tree changed (an input of every row): not reused ($(says))"

setup workflow-ran-changed '*|src'
j0=$(printf '9%.0s' $(seq 40))
put "repos/$slug/actions/runs/5" "{\"path\":\".github/workflows/gate.yml\",\"head_sha\":\"$B\",\"event\":\"push\",\"referenced_workflows\":[{\"path\":\"$slug/.github/workflows/gate-jobs.yml@refs/heads/main\",\"ref\":\"refs/heads/main\",\"sha\":\"$j0\"}]}"
put "repos/$slug/contents/.github/workflows/gate-jobs.yml?ref=$j0" "$main_jobs
# an older gate-jobs.yml"
run_job
{ refused; } || fail "B's run ran another gate-jobs.yml than main's: not reused ($(says))"

setup not-main '*|src'
put "repos/$slug/actions/runs/5" "{\"path\":\".github/workflows/gate.yml\",\"head_sha\":\"$B\",\"event\":\"push\",\"referenced_workflows\":[{\"path\":\"$slug/.github/workflows/gate-jobs.yml@refs/heads/x\",\"ref\":\"refs/heads/x\",\"sha\":\"$jsha\"}]}"
run_job
{ refused; } || fail "B's run called gate-jobs.yml at another branch than main: not reused ($(says))"

setup own-gate '*|src'; put "repos/$slug/contents/.github/workflows/gate.yml?ref=$B" "{\"sha\":\"$jsha\"}"; run_job
{ refused; } || fail "B's gate.yml is not one main has had: not reused ($(says))"

setup pull-request '*|src'
put "repos/$slug/actions/runs/5" "{\"path\":\".github/workflows/gate.yml\",\"head_sha\":\"$B\",\"event\":\"pull_request\",\"referenced_workflows\":[{\"path\":\"$slug/.github/workflows/gate-jobs.yml@refs/heads/main\",\"ref\":\"refs/heads/main\",\"sha\":\"$jsha\"}]}"
run_job
{ refused; } || fail "B's run started by a pull request: not reused ($(says))"

setup marked '*|src'
first=${labels%% *}
put "repos/$slug/commits/$B/statuses?per_page=100" "[{\"context\":\"gate/$repo/testfail/$first\",\"state\":\"failure\",\"creator\":{\"login\":\"github-actions[bot]\"}}]"
run_job
{ ! stamped && [ "$code" = 1 ] && ! printf '%s\n' "$posted" | grep -qF "context=gate/$repo/$first "; } \
  || fail "a test-failure mark at B for the row: not reused ($(says))"

setup failed-at-b '*|src'
put "repos/$slug/actions/runs/5/jobs?filter=all&per_page=100" "{\"jobs\":[{\"name\":\"gate / $skipped\",\"run_attempt\":1,\"conclusion\":\"failure\"}]}"
run_job
{ refused; } || fail "the job failed at B: not reused ($(says))"

setup no-line '*-no-such-row|src'; run_job
{ refused; } || fail "no ROW_INPUTS line for the rows: not reused ($(says))"

setup off '*|src'; reuse=off run_job
{ refused; } || fail "GATE_REUSE off: not reused ($(says))"

setup truncated '*|src'
t_root=$(sha_of "root s1 d2 c1 w1")
put "repos/$slug/git/trees/$t_root" '{"truncated":true,"tree":[]}'
run_job
{ refused; } || fail "a truncated tree: not reused ($(says))"

[ "$failed" = 0 ] && echo "gate-status reuse: every case holds"
exit "$failed"
