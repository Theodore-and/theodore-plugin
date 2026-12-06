#!/usr/bin/env bash
# The gate's commit statuses, read (the same file in the three repositories). The GitHub Actions gate
# (.github/workflows/gate.yml, which calls the jobs of gate-jobs.yml at main) posts them from its status job, on the
# controller, from the results its parts hand over as artifacts: gate/<repo>/<part> per part, gate/<repo>/testfail/<part>
# when a part's log shows a failed test (only a new commit clears it), and gate/<repo> = "checks green at <sha>" once every
# required part has passed at this commit and none is marked. No part, test or dependency ever holds a token that can
# post a status.
#
#   gate-status.sh green <owner/repo> <context> <sha>   exit 0, and print the run's URL, when <context> (gate/<repo>) is
#                                                          success at <sha> and no part of it is marked
#                                                          (<context>/testfail/*)
#   gate-status.sh stamped-ancestor <owner/repo> <context> <sha>   the nearest of <sha>'s 300 first ancestors (itself
#                                                          included) that is green in that sense
#   gate-status.sh parts <owner/repo> <repo> <sha>        every part's newest status at <sha>, a line each: <part> TAB
#                                                          <state> TAB <run URL> (a test failure's mark as testfail/<part>):
#                                                          what the local release scripts take as records of the pool's
#                                                          rows, the Mac's rows being run here
#   gate-status.sh testfailed <log>                       exit 0 when the log shows a failed test (the status job's test,
#                                                          the same expression)
# What counts: a status GitHub Actions posted (creator github-actions[bot]) whose run is a run of
# .github/workflows/gate.yml at that very commit, started by a push or by hand (run_ok); newest by id, never by time
# (two statuses can share a second). Anything else is never read. These run anywhere gh is signed in.
set -uo pipefail
GATE_WORKFLOW=.github/workflows/gate.yml
BOT='github-actions[bot]'
TESTFAILED='^[[:space:]]+[0-9]+ failed( |$)|Tests? +[0-9]+ failed|Test Files +[0-9]+ failed|^# fail [1-9]|^(FAIL|ERROR): test|^FAILED tests/|[0-9]+ failed[,;]? .*passed|=+ .*[0-9]+ failed'
RUN_OK= RUN_BAD=
run_ok() { # <owner/repo> <run URL> <sha>: the URL is a run of the gate workflow at <sha>, started by a push or by hand
  local slug=$1 url=$2 sha=$3 id got
  case "$url" in "https://github.com/$slug/actions/runs/"[0-9]*) ;; *) return 1 ;; esac
  id=${url#"https://github.com/$slug/actions/runs/"}; id=${id%%[!0-9]*}
  case " $RUN_OK " in *" $id "*) return 0 ;; esac
  case " $RUN_BAD " in *" $id "*) return 1 ;; esac
  got=$(gh api "repos/$slug/actions/runs/$id" --jq '[.path, .head_sha, .event] | @tsv' 2>/dev/null)
  case "$got" in
    "$GATE_WORKFLOW	$sha	push"|"$GATE_WORKFLOW	$sha	workflow_dispatch") RUN_OK="$RUN_OK $id"; return 0 ;;
  esac
  RUN_BAD="$RUN_BAD $id"; return 1
}
statuses() { # <owner/repo> <sha> <context prefix>: the newest status per context under that prefix posted by GitHub
  # Actions from a run of the gate at <sha> (a test failure's mark from any run: it can only keep a stamp off), a line
  # each: <context> TAB <state> TAB <target URL>. A status of any other run is passed over, as if it were not there.
  local rows ctx state url seen=' '
  rows=$(gh api --paginate "repos/$1/commits/$2/statuses?per_page=100" 2>/dev/null | jq -r -s --arg p "$3" --arg bot "$BOT" 'add // []
    | map(select(.creator.login == $bot and (.context | startswith($p))))
    | sort_by(.id) | reverse | .[] | [.context, .state, (.target_url // "")] | @tsv') || return 1
  while IFS=$'\t' read -r ctx state url; do
    [ -n "$ctx" ] || continue
    case "$seen" in *" $ctx "*) continue ;; esac
    case "$ctx" in */testfail/*) ;; *) run_ok "$1" "$url" "$2" || continue ;; esac
    seen="$seen$ctx "
    printf '%s\t%s\t%s\n' "$ctx" "$state" "$url"
  done <<< "$rows"
}
case "${1:-}" in
  testfailed) grep -qE "$TESTFAILED" "$2" ;;
  green)
    slug=$2 ctx=$3 sha=$4
    st=$(statuses "$slug" "$sha" "$ctx") || exit 1
    # a part marked at this commit keeps it off, whatever an earlier stamp said
    printf '%s\n' "$st" | awk -F'\t' -v p="$ctx/testfail/" 'index($1, p) == 1 { found = 1 } END { exit !found }' && exit 1
    line=$(printf '%s\n' "$st" | awk -F'\t' -v c="$ctx" '$1 == c')
    [ "$(printf '%s' "$line" | cut -f2)" = success ] || exit 1
    printf '%s' "$line" | cut -f3 ;;
  stamped-ancestor)
    slug=$2 ctx=$3 sha=$4 after= n=0
    while [ "$n" -lt 300 ]; do
      page=$(gh api graphql -F owner="${slug%/*}" -F name="${slug#*/}" -F oid="$sha" ${after:+-F after="$after"} -f query='
        query($owner: String!, $name: String!, $oid: GitObjectID!, $after: String) { repository(owner: $owner, name: $name) {
          object(oid: $oid) { ... on Commit { history(first: 100, after: $after) { pageInfo { hasNextPage endCursor }
            nodes { oid status { contexts { context state targetUrl creator { login } } } } } } } } }' 2>/dev/null) || exit 1
      # candidates in history order: the stamp success by GitHub Actions and no part marked; then its run is checked
      hits=$(printf '%s' "$page" | jq -r --arg c "$ctx" '.data.repository.object.history.nodes[]
        | [.status.contexts[]? | select(.creator.login == "github-actions")] as $cs
        | select(any($cs[]; .context == $c and .state == "SUCCESS") and (any($cs[]; .context | startswith($c + "/testfail/")) | not))
        | [.oid, ([$cs[] | select(.context == $c)][0].targetUrl // "")] | @tsv')
      while IFS=$'\t' read -r oid url; do
        [ -n "$oid" ] || continue
        run_ok "$slug" "$url" "$oid" && { echo "$oid"; exit 0; }
      done <<< "$hits"
      [ "$(printf '%s' "$page" | jq -r '.data.repository.object.history.pageInfo.hasNextPage')" = true ] || exit 1
      after=$(printf '%s' "$page" | jq -r '.data.repository.object.history.pageInfo.endCursor'); n=$((n + 100))
    done; exit 1 ;;
  parts)
    slug=$2 repo=$3 sha=$4
    statuses "$slug" "$sha" "gate/$repo/" | sed "s|^gate/$repo/||" ;;
  *) sed -n '2,26p' "$0"; exit 64 ;;
esac
