#!/usr/bin/env python3
"""本机 MXU 兼容接口事件监听器（Python 3.10+ 标准库）。

只针对一个实例的一个任务 ID，以只读 GET 轮询 /maa/state 与 /logs：
  - 检测任务完成/离开运行态、任务被切换、状态变化、日志新增、超时；
  - 命中任一事件后向 stdout 输出单条 JSON 事件并退出；
  - 不控制游戏。默认仅本机读取；可选 --serverchan-config 只向 Server 酱发摘要并记录冷却。

退出码：0 已发出事件（含 timeout）；2 参数错误；3 状态不可用；4 网络/传输错误。
"""

from __future__ import annotations

import argparse
import math
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# 允许直接以脚本方式运行（scripts 目录加入导入路径）。
_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import maafgo_client as client  # noqa: E402

# 测试可替换的时间函数。
_sleep = time.sleep
_monotonic = time.monotonic

_TASK_BAD_RE = re.compile(r"[\x00-\x1f\x7f]")
_MAX_TIME_SECONDS = 30 * 24 * 60 * 60


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def validate_task_id(task_id: str) -> str:
    value = (task_id or "").strip()
    if not value or len(value) > 256 or _TASK_BAD_RE.search(value):
        raise client.UsageError("--task-id 无效：需为 1-256 个非控制字符")
    return value


def _validate_time(name: str, value: float, *, allow_zero: bool = False) -> None:
    if not math.isfinite(value) or value > _MAX_TIME_SECONDS:
        raise client.UsageError(f"{name} 必须是有限的合理秒数（不超过 {_MAX_TIME_SECONDS}）")
    if value < 0 or (value == 0 and not allow_zero):
        raise client.UsageError(f"{name} 不能为负" if allow_zero else f"{name} 必须大于 0")


def classify_state(summary: client.StateSummary, task_id: str) -> str:
    """返回 active / active_unknown_id / changed / finished / unknown。"""
    if not summary.found or not summary.known:
        return "unknown"
    if summary.task_ids and task_id not in summary.task_ids:
        return "changed"
    if summary.busy:
        if summary.task_ids:
            return "active" if task_id in summary.task_ids else "changed"
        return "active_unknown_id"
    if summary.unknown_status:
        return "unknown"
    return "finished"


def diff_logs(previous: list[str], current: list[str], max_lines: int) -> list[str]:
    if current == previous:
        return []
    if len(current) > len(previous) and current[: len(previous)] == previous:
        changed = current[len(previous):]
    else:
        changed = list(current)
    if max_lines > 0 and len(changed) > max_lines:
        changed = changed[-max_lines:]
    return changed


def make_event(event_type: str, instance: str, task_id: str, status: str,
               elapsed: float, details: dict[str, Any] | None = None) -> dict[str, Any]:
    event: dict[str, Any] = {
        "event": event_type,
        "instance": instance,
        "task_id": task_id,
        "status": status,
        "timestamp": utc_now(),
        "elapsed_seconds": round(elapsed, 3),
    }
    if details:
        event["details"] = details
    return event


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="event_watcher.py",
        description="只读监听单个实例任务的状态/日志变化，命中后输出单条 JSON 事件并退出",
    )
    parser.add_argument("--host", default="127.0.0.1", help="仅允许回环地址，默认 127.0.0.1")
    parser.add_argument("--port", type=int, required=True, help="本机 API 的显式端口")
    parser.add_argument("--instance", required=True, help="要监听的实例名")
    parser.add_argument("--task-id", required=True, help="要监听的任务 ID")
    parser.add_argument("--interval", type=float, default=2.0, help="轮询间隔秒数，默认 2")
    parser.add_argument("--timeout", type=float, default=600.0, help="总超时秒数，默认 600")
    parser.add_argument("--request-timeout", type=float, default=5.0, help="单次请求超时秒数，默认 5")
    parser.add_argument("--event-on", choices=("any", "state", "log", "terminal"), default="any",
                        help="非终止事件类型：any=状态或日志，state=仅状态变化，log=仅日志新增，terminal=忽略中间状态和日志；默认 any")
    parser.add_argument("--max-log-lines", type=int, default=20, help="事件中携带的新增日志行上限，默认 20")
    parser.add_argument("--stale", type=float, default=0, help="无新日志多少秒后通知；0 关闭。只用于可区分实例的日志")
    parser.add_argument("--max-errors", type=int, default=3, help="连续轮询错误上限，默认 3")
    parser.add_argument("--rotation", type=Path,
                        help="可选：根据本任务的独立战斗日志滚动预排候补，配合 --event-on terminal")
    parser.add_argument("--serverchan-config", type=Path,
                        help="可选：包外 Server 酱配置，enabled=true 时允许外发摘要，默认不启用")
    return parser


