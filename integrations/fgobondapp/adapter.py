#!/usr/bin/env python3
"""FGOBondApp 本地只读适配器。

读取 FGOBondApp 仓库内的 data/pillar_frozen.db（终章柱子战冻结快照，只读），
把一份人工核实过的持有清单转换成给优化脚本用的精简 JSON。

用法：
    python integrations/fgobondapp/adapter.py --repo <FGOBondApp 根> \
        --owned examples/owned.json --out <不存在的输出文件>

只依赖 Python 3.10+ 标准库；不联网、不写上游目录、不复制上游代码或数据。
规则来源见同目录 README.md。
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sqlite3
import sys
import tempfile
from decimal import Decimal
from pathlib import Path
from typing import Any

SCHEMA_IN = "maafgo-agent/fgobondapp-owned/v1"
DB_RELATIVE_PATH = Path("data") / "pillar_frozen.db"
REQUIRED_TABLES = (
    "pillar_servants",
    "pillar_stage_traits",
    "pillar_costume_traits",
    "pillar_crafts",
)
STAGES = ("initial", "first", "second", "third", "fourth")
COSTUME_FORM_RE = re.compile(r"^costume_([0-9]+)$")
MAX_SAFE_ID = 2**53 - 1
# 下游 bond_optimizer.py 与 box.schema.json 最多接受 16 张不同候选礼装
MAX_CANDIDATE_CES = 16


class AdapterError(ValueError):
    """输入或快照不符合已核验规则。"""


class Snapshot:
    """从 pillar_frozen.db 读出的只读数据子集。"""

    def __init__(self, db_path: Path) -> None:
        if not db_path.is_file():
            raise AdapterError(f"找不到快照库：{db_path}")
        uri = db_path.resolve().as_uri() + "?mode=ro"
        try:
            conn = sqlite3.connect(uri, uri=True)
        except sqlite3.Error as exc:
            raise AdapterError(f"无法以只读方式打开快照库：{exc}") from exc
        try:
            conn.execute("PRAGMA query_only = ON")
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            missing = [t for t in REQUIRED_TABLES if t not in tables]
            if missing:
                raise AdapterError(
                    "快照库缺少表：" + ", ".join(missing) + "（不是预期的 pillar_frozen 结构）"
                )

            self.servants: dict[int, dict[str, Any]] = {}
            for sid, name, cost in conn.execute(
                "SELECT id, name, cost FROM pillar_servants"
            ):
                self.servants[int(sid)] = {
                    "name": "" if name is None else str(name),
                    "cost": int(cost or 0),
                }

            self.stage_traits: dict[tuple[int, str], set[str]] = {}
            for sid, stage, trait in conn.execute(
                "SELECT servant_id, stage, trait FROM pillar_stage_traits "
                "WHERE trait IS NOT NULL AND trait <> '' AND trait <> 'unknown'"
            ):
                key = (int(sid), str(stage))
                self.stage_traits.setdefault(key, set()).add(str(trait))

            self.costume_traits: dict[tuple[int, int], set[str]] = {}
            for sid, costume_id, trait in conn.execute(
                "SELECT servant_id, costume_id, trait FROM pillar_costume_traits "
                "WHERE trait IS NOT NULL AND trait <> '' AND trait <> 'unknown'"
            ):
                key = (int(sid), int(costume_id))
                self.costume_traits.setdefault(key, set()).add(str(trait))

            self.crafts: dict[int, dict[str, Any]] = {}
            for row in conn.execute(
                "SELECT id, name, cost, bonus_type, bonus_value, support_bonus, "
                "trigger_traits_json, is_bond_ce, is_event_limited FROM pillar_crafts"
            ):
                (
                    cid,
                    name,
                    cost,
                    bonus_type,
                    bonus_value,
                    support_bonus,
                    trigger_json,
                    is_bond_ce,
                    is_event_limited,
                ) = row
                self.crafts[int(cid)] = {
                    "name": "" if name is None else str(name),
                    "cost": int(cost or 0),
                    "bonus_type": None if bonus_type is None else str(bonus_type),
                    "bonus_value": bonus_value,
                    "support_bonus": support_bonus,
                    "trigger_traits_json": trigger_json,
                    "is_bond_ce": bool(is_bond_ce),
                    "is_event_limited": bool(is_event_limited),
                }
        except sqlite3.Error as exc:
            raise AdapterError(f"读取快照库失败：{exc}") from exc
        finally:
            conn.close()


def _parse_id(value: Any, where: str) -> int:
    if isinstance(value, bool):
        raise AdapterError(f"{where}: id 不能是布尔值")
    if isinstance(value, int):
        number = value
    elif isinstance(value, str) and re.fullmatch(r"[0-9]+", value.strip()):
        number = int(value.strip())
    else:
        raise AdapterError(f"{where}: id 必须是正整数或纯数字字符串")
    if number <= 0 or number > MAX_SAFE_ID:
        raise AdapterError(f"{where}: id 超出范围：{value!r}")
    return number


def _parse_room(value: Any, sid: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AdapterError(
            f"从者 {sid}: room 必须已知，为距当前开放牵绊硬上限的剩余总点数（非负整数）"
        )
    if isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            raise AdapterError(f"从者 {sid}: room 必须是整数")
        value = int(value)
    if value < 0:
        raise AdapterError(f"从者 {sid}: room 不能为负数")
    return value


def _parse_when(raw: Any, cid: int) -> list[list[str]]:
    """解析 trigger_traits_json：外层 OR、内层 AND。坏数据一律拒绝。"""
    if raw is None:
        return []
    if not isinstance(raw, str):
        raise AdapterError(f"礼装 {cid}: trigger_traits_json 类型异常")
    if not raw.strip():
        return []
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise AdapterError(f"礼装 {cid}: trigger_traits_json 不是合法 JSON") from exc
    if not isinstance(parsed, list):
        raise AdapterError(f"礼装 {cid}: 触发条件必须是数组")
    groups: list[list[str]] = []
    for group in parsed:
        if not isinstance(group, list) or not group:
            raise AdapterError(f"礼装 {cid}: 触发条件的每个 OR 组必须是非空数组")
        names: list[str] = []
        for trait in group:
            if not isinstance(trait, str) or not trait.strip() or trait == "unknown":
                raise AdapterError(f"礼装 {cid}: 触发特性名无效：{trait!r}")
            names.append(trait)
        groups.append(names)
    return groups


def _to_pct(value: Any, cid: int) -> int | float:
    """把库里的小数加成（0.2 = 20%）换算成百分数；2.5% 这类小数保留。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AdapterError(f"礼装 {cid}: bonus_value 不是数值")
    if not math.isfinite(float(value)) or float(value) <= 0:
        raise AdapterError(f"礼装 {cid}: bonus_value 不是正的有限数值")
    dec = (Decimal(str(value)) * 100).normalize()
    hundredths = dec * 100
    if dec > 10000 or abs(hundredths - hundredths.to_integral_value()) >= Decimal("0.0000001"):
        raise AdapterError(
            f"礼装 {cid}: bonus_value 换算出的百分数 {dec} 不符合下游规则"
            "（必须在 0 到 10000 之间且最多两位小数）"
        )
    if dec == dec.to_integral_value():
        return int(dec)
    return float(dec)


