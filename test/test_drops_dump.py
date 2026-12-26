"""
Author:  Toby Wisener
Email:   tobywisener@googlemail.com

Description:
Tests for module: scripts/drops

Copyright (c) 2026, Toby Wisener

###############################################################################
This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version.
This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
GNU General Public License for more details.
You should have received a copy of the GNU General Public License
along with this program.  If not, see <http://www.gnu.org/licenses/>.
###############################################################################
"""

from fractions import Fraction

import pytest

from scripts.drops import drops_tables, drops_wikitext, update


def test_gem_talisman_is_location_dependent_not_waterbirth_table():
    pages = update.load_shared_table_wikitext()
    items = drops_tables.ItemIdLookup(update.items_api.load())
    tables = drops_tables.export_shared_subtables(pages, items)
    talisman = next(
        row for row in tables["gem"]["entries"] if row.get("name") == "Talisman"
    )
    assert talisman == {
        "location_talisman": True,
        "name": "Talisman",
        "quantity_raw": "1",
        "rarity_raw": "3/128",
    }
    assert len(tables["talisman"]["entries"]) == 9
    assert {
        row["rarity_raw"].split("/")[1] for row in tables["talisman"]["entries"]
    } == {"70"}
    explicit = {
        "Drop table": "==Gem drop table==\n"
        "{{DropsLine|name=Talisman drop table|quantity=1|rarity=3/128}}"
    }
    assert (
        drops_tables.export_shared_subtables(explicit, items)["gem"]["entries"][0][
            "shared_table"
        ]
        == "talisman"
    )


def test_cyclops_floor_headings_split_the_published_drop_versions():
    text = update.load_monster_wikitext()["Cyclops"]
    top, basement = drops_wikitext.parse_all_drop_tables(text)
    assert top.npc_ids == [2463, 2464, 2465, 2466, 2467, 2468]
    assert basement.npc_ids == [2137, 2138, 2139, 2140, 2141, 2142]
    assert sum(drop.name == "Big bones" for drop in top.drops) == 1
    assert sum(drop.name == "Big bones" for drop in basement.drops) == 1
    assert "Dragon defender" not in {drop.name for drop in top.drops}
    assert "Dragon defender" in {drop.name for drop in basement.drops}


def test_source_date_epoch_keeps_full_exports_identical_across_build_days(
    tmp_path, monkeypatch
):
    import json
    from datetime import date

    class BuildDate:
        current = date(2026, 11, 1)

        @classmethod
        def today(cls):
            return cls.current

    monkeypatch.setattr(drops_tables, "date", BuildDate)
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1793491200")
    dump = drops_tables.NpcDropsAggregator()
    first, second = tmp_path / "first", tmp_path / "second"
    dump.write(first, {}, 0)
    BuildDate.current = date(2026, 11, 2)
    dump.write(second, {}, 0)
    for filename in ("npc-drops.json", "subtables.json", "unresolved-items.json"):
        assert (first / filename).read_bytes() == (second / filename).read_bytes()
    assert (
        json.loads((second / "npc-drops.json").read_text())["meta"]["generated"]
        == "2026-11-01"
    )

    monkeypatch.delenv("SOURCE_DATE_EPOCH")
    dump.write(second, {}, 0)
    assert (
        json.loads((second / "npc-drops.json").read_text())["meta"]["generated"]
        == "2026-11-02"
    )


def test_hobgoblin_roots_keep_published_rolls_and_currency_is_location_exclusive():
    from osrsreboxed import items_api

    text = update.load_monster_wikitext()["Hobgoblin"]
    items = drops_tables.ItemIdLookup(items_api.load())
    unarmed, armed = (
        drops_tables.build_table_json(
            drops_tables.build_table_spec("Hobgoblin", table, items)
        )
        for table in drops_wikitext.parse_all_drop_tables(text)
    )
    for table, weight in [(unarmed, 22), (armed, 21)]:
        assert table["main_max_roll"] == 128
        root = next(row for row in table["entries"] if row.get("item_id") == 225)
        assert (root["quantity"], root["weight"], root["out_of"]) == (
            [1, 1],
            weight,
            128,
        )

    rows = unarmed["entries"]
    coins = [row for row in rows if row.get("item_id") == 995]
    sticks = [row for row in rows if row.get("item_id") == 6306]
    assert len(coins) == len(sticks) == 6
    assert all(any("not on Karamja" in note for note in row["notes"]) for row in coins)
    assert all(
        any("on Karamja, in place" in note for note in row["notes"]) for row in sticks
    )
    assert {tuple(row["quantity"]): row["weight"] for row in coins} == {
        tuple(row["quantity"]): row["weight"] for row in sticks
    }
    assert sum(row.get("weight", 0) for row in rows if row not in sticks) == 128
    empty = next(row for row in armed["entries"] if row.get("nothing"))
    assert (empty["weight"], empty["out_of"]) == (1, 128)


def test_uniform_main_roll_counts_survive_export_without_repeating_tertiaries():
    source = """
{{Infobox Monster|id=7388}}
==Drops==
===100%===
{{DropsLine|name=Bones|quantity=1|rarity=Always}}
===Other===
{{DropsLine|name=Coins|quantity=8|rarity=24/128|rolls=3}}
{{DropsLine|name=Nothing|rarity=102/128|rolls=3}}
{{GemDropTable|2/128|rolls=3}}
===Tertiary===
{{DropsLine|name=Draconic visage|quantity=1|rarity=1/500}}
"""
    parsed = drops_wikitext.parse_all_drop_tables(source)[0]
    table = drops_tables.build_table_json(
        drops_tables.build_table_spec("Crushing hand", parsed, ITEMS)
    )
    assert table["rolls"] == 3
    assert table["main_max_roll"] == 128
    assert (
        next(row for row in table["entries"] if row.get("shared_table"))["weight"] == 2
    )
    assert next(row for row in table["entries"] if row.get("always"))["quantity"] == [
        1,
        1,
    ]
    assert table["tertiary"][0]["out_of"] == 500

    # A table-wide count must not repeat rows whose source says they roll once.
    mixed = drops_wikitext.parse_all_drop_tables(source.replace("|rolls=3", "", 1))[0]
    assert "rolls" not in drops_tables.build_table_json(
        drops_tables.build_table_spec("Mixed", mixed, ITEMS)
    )


class FakeItem:
    """Stand-in for an osrsreboxed item, so the tests need no item database."""

    def __init__(
        self, item_id, name, wiki_name=None, tradeable_on_ge=True, wiki_url=None
    ):
        self.id = item_id
        self.name = name
        self.wiki_name = wiki_name or name
        self.wiki_url = wiki_url
        self.tradeable_on_ge = tradeable_on_ge
        self.duplicate = False
        self.noted = False
        self.placeholder = False
        self.stacked = None


ITEMS = drops_tables.ItemIdLookup(
    [
        FakeItem(526, "Bones"),
        FakeItem(995, "Coins"),
        FakeItem(617, "Coins", "Coins (Shilo Village)", tradeable_on_ge=False),
        FakeItem(1163, "Rune full helm"),
        FakeItem(11286, "Draconic visage"),
        FakeItem(5072, "Bird nest", "Bird nest (egg) (Blue egg)"),
    ]
)


def test_pre_roll_keeps_its_own_denominator_after_pool_finalization():
    source = """{{Infobox Monster|id=1}}
==Drops==
===Pre-roll===
{{DropsLine|name=Rune full helm|quantity=1|rarity=1/350}}
===Other===
{{DropsLine|name=Coins|quantity=100|rarity=1/100}}
"""
    table = drops_wikitext.parse_all_drop_tables(source)[0]
    exported = drops_tables.build_table_json(
        drops_tables.build_table_spec("Test", table, ITEMS)
    )
    row = next(row for row in exported["entries"] if row.get("pre_roll"))
    assert [row["weight"], row["out_of"]] == [1, 350]
    assert row["rarity"] == 0.0028571
    assert exported["main_max_roll"] == 100


def test_unresolved_pre_roll_does_not_receive_an_invented_denominator():
    source = """{{Infobox Monster|id=1}}
==Drops==
===Pre-roll===
{{DropsLine|name=Rune full helm|quantity=1|rarity=Unpublished}}
===Other===
{{DropsLine|name=Coins|quantity=100|rarity=1/100}}
"""
    table = drops_wikitext.parse_all_drop_tables(source)[0]
    exported = drops_tables.build_table_json(
        drops_tables.build_table_spec("Test", table, ITEMS)
    )
    assert not any(row.get("pre_roll") for row in exported["entries"])


def test_cached_thermy_occult_pre_roll_exports_its_source_rate():
    import json
    from pathlib import Path

    pages = json.loads(
        (
            Path(__file__).parents[1] / "data/monsters/monsters-wiki-page-text.json"
        ).read_text(encoding="utf-8")
    )
    items = drops_tables.ItemIdLookup([FakeItem(12002, "Occult necklace")])
    table = drops_wikitext.parse_all_drop_tables(pages["Thermonuclear smoke devil"])[0]
    exported = drops_tables.build_table_json(
        drops_tables.build_table_spec("Thermonuclear_smoke_devil", table, items)
    )
    row = next(row for row in exported["entries"] if row.get("item_id") == 12002)
    assert row["pre_roll"] is True
    assert [row["weight"], row["out_of"]] == [1, 350]


