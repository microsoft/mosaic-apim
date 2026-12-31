"""Gateway registration, observation, and inventory synchronisation.

This service is read-only against Azure by construction. It registers a gateway, verifies MOSAIC's
access, and mirrors what it observes into Cosmos. API Management writes belong to
:mod:`mosaic_api.services.publishing`, which is the only place MOSAIC changes a gateway, and which
this service gates by refusing to move a gateway into ``manage`` mode on unverified write access.
"""

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from datetime import datetime
from typing import Any

import structlog

from mosaic_api.clouds import (
    AzureCloud,
    ConnectionValidator,
    known_azure_host_cloud,
    validate_resource_connection,
)
from mosaic_api.domain import (
    MCP_METADATA_API_NAME,
    ApimResourceId,
    AuditEvent,
    CapabilitySupport,
    CatalogEntryUpdate,
    CatalogVisibility,
    EntitlementResource,
    Gateway,
    GatewayCreate,
    GatewayInventorySummary,
    GatewayPolicyCapabilities,
    GatewayStatus,
    GatewaySuggestion,
    GatewaySyncRun,
    GatewaySyncStatus,
    GatewayUpdate,
    ImportRequest,
    ImportSelection,
    ManagementMode,
    McpPublication,
    McpServer,
    McpServerCandidate,
    McpServerCandidateList,
    ModelApi,
    ModelApiCandidate,
    ModelApiCandidateList,
    ModelApiCatalogUpdate,
    Publication,
    PublicationStatus,
    SelfHostedEvidence,
    SelfHostedEvidenceCreate,
    SelfHostedEvidenceSummary,
    SelfHostedGateway,
    SelfHostedGatewayCandidate,
    SelfHostedGatewayCreate,
    SelfHostedGone,
    SelfHostedGoneCreate,
    SelfHostedRetirement,
    deterministic_id,
    mcp_server_id,
    model_api_id,
    new_id,
    utc_now,
)
from mosaic_api.environments import azure_environment_tag
from mosaic_api.errors import ConflictError, DomainError, NotFoundError, ValidationError
from mosaic_api.integrations.apim import ApimClient, InventoryCollector, run_preflight
from mosaic_api.integrations.apim.policy_capabilities import assess_gateway_policy_capabilities
from mosaic_api.integrations.apim.policy_semantics import analyze_policy, summarize_facets
from mosaic_api.observed import (
    AiBackendKind,
    GatewayPolicyView,
    ObservedApi,
    ObservedApimGroup,
    ObservedApimUser,
    ObservedBackend,
    ObservedMcpServer,
    ObservedNamedValue,
    ObservedOperation,
    ObservedPolicyDocument,
    ObservedPolicyFragment,
    ObservedProduct,
    ObservedSubscription,
    PolicyScope,
    ScopedPolicyView,
)
from mosaic_api.repositories import (
    EntitlementRepository,
    EnvironmentRepository,
    GatewayRepository,
    ModelEndpointRepository,
)
from mosaic_api.services.api_kinds import (
    ApiKindsLease,
    api_kinds_lease,
    governed_kinds,
    refuse_other_kinds,
)
from mosaic_api.services.directory import Actor
from mosaic_api.services.environments import load_environment_catalog
from mosaic_api.services.model_access import (
    ENVIRONMENTS_SCOPE,
    gateway_mutation_scope,
    publication_lock,
    scope_lease,
)
from mosaic_api.services.policy_capabilities import resolve_resource_policy_capabilities
from mosaic_api.services.self_hosted import (
    GONE_QUIET_PERIOD,
    CallsCounted,
    CountedCalls,
    access_records,
    child_candidate,
    evidence_record,
    ingress_origin,
    publication_evidence,
    recorded_evidence,
    recording_gone,
    refuse_unless_shut,
    require_writable,
    retirement_publications,
    review_gone,
    runtime_publications,
)

logger = structlog.get_logger()

ClientFactory = Callable[[ApimResourceId], ApimClient]
IdentityResolver = Callable[[], Awaitable[str | None]]

STALE_RUN_MESSAGE = "The API restarted while this sync was running; its result is unknown."
BOOTSTRAP_ACTOR = "system:bootstrap"
BOOTSTRAP_TIMEOUT_SECONDS = 60.0
# How many records go at a time when a gateway is removed. Each batch has one write's time limit.
GATEWAY_REMOVAL_BATCH = 50


def _validate_environment_key(catalog_keys: set[str], value: str) -> None:
    if value not in catalog_keys:
        raise ValidationError(
            f"Environment {value!r} is not defined in Settings → Environments.",
            details={"reason": "unknownEnvironment", "environment": value},
        )


def _catalog_changes(request: CatalogEntryUpdate | ModelApiCatalogUpdate) -> dict[str, Any]:
    """Administrator-authored catalog fields to merge over a stored record.

    ``visibility`` is not nullable on the record, so an explicit null means "leave it alone"
    rather than a validation crash. ``summary`` is nullable and keeps its clear-on-null behaviour.
    """

    changes = request.model_dump(exclude_unset=True)
    if changes.get("visibility") is None:
        changes.pop("visibility", None)
    return changes


