"""
Author:  Toby Wisener
Email:   tobywisener@googlemail.com

Description:
Parsing of OSRS Wiki monster drop tables from raw wikitext.

Turns the ``==Drops==`` sections of a monster page into structured drop lines:
one :class:`ParsedDrop` per ``{{DropsLine}}`` / ``{{DropsLineClue}}`` template,
plus the shared-table accesses (rare drop table, gem table, herb tables, seed
tables) the page rolls into. Rarities written as wiki arithmetic
(``{{#expr:}}`` / ``{{#var:}}``) are evaluated here; word rarities ("Common",
"Rare") resolve to a documented convention and are flagged as assumed.

This is a port of the OpenRune-Server wiki drop dumper
(``tools/wiki-dumping``), reduced to what the JSON dump needs and detached from
that project's cache/gameval lookups.

Copyright (c) 2026, Toby Wisener

###############################################################################
This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version.
This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
GNU General Public License for more details.
You should have received a copy of the GNU General Public License
along with this program.  If not, see <http://www.gnu.org/licenses/>.
###############################################################################
"""

import ast
import json
import logging
import math
import re
from dataclasses import dataclass, field, replace
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from fractions import Fraction
from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from scripts.drops.reward_chain import parse_reward_policy, parse_unique_chain_policy

import mwparserfromhell

logger = logging.getLogger(__name__)

# Drop sections, in the sense the wiki uses them (not the JSON export shape).
SECTION_GUARANTEED = "Guaranteed"
SECTION_MAIN = "Main"
SECTION_TERTIARY = "Tertiary"

# Shared drop tables a monster page can roll into. The key is the name used in
# the JSON export; the label is how the wiki refers to the table in prose.
SUBTABLE_LABELS = {
    "herb": "herb drop table",
    # Multi-roll herb tables have no single shared table to point at, so they
    # keep the empty key the Kotlin exporter used.
    "": "multi-roll herb drop table",
    "usefulHerb": "useful herb drop table",
    "combatHerb": "combat herb drop table",
    "gem": "gem drop table",
    "seed": "general seed drop table",
    "rareSeed": "rare seed drop table",
    "uncommonSeed": "uncommon seed drop table",
    "allotmentSeed": "allotment seed drop table",
    "treeHerbSeed": "tree-herb seed drop table",
    "talisman": "talisman drop table",
    "birdNest": "bird nest drop table",
    "rareDrop": "rare drop table",
    "megaRare": "mega-rare drop table",
    "gwdRareDrop": "God Wars Dungeon-variant rare drop table",
    "gwdGem": "God Wars Dungeon-variant gem drop table",
    "gwdMegaRare": "God Wars Dungeon-variant mega-rare drop table",
}


@dataclass
class ParsedDrop:
    """A single ``{{DropsLine}}`` row."""

    name: str
    quantity: str
    rarity: str
    section: str
    subsection: str = ""
    assumed_rarity: bool = False
    is_nothing: bool = False
    is_noted: bool = False
    notes: List[str] = field(default_factory=list)
    clue_scroll_box: bool = False
    is_reward: bool = False
    alternate_rarity: str = ""
    reward_source_rarity: str = ""
    # The source-stated rule that selects the second quantity alternative,
    # e.g. {"type": "perfect_kill"}; None when the source publishes no rule.
    quantity_condition: Optional[Dict[str, str]] = None
    # Name of the group-d footnote saying this row is dropped together with its
    # neighbour, or "" when the row is its own slot.
    bundle_ref: str = ""
    bundle_eligibility: List[str] = field(default_factory=list)
    rolls: int = 1
    # A conditional sub-table: one access roll, then one weighted item from the
    # group. Empty fields mean the row is not in such a group.
    group_key: str = ""
    group_access_numerator: int = 0
    group_access_denominator: int = 0
    group_weight_numerator: int = 0
    group_weight_denominator: int = 0
    roll_group: str = ""
    # The row's own ``dropversion``: only that infobox version drops it (Goblin (Goblin Village)'s
    # Red goblin mail, Damis' Shadow diamond); "" when every version on the table does.
    drop_version: str = ""


@dataclass
class ParsedSubtableAccess:
    """A roll from a monster's main table into a shared drop table."""

    table_key: str
    numerator: int
    denominator: int
    subsection: str
    rolls: int = 1
    roll_count_weights: List[Dict[str, int]] = field(default_factory=list)
    unresolved_roll_count: bool = False
    # What this page multiplies the shared table's quantities by, as a (minimum,
    # maximum) pair, and the quantities it states itself, by item name.
    quantity_multiplier: Optional[Tuple[int, int]] = None
    quantity_overrides: Dict[str, Tuple[int, int]] = field(default_factory=dict)
    # Resolved rows that drop whenever this shared table is rolled.
    bonus_drops: List = field(default_factory=list)
    # Only for a killer who stands on the monster's south-west tile (the sea snakes).
    south_west_tile: bool = False


@dataclass
class ParsedDropTable:
    """One drop table on a wiki page (a page can carry several)."""

    table_name: str
    drop_variant: str
    drops: List[ParsedDrop]
    subtable_accesses: List[ParsedSubtableAccess]
    npc_ids: List[int]
    excluded_npc_ids: List[int] = field(default_factory=list)
    rolls: int = 1
    reward_policy: Optional[Dict] = None
    exact_main_pool: bool = False


# ---------------------------------------------------------------------------
# Template helpers
# ---------------------------------------------------------------------------


def template_params(template) -> Dict[str, str]:
    """Map a wikitext template's parameters to a dictionary.

    Named parameters are lowercased; positional parameters are keyed ``_0``,
    ``_1``, ... in the order they appear.

    :param template: A mwparserfromhell template object.
    :return: Dictionary of parameter name to value.
    """
    params: Dict[str, str] = {}
    positional = 0
    for param in template.params:
        value = str(param.value).strip()
        if param.showkey:
            params[str(param.name).strip().lower()] = value
        else:
            params[f"_{positional}"] = value
            positional += 1
    return params


def extract_templates(
    wikitext: str, template_name: str
) -> List[Tuple[str, Dict[str, str]]]:
    """Extract every instance of a named template from wikitext.

    :param wikitext: Raw wikitext to search.
    :param template_name: Template name to match (case insensitive).
    :return: List of (raw parameter text, parsed parameters) tuples.
    """
    wanted = template_name.lower()
    found = []
    for template in mwparserfromhell.parse(wikitext).filter_templates():
        if str(template.name).strip().lower() != wanted:
            continue
        raw = "|".join(str(param) for param in template.params)
        found.append((raw, template_params(template)))
    return found


def _first_fraction(raw: str) -> Optional[Tuple[int, int]]:
    """Read the first ``n/m`` fraction out of a string.

    A decimal numerator keeps its value in whole numbers: the brutal blue dragon's
    ``1.5/128`` rare drop table access is 3/256, not the 5/128 after its point.
    """
    match = re.search(r"(\d+(?:\.\d+)?)\s*/\s*(\d+)", raw.strip())
    if not match:
        return None
    if "." in match.group(1):
        rate = Fraction(match.group(1)) / int(match.group(2))
        return rate.numerator, rate.denominator
    return int(match.group(1)), int(match.group(2))


# ---------------------------------------------------------------------------
# Rarity resolution
# ---------------------------------------------------------------------------

# Conventional RS rarity buckets. These are assumptions, not wiki data — every
# drop that uses one is flagged `assumed_rarity` in the export so it can be
# found and overridden.
ASSUMED_RATES = {
    "common": 8,
    "uncommon": 32,
    "rare": 128,
    "very rare": 512,
    # No meaningful bucket; treated as rare so the drop exists rather than
    # vanishing.
    "varies": 128,
    "random": 128,
    "unknown": 128,
}

# Clue scroll base rates are monster-specific on the wiki; these are per-tier
# fallbacks only.
ASSUMED_CLUE_RATES = {
    "beginner": 50,
    "easy": 128,
    "medium": 150,
    "hard": 256,
    "elite": 500,
    "master": 750,
}

VAR_DEFINE_HEAD = re.compile(r"\{\{\s*#vardefine(?:echo)?\s*:\s*([^|}]+)\|", re.I)
VAR_USE = re.compile(r"\{\{\s*#var\s*:\s*([^|}]+?)\s*(?:\|[^}]*)?\}\}", re.I)
EXPR = re.compile(r"\{\{\s*#expr\s*:\s*([^{}]*)\}\}", re.I)
ROUND_SUFFIX = re.compile(r"\s+round\s+(-?\d+)\s*$", re.I)


def collect_page_vars(wikitext: str) -> Dict[str, str]:
    """Collect ``{{#vardefine:}}`` values declared anywhere on a page.

    :param wikitext: Raw wikitext of the page.
    :return: Dictionary of variable name (lowercased) to raw value.
    """
    page_vars = {}
    for match in VAR_DEFINE_HEAD.finditer(wikitext):
        value = _read_balanced(wikitext, match.end())
        if value is None:
            continue
        page_vars[match.group(1).strip().lower()] = value.strip()
    return page_vars


def _read_balanced(text: str, start: int) -> Optional[str]:
    """Read up to the ``}}`` closing an already-open template, honouring nesting."""
    depth = 1
    index = start
    out = []
    while index < len(text):
        if text.startswith("{{", index):
            depth += 1
            out.append("{{")
            index += 2
        elif text.startswith("}}", index):
            depth -= 1
            if depth == 0:
                return "".join(out)
            out.append("}}")
            index += 2
        else:
            out.append(text[index])
            index += 1
    return None


