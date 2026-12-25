#!/usr/bin/env python3
"""本机 MXU 兼容接口只读探测与受保护提交客户端（Python 3.10+ 标准库）。

仅连接回环地址 http://127.0.0.1:<显式端口>/api：
  GET  /interface
  GET  /maa/state
  GET  /logs
  POST /maa/instances/{instance}/tasks/start   （受保护，默认 dry-run）
  POST /maa/instances/{instance}/tasks/stop    （仅当 /interface 可验证该路径）

不重试、不跟随重定向、不访问外部网络。所有命令向 stdout 输出单条 JSON。
"""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

USER_AGENT = "maafgo-local-client/1.0"
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_REQUEST_BYTES = 256 * 1024
MAX_LOG_LINES = 5000
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
DEFAULT_STOP_TEMPLATE = "/maa/instances/{instance}/tasks/stop"

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_BLOCKED = 3
EXIT_TRANSPORT = 4

BUSY_STATUS = {
    "running", "busy", "executing", "in_progress", "processing",
    "started", "starting", "active", "pending", "queued", "stopping",
}
IDLE_STATUS = {
    "idle", "ready", "stopped", "finished", "completed", "done", "failed",
    "error", "succeeded", "not_running", "terminated", "canceled",
    "cancelled", "timeout",
}
TASK_ID_KEYS = {"task_id", "taskid", "current_task_id", "currenttaskid"}
BOOL_BUSY_KEYS = {"running", "is_running", "busy", "in_progress", "active"}
STATUS_KEYS = {"state", "status", "phase", "overall_status"}
INSTANCE_ID_KEYS = ("id", "name", "instance_id", "instance", "uuid")

_REMOTE_URL_RE = re.compile(r"^(?:https?|wss?|ftp|file):", re.IGNORECASE)
_URL_SCHEMES = {"http", "https", "ws", "wss", "ftp"}
_IPV6_LOOPBACK = ipaddress.IPv6Address("::1")
_INSTANCE_BAD_RE = re.compile(r"[/\\?#%\s\x00-\x1f\x7f]")


class ClientError(Exception):
    """带退出码的客户端错误。"""

    def __init__(self, message: str, exit_code: int = EXIT_USAGE,
                 details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.exit_code = exit_code
        self.details = details or {}


class UsageError(ClientError):
    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message, EXIT_USAGE, details)


class BlockedError(ClientError):
    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message, EXIT_BLOCKED, details)


class TransportError(ClientError):
    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message, EXIT_TRANSPORT, details)


@dataclass
class HttpResponse:
    status: int
    headers: dict[str, str]
    body: bytes
    url: str

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")

    def json_or_none(self) -> Any:
        try:
            return json.loads(self.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None


@dataclass
class StateSummary:
    instance: str
    found: bool
    known: bool
    busy: bool
    can_start: bool
    unknown_status: bool
    statuses: list[str] = field(default_factory=list)
    task_ids: list[str] = field(default_factory=list)
    active_task_ids: list[str] = field(default_factory=list)

    @property
    def status(self) -> str:
        if self.busy:
            return self.statuses[0] if self.statuses else "running"
        if self.known and not self.unknown_status:
            return self.statuses[0] if self.statuses else "idle"
        return "unknown"

    def to_dict(self) -> dict[str, Any]:
        return {
            "instance": self.instance,
            "found": self.found,
            "known": self.known,
            "busy": self.busy,
            "can_start": self.can_start,
            "unknown_status": self.unknown_status,
            "status": self.status,
            "statuses": list(self.statuses),
            "task_ids": list(self.task_ids),
            "active_task_ids": list(self.active_task_ids),
        }


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        raise urllib.error.HTTPError(req.full_url, code, "重定向已拒绝", headers, fp)


# 测试通过替换此可调用对象注入 mock。
_open: Callable[..., Any] = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect).open


