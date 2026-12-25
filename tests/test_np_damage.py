#!/usr/bin/env python3
"""Self-tests for scripts/np_damage.py (Python 3.10 stdlib only).

Expected damage values include the FGO base attackRate of 0.23
(Atlas Academy damage docs).
"""

from __future__ import annotations

import copy
import json
import math
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
SCRIPT = SCRIPTS / "np_damage.py"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import np_damage as m  # noqa: E402


VALID_CASE = {
    "name": "base",
    "hp": 100000,
    "atk": 14000,
    "np_pct": 1000,
    "color": "B",
    "class_atk": 1.05,
    "advantage": 2,
    "attribute": 1,
    "card_pct": 0,
    "card_resist_pct": 0,
    "attack_pct": 0,
    "defense_pct": 0,
    "power_pct": 0,
    "np_up_pct": 0,
    "special_def_pct": 0,
    "special_atk_pct": 0,
    "np_trait_pct": 100,
    "flat": 0,
}


def make_case(**overrides):
    case = copy.deepcopy(VALID_CASE)
    case.update(overrides)
    return case


def analyze_one(**overrides):
    case = m.validate_case(make_case(**overrides), 0)
    return m.analyze_case(case)


def damages(**overrides):
    case = m.validate_case(make_case(**overrides), 0)
    return [m.np_damage(case, r) for r in range(m.ROLL_MIN, m.ROLL_MAX + 1)]


