#!/usr/bin/env bash
# The gate's commit statuses (shared by the three repositories' gate workflows; scripts/checks.sh require reads them).
#
#   gate-status.sh part <repo> <part> <exit code> <log>   a part's status, gate/<repo>/<part>: success, or failure; when the
#                                                          log shows a test failure (gate-status.sh testfailed), also the
#                                                          mark gate/<repo>/testfail/<part>, which no later run clears:
#                                                          a test failure needs its fix in a new commit (an outside
#                                                          failure, a lost machine or download, is rerun alone)
#   gate-status.sh stamp <repo> <required parts file>     gate/<repo>: success "checks green at <sha>" when every
#                                                          required part has a success status at this commit (from this
#                                                          run or an earlier one) and no part carries the mark
#   gate-status.sh testfailed <log>                       exit 0 when the log shows a failed test
#   gate-status.sh green <owner/repo> <context> <sha>     the readers (scripts/checks.sh require, ci/run.sh require, the
#                                                          class plans): exit 0, and print the run's URL, when <context>
#                                                          (gate/<repo>) is success at <sha>, posted by GitHub Actions
#   gate-status.sh stamped-ancestor <owner/repo> <context> <sha>   the nearest of <sha>'s 300 first ancestors (itself
#                                                          included) whose <context> is success, posted by GitHub Actions
#   gate-status.sh parts <owner/repo> <repo> <sha>        every part's newest status at <sha> posted by GitHub Actions, a
#                                                          line each: <part> TAB <state> TAB <run URL> (a test failure's
#                                                          mark as testfail/<part>): what the local release scripts take
#                                                          as records of the pool's rows, the Mac's rows being run here
# The part and stamp commands run in the workflow: GH_TOKEN (statuses: write), GITHUB_REPOSITORY, GITHUB_SHA,
# GITHUB_RUN_ID, GITHUB_SERVER_URL. green and stamped-ancestor run anywhere gh is signed in.
set -uo pipefail
run_url="${GITHUB_SERVER_URL:-https://github.com}/${GITHUB_REPOSITORY:-}/actions/runs/${GITHUB_RUN_ID:-}"
json_str() { printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g' | tr -d '\000-\037'; }
post() { # context state description (curl, not gh: the Windows machines have Git Bash's curl and no gh)
  local desc=$3 code; [ "${#desc}" -le 140 ] || desc="${desc:0:137}..."
  code=$(curl -s -o /dev/null -w '%{http_code}' --retry 5 --retry-all-errors -X POST -H "Authorization: Bearer $GH_TOKEN" \
    -H 'Accept: application/vnd.github+json' "${GITHUB_API_URL:-https://api.github.com}/repos/$GITHUB_REPOSITORY/statuses/$GITHUB_SHA" \
    -d "{\"state\":\"$2\",\"context\":\"$(json_str "$1")\",\"description\":\"$(json_str "$desc")\",\"target_url\":\"$run_url\"}")
  [ "$code" = 201 ] && echo "status $1: $2 ($desc)" || { echo "status $1: NOT POSTED (HTTP $code)" >&2; return 1; }
}
testfailed() { # log: a test runner reported a failed test (Playwright, vitest, node --test, pytest, unittest)
  grep -qE '^[[:space:]]+[0-9]+ failed( |$)|Tests? +[0-9]+ failed|Test Files +[0-9]+ failed|^# fail [1-9]|^(FAIL|ERROR): test|^FAILED tests/|[0-9]+ failed[,;]? .*passed|=+ .*[0-9]+ failed' "$1"
}
latest_statuses() { # context<TAB>state<TAB>description, the newest per context
  gh api --paginate "repos/$GITHUB_REPOSITORY/commits/$GITHUB_SHA/statuses?per_page=100" \
    --jq '.[] | [.context, .state, .description, .created_at] | @tsv' | sort -t$'\t' -k1,1 -k4,4r | awk -F'\t' '!seen[$1]++'
}
case "${1:-}" in
  part)
    repo=$2 part=$3 code=$4 log=$5
    if [ "$code" = 0 ]; then post "gate/$repo/$part" success "passed at ${GITHUB_SHA:0:12}"
    else
      post "gate/$repo/$part" failure "failed (exit $code)"
      if [ -f "$log" ] && testfailed "$log"; then post "gate/$repo/testfail/$part" failure "a test failed at ${GITHUB_SHA:0:12}: fix it in a new commit"; fi
    fi ;;
  stamp)
    repo=$2 required=$3
    st=$(latest_statuses)
    marked=$(printf '%s\n' "$st" | awk -F'\t' -v p="gate/$repo/testfail/" 'index($1, p) == 1 {print substr($1, length(p) + 1)}' | tr '\n' ' ')
    missing=
    while read -r part; do
      [ -n "$part" ] || continue
      state=$(printf '%s\n' "$st" | awk -F'\t' -v c="gate/$repo/$part" '$1 == c {print $2}')
      [ "$state" = success ] || missing="$missing $part"
    done < "$required"
    if [ -n "$marked" ]; then post "gate/$repo" failure "NOT green: test failures at ${GITHUB_SHA:0:12} (${marked% }): fix them in a new commit"; exit 1
    elif [ -n "$missing" ]; then post "gate/$repo" failure "NOT green at ${GITHUB_SHA:0:12}: no green record for${missing}"; exit 1
    else post "gate/$repo" success "checks green at $GITHUB_SHA"; fi ;;
  testfailed) testfailed "$2" ;;
  green)
    slug=$2 ctx=$3 sha=$4
    gh api "repos/$slug/commits/$sha/statuses?per_page=100" --jq "[.[] | select(.context == \"$ctx\")][0]
      | select(.state == \"success\" and .creator.login == \"github-actions[bot]\") | .target_url" 2>/dev/null | grep . ;;
  stamped-ancestor)
    slug=$2 ctx=$3 sha=$4 after= n=0
    while [ "$n" -lt 300 ]; do
      page=$(gh api graphql -F owner="${slug%/*}" -F name="${slug#*/}" -F oid="$sha" ${after:+-F after="$after"} -f query='
        query($owner: String!, $name: String!, $oid: GitObjectID!, $after: String) { repository(owner: $owner, name: $name) {
          object(oid: $oid) { ... on Commit { history(first: 100, after: $after) { pageInfo { hasNextPage endCursor }
            nodes { oid status { contexts { context state creator { login } } } } } } } } }' 2>/dev/null) || exit 1
      hit=$(printf '%s' "$page" | jq -r --arg c "$ctx" '.data.repository.object.history.nodes[]
        | select(any(.status.contexts[]?; .context == $c and .state == "SUCCESS" and .creator.login == "github-actions")) | .oid' | head -n 1)
      [ -z "$hit" ] || { echo "$hit"; exit 0; }
      [ "$(printf '%s' "$page" | jq -r '.data.repository.object.history.pageInfo.hasNextPage')" = true ] || exit 1
      after=$(printf '%s' "$page" | jq -r '.data.repository.object.history.pageInfo.endCursor'); n=$((n + 100))
    done; exit 1 ;;
  parts)
    slug=$2 repo=$3 sha=$4
    # newest first per context (GitHub lists a commit's statuses newest first; sorted again here by time, to be sure)
    gh api --paginate "repos/$slug/commits/$sha/statuses?per_page=100" 2>/dev/null | jq -r -s --arg p "gate/$repo/" 'add // []
      | map(select(.creator.login == "github-actions[bot]" and (.context | startswith($p))))
      | sort_by(.created_at) | reverse | unique_by(.context) | .[]
      | [(.context | ltrimstr($p)), .state, (.target_url // "")] | @tsv' ;;
  *) sed -n '2,20p' "$0"; exit 64 ;;
esac
