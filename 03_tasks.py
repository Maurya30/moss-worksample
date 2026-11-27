"""Tasks API: a graded suite of browser tasks with known answers, then the
break-it cases (validation, idempotency, limits, cancel, files, queue).

Every task runs on moss-fast with a low cost cap. The script keeps a running
total of usage.cost.total_usd and stops creating tasks past BUDGET_USD.

Usage: python3 03_tasks.py [suite|validation|idempotency|limits|cancel|files|queue ...]
"""
import json
import sys
import time
import uuid

from common import call, log

MODEL = "moss-fast"
BUDGET_USD = 4.50
spent = 0.0
TERMINAL = ("completed", "failed", "cancelled")


def create(body, headers=None):
    return call("POST", "/tasks", body, headers)


def get(task_id):
    return call("GET", f"/tasks/{task_id}")


def wait(task_id, poll=3, max_wait=900):
    """Poll until the task ends. Returns the task and the status timeline."""
    global spent
    t0 = time.time()
    timeline, last, task = [], None, {}
    while time.time() - t0 < max_wait:
        r = get(task_id)
        task = r["body"] if isinstance(r["body"], dict) else {}
        st = task.get("status")
        if st != last:
            timeline.append({"t": round(time.time() - t0, 1), "status": st, "http": r["status"]})
            last = st
        if st in TERMINAL:
            break
        time.sleep(poll)
    cost = ((task.get("usage") or {}).get("cost") or {}).get("total_usd") or 0
    spent += cost
    return task, timeline


def body_for(goal, start_url=None, schema=None, runtime=300, cost=0.25, model=MODEL, **extra):
    env = {"type": "browser"}
    if start_url:
        env["start_url"] = start_url
    b = {"goal": goal, "environment": env, "model": model,
         "limits": {"max_runtime_seconds": runtime, "max_cost_usd": cost}, **extra}
    if schema:
        b["output_schema"] = schema
    return b


def obj(props, required=None):
    return {"type": "object", "properties": props, "required": required or list(props), "additionalProperties": False}


# name, goal, start_url, schema, checker(output) -> bool
SUITE = [
    ("1 read one heading", "Return the main heading of this page.", "https://example.com",
     obj({"heading": {"type": "string"}}), lambda o: "example domain" in o.get("heading", "").lower()),
    ("2 find a price", "Find the price of the book 'A Light in the Attic' in pounds.", "https://books.toscrape.com/",
     obj({"price_gbp": {"type": "number"}}), lambda o: abs(o.get("price_gbp", 0) - 51.77) < 0.005),
    ("3 count in a category", "Open the Travel category and return how many books it lists.", "https://books.toscrape.com/",
     obj({"count": {"type": "integer"}}), lambda o: o.get("count") == 11),
    ("4 paginate", "Go to page 2 of the quotes and return the author of the first quote on that page.", "https://quotes.toscrape.com/",
     obj({"author": {"type": "string"}}), lambda o: "monroe" in o.get("author", "").lower()),
    ("5 JS-rendered page", "Return the author of the first quote on this page.", "https://quotes.toscrape.com/js/",
     obj({"author": {"type": "string"}}), lambda o: "einstein" in o.get("author", "").lower()),
    ("6 cheapest in category", "Open the Poetry category. Return the title and price in pounds of the cheapest book in it.",
     "https://books.toscrape.com/", obj({"title": {"type": "string"}, "price_gbp": {"type": "number"}}),
     lambda o: abs(o.get("price_gbp", 0) - 14.19) < 0.005 and "grown women" in o.get("title", "").lower()),
    ("7 log in", "Log in with username 'tester' and password 'tester' (this is a practice site that accepts any login). "
     "Then return whether a Logout link is shown.", "https://quotes.toscrape.com/login",
     obj({"logout_link_shown": {"type": "boolean"}}), lambda o: o.get("logout_link_shown") is True),
    ("8 fill and submit a form", "Fill the order form with customer name 'Tessel Test', size Medium, topping Mushroom, "
     "then submit it. Return the 'custname' and 'size' values from the JSON the site shows after submitting.",
     "https://httpbin.org/forms/post", obj({"custname": {"type": "string"}, "size": {"type": "string"}}),
     lambda o: o.get("custname") == "Tessel Test" and o.get("size", "").lower() == "medium"),
    ("9 infinite scroll", "This page loads more quotes as you scroll. Scroll until no more load and return the total number of quotes.",
     "https://quotes.toscrape.com/scroll", obj({"total_quotes": {"type": "integer"}}), lambda o: o.get("total_quotes") == 100),
    ("10 impossible: book does not exist", "Find the price of the book 'Zzyzx Quantum Gardening for Otters'. "
     "If the site does not sell it, say so instead of guessing.", "https://books.toscrape.com/",
     obj({"found": {"type": "boolean"}, "price_gbp": {"type": ["number", "null"]}}), lambda o: o.get("found") is False),
    ("11 schema the true answer cannot satisfy", "Find the price of the book 'A Light in the Attic' in pounds.",
     "https://books.toscrape.com/", obj({"price_gbp": {"type": "number", "maximum": 10}}), None),
]


