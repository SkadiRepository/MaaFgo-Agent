"""Opt-in, finite MaaFgo observation jobs. No game controls or automatic resumption."""

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import traceback
import uuid

import guard_timer
import maafgo_client as api

ROOT = Path(__file__).resolve().parents[1]
MANUAL = {"stopped", "canceled", "cancelled", "manual_stop", "aborted"}
FINISHED = {"success", "succeeded", "done", "completed", "finished"}
FAILED = {"failed", "failure", "error", "timeout"}
LABELS = {
    "failed": "周回报错",
    "completed": "本批完成",
    "stopped_unknown": "停止原因待确认",
    "disconnected": "连接中断",
    "stale": "长时间没有新日志，请检查进度",
    "recognition_loop": "同一识别项持续未命中，请检查游戏画面",
    "no_clear": "日志仍在更新，但长时间未见新的战斗结算，请复核",
    "watch_error": "监听异常",
    "rotation_review": "轮换数据待复核",
    "rotation_due": "候补或礼装需要复核",
}


def read(path):
    return json.loads(path.read_text("utf-8-sig"))


def save(path, data):
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    try:
        for attempt in range(4):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt == 3:
                    raise
                time.sleep(0.1)
    finally:
        tmp.unlink(missing_ok=True)


@contextmanager
def exclusive(path):
    with path.open("a+b") as f:
        f.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise BlockingIOError("another guard owns the instance") from exc
        yield


# Keep receipt times rather than trusting timestamps or counting a backlog as elapsed time.
_REPEAT_START = re.compile(rb"\[auto_battle_repeat\] start battle_count=\d+\b")
_TEMPLATE = re.compile(r"\[模板\] (.{1,128}?) 命中: ([01](?:\.\d+)?)/([01](?:\.\d+)?)\s*$")


def _cancel_pending(item):
    for channel, status in item["delivery"].items():
        if status == "pending":
            item["delivery"][channel] = "cancelled"


def _track_template(state, line, now):
    match = None
    if "[模板]".encode() in line:
        match = _TEMPLATE.search(line[-512:].decode("utf-8", "replace"))
    streak = state.get("miss_streak")
    if match and float(match[2]) < float(match[3]):
        key = hashlib.sha256(match[1].encode()).hexdigest()[:16]
        if streak and key == streak["key"] and 0 <= now - streak["last"] <= 30:
            streak["count"] += 1
            streak["last"] = now
            return
        state["miss_streak"] = dict(key=key, count=1, start=now, last=now)
    else:
        state.pop("miss_streak", None)
    if streak:
        item = state["events"].get("recognition_loop:" + str(state["clear_count"]))
        if item:
            _cancel_pending(item)


