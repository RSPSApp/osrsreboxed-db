"""An item newer than the item database keeps its shop row until the database has it."""

import json

import pytest

import config
from scripts.shops import shops_items

SOURCE = {"recording": "243/975843", "line": 11014, "inventory": "aprilfoolshorseshop"}
SHOP = """{{StoreTableHead|sellmultiplier=1500|buymultiplier=500|delta=20}}
{{StoreLine|name=Brown toy horsey|stock=5|restock=20}}
{{StoreLine|name=Item of a later update|stock=30|sell=45|buy=|restock=20}}
{{StoreTableBottom}}"""


def write_new_items(folder, entries, monkeypatch):
    (folder / "shop-new-items.json").write_text(json.dumps(entries), encoding="utf-8")
    monkeypatch.setattr(config, "DATA_SHOPS_PATH", folder)


def test_a_new_item_resolves_only_through_its_entry(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_SHOPS_PATH", tmp_path)
    rows = shops_items.parse_shop_items("Test shop", SHOP)
    assert [row.get("id") for row in rows] == [2520, None]
    write_new_items(
        tmp_path,
        {"Item of a later update": {"id": 999999, "wiki_revision": 1, "sources": [SOURCE]}},
        monkeypatch,
    )
    rows = shops_items.parse_shop_items("Test shop", SHOP)
    assert [row.get("id") for row in rows] == [2520, 999999]


@pytest.mark.parametrize(
    "name, item_id", [("Brown toy horsey", 999999), ("Another name", 2520)]
)
def test_an_item_the_database_has_stops_the_dump(name, item_id, tmp_path, monkeypatch):
    entry = {"id": item_id, "wiki_revision": 1, "sources": [SOURCE]}
    write_new_items(tmp_path, {name: entry}, monkeypatch)
    with pytest.raises(ValueError, match="Stale new shop item"):
        shops_items.load_new_items()


def test_diango_stocks_the_painted_equipment_as_recorded():
    """243/975843 tick 340: 30 of each, between the Disk of Returning and the oculus orb."""
    export = json.loads(
        (config.DOCS_PATH / "shops-items-by-shop.json").read_text(encoding="utf-8")
    )
    items = export["Diango's Toy Store"]["items"]
    ids = [item["id"] for item in items]
    assert ids[ids.index(981) :] == [981, 34766, 34769, 34772, 22364]
    assert [i["stock"] for i in items if i["id"] in (34766, 34769, 34772)] == [30] * 3