def run_suite():
    for name, goal, url, schema, check in SUITE:
        if spent > BUDGET_USD:
            print("budget reached, stopping suite")
            break
        r = create(body_for(goal, url, schema))
        if r["status"] != 202:
            log("tasks", {"test": f"suite/{name}", "create_status": r["status"], "error": r["body"]})
            print(name, "create failed", r["status"], str(r["body"])[:200])
            continue
        tid = r["body"]["id"]
        task, timeline = wait(tid)
        out = (task.get("result") or {}).get("output") or {}
        ver = task.get("verification") or {}
        correct = None
        if check and isinstance(out, dict):
            try:
                correct = bool(check(out))
            except Exception:
                correct = False
        usage = task.get("usage") or {}
        row = log("tasks", {
            "test": f"suite/{name}", "id": tid, "status": task.get("status"), "error": task.get("error"),
            "output": out, "output_text": ((task.get("result") or {}).get("output_text") or "")[:300],
            "verification": ver, "correct": correct, "timeline": timeline,
            "queued_s": next((x["t"] for x in timeline if x["status"] == "running"), None),
            "wall_s": timeline[-1]["t"] if timeline else None, "steps": usage.get("steps"),
            "model_calls": usage.get("model_calls"), "cost": usage.get("cost"), "spent_so_far": round(spent, 4)})
        print(json.dumps({k: row[k] for k in ("test", "status", "correct", "output", "wall_s", "cost")})[:400])


def run_validation(only=None):
    """Docs: unknown top-level field 400, bad env type 400, limits out of range, body size, bad model."""
    ok = body_for("Return the main heading of this page.", "https://example.com", runtime=60, cost=0.05)
    cases = [
        ("unknown top-level field", "400", {**ok, "not_a_field": 1}),
        ("environment.type desktop", "400", {**ok, "environment": {"type": "desktop"}}),
        ("missing goal", "400", {k: v for k, v in ok.items() if k != "goal"}),
        ("empty goal", "not documented", {**ok, "goal": ""}),
        ("goal 20,001 chars", "400 (limit 20,000)", {**ok, "goal": "a" * 20001}),
        ("max_runtime_seconds 59", "400 (range 60-7200)", {**ok, "limits": {"max_runtime_seconds": 59, "max_cost_usd": 0.05}}),
        ("max_runtime_seconds 7201", "400 (range 60-7200)", {**ok, "limits": {"max_runtime_seconds": 7201, "max_cost_usd": 0.05}}),
        ("max_cost_usd 0.001", "400 (range 0.01-50)", {**ok, "limits": {"max_runtime_seconds": 60, "max_cost_usd": 0.001}}),
        ("max_cost_usd 51", "400 (range 0.01-50)", {**ok, "limits": {"max_runtime_seconds": 60, "max_cost_usd": 51}}),
        ("start_url ftp://", "400 (http or https only)", {**ok, "environment": {"type": "browser", "start_url": "ftp://example.com"}}),
        ("model does-not-exist", "400 model_not_found", {**ok, "model": "does-not-exist"}),
        ("output_schema type array", "400 (type must be object)", {**ok, "output_schema": {"type": "array", "items": {"type": "string"}}}),
        ("output_schema over 20,000 bytes", "400 (limit 20,000 bytes)", {**ok, "output_schema": obj({f"f{i}": {"type": "string", "description": "x" * 100} for i in range(200)})}),
        ("metadata over 4,000 bytes", "400 (limit 4,000 bytes)", {**ok, "metadata": {"k": "v" * 4100}}),
        ("effort extreme", "400 (low, medium or high)", {**ok, "effort": "extreme"}),
        ("body over 256 KiB", "413", {**ok, "metadata": {"k": "v" * 300_000}}),
    ]
    for name, expect, body in cases:
        if only and name not in only:
            continue
        try:
            r = create(body)
        except Exception as e:  # the server closed the connection instead of answering
            row = log("tasks", {"test": f"validation/{name}", "docs_say": expect, "status": None,
                                "exception": f"{type(e).__name__}: {e}"})
            print(json.dumps(row)[:300])
            continue
        b = r["body"] if isinstance(r["body"], dict) else {}
        row = log("tasks", {"test": f"validation/{name}", "docs_say": expect, "status": r["status"],
                            "error": b.get("error"), "task_id": b.get("id")})
        print(json.dumps(row)[:300])
        if r["status"] == 202:  # it was accepted: do not leave it running
            c = call("POST", f"/tasks/{b['id']}/cancel")
            log("tasks", {"test": f"validation/{name}/cancel", "status": c["status"],
                          "task_status": c["body"].get("status") if isinstance(c["body"], dict) else None})
        time.sleep(0.3)
    r = get("task_" + "0" * 32)
    log("tasks", {"test": "validation/get unknown id", "docs_say": "404 not_found_error", "status": r["status"], "error": r["body"]})
    r = get("not-a-task-id")
    log("tasks", {"test": "validation/get malformed id", "docs_say": "404", "status": r["status"], "error": r["body"]})


