#!/usr/bin/env python3
"""Keep the generated parts of the plugin in step. Run after any change to the client, the launcher or the pins.

1. Stamps launcher.json: the client version and the sha256 of the reproducible client archive, and the stage-1
   Python pins (file, sha256, size per platform) and runtime id from runtime/locks/.
2. Copies the three launcher files from skills/pptx/scripts/ to skills/deck-design/scripts/ byte for byte
   (hosts copy single skill folders, so each skill carries its own launcher).
3. Stamps the pins block of install/install.sh and install/install.cmd from that launcher.json: the API and
   download bases, the manifest keys, and the stage-1 Python and client (path under the download base and
   sha256). The installer trusts nothing it has not checked against these.

`--check` changes nothing and exits 1 when something is out of step (tests and CI use it).

At deploy, one command points a checkout at an environment and stamps the manifest keys:

    python3 tools/sync_launchers.py --env staging|production --keys <jwks.json>

`--env` writes api_base, dl_base, marketplace_url and site_base for that environment (and with them the stage-1
URLs), and rewrites the production hosts in every published text (the install page, the installers, the launchers,
the plugin's own files) to that environment's, so a staging build never sends anyone to production. The client's
sources are not rewritten: the client reads the site from launcher.json.
`--keys` takes the key set as GET /v1/keys serves it ({"keys": [{"kid", "x", "purpose", ...}]}) and writes every
key whose purpose is "manifest" as manifest_key_<n>_kid / manifest_key_<n>_x; a file with no manifest key is
refused. The repository itself carries the production addresses and a placeholder key: stamp a staging build
in a scratch checkout, then build the archives from it (tools/build_plugin_archives.py).
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import io
import json
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "runtime" / "build"))
import build_client  # noqa: E402

SOURCE = ROOT / "plugins" / "theodore" / "skills" / "pptx" / "scripts"
COPIES = [ROOT / "plugins" / "theodore" / "skills" / "deck-design" / "scripts"]
FILES = ("theodore", "theodore.cmd", "launcher.json")
LOCKS = ROOT / "runtime" / "locks"
RUNTIME_ID_FILES = ("requirements.txt", "package-lock.json", "package.json", "runtime-extra.txt", "versions.json")


def runtime_id() -> str:
    digest = hashlib.sha256()
    for name in RUNTIME_ID_FILES:
        digest.update((LOCKS / name).read_bytes())
    return digest.hexdigest()[:16]


ORIGINS = {     # the contract's origins (x-theodore.origins in the backend's openapi.json)
    "production": {"public": "https://theodoreand.ai", "api": "https://api.theodoreand.ai", "dl": "https://dl.theodoreand.ai"},
    "staging": {"public": "https://staging.theodoreand.ai", "api": "https://staging-api.theodoreand.ai", "dl": "https://staging-dl.theodoreand.ai"},
}


def apply_env(data: dict, env: str) -> dict:
    origins = ORIGINS[env]
    data["api_base"], data["dl_base"] = origins["api"], origins["dl"]
    data["marketplace_url"] = origins["public"] + "/marketplace.json"
    data["site_base"] = origins["public"]
    return data


_PUBLIC_HOST = re.compile(r"(?<![A-Za-z0-9.@-])" + re.escape(ORIGINS["production"]["public"].split("//")[1]))


def stamp_site(text: str, env: str | None) -> str:
    """The text of a published file for an environment: every address of the production site, API or download host
    becomes that environment's (with or without https://). The support mail address is the same everywhere. For
    production, or without an environment, the text is returned as it is; stamping twice changes nothing."""
    if not env or env == "production":
        return text
    here, there = ORIGINS["production"], ORIGINS[env]
    for kind in ("api", "dl"):
        text = text.replace(here[kind], there[kind])
    return _PUBLIC_HOST.sub(there["public"].split("//")[1], text)


def apply_keys(data: dict, jwks: dict) -> dict:
    keys = [k for k in jwks.get("keys", []) if k.get("purpose") == "manifest" and k.get("kid") and k.get("x")]
    if not keys:
        raise SystemExit("the key file holds no key with purpose \"manifest\"")
    for name in [k for k in data if k.startswith("manifest_key_")]:
        del data[name]
    for index, key in enumerate(keys, 1):
        if len(key["x"]) != 43:
            raise SystemExit(f"key {key['kid']}: x is not a 32-byte Ed25519 public key in base64url")
        data[f"manifest_key_{index}_kid"] = key["kid"]
        data[f"manifest_key_{index}_x"] = key["x"]
    return data


def stamped_launcher_json(env: str | None = None, jwks: dict | None = None) -> str:
    """launcher.json stays flat (one "key": value per line) because sh and cmd read it with sed and findstr."""
    path = SOURCE / "launcher.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    if env:
        apply_env(data, env)
    if jwks:
        apply_keys(data, jwks)
    for name in [k for k in data if k.startswith("stage1_")]:      # rebuilt below, in one place at the end
        del data[name]
    with tempfile.TemporaryDirectory() as tmp:
        archive = build_client.build(Path(tmp))
        sha, size = hashlib.sha256(archive.read_bytes()).hexdigest(), archive.stat().st_size
    version = build_client.client_version()
    dl = data["dl_base"].rstrip("/")
    rid = runtime_id()
    data["stage1_runtime_id"] = rid
    data["stage1_client_version"] = version
    data["stage1_client_url"] = f"{dl}/client/client-{version}.tar"
    data["stage1_client_sha256"] = sha
    data["stage1_client_size"] = size
    pins = json.loads((LOCKS / "versions.json").read_text(encoding="utf-8"))["python"]["assets"]
    for platform, asset in sorted(pins.items()):
        key = "stage1_python_" + platform.replace("-", "_")
        data[f"{key}_url"] = f"{dl}/runtime/{rid}/{asset['file']}"
        data[f"{key}_sha256"] = asset["sha256"]
        data[f"{key}_size"] = asset["size"]
    lines = [f"  {json.dumps(k)}: {json.dumps(v)}" for k, v in data.items()]
    return "{\n" + ",\n".join(lines) + "\n}\n"


INSTALLERS = {"sh": ROOT / "install" / "install.sh", "cmd": ROOT / "install" / "install.cmd"}
PIN_BEGIN, PIN_END = "--- pins: stamped by tools/sync_launchers.py", "--- end of pins"


def installer_pins(config: dict) -> dict[str, str]:
    """The installer's pins, from a launcher.json: every value the installer checks a download against."""
    dl = config["dl_base"].rstrip("/") + "/"

    def rel(url: str) -> str:
        if not url.startswith(dl):
            raise SystemExit(f"{url} is not under the download base {dl}")
        return url[len(dl):]

    keys = [(config[k], config.get(k[:-4] + "_x", "")) for k in sorted(config) if k.startswith("manifest_key_") and k.endswith("_kid")]
    pins = {"PIN_API_BASE": config["api_base"], "PIN_DL_BASE": config["dl_base"],
            "PIN_MANIFEST_KEYS": " ".join(f"{kid}={x}" for kid, x in keys),
            "PIN_RUNTIME_ID": config["stage1_runtime_id"], "PIN_CLIENT_VERSION": config["stage1_client_version"],
            "PIN_CLIENT": f"{rel(config['stage1_client_url'])} {config['stage1_client_sha256']}"}
    for platform in ("darwin_arm64", "darwin_x64", "linux_arm64", "linux_x64", "win32_x64"):
        if f"stage1_python_{platform}_url" in config:
            pins[f"PIN_PYTHON_{platform}"] = f"{rel(config[f'stage1_python_{platform}_url'])} {config[f'stage1_python_{platform}_sha256']}"
    return pins


