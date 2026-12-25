"""合成数据 unittest：验证 fgobondapp 只读适配器的转换与拒绝规则。"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ADAPTER_PATH = ROOT / "integrations" / "fgobondapp" / "adapter.py"
SCHEMA_IN = "maafgo-agent/fgobondapp-owned/v1"


def _load_adapter():
    spec = importlib.util.spec_from_file_location("fgobondapp_adapter_under_test", ADAPTER_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


adapter = _load_adapter()


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _build_db(db_path: Path) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE pillar_servants(
            id INT, collection_no INT, name TEXT, original_name TEXT, class TEXT,
            cost INT, rarity INT, atk_max INT, hp_max INT, type TEXT
        );
        CREATE TABLE pillar_stage_traits(
            servant_id INTEGER NOT NULL, stage TEXT NOT NULL, trait TEXT NOT NULL,
            trait_id INTEGER, PRIMARY KEY (servant_id, stage, trait)
        );
        CREATE TABLE pillar_costume_traits(
            servant_id INTEGER NOT NULL, costume_id INTEGER NOT NULL, trait TEXT NOT NULL,
            trait_id INTEGER, PRIMARY KEY (servant_id, costume_id, trait)
        );
        CREATE TABLE pillar_crafts(
            id INT, collection_no INT, name TEXT, original_name TEXT, cost INT, rarity INT,
            bonus_type TEXT, bonus_value REAL, support_bonus REAL, trigger_traits_json TEXT,
            detail TEXT, is_bond_ce INT, is_event_limited INT
        );
        """
    )
    servants = [
        (9100100, 1, "测试从者甲", "テスト甲", "saber", 16, 5, 1, 1, "normal"),
        (9100200, 2, "测试从者乙", "テスト乙", "caster", 12, 5, 1, 1, "normal"),
        (9100300, 3, "测试从者丙", "テスト丙", "shielder", 0, 4, 1, 1, "heroine"),
    ]
    conn.executemany(
        "INSERT INTO pillar_servants VALUES (?,?,?,?,?,?,?,?,?,?)", servants
    )
    stage_rows = [
        (9100100, "initial", "traitA", 1),
        (9100100, "first", "traitA", 1),
        (9100100, "first", "traitB", 2),
        (9100100, "fourth", "traitA", 1),
        (9100100, "fourth", "traitC", 3),
        (9100100, "fourth", "unknown", 0),
        (9100200, "fourth", "traitD", 4),
        (9100300, "fourth", "traitA", 1),
    ]
    conn.executemany(
        "INSERT INTO pillar_stage_traits VALUES (?,?,?,?)", stage_rows
    )
    conn.executemany(
        "INSERT INTO pillar_costume_traits VALUES (?,?,?,?)",
        [
            (9100100, 9100130, "traitOnlyCostume", 9),
            (9100100, 9100130, "traitA", 1),
        ],
    )
    crafts = [
        (9800010, 1, "特性礼装甲", "甲", 12, 5, "trait", 0.2, 0.0, '[["traitA","traitB"]]', "", 1, 0),
        (9800020, 2, "特性礼装乙", "乙", 12, 5, "trait", 0.1, 0.0, '[["traitC"],["traitA","svt:9100100"]]', "", 1, 0),
        (9800030, 3, "特性礼装丙", "丙", 9, 4, "trait", 0.025, 0.0, '[["traitA"]]', "", 1, 0),
        (9800040, 4, "通用礼装甲", "甲", 12, 5, "universal", 0.1, 0.0, "[]", "", 1, 0),
        (9800050, 5, "通用礼装乙", "乙", 12, 5, "universal", 0.025, 0.0, "[]", "", 1, 0),
        (9800060, 6, "通用午茶", "午茶", 12, 5, "universal", 0.05, 0.15, "[]", "", 1, 0),
        (9800070, 7, "活动限定礼物", "限", 12, 5, "universal", 2.0, 0.0, "[]", "", 1, 1),
        (9800080, 8, "非牵绊礼装", "非", 12, 5, None, None, None, "[]", "", 0, 0),
        (9800090, 9, "不匹配特性礼装", "失", 12, 5, "trait", 0.2, 0.0, '[["traitZ"]]', "", 1, 0),
        (9800100, 10, "通用却带条件", "误", 12, 5, "universal", 0.1, 0.0, '[["traitA"]]', "", 1, 0),
        (9800110, 11, "未知类型礼装", "异", 12, 5, "other", 0.1, 0.0, "[]", "", 1, 0),
        (9800120, 12, "零加成礼装", "零", 12, 5, "universal", 0.0, 0.0, "[]", "", 1, 0),
        (9800130, 13, "坏JSON礼装", "坏", 12, 5, "trait", 0.2, 0.0, "not-json", "", 1, 0),
        (9800140, 14, "未知特性礼装", "未", 12, 5, "trait", 0.2, 0.0, '[["unknown"]]', "", 1, 0),
        (9800150, 15, "特性礼装丁", "丁", 12, 5, "trait", 0.03, 0.0, '[["traitD"]]', "", 1, 0),
        (9800160, 16, "仅助战礼装", "助", 12, 5, "support_only", 0.1, 0.0, "[]", "", 1, 0),
    ]
    conn.executemany(
        "INSERT INTO pillar_crafts VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", crafts
    )
    conn.commit()
    conn.close()


