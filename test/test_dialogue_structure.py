"""Structural source navigation: labels, menus, sections and complement conditions."""

import copy
import json
from pathlib import Path

import pytest

from scripts.dialogues import update
from scripts.dialogues.flow import resolve_navigation
from scripts.dialogues.hooks import annotate, enrich_records, walk


def record(name, raw):
    value = update.gameplay_npc(name, update.parse_npc(name, raw))
    value["source"] = {"page": "Transcript:" + name, "revision": 1}
    return value


def enrich(name, raw):
    value = record(name, raw)
    enrich_records({}, {name: value}, {}, update.clean)
    return value


def follow(record, steps, visiting=frozenset()):
    result = []
    for node in steps:
        if node.get("type") == "call" and node["branch"] not in visiting:
            result.extend(
                follow(
                    record,
                    record["branches"][node["branch"]],
                    visiting | {node["branch"]},
                )
            )
        elif node.get("type") == "jump" and node.get("steps"):
            result.extend(follow(record, node["steps"], visiting))
        else:
            result.append(node)
    return result


def test_jossik_raw_wiki_menu_has_only_three_initial_god_choices():
    """Revision 15284276 ends this menu with a second, bodyless Guthix topt."""
    fixture = Path(__file__).parent / "fixtures/dialogues/jossik-15284276.wiki"
    raw = fixture.read_text()
    assert "** {{topt|Guthix}}\n* {{tact|If the player does not have" in raw
    parsed = update.parse_npc("Jossik", raw)
    menu = parsed["variants"]["initial-dialogue-after-horror-from-the-deep"]["steps"][
        2
    ]["steps"][3]
    assert [option["text"] for option in menu["options"]] == [
        "Saradomin",
        "Zamorak",
        "Guthix",
    ]
    # Keep the three real branches and the confirmation menu's distinct fourth choice.
    for option in menu["options"]:
        confirmation = option["steps"][2]
        assert [choice["text"] for choice in confirmation["options"]] == [
            "Saradomin",
            "Zamorak",
            "Guthix",
            "I wish it were one of the other gods.",
        ]
    grants = [
        choice["steps"][2]["text"]
        for choice in menu["options"][0]["steps"][2]["options"][:3]
    ]
    assert grants == [
        "Damaged book (Saradomin)",
        "Damaged book (Zamorak)",
        "Damaged book (Guthix)",
    ]


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("* {{tselect}}\n* {{topt|Take}}\n** '''Player:''' Take.\n* {{topt|Take}}", 1),
        ("* {{tselect}}\n* {{topt|Take}}\n* {{topt|Take}}", 2),
        ("* {{tselect}}\n* {{topt|Take}}\n** '''Player:''' Take.\n* {{topt|Exit}}", 2),
        (
            "* {{tselect}}\n* {{topt|Take}}\n** '''Player:''' Take.\n* {{topt|Take}}\n* {{topt|Exit}}",
            3,
        ),
        (
            "* {{tselect}}\n* {{topt|Take}}\n** '''Player:''' Take.\n* {{topt|Take|cond=If the player has coins:}}",
            2,
        ),
        (
            "* {{tselect}}\n* {{topt|Take|cond=If the player has coins:}}\n** '''Player:''' Take.\n* {{topt|Take}}",
            2,
        ),
        (
            "* {{tselect}}\n* {{topt|Take}}\n** '''Player:''' Take.\n* {{topt|Take}}\n** '''Player:''' Another reply.",
            2,
        ),
        (
            "* {{tselect}}\n* {{topt|Take}}\n** '''Player:''' Take.\n* {{topt|Take}}\n** {{tact|receives=[[Coins]]}}",
            2,
        ),
        (
            "* {{tselect}}\n* {{topt|Take}}\n** '''Player:''' Take.\n* {{topt|Take}}\n** {{tact|end}}",
            2,
        ),
        (
            "* {{tselect}}\n* {{topt|Take}}\n** '''Player:''' Take.\n* {{topt|quest=no|Take}}",
            2,
        ),
        (
            "* {{tselect}}\n* {{topt|Take}}\n** '''Player:''' Take.\n* {{anchor|last}}{{topt|Take}}",
            2,
        ),
        ("* {{trandom}}\n* {{topt|Take}}\n** '''Player:''' Take.\n* {{topt|Take}}", 2),
    ],
)
def test_trailing_empty_duplicate_stub_keeps_meaningful_choices(raw, expected):
    parsed = update.parse_npc("A person", "==Standard dialogue==\n" + raw)
    menu = parsed["variants"]["standard-dialogue"]["steps"][0]
    assert len(menu["options"]) == expected


def test_only_the_original_last_duplicate_stub_is_removed():
    parsed = update.parse_npc(
        "A person",
        """==Standard dialogue==
* {{tselect}}
* {{topt|A}}
** '''Player:''' A.
* {{topt|B}}
** '''Player:''' B.
* {{topt|A}}
* {{topt|B}}
""",
    )
    options = parsed["variants"]["standard-dialogue"]["steps"][0]["options"]
    assert [option["text"] for option in options] == ["A", "B", "A"]
    assert not options[-1]["steps"], "the originally nontrailing A stub remains"


def test_long_option_matches_unique_spoken_line_without_articles():
    value = enrich(
        "A quest",
        """==Before==
* '''Smith:''' Hello.
* {{tselect}}
* {{topt|Yes.}}
** '''Player:''' Yes, I will get you the materials.
** '''Smith:''' Bring me clay.
==Attempting==
* '''Smith:''' Not again.
* {{tselect}}
* {{topt|Yes, I will get you materials.}}
** {{tact|above}}
""",
    )
    before = value["variants"]["before"][1]["options"][0]["steps"]
    option = value["variants"]["attempting"][1]["options"][0]
    assert "reference" not in option["steps"][0]
    assert follow(value, option["steps"]) == before


