from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, TypeVar, cast

import structlog
from azure.core import MatchConditions
from azure.cosmos import exceptions
from azure.cosmos.aio import ContainerProxy, CosmosClient
from pydantic import BaseModel

from mosaic_api.domain import AuditEvent, Entity, Group, GroupMembership, Principal
from mosaic_api.errors import ConflictError
from mosaic_api.managed_cost_center_groups import require_unmanaged_group
from mosaic_api.repositories.base import LeaseFence, LeaseLostError
from mosaic_api.repositories.observation_writes import merge_observation

ModelT = TypeVar("ModelT", bound=BaseModel)
BatchOperation = tuple[str, tuple[Any, ...]] | tuple[str, tuple[Any, ...], dict[str, Any]]
logger = structlog.get_logger()
OBSERVATION_WRITE_ATTEMPTS = 3


@dataclass
class CosmosLeaseFence(LeaseFence):
    """The lease document and its version. A write replaces it, but only at that version.

    The lease shares a container and a partition with the records it guards, so one batch holds
    both. A release or a takeover changes the version, and then the whole batch fails.
    """

    lease: dict[str, Any]
    # The version changes with each write. Without one there's nothing to compare.
    etag: str | None

    def operation(self) -> BatchOperation:
        if not self.etag:
            raise LeaseLostError
        body = {key: value for key, value in self.lease.items() if not key.startswith("_")}
        return ("replace", (self.lease["id"], body), {"if_match_etag": self.etag})


def _cosmos_fence(fence: LeaseFence) -> CosmosLeaseFence:
    if not isinstance(fence, CosmosLeaseFence):
        raise TypeError("A Cosmos write needs the fence of a lease that's held in Cosmos")
    return fence