def test_explicit_postquest_table_keeps_the_quest_npc_as_an_empty_mapping():
    source = """{{Infobox Monster|id1=1|version1=Post-quest|id2=2|version2=Quest}}
==Drops==
===Other===
{{DropsTableHead|dropversion=Post-quest}}
{{DropsLine|name=Coins|quantity=100|rarity=1/100}}
{{DropsTableBottom}}
"""
    table = drops_wikitext.parse_all_drop_tables(source)[0]
    assert table.npc_ids == [1]
    spec = drops_tables.build_table_spec("Test", table, ITEMS)
    dump = drops_tables.NpcDropsAggregator()
    dump.add(spec)
    assert dump.npcs[1]["tables"] == ["test"]
    assert dump.npcs[2]["tables"] == []


def test_cached_postquest_mapping_follows_source_versions_and_cache_ids():
    import json
    from pathlib import Path
    from osrsreboxed import items_api

    root = Path(__file__).parents[1]
    pages = json.loads(
        (root / "data/monsters/monsters-wiki-page-text.json").read_text(
            encoding="utf-8"
        )
    )
    cache = json.loads(
        (root / "data/monsters/monsters-cache-data.json").read_text(encoding="utf-8")
    )
    assert [
        (cache[str(i)]["name"], cache[str(i)]["combatLevel"]) for i in [13685, 13686]
    ] == [("Amoxliatl", 263), ("Amoxliatl", 226)]
    items = drops_tables.ItemIdLookup(items_api.load())
    dump = drops_tables.NpcDropsAggregator()
    for title in ["Amoxliatl", "Vorkath"]:
        for table in drops_wikitext.parse_all_drop_tables(pages[title]):
            dump.add(drops_tables.build_table_spec(title, table, items))
    assert dump.npcs[13685]["tables"] == ["amoxliatl"]
    for npc_id in [13686, 8058, 8060]:
        assert dump.npcs[npc_id]["tables"] == []
    for npc_id in [8059, 8061]:
        assert dump.npcs[npc_id]["tables"] == ["vorkath"]


def test_regular_variants_still_inherit_tables_without_uniform_postquest_headers():
    import json
    from pathlib import Path

    pages = json.loads(
        (
            Path(__file__).parents[1] / "data/monsters/monsters-wiki-page-text.json"
        ).read_text(encoding="utf-8")
    )
    for title, expected in [
        ("Crocodile", {11582}),
        ("Moss giant", {2090, 2091, 2092, 2093, 7262, 14422}),
    ]:
        actual = {
            npc_id
            for table in drops_wikitext.parse_all_drop_tables(pages[title])
            for npc_id in table.npc_ids
        }
        assert expected <= actual


@pytest.mark.parametrize(
    "rate,expected",
    [
        ("1/181.1", [10, 1811]),
        ("1/360.72", [100, 36072]),
        ("1/1800.72", [100, 180072]),
        ("0.5/100", [5, 1000]),
        ("4/540", [4, 540]),
        ("0/350", [0, 350]),
        ("350/350", [350, 350]),
    ],
)
def test_pre_roll_exports_exact_source_ratio_without_reducing_pool_slots(
    rate, expected
):
    source = (
        "{{Infobox Monster|id=1}}\n==Drops==\n===Pre-roll===\n"
        "{{DropsLine|name=Rune full helm|quantity=1|rarity=" + rate + "}}"
    )
    table = drops_wikitext.parse_all_drop_tables(source)[0]
    exported = drops_tables.build_table_json(
        drops_tables.build_table_spec("Test", table, ITEMS)
    )
    row = exported["entries"][0]
    assert [row["weight"], row["out_of"]] == expected
    assert row["pre_roll"] is True


@pytest.mark.parametrize(
    "rate, expected",
    [("1/181.1", [10, 1811]), ("4/540", [4, 540]), ("1/0", None), ("351/350", None)],
)
def test_mixed_denominator_pre_rolls_keep_exact_and_invalid_source_rates(
    rate, expected
):
    source = (
        "{{Infobox Monster|id=1}}\n==Drops==\n===Pre-roll===\n"
        "{{DropsLine|name=Rune full helm|quantity=1|rarity=1/100}}\n"
        "{{DropsLine|name=Draconic visage|quantity=1|rarity=1/100}}\n"
        "{{DropsLine|name=Coins|quantity=17|rarity=" + rate + "}}"
    )
    parsed = drops_wikitext.parse_all_drop_tables(source)[0]
    row = next(
        row
        for row in drops_tables.build_table_json(
            drops_tables.build_table_spec("Test", parsed, ITEMS)
        )["entries"]
        if row.get("name") == "Coins"
    )
    assert row["pre_roll"] is True
    assert row["separate_roll"] is True
    assert row["quantity"] == [17, 17]
    if expected is not None:
        assert [row["weight"], row["out_of"]] == expected
    else:
        assert row["rarity_raw"] == rate
        assert "out_of" not in row
        assert "rarity" not in row


@pytest.mark.parametrize("rate", ["1/0", "351/350"])
def test_invalid_pre_roll_probability_stays_raw_and_unexecutable(rate):
    source = (
        "{{Infobox Monster|id=1}}\n==Drops==\n===Pre-roll===\n"
        "{{DropsLine|name=Rune full helm|quantity=1|rarity=" + rate + "}}"
    )
    table = drops_wikitext.parse_all_drop_tables(source)[0]
    row = drops_tables.build_table_json(
        drops_tables.build_table_spec("Test", table, ITEMS)
    )["entries"][0]
    assert row["rarity_raw"] == rate
    assert "out_of" not in row
    assert "rarity" not in row


@pytest.mark.parametrize(
    "rate, expected",
    [("1/181.1", [10, 1811]), ("4/540", [4, 540]), ("1/0", None), ("351/350", None)],
)
def test_mixed_denominator_pre_rolls_keep_exact_and_invalid_source_rates(
    rate, expected
):
    source = (
        "{{Infobox Monster|id=1}}\n==Drops==\n===Pre-roll===\n"
        "{{DropsLine|name=Rune full helm|quantity=1|rarity=1/100}}\n"
        "{{DropsLine|name=Draconic visage|quantity=1|rarity=1/100}}\n"
        "{{DropsLine|name=Coins|quantity=17|rarity=" + rate + "}}"
    )
    parsed = drops_wikitext.parse_all_drop_tables(source)[0]
    row = next(
        row
        for row in drops_tables.build_table_json(
            drops_tables.build_table_spec("Test", parsed, ITEMS)
        )["entries"]
        if row.get("name") == "Coins"
    )
    assert row["pre_roll"] is True
    assert row["separate_roll"] is True
    assert row["quantity"] == [17, 17]
    if expected is not None:
        assert [row["weight"], row["out_of"]] == expected
    else:
        assert row["rarity_raw"] == rate
        assert "out_of" not in row
        assert "rarity" not in row


WIKITEXT = """
{{Infobox Monster
|id1 = 123,124
|version1 = Normal
}}

==Drops==
===100%===
{{DropsLine|name=Bones|quantity=1|rarity=Always}}

===Weapons and armour===
{{DropsLine|name=Rune full helm|quantity=1|rarity=3/128}}
{{DropsLine|name=Coins|quantity=100-200|rarity=1/128}}
{{DropsLine|name=Nothing|rarity=123/128}}
{{RareDropTable|1/128}}
{{DropsLine|name=Bird nest (egg)#Blue egg|quantity=1|rarity=Common}}

===Tertiary===
{{DropsLine|name=Draconic visage|quantity=1|rarity=1/{{#expr:5000/(1)}}
|raritynotes=Only dropped in [[Wilderness|the Wilderness]].}}

==Other==
"""


def _table():
    tables = drops_wikitext.parse_all_drop_tables(WIKITEXT)
    assert len(tables) == 1
    return drops_tables.build_table_json(
        drops_tables.build_table_spec("Test_monster", tables[0], ITEMS)
    )


def test_npc_ids_come_from_the_infobox():
    """Both IDs on the infobox roll the page's single drop table."""
    tables = drops_wikitext.parse_all_drop_tables(WIKITEXT)
    assert tables[0].npc_ids == [123, 124]


def test_multi_infobox_pages_merge_bare_and_versioned_ids():
    """A page whose infoboxes mix id styles still yields every id."""
    wikitext = (
        "{{Infobox Monster|version1=1|id1=100|version2=2|id2=101}}\n"
        "{{Infobox Monster|id=102}}\n"
        "==Drops==\n"
        "{{DropsLine|name=Bones|quantity=1|rarity=Always}}\n"
    )
    tables = drops_wikitext.parse_all_drop_tables(wikitext)
    assert tables[0].npc_ids == [100, 101, 102]


