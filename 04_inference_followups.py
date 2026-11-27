"""Follow-up checks that came out of the first run.

1. Does the reply cache serve a stale answer after the index changes?
2. 33 index names when every name is a real index (the first run got 403 because the names did not exist).
3. What an empty input returns.

Needs the Moss SDK (Python 3.10+) for the index update.
"""
import asyncio
import json
import time

from common import call, load_env, log

INDEX = "worksample-faq"
MODEL = "moss/fastlane-1"
INSTR = "You are the support agent for Tessel Cycles. Answer in one short sentence."


def text_of(body):
    out = []
    for item in (body.get("output") or []) if isinstance(body, dict) else []:
        for part in item.get("content", []) or []:
            if part.get("type") == "output_text":
                out.append(part.get("text", ""))
    return "".join(out)


def ask(q, cache=True):
    h = {"X-Moss-Indexes": INDEX}
    if not cache:
        h["X-Moss-Cache"] = "off"
    r = call("POST", "/responses", {"model": MODEL, "instructions": INSTR, "input": q, "max_output_tokens": 60}, h)
    b = r["body"] if isinstance(r["body"], dict) else {}
    return {"status": r["status"], "answer": text_of(b), "input_tokens": (b.get("usage") or {}).get("input_tokens"),
            "request_id": r["headers"].get("x-moss-request-id"), "total_ms": round(r["total_ms"], 1)}


async def stale_cache():
    from moss import DocumentInfo, MossClient

    pid, key = load_env()
    client = MossClient(pid, key)
    q = f"What is the weight limit of the Heron cargo rack? (stale test {int(time.time())})"
    first = ask(q)
    second = ask(q)  # should be a reply-cache hit: input_tokens 0
    # change the fact: 27 kg -> 31 kg
    t0 = time.time()
    await client.delete_docs(INDEX, ["doc6"])
    res = await client.add_docs(INDEX, [DocumentInfo(
        id="doc6", text="What is the weight limit of the Heron cargo rack? The Heron rack is rated for 31 kilograms.",
        metadata={"category": "product"})])
    update_s = round(time.time() - t0, 1)
    after = []
    for wait_s in (0, 5, 15, 30, 60, 120):
        time.sleep(max(0, wait_s - (after[-1]["at_s"] if after else 0)))
        after.append({"at_s": wait_s, "cached_path": ask(q), "cache_off": ask(q, cache=False)})
        if "31" in after[-1]["cached_path"]["answer"]:
            break
    row = log("inference_followups", {
        "check": "reply cache after an index update",
        "docs_say": "a repeated request is answered from the reply cache; the docs do not say when a cached reply is dropped",
        "question": q, "first": first, "second_cache_hit": second, "index_update_seconds": update_s,
        "mutation_result": str(res)[:200], "after_update": after})
    print(json.dumps(row, indent=1)[:3000])
    # put the original fact back
    await client.delete_docs(INDEX, ["doc6"])
    await client.add_docs(INDEX, [DocumentInfo(
        id="doc6", text="What is the weight limit of the Heron cargo rack? The Heron rack is rated for 27 kilograms.",
        metadata={"category": "product"})])


def many_indexes():
    for n in (32, 33):
        r = call("POST", "/responses", {"model": MODEL, "input": "hi", "max_output_tokens": 5},
                 {"X-Moss-Indexes": ",".join([INDEX] * n), "X-Moss-Cache": "off"})
        b = r["body"] if isinstance(r["body"], dict) else {}
        row = log("inference_followups", {"check": f"{n} index names, all the same real index",
                                          "docs_say": "at most 32 per request; more returns 400", "status": r["status"],
                                          "error": b.get("error"), "retrieve_ms": r["headers"].get("x-moss-retrieve-ms")})
        print(json.dumps(row))


def empty_input():
    r = call("POST", "/responses", {"model": MODEL, "input": ""}, {"X-Moss-Cache": "off"})
    b = r["body"] if isinstance(r["body"], dict) else {}
    row = log("inference_followups", {"check": "empty input", "docs_say": "not documented", "status": r["status"],
                                      "answer": text_of(b)[:200], "usage": b.get("usage"), "error": b.get("error")})
    print(json.dumps(row))


if __name__ == "__main__":
    many_indexes()
    empty_input()
    asyncio.run(stale_cache())
