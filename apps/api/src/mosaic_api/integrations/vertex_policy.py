"""The policy parts particular to Gemini on Google Vertex AI (ADR 0043).

The gateway signs in with workload identity federation: Google's security token service accepts the
gateway's Entra token, and the result is traded for a token of the service account the endpoint
names. Callers use Google's own request format on two short routes, and the policy writes the full
Google address, so nothing a caller sends chooses the project, location or model.
"""

import json
import xml.etree.ElementTree as ET
from urllib.parse import urlsplit

from mosaic_api.domain import ApiShape, Publication, VertexConfiguration
from mosaic_api.errors import ValidationError
from mosaic_api.integrations.generative_protocols import (
    GOOGLE_SCOPE,
    NATIVE_PART_FIELDS,
    NATIVE_PART_OBJECTS,
    NATIVE_REQUEST_FIELDS,
    STS_URL,
    impersonation_url,
    vertex_operation_url,
)
from mosaic_api.integrations.token_exchange import ExchangeStep, TokenExchange, form_body

TOKEN_LIFETIME_SECONDS = 3600
# Removed besides every credential: Google's key header, the header that charges another project,
# and two that can carry a caller's session or proxy credential for another host.
VERTEX_REMOVED_HEADERS: tuple[str, ...] = (
    "x-goog-api-key",
    "x-goog-user-project",
    "Cookie",
    "Proxy-Authorization",
)
VERTEX_REMOVED_RESPONSE_HEADERS: tuple[str, ...] = ("Location", "Set-Cookie")
VERTEX_REQUEST_REFUSED = (
    "Unsupported Gemini request. Send text or inline PNG and JPEG images, text output, and "
    "function declarations that your application runs."
)
# What an administrator may have to act on, so it's a warning in the review.
VERTEX_PLAN_NOTES: tuple[str, ...] = (
    "MOSAIC doesn't call Google, so an authorized gateway request is what tells whether the "
    "service account may use the model.",
)
VERTEX_FORWARD_NOTES: tuple[str, ...] = (
    "The gateway signs in to Google with its own Azure identity, and no Google key is stored. It "
    "keeps the short-lived Google token in its own memory.",
    "The gateway checks Google's certificate chain and name before it sends the token, and never "
    "follows a redirect.",
    *VERTEX_PLAN_NOTES,
)


def _google_error(message: str) -> str:
    return json.dumps(
        {"error": {"code": 502, "message": message, "status": "UNAVAILABLE"}},
        separators=(",", ":"),
    )


VERTEX_REDIRECT_BODY = _google_error("The model backend returned an unsupported redirect.")


def is_vertex(publication: Publication) -> bool:
    return publication.api_shape == ApiShape.VERTEX_GEMINI


def google_token_exchange(vertex: VertexConfiguration) -> TokenExchange:
    """Entra token to Google federated token to service-account token."""

    if (
        vertex.auth_mode != "workloadIdentityFederation"
        or vertex.service_account is None
        or vertex.workload_identity_audience is None
        or vertex.entra_audience is None
    ):
        raise ValidationError(
            "MOSAIC signs in to Google only with workload identity federation. The endpoint needs "
            "a Google service account, a federation audience and a Microsoft Entra application "
            "ID URI."
        )
    return TokenExchange(
        provider="google",
        entra_audience=vertex.entra_audience,
        steps=(
            ExchangeStep(
                url=STS_URL,
                content_type="application/x-www-form-urlencoded",
                body=form_body(
                    {
                        "grant_type": "urn:ietf:params:oauth:grant-type:token-exchange",
                        "audience": vertex.workload_identity_audience,
                        "requested_token_type": "urn:ietf:params:oauth:token-type:access_token",
                        "subject_token_type": "urn:ietf:params:oauth:token-type:jwt",
                        "scope": GOOGLE_SCOPE,
                    },
                    token_field="subject_token",
                ),
                token_field="access_token",
            ),
            ExchangeStep(
                url=impersonation_url(vertex.service_account),
                content_type="application/json",
                body=json.dumps(
                    {"scope": [GOOGLE_SCOPE], "lifetime": f"{TOKEN_LIFETIME_SECONDS}s"}
                ),
                token_field="accessToken",
                sends_previous_token=True,
            ),
        ),
        lifetime_seconds=TOKEN_LIFETIME_SECONDS,
        failure_body=_google_error("The gateway couldn't sign in to the model provider."),
    )


