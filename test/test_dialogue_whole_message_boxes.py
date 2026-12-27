"""Lines the Wiki cuts after their first sentence, exported as the one message box live sends."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

KASONDE = (
    "If you need to fight one, try to do it away from the rest! I've got some stink bombs "
    "in that chest over there which do a pretty good job of attracting them."
)
BIGHEAD = (
    "'Always to slay enemies of Big High War God! Enemies must die!' "
    "This mean we slay other races who not believe."
)


def lines(value, speaker):
    if isinstance(value, dict):
        if value.get("type") == "line" and value.get("speaker") == speaker:
            yield value["text"]
        for child in value.values():
            yield from lines(child, speaker)
    elif isinstance(value, list):
        for child in value:
            yield from lines(child, speaker)


def test_the_cut_lines_export_whole():
    exported = json.loads((ROOT / "docs/npc-dialogues.json").read_text(encoding="utf-8"))
    for page, speaker, text in (
        # RSProx 1703 (revision 226.1) tick 2542
        ("Desert Treasure II - The Fallen Empire", "Kasonde", KASONDE),
        # RSProx 1694 (revision 226.1) tick 1115
        ("Land of the Goblins", "High Priest Bighead", BIGHEAD),
    ):
        said = list(lines(exported[page], speaker))
        assert text in said, page
        first = text.split("! ", 1)[0] + "!"
        assert first not in said, page


def test_desert_treasure_ii_lines_read_as_recorded():
    # RSProx 1703 (revision 226.1)
    page = json.loads((ROOT / "docs/npc-dialogues.json").read_text(encoding="utf-8"))[
        "Desert Treasure II - The Fallen Empire"
    ]
    kasonde = list(lines(page, "Kasonde"))
    # tick 3076: two boxes, where the Wiki writes one condensed line
    first = (
        "Well they don't. How could they? Can you even begin to imagine what it's like? "
        "Can you imagine knowing that you have no future?"
    )
    second = (
        "I spent every day working away, telling myself that it would lead to something! "
        "Telling myself that one day I'd finally be able to live my life! But it was all a lie. "
        "That was my life, and it was all so... meaningless!"
    )
    assert kasonde[kasonde.index(first) + 1] == second
    assert not any(text.startswith("Well they don't. I spent") for text in kasonde)
    # tick 4145
    assert "At the ritual site... you didn't find what you were looking for." in kasonde
    for speaker, recorded, wiki in (
        # tick 888
        ("Terry Balando", "archaeologists in the world had no knowledge", "has no knowledge"),
        # tick 1738
        ("Barus", "Sadly, that means some details have been lost to time.", "that does mean"),
        # tick 18004
        ("Azzanadra", "Allow me to grant you an upgraded version with some", "upgrade it with"),
    ):
        said = list(lines(page, speaker))
        assert any(recorded in text for text in said), speaker
        assert not any(wiki in text for text in said), speaker


def messages(value):
    if isinstance(value, dict):
        if value.get("type") == "message":
            yield value["text"]
        for child in value.values():
            yield from messages(child)
    elif isinstance(value, list):
        for child in value:
            yield from messages(child)


def test_efaritay_shows_old_coins():
    # RSProx 4288 (revision 239.1) tick 21955; Blood_moon_rises_p2 (revision 241.1) tick 1295
    exported = json.loads((ROOT / "docs/npc-dialogues.json").read_text(encoding="utf-8"))
    said = list(messages(exported["The Blood Moon Rises"]))
    assert "Efaritay shows you some old coins." in said
    assert "Efaritay shows you some hallowed marks." not in said


def npc_lines(value):
    if isinstance(value, dict):
        if isinstance(value.get("npc"), str):
            yield value["npc"]
        for child in value.values():
            yield from npc_lines(child)
    elif isinstance(value, list):
        for child in value:
            yield from npc_lines(child)


def test_lesser_fanatic_says_spawns_in_banknote_form():
    # RSProx 787 (revision 234.1, Grid Master world 679) tick 1957
    exported = json.loads((ROOT / "docs/npc-dialogues.json").read_text(encoding="utf-8"))
    said = list(npc_lines(exported["Lesser Fanatic"]))
    assert (
        "You can also telegrab Wine of Zamorak from spawns in the Wilderness in banknote form, "
        "and control which Obelisk you want to travel to."
    ) in said
    assert not any("spanws" in text or "banknote for," in text for text in said)