class CosmosRepositoryBase:
    """Shared Cosmos plumbing: document mapping, transactional batches, and the audit outbox."""

    def __init__(
        self,
        client: CosmosClient,
        database_name: str,
        desired_state_container: str,
        audit_events_container: str,
        *,
        owns_client: bool = True,
    ) -> None:
        self._client = client
        self._owns_client = owns_client
        database = client.get_database_client(database_name)
        self._desired: ContainerProxy = database.get_container_client(desired_state_container)
        self._audit: ContainerProxy = database.get_container_client(audit_events_container)

    async def ready(self) -> bool:
        try:
            await self._desired.read()
            await self._audit.read()
            await self._flush_audit_outbox()
        except exceptions.CosmosHttpResponseError:
            return False
        return True

    async def close(self) -> None:
        if self._owns_client:
            await self._client.close()

    @staticmethod
    def _document(model: BaseModel) -> dict[str, Any]:
        return model.model_dump(mode="json", by_alias=True, exclude={"etag"})

    @staticmethod
    def _model(model_type: type[ModelT], document: dict[str, Any]) -> ModelT:
        payload = dict(document)
        etag = payload.get("_etag")
        for key in tuple(payload):
            if key.startswith("_"):
                payload.pop(key)
        payload["etag"] = etag
        return model_type.model_validate(payload)

    async def _read(
        self,
        model_type: type[ModelT],
        tenant_id: str,
        item_id: str,
        entity_type: str | None = None,
    ) -> ModelT | None:
        """Read one record by ID. With ``entity_type``, another kind of record isn't found."""

        try:
            item = await self._desired.read_item(item=item_id, partition_key=tenant_id)
        except exceptions.CosmosResourceNotFoundError:
            return None
        if entity_type is not None and item.get("entityType") != entity_type:
            return None
        model = self._model(model_type, item)
        document_tenant_id = getattr(model, "tenant_id", None)
        return model if document_tenant_id == tenant_id else None

    async def _query(
        self,
        model_type: type[ModelT],
        tenant_id: str,
        entity_type: str,
        extra: str = "",
        parameters: list[dict[str, Any]] | None = None,
    ) -> list[ModelT]:
        query = "SELECT * FROM c WHERE c.tenantId = @tenantId AND c.entityType = @entityType"
        query += extra
        query_parameters = [
            {"name": "@tenantId", "value": tenant_id},
            {"name": "@entityType", "value": entity_type},
            *(parameters or []),
        ]
        items = self._desired.query_items(
            query=query,
            parameters=query_parameters,
            partition_key=tenant_id,
        )
        return [self._model(model_type, item) async for item in items]

    async def _project_audit_event(
        self, event: AuditEvent, *, source: ContainerProxy | None = None
    ) -> None:
        container = source if source is not None else self._desired
        try:
            await self._audit.create_item(self._document(event))
        except exceptions.CosmosResourceExistsError:
            pass
        try:
            await container.delete_item(item=event.id, partition_key=event.tenant_id)
        except exceptions.CosmosResourceNotFoundError:
            pass

    async def record_audit(self, event: AuditEvent) -> None:
        # The outbox write must succeed before the caller may disclose a credential. Projection
        # is independent: an unavailable audit container must not lose an already durable event.
        await self._desired.create_item(self._document(event))
        try:
            await self._project_audit_event(event)
        except exceptions.CosmosHttpResponseError:
            logger.exception(
                "audit_projection_deferred",
                audit_event_id=event.id,
                tenant_id=event.tenant_id,
            )

    async def _flush_audit_outbox(self, *, source: ContainerProxy | None = None) -> None:
        container = source if source is not None else self._desired
        items = container.query_items(
            query=(
                "SELECT * FROM c WHERE c.entityType = @entityType AND STARTSWITH(c.id, @prefix)"
            ),
            parameters=[
                {"name": "@entityType", "value": "auditEvent"},
                {"name": "@prefix", "value": "audit_"},
            ],
        )
        async for item in items:
            await self._project_audit_event(self._model(AuditEvent, item), source=source)

    def _replace_operation(self, model: BaseModel) -> BatchOperation:
        model_id = getattr(model, "id", None)
        if not isinstance(model_id, str):
            raise ValueError("A replace mutation requires a model ID")
        operation: BatchOperation = ("replace", (model_id, self._document(model)))
        etag = getattr(model, "etag", None)
        if isinstance(etag, str):
            operation = (*operation, {"if_match_etag": etag})
        return operation

    @staticmethod
    def _delete_operation(item_id: str, model: BaseModel | None) -> BatchOperation:
        operation: BatchOperation = ("delete", (item_id,))
        etag = getattr(model, "etag", None)
        if isinstance(etag, str):
            operation = (*operation, {"if_match_etag": etag})
        return operation

    async def _execute_batch(
        self,
        batch_operations: list[BatchOperation],
        audit_event: AuditEvent | Sequence[AuditEvent],
        conflict_message: str | None,
        *,
        source: ContainerProxy | None = None,
        fence: LeaseFence | None = None,
    ) -> list[dict[str, Any]]:
        container = source if source is not None else self._desired
        held = _cosmos_fence(fence) if fence is not None else None
        if held is not None:
            # Last, so a record that changed says so first. That needs a reload, not another try.
            batch_operations = [*batch_operations, held.operation()]
        audit_events = [audit_event] if isinstance(audit_event, AuditEvent) else list(audit_event)
        if not audit_events:
            raise ValueError("A transactional batch must carry at least one audit event")
        try:
            responses = await container.execute_item_batch(
                batch_operations=batch_operations,
                partition_key=audit_events[0].tenant_id,
            )
        except exceptions.CosmosBatchOperationError as exc:
            response = exc.operation_responses[exc.error_index]
            if (
                held is not None
                and exc.error_index == len(batch_operations) - 1
                and response.get("statusCode") in {404, 412}
            ):
                raise LeaseLostError from exc
            if response.get("statusCode") in {404, 409, 412} and conflict_message:
                raise ConflictError(conflict_message) from exc
            raise
        if held is not None:
            held.etag = responses[-1].get("eTag") if responses else None

        for event in audit_events:
            try:
                await self._project_audit_event(event, source=source)
            except exceptions.CosmosHttpResponseError:
                logger.exception(
                    "audit_projection_deferred",
                    audit_event_id=event.id,
                    tenant_id=event.tenant_id,
                )
        return responses

    async def _mutate(
        self,
        model: ModelT | None,
        item_id: str | None,
        audit_event: AuditEvent,
        operation: str,
        conflict_message: str | None = None,
    ) -> ModelT | None:
        audit_document = self._document(audit_event)
        if operation == "delete":
            if item_id is None:
                raise ValueError("A delete mutation requires an item ID")
            batch_operations: list[BatchOperation] = [
                self._delete_operation(item_id, model),
                ("create", (audit_document,)),
            ]
        else:
            if model is None:
                raise ValueError("A create or upsert mutation requires a model")
            document = self._document(model)
            if operation == "replace":
                entity_operation = self._replace_operation(model)
            else:
                entity_operation = (operation, (document,))
            batch_operations = [entity_operation, ("create", (audit_document,))]
        await self._execute_batch(batch_operations, audit_event, conflict_message)
        return model

    async def _save_version[EntityT: Entity](
        self, model: EntityT, audit_event: AuditEvent, conflict_message: str, fence: LeaseFence
    ) -> EntityT:
        """Create the record, or replace the version that was read, and say which version it is now.

        The version comes from the write itself. Reading again could find somebody else's.
        """

        responses = await self._execute_batch(
            [
                self._replace_operation(model)
                if model.etag
                else ("create", (self._document(model),)),
                ("create", (self._document(audit_event),)),
            ],
            audit_event,
            conflict_message,
            fence=fence,
        )
        etag = responses[0].get("eTag") if responses else None
        if not isinstance(etag, str) or not etag:
            raise ConflictError(
                "This was saved, but the store didn't say which version it is now. Reload before "
                "changing it again."
            )
        return model.model_copy(update={"etag": etag})

    async def _record_observation(
        self,
        model_type: type[ModelT],
        incoming: ModelT,
        authored_fields: frozenset[str],
        *,
        conflict_message: str,
    ) -> ModelT | None:
        """Conditionally merge observed fields without recreating deleted desired-state records."""

        incoming_entity = cast(Any, incoming)
        tenant_id = incoming_entity.tenant_id
        item_id = incoming_entity.id
        for _ in range(OBSERVATION_WRITE_ATTEMPTS):
            stored = await self._read(model_type, tenant_id, item_id)
            if stored is None:
                return None
            stored_entity = cast(Any, stored)
            merged = merge_observation(stored, incoming, authored_fields)
            try:
                await self._desired.replace_item(
                    item=item_id,
                    body=self._document(merged),
                    etag=stored_entity.etag,
                    match_condition=MatchConditions.IfNotModified,
                )
                return merged
            except exceptions.CosmosResourceNotFoundError:
                return None
            except exceptions.CosmosAccessConditionFailedError:
                continue
        raise ConflictError(conflict_message)


