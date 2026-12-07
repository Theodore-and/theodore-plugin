#!/usr/bin/env bash
# One environment's build of the committed release (design A.3 stamp-build step 2; as release-plugin.sh step 2):
# a clean copy of HEAD, stamped for <env> with the manifest keys pinned in ci/release/keys/<env>.json, the archives
# (tools/build_plugin_archives.py --release) and the client tar, whose sha256 must equal launcher.json's pin.
#
#   ci/release/build.sh <env> <out dir>
#
# <out>/plugin/  theodore-<v>.zip, theodore-plugin-<v>.tar.gz, latest.manifest.json, plugin-build.json
# <out>/client/  client-<v>.tar
# <out>/install/ install.md, install.sh, install.cmd (stamped for <env>)
# <out>/build.json  {env, version, commit, client_sha256, runtime_id}
source "$(dirname "$0")/lib.sh"
env=${1:?env}; out_dir=${2:?out dir}
cd "$RELEASE_ROOT" || exit 1
mkdir -p "$out_dir"
out_dir="$(cd "$out_dir" && pwd)"
copy="$(mktemp -d)"
trap 'rm -rf "$copy"' EXIT
git archive HEAD | tar -x -C "$copy"
python3 "$copy/tools/sync_launchers.py" --env "$env" --keys "$RELEASE_ROOT/ci/release/keys/$env.json" >/dev/null
python3 "$copy/tools/build_plugin_archives.py" --release --out "$out_dir/plugin" >/dev/null
python3 "$copy/runtime/build/build_client.py" --out "$out_dir/client" >/dev/null
mkdir -p "$out_dir/install"
cp "$copy/install/install.md" "$copy/install/install.sh" "$copy/install/install.cmd" "$out_dir/install/"
launcher="$copy/plugins/theodore/skills/pptx/scripts/launcher.json"
version="$(jq -r .version "$out_dir/plugin/plugin-build.json")"
client_tar="$out_dir/client/client-$version.tar"
[ -f "$client_tar" ] || die "the client tar is not client-$version.tar: the plugin and client versions differ"
pin="$(jq -r .stage1_client_sha256 "$launcher")"
[ "$(sha256_of "$client_tar")" = "$pin" ] || die "client-$version.tar does not have launcher.json's pinned sha256 ($env)"
jq -n --arg env "$env" --arg v "$version" --arg c "$(git rev-parse HEAD)" --arg s "$pin" --arg r "$(jq -r .stage1_runtime_id "$launcher")" \
  '{env: $env, version: $v, commit: $c, client_sha256: $s, runtime_id: $r}' >"$out_dir/build.json"
note "built $env $version: $(cd "$out_dir" && find . -type f | sort | tr '\n' ' ')"
