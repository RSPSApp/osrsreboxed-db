"""
Author:  Ashley Thew
Website: https://www.ashleythew.com

Description:
Script to fetch OSRS Wiki shop items from Category:Shops.

Copyright (c) 2025, Ashley Thew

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

import re
import json
from pathlib import Path
import logging

import config
from builders.run_log import begin_run
from osrsreboxed import items_api
from scripts.shops import shop_owners
from scripts.wiki.wikitext_parser import WikitextTemplateParser

# Constants

# Setup logging
logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(levelname)s - %(name)s - %(message)s"
)
logger = logging.getLogger(__name__)

# Shops stock one version of a wiki page, and a StoreLine only names the page.
# Prefer the version a shop sells over event, minigame and other variants.
SHOP_VERSIONS = (
    "Normal",
    "Regular",
    "Inventory",
    "Reward",
    "Closed",
    "Unlit",
    "Empty",
    "Uncharged",
    "Unfocused",
    "Apron off",
)
_VERSION_RANK = {version.lower(): rank for rank, version in enumerate(SHOP_VERSIONS)}

# How the item builder found an item's wiki page. A page declares its own item
# IDs, so these lookups identify a real item; "name" is only a fallback.
WIKI_DECLARED_LOOKUPS = ("id", "linked_id")


def normalize_item_name(name: str) -> str:
    """Lower-case, collapse whitespace, and match both qualifier styles.

    The wiki writes variant qualifiers either as one comma list,
    "Page (A, green)", or as nested groups, "Page (A) (Green)"; the item
    database uses the nested form.
    """
    name = re.sub(r"\s+", " ", name.strip().lower())

    def nested(match):
        parts = [part.strip() for part in match.group(1).split(",")]
        return "".join(f" ({part})" for part in parts if part)

    return re.sub(r"\s+", " ", re.sub(r"\(([^()]*)\)", nested, name))


def _page_and_version(wiki_name: str):
    """Split "Page (Version)" into ("Page", "Version"); no version gives None."""
    match = re.match(r"^(.*) \(([^()]*)\)$", wiki_name.strip())
    if not match:
        return wiki_name.strip(), None
    return match.group(1), match.group(2)


def _build_item_maps(items):
    """Index items by name and by wiki page, choosing the stocked version.

    Items whose wiki name is exactly a shop's key win outright. Where only a
    versioned wiki name exists, the page index picks the version a shop sells
    (see SHOP_VERSIONS), then the tradeable item, then the lowest ID. So
    "Small fishing net" is the regular 303, not Evil Bob's 6209.

    :param items: Item database entries.
    :return: (wiki name, page, plain name) indexes, each normalized -> item ID.
    """
    ranked = sorted(
        items,
        key=lambda item: (
            _VERSION_RANK.get(
                (_page_and_version(item.wiki_name or "")[1] or "").lower(),
                len(SHOP_VERSIONS),
            ),
            not item.tradeable_on_ge,
            item.id,
        ),
    )
    wiki_names = {}
    pages = {}
    names = {}
    for item in ranked:
        if item.name:
            names.setdefault(normalize_item_name(item.name), item.id)
        if not item.wiki_name:
            continue
        page, version = _page_and_version(item.wiki_name)
        wiki_names.setdefault(normalize_item_name(item.wiki_name), item.id)
        if version:
            pages.setdefault(normalize_item_name(page), item.id)
    return wiki_names, pages, names


def _prefer_declared_copies(indexes, items, duplicates):
    """Prefer the real item a wiki page declares over a same-name interface copy.

    The item builder falls back to the page's raw name when an item's own ID is
    not in the infobox. An interface or display copy can then share a name and
    wiki name with the real item and be kept as the non-duplicate, while the
    builder marks the real item as the duplicate. ``wikitext_lookup`` records
    that fallback (``"name"``); a real item is found by its own ID (``"id"``) or
    by its noted/placeholder link (``"linked_id"``).

    Only a kept item the page did not declare by ID is replaced, and only by a
    duplicate that is both declared by ID and bankable (has a placeholder link).
    So an item the page declares keeps its ID, and a legitimate unbankable item
    with no bankable twin is left alone.

    :param indexes: The (wiki name, page, plain name) indexes from _build_item_maps.
    :param items: The non-duplicate items those indexes were built from.
    :param duplicates: Duplicate items declared by ID that have a placeholder.
    :return: The indexes, with an undeclared kept entry replaced.
    """
    by_id = {item.id: item for item in items}
    copies = _build_item_maps(duplicates)
    for index, declared in zip(indexes, copies):
        for key, item_id in index.items():
            if (
                by_id[item_id].wikitext_lookup not in WIKI_DECLARED_LOOKUPS
                and key in declared
            ):
                index[key] = declared[key]
    return indexes


ALL_ITEMS = [
    item
    for item in items_api.load()
    if not item.noted and not item.placeholder and not item.stacked
]
ITEMS = [item for item in ALL_ITEMS if not item.duplicate]
ITEM_WIKI_NAMES, ITEM_PAGES, ITEM_NAMES = _prefer_declared_copies(
    _build_item_maps(ITEMS),
    ITEMS,
    [
        item
        for item in ALL_ITEMS
        if item.duplicate
        and item.linked_id_placeholder is not None
        and item.wikitext_lookup in WIKI_DECLARED_LOOKUPS
    ],
)


def item_id_lookup(name: str, bucketname: str = None):
    """Resolve a store line to the item the shop stocks.

    :param name: The StoreLine's name, as written on the wiki.
    :param bucketname: The wiki's exact variant anchor when the row sells one
        version of a shared page, e.g. "Bag full of gems#Stardust".
    :return: The item ID, or None when nothing matches.
    """
    keys = [key.strip() for key in (bucketname, name) if key and key.strip()]
    bases = {}
    for key in keys:
        base, _, anchor = key.partition("#")
        bases[key] = base.strip()
        forms = []
        if anchor:
            # Version anchors are stored with or without their own brackets.
            anchor = anchor.strip()
            forms.append(
                f"{base.strip()} {anchor}"
                if anchor.startswith("(")
                else f"{base.strip()} ({anchor})"
            )
        forms.append(key)
        for form in forms:
            item_id = ITEM_WIKI_NAMES.get(normalize_item_name(form))
            if item_id is not None:
                return item_id
    # An exact item name beats a page version: "Abyssal lantern" is the unlit
    # 26822, not the "Abyssal lantern (normal logs)" 26824. The StoreLine's own
    # name is checked before a bucketname's page, so "Bronze spear(kp)" is the
    # karambwan-poisoned 3170, not the base page's 1237.
    ordered = [name.strip()] + [key for key in keys if key != name.strip()]
    for key in ordered:
        item_id = ITEM_NAMES.get(normalize_item_name(bases[key]))
        if item_id is not None:
            return item_id
    for key in ordered:
        item_id = ITEM_PAGES.get(normalize_item_name(bases[key]))
        if item_id is not None:
            return item_id
    # A store line can also name an item family, e.g. "Twisted Relic Hunter
    # (T1)" is the "Twisted relic hunter (t1) armour set".
    prefix = normalize_item_name((bucketname or name).partition("#")[0]) + " "
    if prefix.strip():
        for wiki_name, item_id in ITEM_WIKI_NAMES.items():
            if wiki_name.startswith(prefix):
                return item_id
    return None


def load_new_items() -> dict:
    """Read the shop items a game update added after the item database's revision.

    Each entry names the item, its ID, the revision of its Wiki page and the
    recordings (revision/recording, line and inventory gameval) that show it in a
    shop. When the item database holds the item, the dump stops so the entry is
    removed instead of standing beside the database.

    :return: normalized item name -> item ID.
    """
    path = Path(config.DATA_SHOPS_PATH / "shop-new-items.json")
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as source:
        entries = json.load(source)
    if not isinstance(entries, dict):
        raise ValueError("New shop items must be keyed by item name")
    known_ids = {item.id for item in ALL_ITEMS}
    new_items = {}
    for name, entry in entries.items():
        if (
            not isinstance(entry, dict)
            or set(entry) != {"id", "wiki_revision", "sources"}
            or type(entry["id"]) is not int
            or type(entry["wiki_revision"]) is not int
            or not isinstance(entry["sources"], list)
            or not entry["sources"]
        ):
            raise ValueError(f"Invalid new shop item: {name}")
        if entry["id"] in known_ids or item_id_lookup(name) is not None:
            raise ValueError(
                f"Stale new shop item: {name}; the item database has it, remove the entry"
            )
        new_items[normalize_item_name(name)] = entry["id"]
    return new_items


def fetch() -> None:
    """Fetch shop items by parsing StoreLine templates from shop pages.

    This method parses the wikitext of shop pages to extract StoreLine templates
    which contain the shop stock information, as well as StoreTableHead templates
    which contain shop buy/sell information. Handles tabber structures for shops
    with multiple substores based on quest completion.
    """
    # Load the shop wikitext file of processed data
    shop_text_file = Path(
        config.DATA_SHOPS_PATH / "shops-wiki-page-text-processed.json"
    )

    if not shop_text_file.exists():
        logger.error(
            "shops-wiki-page-text-processed.json not found. Run shops_properties.py first."
        )
        return

    with open(shop_text_file) as f:
        all_wikitext_processed = json.load(f)

    logger.info(f"Processing {len(all_wikitext_processed)} shop pages...")

    # Data structure for storing complete shop data
    all_shops_data = {}
    shop_count = 0
    total_shops = len(all_wikitext_processed)
    printed_milestones = set()

    for shop_key, shop_data in all_wikitext_processed.items():
        shop_count += 1

        # Calculate and print progress at 25% intervals (once each)
        progress_pct = (shop_count / total_shops) * 100
        for milestone in [25, 50, 75, 100]:
            if progress_pct >= milestone and milestone not in printed_milestones:
                printed_milestones.add(milestone)
                logger.info(
                    f"Progress: {shop_count:4d} of {total_shops:4d} ({progress_pct:.1f}%)"
                )
                break

        # shop_data is a WikiEntry namedtuple stored by `shops_properties.process`
        # where the export key is the page title. Use the page title as shop name.
        shop_name = shop_key
        wikitext = (
            shop_data.wikitext if hasattr(shop_data, "wikitext") else shop_data[3]
        )

        # Check if this shop has tabber structure
        tabber_sections = parse_tabber_structure(wikitext)
        # Removal is a page fact: every substore of a gone page is gone.
        removed = parse_shop_removal(wikitext)

        if tabber_sections:
            for section_name, section_content in tabber_sections.items():
                substore_name = f"{shop_name} ({section_name})"
                shop_info = parse_shop_info(section_content)
                parent_info = parse_shop_info(wikitext)
                if "general_store" in parent_info:
                    shop_info["general_store"] = parent_info["general_store"]
                if removed is not None:
                    shop_info["removed"] = removed
                shop_items = parse_shop_items(substore_name, section_content)
                if shop_items or any(shop_info.values()):
                    all_shops_data[substore_name] = {
                        "shop_info": shop_info,
                        "items": shop_items,
                    }
                    logger.debug(
                        f"Substore '{section_name}': {len(shop_items)} items, info: {shop_info}"
                    )
        else:
            shop_info = parse_shop_info(wikitext)
            if removed is not None:
                shop_info["removed"] = removed
            shop_items = parse_shop_items(shop_name, wikitext)
            if shop_items or any(shop_info.values()):
                all_shops_data[shop_name] = {
                    "shop_info": shop_info,
                    "items": shop_items,
                }
                logger.debug(
                    f"Found {len(shop_items)} items and shop info: {shop_info}"
                )
            else:
                logger.info(f"No items or shop info found")

    # Export the results
    out_fi = Path(config.DATA_SHOPS_PATH / "shops-raw.json")
    with open(out_fi, "w") as f:
        json.dump(all_shops_data, f, indent=4)

    logger.info(f"Exported raw shop data.")


def parse_tabber_structure(wikitext: str) -> dict:
    """Parse tabber structure from wikitext to extract substores.

    :param wikitext: The wikitext content of the shop page
    Repeated labels in separate stores use their StoreTableHead namenotes. The
    last occurrence keeps the old label so existing exported shop names stay put.

    :return: Dictionary mapping distinct store names to their content, or empty
        dict if no tabber
    """
    tabber_sections = {}
    sections = []

    # Check for tabber structure
    if "<tabber>" not in wikitext.lower() and "{{tabber" not in wikitext.lower():
        return tabber_sections

    in_tabber = False
    template_tabber = False
    expecting_tab = False
    current_tab = None
    current_content = []

    def save_section():
        if current_tab and current_content:
            content = "\n".join(current_content)
            # Experience tables and other non-shop tabs must not hide a shop
            # elsewhere on the page. fetch() already handles that page normally
            # when no StoreTableHead-bearing tab is returned.
            if find_store_table_head(content):
                sections.append((current_tab, content))

    for line in wikitext.split("\n"):
        opening = re.search(r"<tabber>|\{\{tabber\b", line, re.I)
        if opening:
            in_tabber = True
            template_tabber = opening.group().startswith("{{")
            expecting_tab = True
            current_tab = None
            current_content = []
            line = line[opening.end() :]
        if not in_tabber:
            continue

        closing = re.search(r"</tabber>", line, re.I)
        if template_tabber and line.strip() == "}}":
            save_section()
            in_tabber = False
            current_tab = None
            current_content = []
            continue
        if closing:
            line = line[: closing.start()]

        stripped = line.strip()
        if stripped.startswith("|-|"):
            save_section()
            current_tab = None
            current_content = []
            expecting_tab = True
            line = stripped[3:]
            stripped = line.strip()

        if expecting_tab:
            # Only a first label or explicit tab separator starts a tab. An
            # equals sign in a wikitable's ! rowspan/colspan cell is content.
            if "=" in stripped and not stripped.startswith(
                ("|", "!", "{", "*", "<", "}")
            ):
                tab_name, remaining_content = stripped.split("=", 1)
                tab_name = tab_name.strip()
                if tab_name and len(tab_name) < 50 and "{" not in tab_name:
                    current_tab = tab_name
                    current_content = []
                    expecting_tab = False
                    if remaining_content.strip():
                        current_content.append(remaining_content.strip())
        elif current_tab is not None and (not closing or line.strip()):
            current_content.append(line)

        if closing:
            save_section()
            in_tabber = False
            current_tab = None
            current_content = []

    # Keep the existing tolerance of an unclosed tabber's final section.
    if in_tabber:
        save_section()

    # A page can have several independent tabbers with the same labels. Keeping
    # only the last silently discarded the earlier store (e.g. food vs items).
    last_section = {name: index for index, (name, _) in enumerate(sections)}
    for index, (name, content) in enumerate(sections):
        if index != last_section[name]:
            qualified_name = store_table_head_params(content).get("namenotes", "")
            if qualified_name.startswith("(") and qualified_name.endswith(")"):
                qualified_name = qualified_name[1:-1].strip()
            if not qualified_name or qualified_name in last_section:
                raise ValueError(
                    f"Repeated shop tab {name!r} needs distinct StoreTableHead namenotes"
                )
            name = qualified_name
        if name in tabber_sections:
            raise ValueError(f"Repeated shop store name {name!r}")
        tabber_sections[name] = content

    return tabber_sections


INFOBOX_SHOP = re.compile(r"\{\{\s*Infobox Shop(.*?)\n\}\}", re.I | re.S)
GONE = re.compile(r"\{\{\s*Gone\s*(\|[^{}]*)?\}\}", re.I)
WIKI_LINK_TEXT = re.compile(r"\[\[(?:[^|\]]+\|)?([^\]]+)\]\]")


def _infobox_fields(wikitext: str) -> dict:
    """The top-level ``|key = value`` fields of a page's Infobox Shop."""
    match = INFOBOX_SHOP.search(wikitext)
    fields = {}
    if match:
        for field in re.finditer(r"^\|\s*([\w ]+?)\s*=\s*(.*)$", match.group(1), re.M):
            fields[field.group(1).lower()] = field.group(2).strip()
    return fields


