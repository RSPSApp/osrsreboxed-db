"""Export NPC and quest conversations with stable plugin hook points.

Run with --offline to rebuild from data/dialogues/wiki-pages.json without fetching.
A shop link that names no shop page follows the wiki's redirect for it (a shop page
that moved); online runs, or --offline --shop-redirects, look those up and save them
to data/dialogues/shop-redirects.json, which --offline reads.
"""

import argparse
import collections
import hashlib
import json
import re
from pathlib import Path

import mwparserfromhell as mw

import config
from scripts.dialogues.fetch import (
    CACHE,
    QUEST_CACHE,
    NPC_CACHE,
    TEMPLATE_CACHE,
    SHOP_REDIRECT_CACHE,
    fetch,
    fetch_redirects,
    load_navigation_templates,
    participant_pages,
    read_cache,
    save,
    trailing_template_name,
    transcript_type,
)
from scripts.dialogues.hooks import (
    annotate_speaker_ids,
    enrich_records,
    npc_identities,
    walk as dialogue_nodes,
)
from scripts.dialogues.compact import compact_record, write_split
from scripts.dialogues.corrections import apply_corrections
from scripts.dialogues.bindings import apply_bindings

TEXT_START = ""


COLOUR_HEX = re.compile(r"#?([0-9a-fA-F]{6})")


def colour_tag(template):
    """The client colour tag of a {{Colour|#rrggbb|...}} template, or None for a named colour."""
    match = (
        COLOUR_HEX.fullmatch(str(template.get(1).value).strip())
        if template.has(1)
        else None
    )
    return f"<col={match[1].lower()}>" if match else None


def clean(raw, colours=False):
    """Remove presentation markup; retain unfamiliar templates verbatim.

    With `colours`, a {{Colour}} with a hex value keeps its colour as the client's
    <col=rrggbb>...</col> tag (the `styled` text a consumer shows) instead of losing it.
    """
    # The wiki list marker is already gone, so a leading "*Sighs*" is speech, not a
    # list: start the parse on a placeholder to keep strip_code from eating it.
    code = mw.parse(TEXT_START + str(raw))
    for template in code.filter_templates(recursive=False):
        name = str(template.name).strip().lower()
        if name in ("colour", "color") and template.has(2):
            inner = clean(template.get(2).value, colours)
            tag = colour_tag(template) if colours else None
            # Replacing parses again: "{{Colour|blue|*sob*}}" would lose its first asterisk as a list marker.
            code.replace(
                template, f"{tag}{inner}</col>" if tag and inner else TEXT_START + inner
            )
        elif name == "overhead" and template.has(1):
            # As for a colour: "{{overhead|*Whistles*}}".
            code.replace(template, TEXT_START + clean(template.get(1).value, colours))
        elif name in ("sic", "^", "fact", "citation needed"):
            code.replace(template, "")
    # A <ref> is an editor's footnote, never speech: strip_code would keep its body.
    for tag in code.filter_tags(
        recursive=False, matches=lambda node: str(node.tag).strip().lower() == "ref"
    ):
        code.remove(tag)
    # Keep unrecognised templates through strip_code rather than dropping data.
    saved = []
    for template in code.filter_templates(recursive=False):
        saved.append(str(template))
        code.replace(template, f"\ue000{len(saved)-1}\ue001")
    text = code.strip_code().replace(TEXT_START, "").strip()
    for i, template in enumerate(saved):
        text = text.replace(f"\ue000{i}\ue001", template)
    return text


# Gameplay slugs inferred from wiki prose rather than template parameters. This is
# a guess: every step matched here is marked action_source="text" so a consumer can
# choose to trust only the template-derived slugs. First pattern wins; a named group
# "t" supplies the target. Prose targets are wiki display strings, not interface ids.
CONDITION_PROSE = re.compile(r"^\(?If\s+(?:the\s+player|you|they)\b", re.I)

PROSE_ACTIONS = [
    (
        "open_interface",
        re.compile(
            r"^\(?(?:the\s+|game\s+opens\s+the\s+)?(?P<t>.+?)\s+"
            r"(?:interface|menu|screen)\s+opens\b",
            re.I,
        ),
    ),
    (
        "open_interface",
        re.compile(r"^\(?(?:game\s+)?opens\s+(?:the\s+)?(?P<t>.+?)[.)]*$", re.I),
    ),
    ("open_interface", re.compile(r"^\(?(?P<t>[A-Z][^.)]*?)\s+opens\b")),
    (
        "receive",
        re.compile(r"\b(?:player|you)\s+(?:receives?|is\s+given|are\s+given)\b", re.I),
    ),
    (
        "teleport",
        re.compile(
            r"\btelep(?:orts?|orted)\s+the\s+player\b"
            r"|\btransports?\s+the\s+player\b"
            r"|\bplayer\b[^.]{0,40}?\b(?:is|are|gets?)\s+"
            r"(?:teleported|transported|brought|taken|moved)\b",
            re.I,
        ),
    ),
    (
        "heal",
        re.compile(
            r"\bheals?\b[^.]{0,30}\b(?:player|you)\b|\bplayer\s+is\s+healed\b", re.I
        ),
    ),
    (
        "emote",
        re.compile(
            r"\bperforms?\s+the\b.*\bemote\b"
            r"|\b(?:bows|dances|cheers|waves|claps|shrugs|nods|laughs)\b",
            re.I,
        ),
    ),
]


TARGET_NOUN = re.compile(r"\s+(?:interface|menu|screen|panel)$", re.I)
TARGET_NOISE = {"interface", "menu", "screen", "panel", "tab", "game", "shop"}


def infer_action(text):
    """Guess a gameplay slug from an action's prose; empty when nothing matches."""
    if not text:
        return {}
    if CONDITION_PROSE.match(text):
        return dict(type="condition", action_source="text")
    for slug, pattern in PROSE_ACTIONS:
        match = pattern.search(text)
        if not match:
            continue
        inferred = dict(action=slug, action_source="text")
        target = TARGET_NOUN.sub("", match.groupdict().get("t") or "")
        target = target.strip(" .)\"'")
        # A bare noun ("Interface", "Game") names nothing; keep the prose instead.
        if target and target.lower() not in TARGET_NOISE:
            inferred["target"] = target
        return inferred
    return {}


# "Name: (#1)": a speaker's number written after the colon (Darkness of Hallowvale's
# werewolves) is the same "Name (#1):" label.
NUMBERED_AFTER_COLON = re.compile(r"(.+?):\s*(\(#\d+\))")


def speaker_label(raw):
    label = clean(raw).strip()
    numbered = NUMBERED_AFTER_COLON.fullmatch(label)
    if numbered:
        return f"{numbered[1].strip()} {numbered[2]}"
    if label.endswith(":"):
        return label[:-1].strip()
    if len(label) >= 3 and label[-1] in "'\"" and label[-2] == ":":
        return (label[:-2] + label[-1]).strip()
    return None


BOLD_LEAD = re.compile(r"'''(.*?)'''\s*(.*)", re.S)
LIST_LEAD = re.compile(r"\s*\*+\s*(?:\{\{anchor\|[^{}]*\}\}\s*)*", re.I)
# {{overhead}} is always speech, whoever its bold label names.
OVERHEAD_ONLY = re.compile(r"\{\{\s*overhead\s*\|.*\}\}", re.I | re.S)


def labelled_speakers(lines):
    """Names a transcript's list lines label with a colon ("* **Name:** Hello.")."""
    speakers = set()
    for line in lines:
        bullet = LIST_LEAD.match(line)
        speech = BOLD_LEAD.match(line, bullet.end()) if bullet else None
        label = speaker_label(speech[1]) if speech else None
        if label:
            speakers.add(label)
    return speakers


