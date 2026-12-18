"""Client-name normalisation, fund-family rollup and tier classification.

Exchange feeds spell the same institution several ways in the same file
("ICICI PRUDENTIAL LIFE INSURANCE COMPANY LIMITED" vs
 "ICICI PRUDENTIAL LIFE INSURANCECOMPANY LTD."), and split one economic actor
across a dozen legal vehicles (14 separate Fidelity entities in one Meesho
sheet). Grouping on the raw string therefore understates every real buyer.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from .config import Config, load_config

TIERS = ("CONVICTION", "AGENCY", "HEDGE", "EXIT", "STRATEGIC", "PROMOTER", "OTHER")

# Tiers whose buying is treated as real balance-sheet accumulation.
CONVICTION_TIERS = ("CONVICTION",)

_PUNCT = re.compile(r"[^A-Z0-9&/ ]+")
_WS = re.compile(r"\s+")
# Only a trailing "A/C <scheme name>" is noise. "ON ACCOUNT OF THE GOVERNMENT
# PENSION FUND GLOBAL" is not — it carries the tier signal.
# Runs after whitespace collapsing, so a single literal space is enough.
_ACCOUNT_TAIL = re.compile(r" A/C .*$")


@dataclass(frozen=True)
class Entity:
    raw: str
    name: str          # normalised, human-readable
    key: str           # canonical: legal suffixes stripped, used for dedupe
    family: str        # canonical economic actor
    tier: str


class EntityResolver:
    def __init__(self, cfg: Config | None = None) -> None:
        self.cfg = cfg or load_config()
        inst: dict[str, Any] = self.cfg.institutions
        self._typos = [
            (re.compile(k, re.I), v) for k, v in (inst.get("typo_fixes") or {}).items()
        ]
        self._suffixes = [
            re.compile(p) for p in (inst.get("strip_suffixes") or [])
        ]
        self._tier_rules = [
            (rule["tier"], [re.compile(p) for p in rule.get("patterns", [])])
            for rule in (inst.get("tier_rules") or [])
        ]
        self._families = [
            (
                fam["name"],
                fam.get("default_tier", "OTHER"),
                [re.compile(p) for p in fam.get("patterns", [])],
            )
            for fam in (inst.get("families") or [])
        ]

    # ------------------------------------------------------------------ #

    def normalise(self, raw: Any) -> str:
        """Uppercase, repair known typos, drop punctuation and account tails."""
        if raw is None:
            return ""
        text = str(raw).strip().upper()
        if not text or text in {"NAN", "NONE"}:
            return ""
        for pattern, repl in self._typos:
            text = pattern.sub(repl, text)
        text = text.replace("&", " AND ")
        text = _PUNCT.sub(" ", text)
        text = _WS.sub(" ", text).strip()
        text = _ACCOUNT_TAIL.sub("", text).strip()
        return text

    def canonical(self, normalised: str) -> str:
        """Normalised name with legal-form noise removed (for exact grouping)."""
        text = normalised
        for pattern in self._suffixes:
            text = pattern.sub(" ", text)
        return _WS.sub(" ", text).strip()

    def family_of(self, normalised: str) -> tuple[str | None, str | None]:
        for name, default_tier, patterns in self._families:
            if any(p.search(normalised) for p in patterns):
                return name, default_tier
        return None, None

    def tier_of(self, normalised: str) -> str:
        for tier, patterns in self._tier_rules:
            if any(p.search(normalised) for p in patterns):
                return tier
        return "OTHER"

    @lru_cache(maxsize=8192)
    def resolve(self, raw: str) -> Entity:
        norm = self.normalise(raw)
        if not norm:
            return Entity(raw=str(raw), name="", key="", family="UNKNOWN", tier="OTHER")

        tier = self.tier_of(norm)
        family, family_tier = self.family_of(norm)

        if tier == "OTHER" and family_tier:
            tier = family_tier
        key = self.canonical(norm) or norm
        if family is None:
            family = key

        return Entity(raw=str(raw), name=norm, key=key, family=family, tier=tier)


@lru_cache(maxsize=1)
def _promoter_map() -> dict[str, list[re.Pattern]]:
    cfg = load_config()
    raw = cfg.institutions.get("promoters") or {}
    return {
        str(stock).strip().upper(): [re.compile(p) for p in (patterns or [])]
        for stock, patterns in raw.items()
    }


def is_promoter(stock_key: str, client_name: str) -> bool:
    """Is this client the declared promoter of this specific stock?"""
    patterns = _promoter_map().get(str(stock_key).strip().upper())
    if not patterns:
        return False
    return any(p.search(client_name) for p in patterns)


_STOCK_SUFFIX = re.compile(r"\b(LTD|LIMITED|LTDS|PVT|PRIVATE|CORP|CORPORATION)\b")


@lru_cache(maxsize=4096)
def normalise_stock(name: str) -> str:
    """Canonical stock identity.

    The daily sheet says "Biocon Ltd." and a StockDeals filename says "Biocon".
    Without one key the ledger treats them as two companies and cross-run
    history — the entire point of keeping a ledger — silently splits.
    """
    if not name:
        return ""
    text = str(name).strip().upper()
    text = text.replace("&", " AND ")
    text = _PUNCT.sub(" ", text)
    text = _STOCK_SUFFIX.sub(" ", text)
    text = re.sub(r"^THE\s+", "", text)
    return _WS.sub(" ", text).strip()


@lru_cache(maxsize=4)
def get_resolver() -> EntityResolver:
    return EntityResolver()


def resolve_series(values) -> tuple[list[str], list[str], list[str], list[str]]:
    """Returns (normalised, dedupe key, family, tier) lists."""
    resolver = get_resolver()
    names, keys, families, tiers = [], [], [], []
    for v in values:
        ent = resolver.resolve(str(v))
        names.append(ent.name)
        keys.append(ent.key)
        families.append(ent.family)
        tiers.append(ent.tier)
    return names, keys, families, tiers
