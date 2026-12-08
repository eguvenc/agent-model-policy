#!/usr/bin/env python3
"""
Summarise logs/openrouter-costs.jsonl by model, by agent and by day.

    python3 tools/cost_report.py
    python3 tools/cost_report.py --since 2026-12-01 --log path/to/file.jsonl
"""

import argparse
import json
from collections import defaultdict
from pathlib import Path

DEFAULT_LOG = Path(__file__).resolve().parent.parent / "logs" / "openrouter-costs.jsonl"


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--log", default=str(DEFAULT_LOG))
    p.add_argument("--since", help="YYYY-MM-DD")
    a = p.parse_args()

    by_model = defaultdict(lambda: [0, 0, 0, 0.0])   # requests, in, out, cost
    by_agent = defaultdict(lambda: [0, 0.0, 0])      # requests, cost, escalations
    by_day = defaultdict(float)
    unknown, blocked, violations = 0, defaultdict(int), 0
    escalations = []
    for line in Path(a.log).read_text().splitlines():
        r = json.loads(line)
        if a.since and r["ts"][:10] < a.since:
            continue
        violations += bool(r.get("policy_violation"))
        if r.get("blocked"):
            blocked[r["blocked"]] += 1
            continue
        agent = by_agent[r.get("agent", "main")]
        agent[0] += 1
        if r.get("escalation"):
            agent[2] += 1
            escalations.append(r)
        if r.get("cost_usd") is None:
            unknown += 1
            continue
        agent[1] += r["cost_usd"]
        s = by_model[r.get("model") or r["requested_model"]]
        s[0] += 1
        s[1] += r.get("tokens_prompt") or 0
        s[2] += r.get("tokens_completion") or 0
        s[3] += r["cost_usd"]
        by_day[r["ts"][:10]] += r["cost_usd"]

    total = sum(s[3] for s in by_model.values())
    share = lambda c: f"{c / total:.0%}" if total else "-"

    print(f"{'model':36} {'reqs':>6} {'in tok':>10} {'out tok':>9} {'cost $':>10} {'share':>6}")
    for model, (n, i, o, c) in sorted(by_model.items(), key=lambda kv: -kv[1][3]):
        print(f"{model:36} {n:>6} {i:>10} {o:>9} {c:>10.4f} {share(c):>6}")
    print(f"{'TOTAL':36} {sum(s[0] for s in by_model.values()):>6} {'':>10} {'':>9} {total:>10.4f}")

    print(f"\n{'agent':20} {'reqs':>6} {'cost $':>10} {'share':>6} {'escalated':>10}")
    for name, (n, c, e) in sorted(by_agent.items(), key=lambda kv: -kv[1][1]):
        print(f"{name:20} {n:>6} {c:>10.4f} {share(c):>6} {e:>10}")

    print("\nby day:")
    for day, c in sorted(by_day.items()):
        print(f"  {day}  ${c:.4f}")

    if escalations:
        print("\nescalations (agent asked for a stronger model):")
        for r in escalations[-10:]:
            print(f"  {r['ts']}  {r.get('agent', '?'):18} {r['escalation']}")
    if violations or blocked:
        print(f"\npolicy: {violations} request(s) for models outside AGENTS.md; "
              f"blocked: {dict(blocked) or 0}")
    if unknown:
        print(f"\n{unknown} request(s) without a cost (failed, or record not found)")


if __name__ == "__main__":
    main()
