"""Garden of Tranquillity as live sends it (RSProx revision 243).

Queen Ellamaria says "One suggests" where the Wiki transcript has "One suggest", and
inspecting each of the seven palace patches gets its own line, as the two plantpots do.
"""

import json

import config

PAGE = "Garden of Tranquillity"
PATCH_LINES = {
    "gtIDel": ("delphinium patch", "I want you to grow delphiniums there."),
    "gtISnw": ("snowdrop patch", "I want you to grow snowdrops there."),
    "gtIVin": ("vine patch", "I want you to grow Burthorpe Vine there."),
    "gtITre": ("white tree patch", "I want you to grow a White Tree there."),
    "gtIRsP": ("pink rosebush patch", "I want you to grow a pink rosebush there."),
    "gtIRsR": ("red rosebush patch", "I want you to grow a red rosebush there."),
    "gtIRsW": ("white rosebush patch", "I want you to grow a white rosebush there."),
}


def record():
    data = json.loads(
        (config.DOCS_PATH / "npc-dialogues.json").read_text(encoding="utf-8")
    )
    return data[PAGE]


def texts(value):
    if isinstance(value, dict):
        for key, child in value.items():
            if key == "text" and isinstance(child, str):
                yield child
            else:
                yield from texts(child)
    elif isinstance(value, list):
        for child in value:
            yield from texts(child)


def test_ellamaria_says_one_suggests():
    lines = list(texts(record()))
    assert not any("One suggest you" in line for line in lines)
    assert any(
        line.startswith("One suggests you learn a little patience.") for line in lines
    )


def test_each_palace_patch_has_its_inspect_line():
    pots = record()["variants"]["starting-off-inspecting-the-plantpots"]
    assert [node["id"] for node in pots[:2]] == ["ED_1a4", "rR0Uxm"]
    added = {node["id"]: node for node in pots[2:]}
    assert list(added) == list(PATCH_LINES)
    for node_id, (patch, line) in PATCH_LINES.items():
        node = added[node_id]
        assert node["type"] == "condition"
        assert node["text"] == f"If the player inspects the {patch}:"
        speech, end = node["steps"]
        assert (speech["type"], speech["speaker"], speech["text"]) == (
            "line",
            "Queen Ellamaria",
            line,
        )
        assert end == {"type": "end"}


def spoken(steps):
    return [step.get("player", step.get("text", step.get("type"))) for step in steps]


def test_ellamaria_answers_a_player_who_has_the_list():
    menu = record()["variants"]["starting-off-talking-to-queen-ellamaria-again"][0]
    steps = next(
        option["steps"]
        for option in menu["options"]
        if option["text"] == "What I am supposed to be getting again?"
    )
    has_list, lost_list = steps[2], steps[3]
    assert (has_list["id"], has_list["type"]) == ("gtHasL", "condition")
    assert spoken(has_list["steps"]) == [
        "Err ... yes I do have a list...",
        "Well read it then! That should tell you everything you need to know!!",
        "end",
    ]
    assert lost_list["id"] == "CEvbLN"


def test_bernald_answers_the_accepted_deal():
    found = []

    def visit(value):
        if isinstance(value, dict):
            if value.get("text") == "I accept the deal." and "steps" in value:
                found.append(value["steps"])
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(record()["variants"]["talking-to-bernald"])
    assert [spoken(steps) for steps in found] == [
        [
            "I accept the deal.",
            "Oh thank you! Please speak to me again when you have cured the vines for me, and hence saved my livelihood.",
            "end",
        ]
    ]


def test_dantaera_reminds_a_player_of_the_white_tree():
    first = record()["variants"][
        "talking-to-dantaera-getting-the-white-tree-shoot-talking-to-dantaera-again"
    ][0]
    assert (first["id"], first["type"]) == ("gtDRem", "condition")
    assert spoken(first["steps"]) == [
        "Can you remind me what we agreed about the White Tree?",
        "The last of the White Trees stands dying atop Ice Mountain. I would greatly desire that you take her last cutting - although she is then certain to die - and cultivate her offspring.",
        "Oh yes, that was it. Off to Ice mountain then, I suppose.",
        "end",
    ]
    assert first["steps"][1]["speaker"] == "Dantaera"


