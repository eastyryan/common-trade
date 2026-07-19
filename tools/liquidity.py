"""Liquidity / capacity helpers for free ADV-based position caps.

Uses the scanner's already-computed 20-session median dollar volume
(`avg_dollar_volume_20d_usd`) so no paid data vendor is required. Pure
functions — unit-testable offline.
"""

from __future__ import annotations

from typing import Any


DEFAULTS = {
    "enabled": True,
    "min_adv_usd": 5_000_000.0,          # $5M median dollar volume floor
    "max_position_pct_of_adv": 0.02,     # 2% of ADV — conservative for swing
    "fail_closed_missing_adv": False,    # True only once coverage is proven
}


def adv_from_context(ticker: str, market_context: dict | None) -> float | None:
    """Read ADV for a ticker from the validator market_context map."""
    if not market_context:
        return None
    row = market_context.get(str(ticker).upper())
    if not isinstance(row, dict):
        return None
    for key in ("avg_dollar_volume_20d_usd", "adv_usd", "median_dollar_volume_20d"):
        v = row.get(key)
        if isinstance(v, (int, float)) and v > 0:
            return float(v)
    return None


def liquidity_reasons(
    ticker: str,
    position_size_usd: float,
    market_context: dict | None,
    cfg_block: dict | None = None,
) -> list[str]:
    """Return rejection reasons (empty if ok / not applicable)."""
    cfg = {**DEFAULTS, **(cfg_block or {})}
    if not cfg.get("enabled", True):
        return []
    if not isinstance(position_size_usd, (int, float)) or position_size_usd <= 0:
        return []
    adv = adv_from_context(ticker, market_context)
    reasons: list[str] = []
    if adv is None:
        if cfg.get("fail_closed_missing_adv"):
            reasons.append(
                f"liquidity_adv_missing:{ticker} — no 20d median dollar volume "
                f"in market_context; cannot enforce capacity cap")
        return reasons
    min_adv = float(cfg.get("min_adv_usd") or 0)
    if min_adv > 0 and adv < min_adv:
        reasons.append(
            f"liquidity_adv_too_low:{ticker} adv=${adv:,.0f} < "
            f"min_adv=${min_adv:,.0f}")
    max_pct = float(cfg.get("max_position_pct_of_adv") or 0)
    if max_pct > 0 and position_size_usd > adv * max_pct + 1e-9:
        cap = adv * max_pct
        reasons.append(
            f"liquidity_position_exceeds_adv_cap:{ticker} size=${position_size_usd:,.0f} "
            f"> {max_pct:.1%} of ADV ${adv:,.0f} (cap ${cap:,.0f})")
    return reasons


def inject_adv_into_vol_map(vol: dict, scan: dict) -> dict:
    """Copy ADV from scan rows onto the per-ticker volatility/market_context map.

    Mutates and returns `vol`. Safe on missing fields.
    """
    if not isinstance(vol, dict):
        return {}
    scan = scan or {}
    # Prefer full scanned rows when present.
    rows = []
    for key in ("scanned", "top_setups", "contrarian_setups", "deep_value",
                "supplier_pullbacks", "all_rows"):
        block = scan.get(key)
        if isinstance(block, list):
            rows.extend(block)
    by_ticker: dict[str, Any] = {}
    for r in rows:
        if not isinstance(r, dict):
            continue
        t = str(r.get("ticker") or "").upper()
        if not t:
            continue
        adv = r.get("avg_dollar_volume_20d_usd")
        if isinstance(adv, (int, float)) and adv > 0:
            by_ticker[t] = float(adv)
    # Some bundles stash a dedicated map.
    for t, adv in (scan.get("adv_by_ticker") or {}).items():
        if isinstance(adv, (int, float)) and adv > 0:
            by_ticker[str(t).upper()] = float(adv)
    for t, adv in by_ticker.items():
        vol.setdefault(t, {})["avg_dollar_volume_20d_usd"] = adv
    return vol