# A bold label closed after the speech, or never: "'''Name: Hello.", "'''Name: Hello.'''".
OPEN_BOLD = re.compile(
    r"'''((?:(?!''').)+?):\s*((?:(?!''').)+?)\s*(?:''')?\s*", re.S
)
# A second bullet between the list's own and the label: "** * '''Name:''' Hello."
STRAY_BULLET = re.compile(r"\*\s+(?=''')")


def misformed_speech(raw, speakers):
    """(speaker, text) of a list line whose bold label is written wrong, or None.

    The colon is missing ("'''Name''' Hello.") or outside the bold ("'''Name''': Hello."),
    or the bold runs on over the speech ("'''Name: Hello."). Only a name the page gives as
    a speaker counts, or any name before an {{overhead}} line; other bold text is a heading
    or a stage direction.
    """
    speech = OPEN_BOLD.fullmatch(raw) or BOLD_LEAD.fullmatch(raw)
    if not speech:
        return None
    label = clean(speech[1]).strip()
    text = speech[2].removeprefix(":").strip()
    if not label or not text:
        return None
    known = {speaker.casefold() for speaker in speakers}
    if label.casefold() in known or OVERHEAD_ONLY.fullmatch(text):
        return label, text
    return None


RANDOM_DRAW = re.compile(
    r"A random dialogue is selected, (one|two|three|four|five|six|\d+) times?, "
    r"non-repeating, from the following:"
)
DRAW_COUNTS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}
AFTER_DRAW = re.compile(
    r"After the (?:first|second|third|fourth|fifth|sixth) question is answered:"
)


BARE_EMOTE = re.compile(
    r"^(?P<actor>.+?)\s+(?P<verb>bows|dances|cheers|waves|claps|shrugs|nods|laughs|performs)\b"
    r"(?P<tail>[^?;,:\n.]*[.!]?)$",
    re.I,
)
# Bare prose is accepted only as one action, not a condition, relative clause
# or a second effect. Ambiguous narration stays unparsed for source review.
EMOTE_QUALIFIER = re.compile(
    r"\b(?:if|unless|when|and|then|while|before|after|as|because|until|whilst|"
    r"although|though|whereas|but|or|so|that|who|which|whose)\b",
    re.I,
)


def bare_actor_emote(raw, actors):
    """Retain an explicit actor's bare stage direction as the existing prose action."""
    if str(raw).startswith(('"', "'", "“", "‘")):
        return None
    text = clean(raw)
    match = BARE_EMOTE.fullmatch(text)
    if not match or EMOTE_QUALIFIER.search(match["tail"]):
        return None
    if match["verb"].casefold() == "performs" and not re.fullmatch(
        r"\s+the\s+.+?\s+emote[.!]?", match["tail"], re.I
    ):
        return None
    if match["actor"].casefold() not in {actor.casefold() for actor in actors}:
        return None
    action = infer_action(text)
    if action.get("action") == "emote":
        return dict(type="action", text=text, **action)
    return None


def parse_step(raw, issues, line, actors=(), speakers=()):
    code = mw.parse(str(raw))
    anchors = []
    for template in code.filter_templates(recursive=False):
        if str(template.name).strip().casefold() != "anchor":
            continue
        if template.has(1):
            anchor = clean(template.get(1).value).strip()
            if anchor:
                anchors.append(anchor)
        code.replace(template, "")
    if anchors:
        node = parse_step(str(code).strip(), issues, line, actors, speakers)
        node["_anchors"] = anchors
        return node
    raw = STRAY_BULLET.sub("", raw, count=1) if raw.startswith("*") else raw
    speech = BOLD_LEAD.fullmatch(raw)
    speaker = speaker_label(speech[1]) if speech else None
    words = speech[2] if speech else ""
    if speaker is None and speakers:
        speaker, words = misformed_speech(raw, speakers) or (None, "")
    if speaker is not None:
        text = clean(words)
        node = dict(type="line", speaker=speaker, text=text)
        styled = clean(words, colours=True)
        if styled != text:
            node["styled"] = styled
        if "{{overhead" in raw.lower():
            node["display"] = "overhead"
        if "{{" in text:
            issues.append(
                dict(line=line, reason="Unrecognised inline template", raw=raw)
            )
        return node
    templates = mw.parse(raw).filter_templates(recursive=False)
    if templates and str(templates[0].name).strip().lower() == "topt":
        option = str(templates[0])
        annotation = raw.removeprefix(option).strip()
        if annotation:
            condition = clean(annotation).strip("() ")
            after = re.fullmatch(r"only after (.+)", condition, re.I)
            if after:
                node = parse_step(option, issues, line, actors)
                node["condition"] = f"If the player has completed {after[1]}:"
                return node
    cleaned = clean(raw)
    cleaned_templates = mw.parse(cleaned).filter_templates(recursive=False)
    if len(cleaned_templates) == 1 and str(cleaned_templates[0]) == cleaned:
        t = cleaned_templates[0]
        name = str(t.name).strip().lower()
        # Resolve links before clean() discards their page/section identity.
        if name in ("tact", "qact"):
            links = [
                link
                for link in mw.parse(str(t)).filter_wikilinks()
                if str(link.title).strip().startswith(("Transcript:", "#"))
            ]
            if len(links) == 1:
                page, _, section = (
                    str(links[0].title).strip().replace("_", " ").partition("#")
                )
                return dict(
                    type="reference",
                    target=page,
                    section=section,
                    text=clean(t.get(1).value) if t.has(1) else "",
                )
        if name in ("tbox", "mes") and not t.has(1):
            # A raw colour tag's "=" turns the text into a named parameter:
            # {{tbox|<col=800000>Warning: ...}} (Transcript:Dream Mentor) has a
            # parameter "<col" and no text. Put it back together as the text.
            for param in t.params:
                if str(param.name).strip().startswith("<"):
                    value = f"{param.name}={param.value}"
                    t.remove(param)
                    t.add("1", value)
                    break
        args = {str(p.name).strip(): clean(p.value) for p in t.params}
        text = args.get("1", "")
        if name == "topt":
            node = dict(type="option", text=text)
            if text == "cond" and args.get("2") and args.get("3"):
                node.update(text=args["3"], condition=args["2"])
                issues.append(
                    dict(
                        line=line,
                        reason="Recovered positional option condition",
                        raw=raw,
                    )
                )
            elif (
                not args.get("cond")
                and args.get("2")
                and re.fullmatch(r"(?:If|When|Before|After|Unless|While)\b.*:", text)
            ):
                # The condition written first without `cond=` (Elstan's "I have those marigolds for you." only
                # while the player has them, in Transcript:Garden of Tranquillity), or after an empty one
                # (`{{topt|cond=|If the player has completed Swan Song:|...}}`, in Transcript:Malignius Mortifer).
                node.update(text=args["2"], condition=text)
                issues.append(
                    dict(
                        line=line,
                        reason="Recovered positional option condition",
                        raw=raw,
                    )
                )
            if args.get("cond"):
                node["condition"] = args["cond"]
            if args.get("quest", "").casefold() == "no":
                node["_shared"] = True
            return node
        if name in ("tcond", "tselect", "tbox", "mes", "qact", "tinput"):
            node = dict(
                type={
                    "tcond": "condition",
                    "tselect": "menu",
                    "tbox": "message",
                    "mes": "message",
                    "qact": "action",
                    "tinput": "input",
                }[name],
                text=text,
            )
            if name == "tbox" and not any(str(p.value).strip() for p in t.params):
                # Written {{tbox}} or {{tbox|}}: nothing in the source.
                node["_blank"] = True
            if "pic" in args:
                node["image"] = args["pic"]
            if node["type"] == "message" and t.has(1):
                # Raw client colour tags in the source go to `styled` only.
                node["text"] = re.sub(r"</?col(?:=[0-9a-fA-F]{6})?>", "", text)
                text = node["text"]
                styled = clean(t.get(1).value, colours=True)
                if styled != text:
                    node["styled"] = styled
            if node["type"] == "action":
                node.update(infer_action(text))
            return node
        if name == "trandom":
            return dict(type="random_marker")
        if name in ("tmissing", "transcript missing"):
            issues.append(dict(line=line, reason="Transcript missing"))
            return dict(type="missing")
        if name == "tact":
            if text == "end":
                return dict(type="end")
            # A free-to-play branch stops here; the conversation is members-only.
            if text == "members":
                return dict(type="end", reason="members")
            # "A random dialogue is selected, three times, non-repeating, from the
            # following:" opens a random set drawn N times without repeats. Only this
            # exact wording is read (the other "random" notes describe different shapes).
            drawn = RANDOM_DRAW.fullmatch(text)
            if drawn:
                return dict(
                    type="random_marker",
                    count=DRAW_COUNTS.get(drawn[1].casefold()) or int(drawn[1]),
                    non_repeating=True,
                )
            # "After the first question is answered:" heads the lines played after that
            # draw. It is a guard on the draw, not an action, so it must not be absorbed
            # into the last random alternative.
            if AFTER_DRAW.fullmatch(text):
                return dict(type="condition", text=text)
            # `same` and `without` are not Wiki values: capture sources and corrections write them where a
            # capture shows the menu just picked from again, with the option just picked (`same`) or
            # without it (`without`). The Wiki's `other` ("Shows other options") says neither.
            if re.fullmatch(
                r"above|below|seebelow|previous\d*|initial|other|same|without|continues?", text
            ):
                anchor = args.get("2", "").strip()
                if anchor and text in ("above", "below"):
                    return dict(
                        type="jump",
                        target=None,
                        reference=text,
                        _anchor=anchor,
                    )
                issues.append(
                    dict(line=line, reason="Unresolved dialogue reference", raw=raw)
                )
                node = dict(type="jump", target=None, reference=text)
                # `{{tact|continue|X}}` can name an `{{Anchor|X}}` that marks
                # where a run of conditions continues (see flow.py).
                if anchor and text in ("continue", "continues"):
                    node["_continue_to"] = anchor
                return node
            # opens2 is the unlinked spelling of opens; the two never co-occur.
            if "opens" in args or "opens2" in args:
                return dict(
                    type="action",
                    action="open_interface",
                    target=args.get("opens") or args.get("opens2"),
                )
            if "receives" in args:
                return dict(type="action", action="receive", text=args["receives"])
            if "gives" in args:
                return dict(type="action", action="give", text=args["gives"])
            node = dict(type="action", text=text, parameters=args)
            node.update(infer_action(text))
            return node
    # No template or speech claims this line. Only an affirmative, named actor
    # direction may use the same inferred action as {{tact|The Butler bows}}.
    # Unknown prose still becomes unavailable, rather than silently continuing.
    if not templates and (emote := bare_actor_emote(raw, actors)):
        return emote
    issues.append(dict(line=line, reason="Unrecognised markup retained", raw=raw))
    if re.match(r"Before starting this quest,?\s", raw, re.I):
        issues.pop()
        return dict(type="message", text=clean(raw), _identity={"type": "unavailable"})
    return dict(type="unparsed", raw=raw)