def http_request(method: str, url: str, body: bytes | None = None,
                 timeout: float = 5.0,
                 headers: dict[str, str] | None = None) -> HttpResponse:
    """单次 HTTP 请求；不重试、不跟随重定向。"""
    if timeout <= 0:
        raise UsageError("--timeout 必须大于 0")
    send_headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if headers:
        send_headers.update(headers)
    req = urllib.request.Request(url, data=body, method=method, headers=send_headers)
    try:
        resp = _open(req, timeout=timeout)
        try:
            status = int(getattr(resp, "status", None) or resp.getcode())
            resp_headers = {str(k).lower(): str(v) for k, v in dict(resp.headers).items()}
            raw = resp.read(MAX_RESPONSE_BYTES + 1)
        finally:
            close = getattr(resp, "close", None)
            if callable(close):
                close()
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read(MAX_RESPONSE_BYTES + 1)
        except Exception:  # pragma: no cover - 防御性
            raw = b""
        status = int(exc.code)
        resp_headers = {str(k).lower(): str(v) for k, v in dict(exc.headers or {}).items()}
        if 300 <= status < 400:
            raise TransportError(f"收到重定向 {status}，已拒绝跟随", {"status": status})
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise TransportError(f"连接本机接口失败：{exc}")
    if len(raw) > MAX_RESPONSE_BYTES:
        raise TransportError("响应体超过大小上限")
    return HttpResponse(status, resp_headers, raw, url)


def validate_host(host: str) -> str:
    h = (host or "").strip().lower()
    if h not in LOOPBACK_HOSTS:
        raise UsageError("仅允许连接本机回环地址（127.0.0.1 / localhost / ::1），不接受外部主机")
    return h


def validate_port(port: Any) -> int:
    try:
        value = int(port)
    except (TypeError, ValueError):
        raise UsageError("--port 必须是显式整数端口")
    if not 1 <= value <= 65535:
        raise UsageError("--port 必须在 1-65535 之间")
    return value


def validate_instance(instance: str) -> str:
    value = (instance or "").strip()
    if not value or len(value) > 128 or _INSTANCE_BAD_RE.search(value) or ".." in value:
        raise UsageError("实例名无效：需为 1-128 个字符，且不含路径分隔符、空白或控制字符")
    return value


def build_base_url(host: str, port: Any) -> str:
    h = validate_host(host)
    p = validate_port(port)
    host_part = f"[{h}]" if ":" in h else h
    return f"http://{host_part}:{p}/api"


def _request_target(base_url: str, path: str) -> str:
    if not path.startswith("/") or "://" in path or ".." in path or "\r" in path or "\n" in path:
        raise UsageError("接口路径无效")
    return base_url + path


# ----------------------------- 只读接口 -----------------------------

def get_interface(base_url: str, timeout: float) -> HttpResponse:
    return http_request("GET", _request_target(base_url, "/interface"), timeout=timeout)


def get_state(base_url: str, timeout: float) -> HttpResponse:
    return http_request("GET", _request_target(base_url, "/maa/state"), timeout=timeout)


def get_state_json(base_url: str, timeout: float) -> tuple[HttpResponse, Any]:
    resp = get_state(base_url, timeout)
    payload = resp.json_or_none()
    if not 200 <= resp.status < 300:
        raise TransportError(f"GET /maa/state 返回 HTTP {resp.status}", {"http_status": resp.status})
    if payload is None:
        raise TransportError("GET /maa/state 返回的不是有效 JSON")
    return resp, payload


def get_logs(base_url: str, timeout: float) -> HttpResponse:
    return http_request("GET", _request_target(base_url, "/logs"), timeout=timeout)


# ----------------------------- 状态归一化 -----------------------------

def _lookup_instance_in_container(container: Any, instance: str) -> Any:
    if isinstance(container, dict):
        if "instances" in container:
            items = container["instances"]
            if isinstance(items, dict):
                return items.get(instance)
            if isinstance(items, list):
                matches = [v for v in items if isinstance(v, dict) and
                           next((v[k] for k in ("instance_id", "id", "uuid", "instance", "name") if k in v), None) == instance]
                return matches[0] if len(matches)==1 else None
            return None
        if instance in container and isinstance(container[instance], (dict, list)):
            return container[instance]
        if any(container.get(k) == instance for k in INSTANCE_ID_KEYS):
            return container
        for value in container.values():
            if isinstance(value, (dict, list)):
                found = _lookup_instance_in_container(value, instance)
                if found is not None:
                    return found
    elif isinstance(container, list):
        for item in container:
            if isinstance(item, (dict, list)):
                found = _lookup_instance_in_container(item, instance)
                if found is not None:
                    return found
    return None


