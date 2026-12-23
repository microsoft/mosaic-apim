from collections.abc import Awaitable, Callable
from typing import cast

from mosaic_api.bedrock_key_lifecycle import BedrockKeyRecord
from mosaic_api.domain import AuditEvent, ModelEndpoint, ModelEndpointSyncRun
from mosaic_api.errors import ConflictError
from mosaic_api.model_deployments import ModelDeploymentPlan, ModelDeploymentRun
from mosaic_api.model_lifecycle import (
    DeletedLists,
    DiscoveryRow,
    LifecycleRecord,
    SavedProposalContext,
)
from mosaic_api.repositories.memory_endpoint_state import InMemoryEndpointStateBase
from mosaic_api.repositories.observation_writes import (
    MODEL_ENDPOINT_AUTHORED_FIELDS,
    merge_observation,
)

OBSERVATION_WRITE_ATTEMPTS = 3


class InMemoryModelEndpointRepository(InMemoryEndpointStateBase):
    """Explicit local/test persistence. Never selected in Azure environments."""

    def __init__(self) -> None:
        super().__init__()
        self.endpoints: dict[str, ModelEndpoint] = {}
        self._endpoint_versions: dict[str, int] = {}
        self.deployment_plans: dict[str, ModelDeploymentPlan] = {}
        self.deployment_runs: dict[str, ModelDeploymentRun] = {}
        self._lifecycle: dict[tuple[str, str], LifecycleRecord] = {}
        self.bedrock_keys: dict[tuple[str, str], BedrockKeyRecord] = {}

    async def list_endpoints(self, tenant_id: str) -> list[ModelEndpoint]:
        return sorted(
            (item for item in self.endpoints.values() if item.tenant_id == tenant_id),
            key=lambda item: item.name.casefold(),
        )

    async def get_endpoint(self, tenant_id: str, endpoint_id: str) -> ModelEndpoint | None:
        endpoint = self.endpoints.get(endpoint_id)
        return endpoint if endpoint and endpoint.tenant_id == tenant_id else None

    async def find_endpoint_by_resource_id(
        self, tenant_id: str, azure_resource_id: str, *, azure_cloud: str = "commercial"
    ) -> ModelEndpoint | None:
        target = azure_resource_id.casefold()
        return next(
            (
                endpoint
                for endpoint in self.endpoints.values()
                if endpoint.tenant_id == tenant_id
                and endpoint.azure_cloud == azure_cloud
                and (endpoint.azure_resource_id or "").casefold() == target
            ),
            None,
        )

    async def find_endpoint_by_url(
        self, tenant_id: str, endpoint: str, *, azure_cloud: str = "commercial"
    ) -> ModelEndpoint | None:
        target = endpoint.casefold().rstrip("/")
        return next(
            (
                item
                for item in self.endpoints.values()
                if item.tenant_id == tenant_id
                and item.azure_cloud == azure_cloud
                and str(item.endpoint).casefold().rstrip("/") == target
            ),
            None,
        )

    async def create_endpoint(
        self, endpoint: ModelEndpoint, audit_event: AuditEvent
    ) -> ModelEndpoint:
        if endpoint.id in self.endpoints:
            raise ConflictError("This model endpoint is already registered")
        return await self.save_endpoint(endpoint, audit_event)

    async def save_endpoint(
        self, endpoint: ModelEndpoint, audit_event: AuditEvent
    ) -> ModelEndpoint:
        self.endpoints[endpoint.id] = endpoint
        self._endpoint_versions[endpoint.id] = self._endpoint_versions.get(endpoint.id, 0) + 1
        self.audit_events[audit_event.id] = audit_event
        return endpoint

    async def record_endpoint_state(self, endpoint: ModelEndpoint) -> ModelEndpoint | None:
        for _ in range(OBSERVATION_WRITE_ATTEMPTS):
            stored = await self.get_endpoint(endpoint.tenant_id, endpoint.id)
            if stored is None:
                return None
            version = self._endpoint_versions.get(endpoint.id, 0)
            await self._before_observation_replace()
            if await self.get_endpoint(endpoint.tenant_id, endpoint.id) is None:
                return None
            if self._endpoint_versions.get(endpoint.id, 0) != version:
                continue
            merged = merge_observation(stored, endpoint, MODEL_ENDPOINT_AUTHORED_FIELDS)
            self.endpoints[endpoint.id] = merged
            self._endpoint_versions[endpoint.id] = version + 1
            return merged
        raise ConflictError("The model endpoint changed while MOSAIC was recording observations")

    async def _before_observation_replace(self) -> None:
        return None

    async def delete_endpoint(self, endpoint: ModelEndpoint, audit_event: AuditEvent) -> None:
        await self.delete_observed_for_endpoint(endpoint.tenant_id, endpoint.id)
        self._delete_runs_for_endpoint(endpoint.tenant_id, endpoint.id)
        self.bedrock_keys.pop((endpoint.tenant_id, endpoint.id), None)
        self.endpoints.pop(endpoint.id, None)
        self._endpoint_versions.pop(endpoint.id, None)
        self.audit_events[audit_event.id] = audit_event

    async def get_bedrock_key(
        self, tenant_id: str, endpoint_id: str
    ) -> BedrockKeyRecord | None:
        record = self.bedrock_keys.get((tenant_id, endpoint_id))
        return record.model_copy(deep=True) if record else None

    async def list_bedrock_keys(self, tenant_id: str) -> list[BedrockKeyRecord]:
        return [
            record.model_copy(deep=True)
            for (tenant, _), record in self.bedrock_keys.items()
            if tenant == tenant_id
        ]

    async def save_bedrock_key(
        self, record: BedrockKeyRecord, audit_event: AuditEvent | None = None
    ) -> BedrockKeyRecord:
        slot = (record.tenant_id, record.endpoint_id)
        current = self.bedrock_keys.get(slot)
        if (current.etag if current else None) != record.etag:
            raise ConflictError("The key's record changed; reload it and try again")
        saved = record.model_copy(
            update={"etag": str(int(record.etag or "0") + 1)}, deep=True
        )
        self.bedrock_keys[slot] = saved
        if audit_event is not None:
            self.audit_events[audit_event.id] = audit_event
        return saved.model_copy(deep=True)

    async def save_endpoint_sync_run(self, run: ModelEndpointSyncRun) -> ModelEndpointSyncRun:
        self.sync_runs[run.id] = run
        return run

    async def get_endpoint_sync_run(
        self, tenant_id: str, run_id: str
    ) -> ModelEndpointSyncRun | None:
        run = self.sync_runs.get(run_id)
        return run if run and run.tenant_id == tenant_id else None

    async def list_endpoint_sync_runs(
        self, tenant_id: str, endpoint_id: str, *, limit: int = 20
    ) -> list[ModelEndpointSyncRun]:
        return self._runs_for_endpoint(tenant_id, endpoint_id, limit)

    async def list_unfinished_endpoint_sync_runs(
        self, tenant_id: str
    ) -> list[ModelEndpointSyncRun]:
        return self._unfinished_runs(tenant_id)

    async def save_model_deployment_plan(self, plan: ModelDeploymentPlan) -> None:
        self.deployment_plans[plan.id] = plan.model_copy(deep=True)

    async def get_model_deployment_plan(
        self, tenant_id: str, plan_id: str
    ) -> ModelDeploymentPlan | None:
        plan = self.deployment_plans.get(plan_id)
        return plan.model_copy(deep=True) if plan and plan.tenant_id == tenant_id else None

    async def create_model_deployment_run(
        self, run: ModelDeploymentRun, audit_event: AuditEvent
    ) -> ModelDeploymentRun:
        if run.id in self.deployment_runs:
            raise ConflictError("This deployment plan already has a run")
        saved = run.model_copy(update={"etag": "1"}, deep=True)
        self.deployment_runs[run.id] = saved
        self.audit_events[audit_event.id] = audit_event
        return saved.model_copy(deep=True)

    async def save_model_deployment_run(
        self, run: ModelDeploymentRun, audit_event: AuditEvent | None = None
    ) -> ModelDeploymentRun:
        current = self.deployment_runs.get(run.id)
        if current is None or current.tenant_id != run.tenant_id or current.etag != run.etag:
            raise ConflictError("The deployment run changed; reload it before continuing")
        saved = run.model_copy(update={"etag": str(int(current.etag or "0") + 1)}, deep=True)
        self.deployment_runs[run.id] = saved
        if audit_event is not None:
            self.audit_events[audit_event.id] = audit_event
        return saved.model_copy(deep=True)

    async def get_model_deployment_run(
        self, tenant_id: str, run_id: str
    ) -> ModelDeploymentRun | None:
        run = self.deployment_runs.get(run_id)
        return run.model_copy(deep=True) if run and run.tenant_id == tenant_id else None

    async def list_model_deployment_runs(
        self, tenant_id: str, endpoint_id: str, *, limit: int = 20
    ) -> list[ModelDeploymentRun]:
        runs = [
            run.model_copy(deep=True) for run in self.deployment_runs.values()
            if run.tenant_id == tenant_id and run.endpoint_id == endpoint_id
        ]
        return sorted(runs, key=lambda run: run.started_at, reverse=True)[:limit]

    async def get_lifecycle[R: LifecycleRecord](
        self, record_type: type[R], tenant_id: str, record_id: str
    ) -> R | None:
        record = self._lifecycle.get((tenant_id, record_id))
        return cast(R, record.model_copy(deep=True)) if isinstance(record, record_type) else None

    async def list_discovery_rows(self, tenant_id: str, run_id: str) -> list[DiscoveryRow]:
        return [
            row.model_copy(deep=True) for row in self._lifecycle.values()
            if isinstance(row, DiscoveryRow) and row.tenant_id == tenant_id and row.run_id == run_id
        ]

    async def list_proposal_contexts(
        self, tenant_id: str, endpoint_id: str
    ) -> list[SavedProposalContext]:
        return [
            row.model_copy(deep=True) for row in self._lifecycle.values()
            if isinstance(row, SavedProposalContext)
            and row.tenant_id == tenant_id and row.endpoint_id == endpoint_id
        ]

    async def delete_lifecycle(
        self,
        tenant_id: str,
        endpoint_id: str,
        confirm: Callable[[], Awaitable[None]] | None = None,
    ) -> DeletedLists:
        found = [
            key
            for key, record in self._lifecycle.items()
            if record.tenant_id == tenant_id and record.endpoint_id == endpoint_id
        ]
        if confirm is not None:
            await confirm()
        gone = [self._lifecycle.pop(key, None) for key in found]
        kinds = [record.entity_type for record in gone if record is not None]
        return DeletedLists(kinds.count("modelDiscoveryRun"), kinds.count("modelProposalContext"))

    async def save_lifecycle(
        self, records: list[LifecycleRecord], audit: AuditEvent | None = None
    ) -> None:
        for record in records:
            current = self._lifecycle.get((record.tenant_id, record.id))
            if (current.etag if current else None) != record.etag:
                raise ConflictError("Model discovery changed; reload the saved evidence")
        for record in records:
            self._lifecycle[(record.tenant_id, record.id)] = record.model_copy(
                update={"etag": str(int(record.etag or "0") + 1)}, deep=True
            )
        if audit is not None:
            self.audit_events[audit.id] = audit
