"""Onboarding records share the desired-state tenant partition with notification events.

That is what lets a detected model, a staged plan, or a failed step commit together with its audit
entry and the notification that tells administrators about it (ADR 0027, ADR 0037).
"""

from collections.abc import Sequence
from typing import Protocol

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

MAX_LISTED_EVENTS = 1000


class ModelOnboardingRepository(Protocol):
    async def ready(self) -> bool: ...

    async def close(self) -> None: ...

    async def get_settings(self, tenant_id: str) -> OnboardingSettings | None: ...

    async def list_policies(self, tenant_id: str) -> list[OnboardingPolicy]: ...

    async def get_policy(self, tenant_id: str, policy_id: str) -> OnboardingPolicy | None: ...

    async def delete_policy(self, policy: OnboardingPolicy, audit: AuditEvent) -> None: ...

    async def get_event(self, tenant_id: str, event_id: str) -> CatalogEvent | None: ...

    async def list_events(
        self, tenant_id: str, *, endpoint_id: str | None = None
    ) -> list[CatalogEvent]:
        """Newest first, at most ``MAX_LISTED_EVENTS``."""
        ...

    async def get_plan(self, tenant_id: str, plan_id: str) -> OnboardingPlan | None: ...

    async def list_plans(self, tenant_id: str) -> list[OnboardingPlan]: ...

    async def get_advisory(self, tenant_id: str, advisory_id: str) -> ModelAdvisory | None: ...

    async def save(
        self,
        records: Sequence[OnboardingRecord],
        audits: Sequence[AuditEvent],
        notifications: Sequence[NotificationEvent] = (),
    ) -> None:
        """Commit everything together or nothing.

        A record without an ETag is created and one with an ETag replaced only if unchanged.
        Either way a mismatch raises ``ConflictError`` and commits nothing.
        """
        ...
