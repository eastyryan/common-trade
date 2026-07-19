"""Paper model version fingerprint + optional freeze for track-record integrity.

WHY THIS EXISTS (institutional paper bar, free)

An institutional paper book is only credible if the decision surface that produced
the P&L can be named. Without a fingerprint, every CLAUDE.md edit, every risk
config tweak, and every validator change silently redefines "the model" mid-track-
record. Absolute P&L then mixes strategy versions and becomes unusable for capital
allocation decisions.

This module is deliberately free and offline:
  * hashes risk-relevant files already in the repo (no external services)
  * writes state/model_version.json every time it is asked
  * optionally LOCKS the fingerprint on the first filled trade so later drift
    blocks new BUYs until an explicit unlock (exits never blocked)

It does NOT stop research. It stops pretending two different rulebooks are one
continuous paper track record.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent

# Files that change the paper decision surface. Order is stable for hashing.
_FINGERPRINT_FILES = (
    "autonomy_config.json",
    "CLAUDE.md",
    "validator.py",
    "tools/book_risk.py",
    "execution/simulated_broker.py",
    "execution/exit_guard.py",
)

# Config keys whose values affect risk / fills. Nested blocks hashed as canonical JSON.
_RISK_CONFIG_KEYS = (
    "hard_rules",
    "swing_rules",
    "position_sizing",
    "trade_quality_requirements",
    "theme_risk",
    "book_risk",
    "regime_gate",
    "learning_controls",
    "risk_controls",
    "execution_costs",
    "liquidity_controls",
    "paper_track_record",
    "mode",
)

VERSION_FILE = ROOT / "state" / "model_version.json"
LOCK_FILE = ROOT / "state" / "paper_model_lock.json"
UNLOCK_FILE = ROOT / "state" / "MODEL_UNLOCK"


def _file_sha(path: Path) -> str | None:
    if not path.is_file():
        return None
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def _risk_config_digest(cfg: dict | None = None) -> str:
    if cfg is None:
        try:
            cfg = json.loads((ROOT / "autonomy_config.json").read_text())
        except Exception:
            cfg = {}
    payload = {k: cfg.get(k) for k in _RISK_CONFIG_KEYS}
    raw = json.dumps(payload, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def compute_fingerprint(cfg: dict | None = None) -> dict[str, Any]:
    """Stable short fingerprint of the paper decision surface."""
    parts: dict[str, str | None] = {}
    for rel in _FINGERPRINT_FILES:
        parts[rel] = _file_sha(ROOT / rel)
    parts["risk_config"] = _risk_config_digest(cfg)
    material = json.dumps(parts, sort_keys=True, separators=(",", ":"))
    full = hashlib.sha256(material.encode()).hexdigest()
    return {
        "fingerprint": full[:20],
        "fingerprint_full": full,
        "parts": parts,
        "computed_at": datetime.now(timezone.utc).isoformat(),
        "files": list(_FINGERPRINT_FILES),
    }


def write_current(cfg: dict | None = None) -> dict[str, Any]:
    """Persist the current fingerprint for dashboards / journals."""
    info = compute_fingerprint(cfg)
    VERSION_FILE.parent.mkdir(parents=True, exist_ok=True)
    VERSION_FILE.write_text(json.dumps(info, indent=2) + "\n")
    return info


def load_lock() -> dict | None:
    if not LOCK_FILE.is_file():
        return None
    try:
        data = json.loads(LOCK_FILE.read_text())
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def lock_on_first_fill(run_id: str, cfg: dict | None = None) -> dict | None:
    """If freeze is enabled and no lock exists, freeze the current fingerprint.

    Returns the lock dict when a new lock is written, else None.
    """
    ptr = (cfg or {}).get("paper_track_record") if cfg else None
    if ptr is None:
        try:
            ptr = json.loads((ROOT / "autonomy_config.json").read_text()).get(
                "paper_track_record") or {}
        except Exception:
            ptr = {}
    if not (ptr or {}).get("freeze_model_on_first_trade", True):
        return None
    if load_lock() is not None:
        return None
    info = compute_fingerprint(cfg)
    lock = {
        "fingerprint": info["fingerprint"],
        "fingerprint_full": info["fingerprint_full"],
        "locked_at": datetime.now(timezone.utc).isoformat(),
        "locked_by_run": run_id,
        "parts": info["parts"],
        "note": ("Paper model frozen at first fill. New BUYs blocked on fingerprint "
                 "drift until state/MODEL_UNLOCK exists with matching fingerprint "
                 "or ack=true. Exits are never blocked."),
    }
    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    LOCK_FILE.write_text(json.dumps(lock, indent=2) + "\n")
    return lock


def _unlock_accepts(current_fp: str, locked_fp: str) -> bool:
    if not UNLOCK_FILE.is_file():
        return False
    try:
        raw = UNLOCK_FILE.read_text().strip()
        if not raw:
            return False
        if raw.lower() in {"ack", "true", "1", "acknowledge"}:
            return True
        data = json.loads(raw)
        if not isinstance(data, dict):
            return False
        if data.get("ack") is True:
            return True
        target = str(data.get("fingerprint") or data.get("target") or "")
        return target in (current_fp, locked_fp, "any")
    except Exception:
        # Plain-text fingerprint on one line also counts.
        try:
            text = UNLOCK_FILE.read_text().strip()
            return text in (current_fp, locked_fp, "any", "ack")
        except Exception:
            return False


def drift_blocks_buys(cfg: dict | None = None) -> tuple[bool, str | None, dict]:
    """Return (blocks, reason, detail).

    blocks=True only when a lock exists, freeze is enabled, fingerprints differ,
    and no valid MODEL_UNLOCK is present. Exits must ignore this entirely.
    """
    ptr = {}
    if cfg is not None:
        ptr = cfg.get("paper_track_record") or {}
    else:
        try:
            ptr = json.loads((ROOT / "autonomy_config.json").read_text()).get(
                "paper_track_record") or {}
        except Exception:
            ptr = {}
    detail = write_current(cfg)
    if not ptr.get("freeze_model_on_first_trade", True):
        return False, None, detail
    lock = load_lock()
    if not lock:
        return False, None, detail
    locked_fp = str(lock.get("fingerprint") or "")
    current_fp = str(detail.get("fingerprint") or "")
    if not locked_fp or locked_fp == current_fp:
        return False, None, detail
    if _unlock_accepts(current_fp, locked_fp):
        # Explicit re-lock at the new fingerprint so the unlock is one-shot.
        new_lock = {
            **lock,
            "fingerprint": current_fp,
            "fingerprint_full": detail.get("fingerprint_full"),
            "parts": detail.get("parts"),
            "relocked_at": datetime.now(timezone.utc).isoformat(),
            "previous_fingerprint": locked_fp,
            "note": "Relocked after MODEL_UNLOCK acknowledged drift.",
        }
        LOCK_FILE.write_text(json.dumps(new_lock, indent=2) + "\n")
        try:
            UNLOCK_FILE.unlink(missing_ok=True)
        except Exception:
            pass
        return False, None, detail
    reason = (
        f"model_version_drift:paper fingerprint {current_fp} != locked "
        f"{locked_fp} (locked_at={lock.get('locked_at')}). Write "
        f"state/MODEL_UNLOCK with {{\"ack\": true}} or the new fingerprint to "
        f"accept a new paper model version. Exits unaffected."
    )
    return True, reason, detail


if __name__ == "__main__":
    print(json.dumps(write_current(), indent=2))