def find_instance_state(payload: Any, instance: str) -> tuple[Any, bool]:
    """返回 (实例节点, 是否显式找到)。若 payload 不含多实例结构，则整体视为该实例状态。"""
    found = _lookup_instance_in_container(payload, instance)
    if found is not None:
        return found, True
    if isinstance(payload, dict) and ("instances" in payload or any(k in payload for k in INSTANCE_ID_KEYS)):
        return None, False
    return payload, True


def _walk_strings(node: Any) -> list[str]:
    out: list[str] = []
    if isinstance(node, str):
        out.append(node)
    elif isinstance(node, dict):
        for key, value in node.items():
            if isinstance(key, str):
                out.append(key)
            out.extend(_walk_strings(value))
    elif isinstance(node, list):
        for item in node:
            out.extend(_walk_strings(item))
    return out


def summarize_node(node: Any) -> dict[str, Any]:
    busy = False
    known = False
    unknown_status = False
    statuses: list[str] = []
    task_ids: set[str] = set()

    def visit(value: Any) -> None:
        nonlocal busy, known, unknown_status
        if isinstance(value, dict):
            for raw_key, item in value.items():
                key = str(raw_key).lower()
                if key in BOOL_BUSY_KEYS and isinstance(item, bool):
                    known = True
                    busy = busy or item
                elif key in STATUS_KEYS and isinstance(item, str):
                    known = True
                    status = item.strip().lower()
                    if status:
                        if status not in statuses:
                            statuses.append(status)
                        if status in BUSY_STATUS:
                            busy = True
                        elif status in IDLE_STATUS:
                            pass
                        else:
                            unknown_status = True
                elif key in TASK_ID_KEYS and isinstance(item, (str, int)) and not isinstance(item, bool):
                    text = str(item).strip()
                    if text:
                        task_ids.add(text)
                elif key in {"current_task", "currenttask"} and isinstance(item, dict):
                    for id_key, val in item.items():
                        if str(id_key).lower() in {"task_id", "taskid", "id"} and isinstance(val, (str, int)) and not isinstance(val, bool) and str(val).strip():
                            task_ids.add(str(val).strip())
                visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)

    if isinstance(node, dict) and isinstance(node.get('task_run_state'), dict):
        run = node['task_run_state']
        if node.get('is_running') is True and isinstance(run.get('mappings'), dict):
            task_ids.update(str(k) for k in run['mappings'])
    visit(node)
    ordered_tasks = sorted(task_ids)
    active_tasks = ordered_tasks if busy else []
    can_start = bool(known and not busy and not unknown_status and not ordered_tasks)
    return {
        "known": known,
        "busy": busy,
        "unknown_status": unknown_status,
        "statuses": statuses,
        "task_ids": ordered_tasks,
        "active_task_ids": active_tasks,
        "can_start": can_start,
    }


def summarize_instance_state(payload: Any, instance: str) -> StateSummary:
    node, found = find_instance_state(payload, instance)
    if not found or node is None:
        return StateSummary(instance=instance, found=False, known=False, busy=False,
                             can_start=False, unknown_status=False)
    info = summarize_node(node)
    return StateSummary(instance=instance, found=True, **info)


def state_blocks_start(summary: StateSummary) -> str | None:
    if not summary.found:
        return "在 /maa/state 中未找到该实例"
    if not summary.known:
        return "无法从 /maa/state 判断实例状态（缺少可识别字段）"
    if summary.unknown_status:
        return "实例状态包含无法识别的取值，按保守策略拒绝提交"
    if summary.busy:
        return "实例正在运行任务，拒绝重复提交"
    if summary.task_ids:
        return "实例状态仍带有任务标识，无法确认空闲，拒绝提交"
    if not summary.can_start:
        return "状态检查未通过"
    return None


def state_blocks_stop(summary: StateSummary, task_id: str) -> str | None:
    if not summary.found:
        return "在 /maa/state 中未找到该实例"
    if not summary.known:
        return "无法从 /maa/state 判断实例状态"
    if not summary.busy:
        return "实例当前没有运行中的任务"
    if summary.task_ids != [task_id]:
        return "指定任务 ID 不是该实例当前运行的任务"
    return None