def _plain(value: str) -> str:
    """Wiki markup to text: "[[14 August]] [[2024]]" -> "14 August 2024"."""
    return re.sub(r"\s+", " ", WIKI_LINK_TEXT.sub(r"\1", value)).strip()


def parse_shop_removal(wikitext: str):
    """Read whether a shop page describes a shop that is gone from the game.

    A page is gone when it carries ``{{Gone}}``, or when its Infobox Shop gives
    a ``removal`` for the shop (for a versioned infobox, for every version).
    Returns None for a current shop, else the removal ``date`` and ``update``
    the page states (either may be absent); a versioned page reports its last.
    A page whose infobox merely mentions a removed version stays current.

    :param wikitext: The shop page's wikitext.
    :return: None, or a dict with optional "date" and "update".
    """
    fields = _infobox_fields(wikitext)
    versions = sorted(
        int(key[len("version") :]) for key in fields if re.fullmatch(r"version\d+", key)
    )
    suffixes = [str(number) for number in versions] or [""]
    dates = [
        fields.get(f"removal{suffix}") or fields.get("removal") for suffix in suffixes
    ]
    gone = GONE.search(wikitext)
    if not gone and not all(dates):
        return None

    removed = {}
    last = suffixes[-1]
    date = fields.get(f"removal{last}") or fields.get("removal")
    if date:
        removed["date"] = _plain(date)
    update = fields.get(f"removalupdate{last}") or fields.get("removalupdate")
    if not update and gone:
        params = dict(
            part.split("=", 1)
            for part in (gone.group(1) or "").strip("|").split("|")
            if "=" in part
        )
        update = params.get("update", "").replace("_", " ")
    if update:
        removed["update"] = _plain(update)
    return removed