def vertex_request_guard() -> list[str]:
    """Lines of a policy expression that is true when a request is outside the contract."""

    def names(values: tuple[str, ...]) -> str:
        return "new [] { " + ", ".join(json.dumps(value) for value in values) + " }"

    objects = [
        line
        for kind, fields in NATIVE_PART_OBJECTS.items()
        for line in (
            f'var {kind} = part["{kind}"];',
            f"if ({kind} != null && (!({kind} is JObject) || ((JObject){kind}).Properties().Any("
            f"item => !{names(fields)}.Contains(item.Name)))) {{ return true; }}",
        )
    ]
    return [
        "try {",
        "var body = context.Request.Body.As<JObject>(preserveContent: true);",
        f"var allowed = {names(NATIVE_REQUEST_FIELDS)};",
        "foreach (var field in body.Properties()) {",
        "if (!allowed.Contains(field.Name)) { return true; } }",
        'var config = body["generationConfig"];',
        "if (config != null) {",
        'if (!(config is JObject) || config["speechConfig"] != null) { return true; }',
        # Google also reads each field by its snake_case name, which these checks don't know.
        'if (((JObject)config).Properties().Any(item => item.Name.Contains("_"))) { return true; }',
        'var modalities = config["responseModalities"];',
        "if (modalities != null && (!(modalities is JArray) || "
        '((JArray)modalities).Any(item => (string)item != "TEXT"))) { return true; } }',
        'var tools = body["tools"];',
        "if (tools != null) {",
        "if (!(tools is JArray)) { return true; }",
        "foreach (var tool in (JArray)tools) {",
        "if (!(tool is JObject) || ((JObject)tool).Properties().Any("
        'item => item.Name != "functionDeclarations")) { return true; } } }',
        'var toolConfig = body["toolConfig"];',
        "if (toolConfig != null && (!(toolConfig is JObject) || ((JObject)toolConfig)"
        '.Properties().Any(item => item.Name != "functionCallingConfig"))) { return true; }',
        'var contents = body["contents"] as JArray;',
        "if (contents == null || contents.Count == 0) { return true; }",
        f"var kinds = {names(NATIVE_PART_FIELDS)};",
        'var system = body["systemInstruction"];',
        "var turns = contents.ToList();",
        "if (system != null) { turns.Add(system); }",
        "foreach (var content in turns) {",
        'var parts = content["parts"] as JArray;',
        "if (parts == null) { return true; }",
        "foreach (var part in parts) {",
        "if (!(part is JObject) || ((JObject)part).Properties().Any("
        "item => !kinds.Contains(item.Name))) { return true; }",
        *objects,
        "if (inlineData == null) { continue; }",
        'var mime = (string)inlineData["mimeType"];',
        'if (mime != "image/png" && mime != "image/jpeg") { return true; }',
        "} }",
        "return false;",
        "} catch { return true; }",
    ]


def append_vertex_route(fragment: ET.Element, publication: Publication) -> None:
    """Remove the caller's Google headers and write the full Google address for each operation."""

    vertex = publication.vertex
    if vertex is None:
        raise ValidationError(
            "This draft was saved before MOSAIC could sign in to Google. Publish the model again."
        )
    for name in VERTEX_REMOVED_HEADERS:
        ET.SubElement(fragment, "set-header", {"name": name, "exists-action": "delete"})
    choose = ET.SubElement(fragment, "choose")
    for operation, streaming in (("generate-content", False), ("stream-generate-content", True)):
        address = urlsplit(
            vertex_operation_url(
                vertex.project_id, publication.deployment_name, streaming=streaming
            )
        )
        when = ET.SubElement(
            choose, "when", {"condition": f'@(context.Operation.Id == "{operation}")'}
        )
        ET.SubElement(
            when,
            "rewrite-uri",
            {
                "template": address.path + (f"?{address.query}" if address.query else ""),
                "copy-unmatched-params": "false",
            },
        )