def test_long_option_match_must_be_unique_and_whole_utterance():
    value = enrich(
        "A quest",
        """==Before==
* '''Smith:''' Hello.
* {{tselect}}
* {{topt|One.}}
** '''Player:''' Yes, I will get you the materials.
** '''Smith:''' First.
* {{topt|Two.}}
** '''Player:''' Yes, I will get you the materials.
** '''Smith:''' Second.
==Attempting==
* '''Smith:''' Not again.
* {{tselect}}
* {{topt|Yes, I will get you materials.}}
** {{tact|above}}
""",
    )
    option = value["variants"]["attempting"][1]["options"][0]
    assert option["steps"][0]["reference"] == "above"


def test_long_label_must_introduce_the_target_body_not_match_later_speech():
    value = enrich(
        "A quest",
        """==Before==
* '''Smith:''' Hello.
* {{tselect}}
* {{topt|Unrelated topic}}
** '''Smith:''' A different introduction.
** '''Player:''' Yes, I will get you the materials.
** '''Smith:''' Later reply.
==Attempting==
* '''Smith:''' Not again.
* {{tselect}}
* {{topt|Yes, I will get you materials.}}
** {{tact|above}}
""",
    )
    option = value["variants"]["attempting"][1]["options"][0]
    assert option["steps"][0]["reference"] == "above"


def test_partial_utterance_is_not_an_anchor():
    value = enrich(
        "A quest",
        """==Before==
* '''Smith:''' Hello.
* {{tselect}}
* {{topt|Yes.}}
** '''Player:''' Yes, I will get you lots of materials.
** '''Smith:''' Bring me clay.
==Attempting==
* '''Smith:''' Not again.
* {{tselect}}
* {{topt|Yes, I will get you materials.}}
** {{tact|above}}
""",
    )
    option = value["variants"]["attempting"][1]["options"][0]
    assert option["steps"][0]["reference"] == "above"


def test_nested_below_finds_the_outer_option_body_not_the_next_sibling():
    value = enrich(
        "A quest",
        """==Talk==
* '''Guide:''' Hello.
* {{tselect}}
* {{topt|Who are you?}}
** '''Player:''' Who are you?
** '''Guide:''' A guide.
** {{topt|So what are you doing here?}}
*** {{tact|below}}
** {{topt|See you around.}}
*** {{tact|below}}
* {{topt|What's a guide doing here?}}
** {{tcond|If the player already asked "Who are you?":}}
*** '''Player:''' So what are you doing here?
*** '''Guide:''' Existing reply.
*** {{tact|continues}}
** {{tcond|If the player did not ask "Who are you?":}}
*** '''Player:''' What's a guide doing here?
*** '''Guide:''' Another reply.
*** {{tact|continues}}
** '''Player:''' Later speech.
** {{tact|end}}
* {{topt|See you around.}}
** '''Player:''' See you.
** {{tact|end}}
""",
    )
    inner = value["variants"]["talk"][1]["options"][0]["steps"][2]["options"][0]
    assert "reference" not in inner["steps"][0]
    expanded = follow(value, inner["steps"])
    assert [node.get("type") for node in expanded[:2]] == ["condition", "condition"]
    assert expanded[2]["player"] == "Later speech."
    assert all(node.get("player") != "See you." for node in expanded)


def test_short_label_uses_the_whole_menu_in_the_immediately_following_section():
    value = enrich(
        "A quest",
        """==Talking to Guide==
* '''Guide:''' Hello.
* {{tselect}}
* {{topt|Yes.}}
** {{tact|below}}
* {{topt|No.}}
** '''Player:''' No thanks.
** '''Guide:''' A shame.
** {{tact|end}}
==Talking to Guide after declining==
* '''Guide:''' Changed your mind?
* {{tselect}}
* {{topt|Yes.}}
** '''Player:''' I will help.
** '''Guide:''' Great!
** {{tact|end}}
* {{topt|No.}}
** '''Player:''' Still no.
** {{tact|end}}
""",
    )
    option = value["variants"]["talking-to-guide"][1]["options"][0]
    expanded = follow(value, option["steps"])
    assert expanded[0]["player"] == "I will help."
    assert all(node.get("player") != "No thanks." for node in expanded)


def test_short_label_does_not_reach_across_a_non_adjacent_section_or_guess():
    value = enrich(
        "A quest",
        """==Talking to Guide==
* '''Guide:''' Hello.
* {{tselect}}
* {{topt|Yes.}}
** {{tact|below}}
* {{topt|No.}}
** '''Player:''' No thanks.
** '''Guide:''' A shame.
** {{tact|end}}
==Middle==
* '''Guide:''' Something else.
==Talking to Guide after declining==
* '''Guide:''' Changed your mind?
* {{tselect}}
* {{topt|Yes.}}
** '''Player:''' I will help.
** {{tact|end}}
* {{topt|No.}}
** {{tact|end}}
""",
    )
    option = value["variants"]["talking-to-guide"][1]["options"][0]
    assert option["steps"][0]["reference"] == "below"


def test_below_resumes_the_complementary_condition_tail_without_its_reply():
    value = enrich(
        "A quest",
        """==Returning==
* '''Guide:''' Have you found it?
* '''Player:''' I have news.
* {{tcond|If the player has not completed Helper:}}
** '''Player:''' Alternative reply.
** {{tact|below}}
* {{tcond|If the player has completed Helper:}}
** '''Player:''' Different reply.
** '''Guide:''' Shared tail.
** '''Player:''' Final speech.
""",
    )
    condition = value["variants"]["returning"][2]
    expanded = follow(value, condition["steps"])
    assert expanded[0]["player"] == "Alternative reply."
    assert expanded[1]["text"] == "Shared tail."
    assert expanded[2]["player"] == "Final speech."
    assert all(node.get("player") != "Different reply." for node in expanded)


def test_below_requires_complementary_conditions():
    value = enrich(
        "A quest",
        """==Returning==
* '''Guide:''' Have you found it?
* '''Player:''' I have news.
* {{tcond|If the player has finished First:}}
** '''Player:''' Alternative reply.
** {{tact|below}}
* {{tcond|If the player has finished Second:}}
** '''Player:''' Different reply.
** '''Guide:''' Shared tail.
""",
    )
    condition = value["variants"]["returning"][2]
    assert condition["steps"][1]["reference"] == "below"


