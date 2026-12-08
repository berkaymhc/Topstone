from typing import Any, Dict

from src.utils.i18n import t


def get_pack_odds(pack_type: str = "normal") -> Dict[str, Any]:
    """Returns localized official Blizzard drop rates & guarantee ceilings for the selected pack type."""
    key = pack_type if pack_type in ("normal", "golden", "signature_golden") else "normal"

    if key == "normal":
        return {
            "pack_type": "normal",
            "label": t("pack.tab_normal"),
            "avg_dust": 102,
            "highlights": [
                {
                    "title": t("pack.rarity_legendary").upper(),
                    "color": "#f97316",
                    "pct": "5.0%",
                    "avg": t("pack.avg_1_in_packs", n=20),
                    "guarantee": t("pack.guar_max_40_first_10"),
                },
                {
                    "title": t("pack.rarity_epic").upper(),
                    "color": "#a855f7",
                    "pct": "21.0%",
                    "avg": t("pack.avg_1_in_packs", n=5),
                    "guarantee": t("pack.guar_le_10"),
                },
            ],
            "rows": [
                {
                    "name": t("pack.rarity_legendary"),
                    "color": "#f97316",
                    "rate": "5.0%",
                    "avg": t("pack.avg_1_in", n=20),
                    "guarantee": t("pack.guar_40_10_short"),
                    "highlight": True,
                    "tooltip": "Average 1 Legendary every 20 packs (~1.0% per card). Guaranteed within 40 packs, and within the first 10 packs of any new expansion.",
                },
                {
                    "name": t("pack.rarity_epic"),
                    "color": "#a855f7",
                    "rate": "21.0%",
                    "avg": t("pack.avg_1_in", n=5),
                    "guarantee": t("pack.guar_packs_short", n=10),
                    "highlight": True,
                    "tooltip": "Average 1 Epic every 5 packs (~4.2% per card). Guaranteed at least 1 Epic within 10 packs.",
                },
                {
                    "name": t("pack.rarity_rare"),
                    "color": "#3b82f6",
                    "rate": "100%",
                    "avg": t("pack.per_pack_val", n="1.14"),
                    "guarantee": t("pack.guar_every_pack"),
                    "highlight": False,
                    "tooltip": "Every pack guarantees at least 1 Rare (or better) card (~22.8% per card).",
                },
                {
                    "name": t("pack.rarity_common"),
                    "color": "#94a3b8",
                    "rate": t("pack.per_card_val", pct=70),
                    "avg": t("pack.per_pack_val", n="3.50"),
                    "guarantee": "—",
                    "highlight": False,
                    "tooltip": "Regular Common cards make up ~70% of individual card drops.",
                },
                {
                    "name": t("pack.rarity_sig_leg"),
                    "color": "#38bdf8",
                    "rate": "0.6%",
                    "avg": t("pack.avg_1_in", n=181),
                    "guarantee": t("pack.guar_packs_short", n=361),
                    "highlight": False,
                    "tooltip": "Replaces a Common slot in Normal Packs. Average ~0.55% per pack (guaranteed within 361 packs).",
                },
                {
                    "name": t("pack.rarity_gold_leg"),
                    "color": "#fbbf24",
                    "rate": "0.6%",
                    "avg": t("pack.avg_1_in", n=181),
                    "guarantee": t("pack.guar_packs_short", n=361),
                    "highlight": False,
                    "tooltip": "Golden Legendary in Normal Packs (~0.55% per pack, guaranteed within 361 packs).",
                },
                {
                    "name": t("pack.rarity_gold_epic"),
                    "color": "#e879f9",
                    "rate": "1.4%",
                    "avg": t("pack.avg_1_in", n=71),
                    "guarantee": t("pack.guar_packs_short", n=142),
                    "highlight": False,
                    "tooltip": "Golden Epic in Normal Packs (~1.4% per pack, guaranteed within 142 packs).",
                },
                {
                    "name": t("pack.rarity_gold_rare"),
                    "color": "#60a5fa",
                    "rate": "6.9%",
                    "avg": t("pack.avg_1_in", n=15),
                    "guarantee": "—",
                    "highlight": False,
                    "tooltip": "Golden Rare in Normal Packs (~1.4% per card, ~1 in 15 packs).",
                },
                {
                    "name": t("pack.rarity_gold_common"),
                    "color": "#cbd5e1",
                    "rate": "7.9%",
                    "avg": t("pack.avg_1_in", n=13),
                    "guarantee": "—",
                    "highlight": False,
                    "tooltip": "Golden Common in Normal Packs (~1.6% per card, ~1 in 13 packs).",
                },
            ],
        }

    if key == "golden":
        return {
            "pack_type": "golden",
            "label": t("pack.tab_golden"),
            "avg_dust": 468,
            "highlights": [
                {
                    "title": t("pack.rarity_gold_leg").upper(),
                    "color": "#fbbf24",
                    "pct": "5.0%",
                    "avg": t("pack.avg_1_in_packs", n=20),
                    "guarantee": t("pack.guar_max_40_first_10"),
                },
                {
                    "title": t("pack.rarity_sig_leg").upper(),
                    "color": "#38bdf8",
                    "pct": "5.0%",
                    "avg": t("pack.avg_1_in_packs", n=20),
                    "guarantee": t("pack.guar_le_40"),
                },
            ],
            "rows": [
                {
                    "name": t("pack.rarity_gold_leg"),
                    "color": "#fbbf24",
                    "rate": "5.0%",
                    "avg": t("pack.avg_1_in", n=20),
                    "guarantee": t("pack.guar_40_10_short"),
                    "highlight": True,
                    "tooltip": "Golden Packs guarantee a Golden Legendary within 40 packs (and within the first 10 Golden packs of a new expansion).",
                },
                {
                    "name": t("pack.rarity_sig_leg"),
                    "color": "#38bdf8",
                    "rate": "5.0%",
                    "avg": t("pack.avg_1_in", n=20),
                    "guarantee": t("pack.guar_packs_short", n=40),
                    "highlight": True,
                    "tooltip": "Standard Golden Packs average 1 Signature Legendary every 20 packs (guaranteed within 40 packs).",
                },
                {
                    "name": t("pack.rarity_gold_epic"),
                    "color": "#c084fc",
                    "rate": "21.0%",
                    "avg": t("pack.avg_1_in", n=5),
                    "guarantee": t("pack.guar_packs_short", n=10),
                    "highlight": True,
                    "tooltip": "Guaranteed at least 1 Golden Epic within 10 Golden Packs.",
                },
                {
                    "name": t("pack.rarity_gold_rare"),
                    "color": "#60a5fa",
                    "rate": "100%",
                    "avg": t("pack.per_pack_val", n="1.14"),
                    "guarantee": t("pack.guar_every_pack"),
                    "highlight": False,
                    "tooltip": "Every Golden Pack guarantees at least 1 Golden Rare or better.",
                },
                {
                    "name": t("pack.rarity_gold_common"),
                    "color": "#cbd5e1",
                    "rate": t("pack.per_card_val", pct=70),
                    "avg": t("pack.per_pack_val", n="3.50"),
                    "guarantee": "—",
                    "highlight": False,
                    "tooltip": "All remaining cards in a Golden Pack are Golden Commons.",
                },
            ],
        }

    return {
        "pack_type": "signature_golden",
        "label": t("pack.tab_sig_golden"),
        "avg_dust": 580,
        "highlights": [
            {
                "title": t("pack.rarity_sig_leg").upper(),
                "color": "#38bdf8",
                "pct": "15.1%",
                "avg": t("pack.avg_1_in_packs", n=7),
                "guarantee": t("pack.guar_le_14"),
            },
            {
                "title": t("pack.rarity_gold_epic").upper(),
                "color": "#c084fc",
                "pct": "21.0%",
                "avg": t("pack.avg_1_in_packs", n=5),
                "guarantee": t("pack.guar_le_10"),
            },
        ],
        "rows": [
            {
                "name": t("pack.rarity_sig_leg"),
                "color": "#38bdf8",
                "rate": "15.1%",
                "avg": t("pack.avg_1_in", n=7),
                "guarantee": t("pack.guar_packs_short", n=14),
                "highlight": True,
                "tooltip": "Signature Golden Packs have a boosted 15.1% Signature Legendary average rate with a 14-pack hard guarantee.",
            },
            {
                "name": t("pack.rarity_gold_leg"),
                "color": "#fbbf24",
                "rate": "5.0%",
                "avg": t("pack.avg_1_in", n=20),
                "guarantee": t("pack.guar_40_10_short"),
                "highlight": True,
                "tooltip": "Independent Golden Legendary guarantee (max 40 packs / first 10 packs).",
            },
            {
                "name": t("pack.rarity_gold_epic"),
                "color": "#c084fc",
                "rate": "21.0%",
                "avg": t("pack.avg_1_in", n=5),
                "guarantee": t("pack.guar_packs_short", n=10),
                "highlight": True,
                "tooltip": "Guaranteed at least 1 Golden Epic within 10 packs.",
            },
            {
                "name": t("pack.rarity_gold_rare"),
                "color": "#60a5fa",
                "rate": "100%",
                "avg": t("pack.per_pack_val", n="1.14"),
                "guarantee": t("pack.guar_every_pack"),
                "highlight": False,
                "tooltip": "Guaranteed at least 1 Golden Rare or better per pack.",
            },
            {
                "name": t("pack.rarity_gold_common"),
                "color": "#cbd5e1",
                "rate": t("pack.per_card_val", pct=65),
                "avg": t("pack.per_pack_val", n="3.25"),
                "guarantee": "—",
                "highlight": False,
                "tooltip": "Remaining slots are Golden Commons.",
            },
        ],
    }
