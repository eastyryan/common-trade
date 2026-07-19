"""Tamper-evident hash chain over journal writes (free, offline).

Each journal line gets:
  audit_prev  — tip hash before this write (or GENESIS)
  audit_hash  — sha256 of (prev + canonical body without audit_* keys)

state/audit_chain_tip.json holds the current tip. verify_chain() walks a
day file and reports breaks. This is not a blockchain and not remote
attestation — it is a free, local integrity signal so silent rewrites of
historical JSONL are detectable.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
TIP_FILE = ROOT / "state" / "audit_chain_tip.json"
GENESIS = "GENESIS"


def _canonical(record: dict) -> str:
    body = {k: v for k, v in record.items()
            if k not in ("audit_prev", "audit_hash")}
    return json.dumps(body, sort_keys=True, default=str, separators=(",", ":"))


def _hash(prev: str, record: dict) -> str:
    material = (prev or GENESIS) + "|" + _canonical(record)
    return hashlib.sha256(material.encode()).hexdigest()


def current_tip() -> str:
    if not TIP_FILE.is_file():
        return GENESIS
    try:
        data = json.loads(TIP_FILE.read_text())
        tip = data.get("tip")
        return str(tip) if tip else GENESIS
    except Exception:
        return GENESIS


def seal(record: dict) -> dict:
    """Return a copy of record with audit_prev / audit_hash set; advance tip."""
    out = dict(record)
    prev = current_tip()
    out["audit_prev"] = prev
    h = _hash(prev, out)
    out["audit_hash"] = h
    TIP_FILE.parent.mkdir(parents=True, exist_ok=True)
    TIP_FILE.write_text(json.dumps({
        "tip": h,
        "prev": prev,
        "subdir": record.get("_audit_subdir"),
    }, indent=2) + "\n")
    return out


def verify_line(record: dict, expected_prev: str | None = None) -> tuple[bool, str]:
    if "audit_hash" not in record or "audit_prev" not in record:
        return False, "missing audit fields"
    prev = str(record["audit_prev"])
    if expected_prev is not None and prev != expected_prev:
        return False, f"prev mismatch: got {prev[:12]} want {expected_prev[:12]}"
    expect = _hash(prev, record)
    if expect != record["audit_hash"]:
        return False, "hash mismatch (record mutated after seal)"
    return True, "ok"


def verify_file(path: Path) -> dict[str, Any]:
    """Walk one JSONL file in chain order. Returns a report dict."""
    report: dict[str, Any] = {
        "path": str(path), "lines": 0, "ok": 0, "bad": 0, "breaks": [],
    }
    if not path.is_file():
        report["error"] = "missing"
        return report
    expected_prev: str | None = None
    for i, line in enumerate(path.read_text().splitlines(), 1):
        if not line.strip():
            continue
        report["lines"] += 1
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            report["bad"] += 1
            report["breaks"].append({"line": i, "reason": "json"})
            continue
        if "audit_hash" not in rec:
            # Pre-chain historical lines — not a break, just unsealed.
            report.setdefault("unsealed", 0)
            report["unsealed"] = report.get("unsealed", 0) + 1
            continue
        ok, reason = verify_line(rec, expected_prev=None)  # per-line integrity
        # Chain continuity only when prior line was sealed.
        if expected_prev is not None and rec.get("audit_prev") != expected_prev:
            report["bad"] += 1
            report["breaks"].append({
                "line": i, "reason": f"chain break: {reason}",
            })
        elif not ok:
            report["bad"] += 1
            report["breaks"].append({"line": i, "reason": reason})
        else:
            report["ok"] += 1
        expected_prev = rec.get("audit_hash")
    report["intact"] = report["bad"] == 0
    return report


if __name__ == "__main__":
    import sys
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "journal" / "trades"
    if target.is_dir():
        for f in sorted(target.glob("*.jsonl")):
            print(json.dumps(verify_file(f), indent=2))
    else:
        print(json.dumps(verify_file(target), indent=2))