def _fetch_snapshot(base_url: str, request_timeout: float, instance: str,
                    read_logs: bool) -> tuple[client.HttpResponse | None, Any, client.StateSummary, list[str]]:
    state_resp, state_payload = client.get_state_json(base_url, request_timeout)
    summary = client.summarize_instance_state(state_payload, instance)
    lines: list[str] = []
    logs_resp: client.HttpResponse | None = None
    if read_logs:
        logs_resp = client.get_logs(base_url, request_timeout)
        if not 200 <= logs_resp.status < 300:
            raise client.TransportError(f"GET /logs 返回 HTTP {logs_resp.status}",
                                        {"http_status": logs_resp.status})
        payload = logs_resp.json_or_none()
        if isinstance(payload, dict) and isinstance(payload.get(instance), list):
            for entry in payload[instance]:
                if isinstance(entry, dict) and 'id' in entry:
                    lines.append(str(entry['id'])+': '+str(entry.get('message', '')))
                else:
                    client._collect_log_lines(entry, lines)
        elif isinstance(payload, dict) and any(isinstance(v, list) for v in payload.values()) and not set(payload).intersection({"logs","lines","items","records","entries","data","results","messages"}):
            raise client.TransportError("不能确定日志所属实例，请用 --event-on state 且不启用 --stale")
        else:
            lines = client.normalize_logs(logs_resp)
    return logs_resp, state_payload, summary, lines


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return _run(args)
    except client.ClientError as exc:
        client._emit(client._error_payload(exc))
        return exc.exit_code
    except KeyboardInterrupt:
        client._emit({"ok": False, "error": "已中断", "exit_code": 130})
        return 130


