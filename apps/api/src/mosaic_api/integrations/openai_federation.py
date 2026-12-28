"""Sign the gateway in to the OpenAI API without a key (ADR 0056).

OpenAI calls this workload identity federation. The gateway sends it a Microsoft Entra token for its
own Azure identity. OpenAI checks that against a mapping the customer made, which names one of their
service accounts, and answers with a token of its own that lasts at most an hour.

Read from https://developers.openai.com/api/reference/workload-identity-federation on 28 December
2026. Nothing here has been run against OpenAI, so Apply waits for the ``tokenExchange`` proof.
"""

import json
import xml.etree.ElementTree as ET

from mosaic_api.domain import (
    Gateway,
    ModelEndpoint,
    ModelProvider,
    OpenAiSettings,
    OpenAiSettingsUpdate,
    OpenAiSignIn,
    PolicyFacet,
    PolicyFacetKind,
    PolicySection,
    Publication,
)
from mosaic_api.errors import ConflictError, ValidationError
from mosaic_api.integrations.covered_gateways import SignInWords, require_ticked_gateway
from mosaic_api.integrations.openai_api import OPENAI_HOSTS, region_notice
from mosaic_api.integrations.token_exchange import (
    ExchangeStep,
    TokenExchange,
    append_token_exchange,
    json_body,
)

# One address for every region. It's sent the gateway's identity token, and never a prompt.
TOKEN_URL = "https://auth.openai.com/oauth/token"
# The most OpenAI gives. The reply says how long each token really lasts, which is less when the
# Entra token it was traded for ends sooner.
LONGEST_TOKEN_SECONDS = 3_600
SIGN_IN_REFUSED_BODY = json.dumps(
    {
        "error": {
            "message": "The gateway couldn't sign in to the model provider.",
            "type": "api_error",
        }
    },
    separators=(",", ":"),
)
SIGN_IN_WORDS = SignInWords(
    provider="OpenAI",
    record="a mapping at OpenAI",
    listed_as="a gateway that can sign in to OpenAI",
    use="Use {} in a mapping at OpenAI",
    tick="tick the gateway on the endpoint and give the mapping's service account ID",
)

KEYLESS_ENDPOINT_NOTES: tuple[str, ...] = (
    "The gateway signs in to OpenAI with its own Azure identity. No OpenAI key is stored, and "
    "MOSAIC never calls OpenAI.",
    "Models are declared by their OpenAI model ID.",
)
SETTINGS_COMPLETE_MESSAGE = (
    "The sign-in settings are complete. Only the gateway can sign in to OpenAI, so an authorized "
    "call is what tells whether OpenAI accepts it."
)
# Said in every review, because a tick on the endpoint isn't a check.
MAPPING_NOT_CHECKED_NOTICE = (
    "The gateway signs in to OpenAI with its own Azure identity, and no key is stored. MOSAIC "
    "can't read the mapping at OpenAI, so if the mapping itself is wrong, the first call fails "
    "with a 502 error."
)
TOKEN_BREADTH_NOTICE = (
    "The token OpenAI gives the gateway is as broad as its service account, unless the mapping's "
    "permissions narrow it."
)
REGIONAL_NOTICE = (
    "OpenAI's pages don't say whether keyless sign-in works with regional addresses. The sign-in "
    "itself goes to one worldwide address, auth.openai.com. It carries the gateway's identity "
    "token and no prompts."
)
SHARED_ACCOUNT_NOTICE = (
    "Another gateway ticked on this endpoint signs in as the same service account. OpenAI's guide "
    "suggests a service account can have only one mapping under a provider, so check that both "
    "gateways can sign in."
)
GOVERNMENT_NOTICE = (
    "This gateway is in Azure Government, and the OpenAI API isn't: requests leave Azure "
    "Government, prompts included, and so does the gateway's identity token. Check that OpenAI's "
    "own authorizations cover your data. OpenAI's pages don't say whether it accepts identity "
    "tokens from Azure Government. MOSAIC's keyless sign-in to OpenAI hasn't been tested from an "
    "Azure Government gateway."
)


# -- the settings ----------------------------------------------------------------------------


def updated_settings(
    saved: OpenAiSettings | None, update: OpenAiSettingsUpdate | None
) -> OpenAiSettings | None:
    """An endpoint's settings after an administrator's change, which only the gateways can be.

    Raises ``ValidationError`` when they tick gateways on an endpoint that signs in with a key.
    """

    if update is None or update.gateways is None:
        return saved
    if saved is None:
        raise ValidationError(
            "This endpoint signs in to OpenAI with a key, so there are no gateways to tick."
        )
    return OpenAiSettings(
        federation=saved.federation.model_copy(update={"gateways": update.gateways})
    )


