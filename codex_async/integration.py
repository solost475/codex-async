"""Install the Codex skill and a small, reversible user-level handoff preference."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import warnings
from pathlib import Path

from . import __version__, app_server, update_policy
from .paths import build_codex_argv, get_daemon_socket_path, resolve_codex_bin

SKILL = Path(__file__).parent / "skill_template" / "SKILL.md"
TOOL_TIMEOUT = 86400 + 120  # Longest handoff plus startup and acknowledgement.
START = b"<!-- codex-async:handoff -->"
END = b"<!-- /codex-async:handoff -->"
LEGACY_GUIDANCE = b"\n".join(
    (
        START,
        b"Before asking the user to reply when a manual step is done, use the codex-async skill "
        b"to watch for a reliable completion signal when available. Verify the result in the "
        b"original conversation. Ask directly if the signal is unavailable or a decision or "
        b"explicit approval is required.",
        END,
        b"",
    )
)
PREVIOUS_REPORTING = (
    "Treat codex-async result NUMBER as an internal receipt. Run that command once in "
    "the original thread and continue silently. Skip launch, waiting and receipt replies. "
    "For codex-async work, report only newly verified milestones, one short line each "
    "prefixed with ✅. Give one summary after all requested results are verified."
)
PREVIOUS_GUIDANCE = LEGACY_GUIDANCE.replace(END, PREVIOUS_REPORTING.encode() + b"\n" + END)
REPORTING_06 = (
    "Treat codex-async result NUMBER as an internal receipt. Run it once in the original thread. "
    "Use the codex-async skill for multi-stage work. Advance automatically after verification, "
    "update the local ✅ checklist silently, and notify the user only when their input is needed. "
    "Answer direct questions. Give one summary when the full objective is complete."
)
GUIDANCE_06 = LEGACY_GUIDANCE.replace(END, REPORTING_06.encode() + b"\n" + END)
REPORTING_09 = (
    "Treat codex-async result NUMBER as an internal receipt. Run it once in the original thread. "
    "Use the codex-async skill for long or multi-stage work. Show the live ✅ checklist once with "
    "codex_async.show_progress when available. Advance automatically after verification. "
    "Keep the same checklist, skip progress messages and interrupt only for required user input. "
    "Answer direct questions. Give one summary when the full objective is complete."
)
GUIDANCE_09 = LEGACY_GUIDANCE.replace(END, REPORTING_09.encode() + b"\n" + END)
REPORTING = REPORTING_09 + (
    " On [AWAIT_WAKEUP] or next_action.tool=codex_async.wait_for_wakeup, give any required user instruction first, then call "
    "codex_async.wait_for_wakeup with the supplied IDs before ending the turn."
)
GUIDANCE = LEGACY_GUIDANCE.replace(END, REPORTING.encode() + b"\n" + END)


def instructions_path(home: Path) -> Path:
    override = home / "AGENTS.override.md"
    if override.is_file() and override.read_bytes().strip():
        return override
    return home / "AGENTS.md"


def _block(data: bytes) -> bytes:
    # A file created by the installer starts with the block. For existing files
    # include our own separator so uninstall restores even an empty file exactly.
    newline = b"\r\n" if b"\r\n" in data else b"\n"
    return GUIDANCE.replace(b"\n", newline)


def guidance_installed(home: Path) -> bool:
    path = instructions_path(home)
    if not path.is_file():
        return False
    data = path.read_bytes()
    return _block(data) in data


def _set_guidance(path: Path, enabled: bool) -> None:
    if path.is_symlink():
        if enabled:
            raise ValueError(f"Linked instruction file {path}. Use --no-guidance for skill-only setup.")
        return
    exists = path.exists()
    data = path.read_bytes() if exists else b""
    block = _block(data)
    newline = b"\r\n" if b"\r\n" in data else b"\n"
    prior = (g.replace(b"\n", newline) for g in (GUIDANCE_09, GUIDANCE_06, PREVIOUS_GUIDANCE, LEGACY_GUIDANCE))
    legacy = next((g for g in prior if g in data), None)
    separator = newline * 2
    if enabled:
        if block in data:
            return
        if legacy:
            replacement = data.replace(legacy, block, 1)
        elif START in data or END in data:
            raise ValueError(
                f"Customized codex-async instructions in {path}. Review them before reinstalling."
            )
        else:
            replacement = data + (separator if exists else b"") + block
    elif block in data or legacy:
        if block not in data:
            block = legacy
        if data == block:
            path.unlink()
            return
        inserted = separator + block if separator + block in data else block
        replacement = data.replace(inserted, b"", 1)
    else:
        return

    # Stage next to the file for atomic replacement. Preserve user edits and mode.
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        staged = Path(temp.name)
    try:
        staged.write_bytes(replacement)
        if exists:
            staged.chmod(stat.S_IMODE(path.stat().st_mode))
        if path.exists() != exists or (exists and path.read_bytes() != data):
            raise RuntimeError(f"Instructions changed during setup. Please retry: {path}")
        os.replace(staged, path)
    finally:
        staged.unlink(missing_ok=True)


def _remove_guidance(home: Path) -> None:
    # The user may have switched override files since the original installation.
    for filename in ("AGENTS.md", "AGENTS.override.md"):
        _set_guidance(home / filename, False)


def card_registered(home: Path) -> bool:
    config = home / "config.toml"
    return config.exists() and b"[mcp_servers.codex_async]" in config.read_bytes()


def can_wait_in_turn(home: Path, state_dir: Path, *, finish_upgrade: bool = False) -> bool:
    """Only advertise the blocking tool for our managed service and its exact state store."""
    try:
        marker = home / "codex-async" / "progress-server.json"
        registration = json.loads(marker.read_text(encoding="utf-8"))
        transport = registration["transport"]
        if (not registration.get("enabled", True) or not card_registered(home)
                or Path(transport["args"][2]).resolve() != state_dir.resolve()):
            return False
        # The 0.9 automatic updater registered the new binary using the old
        # installer. Complete that migration only for our own unchanged entry.
        if (finish_upgrade and registration.get("tool_timeout_sec") is None
                and (transport.get("env") or {}).get("CODEX_ASYNC_CARD_VERSION") == __version__
                and Path(transport["args"][1]).resolve() == Path(__file__).with_name("card.py").resolve()):
            if not configure_card(home, enabled=True, python=transport["command"], state_dir=state_dir):
                return False
            registration = json.loads(marker.read_text(encoding="utf-8"))
        return (registration.get("tool_timeout_sec") or 0) >= TOOL_TIMEOUT
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError):
        return False


def _set_tool_timeout(cli: str, home: Path) -> None:
    """Use the CLI's config writer for the server we just registered, even without a daemon."""
    with subprocess.Popen(
        build_codex_argv(cli, "app-server", "--listen", "stdio://"),
        env=dict(os.environ, CODEX_HOME=str(home)), cwd=home,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        creationflags=app_server.CREATE_NO_WINDOW if os.name == "nt" else 0,
    ) as process:
        timer = threading.Timer(10, process.kill)
        timer.start()
        try:
            assert process.stdin is not None and process.stdout is not None
            messages = [
                {"id": 1, "method": "initialize", "params": {
                    "clientInfo": {"name": "codex_async", "version": __version__},
                }},
                {"method": "initialized", "params": {}},
                {"id": 2, "method": "config/value/write", "params": {
                    "keyPath": "mcp_servers.codex_async.tool_timeout_sec",
                    "value": TOOL_TIMEOUT, "mergeStrategy": "upsert",
                }},
            ]
            for message in messages:
                process.stdin.write(json.dumps(message).encode() + b"\n")
                process.stdin.flush()
                if "id" not in message:
                    continue
                for line in process.stdout:
                    response = json.loads(line)
                    if response.get("id") == message["id"] and "method" not in response:
                        if "error" in response:
                            raise ValueError("Codex rejected the MCP timeout")
                        break
                else:
                    raise OSError("Codex configuration service closed")
        finally:
            timer.cancel()
            process.kill()


