# shellcheck shell=bash
# Shared by the release pipeline's scripts (ci/release/*.sh, .github/workflows/release.yml). Sourced, never run.
# Prints statuses, versions, ids and URLs only: this repository's logs are public, so never a token, a code, a report's
# text or a user's address.
set -euo pipefail

RELEASE_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
export RELEASE_ROOT

die() { printf '::error::%s\n' "$*" >&2; exit 1; }
note() { printf '%s\n' "$*" >&2; }
out() { [ -n "${GITHUB_OUTPUT:-}" ] && printf '%s=%s\n' "$1" "$2" >>"$GITHUB_OUTPUT"; printf '%s=%s\n' "$1" "$2" >&2; }
summary() { [ -n "${GITHUB_STEP_SUMMARY:-}" ] && printf '%s\n' "$*" >>"$GITHUB_STEP_SUMMARY"; note "$*"; }

# The three origins of an environment (the contract's x-theodore.origins, as tools/sync_launchers.py ORIGINS).
origins() { # <env>: sets PUBLIC API DL
  case "$1" in
    production) PUBLIC=https://theodoreand.ai API=https://api.theodoreand.ai DL=https://dl.theodoreand.ai ;;
    staging) PUBLIC=https://staging.theodoreand.ai API=https://staging-api.theodoreand.ai DL=https://staging-dl.theodoreand.ai ;;
    *) die "unknown environment: $1" ;;
  esac
}

# RELEASE_PAUSE (approved: off, production, all). Anything unknown holds everything, so a typo never ships.
pause_holds() { # <stage: plan|staging|promote>: exit 0 when the switch holds that stage
  local p="${RELEASE_PAUSE:-off}"
  case "$p" in
    off | "") return 1 ;;
    production) [ "$1" = promote ] ;;
    *) return 0 ;;
  esac
}

# api <METHOD> <origin><path> [curl args...]: a call with a bearer from $TOKEN, never printed (the header goes on
# stdin). Sets STATUS; the answer is in $ANSWER.
ANSWER="$(mktemp)"
api() {
  local method=$1 url=$2; shift 2
  [ -n "${TOKEN:-}" ] || die "api $method $url: no token in this job"
  STATUS="$(printf 'Authorization: Bearer %s\n' "$TOKEN" |
    curl --silent --show-error --max-time 120 --retry 2 --retry-connrefused -X "$method" -H @- -H 'Accept: application/json' \
      -H 'User-Agent: theodore-release-pipeline' --output "$ANSWER" --write-out '%{http_code}' "$@" "$url")" || STATUS=000
}
api_json() { # <METHOD> <url> <json body>
  api "$1" "$2" -H 'Content-Type: application/json' --data-binary "$3"
}
refused() { die "$1 answered $STATUS: $(jq -c '.error | {code, message}' "$ANSWER" 2>/dev/null || printf 'not JSON')"; }

sha256_of() { if command -v sha256sum >/dev/null; then sha256sum "$1" | cut -d' ' -f1; else shasum -a 256 "$1" | cut -d' ' -f1; fi; }
size_of() { wc -c <"$1" | tr -d ' '; }

# The served object's sha256 at a public URL; empty when it answers 404; dies on anything else.
public_sha256() { # <url>
  local tmp code
  tmp="$(mktemp)"
  code="$(curl --silent --max-time 300 --retry 2 -o "$tmp" -w '%{http_code}' "$1")" || code=000
  case "$code" in
    200) sha256_of "$tmp" ;;
    404) printf '' ;;
    *) rm -f "$tmp"; die "GET $1 answered $code" ;;
  esac
  rm -f "$tmp"
}

# r2_put_once <bucket> <key> <file>: create-only upload through R2's S3 API (If-None-Match: *), with the SHA-256
# checksum stored on the object (the bulk runtime verify route reads it). An object already there with the same
# bytes is skipped; other bytes stop the run: versioned objects are never replaced. Needs R2_ID, R2_SECRET and
# R2_ENDPOINT (https://<account>.r2.cloudflarestorage.com, a non-secret environment variable).
r2_put_once() {
  local bucket=$1 key=$2 file=$3 sum b64 code
  [ -n "${R2_ID:-}" ] && [ -n "${R2_SECRET:-}" ] && [ -n "${R2_ENDPOINT:-}" ] || die "R2 credentials or endpoint missing in this job"
  sum="$(sha256_of "$file")"
  b64="$(printf '%s' "$sum" | xxd -r -p | base64)"
  code="$(curl --silent --show-error --max-time 600 --retry 2 --aws-sigv4 'aws:amz:auto:s3' --user "$R2_ID:$R2_SECRET" \
    -H 'If-None-Match: *' -H "x-amz-checksum-sha256: $b64" -H 'Content-Type: application/octet-stream' \
    -T "$file" -o /dev/null -w '%{http_code}' "$R2_ENDPOINT/$bucket/$key")" || code=000
  case "$code" in
    200) note "uploaded $key ($(size_of "$file") bytes)" ;;
    412)
      [ "$(public_sha256 "$DL/$key")" = "$sum" ] || die "$key is already on $DL with other bytes: a versioned object is never replaced"
      note "already there, same bytes: $key" ;;
    *) die "PUT $key answered $code" ;;
  esac
}

# The build ids and statuses of an environment (promote token): {"builds":[{id,version,status,...}]}
plugin_builds() { # <env> -> JSON on stdout
  origins "$1"
  api GET "$PUBLIC/api/admin/plugin-builds"
  [ "$STATUS" = 200 ] || refused "GET /api/admin/plugin-builds ($1)"
  jq -c '{builds: (.builds // .items // [])}' "$ANSWER"
}
build_id() { # <env> <version>
  plugin_builds "$1" | jq -r --arg v "$2" '[.builds[] | select(.version == $v)][0].id // empty'
}
current_build() { # <env> -> "<id> <version>" of the current build, empty when none
  plugin_builds "$1" | jq -r '[.builds[] | select(.status == "current")][0] | select(.) | "\(.id) \(.version)"'
}

# The backend tag an environment serves (x-theodore-backend, backend PR #528), "absent" when the header is missing.
served_backend() { # <env>
  origins "$1"
  local tag
  tag="$(curl --silent --max-time 30 -o /dev/null -D - "$API/v1/keys" | tr -d '\r' | awk -F': ' 'tolower($1) == "x-theodore-backend" { print $2 }' | tail -n 1)"
  printf '%s' "${tag:-absent}"
}

# Owner alert for a hold, block, rollback or alert (backend PR #532, promote token): never fails the caller.
alert() { # <env> <event: rollback|hold|block|alert> <version> <reason>
  origins "$1"
  local run_url="${GITHUB_SERVER_URL:-https://github.com}/${GITHUB_REPOSITORY:-}/actions/runs/${GITHUB_RUN_ID:-}"
  api_json POST "$PUBLIC/api/admin/alerts/release" "$(jq -nc --arg e "$2" --arg v "$3" --arg r "$4" --arg u "$run_url" \
    '{component: "plugin", version: $v, event: $e, reason: $r, run_url: $u}')" || true
  note "alert $2 for plugin $3 on $1: HTTP $STATUS"
}
