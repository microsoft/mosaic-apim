"""The Anthropic API at ``api.anthropic.com``: its host, its routes, and US-only processing.

MOSAIC publishes the Anthropic Messages API at ``/anthropic/v1/messages``, the path Microsoft
Foundry and AWS Bedrock serve it at, so a caller's base URL doesn't change with the provider.
Anthropic serves it at ``/v1/messages``. A backend URL that carries the provider's own prefix, with
a policy that strips the published one, serves all three from one API.

Everything here is shared by standalone publications and model pools, which call it from their own
renderers. Nothing here sends a request: ``provider_key_check`` sends the one MOSAIC makes, when an
administrator asks for it, as ``anthropic_key_check`` describes.
"""

import json
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict

from mosaic_api.deployment_capacity import ProcessingScope
from mosaic_api.domain import (
    AnthropicSettings,
    AnthropicSettingsUpdate,
    AnthropicSignIn,
    ModelEndpoint,
    ModelEndpointStatus,
    ModelProvider,
    PolicyFacet,
    PolicyFacetKind,
    PolicySection,
    Publication,
)
from mosaic_api.errors import ValidationError
from mosaic_api.integrations.body_fields import (
    AMBIGUOUS_BODY,
    BODY_DETAILS,
    UNFINISHED_BODY,
    append_body,
    append_refusal,
    append_rest_of_body,
)

ANTHROPIC_HOST = "api.anthropic.com"
ANTHROPIC_ORIGIN = f"https://{ANTHROPIC_HOST}"
ANTHROPIC_LABEL = "Anthropic API"
# The key its prices are entered under, beside Azure's clouds.
ANTHROPIC_CLOUD = "anthropic"
# The prefix of the published routes, which Foundry and AWS Bedrock serve as they are.
PUBLISHED_PREFIX = "/anthropic/v1"
_PROVIDER_PREFIX = "/v1"
_BASE_PATHS = frozenset({"", _PROVIDER_PREFIX})
# What follows the prefix, by operation. It's the same for every provider that serves the API.
PREFIXED_ROUTES: dict[str, str] = {
    "messages": "/messages",
    "count-tokens": "/messages/count_tokens",
}
_MESSAGES_OPERATION = "messages"

# Anthropic charges 1.1 times its standard rate for every kind of token when a request asks for
# US-only inference. https://platform.claude.com/docs/en/manage-claude/data-residency, read
# 22 December 2026.
US_PROCESSING_MULTIPLIER = 1.1
US_PROCESSING_REASON = "US-only processing costs 10% more"

# What a request for US-only processing sets in the body, whatever the caller asked for.
US_PROCESSING_FIELDS = {"inference_geo": "us"}
# The caller's text without that field.
US_BODY_VARIABLE = "mosaic-body-rest-us"

ANTHROPIC_ENDPOINT_NOTES: tuple[str, ...] = (
    "MOSAIC reaches the Anthropic API with a key from Key Vault. It stores only the secret's "
    "identifier, and API Management reads the key from Key Vault itself.",
    "MOSAIC sends the key to Anthropic only when an administrator asks: Check key, or, where it's "
    "turned on, reading Anthropic's model list. Both list models and run none. Neither shows which "
    "models the key can call.",
    "Models are declared by their Anthropic model ID.",
)
KEY_NOT_CHECKED_MESSAGE = (
    "This endpoint's API key hasn't been checked with Anthropic yet. Choose Check key on the "
    "endpoint, or the first request will show whether Anthropic accepts it."
)
# A Claude Console administrator key manages the whole organization, and can't call a model.
# https://platform.claude.com/docs/en/manage-claude/admin-api-keys, read 22 December 2026.
_ADMIN_KEY_PREFIX = "sk-ant-admin"
ADMIN_KEY_MESSAGE = (
    "This is an Anthropic administrator key. It manages your whole organization and can't call a "
    "model, so a gateway must never hold it. Use an API key from the workspace instead."
)
NO_DISCOVERY_MESSAGE = (
    "MOSAIC doesn't add models from Anthropic's list, because a listed model isn't proof that the "
    "key can call it. Declare the model IDs to serve instead. Model discovery can show the list."
)
_US_ONLY_NOTICE = (
    "Requests are sent with US-only processing, which costs 10% more. Models before Claude 4.6 "
    "refuse it."
)
_ANYWHERE_NOTICE = (
    "They may be processed outside the United States. To prevent that, require US processing on "
    "the endpoint."
)
READDRESSED_WARNING = (
    "Adding or removing an Anthropic API deployment changes the address of this pool's other "
    "Claude deployments too. Calls to the pool can fail for a short time while the change applies."
)

