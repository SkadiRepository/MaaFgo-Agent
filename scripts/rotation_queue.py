"""Forecast the native max-bond queue and stage a replacement batch. No game writes."""

import argparse
import json
import os
import re
import tempfile
from copy import deepcopy
from itertools import combinations
from pathlib import Path

from bond_optimizer import check_effect, gain, integer, require, setup, solve


def read(path):
    return json.loads(path.read_text("utf-8-sig"))


def select(queue, costs, count, budget):
    """First affordable subsequence of length count; reserve enough for simultaneous caps."""
    tail = [[] for _ in range(len(queue) + 1)]
    for j in reversed(range(len(queue))):
        tail[j] = sorted(tail[j + 1] + [costs[queue[j]]])[:count]
    chosen = []
    for j, sid in enumerate(queue):
        need = count - len(chosen) - 1
        if len(tail[j + 1]) >= need and costs[sid] + sum(tail[j + 1][:need]) <= budget:
            chosen.append(sid)
            budget -= costs[sid]
            if len(chosen) == count:
                return chosen
    return []


class Rotation:
    def __init__(self, box, plan, state):
        self.box = deepcopy(box)
        self.p = deepcopy(plan)
        self.members, self.cards, self.slots, banned, self.external = setup(self.box, plan)
        require(
            not set(state) - {"party", "queue", "extras", "lead", "batch", "watch", "support_options"},
            "unknown state field",
        )
        self.constant = self.external
        self.supports = state.get("support_options", [[]])
        require(
            isinstance(self.supports, list)
            and self.supports
            and all(isinstance(t, list) for t in self.supports),
            "support_options",
        )
        for option in self.supports:
            for c in option:
                require(
                    isinstance(c, dict) and not set(c) - {"name", "pct", "when"}, "unknown support effect"
                )
                check_effect(c)
        self.external = self.constant + self.supports[0]
        self.p["external"] = self.external
        self.room_bounds = {}
        self.party = deepcopy(state["party"])
        self.queue = list(state["queue"])
        self.extras = state.get("extras", {})
        self.lead, self.batch = state.get("lead", 20), state.get("batch", 8)
        require(integer(self.lead, 1) and integer(self.batch, 1) and self.batch <= 1000, "lead/batch")
        require(isinstance(state["queue"], list) and isinstance(self.extras, dict), "queue/extras")
        require(isinstance(self.party, list) and len(self.party) == len(self.slots), "party length")
        self.positions = [r["slot"] for r in self.party]
        require(
            all(integer(j, 1) and j <= 6 for j in self.positions)
            and self.positions == sorted(set(self.positions)),
            "actual slots in ascending order",
        )
        self.free = [j for j, s in enumerate(self.slots) if "fixed" not in s]
        require(self.free, "no rotating positions")
        require(
            all(
                not set(r) - {"slot", "id", "ce", "extra_ce"}
                and s.get("fixed", r["id"]) == r["id"]
                and (not r.get("ce") or s.get("open", True))
                for r, s in zip(self.party, self.slots)
            ),
            "check fixed members, fields and locked CE slots",
        )
        ids = [r["id"] for r in self.party]
        require(
            len(set(ids)) == len(ids)
            and len(set(self.queue)) == len(self.queue)
            and set(ids + self.queue) <= self.members.keys() - banned,
            "party or queue IDs",
        )
        self.queue = [i for i in self.queue if i not in ids and self.members[i]["room"]]
        self.costs = {i: s["cost"] for i, s in self.members.items()}
        require(all(self.grand(i) and k in self.cards for i, k in self.extras.items()), "candidate extras")
        self.at = 0
        self.events = []
        self.last_use = None
        require(self.score()[-1], "starting party is missing a required CE")

    def grand(self, i):
        return self.p["grand_extra"] and self.members[i].get("grand", False)

    def score(self):
        keys = [r[k] for r in self.party for k in ("ce", "extra_ce") if r.get(k) is not None]
        require(len(set(keys)) == len(keys) and set(keys) <= self.cards.keys(), "unknown/duplicate CE")
        require(all(not r.get("extra_ce") or self.grand(r["id"]) for r in self.party), "invalid extra")
        cost = sum(
            self.costs[r["id"]] + (self.cards[r["ce"]]["cost"] if r.get("ce") else 0) for r in self.party
        )
        require(cost <= self.p["limit"], "over COST limit")
        effects = [self.cards[k] for k in keys] + self.external
        raw, total, weighted = [], 0, 0
        for slot, row in zip(self.slots, self.party):
            m = self.members[row["id"]]
            raw.append(slot["base"] * (10000 + sum(gain(c, set(m["traits"])) for c in effects)) // 10000)
            value = min(raw[-1], m["room"])
            total += value
            weighted += value * m.get("weight", 1)
        return cost, raw, total, weighted, set(self.p.get("must_ce", [])) <= set(keys)

    def best(self, holes=()):
        # Lock all survivors. In particular, the CE comparison never adds a lost Grand slot.
        slots = [
            dict(s) if j in holes else dict(s, fixed=r["id"])
            for j, (s, r) in enumerate(zip(self.slots, self.party))
        ]
        return solve(self.box, dict(self.p, slots=slots, runs=max(1, self.p["runs"] - self.at)))

    def windows(self):
        """Bounds until the next roster change, allowing support to vary on every clear."""
        _, raw, _, _, _ = self.score()
        windows = []
        for j, row in enumerate(self.party):
            i = row["id"]
            m = self.members[i]
            traits = set(m["traits"])
            base = self.slots[j]["base"]
            cards = [self.cards[r[k]] for r in self.party for k in ("ce", "extra_ce") if r.get(k)]
            fixed = 10000 + sum(gain(c, traits) for c in cards + self.constant)
            rates = [
                base * (fixed + sum(gain(c, traits) for c in option)) // 10000 for option in self.supports
            ]
            lo, hi = self.room_bounds.get(i, (m["room"], m["room"]))
            windows.append(
                {
                    "slot": row["slot"],
                    "id": i,
                    "rotates": j in self.free,
                    "min_rate": min(rates),
                    "max_rate": max(rates),
                    "estimate": raw[j],
                    "by_option": rates,
                    "room_low": lo,
                    "room_high": hi,
                    "earliest": self.at + (lo + max(rates) - 1) // max(rates) if hi else None,
                    "latest": self.at + (hi + min(rates) - 1) // min(rates) if hi else None,
                }
            )
        return windows

    def observe(self, completed, changes):
        """Rebase on confirmed swaps, not on which slot the forecast expected."""
        require(self.at <= completed < self.p["runs"] and changes, "bad rotation timestamp")
        n = completed - self.at
        windows = self.windows()
        used = set()
        for j, r in enumerate(self.party):
            i = r["id"]
            m = self.members[i]
            if r["slot"] in changes:
                old, new = changes[r["slot"]]
                candidates = [k for k in self.queue if self.members[k].get("name") == new]
                require(
                    j in self.free and old == m.get("name") and len(candidates) == 1,
                    "unverified member or slot",
                )
                k = candidates[0]
                used.add(r["slot"])
                m["room"] = 0
                self.queue.remove(k)
                r["id"] = k
                r.pop("extra_ce", None)
                if k in self.extras:
                    r["extra_ce"] = self.extras[k]
            elif m["room"]:
                w = windows[j]
                lo, hi = self.room_bounds.get(i, (m["room"], m["room"]))
                floor = 1 if j in self.free else 0
                require(hi - n * w["min_rate"] >= floor or not floor, "bond snapshot needs refresh")
                self.room_bounds[i] = max(floor, lo - n * w["max_rate"]), max(floor, hi - n * w["min_rate"])
                m["room"] = max(floor, m["room"] - n * w["estimate"])
        require(used == set(changes), "unknown actual slot")
        self.at = completed

    def audit(self):
        _, _, total, weighted, required = self.score()
        best = self.best()
        if not required or not best or (best["weighted"], best["effective"]) > (weighted, total):
            return ("change_ce" if required else "required_ce"), {
                "kept": total,
                "optimized": best["effective"] if best else None,
                "recoverable": best["effective"] - total if best else None,
                "kept_weighted": weighted,
                "optimized_weighted": best["weighted"] if best else None,
            }
        return None, None

    def advance(self):
        _, raw, _, _, _ = self.score()
        left = self.p["runs"] - self.at
        rows = [self.members[r["id"]] for r in self.party]
        step = min([left] + [(rows[j]["room"] + raw[j] - 1) // raw[j] for j in self.free])
        self.at += step
        for m, rate in zip(rows, raw):
            m["room"] = max(0, m["room"] - step * rate)
        return [] if self.at == self.p["runs"] else [j for j in self.free if not rows[j]["room"]]

    def swap(self, holes):
        # Native rotation only carries the primary CE. A candidate's own extra must be confirmed.
        cost = self.score()[0]
        budget = self.p["limit"] - cost + sum(self.costs[self.party[j]["id"]] for j in holes)
        chosen = select(self.queue, self.costs, len(holes), budget)
        if not chosen:
            return False
        changes = []
        for j, i in zip(holes, chosen):
            r = self.party[j]
            changes.append({"slot": r["slot"], "old": r["id"], "new": i})
            r["id"] = i
            r.pop("extra_ce", None)
            if i in self.extras:
                r["extra_ce"] = self.extras[i]
            self.queue.remove(i)
        self.events.append({"after": self.at, "changes": changes})
        self.last_use = self.at
        return True

    def forecast(self):
        self.origin = deepcopy(self)
        windows = self.windows()
        focus = [w for w in windows if w["rotates"]]
        first_latest = min(w["latest"] or self.at for w in focus)
        possible = [
            w
            for w in focus
            if (w["earliest"] or self.at) <= first_latest and (w["earliest"] or self.at) < self.p["runs"]
        ]

        # All slots see the SAME support on each run. If b must have capped by
        # the run immediately before a caps, a cannot be first (ties stay in).
        def always_earlier(b, a):
            need = a["room_low"] - a["max_rate"]
            return (
                b is not a
                and need > 0
                and all(need * y >= b["room_high"] * x for x, y in zip(a["by_option"], b["by_option"]))
            )

        possible = [a for a in possible if not any(always_earlier(b, a) for b in focus)]
        uncertain = any(w["earliest"] != w["latest"] for w in focus)
        reason, holes, comparison = None, [], None
        if self.at:
            reason, comparison = self.audit()
        while not reason and self.at < self.p["runs"]:
            holes = self.advance()
            if not holes:
                break
            if not self.swap(holes):
                reason = "refill"
                break
            holes = []
            try:
                reason, comparison = self.audit()
            except ValueError:
                reason = "verify_extra"
                break
        boundary = self.at if reason else None
        # Start early even if the last substitute will stay for hundreds of runs.
        trigger = self.last_use if reason == "refill" and self.last_use is not None else boundary
        self.branches = []
        if possible and uncertain and (boundary is None or boundary > self.origin.at):
            self.branches = possible
            earliest = min(w["earliest"] or self.origin.at for w in possible)
            trigger = min(trigger, earliest) if trigger is not None else earliest
        self.holes = holes
        self.report = {
            "reason": reason,
            "windows": windows,
            "possible_first": [w["slot"] for w in possible],
            "after": boundary,
            "expected": self.events,
            "comparison": comparison,
            "prepare_at": max(self.origin.at, trigger - self.lead + 1) if trigger is not None else None,
            "party_at_boundary": deepcopy(self.party),
            "remaining_queue": list(self.queue),
        }
        return self.report

    def draft(self):
        """First roster after the boundary, then the next common candidate list."""
        if not self.report["reason"] or self.report["reason"] == "verify_extra":
            return None
        sim = deepcopy(self)
        first = sim.best(sim.holes)
        if not first:
            return {"status": "no_feasible_team"}

        def roster(best):
            return [
                dict(slot=j, **{k: r[k] for k in ("id", "ce", "extra_ce") if k in r})
                for j, r in zip(sim.positions, best["party"])
            ]

        sim.party = roster(first)
        initial = deepcopy(sim.party)
        sim.queue, sim.events = [], []
        queue = []
        stop = "batch_limit"
        while len(queue) < self.batch:
            holes = sim.advance()
            if not holes:
                stop = "goal"
                break
            next_team = sim.best(holes)
            if not next_team:
                stop = "no_feasible_team"
                break
            ids = [next_team["party"][j]["id"] for j in holes]
            if len(queue) + len(ids) > self.batch:
                break
            sim.queue = ids[:]
            if not sim.swap(holes):
                stop = "rebuild_cost"
                break
            try:
                _, _, total, weighted, required = sim.score()
            except ValueError:
                stop = "verify_extra"
                break
            if not required or (weighted, total) < (next_team["weighted"], next_team["effective"]):
                stop = "change_ce"
                break
            queue.extend(ids)
        return {
            "status": "review",
            "party": initial,
            "cost": first["cost"],
            "effective": first["effective"],
            "slots": [self.positions[j] for j in self.free],
            "queue": queue,
            "next_check": sim.at,
            "stop": stop,
        }

    def preview(self, completed):
        require(integer(completed) and completed <= self.p["runs"], "completed")
        out = dict(self.report, completed=completed)
        if out["prepare_at"] is not None and completed >= out["prepare_at"]:
            # Independent early warnings, not an instruction to swap before MAX is observed.
            out["alternatives"] = []
            groups = (g for n in range(1, len(self.branches) + 1) for g in combinations(self.branches, n))
            for group in groups:
                branch = deepcopy(self.origin)
                first = [w["slot"] for w in group]
                at = max(w["earliest"] or branch.at for w in group)
                if at > min(w["latest"] or branch.at for w in group):
                    continue
                n = at - branch.at
                for j, row in enumerate(branch.party):
                    m = branch.members[row["id"]]
                    if row["slot"] in first:
                        m["room"] = 0
                    else:
                        m["room"] = max(
                            int(j in branch.free), m["room"] - n * out["windows"][j]["estimate"]
                        )
                branch.at += n
                pos = [branch.positions.index(k) for k in first]
                if branch.swap(pos):
                    try:
                        reason, cmp = branch.audit()
                    except ValueError:
                        reason, cmp = "verify_extra", None
                    candidate = [branch.party[j]["id"] for j in pos]
                    branch.holes = []
                else:
                    reason, cmp, candidate = "refill", None, None
                    branch.holes = pos
                branch.report = {"reason": reason}
                out["alternatives"].append(
                    {
                        "first": first,
                        "candidates": candidate,
                        "reason": reason,
                        "comparison": cmp,
                        "draft": branch.draft() if reason else None,
                    }
                )
            out["draft"] = self.draft()
            out["due"] = out["after"] is not None and completed >= out["after"]
        return out


def load(path):
    box, plan, state = (read(path.parent / k) for k in ("box.json", "plan.json", path.name))
    job = Rotation(box, plan, state)
    job.forecast()
    return job, state.get("watch", {})


class Monitor:
    """Use only the explicit, per-task recognition trace, not mixed MXU logs."""

    success = re.compile(r"\[auto_battle_repeat\] Battle (\d+)/(\d+) 成功 \(累计 (\d+)\)")
    change = re.compile(r"(\d+)号位 (.+?) → (.+?)(?=，(?:\d+号位 |COST))")

    def __init__(self, path, instance, task):
        self.job, w = load(path)
        require((w["instance"], w["task_id"]) == (instance, task), "watch identity mismatch")
        self.live = deepcopy(self.job.origin)
        self.instance, self.task = instance, task
        self.ack = w.get("ack_revision")
        require(self.ack is None or integer(self.ack), "ack_revision")
        self.source, self.count = w["source"], w["count"]
        require(
            isinstance(self.source, str)
            and self.source
            and integer(self.count, 1)
            and self.count <= self.job.p["runs"],
            "watch source/count",
        )
        self.trace = path.parent / w["trace"]
        self.output = path.parent / w["output"]
        require(self.output.suffix.lower() == ".json", "expected a JSON draft path")
        self.key = None
        self.offset = self.completed = self.changes = 0
        self.version = 0
        self.started = self.matched = self.saved = False

    def line(self, line):
        if "[auto_battle_repeat] start battle_count=" in line:
            require(
                not self.started and f"start battle_count={self.count} " in line,
                "trace restarted or count mismatch",
            )
            self.started = True
        if "[auto_battle_repeat] inner_param:" in line:
            param = json.loads(line.split("inner_param:", 1)[1])
            require(
                self.started and param.get("chaldea_import_source") == self.source, "trace source mismatch"
            )
            self.matched = True
        if any(
            v in line
            for v in (
                "本次周回将跳过这名候选",
                "继续查找下一名候选",
                "已使用 1 个梦火",
                "没有符合条件的换人候选",
                "本次周回不换人",
                "未能完成羁绊处理",
            )
        ):
            raise ValueError("queue or bond cap changed")
        if "羁绊换人完成" in line:
            actual = {
                int(j): (old.strip(" 「」"), new.strip(" 「」"))
                for j, old, new in self.change.findall(line)
            }
            require(len(actual) == line.count(" → "), "ambiguous swap")
            self.live.observe(self.completed, actual)
            self.version += 1
            self.saved = False
        m = self.success.search(line)
        if m:
            n, count, total = map(int, m.groups())
            require(
                self.matched and count == self.count and n == total <= count, "inconsistent success log"
            )
            if n == self.completed:
                return
            require(n == self.completed + 1, "gap in successful clears")
            self.completed = n

    def poll(self):
        with self.trace.open("rb") as f:
            st = os.fstat(f.fileno())
            key = (st.st_dev, st.st_ino)
            require(self.key in (None, key) and st.st_size >= self.offset, "trace changed")
            self.key = key
            f.seek(self.offset)
            for raw in f:
                if not raw.endswith(b"\n"):
                    break
                self.line(raw.decode("utf-8-sig"))
                self.offset += len(raw)
        if self.changes != self.version:
            self.job = deepcopy(self.live)
            self.job.forecast()
            self.changes = self.version
        r = self.job.report
        if not self.matched or r["prepare_at"] is None:
            return None
        if not self.saved and self.completed >= r["prepare_at"]:
            data = dict(
                self.job.preview(self.completed),
                task_id=self.task,
                instance=self.instance,
                revision=self.version,
            )
            target = self.output.with_name(f"{self.output.stem}.r{self.version}{self.output.suffix}")
            # Publish the whole file or none. Never overwrite a player's work or an older forecast.
            with tempfile.NamedTemporaryFile(
                "w", dir=self.output.parent, encoding="utf-8", delete=False
            ) as f:
                tmp = Path(f.name)
                try:
                    json.dump(data, f, ensure_ascii=False, indent=2)
                    f.close()
                    try:
                        os.link(tmp, target)
                    except FileExistsError:
                        old = read(target)
                        for k in ("completed", "due"):
                            old.pop(k, None)
                            data.pop(k, None)
                        require(old == data, "stale draft path")
                finally:
                    f.close()
                    tmp.unlink(missing_ok=True)
            self.saved = True
        # Never treat a forecast alone as a confirmed CE change.
        if self.version == self.ack:
            return None
        if r["reason"] != "refill" and r["after"] != self.live.at:
            return None
        if r["after"] is not None and self.completed >= r["after"]:
            return {
                "reason": r["reason"],
                "completed": self.completed,
                "after": r["after"],
                "prepared": self.saved,
                "revision": self.version,
            }
        return None


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("state", type=Path, help="rotation JSON beside box.json and plan.json")
    ap.add_argument("--completed", type=int, default=0)
    args = ap.parse_args()
    try:
        model, _ = load(args.state)
        print(json.dumps(model.preview(args.completed), ensure_ascii=False, indent=2))
    except (KeyError, ValueError, TypeError, OSError, AttributeError) as exc:
        ap.error(str(exc))
