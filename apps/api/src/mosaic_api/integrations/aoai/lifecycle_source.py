"""Read one Azure OpenAI or Foundry account for model discovery.

This is the only part of discovery that knows Azure. It turns ARM responses into the
provider-neutral records in :mod:`mosaic_api.model_lifecycle`; comparing reads, proposals, and
drafts stay in the service. It never writes to Azure and never calls a model.
"""

import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable
from typing import Any

from pydantic import ValidationError as ModelValidationError

from mosaic_api.clouds import ConnectionValidator, validate_resource_connection
from mosaic_api.domain import (
    COGNITIVE_SERVICES_API_VERSION,
    CognitiveServicesResourceId,
    EndpointAuthMode,
    ModelEndpoint,
    ModelProvider,
    utc_now,
)
from mosaic_api.errors import DomainError, UpstreamError, ValidationError
from mosaic_api.integrations.aoai.client import CognitiveServicesClient
from mosaic_api.integrations.aoai.inventory import _capability_map, _properties, _text
from mosaic_api.model_deployments import DeploymentModelRef
from mosaic_api.model_lifecycle import (
    CatalogListing,
    DiscoverySource,
    ObservedDeployment,
    SourceReading,
)
from mosaic_api.services.directory import Actor

_ACCOUNT_KINDS = {
    "openai": ModelProvider.AZURE_OPENAI,
    "aiservices": ModelProvider.AZURE_AI_FOUNDRY,
}


def _model(raw: object) -> DeploymentModelRef | None:
    if not isinstance(raw, dict):
        return None
    try:
        return DeploymentModelRef(
            model_format=_text(raw.get("format")) or "",
            model_name=_text(raw.get("name")) or "",
            model_version=_text(raw.get("version")) or "",
            model_publisher=_text(raw.get("publisher")),
            source=_text(raw.get("source")),
            source_account=_text(raw.get("sourceAccount")),
        )
    except ModelValidationError:
        return None


def _facts_digest(raw: dict[str, Any], skus: object) -> str:
    """Hash what Azure says about a version, ignoring SKU order and exact repeats (#230)."""
    facts = {
        "lifecycle": _text(raw.get("lifecycleStatus")),
        "capabilities": raw.get("capabilities"),
        "deprecation": raw.get("deprecation"),
        "default": raw.get("isDefaultVersion"),
        "skus": (
            sorted({json.dumps(sku, sort_keys=True) for sku in skus})
            if isinstance(skus, list)
            else skus
        ),
    }
    return hashlib.sha256(json.dumps(facts, sort_keys=True).encode()).hexdigest()


def _sku_names(skus: object) -> list[str] | None:
    if not isinstance(skus, list):
        return None
    names = {
        name.casefold(): name
        for sku in skus
        if isinstance(sku, dict) and (name := _text(sku.get("name"))) is not None
    }
    return sorted(names.values(), key=str.casefold)


def catalog_listings(items: list[dict[str, Any]]) -> list[CatalogListing]:
    listings: list[CatalogListing] = []
    for item in items:
        envelope = item.get("model")
        raw = envelope if isinstance(envelope, dict) else item
        model = _model(raw)
        if model is None:
            raise UpstreamError("Azure returned a catalog entry without an exact model identity.")
        skus = raw.get("skus", item.get("skus"))
        listings.append(
            CatalogListing(
                model=model,
                lifecycle_status=_text(raw.get("lifecycleStatus")),
                facts_digest=_facts_digest(raw, skus),
                capabilities=sorted(
                    name
                    for name, value in _capability_map(raw.get("capabilities")).items()
                    if value.casefold() == "true"
                ),
                sku_names=_sku_names(skus),
                is_default_version=raw.get("isDefaultVersion") is True,
            )
        )
    return listings


def observed_deployments(items: list[dict[str, Any]]) -> list[ObservedDeployment]:
    deployments: list[ObservedDeployment] = []
    for item in items:
        name = _text(item.get("name"))
        if name is None:
            raise UpstreamError("Azure returned a deployment without a name.")
        properties = _properties(item)
        deployments.append(
            ObservedDeployment(
                name=name,
                model=_model(properties.get("model")),
                provisioning_state=_text(properties.get("provisioningState")),
            )
        )
    return deployments


class AzureAccountLifecycleSource:
    """Azure OpenAI and Foundry accounts registered by ARM resource ID, in either Azure cloud.

    A Government account is read through its own management connection. The client factory picks
    the connection's identity and that cloud's ARM host from the resource, and refuses a
    Government resource without a connection, so MOSAIC's host identity never reads one.
    """

    kind = "azureAccount"

    def __init__(
        self,
        client_factory: Callable[[CognitiveServicesResourceId], CognitiveServicesClient],
        connection_validator: ConnectionValidator | None = None,
    ) -> None:
        self._client_factory = client_factory
        self._connection_validator = connection_validator

    def supports(self, endpoint: ModelEndpoint) -> bool:
        return (
            endpoint.azure_resource_id is not None
            and endpoint.auth_mode == EndpointAuthMode.MANAGED_IDENTITY
            and endpoint.provider in _ACCOUNT_KINDS.values()
        )

    def describe(self, endpoint: ModelEndpoint) -> DiscoverySource:
        return DiscoverySource(
            registration_at=endpoint.created_at,
            account_scope=endpoint.arm_resource().account_scope.casefold(),
            provider=endpoint.provider,
            cloud=endpoint.azure_cloud,
            connection_id=endpoint.azure_connection_id,
            api_version=COGNITIVE_SERVICES_API_VERSION,
        )

    def admit(self, actor: Actor, endpoint: ModelEndpoint) -> None:
        """Azure's own roles decide what a read may see, for a person and a schedule alike."""

    async def read(self, actor: Actor, endpoint: ModelEndpoint) -> SourceReading:
        await validate_resource_connection(
            self._connection_validator,
            endpoint.tenant_id,
            endpoint.azure_connection_id,
            endpoint.azure_cloud,
        )
        client = self._client_factory(endpoint.arm_resource())
        account = await client.get_account() or {}
        provider = _ACCOUNT_KINDS.get((_text(account.get("kind")) or "").casefold())
        location = _text(account.get("location"))
        if provider is None or not location:
            raise ValidationError("Azure did not confirm a supported account kind and region")

        async def section[T](
            fetch: Callable[[], Awaitable[list[dict[str, Any]]]],
            parse: Callable[[list[dict[str, Any]]], T],
        ) -> tuple[T | None, str | None]:
            try:
                return parse(await fetch()), None
            except DomainError as exc:
                return None, exc.message

        (catalog, catalog_error), (deployments, deployment_error) = await asyncio.gather(
            section(lambda: client.list_models(strict=True), catalog_listings),
            section(lambda: client.list_deployments(strict=True), observed_deployments),
        )
        return SourceReading(
            source=self.describe(endpoint).model_copy(
                update={"provider": provider, "location": location}
            ),
            observed_at=utc_now(),
            catalog=catalog,
            catalog_error=catalog_error,
            deployments=deployments,
            deployment_error=deployment_error,
        )
