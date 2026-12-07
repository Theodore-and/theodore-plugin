#!/usr/bin/env bash
# Publish one environment's build (design A.3 staging steps 1-3 and promote step 2; as release-plugin.sh steps 3-5,
# with tokens instead of the Keychain and an admin cookie):
#
#   ci/release/publish.sh <env> <dist dir: ci/release/build.sh's out>
#
#   1. upload, create-only (R2_ID, R2_SECRET, R2_ENDPOINT, R2_BUCKET): plugin/theodore-<v>.zip,
#      plugin/theodore-plugin-<v>.tar.gz, plugin/<v>/latest.manifest.json and install/<v>/install.{md,sh,cmd} (the
#      Worker signs and serves the current build's, backend PR #533), client/client-<v>.tar and
#      runtime/<runtime id>/client-<v>.tar. Nothing unversioned is written: the signing key never leaves the Worker,
#      and an early upload changes nothing a user sees.
#   2. register (PUBLISH_TOKEN): POST /api/admin/plugin-builds, then the zip to its upload path. A build already
#      registered for <v> with the same sha256 is left as it is (a re-run).
#   3. the runtime's client rows to <v> (PROMOTE_TOKEN, backend PR #529: client rows only): ci/release/client-row.sh.
# Make current is ci/release/current.sh, after the Windows job has arranged its start state.
source "$(dirname "$0")/lib.sh"
env=${1:?env}; dist=${2:?dist}
origins "$env"
version="$(jq -r .version "$dist/build.json")"
runtime_id="$(jq -r .runtime_id "$dist/build.json")"
[ "$(jq -r .env "$dist/build.json")" = "$env" ] || die "$dist is not a $env build"
bucket="${R2_BUCKET:-$([ "$env" = production ] && printf theodore-releases || printf theodore-releases-staging)}"
t0=$(date +%s)

# 1. upload
r2_put_once "$bucket" "plugin/theodore-$version.zip" "$dist/plugin/theodore-$version.zip"
r2_put_once "$bucket" "plugin/theodore-plugin-$version.tar.gz" "$dist/plugin/theodore-plugin-$version.tar.gz"
r2_put_once "$bucket" "client/client-$version.tar" "$dist/client/client-$version.tar"
r2_put_once "$bucket" "runtime/$runtime_id/client-$version.tar" "$dist/client/client-$version.tar"
for f in install.md install.sh install.cmd; do r2_put_once "$bucket" "install/$version/$f" "$dist/install/$f"; done
# the release document last: the Worker signs it only when the archive it names is present
r2_put_once "$bucket" "plugin/$version/latest.manifest.json" "$dist/plugin/latest.manifest.json"
t1=$(date +%s)

# 2. register
zip="$dist/plugin/theodore-$version.zip"
sha="$(jq -r .zip.sha256 "$dist/plugin/plugin-build.json")"
[ "$(sha256_of "$zip")" = "$sha" ] || die "$zip does not have the sha256 plugin-build.json gives"
existing="$(TOKEN="$PROMOTE_TOKEN" plugin_builds "$env" | jq -c --arg v "$version" '[.builds[] | select(.version == $v)][0] // empty')"
if [ -n "$existing" ]; then
  [ "$(jq -r .sha256 <<<"$existing")" = "$sha" ] || die "plugin $version is registered on $env with other bytes"
  note "plugin $version already registered on $env: $(jq -r '"\(.id) (\(.status))"' <<<"$existing")"
else
  TOKEN="$PUBLISH_TOKEN" api_json POST "$PUBLIC/api/admin/plugin-builds" \
    "$(jq -c --arg r "release pipeline run ${GITHUB_RUN_ID:-local}" '{version, sha256: .zip.sha256, size_bytes: .zip.size, reason: $r}' "$dist/plugin/plugin-build.json")"
  [ "$STATUS" = 201 ] || refused "POST /api/admin/plugin-builds"
  upload_path="$(jq -r '.upload_path // empty' "$ANSWER")"
  note "registered plugin $(jq -r '.build | "\(.version) \(.id) (\(.status))"' "$ANSWER")"
  if [ -n "$upload_path" ]; then
    TOKEN="$PUBLISH_TOKEN" api PUT "$PUBLIC$upload_path" -H 'Content-Type: application/octet-stream' --data-binary "@$zip"
    [ "$STATUS" = 200 ] || refused "PUT $upload_path"
  fi
fi
t2=$(date +%s)

# 3. the runtime's client rows
"$(dirname "$0")/client-row.sh" "$env" "$runtime_id" "$version" "$dist/client/client-$version.tar"
t3=$(date +%s)
summary "publish $env $version: upload $((t1 - t0)) s, register $((t2 - t1)) s, client rows $((t3 - t2)) s"