class TestValidation(unittest.TestCase):
    def test_accepts_documented_example(self):
        out = m.evaluate({"cases": [make_case(hp=123, name="example")]})
        self.assertEqual(out["cases"][0]["name"], "example")
        self.assertEqual(out["cases"][0]["hp"], 123)

    def test_missing_each_required_field(self):
        for field in m.REQUIRED_FIELDS:
            with self.subTest(field=field):
                case = make_case()
                del case[field]
                with self.assertRaises(m.InputError):
                    m.evaluate({"cases": [case]})

    def test_unknown_fields(self):
        with self.assertRaises(m.InputError):
            m.evaluate({"cases": [make_case(extra=1)]})
        with self.assertRaises(m.InputError):
            m.evaluate({"cases": [make_case()], "extra": 1})
        with self.assertRaises(m.InputError):
            m.evaluate({"cases": [make_case()], "roll": 1000})

    def test_bad_types(self):
        bad = [
            ("name", 123), ("name", ""), ("name", "   "), ("name", None),
            ("hp", "123"), ("hp", 123.0), ("hp", True), ("hp", None),
            ("atk", "14000"), ("atk", 14000.5), ("atk", False),
            ("np_pct", "1000"), ("np_pct", True), ("np_pct", None),
            ("color", "X"), ("color", "b"), ("color", "Buster"), ("color", 1),
            ("class_atk", "1.05"), ("class_atk", True),
            ("advantage", None), ("attribute", []),
            ("card_pct", "0"), ("attack_pct", False), ("defense_pct", {}),
            ("flat", "0"), ("flat", True),
        ]
        for field, value in bad:
            with self.subTest(field=field, value=value):
                with self.assertRaises(m.InputError):
                    m.evaluate({"cases": [make_case(**{field: value})]})

    def test_non_finite_values(self):
        for field in ("np_pct", "class_atk", "advantage", "attribute",
                      "attack_pct", "power_pct", "flat", "np_trait_pct"):
            for value in (float("nan"), float("inf"), float("-inf")):
                with self.subTest(field=field, value=value):
                    with self.assertRaises(m.InputError):
                        m.evaluate({"cases": [make_case(**{field: value})]})

    def test_non_finite_and_duplicate_json_text(self):
        text = json.dumps({"cases": [make_case()]})
        for token in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(token=token):
                bad_text = text.replace('"card_pct": 0', f'"card_pct": {token}')
                with self.assertRaises(m.InputError):
                    m.evaluate(m.parse_input_text(bad_text))
        with self.assertRaises(m.InputError):
            m.evaluate(m.parse_input_text(
                '{"cases": [], "cases": []}'
            ))
        dup = text.replace('"name": "base"', '"name": "base", "name": "x"')
        with self.assertRaises(m.InputError):
            m.evaluate(m.parse_input_text(dup))
        overflow = text.replace('"atk": 14000', '"atk": 14000')
        overflow = overflow.replace('"attribute": 1', '"attribute": 1e400')
        with self.assertRaises(m.InputError):
            m.evaluate(m.parse_input_text(overflow))

    def test_out_of_range_values(self):
        bad = [
            ("hp", 0), ("hp", -5), ("hp", 10 ** 12), ("hp", 10 ** 400),
            ("atk", 0), ("atk", -1), ("atk", 1_000_001), ("atk", 10 ** 400),
            ("np_pct", 0), ("np_pct", -100), ("np_pct", 100_001),
            ("np_pct", 10 ** 50),
            ("card_pct", 10_001), ("card_pct", -10_001),
            ("card_resist_pct", 99_999),
            ("attack_pct", 10_001), ("defense_pct", -10_001),
            ("power_pct", 10**9), ("np_up_pct", -10**9),
            ("special_def_pct", 10**9), ("special_atk_pct", -10**9),
            ("np_trait_pct", 0), ("np_trait_pct", -100),
            ("np_trait_pct", 100_001),
            ("flat", 10_000_001), ("flat", -10_000_001),
            ("class_atk", 0), ("class_atk", -1), ("class_atk", 10.01),
            ("advantage", 0), ("advantage", -0.5), ("advantage", 10.01),
            ("attribute", 0), ("attribute", 10.01),
        ]
        for field, value in bad:
            with self.subTest(field=field, value=value):
                with self.assertRaises(m.InputError):
                    m.evaluate({"cases": [make_case(**{field: value})]})

    def test_accepts_valid_boundaries_and_fractional_percent(self):
        ok = make_case(hp=1, atk=1, np_pct=1, class_atk=0.01, advantage=0.01,
                       attribute=10, card_pct=-10000, card_resist_pct=10000,
                       attack_pct=-10000, defense_pct=10000,
                       power_pct=-10000, np_up_pct=10000,
                       special_def_pct=10000, special_atk_pct=-10000,
                       np_trait_pct=1, flat=-10_000_000)
        out = m.evaluate({"cases": [ok]})
        self.assertEqual(out["cases"][0]["hp"], 1)
        frac = m.evaluate({"cases": [make_case(attack_pct=12.5, np_pct=12.5)]})
        self.assertEqual(len(frac["cases"]), 1)

    def test_root_and_container_errors(self):
        bad_roots = [
            [], "x", None, 1,
            {}, {"cases": {}}, {"cases": "x"}, {"cases": []},
            {"cases": [1]}, {"cases": [None]}, {"cases": [[]]},
            {"Cases": [make_case()]},
        ]
        for root in bad_roots:
            with self.subTest(root=root):
                with self.assertRaises(m.InputError):
                    m.evaluate(root)

    def test_malformed_json(self):
        for text in ("", "{", "{} {}", "not json", "[1,]"):
            with self.subTest(text=text):
                with self.assertRaises(m.InputError):
                    m.evaluate(m.parse_input_text(text))

    def test_roll_argument_validation(self):
        case = m.validate_case(make_case(), 0)
        for roll in (899, 1100, 1000.0, True, "1000"):
            with self.subTest(roll=roll):
                with self.assertRaises(m.InputError):
                    m.np_damage(case, roll)


