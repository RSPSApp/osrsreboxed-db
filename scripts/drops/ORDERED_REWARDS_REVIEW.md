# Ordered Forgotten Four rewards

The canonical Wiki overview on Duke Sucellus, The Leviathan, The Whisperer and Vardorvis states a replacement chain: tradeable uniques, orb, first-only tablet, quartz, supply bundle, then resources. The parser validates that structural contract and the published unique distribution rather than matching NPC IDs. Source material is the checked-in monster Wiki page-text cache.

Jagex's [Desert Treasure II tweaks and drop rates](https://secure.runescape.com/m=news/desert-treasure-ii---tweaks-and-drop-rates?oldschool=1) establishes that failed accesses always reach resources. The cached resource rows total 78/100 and contain no Nothing outcome. We infer the conditional resource distribution by retaining their integer relative weights and setting the accessed pool denominator to their sum (78). Each row retains `published_rarity` and declares `weight_basis: conditional_pool`. This is an explicit inference from the guaranteed fallback, not a newly asserted absolute per-kill rate. No missing resource item or Nothing outcome is invented.

A unique-table hit chooses one of 24 slots: nine vestige progress, nine chromium ingot, three boss weapon component and one for each Virtus piece. Vestige progress awards one gold ring, then two gold rings, then the vestige, resetting on the third hit. State is per player and canonical boss table.

Pets roll independently. The four clue tiers are one exclusive tertiary group with total access 1/40. Supplies resolve as one bundle. Existing perfect-kill resource quantity conditions remain executable by the consumer.

Tablet and quartz pre-first-receipt scaling is unresolved. Tablet executes the documented 1/25 base. Quartz executes 1/200 before 300 recorded kills, the documented 1/50 endpoint at 300 or more recorded kills before first receipt, and 1/200 after first receipt. No intermediate interpolation is invented. The provider queries the canonical Combat Achievements count as recorded when rewards roll, without adding a guessed current-kill offset. First receipt is persisted from rewards only; ownership does not infer historic receipts. The runtime validates state before RNG and commits only after the complete reward outcome resolves, failing closed when the provider or saved state is invalid.

Validation: corpus and schema regressions cover all four tables; whole exports run twice from the same inputs must match byte-for-byte. The import preserves all 3,092 NPC mappings and 1,112 tables, changing only the four tables above.

# Yama's ordered uniques and supply bundle

Yama's drop section states the same kind of order, with its own stages: roll the unique drop table (1/120; three armour pieces share 3/5 of it and the horn has 2/5), then the dossier (1/12), the forgotten lockbox (1/30) and oathplate shards (1/15), each only if the stages before missed, then the standard table. `parse_unique_chain_policy` reads that order from the page text (the structure, not the page's name) and `build_unique_chain` exports it as an `ordered_exclusive` chain with `state_domain: yama`; it has no persisted state.

The page's per-kill rates for the uniques (2/600, 1/12.1, 1/33, 1/17.07) are checked against the order: each must be what the earlier stages leave times its own chance, to the figures the page rounds to. A rate the order does not give raises, so no chain the page disagrees with is exported.

The supplies are one bundle (the page: "a 15/95.11 chance of getting a supply drop. It will include" an item of each of three "Either ... or ..." lines). The page lists the six items at 7.5/95.11 each, which is half the bundle's rate, since each is in half of the bundles. The six rows become the 8 bundles they can make, one item of each pair as the row and the other two as `bonus_drops`, each at 15/8 slots of the standard table's 78. The standard rows' weights are the page's numerators over 95.11, so all weights are scaled by 8 to be whole (main_max_roll 624). The 78 is checked against the page's own 95.11: 78/95.11 is the chance that no stage hit, (119/120)(11/12)(29/30)(14/15), within 0.1%. A contract's own rows (Yami at 1/100) keep their separate roll.

Before this, the six supply rows were separate rows of 8/111 (7.5 rounded up), so a standard roll gave one of them and 43% did, against the page's 15.8% of kills; and the unique rows were separate rolls, which let a kill hold a dossier and a standard row.
