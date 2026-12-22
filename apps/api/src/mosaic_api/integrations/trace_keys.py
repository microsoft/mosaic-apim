"""The keys of each trace MOSAIC's policies write, in one place.

A trace is ``mosaic-<kind> v=1`` followed by space-separated ``key=value`` pairs. The queries in
``integrations/loganalytics`` take the first pair with a key, so a key written twice in one message
hides the second value. Every key a policy writes is listed here, and :func:`trace_pairs` refuses
one that isn't, or that a message already has.
"""

from collections.abc import Mapping, Sequence
from typing import Literal

TraceKind = Literal["attribution", "deny", "attempt", "exchange"]

TRACE_KEYS: Mapping[TraceKind, Mapping[str, str]] = {
    "attribution": {
        "v": "version",
        "g": "grant",
        "m": "security-group member",
        "a": "client application",
        "s": "how the cost center was chosen",
        "w": "why the gateway chose it",
        "r": "MCP call",
        "i": "MCP server's model caller",
        "t": "tags read from the caller's token",
    },
    "deny": {"v": "version", "r": "reason", "o": "caller", "a": "client application"},
    "attempt": {
        "v": "version",
        "m": "pool model",
        "n": "attempt",
        "b": "backend",
        "s": "status",
        "e": "exhausted",
        "h": "host",
        "p": "path",
    },
    "exchange": {"v": "version", "p": "provider", "step": "the sign-in step that failed"},
}


def trace_pairs(kind: TraceKind, pairs: Sequence[tuple[str, str]]) -> list[str]:
    """Each pair as a C# expression that appends it, after the message's ``v=1``."""

    known = TRACE_KEYS[kind]
    seen = {"v"}
    for key, _ in pairs:
        if key not in known:
            raise ValueError(f"The {kind} trace has no key {key!r}; add it to TRACE_KEYS")
        if key in seen:
            raise ValueError(f"The {kind} trace already has the key {key!r}")
        seen.add(key)
    return [f'" {key}=" + {expression}' for key, expression in pairs]
