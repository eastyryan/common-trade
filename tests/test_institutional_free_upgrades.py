"""CommonTrade free institutional paper upgrades (2026-07-19).

Covers: model fingerprint + freeze, liquidity/ADV gates, audit chain,
vol-when-map-populated fail-closed, live-mode dual-control ack.
No network. No paid vendors.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import validator  # noqa: E402
from tools.demand_drivers import driver_for_ticker  # noqa: E402


def buy(ticker="NVDA", size=900.0, entry=100.0, stop=92.0, target=120.0):
    return {
        "ticker": ticker, "action": "BUY", "instrument": "EQUITY",
        "position_size_usd": size, "entry_price_max": entry, "stop_loss": stop,
        "target_price": target, "holding_horizon_days": 30, "confidence": 0.7,
        "risk_reward_ratio": 2.5,
        "thesis": "Clean swing setup with a real catalyst and rising estimates.",
        "macro_context": "Regime supports adding measured long exposure.",
        "variant_perception": ("Consensus sees a fair multiple; I see mispriced "
                               "growth because estimates lag; resolves next print."),
        "thesis_invalidators": {
            "invalidating_print": "EPS guide cut or estimate cuts >5%",
            "invalidating_structure": "Close below the 50-DMA on rising volume",
            "time_box": "If no progress toward thesis in 25 trading days, exit"},
        "demand_driver": driver_for_ticker(ticker),
        "catalysts": ["Earnings in ~3 weeks"],
        "risk_map": "Stop below recent structure; invalid if leadership fails.",
        "scenarios": {"bull": {"price": entry * 1.25, "prob": 0.3},
                      "base": {"price": entry * 1.12, "prob": 0.5},
                      "bear": {"price": entry * 0.92, "prob": 0.2}},
    }


def pf():
    return {"total_equity_usd": 10_000.0, "cash_usd": 10_000.0, "positions": []}


# ---------------------------------------------------------------------------
# model version
# ---------------------------------------------------------------------------

def test_fingerprint_is_stable_and_changes_with_config(tmp_path, monkeypatch):
    from tools import model_version as mv
    monkeypatch.setattr(mv, "ROOT", tmp_path)
    monkeypatch.setattr(mv, "VERSION_FILE", tmp_path / "state" / "model_version.json")
    monkeypatch.setattr(mv, "LOCK_FILE", tmp_path / "state" / "paper_model_lock.json")
    # minimal fingerprint files
    (tmp_path / "state").mkdir()
    for rel in mv._FINGERPRINT_FILES:
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("v1\n")
    (tmp_path / "autonomy_config.json").write_text(json.dumps({
        "hard_rules": {"long_only": True},
        "position_sizing": {"max_position_usd": 1000},
    }))
    a = mv.compute_fingerprint()
    b = mv.compute_fingerprint()
    assert a["fingerprint"] == b["fingerprint"]
    (tmp_path / "validator.py").write_text("v2\n")
    c = mv.compute_fingerprint()
    assert c["fingerprint"] != a["fingerprint"]


def test_lock_on_first_fill_then_drift_blocks_buys(tmp_path, monkeypatch):
    from tools import model_version as mv
    monkeypatch.setattr(mv, "ROOT", tmp_path)
    monkeypatch.setattr(mv, "VERSION_FILE", tmp_path / "state" / "model_version.json")
    monkeypatch.setattr(mv, "LOCK_FILE", tmp_path / "state" / "paper_model_lock.json")
    monkeypatch.setattr(mv, "UNLOCK_FILE", tmp_path / "state" / "MODEL_UNLOCK")
    (tmp_path / "state").mkdir()
    for rel in mv._FINGERPRINT_FILES:
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("baseline\n")
    (tmp_path / "autonomy_config.json").write_text(json.dumps({
        "paper_track_record": {"freeze_model_on_first_trade": True},
        "hard_rules": {},
    }))
    cfg = {"paper_track_record": {"freeze_model_on_first_trade": True}}
    assert mv.lock_on_first_fill("run-1", cfg) is not None
    assert mv.lock_on_first_fill("run-2", cfg) is None  # already locked
    blocks, reason, _ = mv.drift_blocks_buys(cfg)
    assert blocks is False
    (tmp_path / "CLAUDE.md").write_text("changed doctrine\n")
    blocks, reason, _ = mv.drift_blocks_buys(cfg)
    assert blocks is True
    assert "model_version_drift" in (reason or "")
    # unlock accepts new version
    (tmp_path / "state" / "MODEL_UNLOCK").write_text(json.dumps({"ack": True}))
    blocks, reason, _ = mv.drift_blocks_buys(cfg)
    assert blocks is False


# ---------------------------------------------------------------------------
# audit chain
# ---------------------------------------------------------------------------

def test_audit_chain_seals_and_detects_mutation(tmp_path, monkeypatch):
    from tools import audit_chain as ac
    monkeypatch.setattr(ac, "ROOT", tmp_path)
    monkeypatch.setattr(ac, "TIP_FILE", tmp_path / "state" / "audit_chain_tip.json")
    (tmp_path / "state").mkdir()
    r1 = ac.seal({"event": "a", "n": 1})
    r2 = ac.seal({"event": "b", "n": 2})
    assert r1["audit_hash"] and r2["audit_prev"] == r1["audit_hash"]
    ok, _ = ac.verify_line(r1)
    assert ok
    r1_bad = dict(r1)
    r1_bad["n"] = 99  # mutate after seal
    ok, reason = ac.verify_line(r1_bad)
    assert ok is False
    assert "mismatch" in reason


# ---------------------------------------------------------------------------
# liquidity
# ---------------------------------------------------------------------------

def test_liquidity_rejects_oversized_vs_adv():
    from tools.liquidity import liquidity_reasons
    ctx = {"NVDA": {"avg_dollar_volume_20d_usd": 1_000_000}}  # $1M ADV
    # 2% of $1M = $20k; $50k size should fail
    r = liquidity_reasons("NVDA", 50_000, ctx, {
        "enabled": True, "min_adv_usd": 100_000,
        "max_position_pct_of_adv": 0.02, "fail_closed_missing_adv": False,
    })
    assert any("liquidity_position_exceeds_adv_cap" in x for x in r), r


def test_liquidity_rejects_thin_adv():
    from tools.liquidity import liquidity_reasons
    ctx = {"ZZZ": {"avg_dollar_volume_20d_usd": 100_000}}
    r = liquidity_reasons("ZZZ", 500, ctx, {
        "enabled": True, "min_adv_usd": 5_000_000,
        "max_position_pct_of_adv": 0.02,
    })
    assert any("liquidity_adv_too_low" in x for x in r), r


def test_liquidity_missing_adv_fail_open_by_default():
    from tools.liquidity import liquidity_reasons
    r = liquidity_reasons("NVDA", 900, {}, {
        "enabled": True, "fail_closed_missing_adv": False,
    })
    assert r == []


def test_validator_liquidity_gate_binds(monkeypatch):
    real = validator.load_config

    def patched():
        cfg = real()
        cfg["liquidity_controls"] = {
            "enabled": True, "min_adv_usd": 100, "max_position_pct_of_adv": 0.01,
            "fail_closed_missing_adv": False, "fail_closed_on_error": True,
        }
        # Keep freeze from interfering.
        cfg.setdefault("paper_track_record", {})["freeze_model_on_first_trade"] = False
        return cfg
    monkeypatch.setattr(validator, "load_config", patched)
    ctx = {"NVDA": {"atr_pct": 3.0, "avg_dollar_volume_20d_usd": 10_000}}
    # size after risk clamp may change; use a huge size and tiny ADV
    p = buy(size=2000.0)
    r = validator.validate_proposals([p], pf(), ctx)[0]
    assert not r.approved or any("liquidity" in x for x in r.reasons)


# ---------------------------------------------------------------------------
# vol-when-map-populated
# ---------------------------------------------------------------------------

def test_missing_atr_fails_closed_when_map_populated(monkeypatch):
    real = validator.load_config

    def patched():
        cfg = real()
        cfg.setdefault("book_risk", {})["require_volatility_when_map_populated"] = True
        cfg.setdefault("book_risk", {})["require_volatility_data"] = False
        cfg.setdefault("paper_track_record", {})["freeze_model_on_first_trade"] = False
        cfg.setdefault("liquidity_controls", {})["enabled"] = False
        return cfg
    monkeypatch.setattr(validator, "load_config", patched)
    # Map has AMD atr but not NVDA → NVDA BUY must fail closed
    ctx = {"AMD": {"atr_pct": 2.5}}
    r = validator.validate_proposals([buy("NVDA")], pf(), ctx)[0]
    assert any(x.startswith("volatility_data_missing") for x in r.reasons), r.reasons


def test_empty_map_still_fail_open(monkeypatch):
    real = validator.load_config

    def patched():
        cfg = real()
        cfg.setdefault("book_risk", {})["require_volatility_when_map_populated"] = True
        cfg.setdefault("book_risk", {})["require_volatility_data"] = False
        cfg.setdefault("paper_track_record", {})["freeze_model_on_first_trade"] = False
        cfg.setdefault("liquidity_controls", {})["enabled"] = False
        return cfg
    monkeypatch.setattr(validator, "load_config", patched)
    r = validator.validate_proposals([buy()], pf(), {})[0]
    assert not any(x.startswith("volatility_data_missing") for x in r.reasons), r.reasons


# ---------------------------------------------------------------------------
# live mode ack
# ---------------------------------------------------------------------------

def test_live_mode_requires_ack(tmp_path, monkeypatch):
    from runlib import preflight as pfmod
    monkeypatch.setattr(pfmod, "ROOT", tmp_path)
    (tmp_path / "state").mkdir()
    cfg = {
        "mode": {"trading_mode": "live"},
        "paper_track_record": {"require_live_mode_ack": True},
        "schedule": {"run_days": ["Mon", "Tue", "Wed", "Thu", "Fri"],
                     "max_completed_runs_per_day": 99},
        "risk_controls": {"cross_node_lease_enabled": False},
    }
    # Avoid weekday/holiday/lock noise: call the helper directly.
    halt = pfmod._live_mode_ack_ok(cfg)
    assert halt and "MODE_ACK" in halt
    (tmp_path / "state" / "MODE_ACK.json").write_text(
        json.dumps({"mode": "live", "ack": True}))
    assert pfmod._live_mode_ack_ok(cfg) is None
    # paper never needs ack
    cfg["mode"]["trading_mode"] = "paper"
    assert pfmod._live_mode_ack_ok(cfg) is None


# ---------------------------------------------------------------------------
# inject ADV into vol map
# ---------------------------------------------------------------------------

def test_inject_adv_from_scan_rows():
    from tools.liquidity import inject_adv_into_vol_map
    vol = {"NVDA": {"atr_pct": 3.0}}
    scan = {"top_setups": [
        {"ticker": "NVDA", "avg_dollar_volume_20d_usd": 1.2e9},
        {"ticker": "AMD", "avg_dollar_volume_20d_usd": 8e8},
    ]}
    inject_adv_into_vol_map(vol, scan)
    assert vol["NVDA"]["avg_dollar_volume_20d_usd"] == 1.2e9
    assert vol["AMD"]["avg_dollar_volume_20d_usd"] == 8e8


def test_portfolio_replay_handles_empty_book():
    from scripts.portfolio_replay import replay
    report = replay()
    assert report["n_fills"] == 0
    assert "rows" in report
