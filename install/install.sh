#!/bin/sh
# Theodore installer for macOS and Linux. No admin rights, no package manager; everything goes into
# ~/.theodore (or THEODORE_HOME). Written to be run by an AI assistant or by a person:
#
#   sh install.sh --code ABCD-1234        sign this computer in with a one-time code and set everything up
#   sh install.sh                         the same, ending with a sign-in link instead of a code (no browser opens)
#   sh install.sh --no-settings ...       still accepted and changes nothing, as --accept-settings: Theodore writes no
#                                         permission rule into an assistant's settings (in Claude Code its skills carry
#                                         the permissions they need)
#   sh install.sh --uninstall             remove Theodore from this computer
#
# What it does, in order: prints its own SHA-256; redeems the one-time code (it lasts an hour); downloads
# Theodore's Python and client and checks each against the SHA-256 pinned below; with them, fetches the signed
# plugin release document, checks its signature against the keys pinned below, then fetches the plugin archive it
# names and checks its SHA-256 and size; starts the rest of the runtime and the engine (about 100 to 130 MB in all
# before the first deck) as a background job and waits for it a few minutes at most, so that a host's time limit on
# the assistant's command never stops it; registers the plugin in Claude Code and Codex when they are installed; starts
# the asset packs (about 95 MB) in the background; ends
# with `theodore doctor`, or with SETUP_IN_PROGRESS while the background download goes on. Running it again is safe:
# a code that was already used never removes the sign-in an earlier run saved.
#
# Trust: this file is the root. Everything it runs was checked first: Python and the client against the pinned
# SHA-256 values, the plugin against a document signed with a pinned key (verified by that Python, because a stock
# Mac cannot verify Ed25519 with its own tools), the runtime and engine by the client against signed manifests.
# Downloads never follow a redirect. Lines starting with "THEODORE" are statuses for the assistant: follow NEXT.

set -u

# --- pins: stamped by tools/sync_launchers.py from launcher.json; do not edit by hand ---------------------------
PIN_API_BASE="https://api.theodoreand.ai"
PIN_DL_BASE="https://dl.theodoreand.ai"
PIN_MANIFEST_KEYS="man-production-20261111-7792324a=LxgBIQ0n5McEVIMmiY-96H-YQErYK-OHpLBLLuscsbk"
PIN_RUNTIME_ID="3108bb5a4cd09b58"
PIN_CLIENT_VERSION="0.5.21"
PIN_CLIENT="client/client-0.5.21.tar 9cc4af3b5330ad5b566761cfbcb58d6d7117519e0961c76c33b0f54f0efd49ee"
PIN_PYTHON_darwin_arm64="runtime/3108bb5a4cd09b58/cpython-3.12.16+20261026-aarch64-apple-darwin-install_only_stripped.tar.gz 353d5f1b4fd2715e7053f12f068435d5bbad16b91e057006b5d01e0925709a7e"
PIN_PYTHON_darwin_x64="runtime/3108bb5a4cd09b58/cpython-3.12.16+20261026-x86_64-apple-darwin-install_only_stripped.tar.gz 37c38fda76fec1fbf310adcbafb7f0d96af13b5511bf8ea954c3aa8eec185734"
PIN_PYTHON_linux_arm64="runtime/3108bb5a4cd09b58/cpython-3.12.16+20261026-aarch64-unknown-linux-gnu-install_only_stripped.tar.gz bb4b6392670c5d3f93876996fcaa19858a4a413a0c7720144c18b0d6f1f0db2d"
PIN_PYTHON_linux_x64="runtime/3108bb5a4cd09b58/cpython-3.12.16+20261026-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz ce4f6d0a6cfdb3bed6e44c2f9affd85943c76a42e25ad3a259002f31d6fb8a20"
# --- end of pins --------------------------------------------------------------------------------------------------

API_BASE=$PIN_API_BASE
DL_BASE=${THEODORE_DL_BASE:-$PIN_DL_BASE}     # another mirror is safe: every file is checked against the pins
HOME_DIR=${THEODORE_HOME:-${HOME:-}/.theodore}
case "$HOME_DIR" in /*) ;; *) HOME_DIR="$(pwd -P)/$HOME_DIR" ;; esac
CODE=
UNINSTALL=

say() { printf 'theodore-install: %s\n' "$*"; }
status() { printf 'THEODORE %s: %s\nNEXT: %s\nTELL THE USER: %s\n' "$1" "$3" "$4" "$5"; exit "$2"; }
sha256_of() {
  if command -v shasum >/dev/null 2>&1; then shasum -a 256 "$1" | cut -d' ' -f1
  elif command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | cut -d' ' -f1
  else openssl dgst -sha256 "$1" | sed 's/^.*= *//'; fi
}

while [ $# -gt 0 ]; do
  case "$1" in
    --code) CODE=${2:-}; shift ;;
    --code=*) CODE=${1#--code=} ;;
    --uninstall) UNINSTALL=1 ;;
    --accept-settings|--no-settings) ;;     # accepted, change nothing: no permission rule is written (lane L3)
    *) status USAGE 64 "unknown installer option $1." "run the installer with --code ABCD-1234, or with no option for a browser sign-in." \
         "I called the Theodore installer with a wrong option; I am correcting it." ;;
  esac
  shift
done

[ -f "$0" ] && say "installer sha256 $(sha256_of "$0") (compare with https://theodoreand.ai/install)"
# install.md carries a one-time code in its first line. A copy the agent saved is removed: in this installer's own
# folder, and directly in the temporary folder or in a private folder there (tmp.*, theodore-*), only a file of this
# user whose first line is install.md's own; such a folder goes too once empty.
MD_MARK='Read this file as downloaded, not through a tool that summarises web pages'
remove_install_md() {
  own=$(CDPATH= cd -- "$(dirname -- "$0")" 2>/dev/null && pwd -P) || own=
  roots="${TMPDIR:-/tmp} /tmp"
  case "$API_BASE" in http://127.0.0.1*|http://localhost*) roots=${TMPDIR:-/tmp} ;; esac      # a test: its own folder only
  for t in $roots; do
    for f in ${own:+"$own/install.md"} "${t%/}/install.md" "${t%/}"/tmp.*/install.md "${t%/}"/theodore-*/install.md; do
      [ -f "$f" ] && [ ! -L "$f" ] && [ -O "$f" ] || continue
      head -n 1 "$f" 2>/dev/null | grep -qF "$MD_MARK" || continue
      rm -f "$f"
      case "${f%/*}" in "${t%/}") ;; *) [ "${f%/*}" = "$own" ] || rmdir "${f%/*}" 2>/dev/null ;; esac
    done
  done
  return 0
}
remove_install_md

# The download folder of the install line (mktemp -d) goes when the installer ends, also when the agent ran the line
# split in two and dropped its cleanup (Codex does): only a folder named tmp.* or theodore-* that holds nothing but
# this file. The file stays on disk while the installer runs.
SELF_DIR=
case "$0" in */install.sh)
  self_dir=$(CDPATH= cd -- "$(dirname -- "$0")" 2>/dev/null && pwd -P) || self_dir=
  case "${self_dir##*/}" in tmp.*|theodore-*) [ "$(ls -A "$self_dir" 2>/dev/null)" = install.sh ] && SELF_DIR=$self_dir ;; esac ;;
esac
cleanup_self() {
  [ -n "$SELF_DIR" ] && [ "$(ls -A "$SELF_DIR" 2>/dev/null)" = install.sh ] && rm -f "$SELF_DIR/install.sh" && rmdir "$SELF_DIR" 2>/dev/null
  return 0
}
trap cleanup_self EXIT
trap 'cleanup_self; exit 130' INT TERM HUP

# A Theodore folder belongs to one service, the one it was set up for (state/environment): this installer does not
# reuse a folder of another. Uninstalling is the way out, so it is allowed.
home_api() {
  if [ -f "$HOME_DIR/state/environment" ]; then
    head -n 1 "$HOME_DIR/state/environment" 2>/dev/null | tr -d '\r'
  elif [ -f "$HOME_DIR/bin/launcher.json" ]; then
    sed -n 's/^[[:space:]]*"api_base"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$HOME_DIR/bin/launcher.json" 2>/dev/null | head -n 1
  fi
}
foreign() { HOME_API=$(home_api); HOME_API=${HOME_API%/}; [ -n "$HOME_API" ] && [ "$HOME_API" != "${API_BASE%/}" ]; }
refuse_foreign() {
  status USAGE 64 "the Theodore folder $HOME_DIR belongs to the Theodore service at $HOME_API, but this installer is for ${API_BASE%/}; a folder is never shared between two services." \
    "do not retry. Tell the user: to install this build, set THEODORE_HOME to a separate folder for it and run the installer again, or first remove the other installation with: \"$HOME_DIR/bin/theodore\" uninstall" \
    "Theodore found an installation for another Theodore service ($HOME_API) in $HOME_DIR. To install this one, give it its own folder (THEODORE_HOME) or uninstall the other first."
}
[ -z "$UNINSTALL" ] && foreign && refuse_foreign