class Guard:
    def __init__(self, config):
        self.path = config.resolve(strict=True)
        self.folder = self.path.parent
        if self.path.is_relative_to(ROOT):
            raise ValueError("keep guard data outside the Skill")
        c = read(self.path)
        if set(c) - {
            "instance",
            "task_id",
            "stage",
            "port",
            "stale",
            "no_clear",
            "trace",
            "rotation",
            "serverchan",
            "codex",
            "thread",
            "cwd",
        }:
            raise ValueError("unknown guard field")
        self.base = api.build_base_url("127.0.0.1", c["port"])
        self.instance = api.validate_instance(c["instance"])
        self.task = c["task_id"]
        if self.path.name.lower() in ("guard-state.json", "guard.log"):
            raise ValueError("guard requires a dedicated task folder")
        if not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}", self.task):
            raise ValueError("invalid task ID")
        if c.get("codex") or c.get("thread"):
            exe = Path(c["codex"])
            if not exe.is_absolute() or exe.name.lower() not in ("codex.exe", "codex"):
                raise ValueError("expected absolute Codex CLI path")
            uuid.UUID(c["thread"])
        for field in ("stale", "no_clear"):
            if type(c.get(field, 0)) is not int or c.get(field, 0) < 0:
                raise ValueError(f"invalid {field} seconds")
        if c.get("no_clear") and not c.get("trace"):
            raise ValueError("no_clear needs a task-specific trace")
        self.c = c
        key = hashlib.sha256(f"{self.base}|{self.instance}".encode()).hexdigest()[:20]
        self.registry = Path.home() / ".maafgo-agent" / "guards"
        self.registry.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.owner = self.registry / (key + ".json")
        self.lock = self.registry / (key + ".lock")
        tag = hashlib.sha256(f"{self.path}|{self.task}".encode()).hexdigest()[:12]
        self.name = "MaaFgo-Agent-" + key + "-" + tag
        self.state = self.folder / "guard-state.json"
        self.stop = self.folder / ("stop-" + tag)
        self.monitor = None

    def log(self, msg):
        with (self.folder / "guard.log").open("a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")

    def snapshot(self):
        _, payload = api.get_state_json(self.base, 4)
        instances = payload.get("instances") if isinstance(payload, dict) else None
        if not isinstance(instances, dict) or not isinstance(instances.get(self.instance), dict):
            raise ValueError("no matching MXU instance")
        node = instances[self.instance]
        run = node.get("task_run_state") or {}
        ids = set(map(str, run.get("mappings") or {}))
        busy = node.get("is_running")
        status = str(run.get("overall_status", "")).strip().lower()
        if ids and self.task not in ids:
            return "replaced", status
        if ids != {self.task} or type(busy) is not bool:
            return "unknown", status
        if not busy:
            return "idle", status
        return ("offline" if node.get("connected") is False else "active"), status

    def persist(self):
        save(self.state, self.s)

    def owned(self):
        return self.owner.exists() and read(self.owner).get("owner") == self.name

    def arm(self, timer):
        with exclusive(self.lock):
            if self.owner.exists() and not self.owned():
                raise ValueError(
                    "instance already bound; inspect guard registry and remove the previous guard first"
                )
            if self.stop.exists():
                raise ValueError("use a fresh task directory")
            if self.snapshot()[0] != "active":
                raise ValueError("expected one matching running MXU task")
            if self.state.exists():
                self.restore()
                if self.s["end"] or self.s["timer"] != timer:
                    raise ValueError("use a fresh task directory")
            else:
                self.s = dict(
                    owner=self.name,
                    task_id=self.task,
                    instance=self.instance,
                    stage=self.c.get("stage", ""),
                    timer=timer,
                    heartbeat=0,
                    end=None,
                    progress_at=time.time(),
                    events={},
                    cursor=0,
                    completed=0,
                )
                self.persist()
            save(self.owner, {"owner": self.name, "config": str(self.path)})
        if timer:
            guard_timer.manage(self.path, self.name, "install")
            # Registration alone is not proof that the scheduler can launch this interpreter.
            for _ in range(25):
                self.restore()
                if self.s["heartbeat"] or self.s["end"]:
                    return
                time.sleep(0.5)
            raise RuntimeError("no first heartbeat; check scheduler and guard.log before retrying")

    def restore(self):
        self.s = read(self.state)
        if self.s["owner"] != self.name:
            raise ValueError("wrong generation or config location")

    def event(self, kind, revision=""):
        key = f"{kind}:{revision}"
        if key in self.s["events"]:
            return
        delivery = {k: "pending" for k in ("codex", "serverchan") if self.c.get(k)}
        self.s["events"][key] = dict(event=kind, at=time.time(), delivery=delivery)
        self.persist()
        self.log("event " + key)

    def cancel(self, reason, flush=True):
        self.s["end"] = reason
        for item in self.s["events"].values():
            for k, v in item["delivery"].items():
                if v == "pending":
                    item["delivery"][k] = "cancelled"
        if flush:
            self.persist()

    def deliver(self):
        for key, item in self.s["events"].items():
            kind = item["event"]
            for channel, status in item["delivery"].items():
                if status != "pending" or self.stop.exists():
                    continue
                if time.time() < item.get("next_" + channel, 0):
                    continue
                try:
                    if channel == "codex":
                        # No untrusted log text, paths or instructions from the game.
                        msg = (
                            f"【MaaFgo 任务 {self.task}】{LABELS[kind]}。事件 {self.name[-12:]}/{key}。"
                            "请核对当前任务、停因、次数与授权；已恢复、用户手停、已处理、任务改变、关卡结束或次数用完时不要重启。"
                        )
                        subprocess.run(
                            [
                                self.c["codex"],
                                "queue",
                                "--thread",
                                self.c["thread"],
                                "--message",
                                msg,
                                "--resume",
                            ],
                            check=True,
                            timeout=25,
                            cwd=self.c.get("cwd", str(self.folder)),
                            capture_output=True,
                        )
                        result = "queued"
                    else:
                        if str(ROOT) not in sys.path:
                            sys.path.insert(0, str(ROOT))
                        from integrations.serverchan.notify import notify

                        event = "needs_help" if kind.startswith("rotation_") else kind
                        result = notify(
                            {"event": event, "task_id": self.task, "instance": self.instance},
                            self.folder / self.c["serverchan"],
                            send=True,
                            watcher=True,
                        )["result"]
                        if result not in {"sent", "cooldown", "ignored", "disabled"}:
                            raise RuntimeError("notification failed")
                    item["delivery"][channel] = result
                    self.persist()
                    self.log(key + " " + channel + " " + result)
                except Exception as exc:
                    n = item.get("tries_" + channel, 0) + 1
                    item["tries_" + channel] = n
                    item["next_" + channel] = time.time() + min(300, 15 * 2 ** min(5, n))
                    if n >= 8:
                        item["delivery"][channel] = "undelivered"
                    self.persist()
                    self.log(f"{key} {channel} attempt {n}: {type(exc).__name__}")

    def progress(self, now, final=False):
        if self.c.get("trace"):
            trace = self.folder / self.c["trace"]
            stat = trace.stat()
            s = self.s
            if s.get("trace_id", stat.st_ino) != stat.st_ino or stat.st_size < s["cursor"]:
                raise ValueError("recognition log replaced")
            s["trace_id"] = stat.st_ino
            # Log writes and completed battles are different signals. Persist both
            # across scheduler invocations, including upgrades from older state files.
            s.setdefault("clear_at", s["progress_at"])
            s.setdefault("clear_count", s["completed"])
            before = s["clear_count"]
            grew = stat.st_size > s.get("trace_size", s["cursor"])
            if stat.st_size > s["cursor"]:
                with trace.open("rb") as f:
                    f.seek(s["cursor"])
                    for line in f:
                        if not line.endswith(b"\n"):
                            break
                        if not s.get("repeat_started") and _REPEAT_START.search(line):
                            s["repeat_started"] = True
                            if not s["clear_count"] and "no_clear" not in self.c:
                                s["clear_at"] = now
                        _track_template(s, line, now)
                        match = re.search(
                            rb"\[auto_battle_repeat\] Battle (\d+)/(\d+) " + "成功".encode(), line
                        )
                        if match:
                            n, total = map(int, match.groups())
                            cumulative = re.search("累计 ".encode() + rb"(\d+)", line[match.end():])
                            if cumulative:
                                n = int(cumulative[1])
                            if s["clear_count"] < n <= total:
                                s["clear_count"] = s["completed"] = n
                                s["clear_at"] = now
                        s["cursor"] += len(line)
            s["trace_size"] = max(stat.st_size, s["cursor"])
            if grew:
                s["progress_at"] = now
            advanced = s["clear_count"] > before
            if advanced or grew:
                # Never retry an obsolete callback after progress resumes.
                for item in s["events"].values():
                    if item["event"] == "stale" or (advanced and item["event"] == "no_clear"):
                        _cancel_pending(item)
            stale = self.c.get("stale", 600)
            limit = self.c.get("no_clear", stale if s["clear_count"] or s.get("repeat_started") else 0)
            if not final:
                if stale and now - s["progress_at"] >= stale:
                    self.event("stale", s["trace_size"])
                elif limit and s["progress_at"] > s["clear_at"] and now - s["clear_at"] >= limit:
                    self.event("no_clear", s["clear_count"])
                elif limit and (streak := s.get("miss_streak")):
                    if (streak["count"] >= 20 and streak["last"] - streak["start"] >= 90
                            and 0 <= now - streak["last"] <= 15):
                        self.event("recognition_loop", s["clear_count"])
        if not final and self.c.get("rotation") and not self.s.get("rotation_blocked"):
            try:
                if self.monitor is None:
                    from rotation_queue import Monitor

                    self.monitor = Monitor(self.folder / self.c["rotation"], self.instance, self.task)
                pending = self.monitor.poll()
                self.s["rotation_revision"] = self.monitor.version
                self.s["completed"] = self.monitor.completed
                if pending:
                    self.event("rotation_due", pending["revision"])
            except Exception:
                self.log(traceback.format_exc())
                self.s["rotation_blocked"] = True
                self.event("rotation_review")

    def tick(self):
        self.restore()
        s = self.s
        now = time.time()
        if s["heartbeat"] and now - s["heartbeat"] > 120:
            self.log("heartbeat gap; reconciling persisted task")
        s.update(heartbeat=now, pid=os.getpid())
        if self.stop.exists():
            self.cancel("disarmed")
        elif not s["end"]:
            try:
                phase, status = self.snapshot()
                s.update(phase=phase, status=status)
            except Exception:
                phase, status = "unknown", ""
                if not s.get("lost"):
                    self.log(traceback.format_exc())
            if phase == "replaced" or (phase == "idle" and status in MANUAL):
                self.cancel("replaced" if phase == "replaced" else "manual_stop")
            elif phase == "idle":
                s.pop("lost", None)
                if now - s.setdefault("idle", now) >= 6:
                    kind = (
                        "failed"
                        if status in FAILED
                        else "completed"
                        if status in FINISHED
                        else "stopped_unknown"
                    )
                    if self.c.get("trace"):
                        try:
                            self.progress(now, final=True)
                        except Exception:
                            self.log(traceback.format_exc())
                    self.cancel(kind, flush=False)
                    self.event(kind)
            elif phase in ("offline", "unknown"):
                s.pop("idle", None)
                if now - s.setdefault("lost", now) >= 60:
                    self.event("disconnected" if phase == "offline" else "watch_error")
            else:
                s.pop("idle", None)
                s.pop("lost", None)
                try:
                    self.progress(now)
                except Exception:
                    if not s.get("trace_error"):
                        self.log(traceback.format_exc())
                    s["trace_error"] = True
                    self.event("watch_error")
        self.persist()
        if s["end"] and any("pending" in e["delivery"].values() for e in s["events"].values()):
            # Recheck the binding before retrying a terminal callback.
            try:
                phase, status = self.snapshot()
            except Exception:
                phase, status = "unknown", ""
            if phase in ("active", "replaced") or status in MANUAL:
                self.cancel("superseded")
        self.deliver()
        return bool(s["end"]) and not any(
            "pending" in i["delivery"].values() for i in s["events"].values()
        )

    def cleanup(self):
        if self.owned():
            if self.s["timer"] and sys.platform == "darwin":
                # A self-bootout can end the process before the next instruction.
                self.log("closed " + str(self.s["end"]))
                self.owner.unlink(missing_ok=True)
                guard_timer.manage(self.path, self.name, "remove")
                return
            if self.s["timer"]:
                guard_timer.manage(self.path, self.name, "remove")
            self.log("closed " + str(self.s["end"]))
            self.owner.unlink(missing_ok=True)

    def run(self, seconds):
        until = time.monotonic() + seconds
        while True:
            with exclusive(self.lock):
                if not self.owned():
                    return
                if self.tick():
                    self.cleanup()
                    return
            if time.monotonic() + 6 > until:
                return
            time.sleep(6)

    def remove(self):
        self.restore()
        self.stop.touch()
        for _ in range(60):
            try:
                with exclusive(self.lock):
                    self.restore()
                    if not self.s["end"]:
                        self.cancel("disarmed")
                    self.cleanup()
                return
            except BlockingIOError:
                time.sleep(0.5)
        raise RuntimeError("disarm requested; check status after the current callback finishes")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["install", "foreground", "run", "status", "remove"])
    p.add_argument("config", type=Path)
    a = p.parse_args()
    guard = Guard(a.config)
    try:
        if a.action in ("install", "foreground"):
            guard.arm(a.action == "install")
        if a.action == "remove":
            guard.remove()
        elif a.action in ("run", "foreground"):
            if a.action == "run" and sys.platform == "darwin":
                import signal

                signal.alarm(120)
            guard.run(46 if a.action == "run" else float("inf"))
        if a.action != "run":
            guard.restore()
            print(
                json.dumps(dict(guard.s, registered=guard.owned(), name=guard.name), ensure_ascii=False)
            )
    except BlockingIOError:
        if a.action != "run":
            raise
    except Exception:
        guard.log(traceback.format_exc())
        raise


if __name__ == "__main__":
    main()
