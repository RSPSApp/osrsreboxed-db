"""A drop row that reuses another row's note outside group d exports that note."""

from scripts.drops.drops_wikitext import parse_all_drop_tables
from scripts.drops.update import load_monster_wikitext

ON_TASK = "The rarity changes to 1/2,000 while on a wyrm Slayer task."


def notes_of(text):
    return {
        drop.name: drop.notes
        for table in parse_all_drop_tables(text)
        for drop in table.drops
    }


def page(*rows):
    return "{{Infobox Monster\n|id = 1\n}}\n==Drops==\n===Other===\n" + "\n".join(
        f"{{{{DropsLine|name={name}|quantity=1|rarity=1/100|raritynotes={note}}}}}"
        for name, note in rows
    )


def test_wyrm_rows_that_reuse_the_on_task_note_export_it():
    notes = notes_of(load_monster_wikitext()["Wyrm"])
    for name in (
        "Dragon shortsword",
        "Dragon harpoon",
        "Dragon knife",
        "Dragon thrownaxe",
    ):
        assert notes[name] == [ON_TASK]
    assert notes["Dragon dagger"] == []


def test_a_reused_note_is_read_only_within_its_own_group():
    notes = notes_of(
        page(
            ("Shark", '<ref group="a" name="x">First note.</ref>'),
            ("Coal", '<ref name="x" group="b">Second note.</ref>'),
            ("Coins", "<ref name=x group=a />"),
            ("Bones", "<ref name=x group=b/>"),
            ("Ashes", "<ref name=x group=c />"),
            ("Feather", "<ref name=x />"),
        )
    )
    assert notes["Coins"] == ["First note."]
    assert notes["Bones"] == ["Second note."]
    assert notes["Ashes"] == []
    assert notes["Feather"] == []


def test_a_note_that_no_drop_row_defines_stays_out():
    text = page(("Coins", "<ref name=x group=a />"))
    assert notes_of(text + "\n<ref name=x group=a>Prose.</ref>")["Coins"] == []
