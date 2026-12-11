#!/usr/bin/env bash
# The runtime's client rows to one client version, with the promote token (backend PR #529: it may register client
# rows only, also over a withdrawn row). The token form of theodore's scripts/cloud/replace-runtime-client.sh: per
# target (platform, arch), back to back, withdraw the client rows of other versions, register the new one (r2_key
# runtime/<id>/client-<v>.tar, lock_sha256 copied from the target's rows) and verify it (the PATCH hashes the bytes).
# A target already at <v> is left as it is (an uploaded row is verified), so a second run changes nothing. Used by
# publish.sh (forward) and rollback.sh (back to the previous client).
#
#   PROMOTE_TOKEN=... ci/release/client-row.sh <env> <runtime id> <version> <client tar>
source "$(dirname "$0")/lib.sh"
env=${1:?env}; runtime_id=${2:?runtime id}; version=${3:?version}; tar=${4:?client tar}
origins "$env"
export TOKEN="${PROMOTE_TOKEN:?PROMOTE_TOKEN}"
key="runtime/$runtime_id/client-$version.tar"
sha="$(sha256_of "$tar")"; size="$(size_of "$tar")"
[ "$(public_sha256 "$DL/$key")" = "$sha" ] || die "$DL/$key is not the tar's bytes: upload it first"
reason="release pipeline run ${GITHUB_RUN_ID:-local}: client $version"

api GET "$PUBLIC/api/admin/runtime-bundles?runtime_id=$runtime_id"
[ "$STATUS" = 200 ] || refused "GET runtime-bundles"
live="$(jq -c '[.bundles[] | select(.status != "withdrawn")]' "$ANSWER")"
[ "$(jq 'length' <<<"$live")" -gt 0 ] || die "no rows for runtime $runtime_id on $env"
unverified="$(jq -r '.[] | select(.part != "client" and .status != "verified") | "\(.platform)/\(.arch) \(.part)"' <<<"$live")"
[ -z "$unverified" ] || die "runtime $runtime_id has unverified parts on $env: $(tr '\n' ' ' <<<"$unverified")"
conflict="$(jq -r --arg v "$version" --arg s "$sha" '.[] | select(.part == "client" and .version == $v and .sha256 != $s) | "\(.platform)/\(.arch)"' <<<"$live")"
[ -z "$conflict" ] || die "client $version is registered with other bytes for: $(tr '\n' ' ' <<<"$conflict")"
targets="$(jq -r '[.[] | select(.part != "client") | "\(.platform)\t\(.arch)"] | unique | .[]' <<<"$live")"
changed=0
while IFS=$'\t' read -r platform arch; do
  [ -n "$platform" ] || continue
  target="$(jq -c --arg p "$platform" --arg a "$arch" '[.[] | select(.platform == $p and .arch == $a and .part == "client")]' <<<"$live")"
  current="$(jq -c --arg v "$version" '[.[] | select(.version == $v)] | first // empty' <<<"$target")"
  if [ -n "$current" ]; then
    if [ "$(jq -r .status <<<"$current")" = uploaded ]; then
      api_json PATCH "$PUBLIC/api/admin/runtime-bundles/$(jq -r .id <<<"$current")" "$(jq -nc --arg r "$reason" '{status: "verified", reason: $r}')"
      [ "$STATUS" = 200 ] || refused "verify $platform/$arch client $version"
      changed=$((changed + 1))
    fi
    continue
  fi
  lock="$(jq -r --arg p "$platform" --arg a "$arch" '[.[] | select(.platform == $p and .arch == $a) | .lock_sha256 // empty] | first // empty' <<<"$live")"
  body="$(jq -nc --arg id "$runtime_id" --arg p "$platform" --arg a "$arch" --arg k "$key" --arg s "$sha" --argjson n "$size" \
    --arg v "$version" --arg l "$lock" --arg r "$reason" \
    '{runtime_id: $id, platform: $p, arch: $a, part: "client", version: $v, r2_key: $k, sha256: $s, size_bytes: $n, reason: $r}
     + (if $l == "" then {} else {lock_sha256: $l} end)')"
  for old in $(jq -r '.[].id' <<<"$target"); do
    api_json PATCH "$PUBLIC/api/admin/runtime-bundles/$old" "$(jq -nc --arg r "$reason" '{status: "withdrawn", reason: $r}')"
    [ "$STATUS" = 200 ] || refused "withdraw $platform/$arch client row $old"
  done
  api_json POST "$PUBLIC/api/admin/runtime-bundles" "$body"
  [ "$STATUS" = 201 ] || refused "register $platform/$arch client $version"
  new_id="$(jq -r .bundle.id "$ANSWER")"
  api_json PATCH "$PUBLIC/api/admin/runtime-bundles/$new_id" "$(jq -nc --arg r "$reason" '{status: "verified", reason: $r}')"
  [ "$STATUS" = 200 ] || refused "verify $platform/$arch client $version"
  changed=$((changed + 1))
done <<<"$targets"
note "runtime $runtime_id on $env: client $version on every target ($changed changed)"
