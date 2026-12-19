"""The General's Shadow's miniquest transcript must stay in the export.

Its page is in "Category:Miniquest transcript" but was missing from the cached
quest sources, so General Khazard and the four scouts had no dialogue at all.
"""

import json

import pytest

import config
from scripts.dialogues.update import apply_capture_lines

PAGE = "The General's Shadow"


def load(name):
    return json.loads((config.DOCS_PATH / name).read_text(encoding="utf-8"))


def test_generals_shadow_variants_and_participants_are_exported():
    record = load("npc-dialogues.json")[PAGE]
    variants = record["variants"]
    for name in (
        "starting-the-miniquest",
        "talking-to-sin-seer",
        "returning-to-khazard",
        "the-four-scouts-scout-east-of-tai-bwo-wannai",
        "the-four-scouts-scout-south-of-the-tree-gnome-stronghold",
        "the-four-scouts-scout-near-falador",
        "the-four-scouts-scout-at-the-shantay-pass",
        "the-four-scouts-when-the-last-scout-is-found",
        "talking-to-khazard-after-finding-all-of-the-scouts",
        "entering-the-crevice-in-the-goblin-caves",
    ):
        assert variants[name], name

    index = load("npc-dialogue-index.json")
    # shadow_maj_khazard, the Sin Seer and the four shadow scouts.
    for npc_id in ("3510", "3511", "3512", "3513", "3514", "3515"):
        assert any(entry["page"] == f"Transcript:{PAGE}" for entry in index[npc_id])


def test_shantay_pass_scout_follows_the_revision_226_recording():
    source = json.loads(
        (config.DATA_PATH / "dialogues" / "capture-sources.json").read_text(encoding="utf-8")
    )[PAGE]
    page = json.loads(
        (config.DATA_PATH / "dialogues" / "quest-pages.json").read_text(encoding="utf-8")
    )[f"Transcript:{PAGE}"]
    assert source["revision"] == page["revision"]
    raw = apply_capture_lines(PAGE, page["wikitext"], source, page["revision"])
    assert raw == apply_capture_lines(PAGE, page["wikitext"], source, page["revision"])
    with pytest.raises(ValueError, match="Stale dialogue capture source"):
        apply_capture_lines(PAGE, "\n" + page["wikitext"], source, page["revision"])
    # Recording 1694 (revision 226, normal world), tick 5467.
    scout = json.dumps(load("npc-dialogues.json")[PAGE]["variants"]["the-four-scouts-scout-at-the-shantay-pass"])
    assert "One scout headed for a jungle and the other for the gnomes." in scout
    assert "headed for the jungle" not in scout
