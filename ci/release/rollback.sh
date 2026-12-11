#!/usr/bin/env bash
# Roll a plugin release back (design A.4) and start its roll forward (approved FIX 2).
#
#   PROMOTE_TOKEN=... R2_*=... GH_TOKEN=... ci/release/rollback.sh <env> <version> <previous version> <runtime id> \
#       <worker rolled back: true|false> <reason>
#
#   0. nothing when production serves neither <version> nor the previous one (a newer release is current);
#   1. make the previous build current, unless the Worker already did (watches[].status rolled_back: it would 409);
#   2. the runtime's client rows back to the previous client (the Worker leaves them): its tar, from the download
#      host, put at runtime/<id>/client-<prev>.tar when missing there; the manifest then carries client rollback: true
#      while the newer build has been served (backend PR #530), so installations on <version> step down;
#   3. an owner alert with the reason and the run;
#   4. the roll forward: dispatch release.yml with source = the previous release tag's Release-Of. Its stamp-build
#      makes a commit on main's head whose tree is that release's tree (never an old sha pushed) and ships it as a new
#      version, which is the only way to repair Claude Code's plugin copy (it never downgrades). No tag (the previous
#      version predates the pipeline): no roll forward; the alert says so.
source "$(dirname "$0")/lib.sh"
env=${1:?env}; version=${2:?version}; previous=${3:?previous version}; runtime_id=${4:?runtime id}; by_worker=${5:-false}; reason=${6:-rollback}
origins "$env"
export TOKEN="${PROMOTE_TOKEN:?PROMOTE_TOKEN}"
cd "$RELEASE_ROOT" || exit 1
t0=$(date +%s)

# 0. still ours to roll back: production serves <version>, or (the Worker acted) the previous one. A newer release made
# current since then is never undone from here.
now="$(current_build "$env" | cut -d' ' -f2)"
if [ "$now" != "$version" ] && [ "$now" != "$previous" ]; then
  alert "$env" alert "$version" "rollback of $version skipped: $env now serves $now"
  summary "rollback skipped: $env serves $now, neither $version nor $previous"
  exit 0
fi
[ "$now" = "$previous" ] && by_worker=true

# 1. previous build current
if [ "$by_worker" = true ]; then
  note "1. the Worker already made the previous build current: skipped"
else
  "$(dirname "$0")/current.sh" "$env" "$previous" "rollback of $version: $reason"
fi

# 2. client rows back
bucket="${R2_BUCKET:-$([ "$env" = production ] && printf theodore-releases || printf theodore-releases-staging)}"
tar="$(mktemp)"
curl --silent --fail --max-time 300 -o "$tar" "$DL/client/client-$previous.tar" || die "2. $DL/client/client-$previous.tar is not there"
r2_put_once "$bucket" "runtime/$runtime_id/client-$previous.tar" "$tar"
"$(dirname "$0")/client-row.sh" "$env" "$runtime_id" "$previous" "$tar"

# 3. alert
alert "$env" rollback "$version" "$reason; previous $previous current again"

# 4. roll forward
git fetch --quiet --tags --force origin
source_sha="$(python3 tools/release_stamp.py release-of "plugin-v$previous" 2>/dev/null || true)"
if [ -n "$source_sha" ]; then
  gh workflow run release.yml --repo "${GITHUB_REPOSITORY:?}" --ref main -f source="$source_sha"
  summary "rollback $env $version -> $previous in $(( $(date +%s) - t0 )) s; roll forward dispatched (source ${source_sha:0:12}, plugin-v$previous)"
else
  alert "$env" alert "$version" "rolled back to $previous, which has no plugin-v tag: no automatic roll forward; Claude Code copies stay on $version until the next release"
  summary "rollback $env $version -> $previous in $(( $(date +%s) - t0 )) s; **no roll forward** (plugin-v$previous has no Release-Of)"
fi