# ----------------------------- 日志归一化 -----------------------------

def _collect_log_lines(node: Any, out: list[str]) -> None:
    if isinstance(node, str):
        out.extend(node.splitlines() or [node])
    elif isinstance(node, dict):
        for key in ("message", "msg", "line", "text", "content", "log"):
            val = node.get(key)
            if isinstance(val, str):
                out.extend(val.splitlines() or [val])
                return
        containers = [node[k] for k in ("logs", "lines", "items", "records", "entries",
                                        "data", "results", "messages")
                      if isinstance(node.get(k), (list, dict))]
        if containers:
            for child in containers:
                _collect_log_lines(child, out)
        elif any(isinstance(v, (list, dict)) for v in node.values()):
            for value in node.values():
                _collect_log_lines(value, out)
        else:
            try:
                out.append(json.dumps(node, ensure_ascii=False, sort_keys=True))
            except (TypeError, ValueError):
                out.append(str(node))
    elif isinstance(node, list):
        for item in node:
            _collect_log_lines(item, out)


def normalize_logs(resp: HttpResponse) -> list[str]:
    payload = resp.json_or_none()
    lines: list[str] = []
    if payload is not None:
        _collect_log_lines(payload, lines)
    else:
        lines = resp.text.splitlines()
    if len(lines) > MAX_LOG_LINES:
        lines = lines[-MAX_LOG_LINES:]
    return lines


# ----------------------------- 请求体校验 -----------------------------

def _check_remote_url(text: str, trail: str) -> None:
    """按标准 URL 语法校验字符串地址；仅允许回环 HTTP(S)/WS(S)/FTP 地址。"""
    if "\\" in text or any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7f for ch in text):
        raise UsageError(f"请求体包含畸形或不受信任的地址（{trail}），拒绝提交")
    try:
        parts = urllib.parse.urlsplit(text)
    except ValueError:
        raise UsageError(f"请求体包含畸形地址（{trail}），拒绝提交")
    scheme = parts.scheme.lower()
    if scheme == "file" or scheme not in _URL_SCHEMES:
        raise UsageError(f"请求体包含不受信任的地址（{trail}），拒绝提交")
    authority = parts.netloc
    if not authority:
        raise UsageError(f"请求体包含畸形地址（{trail}），拒绝提交")
    if "@" in authority:
        raise UsageError(f"请求体包含带 userinfo 的地址（{trail}），拒绝提交")
    if authority.startswith("["):
        end = authority.find("]")
        if end == -1:
            raise UsageError(f"请求体包含畸形地址（{trail}），拒绝提交")
        host_text = authority[1:end]
        rest = authority[end + 1:]
        if rest and not rest.startswith(":"):
            raise UsageError(f"请求体包含畸形地址（{trail}），拒绝提交")
        try:
            addr = ipaddress.IPv6Address(host_text)
        except ValueError:
            raise UsageError(f"请求体包含异常主机（{trail}），拒绝提交")
        if addr != _IPV6_LOOPBACK:
            raise UsageError(f"请求体包含不受信任的外部地址（{trail}），拒绝提交")
        port_text = rest[1:] if rest.startswith(":") else None
    else:
        if authority.count(":") > 1:
            raise UsageError(f"请求体包含畸形地址（{trail}），拒绝提交")
        host_text, sep, port_text = authority.partition(":")
        if not sep:
            port_text = None
        if host_text.lower() not in ("127.0.0.1", "localhost"):
            raise UsageError(f"请求体包含不受信任的外部地址（{trail}），拒绝提交")
    if port_text is not None:
        if not re.fullmatch(r"[0-9]{1,5}", port_text):
            raise UsageError(f"请求体包含异常端口（{trail}），拒绝提交")
        port_num = int(port_text)
        if not 1 <= port_num <= 65535:
            raise UsageError(f"请求体包含异常端口（{trail}），拒绝提交")


