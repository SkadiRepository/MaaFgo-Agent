"""Server 酱事件测试：所有发送和本机快照均模拟，不读取真实密钥。"""
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]
import event_watcher as watcher
from integrations.serverchan import notify


class NotificationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = Path(tmp.name) / "preferences.json"
        self.configure()
        self.event = dict(event="task_finished", status="failed", instance="private-device",
                          task_id="3123", details={"lines": ["not-for-upload"]})
        env = patch.dict(os.environ, SERVERCHAN_SENDKEY="SCT" + "exampleOnly")
        env.start()
        self.addCleanup(env.stop)
        tx = patch.object(notify.transport, "send", return_value="sent")
        self.tx = tx.start()
        self.addCleanup(tx.stop)

    def configure(self, **options):
        self.cfg.write_text(json.dumps({"enabled": True, **options}), encoding="utf-8")

    def send(self, **overrides):
        return notify.notify({**self.event, **overrides}, self.cfg, send=True)["result"]

    def test_defaults_and_silence(self):
        self.assertEqual(notify.notify(self.event, self.cfg)["result"], "preview")
        self.assertEqual(notify.notify(self.event, None, send=True)["result"], "disabled")
        self.assertEqual(notify.notify(self.event, ROOT/"integrations/serverchan/config.example.json",
                                      send=True)["result"], "disabled")
        for event in ["task_changed", "manual_stop", "state_changed", "timeout", "log", "started",
                      "bond_rotated", "test", "unexpected"]:
            self.assertEqual(self.send(event=event), "ignored")
        for status in ["stopped", "cancelled", "canceled"]:
            self.assertEqual(self.send(status=status), "ignored")
        self.assertEqual(self.send(manual_stop=True), "ignored")
        self.assertEqual(self.send(details={"already_inactive": True}), "ignored")
        self.assertFalse(self.cfg.with_suffix(".notify.sqlite3").exists())
        self.tx.assert_not_called()

    def test_event_policy(self):
        for event in ["inventory_full", "bond_blocked", "recovered", "quest_closed",
                      "stale", "error", "completed", "disconnected", "needs_help"]:
            self.assertEqual(self.send(event=event), "sent")
        self.assertEqual(notify.classify({"event":"task_finished","status":"idle"}), "stopped_unknown")
        self.configure(mode="agent_only")
        self.assertEqual(self.send(), "ignored")
        self.assertEqual(self.send(needs_help=True), "sent")
        self.configure(events=["bond_rotated"])
        self.assertEqual(self.send(event="bond_rotated"), "sent")
        self.assertEqual(self.send(event="error"), "ignored")

    def test_only_approved_fields(self):
        self.assertEqual(self.send(completed=3, total=10), "sent")
        _, title, body = self.tx.call_args.args
        self.assertIn("3/10", body)
        self.assertIn("3123", body)
        for word in ["private-device", "not-for-upload", "exampleOnly"]:
            self.assertNotIn(word, title + body)
            self.assertNotIn(word.encode(), self.cfg.with_suffix(".notify.sqlite3").read_bytes())

    def test_cooldown_and_retry_after_failure(self):
        self.tx.side_effect = ["unavailable", "sent", "sent", "sent"]
        with patch.object(notify.time, "time", return_value=100):
            self.assertEqual(self.send(), "unavailable")
            self.assertEqual(self.send(), "sent")
            self.assertEqual(self.send(), "cooldown")
            self.assertEqual(self.send(task_id="3124"), "sent")
        with patch.object(notify.time, "time", return_value=701):
            self.assertEqual(self.send(), "sent")

    def test_local_failures(self):
        self.configure(enabled="false")
        self.assertEqual(self.send(), "invalid_input")
        self.configure(url="https://example.invalid")
        self.assertEqual(self.send(), "invalid_input")
        self.configure()
        with patch.dict(os.environ, SERVERCHAN_SENDKEY=""):
            self.assertEqual(self.send(), "missing_key")
        self.tx.assert_not_called()

    def watch(self, statuses, configured=True):
        args = ["--port", "12345", "--instance", "demo", "--task-id", "42", "--event-on", "terminal"]
        if configured:
            args.extend(["--serverchan-config", str(self.cfg)])
        output, err = io.StringIO(), io.StringIO()
        snapshots = [(None, {"instances": {"demo": {"status": s, "task_id": "42",
                                                  "connected": online}}}) for s, online in statuses]
        with patch.object(watcher.client, "get_state_json", side_effect=snapshots) as state, \
             patch.object(watcher.client, "get_logs", side_effect=AssertionError), \
             patch.object(watcher, "_sleep"), redirect_stdout(output), redirect_stderr(err):
            self.assertEqual(watcher.main(args), 0)
            self.assertEqual(state.call_count, len(snapshots))
        self.assertNotIn("exampleOnly", output.getvalue()+err.getvalue())
        return json.loads(output.getvalue()), err.getvalue()

    def test_no_extra_poll_and_no_secrets(self):
        states = [("starting", True), ("running", False), ("running", False), ("succeeded", True)]
        event, _ = self.watch(states, False)
        self.tx.assert_not_called()
        sent, err = self.watch(states)
        self.assertEqual(sent["event"], event["event"])
        self.assertEqual(sent["event"], "task_finished")
        self.assertEqual(err.count("serverchan: sent"), 2)
        self.assertEqual(self.tx.call_count, 2)

    def test_watcher_isolation(self):
        self.tx.side_effect = RuntimeError("exampleOnly")
        event, err = self.watch([("running", True), ("failed", True)])
        self.assertEqual(event["status"], "failed")
        self.assertIn("unavailable", err)
        self.tx.reset_mock()
        self.configure(mode="agent_only")
        self.watch([("running", True), ("failed", True)])
        self.tx.assert_not_called()