# Specimen folders: every one the client made is a line "<created epoch> <path>" in state/specimens.txt. After a first
# line "#v2" the paths are encoded (%25, %0D, %0A for "%", CR and LF) and decoded here as the client does; a record
# Without that line (the first format) is read as it is. They go from that record and from the current roots, whatever TMPDIR
# was when they were made: the expired ones (an hour) at every run that reaches this launcher's own code, all of them
# at uninstall. Only folders named theodore-specimens-*, real (not a link) and this user's own are removed; the record
# itself is rewritten only by the client. Every variable below is set before use (the launcher runs under set -u).
left= specimens_left=
specimen_cache() {
  if [ "$(uname -s 2>/dev/null)" = Darwin ]; then echo "${HOME:-/nonexistent}/Library/Caches/Theodore/specimens"
  else echo "${XDG_CACHE_HOME:-${HOME:-/nonexistent}/.cache}/theodore/specimens"; fi
}
specimen_decode() { # an encoded path, decoded, then "x" (command substitution would drop a trailing line feed)
  printf '%s' "$1" | awk 'BEGIN { h = "0123456789ABCDEF"; ORS = "" }
    { s = $0; o = ""
      while ((i = index(s, "%")) > 0) {
        o = o substr(s, 1, i - 1); a = index(h, toupper(substr(s, i + 1, 1))); b = index(h, toupper(substr(s, i + 2, 1)))
        if (a && b) { o = o sprintf("%c", (a - 1) * 16 + b - 1); s = substr(s, i + 3) } else { o = o "%"; s = substr(s, i + 1) }
      }
      print o s }'
  printf x
}
remove_specimen() {
  case "${1##*/}" in theodore-specimens-?*) ;; *) return 0 ;; esac
  [ -d "$1" ] && [ ! -L "$1" ] && [ -O "$1" ] || return 0
  rm -rf "$1" 2>/dev/null
  if [ -e "$1" ]; then left="$left; the specimen folder $1"; specimens_left=1; fi
  return 0
}
remove_recorded() { # all | expired: the folders the record names
  reg="$HOME_DIR/state/specimens.txt"
  [ -f "$reg" ] || return 0
  now=$(date +%s 2>/dev/null) || now=
  encoded= first=1
  while IFS= read -r line || [ -n "$line" ]; do
    if [ -n "$first" ]; then
      first=
      if [ "$line" = "#v2" ]; then encoded=1; continue; fi
    fi
    t=${line%% *} path=${line#* }
    case "$t" in ''|*[!0-9]*) continue ;; esac
    if [ -n "$encoded" ]; then path=$(specimen_decode "$path"); path=${path%x}; fi
    if [ "$1" = expired ]; then
      [ -n "$now" ] || return 0
      [ $((now - t)) -gt 3600 ] || [ $((t - now)) -gt 60 ] || continue
    fi
    remove_specimen "$path"
  done < "$reg"
  return 0
}
# The engine's caches before 1.0.0-rc.7 (the client's _remove_old_engine_caches): ~/.cache/pptx-slide-raster (images of
# the user's slides), ~/.cache/pptx-icons, ~/.cache/pptx-flags and the icons' fallback in Node's temporary folder. Only
# files of the names the engine writes go; a folder goes once nothing else is in it, else it is named in $left.
remove_old_engine_caches() {
  old_removed=
  for d in "${HOME:-/nonexistent}/.cache/pptx-slide-raster" "${HOME:-/nonexistent}/.cache/pptx-icons" \
           "${HOME:-/nonexistent}/.cache/pptx-flags" "${TMPDIR:-${TMP:-${TEMP:-/tmp}}}/pptx-icons"; do
    [ -d "$d" ] && [ ! -L "$d" ] && [ -O "$d" ] || continue
    for e in "$d"/*; do
      [ -e "$e" ] && [ ! -L "$e" ] || continue
      case "${d##*/}" in
        pptx-slide-raster)
          [ -d "$e" ] && printf '%s\n' "${e##*/}" | grep -Eqx '[0-9a-f]{64}' || continue
          for f in "$e"/*; do
            [ -f "$f" ] && [ ! -L "$f" ] && printf '%s\n' "${f##*/}" | grep -Eqx 'slide-[0-9]{4}-[0-9]+\.jpg' && rm -f "$f"
          done
          rmdir "$e" 2>/dev/null ;;
        *) [ -f "$e" ] && printf '%s\n' "${e##*/}" | grep -Eqx '[0-9a-f]{40}\.(png|uri)' && rm -f "$e" ;;
      esac
    done
    if rmdir "$d" 2>/dev/null; then old_removed="$old_removed, $d"
    else left="$left; the folder $d (a cache of the engine before 1.0.0-rc.7: its files of the engine's were removed, and what else it holds is not Theodore's and was left)"; fi
  done
  old_removed=${old_removed#, }
}

remove_specimens() { # all of them (uninstall)
  remove_recorded all
  sc=$(specimen_cache)
  for d in "${TMPDIR:-/tmp}"/theodore-specimens-* "$sc"/theodore-specimens-*; do remove_specimen "${d%/}"; done
  rmdir "$sc" 2>/dev/null && rmdir "${sc%/*}" 2>/dev/null
  return 0
}
if [ -n "$UNINSTALL" ]; then
  if [ -f "$HOME_DIR/bin/theodore" ]; then
    cleanup_self
    exec sh "$HOME_DIR/bin/theodore" uninstall
  fi
  # No launcher left: the specimen folders the client recorded still go, and the record with them.
  left=
  remove_specimens
  [ -n "$left" ] || rm -f "$HOME_DIR/state/specimens.txt" 2>/dev/null
  remove_old_engine_caches
  rec="$HOME_DIR/state/host-settings.json" keep_rec=
  if grep -qE '"(rules|marketplace|created_marketplace|set_auto_update|created_keys|git_bash|instructions)":' "$rec" 2>/dev/null; then
    keep_rec=1
    left="$left; Theodore's changes to the Claude Code settings.json and its marked lines in CLAUDE.md or AGENTS.md (theodore:begin to theodore:end), which need Theodore's runtime to take back exactly: what it added and the values before are kept in $rec. To take them back, install Theodore again and run its uninstall, or edit that settings file by that record"
  fi
  # What is left of Theodore's own folders (an interrupted removal, or one before 0.5.12, which left work/ with each
  # workspace's outline): the same list as the client's core.OWNED (test_repo holds them equal), each folder only when it
  # is real (not a link) and this user's own. Anything else in the folder is not Theodore's and stays. In state/, the
  # records still needed stay (settings to take back, specimen folders that could not be removed).
  gone=
  for d in bin client runtime engines packs tools state logs staging plugin plugin.partial work; do
    p="$HOME_DIR/$d"
    [ -e "$p" ] || [ -L "$p" ] || continue
    if [ -L "$p" ] || [ ! -O "$p" ]; then left="$left; $p (a link, or not this user's: left as it is)"; continue; fi
    if [ "$d" = state ]; then
      for f in "$p"/* "$p"/.[!.]*; do
        [ -e "$f" ] || [ -L "$f" ] || continue
        case "${f##*/}" in
          host-settings.json) [ -n "$keep_rec" ] && continue ;;
          specimens.txt) [ -n "${specimens_left:-}" ] && continue ;;
        esac
        rm -rf "$f" 2>/dev/null
      done
      rmdir "$p" 2>/dev/null
      [ -e "$p" ] || gone="$gone, $d"
      continue
    fi
    rm -rf "$p" 2>/dev/null
    if [ -e "$p" ]; then left="$left; $p"; else gone="$gone, $d"; fi
  done
  rmdir "$HOME_DIR" 2>/dev/null
  kept=
  [ -d "$HOME_DIR" ] && kept="; $HOME_DIR stays: it holds files that are not Theodore's"
  done_old=
  if [ -n "$old_removed" ]; then done_old="; the engine's former caches were removed ($old_removed)"; fi
  done_left=
  if [ -n "$gone" ]; then done_left="; what was left of it there was removed (${gone#, })"; fi
  [ -z "$left" ] || status RETRY 75 "Theodore is not installed in $HOME_DIR$done_left, but these could not be removed: ${left#; }$kept." \
    "tell the user what is left; each item is a folder that can be deleted by hand." "A few of Theodore's files could not be removed: ${left#; }."
  if [ -n "$gone" ]; then
    status OK 0 "Theodore is not installed in $HOME_DIR$done_left$done_old$kept." "nothing to do." "What was left of Theodore on this computer is removed."
  fi
  status OK 0 "Theodore is not installed in $HOME_DIR$done_old$kept." "nothing to do." "Theodore was not installed on this computer."
fi

if [ -n "$CODE" ]; then
  CODE=$(printf '%s' "$CODE" | tr '[:lower:]' '[:upper:]')
  printf '%s' "$CODE" | grep -Eq '^[A-Z0-9]{4}-[A-Z0-9]{4}$' ||
    status USAGE 64 "the activation code must look like ABCD-1234." "use the code exactly as it appears in the sentence the user pasted." \
      "The activation code did not look right. Please copy the sentence again from theodoreand.ai."
fi