INVALID_REQUEST_BODY = (
    '{"type":"error","error":{"type":"invalid_request_error","message":"Send a JSON body whose '
    'model is the one this API publishes."}}'
)
_AMBIGUOUS_REQUEST_BODY = json.dumps(
    {"type": "error", "error": {"type": "invalid_request_error", "message": AMBIGUOUS_BODY}},
    separators=(",", ":"),
)
_UNFINISHED_REQUEST_BODY = json.dumps(
    {"type": "error", "error": {"type": "api_error", "message": UNFINISHED_BODY}},
    separators=(",", ":"),
)

# The header that picks the workspace a request is billed to and governed by. Which workspace a
# published model uses is the administrator's choice, made with the key, so a caller's is removed.
WORKSPACE_HEADER = "anthropic-workspace-id"

# Response headers that would tell a pool's caller that Anthropic answered, or whose organization
# and workspace the key belongs to. A pool removes them only when it has an Anthropic API member.
ANTHROPIC_RESPONSE_HEADERS: tuple[str, ...] = (
    "anthropic-organization-id",
    WORKSPACE_HEADER,
    "request-id",
)


def is_anthropic_host(host: str | None) -> bool:
    """Whether a host is the Anthropic API's own."""

    return (host or "").casefold().rstrip(".") == ANTHROPIC_HOST


def is_admin_key(key: str) -> bool:
    """Whether a key is a Claude Console administrator key, by the prefix Anthropic gives them."""

    return key.strip().casefold().startswith(_ADMIN_KEY_PREFIX)


class AnthropicEndpointUrl(BaseModel):
    """The Anthropic API's address. There is one, and the gateway sends it a key, so it's pinned."""

    model_config = ConfigDict(frozen=True)

    host: str = ANTHROPIC_HOST

    @classmethod
    def parse(cls, value: str) -> "AnthropicEndpointUrl":
        expected = f"The Anthropic API's address is {ANTHROPIC_ORIGIN}"
        try:
            parts = urlsplit(value.strip())
            port = parts.port
        except ValueError:
            raise ValueError(expected) from None
        if (
            parts.scheme.casefold() != "https"
            or not is_anthropic_host(parts.hostname)
            or parts.username is not None
            or parts.password is not None
            or port not in {None, 443}
            or parts.query
            or parts.fragment
        ):
            raise ValueError(f"{expected}, over https with no port, query or fragment")
        if parts.path.rstrip("/").casefold() not in _BASE_PATHS:
            raise ValueError(f"{expected}, without an operation path")
        return cls()

    @property
    def origin(self) -> str:
        return ANTHROPIC_ORIGIN


# -- what a review and an endpoint's page say ------------------------------------------------


def stored_settings(settings: AnthropicSettings | None) -> AnthropicSettings | None:
    """What an endpoint's record keeps: nothing, unless an administrator decided something."""

    if settings is None or not (settings.us_processing_only or settings.federation is not None):
        return None
    return settings


def updated_settings(
    saved: AnthropicSettings | None, update: AnthropicSettingsUpdate | None
) -> AnthropicSettings | None:
    """An endpoint's settings after an administrator's change, which can't change how it signs in.

    A change that doesn't say where requests are processed leaves that as it was. No change at all
    (``null``) clears what an administrator decided.

    Raises ``ValidationError`` when they name the gateways of a rule the endpoint doesn't have.
    """

    federation = saved.federation if saved is not None else None
    us_only = update is not None and (
        update.us_processing_only
        if update.us_processing_only is not None
        else saved is not None and saved.us_processing_only
    )
    if update is not None and update.gateways is not None:
        if saved is None or federation is None:
            raise ValidationError(
                "This endpoint signs in to Anthropic with a key, so it has no sign-in rule for a "
                "gateway to be covered by."
            )
        federation = federation.model_copy(update={"gateways": update.gateways})
    return stored_settings(AnthropicSettings(us_processing_only=us_only, federation=federation))


def requires_us_processing(endpoint: ModelEndpoint) -> bool:
    return endpoint.anthropic is not None and endpoint.anthropic.us_processing_only


