#!/usr/bin/env python3
"""Offline builder and validator for MaaFgo native battle-plan JSON.

Only Python 3.10+ standard library is used. The tool never starts a game,
emulator, device or network service. Output is always written to a new file;
existing files are never overwritten.
"""
from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path
from typing import Any

CARD_TYPES = {
    1: "arts", 2: "buster", 3: "quick",
    "1": "arts", "2": "buster", "3": "quick",
    "arts": "arts", "buster": "buster", "quick": "quick",
}
CARD_TYPE_LABEL = {"arts": "Arts", "buster": "Buster", "quick": "Quick"}
SUPPORT_TYPES = {None, "none", "friend", "npc", "fixed"}
ORDER_CHANGE_IDS = {20, 210, 440}
MAX_ACTIONS = 5000
MAX_ISSUES = 200

ROOT_KEYS = {
    "minBuild", "appBuild", "quest", "options", "team", "delegate", "actions",
    "isCritTeam", "maaAdvancedStrategy", "maaBondRotation",
}
BBC_ROOT_KEYS = {"_source", "_bbcSource", "_bbcWaveTurns", "_conversionWarnings"}
TEAM_KEYS = {"name", "onFieldSvts", "backupSvts", "mysticCode", "svts"}
MEMBER_KEYS = {
    "svtId", "limitCount", "transformVal", "skillLvs", "skillIds", "appendLvs",
    "tdId", "tdLv", "lv", "atkFou", "hpFou", "fixedAtk", "fixedHp", "ceId",
    "ceLimitBreak", "ceLv", "equip1", "equip2", "equip3", "supportType",
    "cardStrengthens", "commandCodeIds", "disabledExtraSkills", "allowedExtraSkills",
    "customPassives", "customPassiveLvs", "grandSvt", "classBoardData",
    "starMapLevel", "grandStarMapLevel", "supportClassFilter",
}
ACTION_KEYS = {"type", "svt", "skill", "attacks", "options", "actor", "maaExtraTurns"}
CARD_KEYS = {"svt", "card", "isTD", "critical", "cardType", "isAuto", "actor", "anyServant"}
OPTION_KEYS = {"playerTarget", "enemyTarget", "random", "threshold"}
DELEGATE_KEYS = {
    "actWeightSelections", "skillActSelectSelections", "tdTypeChanges",
    "ptRandomIndexes", "canActivateDecisions", "damageSelections",
    "replaceMemberIndexes",
}
TOP_EDIT_KEYS = {"maaAdvancedStrategy", "maaBondRotation", "options", "quest",
                 "isCritTeam", "_source", "minBuild", "appBuild"}


def _is_int(value: Any) -> bool:
    return type(value) is int


def _is_number(value: Any) -> bool:
    return type(value) in (int, float)


def _is_empty_member(member: Any) -> bool:
    return member is None or member == {}


def card_color(value: Any) -> str | None:
    if type(value) not in (int, str):
        return None
    return CARD_TYPES.get(value)


def _identified(member: Any) -> bool:
    return isinstance(member, dict) and _is_int(member.get("svtId")) and member["svtId"] > 0


def _unspecified_friend(member: Any) -> bool:
    if not isinstance(member, dict) or member.get("supportType") != "friend":
        return False
    sid = member.get("svtId")
    return sid is None or (_is_int(sid) and sid == 0)


def empty_document() -> dict:
    """Return the minimal native shape accepted by the current editor."""
    return {
        "team": {
            "name": "未命名方案",
            "mysticCode": None,
            "onFieldSvts": [None, None, None],
            "backupSvts": [None, None, None],
        },
        "actions": [],
    }


def load_json(path: str | Path) -> Any:
    p = Path(path)
    raw = p.read_bytes()
    return json.loads(raw.decode("utf-8-sig"))


def _has_support_filter(member: dict) -> bool:
    for key in ("starMapLevel",):
        if _is_int(member.get(key)):
            return True
    if member.get("grandSvt") is True and _is_int(member.get("grandStarMapLevel")):
        return True
    equip1 = member.get("equip1")
    first = equip1.get("id") if isinstance(equip1, dict) else member.get("ceId")
    if _is_int(first) and first > 0:
        return True
    if member.get("grandSvt") is True:
        third = member.get("equip3")
        if isinstance(third, dict) and _is_int(third.get("id")) and third["id"] > 0:
            return True
        board = member.get("classBoardData")
        if isinstance(board, dict) and type(board.get("grandBondEquipSkillChange")) is bool:
            return True
    return False


class Report:
    def __init__(self) -> None:
        self.issues: list[dict] = []
        self.omitted = 0
        self.error_count = 0
        self.warning_count = 0
        self.summary: dict[str, int] = {
            "turns": 0, "extraTurns": 0, "actions": 0, "skills": 0,
            "masterSkills": 0, "orderChanges": 0, "retirements": 0,
            "noblePhantasms": 0, "cards": 0, "servants": 0,
        }

    def add(self, severity: str, path: str, code: str, message: str) -> None:
        if severity == "error":
            self.error_count += 1
        elif severity == "warning":
            self.warning_count += 1
        if len(self.issues) < MAX_ISSUES:
            self.issues.append({"severity": severity, "path": path, "code": code, "message": message})
        else:
            self.omitted += 1

    def error(self, path: str, code: str, message: str) -> None:
        self.add("error", path, code, message)

    def warning(self, path: str, code: str, message: str) -> None:
        self.add("warning", path, code, message)

    def result(self) -> dict:
        return {
            "valid": self.error_count == 0,
            "issues": self.issues,
            "issue_count": self.error_count + self.warning_count,
            "error_count": self.error_count,
            "warning_count": self.warning_count,
            "omitted": self.omitted,
            "summary": self.summary,
        }


