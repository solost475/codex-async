"""Local stdio MCP app for a single, in-place conversation checklist."""

from __future__ import annotations

import hashlib
import json
import sys
import threading
from pathlib import Path

# Installed as python -I /absolute/path/to/card.py. Never import from the caller's project.
if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from codex_async import __version__
from codex_async import progress, updater
from codex_async.paths import get_db_path
from codex_async.steps import inspect_plan, wait_for_change
from codex_async.store import TaskStore
from codex_async.wakeup import wait_for_wakeup

URI = "ui://codex-async/checklist-v3.html"
LEGACY_URIS = ("ui://codex-async/checklist-v1.html", "ui://codex-async/checklist-v2.html")
RESOURCE = {"uri": URI, "name": "Task progress", "mimeType": "text/html;profile=mcp-app"}
IDENTIFIER = {"type": "string", "minLength": 1, "maxLength": 128}
TOOLS = [
    {
        "name": "show_progress",
        "description": (
            "Show one live checklist for an existing codex-async plan in this conversation. "
            "Call once per plan. It refreshes automatically."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"plan_id": IDENTIFIER},
            "required": ["plan_id"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
        "_meta": {
            "ui": {"resourceUri": URI, "preferredModelDisplayMode": "inline"},
            "openai/ui": {"preferredModelDisplayMode": "inline"},
        },
    },
    {
        "name": "await_progress",
        "description": "For the inline card only. Wait for one checklist change.",
        "inputSchema": {
            "type": "object",
            "properties": {"plan_id": IDENTIFIER, "version": {"type": "string"}},
            "required": ["plan_id", "version"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
        "_meta": {"ui": {"visibility": ["app"]}},
    },
    {
        "name": "wait_for_wakeup",
        "description": (
            "When codex-async prints [AWAIT_WAKEUP], call this once before ending the turn. "
            "Give any required user instruction first. Wait for the existing job without polling, "
            "then handle its receipt silently in the original conversation."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"thread_id": IDENTIFIER, "job_id": IDENTIFIER},
            "required": ["thread_id", "job_id"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
        "_meta": {"ui": {"visibility": ["model"]}},
    },
]


def frame(plan: dict) -> dict:
    """Allowlist public checklist fields. Keep logs, commands and local paths private."""
    data = {
        key: plan[key]
        for key in (
            "plan_id",
            "health",
            "steps",
            "completed",
            "total",
            "plan_started_at",
            "plan_finished_at",
            "started_at",
            "updated_at",
            "failed_attempts",
            "last_error_exit",
            "delivery_issue",
            "delivery_pending",
            "superseded",
        )
    }
    data["active"] = len(plan["active_tasks"])
    data["version"] = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:20]
    return data


def tool_result(store: TaskStore, params: dict, cancelled: threading.Event | None = None) -> dict:
    name = params.get("name")
    args = params.get("arguments") or {}
    if name == "wait_for_wakeup":
        owner, job = args.get("thread_id"), args.get("job_id")
        if not all(isinstance(x, str) and 0 < len(x) <= 128 for x in (owner, job)):
            raise ValueError("Expected a thread ID and a job ID.")
        receipt = wait_for_wakeup(store, owner, job, cancelled or threading.Event())
        return {"content": [{"type": "text", "text": receipt}]}
    key = args.get("plan_id")
    if name not in ("show_progress", "await_progress") or not isinstance(key, str) or not key:
        raise ValueError("Expected a progress tool and a plan ID")
    plan = inspect_plan(store, plan_id=key)
    if not plan:
        return {"isError": True, "content": [{"type": "text", "text": "Unknown plan."}]}
    data = frame(plan)
    if name == "await_progress" and args.get("version") == data["version"]:
        # The card renews one bounded OS subscription while visible. No turn or user input.
        data = frame(wait_for_change(store, plan, timeout=25))
    summary = f"{data['completed']}/{data['total']} · {data['health']}"
    return {"structuredContent": data, "content": [{"type": "text", "text": summary}]}


def request(store: TaskStore, method: str, params: dict, cancelled: threading.Event | None = None) -> dict:
    if method == "initialize":
        return {
            "protocolVersion": params.get("protocolVersion", "2025-11-25"),
            "capabilities": {"tools": {}, "resources": {}},
            "serverInfo": {"name": "codex_async", "version": __version__},
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "resources/list":
        return {"resources": [RESOURCE]}
    if method == "resources/templates/list":
        return {"resourceTemplates": []}
    if method == "resources/read" and params.get("uri") in (URI, *LEGACY_URIS):
        html = Path(__file__).with_name("progress.html").read_text(encoding="utf-8")
        return {
            "contents": [
                {
                    **RESOURCE,
                    "uri": params["uri"],
                    "text": html,
                    "_meta": {"ui": {"prefersBorder": True}},
                }
            ]
        }
    if method == "tools/call":
        return tool_result(store, params, cancelled)
    raise LookupError(method)


def _schedule_updates(home: Path, store: TaskStore) -> None:
    """A live card server renews the daily check without keeping a service running at logout."""
    updater.schedule(home, store)
    timer = threading.Timer(updater.DAY, _schedule_updates, args=(home, store))
    timer.daemon = True
    timer.start()


def serve(store: TaskStore) -> None:
    lock = threading.Lock()
    slots = threading.BoundedSemaphore(16)
    waits: dict[int | str, tuple[threading.Event, str]] = {}

    def respond(message: dict, cancelled: threading.Event | None = None) -> None:
        response = {"jsonrpc": "2.0", "id": message["id"]}
        try:
            response["result"] = request(store, message["method"], message.get("params") or {}, cancelled)
        except LookupError:
            response["error"] = {"code": -32601, "message": "Unknown method or resource"}
        except (ValueError, TypeError, AttributeError):
            response["error"] = {"code": -32602, "message": "Invalid arguments"}
        except Exception:
            response["error"] = {"code": -32603, "message": "Checklist unavailable"}
        with lock:
            print(json.dumps(response), flush=True)

    def background(message: dict, cancelled: threading.Event | None) -> None:
        try:
            respond(message, cancelled)
        finally:
            with lock:
                waits.pop(message["id"], None)
            slots.release()

    for line in sys.stdin.buffer:
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if not isinstance(message, dict) or "method" not in message:
            continue
        params = message.get("params")
        if message["method"] == "notifications/cancelled" and isinstance(params, dict):
            with lock:
                wait = waits.get(params.get("requestId"))
            if wait:
                wait[0].set()
                progress.signal_waiters(store.db_path, wait[1])
            continue
        if "id" not in message:
            continue
        if (
            message["method"] == "tools/call"
            and isinstance(params, dict)
            and params.get("name") in ("await_progress", "wait_for_wakeup")
        ):
            # Keep pings, other conversations and resource reads independent of long waits.
            if slots.acquire(blocking=False):
                cancelled = None
                if params.get("name") == "wait_for_wakeup":
                    cancelled = threading.Event()
                    args = params.get("arguments")
                    if isinstance(args, dict) and isinstance(args.get("thread_id"), str):
                        with lock:
                            waits[message["id"]] = (cancelled, args["thread_id"])
                threading.Thread(target=background, args=(message, cancelled), daemon=True).start()
            else:
                with lock:
                    print(
                        json.dumps(
                            {
                                "jsonrpc": "2.0",
                                "id": message["id"],
                                "error": {
                                    "code": -32000,
                                    "message": "Too many open checklists",
                                },
                            }
                        ),
                        flush=True,
                    )
        else:
            respond(message)


if __name__ == "__main__":
    store = TaskStore(get_db_path(Path(sys.argv[1])))
    if len(sys.argv) > 2:
        _schedule_updates(Path(sys.argv[2]), store)
    serve(store)
