#!/usr/bin/env python3
"""Independent single-target Noble Phantasm damage forward core.

Scope:
  * Standard single-target NP, total hits = 100%.
  * AoE NPs are handled by the caller as one case per enemy.
  * Step order follows calculateDamage() in Chaldea's battle_utils.dart
    (lines 26-109), re-implemented here without copying source.
  * Every arithmetic step is rounded to IEEE-754 binary32 via struct.
  * NP does not receive first-card bonus or the Buster chain bonus.
  * Buff inputs are caller-provided net values assumed already verified by
    the upper layer. This is NOT a complete Laplace simulator.

Input (strict JSON):
  {"cases": [{
      "name": str,
      "hp": int, "atk": int, "np_pct": number, "color": "B"|"A"|"Q",
      "class_atk": number, "advantage": number, "attribute": number,
      "card_pct": number, "card_resist_pct": number,
      "attack_pct": number, "defense_pct": number,
      "power_pct": number, "np_up_pct": number,
      "special_def_pct": number, "special_atk_pct": number,
      "np_trait_pct": number, "flat": number
  }]}

All percentages are percentages (1000 == 1000%, 100 == 100%), not
multipliers. Field-to-formula mapping:
  np_pct          -> damageRate
  np_trait_pct    -> npSpecificAttackRate (NP-specific trait multiplier)
  card_pct        -> cardBuff
  card_resist_pct -> cardResist
  attack_pct      -> attackBuff
  defense_pct     -> defenseBuff (subtracted; negative is defense down)
  power_pct       -> damageBuff - damageDefBuff (merged power-up net)
  np_up_pct       -> npDamageBuff - npDamageDefBuff (NP damage up net)
  special_def_pct -> specialDefenseBuff (enters as 1 - value)
  special_atk_pct -> specialDamageBuff
  flat            -> damageAdditionBuff + damageReceiveAdditionBuff (net)
  color           -> card correction B=1.5, A=1.0, Q=0.8

Output: JSON on stdout. Random rolls 900..1099 inclusive (200 ticks):
min at 900, neutral at 1000, max at 1099. Per case:
  min, neutral, max  -> integer damage values
  min_margin         -> min - hp (negative means the lowest roll falls short)
  kill_rolls         -> number of the 200 ticks with damage >= hp
  total_rolls        -> 200
  kill_fraction      -> "kill_rolls/200"
  guaranteed_kill    -> true only if all 200 ticks kill, under given inputs

Usage:
  python scripts/np_damage.py INPUT.json
  python scripts/np_damage.py -
"""

from __future__ import annotations

import json
import math
import struct
import sys
from typing import Any

ROLL_MIN = 900
ROLL_MAX = 1099
ROLL_NEUTRAL = 1000
ROLL_COUNT = ROLL_MAX - ROLL_MIN + 1  # 200
TOTAL_HITS = 100

_F32 = struct.Struct("<f")


def f32(value: float) -> float:
    """Round a Python float (binary64) to IEEE-754 binary32."""
    return _F32.unpack(_F32.pack(float(value)))[0]


ZERO = f32(0.0)
ONE = f32(1.0)
MIN_FACTOR = f32(0.001)
CARD_CORRECTION = {
    "B": f32(0.001 * 1500),  # 1.5
    "A": f32(0.001 * 1000),  # 1.0
    "Q": f32(0.001 * 800),   # 0.8
}


def _to_modifier(per_mille: float) -> float:
    # Mirrors toModifierFloat(int): f32(0.001 * value)
    return f32(0.001 * per_mille)


def pct_mod(pct: float) -> float:
    """Convert a percentage (100 == 100%) to a binary32 modifier."""
    # 100% == 1000 per-mille in Chaldea's toModifierFloat(int)
    return _to_modifier(pct * 10.0)


class InputError(ValueError):
    """Raised for malformed, incomplete, mistyped or out-of-range input."""


REQUIRED_FIELDS = (
    "name",
    "hp",
    "atk",
    "np_pct",
    "color",
    "class_atk",
    "advantage",
    "attribute",
    "card_pct",
    "card_resist_pct",
    "attack_pct",
    "defense_pct",
    "power_pct",
    "np_up_pct",
    "special_def_pct",
    "special_atk_pct",
    "np_trait_pct",
    "flat",
)
_FIELD_SET = frozenset(REQUIRED_FIELDS)

