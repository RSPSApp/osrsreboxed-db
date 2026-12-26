"""
Author:  Toby Wisener
Email:   tobywisener@googlemail.com

Description:
Turns parsed OSRS Wiki drop lines into the npc drops JSON dump.

Resolves each drop's item ID against the project's own item database, works out
the weight and roll denominator of every table, and aggregates the result into
the three exported files:

    npc-drops.json      meta, drop tables, and the npcs that roll them
    subtables.json      shared tables (rare drop table, gem table, herbs, seeds)
    unresolved-items.json   drop names that matched no item in the database

Item and npc IDs come from the databases already in this repository, so no
game cache or third-party dump is needed.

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

import json
import logging
import os
import re
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timezone
from decimal import Decimal
from fractions import Fraction
from itertools import groupby, product
from math import gcd
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from scripts.drops import drops_wikitext as wikitext
from scripts.drops.drops_wikitext import (
    SECTION_GUARANTEED,
    SECTION_MAIN,
    SECTION_TERTIARY,
    ParsedDrop,
    ParsedDropTable,
)

logger = logging.getLogger(__name__)

# The wiki page holding the shared drop tables, and the page holding the God
# Wars bosses' variant rare drop, gem and mega-rare tables.
SHARED_TABLE_PAGE = "Drop table"
GWD_SHARED_TABLE_PAGE = "God Wars Dungeon-variant rare drop table"
SHARED_TABLE_PAGES = [SHARED_TABLE_PAGE, GWD_SHARED_TABLE_PAGE]

# Shared tables, keyed by the name monster tables reference them with, mapped to
# the level-2 heading their drop lines live under on SHARED_TABLE_PAGE.
SHARED_TABLE_SECTIONS = [
    ("rareDrop", "Rare drop table", "rare drop table"),
    ("gem", "Gem drop table", "gem drop table"),
    ("megaRare", "Mega-rare drop table", "mega-rare drop table"),
    ("herb", "Herb drop table", "herb drop table"),
    ("usefulHerb", "Useful herb drop table", "useful herb drop table"),
    ("combatHerb", "Combat herb drop table", "combat herb drop table"),
    ("seed", "General seed drop table", "general seed drop table"),
    ("rareSeed", "Rare seed drop table", "rare seed drop table"),
    ("uncommonSeed", "Uncommon seed drop table", "uncommon seed drop table"),
    ("allotmentSeed", "Allotment seed drop table", "allotment seed drop table"),
    ("treeHerbSeed", "Tree-herb seed drop table", "tree-herb seed drop table"),
    ("birdNest", "Bird nest drop table", "bird nest drop table"),
    # Dagannoths and other Waterbirth Island Dungeon monsters roll it. The gem
    # table's own "Talisman" row is a different one, chosen by location.
    ("talisman", "Talisman drop table", "talisman drop table"),
    (
        "gwdRareDrop",
        "God Wars Dungeon-variant Rare Drop Table",
        "God Wars Dungeon-variant rare drop table",
    ),
    (
        "gwdGem",
        "God Wars Dungeon-variant Gem Drop Table",
        "God Wars Dungeon-variant gem drop table",
    ),
    (
        "gwdMegaRare",
        "God Wars Dungeon-variant Mega-rare Drop Table",
        "God Wars Dungeon-variant mega-rare drop table",
    ),
]

# Shared tables that live on a page other than SHARED_TABLE_PAGE.
SHARED_TABLE_SOURCE_PAGES = {
    "gwdRareDrop": GWD_SHARED_TABLE_PAGE,
    "gwdGem": GWD_SHARED_TABLE_PAGE,
    "gwdMegaRare": GWD_SHARED_TABLE_PAGE,
}

# Shared tables reference each other by display name (the rare drop table rolls
# the gem table on 20/128). Those rows are refs, not items.
NESTED_TABLE_REFS = {
    "rare drop table": "rareDrop",
    "gem drop table": "gem",
    "mega-rare drop table": "megaRare",
    "megarare drop table": "megaRare",
    "herb drop table": "herb",
    "seed drop table": "seed",
    "general seed drop table": "seed",
    "rare seed drop table": "rareSeed",
    "uncommon seed drop table": "uncommonSeed",
    "talisman": "talisman",
    "talisman drop table": "talisman",
    "god wars dungeon-variant gem drop table": "gwdGem",
    "god wars dungeon-variant mega-rare drop table": "gwdMegaRare",
}

# Wiki redirects in the shared tables whose own title the item database does not carry.
SHARED_TABLE_ITEM_PAGES = {
    "Bird nest (red egg)": "Bird nest (egg)#Red egg",
    "Bird nest (blue egg)": "Bird nest (egg)#Blue egg",
    "Bird nest (green egg)": "Bird nest (egg)#Green egg",
}

PRE_ROLL_SUBSECTION = "Pre-roll"

# A coin footnote saying the published rate also counts coins rolled from the
# shared gem and rare drop tables (the God Wars bosses). Those tables roll their
# own coins here, so the main table's coins are the slots left over.
COIN_REMAINDER_NOTE = re.compile(
    r"Coins come from rolls on [^.<]*\bGDT and RDT\b", re.I
)


# What the slots of the sea snakes' herbs and seeds give a killer who is not on the south-west
# tile. "The quest boss (Giant Sea Snake) and the post-quest Slayer creatures use the same drop
# table" (File:Wiki Fun Facts 2022 day 21.png), and the pages of the latter have 44 coins at
# 60/128 where the boss's has 41/128: the difference is its 5/128 herbs and 14/128 seeds.
SOUTH_WEST_TILE_STAND_IN = ("Coins", "44")


@dataclass
class ResolvedEntry:
    """A drop line with its item ID and rate resolved."""

    item_id: Optional[int]
    name: str
    quantity: str
    weight: Optional[int] = None
    out_of: Optional[int] = None
    roll_denominator: Optional[int] = None
    subsection: str = ""
    rarity_raw: str = ""
    assumed_rarity: bool = False
    # "remainder" when the weight is what the pool leaves, with the source's own
    # rate kept in published_rarity.
    weight_basis: str = ""
    published_rarity: str = ""
    is_nothing: bool = False
    is_noted: bool = False
    clue_scroll_box: bool = False
    brimstone_combat_roll: bool = False
    brimstone_konar_bonus: bool = False
    notes: List[str] = field(default_factory=list)
    quantity_condition: Optional[Dict[str, str]] = None
    bundle_ref: str = ""
    bundle_eligibility: List[str] = field(default_factory=list)
    bonus_drops: List["ResolvedEntry"] = field(default_factory=list)
    # A conditional sub-table: one access roll, then one weighted item.
    group_key: str = ""
    group_access_numerator: int = 0
    group_access_denominator: int = 0
    group_weight_numerator: int = 0
    group_weight_denominator: int = 0
    roll_group: str = ""
    # The row's own `rolls` parameter on the Wiki (1 when it has none).
    rolls: int = 1


@dataclass
class SeparateRoll:
    """Main-table drops rolled on their own denominator rather than the table pool."""

    subsection: str
    access_numerator: int
    access_denominator: int
    entries: List[ResolvedEntry]


@dataclass
class ConditionalGroup:
    """One access roll; on a hit, exactly one item chosen by the group's weights."""

    key: str
    subsection: str
    access_numerator: int
    access_denominator: int
    entries: List[ResolvedEntry]


@dataclass
class DropTableSpec:
    """A single resolved drop table, ready for export."""

    table_id: str
    label: str
    table_name: str
    wiki_page: str
    npc_ids: List[int]
    excluded_npc_ids: List[int] = field(default_factory=list)
    guaranteed: List[ResolvedEntry] = field(default_factory=list)
    pre_roll: List[ResolvedEntry] = field(default_factory=list)
    pre_roll_separate: List[SeparateRoll] = field(default_factory=list)
    conditional_groups: List[ConditionalGroup] = field(default_factory=list)
    main: List[ResolvedEntry] = field(default_factory=list)
    main_max_roll: Optional[int] = None
    separate_rolls: List[SeparateRoll] = field(default_factory=list)
    subtable_accesses: List[wikitext.ParsedSubtableAccess] = field(default_factory=list)
    # Rolled in place of part of `south_west_tile_stand_in`, for a killer on that tile.
    south_west_tile: List[wikitext.ParsedSubtableAccess] = field(default_factory=list)
    south_west_tile_stand_in: Optional[ResolvedEntry] = None
    tertiary: List[ResolvedEntry] = field(default_factory=list)
    unresolved_items: List[str] = field(default_factory=list)
    rolls: int = 1
    reward_chain: Optional[Dict] = None
    tertiary_groups: List[Dict] = field(default_factory=list)

    def has_drop_content(self) -> bool:
        """True when the table resolved to anything worth exporting."""
        return bool(
            self.guaranteed
            or self.main
            or self.pre_roll
            or self.pre_roll_separate
            or self.conditional_groups
            or self.separate_rolls
            or self.subtable_accesses
            or self.tertiary
            or self.reward_chain
        )


# ---------------------------------------------------------------------------
# Item ID lookup
# ---------------------------------------------------------------------------