def evaluate_expression(expression: str) -> Optional[str]:
    """Evaluate wiki ``#expr`` arithmetic: ``+ - * / ( )`` and a trailing ``round n``.

    :param expression: The expression body, without the surrounding template.
    :return: The evaluated value as plain text, or None if it cannot be evaluated.
    """
    trimmed = expression.strip()
    if not trimmed or _contains_markup(trimmed):
        return None

    round_match = ROUND_SUFFIX.search(trimmed)
    body = trimmed[: round_match.start()] if round_match else trimmed
    places = int(round_match.group(1)) if round_match else -1

    value = _arithmetic(body)
    if value is None or not math.isfinite(value):
        return None

    quantum = Decimal(1).scaleb(-(places if places >= 0 else 6))
    try:
        scaled = Decimal(value).quantize(quantum, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        return None
    return format(scaled.normalize(), "f")


def _arithmetic(body: str) -> Optional[float]:
    """Evaluate a plain arithmetic expression, returning None on anything unexpected."""
    if not re.fullmatch(r"[\d\s.+\-*/()]+", body or ""):
        return None
    try:
        node = ast.parse(body, mode="eval").body
    except SyntaxError:
        return None
    try:
        return _eval_node(node)
    except (TypeError, ValueError, ZeroDivisionError, OverflowError):
        return None


def _eval_node(node) -> float:
    """Evaluate a whitelisted arithmetic AST node."""
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return float(node.value)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        operand = _eval_node(node.operand)
        return operand if isinstance(node.op, ast.UAdd) else -operand
    if isinstance(node, ast.BinOp):
        left = _eval_node(node.left)
        right = _eval_node(node.right)
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        if isinstance(node.op, ast.Div):
            return left / right
    raise ValueError("unsupported expression")


def _contains_markup(text: str) -> bool:
    return "{{" in text or "}}" in text or "#expr" in text or "#var" in text


def _expand(text: str, page_vars: Dict[str, str], depth: int = 0) -> Optional[str]:
    """Substitute ``#var`` then evaluate ``#expr``, innermost first."""
    if depth > 8:
        return None

    changed = False

    def replace_var(match):
        nonlocal changed
        value = page_vars.get(match.group(1).strip().lower())
        if value is None:
            return match.group(0)
        changed = True
        return f"({value})"

    def replace_expr(match):
        nonlocal changed
        value = evaluate_expression(match.group(1))
        if value is None:
            return match.group(0)
        changed = True
        return value

    current = EXPR.sub(replace_expr, VAR_USE.sub(replace_var, text))
    if not changed:
        return current
    return _expand(current, page_vars, depth + 1)


def resolve_rarity(
    rarity: str, item_name: str, page_vars: Dict[str, str]
) -> Optional[Tuple[str, bool]]:
    """Resolve a wiki rarity field into plain ``n/m`` text.

    :param rarity: The raw rarity field from the drop line.
    :param item_name: Drop name, used only to pick a clue scroll tier fallback.
    :param page_vars: Variables declared on the page, from :func:`collect_page_vars`.
    :return: A (rarity text, assumed) tuple, or None when it cannot be resolved.
    """
    raw = rarity.strip()
    if not raw:
        return None

    # "Always" is load-bearing downstream (guaranteed drops key off it).
    if raw.lower() == "always":
        return None

    expanded = _expand(raw, page_vars)
    if (
        expanded
        and not _contains_markup(expanded)
        and any(c.isdigit() for c in expanded)
    ):
        return expanded, False

    assumed = _assumed_rate_for(raw, item_name)
    if assumed is not None:
        return f"1/{assumed}", True
    return None


def _assumed_rate_for(raw: str, item_name: str) -> Optional[int]:
    label = raw.lower().strip()
    if label not in ASSUMED_RATES and not any(
        label.startswith(k) for k in ASSUMED_RATES
    ):
        return None

    name = item_name.lower()
    if "clue scroll" in name:
        for tier, rate in ASSUMED_CLUE_RATES.items():
            if tier in name:
                return rate

    if label in ASSUMED_RATES:
        return ASSUMED_RATES[label]
    for key, rate in ASSUMED_RATES.items():
        if label.startswith(key):
            return rate
    return None


# ---------------------------------------------------------------------------
# Drop rate parsing
# ---------------------------------------------------------------------------

DECIMAL_FRACTION_RARITY = re.compile(r"(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)")
BRIMSTONE_RARITY_TEMPLATE = re.compile(r"\{\{\s*Brimstone\s+rarity\s*\|\s*(\d+)", re.I)
BRIMSTONE_BONUS_FLAG = re.compile(r"(?:\|\s*bonus\s*=\s*yes|\|\s*yes\s*\}\})", re.I)


def is_brimstone_rarity(rarity: str) -> bool:
    """True when a rarity uses the combat-level scaled brimstone key template."""
    return bool(BRIMSTONE_RARITY_TEMPLATE.search(rarity.strip()))


def has_brimstone_konar_bonus(rarity: str) -> bool:
    """True when a brimstone key rarity carries the Konar task bonus flag."""
    return bool(BRIMSTONE_BONUS_FLAG.search(rarity))


def has_known_drop_rate(rarity: str) -> bool:
    """True when a rarity field carries a usable numeric rate."""
    trimmed = rarity.strip()
    if not trimmed:
        return False
    if trimmed.lower() == "always":
        return True
    if is_brimstone_rarity(trimmed):
        return True
    if _contains_markup(trimmed):
        return False
    if DECIMAL_FRACTION_RARITY.search(trimmed):
        return True
    return bool(re.fullmatch(r"-?\d+", trimmed))


def _parse_decimal_fraction(trimmed: str) -> Optional[Tuple[int, int]]:
    match = DECIMAL_FRACTION_RARITY.search(trimmed)
    if not match:
        return None
    numerator = int(
        Decimal(match.group(1)).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    )
    denominator = int(
        Decimal(match.group(2)).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    )
    if numerator == denominator and Decimal(match.group(1)) < Decimal(match.group(2)):
        raise ValueError(
            "Rounded drop rate would become guaranteed; an exact fraction is required"
        )
    return numerator, denominator


def parse_main_rarity(rarity: str) -> Optional[Tuple[int, int]]:
    """Parse a main-table rarity into a (weight, roll denominator) pair."""
    if not has_known_drop_rate(rarity) or rarity.strip().lower() == "always":
        return None
    fraction = _parse_decimal_fraction(rarity.strip())
    if fraction:
        return fraction
    if re.fullmatch(r"-?\d+", rarity.strip()):
        weight = int(rarity.strip())
        return weight, weight
    return None


def parse_tertiary_rarity(rarity: str) -> Optional[Tuple[int, int]]:
    """Parse a tertiary rarity into a (weight, out of) pair."""
    if rarity.strip().lower() == "always":
        return 1, 1
    if not has_known_drop_rate(rarity):
        return None
    return _parse_decimal_fraction(rarity.strip())


# ---------------------------------------------------------------------------
# Drop line notes
# ---------------------------------------------------------------------------

F2P_NOTE = re.compile(r"free[\s-]*to[\s-]*play", re.I)
F2P_ONLY_DROP = re.compile(
    r"only dropped in(?:\s*\[\[)?\s*free[\s-]*to[\s-]*play", re.I
)
# "Fishing bait is replaced by dark fishing bait on members worlds."
F2P_REPLACED_DROP = re.compile(r"\bis replaced by .+ on members? worlds?\b", re.I)
F2P_NAME_NOTE = re.compile(r"\(f\)", re.I)
F2P_REF_NAME = re.compile(r"name\s*=\s*['\"]f2p['\"]", re.I)
TRANSFORM_ITEM_NOTE = re.compile(
    r"scroll\s*box|x\s*marks\s*the\s*spot|replaced\s*by", re.I
)
TRANSFORM_RATE_NOTE = re.compile(
    r"drop\s*rate|increases\s*to|decreases\s*to|\d+\s*/\s*\d+", re.I
)
LOOTING_BAG_WILDERNESS_NOTE = re.compile(
    r"looting\s*bags?\s*are\s*only\s*dropped.*wilderness", re.I
)
BRIMSTONE_KONAR_NOTE = re.compile(
    r"brimstone\s*keys?\s*are\s*only\s*dropped.*"
    r"(?:konar\s*quo\s*maten|slayer\s*task\s*given\s*by\s*konar)",
    re.I,
)
CLUE_SCROLL_BOX_NOTE = re.compile(r"scroll box", re.I)


@dataclass
class DropNotes:
    """Drop line footnotes, split by the kind of thing they say."""

    condition: List[str] = field(default_factory=list)
    transform_rate: List[str] = field(default_factory=list)
    transform_item: List[str] = field(default_factory=list)
    looting_bag_wilderness: bool = False
    brimstone_konar_task: bool = False
    quest_requirements: List[str] = field(default_factory=list)

    def as_list(self) -> List[str]:
        """Flatten to the note list used by the JSON export, preserving order."""
        notes = (
            list(self.condition) + list(self.transform_rate) + list(self.transform_item)
        )
        if self.looting_bag_wilderness:
            notes.append("Only dropped in the Wilderness (looting bag)")
        if self.brimstone_konar_task:
            notes.append("Konar task bonus")
        notes.extend(
            f"{QUEST_REQUIREMENT_LINE}{requirement}"
            for requirement in self.quest_requirements
        )
        return list(dict.fromkeys(note.strip() for note in notes if note.strip()))

    def has_clue_scroll_box(self) -> bool:
        """True when a footnote says the drop arrives as a clue scroll box."""
        return any(CLUE_SCROLL_BOX_NOTE.search(note) for note in self.transform_item)


def clean_wiki_notes(raw: str) -> str:
    """Strip templates, tags and link markup from a footnote, leaving plain text.

    :param raw: Raw footnote wikitext.
    :return: Plain text, or an empty string when nothing is left.
    """
    if not raw or not raw.strip():
        return ""
    text = raw.strip()
    text = re.sub(r"\{\{[^}]*\}\}", " ", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\[\[([^|\]]+)\|([^\]]+)\]\]", r"\2", text)
    text = re.sub(r"\[\[([^\]]+)\]\]", r"\1", text)
    text = re.sub(r"\[\[([^\]]+)$", r"\1", text)
    text = text.replace("[[", "").replace("]]", "")
    return re.sub(r"\s+", " ", text).strip()


def classify_note(note: str, drop_name: str = "") -> DropNotes:
    """Sort a single footnote into the note category it belongs to.

    :param note: Cleaned footnote text.
    :param drop_name: The drop the note is attached to.
    :return: A :class:`DropNotes` holding just this note.
    """
    cleaned = note.strip()
    if not cleaned or F2P_ONLY_DROP.search(cleaned):
        return DropNotes()

    if LOOTING_BAG_WILDERNESS_NOTE.search(cleaned):
        return DropNotes(looting_bag_wilderness=True)
    if "looting bag" in drop_name.lower() and re.search(r"wilderness", cleaned, re.I):
        return DropNotes(looting_bag_wilderness=True)
    if BRIMSTONE_KONAR_NOTE.search(cleaned):
        return DropNotes(brimstone_konar_task=True)

    quest_requirement = parse_quest_requirement(cleaned)
    if quest_requirement:
        # Keep extra requirements (NPC conversations, items, location, etc.)
        # instead of allowing a recognized quest name to erase the rest.
        return DropNotes(condition=[cleaned], quest_requirements=[quest_requirement])

    if TRANSFORM_ITEM_NOTE.search(cleaned):
        return DropNotes(transform_item=[cleaned])
    if TRANSFORM_RATE_NOTE.search(cleaned):
        return DropNotes(transform_rate=[cleaned])
    return DropNotes(condition=[cleaned])


def classify_notes(notes: List[str], drop_name: str) -> DropNotes:
    """Sort every footnote on a drop line into note categories."""
    merged = DropNotes()
    for note in notes:
        classified = classify_note(note, drop_name)
        for attribute in (
            "condition",
            "transform_rate",
            "transform_item",
            "quest_requirements",
        ):
            existing = getattr(merged, attribute)
            for value in getattr(classified, attribute):
                if value not in existing:
                    existing.append(value)
        merged.looting_bag_wilderness |= classified.looting_bag_wilderness
        merged.brimstone_konar_task |= classified.brimstone_konar_task
    return merged


NON_QUEST_NOTE = re.compile(r"\bdiary\b|quest variant|unowned during", re.I)
NOT_COMPLETED_NOTE = re.compile(
    r"(?:only\s+)?(?:dropped\s+)?(?:if\s+)?(?:[\w\s']+\s+)?"
    r"(?:isn't|is\s+not|aren't|are\s+not|haven't|has\s+not(?:\s+been)?)\s+completed",
    re.I,
)
NOT_COMPLETED_QUEST_NAME = re.compile(
    r"if\s+(.+?)\s+(?:isn't|is\s+not|aren't|are\s+not|haven't|has\s+not(?:\s+been)?)\s+completed",
    re.I,
)
AFTER_COMPLETION_NOTE = re.compile(
    r"(?:only\s+)?(?:dropped\s+)?(?:after\s+completion\s+of|after\s+completing|upon\s+completion\s+of)",
    re.I,
)
DURING_NOTE = re.compile(
    r"(?:only\s+)?(?:dropped\s+)?(?:when\s+fought\s+)?during(?:\s+the)?(?:\s+quest)?\s+",
    re.I,
)
ONLY_DURING_NOTE = re.compile(r"only\s+during\s+", re.I)
QUEST_LINK = re.compile(r"\[\[([^|\]#]+)")

# Quests whose slug does not fall out of the wiki name.
QUEST_KEY_OVERRIDES = {
    "monkey madness ii": "quest_monkeymadness2",
    "rag and bone man i": "quest_ragandboneman1",
    "rag and bone man ii": "quest_ragandboneman2",
    "dragon slayer i": "quest_dragonslayer1",
    "the fremennik trials": "quest_fremenniktrials",
    "underground pass": "quest_undergroundpass",
    "grim tales": "quest_grimtales",
    "legends' quest": "quest_legendsquest",
    "roving elves": "quest_rovingelves",
    "tree gnome village": "quest_treegnomevillage",
    "eagles' peak": "quest_eaglespeak",
    "priest in peril": "quest_priestinperil",
    "between a rock": "quest_betweenarock",
    "rum deal": "quest_rumdeal",
    "the great brain robbery": "quest_greatbrainrobbery",
    "one small favour": "quest_onesmallfavour",
    "desert treasure i": "quest_deserttreasure1",
    "lunar diplomacy": "quest_lunardiplomacy",
    "troll stronghold": "quest_trollstronghold",
    "observatory quest": "quest_observatoryquest",
    "x marks the spot": "quest_xmarksthespot",
}


# Reviewed quest-only drops with a page whose drop line lacks the footnote the other pages
# carry. The Wiki's Zombie bone page says it cannot be obtained as a drop after Rag and Bone
# Man II, but Zombie pirate (Harmony Island) lists it with no condition. In recording
# 231/03032 (quest complete) 36 kills there left no Zombie bone.
QUEST_ONLY_DROP_NOTES = {
    "Zombie bone": "Only dropped during Rag and Bone Man II.",
}


def parse_quest_requirement(note: str) -> Optional[str]:
    """Read a quest gate out of a footnote.

    The returned string keeps the shape the Kotlin dumper emitted so existing
    consumers of the dump can keep parsing it.

    :param note: Cleaned footnote text.
    :return: A ``WikiQuestDropRequirement(...)`` string, or None.
    """
    cleaned = note.strip()
    if not cleaned or NON_QUEST_NOTE.search(cleaned):
        return None

    if NOT_COMPLETED_NOTE.search(cleaned):
        mode = "RequiresNotCompleted"
    elif AFTER_COMPLETION_NOTE.search(cleaned):
        mode = "RequiresCompleted"
    elif DURING_NOTE.search(cleaned) or ONLY_DURING_NOTE.search(cleaned):
        mode = "RequiresDuring"
    else:
        return None

    quest_name = _extract_quest_name(cleaned, mode)
    if not quest_name:
        return None
    return (
        f"WikiQuestDropRequirement(questKey={_to_quest_key(quest_name)}, mode={mode})"
    )


@lru_cache(maxsize=1)
def _quest_titles() -> Tuple[str, ...]:
    """Names from the checked-in Wiki quest-transcript source, longest first."""
    source = Path(__file__).resolve().parents[2] / "data/dialogues/quest-pages.json"
    pages = json.loads(source.read_text(encoding="utf-8"))
    return tuple(
        sorted(
            (
                name[len("Transcript:") :]
                for name in pages
                if name.startswith("Transcript:")
            ),
            key=lambda name: (-len(name), name),
        )
    )


def _known_quest_title(candidate: str) -> Optional[str]:
    cleaned = _clean_quest_title(candidate).casefold()
    for title in _quest_titles():
        folded = title.casefold()
        prefixes = (folded, "the " + folded)
        if folded.startswith("the "):
            # DURING_NOTE consumes a grammatical article even when it belongs
            # to the actual quest title.
            prefixes += (folded[4:],)
        for prefix in prefixes:
            if not cleaned.startswith(prefix):
                continue
            suffix = cleaned[len(prefix) :]
            if not suffix or not suffix[0].isalnum():
                return title
    return None


def _extract_quest_name(note: str, mode: str) -> Optional[str]:
    for match in QUEST_LINK.finditer(note):
        title = _known_quest_title(match.group(1).strip())
        if title:
            return title

    raw = None
    if mode == "RequiresNotCompleted":
        match = NOT_COMPLETED_QUEST_NAME.search(note)
        raw = match.group(1).strip() if match else None
    elif mode == "RequiresCompleted":
        match = AFTER_COMPLETION_NOTE.search(note)
        raw = note[match.end() :].strip() if match else None
    else:
        match = DURING_NOTE.search(note) or ONLY_DURING_NOTE.search(note)
        raw = note[match.end() :].strip() if match else None
    if not raw:
        return None

    return _known_quest_title(raw)


def _clean_quest_title(title: str) -> str:
    return re.sub(r"\s*\(quest\)\s*", " ", title, flags=re.I).strip()


def _to_quest_key(wiki_name: str) -> str:
    cleaned = wiki_name.strip().rstrip(".").strip()
    normalized = re.sub(r"[^a-z0-9']+", " ", cleaned.lower()).strip()
    if normalized in QUEST_KEY_OVERRIDES:
        return QUEST_KEY_OVERRIDES[normalized]
    return "quest_" + re.sub(r"[^a-z0-9']+", "", cleaned.lower()).replace("'", "")


# ---------------------------------------------------------------------------
# Footnote extraction
# ---------------------------------------------------------------------------

GROUP_D_REF = re.compile(
    r"<ref[^>]*group\s*=\s*['\"]?d['\"]?[^>/]*>(.*?)</ref>", re.I | re.S
)
GROUP_D_TAG_REF = re.compile(r"\{\{#tag:ref\|([^|}]+)\|[^}]*group\s*=\s*d", re.I)
NAMED_REF = re.compile(r"<ref\s+([^>]*?)>(.*?)</ref>", re.I | re.S)
SELF_CLOSING_REF = re.compile(r"<ref\s+([^>]*?)/>", re.I)
REF_NAME = re.compile(r"name\s*=\s*['\"]([^'\"]+)['\"]", re.I)
GROUP_D_REF_TAG_STRIP = re.compile(r"<ref[^>]*group\s*=\s*['\"]?d['\"]?[^>]*/?>", re.I)


