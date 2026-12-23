"""The policy parts particular to OpenAI-compatible chat backends (ADR 0037).

The provider is outside Azure and MOSAIC has never met it, so this format gets more than the
shared governed policy: requests are held to the declared contract, headers that would pick an
account at the provider are removed, and the gateway owns one forward that never follows a redirect.
The backend's address and certificate checks live in the backend MOSAIC writes, where nothing a
caller sends can reach them.

A model server in a customer's own network, reached through a self-hosted gateway, gets the same
policy. What differs is how the gateway signs in to it: with a key, with a client certificate, or
not at all when only its network keeps other callers away.
"""

import json
import xml.etree.ElementTree as ET

from mosaic_api.domain import (
    ApiShape,
    PolicyFacet,
    PolicyFacetKind,
    PolicySection,
    PrivateBackend,
    Publication,
)
from mosaic_api.integrations.generative_protocols import (
    CASE_VARIANTS,
    CHAT_IMAGE_FIELDS,
    CHAT_IMAGE_PREFIXES,
    CHAT_PART_FIELDS,
    CHAT_PATH,
    CHAT_READ_MESSAGE_FIELDS,
    CHAT_REFUSED_MESSAGE_FIELDS,
    CHAT_REQUEST_FIELDS,
    CHAT_TOOL_CHOICE_FIELDS,
    CHAT_TOOL_CHOICE_FUNCTION_FIELDS,
    CHAT_TOOL_FIELDS,
)
from mosaic_api.integrations.stream_usage import STREAM_USAGE_NOTE, asks_for_stream_usage

# Removed besides the credentials every key backend strips: Google's key header, which means nothing
# here but could be a caller's own; two that choose which of the provider's accounts is charged; and
# two that can carry a caller's session or proxy credential for another host.
CHAT_REMOVED_HEADERS: tuple[str, ...] = (
    "x-goog-api-key",
    "OpenAI-Organization",
    "OpenAI-Project",
    "Cookie",
    "Proxy-Authorization",
)
# Response headers that would move the caller elsewhere, set state on the gateway's host, or name
# the provider account behind the gateway.
CHAT_REMOVED_RESPONSE_HEADERS: tuple[str, ...] = (
    "Location",
    "Set-Cookie",
    "openai-organization",
    "openai-project",
)
CHAT_REDIRECT_BODY = json.dumps(
    {
        "error": {
            "message": "The model backend returned an unsupported redirect.",
            "type": "api_error",
        }
    },
    separators=(",", ":"),
)
CHAT_REQUEST_REFUSED = (
    "Unsupported chat request. Send only standard Chat Completions fields, text or inline PNG "
    "and JPEG images, and function tools that your application runs."
)
# What an administrator may have to act on, so it's a warning in the review.
CHAT_PLAN_NOTES: tuple[str, ...] = (
    "MOSAIC doesn't send the key to the provider to check it, so an authorized gateway request is "
    "what tells whether the provider accepts it.",
    "Ask for usage when you stream, with stream_options.include_usage. Without it, a stream can "
    "end with no token count, and MOSAIC records that call's usage as unknown.",
)


_FORWARD_NOTE = (
    "The gateway checks the server's certificate chain and name before it sends the key, and never "
    "follows a redirect."
)


PRIVATE_KEY_NOTE = (
    "MOSAIC can't reach a private server to check its key, so an authorized gateway request is "
    "what tells whether the server accepts it."
)
PRIVATE_USAGE_NOTE = (
    "If the server still reports no counts for a stream, MOSAIC records that call's usage as "
    "unknown, not zero."
)
_PRIVATE_NOTES: dict[str, str] = {
    "apiKey": PRIVATE_KEY_NOTE,
    "mutualTls": "The server has to require the gateway's client certificate. If it only accepts "
    "one, anyone who can reach the server can call it without MOSAIC.",
    "networkBoundary": "The server takes no key, so anyone who can reach it can use the model "
    "without MOSAIC. Only your network keeps them away.",
}


def is_external_chat(publication: Publication) -> bool:
    return publication.api_shape == ApiShape.OPENAI_CHAT


