import json

import config
from scripts.dialogues import update


def test_a_document_section_is_read_as_its_paragraphs():
    raw = "\n".join(
        [
            "==Report==",
            "CLASSIFIED",
            "",
            "{{colour|blue|Age:}}<br/>",
            "Unknown.<br/>",
            "A wrapped line",
            "joins the next.",
            "",
            "Wilful{{sic}} end.",
        ]
    )
    issues = []
    parsed = update.parse_npc("Report", raw, set())
    steps = parsed["variants"]["report"]["steps"]
    assert steps == [
        dict(type="message", text="CLASSIFIED"),
        dict(type="message", text="Age:\nUnknown.\nA wrapped line joins the next."),
        dict(type="message", text="Wilful end."),
    ]
    assert parsed["review_issues"] == issues


def test_a_quote_block_around_the_document_is_not_text():
    raw = "\n".join(
        [
            "==IOU==",
            "<blockquote>I promise to pay.",
            "",
            "Signed,<br>",
            "Gregg</blockquote>",
        ]
    )
    steps = update.parse_npc("IOU", raw, set())["variants"]["iou"]["steps"]
    assert [step["text"] for step in steps] == ["I promise to pay.", "Signed,\nGregg"]


def test_notes_and_prose_beside_list_lines_or_speech_keep_their_lines():
    raw = "\n".join(
        [
            "==Note==",
            "This NPC has no dialogue; see the quest's transcript.",
            "==Mixed==",
            "Some editor's note.<br/>",
            "* '''Guard:''' Halt.",
            "==Speech==",
            "'''Guard:''' Halt.",
            "A stray note.<br/>",
        ]
    )
    parsed = update.parse_npc("Guard", raw, set())
    assert [s["type"] for s in parsed["variants"]["note"]["steps"]] == ["unparsed"]
    assert [s["type"] for s in parsed["variants"]["mixed"]["steps"]] == [
        "unparsed",
        "line",
    ]
    assert [s["type"] for s in parsed["variants"]["speech"]["steps"]] == [
        "line",
        "unparsed",
    ]


def test_wanted_commorb_dossiers_export_their_report_text():
    data = json.loads(
        (config.DOCS_PATH / "npc-dialogues.json").read_text(encoding="utf-8")
    )
    variants = data["Wanted!"]["variants"]
    for key, name, last in (
        (
            "commorb-files-playback-dossier-of-solus-dellagar",
            "Solus Dellagar",
            "of surviving a one on one assault are slim to none.",
        ),
        (
            "commorb-files-playback-dossier-of-lord-daquarius",
            "Lord Daquarius",
            "in which he is held by the rest of the Kinshra.",
        ),
        (
            "commorb-files-playback-dossier-of-zamorakian-research-mage",
            "Name Unknown",
            "seems.",
        ),
    ):
        steps = variants[key]
        assert all(step["type"] == "message" for step in steps), key
        assert [step["text"] for step in steps[:2]] == ["CLASSIFIED", name], key
        assert steps[-1]["text"] == "End of Report.", key
        assert steps[-2]["text"].endswith(last), key
