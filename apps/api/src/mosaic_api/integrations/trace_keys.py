"""The keys in the trace messages MOSAIC's gateway policies write.

A message is its prefix and then ``key=value`` pairs split by spaces, so a key means one thing and
appears once in a message. ``access_policy.py`` and ``pool_policy.py`` write the pairs, a
self-hosted gateway's policy adds more to the same messages (``runtime_usage_policy.py``), and
``loganalytics`` reads them all.

A new pair is listed here first. A letter another kind uses is only safe while the two never share a
message, and an attribution or denial trace always shares its message with ``PLACED_KEYS``.
"""

# What a self-hosted gateway's policy adds to every trace that names a call: the call's own ID, the
# API's name, and the gateway the call came from, as ``runtime_kql.served_by`` names it.
CALL_KEY = "c"
API_KEY = "n"
SERVED_BY_KEY = "f"
PLACED_KEYS = (CALL_KEY, API_KEY, SERVED_BY_KEY)

TRACE_KEYS: dict[str, dict[str, str]] = {
    "attribution": {
        "v": "version",
        "g": "grant",
        "m": "member",
        "a": "client application",
        "s": "what named the cost center",
        "w": "why the gateway chose the cost center",
        "r": "MCP call",
        "i": "model caller's application",
    },
    "deny": {
        "v": "version",
        "r": "reason",
        "o": "caller",
        "a": "client application",
    },
    "outcome": {
        "v": "version",
        "s": "status the caller got",
        "b": "backend's status",
        "t": "milliseconds the call took",
        "d": "milliseconds the backend took",
        "e": "what raised the error",
    },
    "attempt": {
        "v": "version",
        "m": "pool model",
        "n": "attempt",
        "b": "backend",
        "s": "status",
        "e": "capacity exhausted",
        "h": "host",
        "p": "path",
    },
}
# The kinds a self-hosted gateway's policy adds ``PLACED_KEYS`` to. It has no pools.
PLACED_KINDS = ("attribution", "deny", "outcome")