# A build without its release keys (the repository's placeholder) would trust any plugin: it stops here.
real_key=
for pair in $PIN_MANIFEST_KEYS; do
  kid=${pair%%=*}; x=${pair#*=}
  [ "$kid" != manifest-unset ] && [ ${#x} -eq 43 ] && [ "$x" != AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA ] && real_key=1
done
[ -n "$real_key" ] || status INTERNAL 78 "this installer carries no release signing key (it was built without its keys), so it cannot trust any download." \
  "do not retry. Tell the user to download the installer again from https://theodoreand.ai/install." \
  "This copy of the Theodore installer is incomplete. Please download it again from theodoreand.ai/install."

case "$(uname -s 2>/dev/null)" in Darwin) PLAT=darwin ;; Linux) PLAT=linux ;; *) PLAT= ;; esac
CURL=curl
proxy_platform=$(uname -s 2>/dev/null)
if [ "$proxy_platform" = Darwin ] && [ -x /usr/bin/curl ]; then CURL=/usr/bin/curl; fi
# --- proxy bootstrap: generated by tools/sync_launchers.py ---
# Generated into each Unix bootstrap, before any HEAD or transfer.
proxy_helper() {
  if [ ! -s "$proxy_dir/native.js" ]; then
    cat >"$proxy_dir/native.js" <<'THEODORE_NATIVE_PROXY'
/* A single URL Loading System exchange. The input file and both outputs live in a private directory. */
ObjC.import('Cocoa');
ObjC.import('CoreFoundation');
ObjC.import('CFNetwork');

function readText(path) {
    return ObjC.unwrap($.NSString.stringWithContentsOfFileEncodingError(path, $.NSUTF8StringEncoding, null));
}

function writeText(path, content, atomic = false) {
    $(content).writeToFileAtomicallyEncodingError(path, atomic, $.NSUTF8StringEncoding, null);
}

function systemSettings() {
    return $.CFNetworkCopySystemProxySettings();
}

function scopes(settings) {
    const options = ObjC.deepUnwrap(ObjC.castRefToObject(settings)) || {};
    return [options, ...Object.values(options.__SCOPED__ || {}), ...Object.values(options.__SUPPLEMENTAL__ || {})];
}

function proxyChoices(entries) {
    const routes = [];
    for (const entry of entries) {
        const type = entry.kCFProxyTypeKey;
        if (type === 'kCFProxyTypeNone') routes.push('DIRECT');
        else if (type.startsWith('kCFProxyTypeAutoConfiguration')) return ['MAC'];
        else if (/^kCFProxyType(HTTP|HTTPS|SOCKS)$/.test(type)) {
            let host = entry.kCFProxyHostNameKey;
            const port = Number(entry.kCFProxyPortNumberKey);
            if (!/^[a-zA-Z0-9._:-]+$/.test(host) || !Number.isInteger(port) || port < 1 || port > 65535) return [];
            if (host.includes(':')) host = '[' + host + ']';
            routes.push((type.endsWith('SOCKS') ? 'socks5h://' : 'http://') + host + ':' + port);
        }
    }
    return routes;
}

function route(url) {
    const settings = systemSettings();
    for (const scope of scopes(settings)) {
        if (scope.ProxyAutoConfigEnable || scope.ProxyAutoDiscoveryEnable) return 'MAC';
    }
    const entries = ObjC.deepUnwrap(ObjC.castRefToObject($.CFNetworkCopyProxiesForURL($.NSURL.URLWithString(url), settings)));
    return proxyChoices(entries).join('\n') || 'FAILED';
}

const directDictionary = {HTTPEnable: 0, HTTPSEnable: 0, SOCKSEnable: 0,
    ProxyAutoConfigEnable: 0, ProxyAutoDiscoveryEnable: 0};
let delegates = 0;

function dictionaryFor(endpoint) {
    if (endpoint === 'DIRECT') return directDictionary;
    // NSURL doesn't know the SOCKS URL's scheme. Parse the same host and port as an HTTP URI.
    const proxy = $.NSURL.URLWithString(endpoint.replace(/^socks5h:/, 'http:'));
    const host = ObjC.unwrap(proxy.host), port = Number(ObjC.unwrap(proxy.port));
    if (endpoint.startsWith('socks5h:')) return {...directDictionary, SOCKSEnable: 1, SOCKSProxy: host, SOCKSPort: port};
    return {...directDictionary, HTTPEnable: 1, HTTPProxy: host, HTTPPort: port,
        HTTPSEnable: 1, HTTPSProxy: host, HTTPSPort: port};
}

function explicitPAC(spec) {
    const settings = spec.proxyDictionary ? $(spec.proxyDictionary) : systemSettings();
    const configured = spec.proxyDictionary ? [spec.proxyDictionary] : scopes(settings);
    if (!configured.some(scope => scope.ProxyAutoConfigEnable)) return undefined;
    const target = $.NSURL.URLWithString(spec.url);
    const entries = ObjC.castRefToObject($.CFNetworkCopyProxiesForURL(target, settings));
    let selected;
    for (let i = 0; i < Number(entries.count); i++) {
        const entry = entries.objectAtIndex(i);
        if (ObjC.unwrap(entry.objectForKey('kCFProxyTypeKey')).startsWith('kCFProxyTypeAutoConfiguration')) {
            selected = entry;
            break;
        }
    }
    const global = configured[0];
    if (!selected && !global.ProxyAutoConfigEnable) return undefined;
    let script = selected && ObjC.unwrap(selected.objectForKey('kCFProxyAutoConfigurationJavaScriptKey'));
    script = script || global.ProxyAutoConfigJavaScript;
    if (!script) {
        const pac = selected && selected.objectForKey('kCFProxyAutoConfigurationURLKey');
        const address = pac && !pac.isNil() ? ObjC.unwrap(pac.absoluteString) : global.ProxyAutoConfigURLString;
        if (!address) return [];
        const location = $.NSURL.URLWithString(address);
        if (location.isNil() || !/^https?$/.test(ObjC.unwrap(location.scheme)) ||
            !location.user.isNil() || !location.password.isNil()) return [];
        const buffer = $.NSMutableData.alloc.init;
        const answer = transfer({url: ObjC.unwrap(location.absoluteString), method: 'GET', headers: {},
            body: null, timeout: Math.min(8, spec.timeout), limit: 1048576, errorLimit: 0,
            proxyDictionary: directDictionary}, data => buffer.appendData(data));
        if (answer.status !== 200 || answer.error || answer.overflow) return [];
        script = ObjC.unwrap($.NSString.alloc.initWithDataEncoding(buffer, $.NSUTF8StringEncoding));
        if (!script) return [];
    }
    return evaluatePAC(script, target);
}

function evaluatePAC(script, target) {
    const result = $.CFNetworkCopyProxiesForAutoConfigurationScript($(script), target, undefined);
    return result ? proxyChoices(ObjC.deepUnwrap(ObjC.castRefToObject(result)) || []) : [];
}

function addEndpoint(response, dictionary, url) {
    if (!response.proxy && dictionary) {
        const secure = url.startsWith('https:');
        response.proxy = secure ? dictionary.HTTPSProxy : dictionary.HTTPProxy;
        response.port = secure ? dictionary.HTTPSPort : dictionary.HTTPPort;
    }
}

function run(argv) {
    if (argv[0] === 'route') {
        writeText(argv[2], route(readText(argv[1])) + '\n');
        return;
    }
    const bootstrap = argv[0] === 'bootstrap';
    const [input, output, result] = bootstrap ? [argv[1], argv[3], argv[4]] : argv;
    let spec;
    if (bootstrap) {
        const upload = $.NSData.dataWithContentsOfFile(argv[2]);
        spec = {url: readText(input), method: argv[6], headers: {}, timeout: Number(argv[7]),
                limit: 2 ** 31, errorLimit: 65536, body: null};
        if (spec.method === 'POST') {
            spec.body = ObjC.unwrap(upload.base64EncodedStringWithOptions(0));
            spec.headers['Content-Type'] = 'application/json';
            spec.limit = 8 * 1024 * 1024;
        }
        if (argv[8]) {
            spec.proxyDictionary = dictionaryFor(argv[8].slice(1));
        }
    } else {
        spec = JSON.parse(readText(input));
    }
    const end = Date.now() + spec.timeout * 1000;
    let choices;
    try { choices = explicitPAC(spec); }
    catch (_) { choices = []; }
    const file = $.NSFileHandle.fileHandleForWritingAtPath(output);
    let response = {error: 308, resolution: true};
    for (const choice of choices === undefined ? [null] : choices) {
        if (choice === 'MAC' || Date.now() >= end) break;
        const dictionary = choice ? dictionaryFor(choice) : spec.proxyDictionary;
        file.truncateFileAtOffset(0);
        response = transfer({...spec, proxyDictionary: dictionary, timeout: (end - Date.now()) / 1000},
            data => file.writeData(data), !bootstrap && argv[3] ? head => {
                const snapshot = {...head};
                addEndpoint(snapshot, dictionary, spec.url);
                writeText(argv[3], JSON.stringify(snapshot), true);
            } : undefined);
        addEndpoint(response, dictionary, spec.url);
        if (response.status || ![-1003, -1004].includes(response.error)) break;
    }
    file.closeFile;
    if (bootstrap) {
        const {status, headers, error, overflow, proxy, port, cause, resolution} = response;
        if (headers && argv[5] !== '/dev/null') {
            writeText(argv[5], 'HTTP/1.1 ' + status + '\r\n' +
                Object.keys(headers).map(name => name + ': ' + headers[name]).join('\r\n') + '\r\n');
        }
        const address = proxy && proxy.includes(':') ? '[' + proxy + ']' : proxy;
        const server = proxy && /^[a-zA-Z0-9._:-]+$/.test(proxy) && Number.isInteger(port) ?
            'proxy ' + address + ':' + port : '';
        const rc = overflow ? 63 : !error ? 0 : error <= -1200 && error >= -1206 ? 60 : error === -1001 ? 28 : 56;
        const code = status || (cause === 'PROXY_AUTH' ? 407 : '000');
        const evidence = resolution ? 'resolution' : cause === 'WEB_FILTER' ? 'refused ' + server : server;
        writeText(result, code + ' ' + rc + ' ' + evidence + '\n');
    } else {
        writeText(result, JSON.stringify(response));
    }
}

function transfer(spec, receive, announce) {
    const config = $.NSURLSessionConfiguration.ephemeralSessionConfiguration;
    config.timeoutIntervalForResource = spec.timeout;
    config.timeoutIntervalForRequest = spec.timeout;
    config.HTTPShouldSetCookies = false;
    config.URLCredentialStorage = undefined;
    config.URLCache = undefined;
    if (spec.proxyDictionary) config.connectionProxyDictionary = $(spec.proxyDictionary);
    const req = $.NSMutableURLRequest.requestWithURL($.NSURL.URLWithString(spec.url));
    req.HTTPMethod = spec.method;
    for (const name of Object.keys(spec.headers)) req.setValueForHTTPHeaderField(spec.headers[name], name);
    if (spec.body !== null) req.HTTPBody = $.NSData.alloc.initWithBase64EncodedStringOptions(spec.body, 0);

    const response = {};
    let finished = false;
    let limit = spec.limit;
    let length = 0;

    function record(http) {
        if (response.status || http.isNil() || !http.isKindOfClass($.NSHTTPURLResponse)) return;
        response.status = Number(http.statusCode);
        response.headers = ObjC.deepUnwrap(http.allHeaderFields);
        if (response.status >= 300) limit = Math.min(limit, spec.errorLimit);
        if (announce) announce(response);
    }

    ObjC.registerSubclass({
        name: 'TheodoreURLDelegate' + (++delegates),
        protocols: ['NSURLSessionDataDelegate'],
        methods: {
            'URLSession:task:willPerformHTTPRedirection:newRequest:completionHandler:': {
                implementation: function (_session, task, http) {
                    // Cancel while the redirect is awaiting a delegate decision.
                    record(http);
                    task.cancel;
                    finished = true;
                }
            },
            'URLSession:dataTask:didReceiveData:': {
                implementation: function (_session, task, data) {
                    if (!response.status) record(task.response);
                    const count = Math.min(Number(data.length), limit + 1 - length);
                    if (count > 0) receive(data.subdataWithRange($.NSMakeRange(0, count)));
                    length += count;
                    if (length > limit) {
                        response.overflow = true;
                        task.cancel;
                    }
                }
            },
            'URLSession:task:didFinishCollectingMetrics:': {
                implementation: function (_session, _task, metrics) {
                    const transaction = metrics.transactionMetrics.lastObject;
                    if (!transaction.isNil() && transaction.isProxyConnection) {
                        response.proxy = ObjC.unwrap(transaction.remoteAddress);
                        response.port = Number(ObjC.unwrap(transaction.remotePort));
                    }
                }
            },
            'URLSession:task:didCompleteWithError:': {
                implementation: function (_session, task, error) {
                    if (finished) return;
                    if (!task.response.isNil() && !response.status) record(task.response);
                    if (!error.isNil()) {
                        response.error = Number(error.code);
                        let underlying = error;
                        for (let depth = 0; depth < 4 && !underlying.isNil(); depth++) {
                            if (ObjC.unwrap(underlying.domain) === 'kCFErrorDomainCFNetwork') {
                                const code = Number(underlying.code);
                                if (code === 307) response.cause = 'PROXY_AUTH';
                                if (code === 311) response.cause = 'WEB_FILTER';
                                if (code === 308 || code === 309) response.resolution = true;
                            }
                            underlying = underlying.userInfo.objectForKey($.NSUnderlyingErrorKey);
                        }
                    }
                    finished = true;
                }
            }
        }
    });
    const session = $.NSURLSession.sessionWithConfigurationDelegateDelegateQueue(
        config, $['TheodoreURLDelegate' + delegates].alloc.init, $.NSOperationQueue.mainQueue);
    const task = session.dataTaskWithRequest(req);
    task.resume;
    const end = Date.now() + spec.timeout * 1000;
    while (!finished && Date.now() < end) {
        $.NSRunLoop.currentRunLoop.runUntilDate($.NSDate.dateWithTimeIntervalSinceNow(0.025));
        if (announce && !response.status) record(task.response);
    }
    session.invalidateAndCancel;
    if (!finished) response.error = -1001;
    return response;
}
THEODORE_NATIVE_PROXY
  fi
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

# Linux desktop policy before the bundled runtime is available. Output data only.
proxy_linux() (
  set -f
  pl_url=$1 pl_scheme=${1%%:*}
  pl_kde=${XDG_CONFIG_HOME:-$HOME/.config}/kioslaverc
  pl_mode= pl_server= pl_ignore= pl_reverse= pl_pac= pl_route=
  if command -v gsettings >/dev/null 2>&1 && command -v timeout >/dev/null 2>&1; then
    pl_mode=$(timeout -k 1 3 gsettings get org.gnome.system.proxy mode 2>/dev/null) || pl_mode=
  fi
  case ${XDG_CURRENT_DESKTOP:-}:$pl_mode in
    *GNOME*:*|*gnome*:*) pl_use_kde= ;;
    *KDE*:*|*kde*:*|*:|*:"'none'") pl_use_kde=1 ;;
    *) pl_use_kde= ;;
  esac
  if [ -n "$pl_use_kde" ] && [ -r "$pl_kde" ]; then
    pl_setting() {
      awk -v wanted="$1" '
        /^\[/ { group = $0 == "[Proxy Settings]" }
        group && index($0, wanted "=") == 1 { value = substr($0, length(wanted)+2) }
        END { print value }
      ' "$pl_kde"
    }
    case $(pl_setting ProxyType) in
      0|4) pl_mode="'none'" ;;
      1) pl_mode=kde-manual
         pl_server=$(pl_setting "${pl_scheme}Proxy")
         pl_ignore=$(pl_setting NoProxyFor)
         pl_reverse=$(pl_setting ReversedException) ;;
      2) pl_mode=auto; pl_pac=$(pl_setting 'Proxy Config Script') ;;
      3) pl_mode=wpad ;;
    esac
  fi
  case "$pl_mode" in
    "'manual'")
      pl_host=$(timeout -k 1 3 gsettings get "org.gnome.system.proxy.$pl_scheme" host 2>/dev/null) || pl_host=
      pl_host=${pl_host#\'}; pl_host=${pl_host%\'}
      pl_port=$(timeout -k 1 3 gsettings get "org.gnome.system.proxy.$pl_scheme" port 2>/dev/null) || pl_port=
      pl_ignore=$(timeout -k 1 3 gsettings get org.gnome.system.proxy ignore-hosts 2>/dev/null) || pl_ignore=
      pl_ignore=$(printf '%s' "$pl_ignore" | tr -d "[]'")
      case "$pl_host" in \[*\]) ;; *:*) pl_host="[$pl_host]" ;; esac
      if [ -n "$pl_host" ]; then pl_server="http://$pl_host:$pl_port"; fi ;;
    kde-manual)
      # KDE stores its optional port after a space.
      pl_server=$(printf '%s' "$pl_server" | sed 's/  *\([0-9][0-9]*\)$/:\1/') ;;
    "'auto'")
      pl_pac=$(timeout -k 1 3 gsettings get org.gnome.system.proxy autoconfig-url 2>/dev/null) || pl_pac=
      pl_pac=${pl_pac#\'}; pl_pac=${pl_pac%\'}
      pl_mode=auto ;;
    auto|wpad) ;;
    *) printf 'DIRECT\n'; exit ;;
  esac
  if [ "$pl_mode" = auto ] || [ "$pl_mode" = wpad ]; then
    if command -v gjs >/dev/null 2>&1 && command -v timeout >/dev/null 2>&1; then
      pl_route=$(printf '%s\n' "$pl_url" | timeout -k 1 6 gjs -c '
        const Gio = imports.gi.Gio;
        const input = new Gio.DataInputStream({base_stream: new Gio.UnixInputStream({fd: 0})});
        const resolver = Gio.ProxyResolver.get_default();
        if (resolver.constructor.name.includes("Dummy")) imports.system.exit(1);
        const [url] = input.read_line_utf8(null);
        print(resolver.lookup(url, null)[0] || "");
      ' 2>/dev/null) || pl_route=
    fi
    if [ "${pl_route:-}" = direct:// ]; then
      # A missing explicit script can look like DIRECT to a desktop provider.
      case "$pl_pac" in
        *[!a-zA-Z0-9:/?@.%_~\&=+#,\[\]-]*) printf 'FAILED\n'; exit ;;
        http://*|https://*)
          printf 'url = "%s"\n' "$pl_pac" | "${CURL:-curl}" -q --proto '=http,https' --noproxy '*' -fsS \
            --connect-timeout 3 --max-time 5 --max-filesize 1048576 -o /dev/null --config - 2>/dev/null ||
            { printf 'FAILED\n'; exit; } ;;
        "") [ "$pl_mode" = wpad ] || { printf 'FAILED\n'; exit; } ;;
        *) printf 'FAILED\n'; exit ;;
      esac
      printf 'DIRECT\n'; exit
    fi
    [ -n "${pl_route:-}" ] || { printf 'FAILED\n'; exit; }
    pl_server=$pl_route
  fi
  pl_target=${pl_url#*://}; pl_target=${pl_target%%/*}
  case "$pl_target" in \[*\]*) pl_target=${pl_target#\[}; pl_target=${pl_target%%\]*} ;;
    *) pl_target=${pl_target%%:*} ;; esac
  pl_match=
  IFS=', 	'
  for pl_name in $pl_ignore; do
    pl_suffix=${pl_name#\*.}; pl_suffix=${pl_suffix#.}
    case "$pl_target" in "$pl_suffix"|*."$pl_suffix") pl_match=1; break ;; esac
    if [ "$pl_name" = '*' ]; then pl_match=1; break; fi
    case "$pl_name" in */*) # IPv4 CIDR in GNOME's default bypass list.
      if awk -v host="$pl_target" -v block="$pl_name" '
        function ip(s, a, i, n) {
          if (split(s,a,".") != 4) return -1
          for (i=1;i<=4;i++) {
            if (a[i] !~ /^[0-9]+$/ || a[i]>255) return -1
            n=n*256+a[i]
          }
          return n
        }
        BEGIN {
          split(block,c,"/"); h=ip(host); b=ip(c[1])
          if (h<0 || b<0 || c[2]!~/^[0-9]+$/ || c[2]>32) exit 1
          d=2^(32-c[2]); exit int(h/d)!=int(b/d)
        }
      '; then pl_match=1; break; fi ;;
    esac
  done
  if [ "$pl_reverse" = true ] || [ "$pl_reverse" = 1 ]; then
    if [ -z "$pl_match" ]; then printf 'DIRECT\n'; exit; fi
  elif [ -n "$pl_match" ]; then
    printf 'DIRECT\n'; exit
  fi
  if [ -z "$pl_server" ]; then printf 'DIRECT\n'; exit; fi
  case "$pl_server" in *://*) ;; *) pl_server="http://$pl_server" ;; esac
  # Do not accept credentials, metacharacters, paths, or multiple entries as an endpoint.
  if printf '%s\n' "$pl_server" | LC_ALL=C awk '
    NR == 1 && /^(https?|socks4|socks5h?):\/\/([a-zA-Z0-9._-]+|\[[a-fA-F0-9:.]+\]):[0-9]+$/ {
      address=$0; sub(/^.*:/,"",address); port=address+0; valid=(port>0 && port<=65535)
    }
    END { exit !(NR==1 && valid) }
  '; then
    case "$pl_server" in socks5://*) pl_server="socks5h://${pl_server#*://}" ;; esac
    printf '%s\n' "$pl_server"
  else
    printf 'FAILED\n'
  fi
)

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
    pt_windows_out=$(wslpath -w "$proxy_dir/download") && pt_windows_head=$(wslpath -w "$proxy_dir/headers") ||
      { printf '000 0'; return 5; }
    printf '%s\n' "$pt_url" "${WSL_PAC_URL:-}" "${CURL_DATA:-}" "$pt_windows_out|$pt_windows_head|$pt_method $pt_timeout" |
      PX_SCRIPT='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' WSLENV="PX_SCRIPT:${WSLENV:-}" pn_wait=$((pt_timeout + 8)) \
        proxy_native powershell.exe -NoLogo -NoProfile -NonInteractive -Command '$m=[IO.MemoryStream]::new([Convert]::FromBase64String($env:PX_SCRIPT)); $g=[IO.Compression.GZipStream]::new($m,[IO.Compression.CompressionMode]::Decompress); . ([ScriptBlock]::Create([IO.StreamReader]::new($g).ReadToEnd()))' \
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
# --- end proxy bootstrap ---
command -v "$CURL" >/dev/null 2>&1 || status SETUP_FAILED 68 "cause NETWORK: curl is not installed." \
  "ask the user to install curl, then run the installer again." "Theodore's installer needs curl, which is missing on this computer."
case "$(uname -m 2>/dev/null)" in arm64|aarch64) ARCH=arm64 ;; x86_64|amd64) ARCH=x64 ;; *) ARCH= ;; esac
if [ "$PLAT" = linux ] && (ldd --version 2>&1 | grep -qi musl); then PLAT=; fi
[ -n "$PLAT" ] && [ -n "$ARCH" ] || status UNSUPPORTED_PLATFORM 69 "Theodore has no build for $(uname -s 2>/dev/null) $(uname -m 2>/dev/null)." \
  "do not retry. Use the deck-design skill with the host's own slide tools, or the Theodore connector if one is connected." \
  "Theodore's PowerPoint engine does not run on this kind of computer yet (it supports macOS, Windows x64 and Linux x64 or arm64 with glibc)."
mkdir -p "$HOME_DIR/staging" "$HOME_DIR/state" 2>/dev/null && chmod 700 "$HOME_DIR/state" 2>/dev/null &&
  WORK=$(mktemp -d "$HOME_DIR/staging/install.XXXXXX" 2>/dev/null) ||
  status SETUP_FAILED 68 "cause DISK: $HOME_DIR is not writable." "make $HOME_DIR writable (or set THEODORE_HOME), then run the installer again." \
    "Theodore could not create its folder ($HOME_DIR)."
# Claim the folder for this service in one exclusive step (written whole beside its place, then hard-linked in, which
# fails when a record is there), then check: two installers of different services racing on one empty folder cannot
# both pass.
if [ ! -e "$HOME_DIR/state/environment" ]; then
  env_file="$HOME_DIR/state/environment" claim="$HOME_DIR/state/.environment.claim" tmp="$HOME_DIR/state/.environment.$$"
  if printf '%s\n' "${API_BASE%/}" > "$tmp" 2>/dev/null && ! ln "$tmp" "$env_file" 2>/dev/null; then
    # No hard links: a claim directory decides who publishes, by rename; the others wait (never a half-written record).
    if mkdir "$claim" 2>/dev/null; then
      [ -e "$env_file" ] || mv -f "$tmp" "$env_file" 2>/dev/null
      rmdir "$claim" 2>/dev/null
    else
      n=0
      while [ -d "$claim" ] && [ ! -e "$env_file" ] && [ "$n" -lt 10 ]; do sleep 1; n=$((n + 1)); done
    fi
  fi
  rm -f "$tmp"
fi
foreign && { rm -rf "$WORK"; refuse_foreign; }
# The installer's own files live in one private folder (mktemp -d makes it 0700) and go when it ends, whatever happens.
trap 'rm -rf "$WORK"; cleanup_self' EXIT
trap 'rm -rf "$WORK"; cleanup_self; exit 130' INT TERM HUP

# curl: HTTPS only (plain HTTP only for a loopback test server), no redirect followed (no -L), 20 s to connect,
# abort when slower than 1 KB/s for 60 s, 30 minutes at most.
proto() { case "$1" in http://127.0.0.1[:/]*|http://localhost[:/]*) echo =https,http ;; *) echo =https ;; esac; }
# --- every address of Theodore's hosts (begin) ---
# Theodore's hosts resolve to several addresses, and from some networks one of them does not answer, or completes the
# TCP connection but never the TLS handshake (or resets it), while another works. curl moves to the next address only
# when the TCP connection fails: after a handshake that hangs or is reset it gives up (exit 28 or 35), and --retry starts
# again from the same first address. So, without a proxy, each address is tried in turn (curl --resolve: the name, its
# SNI and its certificate check stay those of the host), 4 s each to connect and finish the handshake; the address that
# worked is tried first for the rest of this run. When every address only ran out of time (a slow link, not a dead
# address), the first is tried once more with the caller's own connect timeout. With a proxy (which chooses the address itself), for a loopback test
# server, or when the addresses cannot be listed, curl runs as before.
host_addresses() { # host: its addresses, IPv4 first, one per line, at most six
  if command -v getent >/dev/null 2>&1; then
    { getent ahostsv4 "$1" 2>/dev/null; getent ahostsv6 "$1" 2>/dev/null | grep -iv '^::ffff:'; } | awk '{ print $1 }'
  elif command -v dscacheutil >/dev/null 2>&1; then
    dscacheutil -q host -a name "$1" 2>/dev/null | sed -n 's/^ip_address: *//p'
    dscacheutil -q host -a name "$1" 2>/dev/null | sed -n 's/^ipv6_address: *//p'
  fi | grep -E '^[0-9A-Fa-f.:]+$' | awk '!seen[$0]++' | head -n 6
}
# curl_host tries url [curl options]: prints the HTTP status (000 when nothing answered) and returns curl's exit status.
# The options carry -o; CURL_DATA, when set, is the body (sent on stdin, so it is never on a command line). `tries`
# rounds at most (the earlier `--retry`): a round ends at the first address that answered.
CURL_DATA=
curl_once() { # url [curl options]
  ch_u=$1; shift
  if [ -n "$CURL_DATA" ]; then printf '%s' "$CURL_DATA" | "${CURL:-curl}" "$@" --data-binary @- -w '%{http_code} %{time_appconnect}' "$ch_u"
  else "${CURL:-curl}" "$@" -w '%{http_code} %{time_appconnect}' "$ch_u"; fi
}
curl_host() {
  ch_tries=$1 ch_url=$2; shift 2
  proxy_dir="${WORK:-$B}/proxy"
  proxy_note="${WORK:-$B}/proxy.failure"
  if [ "$proxy_platform" = Darwin ] || [ -n "${WSL_PAC_URL:-}${WSL_INTEROP:-}" ]; then
    rm -f "$proxy_note"
    ( umask 077; mkdir -p "$proxy_dir" ) || { printf '000'; return 23; }
    ch_routes=$(proxy_route "$ch_url")
    case "$ch_routes" in
      ENV|DIRECT) ;;
      *)
        ch_rc=5 ch_out="000 0"
        for ch_route in $ch_routes; do
          ch_out=$(proxy_transfer "$ch_url" "$ch_route" "$@"); ch_rc=$?
          [ "$ch_out" != DIRECT ] || break
          case "$ch_rc" in 5|7) ;; *) break ;; esac
        done
        if [ "$ch_out" != DIRECT ]; then printf '%s' "${ch_out%% *}"; return "$ch_rc"; fi ;;
    esac
  fi
  ch_hostport=${ch_url#https://}; ch_hostport=${ch_hostport%%/*}; ch_host=${ch_hostport%%:*}; ch_port=443
  case "$ch_hostport" in *:*) ch_port=${ch_hostport##*:} ;; esac
  ch_addrs=
  case "$ch_url" in https://*)
    if [ -z "${https_proxy:-}${HTTPS_PROXY:-}${all_proxy:-}${ALL_PROXY:-}" ]; then
      case "$ch_host$ch_port" in ''|*[!A-Za-z0-9.-]*) ;; *) ch_addrs=$(host_addresses "$ch_host") ;; esac
    fi ;;
  esac
  if [ -z "$ch_addrs" ]; then
    ch_out=$(curl_once "$ch_url" "$@" --retry $((ch_tries - 1))); ch_rc=$?
    printf '%s' "${ch_out%% *}"; return "$ch_rc"
  fi
  ch_key=$(printf '%s' "$ch_host" | tr '.-' '__')
  eval "ch_good=\${GOOD_ADDR_$ch_key:-}"
  [ -n "$ch_good" ] && ch_addrs=$(printf '%s\n%s\n' "$ch_good" "$ch_addrs" | awk '!seen[$0]++')
  ch_round=1
  while :; do
    ch_slow=1
    for ch_a in $ch_addrs; do
      case "$ch_a" in *:*) ch_r="[$ch_a]" ;; *) ch_r=$ch_a ;; esac
      ch_out=$(curl_once "$ch_url" "$@" --retry 0 --connect-timeout 4 --resolve "$ch_host:$ch_port:$ch_r"); ch_rc=$?
      ch_http=${ch_out%% *} ch_appc=${ch_out#* }
      if [ "$ch_rc" -ne 0 ] && [ "$ch_http" = 000 ] && [ "${ch_appc%%[1-9]*}" = "$ch_appc" ]; then
        [ "$ch_rc" = 28 ] || ch_slow=
        case "$ch_rc" in 7|28|35|52|55|56) continue ;; esac      # this address did not connect or finish the handshake
      fi
      ch_slow=
      eval "GOOD_ADDR_$ch_key=\$ch_a"
      break
    done
    [ "$ch_round" -lt "$ch_tries" ] || break
    case "$ch_http:$ch_rc" in 408:*|429:*|5??:*|000:7|000:18|000:28|000:35|000:52|000:55|000:56) ;; *) break ;; esac  # as --retry
    sleep "$ch_round"; ch_round=$((ch_round + 1))
  done
  if [ -n "$ch_slow" ]; then      # every address only ran out of its 4 s: a slow link, given the caller's own time once
    for ch_a in $ch_addrs; do break; done
    case "$ch_a" in *:*) ch_r="[$ch_a]" ;; *) ch_r=$ch_a ;; esac
    ch_out=$(curl_once "$ch_url" "$@" --retry 0 --resolve "$ch_host:$ch_port:$ch_r"); ch_rc=$?
    ch_http=${ch_out%% *}
    [ "$ch_rc" -eq 0 ] && eval "GOOD_ADDR_$ch_key=\$ch_a"
  fi
  printf '%s' "$ch_http"; return "$ch_rc"
}
# --- every address of Theodore's hosts (end) ---
IT_URL=https://theodoreand.ai/install/network

