import json
import re

import config
from scripts.dialogues import update
from scripts.dialogues.compact import compact_record
from scripts.dialogues.hooks import enrich_records


def test_ordinary_bold_speaker_label_still_parses():
    assert update.parse_step("'''Monk:''' Hello.", [], 1) == {
        "type": "line",
        "speaker": "Monk",
        "text": "Hello.",
    }


def test_quoted_nowiki_speaker_keeps_quoted_identity():
    assert update.parse_step(
        "'''<nowiki>'Black-eye':</nowiki>''' Why, thanks.", [], 1
    ) == {
        "type": "line",
        "speaker": "'Black-eye'",
        "text": "Why, thanks.",
    }


def test_colon_inside_closing_quote_is_structural():
    assert update.parse_step(
        "'''<nowiki>'No fingers:'</nowiki>''' I do have many boots.", [], 1
    ) == {
        "type": "line",
        "speaker": "'No fingers'",
        "text": "I do have many boots.",
    }


def test_colon_outside_closing_quote_is_structural():
    assert update.parse_step(
        "'''<nowiki>'The Guns'</nowiki>:''' Shirt.", [], 1
    ) == {
        "type": "line",
        "speaker": "'The Guns'",
        "text": "Shirt.",
    }


def test_anchor_prefixed_quoted_speaker_keeps_both():
    assert update.parse_step(
        "{{anchor|guns}}'''<nowiki>'The Guns':</nowiki>''' Shirt.", [], 1
    ) == {
        "type": "line",
        "speaker": "'The Guns'",
        "text": "Shirt.",
        "_anchors": ["guns"],
    }


def test_non_speech_bold_text_stays_unparsed():
    node = update.parse_step("'''Note'''", [], 1)
    assert node == {"type": "unparsed", "raw": "'''Note'''"}
    assert update.gameplay_step(node, "Monk") == {"type": "unavailable"}


def test_cached_tower_of_life_parses_quoted_speakers():
    pages = json.loads(
        (config.DATA_PATH / "dialogues" / "quest-pages.json").read_text()
    )
    source = pages["Transcript:Tower of Life"]
    record = update.gameplay_npc(
        "Tower of Life", update.parse_npc("Tower of Life", source["wikitext"])
    )
    record["source"] = {
        "page": "Transcript:Tower of Life",
        "revision": source["revision"],
    }
    enrich_records({}, {"Tower of Life": record}, {}, update.clean)
    compact_record(record)

    expected = {
        "Why, thanks.": "'Black-eye'",
        "Bingo! Okay, now what takes 3 planks, 3 cloths and 3 nails to make, "
        "and helps remove light from a room?": "'Black-eye'",
        "Well... Urmph! Ye can 'ave me shirt...": "'The Guns'",
        "I do have many boots.": "'No fingers'",
    }
    found = {}
    old_ids = {"mZhTt4", "LZ3lbQ", "wT2tpz", "h5aJ8E"}

    def walk(nodes):
        for node in nodes:
            if isinstance(node, dict):
                if node.get("text") in expected:
                    found[node["text"]] = node
                assert node.get("id") not in old_ids
                walk(node.get("steps", []))
                walk(node.get("options", []))

    for steps in record["variants"].values():
        walk(steps)

    assert set(found) == set(expected)
    for text, speaker in expected.items():
        assert found[text]["speaker"] == speaker


def test_speaker_number_after_the_colon_is_the_numbered_speaker():
    assert update.parse_step(
        "'''Shadowy figure: (#2)''' Not to worry! Now we've got more!", [], 1
    ) == {
        "type": "line",
        "speaker": "Shadowy figure (#2)",
        "text": "Not to worry! Now we've got more!",
    }
    assert update.parse_step("'''Shadowy figure (#1):''' Of course!", [], 1)[
        "speaker"
    ] == "Shadowy figure (#1)"


