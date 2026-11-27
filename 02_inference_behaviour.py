"""Checks the Inference API against what the docs say. Each check logs what was
sent, what the docs promise and what came back, to logs/inference_behaviour.jsonl.

Usage: python3 02_inference_behaviour.py [check ...]   (no args = all)
"""
import json
import sys
import threading
import time

from common import ROOT, call, load_env, log, stream_response

INDEX = "worksample-faq"
MODEL = "moss/fastlane-1"
INSTR = "You are the support agent for Tessel Cycles. Answer in one short sentence."
QA = json.loads((ROOT / "data" / "questions.json").read_text())


def text_of(body):
    """Pull the reply text out of a Responses object."""
    if not isinstance(body, dict):
        return ""
    if body.get("output_text"):
        return body["output_text"]
    out = []
    for item in body.get("output", []) or []:
        for part in item.get("content", []) or []:
            if part.get("type") == "output_text":
                out.append(part.get("text", ""))
    return "".join(out)


def rec(check, expect, r, **extra):
    h = r.get("headers", {})
    b = r.get("body")
    row = log("inference_behaviour", {
        "check": check, "docs_say": expect, "status": r.get("status"),
        "error": b.get("error") if isinstance(b, dict) else None,
        "request_id": h.get("x-moss-request-id"), "retry_after": h.get("retry-after"),
        "should_retry": h.get("x-should-retry"), "total_ms": round(r.get("total_ms", 0), 1), **extra,
    })
    print(json.dumps(row)[:400])
    return row


def check_grounding():
    """Same 16 questions with and without the index. Score by required substrings."""
    for mode, headers in (("grounded", {"X-Moss-Indexes": INDEX}), ("plain", {})):
        hits = 0
        for qa in QA:
            r = call("POST", "/responses", {"model": MODEL, "instructions": INSTR, "input": qa["q"],
                                           "max_output_tokens": 80}, {**headers, "X-Moss-Cache": "off"})
            t = text_of(r["body"])
            ok = any(m in t for m in qa["must"])
            hits += ok
            rec(f"grounding/{mode}", "grounded answers contain the indexed fact", r, q=qa["q"], answer=t[:200],
                correct=ok, usage=r["body"].get("usage") if isinstance(r["body"], dict) else None,
                retrieve_ms=r["headers"].get("x-moss-retrieve-ms"))
            time.sleep(0.6)
        log("inference_behaviour", {"check": f"grounding/{mode}/score", "correct": hits, "of": len(QA)})
        print(mode, hits, "/", len(QA))


def check_reply_cache():
    """Docs: a repeated request is answered from the reply cache, reports 0 input tokens, is free."""
    body = {"model": MODEL, "instructions": INSTR, "input": f"How long is the frame warranty? (cache test {int(time.time())})",
            "max_output_tokens": 60}
    for i in range(4):
        r = call("POST", "/responses", body, {"X-Moss-Indexes": INDEX})
        rec("reply_cache", "2nd identical call: usage.input_tokens == 0", r, attempt=i,
            usage=r["body"].get("usage") if isinstance(r["body"], dict) else None, answer=text_of(r["body"])[:120],
            cache_headers={k: v for k, v in r["headers"].items() if "cache" in k})
        time.sleep(1)
    r = call("POST", "/responses", body, {"X-Moss-Indexes": INDEX, "X-Moss-Cache": "off"})
    rec("reply_cache/off", "X-Moss-Cache: off skips the reply cache (input_tokens > 0)", r,
        usage=r["body"].get("usage") if isinstance(r["body"], dict) else None)


def check_prefix_cache():
    """Docs: a repeated long prefix bills as cached input tokens."""
    long_instr = INSTR + " " + " ".join(f"Rule {i}: always be polite and never guess part number {i * 7919}." for i in range(400))
    for i in range(3):
        r = call("POST", "/responses", {"model": MODEL, "instructions": long_instr,
                                       "input": f"Say hello. (prefix test {i} {time.time_ns() % 100000})",
                                       "max_output_tokens": 20}, {"X-Moss-Cache": "off"})
        rec("prefix_cache", "calls 2+ report input_tokens_details.cached_tokens > 0", r, attempt=i,
            usage=r["body"].get("usage") if isinstance(r["body"], dict) else None)
        time.sleep(1)


