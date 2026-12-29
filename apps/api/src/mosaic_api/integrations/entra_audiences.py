"""Entra's own token-exchange audiences, which no other service may be sent a token for.

``api://AzureADTokenExchange`` looks like any application's ID URI, but it's the audience Entra
accepts when an identity signs in to Entra itself through a federated credential. Whoever holds such
a token could offer it to Entra. A provider outside Azure, or an MCP server, has an application
registration of its own.
"""

import re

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
