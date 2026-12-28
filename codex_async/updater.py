"""Stable GitHub releases. Checking and installation run outside model turns."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from codex_async import __version__, integration, update_dialog, update_policy
from codex_async.proc import is_pid_alive, spawn_detached_process
from codex_async.store import TaskStore

REPOSITORY = "solost475/codex-async"
DAY = 24 * 60 * 60
PACKAGE = Path(__file__).parent
MAX_WHEEL = 8 * 1024 * 1024


def _download(url: str, limit: int) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": f"codex-async/{__version__}"})
    with urllib.request.urlopen(request, timeout=15) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Update exceeds the download limit.")
    return data


def latest() -> tuple[str, str, str] | None:
    """Require a stable version and a matching release asset with a GitHub digest."""
    try:
        release = json.loads(
            _download(f"https://api.github.com/repos/{REPOSITORY}/releases/latest", 1024 * 1024)
        )
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    if release.get("draft") or release.get("prerelease"):
        return None
    match = re.fullmatch(r"v([0-9]+\.[0-9]+\.[0-9]+)", release.get("tag_name", ""))
    if not match:
        return None
    version = match[1]
    if tuple(map(int, version.split("."))) <= tuple(map(int, __version__.split("."))):
        return None
    name = f"codex_async-{version}-py3-none-any.whl"
    asset = next((a for a in release["assets"] if a["name"] == name), None)
    if not asset or not re.fullmatch(r"sha256:[0-9a-f]{64}", asset.get("digest") or ""):
        raise ValueError("Missing release wheel or SHA-256 digest.")
    return version, name, asset["digest"]


def _verify(folder: Path, version: str) -> None:
    # Import the staged package using the same interpreter as the local launcher.
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            "import sys\nsys.path.insert(0, sys.argv[1])\n"
            "from codex_async import __version__, cli, card\ncli.build_parser()\nprint(__version__)",
            str(folder.parent),
        ],
        capture_output=True,
        check=True,
        text=True,
        timeout=15,
    )
    if result.stdout.strip() != version:
        raise ValueError("Release version does not match the package.")


def _stage(directory: Path, release: tuple[str, str, str]) -> tuple[Path, Path]:
    version, name, digest = release
    url = f"https://github.com/{REPOSITORY}/releases/download/v{version}/{name}"
    data = _download(url, MAX_WHEEL)
    if "sha256:" + hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("Release checksum mismatch.")
    wheel = directory / name
    wheel.write_bytes(data)
    with zipfile.ZipFile(wheel) as archive:
        if sum(entry.file_size for entry in archive.infolist()) > MAX_WHEEL * 4:
            raise ValueError("Unpacked release is too large.")
        for entry in archive.infolist():
            parts = entry.filename.split("/")
            if ".." in parts or "\\" in entry.filename or ":" in entry.filename or not parts[0]:
                raise ValueError("Invalid wheel path.")
            if parts[0] == "codex_async":
                archive.extract(entry, directory)
    staged = directory / "codex_async"
    for relative in ("__init__.py", "progress.html", "skill_template/SKILL.md", "updater.py"):
        if not (staged / relative).is_file():
            raise ValueError("Incomplete update package.")
    _verify(staged, version)
    return wheel, staged


def _replace_local(package: Path, staged: Path, version: str) -> None:
    backup = staged.parent / "previous"
    package.rename(backup)
    try:
        staged.rename(package)
        _verify(package, version)
    except BaseException:
        if package.exists():
            package.rename(staged)
        backup.rename(package)
        raise


def _install_wheel(wheel: Path) -> None:
    if importlib.util.find_spec("pip"):
        command = [sys.executable, "-I", "-m", "pip", "install"]
    elif shutil.which("uv"):
        command = ["uv", "pip", "install", "--python", sys.executable]
    else:
        raise RuntimeError("Upgrade with the original package manager.")
    subprocess.run(
        [*command, "--no-index", "--no-deps", "--upgrade", str(wheel)],
        capture_output=True,
        check=True,
        timeout=60,
    )


def _busy(conn: sqlite3.Connection) -> bool:
    # A detached service can outlive many upgrades. Finite jobs and delivery are barriers.
    active = conn.execute(
        "SELECT created_at,supervisor_pid,child_pid FROM tasks "
        "WHERE is_daemon=0 AND status IN ('starting','running')"
    )
    for task in active:
        if (
            time.time() - task["created_at"] < 30
            or is_pid_alive(task["supervisor_pid"])
            or is_pid_alive(task["child_pid"])
        ):
            return True
    return any(
        is_pid_alive(row["owner_pid"])
        for row in conn.execute(
            "SELECT owner_pid FROM wakeup_leases WHERE expires_at>?", (time.time(),)
        )
    )


def _result(status: str, message: str) -> dict:
    return {"status": status, "message": message}


def _apply(home: Path, store: TaskStore, settings: dict, release: tuple[str, str, str]) -> dict:
    version = release[0]
    package = Path(settings["package"])
    local = package == home.resolve() / "codex-async" / "app" / "codex_async"
    if not local and (
        package != PACKAGE.resolve() or package.parent.name not in ("site-packages", "dist-packages")
    ):
        raise ValueError("Run the installer to update a source checkout.")
    with tempfile.TemporaryDirectory(dir=package.parent if local else None) as temp:
        wheel, staged = _stage(Path(temp), release)
        template = Path("skill_template/SKILL.md")
        skill = home / "skills" / "codex-async" / "SKILL.md"
        old_skill = (package / template).read_bytes()
        with store.transaction() as conn:
            # Network and the confirmation dialog run outside the write lock. Recheck at commit.
            if update_policy.read(home) != settings:
                return _result("changed", "Update preferences changed. Skipped this installation.")
            if _busy(conn):
                settings.update(last_check=0, approved=version)
                update_policy.save(home, settings)
                return _result("deferred", "Tasks are active. Update deferred until idle.")
            if local:
                _replace_local(package, staged, version)
            else:
                _install_wheel(wheel)
            if skill.is_file() and not skill.is_symlink() and skill.read_bytes() == old_skill:
                with tempfile.NamedTemporaryFile(dir=skill.parent, delete=False) as tmp:
                    tmp.write((package / template).read_bytes())
                os.replace(tmp.name, skill)
            update_policy.record(home, package, store.db_path.parent, settings["mode"])
    if (home / "codex-async" / "progress-server.json").exists():
        integration.configure_card(
            home,
            enabled=True,
            script=package / "card.py",
            state_dir=store.db_path.parent,
            version=version,
        )
    return _result("installed", f"Installed codex-async {version}.")


def check(
    home: Path,
    store: TaskStore,
    *,
    check_only: bool = False,
    background: bool = False,
) -> dict:
    """Only one worker claims each interval. Explicit checks never consume a reminder."""
    with store.transaction() as conn:
        settings = update_policy.read(home)
        if not settings or Path(settings["state_dir"]) != store.db_path.parent.resolve():
            raise ValueError(
                "Use the original state directory and run install.py or install-skill first."
            )
        if background:
            if settings["mode"] == "off" or time.time() - settings["last_check"] < DAY:
                return _result("idle", "No check due.")
            if Path(settings["package"]) != PACKAGE.resolve():
                return _result("idle", "Another installation owns this update policy.")
        if not check_only:
            if _busy(conn):
                return _result("busy", "Tasks are active. Wait for completion before upgrading.")
            settings["last_check"] = time.time()
            update_policy.save(home, settings)
    release = latest()
    if not release:
        return _result("current", f"No newer stable release for codex-async {__version__}.")
    version = release[0]
    if check_only:
        return _result("available", f"codex-async {version} is available.")
    if background and settings["mode"] == "prompt" and settings.get("approved") != version:
        if settings.get("skip") == version:
            return _result("skipped", f"Skipping {version}.")
        choice = update_dialog.ask(version)
        if choice == "skip":
            with store.transaction():
                if update_policy.read(home) == settings:
                    settings["skip"] = version
                    update_policy.save(home, settings)
        if choice != "install":
            return _result("postponed", "Update postponed.")
    return _apply(home, store, settings, release)


def schedule(home: Path, store: TaskStore) -> None:
    """Keep network access, dialogs and updates off the command and MCP request paths."""
    try:
        settings = update_policy.read(home)
        if not settings or settings["mode"] == "off" or time.time() - settings["last_check"] < DAY:
            return
        if (
            Path(settings["package"]) != PACKAGE.resolve()
            or Path(settings["state_dir"]) != store.db_path.parent.resolve()
        ):
            return
        with store.transaction(read_only=True) as conn:
            if _busy(conn):
                return
        spawn_detached_process(
            [sys.executable, "-I", str(PACKAGE / "updater.py"), str(home), str(store.db_path)],
            cwd=str(home),
            env=os.environ.copy(),
            log_path=store.db_path.parent / "logs" / "updates.log",
        )
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error):
        return


if __name__ == "__main__":
    check(Path(sys.argv[1]), TaskStore(Path(sys.argv[2])), background=True)