OUTLAW_MULTI_INFOBOX = """{{Multi Infobox
|text1 = Ranger
|item1 =
{{Infobox Monster
|version1 = Before confrontation
|version2 = During confrontation
|name = Outlaw
|dropversion = Ranger
|id1 = 16835,16836
|id2 = 16837
}}
|text2 = Mage
|item2 =
{{Infobox Monster
|version1 = Before confrontation
|version2 = During confrontation
|name = Outlaw
|dropversion = Mage
|id1 = 16839
|id2 = 16840
}}
|text3 = Warrior
|item3 =
{{Infobox Monster
|version1 = Before confrontation
|version2 = During confrontation
|name = Outlaw
|dropversion = Warrior
|id1 = 16842
|id2 = 16843
}}
}}
==Fight overview==
===The ranger===
The ranger is weak to stab attacks.

==Drops==
===The ranger===
{{DropsTableHead|dropversion=Ranger}}
{{DropsLine|name=Bones|quantity=1|rarity=Always}}
{{DropsLine|name=Shortbow|quantity=1|rarity=Always}}
{{DropsLine|name=Bronze arrow|quantity=80|rarity=Always}}
{{DropsTableBottom}}

===The mage===
{{DropsTableHead|dropversion=Mage}}
{{DropsLine|name=Bones|quantity=1|rarity=Always}}
{{DropsLine|name=Staff|quantity=1|rarity=Always}}
{{DropsLine|name=Air rune|quantity=80|rarity=Always}}
{{DropsLine|name=Mind rune|quantity=80|rarity=Always}}
{{DropsTableBottom}}

===The warrior===
{{DropsTableHead|dropversion=Warrior}}
{{DropsLine|name=Bones|quantity=1|rarity=Always}}
{{DropsLine|name=Iron kiteshield|quantity=1|rarity=Always}}
{{DropsLine|name=Iron scimitar|quantity=1|rarity=Always}}
{{DropsTableBottom}}

==Dialogue==
"""


def test_multi_infobox_unnumbered_dropversions_split_the_drops():
    """Each infobox's unnumbered ``dropversion`` is a declared drop version.

    Trimmed from Outlaw (Mudfoot's Big Adventure): three monster infoboxes
    each give one ``dropversion`` and their own ``id1``/``id2``, and the drops
    section has one subsection per outlaw.
    """
    assert drops_wikitext.parse_drop_version_names(OUTLAW_MULTI_INFOBOX) == [
        "Ranger",
        "Mage",
        "Warrior",
    ]
    tables = drops_wikitext.parse_all_drop_tables(OUTLAW_MULTI_INFOBOX)
    assert [
        (table.drop_variant, table.npc_ids, [drop.name for drop in table.drops])
        for table in tables
    ] == [
        ("The ranger", [16835, 16836, 16837], ["Bones", "Shortbow", "Bronze arrow"]),
        ("The mage", [16839, 16840], ["Bones", "Staff", "Air rune", "Mind rune"]),
        (
            "The warrior",
            [16842, 16843],
            ["Bones", "Iron kiteshield", "Iron scimitar"],
        ),
    ]

    dump = drops_tables.NpcDropsAggregator()
    for table in tables:
        dump.add(drops_tables.build_table_spec("Outlaw", table, ITEMS))
    bindings = {npc_id: dump.npcs[npc_id]["tables"] for npc_id in sorted(dump.npcs)}
    ranger, mage, warrior = (
        ["outlaw_drop_table_the_ranger"],
        ["outlaw_drop_table_the_mage"],
        ["outlaw_drop_table_the_warrior"],
    )
    assert bindings == {
        16835: ranger,
        16836: ranger,
        16837: ranger,
        16839: mage,
        16840: mage,
        16842: warrior,
        16843: warrior,
    }


def test_single_infobox_unnumbered_dropversion_keeps_the_drops_whole():
    """A lone unnumbered ``dropversion`` declares no variants to split on."""
    wikitext = (
        "{{Infobox Monster|dropversion=Ranger|id1=1|id2=2}}\n"
        "==Drops==\n"
        "===The ranger===\n"
        "{{DropsLine|name=Bones|quantity=1|rarity=Always}}\n"
        "===Ranger tertiary===\n"
        "{{DropsLine|name=Shortbow|quantity=1|rarity=1/128}}\n"
    )
    assert drops_wikitext.parse_drop_version_names(wikitext) == []
    tables = drops_wikitext.parse_all_drop_tables(wikitext)
    assert len(tables) == 1
    assert tables[0].npc_ids == [1, 2]


def test_table_identity():
    """Table naming follows the wiki page, not the npc."""
    table = _table()
    assert table["table_id"] == "test_monster"
    assert table["table_name"] == "Test monster Drops"
    assert table["wiki_page"] == "Test monster"
    assert table["label"] == "Drops"


def test_guaranteed_drop_has_no_rate():
    """A 100% drop is exported as always, with no weight or roll."""
    entry = _table()["entries"][0]
    assert entry["item_id"] == 526
    assert entry["always"] is True
    assert "weight" not in entry and "out_of" not in entry


def test_main_table_weights_share_one_denominator():
    """Every main table drop is weighted against the same pool."""
    table = _table()
    assert table["main_max_roll"] == 128
    entries = [e for e in table["entries"] if e.get("out_of") == 128]
    assert [e.get("name") for e in entries] == [
        "Rune full helm",
        "Coins",
        None,  # the Nothing roll
        None,  # the rare drop table access
    ]
    assert entries[0]["weight"] == 3
    assert entries[0]["rarity"] == 0.0234375
    assert entries[1]["quantity"] == [100, 200]
    assert entries[2]["nothing"] is True
    assert entries[3]["shared_table"] == "rareDrop"


def test_item_ids_prefer_the_wiki_name():
    """ "Coins" is four items; the one the wiki links to wins."""
    coins = [e for e in _table()["entries"] if e.get("name") == "Coins"][0]
    assert coins["item_id"] == 995


def test_version_anchors_resolve_to_the_right_item():
    """``Bird nest (egg)#Blue egg`` is the blue egg item, not the base nest."""
    nest = [
        e for e in _table()["entries"] if e.get("name", "").startswith("Bird nest")
    ][0]
    assert nest["item_id"] == 5072
    # A word rarity is a convention, not wiki data, so it is flagged.
    assert nest["assumed_rarity"] is True
    # Its 1/8 rate is not the table pool, so it rolls separately.
    assert nest["separate_roll"] is True
    assert nest["out_of"] == 8


def test_tertiary_rate_is_evaluated_and_annotated():
    """Wiki arithmetic resolves to a rate, and footnotes travel with the drop."""
    tertiary = _table()["tertiary"][0]
    assert tertiary["item_id"] == 11286
    assert tertiary["out_of"] == 5000
    assert tertiary["notes"] == ["Only dropped in the Wilderness."]


def test_expression_evaluation_rejects_non_arithmetic():
    """The expression evaluator only ever evaluates arithmetic."""
    assert drops_wikitext.evaluate_expression("2000/(1999/2000) round 1") == "2001"
    assert drops_wikitext.evaluate_expression("__import__('os')") is None


def test_a_row_beside_a_seed_table_is_kept():
    """A row under Seeds beside the shared seed table is a drop of its own: "limpwurt
    seeds are dropped separately" (nechryael)."""
    wikitext = """{{Infobox Monster\n|id1 = 1\n}}\n==Drops==\n"""
    wikitext += "===Seeds===\n{{GeneralSeedDropTableInfo|18/128}}\n"
    wikitext += "{{DropsLine|name=Coins|quantity=1|rarity=1/128}}\n"
    table = drops_wikitext.parse_all_drop_tables(wikitext)[0]
    exported = drops_tables.build_table_json(
        drops_tables.build_table_spec("Test_monster", table, ITEMS)
    )
    assert [
        (e.get("shared_table") or e["name"], e["weight"], e["out_of"])
        for e in exported["entries"]
    ] == [("Coins", 1, 128), ("seed", 18, 128)]


def test_cached_variant_pages_keep_npc_ids_separate():
    import json
    from pathlib import Path

    pages = json.loads(
        (
            Path(__file__).parents[1] / "data/monsters/monsters-wiki-page-text.json"
        ).read_text()
    )
    expected = {
        "Rogue": {"Level 15 drops": {526}, "Level 135 drops": {6603}},
        "Giant rat": {
            "Level 3 and 6 drops": set(range(2856, 2865)),
            "Level 26 drops": {2510, 2511, 2512},
        },
        "Skeleton": {
            "Drops (Plain)": {
                71,
                72,
                73,
                75,
                76,
                78,
                79,
                80,
                81,
                83,
                14426,
                14427,
                14428,
            },
            "Drops (Unarmed)": {70, 74},
            "Drops (Armed)": {77, 82},
        },
        "Rat": {
            "Drops (Regular)": {2854, 2855},
            "Drops (Stronghold of Security)": {2492, 2513},
        },
    }
    for page, mappings in expected.items():
        actual = {
            table.table_name: set(table.npc_ids)
            for table in drops_wikitext.parse_all_drop_tables(pages[page])
        }
        assert actual == mappings, page


def test_variant_matching_uses_whole_words_and_numbers():
    assert not drops_wikitext._heading_matches_drop_version("Unarmed", "Armed")
    assert not drops_wikitext._heading_matches_drop_version("Level 135", "Level 13")


def test_non_guaranteed_rarity_under_guaranteed_heading():
    source = WIKITEXT.replace("rarity=Always", "rarity=Varies")
    table = drops_wikitext.parse_all_drop_tables(source)[0]
    result = drops_tables.build_table_json(
        drops_tables.build_table_spec("Test", table, ITEMS)
    )
    assert not any(entry.get("item_id") == 526 for entry in result["entries"])
    bones = next(entry for entry in result["tertiary"] if entry["item_id"] == 526)
    assert bones["out_of"] == 128
    assert not bones.get("always")