def with_sign_in(publication: Publication, endpoint: ModelEndpoint) -> Publication:
    """The publication with what its own gateway signs in with, as its endpoint has it today.

    Read from the endpoint at every plan and apply, so changing it there needs a new review.
    """

    if publication.provider != ModelProvider.OPENAI:
        return publication
    sign_in = (
        endpoint.open_ai.federation.sign_in(publication.gateway_id)
        if endpoint.open_ai is not None
        else None
    )
    if publication.open_ai_sign_in == sign_in:
        return publication
    return publication.model_copy(update={"open_ai_sign_in": sign_in})


def require_covered_gateway(endpoint: ModelEndpoint, gateway: Gateway) -> None:
    """Refuse a gateway the administrator hasn't said a mapping at OpenAI matches."""

    if endpoint.open_ai is None:
        raise ValidationError(
            f"{endpoint.name} has neither an OpenAI project key nor the settings to sign in "
            "without one. Remove it and register it again.",
            details={"modelEndpointId": endpoint.id},
        )
    require_ticked_gateway(
        endpoint, gateway, endpoint.open_ai.federation.gateways, SIGN_IN_WORDS
    )


def require_reviewed_sign_in(publication: Publication, endpoint: ModelEndpoint) -> None:
    """Refuse to start an Apply whose service account was changed while its checks ran."""

    if with_sign_in(publication, endpoint).open_ai_sign_in != publication.open_ai_sign_in:
        raise ConflictError(
            "This gateway's OpenAI service account changed after the review. Plan again and "
            "review the new one before applying.",
            details={"publicationId": publication.id, "modelEndpointId": endpoint.id},
        )


# -- the policy ------------------------------------------------------------------------------


def keyless_sign_in(publication: Publication) -> OpenAiSignIn | None:
    """How the gateway signs in to OpenAI for this publication without a key, or None.

    Raises ``ValidationError`` for a record that couldn't be served safely, however it came about.
    """

    sign_in = publication.open_ai_sign_in
    if sign_in is None or publication.provider != ModelProvider.OPENAI:
        return None
    if publication.backend_key_name is not None:
        raise ValidationError(
            "This publication has both an OpenAI project key and a sign-in without one. Remove "
            "the publication and publish the model again."
        )
    if publication.is_self_hosted():
        raise ValidationError(
            "A self-hosted gateway can't sign in to OpenAI without a key. Publish this model on "
            "the gateway Azure runs."
        )
    return sign_in


def openai_token_exchange(sign_in: OpenAiSignIn) -> TokenExchange:
    """Entra token to a short-lived OpenAI token, in one call.

    No ``scope`` is sent: OpenAI's reference says one in the request grants nothing.
    """

    return TokenExchange(
        provider="openai",
        entra_audience=sign_in.entra_audience,
        steps=(
            ExchangeStep(
                url=TOKEN_URL,
                content_type="application/json",
                body=json_body(
                    {
                        "grant_type": "urn:ietf:params:oauth:grant-type:token-exchange",
                        "subject_token_type": "urn:ietf:params:oauth:token-type:jwt",
                        "identity_provider_id": sign_in.identity_provider_id,
                        "service_account_id": sign_in.service_account_id,
                    },
                    token_field="subject_token",
                ),
                token_field="access_token",
            ),
        ),
        lifetime_seconds=LONGEST_TOKEN_SECONDS,
        lifetime_field="expires_in",
        failure_body=SIGN_IN_REFUSED_BODY,
    )


def append_openai_sign_in(inbound: ET.Element, sign_in: OpenAiSignIn) -> None:
    """Sign in to OpenAI, in the API policy's inbound section, after the fragment."""

    append_token_exchange(inbound, openai_token_exchange(sign_in))


def sign_in_facet() -> PolicyFacet:
    return PolicyFacet(
        kind=PolicyFacetKind.AUTHENTICATION,
        element="send-request",
        section=PolicySection.INBOUND,
        summary="Signs in to OpenAI with the gateway's own identity. No OpenAI key is stored.",
        details=[
            "Asks Microsoft Entra for a token, then trades it at OpenAI for a short-lived one.",
            "Keeps that token in the gateway's own memory until shortly before it expires.",
            "If either step fails the call ends with a 502. There is no other way to sign in.",
        ],
        managed_by_mosaic=True,
    )


# -- what a review says ----------------------------------------------------------------------


def sign_in_notices(endpoint: ModelEndpoint, gateway: Gateway) -> list[str]:
    """What an administrator should know before a gateway signs in to OpenAI without a key."""

    host = endpoint.endpoint.host
    ticked = endpoint.open_ai.federation.gateways if endpoint.open_ai is not None else []
    accounts = {item.gateway_id: item.service_account_id for item in ticked}
    here = accounts.pop(gateway.id, None)
    return [
        region_notice(host, project_of="The service account's"),
        MAPPING_NOT_CHECKED_NOTICE,
        TOKEN_BREADTH_NOTICE,
        *([REGIONAL_NOTICE] if OPENAI_HOSTS.get(host or "") is not None else []),
        *([SHARED_ACCOUNT_NOTICE] if here is not None and here in accounts.values() else []),
        *([GOVERNMENT_NOTICE] if gateway.azure_cloud == "government" else []),
    ]