class ItemIdLookup:
    """Resolves wiki drop names to item IDs using the project's item database."""

    def __init__(self, items, drop_version_items: Optional[Dict[str, int]] = None):
        """
        :param items: Iterable of osrsreboxed item objects.
        :param drop_version_items: Wiki page title -> the version the item page's
            Drop sources section identifies as dropped. Used only when a drop
            names the base page of a versioned item without an explicit variant.
        """
        # Wiki names are checked first: several items share a plain name
        # ("Coins" is 617, 995, 6964 and 8890) but their wiki names do not.
        self.by_wiki_name: Dict[str, int] = {}
        self.by_name: Dict[str, int] = {}
        self.drop_version_items: Dict[str, int] = {
            self._normalize(page): item_id
            for page, item_id in (drop_version_items or {}).items()
        }
        # Where several items share a name, prefer the one players actually
        # trade ("Ensouled abyssal head (Item)" over "… (Drop)"), then the
        # lowest ID, which is the first of a numbered family such as the 138
        # elite clue scroll steps.
        for item in sorted(
            items, key=lambda entry: (not entry.tradeable_on_ge, entry.id)
        ):
            if item.duplicate or item.noted or item.placeholder or item.stacked:
                continue
            if item.wiki_name:
                self.by_wiki_name.setdefault(self._normalize(item.wiki_name), item.id)
            if item.name:
                self.by_name.setdefault(self._normalize(item.name), item.id)
        self.unresolved: Dict[str, int] = {}

    @staticmethod
    def _normalize(name: str) -> str:
        return re.sub(r"\s+", " ", name.strip().lower())

    def resolve(self, wiki_name: str) -> Optional[int]:
        """Look up the item ID for a wiki drop name.

        Wiki drop names carry qualifiers the item database writes differently,
        e.g. the version anchor in ``Bird nest (egg)#Blue egg``, so a few
        progressively looser forms are tried before giving up.

        :param wiki_name: The drop name as written on the wiki.
        :return: The item ID, or None when nothing matches.
        """
        for candidate in self._candidates(self._normalize(wiki_name)):
            # An explicit wiki name always wins. A bare page title of a
            # versioned item then resolves to the source's dropped version,
            # before the plain-name fallback can pick a differently named one.
            item_id = self.by_wiki_name.get(candidate)
            if item_id is None:
                item_id = self.drop_version_items.get(candidate)
            if item_id is None:
                item_id = self.by_name.get(candidate)
            if item_id is not None:
                return item_id
        self.unresolved[wiki_name] = self.unresolved.get(wiki_name, 0) + 1
        return None

    @staticmethod
    def _candidates(name: str):
        yield name
        # Anchors point at one version of a versioned item page:
        # "Bird nest (egg)#Blue egg" is wiki name "Bird nest (egg) (Blue egg)".
        if "#" in name:
            base, _, anchor = name.partition("#")
            base, anchor = base.strip(), anchor.strip()
            if base and anchor:
                yield f"{base} ({anchor})"
            if base:
                yield base
                name = base
        # The item page says one of five keys is randomly selected (11039-43).
        # The skeleton's cross icon does not select that version. Keep the family
        # unresolved for the quest instead of falling back to Ernest's Key (275).
        if name == "key (olaf's quest)":
            return
        # Wiki disambiguators the item database does not carry.
        without_qualifier = re.sub(r"\s*\([^)]*\)$", "", name).strip()
        if without_qualifier and without_qualifier != name:
            yield without_qualifier
        if name.endswith("s"):
            yield name[:-1]


# ---------------------------------------------------------------------------
# Table naming
# ---------------------------------------------------------------------------


def display_wiki_page_name(wiki_page: str) -> str:
    """Turn an underscored wiki page key back into its display title."""
    return " ".join(part for part in wiki_page.split("_") if part)


def _wiki_page_base(wiki_page: str) -> str:
    parts = [re.sub(r"[^A-Za-z0-9]", "", part) for part in wiki_page.split("_") if part]
    parts = [part for part in parts if part]
    if not parts:
        return ""
    head = parts[0][:1].lower() + parts[0][1:]
    return head + "".join(part[:1].upper() + part[1:] for part in parts[1:])


def _table_name_suffix(table_name: str) -> Optional[str]:
    if table_name.lower() == "drops":
        return None
    match = re.search(r"(\d+)", table_name)
    return match.group(1) if match else None


def _drop_variant_suffix(drop_variant: str) -> Optional[str]:
    if not drop_variant.strip():
        return None
    normalized = drop_variant.lower()
    if "wilderness" in normalized:
        return "Wilderness"
    if "catacombs" in normalized and "standard" not in normalized:
        return "Catacombs"
    parts = [
        re.sub(r"[^A-Za-z0-9]", "", part)
        for part in re.split(r"[\s,]+", drop_variant)
        if part and part.lower() != "and"
    ]
    suffix = "".join(part[:1].upper() + part[1:] for part in parts if part)
    return suffix or None


def _camel_to_snake(name: str) -> str:
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name).lower()


def _table_id(wiki_page: str, table_name: str, drop_variant: str) -> str:
    suffix = _table_name_suffix(table_name) or _drop_variant_suffix(drop_variant)
    var_name = _wiki_page_base(wiki_page) + "DropTable" + (suffix or "")
    if var_name.endswith("DropTable"):
        var_name = var_name[: -len("DropTable")]
    return _camel_to_snake(var_name)


def _table_identifier(wiki_page: str, table_name: str, drop_variant: str) -> str:
    display_name = display_wiki_page_name(wiki_page)
    if drop_variant.strip():
        return f"{display_name} {drop_variant}"
    if table_name.lower() == "drops":
        return f"{display_name} Drops"
    return f"{display_name} {table_name}"


# ---------------------------------------------------------------------------
# Rate resolution
# ---------------------------------------------------------------------------


def _resolve_entry(drop: ParsedDrop, items: ItemIdLookup) -> Optional[ResolvedEntry]:
    """Resolve one parsed drop line into an export entry, or None to skip it."""
    if drop.is_nothing:
        if drop.section != SECTION_MAIN:
            return None
        rate = wikitext.parse_main_rarity(drop.rarity)
        if rate is None:
            return None
        weight, roll_denominator = rate
        return ResolvedEntry(
            item_id=None,
            name=drop.name,
            quantity="1",
            weight=weight,
            roll_denominator=roll_denominator,
            subsection=drop.subsection,
            rarity_raw=drop.rarity,
            is_nothing=True,
            rolls=drop.rolls,
            roll_group=drop.roll_group,
        )

    if not wikitext.has_known_drop_rate(drop.rarity):
        return None

    item_id = items.resolve(drop.name)
    if item_id is None:
        return None

    entry = ResolvedEntry(
        item_id=item_id,
        name=drop.name,
        quantity=drop.quantity,
        subsection=drop.subsection,
        rolls=drop.rolls,
        rarity_raw=drop.rarity,
        assumed_rarity=drop.assumed_rarity,
        is_noted=drop.is_noted,
        clue_scroll_box=drop.clue_scroll_box,
        notes=list(drop.notes),
        quantity_condition=drop.quantity_condition,
        bundle_ref=drop.bundle_ref,
        bundle_eligibility=list(drop.bundle_eligibility),
        group_key=drop.group_key,
        group_access_numerator=drop.group_access_numerator,
        group_access_denominator=drop.group_access_denominator,
        group_weight_numerator=drop.group_weight_numerator,
        group_weight_denominator=drop.group_weight_denominator,
        roll_group=drop.roll_group,
    )

    if drop.section == SECTION_GUARANTEED:
        return entry
    if drop.section == SECTION_MAIN:
        rate = wikitext.parse_main_rarity(drop.rarity)
        if rate is None:
            return None
        entry.weight, entry.roll_denominator = rate
        return entry

    # Tertiary
    if wikitext.is_brimstone_rarity(drop.rarity):
        entry.brimstone_combat_roll = True
        entry.brimstone_konar_bonus = wikitext.has_brimstone_konar_bonus(drop.rarity)
        return entry
    rate = wikitext.parse_tertiary_rarity(drop.rarity)
    if rate is None:
        return None
    entry.weight, entry.out_of = rate
    return entry


def _comes_with_each(first: ResolvedEntry, partners: List[ResolvedEntry]) -> bool:
    """Whether the first row's rate is exactly the sum of its partners' rates."""
    rows = [first, *partners]
    stated = [SOURCE_RATE.fullmatch(row.rarity_raw or "") for row in rows]
    if not all(stated) or any(
        row.is_nothing
        or row.rolls != first.rolls
        or row.roll_denominator != first.roll_denominator
        or row.bundle_eligibility != first.bundle_eligibility
        or row.quantity_condition
        for row in rows
    ):
        return False
    if (
        wikitext.parse_quantity_alternatives(first.quantity) is not None
        or _parse_quantity(first.quantity) is None
    ):
        return False
    rates = [Fraction(match[1]) / int(match[2]) for match in stated]
    return rates[0] == sum(rates[1:])


