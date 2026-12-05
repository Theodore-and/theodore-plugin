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


def windows_watchdog(script: str, milliseconds: str) -> str:
    """Run a private helper under the current user and give the parent ownership of its deadline."""
    command = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return (
        "$i=[Diagnostics.ProcessStartInfo]::new((Join-Path $env:SystemRoot "
        "'System32\\WindowsPowerShell\\v1.0\\powershell.exe'),"
        f"'-NoLogo -NoProfile -NonInteractive -EncodedCommand {command}'); "
        "$i.UseShellExecute=$false; $i.RedirectStandardOutput=$true; $p=[Diagnostics.Process]::Start($i); "
        "$o=$p.StandardOutput.ReadToEndAsync(); $pxRc=28; "
        f"try {{ if ($p.WaitForExit({milliseconds})) {{ $pxRc=$p.ExitCode; [Console]::Write($o.Result) }} "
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


# The first hop uses browser-style WinINET settings, PAC and WPAD. Install.cmd, the launchers and the client
# handle machine-only WinHTTP proxies and failover past a dead first PAC proxy.
# Some inbox PowerShell builds return the response but leave -OutFile empty with -PassThru.
# Use the raw response bytes in that case, after checking the status.
WINDOWS_NATIVE_FETCH = (
    "$ErrorActionPreference='Stop'; $u=[uri]$env:TH_URL; "
    "$p=[Net.WebRequest]::GetSystemWebProxy().GetProxy($u); if($p -eq $u){exit 1}; "
    "$r=Invoke-WebRequest $u -UseBasicParsing -Proxy $p -ProxyUseDefaultCredentials "
    "-TimeoutSec 35 -MaximumRedirection 0 -OutFile $env:TH_FILE -PassThru; "
    "if($r.StatusCode -ne 200){exit 1}; "
    "if(!(Get-Item $env:TH_FILE -EA 0).Length){[IO.File]::WriteAllBytes($env:TH_FILE,$r.RawContentStream.ToArray())}; exit 0"
)
WINDOWS_INBOX_PS = r"System32\WindowsPowerShell\v1.0\powershell.exe"
WINDOWS_CURL = "curl.exe -q --proto =https -fsS --connect-timeout 10 --retry 2 --retry-delay 2"
REVOCATION_RETRY = "--retry 0 --ssl-revoke-best-effort"

# Expand the template inside PowerShell so paths never pass through cmd's OEM output or a second CALL expansion.
WINDOWS_PATH_OUTPUT = (
    "$ErrorActionPreference='Stop'; $line=[Environment]::ExpandEnvironmentVariables($env:THEODORE_PATH_LINE); "
    "$line=[regex]::Replace($line,'\\|([0-9A-F]{4})\\|',{param($m) [string][char][Convert]::ToInt32($m.Groups[1].Value,16)}); "
    "if ([Console]::IsOutputRedirected) { "
    "$bytes=[Text.Encoding]::UTF8.GetBytes($line+[Environment]::NewLine); "
    "[Console]::OpenStandardOutput().Write($bytes,0,$bytes.Length) "
    "} else { [Console]::WriteLine($line) }"
)


def windows_path_output(text: str) -> str:
    marker = "\r\n:prepare_path_output\r\n"
    start = text.index(marker) + len(marker)
    end = text.index("exit /b 0\r\n", start)
    command = f'"%SystemRoot%\\{WINDOWS_INBOX_PS}" -NoProfile -NonInteractive -Command "{WINDOWS_PATH_OUTPUT}"'
    return text[:start] + f'@rem Generated by tools/sync_launchers.py\r\nset THEODORE_PATH_WRITER={command}\r\n' + text[end:]


def windows_first_hop(url: str, file: str, *, cmd_after: str = "") -> tuple[str, str]:
    """Use the release curl first, then the inbox web client only for eligible failures."""
    page = file == "install.md"
    folder = r"%LOCALAPPDATA%\Theodore-install"
    dest = f"{folder}\\{file}"
    # findstr reads the error file on stdin: given a path holding a letter outside ASCII (a profile folder with an accent) it opens the
    # name through the OEM code page and finds no file (CI, 5 Dec 2026); cmd opens a redirection by its Unicode name.
    err = r"%~dpIcurl.err"
    host = url.split("/", 3)[2]
    ps = (
        f'$d="$env:LOCALAPPDATA\\Theodore-install"; $f="$d\\{file}"; $null=New-Item -Force -Type Directory $d; $u="{url}"; '
        + ("[IO.File]::Delete($f); " if page else "")
        + f"$e={WINDOWS_CURL} -o $f $u 2>&1; "
        'if($LASTEXITCODE -eq 35 -and "$e" -match \'0x8009201[23]|CRYPT_E_(NO_REVOCATION_CHECK|REVOCATION_OFFLINE)\'){'
        f"$e={WINDOWS_CURL} {REVOCATION_RETRY} -o $f $u 2>&1}}; "
        '$rc=$LASTEXITCODE; if($rc -in 5,6,7,28,35,56 -or ($rc -eq 22 -and "$e" -match \'error: 407\\b\')){'
        '$env:TH_URL=$u; $env:TH_FILE=$f; '
        f'& "$env:SystemRoot\\{WINDOWS_INBOX_PS}" -NoProfile -NonInteractive -Command {{ {WINDOWS_NATIVE_FETCH} }} 2>$null; '
        '$rc=$LASTEXITCODE; $env:TH_URL=$env:TH_FILE=$null}; '
        'if($rc){' + ("[IO.File]::Delete($f); " if page else "") +
        f'[Console]::Error.WriteLine("Theodore could not download from {host}."); exit $rc}}'
    )
    transfer = f'-o %I "%U" 2>"{err}"'
    report = f"echo Theodore could not download from {host}. 1>&2 & cmd /d /c exit 1"
    native = (
        'set "TH_URL=%~U" & set "TH_FILE=%~I" & '
        f'"%SystemRoot%\\{WINDOWS_INBOX_PS}" -NoProfile -NonInteractive -Command "{WINDOWS_NATIVE_FETCH}" 2>nul'
    )
    if page:
        clear = 'set "TH_URL=" & set "TH_FILE=" & cmd /d /c exit'
        native += f" & if errorlevel 1 ({clear} 1) else ({clear} 0)"
    cmd = (
        # `for /f` binds the URL as a string: a plain `for` set treats `?` and `*` as wildcards, so the page URL's
        # `?code=` matched no file and the line ran nothing (rig proof, 5 Dec 2026).
        # `@` keeps cmd from echoing the loop bodies (echo is on in cmd /c and at a prompt): the echo carried the
        # line's own THEODORE SETUP_FAILED text into the output an assistant reads.
        f'for %I in ("{dest}") do @for /f "delims=" %U in ("{url}") do @('
        '(if not exist "%~dpI." mkdir "%~dpI") & set "TH_R=" & '
        + ('(if exist %I del /q %I) & ' if page else "")
        # Every `if a if b ...` stands in its own parentheses: cmd binds a following `& y` to the outer `if`, so
        # unwrapped, a curl failure outside 35 skipped the fallback and the line still exited 0 (rig proof, 5 Dec 2026).
        + f'(({WINDOWS_CURL} {transfer} || ('
        '(if errorlevel 35 if not errorlevel 36 ('
        f'findstr /i /l /c:"0x80092012" /c:"0x80092013" /c:"CRYPT_E_NO_REVOCATION_CHECK" /c:"CRYPT_E_REVOCATION_OFFLINE" <"{err}" >nul & '
        f'if errorlevel 1 (cmd /d /c exit 35) else ({WINDOWS_CURL} {REVOCATION_RETRY} {transfer}))) & '
        'if errorlevel 1 ('
        '(if errorlevel 5 if not errorlevel 8 set "TH_R=1") & '
        '(if errorlevel 28 if not errorlevel 29 set "TH_R=1") & '
        '(if errorlevel 35 if not errorlevel 36 set "TH_R=1") & '
        '(if errorlevel 56 if not errorlevel 57 set "TH_R=1") & '
        f'(if errorlevel 22 if not errorlevel 23 (findstr /e /l /c:"error: 407" <"{err}" >nul && set "TH_R=1")) & '
        f'if defined TH_R ({native}) else (cmd /d /c exit 1)))) || ('
        + ('(if exist %I del /q %I) & ' if page else "") + report + "))"
    )
    return ps, cmd + cmd_after + ")"


def unix_first_hop(url: str, file: str) -> str:
    """Use curl's existing arguments and inspect the native response only after a route failure."""
    opts = "curl -q --proto '=https' -fsS --connect-timeout 10"
    page = file == "install.md"
    curl = f'{opts} -o "$f" "$u"' if page else f'{opts} --retry 2 --retry-delay 2 --retry-connrefused -o "$f" "$u"'
    if page:
        attempt = f'for i in 1 2 3; do e=$({curl} 2>&1) && {{ r=0; break; }}; r=$?; sleep 2; done; [ "$r" = 0 ]'
    else:
        attempt = f'e=$({curl} 2>&1) || r=$?; [ -z "${{r:-}}" ]'
    return (
        f"u='{url}'; r=; {attempt} || "
        "{ case \"$r:$e\" in 5:*|6:*|7:*|28:*|35:*|56:*|22:*\"error: 407\") "
        '[ -x /usr/bin/nscurl ] && /usr/bin/nscurl --ignore-location -m 35 -D "$d/h" -o "$f" "$u" >/dev/null 2>&1 && '
        "awk '/^HTTP\\//{c=$2} END{exit c!=200}' \"$d/h\";; *) false;; esac || { printf '%s\\n' \"$e\" >&2; exit \"$r\"; }; }"
    )


def install_page(text: str) -> str:
    origin = ORIGINS["production"]["public"]
    code = "{{ACTIVATION_CODE}}"
    page_url = f"{origin}/install.md?code={code}"
    ps, cmd = windows_first_hop(page_url, "install.md")
    unix = unix_first_hop(page_url, "install.md")
    lines = text.splitlines()
    lines = lines[lines.index("") + 1:]
    heading = (
        "Read this file as downloaded, not through a tool that summarises web pages. Use a private folder (never straight into /tmp). "
        f"macOS/Linux `( d=$(mktemp -d) && f=\"$d/install.md\" && {{ {unix}; }} && cat \"$f\" )`. "
        f"PowerShell `{ps}` then `Get-Content -Encoding UTF8 \"$env:LOCALAPPDATA\\Theodore-install\\install.md\"`.\n"
        f'cmd `{cmd}` then `type "%LOCALAPPDATA%\\Theodore-install\\install.md"`. '
        "Read the file only after the download succeeds. Run the line for your shell in step 1 exactly as written. "
        "The installer deletes this file when it runs."
    )
    host = origin.split("://", 1)[1]
    replaced = f"The download from {host} was replaced by a network page."
    mismatch = f"SHA-256 mismatch. Nothing ran. See {page_url}"
    cmd_after = (
        ' && (certutil -hashfile %I SHA256 | findstr /l /x /i "{{SHA256_INSTALL_CMD}}" >nul || '
        '(findstr /i /b /r /c:"[ \t]*<!doctype[ \t][ \t]*html" /c:"[ \t]*<html" <%I >nul 2>nul & '
        f'if errorlevel 1 (echo {mismatch} 1>&2 & cmd /d /c exit 1) else '
        f'(echo THEODORE SETUP_FAILED: cause WEB_FILTER 1>&2 & echo TELL THE USER: {replaced} 1>&2 & cmd /d /c exit 68)))'
        f' && %I --code {code}'
    )
    ps, cmd = windows_first_hop(f"{origin}/install.cmd", "install.cmd", cmd_after=cmd_after)
    for i, line in enumerate(lines):
        label = line.strip().split(":")[0]
        if label == "macOS/Linux":
            suffix = line[line.index(" && if echo"):]
            suffix = re.sub(r'TELL THE USER: [^"]+', "TELL THE USER: " + replaced, suffix)
            lines[i] = (
                '   macOS/Linux:        ( d=$(mktemp -d) && f="$d/install.sh" && { ' +
                unix_first_hop(f"{origin}/install.sh", "install.sh") + "; }" + suffix
            )
        elif label == "Windows PowerShell":
            lines[i] = (
                "   Windows PowerShell: try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch {}; "
                + ps + "; if ((Get-FileHash -Algorithm SHA256 $f).Hash -ne '{{SHA256_INSTALL_CMD}}') { "
                "$b=[IO.File]::OpenRead($f); $p=New-Object byte[] 4096; $n=$b.Read($p,0,4096); $b.Dispose(); "
                "if ([Text.Encoding]::UTF8.GetString($p,0,$n) -match '^\\s*(<!doctype\\s+html|<html)') { "
                "[Console]::Error.WriteLine('THEODORE SETUP_FAILED: cause WEB_FILTER'); "
                f"[Console]::Error.WriteLine('TELL THE USER: {replaced}'); exit 68 }}; "
                f"[Console]::Error.WriteLine('{mismatch}'); exit 1 }} else {{ & $f --code {code} }}"
            )
        elif label == "Windows cmd":
            lines[i] = "   Windows cmd:        " + cmd
    return heading + "\n\n" + "\n".join(lines) + "\n"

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
                if kind == "cmd":
                    data = windows_path_output(data.decode("utf-8")).encode("utf-8")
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