_STORE_TABLE_HEAD_OPEN = re.compile(r"\{\{StoreTableHead\|", re.IGNORECASE)


def find_store_table_head(text: str):
    """The first whole ``{{StoreTableHead|...}}`` in ``text``, nested templates included.

    A head can hold templates of its own (Worm Tongue's Wares:
    ``column1={{plinkp|Coins}}/{{plinkp|Termites}}``). Stopping at the first ``}}`` cut the head
    short, so its leftover ``{{plinkp|Termites}}`` was read as a stock row and any parameter after
    the nested template was lost.

    :return: ``(start, end, params)`` with ``end`` just past the closing braces, or None
    """
    match = _STORE_TABLE_HEAD_OPEN.search(text)
    if not match:
        return None
    depth = 2
    i = match.end()
    while i < len(text):
        if text.startswith("{{", i):
            depth += 2
            i += 2
        elif text.startswith("}}", i):
            depth -= 2
            i += 2
            if depth == 0:
                return match.start(), i, text[match.end() : i - 2]
        else:
            i += 1
    return None


def store_table_head_params(text: str) -> dict:
    """The first StoreTableHead's parameters (lower-cased keys), split outside nested templates."""
    head = find_store_table_head(text)
    return parse_storeline_params(head[2]) if head else {}