def test_repeated_long_option_normalizes_case_and_skips_its_spoken_prefix():
    value = enrich(
        "A quest",
        """==Talk==
* '''Guide:''' Hello.
* {{tselect}}
* {{topt|Yes, ok. Do you know WHY you're a ghost?}}
** '''Player:''' Yes, ok. Do you know WHY you're a ghost?
** '''Guide:''' Nope. I just know I can't do much of anything like this!
** '''Guide:''' Ooh, thank you. That would be such a great relief!
* {{topt|No, you're scary!}}
** {{tact|end}}
==Again==
* '''Guide:''' Look at the amulet.
* {{tselect}}
* {{topt|Yes, ok. Do you know why you're a ghost?}}
** {{tact|above}}
* {{topt|No, you're scary!}}
** {{tact|end}}
""",
    )
    option = value["variants"]["again"][1]["options"][0]
    expanded = follow(value, option["steps"])
    assert (
        expanded[0]["text"]
        == "Nope. I just know I can't do much of anything like this!"
    )
    assert expanded[1]["text"] == "Ooh, thank you. That would be such a great relief!"
    assert all("player" not in node for node in expanded[:1])


def test_bare_above_after_a_unique_npc_line_is_not_guessed():
    value = enrich(
        "A quest",
        """==Talk==
* '''Guide:''' Hello.
* {{tselect}}
* {{topt|Yes, ok. Do you know WHY you're a ghost?}}
** '''Player:''' Yes, ok. Do you know WHY you're a ghost?
** '''Guide:''' Nope. I just know I can't do much of anything like this!
** {{tact|above}}
* {{topt|No, you're scary!}}
** {{tact|end}}
""",
    )
    option = value["variants"]["talk"][1]["options"][0]
    assert option["steps"][2]["reference"] == "above"


def test_reviewed_source_anchor_reuses_the_tail_and_rejects_stale_inputs():
    value = record(
        "A quest",
        """==Talk==
* {{tselect}}
* {{topt|First route}}
** '''Guide:''' Earlier reply.
** '''Player:''' Shared continuation.
** '''Guide:''' The task is accepted.
* {{topt|Other route}}
** '''Guide:''' Different reply.
** {{tact|above}}
""",
    )
    annotate(value["variants"]["talk"], "Transcript:A quest#talk", {})
    menu = value["variants"]["talk"][0]
    destination = menu["options"][0]["steps"][0]["id"]
    source = menu["options"][1]["steps"][1]["id"]
    anchors = {source: {"expected": "above", "after": destination}}
    resolved = copy.deepcopy(value)
    resolve_navigation(resolved, anchors)
    expanded = follow(resolved, resolved["variants"]["talk"][0]["options"][1]["steps"])
    assert expanded[1]["player"] == "Shared continuation."
    assert expanded[2]["text"] == "The task is accepted."
    assert all(node.get("text") != "Earlier reply." for node in expanded)

    for stale in ("source", "destination", "reference", "duplicate"):
        changed = copy.deepcopy(value)
        nodes = {node["id"]: node for node in walk(changed["variants"]["talk"])}
        if stale == "source":
            nodes[source]["id"] = "changed"
        elif stale == "destination":
            nodes[destination]["id"] = "changed"
        elif stale == "reference":
            nodes[source]["reference"] = "below"
        else:
            changed["variants"]["talk"].append(copy.deepcopy(nodes[destination]))
        with pytest.raises(ValueError, match="Stale dialogue navigation anchor"):
            resolve_navigation(changed, anchors)


URCHIN = """==Standard dialogue==
===Subsequent dialogue===
* {{tcond|If the player has not met the leader:}}
** '''Lucia:''' Go chat to them!
** {{tact|continue|below}}
* {{tcond|If the player has met the leader:}}
** '''Lucia:''' A fine day for stealing.
** {{tact|continue|below}}
* {{tselect|Select an Option}}
* {{topt|I could do with some information on houses.}}
** {{tselect|Pay 15 valuables for information?}}
** {{topt|Yes.}}
*** {{tcond|If the homeowner is about to leave:}}
**** '''Lucia:''' I hear that [Caius] might be leaving soon.
**** {{tact|continue|below}}
*** {{tcond|If this is the first time:}}
**** '''Lucia:''' Looks like [Caius] isn't home right now. Go quickly!
**** {{tact|continue|below}}
*** {{tcond|If the player already received intel:}}
**** '''Lucia:''' Already forgotten?
**** {{tact|continue|below}}
**** '''Lucia:''' Do you want me to point you in the right direction? {{Anchor|below}}
***** {{tselect|Select an Option}}
***** {{topt|Yes please.}}
****** '''Player:''' Yes please.
****** {{tact|end}}
***** {{topt|I'll find my own way.}}
****** '''Player:''' I'll find my own way.
****** {{tact|end}}
** {{topt|No.}}
*** '''Lucia:''' Suit yourself.
*** {{tact|end}}
* {{topt|I'd better get going.}}
** {{tact|end}}
"""


def test_condition_run_continue_resumes_at_the_anchored_tail_after_the_run():
    """Lucia: `{{tact|continue|below}}` names the `{{Anchor|below}}` that the
    Wiki nests under the last condition; the tail belongs after the whole run."""
    value = record("Lucia", URCHIN)
    resolve_navigation(value)
    steps = value["variants"]["standard-dialogue-subsequent-dialogue"]
    yes = steps[2]["options"][0]["steps"][0]["options"][0]["steps"]
    assert [node.get("type") for node in yes] == [
        "condition",
        "condition",
        "condition",
        None,
    ]
    assert yes[3]["npc"] == "Do you want me to point you in the right direction?"
    assert [option["text"] for option in yes[3]["steps"][0]["options"]] == [
        "Yes please.",
        "I'll find my own way.",
    ]
    for condition in yes[:3]:
        assert condition["steps"][-1]["reference"] == "continue"
        assert not any(
            "npc" in node and "point you" in node["npc"] for node in condition["steps"]
        )
    # A run whose last condition has no anchored tail is left as written: the
    # page's only anchor sits in a later menu, not in that run.
    assert [node.get("type") for node in steps] == ["condition", "condition", "choice"]
    assert steps[1]["steps"][-1]["reference"] == "continue"
    assert "_continue_to" not in str(value) and "_anchors" not in str(value)


