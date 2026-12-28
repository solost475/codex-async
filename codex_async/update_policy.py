"""Installer choices and per-installation preferences for release updates."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path

MODES = ("auto", "prompt", "off")
DEFAULT = MODES[0]
OPTIONS = (
    "1. 静默自动更新（推荐） / Automatic updates when idle (recommended)",
    "2. 弹窗询问后更新 / Ask before updating",
    "3. 保持当前版本，关闭自动检查 / Stay on this version, manual updates only",
)


def mode(value: str) -> str:
    choice = value.strip().lower()
    if choice in ("1", "2", "3"):
        return MODES[int(choice) - 1]
    if choice in MODES:
        return choice
    raise argparse.ArgumentTypeError("Choose 1 (auto), 2 (prompt), or 3 (off).")


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--update-mode",
        type=mode,
        metavar="1|2|3",
        help="1 auto (default), 2 prompt, 3 off. Also accepts auto, prompt, off.",
    )
    parser.add_argument(
        "--agent",
        action="store_true",
        help="Return a structured choice for the agent to show before first installation.",
    )


def path(home: Path) -> Path:
    return home / "codex-async" / "updates.json"


def read(home: Path) -> dict:
    try:
        settings = json.loads(path(home).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(settings, dict) or settings.get("mode") not in MODES:
        raise ValueError(f"Invalid update preferences in {path(home)}")
    return settings


def save(home: Path, settings: dict) -> None:
    dest = path(home)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as tmp:
        staged = Path(tmp.name)
    try:
        staged.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
        os.replace(staged, dest)
    finally:
        staged.unlink(missing_ok=True)


def select(home: Path, args: argparse.Namespace) -> str | None:
    """An agent can render this choice in its own UI without a blocking terminal."""
    if args.update_mode:
        return args.update_mode
    saved = read(home)
    if saved:
        return saved["mode"]
    agent_shell = (
        os.environ.get("CODEX_THREAD_ID")
        and not os.environ.get("CI")
        and not args.codex_home
        and not getattr(args, "bin_dir", None)
        and not getattr(args, "json", False)
    )
    if args.agent or agent_shell:
        print(
            json.dumps(
                {
                    "status": "choice_required",
                    "question": "codex-async 更新方式 / How should codex-async update?",
                    "options": list(OPTIONS),
                    "recommended": 1,
                    "instruction": (
                        "Show these options once using the host's user input picker. "
                        "If unavailable, ask in chat. After the user chooses, rerun the same "
                        "install command with --update-mode 1, 2, or 3. No files installed yet."
                    ),
                },
                ensure_ascii=(sys.stdout.encoding or "").lower() != "utf-8",
            )
        )
        return None
    if not sys.stdin.isatty() or not sys.stdout.isatty() or getattr(args, "json", False):
        return DEFAULT
    for option in OPTIONS:
        encoding = sys.stdout.encoding or "utf-8"
        print(option.encode(encoding, "replace").decode(encoding))
    while True:
        try:
            return mode(input("Update mode [1]: ").strip() or "1")
        except argparse.ArgumentTypeError as exc:
            print(exc)


def record(home: Path, package: Path, state_dir: Path, selected: str) -> None:
    save(
        home,
        {
            "mode": selected,
            "package": str(package.resolve()),
            "state_dir": str(state_dir.resolve()),
            "last_check": time.time(),
        },
    )
