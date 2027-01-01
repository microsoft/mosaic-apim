"""Adoption settings and policies, in the desired-state partition their audit entries commit in."""

from collections.abc import Collection, Sequence
from typing import Protocol

from mosaic_api.cost_centers import CostCenter
from mosaic_api.domain import AuditEvent
from mosaic_api.model_adoption import (
    Adoption,
    AdoptionPolicy,
    AdoptionSettings,
    AdoptionStatus,
    AvailabilityEvent,
)
from mosaic_api.notifications import NotificationEvent
from mosaic_api.repositories.base import LeaseFence

CHANGED = "Someone changed this since you opened it. Reload and try again."
MAX_LISTED_ADOPTIONS = 500


class ModelAdoptionRepository(Protocol):
    """Every write of settings and rules carries its lease's fence, and raises ``LeaseLostError``
    once that's gone. So does ``commit_add``, which changes a cost center. Events and adoptions by
    themselves need none: they're proposals, and ``record`` writes them.
    """

    async def ready(self) -> bool: ...

    async def close(self) -> None: ...

    async def get_settings(self, tenant_id: str) -> AdoptionSettings | None: ...

    async def list_policies(self, tenant_id: str) -> list[AdoptionPolicy]: ...

    async def get_policy(self, tenant_id: str, cost_center_id: str) -> AdoptionPolicy | None: ...

    async def save[R: (AdoptionSettings, AdoptionPolicy)](
        self, record: R, audit: AuditEvent, fence: LeaseFence
    ) -> R:
        """Create the record, or replace exactly the version that was read.

        Answers with the version it saved.
        """
        ...

    async def delete_policy(
        self, policy: AdoptionPolicy, audit: AuditEvent, fence: LeaseFence
    ) -> None: ...

    async def list_events(
        self, tenant_id: str, ids: Collection[str]
    ) -> list[AvailabilityEvent]:
        """Those of these that exist. Old ones are kept, so nobody reads them all."""
        ...

    async def get_adoption(self, tenant_id: str, adoption_id: str) -> Adoption | None: ...

    async def list_adoptions(
        self,
        tenant_id: str,
        *,
        statuses: Collection[AdoptionStatus],
        cost_center_id: str | None = None,
        skip: int = 0,
    ) -> list[Adoption]:
        """The newest first after ``skip``, and at most ``MAX_LISTED_ADOPTIONS``."""
        ...

    async def adoptions_of(self, tenant_id: str, event_id: str) -> list[Adoption]:
        """Every one that was made for one new model."""
        ...

    async def list_unfinished(self, tenant_id: str) -> list[Adoption]:
        """Adds that were approved and whose group's grant is still to come. The oldest first, and
        at most ``MAX_LISTED_ADOPTIONS``."""
        ...

    async def commit_add(
        self,
        center: CostCenter,
        adoption: Adoption,
        center_audit: AuditEvent,
        audit: AuditEvent,
        notification: NotificationEvent,
        fence: LeaseFence,
    ) -> None:
        """Replace the versions of both that were read. All of it is saved, or none.

        The cost center's group must be as it was read. Nothing here looks at who else has it.
        """
        ...

    async def record(
        self,
        records: Sequence[AvailabilityEvent | Adoption],
        audit: AuditEvent,
        notifications: Sequence[NotificationEvent] = (),
    ) -> None:
        """Create each record, or replace the version that was read. All of it is saved or none."""
        ...