def validate_battle(data: Any, *, fixed_only: bool = False) -> dict:
    """Validate the native Chaldea/MaaFgo battle JSON contract.

    fixed_only=True relaxes requirements that would force free/unidentified
    slots to be bound: empty slots, missing support, actions referencing a
    free slot, targets on free slots and no-NP advisories are not errors.
    Structural and index checks still apply.
    """
    r = Report()

    def integer(node: dict, key: str, path: str, lo: int, hi: int | None = None,
                nullable: bool = True) -> None:
        if key not in node or (node[key] is None and nullable):
            return
        value = node[key]
        if not _is_int(value) or value < lo or (hi is not None and value > hi):
            bound = f"{lo}–{hi}" if hi is not None else f"≥ {lo}"
            r.error(f"{path}.{key}", "invalid_integer", f"{key} 必须是 {bound} 的整数")

    def boolean(node: dict, key: str, path: str) -> None:
        if node.get(key) is not None and type(node[key]) is not bool:
            r.error(f"{path}.{key}", "invalid_boolean", f"{key} 必须是布尔值")

    def unknown(node: dict, known: set[str], path: str) -> None:
        for key in node:
            if key not in known:
                p = f"{path}.{key}" if path else str(key)
                r.warning(p, "preserved_field", "未识别字段将原样保留，当前执行器可能不使用它")

    if not isinstance(data, dict):
        r.error("$", "invalid_root", "顶层必须是 JSON 对象")
        return r.result()

    known_root = set(ROOT_KEYS)
    if data.get("_source") == "bbc":
        known_root |= BBC_ROOT_KEYS
    unknown(data, known_root, "")
    for key in ("minBuild", "appBuild"):
        integer(data, key, "$", 0)
    boolean(data, "isCritTeam", "$")
    for key in ("maaAdvancedStrategy", "maaBondRotation"):
        if data.get(key) is not None and not isinstance(data[key], dict):
            r.error(key, "invalid_object", f"{key} 必须是对象或 null")
    if data.get("options") is not None:
        if not isinstance(data["options"], dict):
            r.error("options", "invalid_object", "options 必须是对象或 null")
        else:
            r.warning("options", "simulation_only", "顶层 options 是模拟参数，不会改变实战行为")
    if data.get("quest") is not None:
        quest = data["quest"]
        if not isinstance(quest, dict):
            r.error("quest", "invalid_object", "quest 必须是对象或 null")
        else:
            for key in ("id", "phase"):
                if key not in quest:
                    r.error(f"quest.{key}", "required_field", "关卡信息需要 id 和 phase")
                else:
                    integer(quest, key, "quest", 1, nullable=False)
            unknown(quest, {"id", "phase", "enemyHash", "region"}, "quest")

    team = data.get("team")
    if not isinstance(team, dict):
        r.error("team", "required_team", "缺少 team 对象")
        return r.result()
    if team.get("svts"):
        r.error("team.svts", "unsupported_formation", "请使用 onFieldSvts / backupSvts，不支持新版 svts")
    unknown(team, TEAM_KEYS, "team")
    if team.get("name") is not None and not isinstance(team["name"], str):
        r.error("team.name", "invalid_string", "队名必须是字符串或 null")

    slots: list[dict] = []  # current six positions: {"initial": 0..5, "member": dict|None}
    initial_members: list[dict | None] = [None] * 6
    owned: dict[int, int] = {}
    support_count = 0
    front_has_fixed = False

    for group_index, group in enumerate(("onFieldSvts", "backupSvts")):
        raw_slots = team.get(group)
        path_group = f"team.{group}"
        if not isinstance(raw_slots, list) or len(raw_slots) != 3:
            r.error(path_group, "invalid_slots", "首发和候补都必须是三槽数组")
            raw_slots = raw_slots if isinstance(raw_slots, list) else []
        for index in range(3):
            slot_no = group_index * 3 + index
            path = f"{path_group}[{index}]"
            raw = raw_slots[index] if index < len(raw_slots) else None
            if _is_empty_member(raw):
                slots.append({"initial": slot_no, "member": None})
                continue
            if not isinstance(raw, dict):
                r.error(path, "invalid_servant", "从者槽位必须是对象、空对象 {} 或 null")
                slots.append({"initial": slot_no, "member": None})
                continue

            member = raw
            initial_members[slot_no] = member
            slots.append({"initial": slot_no, "member": member})
            r.summary["servants"] += 1
            if slot_no < 3:
                front_has_fixed = True

            support_type = member.get("supportType", "none")
            if support_type not in SUPPORT_TYPES:
                r.error(path + ".supportType", "invalid_support", "supportType 应为 none / friend / npc")
            if support_type == "fixed":
                r.warning(path + ".supportType", "legacy_support", "fixed 是历史助战类型，建议改用 friend / npc")
            is_support = support_type in ("friend", "npc", "fixed")
            if is_support:
                support_count += 1
                if support_type == "friend" and _unspecified_friend(member) and not _has_support_filter(member):
                    if not fixed_only:
                        r.warning(path, "unrestricted_support", "好友助战未指定从者、礼装或星图筛选，可能匹配任意助战")
            unspecified = _unspecified_friend(member)
            if not unspecified:
                if member.get("svtId") is None:
                    r.error(path + ".svtId", "missing_servant", "请填写 svtId，或将空位写为 null")
                else:
                    integer(member, "svtId", path, 1, nullable=False)
            for key, lo, hi in (("lv", 1, 120), ("tdLv", 1, 5), ("tdId", 0, None),
                                ("limitCount", 0, None), ("transformVal", 0, None),
                                ("atkFou", 0, None), ("hpFou", 0, None), ("fixedAtk", 0, None),
                                ("fixedHp", 0, None), ("ceId", 0, None), ("ceLv", 0, 100)):
                integer(member, key, path, lo, hi)
            for key in ("ceLimitBreak", "grandSvt"):
                boolean(member, key, path)
            for key, lengths, lo, hi, nullable_items in (
                ("skillLvs", (3,), 0, 10, False),
                ("appendLvs", (3, 5), 0, 10, False),
                ("skillIds", (3,), 0, None, True),
                ("cardStrengthens", (5,), 0, None, False),
                ("commandCodeIds", (5,), 0, None, True),
            ):
                values = member.get(key)
                if values is None:
                    continue
                if not isinstance(values, list):
                    r.error(f"{path}.{key}", "invalid_array", f"{key} 必须是数组或 null")
                    continue
                if values and len(values) not in lengths:
                    r.warning(f"{path}.{key}", "legacy_array_length", f"{key} 数组长度不是标准值，已保留原样")
                for vi, value in enumerate(values):
                    if value is None and nullable_items:
                        continue
                    if not _is_int(value) or value < lo or (hi is not None and value > hi):
                        r.error(f"{path}.{key}[{vi}]", "invalid_level", "该值必须是范围内的整数")

            for key in ("starMapLevel", "grandStarMapLevel"):
                value = member.get(key)
                if value is None:
                    continue
                if not is_support:
                    r.error(f"{path}.{key}", "star_map_support_only", f"{key} 只用于助战筛选")
                elif not _is_int(value) or not 0 <= value <= 9999:
                    r.error(f"{path}.{key}", "invalid_star_map_level", "星图等级需要 0–9999 的整数")
                elif key == "grandStarMapLevel" and member.get("grandSvt") is not True:
                    r.error(f"{path}.{key}", "inactive_grand_filter_only", "冠位星图仅用于已勾选 grandSvt 的冠位从者")

            board = member.get("classBoardData")
            if board is not None:
                if not isinstance(board, dict):
                    r.error(path + ".classBoardData", "invalid_object", "classBoardData 必须是对象或 null")
                else:
                    boolean(board, "grandBondEquipSkillChange", path + ".classBoardData")
                    unknown(board, {"grandBondEquipSkillChange"}, path + ".classBoardData")

            for equip_key in ("equip1", "equip2", "equip3"):
                equip = member.get(equip_key)
                if equip is None:
                    continue
                ep = f"{path}.{equip_key}"
                if not isinstance(equip, dict):
                    r.error(ep, "invalid_equip", "礼装必须是对象或 null")
                    continue
                integer(equip, "id", ep, 0)
                integer(equip, "lv", ep, 0, 100)
                boolean(equip, "limitBreak", ep)
                unknown(equip, {"id", "lv", "limitBreak", "candidates"}, ep)
                candidates = equip.get("candidates")
                if candidates is None:
                    continue
                cp = ep + ".candidates"
                if not isinstance(candidates, list):
                    r.error(cp, "invalid_equip_candidates", "候选礼装必须是数组或 null")
                    continue
                if len(candidates) > 2:
                    r.error(cp, "too_many_equip_candidates", "每格礼装最多两个额外候选")
                if candidates and not is_support:
                    r.error(cp, "equip_candidates_support_only", "多候选礼装仅用于助战筛选")
                seen_ce: set[int] = set()
                primary = equip.get("id")
                if _is_int(primary) and primary > 0:
                    seen_ce.add(primary)
                for ci, candidate in enumerate(candidates):
                    cpath = f"{cp}[{ci}]"
                    if not isinstance(candidate, dict):
                        r.error(cpath, "invalid_equip_candidate", "候选礼装必须是对象")
                        continue
                    if "id" not in candidate:
                        r.error(cpath + ".id", "missing_equip_candidate_id", "候选礼装缺少 id")
                    else:
                        integer(candidate, "id", cpath, 1, nullable=False)
                    integer(candidate, "lv", cpath, 0, 100)
                    boolean(candidate, "limitBreak", cpath)
                    if "candidates" in candidate:
                        r.error(cpath + ".candidates", "nested_equip_candidates", "候选礼装不能嵌套")
                    cid = candidate.get("id")
                    if _is_int(cid) and cid > 0:
                        if cid in seen_ce:
                            r.error(cpath + ".id", "duplicate_equip_candidate", "同一格候选礼装 ID 不能重复")
                        seen_ce.add(cid)

            if support_type in (None, "none") and _identified(member):
                sid = member["svtId"]
                if sid in owned:
                    r.error(path + ".svtId", "duplicate_servant",
                            f"槽位 {slot_no + 1} 与槽位 {owned[sid] + 1} 是同一名自有从者；请改为助战或更换")
                else:
                    owned[sid] = slot_no
            if unspecified and not fixed_only:
                identity_keys = ("lv", "tdLv", "tdId", "skillLvs", "appendLvs", "skillIds",
                                 "limitCount", "transformVal", "atkFou", "hpFou", "fixedAtk",
                                 "fixedHp", "cardStrengthens", "commandCodeIds")
                if any(bool(member.get(k)) for k in identity_keys):
                    r.warning(path, "unspecified_support_attributes",
                              "未指定从者的助战会忽略等级、技能和宝具等属性")
            unknown(member, MEMBER_KEYS, path)

    if support_count > 1:
        r.error("team", "multiple_supports", "队伍最多只能设置一个助战槽位")
    elif support_count == 0 and not fixed_only:
        r.warning("team", "missing_support", "队伍未设置助战；无助战关卡可忽略")
    if not front_has_fixed and not fixed_only:
        r.error("team.onFieldSvts", "empty_frontline", "至少需要一位前排从者")

    mystic = team.get("mysticCode")
    mystic_id: int | None = None
    if mystic is not None:
        if not isinstance(mystic, dict):
            r.error("team.mysticCode", "invalid_object", "御主礼装必须是对象或 null")
        else:
            integer(mystic, "mysticCodeId", "team.mysticCode", 0)
            integer(mystic, "level", "team.mysticCode", 0, 10)
            unknown(mystic, {"mysticCodeId", "level"}, "team.mysticCode")
            if _is_int(mystic.get("mysticCodeId")):
                mystic_id = mystic["mysticCodeId"]

    actions = data.get("actions", [])
    if actions is None:
        actions = []
    if not isinstance(actions, list):
        r.error("actions", "invalid_actions", "actions 必须是数组")
        return r.result()
    if len(actions) > MAX_ACTIONS:
        r.error("actions", "too_many_actions", f"动作超过 {MAX_ACTIONS} 条，请拆分方案")
        return r.result()
    r.summary["actions"] = len(actions)

    def check_binding(raw: Any, slot_index: int, path: str, current_slots: list[dict],
                      current_retired: set[int], required: bool = False) -> bool:
        if raw is None and not required:
            return True
        if (not isinstance(raw, dict) or not _is_int(raw.get("initialSlot"))
                or not 0 <= raw["initialSlot"] <= 5
                or not _is_int(raw.get("svtId")) or raw["svtId"] <= 0):
            r.error(path + ".actor", "invalid_actor_binding", "actor 需要 initialSlot 0–5 和正整数 svtId")
            return False
        for key in raw:
            if key not in ("initialSlot", "svtId"):
                r.warning(f"{path}.actor.{key}", "preserved_field", "未识别字段将原样保留")
        initial = raw["initialSlot"]
        if initial in current_retired:
            r.error(path + ".actor", "retired_actor", "该从者已退场，不能继续施放技能或出卡")
            return False
        if current_slots[slot_index]["initial"] != initial:
            r.error(path + ".actor", "actor_position_mismatch", "动作绑定的从者与当前槽位不一致")
            return False
        member = initial_members[initial]
        if fixed_only and not _identified(member):
            return True
        if not _identified(member) or member["svtId"] != raw["svtId"]:
            r.error(path + ".actor", "actor_identity_mismatch", "动作绑定身份与初始编队不一致")
            return False
        return True

    def parse_delegate(delegate: Any, prefix: str) -> list[Any]:
        swaps: list[Any] = []
        if delegate is None:
            return swaps
        dp = prefix + "delegate"
        if not isinstance(delegate, dict):
            r.error(dp, "invalid_object", "delegate 必须是对象或 null")
            return swaps
        unknown(delegate, DELEGATE_KEYS, dp)
        for key, allowed in (("tdTypeChanges", (1, 2, 3)), ("skillActSelectSelections", (0, 1, 2))):
            values = delegate.get(key)
            if values is None:
                continue
            if not isinstance(values, list):
                r.error(f"{dp}.{key}", "invalid_array", f"{key} 必须是数组或 null")
                continue
            for index, value in enumerate(values):
                if key == "tdTypeChanges" and isinstance(value, str):
                    value = {"arts": 1, "buster": 2, "quick": 3}.get(value)
                if not _is_int(value) or value not in allowed:
                    r.error(f"{dp}.{key}[{index}]", "invalid_special_choice", f"选择值不在支持范围 {allowed}")
        for key in DELEGATE_KEYS - {"replaceMemberIndexes", "tdTypeChanges", "skillActSelectSelections"}:
            values = delegate.get(key)
            if values is None:
                continue
            if not isinstance(values, list):
                r.error(f"{dp}.{key}", "invalid_array", f"{key} 必须是数组或 null")
            elif values:
                if key == "actWeightSelections" and all(_is_int(v) and v == -1 for v in values):
                    r.warning(f"{dp}.{key}", "simulation_random_skip", "方案跳过随机效果模拟，实战仍按实际随机结果")
                else:
                    r.error(f"{dp}.{key}", "unsupported_delegate", "当前执行器不支持该模拟选择")
        raw_swaps = delegate.get("replaceMemberIndexes")
        if raw_swaps is not None and not isinstance(raw_swaps, list):
            r.error(dp + ".replaceMemberIndexes", "invalid_array", "换人配置必须是数组")
        elif isinstance(raw_swaps, list):
            for si, swap in enumerate(raw_swaps):
                sp = f"{dp}.replaceMemberIndexes[{si}]"
                if (not isinstance(swap, list) or len(swap) != 2
                        or any(not _is_int(v) for v in swap)
                        or not 0 <= swap[0] <= 2 or not 0 <= swap[1] <= 5):
                    r.error(sp, "invalid_swap", "换人格式为 [前排0–2, 候补0–2]；历史兼容候补3–5")
                    continue
                absolute_back = swap[1] + 3 if swap[1] <= 2 else swap[1]
                if swap[1] >= 3:
                    r.warning(sp, "legacy_swap", "保留历史绝对候补索引；新建方案建议使用相对候补 0–2")
                swaps.append((swap[0], absolute_back))
        return swaps

    def validate_sequence(seq_actions: list, delegate: Any, current_slots: list[dict],
                          current_retired: set[int], prefix: str, is_extra: bool) -> None:
        swaps = parse_delegate(delegate, prefix)
        swap_ptr = 0
        trailing_skill = False
        no_np_turns: list[tuple[int, str]] = []

        def check_children(children: Any, action_path: str, action_index: int) -> None:
            if is_extra:
                r.error(action_path + ".maaExtraTurns", "nested_extra_turns", "额外回合不能再嵌套")
                return
            if not isinstance(children, list):
                r.error(action_path + ".maaExtraTurns", "invalid_extra_turns", "maaExtraTurns 必须是数组")
                return
            for ci, child in enumerate(children):
                cp = f"{action_path}.maaExtraTurns[{ci}]"
                if not isinstance(child, dict):
                    r.error(cp, "invalid_extra_turn", "额外回合必须是对象")
                    continue
                if "maaExtraTurns" in child:
                    r.error(cp + ".maaExtraTurns", "nested_extra_turns", "额外回合不能再嵌套")
                unknown(child, {"actions", "delegate"}, cp)
                child_actions = child.get("actions")
                if not isinstance(child_actions, list) or not child_actions or not all(isinstance(a, dict) for a in child_actions):
                    r.error(cp + ".actions", "invalid_extra_turn", "额外回合需要非空的 actions 数组")
                    continue
                if child_actions[-1].get("type") != "attack" or any(a.get("type") == "attack" for a in child_actions[:-1]):
                    r.error(cp + ".actions", "invalid_extra_turn", "额外回合必须且只能以最后一个 attack 结束")
                    continue
                if child.get("delegate") is not None and not isinstance(child.get("delegate"), dict):
                    r.error(cp + ".delegate", "invalid_object", "delegate 必须是对象或 null")
                    continue
                r.summary["actions"] += len(child_actions)
                if r.summary["actions"] > MAX_ACTIONS:
                    r.error(cp, "too_many_actions", "主回合与额外回合动作合计超过上限")
                    return
                validate_sequence(child_actions, child.get("delegate"),
                                  copy.deepcopy(current_slots), set(current_retired),
                                  cp + ".", True)

        for ai, action in enumerate(seq_actions):
            path = f"{prefix}actions[{ai}]"
            if not isinstance(action, dict):
                r.error(path, "invalid_action", "动作必须是对象")
                continue
            unknown(action, ACTION_KEYS, path)
            if "maaExtraTurns" in action:
                if action.get("type") != "attack":
                    r.error(path + ".maaExtraTurns", "invalid_extra_turns", "额外回合只能挂在 attack 动作上")
                else:
                    check_children(action["maaExtraTurns"], path, ai)

            kind = action.get("type")
            options = action.get("options")
            if options is not None and not isinstance(options, dict):
                r.error(path + ".options", "invalid_object", "options 必须是对象或 null")
                options = {}
            options = options or {}
            unknown(options, OPTION_KEYS, path + ".options")
            integer(options, "playerTarget", path + ".options", 0, 2)
            integer(options, "enemyTarget", path + ".options", 0, 8)
            for key in ("random", "threshold"):
                if options.get(key) is not None and not _is_number(options[key]):
                    r.error(f"{path}.options.{key}", "invalid_number", f"{key} 必须是数值或 null")

            if kind == "skill":
                trailing_skill = True
                skill = action.get("skill")
                if not _is_int(skill) or not 0 <= skill <= 2:
                    r.error(path + ".skill", "invalid_skill", "技能索引必须是 0–2")
                svt = action.get("svt")
                if svt is None:
                    r.summary["masterSkills"] += 1
                    if not mystic_id:
                        r.error(path + ".svt", "missing_mystic_code", "御主技能需要明确选择御主礼装")
                    if _is_int(skill) and skill == 2 and mystic_id in ORDER_CHANGE_IDS:
                        if swap_ptr >= len(swaps):
                            r.error(path, "missing_swap", "换人服技能 3 缺少对应的 delegate.replaceMemberIndexes")
                        else:
                            swap = swaps[swap_ptr]
                            swap_ptr += 1
                            if swap is not None:
                                front, back = swap
                                if current_slots[back]["initial"] in current_retired:
                                    r.error(path, "retired_swap", "已退场的从者不能通过换人重新入场")
                                elif (current_slots[front]["member"] is None or current_slots[back]["member"] is None) and not fixed_only:
                                    r.error(path, "empty_swap", "换人双方在该动作时点都必须有从者")
                                elif current_slots[front]["member"] is None and current_slots[back]["member"] is None and fixed_only:
                                    pass
                                else:
                                    current_slots[front], current_slots[back] = current_slots[back], current_slots[front]
                                    r.summary["orderChanges"] += 1
                elif _is_int(svt) and 0 <= svt <= 2:
                    r.summary["skills"] += 1
                    check_binding(action.get("actor"), svt, path, current_slots, current_retired)
                    member = current_slots[svt]["member"]
                    if member is None and not fixed_only:
                        r.error(path + ".svt", "empty_actor", "该动作时点的前排槽位为空")
                    elif _unspecified_friend(member) and not fixed_only:
                        r.error(path + ".svt", "unspecified_support_actor", "未指定从者的助战不能安排从者技能")
                else:
                    r.error(path + ".svt", "invalid_front_slot", "技能执行者必须是当前前排 0–2，御主技能用 null")
                target = options.get("playerTarget")
                if _is_int(target) and 0 <= target <= 2 and current_slots[target]["member"] is None and not fixed_only:
                    r.error(path + ".options.playerTarget", "empty_target", "该动作时点的我方目标槽位为空")

            elif kind == "retire":
                trailing_skill = True
                svt = action.get("svt")
                if not _is_int(svt) or not 0 <= svt <= 2:
                    r.error(path + ".svt", "invalid_front_slot", "退场者必须是当前前排 0–2")
                    continue
                binding_ok = check_binding(action.get("actor"), svt, path, current_slots, current_retired, required=True)
                member = current_slots[svt]["member"]
                if fixed_only and not _identified(member):
                    if binding_ok:
                        r.warning(path, "free_slot_retirement_skipped", "固定核心模式下自由位退场状态不推演")
                    continue
                if not _identified(member):
                    r.error(path, "empty_retirement_actor", "退场标记需要明确的当前前排从者")
                    continue
                if not binding_ok:
                    continue
                incoming = next((i for i in range(3, 6)
                                 if current_slots[i]["member"] is not None
                                 and current_slots[i]["initial"] not in current_retired), None)
                if incoming is None:
                    r.error(path, "no_retirement_replacement", "退场后没有存活候补可以递补")
                    continue
                inc_member = current_slots[incoming]["member"]
                if not _identified(inc_member):
                    r.error(path, "unknown_retirement_replacement", "递补候补未指定从者，无法确认自然退场完成")
                    continue
                if inc_member["svtId"] == member["svtId"]:
                    r.error(path, "ambiguous_retirement_replacement", "退场者与递补者同名，无法安全确认递补")
                    continue
                outgoing = current_slots[svt]
                current_slots[svt] = current_slots.pop(incoming)
                current_slots.append(outgoing)
                current_retired.add(outgoing["initial"])
                r.summary["retirements"] += 1

            elif kind == "attack":
                r.summary["extraTurns" if is_extra else "turns"] += 1
                trailing_skill = False
                attacks = action.get("attacks")
                if attacks is None:
                    attacks = []
                if not isinstance(attacks, list):
                    r.error(path + ".attacks", "invalid_cards", "attacks 必须是数组或 null")
                    continue
                if len(attacks) > 3:
                    r.error(path + ".attacks", "too_many_cards", "每回合最多三张出卡意图")
                has_np = any(isinstance(c, dict) and c.get("isTD") is True and c.get("isAuto") is not True for c in attacks)
                if not is_extra and r.summary["turns"] <= 3 and not has_np:
                    no_np_turns.append((r.summary["turns"], path + ".attacks"))
                seen_np: set[int] = set()
                seen_cards: set[tuple[int, int]] = set()
                for ci, card in enumerate(attacks):
                    cp = f"{path}.attacks[{ci}]"
                    if not isinstance(card, dict):
                        r.error(cp, "invalid_card", "出卡意图必须是对象")
                        continue
                    unknown(card, CARD_KEYS, cp)
                    if "isAuto" in card and type(card["isAuto"]) is not bool:
                        r.error(cp + ".isAuto", "invalid_boolean", "isAuto 必须是布尔值")
                        continue
                    if type(card.get("anyServant", False)) is not bool:
                        r.error(cp + ".anyServant", "invalid_boolean", "anyServant 必须是布尔值")
                        continue
                    if card.get("isAuto") is True:
                        if card.get("anyServant") is True:
                            r.error(cp, "conflicting_any_servant_card", "isAuto 与 anyServant 不能同时为 true")
                        elif any(k in card for k in ("svt", "card", "isTD", "cardType", "critical")):
                            r.error(cp, "conflicting_auto_card", "默认普通卡占位不能同时指定 svt、card、isTD、cardType 或 critical")
                        else:
                            r.summary["cards"] += 1
                        continue
                    if card.get("anyServant") is True:
                        if any(k in card for k in ("svt", "actor", "card", "critical")):
                            r.error(cp, "conflicting_any_servant_card", "任意从者卡不能同时指定 svt、actor、card 或 critical")
                        elif type(card.get("isTD")) is not bool:
                            r.error(cp + ".isTD", "invalid_boolean", "任意从者卡需要布尔值 isTD")
                        elif card.get("isTD") is True:
                            if "cardType" in card:
                                r.error(cp + ".cardType", "conflicting_any_servant_card", "任意从者宝具不能同时指定 cardType")
                            else:
                                r.summary["noblePhantasms"] += 1
                        elif card_color(card.get("cardType")) is None:
                            r.error(cp + ".cardType", "unsupported_card_color", "任意从者普通卡需要 Arts=1 / Buster=2 / Quick=3")
                        else:
                            r.summary["cards"] += 1
                        continue

                    svt = card.get("svt")
                    boolean(card, "isTD", cp)
                    boolean(card, "critical", cp)
                    if not _is_int(svt) or not 0 <= svt <= 2:
                        r.error(cp + ".svt", "invalid_front_slot", "出卡必须指向当前前排 0–2")
                    else:
                        member = current_slots[svt]["member"]
                        if member is None and not fixed_only:
                            r.error(cp + ".svt", "empty_actor", "出卡时的前排槽位为空")
                        elif _unspecified_friend(member) and not fixed_only:
                            r.error(cp + ".svt", "unspecified_support_actor", "未指定从者的助战不能安排宝具或指定普通卡")
                        check_binding(card.get("actor"), svt, cp, current_slots, current_retired)
                    if card.get("isTD") is True:
                        r.summary["noblePhantasms"] += 1
                        if _is_int(svt) and 0 <= svt <= 2:
                            if svt in seen_np:
                                r.error(cp, "duplicate_np", "同一回合不能重复指定同一槽位的宝具")
                            seen_np.add(svt)
                        cval = card.get("card")
                        if cval is not None and (not _is_int(cval) or cval != -1):
                            r.error(cp + ".card", "invalid_np_card", "标准宝具 card 必须为 -1")
                        elif cval is None:
                            r.warning(cp + ".card", "legacy_np_card", "宝具缺少 card，建议显式写 -1")
                    else:
                        r.summary["cards"] += 1
                        index = card.get("card")
                        if not _is_int(index) or not 0 <= index <= 4:
                            r.error(cp + ".card", "invalid_deck_index", "普通面卡 card 必须是牌组索引 0–4，不是屏幕位置")
                        elif _is_int(svt) and 0 <= svt <= 2:
                            key = (svt, index)
                            if key in seen_cards:
                                r.error(cp + ".card", "duplicate_deck_card", "同一攻击组重复指定同一从者的同一张面卡")
                            seen_cards.add(key)
                        if card_color(card.get("cardType")) is None:
                            r.error(cp + ".cardType", "unsupported_card_color", "cardType 只支持 Arts=1、Buster=2、Quick=3 及对应英文")
                    if card.get("critical") is True:
                        r.warning(cp + ".critical", "critical_simulation_only", "暴击只是模拟记录，实战无法保证")
            else:
                r.error(path + ".type", "unsupported_action", f"不支持的动作类型 {kind!r}")

        if swap_ptr < len(swaps):
            r.error(prefix + "delegate.replaceMemberIndexes", "unused_swap",
                    "存在没有对应换人服技能 3 的换人配置")
        if not is_extra:
            if trailing_skill:
                r.warning(prefix + "actions", "trailing_skills", "末尾技能没有 attack 收束，执行器会补一个默认出卡回合")
                r.summary["turns"] += 1
            if not fixed_only:
                for turn_no, path in no_np_turns:
                    if r.summary["turns"] >= 2:
                        r.warning(path, "early_turn_no_np", f"第{turn_no}回合未安排宝具，将按默认策略出普通卡")
            if not seq_actions and not fixed_only:
                r.warning(prefix + "actions", "default_battle", "方案没有固定回合，实战将使用默认战斗策略")

    validate_sequence(actions, data.get("delegate"), slots, set(), "", False)
    return r.result()


