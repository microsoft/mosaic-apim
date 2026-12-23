"""Asking a Chat Completions provider for the token counts of a streamed call.

A provider that speaks Chat Completions leaves token counts out of a stream unless the request sets
``stream_options.include_usage``. Without them, MOSAIC can't say what a streamed call used. For the
providers in :data:`STREAM_USAGE_PROVIDERS`, and for a model server on the customer's own network,
the gateway sets that one field when a caller streams and hasn't already. It's a named exception to
MOSAIC's rule that a request body isn't edited (ADR 0012), so it's kept as narrow as it can be:

- A call that isn't streamed, or that already asks for usage, is forwarded exactly as it was sent.
- Otherwise the field is set inside the caller's own text, and every other character is forwarded as
  it was sent, as ``body_fields`` describes.
- A streamed call the gateway can't set the field on is refused, never forwarded uncounted.
- So is any call that another server could read differently, streamed or not, for the reasons
  ``walk_fields`` lists. A server that keeps the first of two fields with one name could stream a
  call that the gateway took for an ordinary one, and so could one that ignores a name's case.

The new text is worked out once, before the limits, and set after them. So nothing in between may
change the body.

To use it for another provider, add the provider to ``STREAM_USAGE_PROVIDERS``. That also lists the
``streamUsage`` proof for it. The recorded run covers what the gateway does to the call, with a
pretend model, so check first that the provider accepts the field and ends its streams the same way.

A self-hosted server needs the same shown on a self-hosted gateway, which is the
``privateStreamUsage`` proof. The recorded run doesn't count toward it.
"""

import xml.etree.ElementTree as ET

from mosaic_api.domain import PolicyFacet, PolicyFacetKind, PolicySection, Publication
from mosaic_api.integrations.body_fields import (
    CHECK_STEP,
    CONFIRMING,
    DECIDING,
    READING,
    REFUSE,
    WALKING,
    at_step,
    is_unfinished,
    stopped,
    walk_fields,
)
from mosaic_api.integrations.generative_protocols import STREAM_USAGE_PROVIDERS

STREAM_USAGE_REFUSED = (
    "The gateway couldn't be sure to count this call's tokens. Send strict JSON, without comments, "
    "single quotes or escapes in names, and name each field no more than once, in its usual case. "
    "If you send stream_options, make it an object, with include_usage left out or set to true or "
    "false."
)
# What a review says, in place of the reminder that callers have to ask for usage themselves.
STREAM_USAGE_NOTE = (
    "The gateway asks for token counts on every streamed call, by setting "
    "stream_options.include_usage. A stream then ends with one more chunk, which has the counts "
    "and an empty choices list. Tell callers whose code expects a choice in every chunk."
)
STREAM_BODY_VARIABLE = "mosaic-stream-body"

_VALUE = f'(string)context.Variables["{STREAM_BODY_VARIABLE}"]'
_FIELD = r"\"include_usage\":true"
# Braces in text are escaped so API Management can't take them for a named value's.
_OPEN, _CLOSE = r"\u007b", r"\u007d"


def asks_for_stream_usage(publication: Publication) -> bool:
    return (
        publication.private_backend is not None or publication.provider in STREAM_USAGE_PROVIDERS
    )


