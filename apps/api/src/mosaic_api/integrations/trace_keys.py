"""The keys of each trace MOSAIC's policies write, in one place.

A trace is ``mosaic-<kind> v=1`` followed by space-separated ``key=value`` pairs. The queries in
``integrations/loganalytics`` take the first pair with a key, so a key written twice in one message
hides the second value. Every key a policy writes is listed here, and :func:`trace_pairs` refuses
one that isn't, or that a message already has.
"""

from collections.abc import Mapping, Sequence
from typing import Literal

TraceKind = Literal["attribution", "deny", "attempt", "outcome", "exchange", "unfinished"]

# What a self-hosted gateway's policy adds to its traces, so MOSAIC can tell whose call each is
# without resource logs. ``runtime_kql.served_by`` says how the gateway is named.
CALL_KEY = "c"
API_KEY = "n"
SERVED_BY_KEY = "f"
PLACED_KEYS: Mapping[str, str] = {
    CALL_KEY: "the call's own ID",
    API_KEY: "API",
    SERVED_BY_KEY: "gateway the call came from",
}


def _placed(keys: Mapping[str, str]) -> Mapping[str, str]:
    """A kind a self-hosted gateway writes: its own keys, and the ones its policy adds."""

    if shared := set(keys) & set(PLACED_KEYS):
        raise ValueError(f"A self-hosted gateway's policy already adds {sorted(shared)}")
    return {**keys, **PLACED_KEYS}


TRACE_KEYS: Mapping[TraceKind, Mapping[str, str]] = {
    "attribution": _placed({
        "v": "version",
        "g": "grant",
        "m": "security-group member",
        "a": "client application",
        "s": "how the cost center was chosen",
        "w": "why the gateway chose it",
        "r": "MCP call",
        "i": "MCP server's model caller",
        "t": "tags read from the caller's token",
        "p": "whether the call could have used prompt caching",
    }),
    "deny": _placed({"v": "version", "r": "reason", "o": "caller", "a": "client application"}),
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
    # Only a self-hosted gateway writes this one, as the call ends.
    "outcome": _placed({
        "v": "version",
        "s": "status the caller got",
        "b": "backend's status",
        "t": "milliseconds the call took",
        "d": "milliseconds the backend took",
        "e": "what raised the error",
    }),
    # Written only when the gateway can't sign in to a model's provider.
    "exchange": {"v": "version", "p": "provider", "step": "sign-in step that failed"},
    # Written only when the gateway couldn't finish checking a body. The reason is last, because
    # it's a sentence.
    "unfinished": {
        "v": "version",
        "step": "what the check was doing",
        "ms": "milliseconds into the call",
        "code": "number of the kind of failure",
        "reason": "what stopped it",
    },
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