# Condition prose about the player ("If the player is on a non-members world:").
# Options a player picks never read this way; "If you insist..." and the like do.
PLAYER_CONDITION = re.compile(r"^\(?If\s+the\s+player\b", re.I)


def lone_condition_option(option_nodes):
    """A lone `{{topt}}` (no `{{tselect}}`, no other options) whose text is a condition.

    Wizard Jalarast's "Can you make me some armour please?" writes its non-members
    branch as `{{topt|If the player is on a non-members world:}}` where its shop
    dialogue uses `{{tcond}}` for the same branch. Inside a real menu or a random
    set the option stays an option.
    """
    if len(option_nodes) != 1:
        return False
    option = option_nodes[0]
    if set(option) - {"type", "text", "steps", "_anchors"}:
        return False
    return bool(PLAYER_CONDITION.match(str(option.get("text", ""))))


def clause_holds_option(node):
    """A condition branch that contains a menu/option gates that option; it is not a post-option check."""
    for step in node.get("steps", []):
        if step.get("type") in ("option", "menu", "choice", "random"):
            return True
        if clause_holds_option(step):
            return True
        if any(clause_holds_option(option) for option in step.get("options", [])):
            return True
    return False


# A random set's numbered alternative ("Dialogue 3").
NUMBERED_ALTERNATIVE = re.compile(r"\s*Dialog\w*\s*\d+\b", re.I)


def leaves_random_set(group, option_nodes, option):
    """Whether an unnumbered option after numbered random alternatives starts the menu that follows them.

    The Varrock Museum archaeologists write `{{trandom}}`, "Dialogue 1" to "Dialogue 5", then the
    player's replies as plain `{{topt}}` lines at the same bullet depth.
    """
    return (
        group["type"] == "random"
        and bool(option_nodes)
        and all(
            NUMBERED_ALTERNATIVE.match(str(node.get("text", "")))
            for node in option_nodes
        )
        and not NUMBERED_ALTERNATIVE.match(str(option.get("text", "")))
        # "If the rumour is for a moonlight antelope:" is one more alternative (Guild Hunter Wolf).
        and not str(option.get("text", "")).rstrip().endswith(":")
    )