def parse_shop_info(wikitext: str) -> dict:
    """Parse shop information from StoreTableHead template.

    :param wikitext: The wikitext content of the shop page
    :return: Dictionary containing shop information including currency
    """
    shop_info = {
        "sells_at": None,
        "buys_at": None,
        "change_per": None,
        "currency": "coins",  # Default to coins
    }

    infobox = WikitextTemplateParser(wikitext)
    if infobox.extract_infobox("infobox shop") and infobox.template.has("special"):
        specialty = str(infobox.template.get("special").value).strip()
        # Resolve the link target, not its display label or the minimap icon.
        linked = re.fullmatch(r"\[\[([^|\]]+)(?:\|[^\]]+)?\]\]", specialty)
        specialty = linked.group(1) if linked else specialty
        shop_info["general_store"] = specialty.strip().casefold() == "general store"

    # The StoreTableHead's parameters, read whole (find_store_table_head).
    for key, value in store_table_head_params(wikitext).items():
        if key == "sellmultiplier" and value.isdigit():
            shop_info["sells_at"] = int(value)
        elif key == "buymultiplier" and value.isdigit():
            shop_info["buys_at"] = int(value)
        elif key == "delta" and value.isdigit():
            shop_info["change_per"] = int(value)
        elif key == "currency":
            shop_info["currency"] = value

    return shop_info


