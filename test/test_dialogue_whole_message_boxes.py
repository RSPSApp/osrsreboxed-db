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
