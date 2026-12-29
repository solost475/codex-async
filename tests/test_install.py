"""Test both public installation paths against a fresh, isolated Codex home."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from codex_async import integration, update_policy

ROOT = Path(__file__).resolve().parents[1]


class InstallationTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "user settings"
        self.home.mkdir()
        self.instructions = self.home / "AGENTS.md"
        self.skill = self.home / "skills" / "codex-async" / "SKILL.md"
        self.project = self.root / "separate project"
        self.project.mkdir()
        self.bin_dir = self.root / "bin"

    def install(self, *args: str) -> None:
        subprocess.run(
            [
                sys.executable,
                str(ROOT / "install.py"),
                "--codex-home",
                str(self.home),
                "--bin-dir",
                str(self.bin_dir),
                *args,
            ],
            cwd=self.project,
            check=True,
            capture_output=True,
            timeout=30,
        )

    def skill_command(self, action: str, *args: str) -> dict:
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "codex_async.cli",
                "--codex-home",
                str(self.home),
                action,
                *args,
                "--json",
            ],
            cwd=ROOT,
            check=True,
            capture_output=True,
            timeout=20,
        )
        return json.loads(result.stdout)

    def test_clean_install_reaches_an_unrelated_project(self) -> None:
        self.install()
        self.assertEqual(update_policy.read(self.home)["mode"], "auto")
        self.assertIn(integration.GUIDANCE, self.instructions.read_bytes())
        self.assertIn("wait-for --file", self.skill.read_text(encoding="utf-8"))
        self.assertFalse((self.project / "AGENTS.md").exists())
        launcher = self.bin_dir / ("codex-async.cmd" if os.name == "nt" else "codex-async")
        for command in ("wait-for", "wait-login"):
            result = subprocess.run(
                [str(launcher), "--codex-home", str(self.home), command, "--help"],
                cwd=self.project,
                capture_output=True,
                check=True,
                timeout=10,
            )
            self.assertIn(command, result.stdout.decode())
        self.install("--uninstall")
        self.assertFalse(self.instructions.exists())
        self.assertFalse(self.skill.exists())
        self.assertFalse(update_policy.path(self.home).exists())

    def test_agent_install_asks_once_and_respects_the_selection(self) -> None:
        args = [sys.executable, str(ROOT / "install.py"), "--agent",
                "--codex-home", str(self.home), "--bin-dir", str(self.bin_dir)]
        prompt = json.loads(subprocess.check_output(args, cwd=self.project))
        self.assertEqual(prompt["status"], "choice_required")
        self.assertEqual(prompt["recommended"], 1)
        self.assertEqual(len(prompt["options"]), 3)
        self.assertFalse(self.skill.exists())
        self.assertFalse(self.bin_dir.exists())
        self.install("--agent", "--update-mode", "2")
        self.install("--agent")
        self.assertEqual(self.skill_command("doctor")["update_mode"], "prompt")
        self.assertEqual(self.skill_command("upgrade", "--mode", "3")["mode"], "off")
        self.install()
        self.assertEqual(update_policy.read(self.home)["mode"], "off")
        self.install("--update-mode", "1")
        self.assertEqual(update_policy.read(self.home)["mode"], "auto")

    def test_package_install_can_request_the_same_agent_picker(self) -> None:
        self.assertEqual(self.skill_command("install-skill", "--agent")["recommended"], 1)
        self.assertFalse(self.skill.exists())
        info = self.skill_command("install-skill", "--agent", "--update-mode", "off")
        self.assertEqual(info["update_mode"], "off")

    def test_automatic_upgrade_finishes_the_old_installers_timeout_migration_once(self) -> None:
        state = self.home / "codex-async"
        state.mkdir()
        marker = state / "progress-server.json"
        (self.home / "config.toml").write_text("[mcp_servers.codex_async]\n")
        entry = Path(integration.__file__).with_name("card.py")
        registration = {"transport": {
            "command": sys.executable, "args": ["-I", str(entry), str(state), str(self.home)],
            "env": {"CODEX_ASYNC_CARD_VERSION": integration.__version__},
        }}
        marker.write_text(json.dumps(registration))

        def configure(*args, **kwargs):
            marker.write_text(json.dumps(dict(registration, tool_timeout_sec=integration.TOOL_TIMEOUT)))
            return True

        with mock.patch.object(integration, "configure_card", side_effect=configure) as repair:
            self.assertFalse(integration.can_wait_in_turn(self.home, state))
            self.assertFalse(integration.can_wait_in_turn(self.home, self.project, finish_upgrade=True))
            repair.assert_not_called()
            for _ in range(2):
                self.assertTrue(integration.can_wait_in_turn(self.home, state, finish_upgrade=True))
            repair.assert_called_once()

    def test_upgrade_refreshes_the_live_card_at_the_same_install_path(self) -> None:
        marker = self.home / "codex-async" / "progress-server.json"
        marker.parent.mkdir()
        (self.home / "config.toml").write_text("[mcp_servers.codex_async]\n")
        script = self.home / "card.py"
        transport = {
            "command": sys.executable,
            "args": ["-I", str(script.resolve()), str(self.home / "codex-async"), str(self.home)],
            "env": {"CODEX_ASYNC_CARD_VERSION": "0.7.0"},
        }
        previous = json.dumps({"transport": transport})
        marker.write_text(previous)
        transport["env"]["CODEX_ASYNC_CARD_VERSION"] = "0.9.0"
        upgraded = json.dumps({"transport": transport, "tool_timeout_sec": integration.TOOL_TIMEOUT})
        with (
            mock.patch.object(integration, "resolve_codex_bin", return_value="codex"),
            mock.patch.object(integration, "get_daemon_socket_path", return_value=self.home),
            mock.patch.object(integration.app_server, "connect") as connect,
            mock.patch.object(integration, "_set_tool_timeout") as configure_timeout,
            mock.patch.object(integration.subprocess, "run", side_effect=[
                mock.Mock(stdout=text) for text in (previous, "", upgraded, upgraded)
            ]) as run,
        ):
            for _ in range(2):
                self.assertTrue(integration.configure_card(
                    self.home, enabled=True, script=script, version="0.9.0"
                ))
            self.assertIn("CODEX_ASYNC_CARD_VERSION=0.9.0", run.call_args_list[1].args[0])
            configure_timeout.assert_called_once_with("codex", self.home)
            self.assertTrue(integration.can_wait_in_turn(self.home, self.home / "codex-async"))
            self.assertFalse(integration.can_wait_in_turn(self.home, self.project))
            connect.return_value.__enter__.return_value.call.assert_called_once_with(
                "config/mcpServer/reload", None
            )

    def test_installed_card_serves_the_inline_resource_in_isolated_mode(self) -> None:
        self.install()
        script = self.home / "codex-async" / "app" / "codex_async" / "card.py"
        def call(method: str, params: dict) -> dict:
            query = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
            proc = subprocess.run(
                [sys.executable, "-I", str(script), str(self.home / "codex-async")],
                input=(json.dumps(query) + "\n").encode(), cwd=self.project,
                capture_output=True, check=True, timeout=10,
            )
            return json.loads(proc.stdout)["result"]

        show, wait, receive = call("tools/list", {})["tools"]
        self.assertEqual(wait["_meta"]["ui"]["visibility"], ["app"])
        self.assertEqual(receive["name"], "wait_for_wakeup")
        self.assertEqual(receive["_meta"]["ui"]["visibility"], ["model"])
        uri = show["_meta"]["ui"]["resourceUri"]
        resource = call("resources/read", {"uri": uri})["contents"][0]
        for legacy in ("ui://codex-async/checklist-v1.html", "ui://codex-async/checklist-v2.html"):
            self.assertEqual(call("resources/read", {"uri": legacy})["contents"][0]["uri"], legacy)
        self.assertEqual(resource["mimeType"], "text/html;profile=mcp-app")
        self.assertIn("ui/notifications/tool-result", resource["text"])
        self.assertIn("await_progress", resource["text"])
        self.assertNotIn("ui/message", resource["text"])

    def test_reinstall_and_remove_preserve_existing_instructions(self) -> None:
        for original in (b"", b"Existing rules", b"# Preferences\r\n\r\nDo this.\r\n"):
            with self.subTest(original=original):
                self.instructions.write_bytes(original)
                integration.install_skill(self.home)
                installed = self.instructions.read_bytes()
                integration.install_skill(self.home)
                self.assertEqual(installed, self.instructions.read_bytes())
                self.assertEqual(installed.count(integration.START), 1)
                integration.uninstall_skill(self.home)
                self.assertEqual(self.instructions.read_bytes(), original)

    def test_package_command_respects_override_and_opt_out(self) -> None:
        override = self.home / "AGENTS.override.md"
        override.write_text("personal rules", encoding="utf-8")
        self.instructions.write_text("base", encoding="utf-8")
        info = self.skill_command("install-skill")
        self.assertEqual(Path(info["guidance_path"]), override.resolve())
        self.assertEqual(self.instructions.read_text(), "base")
        report = self.skill_command("doctor")
        self.assertTrue(report["skill_installed"])
        self.assertTrue(report["handoff_guidance"])
        self.skill_command("install-skill", "--no-guidance")
        self.assertEqual(override.read_text(), "personal rules")
        self.assertTrue(self.skill.exists())
        self.assertFalse(integration.guidance_installed(self.home))
        self.skill_command("uninstall-skill")
        self.assertFalse(self.skill.exists())

    def test_opt_out_and_user_edits_survive_uninstall(self) -> None:
        self.install("--no-guidance")
        self.assertTrue(self.skill.exists())
        self.assertFalse(self.instructions.exists())
        self.install()
        self.instructions.write_text(
            "# Personal preference\n" + self.instructions.read_text(encoding="utf-8"), encoding="utf-8"
        )
        self.install("--uninstall")
        self.assertEqual(self.instructions.read_text(), "# Personal preference\n")

    def test_upgrade_quiet_reporting_preserves_existing_rules(self) -> None:
        existing = b"User defaults\r\n"
        old = integration.LEGACY_GUIDANCE.replace(b"\n", b"\r\n")
        self.instructions.write_bytes(existing + b"\r\n\r\n" + old)
        self.skill_command("install-skill")
        self.skill_command("install-skill")
        updated = self.instructions.read_bytes()
        self.assertEqual(updated.count(integration.START), 1)
        self.assertIn(b"internal receipt", updated)
        self.assertIn("✅".encode(), updated)
        self.skill_command("uninstall-skill")
        self.assertEqual(self.instructions.read_bytes(), existing)

    def test_upgrade_silently_advances_instead_of_announcing_every_stage(self) -> None:
        self.instructions.write_bytes(integration.PREVIOUS_GUIDANCE)
        self.skill_command("install-skill")
        updated = self.instructions.read_text(encoding="utf-8")
        self.assertIn("Advance automatically", updated)
        self.assertNotIn("report only newly verified milestones", updated)
        self.assertIn("codex-async pipeline", self.skill.read_text(encoding="utf-8"))

    def test_upgrade_adds_one_card_instruction_and_preserves_custom_server(self) -> None:
        self.instructions.write_bytes(integration.GUIDANCE_06)
        custom = b'[mcp_servers.codex_async]\ncommand = "custom"\n'
        config = self.home / "config.toml"
        config.write_bytes(custom)
        self.install()
        self.assertEqual(self.instructions.read_bytes().count(b"show_progress"), 1)
        self.install("--uninstall")
        self.assertEqual(config.read_bytes(), custom)
