#!/usr/bin/env bash
# Follow the Worker's 60-minute watch of a plugin release (design A.4; the watch itself runs in the Worker's cron,
# backend PR #532, approved). Every 2 min: GET /api/admin/release-health for <version> since the promotion.
#   - watches[].status == rolled_back: the Worker rolled the build back itself. verdict=rolled_back; the pipeline's
#     rollback job then skips its own make-current and does the rest (client row back, roll forward).
#   - verdict rollback and no Worker watch on the version: verdict=breach (the pipeline rolls back).
#   - verdict hold: an owner alert, once; the watch goes on.
#   - release-health unreadable 3 times running: an *infra* alert, never a rollback for a plugin release.
# Ends verdict=ok after the watch passes or WATCH_MINUTES (default 62).
#
#   PROMOTE_TOKEN=... ci/release/watch.sh <env> <version> <promoted at, ISO 8601>
source "$(dirname "$0")/lib.sh"
env=${1:?env}; version=${2:?version}; since=${3:?promoted at}
origins "$env"
export TOKEN="${PROMOTE_TOKEN:?PROMOTE_TOKEN}"
deadline=$(( $(date +%s) + ${WATCH_MINUTES:-62} * 60 ))
misses=0; held=false; verdict=ok
while :; do
  api GET "$PUBLIC/api/admin/release-health?component=plugin&version=$version&since=$since"
  if [ "$STATUS" != 200 ]; then
    misses=$((misses + 1))
    note "release-health unreadable ($STATUS), $misses in a row"
    if [ "$misses" -ge 3 ]; then alert "$env" alert "$version" "release-health unreadable 3 times during the watch (infra, no rollback)"; misses=0; fi
  else
    misses=0
    v="$(jq -r .verdict "$ANSWER")"
    watch="$(jq -r '[.watches[] | select(.target == "plugin")][0].status // "none"' "$ANSWER")"
    note "$(date -u +%H:%M:%S) verdict $v, Worker watch $watch, signals $(jq -c '[.signals[] | select(.state != "ok") | "\(.name)=\(.state)"]' "$ANSWER")"
    if [ "$watch" = rolled_back ]; then verdict=rolled_back; break; fi
    if [ "$v" = rollback ] && [ "$watch" = none ]; then verdict=breach; break; fi
    if [ "$v" = hold ] && [ "$held" = false ]; then held=true; alert "$env" hold "$version" "a signal holds plugin $version: $(jq -c '[.signals[] | select(.state == "hold") | .name]' "$ANSWER")"; fi
    if [ "$watch" = passed ]; then break; fi
  fi
  [ "$(date +%s)" -lt "$deadline" ] || break
  sleep 120
done
out verdict "$verdict"
summary "watch $env $version: $verdict"