def _is_drop_reference(attrs: str) -> bool:
    """Named references share notes only within the exact drop-footnote group."""
    tags = mwparserfromhell.parse(f"<ref {attrs}/>").filter_tags()
    if not tags:
        return False
    groups = [
        str(attribute.value).strip().lower()
        for attribute in tags[0].attributes
        if str(attribute.name).strip().lower() == "group"
    ]
    return groups == ["d"]


def collect_named_footnotes(section_body: str) -> Dict[str, str]:
    """Resolve drop-row notes through the same named refs as source bundles."""
    return collect_named_drop_footnotes(section_body)


def parse_inline_note_fields(*fields: str) -> List[str]:
    """Read footnotes written inline in a drop line's note fields."""
    notes: List[str] = []
    for value in fields:
        if not value or not value.strip():
            continue
        parsed = mwparserfromhell.parse(value)
        refn_templates = [
            template
            for template in parsed.filter_templates()
            if str(template.name).strip().lower() == "refn"
        ]
        for template in refn_templates:
            text = _refn_note(template_params(template))
            if text:
                notes.append(text)
        for match in GROUP_D_REF.finditer(value):
            text = clean_wiki_notes(match.group(1))
            if text:
                notes.append(text)
        # Remove whole AST nodes so citations nested in Refn cannot leave braces.
        for template in reversed(refn_templates):
            parsed.replace(template, " ")
        stripped = GROUP_D_REF_TAG_STRIP.sub(" ", str(parsed))
        text = clean_wiki_notes(stripped)
        if text:
            notes.append(text)
    return list(dict.fromkeys(notes))


def _refn_note(params: Dict[str, str]) -> Optional[str]:
    group = params.get("group")
    if group is not None and group.lower() != "d":
        return None
    text = params.get("_0") or params.get("note") or params.get("1")
    if not text:
        return None
    return clean_wiki_notes(text) or None


def _resolve_named_ref_links(
    name_notes: str, rarity_notes: str, named_refs: Dict[str, str]
) -> List[str]:
    return [
        named_refs[name]
        for name in named_drop_refs(name_notes, rarity_notes)
        if name in named_refs
    ]


def _ref_group_and_name(attrs: str) -> Optional[Tuple[str, str]]:
    """The group and name of a ``<ref>`` that has both, or None."""
    cleaned = attrs.strip().rstrip("/").strip()
    tags = mwparserfromhell.parse(f"<ref {cleaned}/>").filter_tags()
    if not tags:
        return None
    attributes = {
        str(attribute.name).strip().lower(): str(attribute.value).strip()
        for attribute in tags[0].attributes
    }
    group = attributes.get("group", "").strip("'\"").lower()
    name = attributes.get("name", "").strip("'\"").strip()
    return (group, name) if group and name else None


def collect_other_group_row_notes(section_body: str) -> Dict[Tuple[str, str], str]:
    """Named notes outside group d that a drop row of the section defines.

    The row that defines one exports its text whatever the group, so the rows that
    reuse it need it too: the Wyrm page writes its on-task rate on the dragon
    shortsword in group a and reuses it on the next three rows. Group-d notes stay
    with :func:`collect_named_drop_footnotes`.
    """
    notes: Dict[Tuple[str, str], str] = {}
    for _, params in extract_templates(section_body, "DropsLine"):
        for field in ("namenotes", "raritynotes"):
            value = SELF_CLOSING_REF.sub("", params.get(field, ""))
            for match in NAMED_REF.finditer(value):
                key = _ref_group_and_name(match.group(1))
                text = clean_wiki_notes(match.group(2))
                if key and key[0] != "d" and text:
                    notes.setdefault(key, text)
    return notes


def _reused_other_group_notes(
    params: Dict[str, str], row_notes: Dict[Tuple[str, str], str]
) -> List[str]:
    """The notes of other groups a row reuses with a self-closing ``<ref/>``."""
    keys = [
        _ref_group_and_name(match.group(1))
        for field in ("namenotes", "raritynotes")
        for match in SELF_CLOSING_REF.finditer(params.get(field, ""))
    ]
    return [row_notes[key] for key in keys if key in row_notes]


# Footnotes that make two adjacent rows one slot: "X and Y are dropped together".
DROPPED_TOGETHER = re.compile(r"\bdrop(?:ped|s)?\s+together\b", re.I)
# "6 uncut emeralds are dropped alongside 4 uncut sapphires", "... along with ...".
DROPPED_ALONGSIDE = re.compile(r"\bare dropped along(?:side| with)\b", re.I)
# The same statement for one row with one or more others: "Players will receive
# X together with Y". "There is a chance players will receive ..." is not it.
RECEIVED_TOGETHER = re.compile(
    r"\s*players will receive\b.*\btogether with\b", re.I | re.S
)
# One row that never comes without another: the jungle horror's extra bones.
ALWAYS_DROPPED_WITH = re.compile(
    r"\s*always dropped with (?:the |an? )?(.+?)\.?\s*", re.I
)
REF_TAG = re.compile(r"<ref\s+([^>]*?)\s*/?>", re.I)


def _drop_ref_name(attrs: str) -> Optional[str]:
    """The name of a ``<ref>`` in the exact drop-footnote group, or None.

    Attributes are read by mwparserfromhell so quoted and unquoted forms agree.
    """
    cleaned = attrs.strip().rstrip("/").strip()
    tags = mwparserfromhell.parse(f"<ref {cleaned}/>").filter_tags()
    if not tags:
        return None
    attributes = {
        str(attribute.name).strip().lower(): str(attribute.value).strip()
        for attribute in tags[0].attributes
    }
    if attributes.get("group", "").strip("'\"").lower() != "d":
        return None
    name = attributes.get("name", "").strip().strip("'\"")
    return name or None


def collect_named_drop_footnotes(section_body: str) -> Dict[str, str]:
    """Collect group-d named footnotes for drop rows, source pairs and eligibility checks.

    Both definition syntaxes count: ``<ref group="d" name="x">body</ref>`` and
    ``{{Refn|body|group=d|name=x}}``. :func:`collect_named_footnotes` is the row-note
    entry point and returns exactly this mapping.

    :param section_body: Wikitext of one drop subsection.
    :return: Dictionary of ref name to cleaned footnote text.
    """
    refs: Dict[str, str] = {}
    for match in NAMED_REF.finditer(SELF_CLOSING_REF.sub("", section_body)):
        name = _drop_ref_name(match.group(1))
        if not name:
            continue
        text = clean_wiki_notes(match.group(2))
        if text:
            refs.setdefault(name, text)
    for template in mwparserfromhell.parse(section_body).filter_templates():
        if str(template.name).strip().lower() != "refn":
            continue
        params = template_params(template)
        if params.get("group", "").strip().lower() != "d":
            continue
        name = params.get("name", "").strip()
        text = clean_wiki_notes(
            params.get("_0") or params.get("note") or params.get("1") or ""
        )
        if name and text:
            refs.setdefault(name, text)
    return refs


def named_drop_refs(*fields: str) -> List[str]:
    """Names of every group-d footnote a row's note fields define or reference.

    Covers ``<ref …>`` and ``<ref …/>`` tags, ``{{Refn|…|group=d|name=x}}`` and
    ``{{NamedRef|x|group=d}}`` in either parameter order.
    """
    names: List[str] = []
    for value in fields:
        if not value or not value.strip():
            continue
        for match in REF_TAG.finditer(value):
            name = _drop_ref_name(match.group(1))
            if name:
                names.append(name)
        for template in mwparserfromhell.parse(value).filter_templates():
            template_name = str(template.name).strip().lower()
            if template_name not in ("refn", "namedref"):
                continue
            params = template_params(template)
            if params.get("group", "").strip().lower() != "d":
                continue
            if template_name == "refn":
                name = params.get("name", "").strip()
            else:
                name = params.get("_0", "").strip()
            if name:
                names.append(name)
    return names


# How many rows the sentence above a table joins; two when it gives no number.
TOGETHER_COUNT = re.compile(r"\ball (three|four|five)\b[^.]*\bdrop", re.I)


def _section_bundle_refs(heading: str, section_body: str) -> List[str]:
    """For each drop line, a bundle name when the prose above its table joins the rows.

    Maggot King's ``===Supplies===`` says "These supplies are dropped together." above
    a two-row table instead of footnoting the rows, and the zombies of the Sepulchre of
    Death have a table under "All three items drop together." and one under "Both items
    drop together.". The sentence is read only in the prose ahead of its own table, and
    only when that table has as many rows as it speaks of.
    """
    refs: List[str] = []
    for index, block in enumerate(section_body.split("{{DropsTableBottom")):
        rows = len(extract_templates(block, "DropsLine"))
        prose = block.split("{{DropsTableHead")[0]
        prose = re.sub(r"\{\{.*?\}\}|<ref\b.*?(?:</ref>|/>)", " ", prose, flags=re.S)
        match = DROPPED_TOGETHER.search(prose)
        negated = match and re.search(
            r"\bnot\b", prose[max(0, match.start() - 24) : match.start()], re.I
        )
        count = TOGETHER_COUNT.search(prose)
        joined = _NUMBER_WORDS[count.group(1).lower()] if count else 2
        states = match and not negated and rows == joined
        ref = f"section:{heading}" + (f":{index}" if index else "")
        refs += [ref if states else ""] * rows
    return refs


def bundle_ref_for(params: Dict[str, str], bundle_refs: Dict[str, str]) -> str:
    """The dropped-together footnote a drop line carries, or "" for none."""
    for name in named_drop_refs(
        params.get("namenotes", ""), params.get("raritynotes", "")
    ):
        if name in bundle_refs:
            return name
    return ""


def _states_bundle(text: str) -> bool:
    return bool(
        DROPPED_TOGETHER.search(text)
        or DROPPED_ALONGSIDE.search(text)
        or RECEIVED_TOGETHER.match(text)
    )


def _gather_received_together(
    section_drops: List[ParsedDrop], bundle_refs: Dict[str, str]
) -> None:
    """Put the rows of one "Players will receive X together with Y" side by side.

    The Alchemical Hydra lists a dragon battleaxe between the rune platebody and
    the platelegs and plateskirt it comes with; read as they stand, the legs
    alone would look like the pair.
    """
    for name, text in bundle_refs.items():
        rows = [drop for drop in section_drops if drop.bundle_ref == name]
        if len(rows) < 2 or not RECEIVED_TOGETHER.match(text):
            continue
        at = next(i for i, drop in enumerate(section_drops) if drop is rows[0])
        rest = [drop for drop in section_drops if drop.bundle_ref != name]
        section_drops[:] = [*rest[:at], *rows, *rest[at:]]


# "There is a 5/256 chance to receive 3x bones together with 6x big bones, and a separate
# 10/256 chance to receive 6x big bones by themselves."
TOGETHER_OR_ALONE = re.compile(
    r"There is an? (\d+/\d+) chance to receive (\d+)x (.+?) together with (\d+)x (.+?), "
    r"and a separate (\d+/\d+) chance to receive \4x \5 by themselves\.?",
    re.I,
)


def _split_together_or_alone(section_drops: List[ParsedDrop]) -> None:
    """Split a row that drops alone or with another one into a row for each.

    The page adds both chances up in one row (6 big bones, 15/256), so beside its
    partner's own row (3 bones, 5/256) the shared slots would count twice.
    """
    for note in dict.fromkeys(note for drop in section_drops for note in drop.notes):
        match = TOGETHER_OR_ALONE.fullmatch(note)
        if not match:
            continue
        joint, count, name, other_count, other_name, alone = match.groups()
        rows = [
            [
                drop
                for drop in section_drops
                if note in drop.notes
                and (drop.name.lower(), drop.quantity) == (wanted.lower(), quantity)
            ]
            for wanted, quantity in ((name, count), (other_name, other_count))
        ]
        if [len(found) for found in rows] != [1, 1]:
            continue
        (first,), (second,) = rows
        if (Fraction(first.rarity), Fraction(second.rarity)) != (
            Fraction(joint),
            Fraction(joint) + Fraction(alone),
        ):
            continue
        partner = replace(second, rarity=joint)
        second.rarity = alone
        first.bundle_ref = partner.bundle_ref = f"together:{name.lower()}"
        at = next(i for i, drop in enumerate(section_drops) if drop is first)
        section_drops.insert(at + 1, partner)


def _link_always_dropped_with(section_drops: List[ParsedDrop]) -> None:
    """Join a row noted "Always dropped with X" to the rows of X right after it.

    The note stands on the one row only, so the X rows get its bundle name here.
    It leaves the first row's own conditions, which must match the others'.
    """
    for index, drop in enumerate(section_drops):
        if drop.bundle_ref:
            continue
        for note in drop.bundle_eligibility:
            match = ALWAYS_DROPPED_WITH.fullmatch(note)
            if not match:
                continue
            partners = []
            for other in section_drops[index + 1 :]:
                if other.bundle_ref or other.name.lower() != match.group(1).lower():
                    break
                partners.append(other)
            if partners:
                ref = f"with:{match.group(1).lower()}:{index}"
                for row in (drop, *partners):
                    row.bundle_ref = ref
                drop.bundle_eligibility = [
                    other for other in drop.bundle_eligibility if other != note
                ]
            break


def _should_skip_f2p_drop(params: Dict[str, str], attached_notes: List[str]) -> bool:
    """F2P-only drops do not exist on members worlds, so they are dropped."""
    if (
        params.get("f2p", "").lower() == "yes"
        or params.get("leaguef2p", "").lower() == "yes"
    ):
        return True
    name_notes = params.get("namenotes", "")
    rarity_notes = params.get("raritynotes", "")
    if F2P_NAME_NOTE.search(name_notes):
        return True
    if F2P_REF_NAME.search(f"{name_notes} {rarity_notes}"):
        return True
    return any(
        F2P_ONLY_DROP.search(note) or F2P_REPLACED_DROP.search(note)
        for note in attached_notes
    )


# ---------------------------------------------------------------------------
# Clue scroll drop lines
# ---------------------------------------------------------------------------