# A shop can gain stock once a quest or miniquest requirement is met: the Wiki
# puts that stock in its own table under the requirement's heading (Slayer
# Equipment's "===A Porcine of Interest===", the pearl barbarian rod on Alry's).
# A section describing a duplicate shop (the skill capes), a league world's
# stock, or one of two lines the player swaps between (Ali's Desert and
# Menaphite gear, whose parent heading says so) is alternative stock, not an
# addition, so its table is not merged.
_STOCK_ADDED_AFTER = re.compile(
    r"(?:completion of|completed the|partially completed|completing the)", re.IGNORECASE
)
_NOT_ADDED = re.compile(
    r"\bduplicate\b|\bleague\b|\bswapping\b|\bswaps?\b", re.IGNORECASE
)
_HEADING = re.compile(r"^={2,6}\s*(.+?)\s*={2,6}\s*$", re.MULTILINE)


def _heading_level(heading) -> int:
    text = heading.group(0)
    return len(text) - len(text.lstrip("="))


def _section_prose(text: str, index: int, ancestors: bool = False) -> str:
    """The prose between the nearest heading above ``index`` and ``index``.

    With ``ancestors`` the intro prose of each enclosing heading follows it: a
    parent section's wording still describes the tables beneath it.
    """
    headings = list(_HEADING.finditer(text, 0, index))
    if not headings:
        return text[:index]
    parts = [text[headings[-1].end() : index]]
    if not ancestors:
        return parts[0]
    level = _heading_level(headings[-1])
    for position in range(len(headings) - 2, -1, -1):
        if _heading_level(headings[position]) < level:
            level = _heading_level(headings[position])
            parts.append(
                text[headings[position].end() : headings[position + 1].start()]
            )
    return "\n".join(parts)


def _adds_stock_after_requirement(prose: str, context: str) -> bool:
    """Whether the section above a table adds its stock once a requirement is met.

    ``prose`` is the table's own section and must name the requirement;
    ``context`` adds the enclosing sections, which can only rule it out.
    """
    return bool(
        re.search(r"\[\[[^\]]+\]\]", prose)
        and _STOCK_ADDED_AFTER.search(prose)
        and not _NOT_ADDED.search(context)
    )


def store_table_sections(wikitext: str) -> list:
    """Each stock table's rows as ``(added_after_requirement, rows_text)``.

    The first table is the shop's own stock. Later tables join it only when
    their section says completion of a quest or miniquest adds the items.
    Heads are read whole, so nested templates in a StoreTableHead stay inside it.
    """
    sections = []
    offset = 0
    index = 0
    while True:
        head = find_store_table_head(wikitext[offset:])
        if not head:
            break
        start, end = offset + head[0], offset + head[1]
        bottom = re.search(r"\{\{StoreTableBottom\}\}", wikitext[end:], re.IGNORECASE)
        if not bottom:
            break
        if index == 0 or _adds_stock_after_requirement(
            _section_prose(wikitext, start),
            _section_prose(wikitext, start, ancestors=True),
        ):
            sections.append((index > 0, wikitext[end : end + bottom.start()]))
        offset = end + bottom.end()
        index += 1
    return sections


