"""Adoption settings and policies for local and test runs. Every read returns a copy."""

from uuid import uuid4

from mosaic_api.domain import AuditEvent
from mosaic_api.errors import ConflictError
from mosaic_api.model_adoption import (
    AdoptionPolicy,
    AdoptionRecord,
    AdoptionSettings,
    adoption_policy_id,
    adoption_settings_id,
)
from mosaic_api.repositories.base import LeaseFence
from mosaic_api.repositories.memory_gateway import require_fence
from mosaic_api.repositories.model_adoption import CHANGED


class InMemoryModelAdoptionRepository:
    def __init__(self) -> None:
        self.records: dict[tuple[str, str], AdoptionRecord] = {}
        self.audit_events: dict[str, AuditEvent] = {}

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
