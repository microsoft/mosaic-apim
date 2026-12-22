"""A pretend OpenAI-compatible server for scripts/verify_compatible_chat.py. Standard library only.

It answers with a fixed sentence and fixed token counts, and remembers what each request carried so
the verifier can tell what the gateway forwarded. Header values are never kept: only their names,
and a SHA-256 of the credential. Of a body it keeps the stream options and a SHA-256. Run it as a
file, or pass its source to a plain Python image.
"""

import hashlib
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

BASE_PATH = "/openai/v1"
# A stream reports a different count, so the gateway's log shows which kind of call each row is.
PROMPT_TOKENS, COMPLETION_TOKENS, STREAMED_COMPLETION_TOKENS = 40, 60, 70
STREAM_PIECES, STREAM_GAP_SECONDS = 5, 0.4


def usage(completion: int) -> dict[str, int]:
    return {
        "prompt_tokens": PROMPT_TOKENS,
        "completion_tokens": completion,
        "total_tokens": PROMPT_TOKENS + completion,
    }


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def without_added_options(text: str) -> str:
    """A body as it was before stream_options was put in front of it, to compare as text."""

    rest = text.lstrip()
    for part in ("{", '"stream_options"', ":"):
        if not rest.startswith(part):
            return text
        rest = rest.removeprefix(part).lstrip()
    _, end = json.JSONDecoder().raw_decode(rest)
    return "{" + rest[end:].lstrip().removeprefix(",")


class Stub(ThreadingHTTPServer):
    def __init__(self, address: tuple[str, int], reader_token: str) -> None:
        super().__init__(address, Handler)
        self.reader_token = reader_token
        self.seen: list[dict[str, object]] = []
        self.lock = threading.Lock()

    def handle_error(self, request: object, client_address: object) -> None:
        """A caller that hangs up isn't worth a traceback. Anything else is still reported."""

        if not isinstance(sys.exception(), ConnectionError | TimeoutError):
            super().handle_error(request, client_address)  # type: ignore[arg-type]


class Handler(BaseHTTPRequestHandler):
    server: Stub
    protocol_version = "HTTP/1.1"
    # How long an idle connection is kept, so none outlives the server for long.
    timeout = 30

    def log_message(self, format: str, *args: object) -> None:
        """Keep request lines out of the container's log."""

    def _json(self, status: int, body: object, **headers: str) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        if self.headers.get("X-Reader-Token") == self.server.reader_token:
            with self.server.lock:
                seen, self.server.seen = self.server.seen, []
            self._json(200, seen)
        elif self.path == "/healthz":
            self._json(200, {})
        else:
            self._record()
            self._json(404, {})

    def _record(self, text: str = "", options: object = None) -> None:
        parts = urlsplit(self.path)
        credential = self.headers.get("Authorization", "")
        with self.server.lock:
            self.server.seen.append(
                {
                    "path": parts.path,
                    "query": parts.query,
                    "headers": sorted({name.lower() for name in self.headers}),
                    "credential": digest(credential),
                    "body": digest(text),
                    "restOfBody": digest(without_added_options(text)),
                    "streamOptions": options,
                }
            )

    def do_POST(self) -> None:
        text = self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode()
        body = json.loads(text or "{}")
        self._record(text, body.get("stream_options"))
        if urlsplit(self.path).path != f"{BASE_PATH}/chat/completions":
            self._json(404, {"error": {"message": "Unknown route", "type": "stub"}})
        elif body["messages"][-1]["content"] == "redirect":
            self._json(302, {}, Location="/trap")
        elif body.get("stream"):
            self._stream(body)
        else:
            choice = {
                "index": 0,
                "message": {"role": "assistant", "content": "This is a pretend answer."},
                "finish_reason": "stop",
            }
            counts = usage(COMPLETION_TOKENS)
            self._json(200, self._envelope(body, "chat.completion", [choice], counts))

    @staticmethod
    def _envelope(
        body: dict[str, object], kind: str, choices: list[object], usage: object
    ) -> dict[str, object]:
        return {
            "id": "chatcmpl-stub",
            "object": kind,
            "created": int(time.time()),
            "model": body["model"],
            "choices": choices,
            "usage": usage,
        }

    def _stream(self, body: dict[str, object]) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        for index in range(STREAM_PIECES):
            delta = {"index": 0, "delta": {"content": f"piece {index} "}, "finish_reason": None}
            self._event(self._envelope(body, "chat.completion.chunk", [delta], None))
            time.sleep(STREAM_GAP_SECONDS)
        options = body.get("stream_options")
        if isinstance(options, dict) and options.get("include_usage"):
            counts = usage(STREAMED_COMPLETION_TOKENS)
            self._event(self._envelope(body, "chat.completion.chunk", [], counts))
        self._chunk(b"data: [DONE]\n\n")
        self._chunk(b"")

    def _event(self, payload: object) -> None:
        self._chunk(b"data: " + json.dumps(payload).encode() + b"\n\n")

    def _chunk(self, data: bytes) -> None:
        self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
        self.wfile.flush()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    Stub(("0.0.0.0", port), os.environ["STUB_READER_TOKEN"]).serve_forever()