def stamped_installer(kind: str, config: dict, text: str | None = None) -> str:
    """install.sh or install.cmd with its pins block rewritten from `config` (a launcher.json)."""
    text = INSTALLERS[kind].read_bytes().decode("utf-8") if text is None else text     # bytes: keep install.cmd's CRLF
    eol = "\r\n" if kind == "cmd" else "\n"
    lines = text.split(eol)
    start = next(i for i, line in enumerate(lines) if PIN_BEGIN in line)
    end = next(i for i, line in enumerate(lines) if PIN_END in line)
    pins = installer_pins(config)
    if kind == "cmd":
        body = [f'set "{k}={v}"' for k, v in pins.items() if not k.startswith("PIN_PYTHON_") or k == "PIN_PYTHON_win32_x64"]
    else:
        body = [f'{k}="{v}"' for k, v in pins.items() if k != "PIN_PYTHON_win32_x64"]
    return eol.join(lines[:start + 1] + body + lines[end:])


INSTALL = ROOT / "install"
CLIENT = ROOT / "client" / "theodore_client"
PROXY_START = "--- proxy bootstrap: generated by tools/sync_launchers.py ---"
PROXY_END = "--- end proxy bootstrap ---"
# Fixed gzip metadata makes the embedded source byte-for-byte reproducible.
UNPACK_POWERSHELL = (
    "$m=[IO.MemoryStream]::new([Convert]::FromBase64String($env:PX_SCRIPT)); "
    "$g=[IO.Compression.GZipStream]::new($m,[IO.Compression.CompressionMode]::Decompress); "
    ". ([ScriptBlock]::Create([IO.StreamReader]::new($g).ReadToEnd()))"
)


