"""Read a keyed provider's model list for model discovery (#188).

Two things must hold for every request, and both are checked again immediately before it: the
endpoint's own switch is on, and a person asked for this read. MOSAIC's background workers are
refused here, whatever paths :data:`mosaic_api.model_onboarding.WATCHED_PATHS` names.
"""

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from mosaic_api.domain import ModelEndpoint, ModelProvider, utc_now
from mosaic_api.errors import ConflictError, ValidationError
from mosaic_api.integrations.anthropic_key_check import ANTHROPIC_MODEL_LIST
from mosaic_api.integrations.openai_key_check import OPENAI_MODEL_LIST
from mosaic_api.integrations.provider_model_list import (
    IncompleteModelList,
    ListedModel,
    ModelList,
    ProviderModelList,
)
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

MODEL_LISTS: Mapping[ModelProvider, ProviderModelList] = {
    listing.provider: listing for listing in (ANTHROPIC_MODEL_LIST, OPENAI_MODEL_LIST)
}

GOVERNMENT_KEY_MESSAGE = (
    "Reading a provider's model list takes the endpoint's API key, and MOSAIC never reads a key "
    "kept in Azure Government. Declare the model IDs to serve instead."
)

ReadModelList = Callable[
    [ProviderModelList, str, str, Callable[[], Awaitable[None]]], Awaitable[ModelList]
]


@dataclass(frozen=True)
class ProviderKey:
    """An endpoint's key and the secret it came from. Printing it doesn't show the key."""

    secret_uri: str
    value: str = field(repr=False)


def _reference(listing: ProviderModelList, model_id: str) -> DeploymentModelRef:
    """These providers' model ID is the whole identity, so it's the version too."""

    return DeploymentModelRef(
        model_format=listing.model_format, model_name=model_id, model_version=model_id
    )


def _catalog_listing(listing: ProviderModelList, model: ListedModel) -> CatalogListing:
    return CatalogListing(
        model=_reference(listing, model.id),
        lifecycle_status=model.status,
        facts_digest=model.digest,
        display_name=model.name,
        released_on=model.released_on,
        deprecated_on=model.deprecated_on,
        retires_on=model.retires_on,
    )


class ProviderListSource:
    """Anthropic API and OpenAI API endpoints, read with their own key when a person asks."""

    kind = "providerModelList"

    def __init__(
        self,
        read_list: ReadModelList,
        read_key: Callable[[ModelEndpoint], Awaitable[ProviderKey]],
        find_secret: Callable[[ModelEndpoint], Awaitable[str | None]],
        current: Callable[[str, str], Awaitable[ModelEndpoint | None]],
    ) -> None:
        self._read_list = read_list
        self._read_key = read_key
        self._find_secret = find_secret
        self._current = current

    def supports(self, endpoint: ModelEndpoint) -> bool:
        return (
            endpoint.provider in MODEL_LISTS
            and endpoint.uses_backend_key()
            and endpoint.azure_cloud != "government"
        )

    def describe(self, endpoint: ModelEndpoint) -> DiscoverySource:
        return DiscoverySource(
            registration_at=endpoint.created_at,
            account_scope=(endpoint.endpoint.host or "").casefold(),
            provider=endpoint.provider,
            api_version=MODEL_LISTS[endpoint.provider].api_version,
        )

    def admit(self, actor: "Actor", endpoint: ModelEndpoint) -> None:
        check = MODEL_LISTS[endpoint.provider].check
        if actor.is_system:
            raise ValidationError(
                f"MOSAIC reads {check.provider}'s model list only when an administrator asks."
            )
        if not endpoint.reads_model_list():
            raise ConflictError(
                f"Reading {check.provider}'s model list is turned off for this endpoint. Turn it "
                "on first.",
                details={"reason": "modelListReadingOff"},
            )
        if check.url(str(endpoint.endpoint)) is None:
            raise ValidationError(
                f"This endpoint's address isn't one MOSAIC sends a key for {check.provider} to, "
                "so nothing was sent."
            )

    async def read(self, actor: "Actor", endpoint: ModelEndpoint) -> SourceReading:
        listing = MODEL_LISTS[endpoint.provider]
        self.admit(actor, endpoint)
        key = await self._read_key(endpoint)

        async def allow() -> None:
            """Refuse unless the endpoint is as it was. Its key is read again, because pointing the
            endpoint at another secret, or replacing the key, leaves no other mark on it."""

            changed = ConflictError(
                "The endpoint changed during the read, so MOSAIC didn't use what it read."
            )

            async def unchanged() -> ModelEndpoint:
                current = await self._current(endpoint.tenant_id, endpoint.id)
                if (
                    current is None
                    or current.created_at != endpoint.created_at
                    or current.endpoint != endpoint.endpoint
                ):
                    raise changed
                self.admit(actor, current)
                return current

            now = await unchanged()
            if await self._read_key(now) != key:
                raise changed
            # Reading the key takes a moment, in which someone can choose another secret or turn
            # this off. So those are looked at last.
            if await self._find_secret(now) != key.secret_uri:
                raise changed
            await unchanged()

        catalog: list[CatalogListing] | None = None
        error: str | None = None
        notes: list[str] = []
        try:
            found = await self._read_list(listing, str(endpoint.endpoint), key.value, allow)
            # Once more after the last answer, so a list read with an old key isn't saved.
            await allow()
        except IncompleteModelList as incomplete:
            error = str(incomplete)
        else:
            catalog = [_catalog_listing(listing, model) for model in found.models]
            if found.unusable:
                one = found.unusable == 1
                notes.append(
                    f"{found.unusable} listed model{'' if one else 's'} "
                    f"{'has an ID' if one else 'have IDs'} MOSAIC can't use, so "
                    f"{'it isn' if one else 'they aren'}'t shown."
                )
        return SourceReading(
            source=self.describe(endpoint),
            observed_at=utc_now(),
            catalog=catalog,
            catalog_error=error,
            notes=notes,
            confirm=allow,
            # Nothing is deployed at these providers. What an administrator declared stands beside
            # the list, matched by its exact ID.
            deployments=[
                ObservedDeployment(
                    name=item.deployment_name, model=_reference(listing, item.deployment_name)
                )
                for item in endpoint.declared_deployments
            ],
        )