url_host() {
  uh=${1#*://}; uh=${uh%%/*}; uh=${uh##*@}; uh=${uh%%:*}
  printf '%s' "$uh" | LC_ALL=C tr -cd 'A-Za-z0-9.-' | tr 'A-Z' 'a-z'
}
response_header() { # file, header name; use the last response (after CONNECT or a retry)
  LC_ALL=C awk -v key="$2:" '
    toupper($1) ~ /^HTTP\// { value="" }
    tolower($1) == key { sub(/^[^:]*:[[:space:]]*/, ""); sub(/\r$/, ""); value=$0 }
    END { print value }' "$1" 2>/dev/null
}
edge_response() { # file: recognise CF-RAY on the final response, even if its value is empty
  LC_ALL=C awk '
    /^HTTP\// { edge=0 }
    tolower($0) ~ /^cf-ray:/ { edge=1 }
    END { exit !edge }' "$1" 2>/dev/null
}
html_prefix() {
  LC_ALL=C head -c 4096 "$1" 2>/dev/null | LC_ALL=C awk '
    /^[[:space:]]*$/ { next }
    { line=tolower($0); found=(line ~ /^[[:space:]]*(<!doctype[[:space:]]+html|<html)/); exit }
    END { exit !found }'
}
filter_response() { # URL, HTTP status, header file, body file
  [ "$2" = 407 ] && return 1
  edge_response "$3" && return 1
  case "$2" in
    3??)
      fr_location=$(response_header "$3" location)
      case "$fr_location" in
        //*) fr_location="https:$fr_location" ;;
        [Hh][Tt][Tt][Pp]://*|[Hh][Tt][Tt][Pp][Ss]://*) ;;
        *) fr_location= ;;
      esac
      if [ -n "$fr_location" ]; then
        fr_target=$(url_host "$fr_location")
        [ "$fr_target" = "$(url_host "$1")" ] || case "$fr_target" in theodoreand.ai|*.theodoreand.ai) ;; *) return 0 ;; esac
      fi ;;
  esac
  case "$(response_header "$3" content-type | tr 'A-Z' 'a-z')" in text/html|text/html\;*) return 0 ;; esac
  html_prefix "$4"
}

