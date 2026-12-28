"""
Author:  DayV
Email:   dayv6842@gmail.com

Description:
Tests for shop JSON copying to docs.

Copyright (c) 2026, DayV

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

import json
from pathlib import Path

import config
import validator
from scripts.shops import shop_owners
from scripts.shops import shops_items


def test_shop_general_store_policy_comes_from_infobox_specialty():
    for specialty in ["General store", "[[General store]]", "[[General store|General supplies]]"]:
        text = "{{Infobox Shop\n|special = " + specialty + "\n}}\n{{StoreTableHead|sellmultiplier=1000|buymultiplier=600|delta=20}}"
        info = shops_items.parse_shop_info(text)
        assert info.get("general_store") is True
        assert (info["sells_at"], info["buys_at"], info["change_per"]) == (1000, 600, 20)
    for specialty in ["Yes", "No", "[[Thieving]]"]:
        info = shops_items.parse_shop_info("{{Infobox Shop\n|special = " + specialty + "\n}}")
        assert info.get("general_store") is False
    assert "general_store" not in shops_items.parse_shop_info("{{StoreTableHead|buymultiplier=600}}")


def test_shops_docs_json_exists_and_valid():
    """Ensure shops-items-by-shop is copied into docs."""
    shops_by_shop = Path(config.DOCS_PATH / "shops-items-by-shop.json")

    assert shops_by_shop.exists(), "docs/shops-items-by-shop.json must exist"

    with open(shops_by_shop, "r", encoding="utf-8") as f:
        data_shop = json.load(f)

    assert isinstance(data_shop, dict)


def test_parenthesized_shop_titles_keep_their_owner_for_each_version():
    with open(config.DOCS_PATH / "shops-items-by-shop.json", encoding="utf-8") as f:
        shops = json.load(f)
    with open(config.DOCS_PATH / "shops-by-npc.json", encoding="utf-8") as f:
        by_npc = json.load(f)
    names = [
        "Ned's Handmade Rope (100% Wool) (Default)",
        "Ned's Handmade Rope (100% Wool) (Fremennik Isles)",
    ]
    for name in names:
        owners = shops[name]["owners"]
        assert any(
            owner["name"] == "Ned" and 4280 in owner["npc_ids"] for owner in owners
        )
        entry = next(
            shop for shop in by_npc["4280"]["shops"] if shop["shop_name"] == name
        )
        assert entry["option"] == "Trade"
        assert entry["option_slot"] == 3


def test_repeated_chest_tabs_keep_food_and_existing_equipment_names():
    """The committed page has two stores whose eleven tab labels all repeat."""
    with open(
        config.DATA_SHOPS_PATH / "shops-wiki-page-text.json", encoding="utf-8"
    ) as source_file:
        wikitext = json.load(source_file)["Culinaromancer's Chest"]
    sections = shops_items.parse_tabber_structure(wikitext)
    food = [
        "food, full",
        "food, full, diary",
        "food, 0 Subquests",
        "food, 1 Subquest",
        *[f"food, {rescues} Subquests" for rescues in range(2, 9)],
    ]
    equipment = [
        "Full",
        "Elite Diary",
        "0 Subquests",
        "1 Subquest",
        *[f"{rescues} Subquests" for rescues in range(2, 9)],
    ]
    assert list(sections) == food + equipment
    for name in food:
        assert sections[name].count("{{StoreLine|") == 21, name
        assert "{{StoreLine|name=Hardleather gloves|" not in sections[name], name
    for name, count in zip(equipment, [20, 20, 2, 4, 6, 8, 10, 12, 14, 16, 18]):
        assert sections[name].count("{{StoreLine|") == count, name
        assert "{{StoreLine|name=Bucket of milk|" not in sections[name], name
    assert "{{StoreLine|name=Bucket of milk|stock=1|restock=100}}" in sections[
        "food, 0 Subquests"
    ]
    assert "{{StoreLine|name=Bucket of milk|stock=50|restock=100}}" in sections[
        "food, full"
    ]
    assert "{{StoreLine|name=Pot of flour|stock=6|restock=300}}" in sections[
        "food, 6 Subquests"
    ]
    assert shops_items.parse_shop_info(sections["food, full"]) == {
        "sells_at": 1300,
        "buys_at": 400,
        "change_per": 20,
        "currency": "coins",
    }
    assert (
        shops_items.parse_shop_info(sections["food, full, diary"])["sells_at"] == 1040
    )

def test_unique_tab_labels_keep_their_names():
    """An unambiguous existing key must not change to its namenotes."""
    wikitext = """<tabber>
Default=
{{StoreTableHead|sellmultiplier=1000|namenotes=(other name)}}
{{StoreTableBottom}}
|-|
Members=
{{StoreTableHead|sellmultiplier=1000|namenotes=(another name)}}
{{StoreTableBottom}}
</tabber>"""
    assert list(shops_items.parse_tabber_structure(wikitext)) == ["Default", "Members"]

def test_repeated_tab_labels_require_unambiguous_namenotes():
    """Missing, reserved or reused identities must not silently discard stock."""
    for notes in ["", "|namenotes=(Full)"]:
        wikitext = f"""<tabber>
Full=
{{{{StoreTableHead|sellmultiplier=1000{notes}}}}}
{{{{StoreTableBottom}}}}
</tabber>
<tabber>
Full=
{{{{StoreTableHead|sellmultiplier=1000}}}}
{{{{StoreTableBottom}}}}
</tabber>"""
        try:
            shops_items.parse_tabber_structure(wikitext)
        except ValueError as error:
            assert "needs distinct StoreTableHead namenotes" in str(error)
        else:
            raise AssertionError("ambiguous repeated tab was accepted")
    repeated = """<tabber>
