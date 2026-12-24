"""Adopting ordinary APIs, and what administrators record about them. See ADR 0054.

This service reads and writes MOSAIC's records only. It holds no Azure client, so nothing it does
can reach a gateway, whatever that gateway's management mode.
"""

from datetime import datetime

import structlog

from mosaic_api.domain import (
    AuditEvent,
    Gateway,
    GatewaySyncStatus,
    ImportRequest,
    new_id,
    utc_now,
)
from mosaic_api.errors import ConflictError, NotFoundError, ValidationError
from mosaic_api.governed_apis import (
    GovernedApi,
    GovernedApiCandidate,
    GovernedApiCandidateList,
    GovernedApiDetail,
    GovernedApiUpdate,
    governed_api_id,
)
from mosaic_api.observed import ObservedApi, ObservedOperation
from mosaic_api.repositories import GatewayRepository
from mosaic_api.services.api_kinds import (
    ApiKindsLease,
    api_kinds_lease,
    governed_kinds,
    mosaic_api_names,
    refuse_other_kinds,
)
from mosaic_api.services.directory import Actor

logger = structlog.get_logger()


def _seen_since(api: ObservedApi, sync_started: datetime | None) -> bool | None:
    """True when that sync saw the API, None when all MOSAIC has is an earlier sighting.

    A sync that can't read something keeps what was there, so an old sighting doesn't say whether
    the API still exists. ADR 0004 has the rule.
    """

    return True if sync_started is not None and api.observed_at >= sync_started else None