def test_named_exceptions_and_level_ranges():
    import json
    from pathlib import Path

    pages = json.loads(
        (
            Path(__file__).parents[1] / "data/monsters/monsters-wiki-page-text.json"
        ).read_text()
    )
    for page in (
        "Highwayman",
        "Hobgoblin",
        "Tortoise",
        "Possessed pickaxe",
        "Lesser demon",
        "Zombie (Tarn's Lair)",
    ):
        tables = drops_wikitext.parse_all_drop_tables(pages[page])
        seen = set()
        for table in tables:
            assert table.npc_ids, (page, table.table_name)
            assert not seen.intersection(table.npc_ids), page
            seen.update(table.npc_ids)
    lesser = drops_wikitext.parse_all_drop_tables(pages["Lesser demon"])
    assert set(lesser[1].npc_ids) == {7865, 7866, 7867}
    zombies = drops_wikitext.parse_all_drop_tables(pages["Zombie (Tarn's Lair)"])
    assert zombies[0].npc_ids == list(range(6449, 6454))
    assert zombies[1].npc_ids == list(range(6454, 6460))


def test_noted_drops_are_flagged():
    """A wiki quantity ending in ``(noted)`` keeps its range and exports ``noted``."""
    page = """
{{Infobox Monster
|id1 = 125
}}

==Drops==
===Other===
{{DropsLine|name=Coins|quantity=100-200 (noted)|rarity=1/2}}
{{DropsLine|name=Bones|quantity=5|rarity=1/2}}
"""
    tables = drops_wikitext.parse_all_drop_tables(page)
    table = drops_tables.build_table_json(
        drops_tables.build_table_spec("Noted_monster", tables[0], ITEMS)
    )
    coins, bones = table["entries"]
    assert coins["quantity"] == [100, 200]
    assert coins["noted"] is True
    assert "quantity_raw" not in coins
    assert "noted" not in bones


def test_drop_source_loader_excludes_obsolete_titles_not_shared_npc_ids(
    tmp_path, monkeypatch
):
    import json
    import config
    from scripts.drops.update import load_monster_wikitext

    # An incremental cache can retain the pre-rename page before the current one.
    # Separate current encounters must survive even when they share NPC IDs.
    pages = {
        "Shellbane Gryphon": WIKITEXT,
        "Shellbane gryphon": WIKITEXT,
        "Shellbane gryphon (Troubled Tortugans)": WIKITEXT,
    }
    current = {title: "2026-08-24T15:07:44Z" for title in list(pages)[1:]}
    (tmp_path / "monsters-wiki-page-text.json").write_text(json.dumps(pages))
    (tmp_path / "monsters-wiki-page-titles.json").write_text(json.dumps(current))
    monkeypatch.setattr(config, "DATA_MONSTERS_PATH", tmp_path)
    assert load_monster_wikitext() == {title: pages[title] for title in current}


def test_drop_source_loader_requires_nonempty_current_listing(tmp_path, monkeypatch):
    import json
    import pytest
    import config
    from scripts.drops.update import load_monster_wikitext

    (tmp_path / "monsters-wiki-page-text.json").write_text(
        json.dumps({"Old": WIKITEXT})
    )
    monkeypatch.setattr(config, "DATA_MONSTERS_PATH", tmp_path)
    with pytest.raises(SystemExit, match="monsters-wiki-page-titles.json"):
        load_monster_wikitext()
    (tmp_path / "monsters-wiki-page-titles.json").write_text("{}")
    with pytest.raises(SystemExit, match="empty"):
        load_monster_wikitext()


def test_cached_goblin_energy_potions_roll_in_the_main_pool():
    """The goblin page was cached mid-edit, with its energy potions as "Common":
    three independent 1/8 rolls, so a third of kills dropped one or more
    (RSPSApp/tsps#1706). The current page has them in the 128 pool."""
    import json
    from pathlib import Path

    pages = json.loads(
        (
            Path(__file__).parents[1] / "data/monsters/monsters-wiki-page-text.json"
        ).read_text(encoding="utf-8")
    )
    items = drops_tables.ItemIdLookup(
        [
            FakeItem(3008, "Energy potion(4)"),
            FakeItem(3010, "Energy potion(3)"),
            FakeItem(3012, "Energy potion(2)"),
            FakeItem(3014, "Energy potion(1)"),
        ]
    )
    expected = {
        "Drop table 1": {3010: (3, 128), 3008: (3, 128)},
        "Drop table 2": {3012: (13, 128)},
    }
    tables = drops_wikitext.parse_all_drop_tables(pages["Goblin"])
    for table in tables:
        spec = drops_tables.build_table_spec("Goblin", table, items)
        exported = drops_tables.build_table_json(spec)
        potions = {
            row["item_id"]: (row["weight"], row["out_of"])
            for row in exported["entries"]
            if row.get("item_id") in (3008, 3010, 3012, 3014)
        }
        assert potions == expected[table.table_name]
        assert not any(
            row.get("separate_roll")
            for row in exported["entries"]
            if row.get("item_id") in potions
        )
        assert drops_tables.stacked_assumed_rolls(spec.separate_rolls) == []


def test_several_word_rarity_rows_in_one_section_are_flagged():
    source = """{{Infobox Monster|id=1}}
==Drops==
===Other===
{{DropsLine|name=Coins|quantity=100|rarity=100/128}}
{{DropsLine|name=Coins|quantity=5|rarity=20/128}}
{{DropsLine|name=Draconic visage|quantity=1|rarity=1/128}}
{{DropsLine|name=Bones|quantity=1|rarity=Common}}
{{DropsLine|name=Rune full helm|quantity=1|rarity=Common}}
"""
    table = drops_wikitext.parse_all_drop_tables(source)[0]
    spec = drops_tables.build_table_spec("Test", table, ITEMS)
    stacked = drops_tables.stacked_assumed_rolls(spec.separate_rolls)
    assert [[entry.name for entry in roll.entries] for roll in stacked] == [
        ["Bones", "Rune full helm"]
    ]


def _cached_page_tables(page, items=None):
    import json
    from pathlib import Path

    pages = json.loads(
        (
            Path(__file__).parents[1] / "data/monsters/monsters-wiki-page-text.json"
        ).read_text(encoding="utf-8")
    )
    return [
        drops_tables.build_table_json(
            drops_tables.build_table_spec(page, table, items or ITEMS)
        )
        for table in drops_wikitext.parse_all_drop_tables(pages[page])
    ]


def test_cached_lizardmen_roll_the_uncommon_seed_table():
    """{{UncommonSeedDropLines}} was dropped without a warning, so a lizardman
    killed six times dropping only bones was likely (RSPSApp/tsps#1952). The
    Wiki's level 53, level 62 and brute tables roll it at 15/87, 15/78, 15/67."""
    accesses = {
        (table["label"], row["weight"], row["out_of"])
        for page in ("Lizardman", "Lizardman brute")
        for table in _cached_page_tables(page)
        for row in table["entries"]
        if row.get("shared_table") == "uncommonSeed"
    }
    assert accesses == {
        ("Level 53 drops", 15, 87),
        ("Level 62 drops", 15, 78),
        ("Drops", 15, 67),
    }


def test_uncommon_seed_table_lines_are_a_shared_access_not_rows():
    wikitext = """{{Infobox Monster\n|id1 = 1\n}}\n==Drops==\n"""
    wikitext += "===Seeds===\n{{UncommonSeedDropTableInfo|35/128}}\n"
    wikitext += "{{UncommonSeedDropLines|35/128|f2p=yes}}\n"
    table = drops_wikitext.parse_all_drop_tables(wikitext)[0]
    exported = drops_tables.build_table_json(
        drops_tables.build_table_spec("Test_monster", table, ITEMS)
    )
    assert [
        (e.get("shared_table"), e.get("weight"), e.get("out_of"))
        for e in exported["entries"]
    ] == [("uncommonSeed", 35, 128)]


def test_uncommon_seed_table_is_exported_from_the_drop_table_page():
    from scripts.drops.update import load_shared_table_wikitext

    shared = drops_tables.export_shared_subtables(load_shared_table_wikitext(), ITEMS)
    seeds = shared["uncommonSeed"]
    assert seeds["wiki_label"] == "uncommon seed drop table"
    assert seeds["entries"][0]["rarity_raw"] == "137/1048"


def test_members_world_rate_replaces_the_free_to_play_rate():
    """The dump describes members worlds: "Drop rate is decreased to 8/128 in
    [[members]] worlds" with altrarity=8/128 rolls 8/128. The moss giant's
    table, its seed roll restored, now fills exactly 128 slots."""
    line = drops_wikitext._parse_drop_line(
        {
            "name": "Coins",
            "quantity": "2",
            "rarity": "11/128",
            "altrarity": "8/128",
            "raritynotes": '<ref group="d">Drop rate is decreased to 8/128 in [[members]] worlds.</ref>',
        },
        "Main",
        "Coins",
        {},
    )
    assert line.rarity == "8/128"
    skeleton = drops_wikitext._parse_drop_line(
        {
            "name": "Coins",
            "quantity": "2",
            "rarity": "29/128",
            "altrarity": "24/128",
            "raritynotes": "<ref group=d>The drop rate decreases to 24/128 on a [[members]] world.</ref>",
        },
        "Main",
        "Coins",
        {},
    )
    assert skeleton.rarity == "24/128"
    unrelated = drops_wikitext._parse_drop_line(
        {
            "name": "Coins",
            "quantity": "2",
            "rarity": "11/128",
            "altrarity": "Never",
            "raritynotes": "<ref group=d>Not dropped in the Forgotten Cemetery.</ref>",
        },
        "Main",
        "Coins",
        {},
    )
    assert unrelated.rarity == "11/128"
    from osrsreboxed import items_api

    (moss_giant,) = [
        t
        for t in _cached_page_tables(
            "Moss giant", drops_tables.ItemIdLookup(items_api.load())
        )
        if t["label"] == "Drops"
    ]
    assert moss_giant["main_max_roll"] == 128
    assert (
        sum(
            e["weight"]
            for e in moss_giant["entries"]
            if "weight" in e and not e.get("separate_roll")
        )
        == 128
    )


