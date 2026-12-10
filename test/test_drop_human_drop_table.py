"""Humans whose page carries its main table only as {{Human drop table}} keep their drops."""

import json
from pathlib import Path

import pytest

from osrsreboxed import items_api
from scripts.drops import drops_tables, drops_wikitext

ROOT = Path(__file__).parents[1]


@pytest.fixture(scope="module")
def corpus():
    pages = json.loads(
        (ROOT / "data/monsters/monsters-wiki-page-text.json").read_text(encoding="utf8")
    )
    templates = {
        title.removeprefix("Template:"): text
        for title, text in json.loads(
            (ROOT / "data/drops/included-templates-wiki-page-text.json").read_text(
                encoding="utf8"
            )
        ).items()
    }
    return pages, templates, drops_tables.ItemIdLookup(items_api.load())


@pytest.mark.parametrize("title", ["Man", "Woman", "Al Kharid warrior", "Afflicted"])
def test_the_shared_human_section_is_the_main_table(corpus, title):
    pages, templates, items = corpus
    assert "{{Human drop table" in pages[title]
    tables = drops_wikitext.parse_all_drop_tables(
        pages[title], included_templates=templates, page_title=title
    )
    main = [
        entry
        for table in tables
        for entry in drops_tables.build_table_json(
            drops_tables.build_table_spec(title, table, items)
        )["entries"]
    ]
    assert any(entry.get("name") == "Bones" and entry.get("always") for entry in main)
    assert any(entry.get("shared_table") == "herb" for entry in main)
    assert (
        sum(entry.get("weight", 0) for entry in main if not entry.get("always")) == 128
    )


def test_the_dump_has_the_human_tables():
    dump = json.loads(
        (ROOT / "docs/drops-json/npc-drops.json").read_text(encoding="utf8")
    )
    for table in ("man", "woman", "al_kharid_warrior", "afflicted", "thief"):
        assert dump["tables"][table]["entries"], table