def chat_plan_notes(publication: Publication) -> tuple[str, ...]:
    """What an administrator may have to act on for this publication's backend."""

    private = publication.private_backend
    if private is not None:
        return (_PRIVATE_NOTES[private.protection], STREAM_USAGE_NOTE, PRIVATE_USAGE_NOTE)
    return (STREAM_USAGE_NOTE,) if asks_for_stream_usage(publication) else CHAT_PLAN_NOTES


def chat_forward_notes(publication: Publication) -> tuple[str, ...]:
    if publication.private_backend is None:
        return (_FORWARD_NOTE, *chat_plan_notes(publication))
    return (
        "The gateway checks the server's certificate chain and name on every call, and never "
        "follows a redirect.",
        *chat_plan_notes(publication),
    )


def append_client_certificate(fragment: ET.Element, private: PrivateBackend) -> None:
    """Present the gateway's own certificate, or add nothing for a server that asks for none.

    The certificate is one an administrator already put in API Management. MOSAIC names it by its
    ID and never sees its private key.
    """

    if private.client_certificate_id is not None:
        ET.SubElement(
            fragment,
            "authentication-certificate",
            {"certificate-id": private.client_certificate_id},
        )


def describe_private_sign_in(private: PrivateBackend) -> PolicyFacet | None:
    """Say outright that a server is called without a sign-in, which no policy element would."""

    if private.protection != "networkBoundary":
        return None
    return PolicyFacet(
        kind=PolicyFacetKind.AUTHENTICATION,
        element="forward-request",
        section=PolicySection.BACKEND,
        summary="Calls the model server without a key or a certificate.",
        details=[_PRIVATE_NOTES["networkBoundary"]],
        managed_by_mosaic=True,
    )


def chat_request_guard() -> list[str]:
    """Lines of a policy expression that is true when a request is outside the contract.

    A server that ignores case in names could read a request differently from the gateway, so the
    small objects have lists of names, and a message can't spell a name the gateway reads another
    way. ``validate_request`` has the same rules.
    """

    def names(values: tuple[str, ...]) -> str:
        return "new [] { " + ", ".join(json.dumps(value) for value in values) + " }"

    def others(value: str, allowed: str) -> str:
        return f"({value} as JObject).Properties().Any(item => !{allowed}.Contains(item.Name))"

    # What ``ignoring_case`` does. An expression can't call a function of its own.
    folded = "".join(
        f".Replace({json.dumps(letter)}, {json.dumps(plain)})"
        for letter, plain in CASE_VARIANTS.items()
    )
    images = " && ".join(
        f"!url.StartsWith({json.dumps(prefix)}, StringComparison.Ordinal)"
        for prefix in CHAT_IMAGE_PREFIXES
    )
    return [
        "try {",
        "var body = context.Request.Body.As<JObject>(preserveContent: true);",
        f"var allowed = {names(CHAT_REQUEST_FIELDS)};",
        "foreach (var field in body.Properties()) {",
        "if (!allowed.Contains(field.Name)) { return true; } }",
        'var stream = body["stream"];',
        "if (stream != null && stream.Type != JTokenType.Boolean) { return true; }",
        'var modalities = body["modalities"];',
        "if (modalities != null && (!(modalities is JArray) || "
        '((JArray)modalities).Any(item => (string)item != "text"))) { return true; }',
        'var tools = body["tools"];',
        f"var toolFields = {names(CHAT_TOOL_FIELDS)};",
        "if (tools != null && (!(tools is JArray) || "
        '((JArray)tools).Any(tool => (string)tool["type"] != "function" || '
        f"{others('tool', 'toolFields')}))) {{ return true; }}",
        'var choice = body["tool_choice"];',
        f"var choiceFields = {names(CHAT_TOOL_CHOICE_FIELDS)};",
        f"var chosenFields = {names(CHAT_TOOL_CHOICE_FUNCTION_FIELDS)};",
        'if (choice is JObject && ((string)choice["type"] != "function" || '
        f"{others('choice', 'choiceFields')} || "
        '!(choice["function"] is JObject) || (string)choice["function"]["name"] == null || '
        f"""{others('choice["function"]', 'chosenFields')})) {{ return true; }}""",
        'if (choice != null && !(choice is JObject) && !(new [] { "auto", "none", "required" })'
        ".Contains((string)choice)) { return true; }",
        'var messages = body["messages"] as JArray;',
        "if (messages == null || messages.Count == 0) { return true; }",
        f"var media = {names(CHAT_REFUSED_MESSAGE_FIELDS)};",
        f"var read = {names(CHAT_READ_MESSAGE_FIELDS)};",
        f"var partFields = {names(CHAT_PART_FIELDS)};",
        f"var imageFields = {names(CHAT_IMAGE_FIELDS)};",
        "foreach (var message in messages) {",
        "if (!(message is JObject)) { return true; }",
        "foreach (var field in (message as JObject).Properties()) {",
        "if (!read.Contains(field.Name) && "
        f"read.Contains(field.Name{folded}.ToLowerInvariant())) {{ return true; }} }}",
        "if (media.Any(name => message[name] != null && "
        "message[name].Type != JTokenType.Null)) { return true; }",
        # JSON.NET reads text that is only a time as a date.
        'var content = message["content"];',
        "if (content != null && !(content is JArray) && content.Type != JTokenType.String && "
        "content.Type != JTokenType.Date && content.Type != JTokenType.Null) { return true; }",
        "var parts = content as JArray;",
        "if (parts == null) { continue; }",
        "foreach (var part in parts) {",
        f"if (!(part is JObject) || {others('part', 'partFields')}) {{ return true; }}",
        'var type = (string)part["type"];',
        'var image = part["image_url"];',
        'if (type == "text" && (image == null || image.Type == JTokenType.Null)) { continue; }',
        'if (type != "image_url" || !(image is JObject) || '
        f"{others('image', 'imageFields')}) {{ return true; }}",
        'var url = (string)image["url"];',
        f"if (url == null || ({images})) {{ return true; }}",
        "} }",
        "return false;",
        "} catch { return true; }",
    ]


