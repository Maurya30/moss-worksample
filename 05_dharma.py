"""Moss on a real app: Dharma, my iOS scripture app (github.com/Maurya30/Dharma-App).

Dharma's guide "Krishna" does RAG today as: embed the question, pgvector cosine
search over the verses, put the top 2 verses in the system prompt, stream Claude Haiku.
This script puts the same 2,353 verses in a Moss index and asks the same questions
three ways:

  moss/fastlane-1 grounded in the index          (Moss model + Moss search)
  anthropic/claude-haiku-5.5 grounded            (Dharma's model family + Moss search)
  Dharma's production /chat endpoint             (pgvector + Claude Haiku on Vercel)

It records time to first token for each, the search time Moss reports, and the
top hits from a local Moss query so retrieval quality can be read by eye.

Usage: python3 05_dharma.py index | chat | all        (needs the Moss SDK, Python 3.10+)
Set DHARMA_REPO to a checkout of Dharma-App (default ~/Documents/Dharma-App).
"""
import asyncio
import http.client
import json
import os
import ssl
import sys
import time
from pathlib import Path

from common import load_env, log, stream_response, summarize, ROOT

INDEX = "dharma-verses"
REPO = Path(os.environ.get("DHARMA_REPO", Path.home() / "Documents" / "Dharma-App"))
INSTR = ("You are Krishna, a calm guide in a Hindu scripture app. Answer the person in 2 or 3 short sentences, "
         "drawing only on the verses you are given, and name the verse you used (for example 'Bhagavad Gita 2.47').")

QUESTIONS = [
    "I keep worrying about whether my work will pay off. What should I do?",
    "How do I stop being so attached to outcomes?",
    "I am angry at my brother and I can't let it go.",
    "What does the Gita say happens to the soul when the body dies?",
    "I feel like giving up on my studies.",
    "How should I deal with fear before a big decision?",
    "What is the self according to the Upanishads?",
    "I can't control my mind when I try to meditate.",
    "Is it wrong to want success and money?",
    "Someone I love died last month. How do I carry this grief?",
    "What does it mean to act without desire for the fruits?",
    "How do I know what my duty is?",
    "Which verse talks about the mind being a friend or an enemy?",
    "I feel jealous of my friends' achievements.",
    "What is Om and why is it chanted?",
    "How can I be steady in both success and failure?",
    "What do the Vedas say about Agni?",
    "I am lonely in a new city.",
    "What is the difference between knowledge and devotion as paths?",
    "How do I forgive myself for a mistake?",
]


def load_verses():
    docs = []
    gita = json.loads((REPO / "Dharma" / "gita.json").read_text())
    for ch in gita["chapters"]:
        for v in ch["verses"]:
            if v.get("english"):
                docs.append({"id": f"bg-{v['reference']}", "text": f"Bhagavad Gita {v['reference']}: {v['english']}",
                             "metadata": {"source": "Bhagavad Gita", "ref": v["reference"]}})
    for name in ("upanishads", "rigveda"):
        for v in json.loads((REPO / "Dharma" / f"{name}.json").read_text()):
            if v.get("english"):
                docs.append({"id": v["id"], "text": f"{v['source']} {v['verse']}: {v['english']}",
                             "metadata": {"source": v["source"], "ref": str(v["verse"])}})
    return docs


async def build_index():
    from moss import DocumentInfo, MossClient

    pid, key = load_env()
    client = MossClient(pid, key)
    docs = load_verses()
    t0 = time.time()
    try:
        res = await client.create_index(INDEX, [DocumentInfo(**d) for d in docs], "moss-minilm")
        row = log("dharma", {"step": "create_index", "docs": len(docs), "seconds": round(time.time() - t0, 1), "result": str(res)[:200]})
    except Exception as e:
        row = log("dharma", {"step": "create_index", "docs": len(docs), "seconds": round(time.time() - t0, 1),
                             "error": f"{type(e).__name__}: {e}"[:600]})
    print(json.dumps(row))


