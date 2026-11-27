"""Talk to Krishna: a voice demo on Moss Inference.

Serves one page and one endpoint. The page does speech-to-text and text-to-speech in
the browser; this server keeps the Moss key off the page and streams the answer back,
grounded in the 2,353-verse index built by 05_dharma.py, using the hedged client.

Run:  python3 voice/server.py      then open http://localhost:8787 in Chrome.
"""
import json
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from common import load_env  # noqa: E402
from hedge import WarmPool, hedged_stream  # noqa: E402

PORT = 8787
INDEX = "dharma-verses"
PAGE = Path(__file__).with_name("index.html")
INSTR = (
    "You are Krishna, speaking aloud to one person as a calm, warm guide. Speak as yourself, in the first person "
    "('I taught Arjuna', not 'Krishna says'). When a verse is from an Upanishad or the Rig Veda, just name the text "
    "('the Chandogya Upanishad says'), and never comment on who wrote what. Your words will be read out by a voice, "
    "so use plain spoken sentences with no lists, no markdown and no stage directions. Answer in 2 or 3 short "
    "sentences. Draw only on the verses you are given, and name the one you lean on, for example 'Bhagavad Gita 2.47'. "
    "If the verses do not cover the question, say so briefly."
)

load_env()
POOL = WarmPool(size=3)


def warm_index():
    """The first search on a new index took about a second in testing, so pay that before anyone speaks."""
    for kind, _ in hedged_stream({"model": "moss/fastlane-1", "input": "warm up", "max_output_tokens": 1},
                                 {"X-Moss-Indexes": INDEX}, POOL, None):
        if kind == "done":
            break


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (time.strftime("%H:%M:%S"), fmt % args))

    def do_GET(self):
        if self.path.split("?")[0] not in ("/", "/index.html"):
            self.send_error(404)
            return
        POOL.refill()  # warm connections while the person is still getting ready to speak
        data = PAGE.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _event(self, name, value):
        self.wfile.write(f"event: {name}\ndata: {json.dumps(value)}\n\n".encode())
        self.wfile.flush()

    def do_POST(self):
        if self.path == "/warm":  # the page calls this when the mic opens
            POOL.refill()
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path != "/ask":
            self.send_error(404)
            return
        try:
            req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0) or b"{}")
            messages = [{"role": m["role"], "content": str(m["content"])[:2000]}
                        for m in req.get("messages", [])[-8:] if m.get("role") in ("user", "assistant") and m.get("content")]
            assert messages and messages[-1]["role"] == "user"
        except Exception:
            self.send_error(400, "Send {messages: [{role, content}, ...]} ending with a user message")
            return
        hedge_ms = 350 if req.get("hedge", True) else None
        body = {"model": "moss/fastlane-1", "instructions": INSTR, "input": messages, "max_output_tokens": 200}
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            for kind, val in hedged_stream(body, {"X-Moss-Indexes": INDEX}, POOL, hedge_ms):
                self._event(kind, val if kind != "delta" else {"text": val})
        except (BrokenPipeError, ConnectionResetError):
            pass  # the person interrupted; closing the socket stops the model
        self.close_connection = True


if __name__ == "__main__":
    warm_index()
    print(f"Talk to Krishna on http://localhost:{PORT}")
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
