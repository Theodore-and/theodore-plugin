#!/usr/bin/env bash
# Block checks before a promotion (design A.5, A.3 promote step 1), for one environment, with that environment's
# promote token (GET /api/admin/release-health, backend PR #532):
#   - any report in state `new` against <version> (engine, client or plugin version) blocks: the run ends *blocked*
#     with an owner alert naming the report refs (never an address);
#   - a Worker rollback of the release before this one, ended less than 30 min ago, blocks, unless this run is the roll
#     forward that answers it.
#
#   PROMOTE_TOKEN=... ci/release/blockers.sh <env> <version> [<previous version>] [rollforward=true|false]
# Exit 0: clear. Exit 3: blocked (the caller ends the run as blocked, not failed).
source "$(dirname "$0")/lib.sh"
env=${1:?env}; version=${2:?version}; previous=${3:-}; rollforward=${4:-false}
origins "$env"
export TOKEN="${PROMOTE_TOKEN:?PROMOTE_TOKEN}"
since="$(date -u -d '-2 hours' +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || date -u -v-2H +%Y-%m-%dT%H:%M:%SZ)"
api GET "$PUBLIC/api/admin/release-health?component=plugin&version=$version&since=$since"
[ "$STATUS" = 200 ] || refused "GET release-health ($env, $version)"
refs="$(jq -r '[.blocking_reports[].ref] | join(" ")' "$ANSWER")"
if [ -n "$refs" ]; then
  alert "$env" block "$version" "new reports against $version on $env: $refs"
  summary "**blocked:** reports in state new against $version on $env: $refs (triage them, then dispatch release.yml)"
  exit 3
fi
if [ -n "$previous" ] && [ "$rollforward" != true ]; then
  api GET "$PUBLIC/api/admin/release-health?component=plugin&version=$previous&since=$since"
  [ "$STATUS" = 200 ] || refused "GET release-health ($env, $previous)"
  cutoff="$(date -u -d '-30 minutes' +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || date -u -v-30M +%Y-%m-%dT%H:%M:%SZ)"
  recent="$(jq -r --arg c "$cutoff" '[.watches[] | select(.status == "rolled_back" and ((.ended_at // "") >= $c))] | length' "$ANSWER")"
  if [ "$recent" -gt 0 ]; then
    alert "$env" block "$version" "plugin $previous was rolled back on $env less than 30 min ago"
    summary "**blocked:** plugin $previous was rolled back on $env less than 30 min ago and this run is not its roll forward"
    exit 3
  fi
fi
note "no blocker for plugin $version on $env"
