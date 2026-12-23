from collections.abc import Awaitable, Callable
from contextlib import suppress

import structlog
from azure.core import MatchConditions
from azure.cosmos import exceptions

from mosaic_api.bedrock_key_lifecycle import BedrockKeyRecord
from mosaic_api.domain import (
    AuditEvent,
    CredentialReference,
    ModelEndpoint,
    ModelEndpointSyncRun,
    bedrock_key_id,
    deterministic_id,
)
from mosaic_api.errors import ConflictError
from mosaic_api.model_deployments import ModelDeploymentPlan, ModelDeploymentRun
from mosaic_api.model_lifecycle import (
    LIFECYCLE_ENTITY_TYPES,
    DeletedLists,
    DiscoveryRow,
    LifecycleRecord,
    SavedProposalContext,
)
from mosaic_api.repositories.cosmos import BatchOperation
from mosaic_api.repositories.cosmos_endpoint_state import CosmosEndpointStateBase
from mosaic_api.repositories.observation_writes import MODEL_ENDPOINT_AUTHORED_FIELDS

logger = structlog.get_logger()

SYNC_RUN_ENTITY_TYPE = "modelEndpointSyncRun"
BEDROCK_KEY_ENTITY_TYPE = "bedrockKeyLifecycle"


class CosmosModelEndpointRepository(CosmosEndpointStateBase):
    """Registered endpoints are desired state; the models MOSAIC read are observed state.

    Observed model documents share the ``observed-state`` container with gateway inventory but are
    keyed on ``endpointId``, so the two sweeps never touch each other's documents. That
    endpoint-scoped half is inherited from
    :class:`~mosaic_api.repositories.cosmos_endpoint_state.CosmosEndpointStateBase`, which MCP
    endpoints share.
    """

    async def ready(self) -> bool:
        if not await super().ready():
            return False
        try:
            await self._flush_audit_outbox(source=self._sync)
        except exceptions.CosmosHttpResponseError:
            return False
        return True

    async def list_endpoints(self, tenant_id: str) -> list[ModelEndpoint]:
        items = await self._query(ModelEndpoint, tenant_id, "modelEndpoint")
        return sorted(items, key=lambda item: item.name.casefold())

    async def get_endpoint(self, tenant_id: str, endpoint_id: str) -> ModelEndpoint | None:
        return await self._read(ModelEndpoint, tenant_id, endpoint_id)

    async def find_endpoint_by_resource_id(
        self, tenant_id: str, azure_resource_id: str, *, azure_cloud: str = "commercial"
    ) -> ModelEndpoint | None:
        items = await self._query(
            ModelEndpoint,
            tenant_id,
            "modelEndpoint",
            " AND LOWER(c.azureResourceId) = @resourceId",
            [{"name": "@resourceId", "value": azure_resource_id.casefold()}],
        )
        return next((item for item in items if item.azure_cloud == azure_cloud), None)

    async def find_endpoint_by_url(
        self, tenant_id: str, endpoint: str, *, azure_cloud: str = "commercial"
    ) -> ModelEndpoint | None:
        target = endpoint.casefold().rstrip("/")
        items = await self._query(ModelEndpoint, tenant_id, "modelEndpoint")
        return next(
            (
                item for item in items
                if item.azure_cloud == azure_cloud
                and str(item.endpoint).casefold().rstrip("/") == target
            ),
            None,
        )

    async def create_endpoint(
        self, endpoint: ModelEndpoint, audit_event: AuditEvent
    ) -> ModelEndpoint:
        await self._mutate(
            endpoint,
            None,
            audit_event,
            "create",
            conflict_message="This model endpoint is already registered",
        )
        return endpoint

    async def save_endpoint(
        self, endpoint: ModelEndpoint, audit_event: AuditEvent
    ) -> ModelEndpoint:
        await self._mutate(
            endpoint,
            None,
            audit_event,
            "replace",
            conflict_message="The endpoint changed; reload it and try again",
        )
        return endpoint

    async def record_endpoint_state(self, endpoint: ModelEndpoint) -> ModelEndpoint | None:
        return await self._record_observation(
            ModelEndpoint,
            endpoint,
            MODEL_ENDPOINT_AUTHORED_FIELDS,
            conflict_message="The model endpoint changed while MOSAIC was recording observations",
        )

    async def delete_endpoint(self, endpoint: ModelEndpoint, audit_event: AuditEvent) -> None:
        await self.delete_observed_for_endpoint(endpoint.tenant_id, endpoint.id)
        await self._delete_runs_for_endpoint(
            ModelEndpointSyncRun, SYNC_RUN_ENTITY_TYPE, endpoint.tenant_id, endpoint.id
        )
        # An endpoint's ID comes from its host, so one registered again would find this record, and
        # with it a renewal nobody turned on.
        try:
            await self._sync.delete_item(
                item=bedrock_key_id(endpoint.id), partition_key=endpoint.tenant_id
            )
        except exceptions.CosmosResourceNotFoundError:
            pass
        await self._mutate(
            endpoint,
            endpoint.id,
            audit_event,
            "delete",
            conflict_message="The endpoint changed; reload it and try again",
        )

    async def get_credential(
        self, tenant_id: str, credential_id: str
    ) -> CredentialReference | None:
        return await self._read(CredentialReference, tenant_id, credential_id)

    async def save_credential(
        self, credential: CredentialReference, audit_event: AuditEvent
    ) -> CredentialReference:
        await self._desired.upsert_item(self._document(credential))
        await self._audit.upsert_item(self._document(audit_event))
        return credential

    async def get_bedrock_key(
        self, tenant_id: str, endpoint_id: str
    ) -> BedrockKeyRecord | None:
        return await self._read_run(BedrockKeyRecord, tenant_id, bedrock_key_id(endpoint_id))

    async def list_bedrock_keys(self, tenant_id: str) -> list[BedrockKeyRecord]:
        return await self._query_runs(
            BedrockKeyRecord, BEDROCK_KEY_ENTITY_TYPE, tenant_id, "", []
        )

    async def save_bedrock_key(
        self, record: BedrockKeyRecord, audit_event: AuditEvent | None = None
    ) -> BedrockKeyRecord:
        message = "The key's record changed; reload it and try again"
        try:
            if audit_event is not None:
                operation: BatchOperation = (
                    self._replace_operation(record) if record.etag is not None
                    else ("create", (self._document(record),))
                )
                responses = await self._execute_batch(
                    [operation, ("create", (self._document(audit_event),))],
                    audit_event,
                    message,
                    source=self._sync,
                )
                return self._model(BedrockKeyRecord, responses[0]["resourceBody"])
            if record.etag is None:
                item = await self._sync.create_item(self._document(record))
            else:
                item = await self._sync.replace_item(
                    item=record.id, body=self._document(record),
                    etag=record.etag, match_condition=MatchConditions.IfNotModified,
                )
        except (
            exceptions.CosmosAccessConditionFailedError,
            exceptions.CosmosResourceExistsError,
            exceptions.CosmosResourceNotFoundError,
        ):
            raise ConflictError(message) from None
        return self._model(BedrockKeyRecord, item)

    async def save_endpoint_sync_run(self, run: ModelEndpointSyncRun) -> ModelEndpointSyncRun:
        await self._save_run(run)
        return run

    async def get_endpoint_sync_run(
        self, tenant_id: str, run_id: str
    ) -> ModelEndpointSyncRun | None:
        return await self._read_run(ModelEndpointSyncRun, tenant_id, run_id)

    async def list_endpoint_sync_runs(
        self, tenant_id: str, endpoint_id: str, *, limit: int = 20
    ) -> list[ModelEndpointSyncRun]:
        return await self._runs_for_endpoint(
            ModelEndpointSyncRun, SYNC_RUN_ENTITY_TYPE, tenant_id, endpoint_id, limit
        )

    async def list_unfinished_endpoint_sync_runs(
        self, tenant_id: str
    ) -> list[ModelEndpointSyncRun]:
        return await self._unfinished_runs(ModelEndpointSyncRun, SYNC_RUN_ENTITY_TYPE, tenant_id)

    async def save_model_deployment_plan(self, plan: ModelDeploymentPlan) -> None:
        await self._sync.create_item(self._document(plan))

    async def get_model_deployment_plan(
        self, tenant_id: str, plan_id: str
    ) -> ModelDeploymentPlan | None:
        return await self._read_run(ModelDeploymentPlan, tenant_id, plan_id)

    async def create_model_deployment_run(
        self, run: ModelDeploymentRun, audit_event: AuditEvent
    ) -> ModelDeploymentRun:
        await self._audit.create_item(self._document(audit_event))
        try:
            item = await self._sync.create_item(self._document(run))
        except exceptions.CosmosResourceExistsError:
            raise ConflictError("This deployment plan already has a run") from None
        return self._model(ModelDeploymentRun, item)

    async def save_model_deployment_run(
        self, run: ModelDeploymentRun, audit_event: AuditEvent | None = None
    ) -> ModelDeploymentRun:
        if run.etag is None:
            raise ConflictError("Reload the deployment run before continuing")
        if audit_event is not None:
            responses = await self._execute_batch(
                [
                    self._replace_operation(run),
                    ("create", (self._document(audit_event),)),
                ],
                audit_event,
                "The deployment run changed; reload it before continuing",
                source=self._sync,
            )
            return self._model(ModelDeploymentRun, responses[0]["resourceBody"])
        try:
            item = await self._sync.replace_item(
                item=run.id, body=self._document(run),
                etag=run.etag, match_condition=MatchConditions.IfNotModified,
            )
        except (
            exceptions.CosmosAccessConditionFailedError,
            exceptions.CosmosResourceNotFoundError,
        ):
            raise ConflictError("The deployment run changed; reload it before continuing") from None
        return self._model(ModelDeploymentRun, item)

    async def get_model_deployment_run(
        self, tenant_id: str, run_id: str
    ) -> ModelDeploymentRun | None:
        return await self._read_run(ModelDeploymentRun, tenant_id, run_id)

    async def list_model_deployment_runs(
        self, tenant_id: str, endpoint_id: str, *, limit: int = 20
    ) -> list[ModelDeploymentRun]:
        return await self._runs_for_endpoint(
            ModelDeploymentRun, "modelDeploymentRun", tenant_id, endpoint_id, limit
        )

    async def get_lifecycle[R: LifecycleRecord](
        self, record_type: type[R], tenant_id: str, record_id: str
    ) -> R | None:
        return await self._read_run(record_type, tenant_id, record_id)

    async def list_discovery_rows(self, tenant_id: str, run_id: str) -> list[DiscoveryRow]:
        return await self._query_runs(
            DiscoveryRow, "modelDiscoveryRow", tenant_id, " AND c.runId = @runId",
            [{"name": "@runId", "value": run_id}],
        )

    async def list_proposal_contexts(
        self, tenant_id: str, endpoint_id: str
    ) -> list[SavedProposalContext]:
        return await self._query_runs(
            SavedProposalContext, "modelProposalContext", tenant_id, " AND c.endpointId = @id",
            [{"name": "@id", "value": endpoint_id}],
        )

    async def delete_lifecycle(
        self,
        tenant_id: str,
        endpoint_id: str,
        confirm: Callable[[], Awaitable[None]] | None = None,
    ) -> DeletedLists:
        # Another API worker may have saved records this client can't see yet. A write to the same
        # partition brings it up to date, so the query after it misses nothing saved before.
        marker = deterministic_id("discoveryRemoval", tenant_id, endpoint_id)
        await self._sync.upsert_item(
            {
                "id": marker,
                "tenantId": tenant_id,
                "endpointId": endpoint_id,
                "entityType": "modelDiscoveryRemoval",
            }
        )
        items = self._sync.query_items(
            query=(
                "SELECT c.id, c.entityType FROM c WHERE c.tenantId = @tenantId "
                "AND c.endpointId = @id AND ARRAY_CONTAINS(@types, c.entityType)"
            ),
            parameters=[
                {"name": "@tenantId", "value": tenant_id},
                {"name": "@id", "value": endpoint_id},
                {"name": "@types", "value": list(LIFECYCLE_ENTITY_TYPES)},
            ],
            partition_key=tenant_id,
        )
        # A record's ID comes from its registration, so these can't become a later one's.
        found = [item async for item in items]
        with suppress(exceptions.CosmosResourceNotFoundError):
            await self._sync.delete_item(item=marker, partition_key=tenant_id)
        if confirm is not None:
            await confirm()
        kinds: list[str] = []
        for record in found:
            try:
                await self._sync.delete_item(item=record["id"], partition_key=tenant_id)
            except exceptions.CosmosResourceNotFoundError:
                continue
            kinds.append(record["entityType"])
        return DeletedLists(kinds.count("modelDiscoveryRun"), kinds.count("modelProposalContext"))

    async def save_lifecycle(
        self, records: list[LifecycleRecord], audit: AuditEvent | None = None
    ) -> None:
        operations: list[BatchOperation] = [
            self._replace_operation(record) if record.etag is not None
            else ("create", (self._document(record),))
            for record in records
        ]
        message = "Model discovery changed; reload the saved evidence before continuing"
        if audit is not None:
            operations.append(("create", (self._document(audit),)))
            await self._execute_batch(operations, audit, message, source=self._sync)
            return
        try:
            await self._sync.execute_item_batch(
                batch_operations=operations, partition_key=records[0].tenant_id
            )
        except exceptions.CosmosBatchOperationError as exc:
            if exc.operation_responses[exc.error_index].get("statusCode") in {404, 409, 412}:
                raise ConflictError(message) from exc
            raise