class GatewayService:
    def __init__(
        self,
        repository: GatewayRepository,
        *,
        client_factory: ClientFactory,
        principal_id: str | None = None,
        identity_resolver: IdentityResolver | None = None,
        bootstrap_resource_id: str | None = None,
        environment_repository: EnvironmentRepository | None = None,
        connection_validator: ConnectionValidator | None = None,
        endpoint_repository: ModelEndpointRepository | None = None,
        entitlement_repository: EntitlementRepository | None = None,
        counted_calls: CountedCalls | None = None,
        calls_counted: CallsCounted | None = None,
    ) -> None:
        self._repository = repository
        # None only in tests that count no usage from self-hosted gateways.
        self._counted_calls = counted_calls
        self._calls_counted = calls_counted
        # None only in tests that register no self-hosted model servers.
        self._endpoints = endpoint_repository
        # None only in tests that retire no gateway with an MCP server's grants on it.
        self._entitlements = entitlement_repository
        self._client_factory = client_factory
        self._connection_validator = connection_validator
        self._principal_id = principal_id
        self._identity_resolver = identity_resolver
        self._identity_resolved = principal_id is not None
        self._bootstrap_resource_id = bootstrap_resource_id
        # None only in tests that don't exercise environments; the built-in seeds apply then.
        self._environments = environment_repository
        self._active: set[str] = set()
        self._tasks: set[asyncio.Task[None]] = set()

    async def aclose(self) -> None:
        """Cancel and drain background work before the clients it uses are closed."""

        tasks = tuple(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        self._active.clear()

    async def _resolve_principal_id(self) -> str | None:
        if self._identity_resolved or self._identity_resolver is None:
            return self._principal_id
        self._identity_resolved = True
        try:
            self._principal_id = await self._identity_resolver()
        except Exception:
            logger.warning("gateway_identity_lookup_failed")
            self._principal_id = None
        return self._principal_id

    @staticmethod
    def _audit(
        actor: Actor, action: str, resource_id: str, resource_type: str = "gateway",
        details: dict[str, Any] | None = None,
    ) -> AuditEvent:
        return AuditEvent(
            id=new_id("audit"),
            tenant_id=actor.tenant_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            actor_object_id=actor.object_id,
            details=details or {},
        )

    async def list_gateways(self, actor: Actor) -> list[Gateway]:
        return await self._repository.list_gateways(actor.tenant_id)

    async def get_gateway(self, actor: Actor, gateway_id: str) -> Gateway:
        gateway = await self._repository.get_gateway(actor.tenant_id, gateway_id)
        if not gateway:
            raise NotFoundError("Gateway was not found", details={"id": gateway_id})
        return gateway

    async def self_hosted_gateways(
        self, actor: Actor, gateway_id: str
    ) -> list[SelfHostedGateway]:
        await self.get_gateway(actor, gateway_id)
        return await self._repository.list_self_hosted_gateways(actor.tenant_id, gateway_id)

    async def self_hosted_candidates(
        self, actor: Actor, gateway_id: str
    ) -> list[SelfHostedGatewayCandidate]:
        gateway = await self.get_gateway(actor, gateway_id)
        client = self._client_factory(gateway.arm_resource())
        return [child_candidate(gateway, row) for row in await client.list_self_hosted_gateways()]

    async def register_self_hosted(
        self, actor: Actor, gateway_id: str, payload: SelfHostedGatewayCreate
    ) -> SelfHostedGateway:
        origin = ingress_origin(payload.ingress_origin)
        if payload.gateway_name.casefold() == "managed":
            raise ValidationError("Select an existing self-hosted gateway, not Azure-managed.")
        async with publication_lock(
            self._repository, actor.tenant_id, gateway_mutation_scope(gateway_id)
        ):
            gateway = await self.get_gateway(actor, gateway_id)
            if origin == str(gateway.capabilities.gateway_url).rstrip("/").lower():
                raise ValidationError("Use local ingress, not the parent Azure-managed ingress.")
            client = self._client_factory(gateway.arm_resource())
            live = await client.get_self_hosted_gateway(payload.gateway_name)
            if live is None:
                raise NotFoundError("The self-hosted gateway was not found on this APIM service.")
            child = child_candidate(gateway, live, expected_name=payload.gateway_name)
            runtime = SelfHostedGateway(
                id=deterministic_id("runtime", actor.tenant_id, gateway_id,
                                    child.gateway_name.casefold()),
                tenant_id=actor.tenant_id,
                parent_gateway_id=gateway_id,
                parent_resource_id=gateway.arm_resource().canonical,
                gateway_name=child.gateway_name,
                ingress_origin=origin,
                image_version=payload.image_version,
                image_digest=payload.image_digest,
            )
            return await self._repository.create_self_hosted_gateway(
                runtime, self._audit(actor, "gateway.runtimeRegistered", gateway_id)
            )

    async def remove_self_hosted(self, actor: Actor, gateway_id: str, runtime_id: str) -> None:
        async with publication_lock(
            self._repository, actor.tenant_id, gateway_mutation_scope(gateway_id)
        ):
            await self.get_gateway(actor, gateway_id)
            record = await self._repository.get_self_hosted_gateway(actor.tenant_id, runtime_id)
            if record is None or record.parent_gateway_id != gateway_id:
                raise NotFoundError("The self-hosted gateway was not found on this APIM service.")
            publications = await self._repository.list_publications(
                actor.tenant_id, gateway_id=gateway_id
            )
            mcp_publications = await self._repository.list_mcp_publications(
                actor.tenant_id, gateway_id=gateway_id
            )
            choices = [
                *(item.runtime_target for item in publications),
                *(item.runtime_target for item in mcp_publications),
            ]
            if any(
                choice is not None and choice.runtime_id == runtime_id for choice in choices
            ):
                raise ConflictError(
                    "A publication selects this gateway. Unpublish it and remove its "
                    "saved publication before forgetting this runtime."
                )
            approved = await self._approved_model_servers(actor, runtime_id)
            if approved:
                # Registering this gateway again gives it the same ID, so an approval left behind
                # would come back to life without anyone approving it.
                raise ConflictError(
                    f"{', '.join(approved)} {'is' if len(approved) == 1 else 'are'} "
                    "approved for this gateway only. Remove "
                    f"{'that endpoint' if len(approved) == 1 else 'those endpoints'} first.",
                    details={"reason": "privateHostApproved"},
                )
            if record.mcp_discovery_link is not None:
                await self._refuse_a_leftover_sign_in_link(actor, record)
            await self._repository.delete_self_hosted_gateway(
                record, self._audit(actor, "gateway.runtimeRemoved", gateway_id)
            )

    async def _refuse_a_leftover_sign_in_link(
        self, actor: Actor, runtime: SelfHostedGateway
    ) -> None:
        """Refuse to forget a gateway while a link MOSAIC made is still on it.

        The last MCP server unpublished takes the link along. If it was kept, because something else
        used that API at the time, no publication is left that could. It's gone once somebody
        detaches it, or the gateway or the whole service was deleted.
        """

        gateway = await self.get_gateway(actor, runtime.parent_gateway_id)
        client = self._client_factory(gateway.arm_resource())
        if await client.get_gateway_api(runtime.gateway_name, MCP_METADATA_API_NAME) is not None:
            raise ConflictError(
                f"MOSAIC's sign-in API for MCP servers, {MCP_METADATA_API_NAME}, is still attached "
                "to this gateway, and nothing published here uses it. Detach it from the gateway "
                "in the Azure portal, then try again.",
                details={"reason": "mcpSignInAttached", "api": MCP_METADATA_API_NAME},
            )

    async def _grants(
        self, actor: Actor, publications: list[Publication | McpPublication]
    ) -> dict[str, int]:
        """How many grants each MCP publication's server has, disabled ones too."""

        if self._entitlements is None:
            return {}
        return {
            item.id: len(await self._entitlements.list_entitlements(
                actor.tenant_id, resource_id=item.mcp_server_id
            ))
            for item in publications if isinstance(item, McpPublication)
        }

    async def _approved_model_servers(self, actor: Actor, runtime_id: str) -> list[str]:
        """The model servers an administrator approved for this self-hosted gateway only."""

        if self._endpoints is None:
            return []
        return sorted(
            endpoint.name for endpoint in await self._endpoints.list_endpoints(actor.tenant_id)
            if endpoint.self_hosted is not None and endpoint.self_hosted.runtime_id == runtime_id
        )

    async def _registered_runtime(
        self, actor: Actor, gateway_id: str, runtime_id: str
    ) -> SelfHostedGateway:
        await self.get_gateway(actor, gateway_id)
        runtime = await self._repository.get_self_hosted_gateway(actor.tenant_id, runtime_id)
        if runtime is None or runtime.parent_gateway_id != gateway_id:
            raise NotFoundError("The self-hosted gateway was not found on this APIM service.")
        return runtime

    async def mark_self_hosted_gone(
        self, actor: Actor, gateway_id: str, runtime_id: str, payload: SelfHostedGoneCreate
    ) -> SelfHostedGateway:
        """Record that a self-hosted gateway no longer exists. See ADR 0053.

        It writes nothing to API Management. It lets an interrupted run be recovered, and what's
        published there be removed after a quiet day, without a proof run nothing is left to make.
        """

        async with publication_lock(
            self._repository, actor.tenant_id, gateway_mutation_scope(gateway_id)
        ):
            runtime = await self._registered_runtime(actor, gateway_id, runtime_id)
            if runtime.gone is not None:
                raise ConflictError(
                    "This gateway is already reported as gone.",
                    details={
                        "reason": "goneAlreadyReported",
                        "declaredAt": runtime.gone.declared_at.isoformat(),
                    },
                )
            if payload.gateway_name != runtime.gateway_name:
                raise ValidationError("Type the gateway's name exactly as it's shown.")
            gateway = await self.get_gateway(actor, gateway_id)
            client = self._client_factory(gateway.arm_resource())
            present = await client.get_self_hosted_gateway(runtime.gateway_name) is not None
            if present and not payload.no_instance_in_portal:
                raise ValidationError(
                    "API Management still has this gateway. Check that the Azure portal shows no "
                    "connected instance of it, and say so, before you report it as gone."
                )
            before = await access_records(self._repository, runtime)
            now = utc_now()
            review = await review_gone(self._repository, client, self._counted_calls, runtime, now)
            refuse_unless_shut(review)
            gone = SelfHostedGone(
                cause=payload.cause,
                statements=[
                    "noCopyRunning", *(["noInstanceInPortal"] if present else []),
                ],
                declared_by=actor.object_id, declared_at=now, gateway_in_apim=present,
            )
            reported = runtime.model_copy(update={"gone": gone})
            proof, call = review.last_proof_run, review.last_counted_call
            audit = self._audit(actor, "gateway.runtimeMarkedGone", runtime.id, details={
                "gatewayName": runtime.gateway_name,
                "cause": gone.cause,
                "statements": gone.statements,
                "gatewayInApim": present,
                "publications": [
                    {
                        "publicationId": wait.publication.id, "state": wait.state,
                        "since": wait.since.isoformat() if wait.since else None,
                    }
                    for wait in review.waits
                ],
                "lastProofRunAt": proof.isoformat() if proof else None,
                "callsCounted": (
                    self._calls_counted is not None and await self._calls_counted(runtime)
                ),
                "lastCountedCallAt": call.isoformat() if call else None,
                "quietHours": int(GONE_QUIET_PERIOD.total_seconds() // 3600),
            })
            async with recording_gone(self._repository, runtime, before):
                await self._repository.save_self_hosted_gateway(reported, audit)
            return reported

    async def withdraw_self_hosted_gone(
        self, actor: Actor, gateway_id: str, runtime_id: str
    ) -> None:
        """End a report that a self-hosted gateway is gone. A new one counts from its own time."""

        async with publication_lock(
            self._repository, actor.tenant_id, gateway_mutation_scope(gateway_id)
        ):
            runtime = await self._registered_runtime(actor, gateway_id, runtime_id)
            if runtime.gone is None:
                raise ConflictError(
                    "This gateway hasn't been reported as gone.",
                    details={"reason": "goneNotReported"},
                )
            await self._repository.save_self_hosted_gateway(
                runtime.model_copy(update={"gone": None}),
                self._audit(actor, "gateway.runtimeGoneWithdrawn", runtime.id, details={
                    "gatewayName": runtime.gateway_name,
                    "declaredBy": runtime.gone.declared_by,
                    "declaredAt": runtime.gone.declared_at.isoformat(),
                }),
            )

    async def self_hosted_retirement(
        self, actor: Actor, gateway_id: str, runtime_id: str
    ) -> SelfHostedRetirement:
        """How far a self-hosted gateway is from being forgotten. It changes nothing.

        It asks Azure only while something is on the gateway. Once nothing is, its service may be
        gone too, or MOSAIC may have lost its access, and the gateway can still be forgotten.
        """

        runtime = await self._registered_runtime(actor, gateway_id, runtime_id)
        gateway = await self.get_gateway(actor, gateway_id)
        gone = runtime.gone
        shown = SelfHostedRetirement(
            runtime_id=runtime.id, gone=gone, publications=[],
            quiet_hours=int(GONE_QUIET_PERIOD.total_seconds() // 3600),
            calls_counted=self._calls_counted is not None and await self._calls_counted(runtime),
            approved_model_servers=await self._approved_model_servers(actor, runtime_id),
            mcp_sign_in_attached=runtime.mcp_discovery_link is not None,
        )
        held = await runtime_publications(self._repository, runtime)
        if not held:
            return shown
        try:
            require_writable(gateway)
        except ConflictError as error:
            shown.read_only = error.message
        client = self._client_factory(gateway.arm_resource())
        review = await review_gone(
            self._repository, client, self._counted_calls, runtime,
            gone.declared_at if gone else utc_now(),
        )
        publications = await retirement_publications(
            self._repository, recorded_evidence(self._repository), self._counted_calls, client,
            runtime, review, grants=await self._grants(actor, held), read_only=shown.read_only,
        )
        waiting = [item for item in publications if item.state != "notPublished"]
        # An unpublish that removed everything can still be unfinished. Nothing waits for that one.
        counted = {wait.publication.id for wait in review.waits}
        starts = [item.since for item in waiting if item.publication_id in counted]
        started = bool(starts) and all(starts)
        in_apim = None
        if waiting:
            try:
                in_apim = await client.get_self_hosted_gateway(runtime.gateway_name) is not None
            except DomainError:
                # Without one that waits, only MOSAIC's own record is left, so the rest can still be
                # shown. Making a report looks for itself, and is refused if it can't.
                if starts:
                    raise
        return shown.model_copy(update={
            "publications": publications,
            "voided": review.voided if gone else None,
            "gateway_in_apim": in_apim,
            "ready_at": (
                review.quiet_since + GONE_QUIET_PERIOD if started and review.quiet_since else None
            ),
            "last_proof_run_at": review.last_proof_run,
            "last_counted_call_at": review.last_counted_call,
        })

    async def self_hosted_evidence(
        self, actor: Actor, gateway_id: str, runtime_id: str
    ) -> SelfHostedEvidenceSummary:
        """Where each publication on a runtime stands, and its most recent proof runs."""

        runtime = await self._registered_runtime(actor, gateway_id, runtime_id)
        reader = recorded_evidence(self._repository)
        records = await self._repository.list_self_hosted_evidence(
            actor.tenant_id, runtime_id=runtime.id
        )
        return SelfHostedEvidenceSummary(
            runtime_id=runtime.id,
            publications=[
                await publication_evidence(reader, item)
                for item in await runtime_publications(self._repository, runtime)
            ],
            records=records[::-1][:50],
        )

    async def record_self_hosted_evidence(
        self, actor: Actor, gateway_id: str, runtime_id: str, payload: SelfHostedEvidenceCreate
    ) -> SelfHostedEvidence:
        """Record what a proof run measured. It writes nothing to API Management."""

        runtime = await self._registered_runtime(actor, gateway_id, runtime_id)
        publication = next(
            (item for item in await runtime_publications(self._repository, runtime)
             if item.id == payload.publication_id), None,
        )
        if publication is None:
            raise NotFoundError("The publication isn't on this self-hosted gateway.")
        record = await evidence_record(
            self._repository, runtime, publication, payload, actor.object_id
        )
        return await self._repository.add_self_hosted_evidence(
            record, self._audit(actor, "gateway.runtimeEvidenceRecorded", runtime.id)
        )

    async def register(self, actor: Actor, request: GatewayCreate) -> Gateway:
        if request.azure_connection_id is not None or request.azure_cloud != "commercial":
            async with scope_lease(self._repository, actor.tenant_id, "azure-connections"):
                return await self._register(actor, request)
        return await self._register(actor, request)

    async def _register(self, actor: Actor, request: GatewayCreate) -> Gateway:
        await validate_resource_connection(
            self._connection_validator, actor.tenant_id,
            request.azure_connection_id, request.azure_cloud,
        )
        resource = ApimResourceId.parse(
            request.azure_resource_id, azure_cloud=request.azure_cloud,
            azure_connection_id=request.azure_connection_id,
        )
        existing = await self._repository.find_gateway_by_resource_id(
            actor.tenant_id, resource.canonical, azure_cloud=resource.azure_cloud
        )
        if existing:
            raise ConflictError(
                "This API Management service is already registered with MOSAIC",
                details={"id": existing.id, "name": existing.name},
            )

        gateway = Gateway(
            id=deterministic_id("gateway", actor.tenant_id, resource.dedupe_key),
            tenant_id=actor.tenant_id,
            name=(request.name or resource.service_name).strip(),
            provider=request.provider,
            azure_resource_id=resource.canonical,
            azure_cloud=resource.azure_cloud,
            azure_connection_id=resource.azure_connection_id,
            subscription_id=resource.subscription_id,
            resource_group=resource.resource_group,
            service_name=resource.service_name,
            environment_label=request.environment_label,
        )
        gateway = await self._apply_preflight(gateway)
        if request.environment is None:
            return await self._repository.create_gateway(
                gateway, self._audit(actor, "gateway.registered", gateway.id)
            )
        async with scope_lease(self._repository, actor.tenant_id, ENVIRONMENTS_SCOPE):
            catalog = await load_environment_catalog(self._environments, actor.tenant_id)
            _validate_environment_key(
                {environment.key for environment in catalog.environments}, request.environment
            )
            gateway = gateway.model_copy(update={"environment": request.environment})
            return await self._repository.create_gateway(
                gateway, self._audit(actor, "gateway.registered", gateway.id)
            )

    async def update(self, actor: Actor, gateway_id: str, request: GatewayUpdate) -> Gateway:
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(
                publication_lock(
                    self._repository, actor.tenant_id, gateway_mutation_scope(gateway_id)
                )
            )
            for publication in await self._repository.list_publications(
                actor.tenant_id, gateway_id=gateway_id
            ):
                await stack.enter_async_context(
                    publication_lock(self._repository, actor.tenant_id, publication.id)
                )
            for mcp_publication in await self._repository.list_mcp_publications(
                actor.tenant_id, gateway_id=gateway_id
            ):
                await stack.enter_async_context(
                    publication_lock(self._repository, actor.tenant_id, mcp_publication.id)
                )
            for pool in await self._repository.list_model_pools(
                actor.tenant_id, gateway_id=gateway_id
            ):
                await stack.enter_async_context(
                    publication_lock(self._repository, actor.tenant_id, pool.id)
                )
            return await self._update(actor, gateway_id, request)

    async def _update(self, actor: Actor, gateway_id: str, request: GatewayUpdate) -> Gateway:
        gateway = await self.get_gateway(actor, gateway_id)
        changes = request.model_dump(exclude_unset=True, by_alias=False)
        mode = changes.get("management_mode")
        # Two independent conditions gate every APIM write: the administrator's recorded intent,
        # and Azure's permission model. Neither substitutes for the other, so a gateway cannot be
        # moved into manage mode on the strength of a role assignment MOSAIC has not confirmed.
        if mode is not None and mode != ManagementMode.OBSERVE and not gateway.access.can_write:
            raise ValidationError(
                "MOSAIC cannot write to this gateway yet, so it cannot be managed. Grant the "
                "role shown on the gateway and re-run the access check first.",
                details={
                    "managementMode": str(mode),
                    "missingActions": gateway.access.missing_actions,
                },
            )
        if "name" in changes and changes["name"] is not None:
            changes["name"] = str(changes["name"]).strip()
        updated = Gateway.model_validate(
            {
                **gateway.model_dump(by_alias=False),
                **changes,
                "etag": gateway.etag,
                "updated_at": utc_now(),
            }
        )
        return await self._repository.save_gateway(
            updated, self._audit(actor, "gateway.updated", updated.id)
        )

    async def delete(self, actor: Actor, gateway_id: str) -> None:
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(
                publication_lock(
                    self._repository, actor.tenant_id, gateway_mutation_scope(gateway_id)
                )
            )
            for publication in await self._repository.list_publications(
                actor.tenant_id, gateway_id=gateway_id
            ):
                await stack.enter_async_context(
                    publication_lock(self._repository, actor.tenant_id, publication.id)
                )
            for mcp_publication in await self._repository.list_mcp_publications(
                actor.tenant_id, gateway_id=gateway_id
            ):
                await stack.enter_async_context(
                    publication_lock(self._repository, actor.tenant_id, mcp_publication.id)
                )
            for pool in await self._repository.list_model_pools(
                actor.tenant_id, gateway_id=gateway_id
            ):
                await stack.enter_async_context(
                    publication_lock(self._repository, actor.tenant_id, pool.id)
                )
            await self._delete(actor, gateway_id)

    async def _delete(self, actor: Actor, gateway_id: str) -> None:
        gateway = await self.get_gateway(actor, gateway_id)
        if await self._repository.list_self_hosted_gateways(actor.tenant_id, gateway_id):
            raise ConflictError("Remove this service's registered self-hosted runtimes first.")
        # Forgetting a gateway MOSAIC published into would strand real API Management resources
        # with nothing left that knows it owns them. Removing them is a decision an administrator
        # has to make explicitly, so it is asked for rather than assumed either way.
        published = [
            item
            for item in await self._repository.list_publications(
                actor.tenant_id, gateway_id=gateway_id
            )
            if item.created_resources()
            or item.status == PublicationStatus.APPLYING
            or item.access_state in {"applying", "unknown"}
        ]
        if published:
            raise ConflictError(
                "MOSAIC published models into this gateway. Unpublish them first, so their API "
                "Management resources are removed rather than orphaned.",
                details={"publications": [item.display_name for item in published]},
            )
        mcp_published = [
            item
            for item in await self._repository.list_mcp_publications(
                actor.tenant_id, gateway_id=gateway_id
            )
            if item.created_resources()
            or item.status == PublicationStatus.APPLYING
            or item.access_state in {"applying", "unknown"}
        ]
        if mcp_published:
            raise ConflictError(
                "MOSAIC published MCP servers into this gateway. Unpublish them first, so their "
                "API Management resources are removed rather than orphaned.",
                details={"publications": [item.display_name for item in mcp_published]},
            )
        pools = [
            item
            for item in await self._repository.list_model_pools(
                actor.tenant_id, gateway_id=gateway_id
            )
            if item.may_own_gateway_state()
        ]
        if pools:
            raise ConflictError(
                "MOSAIC published model pools into this gateway. Unpublish them first, so their "
                "API Management resources are removed rather than orphaned.",
                details={"modelPools": [item.display_name for item in pools]},
            )
        # Adopting and importing hold this too, so none can record an API of a removed gateway. It
        # comes before anything is deleted, so a refusal leaves the gateway as it was.
        async with api_kinds_lease(self._repository, actor.tenant_id, gateway.id) as lease:
            await self._remove_records(actor, gateway, lease)

    async def _remove_records(self, actor: Actor, gateway: Gateway, lease: ApiKindsLease) -> None:
        """Delete everything recorded about a gateway, and the gateway itself last.

        A gateway can have thousands of records, so they go in batches that each fit one leased
        write. While the gateway's own record is there, removing it again picks up where this
        stopped.
        """

        started = False
        try:
            while True:
                async with lease.write():
                    started = True
                    if not await self._repository.delete_gateway_records(
                        actor.tenant_id, gateway.id, limit=GATEWAY_REMOVAL_BATCH
                    ):
                        break
            async with lease.write():
                await self._repository.delete_gateway(
                    await self.get_gateway(actor, gateway.id),
                    self._audit(actor, "gateway.removed", gateway.id),
                )
        except Exception as error:
            if not started:
                raise
            logger.warning(
                "gateway_removal_unfinished",
                gateway_id=gateway.id,
                error_type=type(error).__name__,
                exc_info=not isinstance(error, ConflictError),
            )
            raise ConflictError(
                f"MOSAIC stopped before it finished removing {gateway.name}. Some of what it "
                "recorded about the gateway may be gone. Remove it again to finish.",
                details={"reason": "removalUnfinished", "gatewayId": gateway.id},
            ) from error

    async def preflight(self, actor: Actor, gateway_id: str) -> Gateway:
        gateway = await self.get_gateway(actor, gateway_id)
        checked = await self._apply_preflight(gateway)
        recorded = await self._repository.record_gateway_state(checked)
        if recorded is None:
            raise NotFoundError("Gateway was not found", details={"id": gateway_id})
        return recorded

    async def policy_capabilities(
        self,
        actor: Actor,
        gateway_id: str,
        resource: EntitlementResource | None = None,
        *,
        endpoints: ModelEndpointRepository | None = None,
    ) -> GatewayPolicyCapabilities:
        gateway = await self.get_gateway(actor, gateway_id)
        if resource is not None:
            return await resolve_resource_policy_capabilities(
                self._repository, endpoints, actor.tenant_id, resource, gateway=gateway
            )
        return assess_gateway_policy_capabilities(
            gateway.id, gateway.capabilities.sku_name, observed_at=gateway.access.checked_at
        )

    async def _apply_preflight(self, gateway: Gateway) -> Gateway:
        resource = gateway.arm_resource()
        client = self._client_factory(resource)
        principal_id = (
            await client._arm.caller_object_id()
            if resource.azure_connection_id is not None or resource.azure_cloud != "commercial"
            else await self._resolve_principal_id()
        )
        result = await run_preflight(client, principal_id=principal_id)
        if result.capabilities.gateway_url is not None:
            detected_cloud = known_azure_host_cloud(str(result.capabilities.gateway_url))
            if detected_cloud is not None and detected_cloud != gateway.azure_cloud:
                raise ValidationError(
                    "Azure returned a gateway hostname belonging to a different Azure cloud."
                )
        capabilities = result.capabilities
        # Preflight reads the service resource, not its contents, so it cannot re-derive
        # capabilities that only a sync can establish. Carry those forward instead of resetting
        # them to unknown on every access check.
        carried: dict[str, CapabilitySupport] = {}
        if gateway.capabilities.ai_gateway_policies == CapabilitySupport.AVAILABLE:
            carried["ai_gateway_policies"] = CapabilitySupport.AVAILABLE
        if gateway.capabilities.mcp_servers != CapabilitySupport.UNKNOWN:
            carried["mcp_servers"] = gateway.capabilities.mcp_servers
        if carried:
            capabilities = capabilities.model_copy(update=carried)
        return gateway.model_copy(
            update={
                "access": result.access,
                "capabilities": capabilities,
                # A failed read leaves the tag as last seen rather than claiming it was removed.
                "azure_environment_tag": (
                    azure_environment_tag(result.tags)
                    if result.tags is not None
                    else gateway.azure_environment_tag
                ),
                "status": result.status,
                "updated_at": utc_now(),
            }
        )

    async def start_sync(self, actor: Actor, gateway_id: str) -> GatewaySyncRun:
        gateway = await self.get_gateway(actor, gateway_id)
        if not gateway.access.can_read:
            raise ConflictError(
                "MOSAIC cannot read this gateway yet. Grant it access and re-run the check.",
                details={"status": str(gateway.status)},
            )
        # Claim the gateway synchronously. An asyncio.Lock cannot guard admission here because the
        # run has to be persisted before the task starts, and that await lets a second request slip
        # between checking the lock and acquiring it.
        if gateway_id in self._active:
            raise ConflictError(
                "A sync is already running for this gateway",
                details={"gatewayId": gateway_id},
            )
        self._active.add(gateway_id)
        run = GatewaySyncRun(
            id=new_id("syncrun"),
            tenant_id=actor.tenant_id,
            gateway_id=gateway_id,
            actor_object_id=actor.object_id,
        )
        try:
            await self._repository.save_sync_run(run)
        except Exception:
            self._active.discard(gateway_id)
            raise
        task = asyncio.create_task(self._run_sync(gateway, run))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return run

    async def sync_now(self, actor: Actor, gateway_id: str) -> GatewaySyncRun:
        """Run a sync to completion. Used by tests and bootstrap, not by request handlers."""

        run = await self.start_sync(actor, gateway_id)
        await asyncio.gather(*tuple(self._tasks), return_exceptions=True)
        completed = await self._repository.get_sync_run(actor.tenant_id, run.id)
        return completed or run

    async def _run_sync(self, gateway: Gateway, run: GatewaySyncRun) -> None:
        started = utc_now()
        try:
            await self._collect_and_persist(gateway, run, started)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            logger.exception("gateway_sync_failed", gateway_id=gateway.id)
            await self._record_failure(gateway, run, started, str(error))
        finally:
            self._active.discard(gateway.id)

    async def _collect_and_persist(
        self, gateway: Gateway, run: GatewaySyncRun, started: datetime
    ) -> None:
        resource = gateway.arm_resource()
        client = self._client_factory(resource)
        collector = InventoryCollector(client, tenant_id=gateway.tenant_id, gateway_id=gateway.id)
        snapshot = await collector.collect()

        # Re-read rather than writing back the copy captured when the sync started. An administrator
        # may have removed or edited the gateway while ARM was being read, and an unconditional
        # upsert of the stale document would resurrect it or silently revert their change.
        current = await self._repository.get_gateway(gateway.tenant_id, gateway.id)
        if current is None:
            logger.info("gateway_sync_discarded", gateway_id=gateway.id, reason="removed")
            return

        removed = await self._repository.replace_observed(
            gateway.tenant_id,
            gateway.id,
            snapshot.entities(),
            snapshot.snapshot_id,
            snapshot.incomplete_types,
        )
        summary = snapshot.summary()
        status = GatewaySyncStatus.PARTIAL if snapshot.errors else GatewaySyncStatus.SUCCEEDED
        await self._finish_run(
            run, status, started, errors=snapshot.errors, counts=summary, removed=removed
        )
        capabilities = current.capabilities.model_copy(
            update={
                "ai_gateway_policies": (
                    CapabilitySupport.AVAILABLE
                    if snapshot.ai_policy_observed
                    else current.capabilities.ai_gateway_policies
                ),
                # Unlike AI policy, an MCP answer is authoritative in both directions: the service
                # either implements the preview contract or it does not. Only an inconclusive read
                # leaves the previous value in place.
                "mcp_servers": (
                    current.capabilities.mcp_servers
                    if snapshot.mcp_support == CapabilitySupport.UNKNOWN
                    else snapshot.mcp_support
                ),
            }
        )
        await self._repository.record_gateway_state(
            current.model_copy(
                update={
                    "inventory": summary,
                    "capabilities": capabilities,
                    "last_synced_at": utc_now(),
                    "last_sync_error": "; ".join(snapshot.errors) or None,
                    "status": (
                        GatewayStatus.DEGRADED if snapshot.errors else GatewayStatus.CONNECTED
                    ),
                    "updated_at": utc_now(),
                }
            )
        )

    async def _record_failure(
        self, gateway: Gateway, run: GatewaySyncRun, started: datetime, reason: str
    ) -> None:
        """Best-effort bookkeeping for a failed sync; must never raise back into the task."""

        try:
            await self._finish_run(run, GatewaySyncStatus.FAILED, started, errors=[reason])
            current = await self._repository.get_gateway(gateway.tenant_id, gateway.id)
            if current is None:
                return
            await self._repository.record_gateway_state(
                current.model_copy(
                    update={
                        "status": GatewayStatus.DEGRADED,
                        "last_sync_error": reason,
                        "updated_at": utc_now(),
                    }
                )
            )
        except Exception:
            logger.exception("gateway_sync_failure_not_recorded", gateway_id=gateway.id)

    async def _finish_run(
        self,
        run: GatewaySyncRun,
        status: GatewaySyncStatus,
        started: datetime,
        *,
        errors: list[str],
        counts: GatewayInventorySummary | None = None,
        removed: int = 0,
    ) -> None:
        completed = utc_now()
        await self._repository.save_sync_run(
            run.model_copy(
                update={
                    "status": status,
                    "completed_at": completed,
                    "duration_ms": int((completed - started).total_seconds() * 1000),
                    "counts": counts or GatewayInventorySummary(),
                    "removed": removed,
                    "errors": errors,
                    "updated_at": completed,
                }
            )
        )

    async def get_sync_run(
        self, actor: Actor, run_id: str, *, gateway_id: str | None = None
    ) -> GatewaySyncRun:
        run = await self._repository.get_sync_run(actor.tenant_id, run_id)
        if not run or (gateway_id is not None and run.gateway_id != gateway_id):
            raise NotFoundError("Sync run was not found", details={"id": run_id})
        return run

    async def list_sync_runs(self, actor: Actor, gateway_id: str) -> list[GatewaySyncRun]:
        await self.get_gateway(actor, gateway_id)
        return await self._repository.list_sync_runs(actor.tenant_id, gateway_id)

    async def reap_stale_sync_runs(self, tenant_id: str) -> int:
        """Mark runs orphaned by a restart as failed instead of leaving them pending forever."""

        stale = await self._repository.list_unfinished_sync_runs(tenant_id)
        active = set(self._active)
        reaped = 0
        for run in stale:
            if run.gateway_id in active:
                continue
            completed = utc_now()
            await self._repository.save_sync_run(
                run.model_copy(
                    update={
                        "status": GatewaySyncStatus.FAILED,
                        "completed_at": completed,
                        "errors": [*run.errors, STALE_RUN_MESSAGE],
                        "updated_at": completed,
                    }
                )
            )
            reaped += 1
        return reaped

    async def list_apis(self, actor: Actor, gateway_id: str) -> list[ObservedApi]:
        await self.get_gateway(actor, gateway_id)
        items = await self._repository.list_observed(
            ObservedApi, actor.tenant_id, gateway_id, "observedApi"
        )
        return sorted(items, key=lambda item: item.display_name.casefold())

    async def list_operations(
        self, actor: Actor, gateway_id: str, api_name: str | None = None
    ) -> list[ObservedOperation]:
        await self.get_gateway(actor, gateway_id)
        items = await self._repository.list_observed(
            ObservedOperation, actor.tenant_id, gateway_id, "observedOperation"
        )
        if api_name:
            items = [item for item in items if item.api_name == api_name]
        return sorted(items, key=lambda item: (item.api_name, item.url_template, item.method))

    async def list_observed_mcp_servers(
        self, actor: Actor, gateway_id: str
    ) -> list[ObservedMcpServer]:
        await self.get_gateway(actor, gateway_id)
        items = await self._repository.list_observed(
            ObservedMcpServer, actor.tenant_id, gateway_id, "observedMcpServer"
        )
        return sorted(items, key=lambda item: item.display_name.casefold())

    async def list_products(self, actor: Actor, gateway_id: str) -> list[ObservedProduct]:
        await self.get_gateway(actor, gateway_id)
        items = await self._repository.list_observed(
            ObservedProduct, actor.tenant_id, gateway_id, "observedProduct"
        )
        return sorted(items, key=lambda item: item.display_name.casefold())

    async def list_subscriptions(
        self, actor: Actor, gateway_id: str
    ) -> list[ObservedSubscription]:
        await self.get_gateway(actor, gateway_id)
        items = await self._repository.list_observed(
            ObservedSubscription, actor.tenant_id, gateway_id, "observedSubscription"
        )
        return sorted(items, key=lambda item: (item.display_name or item.name).casefold())

    async def list_users(self, actor: Actor, gateway_id: str) -> list[ObservedApimUser]:
        await self.get_gateway(actor, gateway_id)
        items = await self._repository.list_observed(
            ObservedApimUser, actor.tenant_id, gateway_id, "observedApimUser"
        )
        return sorted(items, key=lambda item: (item.email or item.name).casefold())

    async def list_groups(self, actor: Actor, gateway_id: str) -> list[ObservedApimGroup]:
        await self.get_gateway(actor, gateway_id)
        items = await self._repository.list_observed(
            ObservedApimGroup, actor.tenant_id, gateway_id, "observedApimGroup"
        )
        return sorted(items, key=lambda item: item.display_name.casefold())

    async def list_backends(self, actor: Actor, gateway_id: str) -> list[ObservedBackend]:
        await self.get_gateway(actor, gateway_id)
        items = await self._repository.list_observed(
            ObservedBackend, actor.tenant_id, gateway_id, "observedBackend"
        )
        return sorted(items, key=lambda item: item.name.casefold())

    async def list_named_values(self, actor: Actor, gateway_id: str) -> list[ObservedNamedValue]:
        await self.get_gateway(actor, gateway_id)
        items = await self._repository.list_observed(
            ObservedNamedValue, actor.tenant_id, gateway_id, "observedNamedValue"
        )
        return sorted(items, key=lambda item: item.display_name.casefold())

    async def policy_view(self, actor: Actor, gateway_id: str) -> GatewayPolicyView:
        await self.get_gateway(actor, gateway_id)
        documents = await self._repository.list_observed(
            ObservedPolicyDocument, actor.tenant_id, gateway_id, "observedPolicyDocument"
        )
        fragments = await self._repository.list_observed(
            ObservedPolicyFragment, actor.tenant_id, gateway_id, "observedPolicyFragment"
        )
        recognized = 0
        unrecognized = 0
        managed = 0
        for document in documents:
            counts = summarize_facets(document.facets)
            recognized += counts[0]
            unrecognized += counts[1]
            managed += counts[2]
        for fragment in fragments:
            counts = summarize_facets(fragment.facets)
            recognized += counts[0]
            unrecognized += counts[1]
            if fragment.managed_by_mosaic:
                managed += 1
        scope_order = {
            PolicyScope.GLOBAL.value: 0,
            PolicyScope.PRODUCT.value: 1,
            PolicyScope.API.value: 2,
            PolicyScope.OPERATION.value: 3,
        }
        documents.sort(key=lambda item: (scope_order.get(str(item.scope), 9), item.scope_label))
        fragments.sort(key=lambda item: item.name.casefold())
        return GatewayPolicyView(
            documents=documents,
            fragments=fragments,
            recognized_count=recognized,
            unrecognized_count=unrecognized,
            mosaic_managed_count=managed,
        )

    async def operation_policy(
        self, actor: Actor, gateway_id: str, api_name: str, operation_name: str
    ) -> ScopedPolicyView:
        gateway = await self.get_gateway(actor, gateway_id)
        resource = gateway.arm_resource()
        client = self._client_factory(resource)
        xml = await client.get_operation_policy(api_name, operation_name)
        label = f"Operation: {api_name}/{operation_name}"
        if not xml:
            return ScopedPolicyView(
                scope=PolicyScope.OPERATION,
                scope_id=f"{api_name}/{operation_name}",
                scope_label=label,
                exists=False,
            )
        analysis = analyze_policy(xml)
        return ScopedPolicyView(
            scope=PolicyScope.OPERATION,
            scope_id=f"{api_name}/{operation_name}",
            scope_label=label,
            exists=True,
            content_sha256=analysis.content_sha256,
            facets=analysis.facets,
            unrecognized_elements=sorted(set(analysis.unrecognized_elements)),
        )

    # ------------------------------------------------------------------
    # Adoption
    #
    # Importing is a Cosmos write and nothing else. MOSAIC creates no API Management resource,
    # changes no policy, and calls no Azure write API; it records that an administrator placed an
    # already-existing API or MCP server under MOSAIC governance. ADR 0001 is unaffected.
    # ------------------------------------------------------------------

    async def _synced_gateway(self, actor: Actor, gateway_id: str) -> Gateway:
        gateway = await self.get_gateway(actor, gateway_id)
        if gateway.last_synced_at is None:
            raise ValidationError(
                "Synchronise this gateway before importing from it, so MOSAIC imports what the "
                "gateway actually contains rather than a guess.",
                details={"gatewayId": gateway_id},
            )
        return gateway

    async def _pool_api_names(self, actor: Actor, gateway_id: str) -> set[str]:
        """The APIs MOSAIC's model pools use on this gateway, which aren't offered for import."""

        return {
            pool.api_name.casefold()
            for pool in await self._repository.list_model_pools(
                actor.tenant_id, gateway_id=gateway_id
            )
        }

    async def list_importable_apis(
        self, actor: Actor, gateway_id: str
    ) -> ModelApiCandidateList:
        """Every observed API, with the model-fronting ones flagged as recommended.

        Deliberately not filtered to detected APIs only. Detection covers the providers MOSAIC
        recognises, and an administrator fronting a model MOSAIC has never seen still needs a way to
        adopt it.
        """

        gateway = await self.get_gateway(actor, gateway_id)
        observed = await self._repository.list_observed(
            ObservedApi, actor.tenant_id, gateway_id, "observedApi"
        )
        pooled = await self._pool_api_names(actor, gateway_id)
        adopted = {
            item.api_name.casefold()
            for item in await self._repository.list_model_apis(
                actor.tenant_id, gateway_id=gateway_id
            )
        }
        candidates = [
            ModelApiCandidate(
                api_name=api.name,
                display_name=api.display_name,
                path=api.path,
                service_url=api.service_url,
                ai_kind=api.ai_kind,
                ai_signals=api.ai_signals,
                operation_count=api.operation_count,
                product_names=api.product_names,
                recommended=api.ai_kind != AiBackendKind.NONE,
                already_imported=api.name.casefold() in adopted,
            )
            for api in observed
            if api.name.casefold() not in pooled
        ]
        candidates.sort(key=lambda item: (not item.recommended, item.display_name.casefold()))
        return ModelApiCandidateList(
            gateway_id=gateway_id,
            snapshot_id=observed[0].snapshot_id if observed else None,
            last_synced_at=gateway.last_synced_at,
            candidates=candidates,
        )

    async def list_importable_mcp_servers(
        self, actor: Actor, gateway_id: str
    ) -> McpServerCandidateList:
        gateway = await self.get_gateway(actor, gateway_id)
        observed = await self._repository.list_observed(
            ObservedMcpServer, actor.tenant_id, gateway_id, "observedMcpServer"
        )
        adopted = {
            item.api_name.casefold()
            for item in await self._repository.list_mcp_servers(
                actor.tenant_id, gateway_id=gateway_id
            )
        }
        candidates = [
            McpServerCandidate(
                api_name=server.name,
                display_name=server.display_name,
                path=server.path,
                service_url=server.service_url,
                kind=server.kind,
                transport_type=server.transport_type,
                tool_count=server.tool_count,
                already_imported=server.name.casefold() in adopted,
            )
            for server in observed
        ]
        candidates.sort(key=lambda item: item.display_name.casefold())
        return McpServerCandidateList(
            gateway_id=gateway_id,
            snapshot_id=observed[0].snapshot_id if observed else None,
            last_synced_at=gateway.last_synced_at,
            support=gateway.capabilities.mcp_servers,
            candidates=candidates,
        )

    @staticmethod
    def _match_requested[T](
        requested: list[str], observed: list[T], name_of: Callable[[T], str], noun: str
    ) -> list[T]:
        """Resolve requested names against the snapshot, refusing to invent anything.

        A name MOSAIC cannot see is an error rather than a silent skip: importing four of five
        selected APIs and reporting success would leave an administrator believing they had
        governed something they had not.
        """

        by_name = {name_of(item).casefold(): item for item in observed}
        matched: list[T] = []
        unknown: list[str] = []
        for name in requested:
            item = by_name.get(name.casefold())
            if item is None:
                unknown.append(name)
            else:
                matched.append(item)
        if unknown:
            raise ValidationError(
                f"MOSAIC did not observe {'these' if len(unknown) > 1 else 'this'} {noun} in the "
                "gateway's most recent sync. Re-synchronise and try again.",
                details={"unknown": unknown},
            )
        return matched

    async def import_model_apis(
        self, actor: Actor, gateway_id: str, request: ImportRequest
    ) -> list[ModelApi]:
        async with AsyncExitStack() as stack:
            # Publication linking and import both upsert the same deterministic catalog record.
            # Serialize them so an import cannot replace newly materialized provenance.
            publications = await self._repository.list_publications(
                actor.tenant_id, gateway_id=gateway_id
            )
            # An API is matched by its name in any case, so its publication has to be too.
            requested = {name.casefold() for name in request.api_names}
            for publication in sorted(publications, key=lambda item: item.id):
                if publication.api_name.casefold() in requested:
                    await stack.enter_async_context(
                        publication_lock(self._repository, actor.tenant_id, publication.id)
                    )
            lease = await stack.enter_async_context(
                api_kinds_lease(self._repository, actor.tenant_id, gateway_id)
            )
            return await self._import_model_apis(actor, gateway_id, request, lease)

    async def _import_model_apis(
        self, actor: Actor, gateway_id: str, request: ImportRequest, lease: ApiKindsLease
    ) -> list[ModelApi]:
        await self._synced_gateway(actor, gateway_id)
        observed = await self._repository.list_observed(
            ObservedApi, actor.tenant_id, gateway_id, "observedApi"
        )
        selected = self._match_requested(request.api_names, observed, lambda api: api.name, "API")
        pooled = await self._pool_api_names(actor, gateway_id)
        refused = [api.name for api in selected if api.name.casefold() in pooled]
        if refused:
            # ADR 0024: access to a pool is granted per pool model, never to its API as a whole.
            raise ValidationError(
                "A model pool's API can't be imported as a model API. Grant access to the pool's "
                "models instead.",
                details={"apiNames": refused},
            )

        # ADR 0054: an API is governed as one kind only.
        kinds = await governed_kinds(self._repository, actor.tenant_id, gateway_id)
        refuse_other_kinds((api.name for api in selected), kinds, "modelApi")

        imported: list[ModelApi] = []
        for api in selected:
            record_id = model_api_id(actor.tenant_id, gateway_id, api.name)
            # Re-importing refreshes what the gateway reports. Catalog metadata is authored by an
            # administrator, not discovered, so it is carried forward rather than reset.
            existing = await self._repository.get_model_api(actor.tenant_id, record_id)
            record = ModelApi(
                id=record_id,
                tenant_id=actor.tenant_id,
                gateway_id=gateway_id,
                api_name=api.name,
                display_name=api.display_name,
                path=api.path,
                service_url=api.service_url,
                protocols=api.protocols,
                ai_kind=api.ai_kind,
                ai_signals=api.ai_signals,
                subscription_required=api.subscription_required,
                operation_count=api.operation_count,
                product_names=api.product_names,
                visibility=existing.visibility if existing else CatalogVisibility.CATALOG,
                summary=existing.summary if existing else None,
                publication_id=existing.publication_id if existing else None,
                created_at=existing.created_at if existing else utc_now(),
                selection=(
                    ImportSelection.DETECTED
                    if api.ai_kind != AiBackendKind.NONE
                    else ImportSelection.MANUAL
                ),
                imported_from_snapshot_id=api.snapshot_id,
                imported_by=actor.object_id,
                etag=existing.etag if existing else None,
            )
            event = self._audit(actor, "modelApi.imported", record.id, resource_type="modelApi")
            async with lease.write():
                # A record that was there is replaced only as it was read. If it was deleted since,
                # writing it again would bring it back with its old creation time, and with that the
                # class it had (ADR 0058). A new one is made only while there's none.
                write = (
                    self._repository.replace_model_api
                    if existing
                    else self._repository.create_model_api
                )
                imported.append(await write(record, event))
        logger.info(
            "model_apis_imported",
            gateway_id=gateway_id,
            count=len(imported),
            tenant_id=actor.tenant_id,
        )
        return imported

    async def import_mcp_servers(
        self, actor: Actor, gateway_id: str, request: ImportRequest
    ) -> list[McpServer]:
        async with AsyncExitStack() as stack:
            publications = await self._repository.list_mcp_publications(
                actor.tenant_id, gateway_id=gateway_id
            )
            requested = {name.casefold() for name in request.api_names}
            for publication in sorted(publications, key=lambda item: item.id):
                if publication.api_name.casefold() in requested:
                    await stack.enter_async_context(
                        publication_lock(self._repository, actor.tenant_id, publication.id)
                    )
            lease = await stack.enter_async_context(
                api_kinds_lease(self._repository, actor.tenant_id, gateway_id)
            )
            return await self._import_mcp_servers(actor, gateway_id, request, lease)

    async def _import_mcp_servers(
        self, actor: Actor, gateway_id: str, request: ImportRequest, lease: ApiKindsLease
    ) -> list[McpServer]:
        await self._synced_gateway(actor, gateway_id)
        observed = await self._repository.list_observed(
            ObservedMcpServer, actor.tenant_id, gateway_id, "observedMcpServer"
        )
        selected = self._match_requested(
            request.api_names, observed, lambda server: server.name, "MCP server"
        )

        kinds = await governed_kinds(self._repository, actor.tenant_id, gateway_id)
        refuse_other_kinds((server.name for server in selected), kinds, "mcpServer")

        imported: list[McpServer] = []
        for server in selected:
            record_id = mcp_server_id(actor.tenant_id, gateway_id, server.name)
            existing_server = await self._repository.get_mcp_server(actor.tenant_id, record_id)
            record = McpServer(
                id=record_id,
                tenant_id=actor.tenant_id,
                gateway_id=gateway_id,
                api_name=server.name,
                display_name=server.display_name,
                path=server.path,
                service_url=server.service_url,
                protocols=server.protocols,
                kind=server.kind,
                transport_type=server.transport_type,
                endpoints=server.endpoints,
                tools=server.tools,
                tool_count=server.tool_count,
                subscription_required=server.subscription_required,
                product_names=server.product_names,
                visibility=(
                    existing_server.visibility if existing_server else CatalogVisibility.CATALOG
                ),
                summary=existing_server.summary if existing_server else None,
                imported_from_snapshot_id=server.snapshot_id,
                publication_id=existing_server.publication_id if existing_server else None,
                imported_by=actor.object_id,
            )
            event = self._audit(actor, "mcpServer.imported", record.id, resource_type="mcpServer")
            async with lease.write():
                imported.append(await self._repository.save_mcp_server(record, event))
        logger.info(
            "mcp_servers_imported",
            gateway_id=gateway_id,
            count=len(imported),
            tenant_id=actor.tenant_id,
        )
        return imported

    async def list_model_apis(
        self, actor: Actor, gateway_id: str | None = None
    ) -> list[ModelApi]:
        if gateway_id is not None:
            await self.get_gateway(actor, gateway_id)
        return await self._repository.list_model_apis(actor.tenant_id, gateway_id=gateway_id)

    async def list_mcp_servers(
        self, actor: Actor, gateway_id: str | None = None
    ) -> list[McpServer]:
        if gateway_id is not None:
            await self.get_gateway(actor, gateway_id)
        return await self._repository.list_mcp_servers(actor.tenant_id, gateway_id=gateway_id)

    async def delete_model_api(self, actor: Actor, model_api_record_id: str) -> None:
        record = await self._repository.get_model_api(actor.tenant_id, model_api_record_id)
        if not record:
            raise NotFoundError("Model API was not found", details={"id": model_api_record_id})
        if record.publication_id:
            async with publication_lock(
                self._repository, actor.tenant_id, record.publication_id
            ):
                publication = await self._repository.get_publication(
                    actor.tenant_id, record.publication_id
                )
                if publication and (
                    publication.created_resources()
                    or publication.status == PublicationStatus.APPLYING
                    or publication.access_state in {"applying", "unknown"}
                ):
                    raise ConflictError(
                        "This model belongs to a managed publication. Unpublish before deletion.",
                        details={"publicationId": publication.id},
                    )
                await self._repository.delete_model_api(
                    record,
                    self._audit(actor, "modelApi.removed", record.id, resource_type="modelApi"),
                )
            return
        await self._repository.delete_model_api(
            record,
            self._audit(actor, "modelApi.removed", record.id, resource_type="modelApi"),
        )

    async def delete_mcp_server(self, actor: Actor, mcp_server_record_id: str) -> None:
        record = await self._repository.get_mcp_server(actor.tenant_id, mcp_server_record_id)
        if not record:
            raise NotFoundError("MCP server was not found", details={"id": mcp_server_record_id})
        if record.publication_id:
            raise ConflictError(
                "Delete its MCP publication instead.",
                details={"publicationId": record.publication_id},
            )
        await self._repository.delete_mcp_server(
            record,
            self._audit(actor, "mcpServer.removed", record.id, resource_type="mcpServer"),
        )

    async def update_model_api_catalog(
        self, actor: Actor, model_api_record_id: str, request: ModelApiCatalogUpdate
    ) -> ModelApi:
        record = await self._repository.get_model_api(actor.tenant_id, model_api_record_id)
        async with AsyncExitStack() as stack:
            if record and record.publication_id:
                await stack.enter_async_context(
                    publication_lock(self._repository, actor.tenant_id, record.publication_id)
                )
            return await self._update_model_api_catalog(actor, model_api_record_id, request)

    async def _update_model_api_catalog(
        self, actor: Actor, model_api_record_id: str, request: ModelApiCatalogUpdate
    ) -> ModelApi:
        record = await self._repository.get_model_api(actor.tenant_id, model_api_record_id)
        if not record:
            raise NotFoundError("Model API was not found", details={"id": model_api_record_id})
        updated = ModelApi.model_validate(
            {
                **record.model_dump(by_alias=False),
                **_catalog_changes(request),
                "etag": record.etag,
                "updated_at": utc_now(),
            }
        )
        return await self._repository.replace_model_api(
            updated,
            self._audit(actor, "modelApi.catalogUpdated", updated.id, resource_type="modelApi"),
        )

    async def update_mcp_server_catalog(
        self, actor: Actor, mcp_server_record_id: str, request: CatalogEntryUpdate
    ) -> McpServer:
        record = await self._repository.get_mcp_server(actor.tenant_id, mcp_server_record_id)
        if not record:
            raise NotFoundError("MCP server was not found", details={"id": mcp_server_record_id})
        updated = McpServer.model_validate(
            {
                **record.model_dump(by_alias=False),
                **_catalog_changes(request),
                "etag": record.etag,
                "updated_at": utc_now(),
            }
        )
        return await self._repository.replace_mcp_server(
            updated,
            self._audit(actor, "mcpServer.catalogUpdated", updated.id, resource_type="mcpServer"),
        )

    async def suggestions(
        self, actor: Actor, *, azure_cloud: AzureCloud = "commercial",
        azure_connection_id: str | None = None,
    ) -> list[GatewaySuggestion]:
        """Surface the APIM that MOSAIC's own deployment created, if it is not onboarded yet."""

        await validate_resource_connection(
            self._connection_validator, actor.tenant_id, azure_connection_id, azure_cloud
        )
        if azure_connection_id is not None or azure_cloud != "commercial":
            return [
                GatewaySuggestion(
                    azure_resource_id=gateway.azure_resource_id,
                    azure_cloud=gateway.azure_cloud,
                    azure_connection_id=gateway.azure_connection_id,
                    service_name=gateway.service_name,
                    resource_group=gateway.resource_group,
                    subscription_id=gateway.subscription_id,
                    already_registered=True,
                    gateway_id=gateway.id,
                    reason=(
                        "Already registered through this connection; add other gateways by ARM ID."
                    ),
                )
                for gateway in await self._repository.list_gateways(actor.tenant_id)
                if gateway.azure_cloud == azure_cloud
                and gateway.azure_connection_id == azure_connection_id
            ]
        if not self._bootstrap_resource_id:
            return []
        try:
            resource = ApimResourceId.parse(self._bootstrap_resource_id)
        except ValueError:
            return []
        existing = await self._repository.find_gateway_by_resource_id(
            actor.tenant_id, resource.canonical
        )
        return [
            GatewaySuggestion(
                azure_resource_id=resource.canonical,
                service_name=resource.service_name,
                resource_group=resource.resource_group,
                subscription_id=resource.subscription_id,
                already_registered=existing is not None,
                gateway_id=existing.id if existing else None,
                reason="Deployed alongside MOSAIC in this environment.",
            )
        ]

    async def ensure_bootstrap_gateway(self, tenant_id: str) -> Gateway | None:
        """Register the APIM deployed with MOSAIC so the first administrator sees it onboarded.

        This runs in the API rather than an ``azd`` hook because a hook would need a token for
        MOSAIC's own API, which would mean pre-authorising the Azure CLI against the registration.
        Seeding here reuses the managed identity that is already trusted, and stays idempotent.
        """

        if not self._bootstrap_resource_id:
            return None
        try:
            resource = ApimResourceId.parse(self._bootstrap_resource_id)
        except ValueError:
            logger.warning(
                "gateway_bootstrap_invalid_resource_id", value=self._bootstrap_resource_id
            )
            return None
        actor = Actor(object_id=BOOTSTRAP_ACTOR, tenant_id=tenant_id)
        existing = await self._repository.find_gateway_by_resource_id(
            tenant_id, resource.canonical
        )
        if existing:
            return existing
        try:
            gateway = await self.register(
                actor, GatewayCreate(azure_resource_id=resource.canonical)
            )
        except ConflictError:
            return await self._repository.find_gateway_by_resource_id(
                tenant_id, resource.canonical
            )
        logger.info(
            "gateway_bootstrap_registered",
            gateway_id=gateway.id,
            status=str(gateway.status),
            can_read=gateway.access.can_read,
        )
        return gateway

    def schedule_bootstrap(self, tenant_id: str) -> None:
        """Seed in the background so a slow or unreachable gateway cannot delay startup."""

        async def run() -> None:
            try:
                await asyncio.wait_for(
                    self.ensure_bootstrap_gateway(tenant_id), timeout=BOOTSTRAP_TIMEOUT_SECONDS
                )
            except TimeoutError:
                logger.warning("gateway_bootstrap_timed_out")
            except Exception:
                logger.exception("gateway_bootstrap_failed")

        task = asyncio.create_task(run())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