def windows_watchdog(script: str, milliseconds: str, *, capture: bool = True) -> str:
    """Run a private helper under the current user and give the parent ownership of its deadline."""
    command = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    redirect = "$i.RedirectStandardOutput=$true; " if capture else ""
    read = "$o=$p.StandardOutput.ReadToEndAsync(); " if capture else ""
    output = "; [Console]::Write($o.Result)" if capture else ""
    return (
        "$i=[Diagnostics.ProcessStartInfo]::new((Join-Path $env:SystemRoot "
        "'System32\\WindowsPowerShell\\v1.0\\powershell.exe'),"
        f"'-NoLogo -NoProfile -NonInteractive -EncodedCommand {command}'); "
        f"$i.UseShellExecute=$false; {redirect}$p=[Diagnostics.Process]::Start($i); {read}$pxRc=28; "
        f"try {{ if ($p.WaitForExit({milliseconds})) {{ $pxRc=$p.ExitCode{output} }} "
        "else { $p.Kill(); $p.WaitForExit() } } finally { $p.Dispose() }"
    )


def compressed(text: str) -> str:
    buffer = io.BytesIO()
    with gzip.GzipFile(fileobj=buffer, mode="wb", mtime=0) as stream:
        stream.write(text.encode("utf-8"))
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def windows_resolver() -> str:
    helper = (CLIENT / "proxy-windows.ps1.txt").read_text(encoding="utf-8")
    start = helper.index("if (!$env:THEODORE_PROXY_SOURCE_ONLY)")
    end = helper.index("function Get-TheodoreEnvProxy", start)
    return helper[:start] + helper[end:]


def windows_env_proxy() -> str:
    source = (CLIENT / "proxy-windows.ps1.txt").read_text(encoding="utf-8")
    return source[source.index("function Get-TheodoreEnvProxy"):source.index("function Get-TheodoreRoute")]


