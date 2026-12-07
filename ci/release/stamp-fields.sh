#!/usr/bin/env bash
# The PR row "stamp fields" (pipeline design A.1; approved by the release session 8 Dec 2026): a pull request may not
# edit a stamp field (the client's version, both plugin.json versions, shim_version and the client pins of both
# launcher.json, PIN_CLIENT_VERSION and PIN_CLIENT of both installers, a CHANGELOG version heading) unless its author
# is the release App (RELEASE_BOT_NAME; unset: nobody is). Only the release commit writes them.
#
#   AUTHOR=<PR author login> BOT=<RELEASE_BOT_NAME> BASE=<base sha> HEAD_SHA=<PR head sha> ci/release/stamp-fields.sh
#
# The judge is tools/release_stamp.py as it is at BASE (main), not the PR's copy, so a PR cannot change the rule it
# is judged by; only while main has no stamp-edits yet (this row's own PR) is the PR's copy used, and it says so.
# Changes since the merge base are the PR's own: a release commit on main after the PR branched is not counted.
set -euo pipefail
cd "$(dirname "$0")/../.."
: "${BASE:?}" "${HEAD_SHA:?}"
if [ -n "${BOT:-}" ] && [ "${AUTHOR:-}" = "$BOT" ]; then
  echo "the author is the release App ($BOT): stamp fields may change"
  exit 0
fi
judge="$(mktemp -d)/release_stamp.py"
if git show "$BASE:tools/release_stamp.py" > "$judge" 2>/dev/null && grep -q '"stamp-edits"' "$judge"; then
  echo "judged by tools/release_stamp.py at the base ${BASE:0:12}"
else
  cp tools/release_stamp.py "$judge"
  echo "::notice::the base has no stamp-edits yet: judged by this PR's own tools/release_stamp.py"
fi
since="$(git merge-base "$BASE" "$HEAD_SHA")"
if ! python3 -I "$judge" --repo . stamp-edits "$since" "$HEAD_SHA"; then
  echo "::error::this PR edits stamp fields, which only the release pipeline's own commit may change (author ${AUTHOR:-unknown} is not the release App). Leave versions and client pins as they are on main."
  exit 1
fi