class TestFormula(unittest.TestCase):
    def test_three_colors_exact(self):
        expected = {
            "B": (91286, 101429, 111471),
            "A": (60858, 67620, 74314),
            "Q": (48686, 54095, 59451),
        }
        for color, (lo, mid, hi) in expected.items():
            with self.subTest(color=color):
                out = analyze_one(color=color)
                self.assertEqual((out["min"], out["neutral"], out["max"]),
                                 (lo, mid, hi))

    def test_manual_benchmark_2300(self):
        # Hand calculation: atk 10000 * NP rate 100% (1.0) * Arts card 1.0
        # * class_atk 1.0 * advantage 1.0 * attribute 1.0 * random 1.0
        # * base attackRate 0.23 (Atlas Academy damage docs) = 2300.
        out = analyze_one(
            name="manual-2300",
            atk=10000,
            color="A",
            np_pct=100,
            class_atk=1.0,
            advantage=1,
            attribute=1,
        )
        self.assertEqual(out["neutral"], 2300)
        self.assertEqual((out["min"], out["neutral"], out["max"]),
                         (2070, 2300, 2527))

    def test_color_affects_only_card_correction(self):
        b = analyze_one(color="B")["neutral"]
        a = analyze_one(color="A")["neutral"]
        q = analyze_one(color="Q")["neutral"]
        self.assertGreater(b, a)
        self.assertGreater(a, q)
        # B/A should be 1.5x apart within one damage point of float32 rounding
        self.assertLessEqual(abs(b - a * 1.5), 2)
        # Q/A should be 0.8x apart
        self.assertLessEqual(abs(q - a * 0.8), 2)

    def test_card_buff_and_resist(self):
        self.assertEqual(
            analyze_one(card_pct=50)["neutral"], 152145
        )
        self.assertEqual(
            analyze_one(card_resist_pct=50)["neutral"], 50714
        )
        self.assertEqual(
            analyze_one(card_pct=50, card_resist_pct=50)["neutral"],
            analyze_one()["neutral"],
        )
        self.assertEqual(analyze_one(card_pct=-100)["neutral"], 0)

    def test_negative_defense_and_attack_buff(self):
        down = analyze_one(defense_pct=-50)
        self.assertEqual((down["min"], down["neutral"], down["max"]),
                         (136930, 152144, 167207))
        self.assertEqual(analyze_one(defense_pct=100)["neutral"], 0)
        self.assertEqual(analyze_one(defense_pct=250)["neutral"], 0)
        self.assertEqual(
            analyze_one(attack_pct=20)["neutral"], 121715
        )
        # +20% attack and -20% defense are both 1.2x in the same bracket
        self.assertEqual(
            analyze_one(attack_pct=20)["neutral"],
            analyze_one(defense_pct=-20)["neutral"],
        )

    def test_special_attack_buckets(self):
        # power_pct and np_up_pct are additive in one bracket
        combo = analyze_one(power_pct=20, np_up_pct=30)
        self.assertEqual(
            (combo["min"], combo["neutral"], combo["max"]),
            (136930, 152144, 167207),
        )
        # special_atk_pct is a separate multiplicative bracket
        satk = analyze_one(special_atk_pct=50)
        self.assertEqual(
            (satk["min"], satk["neutral"], satk["max"]),
            (136930, 152144, 167207),
        )
        # all three together: 1.5 * 1.5 = 2.25
        all3 = analyze_one(power_pct=20, np_up_pct=30, special_atk_pct=50)
        self.assertEqual(
            (all3["min"], all3["neutral"], all3["max"]),
            (205395, 228217, 250811),
        )
        # np_trait_pct multiplies directly
        trait = analyze_one(np_trait_pct=150)
        self.assertEqual(
            (trait["min"], trait["neutral"], trait["max"]),
            (136930, 152144, 167207),
        )

    def test_special_defense(self):
        out = analyze_one(special_def_pct=25)
        self.assertEqual((out["min"], out["neutral"], out["max"]),
                         (68465, 76072, 83603))
        zeroed = analyze_one(special_def_pct=100, flat=500)
        self.assertEqual(zeroed["min"], 500)
        self.assertEqual(zeroed["neutral"], 500)
        self.assertEqual(zeroed["max"], 500)
        # negative special_def_pct raises damage: 1 - (-0.5) = 1.5
        self.assertEqual(
            analyze_one(special_def_pct=-50)["neutral"],
            analyze_one(np_trait_pct=150)["neutral"],
        )

    def test_flat_damage(self):
        out = analyze_one(flat=500)
        self.assertEqual((out["min"], out["neutral"], out["max"]),
                         (91786, 101929, 111971))
        # flat is added after multipliers, so power_pct does not scale it
        boosted = analyze_one(power_pct=100, flat=500)
        self.assertEqual(boosted["neutral"], 203359)
        self.assertEqual(analyze_one(flat=-1_000_000)["neutral"], 0)
        self.assertEqual(analyze_one(flat=-1_000_000)["min"], 0)

    def test_different_np_levels(self):
        expected = {
            600: (54772, 60858, 66882),
            900: (82158, 91286, 100324),
            1000: (91286, 101429, 111471),
            1200: (109544, 121716, 133765),
            100: (9128, 10142, 11147),
        }
        for np_pct, triple in expected.items():
            with self.subTest(np_pct=np_pct):
                out = analyze_one(np_pct=np_pct)
                self.assertEqual((out["min"], out["neutral"], out["max"]),
                                 triple)
        self.assertLess(analyze_one(np_pct=600)["neutral"],
                        analyze_one(np_pct=900)["neutral"])
        self.assertLess(analyze_one(np_pct=900)["neutral"],
                        analyze_one(np_pct=1200)["neutral"])

    def test_class_advantage_and_attribute(self):
        self.assertEqual(analyze_one(attribute=1.1)["neutral"], 111572)
        self.assertEqual(analyze_one(advantage=1.5)["neutral"], 76072)
        self.assertEqual(analyze_one(advantage=0.5)["neutral"], 25357)
        self.assertEqual(
            analyze_one(attribute=1.1)["neutral"],
            analyze_one(advantage=2.2)["neutral"],
        )

    def test_float32_step_rounding_is_observable(self):
        # Naive float64 evaluation gives exactly 101430 here
        # (14000 * 10 * 1.5 * 1.05 * 2 * 0.23); per-step binary32 rounding
        # gives 101429.
        self.assertEqual(analyze_one()["neutral"], 101429)
        self.assertEqual(m.f32(1.05), 1.0499999523162842)

    def test_roll_domain_min_neutral_max_and_monotonic(self):
        ds = damages()
        self.assertEqual(len(ds), 200)
        self.assertEqual(ds[0], analyze_one()["min"])
        self.assertEqual(ds[100], analyze_one()["neutral"])  # roll 1000
        self.assertEqual(ds[-1], analyze_one()["max"])
        self.assertTrue(all(a <= b for a, b in zip(ds, ds[1:])))
        self.assertEqual(ds[-1] - ds[0] > 0, True)

    def test_total_hits_is_full(self):
        # Flipping hp or unrelated validation must not alter damage;
        # hits are fixed at 100%. Check a flat-added case is deterministic.
        a = analyze_one(flat=12345)
        b = analyze_one(flat=12345)
        self.assertEqual(a, b)


