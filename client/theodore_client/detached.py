"""The relay core.start_hidden starts through WMI on Windows when the caller's job object would end what it starts.

Run as a file (`python -I detached.py <spec>`), never imported by the client: standard library only. WMI's service
creates this process, so it is in no job of the caller's, and hosts its console in conhost --headless: no window. It
reads the spec the caller wrote (the command, its folder, its variables and its log files) and deletes it, starts the
command with a hidden console of its own and a process group of its own, as core.start_hidden does directly where
breaking away is allowed, writes that process's number beside the spec (<spec>.pid), and ends."""

import json
import os
import subprocess
import sys

HIDDEN_PROCESS_GROUP = 0x08000000 | 0x00000200        # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP


def main(spec_path: str) -> int:
    with open(spec_path, encoding="utf-8") as handle:
        spec = json.load(handle)
    os.unlink(spec_path)                                # it carries the caller's variables: never left behind
    opened: dict = {}

    def stream(path):
        if not path:
            return subprocess.DEVNULL
        if path not in opened:
            opened[path] = open(path, "ab")
        return opened[path]

    try:
        child = subprocess.Popen(spec["command"], creationflags=HIDDEN_PROCESS_GROUP, stdin=subprocess.DEVNULL,
                                 stdout=stream(spec.get("stdout")), stderr=stream(spec.get("stderr")),
                                 cwd=spec["cwd"], env=spec["env"])
    finally:
        for handle in opened.values():
            handle.close()
    answer = os.path.splitext(spec_path)[0] + ".pid"
    with open(answer + ".tmp", "w", encoding="ascii") as handle:
        handle.write(str(child.pid))
    os.replace(answer + ".tmp", answer)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