def _servant_form_traits(
    snapshot: Snapshot, sid: int, form: str
) -> tuple[set[str], str]:
    if form in STAGES:
        traits = snapshot.stage_traits.get((sid, form))
        if not traits:
            raise AdapterError(f"从者 {sid}: 快照里没有形态 {form!r} 的特性数据")
        return set(traits), form
    match = COSTUME_FORM_RE.fullmatch(form)
    if match:
        costume_id = int(match.group(1))
        traits = snapshot.costume_traits.get((sid, costume_id))
        if not traits:
            raise AdapterError(f"从者 {sid}: 快照里没有灵衣形态 {form!r} 的特性数据")
        return set(traits), form
    raise AdapterError(
        f"从者 {sid}: form 必须是 {', '.join(STAGES)} 或 costume_<id>，实际为 {form!r}"
    )


def _convert_owned(snapshot: Snapshot, owned: Any) -> dict[str, Any]:
    if not isinstance(owned, dict):
        raise AdapterError("持有清单顶层必须是 JSON 对象")
    allowed_top = {"schema", "note", "servants", "ces"}
    unknown_top = sorted(set(owned) - allowed_top)
    if unknown_top:
        raise AdapterError("持有清单包含未知字段：" + ", ".join(unknown_top))
    if "schema" in owned and owned["schema"] != SCHEMA_IN:
        raise AdapterError(f"schema 必须为 {SCHEMA_IN!r}")
    if "note" in owned and not isinstance(owned["note"], str):
        raise AdapterError("note 必须是字符串")
    if "servants" not in owned or "ces" not in owned:
        raise AdapterError("持有清单必须同时包含 servants 和 ces 数组")
    raw_servants = owned["servants"]
    raw_ces = owned["ces"]
    if not isinstance(raw_servants, list) or not isinstance(raw_ces, list):
        raise AdapterError("servants 和 ces 必须是数组")
    if len(raw_ces) > MAX_CANDIDATE_CES:
        raise AdapterError(
            f"ces 提供了 {len(raw_ces)} 张，超过下游最多 {MAX_CANDIDATE_CES} 张候选礼装的限制"
            "（见 scripts/bond_optimizer.py 与 schemas/box.schema.json）。"
            "请从输入持有清单的 ces 数组中自行筛选，先移除当前队伍用不上、已被占用或对本队不生效的礼装，"
            f"只保留最多 {MAX_CANDIDATE_CES} 张后重试；适配器不会自动截断，也不会扩大下游组合规模。"
        )

    seen_servants: set[int] = set()
    servants: list[dict[str, Any]] = []
    owned_traits: list[set[str]] = []
    for index, item in enumerate(raw_servants):
        where = f"servants[{index}]"
        if not isinstance(item, dict):
            raise AdapterError(f"{where}: 条目必须是对象")
        unknown = sorted(set(item) - {"id", "form", "room", "grand"})
        if unknown:
            raise AdapterError(f"{where}: 未知字段 " + ", ".join(unknown))
        sid = _parse_id(item.get("id"), where)
        if sid in seen_servants:
            raise AdapterError(f"从者 id 重复：{sid}")
        seen_servants.add(sid)
        if sid not in snapshot.servants:
            raise AdapterError(f"{where}: 从者 {sid} 不在终章柱子战冻结快照中")
        form = item.get("form")
        if not isinstance(form, str) or not form:
            raise AdapterError(f"从者 {sid}: form 必须明确给出当前实际战斗形态")
        traits, form = _servant_form_traits(snapshot, sid, form)
        # 与上游 loadTraitTables 一致：每个形态都补上自身特性 svt:<id>（供条件礼装匹配）
        traits.add(f"svt:{sid}")
        if "room" not in item:
            raise AdapterError(
                f"从者 {sid}: 缺少 room（距当前开放牵绊硬上限的剩余总点数，必须已知）"
            )
        room = _parse_room(item["room"], sid)
        grand = item.get("grand", False)
        if not isinstance(grand, bool):
            raise AdapterError(f"从者 {sid}: grand 必须是布尔值")
        meta = snapshot.servants[sid]
        servants.append(
            {
                "id": str(sid),
                "name": meta["name"],
                "cost": meta["cost"],
                "traits": sorted(traits),
                "room": room,
                "grand": grand,
                "form": form,
            }
        )
        owned_traits.append(traits)

    servants.sort(key=lambda row: int(row["id"]))

    seen_ces: set[int] = set()
    ces: list[dict[str, Any]] = []
    for index, item in enumerate(raw_ces):
        where = f"ces[{index}]"
        if not isinstance(item, dict):
            raise AdapterError(f"{where}: 条目必须是对象（仅允许 id 字段）")
        unknown = sorted(set(item) - {"id"})
        if unknown:
            raise AdapterError(f"{where}: 未知字段 " + ", ".join(unknown))
        cid = _parse_id(item.get("id"), where)
        if cid in seen_ces:
            raise AdapterError(f"礼装 id 重复：{cid}")
        seen_ces.add(cid)
        craft = snapshot.crafts.get(cid)
        if craft is None:
            raise AdapterError(f"{where}: 礼装 {cid} 不在终章柱子战冻结快照中")
        if not craft["is_bond_ce"]:
            raise AdapterError(f"礼装 {cid}: 不是牵绊礼装，不能纳入牵绊加成清单")
        if craft["is_event_limited"]:
            raise AdapterError(
                f"礼装 {cid}: 属于活动限定效果，无法在当前场景核验，不能静默纳入"
            )
        bonus_type = craft["bonus_type"]
        pct = _to_pct(craft["bonus_value"], cid)
        if bonus_type == "trait":
            when = _parse_when(craft["trigger_traits_json"], cid)
            if not when:
                raise AdapterError(f"礼装 {cid}: 特性礼装缺少触发条件")
            matched = any(
                any(all(t in traits for t in group) for group in when)
                for traits in owned_traits
            )
            if not matched:
                raise AdapterError(
                    f"礼装 {cid}: 特性条件不匹配任何已核实持有从者的当前形态，不能静默纳入"
                )
        elif bonus_type == "universal":
            when = _parse_when(craft["trigger_traits_json"], cid)
            if when:
                raise AdapterError(f"礼装 {cid}: 通用礼装却带有触发条件，规则不匹配")
        else:
            raise AdapterError(
                f"礼装 {cid}: 不支持的加成类型 {bonus_type!r}，效果无法核验"
            )
        ces.append(
            {
                "id": str(cid),
                "name": craft["name"],
                "cost": int(craft["cost"]),
                "pct": pct,
                "when": when,
            }
        )

    ces.sort(key=lambda row: int(row["id"]))
    return {"servants": servants, "ces": ces}