SCROLL_BOX_NOTE = (
    "Clue scrolls will drop as scroll boxes after the completion of X Marks the Spot."
)


def _clue_notes(
    drop_name: str,
    clue_type: str,
    rarity: str,
    note_override: Optional[str],
    rarity_notes: Optional[str],
) -> DropNotes:
    """Rebuild the footnotes Module:DropsLineClue injects at render time."""
    notes = []
    if note_override and note_override.strip():
        notes.append(clean_wiki_notes(note_override))
    else:
        if clue_type.lower() != "beginner":
            combat_achievement_note = _combat_achievement_rate_note(clue_type, rarity)
            if combat_achievement_note:
                notes.append(combat_achievement_note)
        notes.append(SCROLL_BOX_NOTE)
    if rarity_notes and rarity_notes.strip():
        notes.append(clean_wiki_notes(rarity_notes))
    return classify_notes(notes, drop_name)


def _combat_achievement_rate_note(clue_type: str, rarity: str) -> Optional[str]:
    match = re.search(r"([\d.]+)/([\d.]+)", rarity.strip())
    if not match:
        return None
    try:
        numerator = float(match.group(1))
        denominator = float(match.group(2))
    except ValueError:
        return None
    if numerator <= 0 or denominator <= 0:
        return None

    if numerator > 1:
        reduced = denominator / numerator
        adjusted = f"1/{int(math.floor(reduced - (reduced * 0.05)))}"
    else:
        adjusted = (
            f"{int(numerator)}/{int(math.floor(denominator - (denominator * 0.05)))}"
        )

    return (
        f"The {clue_type} clue scroll drop rate increases to {adjusted} after unlocking "
        f"the {clue_type} Combat Achievements rewards tier."
    )


# ---------------------------------------------------------------------------
# NPC IDs
# ---------------------------------------------------------------------------

NPC_INFOBOX_START = re.compile(r"\{\{Infobox\s+(?:Monster|NPC)\b", re.I)
VERSIONED_ID_FIELD = re.compile(r"\|\s*id(\d+)\s*=\s*([\d,\s]+)", re.I | re.M)
# The whole field up to a comment: a list can open with a non-numeric token (Alomone's
# "hist1204,12092,..."), which _parse_id_list drops; "<!--" ends it (JalTok-Jad's "10623<!--").
BARE_ID_FIELD = re.compile(r"\|\s*id\s*=\s*([^\n|}<]+)", re.I | re.M)
ANY_ID_FIELD = re.compile(r"^\s*\|id(\d*)\s*=\s*(.+?)\s*$", re.I | re.M)
# ``[ \t]`` not ``\s``: an empty ``|dropversion1 =`` must not read the next line as its value.
DROP_VERSION_FIELD = re.compile(
    r"^[ \t]*\|dropversion(\d+)[ \t]*=[ \t]*(.+)$", re.I | re.M
)


def _npc_infobox_source(wikitext: str) -> str:
    """Join every Infobox Monster/NPC template on a page into one block."""
    blocks = []
    for match in NPC_INFOBOX_START.finditer(wikitext):
        block = _read_balanced(wikitext, match.start() + 2)
        if block is not None:
            blocks.append("{{" + block + "}}")
    return "\n".join(blocks)


def parse_npc_ids(wikitext: str) -> List[int]:
    """Read every npc id declared in a page's monster infobox.

    Multi Infobox pages mix styles: one infobox may number its ids (``id1``,
    ``id2``) while another on the same page uses a bare ``id``, so both forms
    are collected.
    """
    infobox = _npc_infobox_source(wikitext)
    if not infobox.strip():
        return []
    ids = [
        npc_id
        for match in VERSIONED_ID_FIELD.finditer(infobox)
        for npc_id in _parse_id_list(match.group(2))
    ]
    for match in BARE_ID_FIELD.finditer(infobox):
        ids.extend(_parse_id_list(match.group(1)))
    return sorted(set(ids))


def has_non_numeric_npc_id(wikitext: str) -> bool:
    """True when the infobox lists id fields but none are numeric.

    Pages for removed or unreleased npcs write ``|id1 = removed``, and have no
    npc to attach a drop table to.

    :param wikitext: Raw wikitext of the page.
    :return: True when the page should be skipped.
    """
    infobox = _npc_infobox_source(wikitext)
    if not infobox.strip():
        return False
    tokens = [
        token.strip()
        for match in ANY_ID_FIELD.finditer(infobox)
        for token in match.group(2).split(",")
        if token.strip()
    ]
    if not tokens:
        return False
    return not any(re.fullmatch(r"-?\d+", token) for token in tokens)


def _parse_id_list(raw: str) -> List[int]:
    return [int(part.strip()) for part in raw.split(",") if part.strip().isdigit()]


def parse_npc_ids_by_drop_table(
    wikitext: str, include_versions: bool = False
) -> Dict[str, List[int]]:
    """Map infobox drop versions to IDs, keeping each infobox's indices local.

    Qualified headings may use the display version or combat level instead of
    dropversion (e.g. Giant rat's "Level 3" is dropversion "Regular").
    """
    grouped: Dict[str, List[int]] = {}
    for template in mwparserfromhell.parse(
        _npc_infobox_source(wikitext)
    ).filter_templates():
        if str(template.name).strip().lower() not in ("infobox monster", "infobox npc"):
            continue
        params = template_params(template)
        for key, value in params.items():
            if not re.fullmatch(r"id\d*", key):
                continue
            index = key[2:]
            # Numbered combined versions also describe row-level variants; keep
            # their existing grouping. A bare field names alternative whole tables.
            indexed_version = params.get("dropversion" + index) if index else None
            names = (
                [indexed_version]
                if indexed_version is not None
                else [name.strip() for name in params.get("dropversion", "").split(",")]
            )
            if include_versions:
                names.append(params.get("version" + index, params.get("version", "")))
                combat = params.get("combat" + index, params.get("combat", ""))
                if combat.isdigit():
                    names.append("Level " + combat)
            for name in names:
                if name:
                    grouped.setdefault(name, []).extend(_parse_id_list(value))
    return {name: sorted(set(ids)) for name, ids in grouped.items()}


def parse_drop_version_names(wikitext: str) -> List[str]:
    """List the drop version names declared in a page's infoboxes.

    Numbered ``dropversionN`` fields always count. A Multi Infobox page may
    instead give each of its monster infoboxes one unnumbered ``dropversion``
    (Outlaw (Mudfoot's Big Adventure): Ranger, Mage, Warrior); those count
    only when the page declares at least two distinct versions, so a single
    infobox's lone ``dropversion`` keeps the page's drops unsplit.
    """
    names = [
        match.group(2).strip()
        for match in DROP_VERSION_FIELD.finditer(wikitext)
        if match.group(2).strip()
    ]
    unnumbered = []
    for template in mwparserfromhell.parse(
        _npc_infobox_source(wikitext)
    ).filter_templates():
        if str(template.name).strip().lower() not in ("infobox monster", "infobox npc"):
            continue
        name = template_params(template).get("dropversion", "").strip()
        if name and name not in names and name not in unnumbered:
            unnumbered.append(name)
    if len({name.lower() for name in names + unnumbered}) >= 2:
        names.extend(unnumbered)
    return names


# ---------------------------------------------------------------------------
# Section splitting
# ---------------------------------------------------------------------------

DROP_TABLE_HEADING = re.compile(r"^==\s*(Drop table \d+|Drops)\s*==[ \t]*$", re.M)
# Fallback for pages that qualify the heading ("Drops (MVP/Solo)", "Members'
# worlds drops"). Only used when the strict heading matches nothing, so pages
# that already parse are untouched.
LOOSE_DROP_TABLE_HEADING = re.compile(
    r"^==\s*([^=\n]*\bdrops\b[^=\n]*?)\s*==[ \t]*$", re.I | re.M
)
LEVEL_2_HEADING = re.compile(r"^==[^=].*==", re.M)
DROP_VARIANT_HEADING = re.compile(r"^={3}(?!=)\s*(.+?)\s*={3}(?!=)[ \t]*$", re.M)
DROP_SUBSECTION_HEADING = re.compile(r"^={3,4}(?!=)\s*(.+?)\s*={3,4}(?!=)[ \t]*$", re.M)


def _parse_drop_table_sections(wikitext: str) -> Tuple[List[Tuple[str, str]], bool]:
    """Split a page into its drop table sections.

    :param wikitext: Raw wikitext of the page.
    :return: A (sections, matched the plain heading) tuple, where each section
        is a (heading, body) pair.
    """
    matches = list(DROP_TABLE_HEADING.finditer(wikitext))
    strict = bool(matches)
    if not matches:
        matches = list(LOOSE_DROP_TABLE_HEADING.finditer(wikitext))
    if not matches:
        return [], strict

    sections = []
    for index, match in enumerate(matches):
        start = match.end()
        if index + 1 < len(matches):
            end = matches[index + 1].start()
        else:
            next_heading = LEVEL_2_HEADING.search(wikitext, start)
            end = next_heading.start() if next_heading else len(wikitext)
        sections.append((match.group(1).strip(), wikitext[start:end]))
    return sections, strict


# A subsection of rows only a game mode other than the normal worlds drops.
GAME_MODE_HEADING = re.compile(r"\b(?:deadman|league)", re.I)


def _drop_head_versions(body: str) -> Set[str]:
    """The ``dropversion`` values the table headers in a body name."""
    return {
        params["dropversion"].strip()
        for _, params in extract_templates(body, "DropsTableHead")
        if params.get("dropversion", "").strip()
    }


def _without_game_mode_subsections(body: str) -> str:
    """Leave out subsections such as ``===Deadman mode===``."""
    headings = list(DROP_SUBSECTION_HEADING.finditer(body))
    ends = [match.start() for match in headings[1:]] + [len(body)]
    for match, end in reversed(list(zip(headings, ends))):
        if GAME_MODE_HEADING.search(match.group(1)):
            body = body[: match.start()] + body[end:]
    return body


def _version_drop_sections(
    wikitext: str, strict_sections: List[Tuple[str, str]]
) -> List[Tuple[str, str, str]]:
    """Drop sections beside ``==Drops==`` that are another drop version's table.

    The black dragon keeps its ordinary table under ``==Drops==`` and the
    Wilderness Slayer Cave's under ``==Wilderness Slayer Cave drops==``. Only a
    section whose table headers all name one infobox drop version counts, and
    only when ``==Drops==`` names that version nowhere: a quest-only or
    location note under its own heading declares neither.

    A page without any drop version (Magic axe) is read by its headings: one
    ``==<name> drops==`` whose name matches one infobox version is its table.

    :param wikitext: Raw wikitext of the whole page.
    :param strict_sections: The page's plain ``==Drops==`` sections.
    :return: (heading, drop version, body) for each such section.
    """
    ids_by_version = parse_npc_ids_by_drop_table(wikitext)
    taken = set().union(*(_drop_head_versions(body) for _, body in strict_sections))
    found = []
    for match in re.finditer(
        r"^==(?!=)[ \t]*(.+?)[ \t]*==(?!=)[ \t]*$", wikitext, re.M
    ):
        if DROP_TABLE_HEADING.match(match.group(0)):
            continue
        next_heading = LEVEL_2_HEADING.search(wikitext, match.end())
        end = next_heading.start() if next_heading else len(wikitext)
        body = _without_game_mode_subsections(wikitext[match.end() : end])
        versions = _drop_head_versions(body)
        if len(versions) != 1:
            continue
        (version,) = versions
        if version in ids_by_version and version not in taken:
            found.append((match.group(1).strip(), version, body))
    if found or not strict_sections or parse_drop_version_names(wikitext):
        return found
    return _infobox_version_drop_sections(wikitext)


INFOBOX_VERSION_DROPS_HEADING = re.compile(
    r"^==(?!=)[ \t]*([^=(\n]+?)[ \t]+drops[ \t]*==(?!=)[ \t]*$", re.I | re.M
)


def _infobox_version_drop_sections(wikitext: str) -> List[Tuple[str, str, str]]:
    """``==<name> drops==`` sections whose name matches exactly one infobox version."""
    ids_by_version = parse_npc_ids_by_drop_table(wikitext, include_versions=True)
    page_ids = set(parse_npc_ids(wikitext))
    found = []
    for match in INFOBOX_VERSION_DROPS_HEADING.finditer(wikitext):
        versions = [
            version
            for version, ids in ids_by_version.items()
            # A name every ID shares ("Level 42") leaves nobody for ==Drops==.
            if set(ids) < page_ids
            and _heading_matches_drop_version(match.group(1), version)
        ]
        if len(versions) != 1 or not ids_by_version[versions[0]]:
            continue
        next_heading = LEVEL_2_HEADING.search(wikitext, match.end())
        end = next_heading.start() if next_heading else len(wikitext)
        body = _without_game_mode_subsections(wikitext[match.end() : end])
        found.append((match.group(1).strip() + " drops", versions[0], body))
    return found


DROP_ROW_TEMPLATE = re.compile(r"\{\{\s*DropsLine", re.I)


def _split_drop_subsections(drops_section: str) -> List[Tuple[str, str]]:
    matches = list(DROP_SUBSECTION_HEADING.finditer(drops_section))
    if not matches:
        return [("", drops_section)]

    subsections = []
    # Rows placed directly under the level-2 heading, before its first
    # subheading, belong to the section too: ``==Drops (take-eggs)==`` lists its
    # table there and keeps only ``===Tertiary===`` below. Prose, an
    # average-value line or a note ahead of the first subheading carries no
    # rows and still contributes nothing.
    lead = drops_section[: matches[0].start()]
    if DROP_ROW_TEMPLATE.search(lead):
        subsections.append(("", lead))
    for index, match in enumerate(matches):
        start = match.end()
        end = (
            matches[index + 1].start()
            if index + 1 < len(matches)
            else len(drops_section)
        )
        subsections.append((match.group(1).strip(), drops_section[start:end]))
    return subsections


def _classify_section(heading: str) -> str:
    normalized = heading.lower()
    if "100%" in normalized or "always" in normalized:
        return SECTION_GUARANTEED
    if "tertiary" in normalized:
        return SECTION_TERTIARY
    return SECTION_MAIN


