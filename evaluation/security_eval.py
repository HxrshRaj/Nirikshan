"""Precision and recall of the security detections on the synthetic labelled logs.

    python evaluation/security_eval.py            # both sets, one line per kind
    python evaluation/security_eval.py --check    # also exit 1 if the test set falls below the floors (CI)

An alert is right when a labelled attack has the same kind, the same account or address, and overlapping times.
Precision = right alerts / all alerts. Recall = attacks with at least one right alert / all attacks.
"""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import datetime
from ipaddress import ip_address, ip_network
from pathlib import Path

from nirikshan.secdetect.detectors import Tuning, detect
from nirikshan.secdetect.events import parse

DATA = Path(__file__).resolve().parent.parent / "src" / "nirikshan" / "secdetect" / "samples"
FLOOR = {"precision": 0.85, "recall": 0.80}


def same_party(entity: str, who: str) -> bool:
    """The same name, or a /24 block that holds the labelled address (attacks spread over neighbouring addresses)."""
    if "/" in entity:
        try:
            return ip_address(who) in ip_network(entity)
        except ValueError:
            return False
    return entity == who


def evaluate(name: str, tuning: Tuning | None = None) -> dict:
    parsed = parse((DATA / f"{name}.log").read_text("utf-8"))
    labels = json.loads((DATA / f"{name}.labels.json").read_text("utf-8"))["events"]
    attacks = [x for x in labels if x["kind"] != "trap"]
    found = detect(parsed.events, tuning)
    rows: dict[str, dict[str, int]] = defaultdict(lambda: {"alerts": 0, "right": 0, "attacks": 0, "caught": 0})
    caught, false_alarms = set(), []
    for f in found:
        hits = [i for i, a in enumerate(attacks) if a["kind"] == f.kind and same_party(f.entity, a["who"])
                and datetime.fromisoformat(a["first"]) <= f.last and f.first <= datetime.fromisoformat(a["last"])]
        rows[f.kind]["alerts"] += 1
        rows[f.kind]["right"] += bool(hits)
        caught.update(hits)
        if not hits:
            note = next((x["note"] for x in labels if x["kind"] == "trap" and x["who"] == f.entity), "unprovoked")
            false_alarms.append(f"{f.kind} {f.entity} ({note})")
    for i, a in enumerate(attacks):
        rows[a["kind"]]["attacks"] += 1
        rows[a["kind"]]["caught"] += i in caught
    total = {k: sum(r[k] for r in rows.values()) for k in ("alerts", "right", "attacks", "caught")}
    return {"lines": len(parsed.events), "skipped": parsed.skipped, "rows": dict(rows), "total": total,
            "precision": total["right"] / max(1, total["alerts"]), "recall": total["caught"] / max(1, total["attacks"]),
            "false_alarms": false_alarms,
            "missed": [f"{a['kind']} {a['who']} ({a['note']})" for i, a in enumerate(attacks) if i not in caught]}


def show(name: str, r: dict) -> None:
    print(f"\n{name}.log (synthetic): {r['lines']} events, {r['skipped']} unreadable lines")
    print(f"  {'kind':22}{'precision':>16}{'recall':>16}")
    for kind, x in [*sorted(r["rows"].items()), ("all", r["total"])]:
        p = f"{x['right']}/{x['alerts']} = {x['right'] / x['alerts']:.2f}" if x["alerts"] else "no alerts"
        print(f"  {kind:22}{p:>16}{x['caught']:>7}/{x['attacks']} = {x['caught'] / max(1, x['attacks']):.2f}")
    print("  false alarms:", "; ".join(r["false_alarms"]) or "none")
    print("  missed:      ", "; ".join(r["missed"]) or "none")


if __name__ == "__main__":
    names = ["dev"] if "--dev" in sys.argv else ["dev", "test"]
    results = {n: evaluate(n) for n in names}
    for n, r in results.items():
        show(n, r)
    if "--check" in sys.argv and any(results["test"][k] < v for k, v in FLOOR.items()):
        print(f"\nBelow the floor {FLOOR}")
        sys.exit(1)