def proxy_bootstrap(text: str, kind: str) -> str:
    if kind == "cmd":
        body = (INSTALL / "proxy-bootstrap.cmd").read_text(encoding="utf-8")
        resolver = windows_resolver() + """
$r = Get-TheodoreRoute ([Uri]$env:PX_URL) 6500
if ($r.failed) { 'FAILED' } else {
    foreach ($selected in $r.routes) { if ($selected) { $selected } else { 'DIRECT' } }
}
"""
        transfer = windows_env_proxy() + (INSTALL / "proxy-stage.ps1.txt").read_text(encoding="utf-8")
        for marker, value in {"WIN_HELPER": compressed(resolver), "WIN_STAGE_TRANSFER": compressed(transfer),
                              "WIN_COMMAND": windows_watchdog(UNPACK_POWERSHELL, "8500") + "; exit $pxRc",
                              "WIN_UNPACK": windows_watchdog(
                                  UNPACK_POWERSHELL, "[int]$env:PX_LIMIT*1000+1000") + "; exit $pxRc"}.items():
            body = body.replace(f"@@{marker}@@", value)
        eol = "\r\n"
    else:
        body = (INSTALL / "proxy-bootstrap.sh").read_text(encoding="utf-8")
        body = body.replace("@@MAC_HELPER@@", (CLIENT / "proxy-macos.js").read_text(encoding="utf-8").rstrip())
        body = body.replace("@@LINUX_HELPER@@", (INSTALL / "proxy-linux.sh").read_text(encoding="utf-8").rstrip())
        wsl = windows_resolver() + (INSTALL / "proxy-wsl.ps1.txt").read_text(encoding="utf-8")
        body = body.replace("@@WSL_HELPER@@", compressed(wsl)).replace("@@WSL_UNPACK@@", UNPACK_POWERSHELL)
        eol = "\n"
    start = text.index(eol, text.index(PROXY_START)) + len(eol)
    # Keep the line's comment prefix at the end marker.
    marker = text.index(PROXY_END, start)
    end = text.rfind(eol, start - len(eol), marker) + len(eol)
    return text[:start] + body.rstrip().replace("\n", eol) + eol + text[end:]


def windows_first_hop(url: str, file: str) -> tuple[str, str]:
    script = windows_resolver() + (INSTALL / "proxy-first-hop.ps1.txt").read_text(encoding="utf-8")
    # The published cmd line has an expansion limit. Keep source comments in the templates.
    script = "\n".join(line for line in script.splitlines() if not line.lstrip().startswith("#"))
    script += "\nexit (Get-TheodoreInstallFile $env:PX_URL $env:PX_FILE)\n"
    payload = compressed(script)
    # The embedded source owns the entry point. Keep the UTF-16 launcher short enough for expanded cmd lines.
    unpack = ('iex ([IO.StreamReader]::new([IO.Compression.GZipStream]::new('
              '[IO.MemoryStream]::new([Convert]::FromBase64String($env:PX_SCRIPT)),[IO.Compression.CompressionMode]0)).ReadToEnd())')
    watch = windows_watchdog(unpack, "120000", capture=False)
    settings = (("PX_SCRIPT", payload), ("PX_URL", url), ("PX_FILE", file))
    ps = ("; ".join(f"$env:{name}='{value}'" for name, value in settings) + "; " + watch + "; " +
          "; ".join(f"[Environment]::SetEnvironmentVariable('{name}', $null)" for name, _ in settings) +
          "; $global:LASTEXITCODE = $pxRc")
    cmd = ("(" + " & ".join(f'set "{name}={value}"' for name, value in settings) + " & "
           r'"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" '
           f'-NoLogo -NoProfile -NonInteractive -Command "{watch}; exit $pxRc")')
    return ps, cmd


