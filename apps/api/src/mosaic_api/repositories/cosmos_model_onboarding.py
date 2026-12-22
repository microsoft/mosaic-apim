"""Onboarding records in the desired-state container, committed with audit and notifications."""

from collections.abc import Sequence

from mosaic_api.domain import AuditEvent
from mosaic_api.model_onboarding import (
    CatalogEvent,
    ModelAdvisory,
    OnboardingPlan,
    OnboardingPolicy,
    OnboardingRecord,
    OnboardingSettings,
)
from mosaic_api.notifications import NotificationEvent
from mosaic_api.repositories.cosmos import BatchOperation, CosmosRepositoryBase
from mosaic_api.repositories.memory_model_onboarding import CHANGED
from mosaic_api.repositories.model_onboarding import MAX_LISTED_EVENTS


class CosmosModelOnboardingRepository(CosmosRepositoryBase):
    async def get_settings(self, tenant_id: str) -> OnboardingSettings | None:
        found = await self._query(OnboardingSettings, tenant_id, "modelOnboardingSettings")
        return found[0] if found else None

    async def list_policies(self, tenant_id: str) -> list[OnboardingPolicy]:
        found = await self._query(OnboardingPolicy, tenant_id, "modelOnboardingPolicy")
        return sorted(found, key=lambda item: (item.created_at, item.id))

    async def get_policy(self, tenant_id: str, policy_id: str) -> OnboardingPolicy | None:
        return await self._read(OnboardingPolicy, tenant_id, policy_id)

    async def delete_policy(self, policy: OnboardingPolicy, audit: AuditEvent) -> None:
        await self._mutate(policy, policy.id, audit, "delete", conflict_message=CHANGED)

    async def get_event(self, tenant_id: str, event_id: str) -> CatalogEvent | None:
        return await self._read(CatalogEvent, tenant_id, event_id)

    async def list_events(
        self, tenant_id: str, *, endpoint_id: str | None = None
    ) -> list[CatalogEvent]:
        extra = " AND c.endpointId = @endpointId" if endpoint_id else ""
        found = await self._query(
            CatalogEvent,
            tenant_id,
            "modelCatalogEvent",
            f"{extra} ORDER BY c.detectedAt DESC OFFSET 0 LIMIT {MAX_LISTED_EVENTS}",
            [{"name": "@endpointId", "value": endpoint_id}] if endpoint_id else None,
        )
        return sorted(found, key=lambda item: (item.detected_at, item.id), reverse=True)

    async def get_plan(self, tenant_id: str, plan_id: str) -> OnboardingPlan | None:
        return await self._read(OnboardingPlan, tenant_id, plan_id)

    async def list_plans(self, tenant_id: str) -> list[OnboardingPlan]:
        return await self._query(OnboardingPlan, tenant_id, "modelOnboardingPlan")

    async def get_advisory(self, tenant_id: str, advisory_id: str) -> ModelAdvisory | None:
        return await self._read(ModelAdvisory, tenant_id, advisory_id)

    async def save(
        self,
        records: Sequence[OnboardingRecord],
        audits: Sequence[AuditEvent],
        notifications: Sequence[NotificationEvent] = (),
    ) -> None:
        operations: list[BatchOperation] = [
            self._replace_operation(record)
            if record.etag is not None
            else ("create", (self._document(record),))
            for record in records
        ]
        operations.extend(("create", (self._document(item),)) for item in audits)
        operations.extend(("create", (self._document(item),)) for item in notifications)
        await self._execute_batch(operations, audits, CHANGED)