Full=
{{StoreTableHead|sellmultiplier=1000|namenotes=(supplies, full)}}
{{StoreTableBottom}}
</tabber>
"""
    try:
        shops_items.parse_tabber_structure(repeated * 3)
    except ValueError as error:
        assert "Repeated shop store name" in str(error)
    else:
        raise AssertionError("reused qualified store name was accepted")


def test_experience_tabs_do_not_hide_the_real_void_shop():
    """The cached experience tabber precedes the actual, untabbed shop."""
    with open(
        config.DATA_SHOPS_PATH / "shops-wiki-page-text.json", encoding="utf-8"
    ) as source_file:
        wikitext = json.load(source_file)["Void Knights' Reward Options"]
    assert shops_items.parse_tabber_structure(wikitext) == {}
    assert wikitext.index("</tabber>") < wikitext.index("{{StoreTableHead|")
    assert shops_items.parse_shop_info(wikitext) == {
        "sells_at": None,
        "buys_at": None,
        "change_per": None,
        "currency": "Void Knight commendation points",
        "general_store": False,
    }


def test_explicit_tab_separators_keep_table_attributes_as_content():
    wikitext = """<tabber>
|-|Default=
{{StoreTableHead|sellmultiplier=1000}}
{| class="wikitable"
! rowspan="2" |Level
! colspan="3" |Experience
|}
{{StoreTableBottom}}
|-|Members=
{{StoreTableHead|sellmultiplier=1200}}
{{StoreTableBottom}}
</tabber>"""
    sections = shops_items.parse_tabber_structure(wikitext)
    assert list(sections) == ["Default", "Members"]
    assert '! rowspan="2" |Level' in sections["Default"]
    assert '! colspan="3" |Experience' in sections["Default"]
    assert shops_items.parse_shop_info(sections["Members"])["sells_at"] == 1200


def test_parse_shop_owners_reads_versioned_fields():
    """A versioned infobox names one owner per version; all of them are read."""
    wikitext = "\n".join(
        [
            "{{Infobox Shop",
            "|version1 = Turael/Aya",
            "|version2 = Spria",
            "|owner1 = [[Turael]]/[[Aya]]",
            "|owner2 = [[Spria]]",
            "|owner3 = [[Krystilia]]",
            "}}",
        ]
    )
    assert shop_owners.parse_shop_owners(wikitext) == [
        {"name": "Turael", "wiki_page": "Turael"},
        {"name": "Aya", "wiki_page": "Aya"},
        {"name": "Spria", "wiki_page": "Spria"},
        {"name": "Krystilia", "wiki_page": "Krystilia"},
    ]


def test_parse_shop_owners_dedupes_shared_owners():
    wikitext = "{{Infobox Shop\n|owner1 = [[Turael]]\n|owner2 = [[Turael]]/[[Aya]]\n}}"
    assert shop_owners.parse_shop_owners(wikitext) == [
        {"name": "Turael", "wiki_page": "Turael"},
        {"name": "Aya", "wiki_page": "Aya"},
    ]


def test_shop_owner_groups_and_member_templates_resolve_group_shops(
    tmp_path, monkeypatch
):
    shop = """{{Infobox Shop
|location = Any [[Group of Advanced Gardeners]] member
|owner = No
}}"""
    members = "{{Group of Advanced Gardeners}}\n{{chatl|Ayesha}}\n{{chatl|Elstan}}"
    shops_fp = tmp_path / "shops-wiki-page-text.json"
    owners_fp = tmp_path / "shop-owners-wiki-page-text.json"
    shops_fp.write_text(json.dumps({"Farming Supplies": shop}), encoding="utf-8")
    owners_fp.write_text(
        json.dumps({"Template:Group of Advanced Gardeners": members}),
        encoding="utf-8",
    )
    monkeypatch.setattr(shop_owners, "SHOPS_TEXT_FP", shops_fp)
    monkeypatch.setattr(shop_owners, "OWNERS_TEXT_FP", owners_fp)

    assert shop_owners.shop_owner_groups(shop) == ["Group of Advanced Gardeners"]
    assert shop_owners.group_member_pages(members) == ["Ayesha", "Elstan"]
    assert shop_owners._owners_by_shop()["Farming Supplies"] == [
        {"name": "Ayesha", "wiki_page": "Ayesha"},
        {"name": "Elstan", "wiki_page": "Elstan"},
    ]


def test_fetch_downloads_group_template_then_its_member_pages(tmp_path, monkeypatch):
    shop = """{{Infobox Shop
|location = Any [[Group of Advanced Gardeners]] member
|owner = No
}}"""
    shops_fp = tmp_path / "shops-wiki-page-text.json"
    owners_fp = tmp_path / "shop-owners-wiki-page-text.json"
    shops_fp.write_text(json.dumps({"Farming Supplies": shop}), encoding="utf-8")
    monkeypatch.setattr(shop_owners, "SHOPS_TEXT_FP", shops_fp)
    monkeypatch.setattr(shop_owners, "OWNERS_TEXT_FP", owners_fp)
    monkeypatch.setattr(shop_owners, "shop_linking_npc_pages", lambda: [])

    page_text = {
        "Template:Group of Advanced Gardeners": "{{chatl|Ayesha}}",
        "Ayesha": "{{Infobox NPC|name=Ayesha|id=310}}",
    }

    class FakeWikiPageText:
        def __init__(self, _base_url, page_title):
            self.page_title = page_title
            self.wiki_text = None

        def extract_page_wiki_text(self):
            self.wiki_text = page_text[self.page_title]

        def export_wiki_text_to_json(self, file_name):
            saved = (
                json.loads(Path(file_name).read_text(encoding="utf-8"))
                if Path(file_name).exists()
                else {}
            )
            saved[self.page_title] = self.wiki_text
            Path(file_name).write_text(json.dumps(saved), encoding="utf-8")

    monkeypatch.setattr(shop_owners, "WikiPageText", FakeWikiPageText)
    shop_owners.fetch()

    cached = json.loads(owners_fp.read_text(encoding="utf-8"))
    assert cached["Template:Group of Advanced Gardeners"] == page_text[
        "Template:Group of Advanced Gardeners"
    ]
    assert cached["Ayesha"] == page_text["Ayesha"]


def test_shop_option_prefers_the_option_named_by_the_shop():
    npcs = {"7663": {"4": "Trade", "5": "Rewards"}}
    assert (
        shop_owners.shop_option_for(7663, npcs, "Slayer Rewards")["option"] == "Rewards"
    )
    assert (
        shop_owners.shop_option_for(7663, npcs, "Slayer Equipment (shop)")["option"]
        == "Trade"
    )
    # Without a shop name it keeps the first shop-opening option.
    assert shop_owners.shop_option_for(7663, npcs)["option"] == "Trade"


def test_shop_option_matches_a_trade_option_by_its_words():
    # Razmire Keelgan runs two shops, each behind its own Trade-* option; neither
    # option text is a substring of its shop name.
    razmire = {"1290": {"1": "Talk-to", "3": "Trade-General-Store", "4": "Trade-Builders-Store"}}
    assert shop_owners.shop_option_for(1290, razmire, "Razmire General Store.") == {
        "option": "Trade-General-Store",
        "option_slot": 3,
        "option_source": "click",
    }
    assert shop_owners.shop_option_for(1290, razmire, "Razmire Builders Merchants.") == {
        "option": "Trade-Builders-Store",
        "option_slot": 4,
        "option_source": "click",
    }
    # Generic words alone ("Trade", "Store") match nothing; the first option still wins.
    shopkeeper = {"1": {"1": "Talk-to", "3": "Trade"}}
    assert shop_owners.shop_option_for(1, shopkeeper, "Varrock General Store.")["option_slot"] == 3


def test_shop_option_skips_a_bankers_collect_for_a_later_buy():
    # Fadli: "Collect" is the collection box, "Buy" opens his shop.
    fadli = {"3340": {"1": "Talk-to", "3": "Bank", "4": "Collect", "5": "Buy"}}
    assert shop_owners.shop_option_for(3340, fadli, "Shop of Distaste") == {
        "option": "Buy",
        "option_slot": 5,
        "option_source": "click",
    }
    # Collect still opens a shop when the NPC has nothing better.
    collector = {"1": {"1": "Talk-to", "4": "Collect"}}
    assert shop_owners.shop_option_for(1, collector)["option"] == "Collect"


def test_shops_items_by_shop_schema_validation():
    """Validate shops-items-by-shop.json against schema."""
    # Read in the shops-items-by-shop schema file
    path_to_schema = Path(config.DATA_SCHEMAS_PATH / "schema-shops-items-by-shop.json")
    with open(path_to_schema, "r", encoding="utf-8") as f:
        schema = json.loads(f.read())

    # Validator object with schema attached
    v = validator.MyValidator(schema)

    # Read the shops-items-by-shop.json file
    path_to_shops_file = Path(config.DOCS_PATH / "shops-items-by-shop.json")
    with open(path_to_shops_file, "r", encoding="utf-8") as f:
        shops_data = json.load(f)

    # Validate each shop in the data
    for shop_name, shop_info in shops_data.items():
        assert v.validate(shop_info), (
            f"Schema validation failed for shop: {shop_name}. " f"Errors: {v.errors}"
        )


def test_shops_by_npc_schema_validation():
    """Validate the NPC-keyed shop index against schema."""
    path_to_schema = Path(config.DATA_SCHEMAS_PATH / "schema-shops-by-npc.json")
    with open(path_to_schema, "r", encoding="utf-8") as f:
        schema = json.loads(f.read())

    v = validator.MyValidator(schema)

    with open(Path(config.DOCS_PATH / "shops-by-npc.json"), encoding="utf-8") as f:
        shops_by_npc = json.load(f)

    assert shops_by_npc, "shops-by-npc.json must not be empty"
    for npc_id, npc in shops_by_npc.items():
        # The NPC ID is the key and is not repeated in the value.
        assert "npc_id" not in npc
        assert int(npc_id) >= 0
        assert v.validate(npc), (
            f"Schema validation failed for NPC: {npc_id}. " f"Errors: {v.errors}"
        )


def test_shops_by_npc_agrees_with_shops_by_shop():
    """The NPC index points at real shops, and at the options they open with."""
    with open(
        Path(config.DOCS_PATH / "shops-items-by-shop.json"), encoding="utf-8"
    ) as f:
        by_shop = json.load(f)
    with open(Path(config.DOCS_PATH / "shops-by-npc.json"), encoding="utf-8") as f:
        by_npc = json.load(f)
    with open(Path(config.DOCS_PATH / "npcs-interactions.json"), encoding="utf-8") as f:
        interactions = json.load(f)["npcs"]

    for npc_id, npc in by_npc.items():
        for shop in npc["shops"]:
            assert shop["shop_name"] in by_shop, "index references an unknown shop"
            if shop["option"] is None:
                # A null option must say why: the NPC has options but none open
                # a shop (dialogue), or it has none at all (unknown). Neither
                # means "use option 1".
                assert shop["option_source"] in ("dialogue", "unknown")
                has_options = npc_id in interactions
                assert shop["option_source"] == (
                    "dialogue" if has_options else "unknown"
                )
                continue
            # The named option must sit in that slot on the NPC itself
            assert shop["option_source"] == "click"
            options = interactions[npc_id]["options"]
            assert options[str(shop["option_slot"])] == shop["option"]

    # The index holds exactly the owners that have NPC IDs, nothing inferred
    owners_with_ids = {
        npc_id
        for shop in by_shop.values()
        for owner in shop["owners"]
        for npc_id in owner["npc_ids"]
    }
    assert owners_with_ids == {int(npc_id) for npc_id in by_npc}


def test_every_shop_traces_to_a_current_category_page():
    """The page text cache is append-only; a renamed page must not linger as a
    second copy of the same shop."""
    with open(
        Path(config.DOCS_PATH / "shops-items-by-shop.json"), encoding="utf-8"
    ) as f:
        shops = json.load(f)
    with open(
        Path(config.DATA_SHOPS_PATH / "shops-wiki-page-titles.json"), encoding="utf-8"
    ) as f:
        titles = set(json.load(f))

    # A tabber shop is exported once per section as "<page title> (<section>)".
    stale = [
        shop
        for shop in shops
        if shop not in titles and shop.rsplit(" (", 1)[0] not in titles
    ]
    assert not stale, f"shops no longer in the wiki category: {stale}"


def test_by_shop_items_carry_no_derivable_fields():
    """Item rows hold what the shop cannot supply, and nothing that repeats it."""
    with open(
        Path(config.DOCS_PATH / "shops-items-by-shop.json"), encoding="utf-8"
    ) as f:
        by_shop = json.load(f)

    for shop_name, shop in by_shop.items():
        assert None not in shop["shop_info"].values(), shop_name
        for item in shop["items"]:
            assert set(item) <= {"id", "stock", "restock_time", "currency", "sell", "buy"}, shop_name
            # currency is an override, so it must never restate the shop's own
            assert item.get("currency") != shop["shop_info"].get("currency"), shop_name


# A shop whose StoreTableHead declares no currency sells in coins. The article
# body mentions another currency, as many do, but prose is not markup.
PROSE_CURRENCY_SHOP = """{{StoreTableHead|sellmultiplier=550|buymultiplier=450|delta=10}}
{{StoreLine|name=Raw karambwan|stock=10|restock=10}}
{{StoreTableBottom}}
The typical practice is to acquire large amounts of [[trading sticks]], then pay
[[Rionasta]] 10 trading sticks per item to bank the karambwans.
"""

DECLARED_CURRENCY_SHOP = """{{StoreTableHead|sellmultiplier=1000|currency=Tokkul}}
{{StoreLine|name=Raw karambwan|stock=10|restock=10}}
{{StoreTableBottom}}
"""


def test_prose_currency_is_not_read_as_the_shop_currency():
    assert shops_items.parse_shop_info(PROSE_CURRENCY_SHOP)["currency"] == "coins"
    items = shops_items.parse_shop_items("Karambwan Stall", PROSE_CURRENCY_SHOP)
    assert [item["currency"] for item in items] == ["coins"]


def test_declared_currency_reaches_the_item_rows():
    assert shops_items.parse_shop_info(DECLARED_CURRENCY_SHOP)["currency"] == "Tokkul"
    items = shops_items.parse_shop_items("Tokkul Shop", DECLARED_CURRENCY_SHOP)
    assert [item["currency"] for item in items] == ["Tokkul"]


def test_no_shop_exports_a_currency_override():
    """Nothing in the wiki gives a StoreLine its own currency, so an override in
    the export means the shop currency was inferred rather than read."""
    with open(
        Path(config.DOCS_PATH / "shops-items-by-shop.json"), encoding="utf-8"
    ) as f:
        by_shop = json.load(f)
    overrides = [
        (shop_name, item)
        for shop_name, shop in by_shop.items()
        for item in shop["items"]
        if "currency" in item
    ]
    assert not overrides, f"unexpected per-item currency: {overrides}"


def test_shop_items_resolve_shared_names_to_the_stocked_version():
    """Where items share a plain name, the one a shop stocks wins: the
    tradeable or normal version, not an event or minigame variant."""
    assert shops_items.item_id_lookup("Small fishing net") == 303
    assert shops_items.item_id_lookup("Cake") == 1891
    assert shops_items.item_id_lookup("Saradomin banner") == 11891
    assert shops_items.item_id_lookup("Decorative boots (gold)") == 25171
    assert shops_items.item_id_lookup("Ectophial") == 4252
    # A name the database carries exactly beats the page's stock version.
    assert shops_items.item_id_lookup("Abyssal lantern") == 26822
    assert shops_items.item_id_lookup("Bronze spear(kp)") == 3170
    # The wiki writes " (A, green)"; the database writes " (A) (Green)".
    assert (
        shops_items.item_id_lookup("Wyrmscraig villager robe top (A, green)") == 33884
    )


def test_shop_items_prefer_the_banked_copy_over_an_unbanked_duplicate():
    """A shop stocks the item its wiki page declares, not the interface copy
    the item builder kept as the non-duplicate.

    The committed item infoboxes give 12019/12020 for the closed coal and gem
    bags, 6664 for fishing explosives and 6720 for slayer gloves; the 764/766/
    6660/6708 copies were only matched by name and are not the items sold.
    """
    assert shops_items.item_id_lookup("Coal bag", "Coal bag#Closed") == 12019
    assert shops_items.item_id_lookup("Gem bag", "Gem bag#Closed") == 12020
    assert shops_items.item_id_lookup("Fishing explosive") == 6664
    assert shops_items.item_id_lookup("Slayer gloves") == 6720
    # Controls: a page that declares its only id keeps it, and a name-matched
    # kept item stays when the declared copy is not bankable.
    assert shops_items.item_id_lookup("Sulphurous fertiliser") == 13419
    assert shops_items.item_id_lookup("Red disk") == 3715


def test_prefer_declared_copies_only_replaces_name_matched_kept_items():
    """The wiki lookup, not the duplicate flag, decides.

    A kept item the page declares by ID stays, an unbankable item with no
    declared bankable twin stays, and only a kept item matched by name is
    replaced.
    """
    from types import SimpleNamespace

    def item(item_id, name, lookup, placeholder=None, duplicate=False):
        return SimpleNamespace(
            id=item_id,
            name=name,
            wiki_name=f"{name} (Closed)",
            tradeable_on_ge=False,
            duplicate=duplicate,
            wikitext_lookup=lookup,
            linked_id_placeholder=placeholder,
        )

    kept = [
        item(1, "Bag", "name"),
        item(2, "Rope", "id", placeholder=20),
        item(3, "Quest trinket", "name"),
    ]
    declared = [item(4, "Bag", "id", placeholder=40, duplicate=True)]
    wiki_names, pages, names = shops_items._prefer_declared_copies(
        shops_items._build_item_maps(kept), kept, declared
    )
    assert wiki_names["bag (closed)"] == 4
    assert pages["bag"] == 4
    assert names["bag"] == 4
    # Declared by the page: keeps its own id even though a copy exists.
    assert wiki_names["rope (closed)"] == 2
    assert pages["rope"] == 2
    # Not declared and no declared bankable twin: preserved.
    assert wiki_names["quest trinket (closed)"] == 3
    assert pages["quest trinket"] == 3
    assert names["quest trinket"] == 3


def test_shop_items_use_the_bucketname_anchor():
    """A bucket name pins one version of a shared page, e.g. the stardust bag."""
    assert (
        shops_items.item_id_lookup("Bag full of gems", "Bag full of gems#Stardust")
        == 25537
    )
    assert (
        shops_items.item_id_lookup(
            "Bag full of gems", "Bag full of gems#Golden nuggets"
        )
        == 19473
    )
    assert shops_items.item_id_lookup("Fungicide spray", "Fungicide spray#10") == 7421
    # Without the anchor the plain name still resolves to a version.
    assert shops_items.item_id_lookup("Bag full of gems") == 19473


def test_parse_shop_items_reads_the_bucketname():
    wikitext = """{{StoreTableHead|sellmultiplier=1000}}
{{StoreLine|name=Bag full of gems|bucketname=Bag full of gems#Stardust|stock=100|restock=1}}
{{StoreTableBottom}}
"""
    items = shops_items.parse_shop_items("Dusuri's Star Shop", wikitext)
    assert [item["id"] for item in items] == [25537]


def test_parse_shop_removal_reads_gone_and_removal():
    """A gone shop records its removal; a current shop, or a versioned page
    with only some versions removed, does not."""
    gone = """{{Gone|update=Slayer Partners}}
{{Infobox Shop
|name = Thessalia's Makeovers
|removal = [[14 August]] [[2024]]
|removalupdate = Slayer Partners
}}"""
    assert shops_items.parse_shop_removal(gone) == {
        "date": "14 August 2024",
        "update": "Slayer Partners",
    }
    assert shops_items.parse_shop_removal(
        "{{Gone|update=Poll 70 Game Improvements}}\n{{Infobox Shop\n|name = X\n}}"
    ) == {"update": "Poll 70 Game Improvements"}
    partly = """{{Infobox Shop
|version1 = Old
|version2 = New
|removal1 = [[1 May]] [[2020]]
}}"""
    assert shops_items.parse_shop_removal(partly) is None
    assert shops_items.parse_shop_removal("{{Infobox Shop\n|name = Y\n}}") is None


def test_removed_shops_are_marked_in_the_export():
    """Thessalia's Makeovers is gone (Slayer Partners); her Fine Clothes is not,
    and both are still exported so consumers can tell them apart."""
    with open(config.DOCS_PATH / "shops-items-by-shop.json", encoding="utf-8") as f:
        shops = json.load(f)
    assert shops["Thessalia's Makeovers"]["shop_info"]["removed"] == {
        "date": "14 August 2024",
        "update": "Slayer Partners",
    }
    assert "removed" not in shops["Thessalia's Fine Clothes."]["shop_info"]
    removed = sorted(
        name for name, shop in shops.items() if "removed" in shop["shop_info"]
    )
    assert removed == [
        "Beach Cocktails",
        "Beach Kit",
        "Bounty Hunter Shop (historical)",
        "Bunbridge General Store",
        "The Haymaker's Arms",
        "The Nutcracker",
        "Thessalia's Makeovers",
        "Yrsa's Shoe Store",
    ]


def test_death_sells_escape_crystals_from_his_shop_option():
    """Death's Office (revision 242, Hardcore Worlds): Death runs "Death (shop)"
    from the cache's op4 "Shop", not op3 "Collect", his retrieval."""
    with open(config.DOCS_PATH / "shops-items-by-shop.json", encoding="utf-8") as f:
        shops = json.load(f)
    death = shops["Death (shop)"]
    assert death["items"] == [{"id": 22517, "stock": 9500, "restock_time": 1, "buy": "N/A"}]
    assert death["shop_info"]["currency"] == "coins"
    assert [(o["npc_ids"], o["option"], o["option_slot"]) for o in death["owners"]] == [
        ([9855], "Shop", 4)
    ]


def test_renamed_shortswords_stay_in_their_shops():
    """Revision 242 renamed the swords to shortswords ("Bronze sword" is
    "Bronze shortsword", 1277). The Wiki's store lines use the new names, so
    they resolve only against an item database of the same revision; against an
    older one the rows were silently dropped."""
    with open(config.DOCS_PATH / "shops-items-by-shop.json", encoding="utf-8") as f:
        shops = json.load(f)

    def stocks(shop):
        return {item["id"] for item in shops[shop]["items"]}

    bronze_to_adamant = {1277, 1279, 1281, 1283, 1285, 1287}
    assert bronze_to_adamant <= stocks("Varrock Swordshop")
    assert bronze_to_adamant <= stocks("Warrior Guild Armoury")
    assert {1285, 1287} <= stocks("Quality Weapons Shop")
    assert 1289 in stocks("Scavvo's Rune Store.")
    assert {1277, 1279} <= stocks("Lumbridge Blacksmith")
    for tier in ("Novice", "Peon", "Page", "Noble", "Adept", "Master"):
        assert 6605 in stocks(f"White Knight Armoury ({tier})"), tier


def test_npc_shops_from_wikitext_reads_the_infobox_shop_link():
    """An NPC page's own infobox names the shop it runs; a versioned infobox
    can link a shop per version."""
    assistant = """{{Infobox NPC
|name = Shop assistant
|shop = [[Varrock General Store]]
|options = Talk-to, Trade
|id = 2816
}}"""
    assert shop_owners.npc_shops_from_wikitext(assistant) == {
        "Varrock General Store": {2816}
    }
    versioned = """{{Infobox NPC
|version1 = A
|version2 = B
|shop1 = [[Shop A]]
|shop2 = [[Shop B#Stock|B]]
|id1 = 1
|id2 = 2
}}"""
    assert shop_owners.npc_shops_from_wikitext(versioned) == {
        "Shop A": {1},
        "Shop B": {2},
    }


def test_shop_assistants_are_bound_from_their_own_pages():
    """Varrock General Store names only its keeper; the assistant's page links
    the shop, so his Trade opens it too."""
    with open(config.DOCS_PATH / "shops-items-by-shop.json", encoding="utf-8") as f:
        shops = json.load(f)
    owners = shops["Varrock General Store"]["owners"]
    assistant = [o for o in owners if o["wiki_page"] == "Shop assistant (Varrock)"]
    assert assistant and assistant[0]["npc_ids"] == [2816]
    assert assistant[0]["option"] == "Trade" and assistant[0]["option_slot"] == 3
    with open(config.DOCS_PATH / "shops-by-npc.json", encoding="utf-8") as f:
        by_npc = json.load(f)
    assert [s["shop_name"] for s in by_npc["2816"]["shops"]] == [
        "Varrock General Store"
    ]


def test_group_shop_export_includes_cache_variants_with_a_trade_option():
    """Wiki lists Treznor as 11957; the cache has another active Trade ID 2680.
    Cutscene variants without a shop option must not be included.
    """
    with open(config.DOCS_PATH / "shops-items-by-shop.json", encoding="utf-8") as f:
        shops = json.load(f)
    treznor = next(
        owner
        for owner in shops["Farming Supplies"]["owners"]
        if owner["wiki_page"] == "Treznor"
    )
    assert treznor["npc_ids"] == [2680, 11957]
    with open(config.DOCS_PATH / "shops-by-npc.json", encoding="utf-8") as f:
        by_npc = json.load(f)
    for npc_id in ("2680", "11957"):
        shop = next(
            entry
            for entry in by_npc[npc_id]["shops"]
            if entry["shop_name"] == "Farming Supplies"
        )
        assert shop["option_source"] == "click" and shop["option_slot"] == 5


def test_owner_pages_with_per_version_shops_own_only_their_versions_shop():
    """Both baker's stalls say owner = [[Baker]], and the Baker page links each
    version to its own stall: shop1/shop2 Ardougne (8725, 8724), shop3 Kourend
    Castle (3208). Taking every Baker id for both stalls bound each id to two
    shops, so neither market baker could be traded with (tsps#1706)."""
    with open(config.DOCS_PATH / "shops-items-by-shop.json", encoding="utf-8") as f:
        shops = json.load(f)

    def baker_ids(shop):
        return sorted(
            npc_id
            for owner in shops[shop]["owners"]
            if owner["wiki_page"] == "Baker"
            for npc_id in owner["npc_ids"]
        )

    assert baker_ids("Ardougne Baker's Stall.") == [8724, 8725]
    assert baker_ids("Kourend Castle Baker's Stall.") == [3208]
    with open(config.DOCS_PATH / "shops-by-npc.json", encoding="utf-8") as f:
        by_npc = json.load(f)
    for npc_id, shop in (
        ("8724", "Ardougne Baker's Stall."),
        ("8725", "Ardougne Baker's Stall."),
        ("3208", "Kourend Castle Baker's Stall."),
    ):
        assert [s["shop_name"] for s in by_npc[npc_id]["shops"]] == [shop]


def test_owner_ids_fall_back_to_the_whole_page_when_it_links_no_shop():
    ids = {"Baker": [1, 2, 3], "Keeper": [4, 5]}
    linked = {"Baker": {"Stall A": {1, 2}, "Stall B": {3}}, "Keeper": {}}
    assert shop_owners._owner_ids("Baker", "Stall A", ids, linked) == [1, 2]
    assert shop_owners._owner_ids("Baker", "Stall B", ids, linked) == [3]
    assert shop_owners._owner_ids("Keeper", "Stall A", ids, linked) == [4, 5]


def test_shop_exports_regenerate_from_the_committed_wiki_cache(tmp_path, monkeypatch):
    """The committed shop exports are exactly what the committed wiki cache
    produces offline, run after run.

    A dump made from a newer, uncommitted page cache cannot be reproduced by
    anyone else (the 2026-10-03 dump stocked items the committed cache did not
    list), and a hand-patched export drifts from its source. Both fail here.
    """
    import shutil

    from scripts.shops import shops_properties

    data_dir = tmp_path / "data" / "shops"
    docs_dir = tmp_path / "docs"
    package_dir = tmp_path / "osrsreboxed"
    data_dir.mkdir(parents=True)
    docs_dir.mkdir()
    package_dir.mkdir()
    for name in (
        "shops-wiki-page-titles.json",
        "shops-wiki-page-text.json",
        "shop-owners-wiki-page-text.json",
        "shop-display-names.json",
        "shop-new-items.json",
        "shop-stock-recordings.json",
    ):
        shutil.copy(config.DATA_SHOPS_PATH / name, data_dir / name)
    shutil.copy(
        config.DOCS_PATH / "npcs-interactions.json", docs_dir / "npcs-interactions.json"
    )

    monkeypatch.setattr(config, "DATA_SHOPS_PATH", data_dir)
    monkeypatch.setattr(config, "DOCS_PATH", docs_dir)
    monkeypatch.setattr(config, "PACKAGE_PATH", package_dir)
    monkeypatch.setattr(
        shops_properties, "TITLES_FP", data_dir / "shops-wiki-page-titles.json"
    )
    monkeypatch.setattr(
        shops_properties, "TEXT_FP", data_dir / "shops-wiki-page-text.json"
    )
    monkeypatch.setattr(
        shop_owners, "SHOPS_TEXT_FP", data_dir / "shops-wiki-page-text.json"
    )
    monkeypatch.setattr(
        shop_owners, "OWNERS_TEXT_FP", data_dir / "shop-owners-wiki-page-text.json"
    )
    monkeypatch.setattr(shop_owners, "OWNERS_FP", data_dir / "shop-owners.json")

    root = Path(__file__).resolve().parent.parent
    committed = {
        "data/shops/shop-owners.json": data_dir / "shop-owners.json",
        "docs/shops-items-by-shop.json": docs_dir / "shops-items-by-shop.json",
        "docs/shops-by-npc.json": docs_dir / "shops-by-npc.json",
        "osrsreboxed/docs/shops-items-by-shop.json": package_dir
        / "docs"
        / "shops-items-by-shop.json",
    }
    for _ in range(2):
        shops_properties.process()
        shop_owners.process()
        shops_items.fetch()
        shops_items.process()
        for name, generated in committed.items():
            assert (
                generated.read_bytes() == (root / name).read_bytes()
            ), f"{name} does not regenerate from the committed wiki cache"


def test_storeline_sell_values_preserve_explicit_text_and_currency():
    wikitext = """{{StoreTableHead|currency=Tokkul}}
{{StoreLine|name=Raw karambwan|stock=10|sell=0}}
{{StoreLine|name=Raw karambwan|stock=10|sell=N/A|currency=coins}}
{{StoreLine|name=Raw karambwan|stock=10}}
{{StoreLine|name=Raw karambwan|stock=10|sell={{Coins|10}}}}
{{StoreLine|name=Raw karambwan|stock=10|sell=}}
{{StoreLine|name=Raw karambwan|stock=10|sell=   }}
{{StoreTableBottom}}"""
    rows = shops_items.parse_shop_items("Test shop", wikitext)
    assert [row.get("sell") for row in rows] == [
        "0",
        "N/A",
        None,
        "{{Coins|10}}",
        None,
        None,
    ], "StoreLine sell values must be retained"
    assert [row["currency"] for row in rows] == [
        "Tokkul",
        "coins",
        "Tokkul",
        "Tokkul",
        "Tokkul",
        "Tokkul",
    ]
    assert all("sell" not in rows[i] for i in (2, 4, 5))


def test_storeline_buy_values_are_kept_raw():
    wikitext = """{{StoreTableHead|hidebuy=y}}
{{StoreLine|name=Raw karambwan|stock=10|sell=40|buy=N/A}}
{{StoreLine|name=Raw karambwan|stock=10|sell=40|buy=12}}
{{StoreLine|name=Raw karambwan|stock=10|sell=40}}
{{StoreLine|name=Raw karambwan|stock=10|sell=40|buy=   }}
{{StoreTableBottom}}"""
    rows = shops_items.parse_shop_items("Test shop", wikitext)
    assert [row.get("buy") for row in rows] == ["N/A", "12", None, None]
    assert all("buy" not in rows[i] for i in (2, 3))


def test_shops_that_buy_nothing_export_buy_na_on_every_row():
    """The wiki marks a shop that buys nothing with buy=N/A on every StoreLine; the
    recordings show Farming Supplies refusing a sale (rsprox 231/03030, "You cannot
    sell to this shop."). The export keeps that so consumers can tell."""
    with open(
        Path(config.DOCS_PATH / "shops-items-by-shop.json"), encoding="utf-8"
    ) as f:
        shops = json.load(f)
    for name in ("Farming Supplies", "Blue Moon Inn"):
        rows = shops[name]["items"]
        assert rows and all(row.get("buy") == "N/A" for row in rows), name
    assert all("buy" not in row for row in shops["Rok's Chocs Box."]["items"])


def test_petes_vessel_export_retains_wiki_sell_price():
    with open(
        Path(config.DOCS_PATH / "shops-items-by-shop.json"), encoding="utf-8"
    ) as f:
        shops = json.load(f)
    row = next(
        item
        for item in shops["Petrified Pete's Ore Shop"]["items"]
        if item["id"] == 21539
    )
    assert (
        "sell" in row
    ), "Pete's exported vessel row must retain its StoreLine sell value"
    assert row["sell"] == "10000"


def test_process_exports_raw_sell_and_row_currency(tmp_path, monkeypatch):
    data = tmp_path / "data"
    docs = tmp_path / "docs"
    package = tmp_path / "package"
    data.mkdir()
    docs.mkdir()
    package.mkdir()
    rows = [
        {
            "type": "item",
            "id": 1,
            "stock": 1,
            "restock_time": None,
            "currency": "Tokkul",
            "sell": "0",
        },
        {
            "type": "item",
            "id": 2,
            "stock": 1,
            "restock_time": None,
            "currency": "coins",
            "sell": "N/A",
        },
        {
            "type": "item",
            "id": 3,
            "stock": 1,
            "restock_time": None,
            "currency": "Tokkul",
        },
        {
            "type": "item",
            "id": 4,
            "stock": 1,
            "restock_time": None,
            "currency": "Tokkul",
            "sell": "{{Coins|10}}",
        },
    ]
    rows.extend(
        [
            {
                "type": "item",
                "id": 5,
                "stock": 1,
                "restock_time": None,
                "currency": "Tokkul",
                "sell": "",
            },
            {
                "type": "item",
                "id": 6,
                "stock": 1,
                "restock_time": None,
                "currency": "Tokkul",
                "sell": "   ",
            },
        ]
    )
    (data / "shops-raw.json").write_text(
        json.dumps({"Test shop": {"shop_info": {"currency": "Tokkul"}, "items": rows}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(config, "DATA_SHOPS_PATH", data)
    monkeypatch.setattr(config, "DOCS_PATH", docs)
    monkeypatch.setattr(config, "PACKAGE_PATH", package)
    monkeypatch.setattr(shop_owners, "load", lambda: {})
    monkeypatch.setattr(shop_owners, "load_npc_options", lambda: {})
    shops_items.process()
    result = json.loads(
        (docs / "shops-items-by-shop.json").read_text(encoding="utf-8")
    )["Test shop"]["items"]
    assert [item.get("sell") for item in result] == [
        "0",
        "N/A",
        None,
        "{{Coins|10}}",
        None,
        None,
    ]
    assert result[1]["currency"] == "coins"
    assert all("currency" not in result[i] for i in (0, 2, 3, 4, 5))
    assert all("sell" not in result[i] for i in (2, 4, 5))
    assert (package / "docs" / "shops-items-by-shop.json").read_bytes() == (
        docs / "shops-items-by-shop.json"
    ).read_bytes()


def test_a_stray_closing_brace_does_not_swallow_the_next_parameter():
    """Worm Tongue's Wares writes "Buy=N/A}|column1=..." (one "}" too many). MediaWiki still splits on the "|", so the
    row buys nothing like its neighbours and column1 is its own parameter; the stray brace is dropped."""
    params = shops_items.parse_storeline_params(
        "Name=Colossal wyrm teleport scroll|Stock=inf|Sell=40|Buy=N/A}"
        "|column1={{Coins|{{GEP|Colossal wyrm teleport scroll|1}}/40 round 0}}"
    )
    assert params["buy"] == "N/A"
    assert params["column1"] == "{{Coins|{{GEP|Colossal wyrm teleport scroll|1}}/40 round 0}}"
    assert params["sell"] == "40"
    with open(Path(config.DOCS_PATH / "shops-items-by-shop.json"), encoding="utf-8") as f:
        shops = json.load(f)
    buys = [row["buy"] for row in shops["Worm Tongue's Wares"]["items"] if "buy" in row]
    assert buys and set(buys) == {"N/A"}, "every StoreLine buys nothing"


def test_stock_a_quest_adds_is_merged_into_the_shop():
    """Slayer Equipment gains reinforced goggles once A Porcine of Interest is done.

    The Wiki keeps the row in a second table under the quest's heading and the
    prose says completion makes the shop carry it, so the item is shop stock
    (a consumer can still hide it until the quest is complete). Rows the
    section repeats stay as the shop's own row.
    """
    with open(
        config.DATA_SHOPS_PATH / "shops-wiki-page-text.json", encoding="utf-8"
    ) as source_file:
        wikitext = json.load(source_file)["Slayer Equipment (shop)"]
    sections = shops_items.store_table_sections(wikitext)
    assert [added for added, _ in sections] == [False, True]
    assert "Reinforced goggles" in sections[1][1]
    items = shops_items.parse_shop_items("Slayer Equipment (shop)", wikitext)
    assert 24942 in [item["id"] for item in items if item.get("type") == "item"]


def test_duplicate_shop_and_league_tables_stay_out_of_the_stock():
    """The skill-cape sections are a duplicate shop and the league sections only
    exist on those worlds, so neither table is merged into the ordinary shop."""
    with open(
        config.DATA_SHOPS_PATH / "shops-wiki-page-text.json", encoding="utf-8"
    ) as source_file:
        pages = json.load(source_file)
    for name in [
        "Martin Thwait's Lost and Found.",
        "General Store (Canifis)",
    ]:
        assert len(shops_items.store_table_sections(pages[name])) == 1, name


def test_alternate_clothing_line_stays_out_of_alis_general_stock():
    """Ali's Clothing section says Siamun swaps the player between the Desert and
    Menaphite lines, so the Menaphite table (repeating the Rogue Trader line under
    its own heading) is an alternate shop, not stock the general table gains."""
    with open(
        config.DATA_SHOPS_PATH / "shops-wiki-page-text.json", encoding="utf-8"
    ) as source_file:
        wikitext = json.load(source_file)["Ali's Discount Wares."]
    sections = shops_items.store_table_sections(wikitext)
    assert [added for added, _ in sections] == [False]
    assert "Menaphite" not in sections[0][1]
    ids = {
        item["id"]
        for item in shops_items.parse_shop_items("Ali's Discount Wares.", wikitext)
        if item.get("type") == "item"
    }
    assert not ids & set(range(6392, 6408, 2)), "Menaphite gear is not general stock"


def test_a_store_table_head_with_nested_templates_is_read_whole():
    """Worm Tongue's Wares' head holds "{{plinkp|Coins}}/{{plinkp|Termites}}". Stopping at its first "}}" left
    "{{plinkp|Termites}}" in the stock section, read as a Termites row, and lost any parameter after it."""
    page = (
        "{{StoreTableHead|hidebuy=y|currency=Termites|column1={{plinkp|Coins}}/{{plinkp|Termites}}|buymultiplier=40}}\n"
        "{{StoreLine|Name=Amylase pack|Stock=inf|Sell=100}}\n"
        "{{StoreTableBottom}}"
    )
    start, end, params = shops_items.find_store_table_head(page)
    assert page[start:end].endswith("{{plinkp|Termites}}|buymultiplier=40}}")
    assert params.endswith("|buymultiplier=40")
    info = shops_items.parse_shop_info(page)
    assert info["currency"] == "Termites"
    assert info["buys_at"] == 40, "a parameter after a nested template still counts"


def test_no_exported_shop_row_is_a_stray_template():
    """Every exported row is a StoreLine: a row with no stock, no restock and no sell came from a template the head
    parse left behind (Termites, Tokkul, Coins, tickets, Marks of Grace)."""
    with open(Path(config.DOCS_PATH / "shops-items-by-shop.json"), encoding="utf-8") as f:
        shops = json.load(f)
    empty = [
        (name, row["id"])
        for name, shop in shops.items()
        for row in shop["items"]
        if row.get("stock") is None and row.get("restock_time") is None and "sell" not in row
    ]
    assert empty == []
    assert 30038 not in [row["id"] for row in shops["Worm Tongue's Wares"]["items"]], "no Termites row"