def group_options(nodes, random_options=False):
    """Group menu alternatives.

    The wiki writes a menu's options either as following siblings (`{{tselect}}`
    then `{{topt}}` at the same bullet depth) or nested as children (`{{tselect}}`
    then deeper `{{topt}}` bullets). Both must become the menu's options; the
    nested style used to emit an empty menu and drop every choice.
    """
    result = []
    i = 0
    while i < len(nodes):
        node = nodes[i]
        if node["type"] in ("menu", "random_marker", "option"):
            kind = (
                "random"
                if random_options or node["type"] == "random_marker"
                else "choice"
            )
            group = dict(type=kind, options=[])
            # An {{anchor}} on the menu line names the whole menu; on an option, only it.
            if node["type"] != "option" and node.get("_anchors"):
                group["_anchors"] = node["_anchors"]
            if node["type"] == "random_marker" and node.get("count"):
                group["count"] = node["count"]
                group["non_repeating"] = bool(node.get("non_repeating"))
            option_nodes = []
            if node["type"] == "option":
                option_nodes.append(node)
                i += 1
            else:
                if node.get("text"):
                    group["prompt"] = node["text"]
                # A {{tselect}} opens a menu of its own, even without a prompt.
                group["_tselect"] = True
                # Deeper-bullet options parsed as children of the tselect.
                for child in node.get("steps", []):
                    if child["type"] == "option":
                        option_nodes.append(child)
                    elif option_nodes:
                        # Some transcripts put an option's body at its own depth.
                        option_nodes[-1].setdefault("steps", []).append(child)
                i += 1
            if not option_nodes or node["type"] == "option":
                jumped = False
                while i < len(nodes):
                    sibling = nodes[i]
                    if sibling["type"] == "option":
                        if leaves_random_set(group, option_nodes, sibling):
                            break
                        option_nodes.append(sibling)
                        i += 1
                        continue
                    if not option_nodes:
                        break
                    next_option = next(
                        (
                            index
                            for index in range(i + 1, len(nodes))
                            if nodes[index]["type"] == "option"
                            or nodes[index]["type"] in ("menu", "random_marker")
                        ),
                        len(nodes),
                    )
                    between = nodes[i:next_option]
                    if (
                        next_option < len(nodes)
                        and nodes[next_option]["type"] == "option"
                        and between
                        # The reviewed runtime rejoin only ever handled choices; a
                        # random alternative's following condition gates that draw
                        # (Bran's "If this dialogue is chosen while located...").
                        and group["type"] == "choice"
                        and all(
                            step["type"] in ("action", "end", "jump", "condition")
                            for step in between
                        )
                        # An empty {{tcond}} before an option gates that option
                        # ("If the player has not bought loot keys access yet:"),
                        # and a condition holding its own menu/option (Reldo's
                        # "If the player has a message for him:") gates it too.
                        # Only a condition with a plain branch is the preceding
                        # option's post-option check.
                        and all(
                            step["type"] != "condition"
                            or (step.get("steps") and not clause_holds_option(step))
                            for step in between
                        )
                        # An option whose body already leaves the conversation
                        # (In Aid of the Myreque's citizens: "What do you think of
                        # your town?" ends {{tact|other}}) never reaches a
                        # following condition, so that condition is not its
                        # post-option check.
                        and not (
                            any(step["type"] == "condition" for step in between)
                            and (option_nodes[-1].get("steps") or [{}])[-1].get("type")
                            in ("jump", "end")
                        )
                    ):
                        # Some source pages put an option's action/end/"same as
                        # above" body, or a post-option {{tcond}}, at the same
                        # bullet depth before the next alternative. Keep it with
                        # the option it follows instead of closing the menu and
                        # reopening it.
                        jumped = jumped or between[-1]["type"] == "jump"
                        option_nodes[-1].setdefault("steps", []).extend(between)
                        i = next_option
                        continue
                    if (
                        jumped
                        and next_option == len(nodes)
                        and all(step["type"] == "jump" for step in between)
                    ):
                        # A menu written that way ends the same way: the last
                        # option's jump is its own body too.
                        option_nodes[-1].setdefault("steps", []).extend(between)
                        i = next_option
                        continue
                    option_text = str(option_nodes[-1].get("text", "")).rstrip(".!?")
                    if (
                        sibling.get("type") == "line"
                        and sibling.get("speaker", "").casefold() == "player"
                        and sibling.get("text", "").rstrip(".!?").casefold()
                        == option_text.casefold()
                    ):
                        # A same-depth player echo is the option's response;
                        # keep the continuation only until the next alternative.
                        # Do not absorb another parent-level choice into this branch.
                        next_control = next(
                            (
                                index
                                for index in range(i + 1, len(nodes))
                                if nodes[index]["type"]
                                in ("option", "menu", "random_marker", "condition")
                            ),
                            len(nodes),
                        )
                        option_nodes[-1].setdefault("steps", []).extend(
                            nodes[i:next_control]
                        )
                        i = next_control
                        if i < len(nodes) and nodes[i]["type"] == "option":
                            continue
                    break
            if (
                node["type"] == "option"
                and not random_options
                and lone_condition_option(option_nodes)
            ):
                # A condition the page wrote with `{{topt}}`: a menu of one option
                # would show the condition's prose to the player as a choice.
                condition = {k: v for k, v in option_nodes[0].items() if k != "steps"}
                condition["type"] = "condition"
                condition["steps"] = group_options(option_nodes[0].get("steps", []))
                result.append(condition)
                continue
            for option in option_nodes:
                group["options"].append(
                    {k: v for k, v in option.items() if k != "type"}
                )
                option_body = group["options"][-1]
                option_body["steps"] = group_options(option.get("steps", []))
            # Drop only a plain trailing duplicate stub; other empty choices can be meaningful.
            if kind == "choice" and group["options"]:
                last = group["options"][-1]
                if (
                    set(last) == {"text", "steps"}
                    and not last["steps"]
                    and any(
                        set(previous) == {"text", "steps"}
                        and previous["steps"]
                        and previous["text"] == last["text"]
                        for previous in group["options"][:-1]
                    )
                ):
                    group["options"].pop()
            result.append(group)
        else:
            if "steps" in node:
                node["steps"] = group_options(node["steps"])
            result.append(node)
            i += 1
    return result


# A later page's back option: "Prev", "Previous...", "Previous options...", "~ previous ~".
BACK_OPTION = re.compile(
    r"(?:~\s*)?prev(?:ious)?(?:\s+options?)?\s*(?:\.\.\.|\u2026|~)?", re.I
)
# The option that turns to a menu's next page: "More...", "More options...", "Next", "~ next ~".
PAGING_OPTION = re.compile(
    r"(?:~\s*)?(?:more(?:\s+options?)?|next)\s*(?:\.\.\.|\u2026|~)?", re.I
)
# A submenu's way back, whatever opened it: Monkey Madness I's "Return to previous menu".
MENU_BACK_OPTION = re.compile(r"return to (?:the )?previous menu\.?", re.I)
# "{{tact|end}" with a brace short (Transcript:Bear Your Soul): the Wiki prints it as
# text, so unrepaired it became an "unavailable" step where the conversation ends.
UNCLOSED_END = re.compile(r"(\{\{tact\|end\})(?=[ \t\r]*$)", re.M)


def resolve_back_options(steps, issues, opened_by=None):
    """Give a submenu's empty back option its `{{tact|previous}}`.

    `opened_by` is the text of the option whose body starts with this menu. When
    that option turns the page ("More...", "More options...", "Next", "~ next ~"),
    the menu is a later page and its "Prev"/"Previous..."/"Previous options..."/
    "~ previous ~" returns to the page before. "Return to previous menu" says so
    itself, so it returns from a submenu any option opened ("Talk about Caranock").
    The wiki writes `{{tact|previous}}` under most of them but leaves some bare
    (Lunar Diplomacy's "Prev" before "The trousers", Freeing Sir Amik Varze's
    "Previous...", The Fremennik Isles' "Previous options...", Monkey Madness I's
    "Return to previous menu"); bare, they ended the conversation. Only an option
    with no body is filled.
    """
    for index, node in enumerate(steps):
        if node.get("type") == "choice":
            parent = opened_by if index == 0 else None
            paged = parent is not None and PAGING_OPTION.fullmatch(parent)
            for option in node["options"]:
                text = str(option.get("text", "")).strip()
                if (
                    parent is not None
                    and not option.get("steps")
                    and (
                        (paged and BACK_OPTION.fullmatch(text))
                        or MENU_BACK_OPTION.fullmatch(text)
                    )
                ):
                    option["steps"] = [
                        dict(type="jump", target=None, reference="previous")
                    ]
                    issues.append(
                        dict(reason="Inferred submenu back option", text=text)
                    )
                else:
                    resolve_back_options(option.get("steps", []), issues, text)
        else:
            resolve_back_options(node.get("steps", []), issues)


def select_default(variants):
    """Choose a baseline conversation by headings, never by NPC name."""
    ordinary = {
        "standard dialogue",
        "normal dialogue",
        "dialogue",
        "talking",
        "talking to",
    }
    repeats = {"subsequent dialogue", "repeat dialogue", "subsequent conversation"}
    initial = {
        "initial dialogue",
        "initial conversation",
        "first conversation",
        "starting off",
        "starting out",
    }
    candidates = []
    for key, variant in variants.items():
        steps = variant["steps"]
        if not steps or steps[0]["type"] not in (
            "line",
            "choice",
            "random",
            "condition",
            "reference",
        ):
            continue
        *parents, label = [part.strip().casefold() for part in variant["section_path"]]
        if any(parent not in ordinary | initial for parent in parents):
            continue
        if label in ordinary:
            rank = 0
        elif label in repeats:
            rank = 1
        elif label in initial:
            rank = 2
        elif (
            parents
            and parents[0] in initial
            and re.match(r"(?:talking|speaking) to\b", label)
            and "again" not in label
        ):
            rank = 2
        elif label == "unsectioned":
            rank = 3
        elif label in ("pre-quest", "pre quest", "before quest") or re.match(
            r"(?:(?:standard|normal) dialogue\s+)?before\b", label
        ):
            rank = 4
        elif re.match(
            r"(?:without\b|if (?:the player )?(?:isn't|is not) (?:carrying|wearing)\b)",
            label,
        ):
            rank = 5
        else:
            continue
        candidates.append((rank, key))
    # ponytail: heading heuristic, ties use wiki order; explicit gameplay conditions need structured data.
    return (
        min(candidates, key=lambda candidate: candidate[0])[1] if candidates else None
    )


