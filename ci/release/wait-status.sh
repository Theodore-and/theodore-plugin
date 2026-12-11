#!/usr/bin/env bash
# Wait until <n> commit statuses whose context starts with <prefix> are success on <sha> (posted by GitHub Actions
# only), or <timeout> seconds pass. The staging job waits here for win-jump's "arranged" before it makes the build
# current, so the Windows job stands at its `from` version before the new one is served (design A.3 staging step 4).
#
#   GH_TOKEN=... ci/release/wait-status.sh <sha> <prefix> <n> <timeout s>
# A failure status ends the wait at once (exit 1).
source "$(dirname "$0")/lib.sh"
sha=${1:?sha}; prefix=${2:?prefix}; n=${3:?count}; timeout=${4:?timeout}
deadline=$(( $(date +%s) + timeout ))
while :; do
  states="$(gh api --paginate "repos/${GITHUB_REPOSITORY:?}/commits/$sha/statuses?per_page=100" \
    --jq '.[] | select(.creator.login == "github-actions[bot]" and (.context | startswith("'"$prefix"'"))) | [.context, .state] | @tsv' |
    awk -F'\t' '!seen[$1]++')"
  if printf '%s\n' "$states" | awk -F'\t' '$2 == "failure" || $2 == "error"' | grep -q .; then
    die "$prefix: $(printf '%s\n' "$states" | awk -F'\t' '$2 != "success" { print $1 "=" $2 }' | tr '\n' ' ')"
  fi
  ok="$(printf '%s\n' "$states" | awk -F'\t' '$2 == "success"' | grep -c . || true)"
  [ "$ok" -ge "$n" ] && { note "$prefix: $ok of $n success"; exit 0; }
  [ "$(date +%s)" -lt "$deadline" ] || die "$prefix: $ok of $n success after ${timeout}s"
  sleep 5
done
