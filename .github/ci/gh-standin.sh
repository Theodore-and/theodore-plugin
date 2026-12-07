#!/usr/bin/env bash
# A stand-in for `gh api`, for the tests of gate-status.sh and of the gate's status job (the same file in the three
# repositories). It answers from the folder GH_STANDIN: an endpoint's answer is the file named by the endpoint with
# every character outside [A-Za-z0-9._/-] turned into _, and .json added (repos/o/r/actions/runs?head_sha=X&per_page=100
# is repos/o/r/actions/runs_head_sha_X_per_page_100.json), passed through --jq when given; a missing file fails like a
# 404.
# A POST (a status) is not answered from a file: its fields are appended to $GH_STANDIN/posted, one line each.
# Every other call's endpoint is appended to $GH_STANDIN/calls. A read fails first while the answer's file with .fail
# for .json has lines: each read takes the first line away and fails by it, as gh does: a status (502, 403, ...) as
# "gh: ... (HTTP <status>)", "net" as a lost connection; "<status> partial" first writes the answer (a paginated read
# cut off after its first page).
set -uo pipefail
[ "${1:-}" = api ] || { echo "gh-standin: only gh api" >&2; exit 2; }
shift
method=GET jq_filter= endpoint= fields=()
while [ $# -gt 0 ]; do
  case "$1" in
    -X|--method) method=$2; shift 2 ;;
    -H|--header|--input) shift 2 ;;
    --paginate|--silent) shift ;;
    --jq|-q) jq_filter=$2; shift 2 ;;
    -f|-F|--raw-field|--field) fields+=("$2"); shift 2 ;;
    *) endpoint=$1; shift ;;
  esac
done
if [ "$method" = POST ]; then
  printf '%s %s\n' "$endpoint" "${fields[*]}" >> "$GH_STANDIN/posted"; exit 0
fi
printf '%s\n' "$endpoint" >> "$GH_STANDIN/calls"
file="$GH_STANDIN/$(printf '%s' "$endpoint" | sed 's|[^A-Za-z0-9._/-]|_|g').json"
answer() { if [ -n "$jq_filter" ]; then jq -r "$jq_filter" "$file"; else cat "$file"; fi; }
fail="${file%.json}.fail"
if [ -s "$fail" ]; then
  how=$(head -n 1 "$fail"); tail -n +2 "$fail" > "$fail.next"; mv "$fail.next" "$fail"
  case "$how" in *" partial") [ -f "$file" ] && answer ;; esac
  case "${how%% *}" in
    net) echo "error connecting to api.github.com" >&2 ;;
    5*) echo "gh: Server Error (HTTP ${how%% *})" >&2 ;;
    *) echo "gh: Forbidden (HTTP ${how%% *})" >&2 ;;
  esac
  exit 1
fi
[ -f "$file" ] || { echo "gh-standin: HTTP 404 $endpoint" >&2; exit 1; }
answer