def _scan_untrusted(value: Any, trail: str = "$") -> None:
    if isinstance(value, str):
        text = value.strip()
        if _REMOTE_URL_RE.match(text):
            if any(ord(ch) < 0x20 or ord(ch) == 0x7f for ch in value):
                raise UsageError(f"请求体包含畸形地址（{trail}），拒绝提交")
            _check_remote_url(text, trail)
        if text.startswith("\\\\"):
            raise UsageError(f"请求体包含 UNC 路径（{trail}），拒绝提交")
    elif isinstance(value, dict):
        for key, item in value.items():
            _scan_untrusted(item, f"{trail}.{key}")
    elif isinstance(value, list):
        for idx, item in enumerate(value):
            _scan_untrusted(item, f"{trail}[{idx}]")


def load_request_body(path_text: str) -> tuple[bytes, Any, str]:
    """读取本机已审核的原生 JSON 请求体；只接受本地普通 JSON 文件。"""
    path = Path(path_text)
    if not path.is_file():
        raise UsageError("请求体文件不存在或不是普通文件")
    size = path.stat().st_size
    if size <= 0:
        raise UsageError("请求体文件为空")
    if size > MAX_REQUEST_BYTES:
        raise UsageError(f"请求体文件超过上限 {MAX_REQUEST_BYTES} 字节")
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise UsageError("请求体必须是 UTF-8 编码的 JSON")
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise UsageError(f"请求体不是有效 JSON：{exc.msg}")
    if not isinstance(payload, (dict, list)) or not payload:
        raise UsageError("请求体必须是非空 JSON 对象或数组（不接受裸文本任务）")
    _scan_untrusted(payload)
    digest = hashlib.sha256(raw).hexdigest()
    return raw, payload, digest


# ----------------------------- 提交与停止 -----------------------------

def start_url(base_url: str, instance: str) -> str:
    inst = validate_instance(instance)
    return _request_target(base_url, f"/maa/instances/{urllib.parse.quote(inst, safe='')}/tasks/start")


def resolve_stop_path(interface_payload: Any, instance: str,
                      template: str | None = None) -> str:
    inst = validate_instance(instance)
    tpl = template or DEFAULT_STOP_TEMPLATE
    if (not re.fullmatch(r"/[A-Za-z0-9_/{.}-]+", tpl) or tpl.count("{instance}") != 1
            or ".." in tpl or "//" in tpl or not tpl.lower().endswith("/stop")):
        raise UsageError("--stop-path 必须是包含 {instance} 的站内绝对路径模板")
    path = tpl.replace("{instance}", urllib.parse.quote(inst, safe=""))
    strings = _walk_strings(interface_payload)
    for raw in strings:
        if raw in (path, "/api"+path):
            return path
        for placeholder in ("{instance}", "{id}", "{name}", ":instance", "<instance>"):
            if placeholder in raw:
                if raw.replace(placeholder, urllib.parse.quote(inst, safe="")) in (path, "/api"+path):
                    return path
    raise BlockedError("无法在 /interface 中验证 stop 路径，已拒绝停止请求；请按文档使用 GUI 回退")


def post_start(base_url: str, instance: str, body: bytes, timeout: float) -> HttpResponse:
    return http_request("POST", start_url(base_url, instance), body=body, timeout=timeout,
                        headers={"Content-Type": "application/json; charset=utf-8"})


def post_stop(base_url: str, instance: str, path: str, task_id: str,
              timeout: float) -> HttpResponse:
    body = json.dumps({"task_id": task_id}, ensure_ascii=False).encode("utf-8")
    return http_request("POST", _request_target(base_url, path), body=body, timeout=timeout,
                        headers={"Content-Type": "application/json; charset=utf-8"})


# ----------------------------- CLI -----------------------------

def _emit(obj: dict[str, Any]) -> None:
    text = json.dumps(obj, ensure_ascii=False)
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


def _error_payload(exc: ClientError) -> dict[str, Any]:
    out: dict[str, Any] = {"ok": False, "error": str(exc), "exit_code": exc.exit_code}
    if exc.details:
        out["details"] = exc.details
    return out


def _response_payload(resp: HttpResponse) -> dict[str, Any]:
    parsed = resp.json_or_none()
    return {
        "http_status": resp.status,
        "content_type": resp.headers.get("content-type", ""),
        "json": parsed,
        "text": None if parsed is not None else resp.text[:2000],
    }


