"""The Microsoft Entra token MOSAIC signs in to AWS or Google with, to read billing data.

MOSAIC asks for a token of its own identity, for an application that exists only as a name both
sides agree on. AWS or Google checks that name and MOSAIC's object ID. See ADR 0031.
"""

import re

from azure.core.credentials_async import AsyncTokenCredential
from azure.core.exceptions import ClientAuthenticationError

from mosaic_api.errors import UpstreamAuthorizationError, UpstreamError, ValidationError
from mosaic_api.integrations.entra_audiences import require_federation_audience
from mosaic_api.integrations.mcp.credentials import scope_for_audience

BILLING_AUDIENCE_SETTING = "MOSAIC_BILLING_FEDERATION_AUDIENCE"

# What an endpoint's ``entra_audience`` accepts too. Azure's own services have other addresses, so
# a token for one of them can't be asked for here.
_APPLICATION_ID_URI = re.compile(r"api://[A-Za-z0-9][A-Za-z0-9._/-]{0,199}")


def refuse_entra_audience(audience: str, *, named: str) -> None:
    """Refuse Entra's own token-exchange audience, and say which value holds it."""

    try:
        require_federation_audience(audience)
    except ValidationError as error:
        raise ValidationError(
            f"{named} can't be used. {error.message}", details=error.details
        ) from None


def configured_billing_audience(value: str | None, *, provider: str) -> str:
    """The deployment's audience for billing sign-ins, once it's safe to use at ``provider``."""

    audience = (value or "").strip()
    if not audience:
        raise ValidationError(
            f"MOSAIC can't sign in to {provider} without a stored key until "
            f"{BILLING_AUDIENCE_SETTING} is set. Set it to the application ID URI of an app "
            f"registration, such as api://<application ID>, and have {provider} accept it.",
            details={"reason": "billingAudienceMissing", "setting": BILLING_AUDIENCE_SETTING},
        )
    if not _APPLICATION_ID_URI.fullmatch(audience):
        raise ValidationError(
            f"{BILLING_AUDIENCE_SETTING} has to be the application ID URI of an app registration, "
            "such as api://<application ID>.",
            details={"reason": "billingAudienceInvalid", "setting": BILLING_AUDIENCE_SETTING},
        )
    refuse_entra_audience(audience, named=BILLING_AUDIENCE_SETTING)
    return audience


async def billing_entra_token(
    credential: AsyncTokenCredential, audience: str, *, provider: str
) -> str:
    """A short-lived token of MOSAIC's own identity. A secret: never log, store or repeat it."""

    try:
        token = (await credential.get_token(scope_for_audience(audience))).token
    except ClientAuthenticationError:
        raise UpstreamAuthorizationError(
            f"Microsoft Entra gave MOSAIC no token for {audience}, so it couldn't sign in to "
            f"{provider}. Check that the app registration exists in MOSAIC's tenant and is listed "
            "under Enterprise applications.",
            details={"audience": audience, "stage": "entraToken"},
        ) from None
    except Exception as error:
        raise UpstreamError(
            f"MOSAIC couldn't ask Microsoft Entra for a token to sign in to {provider}.",
            details={
                "audience": audience, "stage": "entraToken", "errorType": type(error).__name__
            },
        ) from None
    if not token or not token.strip():
        raise UpstreamAuthorizationError(
            f"Microsoft Entra answered without a token, so MOSAIC couldn't sign in to {provider}.",
            details={"audience": audience, "stage": "entraToken"},
        )
    return token.strip()
