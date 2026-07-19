"""Free dual-source mark cross-check (yfinance vs Stooq).

Institutions do not trust a single free vendor for NAV. This is a cheap
offline-callable check: for a list of tickers, fetch the latest daily close
from two free sources and flag divergences above a threshold.

No API keys. Fail-soft on network errors — a failed cross-check never blocks
a run by itself; it returns a structured report the gather/publish path can
attach for honesty.
"""

from __future__ import annotations

import csv
import io
import json
from datetime import datetime, timezone
from typing import Any
from urllib.request import Request, urlopen

DEFAULT_MAX_DIVERGENCE_PCT = 1.0  # flag if |a-b|/mid > 1%
_UA = "CommonTradeMarkCrosscheck/1.0 (+https://github.com/eastyryan/common-trade)"


def _yf_last_close(ticker: str) -> float | None:
    try:
        import yfinance as yf
        t = yf.Ticker(ticker)
        hist = t.history(period="5d")
        if hist is None or hist.empty:
            return None
        return float(hist["Close"].dropna().iloc[-1])
    except Exception:
        return None


def _stooq_last_close(ticker: str) -> float | None:
    """Stooq daily CSV is free and keyless. US symbols use `.us` suffix."""
    sym = f"{ticker.lower()}.us"
    url = f"https://stooq.com/q/d/l/?s={sym}&i=d"
    try:
        req = Request(url, headers={"User-Agent": _UA})
        with urlopen(req, timeout=12) as resp:
            text = resp.read().decode("utf-8", errors="replace")
        # Last non-empty data row: Date,Open,High,Low,Close,Volume
        rows = list(csv.DictReader(io.StringIO(text)))
        if not rows:
            return None
        close = rows[-1].get("Close") or rows[-1].get("close")
        return float(close) if close not in (None, "", "null") else None
    except Exception:
        return None


def crosscheck_tickers(
    tickers: list[str],
    max_divergence_pct: float = DEFAULT_MAX_DIVERGENCE_PCT,
    sources: tuple[str, str] = ("yfinance", "stooq"),
) -> dict[str, Any]:
    """Compare last closes across two free sources.

    Returns a report with per-ticker rows and a book-level ok flag.
    """
    fetchers = {
        "yfinance": _yf_last_close,
        "stooq": _stooq_last_close,
    }
    a_name, b_name = sources
    fa, fb = fetchers[a_name], fetchers[b_name]
    rows = []
    n_flagged = 0
    n_compared = 0
    for raw in tickers:
        t = str(raw or "").upper().strip()
        if not t:
            continue
        pa, pb = fa(t), fb(t)
        row: dict[str, Any] = {
            "ticker": t,
            a_name: pa,
            b_name: pb,
            "divergence_pct": None,
            "flagged": False,
            "status": "ok",
        }
        if pa is None and pb is None:
            row["status"] = "both_missing"
        elif pa is None or pb is None:
            row["status"] = "single_source"
        else:
            mid = (pa + pb) / 2.0
            if mid <= 0:
                row["status"] = "non_positive"
            else:
                div = abs(pa - pb) / mid * 100.0
                row["divergence_pct"] = round(div, 3)
                n_compared += 1
                if div > max_divergence_pct:
                    row["flagged"] = True
                    row["status"] = "divergence"
                    n_flagged += 1
        rows.append(row)
    return {
        "as_of": datetime.now(timezone.utc).isoformat(),
        "sources": list(sources),
        "max_divergence_pct": max_divergence_pct,
        "n_tickers": len(rows),
        "n_compared": n_compared,
        "n_flagged": n_flagged,
        "ok": n_flagged == 0,
        "rows": rows,
        "note": ("Free dual-source mark check. Flagged names should not be treated "
                 "as hard NAV until investigated; missing sources are not flags."),
    }


def crosscheck_portfolio(portfolio: dict | None = None,
                         max_divergence_pct: float = DEFAULT_MAX_DIVERGENCE_PCT
                         ) -> dict[str, Any]:
    """Cross-check open holdings + a small benchmark set."""
    tickers = ["SPY"]
    if portfolio:
        for p in portfolio.get("positions") or []:
            t = str(p.get("ticker") or "").upper()
            if t and t not in tickers:
                tickers.append(t)
    # Always include a couple of liquid names so a flat book still exercises the path.
    for t in ("AAPL", "MSFT"):
        if t not in tickers:
            tickers.append(t)
    return crosscheck_tickers(tickers, max_divergence_pct=max_divergence_pct)


if __name__ == "__main__":
    print(json.dumps(crosscheck_tickers(["AAPL", "MSFT", "SPY"]), indent=2))
