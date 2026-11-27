"""Time to first token on /v1/responses, with and without retrieval.

Every request streams, uses a unique prompt (so the reply cache cannot answer it)
and sends X-Moss-Cache: off. Requests go one at a time, 0.6 s apart, to stay under
the documented 120 requests/min. Each mode is run on a fresh connection per request
and again on one kept-alive connection.

Usage: python3 01_inference_latency.py [n_per_mode]
"""
import http.client
import json
import ssl
import sys
import time

from common import HOST, ROOT, log, stream_response, summarize

INDEX = "worksample-faq"
MODEL = "moss/fastlane-1"
INSTR = "You are the support agent for Tessel Cycles. Answer in one short sentence."
QUESTIONS = [q["q"] for q in json.loads((ROOT / "data" / "questions.json").read_text())]

MODES = {
    "plain": {},
    "grounded": {"X-Moss-Indexes": INDEX},
    "indexed_retrieve_off": {"X-Moss-Indexes": INDEX, "X-Moss-Retrieve": "off"},
}


def run(mode, headers, n, keepalive):
    rows = []
    conn = None
    if keepalive:
        conn = http.client.HTTPSConnection(HOST, timeout=120, context=ssl.create_default_context())
        conn.connect()
    for i in range(n):
        q = f"{QUESTIONS[i % len(QUESTIONS)]} (ref {mode}-{int(keepalive)}-{i}-{time.time_ns() % 100000})"
        body = {"model": MODEL, "instructions": INSTR, "input": q, "max_output_tokens": 80}
        try:
            r = stream_response(body, {**headers, "X-Moss-Cache": "off"}, conn=conn)
        except Exception as e:
            r = {"status": None, "error": f"{type(e).__name__}: {e}"}
            if keepalive:  # reopen after a broken connection
                conn = http.client.HTTPSConnection(HOST, timeout=120, context=ssl.create_default_context())
                conn.connect()
        h = r.get("headers", {})
        rec = log("inference_latency", {
            "mode": mode, "keepalive": keepalive, "i": i, "status": r.get("status"),
            "connect_ms": r.get("connect_ms"), "ttfb_ms": r.get("ttfb_ms"), "ttft_ms": r.get("ttft_ms"),
            "total_ms": r.get("total_ms"), "retrieve_ms": h.get("x-moss-retrieve-ms"),
            "request_id": h.get("x-moss-request-id"), "usage": r.get("usage"), "final": r.get("final"),
            "error": r.get("error"), "text": (r.get("text") or "")[:200],
            "ratelimit_remaining": h.get("x-ratelimit-remaining-requests"),
        })
        rows.append(rec)
        time.sleep(0.6)
    if conn:
        conn.close()
    return rows


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 40
    summary = {}
    for keepalive in (False, True):
        for mode, headers in MODES.items():
            rows = run(mode, headers, n, keepalive)
            ok = [r for r in rows if r["status"] == 200 and r["final"] == "response.completed"]
            key = f"{mode}/{'keepalive' if keepalive else 'fresh'}"
            summary[key] = {
                "ok": len(ok), "sent": len(rows),
                "connect_ms": summarize([r["connect_ms"] for r in ok]) if not keepalive else None,
                "ttft_ms": summarize([r["ttft_ms"] for r in ok]),
                "total_ms": summarize([r["total_ms"] for r in ok]),
                "retrieve_ms": summarize([float(r["retrieve_ms"]) for r in ok if r["retrieve_ms"]]),
            }
            print(key, json.dumps(summary[key]))
    (ROOT / "logs" / "inference_latency_summary.json").write_text(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