def _validate_or_raise_spec_list(value: Any, name: str) -> None:
    if not isinstance(value, list):
        raise ValueError(f"spec.{name} 必须是数组")


def build_from_spec(spec: Any, template: Any | None = None) -> dict:
    """Build a native document from a compact spec, optionally over a template."""
    if not isinstance(spec, dict):
        raise ValueError("spec 顶层必须是对象")
    allowed = {"name", "mysticCodeId", "mysticCodeLevel", "front", "backup", "actions",
               "delegate", "maaAdvancedStrategy", "maaBondRotation", "options", "quest",
               "isCritTeam", "_source"}
    extra = set(spec) - allowed
    if extra:
        raise ValueError(f"spec 含未知字段: {sorted(extra)}")
    doc = copy.deepcopy(template) if template is not None else empty_document()
    if not isinstance(doc, dict) or not isinstance(doc.get("team"), dict):
        raise ValueError("模板必须是包含 team 对象的原生方案 JSON")
    team = doc["team"]

    if "name" in spec:
        if not isinstance(spec["name"], str):
            raise ValueError("spec.name 必须是字符串")
        team["name"] = spec["name"]
    if "mysticCodeId" in spec:
        mid = spec["mysticCodeId"]
        if mid is None:
            if spec.get("mysticCodeLevel") is not None:
                raise ValueError("mysticCodeId 为 null 时不能设置 mysticCodeLevel")
            team["mysticCode"] = None
        else:
            if not _is_int(mid) or mid < 0:
                raise ValueError("spec.mysticCodeId 必须是非负整数或 null")
            team["mysticCode"] = {"mysticCodeId": mid}
    if "mysticCodeLevel" in spec:
        level = spec["mysticCodeLevel"]
        if not _is_int(level) or not 0 <= level <= 10:
            raise ValueError("spec.mysticCodeLevel 必须是 0–10 的整数")
        mc = team.get("mysticCode")
        if not isinstance(mc, dict) or not _is_int(mc.get("mysticCodeId")):
            raise ValueError("设置 mysticCodeLevel 前需要有效的 mysticCodeId")
        mc["level"] = level
    for key, team_key in (("front", "onFieldSvts"), ("backup", "backupSvts")):
        if key in spec:
            slots = spec[key]
            _validate_or_raise_spec_list(slots, key)
            if len(slots) != 3:
                raise ValueError(f"spec.{key} 必须正好有 3 个槽位")
            for i, member in enumerate(slots):
                if member is not None and not isinstance(member, dict):
                    raise ValueError(f"spec.{key}[{i}] 必须是对象、{{}} 或 null")
            team[team_key] = copy.deepcopy(slots)
    if "actions" in spec:
        _validate_or_raise_spec_list(spec["actions"], "actions")
        doc["actions"] = copy.deepcopy(spec["actions"])
    if "delegate" in spec:
        if spec["delegate"] is not None and not isinstance(spec["delegate"], dict):
            raise ValueError("spec.delegate 必须是对象或 null")
        doc["delegate"] = copy.deepcopy(spec["delegate"])
    for key in ("maaAdvancedStrategy", "maaBondRotation", "options", "quest", "_source"):
        if key in spec:
            doc[key] = copy.deepcopy(spec[key])
    if "isCritTeam" in spec:
        doc["isCritTeam"] = copy.deepcopy(spec["isCritTeam"])
    return doc


