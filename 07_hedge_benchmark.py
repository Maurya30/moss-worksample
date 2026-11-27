"""Does hedging remove the slow first tokens?

Alternates plain and hedged requests (same questions, same warm pool, same index) so
both arms see the same network and server conditions. Every request is grounded in the
Dharma verse index, unique, and has the reply cache off.

Usage: python3 07_hedge_benchmark.py [n_per_arm] [hedge_after_ms]
"""
import json
import sys
import time

from common import ROOT, log, summarize
from hedge import WarmPool, hedged_stream

INDEX = "dharma-verses"
INSTR = "You are Krishna, a calm guide. Answer in one short sentence and name the verse you used."
TOPICS = ["fear", "anger", "duty", "grief", "envy", "doubt", "work", "desire", "the mind", "death", "devotion", "peace",
          "failure", "pride", "loneliness", "patience", "truth", "the self", "action", "letting go"]


def one(pool, i, arm, hedge_ms):
    q = f"What do the scriptures say about {TOPICS[i % len(TOPICS)]}? (run {arm}-{i}-{time.time_ns() % 100000})"
    body = {"model": "moss/fastlane-1", "instructions": INSTR, "input": q, "max_output_tokens": 60}
    info, text = {}, ""
    for kind, val in hedged_stream(body, {"X-Moss-Indexes": INDEX, "X-Moss-Cache": "off"}, pool, hedge_ms):
        if kind == "delta":
            text += val
        elif kind == "done":
            info = val
    return log("hedge", {"arm": arm, "i": i, "ttft_ms": info.get("ttft_ms"), "total_ms": info.get("total_ms"),
                         "hedged": info.get("hedged"), "winner": info.get("winner"), "retrieve_ms": info.get("retrieve_ms"),
                         "warm": info.get("warm"), "errors": info.get("errors"), "final": info.get("final"), "chars": len(text)})


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 200
    hedge_ms = int(sys.argv[2]) if len(sys.argv) > 2 else 350
    pool = WarmPool(size=3)
    time.sleep(1)
    rows = {"plain": [], "hedged": []}
    for i in range(n):
        for arm, ms in (("plain", None), ("hedged", hedge_ms)):
            rows[arm].append(one(pool, i, arm, ms))
            time.sleep(0.75)  # two arms plus hedges stay under 120 requests/min
    summary = {"n_per_arm": n, "hedge_after_ms": hedge_ms}
    for arm, rs in rows.items():
        ok = [r for r in rs if r["ttft_ms"] is not None]
        t = [r["ttft_ms"] for r in ok]
        summary[arm] = {"ok": len(ok), "ttft_ms": summarize(t), "over_500ms": sum(x > 500 for x in t),
                        "over_1000ms": sum(x > 1000 for x in t), "hedges_fired": sum(bool(r["hedged"]) for r in rs),
                        "backup_won": sum(r["winner"] == "backup" for r in rs),
                        "errors": sum(bool(r["errors"]) for r in rs)}
    (ROOT / "logs" / "hedge_summary.json").write_text(json.dumps(summary, indent=1))
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
