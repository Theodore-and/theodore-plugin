# Generated into each Unix bootstrap, before any HEAD or transfer.
proxy_helper() {
  if [ ! -s "$proxy_dir/native.js" ]; then
    cat >"$proxy_dir/native.js" <<'THEODORE_NATIVE_PROXY'
@@MAC_HELPER@@
THEODORE_NATIVE_PROXY
  fi
}

proxy_wsl_helper() {
  cat >"$proxy_dir/proxy-wsl.ps1" <<'THEODORE_WSL_PROXY'
@@WSL_HELPER@@
THEODORE_WSL_PROXY
}

proxy_native() (
  # Under Rosetta (an x86_64 shell on Apple silicon) JXA's ObjC.registerSubclass never returns, so the helper ran
  # to its deadline (5 Dec 2026). arch execs in place: the watchdog below still kills the helper itself.
  if [ "$1" = /usr/bin/osascript ] && [ "$(/usr/sbin/sysctl -n sysctl.proc_translated 2>/dev/null)" = 1 ]; then
    set -- /usr/bin/arch -arm64 "$@"
  fi
  "$@" <&3 3<&- &
  pn_child=$!
  # The helper also enforces a URLSession timeout. Reap it even if the bridge gets stuck.
  ( sleep "$pn_wait" & pn_sleep=$!; trap 'kill "$pn_sleep" 2>/dev/null; exit' TERM INT; wait "$pn_sleep"; kill -KILL "$pn_child" 2>/dev/null ) &
  pn_watch=$!
  wait "$pn_child"; pn_rc=$?
  kill "$pn_watch" 2>/dev/null; wait "$pn_watch" 2>/dev/null
  exit "$pn_rc"
) 3<&0

@@LINUX_HELPER@@

proxy_route() { # url; writes DIRECT, ENV, MAC or an ordered list of validated endpoints
  pr_url=$1
  case "$pr_url" in
    https://*) [ -z "${https_proxy:-}${HTTPS_PROXY:-}${all_proxy:-}${ALL_PROXY:-}" ] || { printf 'ENV\n'; return; } ;;
    http://*) [ -z "${http_proxy:-}${all_proxy:-}${ALL_PROXY:-}" ] || { printf 'ENV\n'; return; } ;;
  esac
  pr_host=${pr_url#*://}; pr_host=${pr_host%%/*}; pr_host=${pr_host%%:*}
  pr_bypass=${no_proxy-${NO_PROXY:-}}
  for pr_item in $(printf '%s' "$pr_bypass" | tr ',' ' '); do
    pr_item=${pr_item#.}
    case "$pr_host" in "$pr_item"|*."$pr_item") printf 'DIRECT\n'; return ;; esac
    [ "$pr_item" != '*' ] || { printf 'DIRECT\n'; return; }
  done
  if [ -n "${WSL_PAC_URL:-}${WSL_INTEROP:-}" ] && [ "$proxy_platform" != Darwin ]; then
    if command -v powershell.exe >/dev/null 2>&1 && command -v wslpath >/dev/null 2>&1; then
      printf 'WSL\n'
    elif [ -n "${WSL_PAC_URL:-}" ]; then
      printf 'FAILED\n'
    else
      printf 'DIRECT\n'
    fi
  elif [ "$proxy_platform" = Darwin ]; then
    proxy_helper
    # Cache within the private bootstrap directory so command substitutions share the answer.
    # The file lives only for this bootstrap. Only the digest, never the signed URL, is in its name.
    pr_key=$(printf '%s' "$pr_url" | /usr/bin/shasum -a 256); pr_key=${pr_key%% *}
    pr_file="$proxy_dir/$pr_key"
    pr_now=$(date +%s)
    pr_then=$(stat -f %m "$pr_file" 2>/dev/null || printf 0)
    if [ $((pr_now - pr_then)) -ge 60 ] || [ ! -s "$pr_file" ]; then
      printf '%s' "$pr_url" >"$proxy_dir/target"
      pn_wait=8 proxy_native /usr/bin/osascript -l JavaScript "$proxy_dir/native.js" route "$proxy_dir/target" "$pr_file" >/dev/null 2>&1 || printf 'FAILED\n' >"$pr_file"
      rm -f "$proxy_dir/target"
    fi
    cat "$pr_file"
  elif [ "$proxy_platform" = Linux ]; then
    proxy_linux "$pr_url"
  else
    printf 'DIRECT\n'
  fi
}

proxy_record() {
  if [ -n "${proxy_note:-}" ]; then printf '%s\n' "$*" >"$proxy_note"; fi
}

proxy_transfer() { # url, one route, then original curl arguments
  pt_url=$1 pt_route=$2; shift 2
  case "$pt_route" in
    DIRECT|ENV) proxy_curl "$pt_url" "$@"; return ;;
    FAILED) proxy_record "resolution"; printf '000 0'; return 5 ;;
    MAC|MAC:*|WSL) ;;
    http://*|https://*|socks4://*|socks5h://*)
      proxy_record "proxy ${pt_route#*://}"
      pt_result=$(PC_FORMAT='%{http_code} %{time_appconnect} %{http_connect}' proxy_curl "$pt_url" "$@" --proxy "$pt_route" --noproxy '' --retry 0); pt_rc=$?
      if [ "${pt_result##* }" = 407 ] && [ "$proxy_platform" = Darwin ] &&
        [ "${pt_result%% *}" = 000 ] && [ "${pt_route#http://}" != "$pt_route" ]; then
        pt_route="MAC:$pt_route"
      else
        printf '%s' "${pt_result% *}"; return "$pt_rc"
      fi ;;
    *) printf '000 0'; return 5 ;;
  esac
  pt_method=GET pt_out= pt_head= pt_timeout=60 pt_fail=
  [ -z "${CURL_DATA:-}" ] || pt_method=POST
  while [ "$#" -gt 0 ]; do
    case "$1" in
      -I) pt_method=HEAD ;;
      -fsS) pt_fail=1 ;;
      -o) shift; pt_out=$1 ;;
      -D) shift; pt_head=$1 ;;
      -m) shift; pt_timeout=$1 ;;
    esac
    shift
  done
  [ -n "$pt_out" ] || pt_out=/dev/null
  [ -n "$pt_head" ] || pt_head=/dev/null
  printf '%s' "$pt_url" >"$proxy_dir/url"
  printf '%s' "${CURL_DATA:-}" >"$proxy_dir/upload"
  : >"$proxy_dir/download"
  if [ "$pt_route" = WSL ]; then
    proxy_wsl_helper || { printf '000 0'; return 28; }
    pt_windows_script=$(wslpath -w "$proxy_dir/proxy-wsl.ps1") &&
      pt_windows_out=$(wslpath -w "$proxy_dir/download") && pt_windows_head=$(wslpath -w "$proxy_dir/headers") ||
      { printf '000 0'; return 5; }
    printf '%s\n' "$pt_url" "${WSL_PAC_URL:-}" "${CURL_DATA:-}" "$pt_windows_out|$pt_windows_head|$pt_method $pt_timeout" |
      pn_wait=$((pt_timeout + 8)) \
        proxy_native powershell.exe -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "$pt_windows_script" \
        >"$proxy_dir/result" 2>/dev/null
    pt_rc=$?
    if [ -s "$proxy_dir/headers" ]; then cat "$proxy_dir/headers" >"$pt_head"; rm -f "$proxy_dir/headers"; fi
  else
    proxy_helper
    pn_wait=$((pt_timeout + 1)) proxy_native /usr/bin/osascript -l JavaScript "$proxy_dir/native.js" bootstrap \
      "$proxy_dir/url" "$proxy_dir/upload" "$proxy_dir/download" "$proxy_dir/result" "$pt_head" "$pt_method" \
      "$pt_timeout" "${pt_route#MAC}" >/dev/null 2>&1
    pt_rc=$?
  fi
  rm -f "$proxy_dir/url" "$proxy_dir/upload"
  if [ "$pt_rc" -ne 0 ] || [ ! -s "$proxy_dir/result" ]; then printf '000 0'; return 28; fi
  IFS=' ' read -r pt_status pt_rc pt_server <"$proxy_dir/result"
  pt_server=$(printf '%s' "$pt_server" | tr -d '\r')
  if [ "$pt_server" = DIRECT ]; then printf 'DIRECT'; return 0; fi
  rm -f "$proxy_dir/result"
  case "$pt_server" in
    refused*) printf '%s\n' 'CONNECT tunnel failed: proxy refused the request' >&2; pt_server=${pt_server#refused } ;;
  esac
  [ -z "$pt_server" ] || proxy_record "$pt_server"
  if [ "$pt_rc" -eq 0 ]; then cat "$proxy_dir/download" >"$pt_out" || pt_rc=23; fi
  if [ -n "$pt_fail" ] && [ "$pt_status" -ge 400 ]; then pt_rc=22; fi
  printf '%s 0' "$pt_status"
  return "$pt_rc"
}