def stream_usage_body() -> list[str]:
    """Lines of a policy expression that gives the text to forward in place of the caller's.

    It's empty when the call is forwarded as it was sent, and ``refuse`` when it can't be counted.
    It runs after the request guard, which has already refused a ``stream`` that isn't a boolean.
    """

    return [
        CHECK_STEP,
        "try {",
        "var body = context.Request.Body.As<JObject>(preserveContent: true);",
        'var stream = body["stream"];',
        # Read before the walk, so a value that isn't a boolean is refused as the caller's.
        "var streamed = stream != null && (bool)stream;",
        'var options = body["stream_options"];',
        "var listed = options != null && options.Type == JTokenType.Object;",
        'var asked = listed ? options["include_usage"] : null;',
        at_step(READING),
        "var text = context.Request.Body.As<string>(preserveContent: true);",
        # Walk the body for its own two fields, then stream_options for the one inside it.
        at_step(WALKING),
        "var part = text; var count = body.Count;",
        "var optionsAt = 0; var optionsTo = 0; var askedAt = 0; var askedTo = 0;",
        'foreach (var wanted in new string[] { "stream", "stream_options", "include_usage" }) {',
        'if (wanted == "include_usage") {',
        "if (!listed) { break; }",
        "part = text.Substring(optionsAt, optionsTo - optionsAt);",
        "count = (options as JObject).Count;",
        "}",
        "var at = 0; var to = 0;",
        *walk_fields(
            "part",
            "count",
            [
                # The value alone, so the caller's spacing around it stays.
                "at = colon + 1; to = i;",
                "while (Char.IsWhiteSpace(part[at])) { at++; }",
                "while (Char.IsWhiteSpace(part[to - 1])) { to--; }",
            ],
        ),
        'if (wanted == "stream_options") { optionsAt = at; optionsTo = to; }',
        'if (wanted == "include_usage") { askedAt = optionsAt + at; askedTo = optionsAt + to; }',
        "}",
        at_step(DECIDING),
        'if (!streamed) { return ""; }',
        'if (asked != null && asked.Type == JTokenType.Boolean && (bool)asked) { return ""; }',
        'var start = 0; var stop = 0; var put = "";',
        "if (options == null) {",
        f'start = text.IndexOf("{_OPEN}", StringComparison.Ordinal) + 1; stop = start;',
        f'put = "\\"stream_options\\":{_OPEN}{_FIELD}{_CLOSE},";',
        "} else if (options.Type == JTokenType.Null) {",
        f'start = optionsAt; stop = optionsTo; put = "{_OPEN}{_FIELD}{_CLOSE}";',
        "} else if (listed && asked == null) {",
        f'start = optionsAt + 1; stop = start; put = "{_FIELD}" + (options.HasValues ? "," : "");',
        "} else if (listed"
        " && (asked.Type == JTokenType.Boolean || asked.Type == JTokenType.Null)) {",
        'start = askedAt; stop = askedTo; put = "true";',
        f'}} else {{ return "{REFUSE}"; }}',
        at_step(CONFIRMING),
        "var counted = text.Substring(0, start) + put + text.Substring(stop);",
        'var check = JObject.Parse(counted)["stream_options"]["include_usage"];',
        f'return check.Type == JTokenType.Boolean && (bool)check ? counted : "{REFUSE}";',
        stopped(),
    ]


def stream_usage_refused() -> str:
    """A condition that is true for a call whose tokens the gateway couldn't be sure to count."""

    return f'@({_VALUE} == "{REFUSE}")'


def stream_usage_unfinished() -> str:
    """A condition that is true for a call the gateway stopped checking partway."""

    return f"@({is_unfinished(f'({_VALUE})')})"


def stream_usage_result() -> str:
    """C# for what the check gave, for the trace of one that stopped."""

    return f"({_VALUE})"


def append_stream_usage(fragment: ET.Element) -> None:
    """Forward the text ``stream_usage_body`` worked out, when it's different from the caller's."""

    when = ET.SubElement(
        ET.SubElement(fragment, "choose"), "when", {"condition": f'@({_VALUE} != "")'}
    )
    ET.SubElement(when, "set-body").text = f"@({_VALUE})"


def stream_usage_facet() -> PolicyFacet:
    return PolicyFacet(
        kind=PolicyFacetKind.TRANSFORMATION,
        element="set-body",
        section=PolicySection.INBOUND,
        summary="Asks for token counts on every streamed call, so its usage is known.",
        details=[
            "Sets stream_options.include_usage to true when a call is streamed and doesn't "
            "already set it. Everything else is forwarded exactly as the caller sent it.",
            "Refuses a call that names a field twice, or whose JSON has comments, single quotes or "
            "bare names. The provider could read it differently, and stream without counts.",
            "If the gateway can't finish checking a call, it answers 500 and logs where it "
            "stopped.",
            "The stream ends with one more chunk, which has the counts and an empty choices list.",
        ],
        attributes={"stream_options.include_usage": "true"},
        managed_by_mosaic=True,
    )