def test_condition_run_keeps_a_tail_no_sibling_continue_names():
    value = record(
        "Lucia",
        URCHIN.replace(
            "**** '''Lucia:''' I hear that [Caius] might be leaving soon.\n**** {{tact|continue|below}}",
            "**** '''Lucia:''' I hear that [Caius] might be leaving soon.\n**** {{tact|end}}",
        ).replace(
            "**** '''Lucia:''' Looks like [Caius] isn't home right now. Go quickly!\n**** {{tact|continue|below}}",
            "**** '''Lucia:''' Looks like [Caius] isn't home right now. Go quickly!\n**** {{tact|continue|elsewhere}}",
        ),
    )
    resolve_navigation(value)
    steps = value["variants"]["standard-dialogue-subsequent-dialogue"]
    yes = steps[2]["options"][0]["steps"][0]["options"][0]["steps"]
    assert len(yes) == 3
    assert yes[2]["steps"][-1]["npc"].startswith("Do you want me to point you")


def test_reviewed_source_anchor_can_start_at_a_branch_first_node():
    """`at` starts at the named node: a branch's first node has nothing to resume after."""
    value = record(
        "Lucia",
        """==Talk==
* {{tselect}}
* {{topt|Yes.}}
** {{tcond|If the homeowner is about to leave:}}
*** '''Lucia:''' I hear that [Caius] might be leaving soon.
** {{tcond|If this is the first time:}}
*** '''Lucia:''' Looks like [Caius] isn't home right now.
* {{topt|Yes, don't ask me again.}}
** {{tact|above}}
""",
    )
    annotate(value["variants"]["talk"], "Transcript:Lucia#talk", {})
    menu = value["variants"]["talk"][0]
    destination = menu["options"][0]["steps"][0]["id"]
    source = menu["options"][1]["steps"][0]["id"]
    resolved = copy.deepcopy(value)
    resolve_navigation(resolved, {source: {"expected": "above", "at": destination}})
    expanded = follow(resolved, resolved["variants"]["talk"][0]["options"][1]["steps"])
    assert [node["text"] for node in expanded] == [
        "If the homeowner is about to leave:",
        "If this is the first time:",
    ]
    for invalid in (
        {"expected": "above"},
        {"expected": "above", "at": destination, "after": destination},
    ):
        with pytest.raises(ValueError, match="Invalid dialogue navigation anchor"):
            resolve_navigation(copy.deepcopy(value), {source: invalid})


def test_bare_back_option_on_a_later_menu_page_returns_to_the_previous_page():
    """Lunar Diplomacy's "Prev" before "The trousers" has no `{{tact|previous}}` on the wiki."""
    value = record(
        "Oneiromancer",
        """==Lunar clothing==
* {{tselect|Select an Option}}
* {{topt|The cape}}
** '''Player:''' The cape.
* {{topt|Next}}
** {{tselect|Select an Option}}
** {{topt|Prev}}
*** {{tact|previous}}
** {{topt|Next}}
*** {{tselect|Select an Option}}
*** {{topt|Prev}}
*** {{topt|The ring}}
**** '''Player:''' The ring.
*** {{topt|Exit}}
* {{topt|Previous options...}}
""",
    )
    first = value["variants"]["lunar-clothing"][0]
    second = first["options"][1]["steps"][0]
    third = second["options"][1]["steps"][0]
    previous = [{"type": "jump", "reference": "previous"}]
    assert second["options"][0]["steps"] == previous, "the wiki's own back jump"
    labels = [option["text"] for option in third["options"]]
    assert labels == ["Prev", "The ring", "Exit"]
    assert third["options"][0]["steps"] == previous, "the bare one gets the same"
    assert not third["options"][2].get("steps"), "not every empty option"
    assert not first["options"][2].get("steps"), "a first page has none"


def test_back_option_is_filled_only_when_empty_and_on_a_page_opened_by_a_menu():
    value = record(
        "Banker",
        """==Talk==
* '''Banker:''' Hello.
* {{topt|More options...}}
** '''Banker:''' More?
** {{tselect|Select an Option}}
** {{topt|Previous...}}
** {{topt|Don't mind me.}}
* {{topt|Bank}}
** {{tselect|Select an Option}}
** {{topt|Previous options...}}
*** '''Player:''' Go back.
""",
    )
    menu = value["variants"]["talk"][1]
    after_line = menu["options"][0]["steps"][1]
    # A menu after a line is not a page of the menu above.
    assert not after_line["options"][0].get("steps")
    with_body = menu["options"][1]["steps"][0]
    assert with_body["options"][0]["steps"] == [{"player": "Go back."}]


def test_previous_is_a_back_option_only_on_a_page_a_paging_option_opened():
    """A topic submenu's "Previous..." is not a later page; "Return to previous menu" is a way back."""
    value = record(
        "Daero",
        """==Briefing==
* {{tselect|Select an Option}}
* {{topt|Talk about the journey...}}
** {{tselect|Select an Option}}
** {{topt|Previous...}}
** {{topt|Return to previous menu}}
* {{topt|Leave...}}
""",
    )
    submenu = value["variants"]["briefing"][0]["options"][0]["steps"][0]
    previous, back = submenu["options"]
    assert not previous.get("steps"), "opened by a topic, not a paging option"
    assert back["steps"] == [{"type": "jump", "reference": "previous"}]


