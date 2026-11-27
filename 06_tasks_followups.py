"""Follow-ups from the first Tasks run.

1. verification.passed came back true for an answer that breaks the schema's `maximum`.
   Repeat it, and try `enum`, `pattern` and a wrong `type` to see which keywords are checked.
2. List and download the files of a completed task.
"""
import json
import threading

from common import call, log

GOAL = "Find the price of the book 'A Light in the Attic' in pounds."
URL = "https://books.toscrape.com/"
CASES = {
    "maximum 10 (true price is 51.77)": {"price_gbp": {"type": "number", "maximum": 10}},
    "enum [1, 2, 3]": {"price_gbp": {"type": "number", "enum": [1, 2, 3]}},
    "string with pattern ^FREE$": {"price_gbp": {"type": "string", "pattern": "^FREE$"}},
    "multipleOf 5": {"price_gbp": {"type": "number", "multipleOf": 5}},
    "control: plain number": {"price_gbp": {"type": "number"}},
}


def run(name, props):
    import time
    body = {"goal": GOAL, "environment": {"type": "browser", "start_url": URL}, "model": "moss-fast",
            "output_schema": {"type": "object", "properties": props, "required": ["price_gbp"], "additionalProperties": False},
            "limits": {"max_runtime_seconds": 180, "max_cost_usd": 0.1}}
    r = call("POST", "/tasks", body)
    tid = r["body"].get("id")
    task = {}
    for _ in range(90):
        task = call("GET", f"/tasks/{tid}")["body"]
        if task.get("status") in ("completed", "failed", "cancelled"):
            break
        time.sleep(2)
    row = log("tasks_followups", {"test": f"schema/{name}", "id": tid, "status": task.get("status"), "error": task.get("error"),
                                  "output": (task.get("result") or {}).get("output"), "verification": task.get("verification"),
                                  "cost": ((task.get("usage") or {}).get("cost") or {}).get("total_usd")})
    print(json.dumps(row))
    return tid


if __name__ == "__main__":
    ids = {}
    ts = [threading.Thread(target=lambda n=n, p=p: ids.__setitem__(n, run(n, p))) for n, p in CASES.items()]
    [t.start() for t in ts]
    [t.join() for t in ts]
    tid = ids["control: plain number"]
    f = call("GET", f"/tasks/{tid}/files")
    files = f["body"].get("data", []) if isinstance(f["body"], dict) else []
    row = log("tasks_followups", {"test": "files/completed task", "status": f["status"], "count": len(files), "files": files[:20]})
    print(json.dumps(row))
    if files:
        d = call("GET", f"/tasks/{tid}/files/{files[0]['path']}")
        row = log("tasks_followups", {"test": "files/download", "path": files[0]["path"], "status": d["status"],
                                      "content_type": d["headers"].get("content-type"), "listed_bytes": files[0].get("bytes"),
                                      "got_bytes": d["body"].get("_bytes") if isinstance(d["body"], dict) else None})
        print(json.dumps(row))
