"""Shared helpers. Standard library only, so the scripts run on any Python 3.9+."""
import http.client
import json
import os
import ssl
import time
from pathlib import Path

HOST = "inference.moss.dev"
ROOT = Path(__file__).parent
LOGS = ROOT / "logs"
LOGS.mkdir(exist_ok=True)


def load_env():
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())
    pid, key = os.environ.get("MOSS_PROJECT_ID"), os.environ.get("MOSS_PROJECT_KEY")
    if not pid or not key:
        raise SystemExit("Set MOSS_PROJECT_ID and MOSS_PROJECT_KEY in .env")
    return pid, key


def auth_header(token=None):
    if token is None:
        pid, key = load_env()
        token = f"{pid}:{key}"
    return {"Authorization": f"Bearer {token}"}


def log(name, record):
    """Append one JSON line to logs/<name>.jsonl."""
    record = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **record}
    with open(LOGS / f"{name}.jsonl", "a") as f:
        f.write(json.dumps(record) + "\n")
    return record


def call(method, path, body=None, headers=None, token=None, timeout=120, raw_body=None):
    """One plain request on a fresh connection. Returns status, headers, parsed body, timings."""
    h = {**auth_header(token), **(headers or {})}
    data = raw_body
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    t0 = time.perf_counter()
    conn = http.client.HTTPSConnection(HOST, timeout=timeout, context=ssl.create_default_context())
    try:
        conn.connect()
        t_conn = time.perf_counter()
        conn.request(method, "/v1" + path, body=data, headers=h)
        resp = conn.getresponse()
        t_head = time.perf_counter()
        text = resp.read()
        t_end = time.perf_counter()
    finally:
        conn.close()
    try:
        parsed = json.loads(text)
    except Exception:
        parsed = {"_raw": text[:500].decode("utf-8", "replace"), "_bytes": len(text)}
    return {
        "status": resp.status,
        "headers": {k.lower(): v for k, v in resp.getheaders()},
        "body": parsed,
        "connect_ms": (t_conn - t0) * 1000,
        "ttfb_ms": (t_head - t_conn) * 1000,
        "total_ms": (t_end - t_conn) * 1000,
    }


def stream_response(body, headers=None, timeout=120, conn=None):
    """POST /v1/responses with stream=true and time the first text delta.

    Times are measured from the moment the request is sent, on an already-open
    connection, so TCP and TLS setup are reported separately as connect_ms.
    """
    h = {**auth_header(), "Content-Type": "application/json", **(headers or {})}
    body = {**body, "stream": True}
    own = conn is None
    t0 = time.perf_counter()
    if own:
        conn = http.client.HTTPSConnection(HOST, timeout=timeout, context=ssl.create_default_context())
        conn.connect()
    t_conn = time.perf_counter()
    out = {"connect_ms": (t_conn - t0) * 1000 if own else 0.0, "ttft_ms": None, "events": 0,
           "text": "", "final": None, "error": None}
    try:
        conn.request("POST", "/v1/responses", body=json.dumps(body).encode(), headers=h)
        resp = conn.getresponse()
        out["status"] = resp.status
        out["ttfb_ms"] = (time.perf_counter() - t_conn) * 1000
        out["headers"] = {k.lower(): v for k, v in resp.getheaders()}
        if resp.status != 200:
            raw = resp.read()
            try:
                out["error"] = json.loads(raw)
            except Exception:
                out["error"] = raw[:300].decode("utf-8", "replace")
            out["total_ms"] = (time.perf_counter() - t_conn) * 1000
            return out
        while True:
            line = resp.readline()
            if not line:
                break
            line = line.strip()
            if not line.startswith(b"data:"):
                continue
            payload = line[5:].strip()
            if payload == b"[DONE]":
                out["saw_done"] = True
                continue
            try:
                ev = json.loads(payload)
            except Exception:
                continue
            out["events"] += 1
            typ = ev.get("type", "")
            if typ == "response.output_text.delta":
                if out["ttft_ms"] is None:
                    out["ttft_ms"] = (time.perf_counter() - t_conn) * 1000
                out["text"] += ev.get("delta", "")
            elif typ in ("response.completed", "response.incomplete", "response.failed"):
                out["final"] = typ
                r = ev.get("response", {})
                out["usage"] = r.get("usage")
                if typ == "response.failed":
                    out["error"] = r.get("error")
        out["total_ms"] = (time.perf_counter() - t_conn) * 1000
    finally:
        if own:
            conn.close()
    return out


def pct(values, p):
    v = sorted(x for x in values if x is not None)
    if not v:
        return None
    k = (len(v) - 1) * p / 100
    lo, hi = int(k), min(int(k) + 1, len(v) - 1)
    return v[lo] + (v[hi] - v[lo]) * (k - lo)


def summarize(values):
    v = [x for x in values if x is not None]
    if not v:
        return {"n": 0}
    return {"n": len(v), "min": round(min(v), 1), "p50": round(pct(v, 50), 1), "p90": round(pct(v, 90), 1),
            "p99": round(pct(v, 99), 1), "max": round(max(v), 1)}