def test_lone_player_condition_option_is_a_condition():
    """Wizard Jalarast writes his non-members branch as `{{topt}}`; it is not a menu."""
    value = record(
        "Wizard Jalarast",
        """==Standard dialogue==
* {{topt|Can you make me some armour please?}}
** '''Player:''' Can you make me some armour please?
** '''Wizard Jalarast:''' Certainly, what would you like me to make?
** {{topt|If the player is on a non-members world:}}
*** '''Wizard Jalarast:''' I'm sorry, but I can't do that right now.
*** {{tact|members}}
** {{tact|Continues with shop dialogue.}}
""",
    )
    first = value["variants"]["standard-dialogue"][0]
    steps = follow(value, first["options"][0]["steps"])
    kinds = [step.get("type") for step in steps]
    assert "choice" not in kinds, "no one-option menu of condition prose"
    condition = next(step for step in steps if step.get("type") == "condition")
    assert condition["text"] == "If the player is on a non-members world:"
    assert follow(value, condition["steps"])[0]["npc"] == (
        "I'm sorry, but I can't do that right now."
    )
    assert steps[-1]["text"] == "Continues with shop dialogue."


def test_post_option_condition_stays_with_its_option_in_one_menu():
    """Wise Old Man's tcond between two topts follows the option, not a second menu."""
    value = record(
        "Wise Old Man",
        """==Subsequent dialogue==
* '''Wise Old Man:''' Greetings.
* {{tselect|Select an option}}
* {{topt|Can I get another hood for my Quest Point Cape?}}
** '''Player:''' Can I get another hood for my Quest Point Cape?
** {{tbox|The Wise Old Man hands you a free hood.}}
* {{tcond|If the player has no inventory space:}}
** '''Wise Old Man:''' You don't appear to have enough space in your inventory.
** {{tact|above}}
* {{topt|Can I buy a Quest Point Cape, please?}}
** '''Player:''' Can I buy a Quest Point Cape, please?
* {{topt|More...}}
** {{topt|Could you check my items for junk, please?}}
""",
    )
    steps = value["variants"]["subsequent-dialogue"]
    menus = [step for step in steps if step.get("type") == "choice"]
    assert len(menus) == 1
    assert [option["text"] for option in menus[0]["options"]] == [
        "Can I get another hood for my Quest Point Cape?",
        "Can I buy a Quest Point Cape, please?",
        "More...",
    ]
    hood = menus[0]["options"][0]
    conditions = [step for step in hood["steps"] if step.get("type") == "condition"]
    assert [condition["text"] for condition in conditions] == [
        "If the player has no inventory space:"
    ]
    assert follow(value, conditions[0]["steps"])[0]["npc"].startswith(
        "You don't appear"
    )
    more = menus[0]["options"][2]
    more_menu = next(step for step in more["steps"] if step.get("type") == "choice")
    assert [option["text"] for option in more_menu["options"]] == [
        "Could you check my items for junk, please?"
    ]


def test_wise_old_man_cached_transcript_keeps_one_cape_menu():
    """The real cached page, not just the synthetic shape, produces one cape menu."""
    pages = json.loads(
        Path("data/dialogues/wiki-pages.json").read_text(encoding="utf-8")
    )
    value = record("Wise Old Man", pages["Transcript:Wise Old Man"]["wikitext"])
    steps = value["variants"]["standard-dialogue-subsequent-dialogue"]
    menus = [step for step in steps if step.get("type") == "choice"]
    assert len(menus) == 1
    assert [option["text"] for option in menus[0]["options"]] == [
        "Can I get another hood for my Quest Point Cape?",
        "Can I buy a Quest Point Cape, please?",
        "More...",
    ]
    hood = menus[0]["options"][0]
    assert hood["steps"][-1]["type"] == "condition"
    assert hood["steps"][-1]["text"] == "If the player has no inventory space:"
    more = menus[0]["options"][2]
    more_menu = next(step for step in more["steps"] if step.get("type") == "choice")
    assert [option["text"] for option in more_menu["options"]] == [
        "Is there anything I can do for you?",
        "What did you ask me to do?",
        "Could you check my items for junk, please?",
        "I'd just like to ask you something.",
    ]


def test_empty_condition_before_an_option_stays_a_gate():
    """An empty tcond before a sibling option gates it; it is not the last option's check."""
    value = record(
        "Skully",
        """==Standard dialogue==
* '''Skully:''' Eyup.
* {{tselect|Select an Option}}
* {{topt|How does the chest work?}}
** '''Skully:''' Well, you know how...
* {{tcond|If the player has not bought loot keys access yet:}}
* {{topt|Can I have access to the chest?}}
** '''Player:''' Can I have access to the chest?
""",
    )
    steps = value["variants"]["standard-dialogue"]
    assert steps[1]["type"] == "choice"
    assert [option["text"] for option in steps[1]["options"]] == [
        "How does the chest work?"
    ]
    assert steps[2]["type"] == "condition"
    assert steps[2]["text"] == "If the player has not bought loot keys access yet:"
    assert steps[3]["type"] == "choice"
    assert [option["text"] for option in steps[3]["options"]] == [
        "Can I have access to the chest?"
    ]


def test_one_option_menu_before_a_gating_condition_stays_separate():
    """Reldo's condition holds the next option, so it gates it rather than following the first."""
    value = record(
        "Reldo",
        """==Before Shield of Arrav is started==
* {{tselect|Select an Option}}
* {{topt|I'm in search of a quest.}}
** '''Player:''' I'm in search of a quest.
* {{tcond|If the player has a message for him:}}
** {{topt|The Wise Old Man of Draynor Village sent you this message.}}
*** '''Player:''' The Wise Old Man of Draynor Village sent you this message.
* {{topt|Do you have anything to trade?}}
** '''Player:''' Do you have anything to trade?
""",
    )
    steps = value["variants"]["before-shield-of-arrav-is-started"]
    assert steps[0]["type"] == "choice"
    assert [option["text"] for option in steps[0]["options"]] == [
        "I'm in search of a quest."
    ]
    assert steps[1]["type"] == "condition"
    assert steps[1]["text"] == "If the player has a message for him:"
    assert steps[1]["steps"][0]["type"] == "choice"
    assert steps[2]["type"] == "choice"