def unix_first_hop(url: str, file: str) -> str:
    """Shared GET fragment. The activation URL stays off native transfer argv."""
    if file not in ("install.md", "install.sh"):
        raise ValueError("unexpected install file")
    coded = "?code=" in url
    direct = (
        """ok=; for i in 1 2 3; do """
        """px_http=$(printf 'url = "%s"\\n' "$u" | curl -q --proto '=https' -fsS --connect-timeout 10 """
        """--max-time 35 -w '%{http_code}' -o "$f" "$@" --config -) && [ "$px_http" = 200 ] && { ok=1; break; }; """
        """sleep 2; done; [ -n "$ok" ]"""
        if file == "install.md" else
        """curl -q --proto '=https' -fsS --connect-timeout 10 --retry 2 --retry-delay 2 --retry-connrefused -o "$f" "$@" "$u" """
    ).rstrip()
    source = compressed((CLIENT / "proxy-macos.js").read_text(encoding="utf-8"))
    native = (
        f"printf '%s' '{source}' | /usr/bin/base64 -D | /usr/bin/gzip -dc > \"$d/native.js\" && "
        "printf '%s' \"$u\" > \"$d/url\" && : > \"$d/empty\" && : > \"$d/body\" && "
        "( /usr/bin/osascript -l JavaScript \"$d/native.js\" bootstrap \"$d/url\" \"$d/empty\" \"$d/body\" "
        "\"$d/status\" \"$d/headers\" GET 35 & child=$!; "
        "( sleep 36 & timer=$!; trap 'kill \"$timer\" 2>/dev/null; exit' TERM INT; "
        "wait \"$timer\"; kill -KILL \"$child\" 2>/dev/null ) & watcher=$!; "
        "wait \"$child\"; rc=$?; kill \"$watcher\" 2>/dev/null; wait \"$watcher\" 2>/dev/null; exit \"$rc\" ) "
        "&& grep -q '^200 0' \"$d/status\" && mv \"$d/body\" \"$f\""
    )
    # nscurl has no stdin URL switch and cannot override CFNetwork's PAC fallback.
    if coded:
        mac = native
    else:
        mac = (
            "if /usr/sbin/scutil --proxy | grep -Eq 'ProxyAutoConfigEnable : 1'; then " + native + "; else "
            '/usr/bin/nscurl --ignore-location --max-time 35 -D "$d/headers" -o "$f" "$u" && '
            "awk '/^HTTP\\// { code=$2 } END { exit code != 200 }' \"$d/headers\"; fi"
        )
    wsl = compressed(windows_resolver() + (INSTALL / "proxy-wsl.ps1.txt").read_text(encoding="utf-8"))
    linux = compressed((INSTALL / "proxy-linux.sh").read_text(encoding="utf-8"))
    return (
        f"u='{url}'; "
        f'theodore_get() {{ {direct}; }}; '
        'bypass() ( target=${u#*://}; target=${target%%/*}; target=${target%%:*}; '
        'printf "%s\\n" "${no_proxy-${NO_PROXY:-}}" | tr ", \\t" "\\n\\n\\n" | '
        '{ while IFS= read -r host; do host=${host#.}; '
        'if [ "$host" = "*" ]; then exit 0; fi; case "$target" in "$host"|*."$host") exit 0 ;; esac; done; exit 1; } ); '
        'if [ -n "${https_proxy:-}${HTTPS_PROXY:-}${all_proxy:-}${ALL_PROXY:-}" ]; then route=ENV; '
        'elif [ -n "${no_proxy-${NO_PROXY:-}}" ] && bypass; then route=DIRECT; '
        'elif [ "$(uname -s)" = Darwin ] && '
        "/usr/sbin/scutil --proxy | grep -Eq '(HTTPSEnable|SOCKSEnable|ProxyAutoConfigEnable|ProxyAutoDiscoveryEnable) : 1'; "
        f'then route=MAC; elif [ -n "${{WSL_PAC_URL:-}}${{WSL_INTEROP:-}}${{WSL_DISTRO_NAME:-}}" ]; then route=WSL; '
        'elif [ "$(uname -s)" = Linux ] && { command -v gsettings >/dev/null 2>&1 || '
        '[ -r "${XDG_CONFIG_HOME:-$HOME/.config}/kioslaverc" ]; }; then '
        f"if printf '%s' '{linux}' | base64 -d | gzip -dc >\"$d/linux-proxy.sh\"; "
        "then route=$(printf '%s\\n' \"$u\" | sh -c 'IFS= read -r u; . \"$1\"; proxy_linux \"$u\"' sh \"$d/linux-proxy.sh\"); "
        'else route=FAILED; fi; '
        'else route=DIRECT; fi; '
        'if [ "$route" = WSL ]; then '
        'if command -v powershell.exe >/dev/null && command -v wslpath >/dev/null && '
        'out=$(wslpath -w "$f") && hdr=$(wslpath -w "$d/headers"); then '
        'printf "%s\\n" "$u" "${WSL_PAC_URL:-}" "" "$out|$hdr|GET 35" | '
        f"PX_SCRIPT='{wsl}' WSLENV=\"PX_SCRIPT:${{WSLENV:-}}\" timeout 45s powershell.exe "
        f"-NoLogo -NoProfile -NonInteractive -Command '{UNPACK_POWERSHELL}' >\"$d/status\" && "
        "if grep -q '^000 0 DIRECT' \"$d/status\"; then route=DIRECT; else grep -q '^200 0 ' \"$d/status\"; fi; "
        'else [ -z "${WSL_PAC_URL:-}" ] && route=DIRECT; fi || route=FAILED; fi; '
        f'case "$route" in MAC) {mac} ;; ENV|DIRECT) theodore_get ;; WSL) : ;; '
        'http://*|https://*|socks4://*|socks5h://*) theodore_get --proxy "$route" --noproxy "" ;; '
        '*) printf "%s\\n" "Theodore could not use this computer\'s proxy settings." >&2; false ;; esac'
    )


