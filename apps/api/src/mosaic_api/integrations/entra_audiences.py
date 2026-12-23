"""Entra's own token-exchange audiences, which no other service may be sent a token for.

``api://AzureADTokenExchange`` looks like any application's ID URI, but it's the audience Entra
accepts when an identity signs in to Entra itself through a federated credential. Whoever holds such
a token could offer it to Entra. A provider outside Azure, or an MCP server, has an application
registration of its own.
"""

from mosaic_api.errors import ValidationError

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