def test_althric_warns_about_the_well():
    condition = record()["variants"][
        "talking-to-brother-althric-talking-to-brother-althric-again"
    ][2]
    assert condition["id"] == "Ks4RFG"
    assert spoken(condition["steps"])[2:] == [
        "Ah, I sense that you speak so without the use of the evil power you carried before. That is good. As you have taken the road back towards the light, you may take any seeds that you wish.",
        "I threw it down the Edgeville well like you told me.",
        "That is good. Although it could always be regained by someone using an implement long enough to reach the bottom of the well, something with a hook on the end to catch the ring with.",
        "I hope I haven't put any ideas into your head.",
        "Oh no, I definitely wouldn't try something like that...",
    ]


def test_alain_says_weak_minded_without_the_space():
    lines = list(texts(record()["variants"]["talking-to-alain"]))
    assert (
        "You, [player name], are the one who must be weak-minded, if you consider using such a dreadful weapon. Beware - it may one day be your downfall."
        in lines
    )
    assert not any(
        line.startswith("You, [player name]") and "weak- minded" in line
        for line in lines
    )
    players = []

    def visit(value):
        if isinstance(value, dict):
            if "player" in value:
                players.append(value["player"])
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(record()["variants"]["talking-to-alain"])
    assert "Oh, sorry. I forgot that it only works on the weak- minded." in players


def test_recorded_lines_use_live_punctuation():
    variants = record()["variants"]
    assert spoken(variants["starting-off-talking-to-ellamaria"][15]["steps"])[
        2
    ].endswith(
        "Very well then: would you... good sir help me with a little project of mine?"
    )
    assert spoken(
        variants["talking-to-dantaera-getting-the-white-tree-shoot"][0]["steps"]
    )[0] == (
        "Here is the shoot that Dantaera spoke of. Everything she told me is true - this tree will die once I cut this shoot. Well, here goes..."
    )
    well = variants["talking-to-brother-althric-the-edgeville-well"][4]["steps"][4]
    assert well["steps"][0]["text"] == "...and you retrieve the Ring of Charos."
    roald = spoken(
        variants["planting-the-seeds-talking-to-ellamaria-after-planting-the-seeds"][
            12
        ]["steps"]
    )
    assert (
        roald[0] == "Oh yes, very nice, if a little yobbish. Rollie will be so pleased-"
    )
    assert roald[3] == (
        "Oh, you want me to go and get Roald - sorry ... King Roald ... and bring him here. Fair enough, wait here then, I'll be back in a mo."
    )


def option(steps, text):
    """The first option with `text` anywhere under `steps`."""
    stack = list(steps)
    while stack:
        node = stack.pop(0)
        if not isinstance(node, dict):
            continue
        for entry in node.get("options", []):
            if entry.get("text") == text:
                return entry
            stack.extend(entry.get("steps", []))
        stack.extend(node.get("steps", []))
    raise AssertionError(text)


def test_condition_first_options_keep_their_text_and_condition():
    variants = record()["variants"]
    marigolds = variants["talking-to-elstan-talking-to-elstan-again"][0]["options"][0]
    assert (marigolds["text"], marigolds["condition"]) == (
        "I have those marigolds for you.",
        "If the player has marigolds:",
    )
    orchids = option(
        variants["talking-to-lyra-subsequent-dialogue-with-lyra"],
        "Can I have some more orchid seeds?",
    )
    assert orchids["condition"] == "If the player lost the seeds:"


def test_lyra_player_speaks_her_charm_lines_with_the_recorded_dash():
    lyra = record()["variants"]["talking-to-lyra"]
    just = option(lyra, "[Charm] Whatever you've done, I'm sure you had just cause.")
    assert just["steps"][0] == {
        "player": "Whatever you've done, I'm sure you had just cause."
    }
    assert "this much I will say - that" in just["steps"][1]["text"]
    yawn = option(lyra, "*Yawn* Could you get to the point please?")
    assert yawn["steps"][0] == {"player": "*Yawn* Could you get to the point please?"}