def test_cached_darkness_of_hallowvale_bush_scene_keeps_the_werewolves():
    pages = json.loads(
        (config.DATA_PATH / "dialogues" / "quest-pages.json").read_text()
    )
    source = pages["Transcript:Darkness of Hallowvale"]
    record = update.gameplay_npc(
        "Darkness of Hallowvale",
        update.parse_npc("Darkness of Hallowvale", source["wikitext"]),
    )
    steps = record["variants"][
        "misthalin-diplomacy-searching-the-bush-outside-paterdomus-temple"
    ]
    lines = [
        (step.get("speaker"), step.get("text"))
        for step in steps
        if isinstance(step, dict) and step.get("type") == "line"
    ]
    assert lines[:5] == [
        ("Shadowy figure (#1)", "I told you to hide it properly!"),
        ("Shadowy figure (#2)", "Not to worry! Now we've got more!"),
        ("Shadowy figure (#1)", "Nah, we can't take her. It'll look suspicious."),
        ("Shadowy figure (#2)", "Let's go! Have you got the tithe?"),
        ("Shadowy figure (#1)", "Of course!"),
    ]
    assert not any(
        isinstance(step, dict) and step.get("type") == "unavailable" for step in steps
    )


def lines_of(source):
    parsed = update.parse_npc("Watson", source, nav_templates=set())
    return [
        (node["speaker"], node["text"]) if node["type"] == "line" else node["type"]
        for node in parsed["variants"]["standard-dialogue"]["steps"]
    ]


def test_bold_speaker_without_a_colon_is_the_speaker_the_page_names():
    assert lines_of(
        "==Standard dialogue==\n"
        "* '''Gary:''' Hello.\n"
        "* '''Gary''' Who's there?\n"
        "* '''Watson''' Here you go.\n"
        "* {{anchor|thanks}}'''Player''' Thanks.\n"
        "* '''Crunchy ''' {{overhead|*Whistle*}}\n"
    ) == [
        ("Gary", "Hello."),
        ("Gary", "Who's there?"),
        ("Watson", "Here you go."),
        ("Player", "Thanks."),
        ("Crunchy", "*Whistle*"),
    ]


def test_a_speaker_whose_bold_is_closed_in_the_wrong_place_still_speaks():
    assert lines_of(
        "==Standard dialogue==\n"
        "* '''Gary:''' Hello.\n"
        "* '''Gary''': Who's there?\n"
        "* '''Watson: Here: take it.\n"
        "* '''Crunchy: {{overhead|*Whistle*}}\n"
        "* '''Crunchy: {{overhead|*Whistle*}}'''\n"
        "* '''Gary, Crunchy''': {{overhead|Woo!}}\n"
        "* * '''Gary:''' Bye.\n"
    ) == [
        ("Gary", "Hello."),
        ("Gary", "Who's there?"),
        ("Watson", "Here: take it."),
        ("Crunchy", "*Whistle*"),
        ("Crunchy", "*Whistle*"),
        ("Gary, Crunchy", "Woo!"),
        ("Gary", "Bye."),
    ]


def test_other_bold_text_without_a_colon_is_not_speech():
    assert lines_of(
        "==Standard dialogue==\n"
        "* '''Gary:''' Hello.\n"
        "* '''Note''' This only happens once.\n"
        "* '''Note''': This only happens once.\n"
        "* '''Note: this only happens once.\n"
        "* '''Gary'''\n"
        "'''Gary''' is a ghost.\n"
    ) == [("Gary", "Hello.")] + ["unparsed"] * 5


def test_exported_speech_without_a_colon_keeps_its_speaker():
    records = json.loads(
        (config.DOCS_PATH / "npc-dialogues.json").read_text(encoding="utf-8")
    )
    mazchna = json.dumps(records["Mazchna"])
    assert '{"npc": "He will be made to pay, my friend, and I assure you' in mazchna
    assert '{"npc": "Then we will fight, side by side, my friend.' in mazchna
    assert '"unavailable"' not in mazchna
    # The Red Reef's display headings are bold prose, not a speaker.
    displays = [
        steps
        for key, steps in records["The Red Reef"]["variants"].items()
        if re.search(r"inspecting-the-\w+-display$", key)
    ]
    assert len(displays) == 4
    assert all(steps[0]["type"] == "unavailable" for steps in displays)
