"""Adoption records for local and test runs. Every read returns a copy."""

from collections.abc import Collection, Sequence
from uuid import uuid4

from mosaic_api.cost_centers import CostCenter
from mosaic_api.domain import AuditEvent
from mosaic_api.errors import ConflictError
from mosaic_api.model_adoption import (
    Adoption,
    AdoptionPolicy,
    AdoptionRecord,
    AdoptionSettings,
    AdoptionStatus,
    AvailabilityEvent,
    adoption_policy_id,
    adoption_settings_id,
)
from mosaic_api.notifications import NotificationEvent
from mosaic_api.repositories.base import LeaseFence
from mosaic_api.repositories.memory_cost_centers import InMemoryCostCenterRepository
from mosaic_api.repositories.memory_gateway import require_fence
from mosaic_api.repositories.model_adoption import CHANGED, MAX_LISTED_ADOPTIONS


class InMemoryModelAdoptionRepository:
    def __init__(
        self,
        *,
        notification_events: dict[tuple[str, str], NotificationEvent] | None = None,
        cost_centers: InMemoryCostCenterRepository | None = None,
    ) -> None:
        self._cost_centers = cost_centers
        self.records: dict[tuple[str, str], AdoptionRecord] = {}
        self.audit_events: dict[str, AuditEvent] = {}
        self.notification_events = notification_events if notification_events is not None else {}

    async def ready(self) -> bool:
        return True

    async def close(self) -> None:
        return None

    async def get_settings(self, tenant_id: str) -> AdoptionSettings | None:
        found = self.records.get((tenant_id, adoption_settings_id(tenant_id)))
        return found.model_copy(deep=True) if isinstance(found, AdoptionSettings) else None

    async def list_policies(self, tenant_id: str) -> list[AdoptionPolicy]:
        return [
            item.model_copy(deep=True)
            for (tenant, _), item in sorted(self.records.items())
            if tenant == tenant_id and isinstance(item, AdoptionPolicy)
        ]

    async def get_policy(self, tenant_id: str, cost_center_id: str) -> AdoptionPolicy | None:
        found = self.records.get((tenant_id, adoption_policy_id(tenant_id, cost_center_id)))
        return found.model_copy(deep=True) if isinstance(found, AdoptionPolicy) else None

    def _require_read(self, record: AdoptionRecord) -> None:
        current = self.records.get((record.tenant_id, record.id))
        if (current.etag if current else None) != record.etag:
            raise ConflictError(CHANGED)

    async def save[R: (AdoptionSettings, AdoptionPolicy)](
        self, record: R, audit: AuditEvent, fence: LeaseFence
    ) -> R:
        self._require_read(record)
        require_fence(fence)
        stored = record.model_copy(update={"etag": uuid4().hex}, deep=True)
        self.records[(record.tenant_id, record.id)] = stored
        self.audit_events[audit.id] = audit
        return stored.model_copy(deep=True)

    async def delete_policy(
        self, policy: AdoptionPolicy, audit: AuditEvent, fence: LeaseFence
    ) -> None:
        self._require_read(policy)
        require_fence(fence)
        self.records.pop((policy.tenant_id, policy.id), None)
        self.audit_events[audit.id] = audit

    async def list_events(
        self, tenant_id: str, ids: Collection[str]
    ) -> list[AvailabilityEvent]:
        return [
            item.model_copy(deep=True)
            for (tenant, key), item in sorted(self.records.items())
            if tenant == tenant_id and key in ids and isinstance(item, AvailabilityEvent)
        ]

    def _adoptions(self, tenant_id: str) -> list[Adoption]:
        found = [
            item.model_copy(deep=True)
            for (tenant, _), item in self.records.items()
            if tenant == tenant_id and isinstance(item, Adoption)
        ]
        return sorted(found, key=lambda item: (item.created_at, item.id), reverse=True)

    async def get_adoption(self, tenant_id: str, adoption_id: str) -> Adoption | None:
        found = self.records.get((tenant_id, adoption_id))
        return found.model_copy(deep=True) if isinstance(found, Adoption) else None

    async def list_adoptions(
        self,
        tenant_id: str,
        *,
        statuses: Collection[AdoptionStatus],
        cost_center_id: str | None = None,
        skip: int = 0,
    ) -> list[Adoption]:
        return [
            item
            for item in self._adoptions(tenant_id)
            if item.status in statuses and cost_center_id in {None, item.cost_center_id}
        ][skip : skip + MAX_LISTED_ADOPTIONS]

    async def adoptions_of(self, tenant_id: str, event_id: str) -> list[Adoption]:
        return [item for item in self._adoptions(tenant_id) if item.event_id == event_id]

    async def list_unfinished(self, tenant_id: str) -> list[Adoption]:
        found = [item for item in self._adoptions(tenant_id) if item.access_synced is False]
        return found[::-1][:MAX_LISTED_ADOPTIONS]

    async def commit_add(
        self,
        center: CostCenter,
        adoption: Adoption,
        center_audit: AuditEvent,
        audit: AuditEvent,
        notification: NotificationEvent,
        fence: LeaseFence,
    ) -> None:
        if self._cost_centers is None:
            raise TypeError("Approving an add needs the store of cost centers")
        # Everything is checked before anything is stored, and nothing is awaited in between.
        save_center = self._cost_centers.prepare_save(center, center_audit)
        if adoption.etag is None:
            raise ConflictError(CHANGED)
        self._require_read(adoption)
        if (notification.tenant_id, notification.id) in self.notification_events:
            raise ConflictError(CHANGED)
        require_fence(fence)
        save_center()
        self._store([adoption], audit, [notification])

    def _store(
        self,
        records: Sequence[AvailabilityEvent | Adoption],
        audit: AuditEvent,
        notifications: Sequence[NotificationEvent],
    ) -> None:
        for record in records:
            self.records[(record.tenant_id, record.id)] = record.model_copy(
                update={"etag": uuid4().hex}, deep=True
            )
        self.audit_events[audit.id] = audit
        for item in notifications:
            self.notification_events[(item.tenant_id, item.id)] = item.model_copy(deep=True)

    async def record(
        self,
        records: Sequence[AvailabilityEvent | Adoption],
        audit: AuditEvent,
        notifications: Sequence[NotificationEvent] = (),
    ) -> None:
        for record in records:
            self._require_read(record)
        if any((item.tenant_id, item.id) in self.notification_events for item in notifications):
            raise ConflictError(CHANGED)
        self._store(records, audit, notifications)