COMPLETION_ACTION = "Congratulations! Quest complete!"


def normalize_terminal_completion(steps):
    for node in steps:
        if node.get("steps"):
            normalize_terminal_completion(node["steps"])
        for option in node.get("options", []):
            normalize_terminal_completion([option])
    if (
        len(steps) >= 2
        and steps[-2] == {"type": "end"}
        and steps[-1].get("type") == "action"
        and steps[-1].get("text") == COMPLETION_ACTION
    ):
        steps[-2], steps[-1] = steps[-1], steps[-2]
    return steps


def apply_structure_annotations(name, raw, structure=None, revision=None):
    """Apply reviewed bullet-depth fixes to cached wiki text.

    Each fix names an exact source line and its hash, so a refreshed revision
    stops the dump for review instead of silently moving content. Only the
    bullet prefix changes; dialogue, templates, order and line endings stay in
    the source.
    """
    if not structure:
        return raw
    if revision is not None and structure.get("revision") != revision:
        raise ValueError(f"Stale dialogue structure annotation: {name}")
    lines = raw.splitlines(keepends=True)
    for fix in structure.get("lines", []):
        number = fix["line"]
        if not isinstance(number, int) or not 0 < number <= len(lines):
            raise ValueError(
                f"Stale dialogue structure annotation: {name} line {number}"
            )
        line = lines[number - 1]
        body, ending = line, ""
        for terminator in ("\r\n", "\r", "\n"):
            if line.endswith(terminator):
                body, ending = line[: -len(terminator)], terminator
                break
        if hashlib.sha256(body.encode()).hexdigest() != fix["sha256"]:
            raise ValueError(
                f"Stale dialogue structure annotation: {name} line {number}"
            )
        bullet = re.match(r"\*+", body)
        if not bullet:
            raise ValueError(
                f"Unbulleted dialogue structure annotation: {name} line {number}"
            )
        depth = fix["depth"]
        if not isinstance(depth, int) or isinstance(depth, bool) or depth < 1:
            raise ValueError(
                f"Invalid dialogue structure annotation depth: {name} line {number}"
            )
        lines[number - 1] = "*" * depth + body[bullet.end() :] + ending
    return "".join(lines)


def apply_capture_lines(name, raw, source, revision=None):
    """Replace cached wiki lines with the wording a validated live capture sends.

    The capture-backed text is an authored source input (data/dialogues/
    capture-sources.json) layered over the cached Wiki revision *before*
    parsing, so the parser, compaction and export see the corrected transcript
    like any other. Each entry names the revision, the exact source line and its
    hash, so a refreshed revision or a changed line stops the dump for review.
    An empty replacement drops the line; `insert_before` adds lines the capture
    sends that the Wiki lacks, ahead of the (hash-checked) anchor line. Everything
    else stays as cached.
    """
    if not source:
        return raw
    if revision is not None and source.get("revision") != revision:
        raise ValueError(f"Stale dialogue capture source: {name}")
    lines = raw.splitlines(keepends=True)
    for fix in source.get("lines", []):
        number = fix["line"]
        if not isinstance(number, int) or not 0 < number <= len(lines):
            raise ValueError(f"Stale dialogue capture source: {name} line {number}")
        line = lines[number - 1]
        body, ending = line, ""
        for terminator in ("\r\n", "\r", "\n"):
            if line.endswith(terminator):
                body, ending = line[: -len(terminator)], terminator
                break
        if hashlib.sha256(body.encode()).hexdigest() != fix["sha256"]:
            raise ValueError(f"Stale dialogue capture source: {name} line {number}")
        text = fix.get("text", body)
        inserted = fix.get("insert_before", [])
        if not isinstance(inserted, list) or not all(
            isinstance(item, str) for item in inserted
        ):
            raise ValueError(f"Invalid dialogue capture source: {name} line {number}")
        if any(
            not isinstance(item, str) or "\n" in item or "\r" in item
            for item in [text, *inserted]
        ):
            raise ValueError(f"Invalid dialogue capture source: {name} line {number}")
        if "text" not in fix and not inserted:
            raise ValueError(f"Invalid dialogue capture source: {name} line {number}")
        newline = ending or "\n"
        lines[number - 1] = "".join(item + newline for item in inserted) + text + ending
    return "".join(lines)


QUEST_WARNING_GUARDS = (
    (
        re.compile(
            r"Before starting this quest,? be aware that your combat level is "
            r"lower than the recommended level of (\d+)",
            re.I,
        ),
        lambda match: f"If the player's combat level is lower than {match[1]}:",
    ),
    (
        re.compile(
            r"Before starting this quest,? be aware that one or more of your "
            r"skill levels are lower than what is required",
            re.I,
        ),
        lambda match: "If the player's skill levels are lower than the quest requirements:",
    ),
)


def drop_blank_messages(steps):
    """Drop {{tbox|}} lines that carry nothing.

    Some transcripts write an empty {{tbox|}} between an NPC line and a menu
    (Transcript:Zembo). It would only show a blank message box. Only a box that
    is empty in the source goes, and not one that holds steps, so a box whose
    text the parser failed to read still shows up as blank.
    """
    steps[:] = [
        node
        for node in steps
        if not (node.pop("_blank", False) and not node.get("steps"))
    ]
    for node in steps:
        drop_blank_messages(node.get("steps", []))
        for option in node.get("options", []):
            drop_blank_messages(option.get("steps", []))


def guard_quest_warnings(steps, guarded=False):
    """Wrap a bare "recommended level" warning in the condition it implies.

    The Wiki transcribes the warning as a plain {{tbox}} on some pages, so the
    dump would show it to every player. The warning only appears when the player
    is under the recommended level (or lacks the skills), exactly as the pages
    that do carry a {{tcond}} say. Warnings already under a condition are left as
    they are.
    """
    for index, node in enumerate(steps):
        if not guarded and node.get("type") == "message":
            for pattern, condition in QUEST_WARNING_GUARDS:
                match = pattern.match(node.get("text", ""))
                if match:
                    steps[index] = dict(
                        type="condition", text=condition(match), steps=[node]
                    )
                    break
            else:
                guard_quest_warnings(node.get("steps", []), guarded)
            continue
        inner = guarded or node.get("type") == "condition" or "condition" in node
        guard_quest_warnings(node.get("steps", []), inner)
        for option in node.get("options", []):
            guard_quest_warnings(
                option.get("steps", []), inner or "condition" in option
            )


LINE_BREAK = re.compile(r"\s*<br\s*/?>\s*", re.I)
# A quote block around the whole document is the Wiki's presentation; its open and
# close tags fall in different paragraphs, where no parser pairs them.
QUOTE_BLOCK = re.compile(r"</?blockquote\s*>", re.I)


def document_paragraphs(variant, issues):
    """Read a section written as a document, not a conversation, as its paragraphs.

    A section with no list lines, whose every line is unrecognised prose and whose
    lines are broken by hand with `<br/>`, reproduces a document's own layout
    (Wanted!'s CommOrb dossiers): each blank-line paragraph becomes one message, its
    `<br/>` breaks kept as line breaks and its other line ends joined by a space, as the
    Wiki draws them. Prose without hand breaks is an editor's note and stays
    unavailable, as does a section mixing prose with list lines or recognised markup.
    """
    prose = variant.pop("_prose")
    if (
        variant.pop("_listed")
        or not variant["steps"]
        or any(step.get("type") != "unparsed" for step in variant["steps"])
        or not any(entry and LINE_BREAK.search(entry[1]) for entry in prose)
    ):
        return
    paragraphs, current = [], []
    for entry in prose + [None]:
        if entry is not None:
            current.append(entry)
        elif current:
            paragraphs.append(current)
            current = []
    steps = []
    for paragraph in paragraphs:
        joined = " ".join(line for _, line in paragraph)
        segments = LINE_BREAK.split(QUOTE_BLOCK.sub("", joined))
        text = "\n".join(filter(None, (clean(segment) for segment in segments)))
        if not text:
            continue
        node = dict(type="message", text=text)
        styled = "\n".join(
            filter(None, (clean(segment, colours=True) for segment in segments))
        )
        if styled != text:
            node["styled"] = styled
        steps.append(node)
    numbers = {entry[0] for entry in prose if entry is not None}
    issues[:] = [
        issue
        for issue in issues
        if not (
            issue.get("line") in numbers
            and issue.get("reason") == "Unrecognised markup retained"
        )
    ]
    variant["steps"] = steps


