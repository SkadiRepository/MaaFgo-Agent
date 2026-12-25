#!/usr/bin/env python3
"""合成数据 + mock HTTP 的单元测试（不访问真实设备或网络服务）。"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import event_watcher as watcher  # noqa: E402
import maafgo_client as client  # noqa: E402


class FakeResponse:
    def __init__(self, status=200, body=b"", headers=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers = headers or {"Content-Type": "application/json"}
        elif isinstance(body, str):
            body = body.encode("utf-8")
            headers = headers or {"Content-Type": "text/plain; charset=utf-8"}
        self.status = status
        self.headers = headers or {"Content-Type": "application/json"}
        self._body = body

    def read(self, amount=None):
        if amount is None or amount < 0:
            return self._body
        return self._body[:amount]

    def getcode(self):
        return self.status

    def close(self):
        return None


class FakeServer:
    """按 (method, path) 路由的假服务；记录每次调用。"""

    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def open(self, req, timeout=None):
        method = req.get_method()
        url = req.full_url
        path = urllib.parse.urlsplit(url).path
        self.calls.append((method, url, req.data))
        result = self.handler(method, path, req.data)
        if isinstance(result, BaseException):
            raise result
        if isinstance(result, FakeResponse):
            return result
        if isinstance(result, tuple):
            return FakeResponse(*result)
        return FakeResponse(200, result)

    def methods(self):
        return [c[0] for c in self.calls]


def run_client(argv, server):
    out = io.StringIO()
    with mock.patch.object(client, "_open", server.open), \
            contextlib.redirect_stdout(out):
        code = client.main(argv)
    return code, out.getvalue()


def run_watcher(argv, server, monotonic=None):
    out = io.StringIO()
    patches = [mock.patch.object(client, "_open", server.open),
               mock.patch.object(watcher, "_sleep", lambda _s: None)]
    if monotonic is not None:
        patches.append(mock.patch.object(watcher, "_monotonic", monotonic))
    else:
        patches.append(mock.patch.object(watcher, "_monotonic", lambda: 0.0))
    with contextlib.ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        with contextlib.redirect_stdout(out):
            code = watcher.main(argv)
    return code, out.getvalue()


def sequence_handler(queues):
    """queues: {path: [item, ...]}；item 为 FakeResponse/tuple/dict/Exception。"""
    positions = {k: 0 for k in queues}

    def handler(method, path, body):
        items = queues.get(path)
        if not items:
            raise AssertionError(f"unexpected request {method} {path}")
        idx = positions[path]
        positions[path] = min(idx + 1, len(items) - 1)
        item = items[idx]
        if isinstance(item, BaseException):
            raise item
        return item

    return handler


class BaseClientTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.port = 18080

    def write_request(self, payload, name="body.json"):
        path = Path(self.tmp.name) / name
        if isinstance(payload, (dict, list)):
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        else:
            path.write_text(str(payload), encoding="utf-8")
        return path


class ClientValidationTests(BaseClientTest):
    def test_host_and_port_are_validated(self):
        self.assertEqual(client.build_base_url("127.0.0.1", 1234), "http://127.0.0.1:1234/api")
        self.assertEqual(client.build_base_url("localhost", 1234), "http://localhost:1234/api")
        self.assertEqual(client.build_base_url("::1", 1234), "http://[::1]:1234/api")
        for bad in ("example.com", "192.168.1.10", "0.0.0.0", ""):
            with self.assertRaises(client.UsageError):
                client.build_base_url(bad, 1234)
        for bad_port in (0, 70000, "x"):
            with self.assertRaises(client.UsageError):
                client.build_base_url("127.0.0.1", bad_port)

    def test_instance_validation(self):
        self.assertEqual(client.validate_instance("inst-1"), "inst-1")
        for bad in ("", "../x", "a/b", "a\\b", "a b", "a?b", "x" * 129):
            with self.assertRaises(client.UsageError):
                client.validate_instance(bad)

    def test_load_request_body_rules(self):
        raw, payload, digest = client.load_request_body(str(self.write_request({"tasks": [{"type": "synthetic"}]})))
        self.assertEqual(payload["tasks"][0]["type"], "synthetic")
        self.assertEqual(digest, hashlib.sha256(raw).hexdigest())
        ok_local = self.write_request({"callback": "http://127.0.0.1:9999/local"}, "local.json")
        self.assertIsInstance(client.load_request_body(str(ok_local))[1], dict)
        for bad in ("not json", "plain text task", {"callback": "https://example.com/x"},
                    {"p": "ws://example.org/s"}, {"p": "file:///etc/passwd"}, {"p": "\\\\host\\share"}) :
            path = self.write_request(bad, "bad.json")
            with self.assertRaises(client.UsageError):
                client.load_request_body(str(path))
        with self.assertRaises(client.UsageError):
            client.load_request_body(str(Path(self.tmp.name) / "missing.json"))


class ClientHttpTests(BaseClientTest):
    def test_probe_is_read_only(self):
        server = FakeServer(sequence_handler({
            "/api/interface": [{"version": "synthetic", "endpoints": ["/maa/state"]}],
            "/api/maa/state": [{"instances": {"inst-1": {"status": "idle"}}}],
        }))
        code, out = run_client(["--port", str(self.port), "probe"], server)
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertTrue(data["ok"])
        self.assertTrue(data["read_only"])
        self.assertEqual(data["interface"]["json"]["version"], "synthetic")
        self.assertEqual(server.methods(), ["GET", "GET"])
        self.assertEqual([urllib.parse.urlsplit(c[1]).path for c in server.calls],
                         ["/api/interface", "/api/maa/state"])
        self.assertTrue(all(c[2] is None for c in server.calls))

    def test_state_normalization(self):
        idle = client.summarize_instance_state({"instances": [{"id": "a", "status": "idle"}]}, "a")
        self.assertTrue(idle.can_start)
        self.assertEqual(idle.status, "idle")
        busy = client.summarize_instance_state(
            {"instances": {"a": {"state": "running", "task_id": "t-1"}}}, "a")
        self.assertFalse(busy.can_start)
        self.assertTrue(busy.busy)
        self.assertEqual(busy.active_task_ids, ["t-1"])
        self.assertIsNotNone(client.state_blocks_start(busy))
        unknown = client.summarize_instance_state({"instances": {"a": {"foo": 1}}}, "a")
        self.assertFalse(unknown.known)
        self.assertFalse(unknown.can_start)
        weird = client.summarize_instance_state({"instances": {"a": {"status": "suspended"}}}, "a")
        self.assertTrue(weird.unknown_status)
        self.assertFalse(weird.can_start)
        missing = client.summarize_instance_state({"instances": {"b": {"status": "idle"}}}, "a")
        self.assertFalse(missing.found)
        single = client.summarize_instance_state({"status": "idle"}, "any")
        self.assertTrue(single.found and single.can_start)

    def test_state_cli(self):
        server = FakeServer(sequence_handler({
            "/api/maa/state": [{"instances": {"a": {"status": "idle"}}}],
        }))
        code, out = run_client(["--port", str(self.port), "state", "--instance", "a"], server)
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertTrue(data["summary"]["can_start"])
        self.assertEqual(server.methods(), ["GET"])

    def test_logs_cli_normalizes_and_tails(self):
        server = FakeServer(sequence_handler({
            "/api/logs": [{"logs": [{"message": "line-1"}, {"message": "line-2"}, {"message": "line-3"}]}],
        }))
        code, out = run_client(["--port", str(self.port), "logs", "--tail", "2"], server)
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(data["lines"], ["line-2", "line-3"])
        self.assertEqual(data["total_lines"], 3)
        self.assertTrue(data["truncated"])
        self.assertEqual(server.methods(), ["GET"])

    def test_start_defaults_to_dry_run(self):
        body = self.write_request({"tasks": [{"type": "synthetic", "params": {"n": 1}}]})
        server = FakeServer(sequence_handler({
            "/api/maa/state": [{"instances": {"inst-1": {"status": "idle"}}}],
        }))
        code, out = run_client(["--port", str(self.port), "start", "--instance", "inst-1",
                                "--request-file", str(body)], server)
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertTrue(data["dry_run"])
        self.assertFalse(data["submitted"])
        self.assertEqual(data["request_sha256"], hashlib.sha256(body.read_bytes()).hexdigest())
        self.assertEqual(server.methods(), ["GET"])
        self.assertEqual(urllib.parse.urlsplit(server.calls[0][1]).path, "/api/maa/state")

    def test_start_execute_requires_consent(self):
        body = self.write_request({"tasks": [{"type": "synthetic"}]})
        server = FakeServer(sequence_handler({
            "/api/maa/state": [{"instances": {"inst-1": {"status": "idle"}}}],
        }))
        code, out = run_client(["--port", str(self.port), "start", "--instance", "inst-1",
                                "--request-file", str(body), "--execute"], server)
        self.assertEqual(code, client.EXIT_BLOCKED)
        self.assertFalse(json.loads(out)["ok"])
        self.assertNotIn("POST", server.methods())

    def test_start_execute_blocked_when_busy_or_unknown(self):
        body = self.write_request({"tasks": [{"type": "synthetic"}]})
        for state in ({"instances": {"inst-1": {"status": "running", "task_id": "t-1"}}},
                      {"instances": {"inst-1": {"foo": "bar"}}},
                      {"instances": {"other": {"status": "idle"}}}):
            server = FakeServer(sequence_handler({"/api/maa/state": [state]}))
            code, out = run_client(["--port", str(self.port), "start", "--instance", "inst-1",
                                    "--request-file", str(body), "--execute", "--consent"], server)
            self.assertEqual(code, client.EXIT_BLOCKED)
            data = json.loads(out)
            self.assertFalse(data["ok"])
            self.assertNotIn("submitted", data)
            self.assertEqual(server.methods(), ["GET"])

    def test_start_execute_single_post_and_no_retry(self):
        body = self.write_request({"tasks": [{"type": "synthetic"}]})
        idle = {"instances": {"inst-1": {"status": "idle"}}}
        server = FakeServer(sequence_handler({
            "/api/maa/state": [idle],
            "/api/maa/instances/inst-1/tasks/start": [(500, {"error": "synthetic failure"})],
        }))
        code, out = run_client(["--port", str(self.port), "start", "--instance", "inst-1",
                                "--request-file", str(body), "--execute", "--consent"], server)
        self.assertEqual(code, client.EXIT_TRANSPORT)
        self.assertEqual(server.methods(), ["GET", "POST"])
        post = server.calls[1]
        self.assertEqual(post[2], body.read_bytes())
        self.assertEqual(json.loads(out)["response"]["http_status"], 500)

        server_ok = FakeServer(sequence_handler({
            "/api/maa/state": [idle],
            "/api/maa/instances/inst-1/tasks/start": [(200, {"ok": True, "task_id": "t-new"})],
        }))
        code, out = run_client(["--port", str(self.port), "start", "--instance", "inst-1",
                                "--request-file", str(body), "--execute", "--consent"], server_ok)
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertTrue(data["submitted"])
        self.assertTrue(data["ok"])
        self.assertEqual(server_ok.methods(), ["GET", "POST"])

    def test_stop_requires_verified_path(self):
        server = FakeServer(sequence_handler({
            "/api/interface": [{"version": "synthetic", "endpoints": ["/maa/state"]}],
        }))
        code, out = run_client(["--port", str(self.port), "stop", "--instance", "a",
                                "--task-id", "t-1", "--execute", "--consent"], server)
        self.assertEqual(code, client.EXIT_BLOCKED)
        self.assertNotIn("POST", server.methods())
        self.assertEqual(server.methods(), ["GET"])

    def test_stop_dry_run_and_execute_by_task_id(self):
        iface = {"routes": ["/api/maa/instances/{instance}/tasks/stop"]}
        busy = {"instances": {"a": {"status": "running", "task_id": "t-1"}}}
        idle = {"instances": {"a": {"status": "idle"}}}
        for state, task_id, expect_code, expect_post in (
                (busy, "t-1", 0, False),
                (idle, "t-1", client.EXIT_BLOCKED, False),
                (busy, "t-2", client.EXIT_BLOCKED, False),
                (busy, "t-1", 0, True)):
            extra = ["--execute", "--consent"] if expect_post else []
            server = FakeServer(sequence_handler({
                "/api/interface": [iface],
                "/api/maa/state": [state],
                "/api/maa/instances/a/tasks/stop": [(200, {"ok": True})],
            }))
            code, out = run_client(["--port", str(self.port), "stop", "--instance", "a",
                                    "--task-id", task_id] + extra, server)
            self.assertEqual(code, expect_code, out)
            data = json.loads(out)
            if expect_code != 0:
                self.assertNotIn("POST", server.methods())
                continue
            self.assertTrue(data["stop_path_verified"])
            self.assertEqual(data["submitted"], expect_post)
            if expect_post:
                post = [c for c in server.calls if c[0] == "POST"]
                self.assertEqual(len(post), 1)
                self.assertEqual(json.loads(post[0][2].decode("utf-8")), {"task_id": "t-1"})
                self.assertEqual(urllib.parse.urlsplit(post[0][1]).path,
                                 "/api/maa/instances/a/tasks/stop")


class WatcherTests(BaseClientTest):
    def base_argv(self, extra=None):
        argv = ["--port", str(self.port), "--instance", "a", "--task-id", "t-1",
                "--interval", "1", "--timeout", "30"]
        return argv + (extra or [])

    def test_task_finished_event_single_notification(self):
        server = FakeServer(sequence_handler({
            "/api/maa/state": [
                {"instances": {"a": {"status": "running", "task_id": "t-1"}}},
                {"instances": {"a": {"status": "idle"}}},
            ],
            "/api/logs": [b"line-1\n", b"line-1\nline-2\n"],
        }))
        code, out = run_watcher(self.base_argv(), server)
        self.assertEqual(code, 0)
        lines = [ln for ln in out.splitlines() if ln.strip()]
        self.assertEqual(len(lines), 1)
        event = json.loads(lines[0])
        self.assertEqual(event["event"], "task_finished")
        self.assertEqual(event["instance"], "a")
        self.assertEqual(event["task_id"], "t-1")
        self.assertIn("timestamp", event)
        self.assertTrue(set(server.methods()) == {"GET"})

    def test_task_changed_event(self):
        server = FakeServer(sequence_handler({
            "/api/maa/state": [
                {"instances": {"a": {"status": "running", "task_id": "t-1"}}},
                {"instances": {"a": {"status": "running", "task_id": "t-2"}}},
            ],
            "/api/logs": [b"same\n"],
        }))
        code, out = run_watcher(self.base_argv(), server)
        self.assertEqual(code, 0)
        event = json.loads(out.strip())
        self.assertEqual(event["event"], "task_changed")
        self.assertEqual(event["details"]["active_task_ids"], ["t-2"])
        self.assertEqual(set(server.methods()), {"GET"})

    def test_log_event(self):
        server = FakeServer(sequence_handler({
            "/api/maa/state": [{"instances": {"a": {"status": "running", "task_id": "t-1"}}}],
            "/api/logs": [b"old\n", b"old\nnew for t-1\n"],
        }))
        code, out = run_watcher(self.base_argv(), server)
        self.assertEqual(code, 0)
        event = json.loads(out.strip())
        self.assertEqual(event["event"], "log")
        self.assertEqual(event["details"]["lines"], ["new for t-1"])
        self.assertEqual(event["details"]["task_id_line_count"], 1)

    def test_state_changed_event(self):
        server = FakeServer(sequence_handler({
            "/api/maa/state": [
                {"instances": {"a": {"status": "starting", "task_id": "t-1"}}},
                {"instances": {"a": {"status": "running", "task_id": "t-1"}}},
            ],
            "/api/logs": [b"same\n"],
        }))
        code, out = run_watcher(self.base_argv(), server)
        self.assertEqual(code, 0)
        event = json.loads(out.strip())
        self.assertEqual(event["event"], "state_changed")
        self.assertEqual(event["details"]["previous_status"], "starting")
        self.assertEqual(event["status"], "running")

    def test_timeout_event(self):
        server = FakeServer(sequence_handler({
            "/api/maa/state": [{"instances": {"a": {"status": "running", "task_id": "t-1"}}}],
            "/api/logs": [b"same\n"],
        }))
        ticks = iter([0.0, 1000.0] + [1000.0] * 20)
        code, out = run_watcher(self.base_argv(), server, monotonic=lambda: next(ticks))
        self.assertEqual(code, 0)
        event = json.loads(out.strip())
        self.assertEqual(event["event"], "timeout")
        self.assertEqual(event["task_id"], "t-1")
        self.assertEqual(set(server.methods()), {"GET"})

    def test_baseline_inactive_and_changed(self):
        for state, expected in (
                ({"instances": {"a": {"status": "idle"}}}, "task_finished"),
                ({"instances": {"a": {"status": "running", "task_id": "t-9"}}}, "task_changed")):
            server = FakeServer(sequence_handler({
                "/api/maa/state": [state],
                "/api/logs": [b""],
            }))
            code, out = run_watcher(self.base_argv(), server)
            self.assertEqual(code, 0)
            event = json.loads(out.strip())
            self.assertEqual(event["event"], expected)
            self.assertEqual(server.methods(), ["GET", "GET"])

    def test_transport_error_emits_error_event(self):
        server = FakeServer(sequence_handler({
            "/api/maa/state": [urllib.error.URLError("synthetic offline")],
            "/api/logs": [b""],
        }))
        code, out = run_watcher(self.base_argv(), server)
        self.assertEqual(code, client.EXIT_TRANSPORT)
        event = json.loads(out.strip())
        self.assertEqual(event["event"], "error")
        self.assertEqual(event["task_id"], "t-1")

    def test_poll_errors_stop_after_limit(self):
        offline = urllib.error.URLError("synthetic offline")
        server = FakeServer(sequence_handler({
            "/api/maa/state": [
                {"instances": {"a": {"status": "running", "task_id": "t-1"}}},
                offline, offline, offline,
            ],
            "/api/logs": [b"same\n"],
        }))
        code, out = run_watcher(self.base_argv(["--max-errors", "3"]), server)
        self.assertEqual(code, client.EXIT_TRANSPORT)
        event = json.loads(out.strip())
        self.assertEqual(event["event"], "error")
        self.assertEqual(event["details"]["consecutive_errors"], 3)
        # 基线 2 次 GET（state + logs）+ 3 次失败轮询。
        self.assertEqual(server.methods().count("GET"), 2 + 3)


if __name__ == "__main__":
    unittest.main()
