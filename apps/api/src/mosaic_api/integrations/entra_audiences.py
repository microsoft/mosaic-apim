"""What a Microsoft Entra token has to be for before MOSAIC gives it to another provider.

``api://AzureADTokenExchange`` looks like any application's ID URI, but it's the audience Entra
accepts when an identity signs in to Entra itself through a federated credential. Whoever holds such
a token could offer it to Entra. A provider outside Azure, or an MCP server, has an application
registration of its own.

AWS needs one thing more: a version 1 token. See :func:`aws_token_claims`.
"""

import base64
import json
import re
from typing import Any

from mosaic_api.errors import ValidationError

# What an endpoint's ``entra_audience`` accepts too. Azure's own services have other addresses, so
# a token for one of them can't be asked for this way.
APPLICATION_ID_URI = re.compile(r"api://[A-Za-z0-9][A-Za-z0-9._/-]{0,199}")

# Some Azure clouds add a suffix, such as ``api://AzureADTokenExchangeUSGov``.
_TOKEN_EXCHANGE = "api://azureadtokenexchange"

FEDERATION_AUDIENCE_REFUSED = (
    "This is Microsoft Entra's own token-exchange audience. A token for it could be used to sign "
    "in to Entra, so MOSAIC never sends one to another provider. Use the application ID URI of the "
    "app registration you made for this provider, such as api://<application ID>."
)


def is_entra_token_exchange(audience: str) -> bool:
    return audience.strip().casefold().startswith(_TOKEN_EXCHANGE)


def require_federation_audience(audience: str) -> None:
    """Refuse to sign in to another cloud with a token meant for Entra."""

    if is_entra_token_exchange(audience):
        raise ValidationError(
            FEDERATION_AUDIENCE_REFUSED, details={"reason": "audienceIsEntraTokenExchange"}
        )


def application_audience(
    audience: str, *, named: str, reason: str, remedy: str = "", **details: str
) -> str:
    """An audience someone configured, once a token for it is safe to give another provider.

    ``named`` says in an error which value it is, and ``reason`` is the error's code when it isn't
    an application ID URI at all.
    """

    if not APPLICATION_ID_URI.fullmatch(audience):
        raise ValidationError(
            f"{named} has to be the application ID URI of an app registration, such as "
            f"api://<application ID>.{remedy}",
            details={**details, "reason": reason},
        )
    try:
        require_federation_audience(audience)
    except ValidationError as error:
        raise ValidationError(
            f"{named} can't be used. {error.message}{remedy}", details={**error.details, **details}
        ) from None
    return audience


# Changing a registration changes its tokens for every provider that trusts them, so this says to
# keep one that another provider uses.
AWS_TOKEN_VERSION_REMEDY = (
    "Use an app registration for AWS whose manifest has requestedAccessTokenVersion set to null or "
    "1. If Google or another provider uses this one, don't change it: make a separate one for AWS."
)


def aws_token_claims(token: str) -> dict[str, Any]:
    """What a token of MOSAIC's own says, once AWS would compare who it's for.

    A version 2 token has ``azp``, the identity that asked for it. AWS then takes that for the
    ``aud`` condition of a trust policy and for the audiences of its identity provider, and leaves
    the token's real audience unchecked. So MOSAIC signs in to AWS only with version 1 tokens.
    https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_policies_iam-condition-keys.html
    """

    try:
        body = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        version = str(claims.get("ver", "1.0"))
    except (AttributeError, IndexError, ValueError):
        raise ValidationError(
            "MOSAIC couldn't read its own Microsoft Entra token.",
            details={"reason": "entraTokenUnreadable"},
        ) from None
    if "azp" in claims or version != "1.0":
        raise ValidationError(
            "Microsoft Entra gave MOSAIC a version 2 token. AWS doesn't check who one is for, so "
            "MOSAIC doesn't sign in to AWS with it.",
            details={"reason": "entraTokenVersion"},
        )
    return dict(claims)
