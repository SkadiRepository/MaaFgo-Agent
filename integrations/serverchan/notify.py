"""可选 Server 酱出口。仅发送固定模板，不上传原始事件。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
from contextlib import closing, nullcontext
from datetime import datetime

if __package__:
    from . import transport
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import transport

ROOT = Path(__file__).resolve().parents[2]
MESSAGES = {
    "started": "已开始周回",
    "failed": "周回报错，请复核停因",
    "stopped_unknown": "任务已停止，结果待确认",
    "watch_error": "监听异常，请核对本机连接",
    "stale": "长时间无新日志，请检查进度",
    "recognition_loop": "同一识别项持续未命中，请检查游戏画面",
    "no_clear": "日志有更新，长时间未见新结算，请检查进度",
    "disconnected": "设备连接已断开",
    "bond_rotated": "满牵绊换人成功",
    "bond_blocked": "满牵绊，换人需要协助",
    "inventory_full": "从者仓已满",
    "quest_closed": "关卡已关闭",
    "completed": "任务已完成",
    "recovered": "周回已恢复",
    "needs_help": "需要人工处理",
    "test": "通知链路测试",
}
SILENT = {"cancelled", "canceled", "stopped", "manual_stop", "stopping"}
DEFAULTS = json.loads(Path(__file__).with_name("config.example.json").read_text("utf-8-sig"))


def classify(event):
    """对监听器只认明确信号，细分业务事件由复核者提供。"""
    name = event.get("event")
    details = event.get("details") or {}
    status = str(event.get("status", "")).strip().lower()
    if (event.get("manual_stop") is True or status in SILENT or
            details.get("already_inactive") or details.get("phase") == "baseline" and name == "task_finished"):
        return None
    if name == "task_finished":
        if status in {"failed", "error", "timeout"}:
            return "failed"
        if status in {"succeeded", "completed", "done"}:
            return "completed"
        return "stopped_unknown"
    if name == "error":
        return "watch_error"
    return name if name in MESSAGES and name != "test" else None


def config_at(path):
    if not path:
        return dict(DEFAULTS, enabled=False)
    path = Path(path).expanduser().resolve()
    if path.stat().st_size > 16384:
        raise ValueError()
    cfg = json.loads(path.read_text("utf-8-sig"))
    if not isinstance(cfg, dict) or cfg.keys() - DEFAULTS.keys():
        raise ValueError()
    merged = {**DEFAULTS, **cfg, "enabled": cfg.get("enabled", False)}
    if type(merged["enabled"]) is not bool or merged["mode"] not in ("direct", "agent_only"):
        raise ValueError()
    for k, lo, hi in (("cooldown_seconds", 1, 86400), ("timeout_seconds", 1, 10), ("retries", 0, 2)):
        if type(merged[k]) is not int or not lo <= merged[k] <= hi:
            raise ValueError()
    label = merged["label"]
    if not isinstance(label, str) or not re.fullmatch(r"[\w .·α-ω一-鿿-]{1,32}", label) or re.search(r"(?i)sct|scx-", label):
        raise ValueError()
    if not isinstance(merged["events"], list) or not set(merged["events"]) <= MESSAGES.keys() - {"test"}:
        raise ValueError()
    if merged["enabled"] and path.is_relative_to(ROOT):
        raise ValueError()
    return merged


def render(kind, cfg, event):
    label = cfg["label"]
    title = "【MaaFgo】" + MESSAGES[kind]
    lines = ["作业：" + label]
    if kind != "test":
        ident = str(event.get("task_id", ""))
        if re.fullmatch(r"[0-9]{1,20}", ident):
            lines.append("任务：" + ident)
        done, total = event.get("completed"), event.get("total")
        if type(done) is int and type(total) is int and 0 <= done <= total < 10**7 and total:
            lines.append(f"进度：{done}/{total}")
        if kind in {"failed", "stale", "no_clear", "recognition_loop", "stopped_unknown", "watch_error", "disconnected"}:
            lines.append("请核对当前任务；已恢复、已换任务或手动停止时请忽略。")
    lines.append("通知时间：" + datetime.now().astimezone().isoformat(timespec="seconds"))
    return title, "\n\n".join(lines)


def _settle(conn, token, owner, stamp):
    """短事务记录结果：成功写 sent 并清占位，失败只清自己的占位。"""
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("DELETE FROM claims WHERE token=? AND owner=?", (token, owner))
        if stamp is not None:
            conn.execute("INSERT OR REPLACE INTO sent (token, stamp) VALUES (?,?)", (token, stamp))
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def deliver(event, config, *, send=False, test=False, watcher=False):
    cfg = config_at(config)
    kind = "test" if test else classify(event)
    if not kind or (not test and kind not in cfg["events"]):
        return {"result": "ignored"}
    if not test and cfg["mode"] == "agent_only" and (watcher or event.get("needs_help") is not True):
        return {"result": "ignored"}
    if send and not cfg["enabled"]:
        return {"result": "disabled"}
    title, body = render(kind, cfg, event)
    if not send:
        return {"result": "preview", "title": title, "body": body}
    key = os.environ.get("SERVERCHAN_SENDKEY", "")
    if not key:
        return {"result": "missing_key"}
    if key in title or key in body:
        return {"result": "invalid_config"}
    options = dict(timeout=cfg["timeout_seconds"], retries=cfg["retries"])
    if test:
        return {"result": transport.send(key, title, body, **options)}
    identity = [cfg["label"], event.get("instance"), event.get("task_id"), kind]
    token = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    db = Path(config).expanduser().resolve().with_suffix(".notify.sqlite3")
    if db.is_symlink():
        return {"result": "state_error"}
    # 短事务先提交带过期和所有者的占位；网络发送不持 SQLite 写锁，数据库不存凭据、消息或设备名。
    owner = os.urandom(16).hex()
    lease = cfg["timeout_seconds"] * (cfg["retries"] + 1) + 5
    with closing(sqlite3.connect(db, timeout=1, isolation_level=None)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute("CREATE TABLE IF NOT EXISTS sent (token TEXT PRIMARY KEY, stamp REAL)")
            conn.execute("CREATE TABLE IF NOT EXISTS claims (token TEXT PRIMARY KEY, owner TEXT NOT NULL, expires REAL NOT NULL)")
            now = time.time()
            conn.execute("DELETE FROM sent WHERE stamp < ?", (now - 86400,))
            conn.execute("DELETE FROM claims WHERE expires <= ?", (now,))
            row = conn.execute("SELECT stamp FROM sent WHERE token=?", (token,)).fetchone()
            claim = conn.execute("SELECT expires FROM claims WHERE token=?", (token,)).fetchone()
            if (row and 0 <= now - row[0] < cfg["cooldown_seconds"]) or (claim and claim[0] > now):
                conn.execute("ROLLBACK")
                return {"result": "cooldown"}
            conn.execute("INSERT OR REPLACE INTO claims (token, owner, expires) VALUES (?,?,?)",
                         (token, owner, now + lease))
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        try:
            result = transport.send(key, title, body, **options)
        except BaseException:
            try:
                _settle(conn, token, owner, None)
            except Exception:
                pass
            raise
        _settle(conn, token, owner, time.time() if result == "sent" else None)
        return {"result": result}


def notify(event, config, **opts):
    try:
        return deliver(event, config, **opts)
    except (ValueError, TypeError, AttributeError, KeyError, OSError, RecursionError):
        return {"result": "invalid_input"}
    except sqlite3.Error:
        return {"result": "state_error"}
    except Exception:
        return {"result": "unavailable"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", help="包外通知配置文件")
    parser.add_argument("--send", action="store_true", help="明确发送；默认只在本机预览")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--test", action="store_true", help="使用固定测试消息，不读取事件")
    group.add_argument("--event-file", help="单条本地 JSON 事件；省略时读取标准输入")
    args = parser.parse_args(argv)
    if args.send and not args.config:
        parser.error("--send 需要 --config")
    try:
        if args.test:
            event = {}
        else:
            with (open(args.event_file, "rb") if args.event_file else nullcontext(sys.stdin.buffer)) as stream:
                data = stream.read(1048577)
            if len(data) > 1048576:
                raise ValueError()
            event = json.loads(data.decode("utf-8-sig"))
            if not isinstance(event, dict) or not isinstance(event.get("event"), str):
                raise ValueError()
        output = notify(event, args.config, send=args.send, test=args.test)
    except (ValueError, OSError, RecursionError):
        output = {"result": "invalid_input"}
    print(json.dumps(output, ensure_ascii=False))
    return 0 if output["result"] in {"sent", "preview", "ignored", "cooldown", "disabled"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