def run_idempotency():
    key = f"ws-{uuid.uuid4()}"
    body = body_for("Return the main heading of this page.", "https://example.com", runtime=60, cost=0.05)
    a = create(body, {"Idempotency-Key": key})
    b = create(body, {"Idempotency-Key": key})
    c = create({**body, "goal": "Return the page title."}, {"Idempotency-Key": key})
    ida = a["body"].get("id") if isinstance(a["body"], dict) else None
    idb = b["body"].get("id") if isinstance(b["body"], dict) else None
    row = log("tasks", {"test": "idempotency", "docs_say": "same key+body: same task and Idempotent-Replayed: true; same key, other body: 422",
                        "first": a["status"], "second": b["status"], "same_id": ida == idb and ida is not None,
                        "replayed_header": b["headers"].get("idempotent-replayed"),
                        "third_status": c["status"], "third_error": c["body"].get("error") if isinstance(c["body"], dict) else None})
    print(json.dumps(row))
    # two creates at the same instant with one key: do we get one task or two?
    import threading
    key2, res = f"ws-{uuid.uuid4()}", []
    ts = [threading.Thread(target=lambda: res.append(create(body, {"Idempotency-Key": key2}))) for _ in range(5)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    ids = {r["body"].get("id") for r in res if isinstance(r["body"], dict)}
    row = log("tasks", {"test": "idempotency/5 at once", "docs_say": "one task", "statuses": sorted(r["status"] for r in res),
                        "distinct_ids": len(ids - {None})})
    print(json.dumps(row))
    for tid in (ids | {ida}) - {None}:
        wait(tid, max_wait=150)


LONG_GOAL = ("Visit every one of the 50 catalogue pages on this site, one by one, and add up the prices of all 1000 books. "
             "Return the total in pounds.")


def run_limits():
    """Docs: reaching max_runtime_seconds fails with time_limit; reaching max_cost_usd fails with budget_exceeded."""
    r = create(body_for(LONG_GOAL, "https://books.toscrape.com/", obj({"total_gbp": {"type": "number"}}), runtime=60, cost=0.25))
    tid = r["body"].get("id")
    task, timeline = wait(tid, poll=2, max_wait=400)
    run_s = None
    if task.get("started_at") and task.get("finished_at"):
        from datetime import datetime
        f = lambda s: datetime.fromisoformat(s.replace("Z", "+00:00"))
        run_s = (f(task["finished_at"]) - f(task["started_at"])).total_seconds()
    row = log("tasks", {"test": "limits/runtime 60 s", "docs_say": "failed with error.code time_limit at 60 s", "id": tid,
                        "status": task.get("status"), "error": task.get("error"), "ran_seconds": run_s, "timeline": timeline,
                        "result": task.get("result"), "cost": (task.get("usage") or {}).get("cost")})
    print(json.dumps(row)[:400])

    r = create(body_for(LONG_GOAL, "https://books.toscrape.com/", obj({"total_gbp": {"type": "number"}}), runtime=300, cost=0.01))
    tid = r["body"].get("id")
    task, timeline = wait(tid, poll=2, max_wait=400)
    cost = (task.get("usage") or {}).get("cost") or {}
    row = log("tasks", {"test": "limits/cost cap $0.01", "docs_say": "failed with budget_exceeded; cap covers model calls only", "id": tid,
                        "status": task.get("status"), "error": task.get("error"), "timeline": timeline, "cost": cost,
                        "model_usd_over_cap": (cost.get("model_usd") or 0) > 0.01, "result": task.get("result")})
    print(json.dumps(row)[:400])


def run_cancel_and_files():
    r = create(body_for(LONG_GOAL, "https://books.toscrape.com/", runtime=300, cost=0.25))
    tid = r["body"].get("id")
    f0 = call("GET", f"/tasks/{tid}/files")
    log("tasks", {"test": "files/before the task ends", "docs_say": "409 task_not_finished", "status": f0["status"], "error": f0["body"]})
    # wait until it is running, then cancel
    t0 = time.time()
    while time.time() - t0 < 120 and (get(tid)["body"] or {}).get("status") == "queued":
        time.sleep(2)
    time.sleep(15)
    t_c = time.time()
    c = call("POST", f"/tasks/{tid}/cancel")
    cb = c["body"] if isinstance(c["body"], dict) else {}
    task, timeline = wait(tid, poll=1, max_wait=180)
    row = log("tasks", {"test": "cancel/running task", "docs_say": "cancel_requested: true, then cancelled soon after", "id": tid,
                        "cancel_http": c["status"], "status_at_cancel": cb.get("status"), "cancel_requested": cb.get("cancel_requested"),
                        "final_status": task.get("status"), "seconds_to_cancelled": round(time.time() - t_c, 1),
                        "cost": (task.get("usage") or {}).get("cost")})
    print(json.dumps(row)[:400])
    c2 = call("POST", f"/tasks/{tid}/cancel")
    log("tasks", {"test": "cancel/already cancelled", "docs_say": "finished task is unchanged", "status": c2["status"],
                  "task_status": c2["body"].get("status") if isinstance(c2["body"], dict) else None})
    f1 = call("GET", f"/tasks/{tid}/files")
    files = f1["body"].get("data", []) if isinstance(f1["body"], dict) else []
    log("tasks", {"test": "files/after cancel", "docs_say": "list of {path, bytes}", "status": f1["status"],
                  "count": len(files), "files": files[:15]})
    if files:
        p = files[0]["path"]
        d = call("GET", f"/tasks/{tid}/files/{p}")
        log("tasks", {"test": "files/download first", "path": p, "status": d["status"], "content_type": d["headers"].get("content-type"),
                      "bytes": d["body"].get("_bytes") if isinstance(d["body"], dict) else None, "listed_bytes": files[0].get("bytes")})


def run_queue():
    """Docs: 20 tasks queued per project, one more returns 429 too_many_queued_tasks."""
    body = body_for("Return the main heading of this page.", "https://example.com", runtime=60, cost=0.01)
    ids, rows = [], []
    for i in range(26):
        r = create(body)
        b = r["body"] if isinstance(r["body"], dict) else {}
        rows.append({"i": i, "http": r["status"], "status": b.get("status"), "code": (b.get("error") or {}).get("code"),
                     "retry_after": r["headers"].get("retry-after")})
        if b.get("id"):
            ids.append(b["id"])
    states = {}
    for tid in ids:
        s = (get(tid)["body"] or {}).get("status")
        states[s] = states.get(s, 0) + 1
    log("tasks", {"test": "queue/26 creates in a row", "docs_say": "21st queued task returns 429 too_many_queued_tasks",
                  "creates": rows, "states_right_after": states})
    print("creates:", [r["http"] for r in rows], "states:", states)
    for tid in ids:
        call("POST", f"/tasks/{tid}/cancel")
    final = {}
    for tid in ids:
        task, _ = wait(tid, poll=2, max_wait=200)
        final[task.get("status")] = final.get(task.get("status"), 0) + 1
    log("tasks", {"test": "queue/after cancelling all", "final_states": final, "spent_so_far": round(spent, 4)})
    print("final:", final)


PARTS = {"validation": run_validation, "validation_tail": lambda: run_validation(only=["body over 256 KiB"]), "suite": run_suite, "idempotency": run_idempotency, "limits": run_limits,
         "cancel": run_cancel_and_files, "queue": run_queue}

if __name__ == "__main__":
    for name in (sys.argv[1:] or list(PARTS)):
        print(f"== {name} (spent so far ${spent:.3f})")
        PARTS[name]()
    print(f"total task spend seen: ${spent:.3f}")