def _bundle_dropped_together(main: List[ResolvedEntry]) -> List[ResolvedEntry]:
    """Merge adjacent main-table rows the wiki footnotes as dropped together.

    Two adjacent rows in one subsection, sharing the footnote and the same rate,
    become one slot: the second row moves into the first row's ``bonus_drops``.
    When the first row's rate is instead the sum of the rows after it ("Rune
    platebody 3/101" with platelegs or plateskirt at 1.5/101 each), it comes with
    every one of them: each of those rows is a slot and the first row is its
    bonus drop. Any other shape (a lone row whose partner did not resolve, rates
    that do not add up) is left as separate slots, because the source then does
    not establish one slot.
    """
    bundled: List[ResolvedEntry] = []
    index = 0
    while index < len(main):
        entry = main[index]
        run = [entry]
        if entry.bundle_ref:
            while index + len(run) < len(main):
                candidate = main[index + len(run)]
                if (
                    candidate.bundle_ref != entry.bundle_ref
                    or candidate.subsection != entry.subsection
                ):
                    break
                run.append(candidate)
        first, partners = run[0], run[1:]
        if (
            len(partners) == 1
            and not first.is_nothing
            and not partners[0].is_nothing
            and (first.weight, first.roll_denominator)
            == (partners[0].weight, partners[0].roll_denominator)
            and first.bundle_eligibility == partners[0].bundle_eligibility
            and first.quantity_condition == partners[0].quantity_condition
            and wikitext.parse_quantity_alternatives(partners[0].quantity) is None
            and _parse_quantity(partners[0].quantity) is not None
        ):
            first.bonus_drops.append(partners[0])
            bundled.append(first)
        elif (
            len(partners) > 1
            and entry.bundle_ref.startswith("section:")
            and len({(row.weight, row.roll_denominator) for row in run}) == 1
        ):
            # The sentence above a table counts its rows ("All three items drop
            # together."); a footnote's third row may be an alternative.
            first.bonus_drops.extend(partners)
            bundled.append(first)
        elif len(partners) > 1 and _comes_with_each(first, partners):
            for partner in partners:
                partner.bonus_drops.append(first)
                bundled.append(partner)
        else:
            if len(partners) > 1:
                logger.warning(
                    "Footnote %r joins %d rows; left as separate slots",
                    entry.bundle_ref,
                    len(run),
                )
            bundled.extend(run)
        index += len(run)
    return bundled


def _finalize_main_rolls(
    main: List[ResolvedEntry], subtable_accesses: List[wikitext.ParsedSubtableAccess]
) -> Tuple[List[ResolvedEntry], Optional[int], List[SeparateRoll]]:
    """Split main-table drops into the shared pool and their own separate rolls.

    Drops are written against whatever denominator the wiki used, so the most
    populated denominator becomes the table's pool and everything else becomes
    an independent roll.

    :param main: Resolved main-table entries.
    :param subtable_accesses: Shared table accesses on the same table.
    :return: A (pool entries, pool denominator, separate rolls) tuple.
    """
    if not main:
        return [], (subtable_accesses[0].denominator if subtable_accesses else None), []

    default_denominator = subtable_accesses[0].denominator if subtable_accesses else 128
    by_denominator: Dict[int, List[ResolvedEntry]] = {}
    for entry in main:
        denominator = entry.roll_denominator or default_denominator
        by_denominator.setdefault(denominator, []).append(entry)

    primary = max(
        by_denominator.items(),
        key=lambda item: (
            len(item[1]),
            sum(entry.weight or 0 for entry in item[1]),
            -item[0],
        ),
    )[0]

    separate_rolls = []
    for denominator, entries in by_denominator.items():
        if denominator == primary:
            continue
        by_subsection: Dict[str, Dict[int, List[ResolvedEntry]]] = {}
        for entry in entries:
            subsection = entry.subsection or "Other"
            by_subsection.setdefault(subsection, {}).setdefault(
                entry.weight or 1, []
            ).append(entry)
        for subsection, by_weight in by_subsection.items():
            for weight, weight_entries in by_weight.items():
                separate_rolls.append(
                    SeparateRoll(subsection, weight, denominator, weight_entries)
                )

    return by_denominator[primary], primary, separate_rolls


def _build_conditional_groups(
    main: List[ResolvedEntry],
) -> Tuple[List[ResolvedEntry], List[ConditionalGroup]]:
    """Split weighted-access groups out of the main table.

    The group's DropLine rates are the effective rates; its exported weight/out_of
    become the conditional weights, and the access chance lives beside them.
    """
    grouped: Dict[Tuple[str, int, int], List[ResolvedEntry]] = {}
    remaining = []
    for entry in main:
        if (
            entry.group_access_denominator > 0
            and entry.group_access_numerator > 0
            and entry.group_weight_numerator > 0
            and entry.group_weight_denominator > 0
        ):
            key = (
                entry.group_key,
                entry.group_access_numerator,
                entry.group_access_denominator,
            )
            grouped.setdefault(key, []).append(entry)
        else:
            remaining.append(entry)

    groups = []
    for (key, access_numerator, access_denominator), entries in grouped.items():
        denominator = 1
        for entry in entries:
            a, b = denominator, entry.group_weight_denominator
            denominator = a * b // gcd(a, b)
        normalized = []
        for entry in entries:
            weight = entry.group_weight_numerator * (
                denominator // entry.group_weight_denominator
            )
            normalized.append(
                replace(
                    entry,
                    group_weight_numerator=weight,
                    group_weight_denominator=denominator,
                )
            )
        if sum(entry.group_weight_numerator for entry in normalized) != denominator:
            raise ValueError(
                f"Conditional group {key} weights do not fill their denominator"
            )
        groups.append(
            ConditionalGroup(
                key=key,
                subsection=normalized[0].subsection or key,
                access_numerator=access_numerator,
                access_denominator=access_denominator,
                entries=normalized,
            )
        )
    return remaining, groups