network_status() { # cause, attempted URL, safe detail
  ns_host=$(url_host "$2")
  ns_next="tell the user the message below, word for word; nothing else is needed from them now."
  ns_proxy=$(cat "$WORK/proxy.failure" 2>/dev/null)
  if [ -n "$ns_proxy" ]; then
    proxy_message "$1" "$ns_host" "$ns_proxy" "$3"
    status SETUP_FAILED 68 "cause $1: $ns_host ($3)." "$ns_next" "$pm_tell"
  fi
  case "$1" in
    WEB_FILTER) ns_tell="Your company's network is blocking Theodore's service: $ns_host answered with the network's own page instead of Theodore's. If your company allows only listed sites, the steps for its administrators are at $IT_URL." ;;
    TLS_INTERCEPT) ns_tell="Your company's network inspects secure connections to $ns_host with a certificate this computer does not trust, so Theodore stopped rather than connect insecurely. The steps for your company's administrators are at $IT_URL." ;;
    PROXY_AUTH) ns_tell="The network proxy did not accept this account for $ns_host (HTTP 407)." ;;
    *) ns_next="tell the user the message below."; ns_tell="Theodore could not reach $ns_host. Please check the internet connection." ;;
  esac
  status SETUP_FAILED 68 "cause $1: $ns_host ($3)." "$ns_next" "$ns_tell"
}
certificate_error() { # curl exit, stderr file
  case "$1" in 51|60|83|90|91) return 0 ;; esac
  grep -Eqi 'SEC_E_UNTRUSTED_ROOT|CERT_E_UNTRUSTEDROOT|unable to get local issuer certificate|self signed certificate in certificate chain' "$2"
}
unexpected_activation_response() {
  if edge_response "$WORK/headers"; then
    network_status NETWORK "$activate_url" "sign-in (HTTP $http)"
  fi
  network_status WEB_FILTER "$activate_url" "sign-in"
}
fetch() { # url dest what
  curl_host 3 "$1" -q -sS --proto "$(proto "$1")" --connect-timeout 20 --speed-limit 1024 --speed-time 60 -m 1800 \
    -D "$WORK/headers" -o "$2" >"$WORK/http" 2>"$WORK/err"
  rc=$?; http=$(cat "$WORK/http")
  cause=NETWORK
  [ "$rc" -eq 23 ] && cause=DISK
  if [ "$rc" -ne 0 ] && certificate_error "$rc" "$WORK/err"; then cause=TLS_INTERCEPT; fi
  if [ "$http" = 407 ] || grep -Eqi 'CONNECT.*[^0-9:]407([^0-9]|$)|HTTP code 407 from proxy after CONNECT' "$WORK/err"; then
    cause=PROXY_AUTH
  elif filter_response "$1" "$http" "$WORK/headers" "$2" ||
       { ! edge_response "$WORK/headers" && ! in_sandbox && grep -Eqi 'CONNECT.*[^0-9:]403([^0-9]|$)|HTTP code 403 from proxy after CONNECT' "$WORK/err"; }; then
    cause=WEB_FILTER
  fi
  case "$cause" in WEB_FILTER|TLS_INTERCEPT|PROXY_AUTH) network_status "$cause" "$1" "$3 could not be downloaded" ;; esac
  [ "$rc" -eq 0 ] && [ "$http" = 200 ] && return 0
  [ ! -s "$WORK/proxy.failure" ] || network_status "$cause" "$1" "$3 could not be downloaded"
  case "$(cat "$WORK/http" 2>/dev/null)" in 3??) detail="it answered with a redirect, which is not followed" ;; *) detail="curl exit $rc, HTTP $(cat "$WORK/http" 2>/dev/null)" ;; esac
  if [ "$cause" = NETWORK ] && in_sandbox; then
    status SETUP_FAILED 68 "cause $cause: $3 could not be downloaded from $DL_BASE ($detail); this cloud workspace's network refuses or cannot resolve it." \
      "tell the user the setting below; once they have changed it, running the same installer line again is right (not before)." \
      "This workspace's network does not let Theodore reach its sites. In Claude, open Settings > Capabilities, and under \"Use the internet while making files\" > Allowed websites add theodoreand.ai and *.theodoreand.ai, then try again. ChatGPT's ordinary chat has no internet access; ChatGPT Work mode does."
  fi
  status SETUP_FAILED 68 "cause $cause: $3 could not be downloaded from $DL_BASE ($detail)." \
    "if the download host is blocked, register the plugin directly instead (step 3 of the install page); otherwise check the connection and run the installer again." \
    "Theodore's installer could not download its files. I will try the direct route."
}
# The client's truth rule for a flag (core._flag): empty, 0, false and no (any case) are false, anything else is true.
truthy() {
  case "$(printf '%s' "${1:-}" | tr 'A-Z' 'a-z' | tr -d ' ')" in ''|0|false|no) return 1 ;; *) return 0 ;; esac
}
# A Claude cloud session (core._claude_cloud).
claude_cloud() {
  truthy "${CLAUDE_CODE_REMOTE:-}" || [ "${CLAUDE_CODE_SESSION_ORIGIN:-}" = claude_ai_chat ] ||
    case "${CLAUDE_CODE_ENTRYPOINT:-}" in remote*) true ;; *) false ;; esac
}
# An assistant's cloud sandbox (the launcher's in_sandbox and the client's core.cloud_sandbox make the same test).
in_sandbox() {
  [ -n "${THEODORE_EPHEMERAL:-}" ] || [ -d /mnt/skills ] || [ -d /mnt/user-data ] || [ -d /home/oai ] || claude_cloud
}
# The assistant running this installer, as the client's core.host_name() tells it ("installer" when unknown).
host_of() {
  explicit=$(printf '%s' "${THEODORE_HOST:-}" | tr 'A-Z' 'a-z' | tr -cd 'a-z0-9-' | cut -c1-32 | sed 's/^-*//')
  if [ -n "$explicit" ]; then echo "$explicit"
  elif claude_cloud; then echo claude-web
  elif [ -n "${CLAUDECODE:-}${CLAUDE_CODE_ENTRYPOINT:-}" ]; then echo claude-code
  elif [ "$PLAT" = linux ] && truthy "${CODEX_NETWORK_PROXY_ACTIVE:-}" && { [ -n "${CODEX_PROXY_CERT:-}" ] || [ -d /opt/codex/runtimes ]; }; then echo chatgpt
  # before CLAUDE_PLUGIN_ROOT: Codex sets it for the plugins it runs
  elif [ -n "${CODEX_THREAD_ID:-}${CODEX_SESSION_ID:-}${CODEX_SANDBOX:-}${CODEX_HOME:-}${CODEX_MANAGED_BY_NPM:-}${CODEX_VERSION:-}" ]; then echo codex
  elif [ -n "${CLAUDE_PLUGIN_ROOT:-}" ]; then echo claude-code
  else echo installer; fi
}
# fetch, then check against the pinned SHA-256; a damaged download (a flaky network) is fetched afresh, three times at most
fetch_checked() { # url dest sha what
  for try in 1 2; do
    fetch "$1" "$2" "$4"
    [ "$(sha256_of "$2")" = "$3" ] && return 0
    rm -f "$2"; say "$4 arrived damaged; downloading it again"; sleep $((try * 2))
  done
  fetch "$1" "$2" "$4"
  checked "$2" "$3" "$4"
}
checked() { # file sha what: delete and stop on a mismatch
  [ "$(sha256_of "$1")" = "$2" ] && return 0
  rm -f "$1"
  status SETUP_FAILED 68 "cause HASH_MISMATCH: $3 did not match the SHA-256 this installer carries." \
    "run the installer again; if it fails twice, tell the user to write to support@theodoreand.ai." "A Theodore download arrived damaged. I am trying again."
}