def is_standard_drop_subsection(heading: str) -> bool:
    """True when a level-3 heading names a drop category, not a drop variant."""
    normalized = heading.lower()
    if "100%" in normalized or "always" in normalized:
        return True
    if "weapon" in normalized and "armour" in normalized:
        return True
    if "rune" in normalized and "ammunition" in normalized:
        return True
    if (
        normalized == "herbs"
        or normalized.endswith(" herb")
        or normalized.endswith(" herbs")
    ):
        return True
    if "herb drop" in normalized:
        return True
    if normalized in ("materials", "coins", "other"):
        return True
    if "tertiary" in normalized:
        return True
    if "rare drop table" in normalized or "gem drop table" in normalized:
        return True
    if normalized == "seeds" or "seed drop" in normalized:
        return True
    return False


def _heading_matches_drop_version(heading: str, version: str) -> bool:
    # The Wiki uses both spellings for the same guild floor.
    heading = re.sub(r"\btop floor\b", "rooftop", heading.lower())
    version = re.sub(r"\btop floor\b", "rooftop", version.lower())
    return bool(
        re.search(r"(?<!\w)" + re.escape(version) + r"(?!\w)", heading)
        or re.search(r"(?<!\w)" + re.escape(heading) + r"(?!\w)", version)
    )


def _matches_drop_version_variant(heading: str, drop_versions: List[str]) -> bool:
    if is_standard_drop_subsection(heading) or not drop_versions:
        return False
    if any(
        _heading_matches_drop_version(heading, version) for version in drop_versions
    ):
        return True

    tokens = [
        token.strip()
        for part in re.split(r"\s+and\s+", heading, flags=re.I)
        for token in part.split(",")
        if token.strip()
    ]
    return len(tokens) >= 2 and all(
        any(_heading_matches_drop_version(token, version) for version in drop_versions)
        for token in tokens
    )


def parse_drop_variants(drops_section: str, wikitext: str) -> List[Tuple[str, str]]:
    """Split a ``==Drops==`` section on infobox drop-version headings.

    Item category headings ("Weapons and armour") are not variants, so a page
    only splits when at least two headings name a declared ``dropversion``.

    :param drops_section: Wikitext of the drops section.
    :param wikitext: Raw wikitext of the whole page.
    :return: List of (variant name, section body) tuples.
    """
    drop_versions = parse_drop_version_names(wikitext)
    if not drop_versions:
        return [("", drops_section)]

    matches = [
        match
        for match in DROP_VARIANT_HEADING.finditer(drops_section)
        if _matches_drop_version_variant(match.group(1).strip(), drop_versions)
    ]
    if len(matches) < 2:
        return [("", drops_section)]

    variants = []
    for index, match in enumerate(matches):
        start = match.end()
        end = (
            matches[index + 1].start()
            if index + 1 < len(matches)
            else len(drops_section)
        )
        variants.append((match.group(1).strip(), drops_section[start:end]))
    return variants


def npc_ids_for_drop_variant(
    wikitext: str, variant_name: str, fallback_npc_ids: List[int]
) -> List[int]:
    """Resolve the npc ids behind a drop variant heading.

    :param wikitext: Raw wikitext of the page.
    :param variant_name: The variant heading, e.g. ``Wilderness Slayer Cave``.
    :param fallback_npc_ids: Ids to use when the heading matches no drop version.
    :return: Sorted npc ids.
    """
    versions_to_ids = parse_npc_ids_by_drop_table(wikitext, include_versions=True)
    if not versions_to_ids:
        return fallback_npc_ids

    # Match numeric lists/ranges as levels, not as substrings of other levels.
    levels = re.search(r"\blevels?\s+([\d,\s–-]+(?:and\s+\d+)?)", variant_name, re.I)
    if levels:
        selected = set()
        for first, last in re.findall(r"(\d+)(?:\s*[-–]\s*(\d+))?", levels.group(1)):
            selected.update(range(int(first), int(last or first) + 1))
        matched = [
            npc_id
            for level in selected
            for npc_id in versions_to_ids.get(f"Level {level}", [])
        ]
        if matched:
            return sorted(set(matched))

    heading = re.sub(r"\bdrops\b|[()]", " ", variant_name, flags=re.I)
    heading = re.sub(r"\bwithout\b", "no", heading, flags=re.I)
    heading = " ".join(heading.lower().split())
    tokens = [
        token.strip() for token in re.split(r"\s+and\s+|,", heading) if token.strip()
    ]

    # A declared dropversion is more precise than a generic display version
    # (e.g. Hobgoblin's "Armed" versus the display name "Hobgoblin").
    for versions in (parse_npc_ids_by_drop_table(wikitext), versions_to_ids):
        exact = [
            npc_id
            for name, ids in versions.items()
            if name.lower() == heading
            for npc_id in ids
        ]
        if exact:
            return sorted(set(exact))
        matched = [
            npc_id
            for name, ids in versions.items()
            if any(_heading_matches_drop_version(token, name) for token in tokens)
            for npc_id in ids
        ]
        if matched:
            return sorted(set(matched))
    return fallback_npc_ids


# ---------------------------------------------------------------------------
# Drop lines
# ---------------------------------------------------------------------------


def parse_wiki_quantity(raw_quantity: str) -> Tuple[str, bool]:
    """Strip invisible wiki comments and a ``(noted)`` quantity suffix.

    :param raw_quantity: The raw quantity field, e.g. ``5 (noted)``.
    :return: A (quantity, is noted) tuple.
    """
    raw_quantity = re.sub(r"<!--.*?-->", "", raw_quantity, flags=re.S)
    is_noted = "(noted)" in raw_quantity.lower()
    quantity = re.sub(r"\s*\(noted\)", "", raw_quantity, flags=re.I).strip()
    return quantity or "1", is_noted


# One quantity alternative: a number or an ``a-b`` range.
QUANTITY_ALTERNATIVE = re.compile(r"(\d+)(?:\s*[-–]\s*(\d+))?")
QUANTITY_ALTERNATIVE_SEPARATOR = re.compile(r"[,;]")


def parse_quantity_alternatives(quantity: str) -> Optional[List[Tuple[int, int]]]:
    """Split a quantity that lists alternatives into (min, max) pairs.

    Template:DropsLine/doc defines commas (and semicolons, as the wiki also
    writes them) as separators between distinct quantities and forbids
    thousands separators, so ``"120,180"`` is two alternatives and
    ``"3-7,5-10"`` two ranges. A token with a leading zero (``"1,000"``) is
    not a quantity the template allows, so the whole field stays unparsed.

    :param quantity: The cleaned quantity field (comments and ``(noted)`` removed).
    :return: The alternatives in source order, or None when the field does not
             list two or more plain numbers/ranges.
    """
    tokens = [token.strip() for token in QUANTITY_ALTERNATIVE_SEPARATOR.split(quantity)]
    if len(tokens) < 2:
        return None
    alternatives: List[Tuple[int, int]] = []
    for token in tokens:
        match = QUANTITY_ALTERNATIVE.fullmatch(token)
        if not match or re.search(r"(?<!\d)0\d", token):
            return None
        low = int(match.group(1))
        high = int(match.group(2)) if match.group(2) is not None else low
        alternatives.append((low, high))
    return alternatives


# Source rules that select the second of exactly two quantity alternatives.
# Each regex is the wiki's own wording; nothing is inferred from arithmetic alone.
PERFECT_KILL_STATEMENT = re.compile(
    r"defeating the boss perfectly will earn 50% more loot from the standard drop table",
    re.I,
)
BOUNTY_TASK_QUANTITY_NOTE = re.compile(r"\bwhile on an?\s+(.+?)\s+bounty task\b", re.I)
PREFERRED_METHOD_CHASM_NOTE = re.compile(
    r"killed with preferred method in the Chasm of Fire", re.I
)


def _two_alternatives(quantity: str) -> Optional[List[Tuple[int, int]]]:
    alternatives = parse_quantity_alternatives(quantity)
    return alternatives if alternatives and len(alternatives) == 2 else None


def quantity_condition_from_notes(
    quantity: str, quantity_notes: List[str], attached_notes: List[str]
) -> Optional[Dict[str, str]]:
    """Type the row-level note that selects the second quantity alternative.

    Bounty wording counts only in the row's quantity notes: the same phrase in
    a rarity footnote describes the drop chance, not the amount.
    """
    if not _two_alternatives(quantity):
        return None
    for note in quantity_notes:
        match = BOUNTY_TASK_QUANTITY_NOTE.search(note)
        if match:
            return {"type": "bounty_task", "monster": match.group(1).strip().lower()}
    for note in attached_notes:
        if PREFERRED_METHOD_CHASM_NOTE.search(note):
            return {"type": "preferred_method", "location": "Chasm of Fire"}
    return None


def apply_perfect_kill_condition(drop: ParsedDrop) -> ParsedDrop:
    """On a page stating the 50% perfect-kill bonus, the larger of two main-table
    quantities is the perfect-kill amount."""
    if drop.section != SECTION_MAIN or drop.quantity_condition is not None:
        return drop
    alternatives = _two_alternatives(drop.quantity)
    if not alternatives:
        return drop
    (low, high), (bonus_low, bonus_high) = alternatives
    if bonus_low >= low and bonus_high >= high:
        drop.quantity_condition = {"type": "perfect_kill"}
    return drop


SUPERIOR_ROLLS_STATEMENT = re.compile(
    r"superior slayer monsters will always roll (\w+) additional items", re.I
)
_NUMBER_WORDS = {"two": 2, "three": 3, "four": 4, "five": 5}


def superior_rolls_stated(wikitext: str) -> Optional[int]:
    """The table-wide roll count a superior Slayer monster's page states in words or digits, if any."""
    match = SUPERIOR_ROLLS_STATEMENT.search(wikitext)
    if not match:
        return None
    word = match.group(1).lower()
    count = _NUMBER_WORDS.get(word) or (int(word) if word.isdigit() else None)
    return count if count and count > 1 else None


# The Bloodthirsty relic's monsters roll their own "Bloodthirsty" section once and
# their normal counterpart's table, the rest of the page, nine times ("9 rolls on the
# aberrant spectre drop table and a roll on the bloodthirsty unique drop table").
BLOODTHIRSTY_SECTION = "bloodthirsty"
# The top-floor cyclopes list seven defenders at 2/100 each that "must be obtained in
# order": a kill can only give the player's next one, so they never take 14 slots.
GROUP_SECTIONS = {BLOODTHIRSTY_SECTION, "defenders"}


def _split_bloodthirsty_locations(body: str) -> List[Tuple[str, str]]:
    """One part for each location of a page that lists its whole loot per location.

    The bloodthirsty nechryarch has a Bloodthirsty section and a counterpart table
    under each of two headings; read together a kill would roll both.
    """
    if len(re.findall(r"^=+\s*Bloodthirsty\s*=+\s*$", body, re.M | re.I)) < 2:
        return [("", body)]
    headings = list(DROP_VARIANT_HEADING.finditer(body))
    ends = [match.start() for match in headings[1:]] + [len(body)]
    return [
        (match.group(1).strip(), body[match.end() : end])
        for match, end in zip(headings, ends)
    ]


def _roll_count(params: Dict[str, str]) -> int:
    value = params.get("rolls", "1").strip()
    return int(value) if re.fullmatch(r"[1-9]\d*", value) else 1


# This export targets members worlds. Use the explicit alternate rate only
# when the source identifies it as the members-world rate. Whole-sentence forms
# the wiki uses: "Drop rate is decreased to 8/128 in members worlds.", "The drop
# rate decreases to 24/128 on a members world.", "Adamant arrows drop rate
# decreases to 2/128 in members worlds." and "The drop rate decreases to 10/128
# while in a members world." Anything else keeps the free-to-play rate.
MEMBERS_RATE_NOTE = re.compile(
    r"(?:[A-Za-z ]*[Dd]rop rate(?: of [A-Za-z ]+?)?) (?:is )?(?:de|in)creas(?:es|ed) to "
    r"(\d+/\d+) (?:in|on|while in) (?:an? )?members? worlds?[.]",
    re.I,
)
COIN_REPLACEMENT_NOTE = re.compile(
    r"Only dropped by .+? on ([A-Z][A-Za-z ]*), in place of the regular coin drops[.]"
)


# "1/5,012.5" (the curved bone of the Sepulchre's zombies) is not 1/5.
THOUSANDS_COMMA = re.compile(r"(?<=\d),(?=\d{3}(?!\d))")


def _parse_drop_line(
    params: Dict[str, str],
    section: str,
    subsection: str,
    named_refs: Dict[str, str],
    other_group_notes: Optional[Dict[Tuple[str, str], str]] = None,
) -> Optional[ParsedDrop]:
    name = params.get("name", "").strip()
    if not name:
        return None

    name_notes = params.get("namenotes", "")
    rarity_notes = params.get("raritynotes", "")
    quantity_notes = params.get("quantitynotes", "")
    quantity_note_values = parse_inline_note_fields(
        quantity_notes
    ) + _resolve_named_ref_links("", quantity_notes, named_refs)
    row_notes = (
        parse_inline_note_fields(name_notes, rarity_notes)
        + _resolve_named_ref_links(name_notes, rarity_notes, named_refs)
        + _reused_other_group_notes(params, other_group_notes or {})
    )
    attached_notes = row_notes + quantity_note_values
    if _should_skip_f2p_drop(params, attached_notes):
        return None

    rarity = params.get("rarity", "").strip() or rarity_notes
    alternate = params.get("altrarity", "").strip()
    if alternate and any(
        match.group(1) == alternate
        for match in map(MEMBERS_RATE_NOTE.search, attached_notes)
        if match
    ):
        rarity = alternate
    rarity = THOUSANDS_COMMA.sub("", rarity)

    if name.lower() == "nothing":
        if not rarity.strip():
            return None
        return ParsedDrop(
            name=name,
            quantity="1",
            rarity=rarity,
            section=section,
            subsection=subsection,
            is_nothing=True,
            rolls=_roll_count(params),
            drop_version=params.get("dropversion", "").strip(),
        )

    quantity, is_noted = parse_wiki_quantity(params.get("quantity", "").strip() or "1")
    if not rarity.strip():
        return None
    # An explicit row reference applies even when its text does not repeat the item name.
    # Quantity notes select an amount; they are not row footnotes.
    relevant_notes = row_notes
    notes = classify_notes(list(dict.fromkeys(relevant_notes)), name)
    if not notes.quest_requirements and name in QUEST_ONLY_DROP_NOTES:
        notes = classify_notes(
            list(dict.fromkeys([*relevant_notes, QUEST_ONLY_DROP_NOTES[name]])), name
        )

    if rarity.strip().lower() == "always" and section != SECTION_TERTIARY:
        section = SECTION_GUARANTEED

    return ParsedDrop(
        name=name,
        quantity=quantity,
        rarity=rarity,
        section=section,
        subsection=subsection,
        is_noted=is_noted,
        notes=notes.as_list(),
        clue_scroll_box=notes.has_clue_scroll_box(),
        rolls=_roll_count(params),
        quantity_condition=quantity_condition_from_notes(
            quantity, quantity_note_values, relevant_notes
        ),
        drop_version=params.get("dropversion", "").strip(),
    )