def parse_npc(name, raw, nav_templates=None):
    if nav_templates is None:
        nav_templates = load_navigation_templates()
    nav_template_names = {template.casefold() for template in nav_templates}
    variants, issues, headings = {}, [], []
    participants = participant_pages(raw)
    actors = {name, "Player", *participants}
    stack = []
    current = None
    raw = re.sub(
        r"<!--.*?-->", lambda match: "\n" * match[0].count("\n"), raw, flags=re.S
    )
    raw = UNCLOSED_END.sub(r"\1}", raw)
    # Seasonal pages share NPC identities, but only their activity may select
    # them. Item transcripts are played by their item's option, even when they
    # list NPC participants (Secret santa present's deliveries). Preserve that
    # source policy in the compact consumer contract.
    event_source = any(
        str(template.name).strip().casefold() == "transcript"
        and template.has(1)
        and str(template.get(1).value).strip().casefold() in ("event", "item")
        for template in mw.parse(raw).filter_templates(recursive=False)
    )
    poem = None
    source_lines = raw.splitlines()
    speakers = actors | labelled_speakers(source_lines)
    last_content_line = max(
        (number for number, text in enumerate(source_lines, 1) if text.strip()),
        default=0,
    )
    for number, original in enumerate(source_lines, 1):
        node_override = None
        line = original.strip()
        if not line:
            if current is not None:
                current["_prose"].append(None)
            continue
        if line.casefold() == "<poem>":
            poem = []
            poem_depth = stack[-1][0] if stack else 1
            continue
        if poem is not None:
            if line.casefold() != "</poem>":
                poem.append(clean(line))
                continue
            node_override = dict(type="message", text="\n".join(poem))
            line = "*" * poem_depth + " {{tbox}}"
            poem = None
        heading = re.fullmatch(r"(={2,6})\s*(.*?)\s*\1", line)
        if heading:
            level = len(heading[1])
            headings = [(n, h) for n, h in headings if n < level]
            headings.append((level, clean(heading[2])))
            current = None
            stack = []
            continue
        if line.lower().startswith(
            ("{{transcript|", "{{transcript list|", "{{external|")
        ):
            continue
        if (
            line.lower().startswith("{{incomplete")
            and mw.parse(line).filter_templates()
        ):
            t = mw.parse(line).filter_templates()[0]
            issues.append(
                dict(
                    line=number,
                    reason="Incomplete source",
                    text=clean(t.get(1).value) if t.has(1) else "",
                )
            )
            continue
        if current is None:
            path = [h for _, h in headings] or ["Unsectioned"]
            key = re.sub(r"[^a-z0-9]+", "-", "/".join(path).lower()).strip("-")
            base = key
            suffix = 2
            while key in variants:
                key = f"{base}-{suffix}"
                suffix += 1
            current = dict(
                label=path[-1], section_path=path, steps=[], _prose=[], _listed=False
            )
            variants[key] = current
        if (
            not line.startswith(("*", "{{", "'''"))
            and "the topic just asked about is left out" in line.casefold()
        ):
            current["_omit_selected"] = True
            continue
        bullet = re.fullmatch(r"(\*+)\s*(.*)", line)
        depth, body = (len(bullet[1]), bullet[2]) if bullet else (1, line)
        if bullet:
            current["_listed"] = True
        footer = trailing_template_name(original, name)
        if (
            number == last_content_line
            and footer
            and footer.casefold() in nav_template_names
        ):
            continue
        if not bullet:
            current["_prose"].append((number, line))
        node = node_override or parse_step(
            body, issues, number, actors, speakers if bullet else ()
        )
        while stack and stack[-1][0] >= depth:
            stack.pop()
        if stack:
            stack[-1][1].setdefault("steps", []).append(node)
        else:
            current["steps"].append(node)
        stack.append((depth, node))
    if poem is not None:
        raise ValueError(f"Unclosed poem in {name}")
    for variant in variants.values():
        document_paragraphs(variant, issues)
    for variant in variants.values():
        is_oracle = name == "Oracle" and variant["section_path"] == [
            "Standard dialogue"
        ]
        drop_blank_messages(variant["steps"])
        variant["steps"] = group_options(variant["steps"], random_options=is_oracle)
        resolve_back_options(variant["steps"], issues)
        normalize_terminal_completion(variant["steps"])
        guard_quest_warnings(variant["steps"])
        if is_oracle:
            variant["notes"] = [
                "Curated: numbered alternatives are random dialogue, not player choices; probabilities unknown."
            ]
    return dict(
        default=select_default(variants),
        variants=variants,
        review_issues=issues,
        participants=participants,
        **({"activation": "explicit"} if event_source else {}),
    )


def gameplay_step(node, name):
    """Drop editorial/source data while retaining dialogue flow and gameplay requirements."""
    if node.get("type") == "line" and node.get("speaker") in (name, "Player"):
        result = {"npc" if node["speaker"] == name else "player": node["text"]}
        if node.get("styled"):
            result["styled"] = node["styled"]
        # An {{Anchor}} on speech is a navigation target like any other.
        if node.get("_anchors"):
            result["_anchors"] = node["_anchors"]
    elif node.get("type") == "unparsed":
        result = {"type": "unavailable"}
    else:
        result = {
            key: value
            for key, value in node.items()
            if key
            in (
                "type",
                "speaker",
                "text",
                "styled",
                "condition",
                "condition_id",
                "action",
                "target",
                "reference",
                "section",
                "reason",
                "action_source",
                "prompt",
                "count",
                "non_repeating",
                "_shared",
                "_identity",
                "_anchors",
                "_anchor",
                "_continue_to",
                "_tselect",
            )
            and value is not None
        }
    if node.get("display") == "overhead":
        result["presentation"] = "overhead"
    if node.get("steps"):
        result["steps"] = [gameplay_step(child, name) for child in node["steps"]]
    if "options" in node:
        result["options"] = [gameplay_step(option, name) for option in node["options"]]
    if result.get("prompt", "").lower() in ("select an option", "select an option."):
        result.pop("prompt")
    return result


def gameplay_npc(name, parsed):
    default = parsed["default"]
    variants = {
        key: [gameplay_step(step, name) for step in variant["steps"]]
        for key, variant in parsed["variants"].items()
    }
    return {
        "default": default,
        "variants": variants,
        "sections": {
            key: value["section_path"] for key, value in parsed["variants"].items()
        },
        "participants": parsed.get("participants", []),
        "_omit_selected": [
            key
            for key, variant in parsed["variants"].items()
            if variant.get("_omit_selected")
        ],
        **({"activation": parsed["activation"]} if "activation" in parsed else {}),
    }


SHOPS = "shops-items-by-shop.json"
# A wiki link and a shop page title disagree on decoration, not on identity.
SHOP_DECORATION = re.compile(r"\[\[|\]\]|\s*\(shop\)\s*$", re.I)
# A shop's infobox version, appended to its page title by the shops dump.
SHOP_VERSION = re.compile(r"^(?P<page>.*\S)\s+\((?P<version>[^()]+)\)$")


def normalise_shop(name):
    """Fold a target and a shop page title onto one key, or "" when there is none."""
    name = re.sub(r"\{\{!\}\}.*$", "", name)  # pipe-trick display half
    name = SHOP_DECORATION.sub("", name).strip().strip(".").casefold()
    return re.sub(r"\s+", " ", re.sub(r"^the\s+", "", name))


