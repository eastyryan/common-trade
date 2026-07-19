#!/usr/bin/env python3
"""Replay paper fills under the CURRENT cost + risk config (free, offline).

Institutional paper track records get re-valued when cost models change. This
script does a cheap consistency check:

  1. Read journal/trades/*.jsonl fills (and optional state/portfolio.json).
  2. Recompute simulated entry/exit costs with today's execution_costs block.
  3. Report claimed fill economics vs recomputed economics.

It does NOT re-decide trades (no LLM, no validator re-run of theses). It only
answers: "if we mark this history with today's cost model, what changes?"

Usage:
  python -m scripts.portfolio_replay
  python -m scripts.portfolio_replay --json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def _load_costs() -> dict:
    cfg = json.loads((ROOT / "autonomy_config.json").read_text())
    return dict(cfg.get("execution_costs") or {})


def _iter_fills() -> list[dict]:
    fills = []
    trades_dir = ROOT / "journal" / "trades"
    if not trades_dir.is_dir():
        return fills
    for path in sorted(trades_dir.glob("*.jsonl")):
        for line in path.read_text().splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            fill = rec.get("fill") or {}
            order = rec.get("order") or {}
            if not fill:
                continue
            fills.append({
                "ts": rec.get("ts"),
                "run_id": rec.get("run_id"),
                "ticker": fill.get("ticker") or order.get("ticker"),
                "action": fill.get("action") or order.get("action"),
                "fill_price": fill.get("fill_price"),
                "reference_price": order.get("reference_price") or fill.get("reference_price"),
                "atr_pct": order.get("atr_pct") or fill.get("atr_pct"),
                "notional_usd": fill.get("notional_usd") or order.get("position_size_usd"),
                "fees_usd": fill.get("fees_usd") or fill.get("commission_usd"),
                "raw_fill": fill,
                "raw_order": order,
            })
    return fills


def _recompute_slip(costs: dict, ref: float, action: str, atr_pct) -> dict:
    """Mirror simulated_broker slip math without mutating state."""
    from execution import simulated_broker as sim
    slip = sim._effective_slip(costs, atr_pct)
    gap = 0.0
    if str(action).upper() == "BUY":
        gap = float(sim._entry_gap_frac(costs, atr_pct))
        fill = ref * (1.0 + slip + gap)
    else:
        fill = ref * (1.0 - slip)
    return {
        "slip_frac": slip,
        "gap_frac": gap if str(action).upper() == "BUY" else 0.0,
        "implied_fill": round(fill, 4) if ref else None,
    }


def replay() -> dict:
    costs = _load_costs()
    fills = _iter_fills()
    rows = []
    for f in fills:
        ref = f.get("reference_price")
        px = f.get("fill_price")
        action = f.get("action")
        if not isinstance(ref, (int, float)) or ref <= 0:
            rows.append({**f, "status": "no_reference"})
            continue
        if not isinstance(px, (int, float)):
            rows.append({**f, "status": "no_fill_price"})
            continue
        try:
            reco = _recompute_slip(costs, float(ref), str(action), f.get("atr_pct"))
        except Exception as e:
            rows.append({**f, "status": f"recompute_error:{e}"})
            continue
        implied = reco["implied_fill"]
        delta_bps = None
        if implied and implied > 0:
            delta_bps = round((float(px) - implied) / implied * 10_000, 2)
        rows.append({
            "ts": f.get("ts"),
            "ticker": f.get("ticker"),
            "action": action,
            "reference_price": ref,
            "recorded_fill": px,
            "implied_fill_today_costs": implied,
            "delta_bps_vs_today_model": delta_bps,
            "atr_pct": f.get("atr_pct"),
            "status": "ok",
        })
    n_ok = sum(1 for r in rows if r.get("status") == "ok")
    big = [r for r in rows
           if isinstance(r.get("delta_bps_vs_today_model"), (int, float))
           and abs(r["delta_bps_vs_today_model"]) > 25]
    return {
        "n_fills": len(fills),
        "n_compared": n_ok,
        "n_material_delta_gt_25bps": len(big),
        "execution_costs": costs,
        "rows": rows,
        "note": ("Compares recorded fills to what today's execution_costs would "
                 "imply from the same reference price. Large deltas mean the cost "
                 "model or broker path changed — re-baseline the paper book."),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    report = replay()
    if args.json:
        print(json.dumps(report, indent=2, default=str))
    else:
        print(f"fills={report['n_fills']} compared={report['n_compared']} "
              f"material_deltas={report['n_material_delta_gt_25bps']}")
        for r in report["rows"][:20]:
            if r.get("status") != "ok":
                print(f"  {r.get('ticker')} {r.get('action')} {r.get('status')}")
                continue
            print(f"  {r.get('ticker')} {r.get('action')} "
                  f"rec={r.get('recorded_fill')} "
                  f"implied={r.get('implied_fill_today_costs')} "
                  f"delta_bps={r.get('delta_bps_vs_today_model')}")
        if report["n_fills"] == 0:
            print("(no journaled fills yet — empty paper book is fine)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