def apply_patch(doc: Any, patch: Any) -> dict:
    """Apply structured operations to a deep copy of a native document."""
    if not isinstance(doc, dict):
        raise ValueError("输入方案顶层必须是对象")
    if not isinstance(patch, dict) or not isinstance(patch.get("ops"), list):
        raise ValueError("patch 必须是含 ops 数组的对象")
    if set(patch) - {"ops", "note"}:
        raise ValueError(f"patch 含未知字段: {sorted(set(patch) - {'ops', 'note'})}")
    out = copy.deepcopy(doc)

    def need_team() -> dict:
        team = out.get("team")
        if not isinstance(team, dict):
            raise ValueError("方案缺少 team 对象，无法执行编队操作")
        return team

    def slot_path(slot: Any) -> tuple[str, int]:
        if not _is_int(slot) or not 1 <= slot <= 6:
            raise ValueError("slot 必须是 1–6 的整数（1–3 前排，4–6 候补）")
        return ("onFieldSvts" if slot <= 3 else "backupSvts"), (slot - 1) if slot <= 3 else (slot - 4)

    def check_keys(op: dict, allowed_keys: set[str], index: int) -> None:
        extra = set(op) - {"op"} - allowed_keys
        if extra:
            raise ValueError(f"ops[{index}] 含未知字段: {sorted(extra)}")

    for i, op in enumerate(patch["ops"]):
        if not isinstance(op, dict) or not isinstance(op.get("op"), str):
            raise ValueError(f"ops[{i}] 必须是含 op 字符串的对象")
        name = op["op"]
        prefix = f"ops[{i}] ({name})"
        if name == "set_name":
            check_keys(op, {"value"}, i)
            if not isinstance(op.get("value"), str):
                raise ValueError(f"{prefix}: value 必须是字符串")
            need_team()["name"] = op["value"]
        elif name == "set_mystic_code":
            check_keys(op, {"id", "level"}, i)
            team = need_team()
            mid = op.get("id")
            if mid is None:
                if op.get("level") is not None:
                    raise ValueError(f"{prefix}: 清除御主礼装时不能设置 level")
                team["mysticCode"] = None
            else:
                if not _is_int(mid) or mid < 0:
                    raise ValueError(f"{prefix}: id 必须是非负整数或 null")
                mc = {"mysticCodeId": mid}
                if "level" in op and op["level"] is not None:
                    if not _is_int(op["level"]) or not 0 <= op["level"] <= 10:
                        raise ValueError(f"{prefix}: level 必须是 0–10 的整数")
                    mc["level"] = op["level"]
                team["mysticCode"] = mc
        elif name == "set_slot":
            check_keys(op, {"slot", "member"}, i)
            group, idx = slot_path(op.get("slot"))
            if "member" not in op:
                raise ValueError(f"{prefix}: 缺少 member")
            member = op["member"]
            if member is not None and not isinstance(member, dict):
                raise ValueError(f"{prefix}: member 必须是对象、{{}} 或 null")
            team = need_team()
            slots = team.get(group)
            if not isinstance(slots, list) or len(slots) != 3:
                slots = [None, None, None]
            team[group] = list(slots)
            team[group][idx] = copy.deepcopy(member)
        elif name == "set_actions":
            check_keys(op, {"actions"}, i)
            if not isinstance(op.get("actions"), list):
                raise ValueError(f"{prefix}: actions 必须是数组")
            out["actions"] = copy.deepcopy(op["actions"])
        elif name == "append_actions":
            check_keys(op, {"actions"}, i)
            if not isinstance(op.get("actions"), list):
                raise ValueError(f"{prefix}: actions 必须是数组")
            actions = out.get("actions")
            if not isinstance(actions, list):
                raise ValueError(f"{prefix}: 现有 actions 不是数组")
            actions.extend(copy.deepcopy(op["actions"]))
        elif name == "insert_actions":
            check_keys(op, {"index", "actions"}, i)
            index = op.get("index")
            if not _is_int(index) or index < 0:
                raise ValueError(f"{prefix}: index 必须是非负整数")
            if not isinstance(op.get("actions"), list):
                raise ValueError(f"{prefix}: actions 必须是数组")
            actions = out.get("actions")
            if not isinstance(actions, list):
                raise ValueError(f"{prefix}: 现有 actions 不是数组")
            if index > len(actions):
                raise ValueError(f"{prefix}: index 超出范围 0–{len(actions)}")
            actions[index:index] = copy.deepcopy(op["actions"])
        elif name == "replace_action":
            check_keys(op, {"index", "action"}, i)
            index = op.get("index")
            if not _is_int(index) or not isinstance(op.get("action"), dict):
                raise ValueError(f"{prefix}: 需要整数 index 和对象 action")
            actions = out.get("actions")
            if not isinstance(actions, list) or not 0 <= index < len(actions):
                raise ValueError(f"{prefix}: index 超出范围")
            actions[index] = copy.deepcopy(op["action"])
        elif name == "remove_actions":
            check_keys(op, {"index", "count"}, i)
            index = op.get("index")
            count = op.get("count", 1)
            if not _is_int(index) or not _is_int(count) or index < 0 or count < 1:
                raise ValueError(f"{prefix}: 需要非负 index 和至少为 1 的 count")
            actions = out.get("actions")
            if not isinstance(actions, list) or index + count > len(actions):
                raise ValueError(f"{prefix}: 删除范围超出 actions")
            del actions[index:index + count]
        elif name == "move_action":
            check_keys(op, {"from", "to"}, i)
            src, dst = op.get("from"), op.get("to")
            actions = out.get("actions")
            if not isinstance(actions, list) or not _is_int(src) or not _is_int(dst):
                raise ValueError(f"{prefix}: 需要整数 from 和 to")
            if not 0 <= src < len(actions) or not 0 <= dst < len(actions):
                raise ValueError(f"{prefix}: from/to 超出范围")
            item = actions.pop(src)
            actions.insert(dst, item)
        elif name == "set_delegate":
            check_keys(op, {"delegate"}, i)
            if op.get("delegate") is not None and not isinstance(op.get("delegate"), dict):
                raise ValueError(f"{prefix}: delegate 必须是对象或 null")
            if op.get("delegate") is None:
                out.pop("delegate", None)
            else:
                out["delegate"] = copy.deepcopy(op["delegate"])
        elif name == "set_top":
            check_keys(op, {"key", "value"}, i)
            key = op.get("key")
            if key not in TOP_EDIT_KEYS:
                raise ValueError(f"{prefix}: key 必须是 {sorted(TOP_EDIT_KEYS)} 之一")
            if "value" not in op:
                raise ValueError(f"{prefix}: 缺少 value")
            out[key] = copy.deepcopy(op["value"])
        elif name == "delete_top":
            check_keys(op, {"key"}, i)
            key = op.get("key")
            if key not in TOP_EDIT_KEYS:
                raise ValueError(f"{prefix}: key 必须是 {sorted(TOP_EDIT_KEYS)} 之一")
            out.pop(key, None)
        else:
            raise ValueError(f"ops[{i}]: 未知操作 {name!r}")
    return out


