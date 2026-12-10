"""Source-stated ordered rewards; effective item odds are not executable rolls."""

import re
from dataclasses import replace
from decimal import Decimal
from fractions import Fraction
from functools import reduce
from math import gcd


def parse_reward_policy(source):
    """Recognize the complete structural contract, without a page/NPC allowlist."""
    if not all(
        text in source.lower()
        for text in ("tradeable unique drop table", "vestige", "supply drop table")
    ):
        if "vestige" in source.lower() and "if unsuccessful, roll" in source.lower():
            raise ValueError("Incomplete source-stated ordered reward overview")
        return None
    unique = re.findall(
        r"^\* Roll (\d+)/(\d+) for the tradeable unique drop table", source, re.M
    )
    conditional = re.findall(
        r"^\*\* If unsuccessful, roll (\d+)/(\d+) for (.+?)\.\s*$", source, re.M
    )
    if len(unique) != 1 or len(conditional) != 4:
        raise ValueError("Incomplete source-stated ordered reward overview")
    stages = []
    for numerator, denominator, target in conditional:
        link = re.search(r"\[\[([^\]|#]+)(?:\|[^\]]+)?\]\]", target)
        stages.append(
            {
                "weight": int(numerator),
                "out_of": int(denominator),
                "name": link.group(1) if link else None,
            }
        )
    if [stage["name"] is None for stage in stages] != [False, False, False, True]:
        raise ValueError("Unsupported source ordered reward targets")
    if not all(
        word in stages[i]["name"].lower()
        for i, word in enumerate(("orb", "tablet", "quartz"))
    ):
        raise ValueError("Unsupported source ordered secondary reward order")
    if "supply drop table" not in conditional[-1][2].lower():
        raise ValueError("Missing final supply access")
    if not re.search(r"These supplies are all dropped together", source, re.I):
        raise ValueError("Source does not establish one supply bundle")
    if not re.search(r"3/8 chance[^\n]*vestige", source, re.I) or not re.search(
        r"3/8 chance for (?:a )?(?:\[\[)?chromium ingot(?:\]\])?", source, re.I
    ):
        raise ValueError("Unsupported conditional unique distribution")
    if not re.search(r"1/8 chance[^\n]*Virtus[^\n]*1/3", source, re.I):
        raise ValueError("Unsupported Virtus selection")
    if not all(
        re.search(pattern, source, re.I)
        for pattern in (
            r"first roll[^\n]*gold ring",
            r"second[^\n]*two gold rings",
            r"third[^\n]*vestige[^\n]*reset",
        )
    ):
        raise ValueError("Source does not establish cyclic vestige progress")
    if not re.search(r"Afterwards, the item will no longer be dropped", source, re.I):
        raise ValueError("Source does not establish first-only tablet")
    clue = re.findall(r"^\* Once[^\n]*and (\d+)/(\d+) for a clue scroll", source, re.M)
    if len(clue) != 1:
        raise ValueError("Missing independent clue access")
    return {
        "kind": "forgotten_four",
        "unique": {"weight": int(unique[0][0]), "out_of": int(unique[0][1])},
        "secondary": stages,
        "clue": {"weight": int(clue[0][0]), "out_of": int(clue[0][1])},
        "quartz_endpoint_verified": bool(
            re.search(r"1/200 to 1/50[^\n]*300 kill count", source, re.I)
        ),
    }


def _rate(row):
    if row.assumed_rarity or not re.fullmatch(
        r"\d+(?:\.\d+)?/\d+(?:\.\d+)?", row.rarity_raw
    ):
        raise ValueError("Unsupported source reward rate: " + row.name)
    numerator, denominator = row.rarity_raw.split("/")
    rate = Fraction(numerator) / Fraction(denominator)
    if not 0 < rate <= 1:
        raise ValueError("Invalid source reward rate: " + row.name)
    return rate


