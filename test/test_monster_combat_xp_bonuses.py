"""The combat XP bonus export keeps the Wiki's values that the formula does not give."""

import json

import pytest

import config
from scripts.monsters import combat_xp_bonuses
from scripts.monsters.combat_xp_bonuses import (
    PAGES,
    build_combat_xp_bonuses,
    formula_bonus,
    hand_set_bonuses,
    infobox_rows,
    render,
)

STATS = {
    "attack_level": 320,
    "strength_level": 320,
    "defence_level": 135,
    "hitpoints": 1020,
    "stab_defence_bonus": 75,
    "slash_defence_bonus": 85,
    "crush_defence_bonus": 100,
    "attack_bonus": 110,
    "strength_bonus": 80,
}
WEAK = {
    "attack_level": 1,
    "strength_level": 1,
    "defence_level": 1,
    "hitpoints": 3,
    "stab_defence_bonus": -20,
    "slash_defence_bonus": -20,
    "crush_defence_bonus": -20,
    "attack_bonus": -10,
    "strength_bonus": -10,
}


@pytest.fixture(scope="module")
def pages():
    return json.loads(PAGES.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def data():
    return build_combat_xp_bonuses()[0]


def test_formula_steps_down_to_whole_2_5_percent_steps():
    # Average level 448, average defence 86: 39 x 448 x 276 / 200000 = 24.1 steps.
    assert formula_bonus(STATS) == 60


def test_formula_clamps_a_negative_result_to_0():
    assert formula_bonus(WEAK) == 0


def test_formula_counts_hitpoints_up_to_2000():
    capped = formula_bonus({**STATS, "hitpoints": 2000})
    assert capped > formula_bonus(STATS)
    assert formula_bonus({**STATS, "hitpoints": 5000}) == capped


def test_formula_floors_the_average_level():
    # 20515 / 4 = 5128.75 is floored to 5128, and 39 x 5128 < 200000.
    levels = {
        **{field: 0 for field in STATS},
        "attack_level": 6172,
        "strength_level": 6172,
        "defence_level": 6171,
        "hitpoints": 2000,
        "attack_bonus": 1,
    }
    assert formula_bonus(levels) == 0
    assert formula_bonus({**levels, "defence_level": 6172}) == 2.5


def test_formula_floors_the_average_defence():
    # (1 + 1 + 0) / 3 is floored to 0; unfloored it would give one step.
    defences = {
        **{field: 0 for field in STATS},
        "attack_level": 10000,
        "strength_level": 10000,
        "defence_level": 10000,
        "hitpoints": 2000,
        "stab_defence_bonus": 1,
        "slash_defence_bonus": 1,
    }
    assert formula_bonus(defences) == 0
    assert formula_bonus({**defences, "crush_defence_bonus": 1}) == 2.5


def test_formula_needs_every_stat():
    assert formula_bonus({**STATS, "strength_bonus": None}) is None


def test_formula_gives_the_wikis_values_on_the_cached_infoboxes(pages):
    # Tekton's four versions differ only by their stats (Wiki: Tekton).
    rows = infobox_rows("Tekton", pages["Tekton"])
    assert [(row["experience_bonus"], formula_bonus(row)) for row in rows] == [
        (35, 35),
        (52.5, 52.5),
        (50, 50),
        (77.5, 77.5),
    ]
    (graardor,) = infobox_rows("General Graardor", pages["General Graardor"])
    assert formula_bonus(graardor) == graardor["experience_bonus"] == 32.5


def test_rows_read_each_version_as_the_bucket_does():
    text = """{{Switch infobox
|text1 = Talking
|item1 = {{Infobox NPC|name = Fixture|id = 1}}
|text2 = Fighting
|item2 = {{Infobox Monster
|version1 = Weak
|version2 = Strong
|bucketname2 = Strong, awake
|name =
|name2 = Strong<sup>[sic]</sup>
|id1 = 2,hist3
|id2 = 4, beta5
|xpbonus1 = -97.5
|xpbonus2 = +10
|hitpoints = 80
|att = 50{{CiteTwitter|author=Mod Ash|quote=50, 60}}
|att2 = 60<!-- a note -->
|str = Unknown
}}
}}"""
    weak, strong = infobox_rows("Fixture", text)
    assert (weak["page"], weak["name"], weak["ids"]) == (
        "Fixture#Weak",
        "Fixture",
        ["2", "hist3"],
    )
    assert (strong["page"], strong["name"], strong["ids"]) == (
        "Fixture#Strong, awake",
        "Strong",
        ["4", "beta5"],
    )
    assert (weak["experience_bonus"], strong["experience_bonus"]) == (-97.5, 10)
    assert (weak["attack_level"], strong["attack_level"]) == (50, 60)
    assert weak["hitpoints"] == strong["hitpoints"] == 80
    assert weak["strength_level"] is None, "text is no number"
    assert weak["defence_level"] is None


def test_rows_of_an_unversioned_infobox_take_the_page_name():
    # Template names match in any case.
    (row,) = infobox_rows("Fixture", "{{infobox monster|name = Thing|id = 7}}")
    assert (row["page"], row["name"], row["ids"]) == ("Fixture", "Thing", ["7"])
    # Xarpus' modes are unversioned infoboxes, each with its own bucket name.
    (row,) = infobox_rows("Fixture", "{{Infobox Monster|bucketname = Hard mode}}")
    assert row["page"] == "Fixture#Hard mode"


def test_hand_set_rows_follow_the_versions_of_each_id():
    formula = formula_bonus(STATS)

    def row(npc_id, page, value, stats=STATS):
        return {
            "ids": [str(npc_id)],
            "name": page,
            "page": page,
            "experience_bonus": value,
            **stats,
        }

    monsters = {
        str(npc_id): {"attack_level": 1, "defence_stab": 1}
        for npc_id in (1, 2, 3, 4, 5, 6, 7)
    }
    monsters["12"] = {"attack_level": 0, "hitpoints": 0}
    npcs, disagreeing = hand_set_bonuses(
        [
            row(1, "formula", formula),
            row(2, "hand-set", -97.5),
            row(2, "hand-set 2", -97.5),
            row(3, "quest", -50),
            row(3, "post-quest", formula),
            row(4, "blank", None),
            row(4, "hand-set", 0),
            row(5, "no stats", 10, {**STATS, "hitpoints": None}),
            row(6, "delve 1", formula),
            row(6, "delve 8", formula, {**STATS, "hitpoints": 3000}),
            row(7, "weak", 0, WEAK),
            row(8, "no dump entry", formula),
            row(9, "no dump entry, 0%", 0, WEAK),
            row(10, "TSPS gives it stats", formula),
            {**row(11, "gone", -100), "ids": ["hist11", "beta11"]},
            row(12, "zero stats", formula),
            row(11730, "Zebak", 62.5),
            row(7551, "Great Olm", None),
            row(7585, "Ice demon", 7.5),
            row(16676, "Ocellus", 12.5),
        ],
        monsters,
        statted={7585, 10},
    )
    assert list(npcs) == ["2", "5", "6", "8", "12", "7551", "16676"]
    assert npcs["2"] == {"name": "hand-set", "page": "hand-set", "bonus": -97.5}
    assert npcs["5"]["bonus"] == 10, "a value the formula cannot check is kept"
    assert (
        npcs["6"]["bonus"] == formula
    ), "one value for both versions, one off the formula"
    assert npcs["8"]["bonus"] == formula, "no stats in the generated data"
    assert npcs["12"]["bonus"] == formula, "only zeros in the generated data"
    assert disagreeing == [3, 4]


def test_exceptions_replace_the_infobox(data):
    olm = {
        "bonus": 0,
        "source": "Combat (revision 15419318): Great Olm gives no bonus experience",
    }
    for npc_id in range(7550, 7556):
        entry = data["npcs"][str(npc_id)]
        assert {key: entry[key] for key in ("bonus", "source")} == olm
    # Zebak's +62.5% and the Challenge Mode Ice demon's +7.5% stay with the formula.
    assert "11730" not in data["npcs"]
    assert "7585" not in data["npcs"]


def test_ocellus_second_phase_carries_the_cache_name(data):
    assert data["npcs"]["16675"] == {
        "name": "null",
        "page": "Ocellus#Phase 2",
        "bonus": 12.5,
    }
    # The Blade has stats, so the formula gives its +12.5%.
    assert "16676" not in data["npcs"]


@pytest.mark.parametrize(
    "npc_id, bonus",
    [
        # The Gnome Archer, Driver and Mage
        (6097, -100),
        (6098, -100),
        (6099, -100),
        # Bork and the Smorks
        (16640, 75),
        (16641, 42.5),
    ],
)
def test_refreshed_pages_give_their_current_bonuses(data, npc_id, bonus):
    assert data["npcs"][str(npc_id)]["bonus"] == bonus


def test_render_writes_one_npc_per_line():
    rendered = render(
        {
            "schema_version": 1,
            "npcs": {
                "1": {"name": "Pheasant", "page": "Pheasant#1 tail", "bonus": -100},
                "2": {"name": "Ræun", "page": "Ræun", "bonus": 52.5},
            },
        }
    )
    assert rendered == (
        '{\n  "schema_version": 1,\n  "npcs": {\n'
        '    "1": {"name":"Pheasant","page":"Pheasant#1 tail","bonus":-100},\n'
        '    "2": {"name":"Ræun","page":"Ræun","bonus":52.5}\n'
        "  }\n}\n"
    )


def test_export_writes_platform_independent_lf(tmp_path, monkeypatch):
    monkeypatch.setattr(
        combat_xp_bonuses,
        "build_combat_xp_bonuses",
        lambda: (
            {
                "schema_version": 1,
                "npcs": {"1": {"name": "A", "page": "A", "bonus": 5}},
            },
            [],
        ),
    )
    output = tmp_path / "bonuses.json"
    assert combat_xp_bonuses.export_combat_xp_bonuses(output) == (1, [])
    assert b"\r" not in output.read_bytes()


def test_repeat_generation_is_byte_identical(data):
    assert render(data) == render(build_combat_xp_bonuses()[0])


def test_committed_export_matches_the_dump(data):
    path = config.DOCS_PATH / "npc-combat-xp-bonuses.json"
    assert path.read_text(encoding="utf-8") == render(data)