def _scale_pool_rates(
    entries: List[ResolvedEntry], rates: List[Fraction]
) -> Tuple[List[ResolvedEntry], int]:
    denominator = 1
    for rate in rates:
        denominator = (
            denominator * rate.denominator // gcd(denominator, rate.denominator)
        )
    return [
        replace(
            entry,
            weight=rate.numerator * (denominator // rate.denominator),
            roll_denominator=denominator,
            out_of=denominator,
        )
        for entry, rate in zip(entries, rates)
    ], denominator


def _build_independent_rolls(
    main: List[ResolvedEntry],
) -> Tuple[List[ResolvedEntry], List[SeparateRoll]]:
    grouped: Dict[str, List[ResolvedEntry]] = {}
    remaining = []
    for entry in main:
        if entry.roll_group:
            grouped.setdefault(entry.roll_group, []).append(entry)
        else:
            remaining.append(entry)

    rolls = []
    for name, entries in grouped.items():
        rates = [Fraction(entry.rarity_raw) for entry in entries]
        if not 0 < sum(rates) <= 1:
            raise ValueError(f"Invalid included drop group probability: {name}")
        # Each weight is its unconditional chance. Unused slots in the group's
        # shared denominator are misses, with a separate roll on the main pool.
        normalized, denominator = _scale_pool_rates(entries, rates)
        rolls.append(
            SeparateRoll(
                normalized[0].subsection,
                sum(entry.weight for entry in normalized),
                denominator,
                normalized,
            )
        )
    return remaining, rolls


def _build_tertiary_pools(
    tertiary: List[ResolvedEntry],
) -> Tuple[List[ResolvedEntry], List[Dict]]:
    """Export the rows of an exclusive pool as one group: at most one of them drops."""
    pools: Dict[str, List[ResolvedEntry]] = {}
    remaining = []
    for entry in tertiary:
        if entry.roll_group:
            pools.setdefault(entry.roll_group, []).append(entry)
        else:
            remaining.append(entry)

    groups = []
    for name, entries in pools.items():
        # Each row's rate is its unconditional chance; together they are the access chance.
        rates = [Fraction(entry.rarity_raw) for entry in entries]
        access = sum(rates, Fraction(0))
        if not 0 < access <= 1:
            raise ValueError(f"Invalid exclusive tertiary pool probability: {name}")
        normalized, denominator = _scale_pool_rates(entries, rates)
        groups.append(
            {
                "type": "exclusive",
                "source_access": {
                    "weight": access.numerator,
                    "out_of": access.denominator,
                },
                "entries": [
                    _entry_json(replace(entry, roll_group=""), out_of=denominator)
                    for entry in normalized
                ],
            }
        )
    return remaining, groups


def stacked_assumed_rolls(separate_rolls: List[SeparateRoll]) -> List[SeparateRoll]:
    """Separate rolls made of several rows the wiki gives no rate for.

    A row with only a word rarity ("Common") takes an assumed denominator, which
    rarely matches the table's own, so it becomes an independent roll; several in
    one section all roll each kill. A goblin page cached mid-edit listed three
    energy potions as "Common" and they dropped on a third of kills (live, they
    are 3/128 each in the main pool). Each of these is worth checking against
    the current page.

    :param separate_rolls: A table's separate rolls.
    :return: Those with two or more entries, all of assumed rarity.
    """
    return [
        roll
        for roll in separate_rolls
        if len(roll.entries) > 1 and all(entry.assumed_rarity for entry in roll.entries)
    ]


def _exclusive_source_pool(
    pool: List[ResolvedEntry],
    subtable_accesses: List[wikitext.ParsedSubtableAccess],
    source: str,
    unresolved: List[str],
) -> Tuple[List[ResolvedEntry], int, List[wikitext.ParsedSubtableAccess]]:
    """Flatten one source-stated exclusive loot pool without rounding its rates.

    GWDRDT replaces normal loot; uniques with different denominators still
    occupy that same pool. Its inclusive coin row is the residual after all
    other exact outcomes, not after discarding uniques into independent rolls.
    """
    if unresolved:
        raise ValueError(
            f"{source}: unresolved exclusive-pool rows: {', '.join(unresolved)}"
        )
    footnoted = [
        entry
        for entry in pool
        if entry.name == "Coins"
        and any(COIN_REMAINDER_NOTE.search(note) for note in entry.notes)
    ]
    if len(footnoted) != 1:
        raise ValueError(f"{source}: expected one source-stated inclusive coin row")
    coins = footnoted[0]

    def exact_rate(entry: ResolvedEntry) -> Fraction:
        match = re.fullmatch(r"(\d+(?:\.\d+)?)/(\d+(?:\.\d+)?)", entry.rarity_raw)
        if not match or entry.assumed_rarity or Fraction(match.group(2)) == 0:
            raise ValueError(
                f"{source}: unsupported source rate for {entry.name}: {entry.rarity_raw}"
            )
        rate = Fraction(match.group(1)) / Fraction(match.group(2))
        if not 0 <= rate <= 1:
            raise ValueError(
                f"{source}: invalid source rate for {entry.name}: {entry.rarity_raw}"
            )
        return rate

    rates = [exact_rate(entry) if entry is not coins else None for entry in pool]
    access_rates = [Fraction(a.numerator, a.denominator) for a in subtable_accesses]
    remainder = (
        1
        - sum((rate for rate in rates if rate is not None), Fraction(0))
        - sum(access_rates, Fraction(0))
    )
    if not 0 < remainder <= exact_rate(coins):
        raise ValueError(
            f"{source}: coin remainder {remainder} conflicts with inclusive source rate {coins.rarity_raw}"
        )
    rates[pool.index(coins)] = remainder
    pool_size = 1
    for rate in rates + access_rates:
        pool_size = pool_size * rate.denominator // gcd(pool_size, rate.denominator)
    entries = [
        replace(
            entry,
            weight=rate.numerator * (pool_size // rate.denominator),
            out_of=pool_size,
            roll_denominator=pool_size,
            published_rarity=entry.rarity_raw,
            weight_basis="remainder" if entry is coins else "",
        )
        for entry, rate in zip(pool, rates)
    ]
    accesses = [
        replace(
            access,
            numerator=rate.numerator * (pool_size // rate.denominator),
            denominator=pool_size,
        )
        for access, rate in zip(subtable_accesses, access_rates)
    ]
    return entries, pool_size, accesses


# Reviewed tables whose finer-denominator unique rows share the main roll. The
# Zarosian spiritual mage page states "There is a 1 in 128 chance of hitting the
# unique drop table." over its five 1/640 Ancient ceremonial rows, and its herbs
# are 3.125/2.5/2.5/8.875 over 128, which only leave that slot free unrounded.
# The spiritual ranger lists the same five rows, and its other rows leave exactly
# that 1/128 slot. The spiritual warrior's published rows already come to 130/128
# without the robes, so no exact pool can be read from it; it is not listed.
# The frigatebird's seeds and frags are stated over 500 and everything else over 50:
# together they are exactly one roll, its bird nests on 40 of the 500 slots.
# The spined and vampyre krakens' three hardwood seeds, 20/2180 and 20/2400 together,
# are the one slot of 109 and of 120 that their other rows leave free.
# Other tables with the same shape (Blood Reaver, Cerberus, the God Wars
# minions...) are not reviewed here and keep the usual handling.
REVIEWED_SOURCE_POOLS = {
    ("Frigatebird", ""),
    ("Spined_kraken", ""),
    ("Spiritual_mage", "Zaros"),
    ("Spiritual_ranger", "Zaros"),
    ("Vampyre_kraken", ""),
}

SOURCE_RATE = re.compile(r"\s*(\d+(?:\.\d+)?)\s*/\s*([1-9]\d*)\s*")


def _exact_decimal_pool(
    entries: List[ResolvedEntry], pool_size: int
) -> Tuple[List[ResolvedEntry], int]:
    """State a main pool's published decimal rates in whole slots of a larger pool.

    Rounded, a drake's 1.5/93 raw shark would be 2/93, and the nechryael's and
    Zulrah's two half slots would take one slot more than their pages have. The pool
    is left alone when no row is a decimal, or when a rate is not over the pool.
    """
    rates = []
    for entry in entries:
        match = SOURCE_RATE.fullmatch(entry.rarity_raw or "")
        if not match or int(match[2]) != pool_size:
            return entries, pool_size
        rate = Fraction(match[1])
        if abs(rate - (entry.weight or 0)) >= 1:
            return entries, pool_size
        rates.append(rate)
    if all(rate.denominator == 1 for rate in rates):
        return entries, pool_size
    scale = 1
    for rate in rates:
        scale = scale * rate.denominator // gcd(scale, rate.denominator)
    size = pool_size * scale
    scaled = [
        replace(
            entry,
            weight=int(rate * scale),
            out_of=size,
            roll_denominator=size,
            published_rarity=entry.rarity_raw,
        )
        for entry, rate in zip(entries, rates)
    ]
    return scaled, size


def _source_exact_pool(
    main: List[ResolvedEntry],
    subtable_accesses: List[wikitext.ParsedSubtableAccess],
    source: str = "",
) -> Tuple[List[ResolvedEntry], int, List[wikitext.ParsedSubtableAccess]]:
    """Keep a main table's published rates exact when they fill its pool exactly.

    Rounding a decimal rate ("3.125/128") to a whole weight, or splitting rows
    stated on a finer denominator ("1/640" each for five pieces that share one
    1/128 unique slot) into separate rolls, breaks a pool whose published rates
    add up to exactly one roll. When every row has an explicit rate, every
    off-pool row group (one per subsection) adds up to whole slots of the pool,
    and the rows and shared-table accesses together come to exactly 1, the pool
    is scaled to the least common denominator instead: all rows, the unique
    pieces included, stay on the one main roll at their published rates.

    Anything else (assumed rates, multiple rolls, an independent separate roll,
    a pool that does not sum to 1) returns None and keeps the usual handling.
    Only tables in ``REVIEWED_SOURCE_POOLS`` are read this way; for those, a
    source that no longer fits raises instead of silently falling back.

    :param main: Resolved main-table entries.
    :param subtable_accesses: Shared table accesses on the same table.
    :param source: The reviewed table's name, for the error message.
    :return: (pool entries, pool size, scaled accesses), or None.
    """
    pool = _exact_pool_from_rates(main, subtable_accesses)
    if pool is None:
        raise ValueError(f"{source}: reviewed source pool no longer fits its rates")
    return pool


def _exact_pool_from_rates(
    main: List[ResolvedEntry],
    subtable_accesses: List[wikitext.ParsedSubtableAccess],
) -> Optional[Tuple[List[ResolvedEntry], int, List[wikitext.ParsedSubtableAccess]]]:
    if not main or any(
        entry.assumed_rarity or entry.rolls != 1 or entry.roll_group for entry in main
    ):
        return None
    if any(access.rolls != 1 for access in subtable_accesses):
        return None
    rates = []
    stated = []
    for entry in main:
        match = SOURCE_RATE.fullmatch(entry.rarity_raw or "")
        if not match:
            return None
        rates.append(Fraction(match.group(1)) / int(match.group(2)))
        stated.append(int(match.group(2)))
    counts: Dict[int, List[int]] = {}
    for index, denominator in enumerate(stated):
        counts.setdefault(denominator, []).append(index)
    primary = max(
        counts.items(),
        key=lambda item: (
            len(item[1]),
            sum(main[index].weight or 0 for index in item[1]),
            -item[0],
        ),
    )[0]
    off_pool: Dict[str, Fraction] = {}
    # A denominator that divides the pool's own already lands on whole slots.
    coarser = False
    for entry, rate, denominator in zip(main, rates, stated):
        if denominator != primary and primary % denominator == 0:
            coarser = True
        elif denominator != primary:
            if denominator % primary:
                return None
            key = entry.subsection or "Other"
            off_pool[key] = off_pool.get(key, Fraction(0)) + rate
    # Only rows on another denominator that fill whole pool slots mark a source
    # pool; decimal rates alone are left to the usual handling.
    if not (off_pool or coarser) or any(
        (total * primary).denominator != 1 for total in off_pool.values()
    ):
        return None
    access_rates = [Fraction(a.numerator, a.denominator) for a in subtable_accesses]
    if sum(rates, Fraction(0)) + sum(access_rates, Fraction(0)) != 1:
        return None
    pool_size = 1
    for rate in rates + access_rates:
        pool_size = pool_size * rate.denominator // gcd(pool_size, rate.denominator)
    entries = [
        replace(
            entry,
            weight=rate.numerator * (pool_size // rate.denominator),
            out_of=pool_size,
            roll_denominator=pool_size,
            published_rarity=entry.rarity_raw,
        )
        for entry, rate in zip(main, rates)
    ]
    accesses = [
        replace(
            access,
            numerator=rate.numerator * (pool_size // rate.denominator),
            denominator=pool_size,
        )
        for access, rate in zip(subtable_accesses, access_rates)
    ]
    return entries, pool_size, accesses


def _align_accesses(
    entries: List[ResolvedEntry],
    pool_size: int,
    subtable_accesses: List[wikitext.ParsedSubtableAccess],
) -> Tuple[List[ResolvedEntry], int, List[wikitext.ParsedSubtableAccess]]:
    """State shared-table accesses in the slots of the pool they are rolled on.

    A page may write an access over another number than its rows: the bloodveld's
    gem table is 1/32 beside rows over 128. A shared-table row is always one
    outcome of the main roll, so its numerator only means something in the pool's
    own slots (4 of 128, not 1). The pool grows when a rate is no whole slot of it.
    An access of 1/1 is a guaranteed roll outside the pool.
    """
    rates = [
        Fraction(access.numerator, access.denominator) * pool_size
        for access in subtable_accesses
    ]
    scale = 1
    for rate in rates:
        scale = scale * rate.denominator // gcd(scale, rate.denominator)
    accesses = [
        (
            access
            if access.numerator == access.denominator
            else replace(
                access, numerator=int(rate * scale), denominator=pool_size * scale
            )
        )
        for access, rate in zip(subtable_accesses, rates)
    ]
    if scale > 1:
        entries = [
            replace(
                entry,
                weight=(entry.weight or 0) * scale,
                roll_denominator=pool_size * scale,
                published_rarity=entry.rarity_raw,
            )
            for entry in entries
        ]
    return entries, pool_size * scale, accesses


# "There is a 4/128 chance to drop by themselves, plus a 10/128 chance to drop together
# with a herb." and "There is a 10/128 chance of steel arrows dropping alone, and a
# 10/128 chance of steel arrows dropping with the seed drop table."
DROPS_WITH_SHARED_TABLE = re.compile(
    r"There is a (\d+)/(\d+) chance (?:to drop by themselves, plus|of .+ dropping alone, and)"
    r" a (\d+)/(\d+) chance (?:to drop together with a|of .+ dropping with the)"
    r" (herb|seed)(?: drop table)?\.",
    re.I,
)


def _move_shared_table_partners(
    main: List[ResolvedEntry],
    subtable_accesses: List[wikitext.ParsedSubtableAccess],
) -> Tuple[List[ResolvedEntry], List[wikitext.ParsedSubtableAccess]]:
    """Put a row that also comes with a shared table's roll on that roll.

    The row's published rate counts both ways of getting it, so as one slot it
    takes the shared table's slots a second time. It keeps the slots it has alone
    and becomes a bonus drop of the shared-table row.
    """
    accesses = list(subtable_accesses)
    entries = []
    for entry in main:
        match = next(
            filter(None, map(DROPS_WITH_SHARED_TABLE.fullmatch, entry.notes)), None
        )
        if match:
            alone, pool, together, other_pool = map(int, match.groups()[:4])
            index = next(
                (
                    i
                    for i, access in enumerate(accesses)
                    if access.table_key == match[5].lower()
                    and (access.numerator, access.denominator) == (together, pool)
                ),
                None,
            )
            if (
                index is not None
                and pool == other_pool == entry.roll_denominator
                and alone + together == entry.weight
            ):
                accesses[index] = replace(
                    accesses[index], bonus_drops=[*accesses[index].bonus_drops, entry]
                )
                entry = replace(entry, weight=alone, published_rarity=entry.rarity_raw)
            else:
                logger.warning(
                    "%s: %r fits no shared-table roll; left as its own slots",
                    entry.name,
                    match[0],
                )
        entries.append(entry)
    return entries, accesses


QUEST_GATE = re.compile(
    r"Quest requirement: WikiQuestDropRequirement\(questKey=([^,]+),"
    r" mode=Requires(NotCompleted|Completed)\)"
)
PLACE = r"((?:[A-Z][\w']*)(?: (?:of |the )?[A-Z][\w']*)*)"
ONLY_IN_PLACE = re.compile(
    r"\bonly dropped (?:in|by [^.,]*?\b(not )?(?:found )?(?:on|in|within)) (?:the )?"
    + PLACE.replace("[A-Z]", "(?-i:[A-Z])"),
    re.I,
)
NOT_IN_PLACE = re.compile(
    r"\b(?:(?:is|are|do|does) )?not drop(?:ped)? in (?:the )?"
    + PLACE.replace("[A-Z]", "(?-i:[A-Z])"),
    re.I,
)
SPEAR_OR_HASTA = re.compile(
    r"Players who have not completed Barbarian training will receive the spear"
    r" instead of the hasta\.",
    re.I,
)


def _slot_conditions(
    entry: ResolvedEntry,
) -> Tuple[Dict[str, bool], Set[str], Set[str]]:
    """What must hold for a row to drop: player states, its places and barred places."""
    states: Dict[str, bool] = {}
    only: Set[str] = set()
    never: Set[str] = set()
    for note in entry.notes:
        gate = QUEST_GATE.fullmatch(note)
        if gate:
            states[gate[1]] = gate[2] == "Completed"
        elif SPEAR_OR_HASTA.fullmatch(note):
            if re.search(r"\b(?:hasta|spear)$", entry.name, re.I):
                states["barbarian training"] = entry.name.lower().endswith("hasta")
        elif match := NOT_IN_PLACE.search(note):
            never.add(match[1])
        elif match := ONLY_IN_PLACE.search(note):
            (never if match[1] else only).add(match[2])
    return states, only, never


def _slots_in_use(
    entries: List[ResolvedEntry],
    subtable_accesses: List[wikitext.ParsedSubtableAccess],
) -> int:
    """The most pool slots one kill can have in use.

    Rows that no single kill can have side by side share their slots: 2,200 coins
    before Monkey Madness II and dragon javelin tips after it, the spear before
    Barbarian Training and the hasta after it, the Forgotten Cemetery's fishing bait
    and the coins of every other ankou. The consumer leaves out the rows whose
    condition does not hold; adding them all up would make every other row rarer.
    """
    rows = [(entry.weight or 0, *_slot_conditions(entry)) for entry in entries]
    names = sorted({name for _, states, _, _ in rows for name in states})
    places = [None, *sorted({p for _, _, only, never in rows for p in only | never})]
    shared = sum(
        access.numerator
        for access in subtable_accesses
        if access.numerator != access.denominator
    )
    return shared + max(
        sum(
            weight
            for weight, states, only, never in rows
            if all(held[name] == wanted for name, wanted in states.items())
            and (not only or place in only)
            and place not in never
        )
        for values in product((False, True), repeat=len(names))
        for held in [dict(zip(names, values))]
        for place in places
    )


def _fill_south_west_tile_slots(
    entries: List[ResolvedEntry],
    main_max_roll: Optional[int],
    accesses: List[wikitext.ParsedSubtableAccess],
    south_west_tile: List[wikitext.ParsedSubtableAccess],
    where: str,
) -> Tuple[List[ResolvedEntry], ResolvedEntry]:
    """Give an ordinary kill's empty slots to the row that stands in for the tile's tables.

    :return: The main rows, and the row the tile's tables take their slots from.
    """
    stand_in = next(
        (e for e in entries if (e.name, e.quantity) == SOUTH_WEST_TILE_STAND_IN), None
    )
    if stand_in is None or any(a.denominator != main_max_roll for a in south_west_tile):
        raise ValueError(f"{where}: nothing stands in for the south-west tile's tables")
    empty = main_max_roll - _slots_in_use(entries, accesses)
    if empty:
        filled = replace(
            stand_in,
            weight=stand_in.weight + empty,
            published_rarity=stand_in.rarity_raw,
            weight_basis="remainder",
        )
        entries = [filled if entry is stand_in else entry for entry in entries]
        stand_in = filled
    if stand_in.weight < sum(access.numerator for access in south_west_tile):
        raise ValueError(f"{where}: the south-west tile's tables do not fit their row")
    return entries, stand_in


CHANCE_PAIR = re.compile(
    r"There is a chance players will receive an? (.+?) together with an? (.+?)\.?", re.I
)


def _join_pair_over_one_roll(
    entries: List[ResolvedEntry],
    pool_size: int,
    subtable_accesses: List[wikitext.ParsedSubtableAccess],
) -> List[ResolvedEntry]:
    """Make a pair of rows one outcome when the page's rates leave no other reading.

    "There is a chance players will receive a rune battleaxe together with a shark"
    does not say how often. The mithril dragon has each at 4/128 and all rows come to
    132/128, so at least four slots hold both, and neither row has more than four.
    """
    over = _slots_in_use(entries, subtable_accesses) - pool_size
    for note in dict.fromkeys(note for entry in entries for note in entry.notes):
        match = CHANCE_PAIR.fullmatch(note)
        if not match:
            continue
        pair = [entry for entry in entries if note in entry.notes]
        names = sorted(entry.name.lower() for entry in pair)
        if names == sorted(name.lower() for name in match.groups()) and (
            pair[0].weight == pair[1].weight == over
        ):
            first, second = pair
            return [
                (
                    replace(entry, bonus_drops=[*entry.bonus_drops, second])
                    if entry is first
                    else entry
                )
                for entry in entries
                if entry is not second
            ]
    return entries


def _apply_currency_replacements(
    entries: List[ResolvedEntry],
) -> List[ResolvedEntry]:
    """Use the same pool slots for coins and source-stated location replacements."""
    replacements = []
    for index, entry in enumerate(entries):
        for note in entry.notes:
            match = wikitext.COIN_REPLACEMENT_NOTE.fullmatch(note)
            if match:
                replacements.append((index, match[1]))
                break
    if not replacements:
        return entries

    entries = list(entries)
    replaced = set()
    for index, place in replacements:
        entry = entries[index]
        matches = [
            i
            for i, coin in enumerate(entries)
            if coin.name == "Coins"
            and coin.quantity == entry.quantity
            and coin.roll_denominator == entry.roll_denominator
        ]
        if len(matches) != 1 or matches[0] in replaced:
            raise ValueError(
                f"Ambiguous coin replacement: {entry.name} x {entry.quantity}"
            )
        coin_index = matches[0]
        coin = entries[coin_index]
        replaced.add(coin_index)
        entries[coin_index] = replace(
            coin,
            notes=[*coin.notes, f"Only dropped by monsters not on {place}."],
        )
        # A substitution uses the corresponding members-world coin slot.
        # Retain the published replacement rarity if the two source rows differ.
        entries[index] = replace(
            entry,
            weight=coin.weight,
            published_rarity=entry.rarity_raw if entry.weight != coin.weight else "",
        )
    return entries


# The Forthos Dungeon's tattered pages: each of the three rows carries "The drop rate
# to receive any tattered page is 1/25. When rolled, the player will receive the page
# they have the fewest of." The rows share that one access; left as three tertiary
# rows they roll three times as often.
SHARED_PAGE_NOTE = re.compile(
    r"drop rate to receive any (?:tattered )?page is 1/(\d+)", re.IGNORECASE
)


def _build_shared_page_group(
    rows: List[ResolvedEntry],
) -> Tuple[List[Dict], List[ResolvedEntry]]:
    """Move the tertiary rows that share one access into an exclusive group."""
    shared: List[ResolvedEntry] = []
    denominators = set()
    for row in rows:
        # Baby red dragon's grubby key cites the same note; the access is the pages' only.
        if not row.name.endswith(" page"):
            continue
        match = next(filter(None, map(SHARED_PAGE_NOTE.search, row.notes)), None)
        if match:
            shared.append(row)
            denominators.add(int(match.group(1)))
    if not shared:
        return [], rows
    if len(shared) < 2 or len(denominators) != 1:
        raise ValueError("Unsupported shared page access")
    denominator = denominators.pop()
    if any((row.weight or 1, row.out_of) != (1, denominator) for row in shared):
        raise ValueError("Page rows disagree with their shared access")
    group = {
        "type": "exclusive",
        "source_access": {"weight": 1, "out_of": denominator},
        "entries": [
            _entry_json(replace(row, weight=1), out_of=denominator * len(shared))
            for row in shared
        ],
    }
    return [group], [row for row in rows if row not in shared]


def build_table_spec(
    wiki_page: str, table: ParsedDropTable, items: ItemIdLookup
) -> DropTableSpec:
    """Resolve a parsed drop table into an exportable spec.

    :param wiki_page: Underscored wiki page key the table came from.
    :param table: The parsed table.
    :param items: Item ID lookup.
    :return: The resolved :class:`DropTableSpec`.
    """
    guaranteed: List[ResolvedEntry] = []
    main: List[ResolvedEntry] = []
    tertiary: List[ResolvedEntry] = []
    unresolved: List[str] = []
    unresolved_pool: List[str] = []

    # Keep adjacency and run size from source rows, before unresolved items
    # disappear. Distinct runs of one footnote stay distinct.
    source_pairs = {}
    run_sizes = {}
    for (ref, subsection), run in groupby(
        enumerate(table.drops), key=lambda row: (row[1].bundle_ref, row[1].subsection)
    ):
        rows = list(run)
        if ref and len(rows) >= 2:
            for _, source_drop in rows:
                source_pairs[id(source_drop)] = f"{ref}:{rows[0][0]}"
            run_sizes[f"{ref}:{rows[0][0]}"] = len(rows)

    for drop in table.drops:
        entry = _resolve_entry(drop, items)
        if entry is None:
            if drop.section == SECTION_MAIN:
                unresolved_pool.append(f"{drop.name} ({drop.rarity})")
            if not drop.is_nothing and wikitext.has_known_drop_rate(drop.rarity):
                unresolved.append(drop.name)
            continue
        entry.bundle_ref = source_pairs.get(id(drop), "")
        if drop.section == SECTION_GUARANTEED:
            guaranteed.append(entry)
        elif drop.section == SECTION_TERTIARY:
            tertiary.append(entry)
        else:
            main.append(entry)

    # A longer run that lost a row no longer states which rows come together.
    resolved_sizes = Counter(entry.bundle_ref for entry in main)
    for entry in main:
        if run_sizes.get(entry.bundle_ref, 0) > resolved_sizes[entry.bundle_ref]:
            entry.bundle_ref = ""
    main = _bundle_dropped_together(main)

    reward_chain = None
    tertiary_groups = []
    if table.reward_policy and table.reward_policy["kind"] == "unique_chain":
        from scripts.drops.reward_chain import build_unique_chain

        # The chain keeps no state; its domain is the table's own id, so a consumer registers it per table.
        reward_chain, main = build_unique_chain(
            table.reward_policy,
            main,
            _entry_json,
            _bonus_drop_json,
            _table_id(wiki_page, table.table_name, table.drop_variant),
        )
    elif table.reward_policy:
        from scripts.drops.reward_chain import build_reward_chain, build_clue_group

        reward_chain, main = build_reward_chain(
            table.reward_policy, main, items, _entry_json, _bonus_drop_json
        )
        tertiary_groups, tertiary = build_clue_group(
            table.reward_policy, tertiary, _entry_json
        )
    tertiary, pool_groups = _build_tertiary_pools(tertiary)
    page_groups, tertiary = _build_shared_page_group(tertiary)
    tertiary_groups = [*tertiary_groups, *pool_groups, *page_groups]

    standard_main, independent_rolls = _build_independent_rolls(main)
    standard_main, conditional_groups = _build_conditional_groups(standard_main)

    pre_roll_drops = []
    standard_main_filtered = []
    for entry in standard_main:
        if entry.subsection.lower() == PRE_ROLL_SUBSECTION.lower():
            pre_roll_drops.append(entry)
        else:
            standard_main_filtered.append(entry)
    standard_main = standard_main_filtered

    pre_roll, _, pre_roll_separate = _finalize_main_rolls(pre_roll_drops, [])
    south_west_tile = [a for a in table.subtable_accesses if a.south_west_tile]
    standard_main, accesses = _move_shared_table_partners(
        standard_main, [a for a in table.subtable_accesses if not a.south_west_tile]
    )
    if table.exact_main_pool:
        if unresolved_pool:
            raise ValueError(
                f"{wiki_page}: unresolved included pool rows: {unresolved_pool}"
            )
        rates = [Fraction(entry.rarity_raw) for entry in standard_main]
        if accesses or not 0 < sum(rates, Fraction(0)) <= 1:
            raise ValueError(f"{wiki_page}: included main pool does not sum to one")
        main_entries, main_max_roll = _scale_pool_rates(standard_main, rates)
        unused = main_max_roll - sum(entry.weight for entry in main_entries)
        if unused:
            # Unoccupied source slots are no-drop outcomes, not extra item rolls.
            main_entries.append(
                ResolvedEntry(
                    item_id=None,
                    name="Nothing",
                    quantity="1",
                    weight=unused,
                    out_of=main_max_roll,
                    roll_denominator=main_max_roll,
                    is_nothing=True,
                )
            )
        separate_rolls = []
    elif {"gwdRareDrop", "gwdGem"}.issubset(a.table_key for a in accesses):
        main_entries, main_max_roll, accesses = _exclusive_source_pool(
            standard_main, accesses, wiki_page, unresolved_pool
        )
        separate_rolls = []
    elif (wiki_page, table.drop_variant) in REVIEWED_SOURCE_POOLS:
        main_entries, main_max_roll, accesses = _source_exact_pool(
            standard_main, accesses, f"{wiki_page} ({table.drop_variant})"
        )
        separate_rolls = []
    else:
        main_entries, main_max_roll, separate_rolls = _finalize_main_rolls(
            standard_main, accesses
        )
        # When an access is over another number than the rows and every published rate
        # together is exactly one roll, all of it is that roll (the rays' seeds and
        # frags over 2980 beside 149); otherwise only the accesses are known to belong
        # to the rows' pool.
        exact = any(
            access.denominator not in (main_max_roll, access.numerator)
            for access in accesses
        ) and _exact_pool_from_rates(standard_main, accesses)
        if exact:
            main_entries, main_max_roll, accesses = exact
            separate_rolls = []
        elif main_max_roll is not None:
            main_entries, main_max_roll, accesses = _align_accesses(
                *_exact_decimal_pool(main_entries, main_max_roll), accesses
            )
            main_entries = _join_pair_over_one_roll(
                main_entries, main_max_roll, accesses
            )
        for roll in stacked_assumed_rolls(separate_rolls):
            logger.warning(
                "%s (%s): %d rows with no published rate roll independently at 1/%d each: %s",
                wiki_page,
                table.drop_variant or table.table_name or "Drops",
                len(roll.entries),
                roll.access_denominator,
                ", ".join(entry.name for entry in roll.entries),
            )
    separate_rolls = independent_rolls + separate_rolls
    if main_max_roll is not None:
        main_entries = _apply_currency_replacements(main_entries)
        main_max_roll = max(main_max_roll, _slots_in_use(main_entries, accesses))
    south_west_tile_stand_in = None
    if south_west_tile:
        main_entries, south_west_tile_stand_in = _fill_south_west_tile_slots(
            main_entries, main_max_roll, accesses, south_west_tile, wiki_page
        )

    if reward_chain:
        # The source guarantees resources after failed accesses. Published rates
        # describe relative resource weights; condition this remaining pool on access.
        # A unique chain's page may keep rows of a contract's own table beside it (separate rolls).
        keeps_rolls = table.reward_policy["kind"] == "unique_chain"
        if accesses or (separate_rolls and not keeps_rolls) or not main_entries:
            raise ValueError("Unsupported conditional resource pool")
        main_max_roll = sum(entry.weight for entry in main_entries)
        main_entries = [
            replace(
                entry,
                out_of=main_max_roll,
                published_rarity=entry.rarity_raw,
                weight_basis="conditional_pool",
            )
            for entry in main_entries
        ]

    return DropTableSpec(
        table_id=_table_id(wiki_page, table.table_name, table.drop_variant),
        label=(table.drop_variant or table.table_name or "Drops"),
        table_name=_table_identifier(wiki_page, table.table_name, table.drop_variant),
        wiki_page=display_wiki_page_name(wiki_page),
        npc_ids=table.npc_ids,
        excluded_npc_ids=list(table.excluded_npc_ids),
        guaranteed=guaranteed,
        pre_roll=pre_roll,
        pre_roll_separate=pre_roll_separate,
        conditional_groups=conditional_groups,
        main=main_entries,
        main_max_roll=main_max_roll,
        rolls=table.rolls,
        separate_rolls=separate_rolls,
        subtable_accesses=accesses,
        south_west_tile=south_west_tile,
        south_west_tile_stand_in=south_west_tile_stand_in,
        tertiary=tertiary,
        unresolved_items=list(dict.fromkeys(unresolved)),
        reward_chain=reward_chain,
        tertiary_groups=tertiary_groups,
    )


# ---------------------------------------------------------------------------
# JSON shaping
# ---------------------------------------------------------------------------


def _without_nulls(values: Dict, keep=()) -> Dict:
    return {
        key: value for key, value in values.items() if value is not None or key in keep
    }


def _rarity(weight: Optional[int], out_of: Optional[int]) -> Optional[float]:
    """Chance of a single roll landing on an entry, to seven decimal places."""
    if weight is None or out_of is None or out_of <= 0:
        return None
    return round((weight / out_of) * 10_000_000) / 10_000_000


def _parse_quantity(raw: str) -> Optional[List[int]]:
    """``"1"`` -> [1, 1]; ``"3-5"`` -> [3, 5]; anything else stays raw."""
    # Wiki DropsLine commas separate alternatives, not thousands. Keep those
    # expressions raw rather than inventing a quantity or distribution.
    trimmed = raw.strip()
    if not trimmed:
        return None
    if re.fullmatch(r"\d+", trimmed):
        return [int(trimmed), int(trimmed)]
    match = re.fullmatch(r"(\d+)\s*[-–]\s*(\d+)", trimmed)
    if not match:
        return None
    return [int(match.group(1)), int(match.group(2))]


def _bonus_drop_json(entry: ResolvedEntry) -> Dict:
    """A row dropped together with its slot's first row: item and amount only."""
    alternatives = wikitext.parse_quantity_alternatives(entry.quantity)
    quantity = (
        list(alternatives[0]) if alternatives else _parse_quantity(entry.quantity)
    )
    return _without_nulls(
        {
            "item_id": entry.item_id,
            "name": entry.name,
            "quantity": quantity,
            "quantity_raw": entry.quantity if quantity is None else None,
            "noted": True if entry.is_noted else None,
        }
    )


def _entry_json(
    entry: ResolvedEntry,
    out_of: Optional[int],
    always: bool = False,
    separate: bool = False,
    pre_roll: bool = False,
) -> Optional[Dict]:
    if entry.is_nothing:
        return _without_nulls(
            {
                "nothing": True,
                "weight": entry.weight,
                "out_of": out_of,
                "pre_roll": True if pre_roll else None,
                "separate_roll": True if separate else None,
                "roll_group": entry.roll_group or None,
            }
        )
    if not entry.name:
        return None

    alternatives = wikitext.parse_quantity_alternatives(entry.quantity)
    if alternatives:
        # The first-listed alternative is the source's default; the full list
        # stays beside it so a consumer with the right context can choose.
        quantity: Optional[List[int]] = list(alternatives[0])
        quantity_raw: Optional[str] = entry.quantity
        quantity_alternatives: Optional[List[Dict]] = [
            {"quantity": [low, high]} for low, high in alternatives
        ]
        if entry.quantity_condition:
            for alternative in quantity_alternatives[1:]:
                alternative["condition"] = dict(entry.quantity_condition)
            quantity_selection: Optional[str] = "conditional"
        else:
            quantity_selection = "unknown"
    else:
        quantity = _parse_quantity(entry.quantity)
        quantity_raw = entry.quantity if entry.quantity and quantity is None else None
        quantity_alternatives = None
        quantity_selection = None
    rarity = _rarity(entry.weight if entry.weight is not None else 1, out_of)

    return _without_nulls(
        {
            "item_id": entry.item_id,
            "name": entry.name,
            "quantity": quantity,
            "quantity_raw": quantity_raw,
            "quantity_alternatives": quantity_alternatives,
            "quantity_selection": quantity_selection,
            "always": True if always else None,
            "pre_roll": True if pre_roll else None,
            "separate_roll": True if separate else None,
            "roll_group": entry.roll_group or None,
            "weight": entry.weight,
            "out_of": out_of,
            "rarity": rarity,
            "rarity_raw": (
                entry.rarity_raw if entry.rarity_raw and rarity is None else None
            ),
            "section": entry.subsection or None,
            "noted": True if entry.is_noted else None,
            "clue_scroll_box": True if entry.clue_scroll_box else None,
            "assumed_rarity": True if entry.assumed_rarity else None,
            "weight_basis": entry.weight_basis or None,
            "published_rarity": entry.published_rarity or None,
            "notes": entry.notes or None,
            "bonus_drops": [_bonus_drop_json(bonus) for bonus in entry.bonus_drops]
            or None,
        },
        keep=("item_id",),
    )


def _pre_roll_json(entry: ResolvedEntry, separate: bool = False) -> Optional[Dict]:
    """Keep a pre-roll's source probability exact, including decimal fractions.

    Scale decimal components together without reducing integer source slots:
    1/181.1 becomes 10/1811, while 4/540 stays 4/540 so peer rows still share
    their source pool. Invalid probabilities retain raw provenance only.
    """
    out_of = entry.out_of or entry.roll_denominator
    match = wikitext.DECIMAL_FRACTION_RARITY.search(entry.rarity_raw)
    if match:
        numerator, denominator = map(Decimal, match.groups())
        out_of = None
        if denominator > 0 and 0 <= numerator <= denominator:
            places = max(
                0, -numerator.as_tuple().exponent, -denominator.as_tuple().exponent
            )
            scale = 10**places
            entry = replace(entry, weight=int(numerator * scale))
            out_of = int(denominator * scale)
    return _entry_json(entry, out_of=out_of, pre_roll=True, separate=separate)


def _once_per_kill(row: Optional[Dict], entry: ResolvedEntry, spec: DropTableSpec) -> Optional[Dict]:
    """Flag a pre-roll or independent row that the Wiki rolls once although its table repeats: its own rolls is 1."""
    if row and spec.rolls > 1 and entry.rolls == 1:
        row["once_per_kill"] = True
    return row


def _conditional_entry_json(
    entry: ResolvedEntry, out_of: int, group: ConditionalGroup
) -> Optional[Dict]:
    """A conditional-group row: group weights beside its effective source rate."""
    row = _entry_json(
        entry, out_of=out_of, separate=True, pre_roll=True
    )
    if not row:
        return row
    row["weight"] = entry.group_weight_numerator
    row["out_of"] = out_of
    row["rarity"] = _rarity(entry.weight or 1, entry.out_of or entry.roll_denominator)
    row["group_access_weight"] = group.access_numerator
    row["group_access_out_of"] = group.access_denominator
    row["roll_group"] = group.key
    row["weight_basis"] = "conditional_group"
    row["published_rarity"] = entry.rarity_raw or None
    return row


def _access_json(
    access: wikitext.ParsedSubtableAccess, main_max_roll: Optional[int]
) -> Dict:
    # The access is an outcome of the main roll, so it is stated over that roll,
    # like the rows above, also when the page's own slots add up to more.
    always = access.numerator == access.denominator
    out_of = access.denominator if always else main_max_roll
    return _without_nulls(
        {
            "shared_table": access.table_key,
            "always": True if always else None,
            "weight": access.numerator,
            "out_of": out_of,
            "rarity": _rarity(access.numerator, out_of),
            "section": access.subsection or None,
            "roll_count_weights": access.roll_count_weights or None,
            "unresolved_roll_count": (True if access.unresolved_roll_count else None),
            "quantity_multiplier": (
                list(access.quantity_multiplier) if access.quantity_multiplier else None
            ),
            "quantity_overrides": {
                name: list(quantity)
                for name, quantity in access.quantity_overrides.items()
            }
            or None,
            "bonus_drops": [_bonus_drop_json(bonus) for bonus in access.bonus_drops]
            or None,
        },
        keep=("rarity",),
    )


def _south_west_tile_json(spec: DropTableSpec) -> Optional[Dict]:
    """The rows for a killer on the monster's south-west tile, and the row whose slots they take."""
    if not spec.south_west_tile:
        return None
    row = _entry_json(spec.south_west_tile_stand_in, out_of=spec.main_max_roll)
    return {
        "in_place_of": {key: row[key] for key in ("item_id", "name", "quantity")},
        "entries": [_access_json(a, spec.main_max_roll) for a in spec.south_west_tile],
    }


def build_table_json(spec: DropTableSpec) -> Dict:
    """Shape a resolved drop table into its exported JSON form."""
    entries = []
    for entry in spec.guaranteed:
        row = _entry_json(entry, out_of=None, always=True)
        if row:
            entries.append(row)
    for entry in spec.pre_roll:
        row = _once_per_kill(_pre_roll_json(entry), entry, spec)
        if row:
            entries.append(row)
    for group in spec.conditional_groups:
        for entry in group.entries:
            row = _conditional_entry_json(
                entry, group.entries[0].group_weight_denominator, group
            )
            if row:
                entries.append(row)
    for entry in spec.main:
        row = _entry_json(entry, out_of=entry.out_of or spec.main_max_roll)
        if row:
            entries.append(row)
    for access in spec.subtable_accesses:
        entries.append(_access_json(access, spec.main_max_roll))
    for rolls, is_pre_roll in (
        (spec.separate_rolls, False),
        (spec.pre_roll_separate, True),
    ):
        for roll in rolls:
            for entry in roll.entries:
                row = (
                    _once_per_kill(_pre_roll_json(entry, separate=True), entry, spec)
                    if is_pre_roll
                    else _once_per_kill(
                        _entry_json(
                            entry,
                            out_of=entry.out_of or roll.access_denominator,
                            separate=True,
                        ),
                        entry,
                        spec,
                    )
                )
                if row:
                    entries.append(row)

    tertiary = []
    for entry in spec.tertiary:
        if entry.brimstone_combat_roll or entry.brimstone_konar_bonus:
            continue
        row = _entry_json(entry, out_of=entry.out_of)
        if row:
            tertiary.append(row)

    return _without_nulls(
        {
            "table_id": spec.table_id,
            "label": spec.label or "Drops",
            "table_name": spec.table_name,
            "wiki_page": spec.wiki_page,
            "main_max_roll": spec.main_max_roll,
            "rolls": spec.rolls if spec.rolls > 1 else None,
            "entries": entries,
            "tertiary": tertiary,
            "reward_chain": spec.reward_chain,
            "tertiary_groups": spec.tertiary_groups or None,
            "south_west_tile": _south_west_tile_json(spec),
            "brimstone_key_roll": (
                True
                if any(entry.brimstone_combat_roll for entry in spec.tertiary)
                else None
            ),
            "brimstone_konar_bonus": (
                True
                if any(entry.brimstone_konar_bonus for entry in spec.tertiary)
                else None
            ),
            # Kept as names rather than dropping the whole table.
            "unresolved_items": spec.unresolved_items or None,
        }
    )


class NpcDropsAggregator:
    """Collects drop tables across every monster page and writes the dump.

    Output is keyed by npc ID, each holding the IDs of the tables it rolls, so
    monsters with several drop tables (variants, difficulty tiers) keep all of
    them.
    """

    def __init__(self, npc_names: Optional[Dict[int, str]] = None):
        """
        :param npc_names: Optional npc ID to cache name mapping.
        """
        self.npc_names = npc_names or {}
        self.npcs: Dict[int, Dict] = {}
        self.tables: Dict[str, Dict] = {}
        self.shared_refs = set()
        self.unresolved_items = set()
        self.table_count = 0

    def add(self, spec: DropTableSpec) -> None:
        """Register a resolved drop table and the npcs that roll it."""
        table = build_table_json(spec)
        self.table_count += 1
        table_id = self._register_table(table)

        for access in spec.subtable_accesses:
            self.shared_refs.add(access.table_key)
        self.unresolved_items.update(spec.unresolved_items)

        # Keep known source variants even when this table explicitly excludes
        # them. An empty table list is executable no-loot data, not a lost ID.
        for npc_id in dict.fromkeys(spec.npc_ids + spec.excluded_npc_ids):
            npc = self.npcs.get(npc_id)
            if npc is None:
                npc = _without_nulls(
                    {
                        "npc_id": npc_id,
                        "name": spec.wiki_page,
                        # Cache name, useful for telling variant IDs apart where
                        # the wiki page is shared.
                        "cache_name": self.npc_names.get(npc_id),
                        "wiki_page": spec.wiki_page,
                        "tables": [],
                    }
                )
                self.npcs[npc_id] = npc
            if npc_id in spec.npc_ids and table_id not in npc["tables"]:
                npc["tables"].append(table_id)

    def _register_table(self, table: Dict) -> str:
        """Store a table once and return the ID npcs should reference.

        Table IDs come from wiki page names, so two genuinely different tables
        can derive the same ID. Those get a numeric suffix rather than silently
        overwriting one another.
        """
        base = table["table_id"]
        table_id = base
        suffix = 2
        while True:
            existing = self.tables.get(table_id)
            if existing is None:
                self.tables[table_id] = {**table, "table_id": table_id}
                return table_id
            if existing == {**table, "table_id": table_id}:
                return table_id
            table_id = f"{base}_{suffix}"
            suffix += 1

    def write(self, out_dir: Path, subtables: Dict, wiki_pages_scanned: int) -> None:
        """Write the three dump files to ``out_dir``.

        :param out_dir: Directory to write into (created if missing).
        :param subtables: Shared subtable export, from :func:`export_shared_subtables`.
        :param wiki_pages_scanned: Number of wiki pages processed, for the meta block.
        """
        out_dir.mkdir(parents=True, exist_ok=True)

        source_epoch = os.environ.get("SOURCE_DATE_EPOCH")
        generated = (
            datetime.fromtimestamp(int(source_epoch), timezone.utc).date()
            if source_epoch is not None
            else date.today()
        )
        meta = {
            "generated": generated.isoformat(),
            "source": "https://oldschool.runescape.wiki",
            "license": "CC BY-NC-SA 3.0 — content from the Old School RuneScape Wiki",
            "id_space": "osrs cache ids (item and npc ids from the osrsreboxed databases)",
            "npc_count": len(self.npcs),
            "table_count": len(self.tables),
            "table_refs": sum(len(npc["tables"]) for npc in self.npcs.values()),
            "wiki_pages_scanned": wiki_pages_scanned,
            "shared_tables": sorted(self.shared_refs),
            "unresolved_item_count": len(self.unresolved_items),
        }

        npcs = {str(npc_id): self.npcs[npc_id] for npc_id in sorted(self.npcs)}
        tables = {table_id: self.tables[table_id] for table_id in sorted(self.tables)}

        with open(out_dir / "npc-drops.json", "w") as out_file:
            json.dump(
                {"meta": meta, "tables": tables, "npcs": npcs}, out_file, indent=2
            )
        with open(out_dir / "subtables.json", "w") as out_file:
            json.dump(subtables, out_file, indent=2)
        with open(out_dir / "unresolved-items.json", "w") as out_file:
            json.dump(sorted(self.unresolved_items), out_file, indent=2)


# ---------------------------------------------------------------------------
# Shared subtables
# ---------------------------------------------------------------------------

ANY_HEADING = re.compile(r"^(=+)\s*([^=\n]+?)\s*=+[ \t]*$", re.M)


def _section_body(page_wikitext: str, heading: str) -> Optional[str]:
    """Return the body under a heading, ending at the next same-or-higher heading."""
    match = re.search(
        r"^(=+)\s*" + re.escape(heading) + r"\s*=+[ \t]*$", page_wikitext, re.I | re.M
    )
    if not match:
        return None
    level = len(match.group(1))
    rest = page_wikitext[match.end() :]
    for following in ANY_HEADING.finditer(rest):
        if len(following.group(1)) <= level:
            return rest[: following.start()]
    return rest


def export_shared_subtables(
    pages: Dict[str, Optional[str]], items: ItemIdLookup
) -> Dict:
    """Extract the shared drop tables from their source wiki pages.

    Shared tables are referenced by name from monster entries and emitted once
    here, rather than inlined into every monster that rolls them.

    :param pages: Source page titles mapped to cached wikitext, or None when unavailable.
    :param items: Item ID lookup.
    :return: Dictionary of shared table name to its entries.
    """
    subtables = {}
    for key, heading, wiki_label in SHARED_TABLE_SECTIONS:
        entries = []
        source_page = SHARED_TABLE_SOURCE_PAGES.get(key, SHARED_TABLE_PAGE)
        page_wikitext = pages.get(source_page)
        body = _section_body(page_wikitext, heading) if page_wikitext else None
        rows = wikitext.extract_templates(body or "", "DropsLine")
        if key == "birdNest":
            # The seed nest, the table's first row, is written as a skilling reward.
            rows = wikitext.extract_templates(body or "", "DropsLineSkill") + rows
        for _, params in rows:
            name = params.get("name")
            if not name:
                continue
            quantity = params.get("quantity", "")
            rarity = params.get("rarity", "")
            nested = NESTED_TABLE_REFS.get(name.strip().lower())
            if key == "gem" and name.strip().lower() == "talisman":
                # Chaos/Nature depends on the source monster's location; this
                # bare label is not the separate Waterbirth talisman table.
                entries.append(
                    {
                        "location_talisman": True,
                        "name": name,
                        "quantity_raw": quantity,
                        "rarity_raw": rarity,
                    }
                )
            elif nested and nested != key:
                entries.append(
                    {"shared_table": nested, "name": name, "rarity_raw": rarity}
                )
            elif name.strip().lower() == "nothing":
                entries.append({"nothing": True, "rarity_raw": rarity})
            else:
                entries.append(
                    {
                        "item_id": items.resolve(
                            SHARED_TABLE_ITEM_PAGES.get(name, name)
                        ),
                        "name": name,
                        "quantity_raw": quantity,
                        "rarity_raw": rarity,
                    }
                )
        if not entries:
            logger.debug(
                "shared table '%s' — no entries extracted from '%s'",
                key,
                source_page,
            )
        subtables[key] = {
            "name": key,
            "wiki_label": wiki_label,
            "wiki_page": source_page,
            "entries": entries,
        }
        if key == "seed" and body:
            # Each displayed seed table has its own denominator and is selected
            # by an interval of random(CombatLevel * 10), not a merged pool.
            groups = re.findall(
                r"less than (\d+).*?\n(\{\{DropsTableHead\}\}.*?\{\{DropsTableBottom\}\})|"
                r"is (\d+) or greater, the player.*?\n(\{\{DropsTableHead\}\}.*?\{\{DropsTableBottom\}\})",
                body,
                re.S,
            )
            categories = []
            offset = 0
            minimum = 0
            for upper, group, lower, last_group in groups:
                count = len(
                    wikitext.extract_templates(group or last_group, "DropsLine")
                )
                category = {
                    "minimum": minimum,
                    "entries": entries[offset : offset + count],
                }
                if upper:
                    category["maximum_exclusive"] = int(upper)
                    minimum = int(upper)
                categories.append(category)
                offset += count
            if len(categories) != 6 or offset != len(entries):
                raise ValueError("General seed table category structure is incomplete")
            subtables[key].update(
                entries=[], combat_level_multiplier=10, categories=categories
            )
    return subtables