class CosmosDirectoryRepository(CosmosRepositoryBase):
    async def list_principals(self, tenant_id: str) -> list[Principal]:
        items = await self._query(Principal, tenant_id, "principal")
        return sorted(items, key=lambda item: (item.label or "", item.object_id))

    async def get_principal(self, tenant_id: str, principal_id: str) -> Principal | None:
        return await self._read(Principal, tenant_id, principal_id)

    async def find_principal_by_object_id(self, tenant_id: str, object_id: str) -> Principal | None:
        items = await self._query(
            Principal,
            tenant_id,
            "principal",
            " AND c.objectId = @objectId",
            [{"name": "@objectId", "value": object_id}],
        )
        return items[0] if items else None

    async def save_principal(self, principal: Principal, audit_event: AuditEvent) -> Principal:
        await self._mutate(
            principal,
            None,
            audit_event,
            "replace",
            conflict_message="The principal changed; reload it and try again",
        )
        return principal

    async def create_principal(self, principal: Principal, audit_event: AuditEvent) -> Principal:
        await self._mutate(
            principal,
            None,
            audit_event,
            "create",
            conflict_message="A principal with this Entra object ID already exists",
        )
        return principal

    async def delete_principal(self, principal: Principal, audit_event: AuditEvent) -> None:
        await self._mutate(
            principal,
            principal.id,
            audit_event,
            "delete",
            conflict_message="The principal changed; reload it and try again",
        )

    async def list_groups(self, tenant_id: str) -> list[Group]:
        items = await self._query(Group, tenant_id, "group")
        return sorted(items, key=lambda item: item.name.casefold())

    async def get_group(self, tenant_id: str, group_id: str) -> Group | None:
        return await self._read(Group, tenant_id, group_id)

    async def find_group_by_name(self, tenant_id: str, name: str) -> Group | None:
        items = await self._query(
            Group,
            tenant_id,
            "group",
            " AND LOWER(c.name) = @name",
            [{"name": "@name", "value": name.casefold()}],
        )
        return items[0] if items else None

    async def save_group(self, group: Group, audit_event: AuditEvent) -> Group:
        require_unmanaged_group(group)
        require_unmanaged_group(await self.get_group(group.tenant_id, group.id))
        await self._mutate(
            group,
            None,
            audit_event,
            "replace",
            conflict_message="The group changed; reload it and try again",
        )
        return group

    async def create_group(self, group: Group, audit_event: AuditEvent) -> Group:
        require_unmanaged_group(group)
        await self._mutate(
            group,
            None,
            audit_event,
            "create",
            conflict_message="A group with this name already exists",
        )
        return group

    async def delete_group(self, group: Group, audit_event: AuditEvent) -> None:
        require_unmanaged_group(group)
        require_unmanaged_group(await self.get_group(group.tenant_id, group.id))
        await self._mutate(
            group,
            group.id,
            audit_event,
            "delete",
            conflict_message="The group changed; reload it and try again",
        )

    async def list_memberships(
        self, tenant_id: str, *, group_id: str | None = None, principal_id: str | None = None
    ) -> list[GroupMembership]:
        extra = ""
        parameters: list[dict[str, Any]] = []
        if group_id:
            extra += " AND c.groupId = @groupId"
            parameters.append({"name": "@groupId", "value": group_id})
        if principal_id:
            extra += " AND c.principalId = @principalId"
            parameters.append({"name": "@principalId", "value": principal_id})
        return await self._query(GroupMembership, tenant_id, "groupMembership", extra, parameters)

    async def get_membership(
        self, tenant_id: str, group_id: str, principal_id: str
    ) -> GroupMembership | None:
        items = await self.list_memberships(tenant_id, group_id=group_id, principal_id=principal_id)
        return items[0] if items else None

    async def create_membership(
        self,
        membership: GroupMembership,
        group: Group,
        principal: Principal,
        audit_event: AuditEvent,
    ) -> GroupMembership:
        require_unmanaged_group(group)
        require_unmanaged_group(await self.get_group(membership.tenant_id, membership.group_id))
        await self._execute_batch(
            [
                self._replace_operation(group),
                self._replace_operation(principal),
                ("create", (self._document(membership),)),
                ("create", (self._document(audit_event),)),
            ],
            audit_event,
            conflict_message=(
                "The membership already exists or a referenced group or principal changed"
            ),
        )
        return membership

    async def delete_membership(self, membership: GroupMembership, audit_event: AuditEvent) -> None:
        require_unmanaged_group(await self.get_group(membership.tenant_id, membership.group_id))
        await self._mutate(
            membership,
            membership.id,
            audit_event,
            "delete",
            conflict_message="The membership changed; reload it and try again",
        )
