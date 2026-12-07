#!/usr/bin/env bash
# The GitHub Actions gate's record of a commit, read (the same file in the three repositories). The gate
# (.github/workflows/gate.yml, which only calls the jobs of gate-jobs.yml at main) runs each part as a job on the pool.
# A part's result is its job's conclusion, as GitHub Actions records it (the job's newest attempt): never a file, an
# artifact or a status a job could write. A row counts only from a run of the gate itself (gr_run): gate.yml at that
# very commit, a file main's gate.yml has been (main is the trust root), started by a push or by hand, and calling gate-jobs.yml at
# refs/heads/main; the job of each row is named in JOB_ROWS of the gate-jobs.yml that ran. The commit statuses the
# status job posts (gate/<repo>/<part>, gate/<repo>) are for people to read, and an index of candidates; the one status
# read is the test-failure mark gate/<repo>/testfail/<part>, which can only keep a stamp off.
#
#   gate-status.sh green <owner/repo> <context> <sha>   exit 0, and print a run's URL, when every part of main's
#                                                          REQUIRED_PARTS (context gate/<repo>) is a successful job at
#                                                          <sha> and no part is marked
#   gate-status.sh stamped-ancestor <owner/repo> <context> <sha>   the nearest of <sha>'s 300 first ancestors (itself
#                                                          included) that is green in that sense
#   gate-status.sh parts <owner/repo> <repo> <sha>        every row's result at <sha>, a line each: <part> TAB
#                                                          success|failure TAB <run URL> (a test failure's mark as
#                                                          testfail/<part>): the local release scripts' records of the
#                                                          pool's rows, the Mac's rows being run here
#   gate-status.sh required <owner/repo>                  main's REQUIRED_PARTS, a part a line (exit 1 when unreadable)
#   gate-status.sh testfailed <log>                       exit 0 when the log shows a failed test (the status job's
#                                                          test, the same expression)
# These run anywhere gh is signed in with read access to the repository.
set -uo pipefail
# >>> gate rows: the same lines in gate-jobs.yml (its status job; the engine's native base fetches too), compared by a test
GATE_WORKFLOW=.github/workflows/gate.yml
JOBS_FILE=.github/workflows/gate-jobs.yml
TESTFAILED='^[[:space:]]+[0-9]+ failed( |$)|Tests? +[0-9]+ failed|Test Files +[0-9]+ failed|^# fail [1-9]|^(FAIL|ERROR): test|^FAILED tests/|[0-9]+ failed[,;]? .*passed|=+ .*[0-9]+ failed'
GR_MAIN_BLOBS= GR_BAD=
# Every read of GitHub's API goes through gr_api, a bounded retry: a 5xx answer or a network error is tried again, at
# most 5 tries in all, after GR_API_WAITS seconds (3 6 12 24: 45 s of waiting, about 2 minutes at most with the reads);
# a 4xx answer, or any other error, fails at once. Each try reads the whole answer (every page) afresh and stands alone:
# a try that fails is thrown away whole, never merged with another. After the last try the read fails, so whatever
# needed it is not green (it fails closed). Seen 7 Dec 2026: a run's job list answered HTTP 502 in 4 reads of 5.
GR_NETWORK='error connecting to|dial tcp|i/o timeout|connection reset|connection refused|TLS handshake|unexpected EOF|no such host|timeout awaiting'
gr_api() { # <gh api arguments>: gh api's answer, read in full, with the retry above
  local out err wait a ep=
  for a in "$@"; do case "$a" in repos/*) ep=$a ;; esac; done
  err=$(mktemp) || return 1
  for wait in ${GR_API_WAITS:-3 6 12 24} last; do
    if out=$(gh api "$@" 2>"$err"); then rm -f "$err"; [ -z "$out" ] || printf '%s\n' "$out"; return 0; fi
    cat "$err" >&2
    if [ "$wait" != last ] && { grep -Eq 'HTTP 5[0-9][0-9]' "$err" \
        || { ! grep -Eq 'HTTP [0-9][0-9][0-9]' "$err" && grep -Eiq "$GR_NETWORK" "$err"; }; }; then
      echo "gate-status: gh api $ep: tried again in $wait s" >&2; sleep "$wait"; continue
    fi
    break
  done
  rm -f "$err"; return 1
}
gr_block() { # <name>: the lines of the env block `<name>: |` of the gate-jobs.yml on stdin
  awk -v k="  $1: |" '$0 == k { on = 1; next } on && !/^    [^ ]/ { on = 0 } on { sub(/^ +/, ""); print }'
}
gr_jobs_file() { # <owner/repo> <ref>: gate-jobs.yml at <ref>
  gr_api -H 'Accept: application/vnd.github.raw' "repos/$1/contents/$JOBS_FILE?ref=$2"
}
gr_main_blobs() { # <owner/repo>: every blob gate.yml has had on main, a line each (exit 1 when none is readable)
  local c b out=
  for c in $(gr_api --paginate "repos/$1/commits?sha=main&path=$GATE_WORKFLOW&per_page=100" --jq '.[].sha'); do
    b=$(gr_api "repos/$1/contents/$GATE_WORKFLOW?ref=$c" --jq .sha 2>/dev/null) && [ -n "$b" ] && out="$out$b"$'\n'
  done
  [ -n "$out" ] && printf '%s' "$out"
}
gr_run() { # <owner/repo> <run id> <sha>: when the run is the gate's, print the commit of the gate-jobs.yml it ran
  local slug=$1 id=$2 sha=$3 got path head event jobs_sha blob
  case " $GR_BAD " in *" $id "*) return 1 ;; esac
  got=$(gr_api "repos/$slug/actions/runs/$id" --jq '[.path, .head_sha, .event, ([.referenced_workflows[]?
    | select((.path | startswith("'"$slug/$JOBS_FILE"'@")) and .ref == "refs/heads/main") | .sha][0] // "")] | @tsv') || return 1
  IFS=$'\t' read -r path head event jobs_sha <<< "$got"
  if [ "$path" = "$GATE_WORKFLOW" ] && [ "$head" = "$sha" ] && { [ "$event" = push ] || [ "$event" = workflow_dispatch ]; } \
      && [ -n "$jobs_sha" ]; then
    # gate.yml at <sha> is a file main has had (main is the trust root): a commit cannot add a job of its own (on a
    # hosted runner, say) to the run, and a later edit of gate.yml on main leaves the commits gated before it gated
    [ -n "$GR_MAIN_BLOBS" ] || GR_MAIN_BLOBS=$(gr_main_blobs "$slug") || return 1
    blob=$(gr_api "repos/$slug/contents/$GATE_WORKFLOW?ref=$sha" --jq .sha) || return 1
    if [ -n "$blob" ] && printf '%s\n' "$GR_MAIN_BLOBS" | grep -xF -- "$blob" >/dev/null; then echo "$jobs_sha"; return 0; fi
  fi
  GR_BAD="$GR_BAD $id"; return 1
}
gr_run_rows() { # <owner/repo> <run id> <JOB_ROWS>: each row's result in that run, from its job's newest attempt: a line
  # each, <label> TAB success|failure TAB <run URL>; a job skipped, still running or not in the run gives no line. A row
  # named by two jobs (a platform's own job, else the job that completes them all) takes the first that finished.
  local slug=$1 id=$2 rows=$3 concl name labels c state label
  concl=$(gr_api --paginate "repos/$slug/actions/runs/$id/jobs?filter=all&per_page=100" \
    --jq '.jobs[] | [(.name | sub("^[^/]* / "; "")), .run_attempt, (.conclusion // "")] | @tsv' \
    | sort -t "$(printf '\t')" -k1,1 -k2,2nr | awk -F'\t' '!seen[$1]++') || return 1
  while IFS='|' read -r name labels; do
    [ -n "$name" ] || continue
    c=$(printf '%s\n' "$concl" | awk -F'\t' -v n="$name" '$1 == n { print $3 }')
    case "$c" in success) state=success ;; failure|cancelled|timed_out|startup_failure) state=failure ;; *) continue ;; esac
    for label in $labels; do printf '%s\t%s\t%s\n' "$label" "$state" "https://github.com/$slug/actions/runs/$id"; done
  done <<< "$rows" | awk -F'\t' '!seen[$1]++'
}
gate_rows() { # <owner/repo> <sha>: every row's result at <sha>, from the newest run of the gate (gr_run) in which its job
  # finished; a line each, as gr_run_rows
  # (exit 1 when the list of runs, or the job list of a run of the gate, cannot be read: GitHub's jobs API unreadable)
  local slug=$1 sha=$2 ids id jobs_sha rows
  ids=$(gr_api "repos/$slug/actions/runs?head_sha=$sha&per_page=100" \
    --jq '.workflow_runs[] | select(.path == "'"$GATE_WORKFLOW"'") | .id') || return 1
  for id in $(printf '%s\n' "$ids" | sort -rn); do
    jobs_sha=$(gr_run "$slug" "$id" "$sha") || continue
    rows=$(gr_jobs_file "$slug" "$jobs_sha" | gr_block JOB_ROWS)
    [ -n "$rows" ] || continue
    gr_run_rows "$slug" "$id" "$rows" || exit 1
  done | awk -F'\t' '!seen[$1]++'
}
gate_marks() { # <owner/repo> <repo> <sha>: the parts marked with a test failure at <sha> (gate/<repo>/testfail/<part>), a
  # line each; posted by GitHub Actions, from any run (a mark can only keep a stamp off)
  gr_api --paginate "repos/$1/commits/$3/statuses?per_page=100" \
    --jq '.[] | select(.creator.login == "github-actions[bot]") | .context | select(startswith("gate/'"$2"'/testfail/")) | ltrimstr("gate/'"$2"'/testfail/")' \
    | sort -u
}
gate_green() { # <owner/repo> <repo> <sha>: exit 0, printing a run's URL, when every part of main's REQUIRED_PARTS is a
  # success at <sha> (gate_rows) and none is marked; anything unreadable is not green
  local slug=$1 repo=$2 sha=$3 required rows marks part url=
  required=$(gr_jobs_file "$slug" main | gr_block REQUIRED_PARTS) && [ -n "$required" ] || return 1
  rows=$(gate_rows "$slug" "$sha") || return 1
  marks=$(gate_marks "$slug" "$repo" "$sha") || return 1
  [ -z "$marks" ] || return 1
  for part in $required; do
    [ "$(printf '%s\n' "$rows" | awk -F'\t' -v p="$part" '$1 == p { print $2 }')" = success ] || return 1
    [ -n "$url" ] || url=$(printf '%s\n' "$rows" | awk -F'\t' -v p="$part" '$1 == p { print $3 }')
  done
  printf '%s\n' "$url"
}
# <<< gate rows
case "${1:-}" in
  testfailed) sed "s/$(printf '\033')\[[0-9;]*m//g" "$2" | grep -E "$TESTFAILED" >/dev/null ;;
  required) r=$(gr_jobs_file "$2" main | gr_block REQUIRED_PARTS) && [ -n "$r" ] && printf '%s\n' "$r" ;;
  green) gate_green "$2" "${3#gate/}" "$4" ;;
  stamped-ancestor)
    slug=$2 ctx=$3 sha=$4 after= n=0
    while [ "$n" -lt 300 ]; do
      page=$(gh api graphql -F owner="${slug%/*}" -F name="${slug#*/}" -F oid="$sha" ${after:+-F after="$after"} -f query='
        query($owner: String!, $name: String!, $oid: GitObjectID!, $after: String) { repository(owner: $owner, name: $name) {
          object(oid: $oid) { ... on Commit { history(first: 100, after: $after) { pageInfo { hasNextPage endCursor }
            nodes { oid status { contexts { context state creator { login } } } } } } } } }' 2>/dev/null) || exit 1
      # candidates in history order, from the status job's stamp (an index only); each is then read from its jobs
      hits=$(printf '%s' "$page" | jq -r --arg c "$ctx" '.data.repository.object.history.nodes[]
        | select(any(.status.contexts[]?; .context == $c and .state == "SUCCESS" and .creator.login == "github-actions")) | .oid')
      for oid in $hits; do gate_green "$slug" "${ctx#gate/}" "$oid" >/dev/null && { echo "$oid"; exit 0; }; done
      [ "$(printf '%s' "$page" | jq -r '.data.repository.object.history.pageInfo.hasNextPage')" = true ] || exit 1
      after=$(printf '%s' "$page" | jq -r '.data.repository.object.history.pageInfo.endCursor'); n=$((n + 100))
    done; exit 1 ;;
  parts)
    slug=$2 repo=$3 sha=$4
    rows=$(gate_rows "$slug" "$sha") || exit 1
    marks=$(gate_marks "$slug" "$repo" "$sha") || exit 1
    url=$(printf '%s\n' "$rows" | head -n 1 | cut -f3)
    [ -z "$rows" ] || printf '%s\n' "$rows"
    for m in $marks; do printf 'testfail/%s\tfailure\t%s\n' "$m" "$url"; done ;;
  *) sed -n '2,24p' "$0"; exit 64 ;;
esac