HP_MIN, HP_MAX = 1, 1_000_000_000
ATK_MIN, ATK_MAX = 1, 1_000_000
NP_PCT_MIN, NP_PCT_MAX = 1.0, 100_000.0
BUFF_MIN, BUFF_MAX = -10_000.0, 10_000.0
NP_TRAIT_MIN, NP_TRAIT_MAX = 1.0, 100_000.0
FLAT_MIN, FLAT_MAX = -10_000_000.0, 10_000_000.0
MULT_MIN, MULT_MAX = 0.01, 10.0
NAME_MAX_LEN = 200


def _check_number(
    obj: dict[str, Any],
    key: str,
    *,
    minimum: float | int,
    maximum: float | int,
    integer: bool,
    ctx: str,
) -> int | float:
    value = obj[key]
    if integer:
        if isinstance(value, bool) or not isinstance(value, int):
            raise InputError(
                f"{ctx}.{key}: expected integer, got {type(value).__name__}"
            )
        if value < minimum or value > maximum:
            raise InputError(
                f"{ctx}.{key}: {value} out of allowed range "
                f"[{minimum}, {maximum}]"
            )
        return value
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InputError(
            f"{ctx}.{key}: expected number, got {type(value).__name__}"
        )
    if isinstance(value, float) and not math.isfinite(value):
        raise InputError(f"{ctx}.{key}: must be finite")
    if value < minimum or value > maximum:
        raise InputError(
            f"{ctx}.{key}: {value} out of allowed range "
            f"[{minimum}, {maximum}]"
        )
    return float(value)


def validate_case(raw: Any, index: int) -> dict[str, Any]:
    ctx = f"cases[{index}]"
    if not isinstance(raw, dict):
        raise InputError(f"{ctx}: expected object, got {type(raw).__name__}")

    keys = set(raw.keys())
    missing = [k for k in REQUIRED_FIELDS if k not in keys]
    unknown = sorted(k for k in keys if k not in _FIELD_SET)
    if missing:
        raise InputError(f"{ctx}: missing required field(s): {', '.join(missing)}")
    if unknown:
        raise InputError(f"{ctx}: unknown field(s): {', '.join(unknown)}")

    name = raw["name"]
    if not isinstance(name, str):
        raise InputError(f"{ctx}.name: expected string, got {type(name).__name__}")
    if not name.strip():
        raise InputError(f"{ctx}.name: must not be empty")
    if len(name) > NAME_MAX_LEN:
        raise InputError(f"{ctx}.name: exceeds {NAME_MAX_LEN} characters")

    color = raw["color"]
    if not isinstance(color, str):
        raise InputError(f"{ctx}.color: expected string, got {type(color).__name__}")
    if color not in CARD_CORRECTION:
        raise InputError(f"{ctx}.color: must be one of 'B', 'A', 'Q'")

    out: dict[str, Any] = {
        "name": name,
        "hp": _check_number(
            raw, "hp", minimum=HP_MIN, maximum=HP_MAX, integer=True, ctx=ctx
        ),
        "atk": _check_number(
            raw, "atk", minimum=ATK_MIN, maximum=ATK_MAX, integer=True, ctx=ctx
        ),
        "np_pct": _check_number(
            raw, "np_pct", minimum=NP_PCT_MIN, maximum=NP_PCT_MAX,
            integer=False, ctx=ctx,
        ),
        "color": color,
        "class_atk": _check_number(
            raw, "class_atk", minimum=MULT_MIN, maximum=MULT_MAX,
            integer=False, ctx=ctx,
        ),
        "advantage": _check_number(
            raw, "advantage", minimum=MULT_MIN, maximum=MULT_MAX,
            integer=False, ctx=ctx,
        ),
        "attribute": _check_number(
            raw, "attribute", minimum=MULT_MIN, maximum=MULT_MAX,
            integer=False, ctx=ctx,
        ),
    }
    for key in (
        "card_pct",
        "card_resist_pct",
        "attack_pct",
        "defense_pct",
        "power_pct",
        "np_up_pct",
        "special_def_pct",
        "special_atk_pct",
    ):
        out[key] = _check_number(
            raw, key, minimum=BUFF_MIN, maximum=BUFF_MAX,
            integer=False, ctx=ctx,
        )
    out["np_trait_pct"] = _check_number(
        raw, "np_trait_pct", minimum=NP_TRAIT_MIN, maximum=NP_TRAIT_MAX,
        integer=False, ctx=ctx,
    )
    out["flat"] = _check_number(
        raw, "flat", minimum=FLAT_MIN, maximum=FLAT_MAX,
        integer=False, ctx=ctx,
    )
    return out