def convert(repo_root: Path, owned: Any) -> dict[str, Any]:
    """读取 repo_root/data/pillar_frozen.db 并转换已解析的持有清单。"""
    repo_root = Path(repo_root)
    if not repo_root.is_dir():
        raise AdapterError(f"--repo 不是目录：{repo_root}")
    snapshot = Snapshot(repo_root / DB_RELATIVE_PATH)
    return _convert_owned(snapshot, owned)


def load_owned(path: Path) -> Any:
    path = Path(path)
    if not path.is_file():
        raise AdapterError(f"找不到持有清单：{path}")
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise AdapterError(f"无法以 UTF-8 读取持有清单：{exc}") from exc
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise AdapterError(f"持有清单不是合法 JSON：{exc}") from exc


def write_new_output(out_path: Path, payload: dict[str, Any]) -> None:
    """只写入不存在的文件；先写同目录临时文件再原子落位，不覆盖已有文件。"""
    out_path = Path(out_path)
    if out_path.exists() or out_path.is_symlink():
        raise AdapterError(f"输出文件已存在，拒绝覆盖：{out_path}")
    text = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    parent = out_path.parent
    parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".fgobondapp-", suffix=".tmp", dir=parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if out_path.exists() or out_path.is_symlink():
            raise AdapterError(f"输出文件已存在，拒绝覆盖：{out_path}")
        os.replace(tmp_path, out_path)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def main(argv: list[str] | None = None) -> int:
    # 中文提示统一走 UTF-8，避免 Windows 管道默认代码页导致调用方解码失败
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass
    parser = argparse.ArgumentParser(
        description="FGOBondApp pillar_frozen.db 本地只读适配器"
    )
    parser.add_argument("--repo", required=True, help="FGOBondApp 本地 checkout 根目录")
    parser.add_argument("--owned", required=True, help="已核实持有清单 JSON（UTF-8）")
    parser.add_argument("--out", required=True, help="输出文件（必须尚不存在）")
    args = parser.parse_args(argv)
    try:
        out_path = Path(args.out)
        if out_path.exists() or out_path.is_symlink():
            raise AdapterError(f"输出文件已存在，拒绝覆盖：{out_path}")
        owned = load_owned(Path(args.owned))
        payload = convert(Path(args.repo), owned)
        write_new_output(out_path, payload)
    except AdapterError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"错误：文件操作失败：{exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