def test_charm_refusals_show_the_deal_menu_again():
    variants = record()["variants"]
    for variant, text in (
        (
            "talking-to-elstan",
            "[Charm] Are you sure you don't just want to give me the seeds now?",
        ),
        ("talking-to-lyra", "[Charm] Oh for Saradomin's sake, just give me the seeds!"),
        (
            "talking-to-kragen",
            "[Charm] Aarrrrrghhhh! I hate cabbages!!!! Give me the seeds!!!!!",
        ),
    ):
        # The deal menu again with the [Charm] option (ticks 908, 1316, 1755), not without it.
        jump = option(variants[variant], text)["steps"][-1]
        assert (jump["type"], jump["reference"]) == ("jump", "same"), variant


def test_king_roald_menu_and_lines_as_recorded():
    steps = record()["variants"]["talking-to-king-roald"]
    menu = steps[2]
    assert [entry["text"] for entry in menu["options"]] == [
        "Would you like to follow me for a minute?",
        "Not really.",
    ]
    follow = menu["options"][0]["steps"]
    assert not any(node.get("type") == "choice" for node in follow[3:])
    argued = spoken(follow[2]["steps"])
    assert argued[-3:] == ["See you around.", "Yes, see you later.", "end"]
    assert "I thought you were going." not in argued
    quit_ = option(steps, "That's it - I've had it with royalty.")
    assert spoken(quit_["steps"]) == [
        "That's it - I've had it with royalty.",
        "And I've had enough of peasantry! Get out of my castle!",
        "I thought you were going.",
        "I was until you spoke to me again.",
        "I'm sorry, I'll stop speaking to you then.",
        "See you around.",
        "Yes, see you later.",
        "end",
    ]


GARDENER_OPTIONS = [
    "Would you look after my crops for me?",
    "Can you give me any farming advice?",
    "Can you sell me something?",
    "That's all, thanks.",
]


def test_a_gardener_talked_to_again_opens_one_menu():
    """Ticks 1451, 1770, 3765, 4744 and 5740: the quest's question by the crop, then the gardener's own four."""
    for name, waiting, ready in (
        (
            "elstan",
            "What did I agree to do for delphinium seeds?",
            "I have those marigolds for you.",
        ),
        (
            "lyra",
            "What did you ask me to do?",
            "Okay, I've grown those onions like you asked.",
        ),
        (
            "kragen",
            "What did you ask me to do?",
            "Okay, I've grown those cabbages like you asked.",
        ),
    ):
        steps = record()["variants"][f"talking-to-{name}-talking-to-{name}-again"]
        assert [step["type"] for step in steps[:1]] == ["choice"]
        assert all(step["type"] == "condition" for step in steps[1:])
        options = steps[0]["options"]
        asked = [option for option in options if option.get("condition")]
        assert {option["text"] for option in asked} == {waiting, ready}
        assert [option["text"] for option in options if option not in asked] == (
            GARDENER_OPTIONS
        )
        assert options[:2] == asked


def test_a_full_pack_gets_the_gardeners_own_refusal():
    """The Wiki's "above" is Kragen's and Bernald's own line, not another NPC's talk."""
    page = record()
    for name, variant, full in (
        ("Kragen", "talking-to-kragen-subsequent-dialogue-with-kragen", "747GEi"),
        (
            "Bernald",
            "talking-to-alain-subsequent-dialogue-with-bernald",
            "MjQth1",
        ),
    ):

        def step(value):
            if isinstance(value, dict):
                if value.get("id") == full:
                    return value
                value = list(value.values())
            if isinstance(value, list):
                return next(filter(None, map(step, value)), None)
            return None

        steps = step(page["variants"][variant])["steps"]
        if steps[0]["type"] == "call":
            steps = page["branches"][steps[0]["branch"]]
        assert [(s["type"], s.get("speaker"), s.get("text")) for s in steps] == [
            (
                "line",
                name,
                "I would give you some, but you don't appear to have room to carry them.",
            ),
            ("end", None, None),
        ]