def summarize_battle(doc: Any) -> dict:
    """Return a compact, data-free overview plus validation summary."""
    report = validate_battle(doc)
    result: dict[str, Any] = {
        "valid": report["valid"],
        "summary": report["summary"],
        "error_count": report["error_count"],
        "warning_count": report["warning_count"],
        "omitted": report["omitted"],
    }
    if not isinstance(doc, dict):
        return result
    team = doc.get("team") if isinstance(doc.get("team"), dict) else {}
    mc = team.get("mysticCode")
    result["name"] = team.get("name")
    result["mysticCodeId"] = mc.get("mysticCodeId") if isinstance(mc, dict) else None
    slots: list[dict | None] = []
    for group in ("onFieldSvts", "backupSvts"):
        raw = team.get(group) if isinstance(team.get(group), list) else []
        for idx in range(3):
            member = raw[idx] if idx < len(raw) else None
            if _is_empty_member(member) or not isinstance(member, dict):
                slots.append(None)
            else:
                info = {"svtId": member.get("svtId"), "supportType": member.get("supportType", "none")}
                for key in ("lv", "tdLv", "equip1"):
                    if key in member and member[key] is not None:
                        info[key] = member[key]
                slots.append(info)
    result["slots"] = slots
    result["actionCount"] = len(doc.get("actions")) if isinstance(doc.get("actions"), list) else 0
    result["issues"] = report["issues"]
    return result


