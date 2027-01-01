"""Regression checks for the refreshed Wiki pages of The Fractured Archive's monsters.

OSRS changed the bosses on 11 November 2026, after the pages were cached for revision
242, and the Wiki has since filled in or corrected stats of the bosses and minions.
"""

import json
from pathlib import Path

import pytest

import config


@pytest.mark.parametrize(
    "npc_id, expected",
    [
        # Bork and the Smorks
        (16640, {"hitpoints": 1650, "max_hit": 31}),
        (16641, {"hitpoints": 650}),
        # Dagon'hai Elder and Monk
        (16643, {"max_hit": 30}),
        (16645, {"max_hit": 27, "attack_type": ["magic"], "aggressive": True}),
        # Ezekiel
        (16652, {"attack_bonus": 280, "strength_bonus": 80, "magic_bonus": 30}),
        (16652, {"immune_poison": True, "immune_venom": True}),
        # Archive Guardian, flying and grounded
        (16659, {"defence_magic": 130, "defence_ranged_light": 55}),
        (16660, {"defence_magic": 50, "elemental_weakness_percent": 80}),
        # Moia's undead binder, which the Wiki tested as not undead
        (16670, {"attributes": [], "immune_venom": False}),
        # Ocellus, phases 1 and 3
        (16674, {"max_hit": 36, "immune_venom": True}),
        (16677, {"max_hit": 30, "immune_venom": True}),
        # The Blade, phase 2: only phases 1 and 3 list Demon, and it doesn't borrow theirs
        (16674, {"attributes": ["demon"]}),
        (16676, {"attributes": []}),
        (16677, {"attributes": ["demon"]}),
        # Void Siphon and Void Augmenter, which do not attack
        (16679, {"attack_level": 1, "strength_level": 1, "ranged_level": 1}),
        (16680, {"max_hit": None, "attack_type": [], "attack_speed": None}),
        # Xarth
        (16684, {"hitpoints": 2450, "defence_stab": 60, "immune_venom": True}),
    ],
)
def test_committed_output_has_the_raids_current_stats(npc_id, expected):
    path = Path(config.DOCS_PATH / "monsters-json" / f"{npc_id}.json")
    entry = json.loads(path.read_text(encoding="utf-8"))
    assert {name: entry[name] for name in expected} == expected