def shop_keys(name):
    """Spellings a dialogue may use for one shop, loosest last; "" is never a key."""
    key = normalise_shop(name)
    # Tried strictest first, so a target spelled exactly like a shop still resolves
    # when a near-identical sibling would make the looser keys ambiguous. The wiki
    # and the shop title disagree on hyphens and spacing (Black Market Goods vs
    # Black-market Goods); dropping punctuation entirely settles that.
    spellings = (name, key, re.sub(r"[^a-z0-9]", "", key))
    return [k for k in dict.fromkeys(spellings) if k]


def shop_index():
    """Return exact names and base names for versioned shops."""
    path = config.DOCS_PATH / SHOPS
    if not path.exists():
        print(f"{path} not built; every interface stays open_interface", flush=True)
        return {}
    shops = json.loads(path.read_text(encoding="utf-8"))
    names = collections.defaultdict(set)
    for shop in shops:
        for key in shop_keys(shop):
            names[key].add(shop)
    # Two shops folding onto one key cannot be told apart.
    index = {
        key: {"target": value.pop()} for key, value in names.items() if len(value) == 1
    }
    # The shops dump splits one shop page into a shop per infobox version
    # ("Ned's Handmade Rope (100% Wool) (Default)" and "(Fremennik Isles)"), but
    # a dialogue names the page. Hand the consumer every version to choose from.
    versions = collections.defaultdict(set)
    for shop in shops:
        match = SHOP_VERSION.match(shop)
        if match:
            for key in shop_keys(match["page"]):
                versions[key].add((match["page"], shop))
    for key, value in versions.items():
        pages = {page for page, _ in value}
        if key not in names and len(value) > 1 and len(pages) == 1:
            index[key] = {
                "target": pages.pop(),
                "shops": sorted(shop for _, shop in value),
            }
    return index


SHOP_WORD = re.compile(r"\s+shop\.?$", re.I)


def shop_for(target, index, redirects=None):
    """The shop a dialogue's link opens: by its own title, else where the wiki
    redirects it (a shop page that moved since the transcript was written).

    A redirect has to land on a shop's exact title. The looser spellings are for
    a transcript's own wording; a redirect goes to whatever page the link now
    means ("Death Animations" goes to the "Death" page, which those spellings
    would fold onto "Death (shop)")."""
    shop = next((index[key] for key in shop_keys(target or "") if key in index), None)
    if shop:
        return shop
    # A transcript may call a pub's window "Auburn Pub shop" where the shops dump
    # titles the shop "The Auburn Pub". The trailing word is dropped only once the
    # target as written has matched nothing, so a shop whose title really ends in
    # "Shop" keeps its own match.
    bare = SHOP_WORD.sub("", target or "")
    if bare != target:
        shop = next((index[key] for key in shop_keys(bare) if key in index), None)
        if shop:
            return shop
    moved = (redirects or {}).get(target)
    return index.get(moved) if moved else None


def unmatched_shop_links(npcs, index):
    """Interface links that name no shop, as the wiki titles to look redirects up for."""
    links = set()

    def walk(node):
        if isinstance(node, dict):
            target = (
                node.get("target") if node.get("action") == "open_interface" else None
            )
            if target and not shop_for(target, index):
                links.add(target)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(npcs)
    return sorted(links)


def resolve_shops(npcs, index, redirects=None):
    """Retag interfaces naming a known shop so consumers can join on the shops dump."""
    resolved = 0

    def walk(node):
        nonlocal resolved
        if isinstance(node, dict):
            target = (
                node.get("target") if node.get("action") == "open_interface" else None
            )
            shop = shop_for(target, index, redirects)
            if shop:
                node["action"] = "open_shop"
                node.update(shop)
                resolved += 1
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(npcs)
    from scripts.dialogues.hooks import walk as nodes

    for record in npcs.values():
        variants = (
            [record]
            if isinstance(record, list)
            else [
                *record.get("variants", {}).values(),
                *record.get("branches", {}).values(),
                record.get("steps", []),
            ]
        )
        steps = [node for variant in variants for node in nodes(variant)]
        shops = {
            (node["target"], tuple(node.get("shops", ())))
            for node in steps
            if node.get("action") == "open_shop"
        }
        if len(shops) == 1:
            target, versions = next(iter(shops))
            shop = {"target": target, **({"shops": list(versions)} if versions else {})}
            for node in steps:
                if (
                    node.get("action") == "open_interface"
                    and not node.get("target")
                    and re.fullmatch(
                        r"\(?Shop interface opens\.?\)?", node.get("text", ""), re.I
                    )
                ):
                    node.update(action="open_shop", **shop)
                    resolved += 1
    return resolved


# A master's assignment line is a fixed game message, not a wiki template, so it
# survives as prose. Consumers cannot act on "[number] [monster]", so retag it as a
# slug the Slayer plugin starts a task from.
SLAYER_TASKS = "slayer-tasks.json"
SLAYER_ASSIGNMENT = re.compile(
    r"Your new task is to kill \[(?:amount|number)\] \[(?:task monster|monster)\]",
    re.I,
)
# The tip itself is dynamic; the transcript only notes that the master gives one.
SLAYER_TIP = re.compile(r"provides the corresponding Slayer task tip", re.I)


def slayer_masters():
    """Transcript names that assign tasks, taken from the Slayer tasks dump."""
    path = config.DOCS_PATH / SLAYER_TASKS
    if not path.exists():
        print(f"{path} not built; no Slayer lines are slugged", flush=True)
        return set()
    return {
        master["dialogue"]
        for master in json.loads(path.read_text(encoding="utf-8")).values()
        if master.get("dialogue")
    }


def resolve_slayer(npcs, masters):
    """Retag a Slayer master's assignment line and task tip so consumers can act.

    The master name is written to ``target`` so a consumer joins on the Slayer
    tasks dump instead of inferring the master from the runtime NPC.
    """
    resolved = 0

    def walk(node, master):
        nonlocal resolved
        if isinstance(node, dict):
            text = node.get("npc")
            if isinstance(text, str) and SLAYER_ASSIGNMENT.search(text):
                node.pop("npc")
                node["type"] = "action"
                node["action"] = "slayer_assignment"
                node["target"] = master
                node["text"] = text
                node["action_source"] = "text"
                resolved += 1
            elif (
                node.get("type") == "action"
                and isinstance(node.get("text"), str)
                and SLAYER_TIP.search(node["text"])
            ):
                node["action"] = "slayer_task_tip"
                node["target"] = master
                node["action_source"] = "text"
                resolved += 1
            for value in node.values():
                walk(value, master)
        elif isinstance(node, list):
            for item in node:
                walk(item, master)

    for master in masters:
        record = npcs.get(master)
        if record:
            walk(record, master)
    return resolved