class TestAnalysis(unittest.TestCase):
    def test_kill_ticks_and_margin(self):
        base = analyze_one()
        ds = damages()
        hp = 100000
        expected_kills = sum(1 for d in ds if d >= hp)
        self.assertEqual(expected_kills, 114)
        out = analyze_one(hp=hp)
        self.assertEqual(out["kill_rolls"], 114)
        self.assertEqual(out["total_rolls"], 200)
        self.assertEqual(out["kill_fraction"], "114/200")
        self.assertFalse(out["guaranteed_kill"])
        self.assertEqual(out["min_margin"], base["min"] - hp)
        self.assertEqual(out["min_margin"], -8714)

    def test_guaranteed_kill_boundaries(self):
        ds = damages()
        lo, hi = ds[0], ds[-1]
        at_min = analyze_one(hp=lo)
        self.assertEqual(at_min["min_margin"], 0)
        self.assertEqual(at_min["kill_rolls"], 200)
        self.assertTrue(at_min["guaranteed_kill"])
        self.assertEqual(at_min["kill_fraction"], "200/200")

        below_min = analyze_one(hp=lo - 1)
        self.assertEqual(below_min["min_margin"], 1)
        self.assertTrue(below_min["guaranteed_kill"])

        at_max = analyze_one(hp=hi)
        self.assertEqual(at_max["kill_rolls"], 1)
        self.assertFalse(at_max["guaranteed_kill"])
        self.assertEqual(at_max["kill_fraction"], "1/200")

        above_max = analyze_one(hp=hi + 1)
        self.assertEqual(above_max["kill_rolls"], 0)
        self.assertFalse(above_max["guaranteed_kill"])
        self.assertEqual(above_max["min_margin"], lo - (hi + 1))

    def test_kill_count_with_flat_and_buff(self):
        kw = dict(flat=250, power_pct=35, hp=137000)
        ds = damages(**kw)
        out = analyze_one(**kw)
        self.assertEqual(out["kill_rolls"], sum(1 for d in ds if d >= 137000))
        self.assertEqual(out["guaranteed_kill"],
                         all(d >= 137000 for d in ds))
        self.assertEqual(out["min_margin"], ds[0] - 137000)

    def test_case_order_names_and_independent_comparison(self):
        guide = make_case(name="攻略队", hp=95000)
        actual = make_case(name="实际队", hp=95000, atk=12000,
                           power_pct=30)
        out = m.evaluate({"cases": [guide, actual]})
        self.assertEqual([c["name"] for c in out["cases"]],
                         ["攻略队", "实际队"])
        self.assertEqual(out["cases"][0]["min"], analyze_one()["min"])
        self.assertEqual(
            out["cases"][1]["min"],
            analyze_one(atk=12000, power_pct=30)["min"],
        )
        self.assertNotEqual(out["cases"][0]["neutral"],
                            out["cases"][1]["neutral"])

    def test_scope_metadata(self):
        out = m.evaluate({"cases": [make_case()]})
        self.assertEqual(out["roll_min"], 900)
        self.assertEqual(out["roll_max"], 1099)
        self.assertEqual(out["roll_neutral"], 1000)
        self.assertEqual(out["roll_count"], 200)
        self.assertIn("not a complete Laplace", out["scope"])
        self.assertIn("caller", out["scope"])