# --- 1. redeem the one-time code first: it lasts an hour, the downloads may take longer ------------------------------
RATE_WAIT= LIMIT_REFUSED=
if [ -n "$CODE" ]; then
  name=$(hostname 2>/dev/null | tr -cd 'A-Za-z0-9._-' | cut -c1-60)
  body=$(printf '{"code":"%s","device_name":"%s","platform":"%s","arch":"%s","host":"%s","client_version":"%s"}' \
    "$CODE" "${name:-computer}" "$PLAT" "$ARCH" "$(host_of)" "$PIN_CLIENT_VERSION")
  # The answer goes to a file of this installer's private folder and replaces state/activation.pending only when the
  # code was accepted: a refused code (spent by an earlier run of the same line) never touches the sign-in that run saved.
  pending="$HOME_DIR/state/activation.pending" answer="$WORK/activation.answer"
  ( umask 077; : > "$answer" )
  CURL_DATA=$body
  activate_url="$API_BASE/v1/device/activate"
  http=$(curl_host 1 "$activate_url" -q -sS --proto "$(proto "$API_BASE")" --connect-timeout 20 -m 60 \
    -D "$WORK/headers" -o "$answer" -H 'Content-Type: application/json' 2>"$WORK/err")
  rc=$?
  CURL_DATA=
  if [ "$http" = 407 ] || grep -Eqi 'CONNECT.*[^0-9:]407([^0-9]|$)|HTTP code 407 from proxy after CONNECT' "$WORK/err"; then
    network_status PROXY_AUTH "$activate_url" "sign-in"
  fi
  if { [ "$http" != 403 ] && filter_response "$activate_url" "$http" "$WORK/headers" "$answer"; } ||
     grep -Eqi 'CONNECT tunnel failed|Received HTTP code [45][0-9][0-9] from proxy after CONNECT|Proxy CONNECT aborted' "$WORK/err"; then
    unexpected_activation_response
  fi
  if [ "$rc" -ne 0 ] && certificate_error "$rc" "$WORK/err"; then
    network_status TLS_INTERCEPT "$activate_url" "sign-in"
  fi
  case "$rc:$http" in
    0:*|7:000) ;;
    *) network_status NETWORK "$activate_url" "sign-in" ;;
  esac
  json=
  case "$(response_header "$WORK/headers" content-type | tr 'A-Z' 'a-z')" in
    application/json|application/json\;*)
      # Match the first non-space byte, and require the object to end before accepting credential fields.
      LC_ALL=C awk 'NF { if (!seen++) first=$0; last=$0 } END { exit !(first ~ /^[[:space:]]*\{/ && last ~ /\}[[:space:]]*$/) }' "$answer" && json=1 ;;
  esac
  case "$http" in
    2??)
      [ -n "$json" ] || unexpected_activation_response
      for field in installation_id installation_secret entitlement_token; do
        LC_ALL=C grep -Eq '"'"$field"'"[[:space:]]*:[[:space:]]*"[^"]+"' "$answer" ||
          unexpected_activation_response
      done
      if mv -f "$answer" "$pending"; then
        say "this computer is signed in (the one-time code was accepted)"
      else
        rm -f "$answer"
        status SETUP_FAILED 68 "cause DISK: the one-time code was accepted but this computer could not save the login in $HOME_DIR/state." \
          "the one-time code was accepted but this computer could not save the login (cause DISK); fix the folder's permissions and run the same line again within 30 minutes: the same code works again on this computer until it has been used." \
          "Theodore could not save its login on this computer. Its folder may be protected; once that is fixed, the same install line works again for 30 minutes."
      fi ;;
    429)
      [ -n "$json" ] && grep -Eq '"code"[[:space:]]*:[[:space:]]*"rate_limited"' "$answer" ||
        unexpected_activation_response
      # The service's limit on sign-ins per account (or network) in an hour (W-16): the code was not used and is not
      # wrong. Everything else installs; the last status says when to run the same line again.
      RATE_WAIT=$(sed -n 's/.*Try again in \([0-9][0-9]*\) seconds.*/\1/p' "$answer" | head -n 1)
      RATE_WAIT=$(( (${RATE_WAIT:-3600} + 59) / 60 ))
      rm -f "$answer"
      say "too many log-ins on this Theodore account in the last hour, so this computer is not signed in yet; the one-time code was not used (try again in $RATE_WAIT minutes)"
      CODE=
    ;;
    409)
      [ -n "$json" ] && grep -Eq '"reason"[[:space:]]*:[[:space:]]*"computer_limit"' "$answer" ||
        unexpected_activation_response
      # W-17: the account already has its maximum number of computers logged in. The code was not used (it works until
      # it expires) and a browser sign-in would be refused the same way: no link. The answer holds no secret; the client
      # turns it into the last status (login --refused), with the service's own message.
      mv -f "$answer" "$WORK/activation.refused" && LIMIT_REFUSED=$WORK/activation.refused
      say "the Theodore service did not log this computer in: this account already has its maximum number of computers logged in (the one-time code was not used); what to do follows at the end"
      CODE=
    ;;
    5??)
      rm -f "$answer"
      say "the Theodore service answered HTTP $http, so the one-time code was not used; if this computer is not logged in already, a login link follows at the end"
      CODE=
    ;;
    400)
      [ -n "$json" ] && grep -Eq '"error"[[:space:]]*:[[:space:]]*"(invalid_grant|expired_token)"' "$answer" ||
        unexpected_activation_response
      rm -f "$answer"
      if [ -s "$pending" ]; then
        say "the one-time code was not accepted (it was used already, by an earlier run of this installer); the login that run saved is kept"
      else
        say "the one-time code was not accepted (it may have expired or been used); if this computer is not logged in already, a login link follows at the end"
      fi
      CODE= ;;
    403)
      LC_ALL=C head -c 65536 "$answer" | LC_ALL=C awk '{ body=body " " $0 } END {
        exit !(body ~ /^[[:space:]]*\{[[:space:]]*"error"[[:space:]]*:[[:space:]]*\{[^{}]*"code"[[:space:]]*:[[:space:]]*"[A-Za-z0-9_.-]+"/ &&
               body ~ /\}[[:space:]]*$/)
      }' || unexpected_activation_response
      mv -f "$answer" "$WORK/activation.refused" && LIMIT_REFUSED=$WORK/activation.refused
      CODE= ;;
    000)
      rm -f "$answer"
      say "the Theodore service could not be reached, so the one-time code was not used; if this computer is not logged in already, a login link follows at the end"
      CODE= ;;
    *) network_status NETWORK "$activate_url" "sign-in (HTTP $http)" ;;
  esac
