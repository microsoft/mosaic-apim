"""Read AWS's model list for a Bedrock endpoint, with the AWS role that renews its key (#188).

Three things must hold for the sign-in and for every request, and all are checked again immediately
before each: the endpoint's own switch is on and hasn't been touched since the read began, it was
turned on for the role that renews the key now, and an administrator asked for this read. MOSAIC's
background workers are refused here, whatever paths
:data:`mosaic_api.model_onboarding.WATCHED_PATHS` names. An application with the Admin role counts
as an administrator.
"""

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from mosaic_api.bedrock_key_lifecycle import RenewalInUse
from mosaic_api.domain import ModelEndpoint, bedrock_region, utc_now
from mosaic_api.errors import ConflictError, UpstreamError, ValidationError
from mosaic_api.integrations.aws_federation import AwsRole, AwsRoleSession, KeyStepError
from mosaic_api.integrations.bedrock_model_list import (
    AwsModel,
    AwsModelList,
    catalog_host,
)
from mosaic_api.integrations.billing_aws import AwsSessionCredentials
from mosaic_api.integrations.provider_model_list import IncompleteModelList, left_out_note
from mosaic_api.model_deployments import DeploymentModelRef
from mosaic_api.model_lifecycle import (
    CatalogListing,
    DiscoverySource,
    ObservedDeployment,
    SourceReading,
)

if TYPE_CHECKING:
    # The services load this module, so loading one of them here would go round in a circle.
    from mosaic_api.services.directory import Actor

BEDROCK_API_VERSION = "2023-04-20"

SignIn = Callable[..., Awaitable[AwsRoleSession]]
ReadCatalog = Callable[
    [str, AwsSessionCredentials, Callable[[], Awaitable[None]]], Awaitable[AwsModelList]
]


def _reference(model_id: str) -> DeploymentModelRef:
    """A Bedrock model ID is the whole identity, so it's the version too."""

    return DeploymentModelRef(model_format="Anthropic", model_name=model_id, model_version=model_id)


def _catalog_listing(model: AwsModel) -> CatalogListing:
    return CatalogListing(
        model=_reference(model.id),
        lifecycle_status=model.status,
        facts_digest=model.digest,
        display_name=model.name,
        retires_on=model.ends_on,
        profiles=list(model.profiles),
    )


def _region(endpoint: ModelEndpoint) -> str | None:
    return bedrock_region(endpoint.endpoint.host)


class BedrockListSource:
    """Bedrock endpoints whose key MOSAIC can renew, read with that role when a person asks."""

    kind = "bedrockCatalog"

    def __init__(
        self,
        sign_in: SignIn,
        read_catalog: ReadCatalog,
        renewal_in_use: Callable[[ModelEndpoint], Awaitable[RenewalInUse | None]],
        current: Callable[[str, str], Awaitable[ModelEndpoint | None]],
    ) -> None:
        self._sign_in = sign_in
        self._read_catalog = read_catalog
        self._renewal_in_use = renewal_in_use
        self._current = current

    def supports(self, endpoint: ModelEndpoint) -> bool:
        return endpoint.is_bedrock() and endpoint.can_have_aws_role()

    def describe(self, endpoint: ModelEndpoint) -> DiscoverySource:
        region = _region(endpoint)
        return DiscoverySource(
            registration_at=endpoint.created_at,
            account_scope=catalog_host(region) if region else "",
            provider=endpoint.provider,
            location=region,
            api_version=BEDROCK_API_VERSION,
            read_as=endpoint.model_list.role_arn if endpoint.model_list else None,
        )

    def admit(self, actor: "Actor", endpoint: ModelEndpoint) -> None:
        if actor.is_system:
            raise ValidationError("MOSAIC reads AWS's model list only when an administrator asks.")
        if not endpoint.reads_model_list():
            raise ConflictError(
                "Reading AWS's model list is turned off for this endpoint. Turn it on first.",
                details={"reason": "modelListReadingOff"},
            )
        if _region(endpoint) is None:
            raise ValidationError(
                "This endpoint's address isn't one of Amazon Bedrock's, so MOSAIC didn't sign in "
                "to AWS."
            )

    async def read(self, actor: "Actor", endpoint: ModelEndpoint) -> SourceReading:
        self.admit(actor, endpoint)
        region = _region(endpoint)
        agreed = endpoint.model_list
        assert region is not None and agreed is not None

        async def allow() -> None:
            """Refuse unless the endpoint is as it was. Its switch is the last thing looked at."""

            if await self._renewal_in_use(endpoint) != (agreed.role_arn, agreed.renewal_id):
                raise ConflictError(
                    "Key renewal was changed since reading was turned on for its AWS role. Turn on "
                    "reading AWS's model list again.",
                    details={"reason": "awsRoleChanged"},
                )
            current = await self._current(endpoint.tenant_id, endpoint.id)
            if (
                current is None
                or current.created_at != endpoint.created_at
                or current.endpoint != endpoint.endpoint
                # Turned off and on again is another decision, even for the same role.
                or current.model_list != agreed
            ):
                raise ConflictError(
                    "The endpoint changed during the read, so MOSAIC didn't use what it read."
                )
            self.admit(actor, current)

        await allow()
        assert agreed.role_arn is not None
        try:
            role = AwsRole.parse(agreed.role_arn, region=region)
            session = await self._sign_in(
                role, region=region, name=f"mosaic-models-{endpoint.id[-12:]}", allow=allow
            )
        except ValueError as error:
            raise ValidationError(f"{error}.") from None
        except KeyStepError as error:
            # Its message and remedy are MOSAIC's own words. Neither repeats what AWS answered.
            raise UpstreamError(
                " ".join(part for part in (error.message, error.remedy) if part),
                details={"code": error.code},
            ) from None

        catalog: list[CatalogListing] | None = None
        problem: str | None = None
        notes: list[str] = []
        try:
            found = await self._read_catalog(region, session.credentials, allow)
        except IncompleteModelList as incomplete:
            problem = str(incomplete)
        else:
            catalog = [_catalog_listing(model) for model in found.models]
            notes = left_out_note(found.unusable)
        finally:
            del session
        return SourceReading(
            source=self.describe(endpoint),
            observed_at=utc_now(),
            catalog=catalog,
            catalog_error=problem,
            notes=notes,
            # Awaited again while this is saved, so a list read before a change isn't.
            confirm=allow,
            # What an administrator declared, which can be a model's ID or an inference profile's.
            deployments=[
                ObservedDeployment(
                    name=item.deployment_name, model=_reference(item.deployment_name)
                )
                for item in endpoint.declared_deployments
            ],
        )