def _owned(servants=None, ces=None, **extra):
    data = {
        "schema": SCHEMA_IN,
        "servants": [] if servants is None else servants,
        "ces": [] if ces is None else ces,
    }
    data.update(extra)
    return data


SERVANT_A = {"id": 9100100, "form": "first", "room": 12345, "grand": True}
SERVANT_B = {"id": "9100200", "form": "fourth", "room": 0}


class AdapterSyntheticTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.repo = self.tmp / "repo"
        (self.repo / "data").mkdir(parents=True)
        self.db_path = self.repo / "data" / "pillar_frozen.db"
        _build_db(self.db_path)

    def tearDown(self):
        self._tmp.cleanup()

    def convert(self, owned):
        return adapter.convert(self.repo, owned)

    def assertRejected(self, owned, needle):
        with self.assertRaises(adapter.AdapterError) as ctx:
            self.convert(owned)
        self.assertIn(needle, str(ctx.exception))

    def test_cli_success_schema_and_readonly(self):
        owned_path = self.tmp / "owned.json"
        owned_path.write_text(
            json.dumps(
                _owned(
                    servants=[SERVANT_B, SERVANT_A],
                    ces=[
                        {"id": 9800010},
                        {"id": 9800020},
                        {"id": 9800030},
                        {"id": 9800040},
                        {"id": 9800050},
                        {"id": 9800060},
                        {"id": 9800150},
                    ],
                    note="合成测试",
                ),
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        out_path = self.tmp / "out" / "result.json"
        before = _sha256(self.db_path)
        proc = subprocess.run(
            [
                sys.executable,
                "-B",
                str(ADAPTER_PATH),
                "--repo",
                str(self.repo),
                "--owned",
                str(owned_path),
                "--out",
                str(out_path),
            ],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = json.loads(out_path.read_text(encoding="utf-8"))
        self.assertEqual(
            result,
            {
                "servants": [
                    {
                        "id": "9100100",
                        "name": "测试从者甲",
                        "cost": 16,
                        "traits": ["svt:9100100", "traitA", "traitB"],
                        "room": 12345,
                        "grand": True,
                        "form": "first",
                    },
                    {
                        "id": "9100200",
                        "name": "测试从者乙",
                        "cost": 12,
                        "traits": ["svt:9100200", "traitD"],
                        "room": 0,
                        "grand": False,
                        "form": "fourth",
                    },
                ],
                "ces": [
                    {
                        "id": "9800010",
                        "name": "特性礼装甲",
                        "cost": 12,
                        "pct": 20,
                        "when": [["traitA", "traitB"]],
                    },
                    {
                        "id": "9800020",
                        "name": "特性礼装乙",
                        "cost": 12,
                        "pct": 10,
                        "when": [["traitC"], ["traitA", "svt:9100100"]],
                    },
                    {
                        "id": "9800030",
                        "name": "特性礼装丙",
                        "cost": 9,
                        "pct": 2.5,
                        "when": [["traitA"]],
                    },
                    {
                        "id": "9800040",
                        "name": "通用礼装甲",
                        "cost": 12,
                        "pct": 10,
                        "when": [],
                    },
                    {
                        "id": "9800050",
                        "name": "通用礼装乙",
                        "cost": 12,
                        "pct": 2.5,
                        "when": [],
                    },
                    {
                        "id": "9800060",
                        "name": "通用午茶",
                        "cost": 12,
                        "pct": 5,
                        "when": [],
                    },
                    {
                        "id": "9800150",
                        "name": "特性礼装丁",
                        "cost": 12,
                        "pct": 3,
                        "when": [["traitD"]],
                    },
                ],
            },
        )
        self.assertEqual(set(result), {"servants", "ces"})
        self.assertEqual(
            set(result["servants"][0]),
            {"id", "name", "cost", "traits", "room", "grand", "form"},
        )
        self.assertEqual(set(result["ces"][0]), {"id", "name", "cost", "pct", "when"})
        self.assertNotIn(b"\r\n", out_path.read_bytes())
        # 上游只读：库字节不变，且未产生 WAL/SHM/journal 等旁路文件
        self.assertEqual(_sha256(self.db_path), before)
        for suffix in ("-wal", "-shm", "-journal"):
            self.assertFalse(Path(str(self.db_path) + suffix).exists())

    def test_out_must_not_exist(self):
        owned_path = self.tmp / "owned.json"
        owned_path.write_text(json.dumps(_owned()), encoding="utf-8")
        out_path = self.tmp / "exists.json"
        out_path.write_text("KEEP", encoding="utf-8")
        proc = subprocess.run(
            [
                sys.executable,
                "-B",
                str(ADAPTER_PATH),
                "--repo",
                str(self.repo),
                "--owned",
                str(owned_path),
                "--out",
                str(out_path),
            ],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(out_path.read_text(encoding="utf-8"), "KEEP")
        self.assertIn("拒绝覆盖", proc.stderr)

    def test_empty_lists_allowed(self):
        self.assertEqual(self.convert(_owned()), {"servants": [], "ces": []})

    def test_costume_form_traits(self):
        result = self.convert(
            _owned(
                servants=[
                    {"id": 9100100, "form": "costume_9100130", "room": 7, "grand": False}
                ],
                ces=[{"id": 9800030}],
            )
        )
        self.assertEqual(
            result["servants"][0]["traits"],
            ["svt:9100100", "traitA", "traitOnlyCostume"],
        )
        self.assertEqual(result["servants"][0]["form"], "costume_9100130")
        self.assertEqual(result["ces"][0]["pct"], 2.5)

    def test_room_rules(self):
        for bad in (None, -1, 1.5, "100", True, [1]):
            with self.subTest(room=bad):
                self.assertRejected(
                    _owned([{"id": 9100100, "form": "first", "room": bad}]), "room"
                )
        self.assertRejected(_owned([{"id": 9100100, "form": "first"}]), "room")
        result = self.convert(
            _owned([{"id": 9100100, "form": "first", "room": 12.0}])
        )
        self.assertEqual(result["servants"][0]["room"], 12)

    def test_grand_must_be_bool(self):
        self.assertRejected(
            _owned([{"id": 9100100, "form": "first", "room": 1, "grand": "yes"}]),
            "grand",
        )

    def test_duplicate_ids_rejected(self):
        self.assertRejected(_owned([SERVANT_A, dict(SERVANT_A)]), "重复")
        self.assertRejected(
            _owned(ces=[{"id": 9800040}, {"id": 9800040}]), "重复"
        )

    def test_servant_lookup_and_form_validation(self):
        self.assertRejected(
            _owned([{"id": 1234567, "form": "first", "room": 1}]), "不在终章柱子战"
        )
        self.assertRejected(
            _owned([{"id": 9100100, "room": 1}]), "form"
        )
        self.assertRejected(
            _owned([{"id": 9100100, "form": "awakened", "room": 1}]), "form"
        )
        self.assertRejected(
            _owned([{"id": 9100200, "form": "second", "room": 1}]), "没有形态"
        )
        self.assertRejected(
            _owned([{"id": 9100100, "form": "costume_999", "room": 1}]), "没有灵衣形态"
        )
        self.assertRejected(_owned([{"id": True, "form": "first", "room": 1}]), "id")

    def test_unknown_fields_rejected(self):
        self.assertRejected(
            _owned([{"id": 9100100, "form": "first", "room": 1, "extra": 1}]), "未知字段"
        )
        self.assertRejected(_owned(ces=[{"id": 9800040, "pct": 99}]), "未知字段")
        self.assertRejected(_owned(unknown=1), "未知字段")

    def test_schema_and_shape_validation(self):
        self.assertRejected(dict(_owned(), schema="other/v9"), "schema")
        self.assertRejected({"servants": []}, "ces")
        self.assertRejected({"servants": {}, "ces": []}, "数组")

    def test_invalid_crafts_rejected(self):
        cases = [
            ({"id": 5555555}, "不在终章柱子战"),
            ({"id": 9800070}, "活动限定"),
            ({"id": 9800080}, "不是牵绊礼装"),
            ({"id": 9800090}, "不匹配"),
            ({"id": 9800100}, "规则不匹配"),
            ({"id": 9800110}, "不支持的加成类型"),
            ({"id": 9800120}, "bonus_value"),
            ({"id": 9800130}, "合法 JSON"),
            ({"id": 9800140}, "触发特性名无效"),
            ({"id": 9800160}, "不支持的加成类型"),
        ]
        for ce, needle in cases:
            with self.subTest(ce=ce["id"]):
                self.assertRejected(
                    _owned(servants=[SERVANT_A], ces=[ce]), needle
                )

    def test_missing_db_or_tables(self):
        empty_repo = self.tmp / "empty"
        empty_repo.mkdir()
        with self.assertRaises(adapter.AdapterError) as ctx:
            adapter.convert(empty_repo, _owned())
        self.assertIn("找不到快照库", str(ctx.exception))

        bad_repo = self.tmp / "badrepo"
        (bad_repo / "data").mkdir(parents=True)
        conn = sqlite3.connect(str(bad_repo / "data" / "pillar_frozen.db"))
        conn.execute("CREATE TABLE pillar_servants(id INT, name TEXT, cost INT)")
        conn.commit()
        conn.close()
        with self.assertRaises(adapter.AdapterError) as ctx:
            adapter.convert(bad_repo, _owned())
        self.assertIn("缺少表", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
