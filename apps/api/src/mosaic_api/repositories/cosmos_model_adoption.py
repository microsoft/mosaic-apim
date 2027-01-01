"""Adoption records in ``desired-state``, each write with its audit entry."""

from collections.abc import Collection, Sequence

from mosaic_api.cost_centers import CostCenter
from mosaic_api.domain import AuditEvent
from mosaic_api.errors import ConflictError
from mosaic_api.model_adoption import (
    Adoption,
    AdoptionPolicy,
    AdoptionSettings,
    AdoptionStatus,
    AvailabilityEvent,
    adoption_policy_id,
    adoption_settings_id,
)
from mosaic_api.notifications import NotificationEvent
from mosaic_api.repositories.base import LeaseFence
from mosaic_api.repositories.cosmos import BatchOperation, CosmosRepositoryBase
from mosaic_api.repositories.cost_center_writes import (
    validate_audit_tenant,
    validated_cost_center,
)
from mosaic_api.repositories.model_adoption import CHANGED, MAX_LISTED_ADOPTIONS


class CosmosModelAdoptionRepository(CosmosRepositoryBase):
    async def get_settings(self, tenant_id: str) -> AdoptionSettings | None:
        return await self._read(AdoptionSettings, tenant_id, adoption_settings_id(tenant_id))

    async def list_policies(self, tenant_id: str) -> list[AdoptionPolicy]:
        return await self._query(AdoptionPolicy, tenant_id, "costCenterAdoptionPolicy")

    async def get_policy(self, tenant_id: str, cost_center_id: str) -> AdoptionPolicy | None:
        return await self._read(
            AdoptionPolicy, tenant_id, adoption_policy_id(tenant_id, cost_center_id)
        )

    async def save[R: (AdoptionSettings, AdoptionPolicy)](
        self, record: R, audit: AuditEvent, fence: LeaseFence
    ) -> R:
        return await self._save_version(record, audit, CHANGED, fence)

    async def delete_policy(
        self, policy: AdoptionPolicy, audit: AuditEvent, fence: LeaseFence
    ) -> None:
        await self._execute_batch(
            [self._delete_operation(policy.id, policy), ("create", (self._document(audit),))],
            audit,
            CHANGED,
            fence=fence,
        )

    async def list_events(
        self, tenant_id: str, ids: Collection[str]
    ) -> list[AvailabilityEvent]:
        return await self._query(
            AvailabilityEvent,
            tenant_id,
            "modelAvailabilityEvent",
            " AND ARRAY_CONTAINS(@ids, c.id)",
            [{"name": "@ids", "value": sorted(ids)}],
        )

    async def get_adoption(self, tenant_id: str, adoption_id: str) -> Adoption | None:
        return await self._read(Adoption, tenant_id, adoption_id, "modelAdoption")

    async def list_adoptions(
        self,
        tenant_id: str,
        *,
        statuses: Collection[AdoptionStatus],
        cost_center_id: str | None = None,
        skip: int = 0,
    ) -> list[Adoption]:
        extra = " AND ARRAY_CONTAINS(@statuses, c.status)"
        parameters = [{"name": "@statuses", "value": sorted(statuses)}]
        if cost_center_id is not None:
            extra += " AND c.costCenterId = @costCenterId"
            parameters.append({"name": "@costCenterId", "value": cost_center_id})
        extra += f" ORDER BY c.createdAt DESC OFFSET {skip:d} LIMIT {MAX_LISTED_ADOPTIONS}"
        return await self._query(Adoption, tenant_id, "modelAdoption", extra, parameters)

    async def adoptions_of(self, tenant_id: str, event_id: str) -> list[Adoption]:
        return await self._query(
            Adoption,
            tenant_id,
            "modelAdoption",
            " AND c.eventId = @eventId",
            [{"name": "@eventId", "value": event_id}],
        )

    async def list_unfinished(self, tenant_id: str) -> list[Adoption]:
        return await self._query(
            Adoption,
            tenant_id,
            "modelAdoption",
            " AND c.accessSynced = false"
            f" ORDER BY c.createdAt ASC OFFSET 0 LIMIT {MAX_LISTED_ADOPTIONS}",
        )

    async def commit_add(
        self,
        center: CostCenter,
        adoption: Adoption,
        center_audit: AuditEvent,
        audit: AuditEvent,
        notification: NotificationEvent,
        fence: LeaseFence,
    ) -> None:
        if not center.etag or not adoption.etag:
            raise ConflictError(CHANGED)
        center = validated_cost_center(center)
        validate_audit_tenant(center, center_audit)
        await self._execute_batch(
            [
                self._replace_operation(center),
                self._replace_operation(adoption),
                *(
                    ("create", (self._document(item),))
                    for item in (center_audit, audit, notification)
                ),
            ],
            [center_audit, audit],
            CHANGED,
            fence=fence,
        )

    async def record(
        self,
        records: Sequence[AvailabilityEvent | Adoption],
        audit: AuditEvent,
        notifications: Sequence[NotificationEvent] = (),
    ) -> None:
        operations: list[BatchOperation] = [
            self._replace_operation(item) if item.etag else ("create", (self._document(item),))
            for item in records
        ]
        operations.extend(
            ("create", (self._document(item),)) for item in (audit, *notifications)
        )
        await self._execute_batch(operations, audit, CHANGED)
