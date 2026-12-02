# Where these locks come from

`requirements.txt`, `package.json` and `package-lock.json` are byte-identical copies of the engine's open-source
dependency locks. They list only open-source packages. They are copied, never edited here: a change is made in
the engine's source repository and copied again, and the runtime id (see `../build/README.md`) changes with it.

| File | sha256 |
| --- | --- |
| `requirements.txt` | `95b65682e2560cc7a489c2b58fbc723456576cdfbeb1dfedc717f3b695905285` |
| `package.json` | `b187177690c5bcd9d7ffd5ec81a7bf462d966d5a037ea3554e3e2fddd6bdc0b2` |
| `package-lock.json` | `c02165d7c4d586fab76aba6d1b2ad5303354310a2951db7bddcf700bca4b8a79` |

Source commit: `37fb36924a3dae336e0d96085922e7a4c932dbcf` (2026-12-02, engine 1.0.0-rc.45: the engine needs Node 24.22 or
later, `engines` in package.json and package-lock.json; no package changed since `d7da0a9f`). The commit that lands on the
engine's main line may carry another id; the three files' bytes are what counts.

`runtime-extra.txt` (packages the runtime adds: the PDF rasteriser and the system-certificate TLS helper) and
`versions.json` (Python and Node pins, recipe version) are maintained in this repository.

`tests/test_repo.py` checks the three hashes above against the files, so a drift is visible.