def parse_shop_items(shop_name: str, wikitext: str) -> list:
    """Parse StoreLine and Tzhaar shop row templates from shop wikitext to extract items.

    :param shop_name: Name of the shop
    :param wikitext: The wikitext content of the shop page
    :return: List of items sold in the shop
    """
    items = []

    sections = store_table_sections(wikitext)
    if not sections:
        logger.warning(f"No StoreTableHead or StoreTableBottom found in {shop_name}")
        logger.warning("No StoreTableHead or StoreTableBottom found in %s", shop_name)
        return items

    # Find all templates in this section robustly (including nested/multiline)
    # This regex matches {{TemplateName|...}} blocks, including nested braces
    def extract_templates(text):
        templates = []
        i = 0
        while i < len(text):
            if text[i : i + 2] == "{{":
                start = i
                i += 2
                depth = 2
                while i < len(text) and depth > 0:
                    if text[i : i + 2] == "{{":
                        depth += 2
                        i += 2
                    elif text[i : i + 2] == "}}":
                        depth -= 2
                        i += 2
                    else:
                        i += 1
                end = i
                block = text[start:end]
                # Only process if it looks like a template
                if block.startswith("{{") and "|" in block:
                    # Remove outer braces
                    block_inner = block[2:-2]
                    if "|" in block_inner:
                        name, params = block_inner.split("|", 1)
                        templates.append((name.strip(), params.strip()))
            else:
                i += 1
        return templates

    templates = [
        (added, name, params)
        for added, section in sections
        for name, params in extract_templates(section)
    ]

    # First extract currency from StoreTableHead if available

    # parse_shop_info is the only reader of the shop's currency. Guessing one by
    # scanning the page for a currency name reads prose as markup: a page whose
    # StoreTableHead declares no currency sells in coins, even where the article
    # discusses another currency elsewhere.
    shop_info = parse_shop_info(wikitext)
    shop_currency = shop_info.get("currency") or "coins"

    # Process all templates in the section

    seen_ids = set()
    for added, template_name, params_str in templates:
        item_data = parse_storeline_params(params_str)
        if item_data and "name" in item_data and item_data["name"]:
            item_id = item_id_lookup(item_data["name"], item_data.get("bucketname"))
            if item_id is None:
                item_id = load_new_items().get(normalize_item_name(item_data["name"]))
            if item_id is not None:
                # Added stock repeats the rows it does not change; keep the
                # shop's own row and append only the items the section adds.
                if added and item_id in seen_ids:
                    continue
                seen_ids.add(item_id)
                stock = item_data.get("stock")
                if stock is not None:
                    stock_str = str(stock).strip()
                    if stock_str.lower() in ["inf", "∞", "infinite"]:
                        stock = "infinite"
                    elif stock_str.isdigit():
                        stock = int(stock_str)
                    else:
                        stock = stock_str
                else:
                    stock = None

                restock_time = item_data.get("restock")
                if restock_time is not None and str(restock_time).isdigit():
                    restock_time = int(restock_time)

                # A row only carries a currency when it declares its own.
                currency = item_data.get("currency") or shop_currency

                item_info = {
                    "type": "item",
                    "id": item_id,
                    "name": item_data["name"],
                    "shop_name": shop_name,
                    "stock": stock,
                    "restock_time": restock_time,
                    "currency": currency,
                    **(
                        {"sell": item_data["sell"]}
                        if item_data.get("sell", "").strip()
                        else {}
                    ),
                    # "N/A" on every row (with hidebuy) is how the wiki marks a shop that
                    # buys nothing (Farming Supplies, the inns); kept raw, like sell.
                    **(
                        {"buy": item_data["buy"]}
                        if item_data.get("buy", "").strip()
                        else {}
                    ),
                }
                items.append(item_info)
            else:
                logger.warning(f"Could not find item ID for: {item_data['name']}")
                logger.warning(
                    "Could not find item ID for: %s in shop %s",
                    item_data["name"],
                    shop_name,
                )
                unknown_info = {
                    "type": "unknown",
                    "template_name": template_name,
                    "params": params_str,
                    "reason": "No item ID found",
                }
                # Add all parsed parameters to the unknown_info
                unknown_info.update(item_data)
                # Normalize stock field for unknowns
                stock = unknown_info.get("stock")
                if stock is not None:
                    stock_str = str(stock).strip()
                    if stock_str.lower() in ["inf", "∞", "infinite"]:
                        unknown_info["stock"] = "infinite"
                    elif stock_str.isdigit():
                        unknown_info["stock"] = int(stock_str)
                    else:
                        unknown_info["stock"] = stock_str
                items.append(unknown_info)
        else:
            logger.warning(
                f"No valid item name found in {template_name}: {params_str} {item_data}"
            )
            logger.warning(
                "No valid item name found in %s from %s. Params: %s",
                template_name,
                shop_name,
                params_str,
            )
            unknown_info = {
                "type": "unknown",
                "template_name": template_name,
                "params": params_str,
                "reason": "No valid item name",
            }
            # Add all parsed parameters to the unknown_info
            unknown_info.update(item_data)
            # Normalize stock field for unknowns
            stock = unknown_info.get("stock")
            if stock is not None:
                stock_str = str(stock).strip()
                if stock_str.lower() in ["inf", "∞", "infinite"]:
                    unknown_info["stock"] = "infinite"
                elif stock_str.isdigit():
                    unknown_info["stock"] = int(stock_str)
                else:
                    unknown_info["stock"] = stock_str
            items.append(unknown_info)

    return items


def parse_storeline_params(params_str: str) -> dict:
    """Parse the parameters of a StoreLine template.

    :param params_str: The parameter string from the StoreLine template
    :return: Dictionary of parsed parameters
    """
    params = {}

    # Split parameters by pipe, but be careful of nested templates
    parts = []
    current_part = ""
    brace_count = 0

    for char in params_str:
        if char == "{":
            brace_count += 1
        elif char == "}":
            if brace_count == 0:
                # A lone "}" closes nothing: MediaWiki shows it as text and still splits on the next "|". It is a
                # wiki typo (Worm Tongue's Wares: "Buy=N/A}|column1=..."), so it is dropped from the value rather
                # than letting the depth go negative, which glued every later parameter onto this one.
                continue
            brace_count -= 1
        elif char == "|" and brace_count == 0:
            parts.append(current_part.strip())
            current_part = ""
            continue

        current_part += char

    if current_part.strip():
        parts.append(current_part.strip())

    # Parse each parameter
    for i, part in enumerate(parts):
        if "=" in part:
            key, value = part.split("=", 1)
            key_lower = key.strip().lower()
            params[key_lower] = value.strip()
        else:
            # First parameter without = is usually the name
            if i == 0 and not any(k in params for k in ["name", "Name"]):
                params["name"] = part.strip()

    # Fallback: extract name=... from raw params_str if still missing
    if "name" not in params:
        match = re.search(r"name\s*=\s*([^|}]+)", params_str, re.IGNORECASE)
        if match:
            params["name"] = match.group(1).strip()

    return params


