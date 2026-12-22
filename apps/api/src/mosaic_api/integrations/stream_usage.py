"""Asking a Chat Completions provider for the token counts of a streamed call.

A provider that speaks Chat Completions leaves token counts out of a stream unless the request sets
``stream_options.include_usage``. Without them, MOSAIC can't say what a streamed call used. For the
providers in :data:`STREAM_USAGE_PROVIDERS`, and for a model server on the customer's own network,
the gateway sets that one field when a caller streams and hasn't already. It's a named exception to
MOSAIC's rule that a request body isn't edited (ADR 0012), so it's kept as narrow as it can be:

- A call that isn't streamed, or that already asks for usage, is forwarded exactly as it was sent.
- Where the caller sent no ``stream_options``, the field is added in front of what they sent, and
  the rest of the text isn't parsed and written again. Writing JSON back can change it: a message
  that is only a timestamp is read as a date, and can come back in another form.
- A streamed call the gateway can't add the field to is refused, never forwarded uncounted.

To use it for another provider, add the provider to ``STREAM_USAGE_PROVIDERS``. That also makes the
provider need the ``streamUsage`` proof before Apply opens. A self-hosted server needs the same
shown on a self-hosted gateway, which is the ``privateStreamUsage`` proof.
"""

import xml.etree.ElementTree as ET

from mosaic_api.domain import PolicyFacet, PolicyFacetKind, PolicySection, Publication
from mosaic_api.integrations.generative_protocols import STREAM_USAGE_PROVIDERS

STREAM_USAGE_REFUSED = (
    "A streamed call needs a JSON body whose stream_options, if it's sent, is an object. The "
    "gateway adds include_usage there, so that the call's tokens are counted."
)
# What a review says, in place of the reminder that callers have to ask for usage themselves.
STREAM_USAGE_NOTE = (
    "The gateway asks for token counts on every streamed call, by setting "
    "stream_options.include_usage. A stream then ends with one more chunk, which has the counts "
    "and an empty choices list. Tell callers whose code expects a choice in every chunk."
)

_BODY = "var body = context.Request.Body.As<JObject>(preserveContent: true);"
_STREAMED = 'var stream = body["stream"]; var streamed = stream != null && (bool)stream;'


def asks_for_stream_usage(publication: Publication) -> bool:
    return (
        publication.private_backend is not None or publication.provider in STREAM_USAGE_PROVIDERS
    )


def stream_usage_guard() -> list[str]:
    """Lines of a policy expression that is true for a stream the field can't be added to.

    It runs after the request guard, which has already refused a ``stream`` that isn't a boolean.
    """

    return [
        "try {",
        _BODY,
        _STREAMED,
        'var options = body["stream_options"];',
        "return streamed && options != null && options.Type != JTokenType.Null "
        "&& options.Type != JTokenType.Object;",
        "} catch { return true; }",
    ]


def append_stream_usage(fragment: ET.Element) -> None:
    """Set ``stream_options.include_usage`` on a streamed call that doesn't already set it."""

    needed = "@{ " + " ".join(
        [
            _BODY,
            _STREAMED,
            'var options = body["stream_options"] as JObject;',
            'var asked = options == null ? null : options["include_usage"];',
            "return streamed && !(asked != null && asked.Type == JTokenType.Boolean "
            "&& (bool)asked);",
        ]
    ) + " }"
    when = ET.SubElement(ET.SubElement(fragment, "choose"), "when", {"condition": needed})
    # The braces are escaped so API Management can't take them for a named value's.
    ET.SubElement(when, "set-body").text = "@{ " + " ".join(
        [
            _BODY,
            'var options = body["stream_options"];',
            "if (options == null) {",
            'var usage = new JObject(new JProperty("include_usage", true));',
            'var added = new JObject(new JProperty("stream_options", usage)).ToString();',
            "var text = context.Request.Body.As<string>(preserveContent: true);",
            r'var start = text.IndexOf("\u007b", StringComparison.Ordinal);',
            'return added.Substring(0, added.Length - 1) + "," + text.Substring(start + 1);',
            "}",
            "if (options.Type == JTokenType.Null) {",
            'body["stream_options"] = new JObject();',
            "}",
            'body["stream_options"]["include_usage"] = true;',
            "return body.ToString();",
        ]
    ) + " }"


def stream_usage_facet() -> PolicyFacet:
    return PolicyFacet(
        kind=PolicyFacetKind.TRANSFORMATION,
        element="set-body",
        section=PolicySection.INBOUND,
        summary="Asks for token counts on every streamed call, so its usage is known.",
        details=[
            "Sets stream_options.include_usage to true when a call is streamed and doesn't "
            "already set it. The caller's other stream options are kept.",
            "The stream ends with one more chunk, which has the counts and an empty choices list.",
        ],
        attributes={"stream_options.include_usage": "true"},
        managed_by_mosaic=True,
    )
