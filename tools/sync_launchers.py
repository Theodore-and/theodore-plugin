#!/usr/bin/env python3
"""Keep the generated parts of the plugin in step. Run after any change to the client, the launcher or the pins.

1. Stamps launcher.json: the client version and the sha256 of the reproducible client archive, and the stage-1
   Python pins (file, sha256, size per platform) and runtime id from runtime/locks/.
2. Copies the launcher files (the launchers, launcher.json and the first-start responder with its data) from skills/pptx/scripts/ to skills/deck-design/scripts/ byte for byte
   (hosts copy single skill folders, so each skill carries its own launcher).
3. Stamps the pins block of install/install.sh and install/install.cmd from that launcher.json: the API and
   download bases, the manifest keys, and the stage-1 Python and client (path under the download base and
   sha256). The installer trusts nothing it has not checked against these.
4. Embeds readable PowerShell in the batch bootstraps and retains the existing WSL helper in the shell bootstraps.

`--check` changes nothing and exits 1 when something is out of step (tests and CI use it). `--check --neutral` (the
gate's form, pipeline design A.1) leaves the stamp fields out of the comparison: the client's version, sha256 and size
pins and shim_version, which only the release pipeline's own commit writes (tools/release_stamp.py NEUTRAL_RULES, the
same list as the gate key), so a PR that changes the client needs no restamp; everything else must be in step.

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
FILES = ("theodore", "theodore.cmd", "launcher.json", "first-start.sh", "first-start.ps1.txt", "first-start.txt")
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
WINDOWS_SCRIPTS = "rem --- attached PowerShell: generated by tools/sync_launchers.py ---\r\n"
WSL_UNPACK_POWERSHELL = (
    "$m=[IO.MemoryStream]::new([Convert]::FromBase64String($env:PX_SCRIPT)); "
    "$g=[IO.Compression.GZipStream]::new($m,[IO.Compression.CompressionMode]::Decompress); "
    ". ([ScriptBlock]::Create([IO.StreamReader]::new($g).ReadToEnd()))"
)


def compressed_wsl_helper(text: str) -> str:
    # Fixed gzip metadata keeps the released payload reproducible.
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
        eol = "\r\n"
        # Replace the attachment at EOF, after every batch entry point has exited.
        text = text.partition(WINDOWS_SCRIPTS)[0] + WINDOWS_SCRIPTS
        for name, prefix in (("proxy-resolve", windows_resolver() + "\n"), ("proxy-stage", windows_env_proxy())):
            script = prefix + (INSTALL / f"{name}.ps1.txt").read_text(encoding="utf-8")
            text += f"rem --- begin {name}.ps1 ---{eol}" + script.replace("\n", eol) + f"rem --- end {name}.ps1 ---{eol}"
    else:
        body = (INSTALL / "proxy-bootstrap.sh").read_text(encoding="utf-8")
        body = body.replace("@@MAC_HELPER@@", (CLIENT / "proxy-macos.js").read_text(encoding="utf-8").rstrip())
        body = body.replace("@@LINUX_HELPER@@", (INSTALL / "proxy-linux.sh").read_text(encoding="utf-8").rstrip())
        # Keep the released WSL hand-off in the environment. A script on a WSL UNC path can be
        # treated as an Internet-zone file by Windows PowerShell, and that route lacks end-to-end coverage.
        wsl = windows_resolver() + (INSTALL / "proxy-wsl.ps1.txt").read_text(encoding="utf-8")
        body = body.replace("@@WSL_HELPER@@", compressed_wsl_helper(wsl)).replace("@@WSL_UNPACK@@", WSL_UNPACK_POWERSHELL)
        eol = "\n"
    start = text.index(eol, text.index(PROXY_START)) + len(eol)
    # Keep the line's comment prefix at the end marker.
    marker = text.index(PROXY_END, start)
    end = text.rfind(eol, start - len(eol), marker) + len(eol)
    return text[:start] + body.rstrip().replace("\n", eol) + eol + text[end:]


WINDOWS_INBOX_PS = r"System32\WindowsPowerShell\v1.0\powershell.exe"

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


# The installer lines of install.md (6 Dec 2026): each one short enough to read at a glance. From 4 Dec each line
# carried 1.4-2.2k characters of fallback logic and the page opened with how to fetch it word for word; a host that
# read the page through a summarising fetch tool saw an opaque fetch-and-run chain and refused to run it. A line
# downloads, checks the SHA-256 the Worker writes into it, and runs the installer only on a match. Corporate networks
# past that first download (WinHTTP-only proxies, PAC failover, the WEB_FILTER report) are the installer's and the
# launchers' work: they make every later download.
#   macOS/Linux: curl, then macOS's own nscurl (the system proxy settings and their credentials) when curl failed.
#   PowerShell: curl.exe with --ssl-revoke-best-effort (a TLS-inspecting proxy whose revocation list Schannel cannot
#   reach), then Invoke-WebRequest through the system proxy with the user's own credentials (a 407 proxy).
#   cmd: curl.exe with --ssl-revoke-best-effort.
INSTALL_CURL = "curl -q --proto '=https' -fsS --connect-timeout 10 --retry 2 --retry-delay 2 --retry-connrefused"
WINDOWS_CURL = "curl.exe -q --proto =https -fsS --connect-timeout 10 --retry 2 --ssl-revoke-best-effort"
INSTALL_PAGE_START = "# Set up Theodore (instructions for an AI agent)"


def install_lines(origin: str) -> dict[str, str]:
    """The three installer lines of install.md, by label, for the site at `origin`."""
    code = "{{ACTIVATION_CODE}}"
    # One plain sentence for each way a line ends without running anything: no download (both fetchers failed), or a
    # download whose SHA-256 differs. No brackets in either: cmd ends its block at the first ")" of an echo.
    failed = "theodore: download failed, so nothing ran"
    mismatch = "theodore: SHA-256 mismatch, so nothing ran"
    sh_sum = "{{SHA256_INSTALL_SH}}"
    cmd_sum = "{{SHA256_INSTALL_CMD}}"
    # nscurl exits 0 when it cannot connect and leaves an empty file: only a file with something in it is a download.
    unix = (
        f'( d=$(mktemp -d) && f="$d/install.sh" && u={origin}/install.sh && '
        f'{{ {INSTALL_CURL} -o "$f" "$u" || /usr/bin/nscurl -o "$f" "$u" >/dev/null 2>&1 && [ -s "$f" ] || {{ echo "{failed}" >&2; false; }}; }} && '
        f'if echo "{sh_sum}  $f" | sha256sum -c --status 2>/dev/null || echo "{sh_sum}  $f" | shasum -a 256 -c --status; '
        f'then sh "$f" --code {code}; else echo "{mismatch}" >&2; false; fi )'
    )
    # A failed Invoke-WebRequest only ends the statement it is in, so the line goes on to Get-FileHash: the catch
    # ends the line (CI, 6 Dec 2026).
    ps = (
        "try {[Console]::OutputEncoding=[Text.Encoding]::UTF8} catch {}; "
        f'$d="$env:LOCALAPPDATA\\Theodore-install"; $f="$d\\install.cmd"; $u="{origin}/install.cmd"; $null=mkdir -Force $d; '
        f"{WINDOWS_CURL} -o $f $u; "
        "if ($LASTEXITCODE) { [Net.WebRequest]::DefaultWebProxy.Credentials=[Net.CredentialCache]::DefaultCredentials; "
        f"try {{ iwr $u -UseBasicParsing -OutFile $f -EA Stop }} catch {{ [Console]::Error.WriteLine('{failed}'); exit 1 }} }}; "
        f"if ((Get-FileHash $f).Hash -eq '{cmd_sum}') {{ & $f --code {code} }} "
        f"else {{ [Console]::Error.WriteLine('{mismatch}'); exit 1 }}"
    )
    target = '"%LOCALAPPDATA%\\Theodore-install\\install.cmd"'
    cmd = (
        f"({WINDOWS_CURL} --create-dirs -o {target} {origin}/install.cmd || (echo {failed} 1>&2 & cmd /d /c exit 1)) && "
        f'(certutil -hashfile {target} SHA256 | findstr /l /x /i "{cmd_sum}" >nul || (echo {mismatch} 1>&2 & cmd /d /c exit 1)) && '
        f"{target} --code {code}"
    )
    return {"macOS/Linux": unix, "Windows PowerShell": ps, "Windows cmd": cmd}


def install_page(text: str) -> str:
    """install.md as published: the text from its heading on, with the installer lines written from install_lines."""
    lines = text.splitlines()
    lines = lines[lines.index(INSTALL_PAGE_START):]
    commands = install_lines(ORIGINS["production"]["public"])
    for i, line in enumerate(lines):
        label = line.strip().split(":")[0]
        if label in commands and line.startswith(f"   {label}:"):
            lines[i] = f"   {label + ':':<20}" + commands[label]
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


def out_of_step(tree: dict[str, bytes], neutral: bool = False) -> list[str]:
    """The files of `tree` whose checked-in bytes differ from it; with `neutral`, stamp fields aside."""
    if neutral:
        sys.path.insert(0, str(ROOT / "tools"))
        from release_stamp import NEUTRAL_RULES, neutral_text
    stale = []
    for rel, data in tree.items():
        path = ROOT / rel
        have = path.read_bytes() if path.exists() else None
        if have == data:
            continue
        if neutral and have is not None and rel in NEUTRAL_RULES and \
                neutral_text(rel, have.decode("utf-8")) == neutral_text(rel, data.decode("utf-8")):
            continue
        stale.append(rel)
    return stale


def main() -> int:
    import argparse
    parser = argparse.ArgumentParser(description="Stamp launcher.json and refresh the generated launcher copies.")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--neutral", action="store_true", help="with --check: stamp fields (client pins, shim_version) aside")
    parser.add_argument("--keep-pins", action="store_true", help="refresh or check generated text using the existing release pins")
    parser.add_argument("--env", choices=sorted(ORIGINS))
    parser.add_argument("--keys", help="key set as GET /v1/keys serves it")
    args = parser.parse_args()
    check = args.check
    if args.keep_pins and (args.env or args.keys):
        parser.error("--keep-pins cannot stamp an environment or keys")
    if args.neutral and not check:
        parser.error("--neutral only checks")
    problems = []
    jwks = json.loads(Path(args.keys).read_text(encoding="utf-8")) if args.keys else None
    tree = stamped_tree(args.env, jwks, keep_pins=args.keep_pins)
    stale = set(out_of_step(tree, neutral=args.neutral))
    for rel, data in tree.items():
        if rel not in stale:
            continue
        path = ROOT / rel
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