def check_errors():
    pid, key = load_env()
    base = {"model": MODEL, "input": "hi", "max_output_tokens": 10}
    cases = [
        ("401 wrong key", "401 authentication_error", dict(body=base, token=f"{pid}:wrong-key")),
        ("401 no project id", "401 authentication_error", dict(body=base, token="just-one-part")),
        ("400 unknown model", "400 model_not_found", dict(body={**base, "model": "moss/does-not-exist"})),
        ("400 vendor name without key", "400 missing_provider_key", dict(body={**base, "model": "gpt-6-luna"})),
        ("400 previous_response_id", "400 unsupported_parameter", dict(body={**base, "previous_response_id": "resp_123"})),
        ("400 unknown field", "400 unsupported_parameter", dict(body={**base, "not_a_field": 1})),
        ("400 malformed json", "400 invalid_request_error", dict(raw_body=b'{"model": "moss/fastlane-1", "input": ', headers={"Content-Type": "application/json"})),
        ("400 33 indexes", "400 invalid_request_error", dict(body=base, headers={"X-Moss-Indexes": ",".join(f"idx{i}" for i in range(33))})),
        ("missing index name", "403 permission_error for an index outside the project (docs do not say what a missing name returns)",
         dict(body=base, headers={"X-Moss-Indexes": "this-index-does-not-exist"})),
        ("400 empty input", "not documented", dict(body={"model": MODEL, "input": ""})),
        ("400 max_output_tokens 0", "not documented", dict(body={**base, "max_output_tokens": 0})),
        ("413 body over 4 MB", "413 invalid_request_error", dict(body={**base, "input": "a " * 2_200_000})),
        ("400 context too long", "400 context_length_exceeded (prompt over 262,144 tokens)", dict(body={**base, "input": "tessel " * 300_000})),
    ]
    for name, expect, kw in cases:
        try:
            r = call("POST", "/responses", kw.get("body"), kw.get("headers"), token=kw.get("token"), raw_body=kw.get("raw_body"))
        except Exception as e:
            log("inference_behaviour", {"check": f"errors/{name}", "docs_say": expect, "exception": f"{type(e).__name__}: {e}"})
            print(name, "EXC", e)
            continue
        rec(f"errors/{name}", expect, r, has_request_id=bool(r["headers"].get("x-moss-request-id")))
        time.sleep(0.6)


def check_rate_limit():
    """Docs: 120 requests/min sustained, burst 10, then 429 rate_limit_exceeded with Retry-After."""
    results = []
    lock = threading.Lock()

    def one(i):
        r = call("POST", "/responses", {"model": MODEL, "input": f"Reply with the word ok. ({i} {time.time_ns() % 100000})",
                                       "max_output_tokens": 5}, {"X-Moss-Cache": "off"})
        with lock:
            results.append((i, r))

    threads = [threading.Thread(target=one, args=(i,)) for i in range(40)]
    t0 = time.time()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    counts = {}
    for i, r in sorted(results):
        counts[r["status"]] = counts.get(r["status"], 0) + 1
        h = r["headers"]
        log("inference_behaviour", {
            "check": "rate_limit/burst40", "i": i, "status": r["status"], "retry_after": h.get("retry-after"),
            "limit": h.get("x-ratelimit-limit-requests"), "remaining": h.get("x-ratelimit-remaining-requests"),
            "reset": h.get("x-ratelimit-reset-requests"), "tokens_remaining": h.get("x-ratelimit-remaining-tokens"),
            "error": r["body"].get("error") if isinstance(r["body"], dict) else None,
            "total_ms": round(r["total_ms"], 1)})
    log("inference_behaviour", {"check": "rate_limit/burst40/summary", "docs_say": "burst 10, then 429 with Retry-After",
                                "status_counts": counts, "wall_s": round(time.time() - t0, 2)})
    print("burst of 40 ->", counts)


def check_stream_shapes():
    """Docs: Responses streams end with response.completed and send no [DONE]."""
    r = stream_response({"model": MODEL, "instructions": INSTR, "input": "Do you ship to Canada?", "max_output_tokens": 60},
                        {"X-Moss-Indexes": INDEX, "X-Moss-Cache": "off"})
    log("inference_behaviour", {"check": "stream/responses", "docs_say": "ends with response.completed, no [DONE]",
                                "final": r.get("final"), "saw_done": r.get("saw_done", False), "events": r.get("events"),
                                "ttft_ms": r.get("ttft_ms"), "usage": r.get("usage"), "text": r.get("text", "")[:150]})
    # max_output_tokens cut-off should end with response.incomplete
    r = stream_response({"model": MODEL, "input": "Write 300 words about bicycles.", "max_output_tokens": 16}, {"X-Moss-Cache": "off"})
    log("inference_behaviour", {"check": "stream/incomplete", "docs_say": "max_output_tokens cut ends with response.incomplete",
                                "final": r.get("final"), "usage": r.get("usage"), "text_len": len(r.get("text", ""))})
    # Chat Completions, non-stream, same question
    r = call("POST", "/chat/completions", {"model": MODEL, "messages": [{"role": "system", "content": INSTR},
             {"role": "user", "content": "Do you ship to Canada?"}], "max_tokens": 60}, {"X-Moss-Indexes": INDEX, "X-Moss-Cache": "off"})
    b = r["body"] if isinstance(r["body"], dict) else {}
    rec("chat_completions", "OpenAI chat.completion shape", r, object=b.get("object"), usage=b.get("usage"),
        answer=(b.get("choices") or [{}])[0].get("message", {}).get("content", "")[:150] if b.get("choices") else None)


def check_models():
    r = call("GET", "/models")
    ids = [m.get("id") for m in r["body"].get("data", [])] if isinstance(r["body"], dict) else []
    rec("models", "GET /v1/models lists served models", r, count=len(ids), ids=ids[:60])


CHECKS = {"models": check_models, "grounding": check_grounding, "reply_cache": check_reply_cache,
          "prefix_cache": check_prefix_cache, "stream": check_stream_shapes, "errors": check_errors,
          "rate_limit": check_rate_limit}

if __name__ == "__main__":
    for name in (sys.argv[1:] or list(CHECKS)):
        print(f"== {name}")
        CHECKS[name]()
