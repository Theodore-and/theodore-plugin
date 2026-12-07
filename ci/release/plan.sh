#!/usr/bin/env bash
# The release pipeline's plan step (design A.3 "plan"; approved FIX 1). No secrets: a read-only job token.
#
#   EVENT=push|workflow_dispatch SHA=<main's commit> [SOURCE=<sha>] RELEASE_PAUSE=... GH_TOKEN=... ci/release/plan.sh
#
# Outputs (GITHUB_OUTPUT): go (true|false), why, source (the commit whose code ships), restore_tag (a dispatched
# roll-forward: the release tag whose tree the release commit restores), base_tag, gate_url, timings.
#   1. pause: RELEASE_PAUSE all (or anything unknown) ends the run as held.
#   2. source: a push ships main's commit. A dispatch with `source` (a roll-forward, or a person re-shipping an earlier
#      release) must name a commit reachable from main that is the Release-Of of a plugin-v* tag (FIX 1); anything
#      else is refused. Its code ships as a new version on top of main's head (FIX 2: never an old sha).
#   2b. release commits: the gate skips the release App's own pushes, so plan checks them instead. A head that is a
#      release commit is verified (stamp fields over one parent; its restore parent exactly the tag's tree) and then
#      ends the run as nothing to do; every release or restore commit on main's first-parent line since the base tag
#      (the base tag's own included) is verified before anything ships. A matching gate key alone is not enough: any
#      other change in such a commit refuses the run (and every later run, until a person removes it from main).
#   3. anything shipped? Against the release production serves now (its tag), else the newest tag: nothing shipped
#      changed (docs, tests, CI), no release. A roll-forward always ships.
#   4. requires backend: ci/release/requires-backend.txt at the source names the oldest backend tag it needs (empty:
#      none); both environments' x-theodore-backend must be at least that, or the run is held.
#   5. gate reuse by key: a candidate (the source, its second parent, the PR heads GitHub names for it, the previous
#      release and its Release-Of; for a dispatch the tag and its Release-Of) whose stamp-neutral tree equals the
#      source's and that .github/ci/gate-status.sh calls green (main's REQUIRED_PARTS, the existing trust rules, no
#      testfail mark) is reused. Otherwise the step waits for main's own gate on the source (GATE_WAIT s, default 1200).
source "$(dirname "$0")/lib.sh"
cd "$RELEASE_ROOT" || exit 1
REPO="${GITHUB_REPOSITORY:?}"
SHA="${SHA:?}"
t0=$(date +%s)
stamp_tool() { python3 tools/release_stamp.py "$@"; }
hold() { out go false; out why "$1"; summary "**held/no release:** $1"; exit 0; }

# 1. pause
if pause_holds plan; then hold "RELEASE_PAUSE=${RELEASE_PAUSE}"; fi

# 2. source
git fetch --quiet --tags --force origin '+refs/heads/main:refs/remotes/origin/main'
MAIN_REF="${RELEASE_MAIN_REF:-origin/main}"
restore_tag=""
forced=false
if [ "${EVENT:-push}" = workflow_dispatch ] && [ -n "${SOURCE:-}" ]; then
  restore_tag="$(stamp_tool check-source "$SOURCE" --main "$MAIN_REF")" || die "refused: source $SOURCE (FIX 1: reachable from main and the Release-Of of a plugin-v* tag)"
  src="$SOURCE"
  forced=true
  note "dispatched source $src is the Release-Of of $restore_tag: its tree ships again as a new version"
else
  src="$SHA"
  if [ -n "$(stamp_tool release-of "$src")" ] || git log -1 --format=%B "$src" | grep -q '^Release-Stamp:'; then
    stamp_tool verify-release-commits "$src" >&2 || die "refused: the release commit at ${src:0:12} is more than stamp fields over its parent"
    hold "the head is a release commit"
  fi
fi
out source "$src"
out restore_tag "$restore_tag"

# 3. anything shipped? (RELEASE_DRY_RUN=true, the structural proof: no environment is read, and the gate is not waited for)
origins production
served=""
[ "${RELEASE_DRY_RUN:-false}" = true ] ||
  served="$(curl --silent --max-time 30 "$PUBLIC/marketplace.json" | jq -r '.plugins[0].version // empty' 2>/dev/null || true)"