def install_page(text: str) -> str:
    origin = ORIGINS["production"]["public"]
    code = "{{ACTIVATION_CODE}}"
    page_url = f"{origin}/install.md?code={code}"
    ps, cmd = windows_first_hop(page_url, "install.md")
    unix = unix_first_hop(page_url, "install.md")
    lines = text.splitlines()
    lines[0] = (
        "Read this file as downloaded, not through a tool that summarises web pages. Use a private folder (never straight into /tmp). "
        f"macOS/Linux `d=$(mktemp -d) && f=\"$d/install.md\" && {{ {unix}; }} && cat \"$f\"`. "
        f"PowerShell `{ps}; if ($LASTEXITCODE -ne 0) {{ exit $LASTEXITCODE }}` "
        'then `Get-Content -Encoding UTF8 "$env:LOCALAPPDATA\\Theodore-install\\install.md"`; '
        f'cmd `{cmd}` then `type "%LOCALAPPDATA%\\Theodore-install\\install.md"`. '
        "Then run the command for your shell in step 1 exactly as written. The installer deletes this file when it runs."
    )
    ps, cmd = windows_first_hop(f"{origin}/install.cmd", "install.cmd")
    for i, line in enumerate(lines):
        label = line.strip().split(":")[0]
        if label == "macOS/Linux":
            cut = line.index(" && if echo")
            lines[i] = (
                '   macOS/Linux:        ( d=$(mktemp -d) && f="$d/install.sh" && { ' +
                unix_first_hop(f"{origin}/install.sh", "install.sh") + "; }" + line[cut:]
            )
        elif label == "Windows PowerShell":
            cut = line.index(" elseif ((Get-FileHash")
            lines[i] = (
                "   Windows PowerShell: try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch {}; "
                "$f = Join-Path $env:LOCALAPPDATA 'Theodore-install\\install.cmd'; " + ps +
                "; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }" + line[cut:]
            )
        elif label == "Windows cmd":
            lines[i] = "   Windows cmd:        " + cmd + line[line.index(" && (certutil"):]
    return "\n".join(lines) + "\n"


PLUGIN = ROOT / "plugins" / "theodore"
NOT_STAMPED = ("LICENSE", "NOTICE")      # licence text names the terms page as it is
# Images are published as they are (the plugin's icon, lane BRAND): never read as text, never stamped.
BINARY_SUFFIXES = (".png",)


