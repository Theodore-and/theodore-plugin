"""Asset packs installed side by side (TR-57T6XK, TR-RVNQ7R; macOS, client 0.5.13, 3 Dec 2026).

The background packs job failed with "FileNotFoundError: [Errno 2] No such file or directory: '<path>' -> '<path>'"
(a rename; the report's redacted form is '[path][text][path]'), filed as INTERNAL. Two installers of one pack (two packs
jobs, which commands at once each started on finding none running) wrote the same staging file and unpacked into the same
folder, and the one that finished second found its file renamed away by the first.

- One installer per pack at a time: the one that waited finds the pack installed and returns.
- A file removed by anything else while a pack installs costs one fresh download, then a status; never an internal error.
- One packs job at a time: the look for a running job and the start are one step.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # also when run as tests.<module>
from support import CLIENT_DIR, pack_zip  # noqa: E402

sys.path.insert(0, str(CLIENT_DIR))
from theodore_client import core, install  # noqa: E402
from theodore_client.core import Status  # noqa: E402

PACK = pack_zip("icons", "1.0.0")
ENTRY = {"id": "icons", "version": "1.0.0", "sha256": hashlib.sha256(PACK).hexdigest(), "size": len(PACK)}


class PackHome(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="theodore-test-packs-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        patcher = mock.patch.dict(os.environ, {"THEODORE_HOME": str(self.tmp / "home")})
        patcher.start()
        self.addCleanup(patcher.stop)
        saved = core._HOME                         # noqa: SLF001
        core._HOME = None                          # noqa: SLF001
        self.addCleanup(setattr, core, "_HOME", saved)
        core.home().ensure()
        for target, value in ((install.credentials, "load"), (install.api, "url_for")):
            patcher = mock.patch.object(target, value, return_value={"installation_secret": "s"} if value == "load" else "https://dl.test/pack")
            patcher.start()
            self.addCleanup(patcher.stop)
        self.downloads = 0

    def download(self, meanwhile=None):
        """api.download's own steps for a file (written beside its place, then renamed into it), with `meanwhile` run
        between the two."""
        def fake(url, dest, *, sha256, bearer=None, size=None, progress=None, redirects=True):
            self.downloads += 1
            dest.parent.mkdir(parents=True, exist_ok=True)
            part = dest.with_name(dest.name + ".part")
            part.write_bytes(PACK)
            if meanwhile:
                meanwhile(part)
            core.replace(part, dest)
            return dest
        return mock.patch.object(install.api, "download", side_effect=fake)

    def assertInstalled(self):
        self.assertEqual(install.packs_state()["icons"]["status"], "ready")
        self.assertTrue((core.home().packs / "icons" / "pack.json").is_file())
        self.assertFalse(list(core.home().staging.glob("pack-*")), "nothing left in staging")


class OneInstallerPerPack(PackHome):
    def test_two_installers_of_one_pack_at_once_both_end_well_and_it_is_fetched_once(self):
        both_writing = threading.Barrier(2, timeout=1.0)

        def wait_for_the_other(_part):
            try:
                both_writing.wait()             # both have written the staging file: the race of 3 Dec
            except threading.BrokenBarrierError:
                pass                            # the other waits for this one to finish first
        failures = []

        def run():
            try:
                install.install_pack(dict(ENTRY))
            except BaseException as exc:  # noqa: BLE001
                failures.append(exc)
        with self.download(wait_for_the_other):
            threads = [threading.Thread(target=run) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(30)
        self.assertEqual(failures, [], "neither installer fails")
        self.assertEqual(self.downloads, 1, "the one that waited found the pack installed")
        self.assertInstalled()

    def test_a_file_removed_by_something_else_is_fetched_again_once_then_a_status(self):
        removed = []

        def remove_once(part):
            if not removed:
                removed.append(part)
                part.unlink()                   # a cleanup took the staging file between its write and its rename
        with self.download(remove_once):
            install.install_pack(dict(ENTRY))
        self.assertEqual(self.downloads, 2)
        self.assertInstalled()
        shutil.rmtree(core.home().packs / "icons")
        with self.download(lambda part: part.unlink()):
            with self.assertRaises(Status) as raised:
                install.install_pack(dict(ENTRY))
        self.assertEqual(raised.exception.name, "SETUP_FAILED")
        self.assertIn("icons pack was removed twice", raised.exception.summary)


class OnePacksJob(PackHome):
    def test_commands_at_once_start_one_packs_job(self):
        spawned = []

        def spawn(job, argv):
            """Job.spawn's records as 0.5.26 writes them: at once a starting record with its run id and no process yet
            (the start takes up to a second), then the process with its identity (image and creation time on
            Windows), which Job.alive needs before a live number counts as this job's."""
            spawned.append(argv)
            run_id = str(time.time_ns())
            core.write_json(job.path, {"pid": 0, "phase": "starting", "percent": 0, "started": int(time.time()), "run_id": run_id})
            time.sleep(0.4)
            core.write_json(job.path, {"pid": os.getpid(), "phase": "starting", "percent": 0, "started": int(time.time()),
                                       "run_id": run_id, **job._identity(os.getpid())})
        answers = []
        with mock.patch.object(core.Job, "spawn", spawn):
            first = threading.Thread(target=lambda: answers.append(install.start_packs_job()))
            first.start()
            time.sleep(0.1)                     # the second command looks while the first one's start is on its way
            answers.append(install.start_packs_job())
            first.join(10)
        self.assertEqual(answers, [True, True])
        self.assertEqual(spawned, [["packs", "install", "--all", "--job"]], "one job")


if __name__ == "__main__":
    unittest.main()