CONDITIONAL_ACCESS = re.compile(
    r"There is a (\d+)\s*/\s*(\d+)\s+chance of hitting the (.+?) drop table\.",
    re.I | re.S,
)
CONDITIONAL_WEIGHTS = re.compile(
    r"When players hit the table,(.*?)\.", re.I | re.S
)
CONDITIONAL_WEIGHT_ITEM = re.compile(
    r"(\d+)\s*/\s*(\d+)\s+chance of (?:obtaining )?(?:an? )?(.+)$",
    re.I,
)


QUEST_REQUIREMENT_LINE = "Quest requirement: "
# "If Monkey Madness II has not been completed, the drop rate of adamant javelin tips
# are 15/110." The row's own rate is the one after the quest.
RATE_BEFORE_QUEST = re.compile(
    r"If .+ has not been completed, the drop rate of .+ (?:is|are) (\d+)/(\d+)\.?", re.I
)
# "Rune javelin tips drop rate decreases to 10/127 after completion of Monkey Madness
# II." The row's own rate is the one before the quest.
RATE_AFTER_QUEST = re.compile(
    r".+ drop rate decreases to (\d+)/(\d+) after completion of .+", re.I
)


def _split_quest_rate(drop: ParsedDrop) -> List[ParsedDrop]:
    """A row a quest makes rarer, as its lasting rate plus what the quest takes away.

    The slots the quest takes from the row go to another one ("only dropped after
    completion of ..."), so the difference has to be a row of its own, limited to
    players who have not completed the quest. The rest drops for everybody and
    loses the quest gate that its footnote reads like.
    """
    own = re.fullmatch(r"\s*(\d+)/(\d+)\s*", drop.rarity)
    if drop.section != SECTION_MAIN or not own:
        return [drop]
    for note in drop.notes:
        before = RATE_BEFORE_QUEST.fullmatch(note)
        after = None if before else RATE_AFTER_QUEST.fullmatch(note)
        stated = before or after
        requirement = parse_quest_requirement(note)
        if not stated or not requirement or stated[2] != own[2]:
            continue
        rates = (int(own[1]), int(stated[1]))
        lasting, unfinished = rates if before else rates[::-1]
        if not 0 < lasting < unfinished:
            continue
        gate = re.sub(r"mode=\w+", "mode=RequiresNotCompleted", requirement)
        notes = [
            line for line in drop.notes if line != QUEST_REQUIREMENT_LINE + requirement
        ]
        return [
            replace(drop, rarity=f"{lasting}/{own[2]}", notes=notes),
            replace(
                drop,
                rarity=f"{unfinished - lasting}/{own[2]}",
                notes=[*notes, QUEST_REQUIREMENT_LINE + gate],
            ),
        ]
    return [drop]


# "Law runes drop at a rate of 3/100 in the Forgotten Cemetery, 4/100 in the Stronghold
# of Security, and 7/100 elsewhere."
RATE_BY_PLACE = re.compile(
    r".+ drops? at a rate of (?P<places>\d+/\d+ in .+), and (?P<elsewhere>\d+/\d+) elsewhere\.?"
)
PLACE_RATE = re.compile(r"(\d+/\d+) in the ([A-Z][\w' ]+)")


def _split_place_rate(drop: ParsedDrop) -> List[ParsedDrop]:
    """A row whose footnote gives each place its own rate, as one row per place."""
    for note in drop.notes if drop.section == SECTION_MAIN else ():
        match = RATE_BY_PLACE.fullmatch(note)
        if not match or match["elsewhere"] != drop.rarity.strip():
            continue
        places = [PLACE_RATE.fullmatch(p) for p in match["places"].split(", ")]
        if not all(places):
            continue
        barred = [f"Not dropped in the {place[2]}." for place in places]
        return [
            replace(drop, notes=[*drop.notes, *barred]),
            *(
                replace(
                    drop,
                    rarity=place[1],
                    notes=[*drop.notes, f"Only dropped in the {place[2]}."],
                )
                for place in places
            ),
        ]
    return [drop]


def _apply_conditional_group(
    section_body: str, heading: str, drops: List[ParsedDrop]
) -> None:
    """Annotate a section's weighted table access stated in its prose.

    Some canonical templates (``Uniques/Corporeal Beast``) describe one access
    roll and then the weights of its items rather than independent drop rates.
    The effective DropLine rates remain useful for consumers, but the mechanic
    must stay a single weighted access, not several independent rolls.
    """
    access = CONDITIONAL_ACCESS.search(section_body)
    weights_text = CONDITIONAL_WEIGHTS.search(section_body)
    if not access or not weights_text:
        return
    weights = {}
    parts = re.split(r",\s*a\s+|\s+and\s+a\s+", weights_text.group(1))
    for part in parts:
        match = CONDITIONAL_WEIGHT_ITEM.search(part.strip(" ."))
        if not match:
            continue
        name = re.sub(r"\s+", " ", match.group(3)).strip(" .").lower()
        weights[name] = (int(match.group(1)), int(match.group(2)))
    if len(weights) < 2:
        return
    by_name = {
        re.sub(r"\s+", " ", drop.name).strip(" .").lower(): drop for drop in drops
    }
    if not all(name in by_name for name in weights):
        return
    for name, (numerator, denominator) in weights.items():
        drop = by_name[name]
        drop.group_key = heading or "Conditional"
        drop.group_access_numerator = int(access.group(1))
        drop.group_access_denominator = int(access.group(2))
        drop.group_weight_numerator = numerator
        drop.group_weight_denominator = denominator


def _parse_drops_from_body(
    body: str, include_rewards: bool = False
) -> List[ParsedDrop]:
    drops = []
    for heading, section_body in _split_drop_subsections(body):
        section_drops = []
        section = _classify_section(heading)
        named_refs = collect_named_footnotes(section_body)
        source_refs = collect_named_drop_footnotes(section_body)
        other_group_notes = collect_other_group_row_notes(section_body)
        bundle_refs = {
            name: text for name, text in source_refs.items() if _states_bundle(text)
        }

        section_bundle_refs = _section_bundle_refs(heading, section_body)
        for section_bundle_ref, (_, params) in zip(
            section_bundle_refs, extract_templates(section_body, "DropsLine")
        ):
            drop = _parse_drop_line(
                params, section, heading, named_refs, other_group_notes
            )
            if drop:
                drop.bundle_ref = (
                    bundle_ref_for(params, bundle_refs) or section_bundle_ref
                )
                # Compare source notes rather than classified output notes:
                # NamedRef references and inline definitions must agree, while
                # an extra quest/location condition must never disappear.
                fields = (
                    params.get("namenotes", ""),
                    params.get("raritynotes", ""),
                    params.get("quantitynotes", ""),
                )
                source_notes = parse_inline_note_fields(*fields) + [
                    source_refs[name]
                    for name in named_drop_refs(*fields)
                    if name in source_refs
                ]
                drop.bundle_eligibility = sorted(
                    set(source_notes) - {bundle_refs.get(drop.bundle_ref, "")}
                )
                # The shared footnote applies to each replacement outcome,
                # even though it names the creature and coins, not the new item.
                drop.notes.extend(
                    note
                    for note in dict.fromkeys(source_notes)
                    if COIN_REPLACEMENT_NOTE.fullmatch(note) and note not in drop.notes
                )
                section_drops.extend(
                    row
                    for part in _split_quest_rate(drop)
                    for row in _split_place_rate(part)
                )

        if include_rewards:
            for _, params in extract_templates(section_body, "DropsLineReward"):
                drop = _parse_drop_line(params, section, heading, named_refs)
                if not drop:
                    continue
                drop.is_reward = True
                drop.alternate_rarity = params.get("altrarity", "").strip()
                drop.reward_source_rarity = drop.rarity
                # A reward's explicitly attached notes use several groups:
                # quantities(d), rates(e), eligibility(f). Keep every such Refn
                # body without broadening global named-reference resolution.
                for field_name in ("namenotes", "raritynotes", "quantitynotes"):
                    for template in mwparserfromhell.parse(
                        params.get(field_name, "")
                    ).filter_templates():
                        if str(template.name).strip().lower() != "refn":
                            continue
                        values = template_params(template)
                        note = clean_wiki_notes(
                            values.get("_0")
                            or values.get("note")
                            or values.get("1")
                            or ""
                        )
                        if note and note not in drop.notes:
                            drop.notes.append(note)
                drops.append(drop)

        for _, params in extract_templates(section_body, "DropsLineClue"):
            attached = parse_inline_note_fields(params.get("raritynotes", ""))
            if _should_skip_f2p_drop(params, attached):
                continue
            clue_type = params.get("type")
            rarity = params.get("rarity") or params.get("raritynotes")
            if not clue_type or not rarity:
                continue
            drop_name = f"Clue scroll ({clue_type})"
            notes = _clue_notes(
                drop_name=drop_name,
                clue_type=clue_type,
                rarity=rarity,
                note_override=params.get("noteoverride"),
                rarity_notes=params.get("raritynotes"),
            )
            section_drops.append(
                ParsedDrop(
                    name=drop_name,
                    quantity="1",
                    rarity=rarity,
                    section=section,
                    subsection=heading,
                    notes=notes.as_list(),
                    clue_scroll_box=notes.has_clue_scroll_box(),
                )
            )

        _gather_received_together(section_drops, bundle_refs)
        _split_together_or_alone(section_drops)
        _link_always_dropped_with(section_drops)
        _apply_conditional_group(section_body, heading, section_drops)
        drops.extend(section_drops)

    return drops


# ---------------------------------------------------------------------------
# Shared table accesses
# ---------------------------------------------------------------------------

# Templates that declare a roll into a shared table, in the order the Kotlin
# dumper resolved them: (shared table key, template names, subsection label).
SUBTABLE_TEMPLATES = [
    ("gem", ["GemDropTable"], "Gem drop table"),
    ("usefulHerb", ["UsefulHerbDropTableInfo", "UsefulHerbDropLines"], "Herbs"),
    ("combatHerb", ["CombatHerbDropTableInfo", "CombatHerbDropLines"], "Herbs"),
    (
        "seed",
        [
            "GeneralSeedDropTableInfo",
            "GeneralSeedDropTableIntro",
            "GeneralSeedDropTable",
            "GeneralSeedDropLines",
        ],
        "Seeds",
    ),
    ("rareSeed", ["RareSeedDropTableInfo", "RareSeedDropLines"], "Seeds"),
    ("uncommonSeed", ["UncommonSeedDropTableInfo", "UncommonSeedDropLines"], "Seeds"),
    # Only the template that lists the items: a page with the *DropTableInfo sentence
    # alone (the Fossil Island wyverns, Shellbane gryphon) writes the same rows out itself.
    ("allotmentSeed", ["AllotmentSeedDropLines"], "Seeds"),
    ("treeHerbSeed", ["TreeHerbSeedDropLines"], "Seeds"),
    ("talisman", ["TalismanDropLines"], "Talismans"),
    ("birdNest", ["BirdNestDropTable"], "Bird nests"),
]

# Drop templates the dump leaves out on purpose. Their rows depend on the player's
# Slayer task or on where the monster stands, belong to a temporary game mode, or come
# from a skill used after the kill (chopping an Ent's trunk). DropsLineReward rows are
# only read when rewards are asked for, which the dump does not (Yama, Koschei).
UNEXPORTED_DROP_TEMPLATES = {
    "catacombsdroptable",
    "deadmanannihilationbreachdroptable",
    "dropslineecumenical",
    "dropslinereward",
    "dropslineskill",
    "superiordroptable",
    "superiordroptabletbl2",
    "wildernessslayerdroptable",
}

# Drop templates read somewhere in this package, or that carry no drop of their own.
READ_DROP_TEMPLATES = {
    "dropsline",
    "dropslineclue",
    "dropstablebottom",
    "dropstablehead",
    "fossildroplines",
    "gwdrdt",
    "herbdroplines",
    "herbdroptableinfo",
    "human drop table",
    "human drop table members",
    "raredroptable",
    # Marks where a page's written-out rows come from.
    "set drop table sources",
    "wildernessslayercavedroptable",
    # A sentence beside the rows, which are read from *DropLines or from the page.
    "allotmentseeddroptableinfo",
    "talismandroptableinfo",
    "treeherbseeddroptableinfo",
} | {name.lower() for _, names, _ in SUBTABLE_TEMPLATES for name in names}

DROP_TEMPLATE_NAME = re.compile(
    r"drops? ?(?:lines?|table)|drops?line|(?:rdt|gdt)$|/drops$", re.I
)


def unknown_drop_templates(body: str) -> List[str]:
    """Drop templates in a drop section that nothing here reads, so their rows are lost.

    :param body: Wikitext of a drop section, after included templates are expanded.
    :return: Template names, each once, in page order.
    """
    names = []
    for template in mwparserfromhell.parse(body).filter_templates():
        name = str(template.name).strip()
        key = name.replace("_", " ").lower()
        if key in READ_DROP_TEMPLATES or key in UNEXPORTED_DROP_TEMPLATES:
            continue
        if DROP_TEMPLATE_NAME.search(key) and name not in names:
            names.append(name)
    return names


PROSE_ACCESS_PATTERNS = [
    ("herb", r"chance of rolling the herb drop table"),
    ("usefulHerb", r"chance of rolling the useful herb drop table"),
    ("combatHerb", r"chance of rolling the combat herb drop table"),
    ("gem", r"chance of rolling the gem drop table"),
    ("seed", r"chance of rolling the general seed drop table"),
    ("rareSeed", r"chance of rolling the rare seed drop table"),
    ("uncommonSeed", r"chance of rolling the uncommon seed drop table"),
    ("rareDrop", r"chance of rolling the rare drop table"),
    ("megaRare", r"chance of rolling the mega-?rare drop table"),
]