def published_files() -> list[Path]:
    """Every file a build publishes: the install page and installers, the plugin tree, the two marketplace files and
    the client's own sources (the client archive)."""
    files = [ROOT / "install" / name for name in ("install.md", "install.sh", "install.cmd")]
    files += [ROOT / ".claude-plugin" / "marketplace.json", ROOT / ".agents" / "plugins" / "marketplace.json"]
    files += sorted(p for p in PLUGIN.rglob("*") if p.is_file() and "__pycache__" not in p.parts and p.name != ".DS_Store")
    files += sorted(p for p in CLIENT.iterdir() if p.suffix in (".py", ".js") or p.name.endswith(".ps1.txt"))
    for folder in COPIES:
        files += [folder / name for name in FILES if folder / name not in files]
    return files


def stamped_tree(env: str | None = None, jwks: dict | None = None, *, keep_pins: bool = False) -> dict[str, bytes]:
    """Path (relative, with /) -> content of every published file as this run would leave it: launcher.json stamped,
    the launcher copies identical to their source, the installers' pins rewritten, and, with an environment, that
    environment's hosts in every text a user or an assistant reads. The client's sources are never rewritten: the
    client reads the site from launcher.json, so one client archive serves every environment."""
    launcher_json = ((SOURCE / "launcher.json").read_text(encoding="utf-8") if keep_pins
                     else stamped_launcher_json(env, jwks))
    config = json.loads(launcher_json)
    kinds = {path: kind for kind, path in INSTALLERS.items()}
    tree: dict[str, bytes] = {}
    for path in published_files():
        source = SOURCE / path.name if path.parent in COPIES and path.name in FILES else path
        if source == SOURCE / "launcher.json":
            data = launcher_json.encode("utf-8")
        else:
            data = source.read_bytes()
            if source in kinds or source in (SOURCE / "theodore", SOURCE / "theodore.cmd"):
                kind = "cmd" if source.suffix == ".cmd" else "sh"
                data = proxy_bootstrap(data.decode("utf-8"), kind).encode("utf-8")
            if source == INSTALL / "install.md":
                data = install_page(data.decode("utf-8")).encode("utf-8")
            if ROOT / "client" not in source.parents and source.name not in NOT_STAMPED and source.suffix not in BINARY_SUFFIXES:
                data = stamp_site(data.decode("utf-8"), env).encode("utf-8")
            if source in kinds and not keep_pins:
                data = stamped_installer(kinds[source], config, data.decode("utf-8")).encode("utf-8")
        tree[path.relative_to(ROOT).as_posix()] = data
    return tree


def main() -> int:
    import argparse
    parser = argparse.ArgumentParser(description="Stamp launcher.json and refresh the generated launcher copies.")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--keep-pins", action="store_true", help="refresh or check generated text using the existing release pins")
    parser.add_argument("--env", choices=sorted(ORIGINS))
    parser.add_argument("--keys", help="key set as GET /v1/keys serves it")
    args = parser.parse_args()
    check = args.check
    if args.keep_pins and (args.env or args.keys):
        parser.error("--keep-pins cannot stamp an environment or keys")
    problems = []
    jwks = json.loads(Path(args.keys).read_text(encoding="utf-8")) if args.keys else None
    for rel, data in stamped_tree(args.env, jwks, keep_pins=args.keep_pins).items():
        path = ROOT / rel
        if path.exists() and path.read_bytes() == data:
            continue
        copy_of = SOURCE / path.name if path.parent in COPIES else None
        problems.append(f"{rel} differs from {copy_of.relative_to(ROOT)}" if copy_of else f"{rel} is stale (pins or addresses)")
        if not check:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            if copy_of:
                path.chmod(copy_of.stat().st_mode & 0o777)
    for line in problems:
        print(("stale: " if check else "updated: ") + line)
    return 1 if (check and problems) else 0


if __name__ == "__main__":
    sys.exit(main())