def build_reward_chain(policy, rows, items, entry_json, bonus_json):
    """Move source-owned rows into exact stages, retaining all item metadata."""
    unique = [row for row in rows if row.subsection == "Uniques"]
    secondary = [row for row in rows if row.subsection == "Secondary uniques"]
    supplies = [row for row in rows if row.subsection == "Supplies"]
    if (len(unique), len(secondary), len(supplies)) != (6, 3, 3):
        raise ValueError("Unresolved or unsupported source reward rows")
    vestiges = [row for row in unique if "vestige" in row.name.lower()]
    if len(vestiges) != 1:
        raise ValueError("Ambiguous source vestige outcome")
    vestige = vestiges[0]
    gold_ring = items.resolve("Gold ring")
    if gold_ring is None:
        raise ValueError("Unresolved source progress reward Gold ring")
    access = Fraction(policy["unique"]["weight"], policy["unique"]["out_of"])
    conditional = [_rate(row) / access * (3 if row is vestige else 1) for row in unique]
    if sum(conditional, Fraction(0)) != 1 or sorted(conditional) != sorted(
        [Fraction(3, 8), Fraction(3, 8), Fraction(1, 8)] + [Fraction(1, 24)] * 3
    ):
        raise ValueError("Published item rates disagree with conditional source pool")
    denominator = reduce(
        lambda a, b: a * b // gcd(a, b), [rate.denominator for rate in conditional], 1
    )
    outcomes = []
    for row, rate in zip(unique, conditional):
        rewritten = replace(
            row,
            weight=rate.numerator * (denominator // rate.denominator),
            out_of=denominator,
            published_rarity=row.rarity_raw,
        )
        exported = entry_json(rewritten, out_of=denominator)
        if row is vestige:
            exported["progression"] = {
                "type": "cyclic_hits",
                "state_key": "vestige:" + str(row.item_id),
                "hits": 3,
                "intermediate_item_id": gold_ring,
                "intermediate_quantities": [1, 2],
            }
        outcomes.append(exported)
    stages = [
        {
            "key": "tradeable_uniques",
            **policy["unique"],
            "main_max_roll": denominator,
            "entries": outcomes,
        }
    ]
    for key, source in zip(("orb", "tablet", "quartz"), policy["secondary"]):
        matched = [
            row for row in secondary if row.name.casefold() == source["name"].casefold()
        ]
        if len(matched) != 1:
            raise ValueError("Unresolved source secondary reward: " + source["name"])
        row = matched[0]
        exported = entry_json(
            replace(row, weight=1, out_of=1, published_rarity=row.rarity_raw), out_of=1
        )
        stage = {
            "key": key,
            "weight": source["weight"],
            "out_of": source["out_of"],
            "main_max_roll": 1,
            "entries": [exported],
        }
        if key in ("tablet", "quartz"):
            state_key = "first:" + str(row.item_id)
            stage["record_first_received"] = {"state_key": state_key}
            stage["source_scaling"] = {
                "status": "unresolved",
                "execution": "documented_base_only",
                "before_first_received": True,
            }
            if key == "tablet":
                stage["eligibility"] = {
                    "type": "until_first_received",
                    "state_key": state_key,
                }
            elif policy["quartz_endpoint_verified"]:
                stage["source_scaling"]["execution"] = "documented_base_and_endpoint"
                stage["source_scaling"]["known_endpoint"] = {
                    "kill_count": 300,
                    "weight": 1,
                    "out_of": 50,
                }
                stage["source_scaling"]["after_first_received"] = {
                    "weight": 1,
                    "out_of": 200,
                }
        stages.append(stage)
    supply_source = policy["secondary"][3]
    supply = entry_json(
        replace(
            supplies[0], weight=1, out_of=1, published_rarity=supplies[0].rarity_raw
        ),
        out_of=1,
    )
    supply["bonus_drops"] = [bonus_json(row) for row in supplies[1:]]
    stages.append(
        {
            "key": "supplies",
            "weight": supply_source["weight"],
            "out_of": supply_source["out_of"],
            "main_max_roll": 1,
            "entries": [supply],
        }
    )
    selected = {id(row) for row in unique + secondary + supplies}
    return {
        "type": "ordered_exclusive",
        "state_domain": "forgotten_four",
        "stages": stages,
    }, [row for row in rows if id(row) not in selected]


def build_clue_group(policy, rows, entry_json):
    clues = [
        row
        for row in rows
        if row.clue_scroll_box and row.name.startswith("Clue scroll (")
    ]
    expected = Fraction(policy["clue"]["weight"], policy["clue"]["out_of"])
    if len(clues) != 4 or sum((_rate(row) for row in clues), Fraction(0)) != expected:
        raise ValueError("Clue outcomes disagree with independent source access")
    group = {
        "type": "exclusive",
        "source_access": policy["clue"],
        "entries": [entry_json(row, out_of=row.out_of) for row in clues],
    }
    return [group], [row for row in rows if row not in clues]


# ---------------------------------------------------------------------------
# A unique table, then single uniques in order (Yama)
# ---------------------------------------------------------------------------

_LINK = r"\[\[([^\]|#]+)(?:\|[^\]]+)?\]\]"


def _decimal_fraction(text):
    """An exact Fraction of "7.5" or "95.11", as the Wiki writes it."""
    return Fraction(Decimal(text.replace(",", "")))


def _row_rate(row):
    """A row's published rate as (numerator, denominator) Fractions: "7.5/95.11" is 7.5 over 95.11."""
    match = re.fullmatch(r"([\d,]*\.?\d+)/([\d,]*\.?\d+)", row.rarity_raw or "")
    if not match or row.assumed_rarity:
        raise ValueError("Unsupported source reward rate: " + row.name)
    numerator, denominator = _decimal_fraction(match.group(1)), _decimal_fraction(
        match.group(2)
    )
    if not 0 < numerator <= denominator:
        raise ValueError("Invalid source reward rate: " + row.name)
    return numerator, denominator


def parse_unique_chain_policy(source):
    """A boss page that states its loot as an order, as Yama's does:

    * Roll a/b for the unique drop table; on a hit, roll c/d for one group of items and e/f for another.
    * If unsuccessful, roll g/h for [[an item]] (once per further single unique, in order).
    * If unsuccessful, the standard table is rolled.

    and says its supplies are one bundle of an item from each of several "Either [[x]] or [[y]]" lines. Returns None for
    any page without the order; a page that starts it but cannot be read whole raises, so no partial chain is exported.
    """
    lowered = source.lower()
    if (
        "for the unique drop table" not in lowered
        or "the standard table is rolled" not in lowered
    ):
        return None
    unique = re.findall(
        r"^\* (?:Otherwise, )?roll (\d+)/(\d+) for the unique drop table",
        source,
        re.M | re.I,
    )
    if len(unique) != 1:
        raise ValueError("Unsupported source unique drop table access")
    split = re.findall(
        r"^\*\* If successful, roll (\d+)/(\d+) for [^\n]*?"
        + _LINK
        + r"[^\n]* and (\d+)/(\d+) for [^\n]*?"
        + _LINK,
        source,
        re.M | re.I,
    )
    if len(split) != 1:
        raise ValueError("Unsupported source unique table split")
    singles = re.findall(
        r"^\* If unsuccessful, roll (\d+)/(\d+) for (?:(\d+) )?(?:the |an? )?" + _LINK,
        source,
        re.M | re.I,
    )
    if not singles:
        raise ValueError("Missing source single unique stages")
    bundle = re.search(
        r"chance of getting a supply drop\. It will include:\s*\n((?:\* Either [^\n]*\n?)+)",
        source,
        re.I,
    )
    if not bundle:
        raise ValueError("Source does not establish one supply bundle")
    pairs = []
    for line in bundle.group(1).strip().splitlines():
        names = re.findall(_LINK, line)
        if len(names) != 2:
            raise ValueError("Unsupported source supply alternatives")
        pairs.append(names)
    first, second = split[0][2], split[0][5]
    return {
        "kind": "unique_chain",
        "unique": {"weight": int(unique[0][0]), "out_of": int(unique[0][1])},
        "split": [
            {"weight": int(split[0][0]), "out_of": int(split[0][1]), "name": first},
            {"weight": int(split[0][3]), "out_of": int(split[0][4]), "name": second},
        ],
        "singles": [
            {"weight": int(weight), "out_of": int(out_of), "name": name}
            for weight, out_of, _, name in singles
        ],
        "supplies": pairs,
    }


def build_unique_chain(policy, rows, entry_json, bonus_json, state_domain):
    """Move the source's ordered uniques and supply bundles out of the main rows, with every rate checked.

    The page publishes effective per-kill rates for the uniques (1/12.1 for the second stage, since the first misses
    most of the time) and per-item rates over the standard table's own denominator (95.11), whose supply rows are
    half the bundle's each. Both are checked against the stated order before anything is exported: a published rate that
    the order does not give raises, rather than export a chain the page does not describe.

    The chain keeps no state between kills. `state_domain` is the table's own id: a consumer that asks for a state
    provider by domain (the Forgotten Four's has real state) registers a stateless one for it, or skips the provider.
    """
    unique_rows = [row for row in rows if row.subsection == "Unique"]
    supply_rows = [row for row in rows if row.subsection == "Supplies"]
    # A contract's own rows (Yami at 1/100 for the contract fights) have a table of their own: left as they are.
    contract = [row for row in rows if row.subsection == "Contract"]
    others = [
        row for row in rows if row.subsection not in ("Unique", "Supplies", "Contract")
    ]
    access = Fraction(policy["unique"]["weight"], policy["unique"]["out_of"])
    # Stage one: the unique table's rows, whose published rate is the access times their share.
    table_rows, rates = [], {}
    for row in unique_rows:
        numerator, denominator = _row_rate(row)
        rates[id(row)] = numerator / denominator
        if rates[id(row)] <= access:
            table_rows.append(row)
    shares = [rates[id(row)] / access for row in table_rows]
    if not table_rows or sum(shares, Fraction(0)) != 1:
        raise ValueError(
            "Published unique table rates disagree with the source's access"
        )
    split = {
        part["name"].casefold(): Fraction(part["weight"], part["out_of"])
        for part in policy["split"]
    }
    horn = [row for row in table_rows if row.name.casefold() in split]
    if (
        len(horn) != 1
        or shares[table_rows.index(horn[0])] != split[horn[0].name.casefold()]
    ):
        raise ValueError(
            "Published unique table rates disagree with the source's split"
        )
    group = [row for row in table_rows if row is not horn[0]]
    if sum((rates[id(row)] / access for row in group), Fraction(0)) != sum(
        (value for name, value in split.items() if name != horn[0].name.casefold()),
        Fraction(0),
    ):
        raise ValueError(
            "Published unique table rates disagree with the source's split"
        )
    # The later stages: each single unique's effective rate is what the earlier stages leave, times its own.
    miss = 1 - access
    stages_rows = []
    remaining = [row for row in unique_rows if row not in table_rows]
    if len(remaining) != len(policy["singles"]):
        raise ValueError("Source single uniques disagree with the published rows")
    for single, row in zip(policy["singles"], remaining):
        if row.name.casefold() != single["name"].casefold():
            raise ValueError(
                "Source single unique order disagrees with the rows: " + row.name
            )
        chance = Fraction(single["weight"], single["out_of"])
        effective = miss * chance
        published = rates[id(row)]
        # The page rounds to a few figures (1/12.1, 1/33, 1/17.07).
        if abs(float(published / effective) - 1) > 0.005:
            raise ValueError(
                "Published rate of %s disagrees with the source's order" % row.name
            )
        miss *= 1 - chance
        stages_rows.append((single, row))
    stages = [
        {
            "key": "tradeable_uniques",
            **policy["unique"],
            "main_max_roll": 0,
            "entries": [],
        }
    ]
    denominator = reduce(
        lambda a, b: a * b // gcd(a, b), [share.denominator for share in shares], 1
    )
    stages[0]["main_max_roll"] = denominator
    for row, share in zip(table_rows, shares):
        stages[0]["entries"].append(
            entry_json(
                replace(
                    row,
                    weight=share.numerator * (denominator // share.denominator),
                    out_of=denominator,
                    published_rarity=row.rarity_raw,
                ),
                out_of=denominator,
            )
        )
    for single, row in stages_rows:
        stages.append(
            {
                "key": re.sub(r"[^a-z0-9]+", "_", single["name"].casefold()).strip("_"),
                "weight": single["weight"],
                "out_of": single["out_of"],
                "main_max_roll": 1,
                "entries": [
                    entry_json(
                        replace(
                            row, weight=1, out_of=1, published_rarity=row.rarity_raw
                        ),
                        out_of=1,
                    )
                ],
            }
        )
    # The standard table's rows: every one over the same denominator, whose weights are the numerators; the supply
    # rows become the bundles. Each pair's items are in half the bundles, so each row is half the bundle's rate.
    denominators = {_row_rate(row)[1] for row in others + supply_rows}
    if len(denominators) != 1:
        raise ValueError("The standard table's rows do not share one denominator")
    pool_denominator = denominators.pop()
    by_name = {row.name.casefold(): row for row in supply_rows}
    pairs = [
        [by_name.get(name.casefold()) for name in pair] for pair in policy["supplies"]
    ]
    if any(row is None for pair in pairs for row in pair) or len(
        supply_rows
    ) != 2 * len(pairs):
        raise ValueError("Source supply alternatives disagree with the published rows")
    halves = {_row_rate(row)[0] for pair in pairs for row in pair}
    if len(halves) != 1:
        raise ValueError("Supply rows do not share one rate")
    bundle_weight = halves.pop() * 2
    bundles = reduce(
        lambda all_, pair: [chosen + [row] for chosen in all_ for row in pair],
        pairs,
        [[]],
    )
    each = bundle_weight / len(bundles)
    pool = sum((_row_rate(row)[0] for row in others), Fraction(0)) + bundle_weight
    # The pool the chain leaves is the page's table over the chance that no stage hit.
    if abs(float(pool / pool_denominator / miss) - 1) > 0.001:
        raise ValueError(
            "The standard table's rows disagree with what the source's chain leaves"
        )
    scale = reduce(
        lambda a, b: a * b // gcd(a, b),
        [each.denominator] + [_row_rate(row)[0].denominator for row in others],
        1,
    )
    total = int(pool * scale)
    main = []
    for row in others:
        weight = _row_rate(row)[0] * scale
        main.append(
            replace(row, weight=int(weight), out_of=total, roll_denominator=total)
        )
    for chosen in bundles:
        lead, *bonus = chosen
        shown = "%s/%s" % (_plain(each), _plain(pool_denominator))
        main.append(
            replace(
                lead,
                weight=int(each * scale),
                out_of=total,
                roll_denominator=total,
                rarity_raw=shown,
                bonus_drops=list(bonus),
            )
        )
    return {
        "type": "ordered_exclusive",
        "state_domain": state_domain,
        "stages": stages,
    }, main + contract


def _plain(value):
    """A Fraction of a decimal as the Wiki would write it (15/8 -> "1.875")."""
    return (
        format(Decimal(value.numerator) / Decimal(value.denominator), "f")
        .rstrip("0")
        .rstrip(".")
    )
