"""Adoption settings and policies, in the desired-state partition their audit entries commit in."""

from typing import Protocol

from mosaic_api.domain import AuditEvent
from mosaic_api.model_adoption import AdoptionPolicy, AdoptionSettings
from mosaic_api.repositories.base import LeaseFence

CHANGED = "Someone changed this since you opened it. Reload and try again."


class ModelAdoptionRepository(Protocol):
    """Every write carries its lease's fence, and raises ``LeaseLostError`` once that's gone."""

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
