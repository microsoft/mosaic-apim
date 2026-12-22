"""Asking a Chat Completions provider for the token counts of a streamed call.

A provider that speaks Chat Completions leaves token counts out of a stream unless the request sets
``stream_options.include_usage``. Without them, MOSAIC can't say what a streamed call used. For the
providers in :data:`STREAM_USAGE_PROVIDERS`, and for a model server on the customer's own network,
the gateway sets that one field when a caller streams and hasn't already. It's a named exception to
MOSAIC's rule that a request body isn't edited (ADR 0012), so it's kept as narrow as it can be:

- A call that isn't streamed, or that already asks for usage, is forwarded exactly as it was sent.
- Otherwise the field is set inside the caller's own text, and every other character is forwarded as
  it was sent. The body is read as JSON to decide and to check, and never written back from it:
  JSON.NET reads a message that is only a timestamp as a date, and can write it in another form, so
  the provider would get a prompt the caller didn't send.
- A streamed call the gateway can't set the field on is refused, never forwarded uncounted.
- So is any call that another server could read differently, streamed or not. JSON.NET accepts more
  than strict JSON does, and keeps the last of two members with one name. A server that keeps the
  first could stream a call that the gateway took for an ordinary one. So the names that matter have
  to be written once and without escapes, and the body can't use single quotes, bare names or
  comments.

The new text is worked out once, before the limits, and set after them. So nothing in between may
change the body.

To use it for another provider, add the provider to ``STREAM_USAGE_PROVIDERS``. That also makes the
provider need the ``streamUsage`` proof before Apply opens. A self-hosted server needs the same
shown on a self-hosted gateway, which is the ``privateStreamUsage`` proof.
"""

import xml.etree.ElementTree as ET

from mosaic_api.domain import PolicyFacet, PolicyFacetKind, PolicySection, Publication
from mosaic_api.integrations.generative_protocols import STREAM_USAGE_PROVIDERS

STREAM_USAGE_REFUSED = (
    "The gateway couldn't be sure to count this call's tokens. Send strict JSON, without comments, "
    "single quotes or escapes in names, and name stream and stream_options no more than once each. "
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
# No body is only this word, so it can't be mistaken for one.
_REFUSE = "refuse"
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
        "try {",
        "var body = context.Request.Body.As<JObject>(preserveContent: true);",
        'var stream = body["stream"];',
        'var options = body["stream_options"];',
        "var listed = options != null && options.Type == JTokenType.Object;",
        'var asked = listed ? options["include_usage"] : null;',
        "var text = context.Request.Body.As<string>(preserveContent: true);",
        # Walk the text once. Only the body's own members count, and stream_options' own.
        "var depth = 0; var inside = false; var streamSeen = 0;",
        "var optionsAt = 0; var optionsSeen = 0; var askedAt = 0; var askedSeen = 0;",
        "for (var i = 0; i < text.Length; i++) {",
        "var c = text[i];",
        f"if (c == '{_OPEN}' || c == '[') {{ depth++; }}",
        f"else if (c == '{_CLOSE}' || c == ']') {{ depth--; }}",
        "else if (c == '\"') {",
        "var from = i + 1; var plain = true;",
        "i++;",
        "while (text[i] != '\"') {",
        "if (text[i] == '\\\\') { plain = false; i++; }",
        "i++;",
        "}",
        "var to = i; var at = i + 1;",
        "while (Char.IsWhiteSpace(text[at])) { at++; }",
        # A colon makes it a name. Only these names are copied, so a long message never is.
        "if (text[at] == ':') {",
        "i = at; at++;",
        "if (depth == 1 || (depth == 2 && inside)) {",
        f'if (!plain) {{ return "{_REFUSE}"; }}',
        "while (Char.IsWhiteSpace(text[at])) { at++; }",
        "var name = text.Substring(from, to - from);",
        "if (depth == 1) {",
        'inside = name == "stream_options";',
        'if (name == "stream") { streamSeen++; }',
        "if (inside) { optionsAt = at; optionsSeen++; }",
        '} else if (String.Equals(name, "include_usage", StringComparison.OrdinalIgnoreCase)) {',
        "askedAt = at; askedSeen++;",
        "} } } }",
        # Outside strings, strict JSON has no single quote or slash, and a colon only after a name.
        f"else if (c == '\\'' || c == '/' || c == ':') {{ return \"{_REFUSE}\"; }}",
        "}",
        "if (streamSeen != (stream == null ? 0 : 1) || optionsSeen != (options == null ? 0 : 1)"
        f' || askedSeen != (asked == null ? 0 : 1)) {{ return "{_REFUSE}"; }}',
        'if (stream == null || !(bool)stream) { return ""; }',
        'if (asked != null && asked.Type == JTokenType.Boolean && (bool)asked) { return ""; }',
        'var start = 0; var size = 0; var put = "";',
        "if (options == null) {",
        f'start = text.IndexOf("{_OPEN}", StringComparison.Ordinal) + 1;',
        f'put = "\\"stream_options\\":{_OPEN}{_FIELD}{_CLOSE},";',
        "} else if (options.Type == JTokenType.Null) {",
        f'start = optionsAt; size = 4; put = "{_OPEN}{_FIELD}{_CLOSE}";',
        "} else if (listed && asked == null) {",
        f'start = optionsAt + 1; put = "{_FIELD}" + (options.HasValues ? "," : "");',
        "} else if (listed && asked.Type == JTokenType.Boolean) {",
        'start = askedAt; size = 5; put = "true";',
        "} else if (listed && asked.Type == JTokenType.Null) {",
        'start = askedAt; size = 4; put = "true";',
        f'}} else {{ return "{_REFUSE}"; }}',
        "var counted = text.Substring(0, start) + put + text.Substring(start + size);",
        'var check = JObject.Parse(counted)["stream_options"]["include_usage"];',
        f'return check.Type == JTokenType.Boolean && (bool)check ? counted : "{_REFUSE}";',
        f'}} catch {{ return "{_REFUSE}"; }}',
    ]


def stream_usage_refused() -> str:
    """A condition that is true for a call whose tokens the gateway couldn't be sure to count."""

    return f'@({_VALUE} == "{_REFUSE}")'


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
            "Refuses a call that names stream or stream_options twice, or whose JSON has comments, "
            "single quotes or bare names. The provider could read it differently, and stream "
            "without counts.",
            "The stream ends with one more chunk, which has the counts and an empty choices list.",
        ],
        attributes={"stream_options.include_usage": "true"},
        managed_by_mosaic=True,
    )