def test_holy_grail_cached_transcript_keeps_one_percival_menu():
    """The real cached page rejoin: the whistle checks stay under "Come with me"."""
    pages = json.loads(
        Path("data/dialogues/quest-pages.json").read_text(encoding="utf-8")
    )
    value = record("Holy Grail", pages["Transcript:Holy Grail"]["wikitext"])
    steps = value["variants"]["talking-to-sir-percival"]
    menus = [step for step in steps if step.get("type") == "choice"]
    assert len(menus) == 1
    assert [option["text"] for option in menus[0]["options"]] == [
        "How did you end up in a sack?",
        "Come with me, I shall make you a king.",
        "Your father wishes to speak to you.",
    ]
    come = menus[0]["options"][1]
    conditions = [step for step in come["steps"] if step.get("type") == "condition"]
    assert [condition["text"] for condition in conditions] == [
        "If the player does not have the whistle:",
        "If the player has the magic whistle:",
    ]


def test_random_alternative_does_not_absorb_its_gating_condition():
    """Bran's "If this dialogue is chosen while located..." gates the draw, not its tail."""
    value = record(
        "Bran",
        """==Standard dialogue==
* {{trandom}}
* {{topt|Dialogue 1}}
** '''Player:''' Anywhere you want to go?
** '''Bran:''' Home.
** {{tact|end}}
* {{tcond|If this dialogue is chosen while located near the Frozen Throne:}}
** {{tact|continues}}
* {{topt|Dialogue 2}}
** '''Player:''' How is the weather down there?
""",
    )
    steps = value["variants"]["standard-dialogue"]
    random_set = next(step for step in steps if step.get("type") == "random")
    first = random_set["options"][0]
    assert first["steps"][-1]["type"] == "end"
    assert not any(step.get("type") == "condition" for step in first["steps"])
    condition = next(step for step in steps if step.get("type") == "condition")
    assert condition["text"].startswith("If this dialogue is chosen while located")


def test_menu_after_numbered_random_alternatives_is_its_own():
    """The museum archaeologists' replies follow "Dialogue 1" to "Dialogue 5" at the same bullet depth."""
    value = record(
        "Thias Leacke",
        """==Standard dialogue==
* {{trandom}}
* {{topt|Dialogue 1}}
** '''Thias Leacke:''' Hello there!
* {{topt|cond=After Song of the Elves:|Dialogue 2}}
** '''Thias Leacke:''' Hi!
* {{topt|If the rumour is for a moonlight antelope:}}
** '''Thias Leacke:''' Fancy a challenge?
* {{trandom}}
* {{topt|Dialogue 1}}
** '''Thias Leacke:''' Can I help?
* {{topt|Dialoge 2}}
** '''Thias Leacke:''' Are you lost?
* {{topt|Yes, how can I help out?}}
** '''Player:''' Yes, how can I help out?
* {{topt|No, thanks.}}
** '''Player:''' No, thanks.
""",
    )
    steps = value["variants"]["standard-dialogue"]
    assert [step["type"] for step in steps] == ["random", "random", "choice"]
    assert [len(step["options"]) for step in steps] == [3, 2, 2]
    assert [option["text"] for option in steps[2]["options"]] == [
        "Yes, how can I help out?",
        "No, thanks.",
    ]


def test_empty_option_condition_is_no_condition():
    """Malignius Mortifer's `{{topt|cond=|If the player has completed Swan Song:|...}}`."""
    value = record(
        "Malignius Mortifer",
        """==Standard dialogue==
* {{tselect|Select an Option}}
* {{topt|cond=|If the player has completed Swan Song:|Can I have some more bone seeds?}}
** '''Player:''' Can I have some more bone seeds?
* {{topt|cond=|Goodbye.}}
** '''Player:''' Goodbye.
""",
    )
    seeds, goodbye = value["variants"]["standard-dialogue"][0]["options"]
    assert seeds["text"] == "Can I have some more bone seeds?"
    assert seeds["condition"] == "If the player has completed Swan Song:"
    assert goodbye["text"] == "Goodbye."
    assert "condition" not in goodbye


def test_condition_prose_stays_an_option_in_a_menu_or_random_set():
    """A real menu's "If you insist..." and a random set's outcomes keep their options."""
    value = record(
        "Guard",
        """==Standard dialogue==
* {{tselect|Select an Option}}
* {{topt|If you insist...}}
** '''Player:''' If you insist...
* {{topt|No.}}
** '''Player:''' No.
* {{trandom}}
* {{topt|If the player receives coins:}}
** '''Guard:''' Coins.
* {{topt|If the player receives runes:}}
** '''Guard:''' Runes.
""",
    )
    steps = value["variants"]["standard-dialogue"]
    assert [option["text"] for option in steps[0]["options"]] == [
        "If you insist...",
        "No.",
    ]
    assert steps[1]["type"] == "random"
    assert len(steps[1]["options"]) == 2


@pytest.mark.parametrize(
    "opening,kind",
    [("{{tselect|Select an Option}}", "choice"), ("{{trandom}}", "random")],
)
def test_explicit_single_option_condition_prose_keeps_its_menu(opening, kind):
    value = record(
        "Guard",
        "==Standard dialogue==\n"
        f"* {opening}\n"
        "* {{topt|If the player receives coins:}}\n"
        "** '''Guard:''' Coins.\n",
    )
    menu = value["variants"]["standard-dialogue"][0]
    assert menu["type"] == kind
    assert menu["options"][0]["text"] == "If the player receives coins:"


def test_condition_after_an_option_that_jumps_away_stays_a_sibling():
    """A tcond after an option that ends {{tact|other}} is not that option's check."""
    value = record(
        "Citizen",
        """==Standard dialogue==
* {{tselect|Select an Option}}
* {{topt|What do you think of your town?}}
** '''Player:''' What do you think of your town?
** '''Citizen:''' It's a lot better now.
** {{tact|other}}
* {{tcond|After fixing the bank booth and wall:}}
** '''Citizen:''' Oh, I think it's going great.
** {{tact|other}}
* {{topt|How did everyone come to be here?}}
** '''Player:''' How did everyone come to be here?
""",
    )
    steps = value["variants"]["standard-dialogue"]
    assert [step["type"] for step in steps] == ["choice", "condition", "choice"]
    assert steps[1]["text"] == "After fixing the bank booth and wall:"
    assert [option["text"] for option in steps[2]["options"]] == [
        "How did everyone come to be here?"
    ]


