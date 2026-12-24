"""One AWS role for one endpoint (ADR 0050, amended by ADR 0052).

AWS sees the same MOSAIC identity whatever MOSAIC signs in for, so it can't keep two endpoints that
share a role apart. A role that makes one endpoint's keys is therefore never used for another
endpoint, or to read billing data. The same endpoint may also have AWS's model list read with it,
once an administrator turns that on. Whoever takes a role asks here first, and holds ``ROLE_SCOPE``
until it's saved.
"""

from mosaic_api.repositories.base import ModelEndpointRepository

ROLE_SCOPE = "bedrock-key-roles"


def same_role(one: str | None, other: str | None) -> bool:
    """AWS doesn't allow two roles in an account whose names differ only in upper and lower case."""

    return bool(one and other) and str(one).strip().casefold() == str(other).strip().casefold()


async def makes_bedrock_keys(
    endpoints: ModelEndpointRepository, tenant_id: str, arn: str, *, other_than: str | None = None
) -> bool:
    """Whether an endpoint's keys are made with this role, or are about to be."""

    return any(
        same_role(arn, record.role_arn)
        or (record.turning_on is not None and same_role(arn, record.turning_on.role_arn))
        for record in await endpoints.list_bedrock_keys(tenant_id)
        if record.endpoint_id != other_than
    )