def _run(args: argparse.Namespace) -> int:
    base_url = client.build_base_url(args.host, args.port)
    instance = client.validate_instance(args.instance)
    task_id = validate_task_id(args.task_id)
    _validate_time("--interval", args.interval)
    _validate_time("--timeout", args.timeout)
    _validate_time("--request-timeout", args.request_timeout)
    _validate_time("--stale", args.stale, allow_zero=True)
    if args.max_log_lines < 0:
        raise client.UsageError("--max-log-lines 不能为负")
    if args.max_errors < 1:
        raise client.UsageError("--max-errors 至少为 1")

    if args.rotation and args.event_on != "terminal":
        raise client.UsageError("--rotation 请配合 --event-on terminal")
    read_logs = args.event_on in {"any", "log"} or args.stale > 0
    push = None
    if args.serverchan_config:
        try:
            package_root = str(Path(__file__).resolve().parents[1])
            if package_root not in sys.path:
                sys.path.insert(0, package_root)
            from integrations.serverchan.notify import notify, config_at
            cfg = config_at(args.serverchan_config)
            if cfg["enabled"] and cfg["mode"] == "direct":
                push = notify
        except Exception:
            print("serverchan: invalid_config_or_module", file=sys.stderr)

    def forward(event):
        if push is None:
            return
        try:
            result = push(event, args.serverchan_config, send=True, watcher=True)["result"]
            if result != "ignored":
                print("serverchan:", result, file=sys.stderr)
        except Exception:
            pass  # 可选模块不能覆盖原有监听结果或退出码。

    started = _monotonic()
    deadline = started + float(args.timeout)

    def elapsed() -> float:
        return max(0.0, _monotonic() - started)

    def finish(event: dict[str, Any], code: int) -> int:
        client._emit(event)
        if push:
            sys.stdout.flush()
            forward(event)
        return code

    # 基线快照（只读）。
    try:
        _, _, baseline_summary, baseline_logs = _fetch_snapshot(
            base_url, args.request_timeout, instance, read_logs=read_logs)
    except client.TransportError as exc:
        return finish(make_event("error", instance, task_id, "unknown", elapsed(),
                                 {"error": str(exc), "phase": "baseline"}), client.EXIT_TRANSPORT)

    kind = classify_state(baseline_summary, task_id)
    base_details = {"state": baseline_summary.to_dict(), "phase": "baseline"}
    if kind == "changed":
        base_details["active_task_ids"] = baseline_summary.active_task_ids
        return finish(make_event("task_changed", instance, task_id, baseline_summary.status,
                                 elapsed(), base_details), client.EXIT_OK)
    if kind == "finished":
        base_details["already_inactive"] = True
        return finish(make_event("task_finished", instance, task_id, baseline_summary.status,
                                 elapsed(), base_details), client.EXIT_OK)
    if kind == "unknown":
        base_details["error"] = "基线状态无法识别或实例不存在"
        return finish(make_event("error", instance, task_id, "unknown", elapsed(),
                                 base_details), client.EXIT_BLOCKED)

    monitor = None
    rotation_errors = (KeyError, ValueError, TypeError, AttributeError, OSError)

    def check_rotation(summary):
        nonlocal monitor
        if not args.rotation:
            return None
        if set(summary.active_task_ids) != {task_id}:
            return finish(make_event("rotation_review", instance, task_id, summary.status,
                                     elapsed(), {"reason": "unknown active task"}), client.EXIT_BLOCKED)
        try:
            if monitor is None:
                from rotation_queue import Monitor
                monitor = Monitor(args.rotation, instance, task_id)
            result = monitor.poll()
        except rotation_errors as exc:
            # Never forward account data, paths or the raw recognition trace.
            return finish(make_event("rotation_review", instance, task_id, summary.status,
                                     elapsed(), {"reason": type(exc).__name__}), client.EXIT_BLOCKED)
        if result:
            return finish(make_event("rotation_due", instance, task_id, summary.status,
                                     elapsed(), result), client.EXIT_OK)
        return None

    rotation_result = check_rotation(baseline_summary)
    if rotation_result is not None:
        return rotation_result
    last_progress = _monotonic()
    prev_summary = baseline_summary
    prev_logs = baseline_logs
    prev_status = baseline_summary.status
    offline_samples = 0
    prev_busy = baseline_summary.busy
    errors = 0
    unknowns = 0

    while True:
        if _monotonic() >= deadline:
            return finish(make_event("timeout", instance, task_id, prev_summary.status,
                                     elapsed(), {"state": prev_summary.to_dict(),
                                                 "observed_lines": len(prev_logs)}), client.EXIT_OK)
        remaining = deadline - _monotonic()
        _sleep(min(float(args.interval), max(0.0, remaining)))

        try:
            _, payload, summary, current_logs = _fetch_snapshot(
                base_url, args.request_timeout, instance, read_logs=read_logs)
        except client.TransportError as exc:
            offline_samples = 0
            errors += 1
            if errors >= args.max_errors:
                return finish(make_event("error", instance, task_id, "unknown", elapsed(),
                                         {"error": str(exc), "phase": "poll",
                                          "consecutive_errors": errors}),
                              client.EXIT_TRANSPORT)
            continue
        errors = 0

        kind = classify_state(summary, task_id)
        state_details = {"state": summary.to_dict(), "phase": "poll",
                         "previous_status": prev_status}
        if kind == "changed":
            state_details["active_task_ids"] = summary.active_task_ids
            return finish(make_event("task_changed", instance, task_id, summary.status,
                                     elapsed(), state_details), client.EXIT_OK)
        if kind == "finished":
            return finish(make_event("task_finished", instance, task_id, summary.status,
                                     elapsed(), state_details), client.EXIT_OK)
        if kind == "unknown":
            offline_samples = 0
            unknowns += 1
            if unknowns >= args.max_errors:
                state_details["error"] = "实例状态持续无法识别"
                return finish(make_event("error", instance, task_id, "unknown", elapsed(),
                                         state_details), client.EXIT_BLOCKED)
            prev_logs = current_logs
            continue
        unknowns = 0

        rotation_result = check_rotation(summary)
        if rotation_result is not None:
            return rotation_result

        # 只复用当前请求。限定已验证的活动任务，连续两个明确的断连样本才通知。
        if push and kind == "active":
            node, found = client.find_instance_state(payload, instance)
            offline = found and isinstance(node, dict) and node.get("connected") is False
            offline_samples = offline_samples + 1 if offline else 0
            if offline_samples == 2:
                forward(make_event("disconnected", instance, task_id, summary.status, elapsed()))
        else:
            offline_samples = 0

        # 日志新增。
        new_lines = diff_logs(prev_logs, current_logs, args.max_log_lines)
        if new_lines:
            last_progress = _monotonic()
        elif args.stale > 0 and _monotonic() - last_progress >= args.stale:
            return finish(make_event("stale", instance, task_id, summary.status, elapsed(),
                                     {"silent_seconds": args.stale}), client.EXIT_OK)
        if new_lines and args.event_on in ("any", "log"):
            task_lines = sum(1 for line in new_lines if task_id in line)
            return finish(make_event(
                "log", instance, task_id, summary.status, elapsed(),
                {"lines": new_lines, "task_id_line_count": task_lines,
                 "total_log_lines": len(current_logs),
                 "task_id_present_in_state": kind == "active"},
            ), client.EXIT_OK)

        # 状态变化（非终止）。
        if (summary.status != prev_status or summary.busy != prev_busy) and args.event_on in ("any", "state"):
            return finish(make_event(
                "state_changed", instance, task_id, summary.status, elapsed(),
                {"previous_status": prev_status, "previous_busy": prev_busy,
                 "busy": summary.busy, "active_task_ids": summary.active_task_ids,
                 "task_id_present_in_state": kind == "active"},
            ), client.EXIT_OK)

        prev_summary = summary
        prev_logs = current_logs
        prev_status = summary.status
        prev_busy = summary.busy

        if _monotonic() >= deadline:
            return finish(make_event("timeout", instance, task_id, prev_summary.status,
                                     elapsed(), {"state": prev_summary.to_dict(),
                                                 "observed_lines": len(prev_logs)}), client.EXIT_OK)


if __name__ == "__main__":
    sys.exit(main())