def validate_input(data: Any) -> list[dict[str, Any]]:
    if not isinstance(data, dict):
        raise InputError(f"root: expected object, got {type(data).__name__}")
    keys = set(data.keys())
    if "cases" not in keys:
        raise InputError("root: missing required field 'cases'")
    extra = sorted(k for k in keys if k != "cases")
    if extra:
        raise InputError(f"root: unknown field(s): {', '.join(extra)}")
    cases = data["cases"]
    if not isinstance(cases, list):
        raise InputError(f"root.cases: expected array, got {type(cases).__name__}")
    if not cases:
        raise InputError("root.cases: must contain at least one case")
    return [validate_case(item, i) for i, item in enumerate(cases)]


def np_damage(case: dict[str, Any], roll: int) -> int:
    """Compute single-target NP damage for one roll (900..1099 per-mille)."""
    if isinstance(roll, bool) or not isinstance(roll, int):
        raise InputError("roll: expected integer")
    if roll < ROLL_MIN or roll > ROLL_MAX:
        raise InputError(f"roll: {roll} out of allowed range [{ROLL_MIN}, {ROLL_MAX}]")

    # --- parameter conversion (binary32 at each step) ---
    attack = f32(float(case["atk"]))
    damage_rate = pct_mod(case["np_pct"])
    # damageRateModifier assumed neutral (1000 per-mille == 1.0)
    damage_rate = f32(damage_rate * ONE)
    np_specific_attack_rate = pct_mod(case["np_trait_pct"])
    card_buff = pct_mod(case["card_pct"])
    card_resist = pct_mod(case["card_resist_pct"])
    attack_buff = pct_mod(case["attack_pct"])
    defense_buff = pct_mod(case["defense_pct"])
    special_damage_buff = pct_mod(case["special_atk_pct"])
    special_defense_buff = pct_mod(case["special_def_pct"])

    # damageBuff - damageDefBuff (caller supplies the net value)
    damage_total = f32(pct_mod(case["power_pct"]) - ZERO)
    # criticalDamageTotal is zero (no critical)
    critical_damage_total = ZERO
    # npDamageBuff - npDamageDefBuff (caller supplies the net value)
    np_damage_total = f32(pct_mod(case["np_up_pct"]) - ZERO)

    random_mod = _to_modifier(float(roll))
    attack_rate = _to_modifier(230)  # FGO base rate, not class correction
    hits = f32(float(TOTAL_HITS) / 100.0)

    # NP ignores first card bonus and Buster chain; not critical, not Extra.
    first_card_bonus = ZERO
    card_correction = CARD_CORRECTION[case["color"]]
    class_attack_correction = f32(float(case["class_atk"]))
    class_advantage = f32(float(case["advantage"]))
    attribute_advantage = f32(float(case["attribute"]))
    critical_modifier = ONE
    extra_modifier = ONE
    buster_chain_mod = ZERO
    addition = f32(float(case["flat"]))

    # --- brackets from battle_utils.dart lines 91-103 ---
    card_term = f32(ONE + card_buff)
    card_term = f32(card_term - card_resist)
    if card_term < ZERO:
        card_term = ZERO
    card_term = f32(card_correction * card_term)
    card_term = f32(first_card_bonus + card_term)

    attack_term = f32(ONE + attack_buff)
    attack_term = f32(attack_term - defense_buff)
    if attack_term < ZERO:
        attack_term = ZERO

    special_def_term = f32(ONE - special_defense_buff)
    if special_def_term < ZERO:
        special_def_term = ZERO

    damage_term = f32(ONE + damage_total)
    damage_term = f32(damage_term + critical_damage_total)
    damage_term = f32(damage_term + np_damage_total)
    if damage_term < MIN_FACTOR:
        damage_term = MIN_FACTOR

    special_atk_term = f32(ONE + special_damage_buff)
    if special_atk_term < MIN_FACTOR:
        special_atk_term = MIN_FACTOR

    # --- left-associative product in source order, binary32 per step ---
    total = f32(attack * damage_rate)
    total = f32(total * card_term)
    total = f32(total * class_attack_correction)
    total = f32(total * class_advantage)
    total = f32(total * attribute_advantage)
    total = f32(total * random_mod)
    total = f32(total * attack_rate)
    total = f32(total * attack_term)
    total = f32(total * critical_modifier)
    total = f32(total * extra_modifier)
    total = f32(total * special_def_term)
    total = f32(total * damage_term)
    total = f32(total * special_atk_term)
    total = f32(total * np_specific_attack_rate)
    total = f32(total * hits)
    total = f32(total + addition)
    total = f32(total + buster_chain_mod)
    if total < ZERO:
        total = ZERO
    return math.floor(total)