def test_cached_manta_ray_keeps_its_other_seed_pools():
    """The manta ray's Seeds section has {{UncommonSeedDropLines}} beside its own
    rare and tree-herb seed rows. The uncommon access must not swallow those rows:
    Yew, Magic and Redwood tree seeds come only from them (RSPSApp/tsps#1982)."""
    from osrsreboxed import items_api

    (manta,) = _cached_page_tables(
        "Manta ray (monster)", drops_tables.ItemIdLookup(items_api.load())
    )
    names = {row.get("name") for row in manta["entries"]}
    assert {"Yew seed", "Magic seed", "Redwood tree seed"} <= names
    assert [
        Fraction(row["weight"], row["out_of"])
        for row in manta["entries"]
        if row.get("shared_table") == "uncommonSeed"
    ] == [Fraction(30, 99)]
    seeds = [row for row in manta["entries"] if row.get("section") == "Seeds" and row.get("item_id")]
    assert len(seeds) == 28


def test_explicit_named_location_notes_apply_to_every_referencing_row():
    """HTML refs, Refn and NamedRef preserve conditions without repeating an item name."""
    text = """
{{Infobox Monster|id=123}}
==Drops==
===Other===
{{DropsLine|name=Trading sticks|quantity=1|rarity=1/128|raritynotes=<ref group="d" name="karamja">Only dropped by Hobgoblins on [[Karamja]], in place of the regular coin drops.</ref>}}
{{DropsLine|name=Trading sticks|quantity=5|rarity=12/128|raritynotes=<ref group="d" name="karamja"/>}}
{{DropsLine|name=Iron med helm|quantity=1|rarity=5/128|raritynotes={{Refn|group=d|name=giant|Only dropped by giants on the Giants' Plateau.}}}}
{{DropsLine|name=Steel scimitar|quantity=1|rarity=2/128|raritynotes={{Refn|group=d|name=giant}}}}
{{DropsLine|name=Pyrophosphite|quantity=1|rarity=18/118|raritynotes={{Refn|Only dropped by ancient zygomites on Fossil Island.|group=d|name=island}}}}
{{DropsLine|name=Volcanic ash|quantity=2|rarity=16/590|raritynotes={{NamedRef|island|group=d}}}}
{{DropsLine|name=Coins|quantity=1|rarity=1/128}}
"""
    rows = drops_wikitext.parse_all_drop_tables(text)[0].drops
    assert len(rows) == 7
    for first, reference in ((0, 1), (2, 3), (4, 5)):
        assert rows[first].notes
        assert rows[reference].notes == rows[first].notes
    assert rows[-1].notes == []


def test_cached_zalcano_death_runes_keep_current_source_range():
    from scripts.drops import update

    pages = update.load_monster_wikitext()
    items = drops_tables.ItemIdLookup([FakeItem(560, "Death rune")])
    parsed = drops_wikitext.parse_all_drop_tables(pages["Zalcano"])[0]
    table = drops_tables.build_table_json(
        drops_tables.build_table_spec("Zalcano", parsed, items)
    )
    row = next(row for row in table["entries"] if row.get("item_id") == 560)
    assert row["quantity"] == [201, 1046]
    assert row["weight"] == 1
    assert row["out_of"] == table["main_max_roll"] == 36


def _cached_unique_templates(*names):
    """Cached ``Template:Uniques/<name>`` wikitext from the committed input."""
    import json
    from pathlib import Path

    cache = json.loads(
        (
            Path(__file__).parents[1]
            / "data/drops/unique-templates-wiki-page-text.json"
        ).read_text(encoding="utf-8")
    )
    return {name: cache[f"Template:Uniques/{name}"] for name in names}


def test_unique_drop_templates_are_expanded_before_parsing():
    """Corp's sigils live in ``{{Uniques/Corporeal Beast}}``, not inline rows."""
    import json
    from pathlib import Path

    pages = json.loads(
        (
            Path(__file__).parents[1] / "data/monsters/monsters-wiki-page-text.json"
        ).read_text(encoding="utf-8")
    )
    page = pages["Corporeal Beast"]
    templates = _cached_unique_templates("Corporeal Beast")
    assert drops_wikitext.unique_template_titles(page) == ["Corporeal Beast"]
    assert drops_wikitext.unique_template_titles(page)[0] in templates

    with pytest.raises(ValueError, match="Uniques/Corporeal Beast"):
        drops_wikitext.parse_all_drop_tables(page, unique_templates={})

    table = drops_wikitext.parse_all_drop_tables(
        page, unique_templates=templates
    )[0]
    items = drops_tables.ItemIdLookup(
        [
            FakeItem(12819, "Elysian sigil"),
            FakeItem(12823, "Spectral sigil"),
            FakeItem(12827, "Arcane sigil"),
            FakeItem(4091, "Mystic robe top"),
        ]
    )
    exported = drops_tables.build_table_json(
        drops_tables.build_table_spec("Corporeal_Beast", table, items)
    )
    sigils = {
        row["item_id"]: row
        for row in exported["entries"]
        if row.get("item_id") in (12819, 12823, 12827)
    }
    assert set(sigils) == {12819, 12823, 12827}
    assert all(row["pre_roll"] and row["roll_group"] == "Sigils" for row in sigils.values())
    assert all(
        (row["group_access_weight"], row["group_access_out_of"]) == (1, 585)
        for row in sigils.values()
    )
    assert {item_id: (row["weight"], row["out_of"]) for item_id, row in sigils.items()} == {
        12823: (3, 7),
        12827: (3, 7),
        12819: (1, 7),
    }
    assert sigils[12823]["rarity"] == pytest.approx(1 / 1365)
    assert sigils[12819]["rarity"] == pytest.approx(1 / 4095)
    # The ordinary main table is intact and excludes the conditional group.
    main = [row for row in exported["entries"] if not row.get("pre_roll")]
    assert exported["main_max_roll"] == 512
    assert any(row.get("item_id") == 4091 and row.get("out_of") == 512 for row in main)


def test_adjacent_unique_templates_keep_their_uniques():
    """The same include-only mechanism hides the Lizardman and Vyrewatch uniques."""
    import json
    from pathlib import Path

    pages = json.loads(
        (
            Path(__file__).parents[1] / "data/monsters/monsters-wiki-page-text.json"
        ).read_text(encoding="utf-8")
    )
    templates = _cached_unique_templates("Lizardman shaman", "Vyrewatch Sentinel")
    items = drops_tables.ItemIdLookup(
        [FakeItem(13576, "Dragon warhammer"), FakeItem(24777, "Blood shard")]
    )
    expected = {
        "Lizardman shaman": ("Dragon warhammer", 13576, 3000),
        "Vyrewatch Sentinel": ("Blood shard", 24777, 1500),
    }
    for page, (name, item_id, out_of) in expected.items():
        table = drops_wikitext.parse_all_drop_tables(
            pages[page], unique_templates=templates
        )[0]
        exported = drops_tables.build_table_json(
            drops_tables.build_table_spec(page, table, items)
        )
        row = next(row for row in exported["entries"] if row.get("item_id") == item_id)
        assert row["name"] == name
        assert Fraction(row["weight"], row["out_of"]) == Fraction(1, out_of)


def test_olaf_key_family_is_not_a_guaranteed_ernest_or_cross_key():
    family = "Key (Olaf's Quest)"
    lookup = drops_tables.ItemIdLookup(
        [
            FakeItem(275, "Key", "Key (Ernest the Chicken)"),
            FakeItem(11039, "Key", f"{family} (Cross)"),
            FakeItem(11040, "Key", f"{family} (Square)"),
            FakeItem(526, "Bones"),
        ]
    )
    assert lookup.resolve("Key (Ernest the Chicken)") == 275
    assert lookup.resolve(f"{family}#Cross") == 11039
    assert lookup.resolve(f"{family}#Square") == 11040
    assert lookup.resolve(family) is None

    page = update.load_monster_wikitext()["Skeleton fremennik"]
    (parsed,) = drops_wikitext.parse_all_drop_tables(page)
    assert parsed.npc_ids == list(range(4491, 4500))
    spec = drops_tables.build_table_spec("Skeleton_fremennik", parsed, lookup)
    assert family in spec.unresolved_items
    assert [entry.item_id for entry in spec.guaranteed] == [526]