base_tag=""
if [ -n "$served" ] && git rev-parse -q --verify "refs/tags/plugin-v$served" >/dev/null; then
  base_tag="plugin-v$served"
else
  base_tag="$(stamp_tool last-tag --before "$src" || true)"
fi
out base_tag "$base_tag"
stamp_tool verify-release-commits "$SHA" ${base_tag:+--since "$base_tag"} >&2 ||
  die "refused: a release or restore commit on main since ${base_tag:-the first commit} is more than the pipeline makes"
note "production serves ${served:-nothing readable}; shipped files compared with ${base_tag:-no tag (first pipeline release)}"
if [ "$forced" = false ] && [ -n "$base_tag" ]; then
  if changed="$(stamp_tool shipped-changed --since "$base_tag" --head "$src")"; then
    note "shipped files changed since $base_tag: $(printf '%s' "$changed" | wc -l | tr -d ' ')"
    printf '%s\n' "$changed" | head -n 20 | sed 's/^/  /' >&2
  else
    hold "nothing shipped changed since $base_tag"
  fi
fi

# 4. requires backend
required="$(git show "$src:ci/release/requires-backend.txt" 2>/dev/null | sed -n '/^[^#]/{p;q;}' | tr -d '[:space:]' || true)"
if [ -n "$required" ] && [ "${RELEASE_DRY_RUN:-false}" != true ]; then
  for env in staging production; do
    tag="$(served_backend "$env")"
    stamp_tool backend-satisfies --required "$required" --served "$tag" ||
      hold "needs backend $required; $env serves $tag (release the backend first, then dispatch release.yml)"
    note "$env backend $tag satisfies $required"
  done
fi

# 5. gate reuse by key
key="$(stamp_tool neutral-key "$src")"
candidates="$src"
candidates="$candidates $(git rev-parse -q --verify "$src^2" 2>/dev/null || true)"
candidates="$candidates $(gh api "repos/$REPO/commits/$src/pulls" --jq '.[].head.sha' 2>/dev/null | tr '\n' ' ' || true)"
if [ -n "$base_tag" ]; then
  candidates="$candidates $(git rev-parse "$base_tag^{commit}") $(stamp_tool release-of "$base_tag")"
fi
if [ -n "$restore_tag" ]; then
  candidates="$candidates $(git rev-parse "$restore_tag^{commit}")"
fi
gate_url=""
seen=" "
for c in $candidates; do
  case "$seen" in *" $c "*) continue ;; esac
  seen="$seen$c "
  git cat-file -e "$c^{commit}" 2>/dev/null || git fetch --quiet origin "$c" 2>/dev/null || { note "candidate ${c:0:12}: not fetchable"; continue; }
  [ "$(stamp_tool neutral-key "$c")" = "$key" ] || { note "candidate ${c:0:12}: other key"; continue; }
  if url="$(.github/ci/gate-status.sh green "$REPO" gate/plugin "$c")"; then
    gate_url="$url"; note "gate reused from ${c:0:12} (same stamp-neutral tree): $url"; break
  fi
  note "candidate ${c:0:12}: same key, not green"
done
if [ -z "$gate_url" ] && [ "${RELEASE_DRY_RUN:-false}" = true ]; then
  gate_url="(dry run: no gate reused, none waited for)"
elif [ -z "$gate_url" ]; then
  wait_s="${GATE_WAIT:-1200}"
  note "no candidate reuses: waiting up to ${wait_s}s for the gate on ${src:0:12}"
  deadline=$(( $(date +%s) + wait_s ))
  while [ "$(date +%s)" -lt "$deadline" ]; do
    if url="$(.github/ci/gate-status.sh green "$REPO" gate/plugin "$src")"; then gate_url="$url"; break; fi
    sleep 30
  done
  [ -n "$gate_url" ] || die "no green gate for ${src:0:12} or any candidate with its key within ${wait_s}s"
fi
out gate_url "$gate_url"
out go true
out why "$([ "$forced" = true ] && printf 'roll forward to %s' "$restore_tag" || printf 'shipped files changed')"
summary "plan: ships ${src:0:12}; gate $gate_url; $(( $(date +%s) - t0 )) s"