def _output_path_taken(path: Path) -> bool:
    # 即使链接目标不存在也不覆盖；真正创建时仍使用排他模式。
    return path.exists() or path.is_symlink() or any(
        parent.is_symlink() and not parent.exists() for parent in path.parents
    )


def write_new_file(path: str | Path, text: str) -> Path:
    """Create a brand-new UTF-8 file; never overwrite or append."""
    target = Path(path)
    if _output_path_taken(target):
        raise FileExistsError(f"输出文件已存在或路径含符号链接，拒绝覆盖：{target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "x", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
        handle.flush()
    return target


def format_report(report: dict) -> str:
    lines: list[str] = []
    for item in report["issues"]:
        label = "错误" if item["severity"] == "error" else "提醒"
        lines.append(f"[{label}] {item['path']}: {item['message']} ({item['code']})")
    if report.get("omitted"):
        lines.append(
            f"（问题列表已截断：另有 {report['omitted']} 条未列出；"
            f"共 {report.get('error_count', 0)} 条错误、{report.get('warning_count', 0)} 条提醒）"
        )
    summary = report["summary"]
    verdict = "通过" if report["valid"] else "未通过"
    lines.append(
        f"校验{verdict}：回合 {summary['turns']}（额外 {summary['extraTurns']}），"
        f"动作 {summary['actions']}，从者 {summary['servants']}，"
        f"从者技能 {summary['skills']}，御主技能 {summary['masterSkills']}，"
        f"换人 {summary['orderChanges']}，退场 {summary['retirements']}，"
        f"宝具 {summary['noblePhantasms']}，普通卡 {summary['cards']}。"
    )
    return "\n".join(lines)


def _emit_report(report: dict, as_json: bool) -> None:
    if as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(format_report(report))


def _error_exit(message: str, code: int = 2) -> int:
    print(f"错误：{message}", file=sys.stderr)
    return code


def _ensure_output_new(output: str) -> str | None:
    if _output_path_taken(Path(output)):
        return f"输出文件已存在或路径含符号链接（含悬空符号链接），拒绝覆盖：{output}"
    return None


def cmd_validate(args: argparse.Namespace) -> int:
    try:
        doc = load_json(args.input)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return _error_exit(f"无法读取 {args.input}: {exc}")
    report = validate_battle(doc, fixed_only=args.fixed_only)
    _emit_report(report, args.json)
    return 0 if report["valid"] else 1


def cmd_build(args: argparse.Namespace) -> int:
    blocked = _ensure_output_new(args.output)
    if blocked:
        return _error_exit(blocked)
    try:
        spec = load_json(args.spec)
        template = load_json(args.template) if args.template else None
        doc = build_from_spec(spec, template)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        return _error_exit(f"生成失败：{exc}")
    report = validate_battle(doc, fixed_only=args.fixed_only)
    if report["valid"]:
        try:
            target = write_new_file(args.output, json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
        except OSError as exc:
            return _error_exit(f"写入失败：{exc}")
        if args.json:
            report = dict(report, written=str(target))
        else:
            print(f"已写入新文件：{target}")
    _emit_report(report, args.json)
    return 0 if report["valid"] else 1


def cmd_edit(args: argparse.Namespace) -> int:
    blocked = _ensure_output_new(args.output)
    if blocked:
        return _error_exit(blocked)
    try:
        doc = load_json(args.input)
        patch = load_json(args.patch)
        edited = apply_patch(doc, patch)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        return _error_exit(f"修改失败：{exc}")
    report = validate_battle(edited, fixed_only=args.fixed_only)
    if report["valid"]:
        try:
            target = write_new_file(args.output, json.dumps(edited, ensure_ascii=False, indent=2) + "\n")
        except OSError as exc:
            return _error_exit(f"写入失败：{exc}")
        if args.json:
            report = dict(report, written=str(target))
        else:
            print(f"已写入新文件：{target}")
    _emit_report(report, args.json)
    return 0 if report["valid"] else 1


def cmd_summary(args: argparse.Namespace) -> int:
    try:
        doc = load_json(args.input)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return _error_exit(f"无法读取 {args.input}: {exc}")
    overview = summarize_battle(doc)
    if args.json:
        print(json.dumps(overview, ensure_ascii=False, indent=2))
    else:
        print(f"方案：{overview.get('name')}；御主礼装：{overview.get('mysticCodeId')}")
        for i, slot in enumerate(overview.get("slots", []), 1):
            if slot is None:
                print(f"  {i}号位：自由/空")
            else:
                print(f"  {i}号位：svtId={slot.get('svtId')} 类型={slot.get('supportType')} "
                      f"等级={slot.get('lv', '未指定')} 宝具={slot.get('tdLv', '未指定')}")
        print(f"动作条数：{overview.get('actionCount')}；校验：{'通过' if overview['valid'] else '未通过'}")
        for item in overview.get("issues", []):
            if item["severity"] == "error":
                print(f"  [错误] {item['path']}: {item['message']}")
    return 0 if overview["valid"] else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="battle_builder.py",
        description="离线生成、修改并校验 MaaFgo 原生编队战斗 JSON；只写新文件，不覆盖已有文件。",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_val = sub.add_parser("validate", help="校验已有方案 JSON")
    p_val.add_argument("input", help="待校验 JSON 文件")
    p_val.add_argument("--fixed-only", action="store_true", help="只检查固定核心，不要求自由位有具体从者")
    p_val.add_argument("--json", action="store_true", help="输出 JSON 报告")
    p_val.set_defaults(func=cmd_validate)

    p_build = sub.add_parser("build", help="从结构化 spec 生成新方案（可叠加模板）")
    p_build.add_argument("spec", help="编队 spec JSON")
    p_build.add_argument("--output", "-o", required=True, help="新方案输出路径（必须不存在）")
    p_build.add_argument("--template", help="可选：原生编队 JSON 模板，spec 只覆盖给出的字段")
    p_build.add_argument("--fixed-only", action="store_true", help="按固定核心模式校验")
    p_build.add_argument("--json", action="store_true", help="输出 JSON 报告")
    p_build.set_defaults(func=cmd_build)

    p_edit = sub.add_parser("edit", help="按结构化 patch 修改方案并写入新文件")
    p_edit.add_argument("input", help="原始方案 JSON（只读）")
    p_edit.add_argument("patch", help="patch JSON")
    p_edit.add_argument("--output", "-o", required=True, help="新方案输出路径（必须不存在）")
    p_edit.add_argument("--fixed-only", action="store_true", help="按固定核心模式校验")
    p_edit.add_argument("--json", action="store_true", help="输出 JSON 报告")
    p_edit.set_defaults(func=cmd_edit)

    p_sum = sub.add_parser("summary", help="打印编队与动作摘要")
    p_sum.add_argument("input", help="方案 JSON 文件")
    p_sum.add_argument("--json", action="store_true", help="输出 JSON")
    p_sum.set_defaults(func=cmd_summary)
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            if not stream.isatty() and hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError, OSError):
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
