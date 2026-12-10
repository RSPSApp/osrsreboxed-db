"""Yama states its loot as an order (unique table, dossier, lockbox, shards, then the standard table) and its supplies as one bundle."""

import json
import re
from fractions import Fraction
from pathlib import Path

import pytest

from osrsreboxed import items_api
from scripts.drops import drops_tables, drops_wikitext
from scripts.drops.reward_chain import parse_unique_chain_policy

ROOT = Path(__file__).parents[1]


@pytest.fixture(scope="module")
def corpus():
    pages = json.loads(
        (ROOT / "data/monsters/monsters-wiki-page-text.json").read_text(encoding="utf8")
    )
    return pages, drops_tables.ItemIdLookup(items_api.load())


def exported(corpus, text=None):
    pages, items = corpus
    table = drops_wikitext.parse_all_drop_tables(text or pages["Yama"])[0]
    return drops_tables.build_table_json(
        drops_tables.build_table_spec("Yama", table, items)
    )


def test_yamas_order_is_a_chain_with_the_pages_own_rates(corpus):
    table = exported(corpus)
    chain = table["reward_chain"]
    assert chain["type"] == "ordered_exclusive"
    assert [(s["key"], s["weight"], s["out_of"]) for s in chain["stages"]] == [
        ("tradeable_uniques", 1, 120),
        ("dossier", 1, 12),
        ("forgotten_lockbox", 1, 30),
        ("oathplate_shards", 1, 15),
    ]
    pool = chain["stages"][0]
    # Three armour pieces share 3/5 of the unique table and the horn has 2/5.
    assert pool["main_max_roll"] == 5
    assert {row["name"]: row["weight"] for row in pool["entries"]} == {
        "Soulflame horn": 2,
        "Oathplate helm": 1,
        "Oathplate chest": 1,
        "Oathplate legs": 1,
    }
    for row in pool["entries"]:
        # The page's per-kill rate is the access times the row's share: 2/600 = 1/120 x 2/5.
        assert Fraction(row["published_rarity"]) == Fraction(row["weight"], 5 * 120)
    singles = {s["key"]: s["entries"][0] for s in chain["stages"][1:]}
    assert singles["oathplate_shards"]["quantity"] == [12, 12]
    assert [s["entries"][0]["published_rarity"] for s in chain["stages"][1:]] == [
        "1/12.1",
        "1/33",
        "1/17.07",
    ]
    # Nothing of the order is left as a roll of its own.
    assert all(row.get("section") != "Unique" for row in table["entries"])
    assert [row["name"] for row in table["entries"] if row.get("separate_roll")] == [
        "Yami"
    ]


def test_the_chains_state_domain_is_the_tables_own_id_and_passes_the_schema(corpus):
    import json

    import config
    import validator

    table = exported(corpus)
    assert table["reward_chain"]["state_domain"] == table["table_id"] == "yama"
    schema = json.loads((config.DATA_SCHEMAS_PATH / "schema-drops.json").read_text())
    checker = validator.MyValidator(schema)
    assert checker.validate(table), checker.errors


def test_yamas_supplies_are_eight_bundles_among_the_standard_rows(corpus):
    table = exported(corpus)
    bundles = [row for row in table["entries"] if row.get("section") == "Supplies"]
    pairs = [
        {"Pineapple pizza", "Wild pie"},
        {"Prayer potion(3)", "Super restore mix(2)"},
        {"Super combat potion(1)", "Zamorak mix(2)"},
    ]
    assert len(bundles) == 8
    made = set()
    for bundle in bundles:
        names = [bundle["name"]] + [bonus["name"] for bonus in bundle["bonus_drops"]]
        assert [len(pair & set(names)) for pair in pairs] == [1, 1, 1]
        made.add(tuple(sorted(names)))
        assert bundle["weight"] == 15
        assert bundle["published_rarity"] == "1.875/95.11"
        assert bundle["weight_basis"] == "conditional_pool"
    assert len(made) == 8
    # The standard pool is the page's 78 slots (15 of them supplies), in eighths of a slot so each bundle is whole.
    pool = [
        row for row in table["entries"] if row.get("weight_basis") == "conditional_pool"
    ]
    assert table["main_max_roll"] == 78 * 8 == sum(row["weight"] for row in pool)
    assert sum(row["weight"] for row in pool if row["section"] != "Supplies") == 63 * 8
    assert sum(row["weight"] for row in bundles) == 15 * 8
    # 78 of the page's 95.11 is what the chain leaves: (119/120)(11/12)(29/30)(14/15) = 0.8201.
    left = Fraction(119, 120) * Fraction(11, 12) * Fraction(29, 30) * Fraction(14, 15)
    assert abs(float(Fraction(78) / Fraction("95.11") / left) - 1) < 0.001


def test_a_contracts_own_rows_stay_where_they_were(corpus):
    table = exported(corpus)
    yami = [row for row in table["entries"] if row["name"] == "Yami"]
    assert [(row["weight"], row["out_of"], row["section"]) for row in yami] == [
        (1, 100, "Contract")
    ]
    assert [row["name"] for row in table["tertiary"]] == ["Yami", "Clue scroll (elite)"]


def test_the_export_repeats_byte_for_byte(corpus):
    first, second = exported(corpus), exported(corpus)
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)


def test_a_page_without_the_order_has_no_chain(corpus):
    pages, _ = corpus
    assert parse_unique_chain_policy(pages["Zulrah"]) is None
    assert parse_unique_chain_policy(pages["Duke Sucellus"]) is None


@pytest.mark.parametrize(
    "mutate",
    [
        # The page's rate no longer follows from its order.
        lambda text: text.replace("rarity=1/12.1", "rarity=1/9"),
        lambda text: text.replace("rarity=2/600", "rarity=3/600"),
        # A supply line that names an item no row has.
        lambda text: text.replace("[[super restore mix(2)]]", "[[shark]]"),
        # A supply row that is not half the bundle's.
        lambda text: text.replace(
            "name=Zamorak mix(2)|quantity=1|rarity=7.5/95.11",
            "name=Zamorak mix(2)|quantity=1|rarity=6/95.11",
        ),
        # A standard table that the chain does not leave.
        lambda text: text.replace("rarity=7/95.11", "rarity=17/95.11", 1),
        # The order starts but the supplies are not one bundle.
        lambda text: re.sub(r"\* Either [^\n]*\n", "", text),
    ],
)
def test_a_page_that_disagrees_with_its_own_order_is_not_exported(corpus, mutate):
    pages, _ = corpus
    changed = mutate(pages["Yama"])
    assert changed != pages["Yama"]
    with pytest.raises(ValueError):
        exported(corpus, changed)