def cmd_probe(args: argparse.Namespace) -> int:
    base = build_base_url(args.host, args.port)
    iface = get_interface(base, args.timeout)
    if not 200 <= iface.status < 300:
        raise TransportError(f"GET /interface 返回 HTTP {iface.status}")
    result: dict[str, Any] = {
        "ok": True,
        "action": "probe",
        "base_url": base,
        "read_only": True,
        "interface": _response_payload(iface),
    }
    try:
        _, state = get_state_json(base, args.timeout)
        result["state"] = {"http_status": 200, "json": state}
    except ClientError as exc:
        result["state"] = {"error": str(exc)}
    _emit(result)
    return EXIT_OK


def cmd_state(args: argparse.Namespace) -> int:
    base = build_base_url(args.host, args.port)
    resp, payload = get_state_json(base, args.timeout)
    result: dict[str, Any] = {
        "ok": True,
        "action": "state",
        "http_status": resp.status,
        "raw": payload,
    }
    if args.instance:
        inst = validate_instance(args.instance)
        result["summary"] = summarize_instance_state(payload, inst).to_dict()
    _emit(result)
    return EXIT_OK


def cmd_logs(args: argparse.Namespace) -> int:
    base = build_base_url(args.host, args.port)
    resp = get_logs(base, args.timeout)
    if not 200 <= resp.status < 300:
        raise TransportError(f"GET /logs 返回 HTTP {resp.status}", {"http_status": resp.status})
    if args.raw:
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
        sys.stdout.write(resp.text)
        if resp.text and not resp.text.endswith("\n"):
            sys.stdout.write("\n")
        return EXIT_OK
    lines = normalize_logs(resp)
    tail = max(0, int(args.tail))
    shown = lines[-tail:] if tail else []
    _emit({
        "ok": True,
        "action": "logs",
        "http_status": resp.status,
        "total_lines": len(lines),
        "truncated": len(shown) < len(lines),
        "lines": shown,
    })
    return EXIT_OK


def cmd_start(args: argparse.Namespace) -> int:
    base = build_base_url(args.host, args.port)
    inst = validate_instance(args.instance)
    raw, payload, digest = load_request_body(args.request_file)
    _, state_payload = get_state_json(base, args.timeout)
    summary = summarize_instance_state(state_payload, inst)
    if args.execute and not args.consent:
        raise BlockedError("实际提交必须显式传入 --consent 表示已审核本机请求体", {"summary": summary.to_dict()})
    blocked = state_blocks_start(summary)
    if blocked:
        raise BlockedError(f"状态检查未通过：{blocked}", {"summary": summary.to_dict()})
    if _lookup_instance_in_container(state_payload, inst) is None:
        raise BlockedError("缺少可核实的实例标识，请使用界面", {"summary": summary.to_dict()})
    url = start_url(base, inst)
    plan = {
        "ok": True,
        "action": "start",
        "dry_run": not args.execute,
        "submitted": False,
        "instance": inst,
        "url": url,
        "request_sha256": digest,
        "request_bytes": len(raw),
        "request_preview": payload,
        "consent": bool(args.consent),
        "state": summary.to_dict(),
    }
    if not args.execute:
        _emit(plan)
        return EXIT_OK
    resp = post_start(base, inst, raw, args.timeout)
    out = dict(plan)
    out["submitted"] = True
    out["response"] = _response_payload(resp)
    out["ok"] = 200 <= resp.status < 300
    _emit(out)
    return EXIT_OK if out["ok"] else EXIT_TRANSPORT