def _owner_shop_option(owner: dict, npc_options: dict, shop_name: str = None) -> dict:
    """Name the click option that opens this owner's shop.

    An owner can have several NPC IDs (one per location), so the first ID with
    a shop-opening option wins. Owners whose shop opens through dialogue have
    no such option, and get nulls.

    :param owner: A shop owner entry, with its resolved npc_ids.
    :param npc_options: NPC click options, from shop_owners.load_npc_options.
    :param shop_name: The shop page title, to pick between several options.
    :return: Dictionary with the option text and its 1-based menu slot.
    """
    resolved = [
        shop_owners.shop_option_for(npc_id, npc_options, shop_name)
        for npc_id in owner["npc_ids"]
    ]
    for option in resolved:
        if option["option"]:
            return option
    # No variant opens a shop by clicking; prefer the more specific reason.
    for option in resolved:
        if option["option_source"] == "dialogue":
            return option
    return {"option": None, "option_slot": None, "option_source": "unknown"}


def load_display_names(shop_keys) -> dict:
    """Read recorded interface strings without replacing Wiki page identities."""
    path = Path(config.DATA_SHOPS_PATH / "shop-display-names.json")
    if not path.exists():
        return {}

    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"Duplicate recorded shop title field: {key}")
            result[key] = value
        return result

    with path.open(encoding="utf-8") as source:
        entries = json.load(source, object_pairs_hook=unique_object)
    if not isinstance(entries, dict):
        raise ValueError("Recorded shop titles must be keyed by Wiki page")
    titles = {}
    shop_keys = set(shop_keys)
    identities = {key: key for key in shop_keys}
    for key, entry in entries.items():
        if key not in shop_keys or not isinstance(entry, dict):
            raise ValueError(f"Unknown recorded shop title source: {key}")
        title = entry.get("display_name")
        sources = entry.get("sources")
        if (
            set(entry) != {"display_name", "sources"}
            or not isinstance(title, str)
            or not title.strip()
            or title != title.strip()
            or not isinstance(sources, list)
            or not sources
        ):
            raise ValueError(f"Invalid recorded shop title: {key}")
        for source in sources:
            if (
                not isinstance(source, dict)
                or set(source) != {"recording", "line", "inventory"}
                or not isinstance(source["recording"], str)
                or not re.fullmatch(r"[0-9]{3}/[0-9]{5,6}", source["recording"])
                or type(source["line"]) is not int
                or source["line"] <= 0
                or not isinstance(source["inventory"], str)
                or not re.fullmatch(r"[a-z][a-z0-9_]*", source["inventory"])
            ):
                raise ValueError(f"Invalid recorded shop title provenance: {key}")
        if title in identities and identities[title] != key:
            raise ValueError(f"Ambiguous recorded shop title: {title}")
        identities[title] = key
        titles[key] = title
    return titles


def load_recorded_stock(raw_shop_data) -> dict:
    """Read stock levels a live recording shows where the Wiki page differs.

    Each correction names the shop page, the item ID, the Wiki's stock it
    replaces and the recordings (revision/recording, line and inventory gameval)
    whose shop inventory shows the recorded stock. When the page's StoreLine no
    longer has the replaced stock, the dump stops so the recording is checked
    against the Wiki's new figure instead of overwriting it.

    :param raw_shop_data: Shop page title -> raw shop data, from fetch().
    :return: (shop page title, item ID) -> recorded stock.
    """
    path = Path(config.DATA_SHOPS_PATH / "shop-stock-recordings.json")
    if not path.exists():
        return {}

    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"Duplicate recorded shop stock field: {key}")
            result[key] = value
        return result

    with path.open(encoding="utf-8") as source:
        entries = json.load(source, object_pairs_hook=unique_object)
    if not isinstance(entries, dict):
        raise ValueError("Recorded shop stock must be keyed by Wiki page")
    recorded = {}
    for shop_name, rows in entries.items():
        if shop_name not in raw_shop_data or not isinstance(rows, dict) or not rows:
            raise ValueError(f"Unknown recorded shop stock source: {shop_name}")
        stocked = {}
        for item in raw_shop_data[shop_name].get("items", []):
            if item.get("type") == "item":
                stocked.setdefault(item["id"], []).append(item.get("stock"))
        for item_key, row in rows.items():
            label = f"{shop_name} item {item_key}"
            if not re.fullmatch(r"[1-9][0-9]*", item_key) or not isinstance(row, dict):
                raise ValueError(f"Invalid recorded shop stock: {label}")
            sources = row.get("sources")
            if (
                set(row) != {"stock", "wiki_stock", "sources"}
                or type(row["stock"]) is not int
                or type(row["wiki_stock"]) is not int
                or row["stock"] < 0
                or row["stock"] == row["wiki_stock"]
                or not isinstance(sources, list)
                or not sources
            ):
                raise ValueError(f"Invalid recorded shop stock: {label}")
            for source in sources:
                if (
                    not isinstance(source, dict)
                    or set(source) != {"recording", "line", "inventory"}
                    or not isinstance(source["recording"], str)
                    or not re.fullmatch(r"[0-9]{3}/[0-9]{5,6}", source["recording"])
                    or type(source["line"]) is not int
                    or source["line"] <= 0
                    or not isinstance(source["inventory"], str)
                    or not re.fullmatch(r"[a-z][a-z0-9_]*", source["inventory"])
                ):
                    raise ValueError(f"Invalid recorded shop stock provenance: {label}")
            item_id = int(item_key)
            if stocked.get(item_id) != [row["wiki_stock"]]:
                raise ValueError(
                    f"Stale recorded shop stock: {label}; the Wiki page now has "
                    f"{stocked.get(item_id)}, review the recording against it"
                )
            recorded[(shop_name, item_id)] = row["stock"]
    return recorded