def test_reviewed_drop_version_anchor_is_the_source_version1():
    """The reviewed Giantsoul and Lithic sceptre anchors match their pages' version 1."""
    import json
    from pathlib import Path

    item_pages = json.loads(
        (
            Path(__file__).parents[1] / "data/items/items-wiki-page-text.json"
        ).read_text(encoding="utf-8")
    )
    source = item_pages["Giantsoul amulet"]
    assert "|version1 = Uncharged" in source
    assert "|name1 = Giantsoul amulet (uncharged)" in source
    assert "|id1 = 30637" in source
    lithic = item_pages["Lithic sceptre"]
    assert "|version1 = Uncharged" in lithic
    assert "|name1 = Lithic sceptre (uncharged)" in lithic
    assert "|id1 = 33257" in lithic
    assert update.REVIEWED_DROP_VERSIONS == {
        "Giantsoul amulet": "Uncharged",
        "Lithic sceptre": "Uncharged",
    }

    items = [
        FakeItem(
            30637,
            "Giantsoul amulet (uncharged)",
            "Giantsoul amulet (Uncharged)",
            wiki_url="https://oldschool.runescape.wiki/w/Giantsoul_amulet#Uncharged",
        ),
        FakeItem(
            30638,
            "Giantsoul amulet",
            "Giantsoul amulet (Charged)",
            wiki_url="https://oldschool.runescape.wiki/w/Giantsoul_amulet#Charged",
        ),
        # A drop that names a later variant keeps the existing plain-name match.
        FakeItem(
            6667,
            "Empty fishbowl",
            "Fishbowl (Empty)",
            wiki_url="https://oldschool.runescape.wiki/w/Fishbowl#Empty",
        ),
        FakeItem(
            6668,
            "Fishbowl",
            "Fishbowl (Water)",
            wiki_url="https://oldschool.runescape.wiki/w/Fishbowl#Water",
        ),
    ]
    dropped = update.load_drop_version_items(items)
    assert dropped == {"Giantsoul amulet": 30637}

    lookup = drops_tables.ItemIdLookup(items, dropped)
    assert lookup.resolve("Giantsoul amulet") == 30637
    assert lookup.resolve("Giantsoul amulet (charged)") == 30638
    assert lookup.resolve("Fishbowl") == 6668


def _rolls_of(source, name="Test"):
    parsed = drops_wikitext.parse_all_drop_tables(source)[0]
    table = drops_tables.build_table_json(drops_tables.build_table_spec(name, parsed, ITEMS))
    return table.get("rolls")


ACCESS_SOURCE = """
{{Infobox Monster|id=1}}
==Drops==
===Weapons===
{{DropsTableHead}}
{{DropsLine|name=Coins|quantity=8|rarity=24/128|rolls=3}}
{{DropsTableBottom}}
===Herbs===
{{HerbDropTableInfo|46/128|override=There is a 46/128 chance of rolling the [[herb drop table]].}}
{{DropsTableHead}}
{{HerbDropLines|46/128|1-3|rolls=3}}
{{DropsTableBottom}}
===Tertiary===
{{DropsLine|name=Draconic visage|quantity=1|rarity=1/500}}
"""


def test_an_access_takes_its_roll_count_from_the_sibling_lines_template():
    # The *DropTableInfo template states the chance but has no rolls; the page writes rolls=3 on the *DropLines.
    parsed = drops_wikitext.parse_all_drop_tables(ACCESS_SOURCE)[0]
    assert [(a.table_key, a.rolls) for a in parsed.subtable_accesses] == [("herb", 3)]
    assert _rolls_of(ACCESS_SOURCE) == 3


def test_an_explicit_rolls_on_the_access_template_wins_over_its_sibling():
    source = ACCESS_SOURCE.replace(
        "[[herb drop table]].}}", "[[herb drop table]].|rolls=2}}"
    )
    parsed = drops_wikitext.parse_all_drop_tables(source)[0]
    assert [(a.table_key, a.rolls) for a in parsed.subtable_accesses] == [("herb", 2)]
    # main rows say 3, the access says 2: mixed, so no table-wide count.
    assert _rolls_of(source) is None


def test_an_access_without_a_rolls_count_anywhere_keeps_the_table_unrepeated():
    source = ACCESS_SOURCE.replace("{{HerbDropLines|46/128|1-3|rolls=3}}", "{{HerbDropLines|46/128|1-3}}")
    assert _rolls_of(source) is None


def test_mixed_main_row_counts_still_export_no_table_roll_count():
    source = ACCESS_SOURCE.replace(
        "{{DropsLine|name=Coins|quantity=8|rarity=24/128|rolls=3}}",
        "{{DropsLine|name=Coins|quantity=8|rarity=24/128|rolls=3}}\n{{DropsLine|name=Bones|quantity=1|rarity=5/128}}",
    )
    assert _rolls_of(source) is None


@pytest.mark.parametrize(
    "page, expected",
    [
        ("Repugnant spectre", 3),
        ("Nechryarch", 3),
        ("Guardian Drake", 3),
        # Its page's gem access carries rolls=3 in the current cache, like its main rows.
        ("Mutated Tortoise", 3),
        ("Chasm Crawler", 3),
        # The page states 9 rolls ("had it been possible to kill ... would have provided 9 rolls"); the NPC has
        # no spawn, so it never fires. Exported as the page says, not excluded by name.
        ("Bloodthirst rockslug", 9),
        # Its "Bloodthirsty" rows roll once, beside nine rolls of the spectre's table.
        ("Bloodthirsty Repugnant spectre", 9),
    ],
)
def test_cached_pages_export_the_roll_count_their_wiki_rows_share(page, expected):
    pages = update.load_monster_wikitext()
    unique = update.load_unique_template_wikitext(
        sorted(drops_wikitext.unique_template_titles(pages[page]))
    )
    tables = drops_wikitext.parse_all_drop_tables(pages[page], unique_templates=unique)
    assert tables and all((t.rolls if t.rolls > 1 else None) == expected for t in tables)


PRE_ROLL_ONCE_SOURCE = """{{Infobox Monster|id=1}}
==Drops==
===100%===
{{DropsLine|name=Bones|quantity=1|rarity=Always}}
===Pre-roll===
{{DropsTableHead}}
{{DropsLine|name=Rune full helm|quantity=1|rarity=1/5}}
{{DropsTableBottom}}
===Other===
{{DropsLine|name=Coins|quantity=8|rarity=24/128|rolls=3}}
{{DropsLine|name=Nothing|rarity=102/128|rolls=3}}
{{GemDropTable|2/128|rolls=3}}
===Tertiary===
{{DropsLine|name=Draconic visage|quantity=1|rarity=1/500}}
"""


def _export(source, name="Test"):
    parsed = drops_wikitext.parse_all_drop_tables(source)[0]
    return drops_tables.build_table_json(drops_tables.build_table_spec(name, parsed, ITEMS))


def test_a_pre_roll_row_without_rolls_is_rolled_once_beside_a_repeated_table():
    table = _export(PRE_ROLL_ONCE_SOURCE)
    assert table["rolls"] == 3
    pre = next(row for row in table["entries"] if row.get("pre_roll"))
    assert pre["once_per_kill"] is True
    assert not any(
        row.get("once_per_kill") for row in table["entries"] if not row.get("pre_roll")
    )
    assert table["tertiary"][0]["out_of"] == 500


def test_a_pre_roll_row_with_the_tables_rolls_is_repeated_not_flagged():
    # Marble gargoyle: "Granite maul ... |rolls=3" is a Pre-roll row the Wiki repeats three times.
    source = PRE_ROLL_ONCE_SOURCE.replace("rarity=1/5}}", "rarity=1/5|rolls=3}}")
    table = _export(source)
    assert table["rolls"] == 3
    assert not any(row.get("once_per_kill") for row in table["entries"])


def test_a_plain_row_without_rolls_still_leaves_the_table_unexported():
    # King kurask's Limpwurt seed row: the page may simply have omitted it, so it is not a once row.
    source = PRE_ROLL_ONCE_SOURCE.replace(
        "{{DropsLine|name=Nothing|rarity=102/128|rolls=3}}",
        "{{DropsLine|name=Nothing|rarity=102/128|rolls=3}}\n{{DropsLine|name=Bones|quantity=1|rarity=3/128}}",
    )
    table = _export(source)
    assert "rolls" not in table
    assert not any(row.get("once_per_kill") for row in table["entries"])


@pytest.mark.parametrize(
    "page, rolls, once_rows",
    [
        ("Blood-starved venator", 3, ["Blood shard"]),
        (
            "Colossal Hydra",
            3,
            [
                "Hydra's eye",
                "Hydra's fang",
                "Hydra's heart",
                "Hydra tail",
                "Dragon thrownaxe",
                "Dragon knife",
            ],
        ),
        (
            "Shadow Wyrm",
            3,
            ["Dragon shortsword", "Dragon harpoon", "Dragon knife", "Dragon thrownaxe"],
        ),
        ("Marble gargoyle", 3, []),
        # The page states "will always roll 3 additional items", so King kurask's Limpwurt seed, which omits rolls, does
        # not make the table mixed: it is a pool row, repeated with the table, and keeps its own count of 1.
        ("Chasm Crawler", 3, []),
        ("King kurask", 3, ["Limpwurt seed"]),
    ],
)
def test_cached_pages_split_repeated_rows_from_once_pre_rolls(page, rolls, once_rows):
    pages = update.load_monster_wikitext()
    unique = update.load_unique_template_wikitext(
        sorted(drops_wikitext.unique_template_titles(pages[page]))
    )
    tables = drops_wikitext.parse_all_drop_tables(pages[page], unique_templates=unique)
    assert [t.rolls for t in tables] == [rolls] * len(tables)
    table = tables[0]
    # The rows the table-wide count does not repeat are exactly the ones named here: Pre-roll rows, and on a page that
    # states its roll count the plain rows beside rows that carry it.
    ones = [d.name for d in table.drops if d.section == "Main" and d.rolls == 1]
    assert ones == once_rows
    plain = [d.name for d in table.drops if d.section == "Main" and d.rolls == 1 and d.subsection.lower() != "pre-roll"]
    assert plain == {"King kurask": ["Limpwurt seed"]}.get(page, [])


