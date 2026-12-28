"""Release checks use local fixtures, never a real download or desktop dialog."""

import argparse
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from codex_async import __version__, update_policy, updater
from codex_async.store import TaskStore


class UpdateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.state = self.home / "codex-async"
        self.store = TaskStore(self.state / "state.sqlite")
        self.package = self.state / "app" / "codex_async"
        shutil.copytree(updater.PACKAGE, self.package, ignore=shutil.ignore_patterns("__pycache__"))
        self.new = "98.1.2"
        self.asset = f"codex_async-{self.new}-py3-none-any.whl"
        self.release = (self.new, self.asset, "sha256:unused")
        self.policy("auto")
        # Exercise aliases such as Windows short paths and /var on macOS on every host.
        alias = self.package.parent / ".." / "app" / self.package.name
        package = mock.patch.object(updater, "PACKAGE", alias)
        package.start()
        self.addCleanup(package.stop)

    def policy(self, value):
        update_policy.record(self.home, self.package, self.state, value)
        update_policy.save(self.home, dict(update_policy.read(self.home), last_check=0))

    def background(self):
        return updater.check(self.home, self.store, background=True)["status"]

    def new_task(self):
        self.store.create_task(
            task_id="running",
            name="training",
            command=["train"],
            cwd=str(self.home),
            log_path=str(self.home / "job.log"),
            shell_mode=False,
            thread_id=None,
        )
        self.store.mark_task_running("running", supervisor_pid=os.getpid(), child_pid=os.getpid())

    def test_enter_selects_auto_and_invalid_input_reprompts(self):
        update_policy.path(self.home).unlink()
        args = argparse.Namespace(update_mode=None, agent=False, codex_home=str(self.home))
        with (
            mock.patch.object(sys.stdin, "isatty", return_value=True),
            mock.patch.object(sys.stdout, "isatty", return_value=True),
            mock.patch("builtins.print"),
            mock.patch("builtins.input", side_effect=["invalid", ""]),
        ):
            self.assertEqual(update_policy.select(self.home, args), "auto")

    def test_disabled_and_active_installations_do_not_spawn_or_check(self):
        with (
            mock.patch.object(updater, "spawn_detached_process") as spawn,
            mock.patch.object(updater, "latest") as fetch,
        ):
            self.policy("off")
            updater.schedule(self.home, self.store)
            self.assertEqual(self.background(), "idle")
            self.policy("auto")
            self.new_task()
            updater.schedule(self.home, self.store)
            self.assertEqual(self.background(), "busy")
            spawn.assert_not_called()
            fetch.assert_not_called()
            self.store.record_task_finish("running", exit_code=0)
            updater.schedule(self.home, self.store)
            spawn.assert_called_once()

    def test_manual_choice_skip_survives_restart_and_new_version_can_prompt(self):
        self.policy("prompt")
        with (
            mock.patch.object(updater, "latest", return_value=self.release) as fetch,
            mock.patch.object(updater.update_dialog, "ask", side_effect=["skip", "later"]) as ask,
        ):
            self.assertEqual(self.background(), "postponed")
            self.assertEqual(self.background(), "idle")
            fetch.assert_called_once()
            with mock.patch("time.time", return_value=9999999999):
                self.assertEqual(self.background(), "skipped")
            fetch.return_value = ("99.0.0", "new.whl", "sha256:unused")
            with mock.patch("time.time", return_value=9999999999 + updater.DAY):
                self.assertEqual(self.background(), "postponed")
            self.assertEqual(ask.call_count, 2)

    def test_task_started_during_download_defers_without_losing_approval(self):
        self.policy("prompt")

        def stage(*args):
            self.new_task()
            return self.home / "new.whl", self.home / "new"

        with (
            mock.patch.object(updater, "latest", return_value=self.release),
            mock.patch.object(updater.update_dialog, "ask", return_value="install") as ask,
            mock.patch.object(updater, "_stage", side_effect=stage),
            mock.patch.object(updater, "_replace_local") as replace,
        ):
            self.assertEqual(self.background(), "deferred")
            replace.assert_not_called()
            self.store.record_task_finish("running", exit_code=0)
            with mock.patch.object(
                updater, "_stage", return_value=(self.home / "file", self.home / "next")
            ):
                self.assertEqual(self.background(), "installed")
            ask.assert_called_once()
            replace.assert_called_once()

    def test_stable_release_verification_and_local_upgrade(self):
        old = self.package / "__init__.py"
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            for file in self.package.rglob("*"):
                if file.is_file():
                    data = file.read_bytes()
                    if file == old:
                        data = data.replace(__version__.encode(), self.new.encode())
                    archive.writestr(file.relative_to(self.package.parent).as_posix(), data)
        wheel = buffer.getvalue()
        asset = {"name": self.asset, "digest": "sha256:" + hashlib.sha256(wheel).hexdigest()}
        release = {"tag_name": "v" + self.new, "assets": [asset]}
        skill = self.home / "skills" / "codex-async" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("user modifications")
        with mock.patch.object(
            updater, "_download", side_effect=[json.dumps(release), wheel]
        ) as download:
            self.assertEqual(self.background(), "installed")
            self.assertIn(self.new, old.read_text())
            self.assertEqual(download.call_count, 2)
        self.assertEqual(skill.read_text(), "user modifications")
        self.assertEqual(update_policy.read(self.home)["mode"], "auto")

    def test_rejects_unverified_assets_and_restores_previous_install_on_failure(self):
        with mock.patch.object(updater, "_download", return_value=b"tampered"):
            with self.assertRaisesRegex(ValueError, "checksum"):
                updater._stage(self.home, self.release)
        stage = self.home / "staged"
        stage.mkdir()
        with mock.patch.object(updater, "_verify", side_effect=ValueError("broken installation")):
            with self.assertRaisesRegex(ValueError, "broken"):
                updater._replace_local(self.package, stage, self.new)
        self.assertIn(__version__, (self.package / "__init__.py").read_text())

    def test_drafts_prereleases_and_old_versions_are_ignored(self):
        for release in [
            {"tag_name": "v98.0.0", "draft": True},
            {"tag_name": "v98.0.0", "prerelease": True},
            {"tag_name": "v98.0.0-beta"},
            {"tag_name": "v" + __version__},
            {"tag_name": "v0.1.0"},
        ]:
            with mock.patch.object(updater, "_download", return_value=json.dumps(release)):
                self.assertIsNone(updater.latest())