def analyze_case(case: dict[str, Any]) -> dict[str, Any]:
    damages = {roll: np_damage(case, roll) for roll in range(ROLL_MIN, ROLL_MAX + 1)}
    hp = case["hp"]
    kill_rolls = sum(1 for d in damages.values() if d >= hp)
    min_damage = damages[ROLL_MIN]
    neutral_damage = damages[ROLL_NEUTRAL]
    max_damage = damages[ROLL_MAX]
    return {
        "name": case["name"],
        "hp": hp,
        "min": min_damage,
        "neutral": neutral_damage,
        "max": max_damage,
        "min_margin": min_damage - hp,
        "kill_rolls": kill_rolls,
        "total_rolls": ROLL_COUNT,
        "kill_fraction": f"{kill_rolls}/{ROLL_COUNT}",
        "guaranteed_kill": kill_rolls == ROLL_COUNT,
    }


def evaluate(data: Any) -> dict[str, Any]:
    cases = validate_input(data)
    return {
        "scope": (
            "Independent single-target NP forward core following the Chaldea "
            "Laplace damage step order with per-step binary32 rounding; "
            "not a complete Laplace implementation. Buff values are supplied "
            "and assumed verified by the caller. guaranteed_kill holds only "
            "for the given inputs."
        ),
        "roll_min": ROLL_MIN,
        "roll_max": ROLL_MAX,
        "roll_neutral": ROLL_NEUTRAL,
        "roll_count": ROLL_COUNT,
        "cases": [analyze_case(case) for case in cases],
    }


def _no_duplicate_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise InputError(f"duplicate JSON key: {key!r}")
        obj[key] = value
    return obj


def _reject_constant(token: str) -> Any:
    raise InputError(f"non-finite JSON constant not allowed: {token}")


def parse_input_text(text: str) -> Any:
    if not isinstance(text, str):
        raise InputError("input must be UTF-8 text")
    try:
        return json.loads(
            text,
            object_pairs_hook=_no_duplicate_pairs,
            parse_constant=_reject_constant,
        )
    except InputError:
        raise
    except json.JSONDecodeError as exc:
        raise InputError(f"invalid JSON: {exc}") from None


def _read_source(source: str) -> str:
    if source == "-":
        raw = sys.stdin.buffer.read()
    else:
        with open(source, "rb") as fh:
            raw = fh.read()
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise InputError(f"input is not valid UTF-8: {exc}") from None


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args in (["--help"], ["-h"]):
        print(__doc__)
        return 0
    if len(args) != 1:
        sys.stderr.write("usage: python scripts/np_damage.py INPUT.json | -\n")
        return 2
    try:
        text = _read_source(args[0])
        data = parse_input_text(text)
        result = evaluate(data)
    except InputError as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 2
    except OSError as exc:
        sys.stderr.write(f"error: cannot read input: {exc}\n")
        return 2
    payload = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    sys.stdout.buffer.write(payload.encode("utf-8"))
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
