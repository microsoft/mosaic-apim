"""Onboarding records for local and test runs, sharing the notification event dictionary."""

from collections.abc import Sequence
from typing import cast

from mosaic_api.domain import AuditEvent
from mosaic_api.errors import ConflictError
from mosaic_api.model_onboarding import (
    CatalogEvent,
    ModelAdvisory,
    OnboardingPlan,
    OnboardingPolicy,
    OnboardingRecord,
    OnboardingSettings,
)
from mosaic_api.notifications import NotificationEvent
from mosaic_api.repositories.model_onboarding import MAX_LISTED_EVENTS

CHANGED = "This onboarding record changed; reload it and try again."


class InMemoryModelOnboardingRepository:
    def __init__(
        self, *, notification_events: dict[tuple[str, str], NotificationEvent] | None = None
    ) -> None:
        self.records: dict[tuple[str, str], OnboardingRecord] = {}
        self.audit_events: dict[str, AuditEvent] = {}
        self.notification_events = notification_events if notification_events is not None else {}

    async def ready(self) -> bool:
        return True

    async def close(self) -> None:
        return None

    def _get[R: OnboardingRecord](
        self, record_type: type[R], tenant_id: str, record_id: str
    ) -> R | None:
        record = self.records.get((tenant_id, record_id))
        return cast(R, record.model_copy(deep=True)) if isinstance(record, record_type) else None

    def _list[R: OnboardingRecord](self, record_type: type[R], tenant_id: str) -> list[R]:
        return [
            cast(R, record.model_copy(deep=True))
            for (tenant, _), record in self.records.items()
            if tenant == tenant_id and isinstance(record, record_type)
        ]

    async def get_settings(self, tenant_id: str) -> OnboardingSettings | None:
        return next(iter(self._list(OnboardingSettings, tenant_id)), None)

    async def list_policies(self, tenant_id: str) -> list[OnboardingPolicy]:
        return sorted(
            self._list(OnboardingPolicy, tenant_id), key=lambda item: (item.created_at, item.id)
        )

    async def get_policy(self, tenant_id: str, policy_id: str) -> OnboardingPolicy | None:
        return self._get(OnboardingPolicy, tenant_id, policy_id)

    async def delete_policy(self, policy: OnboardingPolicy, audit: AuditEvent) -> None:
        current = self.records.get((policy.tenant_id, policy.id))
        if current is None or current.etag != policy.etag:
            raise ConflictError(CHANGED)
        del self.records[(policy.tenant_id, policy.id)]
        self.audit_events[audit.id] = audit

    async def get_event(self, tenant_id: str, event_id: str) -> CatalogEvent | None:
        return self._get(CatalogEvent, tenant_id, event_id)

    async def list_events(
        self, tenant_id: str, *, endpoint_id: str | None = None
    ) -> list[CatalogEvent]:
        found = [
            item
            for item in self._list(CatalogEvent, tenant_id)
            if endpoint_id is None or item.endpoint_id == endpoint_id
        ]
        found.sort(key=lambda item: (item.detected_at, item.id), reverse=True)
        return found[:MAX_LISTED_EVENTS]

    async def get_plan(self, tenant_id: str, plan_id: str) -> OnboardingPlan | None:
        return self._get(OnboardingPlan, tenant_id, plan_id)

    async def list_plans(self, tenant_id: str) -> list[OnboardingPlan]:
        return self._list(OnboardingPlan, tenant_id)

    async def get_advisory(self, tenant_id: str, advisory_id: str) -> ModelAdvisory | None:
        return self._get(ModelAdvisory, tenant_id, advisory_id)

    async def save(
        self,
        records: Sequence[OnboardingRecord],
        audits: Sequence[AuditEvent],
        notifications: Sequence[NotificationEvent] = (),
    ) -> None:
        for record in records:
            current = self.records.get((record.tenant_id, record.id))
            if (current.etag if current else None) != record.etag:
                raise ConflictError(CHANGED)
        if any((event.tenant_id, event.id) in self.notification_events for event in notifications):
            raise ConflictError(CHANGED)
        for record in records:
            self.records[(record.tenant_id, record.id)] = record.model_copy(
                update={"etag": str(int(record.etag or "0") + 1)}, deep=True
            )
        for audit in audits:
            self.audit_events[audit.id] = audit
        for event in notifications:
            self.notification_events[(event.tenant_id, event.id)] = event.model_copy(deep=True)