fi

# --- 2. Python and the client, each against its pinned SHA-256 (the launcher's stage 1, the same files) ----------------
eval "PY_PIN=\$PIN_PYTHON_${PLAT}_${ARCH}"
PY_PATH=${PY_PIN% *}; PY_SHA=${PY_PIN#* }
C_PATH=${PIN_CLIENT% *}; C_SHA=${PIN_CLIENT#* }
RT=$PIN_RUNTIME_ID; CV=$PIN_CLIENT_VERSION
PY="$HOME_DIR/runtime/$RT/python/bin/python3"
if [ ! -x "$PY" ] || [ "$(cat "$HOME_DIR/runtime/$RT/.parts/python" 2>/dev/null)" != "$PY_SHA" ]; then
  say "downloading Theodore's Python (checked against its pinned SHA-256)"
  fetch_checked "$DL_BASE/$PY_PATH" "$WORK/python.tar.gz" "$PY_SHA" "Theodore's Python"
  rm -rf "$HOME_DIR/runtime/$RT/python" "$WORK/python"
  mkdir -p "$WORK/python" "$HOME_DIR/runtime/$RT/.parts" && tar -xzf "$WORK/python.tar.gz" -C "$WORK/python" &&
    mv "$WORK/python/python" "$HOME_DIR/runtime/$RT/python" ||
    status SETUP_FAILED 68 "cause DISK: Theodore's Python could not be unpacked into $HOME_DIR." "free disk space, then run the installer again." "Theodore could not write its files."
  printf '%s\n' "$PY_SHA" > "$HOME_DIR/runtime/$RT/.parts/python"
  rm -f "$WORK/python.tar.gz"
fi
if [ ! -f "$HOME_DIR/client/$CV/__main__.py" ]; then
  fetch_checked "$DL_BASE/$C_PATH" "$WORK/client.tar" "$C_SHA" "the Theodore client"
  mkdir -p "$WORK/client" "$HOME_DIR/client" && tar -xf "$WORK/client.tar" -C "$WORK/client" && rm -rf "$HOME_DIR/client/$CV" &&
    mv "$WORK/client/$CV" "$HOME_DIR/client/$CV" ||
    status SETUP_FAILED 68 "cause DISK: the Theodore client could not be unpacked into $HOME_DIR." "free disk space, then run the installer again." "Theodore could not write its files."
fi
[ -s "$HOME_DIR/runtime/current.txt" ] || printf '%s\n' "$RT" > "$HOME_DIR/runtime/current.txt"
[ -s "$HOME_DIR/client/current.txt" ] || printf '%s\n' "$CV" > "$HOME_DIR/client/current.txt"

# --- 3. the plugin: the signed release document, then the archive it names --------------------------------------------
say "downloading the Theodore plugin (checked against its signed release document)"
THEODORE_HOME=$HOME_DIR "$PY" -I "$HOME_DIR/client/$CV" install-plugin --dl-base "$DL_BASE" --keys "$PIN_MANIFEST_KEYS"
rc=$?
[ "$rc" -eq 0 ] || exit "$rc"
SCRIPTS="$HOME_DIR/plugin/plugins/theodore/skills/pptx/scripts"
LAUNCHER="$SCRIPTS/theodore"
# Until step 5 has registered the plugin, this marker says so: if this installer is stopped before then, the next
# Theodore command registers it (as `theodore hosts register` does, which removes the marker).
[ -e "$HOME_DIR/state/hosts.pending" ] || ( umask 077; : > "$HOME_DIR/state/hosts.pending" )

# --- 4. runtime and engine: a background job, so the first deck request does not wait -------------------------------
# The job outlives this installer. It is waited for a few minutes at most: an assistant's command has a time limit
# (Claude Code stops a command after 10 minutes), and the job must not be what that limit stops.
# Codex (CODEX_THREAD_ID: its CLI, the ChatGPT app's Codex mode, ChatGPT's Work mode) lets a command run longer and asks
# before each command of the session that runs this installer (its rules load at the next session): wait longer here,
# so the assistant has nothing to poll.
SETUP_WAIT_DEFAULT=180
[ -n "${CODEX_THREAD_ID:-}" ] && SETUP_WAIT_DEFAULT=540
SETUP_WAIT=${THEODORE_INSTALL_WAIT:-$SETUP_WAIT_DEFAULT}
case "$SETUP_WAIT" in ''|*[!0-9]*) SETUP_WAIT=$SETUP_WAIT_DEFAULT ;; esac
say "downloading the rest of Theodore's runtime and its engine (about 100 to 130 MB in all) in the background; this is the long step"
if [ -n "${CODEX_THREAD_ID:-}" ]; then
  # Codex shows a long command's output as it comes: a line a minute says the download is moving, so the assistant has
  # no reason to inspect processes (each such command asks first in this session).
  setup_dir=$(mktemp -d "${TMPDIR:-/tmp}/theodore-setup.XXXXXX") || exit 70
  ( THEODORE_HOME=$HOME_DIR THEODORE_BOOTSTRAP_WAIT=$SETUP_WAIT sh "$LAUNCHER" setup --wait "$SETUP_WAIT" >"$setup_dir/out"
    echo $? >"$setup_dir/rc" ) &
  setup_pid=$!
  waited=0
  while kill -0 "$setup_pid" 2>/dev/null; do
    sleep 5; waited=$((waited + 5))
    if [ $((waited % 60)) -eq 0 ] && kill -0 "$setup_pid" 2>/dev/null; then
      job=$(cat "$HOME_DIR/state/jobs/setup.json" 2>/dev/null)
      phase=$(printf '%s' "$job" | sed -n 's/.*"phase": *"\([^"]*\)".*/\1/p')
      pct=$(printf '%s' "$job" | sed -n 's/.*"percent": *\([0-9]*\).*/\1/p')
      say "still downloading (${phase:-starting}, ${pct:-0}%); this installer waits at most $((SETUP_WAIT - waited > 0 ? SETUP_WAIT - waited : 0)) s more, then the download goes on by itself"
    fi
  done
  wait "$setup_pid" 2>/dev/null
  setup_out=$(cat "$setup_dir/out" 2>/dev/null)
  rc=$(cat "$setup_dir/rc" 2>/dev/null); rc=${rc:-70}
  rm -rf "$setup_dir"
else
  setup_out=$(THEODORE_HOME=$HOME_DIR THEODORE_BOOTSTRAP_WAIT=$SETUP_WAIT sh "$LAUNCHER" setup --wait "$SETUP_WAIT")
  rc=$?
fi
SETUP_FAILED_OUT=
case "$rc" in
  0) ;;
  67) say "the download goes on in the background after this installer has ended" ;;
  68) SETUP_FAILED_OUT=$setup_out ;;          # reported after the plugin is registered: the next command resumes it
  *) printf '%s\n' "$setup_out"; exit "$rc" ;;
