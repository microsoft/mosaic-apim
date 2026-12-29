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


def _checked(audience: str, *, named: str, remedy: str = "", **details: str) -> str:
    """The audience, once a token for it is safe to give another provider."""

    if not _APPLICATION_ID_URI.fullmatch(audience):
        raise ValidationError(
            f"{named} has to be the application ID URI of an app registration, such as "
            f"api://<application ID>.{remedy}",
            details={**details, "reason": "billingAudienceInvalid"},
        )
    try:
        require_federation_audience(audience)
    except ValidationError as error:
        raise ValidationError(
            f"{named} can't be used. {error.message}{remedy}", details={**error.details, **details}
        ) from None
    return audience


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
    return _checked(audience, named=BILLING_AUDIENCE_SETTING, setting=BILLING_AUDIENCE_SETTING)


def connection_billing_audience(value: str) -> str:
    """An AWS connection's own audience, held to the same rule as the setting.

    Checked when it's used and when it's saved, and never when a stored connection is read: one
    saved before this rule still has to load, or no connection could be listed.
    """

    return _checked(
        value.strip(),
        named="The connection's OIDC audience",
        remedy=f" Or clear it on the connection to use {BILLING_AUDIENCE_SETTING}.",
        field="awsAudience",
    )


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