def test_blank_message_box_is_dropped():
    """Transcript:Zembo writes an empty {{tbox|}} between his greeting and the menu."""
    value = record(
        "Zembo",
        """==Standard dialogue==
* '''Zembo:''' Hey, are you wanting to try some of my fine wines and spirits?
* {{tbox|}}
* {{tselect|Select an Option}}
* {{topt|No, thank you.}}
** '''Player:''' No, thank you.
""",
    )
    steps = value["variants"]["standard-dialogue"]
    assert [step.get("type") for step in steps] == [None, "choice"]


def test_raw_colour_tag_in_a_box_keeps_its_text():
    """Dream Mentor's warning: the "=" in <col=...> must not hide the text."""
    issues = []
    node = update.parse_step(
        "{{tbox|<col=800000>Warning: <col=000000>You can proceed into the dream.}}",
        issues,
        1,
    )
    assert node["type"] == "message"
    assert node["text"] == "Warning: You can proceed into the dream."
    assert node["styled"] == (
        "<col=800000>Warning: <col=000000>You can proceed into the dream."
    )
    assert "_blank" not in node


def test_aris_cached_source_exports_the_two_lamp_claim_without_changing_old_branches():
    sources = json.loads(update.CACHE.read_text())
    raw = sources["Transcript:Aris"]["wikitext"]
    parsed = update.gameplay_npc("Aris", update.parse_npc("Aris", raw))
    claim = parsed["variants"]["claiming-the-lamps-after-completion-of-demon-slayer"]
    assert claim[0]["npc"] == (
        "I have a little something here for you, young one. "
        "Consider it a gift for slaying that demon."
    )
    assert claim[1]["type"] == "action"
    assert claim[1]["action"] == "receive"
    assert claim[1]["text"] == "two antique lamps"
    assert claim[2]["player"] == "How do you know I killed it?"
    assert claim[3]["npc"] == "You forget. I'm good at knowing things."
    # The new section must not absorb or replace the existing post-quest choice.
    old = parsed["variants"]["after-demon-slayer"]
    assert old[0]["npc"] == "Greetings young one."
    assert [option["text"] for option in old[2]["options"]] == [
        "How do you know I killed it?",
        "Thanks.",
        "Stop calling me that!",
    ]
    exported = json.loads((update.config.DOCS_PATH / "npc-dialogues.json").read_text())
    exported_claim = exported["Aris"]["variants"][
        "claiming-the-lamps-after-completion-of-demon-slayer"
    ]
    assert exported_claim[1] == {
        "type": "action",
        "action": "receive",
        "text": "two antique lamps",
        "id": "T1i72z",
    }
    assert exported_claim[0] == claim[0]
    # Compaction removes the terminal end node; the four playable nodes remain.
    assert claim[4:] == [{"type": "end"}]
    assert len(exported_claim) == 4
    assert exported_claim[2:] == claim[2:4]


NPC_LAMP_REFRESHES = [
    (
        "Romeo",
        "romeo-15028963.wiki",
        "standard-dialogue",
        "Antique lamp (Romeo & Juliet)",
    ),
    (
        "Sir Amik Varze",
        "sir-amik-varze-15094797.wiki",
        "when-claiming-the-antique-lamps-from-black-knights-fortress",
        "two antique lamps",
    ),
    (
        "Veronica",
        "veronica-15263191.wiki",
        "standard-dialogue-claiming-the-lamp-from-the-quest",
        "Antique lamp (Ernest the Chicken)",
    ),
]


@pytest.mark.parametrize("name,fixture,variant,received", NPC_LAMP_REFRESHES)
def test_refreshed_npc_source_exports_its_real_lamp_receive(
    name, fixture, variant, received
):
    pages = json.loads(update.CACHE.read_text())
    current = enrich(name, pages["Transcript:" + name]["wikitext"])
    nodes = list(walk(current["variants"][variant], current.get("branches")))
    gifts = [node for node in nodes if node.get("action") == "receive"]
    assert len(gifts) == 1
    assert gifts[0]["text"] == received
    assert gifts[0]["id"]
    if name == "Romeo":
        assert "before 3 November 2026" in current["variants"][variant][2]["text"]
    exported = json.loads((update.config.DOCS_PATH / "npc-dialogues.json").read_text())[
        name
    ]
    steps = exported["steps"] if name == "Romeo" else exported["variants"][variant]
    if name == "Romeo":
        # The old EOF now precedes a sibling: keep its end to prevent fall-through.
        assert steps[1]["id"] == "wM5zwM"
        assert steps[1]["steps"][-1] == {"type": "end"}
    exported_gifts = [
        node
        for node in walk(steps, exported.get("branches"))
        if node.get("action") == "receive"
    ]
    assert len(exported_gifts) == 1
    assert exported_gifts[0]["text"] == received
    assert exported_gifts[0]["id"]


@pytest.mark.parametrize("name,fixture,variant,received", NPC_LAMP_REFRESHES)
def test_npc_lamp_refresh_preserves_old_branches_defaults_and_node_ids(
    name, fixture, variant, received
):
    original = (Path(__file__).parent / "fixtures/dialogues" / fixture).read_text()
    raw = json.loads(update.CACHE.read_text())["Transcript:" + name]["wikitext"]
    old, current = enrich(name, original), enrich(name, raw)
    assert current["default"] == old["default"]
    if name == "Romeo":
        assert len(old["variants"][variant]) == 2
        assert current["variants"][variant][:2] == old["variants"][variant]
    else:
        for key, steps in old["variants"].items():
            assert current["variants"][key] == steps
    assert current.get("branches", {}) == old.get("branches", {})
    if name == "Sir Amik Varze":
        assert current["default"] is None
    if name == "Veronica":
        assert current["default"] == "standard-dialogue-pre-quest"


