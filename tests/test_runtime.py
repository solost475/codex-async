"""State, transport and recovery boundaries without contacting a real Codex thread."""

from __future__ import annotations

import io
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from codex_async import app_server, card, cli, progress
from codex_async.paths import get_db_path
from codex_async.steps import advance, inspect_plan, read_plan, update_steps, update_with_report, wait_for_change
from codex_async.store import TaskStore
from codex_async.wakeup import _deliver, flush_thread_wakeups, format_result, wait_for_wakeup


class PlanRuntimeTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = TaskStore(get_db_path(self.root))
        self.plan = [
            {"title": "Check data", "status": "in_progress"},
            {"title": "Evaluate", "status": "pending"},
        ]
        self.plan_id = update_steps(self.store, "owner", self.plan, new=True, after=None)

    def task(self, name: str, **kwargs) -> dict:
        return self.store.create_task(
            task_id=name,
            name=name,
            cwd=str(self.root),
            command=["echo", "private argument"],
            shell_mode=False,
            log_path=str(self.root / "output.log"),
            thread_id=kwargs.pop("thread_id", "owner"),
            sync_active=kwargs.pop("sync_active", False),
            **kwargs,
        )

    def test_failure_retry_and_review_are_independent_from_task_exit(self) -> None:
        self.task("first")
        self.assertEqual(read_plan(self.store, thread_id="owner")["state"], "waiting_for_tasks")
        revision = read_plan(self.store, thread_id="owner")["revision"]
        done = [dict(s, status="done") for s in self.plan]
        with self.assertRaisesRegex(ValueError, "active work"):
            update_steps(self.store, "owner", done, new=False, after=revision)
        self.store.record_task_finish("first", exit_code=42)
        self.task("retry", kind="agent")
        self.assertEqual(read_plan(self.store, job_id="retry")["state"], "waiting_for_subagents")
        self.store.record_task_finish("retry", exit_code=0)
        ready = read_plan(self.store, thread_id="owner", history=True)
        self.assertEqual((ready["state"], ready["completed"]), ("ready_for_review", 0))
        self.assertEqual([t["exit_code"] for t in ready["tasks"]], [42, 0])
        self.assertNotIn("private argument", json.dumps(ready))
        update_steps(self.store, "owner", self.plan, new=False, after=revision)
        update_steps(self.store, "owner", done, new=False, after=revision)
        restored = read_plan(TaskStore(self.store.db_path), plan_id=self.plan_id, history=True)
        self.assertEqual(restored["state"], "fully_idle")
        self.assertEqual(len(restored["snapshots"]), 2)
        with self.assertRaisesRegex(ValueError, "Stale"):
            update_steps(self.store, "owner", self.plan, new=False, after=revision)

    def test_late_results_preserve_owner_and_original_plan(self) -> None:
        self.task("late")
        original_path = read_plan(self.store, job_id="late")["current_report_path"]
        self.task("unrelated", thread_id="other")
        self.assertIsNone(read_plan(self.store, job_id="unrelated"))
        update_steps(
            self.store, "owner", [{"title": "New work", "status": "in_progress"}], new=True, after=None
        )
        self.store.record_task_finish("late", exit_code=0)
        current = read_plan(self.store, thread_id="owner")
        self.assertEqual(current["current_report_path"], original_path)
        self.assertIn("New work", Path(original_path).read_text(encoding="utf-8"))
        self.assertTrue(read_plan(self.store, job_id="late")["superseded"])
        text = format_result(self.store, self.store.recent_wakeup_events())
        self.assertIn("Check data", text)
        self.assertIn("older plan", text)
        self.assertNotIn("New work", text)
        self.assertIsNone(read_plan(self.store, thread_id="other", plan_id=self.plan_id))

    def test_report_follows_process_failure_and_retry_in_place(self) -> None:
        self.task("test")
        self.store.mark_task_running("test", supervisor_pid=os.getpid(), child_pid=os.getpid())
        running = inspect_plan(self.store, thread_id="owner")
        path = Path(running["report_path"])
        self.assertIn("running · active=1", path.read_text(encoding="utf-8"))
        finish = threading.Timer(0.15, self.store.record_task_finish, args=("test",), kwargs={"exit_code": 7})
        finish.start()
        try:
            failed = wait_for_change(self.store, running, timeout=3)
        finally:
            finish.join()
        self.assertEqual((failed["state"], failed["health"]), ("blocked", "failed"))
        self.assertEqual(failed["revision"], running["revision"])
        for file in [path, Path(running["current_report_path"])]:
            content = file.read_text(encoding="utf-8")
            self.assertIn("❌ Check data", content)
            self.assertIn("exit=7", content)
            self.assertNotIn("private argument", content)
        self.task("retry")
        self.store.record_task_finish("retry", exit_code=0)
        self.assertIn("🔍 Check data", path.read_text(encoding="utf-8"))
        self.assertEqual(self.store.get_task("test")["wakeup_status"], "queued")
        self.assertEqual(read_plan(self.store, thread_id="owner")["completed"], 0)

    def test_disconnected_supervisor_with_live_child_is_distinct_from_stopped(self) -> None:
        self.task("lost")
        self.store.mark_task_running("lost", supervisor_pid=-1, child_pid=os.getpid())
        plan = inspect_plan(self.store, thread_id="owner")
        self.assertEqual(plan["health"], "supervisor_lost")
        self.assertEqual(plan["active_tasks"], ["lost"])
        self.store.mark_task_running("lost", supervisor_pid=-1, child_pid=-1)
        stopped = inspect_plan(self.store, thread_id="owner")
        self.assertEqual(stopped["health"], "orphaned")
        self.assertEqual(stopped["active_tasks"], [])
        self.assertEqual(self.store.get_task("lost")["wakeup_status"], "queued")
        self.assertIn("orphaned", Path(plan["report_path"]).read_text(encoding="utf-8"))

    def test_live_card_waits_for_changes_and_keeps_diagnostics_local(self) -> None:
        self.task("sensitive name")
        self.store.mark_task_running("sensitive name", supervisor_pid=os.getpid(), child_pid=os.getpid())
        args = {"plan_id": self.plan_id}
        initial = card.tool_result(self.store, {"name": "show_progress", "arguments": args})
        frame = initial["structuredContent"]
        self.assertEqual(frame["health"], "running")
        self.assertNotIn("sensitive name", json.dumps(initial))
        self.assertNotIn("private argument", json.dumps(initial))
        self.assertNotIn("report_path", json.dumps(initial))
        self.assertNotIn("log_path", json.dumps(initial))
        args["version"] = frame["version"]
        self.store.record_task_finish("sensitive name", exit_code=3)
        with mock.patch("codex_async.card.wait_for_change") as wait:
            changed = card.tool_result(self.store, {"name": "await_progress", "arguments": args})
            wait.assert_not_called()
        error = changed["structuredContent"]
        self.assertEqual((error["health"], error["last_error_exit"]), ("failed", 3))
        self.assertNotEqual(frame["version"], error["version"])
        with mock.patch("codex_async.wakeup._deliver", return_value=("failed", 1, {}, "offline")):
            flush_thread_wakeups(
                self.store, self.root, thread_id="owner", codex_bin=None, codex_home=None, debounce_sec=0
            )
        pending = card.tool_result(self.store, {"name": "show_progress", "arguments": args})
        self.assertEqual(pending["structuredContent"]["delivery_issue"], "failed")
        self.assertIn("wakeup=failed", Path(read_plan(self.store, plan_id=self.plan_id)["report_path"]).read_text(encoding="utf-8"))
        with self.assertRaises(ValueError):
            card.tool_result(self.store, {"name": "show_progress", "arguments": {"plan_id": ""}})

    def test_clocks_survive_exits_retries_review_and_reopening_the_card(self) -> None:
        def view():
            return card.frame(read_plan(TaskStore(self.store.db_path), plan_id=self.plan_id))

        initial = view()
        start = initial["plan_started_at"]
        self.assertEqual(initial["steps"][0]["started_at"], start)
        self.assertIsNone(initial["steps"][1]["started_at"])
        with mock.patch("time.time", return_value=start + 5) as now:
            self.task("first")
            now.return_value = start + 10
            self.store.record_task_finish("first", exit_code=1)
            failed = view()
            self.assertEqual(failed["plan_finished_at"], start + 10)
            self.assertEqual(failed["steps"][0]["finished_at"], start + 10)
            now.return_value = start + 12
            self.task("retry")
            self.assertIsNone(view()["plan_finished_at"])
            self.store.record_task_finish("retry", exit_code=0)
            review = view()
            self.assertEqual(review["health"], "ready_for_review")
            self.assertEqual(review["steps"][0]["started_at"], start)
            now.return_value = start + 20
            self.assertEqual(view()["version"], review["version"])
            advance(self.store, "owner", read_plan(self.store, thread_id="owner")["revision"])
            second = view()
            self.assertEqual(second["plan_started_at"], start)
            self.assertEqual(second["steps"][0]["finished_at"], start + 20)
            self.assertEqual(second["steps"][1]["started_at"], start + 20)
            now.return_value = start + 45
            advance(self.store, "owner", read_plan(self.store, thread_id="owner")["revision"])
            final = view()
            self.assertEqual(final["plan_finished_at"], start + 45)
            self.assertEqual(final["steps"][0], second["steps"][0])
            self.assertEqual(final["steps"][1]["finished_at"], start + 45)
            now.return_value = start + 86400
            self.assertEqual(view(), final)
            revised = [dict(s, status="done") for s in self.plan]
            revised[0]["title"] = "Checked 20 files"
            update_steps(self.store, "owner", revised, new=False, after=None)
            self.assertEqual(view()["plan_finished_at"], start + 45)
            self.assertEqual(view()["steps"][0]["finished_at"], start + 20)

    def test_reordered_and_repeated_steps_keep_their_own_times(self) -> None:
        with mock.patch("time.time", return_value=100) as now:
            steps = [
                {"title": "Import", "status": "done"},
                {"title": "Run", "status": "in_progress"},
                {"title": "Run", "status": "pending"},
            ]
            key = update_steps(self.store, "owner", steps, new=True, after=None)
            now.return_value = 115
            steps[1]["status"] = "done"
            steps[2]["status"] = "in_progress"
            update_steps(self.store, "owner", steps, new=False, after=None)
            now.return_value = 145
            update_steps(self.store, "owner", steps[1:] + steps[:1], new=False, after=None)
        plan = read_plan(self.store, plan_id=key, history=True)
        self.assertEqual(
            [(s["started_at"], s["finished_at"]) for s in plan["steps"]],
            [(100, 115), (115, None), (None, None)],
        )
        self.assertNotIn("started_at", plan["snapshots"][0]["steps"][0])
        self.assertEqual(plan["plan_started_at"], 100)

    def test_abandoned_handoff_and_failed_delivery_recover_once(self) -> None:
        self.task("abandoned", sync_active=True)
        self.store.record_task_finish("abandoned", exit_code=0)
        self.store.record_task_finish("abandoned", exit_code=1)
        self.assertEqual(self.store.recover_events("other", lambda pid: False), {})
        self.assertEqual(self.store.recover_events("owner", lambda pid: False), {"pending": 1})

        def flush() -> bool:
            return flush_thread_wakeups(
                self.store,
                self.root,
                thread_id="owner",
                codex_bin=None,
                codex_home=None,
                debounce_sec=0,
            )

        with mock.patch(
            "codex_async.wakeup._deliver",
            side_effect=[
                ("failed", 1, {}, "offline"),
                ("sent", 1, {"transport": "native", "turn_id": "turn2"}, None),
            ],
        ) as send:
            self.assertFalse(flush())
            self.assertEqual(self.store.recover_events("owner", lambda pid: False), {"pending": 1})
            self.assertTrue(flush())
            self.assertEqual(self.store.recover_events("owner", lambda pid: False), {})
            self.assertTrue(flush())
            self.assertEqual(send.call_count, 2)
        plan = read_plan(self.store, plan_id=self.plan_id, history=True)
        self.assertEqual(len(plan["tasks"]), 1)
        self.assertEqual(plan["tasks"][0]["exit_code"], 0)
        self.assertEqual(len(plan["events"]), 1)
        self.assertEqual(plan["events"][0]["attempts"], 2)
        self.assertEqual(plan["events"][0]["receipt"]["turn_id"], "turn2")

    def test_owner_can_pick_up_an_early_file_arrival_after_writer_rejection(self) -> None:
        self.task("moved", kind="file")
        self.store.record_task_finish("moved", exit_code=0)
        with (
            mock.patch.dict(os.environ, {"CODEX_ASYNC_TRANSPORT": "auto"}),
            mock.patch("codex_async.wakeup.app_server.connect") as connect,
            mock.patch("codex_async.wakeup.deliver_codex_queue") as queue,
        ):
            client = connect.return_value.__enter__.return_value
            client.deliver.side_effect = app_server.ActiveWriter("another app owns the thread")
            self.assertFalse(flush_thread_wakeups(
                self.store, self.root, thread_id="owner", codex_bin="codex", codex_home=None,
                debounce_sec=0,
            ))
            queue.assert_not_called()
        plan = read_plan(self.store, thread_id="owner")
        self.assertEqual((plan["health"], plan["delivery_issue"]), ("ready_for_review", "active_writer"))
        with self.assertRaises(ValueError):
            self.store.take_for_turn("wrong-owner", "moved")
        args = {"thread_id": "owner", "job_id": "moved"}
        result = card.tool_result(self.store, {"name": "wait_for_wakeup", "arguments": args})
        receipt = result["content"][0]["text"]
        self.assertRegex(receipt, r"^codex-async result [0-9]+$")
        events = self.store.delivery_events("owner", int(receipt.split()[-1]))
        self.assertIn("Verify the saved artifact", format_result(self.store, events))
        self.assertEqual(json.loads(events[0]["payload_json"]), {"transport": "mcp"})
        self.assertIsNone(read_plan(self.store, thread_id="owner")["delivery_issue"])
        self.assertEqual(self.store.take_for_turn("owner", "moved"), ([], False))
        self.assertEqual(self.store.recover_events("owner", lambda _: False), {})

    def test_waiter_handles_dispatch_in_flight_without_guessing_at_lost_ack(self) -> None:
        self.task("sent")
        self.store.record_task_finish("sent", exit_code=0)
        self.assertTrue(self.store.try_acquire_wakeup_lease("owner", "test", os.getpid()))
        pending = self.store.claim_pending_wakeups("owner", "test")
        self.assertEqual(self.store.take_for_turn("owner", "sent"), ([], True))
        self.store.finalize_wakeup_events(pending, status="uncertain", attempts=1, receipt={})
        self.assertEqual(self.store.take_for_turn("owner", "sent"), ([], False))

    def test_recover_in_original_turn_returns_legacy_failure_once(self) -> None:
        self.task("saved", kind="file")
        self.store.record_task_finish("saved", exit_code=0)
        with mock.patch("codex_async.wakeup._deliver", return_value=(
            "failed", 1, {"transport": "native"}, "thread/resume rejected: -32600"
        )):
            flush_thread_wakeups(
                self.store, self.root, thread_id="owner", codex_bin=None, codex_home=None, debounce_sec=0
            )
        args = cli.build_parser().parse_args(["recover", "--json"])
        with (
            mock.patch.dict(os.environ, {"CODEX_THREAD_ID": "owner", "CODEX_ASYNC_TRANSPORT": "auto"}),
            mock.patch("codex_async.cli.proxy_owns_thread", return_value=False),
            mock.patch("codex_async.cli.flush_thread_wakeups") as flush,
            mock.patch("codex_async.cli._emit") as emit,
        ):
            self.assertEqual(cli._cmd_recover(args, self.store, self.root), 0)
            self.assertEqual(emit.call_args.args[0]["next_action"], "codex-async result 1")
            self.assertEqual(cli._cmd_recover(args, self.store, self.root), 0)
            self.assertNotIn("next_action", emit.call_args.args[0])
            flush.assert_not_called()
        self.assertEqual(self.store.delivery_events("owner", 1)[0]["status"], "sent")
        self.assertIsNone(read_plan(self.store, thread_id="owner")["delivery_issue"])

    def test_separate_waiters_do_not_consume_each_others_failed_group(self) -> None:
        for job_id in ("one", "two"):
            self.task(job_id)
            self.store.record_task_finish(job_id, exit_code=0)
        with mock.patch("codex_async.wakeup._deliver", return_value=("failed", 1, {}, "offline")):
            flush_thread_wakeups(
                self.store, self.root, thread_id="owner", codex_bin=None, codex_home=None, debounce_sec=0,
            )
        for job_id in ("one", "two"):
            events, pending = self.store.take_for_turn("owner", job_id)
            self.assertFalse(pending)
            resolved = self.store.delivery_events("owner", events[0]["event_id"])
            self.assertEqual([row["task_id"] for row in resolved], [job_id])

    def test_batch_waits_for_the_barrier_and_a_reminder_keeps_the_final_receipt(self) -> None:
        self.store.create_batch(
            batch_id="group", name="batch", thread_id="owner", codex_home=None, codex_bin=None,
            wake_mode="all", total_count=2, notify_timeout_sec=5,
        )
        for name in ("one", "two"):
            self.task(name, batch_id="group", wakeup_enabled=False)
        self.store.record_task_finish("one", exit_code=0)
        self.assertEqual(self.store.take_for_turn("owner", "group"), ([], True))
        self.assertTrue(self.store.enqueue_timeout("group", batch=True))
        reminder, _ = self.store.take_for_turn("owner", "group")
        self.assertEqual([e["event_type"] for e in reminder], ["batch_timeout"])
        self.store.record_task_finish("two", exit_code=0)
        final, _ = self.store.take_for_turn("owner", "group")
        self.assertEqual([e["event_type"] for e in final], ["batch_done"])
        self.assertEqual(self.store.take_for_turn("owner", "group"), ([], False))

    def test_cancelled_wait_does_not_consume_later_delivery(self) -> None:
        self.task("later")
        cancelled = threading.Event()

        def stop():
            cancelled.set()
            progress.signal_waiters(self.store.db_path, "owner")

        timer = threading.Timer(0.1, stop)
        timer.start()
        try:
            response = wait_for_wakeup(self.store, "owner", "later", cancelled, timeout=3)
        finally:
            timer.join()
        self.assertEqual(response, "Wait cancelled.")
        self.store.record_task_finish("later", exit_code=0)
        self.assertEqual(self.store.get_task("later")["wakeup_status"], "queued")

    def test_launch_chooses_in_turn_only_for_own_unshared_thread(self) -> None:
        job = self.task("observer", kind="file")
        with (
            mock.patch.dict(os.environ, {"CODEX_ASYNC_TRANSPORT": "auto", "CODEX_THREAD_ID": "owner"}),
            mock.patch("codex_async.cli.integration.can_wait_in_turn", return_value=True),
            mock.patch("codex_async.cli.proxy_owns_thread") as owns,
        ):
            for shared in (True, False):
                owns.return_value = shared
                lines = ["[ASYNC_TASK_STARTED]"]
                payload = {}
                cli._continuation(job, self.root, payload, lines)
                self.assertEqual(lines[0] == "[AWAIT_WAKEUP]", not shared)
                self.assertEqual("next_action" in payload, not shared)
            with mock.patch.dict(os.environ, {"CODEX_THREAD_ID": "other"}):
                lines = ["[ASYNC_TASK_STARTED]"]
                cli._continuation(job, self.root, {}, lines)
                self.assertEqual(lines[0], "[ASYNC_TASK_STARTED]")

    def test_expired_reminder_and_cancelled_delivery_are_suppressed(self) -> None:
        self.task("reminder")
        self.store.mark_task_running("reminder", supervisor_pid=1, child_pid=2)
        self.assertTrue(self.store.enqueue_timeout("reminder", batch=False))
        self.assertFalse(self.store.enqueue_timeout("reminder", batch=False))
        self.store.record_task_finish("reminder", exit_code=0)
        self.task("cancel")
        self.store.request_cancel("cancel")
        self.store.record_task_finish("cancel", exit_code=0)
        with mock.patch("codex_async.wakeup._deliver", return_value=("sent", 1, {}, None)) as send:
            flush_thread_wakeups(
                self.store,
                self.root,
                thread_id="owner",
                codex_bin=None,
                codex_home=None,
                debounce_sec=0,
            )
        self.assertEqual(send.call_count, 1)
        self.assertNotIn("[codex-async reminder]", send.call_args.args[3])
        self.assertEqual(self.store.get_task("cancel")["status"], "killed")

    def test_ambiguous_dispatch_is_never_replayed_by_recovery(self) -> None:
        self.task("unclear")
        self.store.record_task_finish("unclear", exit_code=0)
        self.assertTrue(self.store.try_acquire_wakeup_lease("owner", "worker", 123))
        self.store.claim_pending_wakeups("owner", "worker")
        self.assertEqual(self.store.recover_events("owner", lambda pid: True), {})
        self.assertEqual(self.store.recover_events("owner", lambda pid: False), {"uncertain": 1})
        self.assertEqual(self.store.recover_events("owner", lambda pid: False), {"uncertain": 1})

    def test_recovery_omits_reviewed_exits_but_preserves_the_next_step(self) -> None:
        self.task("first")
        self.store.record_task_finish("first", exit_code=0)
        with mock.patch("codex_async.wakeup._deliver", return_value=("failed", 1, {}, "offline")):
            flush_thread_wakeups(
                self.store, self.root, thread_id="owner", codex_bin=None, codex_home=None, debounce_sec=0
            )
        self.plan[0]["status"] = "done"
        update_steps(self.store, "owner", self.plan, new=False, after=None)
        self.task("second")
        self.store.record_task_finish("second", exit_code=1)
        self.store.recover_events("owner", lambda pid: False)
        self.assertTrue(self.store.try_acquire_wakeup_lease("owner", "worker", 123))
        events = self.store.claim_pending_wakeups("owner", "worker")
        self.assertEqual([e["task_id"] for e in events], ["second"])
        self.assertEqual(self.store.get_task("first")["wakeup_status"], "suppressed_reviewed")

    def test_verified_steps_are_silent_and_summary_is_once_per_plan(self) -> None:
        def save():
            return update_with_report(self.store, "owner", self.plan, new=False, after=None)[1]

        self.task("preflight")
        self.store.record_task_finish("preflight", exit_code=0)
        self.assertEqual(save(), {"kind": "silent", "lines": []})
        self.plan[0]["status"] = "done"
        self.plan[1]["status"] = "in_progress"
        self.assertEqual(save(), {"kind": "silent", "lines": []})
        self.assertEqual(save()["kind"], "silent")
        self.plan[0]["status"] = "in_progress"
        self.assertEqual(save()["kind"], "silent")
        self.plan[0]["status"] = "done"
        self.assertEqual(save()["kind"], "silent")
        self.plan[1]["status"] = "done"
        self.assertEqual(save(), {"kind": "summary", "lines": ["✅ Check data", "✅ Evaluate"]})
        self.assertEqual(save()["kind"], "silent")
        late = format_result(self.store, self.store.recent_wakeup_events())
        self.assertIn("end quietly", late)
        self.assertNotIn("Summarize", late)

    def test_failed_parallel_worker_remains_visible_when_its_sibling_succeeds(self) -> None:
        self.task("first")
        self.task("second")
        self.store.record_task_finish("first", exit_code=9)
        partly = read_plan(self.store, thread_id="owner")
        self.assertEqual((partly["active_tasks"], partly["failed_attempts"]), (["second"], 1))
        self.store.record_task_finish("second", exit_code=0)
        final = read_plan(self.store, thread_id="owner")
        self.assertEqual((final["health"], final["last_error_exit"]), ("failed", 9))

    def test_native_receipt_resolves_before_ack_and_never_transmits_logs(self) -> None:
        (self.root / "output.log").write_text("sensitive marker")
        for name in ("one", "two"):
            self.task(name)
            self.store.record_task_finish(name, exit_code=0)
        self.task("other", thread_id="someone-else")
        self.store.record_task_finish("other", exit_code=0)

        def accept(thread_id, message):
            self.assertEqual(thread_id, "owner")
            self.assertRegex(message, r"^codex-async result [0-9]+$")
            receipt = int(message.split()[-1])
            events = self.store.delivery_events(thread_id, receipt)
            self.assertEqual([e["task_id"] for e in events], ["one", "two"])
            self.assertEqual(self.store.delivery_events("someone-else", receipt), [])
            self.assertNotIn("sensitive marker", format_result(self.store, events))
            self.assertIn("sensitive marker", format_result(self.store, events, details=True))
            return "turn-id"

        with (
            mock.patch.dict(os.environ, {"CODEX_ASYNC_TRANSPORT": "native"}),
            mock.patch("codex_async.wakeup.app_server.connect") as connect,
        ):
            deliver = connect.return_value.__enter__.return_value.deliver
            deliver.side_effect = accept
            self.assertTrue(
                flush_thread_wakeups(
                    self.store,
                    self.root,
                    thread_id="owner",
                    codex_bin="codex",
                    codex_home=None,
                    debounce_sec=0,
                )
            )
            self.assertEqual(deliver.call_count, 1)


