#!/usr/bin/env bash
# The release commit (design A.1, A.3 stamp-build; approved FIX 2), built and checked before anything is pushed.
#
#   SOURCE=<sha> [RESTORE_TAG=plugin-v<x>] [BUILDS_FILES="a.json b.json"] ci/release/stamp.sh <dist dir>
#
#   1. the base is main's head as it is now. A push run whose source is no longer main's head ends *superseded* (the
#      newer run ships both). A roll forward (RESTORE_TAG) first commits "Restore plugin <x>" on main's head with
#      that release's tree: the old code comes back as a new commit, never as an old sha.
#   2. the version: tools/release_stamp.py next --published (tags, both environments' registered builds from
#      BUILDS_FILES, and both download hosts; a number already used is skipped);
#   3. stamp + sync_launchers, then `sync_launchers --check`; commit "Release plugin <v>" with the trailers
#      Release-Stamp and Release-Of, as the release App;
#   4. verify-stamp-only against the source (or the restored tag): the release commit adds stamp fields and nothing else;
#   5. both builds (ci/release/build.sh), then stamp-equivalent: production = staging, hosts and keys aside;
#   6. tag plugin-v<v> (annotated). Nothing is pushed here: release.yml's next step pushes main and the tag in one
#      atomic push, fast-forward only (no force: a moved main refuses it), with the App's token, which no build step sees.
# Outputs: version, release_sha, superseded.
source "$(dirname "$0")/lib.sh"
dist=${1:?dist dir}
cd "$RELEASE_ROOT" || exit 1
SOURCE="${SOURCE:?}"
t0=$(date +%s)
# RELEASE_DRY_RUN=true (the structural proof): the base is RELEASE_BASE (default HEAD), no download host is read
if [ "${RELEASE_DRY_RUN:-false}" = true ]; then
  head="$(git rev-parse "${RELEASE_BASE:-HEAD}")"
else
  git fetch --quiet --tags --force origin '+refs/heads/main:refs/remotes/origin/main'
  head="$(git rev-parse origin/main)"
fi
if [ -z "${RESTORE_TAG:-}" ] && [ "$head" != "$SOURCE" ]; then
  out superseded true
  summary "**superseded:** main moved to ${head:0:12} since ${SOURCE:0:12}; the newer run releases both"
  exit 0
fi
git checkout --quiet --detach "$head"
git config user.name "${RELEASE_BOT_NAME:-theodore-release[bot]}"
git config user.email "${RELEASE_BOT_EMAIL:-theodore-release[bot]@users.noreply.github.com}"

# 1. roll forward: the restored tree as a new commit on main's head
check_base="$SOURCE"
if [ -n "${RESTORE_TAG:-}" ]; then
  tree="$(git rev-parse "$RESTORE_TAG^{tree}")"
  if [ "$tree" != "$(git rev-parse 'HEAD^{tree}')" ]; then
    restore="$(git commit-tree "$tree" -p HEAD -m "Restore plugin ${RESTORE_TAG#plugin-v} (roll forward)" \
      -m "Roll-Forward-Of: $RESTORE_TAG" -m "Release-Of: $SOURCE")"
    git reset --quiet --hard "$restore"
  fi
  check_base="$RESTORE_TAG"
fi
t1=$(date +%s)

# 2. the version
builds=()
for f in ${BUILDS_FILES:-}; do builds+=(--builds "$f"); done
published=--published; [ "${RELEASE_DRY_RUN:-false}" = true ] && published=
version="$(python3 tools/release_stamp.py next $published ${builds[@]+"${builds[@]}"})"
note "version $version"

# 3. stamp, check, commit
python3 tools/release_stamp.py stamp --version "$version" >&2
python3 tools/sync_launchers.py --check >&2 || die "sync_launchers --check fails after the stamp"
git add -A
git commit --quiet -m "Release plugin $version" --trailer "Release-Stamp: $version" --trailer "Release-Of: $SOURCE"
t2=$(date +%s)

# 4. stamp fields only
python3 tools/release_stamp.py verify-stamp-only "$check_base" HEAD >&2 || die "the release commit changes more than stamp fields"

# 5. both builds, equivalent
rm -rf "$dist"; mkdir -p "$dist"
"$(dirname "$0")/build.sh" staging "$dist/staging"
"$(dirname "$0")/build.sh" production "$dist/production"
python3 tools/release_stamp.py stamp-equivalent "$dist/production" "$dist/staging" --keys-dir ci/release/keys >&2 ||
  die "the production build differs from the staging build beyond hosts and keys"
t3=$(date +%s)

# 6. the annotated tag; the push (main and the tag in one atomic push, fast-forward only) is the workflow's next step,
# the only one that holds the App's token
git tag -a "plugin-v$version" -m "plugin $version" HEAD
out superseded false
out version "$version"
out release_sha "$(git rev-parse HEAD)"
summary "stamp-build $version: base $((t1 - t0)) s, stamp $((t2 - t1)) s, builds + equivalence $((t3 - t2)) s"