proxy_curl() { # Preserve the original direct curl invocation.
  pc_url=$1; shift
  if [ -n "${CURL_DATA:-}" ]; then printf '%s' "$CURL_DATA" | "${CURL:-curl}" "$@" --data-binary @- -w "${PC_FORMAT:-%{http_code} %{time_appconnect}}" "$pc_url"
  else "${CURL:-curl}" "$@" -w "${PC_FORMAT:-%{http_code} %{time_appconnect}}" "$pc_url"; fi
}

routed_head() (
  rh_url=$1; shift
  if [ "$proxy_platform" != Darwin ] && [ "$proxy_platform" != Linux ] && [ -z "${WSL_PAC_URL:-}${WSL_INTEROP:-}" ]; then
    "${CURL:-curl}" "$@" "$rh_url"
    exit $?
  fi
  umask 077
  proxy_dir=$(mktemp -d) || exit 23
  trap 'rm -rf "$proxy_dir"' EXIT
  rh_routes=$(proxy_route "$rh_url")
  for rh_route in $rh_routes; do
    case "$rh_route" in
      DIRECT|ENV) "${CURL:-curl}" "$@" "$rh_url"; exit $? ;;
      *) rh_status=$(proxy_transfer "$rh_url" "$rh_route" "$@"); rh_rc=$? ;;
    esac
    if [ "$rh_status" = DIRECT ]; then "${CURL:-curl}" "$@" "$rh_url"; exit $?; fi
    case "$rh_rc" in 5|7) continue ;; *) exit "$rh_rc" ;; esac
  done
  exit "${rh_rc:-5}"
)

proxy_message() {
  pm_server=${3#proxy }
  case "$3:$1" in
    resolution:*) pm_tell="This computer's proxy configuration could not be loaded. Theodore could not connect to $2." ;;
    *:PROXY_AUTH) pm_tell="The proxy $pm_server did not accept this account for $2 (HTTP 407). Theodore could not complete the request." ;;
    *:WEB_FILTER) pm_tell="The proxy $pm_server refused the connection to $2 or returned a block page. Theodore stopped the request." ;;
    *:TLS_INTERCEPT) pm_tell="This computer could not verify the certificate for $2 through $pm_server. Theodore stopped the request." ;;
    *) pm_tell="Theodore could not connect to $2 through $pm_server." ;;
  esac
}