class GovernedApiService:
    def __init__(self, repository: GatewayRepository) -> None:
        self._repository = repository

    async def list_apis(self, actor: Actor, gateway_id: str | None = None) -> list[GovernedApi]:
        if gateway_id is not None:
            await self._gateway(actor, gateway_id)
        return await self._repository.list_governed_apis(actor.tenant_id, gateway_id=gateway_id)

    async def list_candidates(self, actor: Actor, gateway_id: str) -> GovernedApiCandidateList:
        """Every API on the gateway that MOSAIC didn't create, with what it's governed as."""

        gateway = await self._gateway(actor, gateway_id)
        observed = await self._observed(actor, gateway_id)
        kinds = await governed_kinds(self._repository, actor.tenant_id, gateway_id)
        own = await mosaic_api_names(self._repository, actor.tenant_id, gateway_id)
        sync_started = await self._latest_sync_start(actor, gateway_id)
        candidates = [
            GovernedApiCandidate(
                api_name=api.name,
                display_name=api.display_name,
                path=api.path,
                service_url=api.service_url,
                api_type=api.api_type,
                subscription_required=api.subscription_required,
                operation_count=api.operation_count,
                product_names=api.product_names,
                ai_kind=api.ai_kind,
                governed_as=next(iter(kinds.get(api.name.casefold(), [])), None),
                in_latest_sync=_seen_since(api, sync_started),
            )
            for api in observed
            if api.name.casefold() not in own
        ]
        candidates.sort(key=lambda item: item.display_name.casefold())
        return GovernedApiCandidateList(
            gateway_id=gateway_id,
            snapshot_id=observed[0].snapshot_id if observed else None,
            last_synced_at=gateway.last_synced_at,
            candidates=candidates,
        )

    async def adopt(
        self, actor: Actor, gateway_id: str, request: ImportRequest
    ) -> list[GovernedApi]:
        """Govern the named APIs, or none of them when any can't be."""

        async with api_kinds_lease(self._repository, actor.tenant_id, gateway_id) as lease:
            gateway = await self._gateway(actor, gateway_id)
            if gateway.last_synced_at is None:
                raise ValidationError(
                    "Synchronise this gateway before adopting its APIs, so MOSAIC records what "
                    "the gateway actually contains.",
                    details={"gatewayId": gateway_id},
                )
            selected = await self._select(actor, gateway_id, request.api_names)
            adopted = [await self._record(actor, api, lease) for api in selected]
        logger.info(
            "apis_adopted", gateway_id=gateway_id, count=len(adopted), tenant_id=actor.tenant_id
        )
        return adopted

    async def get_api(self, actor: Actor, governed_api_record_id: str) -> GovernedApiDetail:
        record = await self._load(actor, governed_api_record_id)
        gateway = await self._gateway(actor, record.gateway_id)
        name = record.api_name.casefold()
        operations = await self._repository.list_observed(
            ObservedOperation, actor.tenant_id, record.gateway_id, "observedOperation"
        )
        seen = next(
            (
                api
                for api in await self._observed(actor, record.gateway_id)
                if api.name.casefold() == name
            ),
            None,
        )
        return GovernedApiDetail(
            api=record,
            # A sync removes what it's sure is gone, so an API with no record of it left is gone.
            in_latest_sync=(
                _seen_since(seen, await self._latest_sync_start(actor, record.gateway_id))
                if seen
                else False
            ),
            last_synced_at=gateway.last_synced_at,
            operations=sorted(
                (item for item in operations if item.api_name.casefold() == name),
                key=lambda item: (item.url_template, item.method),
            ),
        )

    async def update(
        self, actor: Actor, governed_api_record_id: str, request: GovernedApiUpdate
    ) -> GovernedApi:
        gateway_id = (await self._load(actor, governed_api_record_id)).gateway_id
        changes = request.model_dump(exclude_unset=True, by_alias=False)
        if changes.get("visibility") is None:
            changes.pop("visibility", None)
        # The lease keeps this edit and an adoption that refreshes the record from losing either.
        async with api_kinds_lease(self._repository, actor.tenant_id, gateway_id) as lease:
            record = await self._load(actor, governed_api_record_id)
            updated = GovernedApi.model_validate(
                {
                    **record.model_dump(by_alias=False),
                    **changes,
                    "etag": record.etag,
                    "updated_at": utc_now(),
                }
            )
            async with lease.write():
                return await self._repository.save_governed_api(
                    updated, self._audit(actor, "governedApi.updated", updated.id)
                )

    async def remove(self, actor: Actor, governed_api_record_id: str) -> None:
        """Forget the record. The API stays as it is in API Management."""

        gateway_id = (await self._load(actor, governed_api_record_id)).gateway_id
        async with api_kinds_lease(self._repository, actor.tenant_id, gateway_id) as lease:
            record = await self._load(actor, governed_api_record_id)
            async with lease.write():
                await self._repository.delete_governed_api(
                    record, self._audit(actor, "governedApi.removed", record.id)
                )

    async def _select(
        self, actor: Actor, gateway_id: str, names: list[str]
    ) -> list[ObservedApi]:
        observed = {api.name.casefold(): api for api in await self._observed(actor, gateway_id)}
        unknown = [name for name in names if name.casefold() not in observed]
        if unknown:
            raise ValidationError(
                f"MOSAIC did not observe {', '.join(unknown)} as an API in the gateway's most "
                "recent sync. Re-synchronise and try again.",
                details={"unknown": unknown},
            )
        own = await mosaic_api_names(self._repository, actor.tenant_id, gateway_id)
        created = [name for name in names if name.casefold() in own]
        if created:
            raise ConflictError(
                f"MOSAIC created {', '.join(created)} when it published a model or an MCP server, "
                "so it's governed already.",
                details={"reason": "createdByMosaic", "apiNames": created},
            )
        kinds = await governed_kinds(self._repository, actor.tenant_id, gateway_id)
        refuse_other_kinds(names, kinds, "api")
        return [observed[name.casefold()] for name in names]

    async def _record(
        self, actor: Actor, api: ObservedApi, lease: ApiKindsLease
    ) -> GovernedApi:
        record_id = governed_api_id(actor.tenant_id, api.gateway_id, api.name)
        existing = await self._repository.get_governed_api(actor.tenant_id, record_id)
        authored = (
            existing.model_dump(
                include={"created_at", "visibility", "summary", "owning_team", "contact_url"},
                by_alias=False,
            )
            if existing
            else {}
        )
        record = GovernedApi(
            id=record_id,
            tenant_id=actor.tenant_id,
            gateway_id=api.gateway_id,
            api_name=api.name,
            display_name=api.display_name,
            path=api.path,
            service_url=api.service_url,
            protocols=api.protocols,
            api_type=api.api_type,
            api_revision=api.api_revision,
            api_version=api.api_version,
            subscription_required=api.subscription_required,
            operation_count=api.operation_count,
            product_names=api.product_names,
            adopted_from_snapshot_id=api.snapshot_id,
            adopted_by=actor.object_id,
            **authored,
        )
        async with lease.write():
            return await self._repository.save_governed_api(
                record, self._audit(actor, "governedApi.adopted", record.id)
            )

    async def _load(self, actor: Actor, governed_api_record_id: str) -> GovernedApi:
        record = await self._repository.get_governed_api(actor.tenant_id, governed_api_record_id)
        if record is None:
            raise NotFoundError("API was not found", details={"id": governed_api_record_id})
        return record

    async def _gateway(self, actor: Actor, gateway_id: str) -> Gateway:
        gateway = await self._repository.get_gateway(actor.tenant_id, gateway_id)
        if gateway is None:
            raise NotFoundError("Gateway was not found", details={"gatewayId": gateway_id})
        return gateway

    async def _latest_sync_start(self, actor: Actor, gateway_id: str) -> datetime | None:
        """When the last sync that recorded anything began, or None when that isn't known."""

        runs = await self._repository.list_sync_runs(actor.tenant_id, gateway_id)
        return next(
            (
                run.started_at
                for run in runs
                if run.status in {GatewaySyncStatus.SUCCEEDED, GatewaySyncStatus.PARTIAL}
            ),
            None,
        )

    async def _observed(self, actor: Actor, gateway_id: str) -> list[ObservedApi]:
        return await self._repository.list_observed(
            ObservedApi, actor.tenant_id, gateway_id, "observedApi"
        )

    @staticmethod
    def _audit(actor: Actor, action: str, record_id: str) -> AuditEvent:
        return AuditEvent(
            id=new_id("audit"),
            tenant_id=actor.tenant_id,
            action=action,
            resource_type="governedApi",
            resource_id=record_id,
            actor_object_id=actor.object_id,
        )