class TestCli(unittest.TestCase):
    def run_cli(self, args, stdin_bytes=None):
        return subprocess.run(
            [sys.executable, "-B", "-X", "utf8", str(SCRIPT), *args],
            input=stdin_bytes,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )

    def test_stdin_mode(self):
        payload = {"cases": [make_case(name="stdin", hp=100000)]}
        proc = self.run_cli(
            ["-"], stdin_bytes=json.dumps(payload).encode("utf-8")
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8"))
        out = json.loads(proc.stdout.decode("utf-8"))
        self.assertEqual(out["cases"][0]["name"], "stdin")
        self.assertEqual(out["cases"][0]["kill_rolls"], 114)

    def test_file_mode_and_bom(self):
        payload = {"cases": [make_case(name="文件队", hp=1)]}
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "input.json"
            path.write_bytes(
                b"\xef\xbb\xbf" + json.dumps(payload, ensure_ascii=False).encode("utf-8")
            )
            proc = self.run_cli([str(path)])
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8"))
        out = json.loads(proc.stdout.decode("utf-8"))
        self.assertEqual(out["cases"][0]["name"], "文件队")
        self.assertTrue(out["cases"][0]["guaranteed_kill"])

    def test_invalid_input_exit_and_stderr(self):
        proc = self.run_cli(["-"], stdin_bytes=b'{"cases": []}')
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout, b"")
        self.assertIn(b"error:", proc.stderr)
        self.assertEqual(proc.returncode, 2)

    def test_wrong_arg_count(self):
        proc = self.run_cli([])
        self.assertEqual(proc.returncode, 2)
        self.assertIn(b"usage:", proc.stderr)
        proc = self.run_cli(["a", "b"])
        self.assertEqual(proc.returncode, 2)

    def test_missing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = pathlib.Path(tmp) / "missing.json"
            proc = self.run_cli([str(missing)])
        self.assertEqual(proc.returncode, 2)
        self.assertIn(b"error:", proc.stderr)


if __name__ == "__main__":
    unittest.main()