def processing_scope(endpoint: ModelEndpoint) -> ProcessingScope:
    """Where Anthropic may process this endpoint's requests, in the terms pools compare."""

    return (
        ProcessingScope.DATA_ZONE if requires_us_processing(endpoint) else ProcessingScope.GLOBAL
    )


def _where(us_processing: bool) -> str:
    return _US_ONLY_NOTICE if us_processing else _ANYWHERE_NOTICE


def key_concern(endpoint: ModelEndpoint) -> str | None:
    """Why the key might not work, as of its last check, or None once Anthropic accepted it."""

    if endpoint.access.can_read:
        return None
    if endpoint.azure_cloud == "government":
        # Check key can't run there: MOSAIC never reads a key kept in Azure Government.
        return endpoint.access.message
    if endpoint.status == ModelEndpointStatus.PENDING:
        return KEY_NOT_CHECKED_MESSAGE
    return endpoint.access.message or KEY_NOT_CHECKED_MESSAGE


def publication_notices(endpoint: ModelEndpoint) -> list[str]:
    """What an administrator is told before publishing a model from the Anthropic API."""

    concern = None if endpoint.is_keyless_anthropic() else key_concern(endpoint)
    return [
        "Anthropic processes this API's requests outside Azure, prompts included. "
        + _where(requires_us_processing(endpoint)),
        *([concern] if concern else []),
    ]


def member_disclosure(endpoint: ModelEndpoint, label: str) -> str:
    """Where Anthropic processes the requests a pool member serves."""

    return (
        f"{label} is on the Anthropic API, outside Azure, so Anthropic processes the requests it "
        f"serves, prompts included. {_where(requires_us_processing(endpoint))}"
    )


# -- the published route and the provider's ---------------------------------------------------


def _literal(value: str) -> str:
    """A C# string literal for a policy expression."""

    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def on_messages(choose: ET.Element) -> ET.Element:
    """Where a rule for Messages requests goes. Counting tokens takes no processing location."""

    return ET.SubElement(
        choose,
        "when",
        {"condition": f"@(context.Operation.Id == {_literal(_MESSAGES_OPERATION)})"},
    )


def prefixed_backend_url(origin: str) -> str:
    """A backend URL that carries its provider's prefix, for a policy that strips the published one.

    ``origin`` is what ``anthropic_origin`` returned, so it's a host MOSAIC already accepted.
    """

    return f"{origin}{_PROVIDER_PREFIX if origin == ANTHROPIC_ORIGIN else PUBLISHED_PREFIX}"


def append_prefix_rewrites(fragment: ET.Element) -> None:
    """Strip the published prefix, because each backend URL carries its provider's own."""

    rewrites = ET.SubElement(fragment, "choose")
    for operation, route in PREFIXED_ROUTES.items():
        when = ET.SubElement(
            rewrites, "when", {"condition": f"@(context.Operation.Id == {_literal(operation)})"}
        )
        ET.SubElement(when, "rewrite-uri", {"template": route, "copy-unmatched-params": "true"})


def _remove_workspace_choice(fragment: ET.Element) -> None:
    ET.SubElement(fragment, "set-header", {"name": WORKSPACE_HEADER, "exists-action": "delete"})


def _append_us_processing(fragment: ET.Element) -> None:
    """Ask for US-only processing, whatever the caller asked for."""

    messages = on_messages(ET.SubElement(fragment, "choose"))
    append_rest_of_body(messages, US_BODY_VARIABLE, US_PROCESSING_FIELDS)
    append_refusal(
        messages,
        [US_BODY_VARIABLE],
        ambiguous=_AMBIGUOUS_REQUEST_BODY,
        unfinished=_UNFINISHED_REQUEST_BODY,
    )
    append_body(messages, US_BODY_VARIABLE, US_PROCESSING_FIELDS)


# -- standalone publications ------------------------------------------------------------------


def serves_from_anthropic(publication: Publication) -> bool:
    return publication.provider == ModelProvider.ANTHROPIC


def with_endpoint_settings(publication: Publication, endpoint: ModelEndpoint) -> Publication:
    """The publication as its policy is rendered today, with what its endpoint requires.

    Read from the endpoint at every plan and apply, so changing it there needs a new review.
    """

    if not serves_from_anthropic(publication):
        return publication
    federation = endpoint.anthropic.federation if endpoint.anthropic is not None else None
    return publication.model_copy(
        update={
            "us_processing_only": requires_us_processing(endpoint),
            "anthropic_sign_in": federation.sign_in() if federation is not None else None,
        }
    )


