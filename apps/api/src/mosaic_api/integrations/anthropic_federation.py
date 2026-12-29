"""Sign the gateway in to the Anthropic API without a key (ADR 0043).

Anthropic calls this Workload Identity Federation. The gateway sends it a Microsoft Entra token for
its own Azure identity, Anthropic checks that against a rule the customer made in the Claude
Console, and answers with a token of its own that lasts between a minute and a day.

Read from https://platform.claude.com/docs/en/manage-claude/wif-reference on 23 December 2026.
Nothing here has been run against Anthropic, so Apply waits for the ``tokenExchange`` proof.
"""

import json
import xml.etree.ElementTree as ET
from collections.abc import Iterable

from mosaic_api.domain import (
    AnthropicSignIn,
    Gateway,
    ModelEndpoint,
    PolicyFacet,
    PolicyFacetKind,
    PolicySection,
)
from mosaic_api.errors import ValidationError
from mosaic_api.integrations.anthropic import ANTHROPIC_ORIGIN
from mosaic_api.integrations.covered_gateways import SignInWords, require_ticked_gateway
from mosaic_api.integrations.token_exchange import (
    ExchangeStep,
    TokenExchange,
    append_token_exchange,
    describe_exchange_trace,
    json_body,
)

TOKEN_URL = f"{ANTHROPIC_ORIGIN}/v1/oauth/token"
# The most Anthropic lets a rule give. The reply says how long each token really lasts.
LONGEST_TOKEN_SECONDS = 86_400
SIGN_IN_REFUSED_BODY = json.dumps(
    {
        "type": "error",
        "error": {
            "type": "api_error",
            "message": "The gateway couldn't sign in to the model provider.",
        },
    },
    separators=(",", ":"),
)
SIGN_IN_WORDS = SignInWords(
    provider="Anthropic",
    record="the sign-in rule at Anthropic",
    listed_as="a gateway its sign-in rule covers",
    use="Add {} to the rule in the Claude Console",
)

KEYLESS_ENDPOINT_NOTES: tuple[str, ...] = (
    "The gateway signs in to Anthropic with its own Azure identity. No Anthropic key is stored, "
    "and MOSAIC never calls Anthropic.",
    "Models are declared by their Anthropic model ID.",
)
SETTINGS_COMPLETE_MESSAGE = (
    "The sign-in settings are complete. Only the gateway can sign in to Anthropic, so an "
    "authorized call is what tells whether Anthropic accepts it."
)
# Said in the review and beside the form's list of gateways, because a tick there isn't a check.
RULE_NOT_CHECKED_NOTICE = (
    "The gateway signs in to Anthropic with its own Azure identity, and no key is stored. MOSAIC "
    "can't read the sign-in rule at Anthropic, so if the rule itself is wrong, the first call "
    "fails with a 502 error."
)
GOVERNMENT_NOTICE = (
    "This gateway is in Azure Government, and the Anthropic API isn't: requests leave Azure "
    "Government, prompts included. Check that Anthropic's own authorizations cover your data. "
    "MOSAIC's keyless sign-in to Anthropic hasn't been tested from an Azure Government gateway."
)


def exchange_fields(sign_in: AnthropicSignIn) -> dict[str, str]:
    """Everything Anthropic is sent to sign in, besides the Entra token itself."""

    fields = {
        "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
        "federation_rule_id": sign_in.rule_id,
        "organization_id": sign_in.organization_id,
    }
    if sign_in.workspace_id is not None:
        fields["workspace_id"] = sign_in.workspace_id
    return fields


def anthropic_token_exchange(sign_in: AnthropicSignIn) -> TokenExchange:
    """Entra token to a short-lived Anthropic token, in one call."""

    return TokenExchange(
        provider="anthropic",
        entra_audience=sign_in.entra_audience,
        steps=(
            ExchangeStep(
                url=TOKEN_URL,
                content_type="application/json",
                body=json_body(exchange_fields(sign_in), token_field="assertion"),
                token_field="access_token",
            ),
        ),
        lifetime_seconds=LONGEST_TOKEN_SECONDS,
        lifetime_field="expires_in",
        failure_body=SIGN_IN_REFUSED_BODY,
    )


def append_anthropic_sign_in(inbound: ET.Element, sign_in: AnthropicSignIn) -> None:
    """Sign in to Anthropic, in the API policy's inbound section, after the fragment."""

    append_token_exchange(inbound, anthropic_token_exchange(sign_in))


def sign_in_facet() -> PolicyFacet:
    return PolicyFacet(
        kind=PolicyFacetKind.AUTHENTICATION,
        element="send-request",
        section=PolicySection.INBOUND,
        summary="Signs in to Anthropic with the gateway's own identity. No Anthropic key is "
        "stored.",
        details=[
            "Asks Microsoft Entra for a token, then trades it at Anthropic for a short-lived one.",
            "Keeps that token in the gateway's own memory until shortly before it expires.",
            "If either step fails the call ends with a 502. There is no other way to sign in.",
        ],
        managed_by_mosaic=True,
    )


def describe_sign_in(facets: Iterable[PolicyFacet]) -> list[PolicyFacet]:
    """An API policy's facets with its sign-in said in plain words.

    Each step has its own trace, but one facet describes them all.
    """

    described: list[PolicyFacet] = []
    for facet in facets:
        if facet.element == "trace":
            if any(item.element == "trace" for item in described):
                continue
            describe_exchange_trace(facet)
        described.append(facet)
    return [*described, sign_in_facet()]


def sign_in_notices(gateway: Gateway) -> list[str]:
    """What an administrator should know before a gateway signs in to Anthropic without a key."""

    return [
        RULE_NOT_CHECKED_NOTICE,
        *([GOVERNMENT_NOTICE] if gateway.azure_cloud == "government" else []),
    ]


def require_covered_gateway(endpoint: ModelEndpoint, gateway: Gateway) -> None:
    """Refuse a gateway the administrator hasn't said the endpoint's sign-in rule covers.

    MOSAIC can't read the rule, so it holds the administrator to what they told it. The identity
    has to be the one they ticked: a gateway that got a new one no longer matches the rule.
    """

    federation = endpoint.anthropic.federation if endpoint.anthropic is not None else None
    if federation is None:
        raise ValidationError(
            f"{endpoint.name} has neither an Anthropic API key nor the settings to sign in without "
            "one. Remove it and register it again.",
            details={"modelEndpointId": endpoint.id},
        )
    require_ticked_gateway(endpoint, gateway, federation.gateways, SIGN_IN_WORDS)
