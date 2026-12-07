#!/usr/bin/env bash
# Make a registered plugin build current (PROMOTE_TOKEN, backend PR #529): one PATCH, which with the Worker serving
# /plugin/latest.json and install.* from the current build (PR #533) is the whole promotion. Already current: nothing.
#
#   PROMOTE_TOKEN=... ci/release/current.sh <env> <version> [<reason>]
source "$(dirname "$0")/lib.sh"
env=${1:?env}; version=${2:?version}; reason=${3:-release pipeline run ${GITHUB_RUN_ID:-local}}
origins "$env"
export TOKEN="${PROMOTE_TOKEN:?PROMOTE_TOKEN}"
row="$(plugin_builds "$env" | jq -c --arg v "$version" '[.builds[] | select(.version == $v)][0] // empty')"
[ -n "$row" ] || die "plugin $version is not registered on $env"
if [ "$(jq -r .status <<<"$row")" = current ]; then note "plugin $version is already current on $env"; exit 0; fi
api_json PATCH "$PUBLIC/api/admin/plugin-builds/$(jq -r .id <<<"$row")" "$(jq -nc --arg r "$reason" '{status: "current", reason: $r}')"
[ "$STATUS" = 200 ] || refused "make plugin $version current on $env"
served="$(curl --silent --max-time 30 "$PUBLIC/marketplace.json" | jq -r '.plugins[0].version // empty')"
note "plugin $version current on $env; marketplace.json serves ${served:-?} (cached up to 60 s)"
