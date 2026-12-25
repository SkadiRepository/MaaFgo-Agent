"""Synthetic offline tests for scripts/battle_builder.py (no device/network)."""
from __future__ import annotations

import contextlib
import copy
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "battle_builder.py"
EXAMPLE = ROOT / "examples" / "battle.json"
EXAMPLE_PATCH = ROOT / "examples" / "battle-edit.json"

spec = importlib.util.spec_from_file_location("battle_builder", SCRIPT)
bb = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(bb)


def member(svt_id: int, support: str = "none", **extra) -> dict:
    data = {"svtId": svt_id, "supportType": support, "lv": 90, "tdLv": 1}
    data.update(extra)
    return data


def base_doc() -> dict:
    return {
        "team": {
            "name": "测试虚构队",
            "mysticCode": {"mysticCodeId": 210, "level": 10},
            "onFieldSvts": [member(910001), member(910002), member(910003, "friend")],
            "backupSvts": [member(910004), None, None],
        },
        "actions": [],
    }


def codes(report: dict, severity: str = "error") -> set[str]:
    return {i["code"] for i in report["issues"] if i["severity"] == severity}


class ExampleAndIoTest(unittest.TestCase):
    def test_example_valid_without_issues(self) -> None:
        doc = bb.load_json(EXAMPLE)
        report = bb.validate_battle(doc)
        self.assertTrue(report["valid"], report["issues"])
        self.assertEqual(report["issues"], [])
        s = report["summary"]
        self.assertEqual((s["turns"], s["orderChanges"], s["noblePhantasms"]), (2, 1, 2))
        self.assertEqual(s["cards"], 4)

    def test_example_patch_produces_new_valid_document(self) -> None:
        original = bb.load_json(EXAMPLE)
        before = copy.deepcopy(original)
        doc = bb.apply_patch(original, bb.load_json(EXAMPLE_PATCH))
        self.assertEqual(original, before)
        report = bb.validate_battle(doc)
        self.assertTrue(report["valid"], report["issues"])
        self.assertEqual(doc["team"]["name"], "示例编队（虚构数据）·修改版")
        self.assertEqual(doc["team"]["backupSvts"][1]["svtId"], 900104)
        self.assertEqual(doc["actions"][0], {"type": "skill", "svt": 0, "skill": 1})
        self.assertEqual(report["summary"]["turns"], 3)

    def test_example_cli_validate_and_summary(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            rc = bb.main(["validate", str(EXAMPLE), "--json"])
        self.assertEqual(rc, 0)
        self.assertTrue(json.loads(out.getvalue())["valid"])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = bb.main(["summary", str(EXAMPLE), "--json"])
        self.assertEqual(rc, 0)
        overview = json.loads(out.getvalue())
        self.assertEqual(overview["mysticCodeId"], 210)
        self.assertIsNone(overview["slots"][4])

    def test_write_only_new_file_and_commands_never_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            out_path = td_path / "nested" / "out.json"
            written = bb.write_new_file(out_path, "第一个\n")
            self.assertEqual(written.read_text(encoding="utf-8"), "第一个\n")
            with self.assertRaises(FileExistsError):
                bb.write_new_file(out_path, "第二个\n")
            self.assertEqual(out_path.read_text(encoding="utf-8"), "第一个\n")

            spec_path = td_path / "spec.json"
            spec_path.write_text(EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
            err = io.StringIO()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                rc = bb.main(["build", str(spec_path), "--output", str(out_path)])
            self.assertEqual(rc, 2)
            self.assertIn("拒绝覆盖", err.getvalue())
            self.assertEqual(out_path.read_text(encoding="utf-8"), "第一个\n")

            err = io.StringIO()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                rc = bb.main(["edit", str(EXAMPLE), str(EXAMPLE_PATCH), "--output", str(out_path)])
            self.assertEqual(rc, 2)
            self.assertEqual(out_path.read_text(encoding="utf-8"), "第一个\n")

    def test_build_and_edit_cli_create_new_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            example = bb.load_json(EXAMPLE)
            spec_path = td_path / "spec.json"
            spec_path.write_text(json.dumps({
                "name": example["team"]["name"],
                "mysticCodeId": example["team"]["mysticCode"]["mysticCodeId"],
                "mysticCodeLevel": example["team"]["mysticCode"]["level"],
                "front": example["team"]["onFieldSvts"],
                "backup": example["team"]["backupSvts"],
                "actions": example["actions"],
                "delegate": example["delegate"],
            }, ensure_ascii=False), encoding="utf-8")
            out1 = td_path / "built.json"
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(bb.main(["build", str(spec_path), "--output", str(out1)]), 0)
            self.assertTrue(bb.validate_battle(bb.load_json(out1))["valid"])
            out2 = td_path / "edited.json"
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(bb.main(["edit", str(out1), str(EXAMPLE_PATCH), "--output", str(out2)]), 0)
            self.assertTrue(bb.validate_battle(bb.load_json(out2))["valid"])
            self.assertNotEqual(out1.read_bytes(), out2.read_bytes())


class BuildAndPatchTest(unittest.TestCase):
    def test_build_from_spec_fresh_and_over_template(self) -> None:
        doc = bb.build_from_spec({
            "name": "生成测试",
            "mysticCodeId": None,
            "front": [member(920001), {}, None],
            "backup": [None, member(920002), None],
            "actions": [{"type": "attack", "attacks": []}],
        })
        self.assertEqual(doc["team"]["mysticCode"], None)
        self.assertEqual(doc["team"]["onFieldSvts"][1], {})
        report = bb.validate_battle(doc, fixed_only=True)
        self.assertTrue(report["valid"], report["issues"])

        template = {"team": {"name": "旧", "onFieldSvts": [None, None, None],
                             "backupSvts": [None, None, None], "mysticCode": None},
                    "actions": [], "maaAdvancedStrategy": {"maxTurns": 40}, "_source": "bbc"}
        built = bb.build_from_spec({"name": "叠加", "mysticCodeId": 20, "mysticCodeLevel": 9},
                                   template)
        self.assertEqual(built["team"]["name"], "叠加")
        self.assertEqual(built["team"]["mysticCode"], {"mysticCodeId": 20, "level": 9})
        self.assertEqual(built["maaAdvancedStrategy"], {"maxTurns": 40})
        self.assertEqual(built["_source"], "bbc")
        self.assertEqual(template["team"]["name"], "旧")
        with self.assertRaises(ValueError):
            bb.build_from_spec({"unknown": 1})
        with self.assertRaises(ValueError):
            bb.build_from_spec({"front": [None, None]})
        with self.assertRaises(ValueError):
            bb.build_from_spec({"mysticCodeLevel": 10})

    def test_patch_operations(self) -> None:
        patch = {"ops": [
            {"op": "set_name", "value": "改名"},
            {"op": "set_mystic_code", "id": None},
            {"op": "set_slot", "slot": 1, "member": member(930001)},
            {"op": "set_slot", "slot": 6, "member": {}},
            {"op": "set_actions", "actions": [
                {"type": "skill", "svt": 0, "skill": 0},
                {"type": "attack", "attacks": [{"isAuto": True}]},
                {"type": "attack", "attacks": []},
            ]},
            {"op": "insert_actions", "index": 0, "actions": [{"type": "attack", "attacks": []}]},
            {"op": "move_action", "from": 0, "to": 3},
            {"op": "replace_action", "index": 2, "action": {"type": "attack", "attacks": [
                {"isTD": True, "anyServant": True}]}},
            {"op": "remove_actions", "index": 0, "count": 1},
            {"op": "set_delegate", "delegate": {"replaceMemberIndexes": []}},
            {"op": "set_top", "key": "maaBondRotation", "value": {"enabled": False}},
            {"op": "delete_top", "key": "maaBondRotation"},
        ]}
        doc = bb.apply_patch(base_doc(), patch)
        self.assertEqual(doc["team"]["name"], "改名")
        self.assertIsNone(doc["team"]["mysticCode"])
        self.assertEqual(doc["team"]["onFieldSvts"][0]["svtId"], 930001)
        self.assertEqual(doc["team"]["backupSvts"][2], {})
        self.assertEqual(len(doc["actions"]), 3)
        self.assertEqual(doc["actions"][1], {"type": "attack", "attacks": [
            {"isTD": True, "anyServant": True}]})
        self.assertEqual(doc["delegate"], {"replaceMemberIndexes": []})
        self.assertNotIn("maaBondRotation", doc)
        self.assertTrue(bb.validate_battle(doc, fixed_only=True)["valid"])

        for bad in (
            {"ops": [{"op": "nope"}]},
            {"ops": [{"op": "set_slot", "slot": 7, "member": None}]},
            {"ops": [{"op": "move_action", "from": 5, "to": 0}]},
            {"ops": [{"op": "set_name", "value": 1}]},
            {"ops": [{"op": "set_top", "key": "team", "value": {}}]},
            {"ops": [{"op": "set_name", "value": "x", "extra": 1}]},
            {"ops": "no"},
            {"ops": [], "extra": 1},
        ):
            with self.assertRaises(ValueError):
                bb.apply_patch(base_doc(), bad)


class ValidationRulesTest(unittest.TestCase):
    def assert_error(self, doc: dict, code: str, fixed_only: bool = False) -> None:
        report = bb.validate_battle(doc, fixed_only=fixed_only)
        self.assertFalse(report["valid"], report["issues"])
        self.assertIn(code, codes(report), report["issues"])

    def test_fixed_only_allows_free_slots_and_actions_on_them(self) -> None:
        doc = base_doc()
        doc["team"]["onFieldSvts"] = [member(940001), {}, {"supportType": "friend"}]
        doc["team"]["backupSvts"] = [None, None, None]
        doc["team"]["mysticCode"] = {"mysticCodeId": 210}
        doc["actions"] = [
            {"type": "skill", "svt": 1, "skill": 2, "options": {"playerTarget": 2}},
            {"type": "skill", "svt": None, "skill": 2},
            {"type": "attack", "attacks": [
                {"isTD": True, "svt": 1, "card": -1},
                {"isTD": False, "svt": 2, "card": 0, "cardType": 3},
            ]},
        ]
        # No delegate -> swap missing even in fixed-only mode.
        self.assert_error(doc, "missing_swap", fixed_only=True)
        doc["delegate"] = {"replaceMemberIndexes": [[0, 0]]}
        strict = bb.validate_battle(doc)
        self.assertFalse(strict["valid"])
        self.assertTrue({"empty_actor", "unspecified_support_actor", "empty_swap"} & codes(strict))
        relaxed = bb.validate_battle(doc, fixed_only=True)
        self.assertTrue(relaxed["valid"], relaxed["issues"])
        self.assertEqual(relaxed["issues"], [])

    def test_card_rules(self) -> None:
        doc = base_doc()
        doc["actions"] = [{"type": "attack", "attacks": [
            {"isTD": True, "svt": 0, "card": 2}]}]
        self.assert_error(doc, "invalid_np_card")

        doc["actions"] = [{"type": "attack", "attacks": [
            {"isTD": True, "svt": 0, "card": -1},
            {"isTD": True, "svt": 0, "card": -1}]}]
        self.assert_error(doc, "duplicate_np")

        doc["actions"] = [{"type": "attack", "attacks": [
            {"isTD": False, "svt": 0, "card": 1, "cardType": 2},
            {"isTD": False, "svt": 0, "card": 1, "cardType": 3}]}]
        self.assert_error(doc, "duplicate_deck_card")

        doc["actions"] = [{"type": "attack", "attacks": [
            {"isTD": False, "svt": 0, "card": 0, "cardType": 0}]}]
        self.assert_error(doc, "unsupported_card_color")

        doc["actions"] = [{"type": "attack", "attacks": [
            {"isAuto": True} for _ in range(4)]}]
        self.assert_error(doc, "too_many_cards")

        doc["actions"] = [{"type": "attack", "attacks": [
            {"isAuto": True, "svt": 0}]}]
        self.assert_error(doc, "conflicting_auto_card")

        doc["actions"] = [{"type": "attack", "attacks": [
            {"isTD": True, "anyServant": True, "cardType": 2}]}]
        self.assert_error(doc, "conflicting_any_servant_card")

        doc["actions"] = [{"type": "attack", "attacks": [
            {"isTD": True, "svt": True, "card": -1}]}]
        self.assert_error(doc, "invalid_front_slot")

        doc["actions"] = [{"type": "attack", "attacks": [
            {"isTD": False, "svt": 0, "card": 5, "cardType": 1}]}]
        self.assert_error(doc, "invalid_deck_index")

    def test_target_and_action_rules(self) -> None:
        doc = base_doc()
        doc["actions"] = [{"type": "skill", "svt": 0, "skill": 0,
                           "options": {"playerTarget": 3}}]
        self.assert_error(doc, "invalid_integer")

        doc["actions"] = [{"type": "skill", "svt": 0, "skill": 0,
                           "options": {"enemyTarget": 9}}]
        self.assert_error(doc, "invalid_integer")

        doc["actions"] = [{"type": "skill", "svt": 0, "skill": 3}]
        self.assert_error(doc, "invalid_skill")

        doc["actions"] = [{"type": "skill", "svt": 0, "skill": 0,
                           "options": {"playerTarget": 2}}]
        doc["team"]["onFieldSvts"][2] = None
        self.assert_error(doc, "empty_target")

        doc = base_doc()
        doc["actions"] = [{"type": "dance"}]
        self.assert_error(doc, "unsupported_action")

        doc = base_doc()
        doc["team"]["mysticCode"] = None
        doc["actions"] = [{"type": "skill", "svt": None, "skill": 0}]
        self.assert_error(doc, "missing_mystic_code")

    def test_member_rules(self) -> None:
        doc = base_doc()
        doc["team"]["backupSvts"][1] = member(910001)
        self.assert_error(doc, "duplicate_servant")

        doc = base_doc()
        doc["team"]["backupSvts"][1] = member(910009, "friend")
        self.assert_error(doc, "multiple_supports")

        doc = base_doc()
        doc["team"]["onFieldSvts"] = [None, None, None]
        self.assert_error(doc, "empty_frontline")

        doc = base_doc()
        doc["team"]["onFieldSvts"][0]["skillLvs"] = [10, 10, 11]
        self.assert_error(doc, "invalid_level")
        doc["team"]["onFieldSvts"][0]["skillLvs"] = [10, 10]
        self.assertIn("legacy_array_length", codes(bb.validate_battle(doc), "warning"))

        doc = base_doc()
        doc["team"]["onFieldSvts"][0]["appendLvs"] = [0, 0, 0, 0, 11]
        self.assert_error(doc, "invalid_level")

        doc = base_doc()
        doc["team"]["onFieldSvts"][0]["starMapLevel"] = 2
        self.assert_error(doc, "star_map_support_only")

        doc = base_doc()
        doc["team"]["onFieldSvts"][0] = member(910001, "friend", grandStarMapLevel=2)
        self.assert_error(doc, "inactive_grand_filter_only")

        doc = base_doc()
        doc["team"]["onFieldSvts"][0]["supportType"] = "alien"
        self.assert_error(doc, "invalid_support")

        doc = base_doc()
        doc["team"]["onFieldSvts"][1]["lv"] = 121
        self.assert_error(doc, "invalid_integer")

        doc = base_doc()
        doc["team"]["onFieldSvts"][0]["equip1"] = {"id": 1, "lv": True}
        self.assert_error(doc, "invalid_integer")

        doc = base_doc()
        doc["team"]["svts"] = [1]
        self.assert_error(doc, "unsupported_formation")

    def test_swap_rules_and_actor_binding(self) -> None:
        doc = base_doc()
        doc["actions"] = [
            {"type": "skill", "svt": None, "skill": 2},
            {"type": "attack", "attacks": [{"isTD": True, "svt": 0, "card": -1}]},
        ]
        self.assert_error(doc, "missing_swap")
        doc["delegate"] = {"replaceMemberIndexes": [[0, 0]]}
        self.assertTrue(bb.validate_battle(doc)["valid"])

        doc["delegate"] = {"replaceMemberIndexes": [[0, 0], [1, 1]]}
        self.assert_error(doc, "unused_swap")
        doc["delegate"] = {"replaceMemberIndexes": [[0, 5]]}
        self.assert_error(doc, "empty_swap")
        doc["delegate"] = {"replaceMemberIndexes": [[0, 6]]}
        self.assert_error(doc, "invalid_swap")

        doc = base_doc()
        doc["actions"] = [
            {"type": "skill", "svt": None, "skill": 2},
            {"type": "skill", "svt": 0, "skill": 0,
             "actor": {"initialSlot": 0, "svtId": 910001}},
        ]
        doc["delegate"] = {"replaceMemberIndexes": [[0, 0]]}
        self.assert_error(doc, "actor_position_mismatch")
        doc["actions"][1]["actor"] = {"initialSlot": 3, "svtId": 910004}
        self.assertTrue(bb.validate_battle(doc)["valid"])
        doc["actions"][1]["actor"] = {"initialSlot": 3, "svtId": 910099}
        self.assert_error(doc, "actor_identity_mismatch")

        doc = base_doc()
        doc["actions"] = [{"type": "skill", "svt": 0, "skill": 0,
                           "actor": {"initialSlot": 0, "svtId": 910001}}]
        self.assertTrue(bb.validate_battle(doc)["valid"])

    def test_retire_flow(self) -> None:
        doc = base_doc()
        doc["actions"] = [
            {"type": "retire", "svt": 0, "actor": {"initialSlot": 0, "svtId": 910001}},
            {"type": "skill", "svt": 0, "skill": 1},
            {"type": "attack", "attacks": [{"isTD": True, "svt": 0, "card": -1}]},
        ]
        report = bb.validate_battle(doc)
        self.assertTrue(report["valid"], report["issues"])
        self.assertEqual(report["summary"]["retirements"], 1)

        doc["actions"].insert(2, {"type": "skill", "svt": 0, "skill": 0,
                                  "actor": {"initialSlot": 0, "svtId": 910001}})
        self.assert_error(doc, "retired_actor")

        doc = base_doc()
        doc["team"]["backupSvts"] = [None, None, None]
        doc["actions"] = [{"type": "retire", "svt": 0,
                           "actor": {"initialSlot": 0, "svtId": 910001}}]
        self.assert_error(doc, "no_retirement_replacement")

        doc = base_doc()
        doc["team"]["backupSvts"][0] = member(910001)
        doc["actions"] = [{"type": "retire", "svt": 0,
                           "actor": {"initialSlot": 0, "svtId": 910001}}]
        self.assert_error(doc, "ambiguous_retirement_replacement")

        doc = base_doc()
        doc["actions"] = [{"type": "retire", "svt": 0}]
        self.assert_error(doc, "invalid_actor_binding")

    def test_extra_turns(self) -> None:
        doc = base_doc()
        child = {"actions": [
            {"type": "skill", "svt": 0, "skill": 0},
            {"type": "attack", "attacks": [{"isAuto": True}]},
        ]}
        doc["actions"] = [{"type": "attack", "attacks": [{"isTD": True, "svt": 0, "card": -1}],
                           "maaExtraTurns": [child]}]
        report = bb.validate_battle(doc)
        self.assertTrue(report["valid"], report["issues"])
        self.assertEqual(report["summary"]["extraTurns"], 1)
        self.assertEqual(report["summary"]["turns"], 1)

        doc["actions"][0]["maaExtraTurns"] = [{"actions": [{"type": "skill", "svt": 0, "skill": 0}]}]
        self.assert_error(doc, "invalid_extra_turn")
        doc["actions"][0]["maaExtraTurns"] = [{"actions": [child["actions"][1]],
                                               "maaExtraTurns": []}]
        self.assert_error(doc, "nested_extra_turns")
        doc = base_doc()
        doc["actions"] = [{"type": "skill", "svt": 0, "skill": 0,
                           "maaExtraTurns": [child]}]
        self.assert_error(doc, "invalid_extra_turns")

    def test_bbc_fields_warn_but_validate(self) -> None:
        doc = base_doc()
        doc["_source"] = "bbc"
        doc["_bbcWaveTurns"] = [1]
        doc["delegate"] = {"replaceMemberIndexes": [[0, 0]]}
        doc["actions"] = [
            {"type": "skill", "svt": None, "skill": 2},
            {"type": "attack", "attacks": [{"isTD": True, "svt": 0, "card": -1}]},
        ]
        report = bb.validate_battle(doc)
        self.assertTrue(report["valid"], report["issues"])
        self.assertEqual(report["issues"], [])

        doc["_bbcWaveTurns"] = [1, 1]
        doc.pop("delegate")
        doc["actions"] = [
            {"type": "attack", "attacks": [{"isTD": True, "svt": 0, "card": -1}]},
            {"type": "attack", "attacks": [{"isAuto": True}]},
        ]
        self.assertIn("early_turn_no_np", codes(bb.validate_battle(doc), "warning"))
        self.assertTrue(bb.validate_battle(doc)["valid"])

    def test_summary_counts_and_warnings(self) -> None:
        doc = base_doc()
        doc["actions"] = [{"type": "skill", "svt": 0, "skill": 0}]
        report = bb.validate_battle(doc)
        self.assertTrue(report["valid"])
        self.assertEqual(report["summary"]["turns"], 1)
        self.assertIn("trailing_skills", codes(report, "warning"))
        overview = bb.summarize_battle(doc)
        self.assertEqual(overview["actionCount"], 1)
        self.assertEqual(len(overview["slots"]), 6)
        self.assertEqual(overview["slots"][0]["svtId"], 910001)


if __name__ == "__main__":
    unittest.main()