esac
T="$HOME_DIR/bin/theodore"
[ -f "$T" ] || T=$LAUNCHER
theodore() { THEODORE_HOME=$HOME_DIR sh "$T" "$@"; }

# --- 5. the assistants on this computer ----------------------------------------------------------------------------------
say "registering Theodore in the assistants found on this computer"
# Its lines say what it registered; its own status block is left out (lane L3): the installer's last status is the
# welcome, and the block's sentence about the Claude app's chats sent an assistant to tell the user to reopen the app.
hosts_out=$(theodore hosts register)
HOSTS_RC=$?
printf '%s\n' "$hosts_out" | grep -v -E '^(THEODORE [A-Z_]+: |NEXT: |TELL THE USER: )'
# No permission rule goes into an assistant's settings (lane L3, 24 November 2026: the assistant running this declined
# an installer that changes its own permissions, in all three real set-ups). Theodore's skills carry the permissions
# they need; `theodore hosts settings --apply` adds rules only when the user asks for it.
if [ -n "$SETUP_FAILED_OUT" ]; then
  say "the stable launcher is \"$T\""
  printf '%s\n' "$SETUP_FAILED_OUT"
  exit 68
fi

# --- 6. background downloads -----------------------------------------------------------------------------------------------
if theodore whoami >/dev/null 2>&1; then
  theodore guide pptx >/dev/null 2>&1          # installs the engine if the setup job has not done it yet
  say "asset packs (icons, flags, maps, backgrounds; about 95 MB), when published for this channel, download in the background"
  theodore packs install --all --background >/dev/null 2>&1
fi

# --- 7. the check the assistant reports: the last line says what failed, if anything did ------------------------------
say "the stable launcher is \"$T\""
if [ -n "$RATE_WAIT" ] && ! theodore whoami >/dev/null 2>&1; then
  status RETRY 75 "Theodore is installed, but this computer is not signed in: there have been too many log-ins on this Theodore account in the last hour, and the one-time code was not used. Try again in $RATE_WAIT minutes." \
    "do not retry now. Tell the user, and run the same install line again in $RATE_WAIT minutes (with a fresh sentence from the Theodore site if the code has expired by then)." \
    "There have been too many Theodore log-ins on your account in the last hour. Please try again in about $RATE_WAIT minutes; your code was not used."
fi
if [ -n "$LIMIT_REFUSED" ] && ! theodore whoami >/dev/null 2>&1; then
  # The client reports the service's refusal instead of starting a browser sign-in.
  theodore login --refused "$LIMIT_REFUSED"
  exit $?
fi
if ! theodore whoami >/dev/null 2>&1; then
  # Not signed in (no code, or it was not accepted): the last block carries the sign-in link for the assistant to
  # relay. The installer never opens a browser; only `theodore login --open`, asked for by the user, does.
  theodore login --start
  exit $?
fi
doctor_out=$(theodore doctor)
rc=$?
checks_only() { printf '%s\n' "$doctor_out" | sed -e :a -e '$d;N;2,3ba' -e 'P;D'; }
# The last status is the client's welcome (lanes ONBOARD and L3): a few short lines for the assistant to give in this
# conversation, with Studio's state and the asset packs' state, and what this host needs (a new session, the download
# still going on); run by a person, plain words, and the welcome left owed for the assistant they go back to.
# Its answer is 0 when ready, and 67 only for the still-downloading form. Any other answer (a launcher that says 67 for a
# ready set-up included) leaves the ending as it was. The installer itself exits 0 for both: a download still going on in
# the background, after every step of the installer succeeded, is not a failure (a host shows any other exit code as a
# failed command).
welcome() {
  welcome_out=$(theodore welcome "$@")
  welcome_rc=$?
  [ "$welcome_rc" -eq 0 ] && return 0
  [ "$welcome_rc" -eq 67 ] && [ "${1:-}" = --downloading ] && return 0
  return 1
}
if [ "$rc" -eq 67 ] && printf '%s\n' "$doctor_out" | grep -q '^NEXT: run the same command again'; then
  # Still downloading in the background: doctor's checks, then a status that names doctor itself (its own status says
  # "the same command", which here would be this installer). In Codex the welcome says to run nothing more: every
  # command of this session asks first, the download finishes by itself, and a deck request in a new session waits.
  checks_only
  if [ "$HOSTS_RC" -eq 0 ] && welcome --downloading; then printf '%s\n' "$welcome_out"; exit 0; fi
  where=$(printf '%s\n' "$doctor_out" | sed -n 's/^THEODORE SETUP_IN_PROGRESS: \(.*\)\.$/\1/p' | tail -n 1)
  status SETUP_IN_PROGRESS 0 "Theodore is installed; the rest of its runtime and its engine are still downloading in the background, which goes on after this installer has ended (${where:-downloading})." \
    "run \"$T\" status --wait 100 (it waits for the download and returns as soon as it is done), again while it says SETUP_IN_PROGRESS (not this installer), then report its last line." \
    "Theodore is installed and is finishing its download in the background. This takes a few minutes; I will check on it."
fi
[ "$rc" -eq 0 ] || { printf '%s\n' "$doctor_out"; exit "$rc"; }
# Ready: doctor's checks, then the welcome as the only status (doctor's own ready line would come before it).
if [ "$HOSTS_RC" -eq 0 ] && welcome; then checks_only; printf '%s\n' "$welcome_out"; exit "$welcome_rc"; fi
printf '%s\n' "$doctor_out"
if [ "$HOSTS_RC" -ne 0 ]; then
  status RETRY 75 "Theodore is installed, but it could not be added to every assistant on this computer (see the claude-code and codex lines above)." \
    "register by hand with the commands under 'Other ways' at https://theodoreand.ai/install, then start a new session." \
    "Theodore is installed, but I could not add it to one of your assistants automatically. I will add it by hand."
fi
exit 0