SUPERIOR_SOURCE = PRE_ROLL_ONCE_SOURCE.replace(
    "==Drops==\n",
    "==Drops==\n''In addition to 100% drops and tertiary drops, superior slayer monsters will always roll 3 additional items, "
    "of which only 1 roll may be from the superior unique table.''\n",
).replace(
    "{{DropsLine|name=Nothing|rarity=102/128|rolls=3}}",
    "{{DropsLine|name=Nothing|rarity=102/128|rolls=3}}\n{{DropsLine|name=Bones|quantity=1|rarity=3/128}}",
)


def test_a_superior_page_that_states_its_roll_count_repeats_a_row_that_omitted_rolls():
    table = _export(SUPERIOR_SOURCE)
    assert table["rolls"] == 3
    seed = next(row for row in table["entries"] if row.get("name") == "Bones" and not row.get("pre_roll") and row.get("rarity") != "Always")
    assert not seed.get("once_per_kill")
    # The Pre-roll row stays once per kill.
    assert (
        next(row for row in table["entries"] if row.get("pre_roll"))["once_per_kill"]
        is True
    )


def test_the_statement_is_ignored_when_the_explicit_counts_disagree_with_it():
    source = SUPERIOR_SOURCE.replace("roll 3 additional", "roll 2 additional")
    assert "rolls" not in _export(source)


def test_without_the_statement_a_plain_row_still_leaves_the_count_unexported():
    source = SUPERIOR_SOURCE.replace(
        "superior slayer monsters will always roll 3 additional items",
        "monsters drop items",
    )
    assert "rolls" not in _export(source)


SUPERIOR_INDEPENDENT_SOURCE = SUPERIOR_SOURCE.replace(
    "{{DropsLine|name=Bones|quantity=1|rarity=3/128}}",
    "{{DropsLine|name=Bones|quantity=1|rarity=3/128}}\n{{DropsLine|name=Bird nest|quantity=1|rarity=1/729}}",
)


def test_an_independent_row_without_rolls_beside_repeated_rows_is_rolled_once():
    # Chasm crawler's moon key tooth half: its own 1/729 roll, no rolls= while its table repeats three times.
    table = _export(SUPERIOR_INDEPENDENT_SOURCE)
    assert table["rolls"] == 3
    nest = next(row for row in table["entries"] if row.get("name") == "Bird nest")
    assert nest["separate_roll"] is True and nest["once_per_kill"] is True
    bones = next(row for row in table["entries"] if row.get("name") == "Bones" and not row.get("pre_roll") and row.get("rarity") != "Always")
    assert not bones.get("once_per_kill") and not bones.get("separate_roll"), "a pool row is repeated with the table"


def test_an_independent_row_that_carries_the_tables_rolls_is_repeated_not_flagged():
    source = SUPERIOR_INDEPENDENT_SOURCE.replace("rarity=1/729}}", "rarity=1/729|rolls=3}}")
    table = _export(source)
    nest = next(row for row in table["entries"] if row.get("name") == "Bird nest")
    assert nest["separate_roll"] is True and not nest.get("once_per_kill")


def test_herb_roll_counts_are_read_from_the_wikis_roll_once_or_twice_wording():
    """Smoke devil and Turoth state their herb roll distribution as "N/M chance to roll
    once ... twice ... three times"; the numerators are the variant weights."""
    smoke = drops_wikitext._parse_subtable_accesses(
        "{{HerbDropTableInfo|override=There is an 18/128 chance to access the [[herb drop table]]. "
        "This is followed by a 2/3 chance to roll once and a 1/3 chance to roll twice, for an "
        "average of 1.33 rolls.}}{{HerbDropLines|18/128|rolls=1.33}}"
    )
    assert [a.roll_count_weights for a in smoke if a.table_key == "herb"] == [
        [{"rolls": 1, "weight": 2}, {"rolls": 2, "weight": 1}]
    ]
    turoth = drops_wikitext._parse_subtable_accesses(
        "{{HerbDropTableInfo|override=There is a 31/129 chance to access the [[herb drop table]]. "
        "If accessed, it is rolled an average of 1.7 times &ndash; 15/31 chance to roll once, "
        "10/31 to roll twice, and 6/31 to roll three times.}}{{HerbDropLines|31/129|rolls=1.7}}"
    )
    assert [a.roll_count_weights for a in turoth if a.table_key == "herb"] == [
        [
            {"rolls": 1, "weight": 15},
            {"rolls": 2, "weight": 10},
            {"rolls": 3, "weight": 6},
        ]
    ]

    # Dark beast words two separate accesses ("19/128 chance to roll once", "5/128 chance
    # to roll twice"), which is not a distribution after one access.
    dark_beast = drops_wikitext._parse_subtable_accesses(
        "{{HerbDropTableInfo|override=There is a 19/128 chance to roll once on the [[herb drop table]].}}"
        "{{HerbDropTableInfo|override=There is also a separate 5/128 chance to roll twice on the "
        "[[herb drop table]].}}{{HerbDropLines|19/128}}"
    )
    assert all(not a.roll_count_weights for a in dark_beast)


def test_parameterized_included_drop_tables_do_not_vanish():
    source = "{{Infobox Monster|id=7931}}\n{{Family/Drops|combat=15}}"
    templates = {"Family/Drops": """==Drops==
{{#vardefine:A|{{#expr:floor(2200/floor(sqrt({{{combat|135}}})))}}}}
===100%===
{{DropsTableHead}}{{DropsLine|name=Revenant ether|quantity=2-{{#expr:floor(sqrt({{{combat|135}}})+1)*2}}|rarity=Always}}{{DropsTableBottom}}
===Unique===
{{DropsTableHead|dropversion=Off-task}}{{DropsLine|name=Amulet of avarice|quantity=1|rarity=1/{{#expr:{{#var:A}}*2}}}}{{DropsTableBottom}}
{{DropsTableHead|dropversion=On-task}}{{DropsLine|name=Amulet of avarice|quantity=1|rarity=1/{{#var:A}}}}{{DropsTableBottom}}
===Other===
{{DropsTableHead}}{{#ifexpr:{{{combat}}}<132|{{DropsLine|name=Coins|quantity=1|rarity=1/2}}}}
{{#switch:{{PAGENAME}}|Revenant goblin={{DropsLine|name=Goblin champion scroll|quantity=1|rarity=1/5000}}}}
{{DropsTableBottom}}"""}
    tables = drops_wikitext.parse_all_drop_tables(
        source, included_templates=templates, page_title="Revenant goblin"
    )
    assert [t.drop_variant for t in tables] == ["Off-task", "On-task"]
    assert all(t.npc_ids == [7931] for t in tables)
    for table in tables:
        assert {d.name for d in table.drops} == {
            "Revenant ether",
            "Amulet of avarice",
            "Coins",
            "Goblin champion scroll",
        }
        assert (
            next(d for d in table.drops if d.name == "Revenant ether").quantity == "2-8"
        )
    assert (
        next(d for d in tables[0].drops if d.name == "Amulet of avarice").rarity
        == "1/1466"
    )


def test_included_drop_tables_fail_closed_for_missing_or_cyclic_sources():
    for templates in ({}, {"Family/Drops": "{{Family/Drops}}"}):
        with pytest.raises(ValueError):
            drops_wikitext.parse_all_drop_tables(
                "{{Family/Drops}}", included_templates=templates
            )


def test_cached_parameterized_revenant_family_has_real_resolved_drops():
    import json
    import config
    from scripts.drops import included_tables

    templates = json.loads(
        (config.DATA_DROPS_PATH / "included-templates-wiki-page-text.json").read_text()
    )
    templates = {
        name.removeprefix("Template:"): text for name, text in templates.items()
    }
    pages = update.load_monster_wikitext()
    affected = {
        name: text
        for name, text in pages.items()
        if included_tables.template_titles(text or "")
    }
    assert len(affected) >= 12
    for name, text in affected.items():
        parsed = drops_wikitext.parse_all_drop_tables(
            text, included_templates=templates, page_title=name
        )
        if name == "Revenant maledictus":
            assert parsed == []
            continue
        assert [t.drop_variant for t in parsed] == ["Off-task", "On-task"]
        for table in parsed:
            assert len(table.drops) >= 50
            assert len([d for d in table.drops if d.name == "Amulet of avarice"]) == 1
            assert all(
                "{{" not in d.quantity and "{{" not in d.rarity for d in table.drops
            )
            champion = [d.name for d in table.drops if "champion scroll" in d.name]
            assert champion == (
                [name.removeprefix("Revenant ").capitalize() + " champion scroll"]
                if name in ("Revenant imp", "Revenant goblin", "Revenant hobgoblin")
                else []
            )
    goblin = drops_wikitext.parse_all_drop_tables(
        pages["Revenant goblin"],
        included_templates=templates,
        page_title="Revenant goblin",
    )[0]
    assert goblin.npc_ids == [7931]
    assert next(d for d in goblin.drops if d.name == "Revenant ether").quantity == "2-8"
    dragon = drops_wikitext.parse_all_drop_tables(
        pages["Revenant dragon"],
        included_templates=templates,
        page_title="Revenant dragon",
    )[0]
    assert not any(d.name == "Coins" for d in dragon.drops)


def test_included_expression_evaluator_rejects_code_and_unbounded_math():
    from scripts.drops.included_tables import number

    assert number("floor(sqrt(15))") == "3"
    assert number("(15+60)^2") == "5625"
    for expression in ("__import__('os').getcwd()", "2^99999", "1/0", "sqrt(-1)"):
        with pytest.raises((ValueError, ZeroDivisionError)):
            number(expression)