def append_chat_route(fragment: ET.Element) -> None:
    """Remove the caller's provider headers and send every call to the one operation.

    The backend's URL carries the approved base path, so only the operation is written here. No
    query parameter is copied: the contract has none, and one could carry a credential.
    """

    for name in CHAT_REMOVED_HEADERS:
        ET.SubElement(fragment, "set-header", {"name": name, "exists-action": "delete"})
    ET.SubElement(
        fragment, "rewrite-uri", {"template": CHAT_PATH, "copy-unmatched-params": "false"}
    )


def append_owned_forward(
    policies: ET.Element, *, removed_headers: tuple[str, ...], redirect_body: str
) -> None:
    """Forward once, unbuffered so streams flow, and turn a redirect into an error.

    There is no ``<base/>`` in the backend section, because an inherited forward would send each
    request a second time.
    """

    ET.SubElement(
        ET.SubElement(policies, "backend"),
        "forward-request",
        {"buffer-response": "false", "follow-redirects": "false"},
    )
    outbound = ET.SubElement(policies, "outbound")
    ET.SubElement(outbound, "base")
    for name in removed_headers:
        ET.SubElement(outbound, "set-header", {"name": name, "exists-action": "delete"})
    redirected = ET.SubElement(
        ET.SubElement(outbound, "choose"),
        "when",
        {
            "condition": "@(context.Response.StatusCode >= 300 && "
            "context.Response.StatusCode < 400)"
        },
    )
    response = ET.SubElement(redirected, "return-response")
    ET.SubElement(response, "set-status", {"code": "502", "reason": "Bad Gateway"})
    header = ET.SubElement(
        response, "set-header", {"name": "Content-Type", "exists-action": "override"}
    )
    ET.SubElement(header, "value").text = "application/json"
    ET.SubElement(response, "set-body").text = redirect_body
    ET.SubElement(ET.SubElement(policies, "on-error"), "base")