def process() -> None:
    """Process the raw shop data into a more structured format."""
    # Load the raw shop data
    raw_file = Path(config.DATA_SHOPS_PATH / "shops-raw.json")

    if not raw_file.exists():
        logger.error("shops-items-raw.json not found. Run fetch() first.")
        logger.error("shops-raw.json not found. Run fetch() first.")
        return

    with open(raw_file) as f:
        raw_shop_data = json.load(f)

    display_names = load_display_names(raw_shop_data)
    recorded_stock = load_recorded_stock(raw_shop_data)

    # The NPC that runs each shop, resolved by scripts.shops.shop_owners,
    # and the click options of every NPC, so the shop-opening one can be named
    owners_by_shop = shop_owners.load()
    npc_options = shop_owners.load_npc_options()

    logger.info("Processing raw shop data...")

    # Structure the data - maintain new format with shop info
    shops_by_shop = {}
    shops_by_npc = {}

    shops_with_info = 0

    for shop_name, shop_data in raw_shop_data.items():
        shop_info = shop_data.get("shop_info", {})
        items = shop_data.get("items", [])

        # Only include items with type 'item' in shops_by_shop
        filtered_items = [item for item in items if item.get("type") == "item"]
        # Strip version suffixes only until a real parent page is found; titles can contain parentheses.
        parent_shop_name = shop_name
        while parent_shop_name not in owners_by_shop and " (" in parent_shop_name:
            parent_shop_name = parent_shop_name.rsplit(" (", 1)[0]
        owners = [
            {**owner, **_owner_shop_option(owner, npc_options, shop_name)}
            for owner in owners_by_shop.get(parent_shop_name, [])
        ]

        # Exported items carry only what cannot be read off the shop: type is always
        # "item" once filtered, shop_name repeats the key, and currency is the shop's
        # unless the row overrides it.
        shop_currency = shop_info.get("currency")
        items_export = [
            {
                "id": item["id"],
                "stock": recorded_stock.get((shop_name, item["id"]), item.get("stock")),
                "restock_time": item.get("restock_time"),
                **({"sell": item["sell"]} if item.get("sell", "").strip() else {}),
                **({"buy": item["buy"]} if item.get("buy", "").strip() else {}),
                **(
                    {"currency": item["currency"]}
                    if item.get("currency") != shop_currency
                    else {}
                ),
            }
            for item in filtered_items
        ]

        shops_by_shop[shop_name] = {
            **(
                {"display_name": display_names[shop_name]}
                if shop_name in display_names
                else {}
            ),
            # A null percentage is an absent one; do not export the key.
            "shop_info": {
                key: value for key, value in shop_info.items() if value is not None
            },
            "owners": owners,
            "items": items_export,
        }

        # Index by NPC ID, so a server handling an NPC click can look up the
        # shop by the ID and option slot it already has in hand. The option is
        # resolved per NPC, not per owner: an owner's IDs are its per-location
        # variants, and they do not always share a menu layout.
        for owner in owners:
            for npc_id in owner["npc_ids"]:
                # npc_id is the export key; carrying it in the value too says nothing.
                entry = shops_by_npc.setdefault(
                    npc_id,
                    {"name": owner["name"], "shops": []},
                )
                entry["shops"].append(
                    {
                        "shop_name": shop_name,
                        **shop_owners.shop_option_for(npc_id, npc_options, shop_name),
                    }
                )

        # Track stats
        if any(shop_info.values()):
            shops_with_info += 1

    total_items = sum(len(shop["items"]) for shop in shops_by_shop.values())
    unique_items = {
        item["id"] for shop in shops_by_shop.values() for item in shop["items"]
    }
    logger.info(
        f"Processed {len(raw_shop_data)} shops: {total_items} total items, {len(unique_items)} unique items"
    )

    # Export shop JSON into docs for static API access
    docs_shop_file = Path(config.DOCS_PATH / "shops-items-by-shop.json")
    with open(docs_shop_file, "w") as f:
        json.dump(shops_by_shop, f, indent=4)

    docs_npc_file = Path(config.DOCS_PATH / "shops-by-npc.json")
    with open(docs_npc_file, "w") as f:
        json.dump(
            {str(npc_id): shops_by_npc[npc_id] for npc_id in sorted(shops_by_npc)},
            f,
            indent=4,
        )

    # And copy into package docs as existing build pattern for items/monsters/prayers
    package_docs_path = Path(config.PACKAGE_PATH / "docs")
    package_docs_path.mkdir(parents=True, exist_ok=True)

    package_shop_file = Path(package_docs_path / "shops-items-by-shop.json")
    with open(package_shop_file, "w") as f:
        json.dump(shops_by_shop, f, indent=4)

    logger.info(f"Exported processed shop data.")


if __name__ == "__main__":
    begin_run("scripts_shops_shops_items")
    fetch()
    process()