def test_included_drop_interpreter_uses_source_order_and_selected_branches():
    from scripts.drops.included_tables import interpret, expand

    text = (
        "{{#vardefine:x|2}}{{DropsLine|name=A|quantity=1|rarity=1/{{#var:x}}}}"
        "{{#vardefine:x|4}}{{DropsLine|name=B|quantity=1|rarity=1/{{#var:x}}}}"
    )
    rendered = interpret(text, "Test")
    assert "rarity=1/2" in rendered and "rarity=1/4" in rendered
    assert interpret("{{#if:x|yes|no}}", "Test") == "yes"
    assert interpret("{{#switch:a|a|b=yes|#default=no}}", "Test") == "yes"
    assert "{{Family/Drops" not in expand(
        "{{wrapper|{{Family/Drops}}}}", {"Family/Drops": "ok"}
    )
    with pytest.raises(ValueError):
        interpret("{{#ifexpr:1 and 1|yes|no}}", "Test")


@pytest.mark.parametrize(
    ("condition", "row"),
    [
        ("#ifeq:a|b", "{{DropsLine|name=A}}"),
        ("#iferror:value", "{{DropsLine|name=A}}"),
        ("#IFEQ:a|b", "{{HerbDropLines|1/5}}"),
        ("#ifeq:a|b", "{{RareDropTable|1/5}}"),
        ("#switch:<a>b", "{{DropsLine|name=A}}"),
    ],
)
def test_unsupported_included_controls_cannot_leak_drop_rows(condition, row):
    from scripts.drops.included_tables import interpret

    with pytest.raises(ValueError, match="Unresolved included drop control"):
        interpret("{{" + condition + "|" + row + "|}}", "Test")


@pytest.mark.parametrize("condition", ["1<2 and 3<2", "5<>1"])
def test_invalid_included_comparisons_cannot_leak_branches(condition):
    from scripts.drops.included_tables import interpret

    with pytest.raises(ValueError, match="Unresolved included drop condition"):
        interpret("{{#ifexpr:" + condition + "|yes|no}}", "Test")


@pytest.mark.parametrize(
    ("condition", "expected"),
    [
        ("#ifexpr:{{#var:Q|0}}>1", "no"),
        ("#ifexpr:{{min|{{#var:a}}|2}}>1", "<small>yes</small>"),
        ("#ifexpr:{{#ifexpr:1<2|3|0}}>1", "<small>yes</small>"),
        ("#IFEXPR:5>1", "<small>yes</small>"),
    ],
)
def test_included_comparisons_preserve_nested_arguments_and_branch_markup(
    condition, expected
):
    from scripts.drops.included_tables import interpret

    text = "{{#vardefine:a|3}}{{" + condition + "|<small>yes</small>|no}}"
    assert interpret(text, "Test") == expected


def test_included_switch_uses_unnamed_last_value_as_default():
    from scripts.drops.included_tables import interpret

    row = "{{DropsLine|name=Coins|quantity=1|rarity=1/2}}"
    assert interpret("{{#switch:z|a=A|" + row + "}}", "Test") == row
    assert interpret("{{#switch:a|a=A|" + row + "}}", "Test") == "A"


@pytest.mark.parametrize(
    ("variable", "value"),
    [("{{#var:unset}}", ""), ("{{#var:unset|fallback}}", "fallback")],
)
def test_unset_included_variables_use_their_default_or_empty(variable, value):
    from scripts.drops.included_tables import interpret

    assert interpret(variable, "Test") == value
    assert interpret("{{#if:" + variable + "|yes|no}}", "Test") == (
        "yes" if value else "no"
    )


def test_included_variables_preserve_rounding_except_in_rates():
    from scripts.drops.included_tables import interpret

    rendered = interpret(
        "{{#vardefine:base|{{#expr:7/3 round 0}}}}"
        "{{#vardefine:rate|{{#expr:{{#var:base}}*2 round 0}}}}"
        "{{#vardefine:base|3}}"
        "{{DropsLine|name=Coins|quantity={{#var:rate}}"
        "|rarity={{#ifexpr:1|1/{{#var:rate}}}}"
        "|altrarity={{#switch:z|a=1/10|1/{{#var:rate}}}}}}",
        "Test",
    )
    assert rendered == "{{DropsLine|name=Coins|quantity=4|rarity=3/14|altrarity=3/14}}"


def test_included_revenant_rates_remain_exact_exclusive_pools():
    import json
    from fractions import Fraction
    import config

    templates = {
        name.removeprefix("Template:"): text
        for name, text in json.loads(
            (
                config.DATA_DROPS_PATH / "included-templates-wiki-page-text.json"
            ).read_text()
        ).items()
    }
    pages = update.load_monster_wikitext()
    items = drops_tables.ItemIdLookup(update.items_api.load())
    for title, text in pages.items():
        if title == "Revenant maledictus" or "{{Revenants/Drops" not in text:
            continue
        for parsed in drops_wikitext.parse_all_drop_tables(
            text, included_templates=templates, page_title=title
        ):
            spec = drops_tables.build_table_spec(title, parsed, items)
            assert sum(row.weight for row in spec.main) == spec.main_max_roll, title
            rows = drops_tables.build_table_json(spec)["entries"]
            unique = (
                "Unique" if parsed.drop_variant == "Off-task" else "Unique (on-task)"
            )
            for section in (unique, "Secondary"):
                group = [row for row in rows if row.get("section") == section]
                assert group and all(row.get("separate_roll") for row in group), title
                assert all(
                    "pre_roll" not in row and "group_access_out_of" not in row
                    for row in group
                ), title
                assert {row["roll_group"] for row in group} == {section.lower()}, title
                assert {row["out_of"] for row in group} == {group[0]["out_of"]}, title
                assert (
                    0 < sum(row["weight"] for row in group) < group[0]["out_of"]
                ), title
                assert {
                    row["name"]: Fraction(row["weight"], row["out_of"]) for row in group
                } == {
                    drop.name: Fraction(drop.rarity)
                    for drop in parsed.drops
                    if drop.subsection == section
                }, title
            if title == "Revenant hobgoblin":
                coins = next(row for row in spec.main if row.name == "Coins")
                assert Fraction(coins.weight, spec.main_max_roll) == Fraction(227, 314)
    assert not drops_wikitext.parse_all_drop_tables(
        pages["Revenant maledictus"],
        included_templates=templates,
        page_title="Revenant maledictus",
    )


def test_rounding_must_not_turn_a_probable_drop_into_a_guarantee():
    for rarity in ("1/1.03", "1/1.06", "1/1.32", "1/1.38"):
        with pytest.raises(ValueError, match="exact fraction"):
            drops_wikitext.parse_main_rarity(rarity)
    assert drops_wikitext.parse_main_rarity("100/103") == (100, 103)


def test_gorak_level_two_tables_use_each_comma_separated_drop_version():
    """The prose-only Drops section is followed by two level-two table sections."""
    import json
    from pathlib import Path

    source = json.loads(
        (
            Path(__file__).parents[1] / "data/monsters/monsters-wiki-page-text.json"
        ).read_text(encoding="utf-8")
    )["Gorak"]
    assert drops_wikitext.parse_npc_ids_by_drop_table(source) == {
        "Gems": [1834, 3141],
        "Full": [1834, 3141],
    }
    tables = [
        table for table in drops_wikitext.parse_all_drop_tables(source) if table.npc_ids
    ]
    assert {table.drop_variant for table in tables} == {"Gems", "Full"}
    for table in tables:
        assert table.npc_ids == [1834, 3141]
        names = {drop.name for drop in table.drops}
        assert {"Big bones", "Clue scroll (hard)", "Long bone", "Curved bone"} <= names
        assert ("Rune chainbody" in names) == (table.drop_variant == "Full")

    gems = next(table for table in tables if table.drop_variant == "Gems")
    assert any(
        access.table_key == "gem" and access.numerator == access.denominator == 1
        for access in gems.subtable_accesses
    )

    exported = drops_tables.build_table_json(drops_tables.build_table_spec("Gorak", gems, ITEMS))
    assert next(row for row in exported["entries"] if row.get("shared_table") == "gem")["always"] is True


def test_nechryarch_uniform_headers_bind_tables_despite_descriptive_headings():
    """Normal/Greater tables share the superior NPC; its heading is not a version name."""
    import json
    from pathlib import Path

    source = json.loads((Path(__file__).parents[1] / "data/monsters/monsters-wiki-page-text.json").read_text())["Nechryarch"]
    tables = drops_wikitext.parse_all_drop_tables(source)
    assert any(7411 in table.npc_ids and "Iorwerth" in table.table_name for table in tables)
    assert any(7411 in table.npc_ids and "greater" in table.table_name.lower() for table in tables)


def test_possessed_pickaxe_headers_bind_monster_ids_not_the_take_only_scenery_npc():
    import json
    from pathlib import Path

    source = json.loads((Path(__file__).parents[1] / "data/monsters/monsters-wiki-page-text.json").read_text())["Possessed pickaxe"]
    ids = {npc_id for table in drops_wikitext.parse_all_drop_tables(source) for npc_id in table.npc_ids}
    assert ids == {3612, 6469, 7268}
    assert 3613 not in ids  # Separate Infobox NPC: an Iron pickaxe with Take, not a monster.