def test_grip_bare_laugh_keeps_its_actor_and_following_duties_menu():
    raw = json.loads(update.CACHE.read_text())["Transcript:Grip"]["wikitext"]
    parsed = enrich("Grip", raw)
    update.compact_record(parsed)
    duties = parsed["variants"]["standard-dialogue"][0]["options"][1]["steps"]
    assert duties[3]["type"] == "action"
    assert duties[3]["text"] == "Grip laughs to himself at the thought."
    assert duties[3]["action"] == "emote"
    assert duties[3]["action_source"] == "text"
    assert [option["text"] for option in duties[4]["options"]] == [
        "So can I guard the treasure room please?",
        "Well, I'd better sort my new room out.",
        "Anything I can do now?",
    ]
    receive = [node for node in walk(duties) if node.get("action") == "receive"]
    assert receive == [
        {
            "type": "action",
            "action": "receive",
            "text": "a miscellaneous key",
            "id": "pGJq5N",
        }
    ]


@pytest.mark.parametrize("actor", ["Nella", "The Butler"])
@pytest.mark.parametrize("direction", ["waves goodbye.", "performs the Cry emote."])
def test_bare_emote_uses_the_known_actor_not_a_page_specific_override(actor, direction):
    # The second actor is known through the source's participant list, not its page name.
    raw = f"{{{{Transcript|npc}}}}\n{{{{Transcript list|{actor}}}}}\n==Standard dialogue==\n* {actor} {direction}\n* '''Nella:''' Until next time."
    parsed = enrich("Nella", raw)["variants"]["standard-dialogue"]
    assert parsed[0]["type"] == "action"
    assert parsed[0]["text"] == f"{actor} {direction}"
    assert parsed[0]["action"] == "emote"
    assert parsed[0]["action_source"] == "text"
    assert parsed[1]["npc"] == "Until next time."
    assert "action" not in parsed[1]


@pytest.mark.parametrize(
    "line,expected",
    [
        ("Stranger laughs.", "unavailable"),
        ("Nella watches the waves.", "unavailable"),
        ("Nella says the player laughs.", "unavailable"),
        ("Nella performs surgery as the patient laughs.", "unavailable"),
        ("Nella laughs as she kills the player.", "unavailable"),
        ("Nella waves until the player receives a coin.", "unavailable"),
        ("Nella laughs because the player dies.", "unavailable"),
        ("Nella waves to the player who then teleports away.", "unavailable"),
        ("Nella laughs at a player whose weapon disappears.", "unavailable"),
        ("Nella does not laugh.", "unavailable"),
        ("Nella laughs if the player is wearing a hat.", "unavailable"),
        ("Nella laughs and gives the player a coin.", "unavailable"),
        ("Nella laughs, giving the player a coin.", "unavailable"),
        ("Nella laughs. You receive a coin.", "unavailable"),
        ('"Nella laughs."', "unavailable"),
        ("{{unknown|Nella laughs.}}", "unavailable"),
        ("{{tcond|If the player laughs:}}", "condition"),
        ("{{tact|other}}", "jump"),
        ("'''Nella:''' Grip laughs at everything!", "speech"),
    ],
)
def test_bare_emote_does_not_reclassify_other_source_nodes(line, expected):
    raw = f"{{{{Transcript|npc}}}}\n==Standard dialogue==\n* {line}"
    node = enrich("Nella", raw)["variants"]["standard-dialogue"][0]
    if expected == "speech":
        assert node["npc"] == "Grip laughs at everything!"
        assert "action" not in node
    else:
        assert node["type"] == expected


def test_seebelow_is_navigation_and_not_words():
    """Template:Tact shows {{tact|seebelow}} as "(See below)"; it is never spoken or shown."""
    parsed = update.parse_npc(
        "Seer",
        "{{Transcript|npc}}\n==Standard dialogue==\n* '''Seer:''' Well?\n"
        "* {{tselect|Select an option}}\n* {{topt|Seen enough?}}\n** {{tact|seebelow}}\n"
        "* {{topt|Goodbye.}}\n** '''Player:''' Goodbye.\n** {{tact|end}}\n",
    )
    options = next(
        node["options"]
        for variant in parsed["variants"].values()
        for node in walk(variant["steps"])
        if node.get("options")
    )
    step = options[0]["steps"][0]
    assert (step["type"], step["reference"]) == ("jump", "seebelow")
    assert "text" not in step


def test_death_to_the_dorgeshuun_has_the_current_page():
    """Revision 15399471 has the lines the older copy of the page lacked (RSPSApp/tsps#7858)."""
    docs = Path(__file__).parents[1] / "docs"
    record = json.loads((docs / "npc-dialogues.json").read_text(encoding="utf-8"))[
        "Death to the Dorgeshuun"
    ]
    variants = record["variants"]

    def lines(name):
        return [
            (node.get("speaker", "Player"), node.get("text") or node.get("player"))
            for node in walk(variants[name])
            if node.get("type") == "line" or "player" in node
        ]

    found = lines("ham-infiltrators-talking-to-zanik-after-finding-the-trapdoor")
    assert [text[:30] for _, text in found] == [
        "What are we waiting for? We ou",
        "How do you know they're down t",
        "It's got to be somewhere. Down",
    ]
    assert (
        "Captain Harlan",
        "Hello there, Zanik! You look like a strong fighter!",
    ) in lines("a-tour-of-lumbridge-captain-harlan")
    assert ("Zanik", "No thank you, I have all I need!") in lines(
        "a-tour-of-lumbridge-shop-keeper-assistant-talking-to-the-shop-keeper-or-assistant-again"
    )
    assert lines("showdown-with-sigmund-arriving-in-the-water-mill-cellar") == [
        ("Zanik", "It worked! Now we've just got to deal with Sigmund!")
    ]
    words = json.dumps(record, ensure_ascii=False)
    assert "We've got to get them before they get us!" in words
    assert "All right. But I don't really understand it myself." in words
    # The old tutors' names and the page's broken words are gone from the tour.
    assert "a-tour-of-lumbridge-melee-combat-tutor" not in variants
    assert "Dorgesh- Kaan" not in words and "Curse you, Player" not in words
    assert '"text": "seebelow"' not in words