# {{GWDRDT}} takes no arguments, so its rates live in the template, not the page:
# "2/127 to go to gems OR 8/127 to go to RDT" (Mod Ash, cited on Template:GWDRDT
# and on the God Wars Dungeon-variant rare drop table page, which states both).
# These are the God Wars variant tables, not the regular rare drop and gem tables.
GWDRDT_ACCESSES = [("gwdRareDrop", 8, 127), ("gwdGem", 2, 127)]

HERB_TABLE_ACCESS = re.compile(
    r"(\d+)\s*/\s*(\d+)\s+chance of rolling (?:the\s+)?(?:\[\[)?(?:[^|\]]+\|)?herb drop table",
    re.I,
)
HERB_ROLL_VARIANT = re.compile(
    r"(\d+)\s*/\s*(\d+)\s+chance of dropping (\d+) herbs?", re.I
)
# The wiki's newer wording of the same fact: "2/3 chance to roll once and a 1/3 chance to
# roll twice" (Smoke devil), "15/31 chance to roll once, 10/31 to roll twice, and 6/31 to
# roll three times" (Turoth). The numerators are the variant weights.
HERB_ROLL_TIMES = re.compile(
    r"(\d+)\s*/\s*(\d+)\s+(?:chance\s+)?to roll (once|twice|three times|four times)",
    re.I,
)
HERB_ACCESS_SENTENCE = re.compile(r"chance to access the \[\[herb drop table\]\]", re.I)
HERB_ROLL_TIMES_COUNT = {"once": 1, "twice": 2, "three times": 3, "four times": 4}
HERB_QUANTITY_RANGE = re.compile(r"^(\d+)\s*-\s*(\d+)$")


def _herb_access_fraction(text: str) -> Optional[Tuple[int, int]]:
    match = HERB_TABLE_ACCESS.search(text)
    if match:
        return int(match.group(1)), int(match.group(2))
    return _first_fraction(text)


def _is_variable_herb_quantity(quantity: str) -> bool:
    match = HERB_QUANTITY_RANGE.match(quantity.strip())
    if not match:
        return False
    minimum, maximum = int(match.group(1)), int(match.group(2))
    return minimum >= 1 and maximum > minimum


def _sibling_roll_count(body: str, params: Dict[str, str], names: List[str]) -> int:
    """The roll count of a shared-table access.

    The ``*DropTableInfo`` template that states an access chance carries no ``rolls`` parameter; the
    page writes it on the sibling ``*DropLines`` template (``HerbDropLines|46/128|1-3|rolls=3``). Use the
    access template's own count when it has one, otherwise the first sibling that does, otherwise 1.
    """
    if "rolls" in params:
        return _roll_count(params)
    for name in names:
        for _, sibling in extract_templates(body, name):
            if "rolls" in sibling:
                return _roll_count(sibling)
    return 1


def _whole_range(raw: str) -> Optional[Tuple[int, int]]:
    match = re.fullmatch(r"(\d+)(?:\s*[-–]\s*(\d+))?", raw.strip())
    if not match:
        return None
    return int(match.group(1)), int(match.group(2) or match.group(1))


def _shared_table_quantities(
    params: Dict[str, str],
) -> Tuple[Optional[Tuple[int, int]], Dict[str, Tuple[int, int]]]:
    """A page's change to a shared table's quantities: its multiplier and its own amounts.

    ``multiplier=2-3`` gives two or three times each quantity, and
    ``OverrideWatermelonQuantity=30-45`` states that row's amount outright.
    """
    multiplier = _whole_range(params.get("multiplier", ""))
    watermelon = _whole_range(params.get("overridewatermelonquantity", ""))
    return (
        None if multiplier == (1, 1) else multiplier,
        {"Watermelon seed": watermelon} if watermelon else {},
    )


# {{TreeHerbSeedDropLines}} states one rate for a seed the main table also drops
# (Vorkath): "1/{{#expr:1/(1/150+(3/150*22/250)) round 1}}" is 1/150 on the main
# table plus the shared table's share. The parameter's seed, and that first rate.
COMBINED_SEED_RATES = {
    "ranarrseedrarity": "Ranarr seed",
    "snapdragonseedrarity": "Snapdragon seed",
    "torstolseedrarity": "Torstol seed",
}
COMBINED_SEED_RATE = re.compile(r"#expr:\s*1/\(\s*(\d+/\d+)\s*\+\s*\(")


def _main_table_seed_rows(body: str) -> List[ParsedDrop]:
    """Main-table seeds a page folds into its tree-herb seed table's rates.

    :param body: Wikitext of a drop section.
    :return: One row for each such seed, at its own main-table rate.
    :raises ValueError: A combined rate is written in a way that cannot be split.
    """
    rows = []
    for _, params in extract_templates(body, "TreeHerbSeedDropLines"):
        for key, name in COMBINED_SEED_RATES.items():
            if not params.get(key):
                continue
            rate = COMBINED_SEED_RATE.search(params[key])
            if not rate:
                raise ValueError(f"Unreadable combined seed rate: {params[key]}")
            rows.append(
                ParsedDrop(
                    name=name,
                    quantity="1",
                    rarity=rate.group(1),
                    section=SECTION_MAIN,
                    subsection="Seeds",
                    rolls=_roll_count(params),
                )
            )
    return rows


# Template:FossilDropLines: numulites at 9 x fossil / 175, and the four fossils at
# fossil / these. Its documentation calls ``fossil`` "the chance to roll the table",
# so a kill makes one roll and drops at most one of the five.
FOSSIL_ROLL_GROUP = "FossilDropLines"
FOSSIL_DENOMINATORS = [("small", 350), ("medium", 700), ("large", 875), ("rare", 3500)]
# Ancient Zygomite: one NPC id stands on Fossil Island and in Varlamore, and only a
# sentence above the rows limits them. Its other such rows carry this as a footnote.
FOSSIL_LOCATION = re.compile(
    r"The numulite and fossils are (only dropped by [^.\[]+ on )\[\[([^\]|]+)\]\]\."
)


def _fossil_rows(body: str) -> List[ParsedDrop]:
    """The numulite and fossil roll of ``{{FossilDropLines|fossil=F|numulite=N}}``."""
    rows = []
    location = FOSSIL_LOCATION.search(body)
    notes = (
        [f"{location.group(1).capitalize()}{location.group(2)}."] if location else []
    )
    for _, params in extract_templates(body, "FossilDropLines"):
        fossil = int(params.get("fossil") or 1)
        numulite = int(params.get("numulite") or 10)
        amount = "5" if numulite <= 1 else f"5-{numulite + 4}"
        table = [("Numulite", amount, f"{9 * fossil}/175")]
        for size, denominator in FOSSIL_DENOMINATORS:
            table.append(
                (f"Unidentified {size} fossil", "1", f"{fossil}/{denominator}")
            )
        for name, quantity, rarity in table:
            rows.append(
                ParsedDrop(
                    name=name,
                    quantity=quantity,
                    rarity=rarity,
                    section=SECTION_TERTIARY,
                    subsection="Tertiary",
                    notes=list(notes),
                    roll_group=FOSSIL_ROLL_GROUP,
                    drop_version=params.get("dropversion", "").strip(),
                )
            )
    return rows


# The sea snakes' herbs and seeds: "The herb drop table is only rolled in rare circumstances
# when the player stands on the south-west tile of the Giant Sea Snake at the moment the
# drop is rolled", "... when the player moves to the south-west corner of the snake's
# location at the moment the drop appears".
RARE_CIRCUMSTANCES = re.compile(
    r"\bis only rolled in rare circumstances\b([^.]*)", re.I
)
SOUTH_WEST_TILE = re.compile(r"\bsouth-west (?:tile|corner)\b", re.I)


def _parse_subtable_accesses(body: str, page: str = "") -> List[ParsedSubtableAccess]:
    accesses: List[ParsedSubtableAccess] = []
    south_west_tile: List[ParsedSubtableAccess] = []
    for _, section_body in _split_drop_subsections(body):
        rare = RARE_CIRCUMSTANCES.search(section_body)
        if rare:
            if not SOUTH_WEST_TILE.search(rare.group(1)):
                raise ValueError(f"{page}: unknown circumstances: {rare.group(0)}")
            # No part of an ordinary kill's roll, which the other rows fill without it.
            body = body.replace(section_body, "")
            south_west_tile += [
                replace(access, south_west_tile=True)
                for access in _parse_subtable_accesses(
                    RARE_CIRCUMSTANCES.sub("", section_body)
                )
            ]

    def has_key(key: str) -> bool:
        return any(access.table_key == key for access in accesses)

    # Resolve variable herb counts below after reading the access templates.
    multi_roll_herbs = False
    for raw, params in extract_templates(body, "HerbDropTableInfo"):
        text = params.get("override") or raw
        fraction = _herb_access_fraction(text)
        if fraction:
            multi_roll_herbs = multi_roll_herbs or bool(HERB_ROLL_VARIANT.search(text))
            key = "" if multi_roll_herbs else "herb"
            accesses.append(
                ParsedSubtableAccess(
                    key,
                    fraction[0],
                    fraction[1],
                    "Herbs",
                    rolls=_sibling_roll_count(
                        body, params, ["HerbDropTableInfo", "HerbDropLines"]
                    ),
                )
            )

    if not has_key("herb") and not has_key(""):
        for raw, params in extract_templates(body, "HerbDropLines"):
            chance = params.get("_0", "").strip() or raw.split("|")[0].strip()
            fraction = _herb_access_fraction(chance)
            if fraction:
                key = "" if _is_variable_herb_quantity(params.get("_1", "")) else "herb"
                accesses.append(
                    ParsedSubtableAccess(
                        key,
                        fraction[0],
                        fraction[1],
                        "Herbs",
                        rolls=_roll_count(params),
                    )
                )
            break

    if extract_templates(body, "GWDRDT"):
        for key, numerator, denominator in GWDRDT_ACCESSES:
            accesses.append(
                ParsedSubtableAccess(key, numerator, denominator, "Rare drop table")
            )

    for raw, params in extract_templates(body, "RareDropTable"):
        rdt_chance = _first_fraction(params.get("_0", "")) or _first_fraction(raw)
        if rdt_chance:
            accesses.append(
                ParsedSubtableAccess(
                    "rareDrop",
                    rdt_chance[0],
                    rdt_chance[1],
                    "Rare drop table",
                    rolls=_roll_count(params),
                )
            )
        # The RDT template's second argument is the gem table access.
        gem_chance = _first_fraction(params.get("_1", ""))
        if gem_chance and not has_key("gem"):
            accesses.append(
                ParsedSubtableAccess(
                    "gem",
                    gem_chance[0],
                    gem_chance[1],
                    "Gem drop table",
                    rolls=_roll_count(params),
                )
            )

    for key, template_names, subsection in SUBTABLE_TEMPLATES:
        if has_key(key):
            continue
        for template_name in template_names:
            for raw, params in extract_templates(body, template_name):
                chance = params.get("_0", "").strip() or raw.split("|")[0].strip()
                fraction = (
                    (1, 1)
                    if chance == "1"
                    else _first_fraction(chance) or _first_fraction(raw)
                )
                if fraction:
                    multiplier, overrides = _shared_table_quantities(params)
                    accesses.append(
                        ParsedSubtableAccess(
                            key,
                            fraction[0],
                            fraction[1],
                            subsection,
                            rolls=_sibling_roll_count(body, params, template_names),
                            quantity_multiplier=multiplier,
                            quantity_overrides=overrides,
                        )
                    )
                    break
            if has_key(key):
                break

    # Pages that describe a shared table roll in prose instead of a template.
    for key, pattern in PROSE_ACCESS_PATTERNS:
        if has_key(key):
            continue
        for match in re.finditer(r"(\d+)\s*/\s*(\d+)\s+" + pattern, body, re.I):
            accesses.append(
                ParsedSubtableAccess(
                    key, int(match.group(1)), int(match.group(2)), SUBTABLE_LABELS[key]
                )
            )

    # Preserve the conditional number of independent herb-table selections.
    # A displayed quantity range alone does not establish its distribution.
    herb_lines = extract_templates(body, "HerbDropLines")
    herb_quantity = next((p.get("_1", "1") for _, p in herb_lines), "1")
    variants = HERB_ROLL_VARIANT.findall(body)
    weights = [{"rolls": int(n), "weight": int(w)} for w, _, n in variants]
    if not weights and HERB_ACCESS_SENTENCE.search(body):
        # Only a distribution that follows the access chance: Dark beast's two separate
        # "19/128 chance to roll once" / "5/128 chance to roll twice" are two accesses.
        weights = [
            {"rolls": HERB_ROLL_TIMES_COUNT[times.lower()], "weight": int(w)}
            for w, _, times in HERB_ROLL_TIMES.findall(body)
        ]
    if not weights:
        word_counts = {"one": 1, "two": 2, "three": 3, "four": 4}
        chances = re.findall(
            r"chance of (one|two|three|four) herbs? is (\d+)/(\d+)", body, re.I
        )
        weights = [
            {"rolls": word_counts[n.lower()], "weight": int(w)} for n, w, _ in chances
        ]
    if not weights:
        fixed = re.search(
            r"(?:always drop|dropping|rolled,)\s+(\d+|two|three)\s+(?:random\s+)?herbs?(?:\s+will always drop|\s+at a time)"
            r"|(?:\b(\d+) herbs are always dropped at a time)|herb drop table\]\] (twice)"
            r"|\b(two|three) random herbs are dropped when",
            body,
            re.I,
        )
        if fixed:
            value = next(v for v in fixed.groups() if v)
            count = {"two": 2, "three": 3, "twice": 2}.get(value.lower())
            weights = [{"rolls": count if count else int(value), "weight": 1}]
    if not weights and re.search(
        r"equal chance (?:of dropping|to receive) 1, 2,? (?:or )?3", body, re.I
    ):
        weights = [{"rolls": n, "weight": 1} for n in (1, 2, 3)]
    for access in accesses:
        if access.table_key in ("", "herb"):
            access.table_key = "herb"
            access.roll_count_weights = weights
            access.unresolved_roll_count = not weights and _is_variable_herb_quantity(
                herb_quantity
            )
    return accesses + south_west_tile


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