def configure_card(
    home: Path, *, enabled: bool, script: Path | None = None, python: str = sys.executable,
    state_dir: Path | None = None, version: str = __version__,
) -> bool:
    """Use Codex's config writer and only replace or remove our own registration."""
    marker = home / "codex-async" / "progress-server.json"
    if not enabled and not marker.exists():
        return False
    cli = resolve_codex_bin(codex_home=str(home))
    if not cli:
        warnings.warn("Codex CLI unavailable. Reinstall once Codex is available to register the card.")
        return False

    def mcp(*args: str) -> str:
        completed = subprocess.run(
            build_codex_argv(cli, "mcp", *args), cwd=home, env=dict(os.environ, CODEX_HOME=str(home)),
            capture_output=True, stdin=subprocess.DEVNULL, timeout=10, check=True, encoding="utf-8",
        )
        return completed.stdout

    try:
        config = home / "config.toml"
        current = None
        if config.is_file() and b"codex_async" in config.read_bytes():
            current = json.loads(mcp("get", "codex_async", "--json"))
        if current and (not marker.exists() or current != json.loads(marker.read_text(encoding="utf-8"))):
            warnings.warn("Preserving an existing or edited codex_async MCP registration.")
            return False
        if not enabled:
            if current:
                mcp("remove", "codex_async")
            marker.unlink(missing_ok=True)
            return False
        entry = script or Path(__file__).with_name("card.py")
        args = ["-I", str(entry.resolve()), str(state_dir or home / "codex-async"), str(home)]
        # Codex reuses stdio processes with identical launch settings across reloads.
        # Give a new version a fresh process even when its install path is unchanged.
        version_key = "CODEX_ASYNC_CARD_VERSION"
        transport = current["transport"] if current else {}
        if (
            transport.get("command") == python and transport.get("args") == args
            and (transport.get("env") or {}).get(version_key) == version
            and (current.get("tool_timeout_sec") or 0) >= TOOL_TIMEOUT
        ):
            return True
        mcp("add", "codex_async", "--env", f"{version_key}={version}", "--", python, *args)
        try:
            _set_tool_timeout(cli, home)
        except (OSError, ValueError, subprocess.SubprocessError):
            warnings.warn("Codex could not enable long in-turn waits. Reinstall with a compatible CLI.")
        registration = json.loads(mcp("get", "codex_async", "--json"))
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(json.dumps(registration), encoding="utf-8")
        if get_daemon_socket_path(str(home)).exists():
            try:
                with app_server.connect(cli, str(home), timeout=4) as client:
                    client.call("config/mcpServer/reload", None)
            except (OSError, app_server.Rejected, ValueError, KeyError):
                warnings.warn("Reopen Codex to load the new progress card.")
        return True
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        warnings.warn(f"Could not configure the local progress card ({type(exc).__name__}).")
        return False


def install_skill(home: Path, *, guidance: bool = True) -> Path:
    dest = home / "skills" / "codex-async" / "SKILL.md"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(SKILL, dest)
    if guidance:
        _set_guidance(instructions_path(home), True)
    else:
        _remove_guidance(home)
    return dest


def uninstall_skill(home: Path) -> None:
    update_policy.path(home).unlink(missing_ok=True)
    configure_card(home, enabled=False)
    _remove_guidance(home)
    dest = home / "skills" / "codex-async" / "SKILL.md"
    if dest.is_file() and not dest.is_symlink() and dest.read_bytes() == SKILL.read_bytes():
        dest.unlink()
        if not any(dest.parent.iterdir()):
            dest.parent.rmdir()
