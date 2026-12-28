# Shop items newer than the item database

A `StoreLine` names its item, and the item database gives the ID. An item a game
update adds is not there until the database is rebuilt on that cache revision, so
the shop would lose the row. `shop-new-items.json` gives the ID until then: item
name -> `id`, the revision of the item's Wiki page whose infobox declares it, and
the recordings that show the shop stocking it (transcript revision/recording, the
line in the `update_inv_full` the shop sends, and the inventory gameval).

`shops_items` reads it only for a name the item database does not resolve. Once
the database holds the item, the dump stops with "Stale new shop item"; remove the
row then.

- Painted shortsword (34766), kiteshield (34769) and shortbow (34772): added to
  Diango's Toy Store on 11 November 2026 (Wiki page revision 15441814), after the
  database's revision 242. A normal members world stocks 30 of each (243/975843
  tick 340).

Regenerate offline from the checked-in raw shops, owners and NPC options:

```sh
python -c "from scripts.shops import shops_properties, shops_items; shops_properties.process(); shops_items.fetch(); shops_items.process()"
```

Run `test/test_shop_new_items.py` and `test/test_shops_database.py`, then repeat
generation and compare output bytes. Never edit the exports.