# Monster pages sometimes keep their uniques in an include-only template instead of
# inline DropsLine rows (Corporeal Beast, Lizardman shaman, Vyrewatch Sentinel).
UNIQUE_TEMPLATE = re.compile(r"\{\{\s*Uniques/([^}|{}\n]+?)\s*\}\}", re.I)


def unique_template_titles(wikitext: str) -> List[str]:
    """Return the ``{{Uniques/<name>}}`` template names used on a page.

    :param wikitext: Raw wikitext of a monster page.
    :return: Unique invocation names, in first-seen order.
    """
    return list(
        dict.fromkeys(
            match.group(1).strip()
            for match in UNIQUE_TEMPLATE.finditer(wikitext or "")
        )
    )


def expand_unique_templates(
    wikitext: str, templates: Optional[Dict[str, str]]
) -> str:
    """Replace ``{{Uniques/<name>}}`` with its cached include-only wikitext.

    :param wikitext: Raw wikitext of a monster page.
    :param templates: Invocation name to template wikitext. When omitted, the
        page is left untouched for callers that do not use this source.
    :return: The expanded page wikitext.
    :raises ValueError: A template is used but missing from ``templates``.
    """
    if templates is None:
        return wikitext

    def replace(match: re.Match) -> str:
        name = match.group(1).strip()
        text = templates.get(name)
        if text is None:
            raise ValueError(f"Missing cached unique template: Uniques/{name}")
        return re.sub(r"</?includeonly>", "", text).strip()

    return UNIQUE_TEMPLATE.sub(replace, wikitext)


def _version_ids(wikitext: str) -> Dict[str, Set[int]]:
    """Each infobox version name (dropversion, version, "Level N"; lower case) to its NPC ids.

    A combined dropversion such as Ankou's "Regular,Free-to-play,Level 86" names each part.
    """
    named: Dict[str, Set[int]] = {}
    for name, ids in parse_npc_ids_by_drop_table(
        wikitext, include_versions=True
    ).items():
        for part in name.split(","):
            if part.strip():
                named.setdefault(part.strip().lower(), set()).update(ids)
    return named


ONLY_FROM_VERSION = re.compile(r"\bonly drops? from the (.+)", re.I)


def _name_row_versions(
    drops: List[ParsedDrop], version_ids: Dict[str, Set[int]]
) -> None:
    """Read a footnote that names an infobox version as the row's ``dropversion``.

    "Bone clubs only drop from the level 24 bone spear-wielding guards" (Cave goblin
    guard, versions "Level 24" and "Level 26").
    """
    for drop in drops:
        for note in drop.notes if not drop.drop_version else ():
            limit = ONLY_FROM_VERSION.search(note)
            named = [
                version
                for version in version_ids
                if limit and re.match(rf"{re.escape(version)}\b", limit[1], re.I)
            ]
            if len(named) == 1:
                drop.drop_version = named[0].capitalize()


def split_row_drop_versions(
    table: ParsedDropTable, version_ids: Dict[str, Set[int]]
) -> List[ParsedDropTable]:
    """Give a row with its own ``dropversion`` only to that version's NPC ids.

    ``{{DropsLine|...|dropversion=Second form}}`` on Damis' page means only the second form
    drops the Shadow diamond; Goblin (Goblin Village) gives Red goblin mail to the red goblins
    and Green goblin mail to the green ones. The table's ids are grouped by the rows they
    keep. A group left with no row and no shared-table access gets no table (Damis' first
    form); when more than one group keeps rows, each is its own table, named after the
    versions of the rows it keeps, and a group keeping none of them keeps the table's name.
    A row naming a version no id of the table has is left for every id, and so is every
    row for an id that no infobox version names.
    """
    table_ids = set(table.npc_ids)
    versions = {
        drop.drop_version.lower()
        for drop in table.drops
        if drop.drop_version
        and version_ids.get(drop.drop_version.lower(), set()) & table_ids
    }
    if not versions:
        return [table]

    # An id no infobox version names (Ancient Zygomite's Ancient Fungi) keeps every row.
    versioned = set().union(*version_ids.values())

    def keeps(drop: ParsedDrop, npc_id: int) -> bool:
        version = drop.drop_version.lower()
        return (
            version not in versions
            or npc_id not in versioned
            or npc_id in version_ids[version]
        )

    groups: Dict[Tuple[int, ...], List[int]] = {}
    for npc_id in table.npc_ids:
        kept = tuple(i for i, drop in enumerate(table.drops) if keeps(drop, npc_id))
        groups.setdefault(kept, []).append(npc_id)
    if len(groups) == 1:
        return [table]

    filled = [
        (kept, ids) for kept, ids in groups.items() if kept or table.subtable_accesses
    ]
    split = []
    for kept, ids in filled:
        variant = table.drop_variant
        if len(filled) > 1:
            names = list(
                dict.fromkeys(
                    table.drops[i].drop_version
                    for i in kept
                    if table.drops[i].drop_version.lower() in versions
                )
            )
            if names:
                variant = " ".join(part for part in [variant, ", ".join(names)] if part)
        split.append(
            replace(
                table,
                drop_variant=variant,
                drops=[table.drops[i] for i in kept],
                npc_ids=ids,
            )
        )
    return split


def parse_all_drop_tables(
    wikitext: str,
    include_rewards: bool = False,
    unique_templates: Optional[Dict[str, str]] = None,
    included_templates: Optional[Dict[str, str]] = None,
    page_title: str = "",
) -> List[ParsedDropTable]:
    """Parse every drop table declared on a monster's wiki page.

    :param wikitext: Raw wikitext of the monster page.
    :param unique_templates: Cached ``{{Uniques/<name>}}`` template wikitext,
        expanded before the drop sections are read.
    :return: One :class:`ParsedDropTable` per table/variant on the page.
    """
    from scripts.drops import included_tables

    wikitext = included_tables.inline_sections(wikitext, included_templates)
    has_includes = (
        bool(included_tables.template_titles(wikitext))
        and included_templates is not None
    )
    # A copied fragment does not describe this encounter's complete loot contract.
    # Leave ownership with the encounter runtime rather than map an ordinary kill table.
    if has_includes and re.search(
        r"only represents one of (?:two|\d+) non-guaranteed loot rolls", wikitext, re.I
    ):
        return []
    independent_sections = included_tables.independent_sections(
        included_tables.template_titles(wikitext)
    )
    wikitext = included_tables.expand(wikitext, included_templates, page_title)
    wikitext = expand_unique_templates(wikitext, unique_templates)
    sections, strict_headings = _parse_drop_table_sections(wikitext)
    reward_policy = parse_reward_policy(wikitext) or parse_unique_chain_policy(wikitext)

    npc_ids_by_table = parse_npc_ids_by_drop_table(wikitext)
    fallback_npc_ids = parse_npc_ids(wikitext)
    page_vars = collect_page_vars(wikitext)
    perfect_kill_page = bool(PERFECT_KILL_STATEMENT.search(wikitext))

    planned = []
    for table_name, body in sections:
        if table_name.lower() == "drops":
            variants = (
                included_tables.split_versions(body) if has_includes else None
            ) or parse_drop_variants(body, wikitext)
            if len(variants) == 1:
                variants = _split_bloodthirsty_locations(variants[0][1])
        else:
            variants = [("", body)]
        planned.append((table_name, variants))
    version_sections = (
        _version_drop_sections(wikitext, sections)
        if strict_headings or not sections
        else []
    )
    planned += [
        (heading, [(version, body)]) for heading, version, body in version_sections
    ]

    tables = []
    header_bound_names = set()
    for table_name, variants in planned:
        for variant_name, variant_body in variants:
            variant_body, pools = included_tables.take_exclusive_tertiary(
                variant_body, included_templates, page_title
            )
            header_versions = _drop_head_versions(variant_body)
            header_version = next(iter(header_versions)) if len(header_versions) == 1 else None
            if not strict_headings and header_version in npc_ids_by_table:
                npc_ids = npc_ids_by_table[header_version]
                header_bound_names.add(table_name)
            elif variant_name:
                npc_ids = npc_ids_for_drop_variant(
                    wikitext, variant_name, fallback_npc_ids
                )
            elif table_name in npc_ids_by_table:
                npc_ids = npc_ids_by_table[table_name]
            elif not strict_headings:
                npc_ids = npc_ids_for_drop_variant(
                    wikitext, table_name, fallback_npc_ids
                )
            elif len(sections) == 1 and len(variants) == 1:
                npc_ids = fallback_npc_ids
            else:
                npc_ids = []

            # Uniform explicit post-quest headers select that encounter's IDs,
            # not the quest variants sharing the page. Other header families
            # can inherit regular tables and do not establish an exclusion.
            excluded_npc_ids = []
            headers = extract_templates(variant_body, "DropsTableHead")
            declared_versions = {
                params.get("dropversion", "").strip().lower() for _, params in headers
            }
            if not variant_name and declared_versions == {"post-quest"}:
                version_ids = parse_npc_ids_by_drop_table(
                    wikitext, include_versions=True
                )
                selected_ids = sorted(
                    {
                        npc_id
                        for name, ids in version_ids.items()
                        if name.lower() == "post-quest"
                        for npc_id in ids
                    }
                )
                if selected_ids:
                    excluded_npc_ids = sorted(set(fallback_npc_ids) - set(selected_ids))
                    npc_ids = selected_ids

            drops = [
                _resolve_drop_rarity(drop, page_vars)
                for drop in _parse_drops_from_body(
                    variant_body, include_rewards=include_rewards
                )
            ]
            drops += _main_table_seed_rows(variant_body)
            drops += _fossil_rows(variant_body)
            for name in unknown_drop_templates(variant_body):
                logger.warning(
                    "%s: {{%s}} is not a drop template this dumper reads; its drops are missing",
                    page_title or table_name,
                    name,
                )
            if perfect_kill_page:
                # After rarity resolution, which can move rows between sections.
                drops = [apply_perfect_kill_condition(drop) for drop in drops]
            if has_includes:
                included_tables.mark_independent_pools(drops, independent_sections)
            for pool_name, heading, rows in pools:
                for drop in _parse_drops_from_body(f"==={heading}===\n{rows}"):
                    drop.section = SECTION_TERTIARY
                    drop.roll_group = pool_name
                    drops.append(_resolve_drop_rarity(drop, page_vars))
            accesses = _parse_subtable_accesses(
                variant_body, page_title or table_name
            )
            for drop in drops:
                if drop.section == SECTION_MAIN and (
                    drop.subsection.lower() in GROUP_SECTIONS
                ):
                    drop.roll_group = drop.subsection.lower()
            # Only uniform main rolls can be represented by a table-wide count.
            # A pre-roll or independent group row without its own rolls is rolled once per
            # kill, so it does not make the count mixed. A plain row without rolls does.
            roll_counts = {
                drop.rolls
                for drop in drops
                if drop.section == SECTION_MAIN
                and not (
                    drop.rolls == 1
                    and (drop.subsection.lower() == "pre-roll" or drop.roll_group)
                )
            } | {access.rolls for access in accesses}
            # A superior Slayer page states the count for the whole table ("will always roll 3 additional
            # items"), so when every explicit count on it is that number, a plain row that omitted `rolls`
            # (King kurask's Limpwurt seed) does not make the table mixed. The row keeps its own `rolls` of 1:
            # a pool row is repeated with the table, and an independent row that carries no `rolls` beside
            # repeated ones is rolled once (build_table_json flags it once_per_kill).
            # The same goes for the counterpart's table on a Bloodthirsty page.
            stated = superior_rolls_stated(wikitext)
            if any(drop.roll_group == BLOODTHIRSTY_SECTION for drop in drops):
                stated = max(roll_counts, default=None)
            if stated and roll_counts == {1, stated}:
                roll_counts = {stated}
            tables.append(
                ParsedDropTable(
                    table_name=table_name,
                    drop_variant=variant_name,
                    drops=drops,
                    subtable_accesses=accesses,
                    rolls=next(iter(roll_counts)) if len(roll_counts) == 1 else 1,
                    npc_ids=npc_ids,
                    excluded_npc_ids=excluded_npc_ids,
                    reward_policy=reward_policy if not variant_name else None,
                    exact_main_pool=has_includes,
                )
            )
    if version_sections:
        # A version with a section of its own does not also roll ``==Drops==``.
        ids_by_version = {
            **parse_npc_ids_by_drop_table(wikitext, include_versions=True),
            **npc_ids_by_table,
        }
        own_ids = {
            npc_id
            for _, version, _ in version_sections
            for npc_id in ids_by_version[version]
        }
        for table in tables[: -len(version_sections)]:
            table.npc_ids = [i for i in table.npc_ids if i not in own_ids]
    if not strict_headings:
        named_ids = set()
        for table in tables:
            if not re.search(r"\blevels?\s+\d", table.table_name, re.I):
                named_ids.update(
                    npc_ids_for_drop_variant(wikitext, table.table_name, [])
                )
        for table in tables:
            if table.table_name in header_bound_names:
                continue
            if re.search(
                r"\blevels?\s+\d", table.table_name, re.I
            ) or not npc_ids_for_drop_variant(wikitext, table.table_name, []):
                # A named exception such as Wilderness Slayer Cave owns its IDs,
                # even when it shares a combat level with the ordinary variant.
                table.npc_ids = [
                    npc_id for npc_id in table.npc_ids if npc_id not in named_ids
                ]

    version_ids = _version_ids(wikitext)
    for table in tables:
        _name_row_versions(table.drops, version_ids)
    return [
        part for table in tables for part in split_row_drop_versions(table, version_ids)
    ]


def _resolve_drop_rarity(drop: ParsedDrop, page_vars: Dict[str, str]) -> ParsedDrop:
    """Turn wiki arithmetic and word rarities into a plain rate, where possible."""
    resolved = resolve_rarity(drop.rarity, drop.name, page_vars)
    if resolved is None:
        return drop
    text, assumed = resolved
    # A section heading must not turn an explicitly rare/variable row into a
    # guaranteed drop (Buffalo lists its variable-rate token under "100%").
    rate = parse_tertiary_rarity(text)
    if drop.section == SECTION_GUARANTEED and rate and rate[0] < rate[1]:
        drop.section = SECTION_TERTIARY
    if text == drop.rarity and not assumed:
        return drop
    drop.rarity = text
    drop.assumed_rarity = assumed
    return drop
