# Theodore on a managed network: for IT administrators

Theodore is business presentation software. It gives the AI assistant your organisation already uses (Claude or
ChatGPT) a consulting method and a PowerPoint engine that runs on the person's own computer. Theodore hosts no AI model
and no chat; the assistant stays the one your organisation has already approved.

If a colleague sent you this page, your web filter or firewall is probably blocking Theodore's domain because it is
uncategorised (for example Zscaler's "Miscellaneous or Unknown"). Allowing the hosts below takes a few minutes.

## 1. Allow these hosts

HTTPS on port 443 only. The simplest rule is **`theodoreand.ai` and `*.theodoreand.ai`**.

| Host | Reached by | What for |
| --- | --- | --- |
| `theodoreand.ai` | the person's browser, and the assistant during set-up | sign-up and sign-in, the set-up page (`install.md`) and the installers, the catalogue Claude Code installs Theodore from |
| `api.theodoreand.ai` | Theodore on the computer | signing the computer in, the licence, update checks, the design guidance (fetched each time it is used, never stored), the engine and its asset packs |
| `dl.theodoreand.ai` | Theodore on the computer | Theodore's runtime, its client and their updates |
| `github.com`, `raw.githubusercontent.com` | the assistant | this public repository, from which Claude can add Theodore's plugin; Git for Windows' PortableGit, only on Windows when the computer has no Git and `dl.theodoreand.ai` does not answer |

`mcp.theodoreand.ai` (inside the wildcard) is reached by Claude's and ChatGPT's own servers when Theodore is added to
them as a connector, not by members' computers.

Nothing else: no other port and no inbound connection. Theodore's processes on the computer talk to each other only
through a local socket or named pipe, or 127.0.0.1.

## 2. If your filter blocks by category

Some vendors have not categorised Theodore's domains yet. Either put the hosts above in an allowed custom category,
or ask your vendor to recategorise them.

**Category to request: Business / Information Technology (business software).** Please not a generative-AI or "AI and
ML applications" category: Theodore hosts no model and no chat.

Where a customer of each vendor asks for it:

| Vendor | Allow now | Recategorisation request |
| --- | --- | --- |
| Zscaler (ZIA) | a custom URL category, allowed in URL Filtering | [Site Review](https://sitereview.zscaler.com), from a computer that goes through Zscaler |
| Netskope | a custom category, allowed in your policy | the console's "Report miscategorization" |
| Palo Alto Networks | a custom URL category, or the allow list | [Test A Site](https://urlfiltering.paloaltonetworks.com), "Request Change" |
| Broadcom / Symantec | local policy (allow) | [Site Review](https://sitereview.bluecoat.com) |
| Forcepoint | an unfiltered URL | [Site Lookup](https://support.forcepoint.com/s/site-lookup) |
| Cisco Umbrella / Secure Access | a destination list (allow) | [Talos](https://talosintelligence.com/reputation_center/web_categorization) |
| Fortinet | a static URL filter (allow) | [FortiGuard](https://www.fortiguard.com/webfilter), "Request a Review" |
| Check Point | a custom site object, allowed | [URL categorization](https://usercenter.checkpoint.com/ucapps/urlcat/) |
| Trellix / Skyhigh | an allow list | [URL feedback](https://urlfeedback.skyhigh.cloud) |
| Sophos | a website exception | [Intelix](https://intelix.sophos.com) |

## 3. TLS inspection and proxies

TLS inspection is supported. Theodore checks every HTTPS certificate against the operating system's own store (the
Windows certificate store, the macOS keychain, the system bundle on Linux), so the root certificate your inspection
uses is trusted once it is deployed there, as it already is for browsers. Certificate checks are never turned off.

Everything Theodore downloads is also checked against SHA-256 values pinned in the plugin and against manifests signed
with Ed25519 keys pinned in the same file, so inspection cannot change what is installed.

Proxies: the `HTTPS_PROXY`, `HTTP_PROXY` and `NO_PROXY` environment variables are used everywhere. A transparent
tunnel (for example Zscaler Client Connector in tunnel mode) needs nothing more. A proxy that is set only through a PAC
file is not read by the installer: set `HTTPS_PROXY` for the user, or let the hosts above through directly.

## 4. What Theodore sends and stores

- Decks, files, file names, folder paths and renders stay on the computer. They are never sent.
- Theodore's servers hold the account (email address; a name and company if given), the computers signed in to it,
  the licence, the preferences the person asks Theodore to keep, bug reports (cleaned of home-folder paths, email
  addresses, file names and long tokens) and counts of how Theodore is used.
- In full: [security](https://theodoreand.ai/security), [privacy](https://theodoreand.ai/privacy), and the
  [fetch and send tables](../plugins/theodore/README.md) of this repository.

## 5. A message a blocked person can send to IT

> Hello, I would like to use Theodore, business presentation software that works with our approved AI assistant to
> build PowerPoint decks on my laptop. Our web filter blocks its domain as uncategorised. Could you allow
> theodoreand.ai and *.theodoreand.ai (HTTPS, port 443), or ask our filter vendor to categorise it as Business /
> Information Technology? The hosts, TLS inspection and what it sends are described here:
> https://github.com/Theodore-and/theodore-plugin/blob/main/docs/IT-ADMINS.md

Questions: support@theodoreand.ai. Security reports: security@theodoreand.ai.
