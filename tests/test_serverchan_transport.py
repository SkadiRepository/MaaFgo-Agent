#!/usr/bin/env python3
"""Unit tests for the Server酱 transport. All HTTP is simulated."""

import contextlib
import http.client
import importlib.util
import io
import json
import ssl
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
TRANSPORT_PATH = ROOT / "integrations" / "serverchan" / "transport.py"


def _load_transport():
    spec = importlib.util.spec_from_file_location(
        "serverchan_transport_under_test", TRANSPORT_PATH
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load Server酱 transport module")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


transport = _load_transport()


def _json_bytes(value):
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


class FakeResponse:
    def __init__(self, status=200, body=b"", headers=None, read_error=None):
        self.status = status
        self.body = body
        self.headers = {
            str(name).lower(): value for name, value in (headers or {}).items()
        }
        self.read_error = read_error
        self.read_sizes = []
        self.closed = False

    def read(self, amount=-1):
        self.read_sizes.append(amount)
        if self.read_error is not None:
            raise self.read_error
        data = bytes(self.body)
        if amount is None or amount < 0:
            return data
        return data[:amount]

    def getheader(self, name, default=None):
        return self.headers.get(str(name).lower(), default)

    def getheaders(self):
        return list(self.headers.items())

    def close(self):
        self.closed = True


class FakeConnection:
    def __init__(self, server, host, timeout, context):
        self.server = server
        self.host = host
        self.timeout = timeout
        self.context = context
        self.event = None
        self.closed = False

    def request(self, method, path, body=None, headers=None):
        self.server.requests.append(
            {
                "host": self.host,
                "method": method,
                "path": path,
                "body": body,
                "headers": dict(headers or {}),
                "timeout": self.timeout,
                "context": self.context,
            }
        )
        if not self.server.script:
            raise AssertionError("unexpected simulated HTTP attempt")
        self.event = self.server.script.pop(0)
        self.server.attempted.append(self.event)
        if self.event["request_error"] is not None:
            raise self.event["request_error"]

    def getresponse(self):
        if self.event is None:
            raise AssertionError("getresponse called before request")
        if self.event["getresponse_error"] is not None:
            raise self.event["getresponse_error"]
        response = FakeResponse(
            status=self.event["status"],
            body=self.event["body"],
            headers=self.event["headers"],
            read_error=self.event["read_error"],
        )
        self.server.responses.append(response)
        return response

    def close(self):
        self.closed = True


class FakeServer:
    """A scripted replacement for http.client.HTTPSConnection."""

    def __init__(self):
        self.script = []
        self.connections = []
        self.requests = []
        self.responses = []
        self.attempted = []

    def add(
        self,
        status=200,
        body=None,
        *,
        headers=None,
        read_error=None,
        request_error=None,
        getresponse_error=None,
    ):
        if body is None:
            body = _json_bytes({"code": 0, "data": {"errno": 0}})
        elif isinstance(body, (dict, list)):
            body = _json_bytes(body)
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.script.append(
            {
                "status": status,
                "body": bytes(body),
                "headers": dict(headers or {}),
                "read_error": read_error,
                "request_error": request_error,
                "getresponse_error": getresponse_error,
            }
        )
        return self

    def factory(self, host, timeout=None, context=None):
        connection = FakeConnection(self, host, timeout, context)
        self.connections.append(connection)
        return connection


def _call(
    server,
    key="SCTAbC_1-2",
    title="title",
    body="body",
    **kwargs,
):
    with mock.patch.object(
        transport.http.client, "HTTPSConnection", server.factory
    ):
        with mock.patch.object(transport.time, "sleep") as sleeper:
            result = transport.send(key, title, body, **kwargs)
    return result, sleeper


def _delays(sleeper):
    return [call.args[0] for call in sleeper.call_args_list]


class RouteTests(unittest.TestCase):
    def test_scx_route_utf8_form_and_tls(self):
        server = FakeServer().add(
            status=200,
            body={
                "code": 0,
                "message": "",
                "data": {"pushid": "1", "error": "SUCCESS", "errno": 0},
            },
        )
        key = "scx-1-test"
        title = "构建完成 ✓"
        body = "第一行\n第二行 & a=b"

        result, sleeper = _call(server, key=key, title=title, body=body)

        self.assertEqual(result, "sent")
        sleeper.assert_not_called()
        self.assertEqual(len(server.requests), 1)
        self.assertEqual(len(server.connections), 1)

        request = server.requests[0]
        self.assertEqual(request["host"], "1.max.ft07.com")
        self.assertEqual(request["method"], "POST")
        self.assertEqual(request["path"], "/scx-1-test.send")
        self.assertEqual(request["timeout"], 4)
        self.assertIsNotNone(request["context"])
        self.assertEqual(request["context"].verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(request["context"].check_hostname)

        headers = {name.lower(): value for name, value in request["headers"].items()}
        self.assertTrue(
            headers["content-type"].startswith(
                "application/x-www-form-urlencoded"
            )
        )
        self.assertIn("utf-8", headers["content-type"].lower())

        self.assertIsInstance(request["body"], bytes)
        fields = urllib.parse.parse_qs(
            request["body"].decode("ascii"),
            encoding="utf-8",
            errors="strict",
            strict_parsing=True,
        )
        self.assertEqual(set(fields), {"title", "desp"})
        self.assertEqual(fields["title"], [title])
        self.assertEqual(fields["desp"], [body])

        self.assertTrue(server.connections[0].closed)
        self.assertTrue(server.responses[0].closed)

    def test_sctp_route_uses_uid_subdomain_and_send_prefix(self):
        server = FakeServer().add(status=200, body={"errno": 0})
        key = "sctp2ttest"

        result, sleeper = _call(server, key=key)

        self.assertEqual(result, "sent")
        sleeper.assert_not_called()
        self.assertEqual(len(server.requests), 1)
        request = server.requests[0]
        self.assertEqual(request["host"], "2.push.ft07.com")
        self.assertEqual(request["method"], "POST")
        self.assertEqual(request["path"], "/send/sctp2ttest.send")

    def test_sct_route_fixed_host_and_case_preserved(self):
        for key in ("SCTAbC_1-2", "SCT123TAbC_1-2"):
            with self.subTest(key=key):
                server = FakeServer().add(
                    status=200, body={"code": 0, "errno": 0}
                )
                result, sleeper = _call(server, key=key)
                self.assertEqual(result, "sent")
                sleeper.assert_not_called()
                self.assertEqual(len(server.requests), 1)
                request = server.requests[0]
                self.assertEqual(request["host"], "sctapi.ftqq.com")
                self.assertEqual(request["method"], "POST")
                self.assertEqual(request["path"], f"/{key}.send")

    def test_individually_accepted_allowed_characters(self):
        cases = (
            ("scx-1-aBZ09_-", "1.max.ft07.com", "/scx-1-aBZ09_-.send"),
            (
                "sctp1t-aBZ09_-",
                "1.push.ft07.com",
                "/send/sctp1t-aBZ09_-.send",
            ),
            ("SCT-aBZ09_", "sctapi.ftqq.com", "/SCT-aBZ09_.send"),
        )
        for key, host, path in cases:
            with self.subTest(key=key):
                server = FakeServer().add(body={"code": 0})
                result, _ = _call(server, key=key)
                self.assertEqual(result, "sent")
                self.assertEqual(server.requests[0]["host"], host)
                self.assertEqual(server.requests[0]["path"], path)


class InvalidKeyTests(unittest.TestCase):
    def test_malformed_keys_are_rejected_before_any_connection(self):
        invalid_keys = (
            None,
            12345,
            b"SCTAbC",
            "",
            "SCT",
            "sctAbC",
            "sctp123TAbC",
            "scx-abc-AbC",
            "scx-0-AbC",
            "scx-123456789012345678901-AbC",
            "scx-123-",
            "scx-123-AbC.extra",
            "scx-123-AbC/x",
            "scx-123-AbC\\x",
            "scx-123-AbC\n",
            "scx-123-AbC\r",
            "scx-123-AbC\x00",
            "scx-123-AbC\tx",
            "scx-123-Ab C",
            " scx-123-AbC",
            "scx-123-AbC?x=1",
            "scx-123-AbC#x",
            "scx-123-AbC%00",
            "sctp123t",
            "sctp123tabc.extra",
            "sctp123tabc/x",
            "sctp123tabc?x=1",
            "sctp123tabc\n",
            "sctp123Tabc",
            "sctpabc tabc",
            "sctp-123tabc",
            "SCTabc.def",
            "SCTabc/def",
            "SCTabc\\def",
            "SCTabc?x=1",
            "SCTabc#frag",
            "SCTabc%2Fdef",
            "SCTabc\n",
            "SCTabc\r",
            "SCTabc\x00",
            "SCTabc\tdef",
            "SCTabc\x7f",
            "SCTabc\u0085",
            "SCTabc\u2028",
            "SCTabcé",
            "scx-１２３-AbC",
            "https://sctapi.ftqq.com/SCTabc.send",
        )
        server = FakeServer()

        with mock.patch.object(
            transport.http.client, "HTTPSConnection", server.factory
        ):
            for key in invalid_keys:
                with self.subTest(key=repr(key)):
                    self.assertEqual(
                        transport.send(key, "title", "body"), "invalid_key"
                    )
                    self.assertEqual(
                        transport.send(key, "title", "body", retries=2),
                        "invalid_key",
                    )

        self.assertEqual(server.connections, [])
        self.assertEqual(server.requests, [])


class ResponseValidationTests(unittest.TestCase):
    def assert_sent(self, body, status=200):
        server = FakeServer().add(status=status, body=body)
        result, sleeper = _call(server)
        self.assertEqual(result, "sent")
        self.assertEqual(len(server.requests), 1)
        sleeper.assert_not_called()
        self.assertTrue(server.connections[0].closed)
        self.assertTrue(server.responses[0].closed)
        return server

    def assert_rejected(self, body, status=200, *, headers=None):
        server = FakeServer().add(status=status, body=body, headers=headers)
        result, sleeper = _call(server, retries=2)
        self.assertEqual(result, "rejected")
        self.assertEqual(len(server.requests), 1)
        sleeper.assert_not_called()
        self.assertTrue(server.connections[0].closed)
        self.assertTrue(server.responses[0].closed)
        return server

    def test_documented_success_shapes(self):
        for body in (
            {"code": 0},
            {"errno": 0},
            {"code": 0, "errno": 0},
            {"code": 0, "message": "", "data": {"errno": 0}},
            {"errno": 0, "data": {"errno": 0, "error": "SUCCESS"}},
            {"code": 0, "data": None},
            {"code": 0, "message": "ok", "data": []},
        ):
            with self.subTest(body=body):
                self.assert_sent(body)

        self.assert_sent({"code": 0}, status=201)
        self.assert_sent({"code": 0}, status=299)

    def test_utf8_bom_and_whitespace_json_are_accepted(self):
        raw = b"\xef\xbb\xbf \n" + _json_bytes({"code": 0})
        self.assert_sent(raw)

    def test_invalid_json_and_non_object_json_are_rejected(self):
        for body in (
            b"",
            b"not json",
            b"<html>200 OK</html>",
            b"[]",
            b'"0"',
            b'"ok"',
            b"null",
            b"0",
            b"true",
            b"{}",
            b"\xff\xfe\x00",
        ):
            with self.subTest(body=body):
                self.assert_rejected(body)

    def test_strict_zero_required_for_success_fields(self):
        for body in (
            {"code": 1},
            {"errno": 1},
            {"code": 40001, "errno": 0},
            {"code": 0, "errno": 1},
            {"code": 1, "errno": 0},
            {"code": "0"},
            {"errno": "0"},
            {"code": False},
            {"errno": False},
            {"code": 0.0},
            {"errno": 0.0},
            {"code": None},
            {"errno": None},
            {"success": True},
            {"ok": True},
            {"message": "ok"},
            {"code": 0, "errno": None},
            {"code": 0, "errno": "0"},
            {"code": 0, "errno": False},
        ):
            with self.subTest(body=body):
                self.assert_rejected(body)

    def test_nested_data_errno_nonzero_is_rejected_even_with_top_level_success(self):
        for body in (
            {"code": 0, "data": {"errno": 1}},
            {"code": 0, "data": {"errno": -1}},
            {"code": 0, "data": {"errno": 40001, "error": "FAIL"}},
            {"errno": 0, "data": {"errno": 1}},
            {"code": 0, "errno": 0, "data": {"errno": 2}},
            {"code": 0, "data": {"errno": "0"}},
            {"code": 0, "data": {"errno": False}},
            {"code": 0, "data": {"errno": None}},
            {"code": 0, "data": {"errno": 0.0}},
        ):
            with self.subTest(body=body):
                self.assert_rejected(body)

    def test_non_2xx_redirects_and_client_errors_are_rejected_without_retry(self):
        for status in (300, 301, 302, 303, 307, 308, 400, 401, 403, 404, 409, 422, 429):
            with self.subTest(status=status):
                server = self.assert_rejected(
                    {"code": 0},
                    status=status,
                    headers={"Location": "https://evil.example/redirect"},
                )
                self.assertEqual(server.requests[0]["host"], "sctapi.ftqq.com")
                self.assertNotIn("evil.example", server.requests[0]["path"])

    def test_response_limit_is_enforced(self):
        valid = _json_bytes({"code": 0})
        huge = valid + b" " * (transport.MAX_RESPONSE_BYTES + 10)
        server = self.assert_rejected(huge)
        self.assertEqual(
            server.responses[0].read_sizes,
            [transport.MAX_RESPONSE_BYTES + 1],
        )

        exactly_max = b" " * (transport.MAX_RESPONSE_BYTES - len(valid)) + valid
        self.assertEqual(len(exactly_max), transport.MAX_RESPONSE_BYTES)
        server = self.assert_sent(exactly_max)
        self.assertEqual(
            server.responses[0].read_sizes,
            [transport.MAX_RESPONSE_BYTES + 1],
        )


class RetryTests(unittest.TestCase):
    def test_5xx_retries_with_backoff_then_succeeds(self):
        server = (
            FakeServer()
            .add(status=503, body={"code": 0})
            .add(status=500, body={"code": 0})
            .add(status=200, body={"code": 0, "data": {"errno": 0}})
        )
        result, sleeper = _call(server, retries=2, timeout=7)

        self.assertEqual(result, "sent")
        self.assertEqual(len(server.requests), 3)
        self.assertEqual([request["timeout"] for request in server.requests], [7, 7, 7])
        self.assertEqual(_delays(sleeper), [0.25, 0.5])
        self.assertTrue(all(conn.closed for conn in server.connections))
        self.assertTrue(all(resp.closed for resp in server.responses))

    def test_default_retries_is_one_and_exhausted_5xx_is_unavailable(self):
        server = FakeServer().add(status=500).add(status=502)
        result, sleeper = _call(server)

        self.assertEqual(result, "unavailable")
        self.assertEqual(len(server.requests), 2)
        self.assertEqual(_delays(sleeper), [0.25])
        self.assertTrue(all(conn.closed for conn in server.connections))
        self.assertTrue(all(resp.closed for resp in server.responses))

    def test_retries_zero_and_negative_attempt_once(self):
        for retries in (0, -1, -20):
            with self.subTest(retries=retries):
                server = FakeServer().add(status=503)
                result, sleeper = _call(server, retries=retries)
                self.assertEqual(result, "unavailable")
                self.assertEqual(len(server.requests), 1)
                sleeper.assert_not_called()

    def test_retries_are_capped_at_two(self):
        server = FakeServer().add(status=500).add(status=502).add(status=503)
        result, sleeper = _call(server, retries=99)

        self.assertEqual(result, "unavailable")
        self.assertEqual(len(server.requests), 3)
        self.assertEqual(_delays(sleeper), [0.25, 0.5])

    def test_5xx_then_client_error_is_rejected_without_extra_retry(self):
        server = FakeServer().add(status=502).add(status=403, body={"code": 0})
        result, sleeper = _call(server, retries=2)

        self.assertEqual(result, "rejected")
        self.assertEqual(len(server.requests), 2)
        self.assertEqual(_delays(sleeper), [0.25])

    def test_transient_transport_errors_retry_then_succeed(self):
        error_factories = (
            ("timeout", lambda: TimeoutError("timed out")),
            ("reset", lambda: ConnectionResetError("reset by peer")),
            ("oserror", lambda: OSError("network unreachable")),
            (
                "remote-disconnect",
                lambda: http.client.RemoteDisconnected("closed"),
            ),
            ("tls", lambda: ssl.SSLError("temporary TLS failure")),
        )
        for name, make_error in error_factories:
            with self.subTest(error=name):
                server = (
                    FakeServer()
                    .add(request_error=make_error())
                    .add(body={"code": 0})
                )
                result, sleeper = _call(server, retries=1)

                self.assertEqual(result, "sent")
                self.assertEqual(len(server.requests), 2)
                self.assertEqual(_delays(sleeper), [0.25])
                self.assertTrue(all(conn.closed for conn in server.connections))

    def test_response_read_transport_errors_retry_then_succeed(self):
        error_factories = (
            ("read-timeout", lambda: TimeoutError("read timed out")),
            ("incomplete-read", lambda: http.client.IncompleteRead(b"")),
        )
        for name, make_error in error_factories:
            with self.subTest(error=name):
                server = (
                    FakeServer()
                    .add(status=200, body=b"", read_error=make_error())
                    .add(status=200, body={"errno": 0})
                )
                result, sleeper = _call(server, retries=1)

                self.assertEqual(result, "sent")
                self.assertEqual(len(server.requests), 2)
                self.assertEqual(_delays(sleeper), [0.25])
                self.assertTrue(all(conn.closed for conn in server.connections))
                self.assertTrue(all(resp.closed for resp in server.responses))

    def test_persistent_transport_errors_exhaust_and_return_unavailable(self):
        server = (
            FakeServer()
            .add(request_error=TimeoutError("one"))
            .add(request_error=ConnectionResetError("two"))
            .add(request_error=OSError("three"))
        )
        result, sleeper = _call(server, retries=2)

        self.assertEqual(result, "unavailable")
        self.assertEqual(len(server.requests), 3)
        self.assertEqual(_delays(sleeper), [0.25, 0.5])
        self.assertTrue(all(conn.closed for conn in server.connections))

    def test_non_transport_unexpected_error_is_unavailable_without_retry(self):
        server = FakeServer().add(request_error=ValueError("unexpected"))
        result, sleeper = _call(server, retries=2)

        self.assertEqual(result, "unavailable")
        self.assertEqual(len(server.requests), 1)
        sleeper.assert_not_called()

    def test_sleep_failure_never_escapes(self):
        server = FakeServer().add(status=500).add(body={"code": 0})
        with mock.patch.object(
            transport.http.client, "HTTPSConnection", server.factory
        ):
            with mock.patch.object(
                transport.time, "sleep", side_effect=RuntimeError("clock")
            ):
                result = transport.send("SCTAbC_1-2", "title", "body", retries=1)
        self.assertEqual(result, "sent")
        self.assertEqual(len(server.requests), 2)


class SafetyTests(unittest.TestCase):
    def test_invalid_arguments_never_raise_or_connect(self):
        server = FakeServer()
        with mock.patch.object(
            transport.http.client, "HTTPSConnection", server.factory
        ):
            for title, body in (
                (None, "body"),
                ("title", None),
                (123, "body"),
                ("title", 456),
                (["title"], {"body": 1}),
            ):
                with self.subTest(title=title, body=body):
                    self.assertEqual(
                        transport.send("SCTAbC_1-2", title, body),
                        "unavailable",
                    )

            self.assertEqual(
                transport.send("SCTAbC_1-2", "\ud800", "body"),
                "unavailable",
            )
            for bad_timeout in (
                0,
                -1,
                float("nan"),
                float("inf"),
                float("-inf"),
                "not-a-number",
                None,
            ):
                with self.subTest(timeout=bad_timeout):
                    self.assertEqual(
                        transport.send(
                            "SCTAbC_1-2", "title", "body", timeout=bad_timeout
                        ),
                        "unavailable",
                    )

        self.assertEqual(server.connections, [])
        self.assertEqual(server.requests, [])

    def test_no_stdout_stderr_print_or_secret_in_result(self):
        key = "scx-987654-SuperSecret_Token-123"
        title = "私密标题 secret title"
        body = "私密正文 secret body"
        echo = f"echo {key} https://{key}.max.ft07.com/{key}.send"

        cases = (
            (
                "sent",
                key,
                FakeServer().add(
                    body={
                        "code": 0,
                        "message": echo,
                        "data": {"errno": 0, "error": echo},
                    }
                ),
                {},
            ),
            (
                "rejected",
                key,
                FakeServer().add(
                    body={"code": 7, "message": echo, "data": {"errno": 1}}
                ),
                {},
            ),
            (
                "unavailable",
                key,
                FakeServer()
                .add(request_error=OSError(echo))
                .add(request_error=OSError(echo)),
                {"retries": 1},
            ),
            (
                "invalid_key",
                "scx-123-SuperSecret/../../leak\n",
                FakeServer(),
                {},
            ),
        )

        for expected, candidate_key, server, kwargs in cases:
            with self.subTest(expected=expected):
                stdout = io.StringIO()
                stderr = io.StringIO()
                with mock.patch.object(
                    transport.http.client, "HTTPSConnection", server.factory
                ):
                    with mock.patch("builtins.print") as fake_print:
                        with mock.patch.object(transport.time, "sleep"):
                            with contextlib.redirect_stdout(stdout):
                                with contextlib.redirect_stderr(stderr):
                                    result = transport.send(
                                        candidate_key, title, body, **kwargs
                                    )

                self.assertEqual(result, expected)
                self.assertIn(
                    result, {"sent", "invalid_key", "rejected", "unavailable"}
                )
                self.assertEqual(fake_print.call_count, 0)
                self.assertEqual(stdout.getvalue(), "")
                self.assertEqual(stderr.getvalue(), "")
                for forbidden in (
                    key,
                    candidate_key,
                    "SuperSecret",
                    title,
                    body,
                    "https://",
                    "ft07",
                    "ftqq",
                    echo,
                ):
                    self.assertNotIn(forbidden, result)
                if expected != "invalid_key":
                    self.assertTrue(server.requests)
                    self.assertEqual(server.requests[0]["host"], "987654.max.ft07.com")


if __name__ == "__main__":
    unittest.main()
