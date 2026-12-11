#!/usr/bin/env bash
# The post-deploy check of a plugin release (design A.3 "verify"), public reads only: what users are served now is
# exactly what was built and tested.
#   1. marketplace.json names <version> with the built zip's sha256;
#   2. /plugin/latest.json (the Worker signs it, backend PR #533) verifies against the manifest key pinned in
#      ci/release/keys/<env>.json, and its manifest is the built latest.manifest.json byte for byte;
#   3. install.sh and install.cmd as served are the built ones (/install.sha256 names their sha256);
#   4. client/client-<version>.tar on the download host has launcher.json's pin.
# The signed channel manifest naming client <version> is read by the deep smoke (staging-smoke.yml with the canary).
#
#   ci/release/verify.sh <env> <dist dir> [--wait <s>]   (waits for the 60 s caches to turn, default 120 s)
source "$(dirname "$0")/lib.sh"
env=${1:?env}; dist=${2:?dist}; wait_s=${4:-120}
origins "$env"
version="$(jq -r .version "$dist/build.json")"
zip_sha="$(jq -r .zip.sha256 "$dist/plugin/plugin-build.json")"
deadline=$(( $(date +%s) + wait_s ))
until [ "$(curl --silent --max-time 20 "$PUBLIC/marketplace.json" | jq -r '"\(.plugins[0].version) \(.plugins[0].source.sha256)"' 2>/dev/null)" = "$version $zip_sha" ]; do
  [ "$(date +%s)" -lt "$deadline" ] || die "1. $PUBLIC/marketplace.json does not name $version with the built sha256 after ${wait_s}s"
  sleep 5
done
note "1. marketplace.json names $version, sha256 ${zip_sha:0:12}"

latest="$(mktemp)"
for url in "$PUBLIC/plugin/latest.json" "$DL/plugin/latest.json"; do
  curl --silent --fail --max-time 20 -o "$latest" "$url" || die "2. GET $url failed"
  node - "$latest" "$RELEASE_ROOT/ci/release/keys/$env.json" "$dist/plugin/latest.manifest.json" <<'JS' || die "2. $url does not verify"
const fs = require("fs"), crypto = require("crypto");
const [doc, keys, built] = process.argv.slice(2).map((p) => fs.readFileSync(p, "utf8"));
const d = JSON.parse(doc);
const key = JSON.parse(keys).keys.find((k) => k.kid === d.kid && k.purpose === "manifest");
if (!key) { console.error(`kid ${d.kid} is not a pinned manifest key`); process.exit(1); }
const pub = crypto.createPublicKey({ key: { kty: "OKP", crv: "Ed25519", x: key.x }, format: "jwk" });
if (!crypto.verify(null, Buffer.from(d.manifest, "utf8"), pub, Buffer.from(d.signature, "base64url"))) { console.error("bad signature"); process.exit(1); }
if (d.manifest !== built) { console.error("the signed manifest is not the built latest.manifest.json"); process.exit(1); }
JS
  note "2. $url: signed by ${env} key, names the built manifest"
done

sums="$(curl --silent --fail --max-time 20 "$PUBLIC/install.sha256")" || die "3. GET $PUBLIC/install.sha256 failed"
for f in install.sh install.cmd; do
  want="$(sha256_of "$dist/install/$f")"
  got="$(public_sha256 "$PUBLIC/$f")"
  [ "$got" = "$want" ] || die "3. $PUBLIC/$f is not the built $f"
  grep -q "$want" <<<"$sums" || die "3. /install.sha256 does not name the built $f"
done
note "3. install.sh and install.cmd served as built"

pin="$(jq -r .client_sha256 "$dist/build.json")"
[ "$(public_sha256 "$DL/client/client-$version.tar")" = "$pin" ] || die "4. $DL/client/client-$version.tar is not the pinned client"
note "4. client-$version.tar on $DL has the pin"
summary "verify $env $version: served = built"
