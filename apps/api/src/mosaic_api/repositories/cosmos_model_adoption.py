"""Adoption settings and policies in ``desired-state``, each write with its audit entry."""

from azure.cosmos import exceptions

from mosaic_api.domain import AuditEvent
from mosaic_api.errors import ConflictError
from mosaic_api.model_adoption import (
    AdoptionPolicy,
    AdoptionRecord,
    AdoptionSettings,
    adoption_policy_id,
    adoption_settings_id,
)
from mosaic_api.repositories.cosmos import CosmosRepositoryBase
from mosaic_api.repositories.model_adoption import CHANGED


class CosmosModelAdoptionRepository(CosmosRepositoryBase):
    async def get_settings(self, tenant_id: str) -> AdoptionSettings | None:
        return await self._read(AdoptionSettings, tenant_id, adoption_settings_id(tenant_id))

    async def list_policies(self, tenant_id: str) -> list[AdoptionPolicy]:
        return await self._query(AdoptionPolicy, tenant_id, "costCenterAdoptionPolicy")

    async def get_policy(self, tenant_id: str, cost_center_id: str) -> AdoptionPolicy | None:
        return await self._read(
            AdoptionPolicy, tenant_id, adoption_policy_id(tenant_id, cost_center_id)
        )

    async def save(self, record: AdoptionRecord, audit: AuditEvent) -> None:
        try:
            await self._mutate(
                record,
                None,
                audit,
                "replace" if record.etag else "create",
                conflict_message=CHANGED,
            )
        except exceptions.CosmosResourceExistsError as exc:
            raise ConflictError(CHANGED) from exc

    async def delete_policy(self, policy: AdoptionPolicy, audit: AuditEvent) -> None:
        await self._mutate(policy, policy.id, audit, "delete", conflict_message=CHANGED)