class NativeTransportTests(unittest.TestCase):
    def test_active_writer_is_specific_to_the_resume_error_and_never_echoes_details(self) -> None:
        client = app_server.AppServer(io.BytesIO(), io.BytesIO())
        for i, message in enumerate(["thread abc already has an active writer", "private path"], 1):
            reply = {"id": i, "error": {"code": -32600, "message": message}}
            with mock.patch.object(client, "_receive", return_value=reply):
                with self.assertRaises(app_server.Rejected) as raised:
                    client.call("thread/resume", {"threadId": "abc"})
                self.assertEqual(isinstance(raised.exception, app_server.ActiveWriter), i == 1)
                self.assertNotIn(message, str(raised.exception))

    def test_tool_output_uses_empty_user_input_and_resumes_only_unloaded_threads(self) -> None:
        for loaded in (True, False):
            with self.subTest(loaded=loaded):
                client = app_server.AppServer(io.BytesIO(), io.BytesIO())
                replies = [{"data": ["thread"] if loaded else []}]
                if not loaded:
                    replies.append({})
                replies.append({"turn": {"id": "accepted"}})
                with mock.patch.object(client, "call", side_effect=replies) as call:
                    self.assertEqual(client.deliver("thread", "result"), "accepted")
                self.assertEqual(call.call_count, 2 if loaded else 3)
                if not loaded:
                    self.assertEqual(call.call_args_list[1].args[0], "thread/resume")
                method, args = call.call_args.args
                self.assertEqual(method, "turn/start")
                self.assertEqual(args["threadId"], "thread")
                self.assertEqual(args["input"], [])
                self.assertEqual(args["toolOutput"]["output"], "result")

    def test_fragmented_result_after_notification_and_ping(self) -> None:
        source = io.BytesIO(b'\x81\x02{}\x89\x01P\x01\x08{"id":1,\x80\x0c"result":{}}')
        client = app_server.AppServer(source, io.BytesIO())
        self.assertEqual(client.call("initialize", {}), {})

    @mock.patch.dict(os.environ, {"CODEX_ASYNC_TRANSPORT": "auto"})
    @mock.patch("codex_async.wakeup.deliver_codex_queue")
    @mock.patch("codex_async.wakeup.app_server.connect")
    def test_text_messages_require_explicit_opt_in(self, connect, queue) -> None:
        client = connect.return_value.__enter__.return_value
        queue.return_value = (True, 1, "warning: failed to resume")
        with tempfile.TemporaryDirectory() as tmp:
            args = ("codex", tmp, "thread", "message", Path(tmp) / "audit.log")
            client.deliver.side_effect = app_server.Rejected("unsupported")
            self.assertEqual(_deliver(*args)[0], "failed")
            self.assertTrue(connect.call_args.kwargs["autostart"])
            client.deliver.side_effect = app_server.Unconfirmed("no reply")
            self.assertEqual(_deliver(*args)[0], "uncertain")
            connect.side_effect = app_server.Offline("listener stopped")
            self.assertEqual(_deliver(*args)[0], "failed")
            with mock.patch.dict(os.environ, {"CODEX_ASYNC_TRANSPORT": "native"}):
                self.assertEqual(_deliver(*args)[0], "failed")
                self.assertFalse(connect.call_args.kwargs["autostart"])
            queue.assert_not_called()
            with mock.patch.dict(os.environ, {"CODEX_ASYNC_TRANSPORT": "queue"}):
                self.assertEqual(_deliver(*args)[0], "queued_only")
            self.assertEqual(queue.call_count, 1)

    @mock.patch("codex_async.app_server.time.sleep")
    @mock.patch("codex_async.app_server._start_local")
    @mock.patch("codex_async.app_server._proxy")
    def test_restart_only_before_submission(self, proxy, start, sleep) -> None:
        proxy.side_effect = [app_server.Offline(), mock.MagicMock()]
        with self.assertRaises(BrokenPipeError):
            with app_server.connect("codex", None, autostart=True):
                raise BrokenPipeError("connection lost inside turn")
        start.assert_called_once_with("codex", None)
        self.assertEqual(proxy.call_count, 2)