def cmd_stop(args: argparse.Namespace) -> int:
    base = build_base_url(args.host, args.port)
    inst = validate_instance(args.instance)
    task_id = (args.task_id or "").strip()
    if not task_id or len(task_id) > 256 or any(ord(c) < 32 or ord(c) == 127 for c in task_id):
        raise UsageError("--task-id 无效")
    iface = get_interface(base, args.timeout)
    if not 200 <= iface.status < 300:
        raise TransportError(f"GET /interface 返回 HTTP {iface.status}")
    stop_path = resolve_stop_path(iface.json_or_none() if iface.json_or_none() is not None else iface.text,
                                  inst, args.stop_path)
    _, state_payload = get_state_json(base, args.timeout)
    summary = summarize_instance_state(state_payload, inst)
    if args.execute and not args.consent:
        raise BlockedError("实际停止必须显式传入 --consent", {"summary": summary.to_dict(), "stop_path": stop_path})
    blocked = state_blocks_stop(summary, task_id)
    if blocked:
        raise BlockedError(f"状态检查未通过：{blocked}", {"summary": summary.to_dict(), "stop_path": stop_path})
    if _lookup_instance_in_container(state_payload, inst) is None:
        raise BlockedError("缺少可核实的实例标识，请使用界面", {"summary": summary.to_dict(), "stop_path": stop_path})
    plan = {
        "ok": True,
        "action": "stop",
        "dry_run": not args.execute,
        "submitted": False,
        "instance": inst,
        "task_id": task_id,
        "url": base + stop_path,
        "stop_path_verified": True,
        "state": summary.to_dict(),
    }
    if not args.execute:
        _emit(plan)
        return EXIT_OK
    resp = post_stop(base, inst, stop_path, task_id, args.timeout)
    out = dict(plan)
    out["submitted"] = True
    out["response"] = _response_payload(resp)
    out["ok"] = 200 <= resp.status < 300
    _emit(out)
    return EXIT_OK if out["ok"] else EXIT_TRANSPORT


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="maafgo_client.py",
        description="本机回环 MXU 兼容接口只读探测与受保护提交客户端（默认 dry-run）",
    )
    parser.add_argument("--host", default="127.0.0.1", help="仅允许回环地址，默认 127.0.0.1")
    parser.add_argument("--port", type=int, required=True, help="本机 API 的显式端口")
    parser.add_argument("--timeout", type=float, default=5.0, help="单次请求超时秒数，默认 5")
    sub = parser.add_subparsers(dest="command", required=True)

    p_probe = sub.add_parser("probe", help="只读探测 /interface 与 /maa/state")
    p_probe.set_defaults(func=cmd_probe)

    p_state = sub.add_parser("state", help="只读读取 /maa/state")
    p_state.add_argument("--instance", default=None, help="可选：同时输出该实例的归一化状态摘要")
    p_state.set_defaults(func=cmd_state)

    p_logs = sub.add_parser("logs", help="只读读取 /logs")
    p_logs.add_argument("--tail", type=int, default=50, help="输出末尾 N 行，默认 50；0 表示不输出行")
    p_logs.add_argument("--raw", action="store_true", help="直接输出原始文本而非 JSON 摘要")
    p_logs.set_defaults(func=cmd_logs)

    p_start = sub.add_parser("start", help="受保护提交已审核的本机原生请求体（默认 dry-run）")
    p_start.add_argument("--instance", required=True, help="目标实例名")
    p_start.add_argument("--request-file", required=True, help="本机匹配版本生成并审核过的原生 JSON 请求体文件")
    p_start.add_argument("--execute", action="store_true", help="实际发送 POST；缺省为 dry-run")
    p_start.add_argument("--consent", action="store_true", help="显式同意提交已审核请求体（仅 --execute 需要）")
    p_start.set_defaults(func=cmd_start)

    p_stop = sub.add_parser("stop", help="按任务 ID 停止（仅当 /interface 可验证 stop 路径）")
    p_stop.add_argument("--instance", required=True, help="目标实例名")
    p_stop.add_argument("--task-id", required=True, help="要停止的任务 ID")
    p_stop.add_argument("--stop-path", default=None,
                        help=f"stop 路径模板，默认 {DEFAULT_STOP_TEMPLATE}；必须能在 /interface 中验证")
    p_stop.add_argument("--execute", action="store_true", help="实际发送 POST；缺省为 dry-run")
    p_stop.add_argument("--consent", action="store_true", help="显式同意停止（仅 --execute 需要）")
    p_stop.set_defaults(func=cmd_stop)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except ClientError as exc:
        _emit(_error_payload(exc))
        return exc.exit_code
    except KeyboardInterrupt:
        _emit({"ok": False, "error": "已中断", "exit_code": 130})
        return 130


if __name__ == "__main__":
    sys.exit(main())