def dharma_chat(question, timeout=40):
    """Dharma's production /chat: SSE lines of data: {"text": ...} until [DONE]."""
    body = json.dumps({"message": question, "currentVerse": None, "goals": [], "reflection": None,
                       "conversationHistory": [], "lastOfferingSummary": None}).encode()
    conn = http.client.HTTPSConnection("dharma-backend.vercel.app", timeout=timeout, context=ssl.create_default_context())
    conn.connect()
    t0 = time.perf_counter()
    conn.request("POST", "/chat", body=body, headers={"Content-Type": "application/json", "Accept": "text/event-stream"})
    resp = conn.getresponse()
    out = {"status": resp.status, "ttft_ms": None, "text": ""}
    while resp.status == 200:
        line = resp.readline()
        if not line:
            break
        line = line.strip()
        if not line.startswith(b"data:"):
            continue
        payload = line[5:].strip()
        if payload == b"[DONE]":
            break
        try:
            t = json.loads(payload).get("text", "")
        except Exception:
            continue
        if t and out["ttft_ms"] is None:
            out["ttft_ms"] = (time.perf_counter() - t0) * 1000
        out["text"] += t
    out["total_ms"] = (time.perf_counter() - t0) * 1000
    conn.close()
    return out


async def chat():
    from moss import MossClient, QueryOptions

    pid, key = load_env()
    client = MossClient(pid, key)
    t0 = time.time()
    await client.load_index(INDEX)
    log("dharma", {"step": "load_index locally", "seconds": round(time.time() - t0, 2)})
    cols = {"moss/fastlane-1": [], "anthropic/claude-haiku-5.5": [], "dharma /chat": [], "local_query_ms": [], "retrieve_ms": []}
    for i, q in enumerate(QUESTIONS):
        t1 = time.perf_counter()
        res = await client.query(INDEX, q, QueryOptions(top_k=3))
        local_ms = (time.perf_counter() - t1) * 1000
        hits = [{"id": d.id, "score": round(d.score, 3), "text": d.text[:140]} for d in res.docs]
        row = {"step": "question", "i": i, "q": q, "local_query_ms": round(local_ms, 2), "top_hits": hits}
        cols["local_query_ms"].append(local_ms)
        for model in ("moss/fastlane-1", "anthropic/claude-haiku-5.5"):
            try:
                r = stream_response({"model": model, "instructions": INSTR, "input": q, "max_output_tokens": 160},
                                    {"X-Moss-Indexes": INDEX, "X-Moss-Cache": "off"})
            except Exception as e:
                r = {"error": f"{type(e).__name__}: {e}"}
            h = r.get("headers", {})
            row[model] = {"status": r.get("status"), "ttft_ms": r.get("ttft_ms"), "total_ms": r.get("total_ms"),
                          "retrieve_ms": h.get("x-moss-retrieve-ms"), "usage": r.get("usage"), "final": r.get("final"),
                          "error": r.get("error"), "text": r.get("text", "")[:500], "request_id": h.get("x-moss-request-id")}
            if r.get("ttft_ms"):
                cols[model].append(r["ttft_ms"])
            if model == "moss/fastlane-1" and h.get("x-moss-retrieve-ms"):
                cols["retrieve_ms"].append(float(h["x-moss-retrieve-ms"]))
            time.sleep(0.6)
        try:
            d = dharma_chat(q)
        except Exception as e:
            d = {"error": f"{type(e).__name__}: {e}"}
        row["dharma /chat"] = {k: (v[:500] if k == "text" else v) for k, v in d.items()}
        if d.get("ttft_ms"):
            cols["dharma /chat"].append(d["ttft_ms"])
        log("dharma", row)
        print(i, q[:50], "| local", round(local_ms, 1), "| fastlane", row["moss/fastlane-1"]["ttft_ms"],
              "| haiku", row["anthropic/claude-haiku-5.5"]["ttft_ms"], "| dharma", d.get("ttft_ms"))
        time.sleep(2)  # be gentle with Dharma's rate limiter
    summary = {k: summarize(v) for k, v in cols.items()}
    (ROOT / "logs" / "dharma_summary.json").write_text(json.dumps(summary, indent=1))
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    what = sys.argv[1] if len(sys.argv) > 1 else "all"
    if what in ("index", "all"):
        asyncio.run(build_index())
    if what in ("chat", "all"):
        asyncio.run(chat())
