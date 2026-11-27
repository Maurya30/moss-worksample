"""Hedged streaming requests for Moss Inference.

The latency runs showed about 2 in 100 grounded requests with a 0.7 to 1.3 s search,
while the typical first token arrives in under 200 ms. For a voice agent that tail is
the whole budget. A hedge fixes it from the client: send the request, and if no text
has arrived after `hedge_after_ms`, send the same request again on a second warm
connection and use whichever one produces text first. The loser's connection is closed,
which stops the model on that side.

Cost: one extra request for each slow one (a few percent of traffic at the default
threshold), never more than 2 requests per call.

Standard library only.
"""
import http.client
import json
import queue
import ssl
import threading
import time

from common import HOST, auth_header

_CTX = ssl.create_default_context()


class WarmPool:
    """Keeps a few TLS connections open so a request (or a hedge) skips the handshake."""

    def __init__(self, size=2, max_age_s=20):
        self.size, self.max_age_s = size, max_age_s
        self._q = queue.Queue()
        self._lock = threading.Lock()
        self.refill()

    def _open(self):
        try:
            c = http.client.HTTPSConnection(HOST, timeout=60, context=_CTX)
            c.connect()
            self._q.put((time.time(), c))
        except Exception:
            pass

    def refill(self):
        for _ in range(max(0, self.size - self._q.qsize())):
            threading.Thread(target=self._open, daemon=True).start()

    def get(self):
        """A warm connection if one is fresh, else a new one. Returns (conn, was_warm)."""
        while True:
            try:
                born, c = self._q.get_nowait()
            except queue.Empty:
                c = http.client.HTTPSConnection(HOST, timeout=60, context=_CTX)
                c.connect()
                self.refill()
                return c, False
            if time.time() - born < self.max_age_s:
                self.refill()
                return c, True
            try:
                c.close()
            except Exception:
                pass


def _attempt(name, pool, body, headers, out, stop, t0):
    """Run one streaming request and push its events onto `out` tagged with `name`."""
    conn = None
    try:
        conn, warm = pool.get()
        h = {**auth_header(), "Content-Type": "application/json", **headers}
        conn.request("POST", "/v1/responses", body=json.dumps({**body, "stream": True}).encode(), headers=h)
        resp = conn.getresponse()
        hd = {k.lower(): v for k, v in resp.getheaders()}
        if resp.status != 200:
            out.put((name, "error", {"status": resp.status, "body": resp.read()[:400].decode("utf-8", "replace"),
                                      "retry_after": hd.get("retry-after")}))
            return
        out.put((name, "headers", {"retrieve_ms": hd.get("x-moss-retrieve-ms"), "request_id": hd.get("x-moss-request-id"),
                                    "warm": warm, "at_ms": (time.perf_counter() - t0) * 1000}))
        while not stop.is_set():
            line = resp.readline()
            if not line:
                break
            line = line.strip()
            if not line.startswith(b"data:"):
                continue
            try:
                ev = json.loads(line[5:])
            except Exception:
                continue
            typ = ev.get("type", "")
            if typ == "response.output_text.delta":
                out.put((name, "delta", ev.get("delta", "")))
            elif typ in ("response.completed", "response.incomplete", "response.failed"):
                r = ev.get("response", {})
                out.put((name, "final", {"type": typ, "usage": r.get("usage"), "error": r.get("error")}))
                break
    except Exception as e:
        if not stop.is_set():
            out.put((name, "error", {"exception": f"{type(e).__name__}: {e}"}))
    finally:
        out.put((name, "closed", None))
        if conn:
            try:
                conn.close()
            except Exception:
                pass


def hedged_stream(body, headers=None, pool=None, hedge_after_ms=350):
    """Yield ("meta" | "delta" | "done", value) for one request, hedging if it is slow.

    hedge_after_ms=None turns hedging off (same code path, one attempt).
    """
    pool = pool or WarmPool()
    headers = headers or {}
    out = queue.Queue()
    stops = {"primary": threading.Event(), "backup": threading.Event()}
    t0 = time.perf_counter()
    threading.Thread(target=_attempt, args=("primary", pool, body, headers, out, stops["primary"], t0), daemon=True).start()
    running, winner, hedged = {"primary"}, None, False
    info = {"hedged": False, "winner": None, "ttft_ms": None, "retrieve_ms": None, "request_id": None, "errors": []}
    seen_headers = {}
    while running:
        timeout = None
        if winner is None and not hedged and hedge_after_ms is not None:
            timeout = max(0.0, hedge_after_ms / 1000 - (time.perf_counter() - t0))
        try:
            name, kind, val = out.get(timeout=timeout)
        except queue.Empty:
            hedged = info["hedged"] = True
            running.add("backup")
            threading.Thread(target=_attempt, args=("backup", pool, body, headers, out, stops["backup"], t0), daemon=True).start()
            continue
        if kind == "closed":
            running.discard(name)
            continue
        if kind == "headers":
            seen_headers[name] = val
            continue
        if kind == "error":
            info["errors"].append({name: val})
            continue
        if winner is None and kind == "delta":
            winner = info["winner"] = name
            info["ttft_ms"] = (time.perf_counter() - t0) * 1000
            hd = seen_headers.get(name, {})
            info.update(retrieve_ms=hd.get("retrieve_ms"), request_id=hd.get("request_id"), warm=hd.get("warm"))
            loser = "backup" if name == "primary" else "primary"
            stops[loser].set()
            yield "meta", dict(info)
        if name != winner:
            continue
        if kind == "delta":
            yield "delta", val
        elif kind == "final":
            info.update(final=val["type"], usage=val["usage"], total_ms=(time.perf_counter() - t0) * 1000)
            if val.get("error"):
                info["errors"].append({name: val["error"]})
            break
    for s in stops.values():
        s.set()
    info.setdefault("total_ms", (time.perf_counter() - t0) * 1000)
    yield "done", info