def keyless_sign_in(publication: Publication) -> AnthropicSignIn | None:
    """How the gateway signs in to Anthropic for this publication without a key, or None.

    Raises ``ValidationError`` for a record that couldn't be served safely, however it came about.
    """

    sign_in = publication.anthropic_sign_in
    if sign_in is None or not serves_from_anthropic(publication):
        return None
    if publication.backend_key_name is not None:
        raise ValidationError(
            "This publication has both an Anthropic API key and a sign-in without one. Remove the "
            "publication and publish the model again."
        )
    if publication.is_self_hosted():
        raise ValidationError(
            "A self-hosted gateway can't sign in to Anthropic without a key. Publish this model on "
            "the gateway Azure runs."
        )
    return sign_in


def append_model_guard(fragment: ET.Element, publication: Publication) -> None:
    """Refuse a request that doesn't name the published model.

    One key reaches every model its Anthropic workspace allows, so without this a caller of one
    published model could call any other. Governed access already checks it. A body MOSAIC can't
    read is refused too, because it couldn't be held to US processing.
    """

    if not serves_from_anthropic(publication):
        return
    refused = ET.SubElement(
        ET.SubElement(fragment, "choose"),
        "when",
        {
            "condition": (
                "@{ try { var body = context.Request.Body.As<JObject>(preserveContent: true); "
                f'return (string)body["model"] != {_literal(publication.deployment_name)}; }} '
                "catch { return true; } }"
            )
        },
    )
    response = ET.SubElement(refused, "return-response")
    ET.SubElement(response, "set-status", {"code": "400", "reason": "Bad Request"})
    header = ET.SubElement(
        response, "set-header", {"name": "Content-Type", "exists-action": "override"}
    )
    ET.SubElement(header, "value").text = "application/json"
    ET.SubElement(response, "set-body").text = INVALID_REQUEST_BODY


def append_publication_route(fragment: ET.Element, publication: Publication) -> None:
    """What a publication from the Anthropic API adds before its backend. Others add nothing."""

    if not serves_from_anthropic(publication):
        return
    append_prefix_rewrites(fragment)
    _remove_workspace_choice(fragment)
    if publication.us_processing_only:
        _append_us_processing(fragment)


def us_processing_facet(section: PolicySection) -> PolicyFacet:
    return PolicyFacet(
        kind=PolicyFacetKind.TRANSFORMATION,
        element="set-body",
        section=section,
        summary=(
            "Asks Anthropic to process every message in the United States, whatever the caller "
            "asked for."
        ),
        details=[
            "Sets inference_geo to us in the request body. Anthropic charges 10% more for it, and "
            "models before Claude 4.6 refuse it.",
            *BODY_DETAILS,
        ],
        attributes={"inference_geo": "us"},
        managed_by_mosaic=True,
    )


def publication_facets(
    facets: Iterable[PolicyFacet], publication: Publication
) -> list[PolicyFacet]:
    """A publication's facets, with the one body change it makes said in plain words."""

    if not (serves_from_anthropic(publication) and publication.us_processing_only):
        return list(facets)
    return [
        *(facet for facet in facets if facet.element != "set-body"),
        us_processing_facet(PolicySection.INBOUND),
    ]


# -- pools ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class AnthropicTarget:
    """Marks a pool member that is on the Anthropic API rather than on Foundry or AWS Bedrock."""

    us_processing: bool = False


# A pool target's mark, or None for a member anywhere else.
Mark = AnthropicTarget | None


def requires_us(marks: Iterable[Mark]) -> bool:
    return any(mark is not None and mark.us_processing for mark in marks)


def append_pool_route(fragment: ET.Element, marks: Sequence[Mark]) -> None:
    """What a pool with a member on the Anthropic API adds before forwarding.

    API Management rewrites a path only before a member is chosen, so every member's backend URL
    carries its own prefix instead. A pool with no such member adds nothing, and keeps the policy
    it has always had.
    """

    if not any(marks):
        return
    append_prefix_rewrites(fragment)
    _remove_workspace_choice(fragment)


def pool_response_headers(marks: Iterable[Mark]) -> tuple[str, ...]:
    return ANTHROPIC_RESPONSE_HEADERS if any(marks) else ()


def pool_facets(marks: Iterable[Mark]) -> list[PolicyFacet]:
    return [us_processing_facet(PolicySection.BACKEND)] if requires_us(marks) else []
