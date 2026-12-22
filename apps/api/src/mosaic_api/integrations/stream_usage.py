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
    "A streamed call needs a JSON body. If it sends stream_options, send it once, as an object, "
    "with include_usage left out or set to true or false. The gateway sets include_usage there, so "
    "that the call's tokens are counted."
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

    It's empty when the call is forwarded as it was sent, and ``refuse`` when the field can't be
    set. It runs after the request guard, which has already refused a ``stream`` that isn't a
    boolean.
    """

    return [
        "try {",
        "var body = context.Request.Body.As<JObject>(preserveContent: true);",
        'var stream = body["stream"];',
        'if (stream == null || !(bool)stream) { return ""; }',
        'var options = body["stream_options"];',
        "var listed = options != null && options.Type == JTokenType.Object;",
        'var asked = listed ? options["include_usage"] : null;',
        'if (asked != null && asked.Type == JTokenType.Boolean && (bool)asked) { return ""; }',
        "var text = context.Request.Body.As<string>(preserveContent: true);",
        'var start = 0; var size = 0; var put = "";',
        "if (options == null) {",
        f'start = text.IndexOf("{_OPEN}", StringComparison.Ordinal) + 1;',
        f'put = "\\"stream_options\\":{_OPEN}{_FIELD}{_CLOSE},";',
        "} else {",
        # Find where the values start in the text, by walking it once: only the body's own
        # stream_options counts, and only that object's own include_usage.
        "var depth = 0; var inside = false;",
        "var optionsAt = 0; var optionsSeen = 0; var askedAt = 0; var askedSeen = 0;",
        "for (var i = 0; i < text.Length; i++) {",
        "var c = text[i];",
        f"if (c == '{_OPEN}' || c == '[') {{ depth++; }}",
        f"else if (c == '{_CLOSE}' || c == ']') {{ depth--; }}",
        "else if (c == '\"') {",
        "var from = i + 1;",
        "i++;",
        "while (text[i] != '\"') { i = i + (text[i] == '\\\\' ? 2 : 1); }",
        # Anything longer isn't one of the two names, so a long message isn't copied.
        'var name = i - from > 14 ? "" : text.Substring(from, i - from);',
        'if (depth == 1) { inside = name == "stream_options"; }',
        'if (inside && (depth == 1 || (depth == 2 && name == "include_usage"))) {',
        "var at = i + 1;",
        "while (Char.IsWhiteSpace(text[at])) { at++; }",
        "if (text[at] == ':') {",
        "at++;",
        "while (Char.IsWhiteSpace(text[at])) { at++; }",
        "if (depth == 1) { optionsAt = at; optionsSeen++; }",
        "else { askedAt = at; askedSeen++; }",
        "} } } }",
        # A name written twice, or in escapes, could be read differently by the provider.
        f'if (optionsSeen != 1 || askedSeen != (asked == null ? 0 : 1)) {{ return "{_REFUSE}"; }}',
        "if (options.Type == JTokenType.Null) {",
        f'start = optionsAt; size = 4; put = "{_OPEN}{_FIELD}{_CLOSE}";',
        "} else if (listed && asked == null) {",
        f'start = optionsAt + 1; put = "{_FIELD}" + (options.HasValues ? "," : "");',
        "} else if (listed && asked.Type == JTokenType.Boolean) {",
        'start = askedAt; size = 5; put = "true";',
        "} else if (listed && asked.Type == JTokenType.Null) {",
        'start = askedAt; size = 4; put = "true";',
        f'}} else {{ return "{_REFUSE}"; }}',
        "}",
        "var counted = text.Substring(0, start) + put + text.Substring(start + size);",
        'var check = JObject.Parse(counted)["stream_options"]["include_usage"];',
        f'return check.Type == JTokenType.Boolean && (bool)check ? counted : "{_REFUSE}";',
        f'}} catch {{ return "{_REFUSE}"; }}',
    ]


def stream_usage_refused() -> str:
    """A condition that is true for a stream the field can't be set on."""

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
            "The stream ends with one more chunk, which has the counts and an empty choices list.",
        ],
        attributes={"stream_options.include_usage": "true"},
        managed_by_mosaic=True,
    )