def action_report(npcs):
    """Every prose-inferred action plus the prose left unslugged, for human review."""
    inferred, unmatched = (
        collections.defaultdict(collections.Counter),
        collections.Counter(),
    )
    owners = collections.defaultdict(set)

    def walk(name, node):
        if isinstance(node, dict):
            if node.get("action_source") == "text":
                slug = node.get("action") or node["type"]
                key = (node.get("target", ""), node.get("text", ""))
                inferred[slug][key] += 1
                owners[slug, key].add(name)
            elif node.get("type") == "action" and "action" not in node:
                unmatched[node.get("text", "")] += 1
                owners["", node.get("text", "")].add(name)
            for value in node.values():
                walk(name, value)
        elif isinstance(node, list):
            for item in node:
                walk(name, item)

    for name, npc in npcs.items():
        walk(name, npc)

    def examples(key):
        names = sorted(owners[key])
        shown = ", ".join(names[:3])
        return f"{shown}{', +%d more' % (len(names) - 3) if len(names) > 3 else ''}"

    total = sum(sum(c.values()) for c in inferred.values())
    lines = [
        "Inferred dialogue actions",
        "=" * 72,
        "Generated by scripts/dialogues/update.py -- do not edit by hand.",
        "",
        "Every step in the INFERRED sections was slugged by matching a regex against",
        "the wiki's prose, not by reading a template parameter, and carries",
        'action_source="text" in docs/npc-dialogues.json. Read each line and check',
        "the slug (and target) describe what the prose says. Wrong ones mean a",
        "pattern in PROSE_ACTIONS is too loose; the UNMATCHED section is the other",
        "half of the review -- anything there that clearly is one of the slugs means",
        "a pattern is too tight.",
        "",
        "Template-derived slugs (opens/opens2/receives/gives) are exact and are not",
        "listed here.",
        "",
        f"{total} inferred steps, {sum(unmatched.values())} left as prose.",
        "",
    ]
    for slug in sorted(inferred):
        counts = inferred[slug]
        lines.append("")
        lines.append(
            f"INFERRED {slug}  ({sum(counts.values())} steps, {len(counts)} distinct)"
        )
        lines.append("-" * 72)
        for (target, text), count in counts.most_common():
            lines.append(f"  [{count:>3}] {text}".rstrip())
            if target:
                lines.append(f"        target: {target}")
            lines.append(f"        npcs:   {examples((slug, (target, text)))}")
    lines.append("")
    lines.append("")
    lines.append(
        f"UNMATCHED  ({sum(unmatched.values())} steps, {len(unmatched)} distinct) "
        "-- still prose, no action key"
    )
    lines.append("-" * 72)
    for text, count in unmatched.most_common():
        lines.append(f"  [{count:>3}] {text}".rstrip())
        lines.append(f"        npcs:   {examples(('', text))}")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--offline", action="store_true", help="Use the saved wiki sources."
    )
    parser.add_argument(
        "--out", type=Path, default=config.DOCS_PATH / "npc-dialogues.json"
    )
    parser.add_argument(
        "--refresh", action="store_true", help="Refresh cached wiki revisions"
    )
    parser.add_argument(
        "--shop-redirects",
        action="store_true",
        help="With --offline, still ask the wiki where shop links that name no shop redirect",
    )
    args = parser.parse_args()
    if args.offline and args.refresh:
        parser.error("--refresh cannot be combined with --offline")
    if args.offline:
        missing = [
            str(path)
            for path in (CACHE, QUEST_CACHE, NPC_CACHE, TEMPLATE_CACHE)
            if not path.exists()
        ]
        if missing:
            parser.error(
                "Missing source caches; run online first: " + ", ".join(missing)
            )
    pages = read_cache(CACHE) if args.offline else fetch(refresh=args.refresh)
    nav_templates = load_navigation_templates()
    bindings = json.loads(
        (config.DATA_PATH / "dialogues" / "runtime-bindings.json").read_text(
            encoding="utf-8"
        )
    )
    capture_sources = json.loads(
        (config.DATA_PATH / "dialogues" / "capture-sources.json").read_text(
            encoding="utf-8"
        )
    )
    npcs, quests, issues = {}, {}, {}
    types = collections.defaultdict(set)
    for sources, output in ((pages, npcs), (read_cache(QUEST_CACHE), quests)):
        for title, page in sorted(sources.items()):
            if page.get("missing"):
                issues[title] = [{"reason": "Missing referenced page"}]
                continue
            name = title.removeprefix("Transcript:")
            types[transcript_type(page["wikitext"])].add(title)
            structure = bindings.get(name, {}).get("structure")
            raw = apply_structure_annotations(
                name, page["wikitext"], structure, page["revision"]
            )
            raw = apply_capture_lines(
                name, raw, capture_sources.get(name), page["revision"]
            )
            parsed = parse_npc(name, raw, nav_templates)
            output[name] = gameplay_npc(name, parsed)
            output[name]["source"] = {"page": title, "revision": page["revision"]}
            if parsed["review_issues"]:
                issues[title] = parsed["review_issues"]
    if npcs.keys() & quests.keys():
        raise ValueError("NPC and quest transcript names overlap")
    index = enrich_records(
        npcs, quests, read_cache(NPC_CACHE), clean, bindings, transcript_pages=pages
    )
    shops = shop_index()
    if args.offline and not args.shop_redirects:
        redirects = read_cache(SHOP_REDIRECT_CACHE)
    else:
        import requests

        redirects = fetch_redirects(
            unmatched_shop_links(npcs, shops), requests.Session()
        )
        save(SHOP_REDIRECT_CACHE, redirects)
    resolved = resolve_shops(npcs, shops, redirects)
    # Shared quest replies retain their NPC source IDs, including inferred shops.
    source_shops = {
        node["id"]: {key: node[key] for key in ("target", "shops") if key in node}
        for record in npcs.values()
        for steps in [
            *record["variants"].values(),
            *record.get("branches", {}).values(),
        ]
        for node in dialogue_nodes(steps)
        if node.get("action") == "open_shop" and "id" in node
    }
    for record in quests.values():
        for steps in [
            *record["variants"].values(),
            *record.get("branches", {}).values(),
        ]:
            for node in dialogue_nodes(steps):
                if (
                    node.get("action") == "open_interface"
                    and node.get("id") in source_shops
                ):
                    node.update(source_shops[node["id"]])
    resolved += resolve_shops(quests, shop_index())
    slayer = resolve_slayer(npcs, slayer_masters())
    report_text = action_report({**npcs, **quests})
    authoring = {}
    for group in (npcs, quests):
        for name, record in group.items():
            authoring["Transcript:" + name] = compact_record(record)
    dialogues = dict(sorted({**npcs, **quests}.items()))
    data = {"records": dialogues, "authoring": authoring, "index": index}
    apply_bindings(data, bindings)
    apply_corrections(
        data,
        json.loads(
            (config.DATA_PATH / "dialogues" / "corrections.json").read_text(
                encoding="utf-8"
            )
        ),
    )
    # After corrections: their fingerprints cover the record without this field.
    identities = npc_identities(read_cache(NPC_CACHE), clean)
    for name, record in data["records"].items():
        annotate_speaker_ids(
            record,
            data["authoring"].get("Transcript:" + name, {}).get("participants", []),
            identities,
            own_page=name if name in npcs else None,
        )
    dialogues = dict(sorted(data["records"].items()))
    classified = {title for titles in types.values() for title in titles}
    for name in dialogues:
        title = "Transcript:" + name
        if title not in classified:
            # Authored corrections can supply a record with no Wiki transcript.
            types["unclassified"].add(title)
    report = config.DATA_PATH / "dialogues" / "inferred-actions.txt"
    report.write_text(report_text, encoding="utf-8")
    save(config.DATA_PATH / "dialogues" / "authoring-index.json", authoring)
    save(args.out, dialogues)
    save(args.out.with_name("npc-dialogues-minified.json"), dialogues, minified=True)
    # Activity consumers can import this complete generated artifact without
    # replacing a game's independently updated ordinary NPC/quest catalogue.
    save(
        args.out.with_name("event-dialogues.json"),
        {
            name: record
            for name, record in dialogues.items()
            if record.get("activation") == "explicit"
        },
    )
    save(args.out.with_name("npc-dialogue-index.json"), index)
    save(
        args.out.with_name("dialogue-types.json"),
        {kind: sorted(titles) for kind, titles in sorted(types.items())},
    )
    write_split(args.out.parent, (dialogues,))
    save(config.DATA_PATH / "dialogues" / "review-issues.json", issues)
    print(
        f"Wrote {len(npcs)} NPCs and {len(quests)} quest/reference pages, {sum(len(n.get('variants', {'standard-dialogue': n.get('steps', [])})) for n in npcs.values())} variants, "
        f"{sum('steps' in n or n.get('default') is not None for n in npcs.values())} selected defaults to {args.out}"
    )
    print(f"Resolved {resolved} interfaces to a named shop")
    print(f"Slugged {slayer} Slayer lines")


if __name__ == "__main__":
    main()
