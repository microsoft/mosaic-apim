"""Publish registered MCP servers into API Management with fail-closed access control."""

import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import structlog

from mosaic_api.attribution import group_overlap_warning
from mosaic_api.clouds import known_azure_host_cloud
from mosaic_api.domain import (
    MCP_METADATA_API_NAME,
    MCP_METADATA_OPERATION,
    ApimResourceId,
    AppliedCostCenterPool,
    AppliedSelfHostedRuntime,
    AuditEvent,
    BindingSource,
    CapabilitySupport,
    EntitlementBinding,
    EntitlementResource,
    EntitlementSubjectKind,
    Gateway,
    GatewayTier,
    ManagementMode,
    McpAccessGrant,
    McpAccessSnapshot,
    McpAuthMode,
    McpEndpoint,
    McpEndpointStatus,
    McpModelCaller,
    McpModelCallerUpdate,
    McpPublication,
    McpPublicationCreate,
    McpPublicationUpdate,
    McpPublishingCapability,
    McpServer,
    McpServerKind,
    McpServerRoute,
    McpTransportType,
    ModelAccessSettings,
    Principal,
    PublicationStatus,
    PublishAction,
    PublishedResource,
    PublishedResourceKind,
    PublishFenceBasis,
    PublishPlan,
    PublishPlanStep,
    PublishRun,
    PublishRunStatus,
    PublishStepResult,
    PublishStepStatus,
    SelfHostedGateway,
    SelfHostedRuntimeReview,
    apim_slug,
    gateway_tier,
    mcp_backend_url,
    mcp_metadata_api_path,
    mcp_metadata_path,
    mcp_metadata_url_template,
    mcp_publication_id,
    mcp_server_id,
    mcp_server_url,
    model_access_subscription_name,
    new_id,
    subject_kind_for,
    utc_now,
)
from mosaic_api.environments import (
    VerdictLevel,
    compatibility_fingerprint,
    permits,
    refuse_blocked_pairing,
)
from mosaic_api.errors import ConflictError, NotFoundError, ValidationError
from mosaic_api.integrations.apim import ApimClient, JsonObject
from mosaic_api.integrations.apim.client import gateway_api_segment
from mosaic_api.integrations.apim.policy_capabilities import (
    PolicyBoundary,
    assess_gateway_policy_capabilities,
    require_supported_limits,
    required_emitted_policies,
    required_limit_policies,
)
from mosaic_api.integrations.apim.writer import ApimWriter
from mosaic_api.integrations.mcp.audience import require_mcp_audience
from mosaic_api.integrations.mcp.guard import refuse_azure_service
from mosaic_api.integrations.mcp_access_policy import (
    McpPolicyDocuments,
    mcp_counter_key_expression,
    mcp_grant_counter_identity,
    render_mcp_metadata_policy,
    render_mcp_policy,
)
from mosaic_api.integrations.rbac import permits as arm_permits
from mosaic_api.observed import ObservedApi
from mosaic_api.repositories import (
    CostCenterRepository,
    DirectoryRepository,
    EntitlementRepository,
    EnvironmentRepository,
    GatewayRepository,
    McpEndpointRepository,
)
from mosaic_api.services.api_kinds import api_kinds_lease, governed_kinds, refuse_other_kinds
from mosaic_api.services.automatic_keys import (
    ApimInitialKeyManager,
    owns_key,
    reconcile_initial_keys,
    require_key_scope,
    verify_key_runtime,
)
from mosaic_api.services.budget_gate import (
    BlockedListGate,
    ensure_blocked_list,
    gate_plan_steps,
    is_blocked_list,
)
from mosaic_api.services.change_review import build_review, review_snapshot
from mosaic_api.services.cost_centers import load_book
from mosaic_api.services.directory import Actor
from mosaic_api.services.environments import load_environment_catalog
from mosaic_api.services.model_access import (
    NO_SAVED_RUN,
    RELEASED_WITHOUT_A_RUN,
    cost_center_intent,
    custom_grant_supported,
    effective_enforcement,
    entitlement_intent_digest,
    environment_guard,
    has_no_run,
    local_mutation_active,
    publication_lock,
    release_if_held,
    save_new_run,
    save_release,
    taken_for_a_run,
)
from mosaic_api.services.policy_capabilities import pooled_limit_policies, refresh_policy_gateway
from mosaic_api.services.publishing import _KIND_NOUNS as _KIND_NOUNS
from mosaic_api.services.publishing import DENY_ALL_FRAGMENT, DENY_ALL_POLICY, STALE_RUN_MESSAGE
from mosaic_api.services.publishing import _merge_resources as _merge_resources
from mosaic_api.services.self_hosted import (
    GRANTS_LEFT,
    MCP_RUNTIME_RULES,
    RUNTIME_ACTIONS,
    SELF_HOSTED_IMAGE,
    CountedCalls,
    EvidenceReader,
    applied_runtime_snapshot,
    binding_name,
    binding_value,
    child_candidate,
    fingerprint,
    matching_binding,
    policy_limits,
    qualify,
    recording_access,
    require_fenced_or_gone,
    require_removable_record,
    require_runtime,
    require_writable,
    runtime_fingerprint,
    same_policy,
    simple_service_policy,
)
from mosaic_api.services.tags import load_tags
from mosaic_api.tags import applied_tags

logger = structlog.get_logger()

ClientFactory = Callable[[ApimResourceId], ApimClient]
WriterFactory = Callable[[ApimResourceId], ApimWriter]
RecoveryJournal = Callable[[PublishedResourceKind, str, bool, str], Awaitable[None]]
_EXACT_KINDS = {PublishedResourceKind.GATEWAY_API, PublishedResourceKind.PUBLICATION_BINDING}
_DISCOVERY_OPERATION_KINDS = {
    PublishedResourceKind.API_OPERATION, PublishedResourceKind.API_OPERATION_POLICY
}

MCP_CREATE_ORDER: tuple[PublishedResourceKind, ...] = (
    PublishedResourceKind.BACKEND,
    PublishedResourceKind.POLICY_FRAGMENT,
    PublishedResourceKind.API,
    PublishedResourceKind.API_POLICY,
    # The gateway's shared metadata API, then this publication's operation on it and its policy.
    PublishedResourceKind.API,
    PublishedResourceKind.API_OPERATION,
    PublishedResourceKind.API_OPERATION_POLICY,
)


@dataclass(frozen=True)
class _Resource:
    kind: PublishedResourceKind
    name: str
    segment: str
    target_api: str | None = None


def _is_shared_metadata_api(kind: PublishedResourceKind | str, name: str) -> bool:
    return kind == PublishedResourceKind.API and name == MCP_METADATA_API_NAME


def _legacy_metadata_keys(publication: McpPublication) -> set[tuple[PublishedResourceKind, str]]:
    return {
        (PublishedResourceKind.API, publication.metadata_api_name),
        (PublishedResourceKind.API_OPERATION, MCP_METADATA_OPERATION),
        (PublishedResourceKind.API_POLICY, publication.metadata_api_name),
    }


def _uses_legacy_metadata(publication: McpPublication) -> bool:
    """Whether this publication still holds its own per-publication metadata API.

    Publications applied before the shared metadata API keep that layout until they're
    unpublished, so a re-plan never moves live discovery. Every other publication serves its
    metadata from an operation on the shared, blank-path API. See the ADR 0017 amendment of
    2026-10-08.
    """

    legacy = _legacy_metadata_keys(publication)
    return any((item.kind, item.name) in legacy for item in publication.resources)


def _metadata_layout(publication: McpPublication) -> str:
    return "legacy" if _uses_legacy_metadata(publication) else "shared"


def _desired_resources(publication: McpPublication) -> list[_Resource]:
    common = [
        _Resource(
            PublishedResourceKind.BACKEND,
            publication.backend_name,
            f"backends/{publication.backend_name}",
        ),
        _Resource(
            PublishedResourceKind.POLICY_FRAGMENT,
            publication.fragment_name,
            f"policyFragments/{publication.fragment_name}",
        ),
        _Resource(PublishedResourceKind.API, publication.api_name, f"apis/{publication.api_name}"),
        _Resource(
            PublishedResourceKind.API_POLICY,
            publication.api_name,
            f"apis/{publication.api_name}/policies/policy",
            target_api=publication.api_name,
        ),
    ]
    if _uses_legacy_metadata(publication):
        return [
            *common,
            _Resource(
                PublishedResourceKind.API,
                publication.metadata_api_name,
                f"apis/{publication.metadata_api_name}",
            ),
            _Resource(
                PublishedResourceKind.API_OPERATION,
                MCP_METADATA_OPERATION,
                f"apis/{publication.metadata_api_name}/operations/{MCP_METADATA_OPERATION}",
                target_api=publication.metadata_api_name,
            ),
            _Resource(
                PublishedResourceKind.API_POLICY,
                publication.metadata_api_name,
                f"apis/{publication.metadata_api_name}/policies/policy",
                target_api=publication.metadata_api_name,
            ),
        ]
    operation = f"apis/{MCP_METADATA_API_NAME}/operations/{publication.metadata_api_name}"
    return [
        *common,
        _Resource(
            PublishedResourceKind.API, MCP_METADATA_API_NAME, f"apis/{MCP_METADATA_API_NAME}"
        ),
        _Resource(
            PublishedResourceKind.API_OPERATION,
            publication.metadata_api_name,
            operation,
            target_api=MCP_METADATA_API_NAME,
        ),
        _Resource(
            PublishedResourceKind.API_OPERATION_POLICY,
            publication.metadata_api_name,
            f"{operation}/policies/policy",
            target_api=MCP_METADATA_API_NAME,
        ),
    ]


def _api_name(api: JsonObject) -> str:
    # A non-current revision is listed as ``name;rev=N`` and shares its API's path.
    return str(api.get("name") or "").split(";", 1)[0]


def _api_path(api: JsonObject) -> str:
    properties = api.get("properties")
    path = properties.get("path") if isinstance(properties, dict) else None
    return path.strip("/") if isinstance(path, str) else ""


def _serves_under(api_path: str, path: str) -> bool:
    """Whether API Management could route a request for ``path`` to an API at ``api_path``.

    The gateway picks the API whose path is the longest segment-wise prefix of the request path,
    so any non-blank API path that is such a prefix would take the request.
    """

    api = api_path.strip("/").casefold()
    target = path.strip("/").casefold()
    return bool(api) and (target == api or target.startswith(f"{api}/"))


def _resource_key(resource: PublishedResource | PublishStepResult) -> tuple[str, str]:
    return str(resource.kind), resource.name


def _backend_url(endpoint: McpEndpoint) -> str:
    """The URL of the backend a publication of ``endpoint`` writes. See :func:`mcp_backend_url`."""

    try:
        return mcp_backend_url(str(endpoint.endpoint))
    except ValueError as error:
        raise ValidationError(str(error), details={"mcpEndpointId": endpoint.id}) from None


def _disabled_snapshot(snapshot: McpAccessSnapshot) -> McpAccessSnapshot:
    return snapshot.model_copy(
        update={
            "grants": [grant.model_copy(update={"enabled": False}) for grant in snapshot.grants],
            # As ``denied_access_snapshot`` does, and why.
            "tags": [],
        }
    )


def _policy_documents(
    publication: McpPublication,
    snapshot: McpAccessSnapshot,
    *,
    backend_auth: McpAuthMode,
    backend_audience: str | None,
    runtime: SelfHostedGateway | None = None,
) -> McpPolicyDocuments:
    return render_mcp_policy(
        publication,
        snapshot,
        backend_auth=backend_auth,
        backend_audience=backend_audience,
        runtime=(runtime.gateway_name, runtime.ingress_origin) if runtime else None,
    )


def mcp_publication_digest(
    publication: McpPublication,
    endpoint: McpEndpoint,
    policy: McpPolicyDocuments,
    snapshot: McpAccessSnapshot,
    environment_fingerprint: str | None = None,
) -> str:
    payload = json.dumps(
        {
            "gatewayId": publication.gateway_id,
            "mcpEndpointId": publication.mcp_endpoint_id,
            "displayName": publication.display_name,
            "apiName": publication.api_name,
            "apiPath": publication.api_path,
            "backendName": publication.backend_name,
            "backendUrl": _backend_url(endpoint),
            "backendAuth": str(endpoint.auth_mode),
            "backendAudience": endpoint.resource_audience,
            "fragmentName": publication.fragment_name,
            "metadataApiName": publication.metadata_api_name,
            "metadataLayout": _metadata_layout(publication),
            "sharedMetadataApiName": MCP_METADATA_API_NAME,
            "mcpServerId": publication.mcp_server_id,
            "policySha256": policy.content_sha256,
            "accessSnapshot": snapshot.model_dump(mode="json"),
            "environmentFingerprint": environment_fingerprint,
            "previousAccessVersion": (
                publication.applied_access.version if publication.applied_access else None
            ),
            "previousAccessSnapshot": (
                publication.applied_access.model_dump(mode="json")
                if publication.applied_access
                else None
            ),
            "ownedResources": sorted(
                (str(item.kind), item.name, item.resource_id, item.created_by_mosaic)
                for item in publication.resources
            ),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def mcp_unpublish_digest(publication: McpPublication) -> str:
    """A digest over what unpublishing removes and whose access it ends.

    Unpublish runs a reviewed plan only while this still matches: a resource recorded since the
    review, or access applied since, makes it stale. It covers the names the deletes and the
    fail-closed guard read besides the plan's own steps.
    """

    payload = json.dumps(
        {
            "operation": "unpublish",
            "publicationId": publication.id,
            "gatewayId": publication.gateway_id,
            "apiName": publication.api_name,
            "metadataApiName": publication.metadata_api_name,
            "metadataLayout": _metadata_layout(publication),
            "sharedMetadataApiName": MCP_METADATA_API_NAME,
            "fragmentName": publication.fragment_name,
            "backendName": publication.backend_name,
            "appliedAccess": (
                publication.applied_access.model_dump(mode="json")
                if publication.applied_access
                else None
            ),
            "ownedResources": sorted(
                (str(item.kind), item.name, item.resource_id, item.created_by_mosaic)
                for item in publication.resources
            ),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def _resource_label(publication: McpPublication, item: PublishedResource) -> str:
    if item.kind == PublishedResourceKind.API_POLICY:
        return f"the policy on API {item.name}"
    if item.kind == PublishedResourceKind.API_OPERATION:
        if item.name == MCP_METADATA_OPERATION:
            return f"operation {item.name} of API {publication.metadata_api_name}"
        return f"operation {item.name} of API {MCP_METADATA_API_NAME}"
    if item.kind == PublishedResourceKind.API_OPERATION_POLICY:
        return f"the policy on operation {item.name} of API {MCP_METADATA_API_NAME}"
    return f"{_KIND_NOUNS[item.kind]} {item.name}"


def _removal_reason(publication: McpPublication, item: PublishedResource) -> str:
    if item.kind == PublishedResourceKind.API:
        if item.name == publication.api_name:
            return "Delete the MCP API. The gateway stops serving the server."
        if item.name == MCP_METADATA_API_NAME:
            return (
                "Delete the shared API that serves MCP sign-in metadata, if no other MCP server "
                "on this gateway still uses it."
            )
        return "Delete the API that tells MCP clients where to sign in."
    if item.kind == PublishedResourceKind.API_POLICY:
        return (
            "Delete the MCP API's policy."
            if item.name == publication.api_name
            else "Delete the sign-in metadata API's policy."
        )
    return {
        PublishedResourceKind.API_OPERATION: "Delete the operation that serves sign-in metadata.",
        PublishedResourceKind.API_OPERATION_POLICY: (
            "Delete the policy that returns this server's sign-in metadata."
        ),
        PublishedResourceKind.POLICY_FRAGMENT: "Delete the MOSAIC enforcement fragment.",
        PublishedResourceKind.BACKEND: "Delete the backend that points at the MCP server.",
    }.get(item.kind, f"Delete {_resource_label(publication, item)}.")


class McpPublishingService:
    def __init__(
        self,
        repository: GatewayRepository,
        *,
        mcp_endpoint_repository: McpEndpointRepository,
        entitlement_repository: EntitlementRepository,
        directory_repository: DirectoryRepository,
        client_factory: ClientFactory,
        writer_factory: WriterFactory,
        runtime_client_id: str | None,
        security_group_claims: bool = True,
        environment_repository: EnvironmentRepository | None = None,
        cost_center_repository: CostCenterRepository | None = None,
        blocked_list: BlockedListGate | None = None,
        self_hosted_evidence: EvidenceReader | None = None,
        counted_calls: CountedCalls | None = None,
    ) -> None:
        self._repository = repository
        self._cost_centers = cost_center_repository
        self._blocked_list = blocked_list
        self._self_hosted_evidence = self_hosted_evidence
        self._counted_calls = counted_calls
        self._endpoints = mcp_endpoint_repository
        self._entitlements = entitlement_repository
        self._directory = directory_repository
        self._client_factory = client_factory
        self._writer_factory = writer_factory
        self._runtime_client_id = runtime_client_id
        self._security_group_claims = security_group_claims
        self._environments = environment_repository
        self._active: set[str] = set()
        self._tasks: set[asyncio.Task[None]] = set()
        self._task_failures: list[BaseException] = []

    async def aclose(self) -> None:
        tasks = tuple(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        self._active.clear()

    @staticmethod
    def _audit(
        actor: Actor, action: str, resource_id: str, resource_type: str = "mcpPublication"
    ) -> AuditEvent:
        return AuditEvent(
            id=new_id("audit"),
            tenant_id=actor.tenant_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            actor_object_id=actor.object_id,
        )

    async def capability(self, actor: Actor, gateway_id: str) -> McpPublishingCapability:
        gateway = await self._load_gateway(actor, gateway_id)
        reasons: list[str] = []
        warnings: list[str] = []
        if gateway.management_mode != ManagementMode.MANAGE:
            reasons.append("Gateway must be in managed mode.")
        if not gateway.access.can_write:
            reasons.append("MOSAIC cannot write to this gateway.")
        tier = gateway_tier(gateway.capabilities.sku_name)
        if tier == GatewayTier.CONSUMPTION:
            reasons.append("Consumption tier does not support MCP servers.")
        elif tier == GatewayTier.UNKNOWN:
            warnings.append("Gateway tier is unknown; verify MCP support before relying on it.")
        if gateway.capabilities.mcp_servers == CapabilitySupport.UNAVAILABLE:
            reasons.append("This gateway does not support MCP servers.")
        elif gateway.capabilities.mcp_servers == CapabilitySupport.UNKNOWN:
            if gateway.azure_cloud == "government":
                reasons.append("Government MCP support must be confirmed before publishing.")
            else:
                warnings.append("MCP server support is unknown; synchronize the gateway first.")
        if gateway.capabilities.gateway_url is None:
            reasons.append("Gateway URL is unknown; synchronize this gateway first.")
        if not self._runtime_client_id and gateway.azure_cloud == "commercial":
            reasons.append("The MCP runtime client ID is not configured.")
        if not _is_guid(actor.tenant_id):
            reasons.append("The tenant ID must be a GUID to render MCP access policy.")
        warnings.append(
            "API Management diagnostics must log 0 bytes of response bodies for MCP APIs, or "
            "streaming breaks."
        )
        return McpPublishingCapability(
            gateway_id=gateway.id,
            supported=not reasons,
            reasons=reasons,
            warnings=warnings,
        )

    async def list_publications(self, actor: Actor, gateway_id: str | None) -> list[McpPublication]:
        return await self._repository.list_mcp_publications(actor.tenant_id, gateway_id=gateway_id)

    async def get_publication(self, actor: Actor, publication_id: str) -> McpPublication:
        publication = await self._repository.get_mcp_publication(actor.tenant_id, publication_id)
        if publication is None:
            raise NotFoundError("MCP publication was not found", details={"id": publication_id})
        return publication

    async def get_lock_owner(self, actor: Actor, publication_id: str) -> str | None:
        return await self._repository.get_publication_lock(actor.tenant_id, publication_id)

    async def create(self, actor: Actor, request: McpPublicationCreate) -> McpPublication:
        target = mcp_publication_id(actor.tenant_id, request.gateway_id, request.mcp_endpoint_id)
        async with environment_guard(
            self._repository,
            actor.tenant_id,
            environments=True,
            gateway_ids=[request.gateway_id],
            publication_ids=[target],
        ):
            return await self._create(actor, request)

    async def _create(self, actor: Actor, request: McpPublicationCreate) -> McpPublication:
        gateway = await self._load_gateway(actor, request.gateway_id)
        capability = await self.capability(actor, gateway.id)
        if not capability.supported:
            raise ConflictError(capability.reasons[0], details={"reasons": capability.reasons})
        endpoint = await self._load_endpoint(actor, request.mcp_endpoint_id)
        if gateway.azure_cloud != endpoint.azure_cloud:
            raise ValidationError("A gateway and its MCP backend must be in the same Azure cloud.")
        self._validate_endpoint(endpoint)
        if request.runtime_target and request.runtime_target.kind == "selfHosted":
            runtime = await require_runtime(self._repository, gateway, request.runtime_target)
            self._require_runtime_profile(gateway, runtime, endpoint)
        catalog = await load_environment_catalog(self._environments, actor.tenant_id)
        verdict = permits(catalog, gateway.environment, endpoint.environment)
        refuse_blocked_pairing(verdict)

        slug = apim_slug(endpoint.name) or "server"
        api_name = request.api_name or f"mosaic-mcp-{slug}"
        if request.api_name is not None and len(api_name) > 76:
            raise ValidationError("API names over 76 characters leave no room for the metadata API")
        if api_name.casefold() == MCP_METADATA_API_NAME:
            raise ValidationError(
                f"{MCP_METADATA_API_NAME} is the name of the API through which MOSAIC serves MCP "
                "sign-in metadata. Choose another API name for this server."
            )
        api_path = request.api_path or f"mosaic/mcp/{slug}"
        publication = McpPublication(
            id=mcp_publication_id(actor.tenant_id, gateway.id, endpoint.id),
            tenant_id=actor.tenant_id,
            gateway_id=gateway.id,
            azure_cloud=gateway.azure_cloud,
            mcp_endpoint_id=endpoint.id,
            display_name=request.display_name or endpoint.name,
            api_name=api_name,
            api_path=api_path,
            backend_name=api_name,
            fragment_name=api_name,
            metadata_api_name=f"{api_name}-prm",
            mcp_server_id=mcp_server_id(actor.tenant_id, gateway.id, api_name),
            runtime_target=request.runtime_target,
        )
        existing = await self._repository.get_mcp_publication(actor.tenant_id, publication.id)
        if existing:
            raise ConflictError(
                "This MCP server already has a publication on this gateway. Edit it, or delete it "
                "and publish again.",
                details={"id": existing.id, "status": str(existing.status)},
            )
        await self._compatible_runtime(publication)
        async with api_kinds_lease(self._repository, actor.tenant_id, gateway.id) as lease:
            # Inside the lease, so an import can't add this server between the check and the save.
            await self._reject_desired_collisions(actor, publication, gateway)
            kinds = await governed_kinds(self._repository, actor.tenant_id, gateway.id)
            refuse_other_kinds([publication.api_name], kinds, "mcpServer")
            async with lease.write():
                saved = await self._repository.save_mcp_publication(
                    publication, self._audit(actor, "mcpPublication.created", publication.id)
                )
                await self._materialize_mcp_server(actor, saved)
        return saved

    async def update(
        self, actor: Actor, publication_id: str, request: McpPublicationUpdate
    ) -> McpPublication:
        async with publication_lock(self._repository, actor.tenant_id, publication_id):
            publication = await self.get_publication(actor, publication_id)
            if publication.access_state == "unknown":
                raise ConflictError(
                    "Recover this publication's interrupted apply before editing it"
                )
            if request.display_name is None:
                return publication
            updated = publication.model_copy(
                update={
                    "display_name": request.display_name,
                    "last_plan_id": None,
                    "last_plan_digest": None,
                    "status": (
                        PublicationStatus.DRAFT
                        if publication.status == PublicationStatus.PLANNED
                        else publication.status
                    ),
                    "updated_at": utc_now(),
                }
            )
            saved = await self._repository.save_mcp_publication(
                updated, self._audit(actor, "mcpPublication.updated", updated.id)
            )
            await self._materialize_mcp_server(actor, saved)
            return saved

    async def set_model_caller(
        self, actor: Actor, publication_id: str, request: McpModelCallerUpdate
    ) -> McpPublication:
        """Name the application this server's tools call governed models as. See ADR 0025.

        It's recorded for usage, never for access: the application's own model grants still decide
        what its calls may do. Like any change to the publication, it applies with the next plan.
        """

        async with publication_lock(self._repository, actor.tenant_id, publication_id):
            publication = await self._editable(actor, publication_id)
            if publication.is_self_hosted():
                raise ValidationError("Model bridging is not qualified for self-hosted MCP.")
            principal = await self._directory.get_principal(actor.tenant_id, request.principal_id)
            if principal is None:
                raise NotFoundError(
                    "No principal has that ID", details={"principalId": request.principal_id}
                )
            if not _can_call_models(principal):
                raise ValidationError(
                    "An MCP server calls models as an application. Choose a service principal, "
                    "a managed identity or an agent identity with a GUID object ID.",
                    details={"principalId": principal.id},
                )
            return await self._save_model_caller(actor, publication, principal.id)

    async def clear_model_caller(self, actor: Actor, publication_id: str) -> McpPublication:
        """Stop attributing the server's model calls to its callers, from its next apply."""

        async with publication_lock(self._repository, actor.tenant_id, publication_id):
            publication = await self._editable(actor, publication_id)
            return await self._save_model_caller(actor, publication, None)

    async def _editable(self, actor: Actor, publication_id: str) -> McpPublication:
        publication = await self.get_publication(actor, publication_id)
        if publication.access_state == "unknown":
            raise ConflictError("Recover this publication's interrupted apply before editing it")
        return publication

    async def _save_model_caller(
        self, actor: Actor, publication: McpPublication, principal_id: str | None
    ) -> McpPublication:
        if publication.model_caller_id == principal_id:
            return publication
        updated = publication.model_copy(
            update={
                "model_caller_id": principal_id,
                "last_plan_id": None,
                "last_plan_digest": None,
                "status": (
                    PublicationStatus.DRAFT
                    if publication.status == PublicationStatus.PLANNED
                    else publication.status
                ),
                "updated_at": utc_now(),
            }
        )
        event = self._audit(actor, "mcpPublication.modelCallerChanged", publication.id)
        details = {"previous": publication.model_caller_id, "modelCaller": principal_id}
        return await self._repository.save_mcp_publication(
            updated, event.model_copy(update={"details": details})
        )

    async def delete(self, actor: Actor, publication_id: str) -> None:
        async with publication_lock(self._repository, actor.tenant_id, publication_id):
            publication = await self.get_publication(actor, publication_id)
            if publication.may_own_gateway_state():
                raise ConflictError(
                    "This MCP publication still owns gateway state. Unpublish it first.",
                    details={"id": publication.id},
                )
            await require_removable_record(
                self._repository, self._self_hosted_evidence, self._counted_calls,
                self._client_factory, publication,
            )
            entitlements = await self._entitlements.list_entitlements(
                actor.tenant_id, resource_id=publication.mcp_server_id
            )
            if entitlements:
                raise ConflictError(
                    GRANTS_LEFT,
                    details={"entitlements": [item.id for item in entitlements]},
                )
            server = await self._repository.get_mcp_server(
                actor.tenant_id, publication.mcp_server_id
            )
            if server is not None:
                await self._repository.delete_mcp_server(
                    server,
                    self._audit(actor, "mcpServer.removed", server.id, "mcpServer"),
                )
            await self._repository.delete_mcp_publication(
                publication, self._audit(actor, "mcpPublication.removed", publication.id)
            )

    async def plan(self, actor: Actor, publication_id: str) -> PublishPlan:
        async with publication_lock(self._repository, actor.tenant_id, publication_id):
            return await self._plan(actor, publication_id)

    async def _plan(self, actor: Actor, publication_id: str) -> PublishPlan:
        publication = await self.get_publication(actor, publication_id)
        if publication.access_state == "unknown":
            raise ConflictError("Recover this publication's interrupted apply before replanning")
        gateway = await self._load_gateway(actor, publication.gateway_id)
        self._require_writable(gateway)
        client = self._client_factory(gateway.arm_resource())
        gateway = await refresh_policy_gateway(client, gateway)
        endpoint = await self._load_endpoint(actor, publication.mcp_endpoint_id)
        self._validate_endpoint(endpoint)
        runtime = await self._publication_runtime(publication, gateway, endpoint)
        catalog = await load_environment_catalog(self._environments, actor.tenant_id)
        verdict = permits(catalog, gateway.environment, endpoint.environment)
        refuse_blocked_pairing(verdict)
        environment_fingerprint = compatibility_fingerprint(
            catalog, gateway.environment, endpoint.environment
        )
        await self._reject_live_collisions(actor.tenant_id, publication, gateway)

        snapshot, access_warnings = await self._access_snapshot(
            publication, endpoint, gateway=gateway
        )
        policy = _policy_documents(
            publication,
            snapshot,
            backend_auth=endpoint.auth_mode,
            backend_audience=endpoint.resource_audience,
            runtime=runtime,
        )
        require_supported_limits(
            assess_gateway_policy_capabilities(gateway.id, gateway.capabilities.sku_name),
            required_emitted_policies(
                policy.fragment_xml, policy.api_policy_xml, policy.metadata_policy_xml
            ),
            boundary="plan",
        )
        resource = gateway.arm_resource()
        client = self._client_factory(resource)
        steps = await self._steps(publication, endpoint, client, resource, snapshot=snapshot)
        runtime_review, runtime_snapshot, runtime_steps = (
            await self._review_runtime(
                publication, gateway, runtime, client, endpoint, policy, snapshot, actor.object_id
            )
            if runtime else (None, None, [])
        )
        if runtime_steps:
            steps[-1:-1] = runtime_steps
        warnings = [*self._warnings(publication, gateway, endpoint, snapshot)]
        if verdict.level == VerdictLevel.WARNING and verdict.reason not in warnings:
            warnings.append(verdict.reason)
        warnings.extend(item for item in access_warnings if item not in warnings)
        plan = PublishPlan(
            id=new_id("publishplan"),
            tenant_id=actor.tenant_id,
            publication_id=publication.id,
            target="mcp",
            gateway_id=gateway.id,
            digest=self._target_digest(mcp_publication_digest(
                publication,
                endpoint,
                policy,
                snapshot,
                environment_fingerprint=environment_fingerprint,
            ), runtime_snapshot, runtime_steps),
            steps=steps,
            facets=policy.facets,
            policy_content_sha256=policy.content_sha256,
            warnings=warnings,
            actor_object_id=actor.object_id,
            mcp_access_snapshot=snapshot,
            runtime_review=runtime_review,
            runtime_snapshot=runtime_snapshot,
            previous_access_version=(
                publication.applied_access.version if publication.applied_access else None
            ),
        )
        plan.review = build_review(publication, plan, snapshot)
        await self._repository.save_publish_plan(plan)
        await self._repository.record_mcp_publication_state(
            publication.model_copy(
                update={
                    "status": (
                        publication.status
                        if publication.status == PublicationStatus.PUBLISHED
                        else PublicationStatus.PLANNED
                    ),
                    "last_plan_id": plan.id,
                    "last_plan_digest": plan.digest,
                    "updated_at": utc_now(),
                }
            )
        )
        return plan

    async def get_plan(self, actor: Actor, plan_id: str) -> PublishPlan:
        plan = await self._repository.get_publish_plan(actor.tenant_id, plan_id)
        if plan is None or plan.target != "mcp":
            raise NotFoundError("MCP publish plan was not found", details={"id": plan_id})
        return plan

    async def apply(self, actor: Actor, publication_id: str, plan_id: str | None) -> PublishRun:
        owner = new_id("publishrun")
        await self._repository.acquire_publication_lock(actor.tenant_id, publication_id, owner)
        self._active.add(publication_id)
        publication: McpPublication | None = None
        try:
            publication = await self.get_publication(actor, publication_id)
            await self._acquire_metadata_lock(publication, owner)
            return await self._apply_locked(actor, publication_id, plan_id, owner)
        except BaseException:
            self._active.discard(publication_id)
            if publication is not None:
                await release_if_held(
                    self._repository, actor.tenant_id, self._metadata_lock_id(publication), owner
                )
            await release_if_held(self._repository, actor.tenant_id, publication_id, owner)
            raise

    async def _apply_locked(
        self, actor: Actor, publication_id: str, plan_id: str | None, owner: str
    ) -> PublishRun:
        publication = await self.get_publication(actor, publication_id)
        if publication.access_state == "unknown":
            raise ConflictError("Recover this publication's interrupted apply before applying")
        gateway = await self._load_gateway(actor, publication.gateway_id)
        self._require_writable(gateway)
        client = self._client_factory(gateway.arm_resource())
        gateway = await refresh_policy_gateway(client, gateway)
        endpoint = await self._load_endpoint(actor, publication.mcp_endpoint_id)
        self._validate_endpoint(endpoint)
        runtime = await self._publication_runtime(publication, gateway, endpoint)
        resolved = plan_id or publication.last_plan_id
        if not resolved:
            raise ConflictError("Plan this MCP publication before applying it.")
        plan = await self.get_plan(actor, resolved)
        if plan.operation != "publish" or any(
            step.action == PublishAction.DELETE for step in plan.steps
        ):
            # Plans saved before unpublishing was planned carry no operation, only delete steps.
            raise ConflictError(
                "That plan unpublishes this MCP server, and apply runs only publish plans. Plan "
                "the publication to publish it.",
                details={"planId": plan.id, "operation": "unpublish"},
            )
        if plan.publication_id != publication.id or plan.id != publication.last_plan_id:
            raise ConflictError("This is not the latest plan for this MCP publication; plan again.")
        catalog = await load_environment_catalog(self._environments, actor.tenant_id)
        verdict = permits(catalog, gateway.environment, endpoint.environment)
        refuse_blocked_pairing(verdict)
        environment_fingerprint = compatibility_fingerprint(
            catalog, gateway.environment, endpoint.environment
        )
        snapshot, _ = await self._access_snapshot(
            publication, endpoint, gateway=gateway, boundary="apply"
        )
        policy = _policy_documents(
            publication,
            snapshot,
            backend_auth=endpoint.auth_mode,
            backend_audience=endpoint.resource_audience,
            runtime=runtime,
        )
        require_supported_limits(
            assess_gateway_policy_capabilities(gateway.id, gateway.capabilities.sku_name),
            required_emitted_policies(
                policy.fragment_xml, policy.api_policy_xml, policy.metadata_policy_xml
            ),
            boundary="apply",
        )
        runtime_snapshot: AppliedSelfHostedRuntime | None = None
        runtime_steps: list[PublishPlanStep] = []
        if runtime:
            review, runtime_snapshot, runtime_steps = await self._review_runtime(
                publication, gateway, runtime, client, endpoint, policy, snapshot, actor.object_id
            )
            if runtime_snapshot is None or runtime_snapshot != plan.runtime_snapshot:
                raise ConflictError(
                    "The selected self-hosted MCP runtime is not verified for this plan.",
                    details={"blockers": review.blockers, "reason": "localGatewayNotReady"},
                )
            if runtime_steps != [step for step in plan.steps if step.kind in _EXACT_KINDS]:
                raise ConflictError("The reviewed MCP runtime attachments or binding changed.")
        if (
            self._target_digest(mcp_publication_digest(
                publication,
                endpoint,
                policy,
                snapshot,
                environment_fingerprint=environment_fingerprint,
            ), runtime_snapshot, runtime_steps)
            != plan.digest
        ):
            raise ConflictError(
                "This MCP publication changed after the plan was produced. Re-plan it and "
                "review the new changes before applying."
            )
        run = self._claim(actor, publication, plan, owner)
        # If an operator released this lock meanwhile, stop before anything is saved.
        await self._assert_lock(publication, run)
        await save_new_run(self._repository, run)
        await self._mark_applying(publication, run.id)
        resource = gateway.arm_resource()
        self._spawn(self._run_apply(
            publication, gateway, endpoint, plan, policy, run, resource, runtime,
        ))
        return run

    async def plan_unpublish(self, actor: Actor, publication_id: str) -> PublishPlan:
        """Plan what unpublishing removes and whose access it ends, without removing anything.

        Like model unpublishing: the plan lists the resources MOSAIC created, in deletion order,
        and carries the access last applied. It changes nothing on the publication, and unpublish
        runs it only while :func:`mcp_unpublish_digest` still matches.
        """

        async with publication_lock(self._repository, actor.tenant_id, publication_id):
            publication = await self.get_publication(actor, publication_id)
            gateway = await self._load_gateway(actor, publication.gateway_id)
            self._require_writable(gateway)
            removals = self._unpublish_removals(publication)
            if publication.is_self_hosted() and publication.runtime_target is not None:
                runtime = await require_runtime(
                    self._repository, gateway, publication.runtime_target,
                )
                if runtime.mcp_discovery_link and any(
                    _is_shared_metadata_api(item.kind, item.name) for item in removals
                ):
                    index = next(
                        i for i, item in enumerate(removals)
                        if _is_shared_metadata_api(item.kind, item.name)
                    )
                    removals.insert(index, PublishedResource(
                        kind=PublishedResourceKind.GATEWAY_API, name=MCP_METADATA_API_NAME,
                        resource_id=runtime.mcp_discovery_link, created_by_mosaic=True,
                    ))
            if not removals:
                raise ConflictError(
                    "MOSAIC did not create gateway resources for this MCP publication, so there "
                    "is nothing to remove.",
                    details={"id": publication.id},
                )
            plan = PublishPlan(
                id=new_id("publishplan"),
                tenant_id=actor.tenant_id,
                publication_id=publication.id,
                target="mcp",
                operation="unpublish",
                gateway_id=gateway.id,
                digest=mcp_unpublish_digest(publication),
                steps=[
                    PublishPlanStep(
                        kind=item.kind,
                        name=item.name,
                        action=PublishAction.DELETE,
                        reason=_removal_reason(publication, item),
                        resource_id=item.resource_id,
                        existed=True,
                    )
                    for item in removals
                ],
                warnings=[
                    "Before it deletes anything, MOSAIC replaces the MCP API's policy with one "
                    "that refuses every call, so callers are cut off first.",
                    *(
                        [
                            f"API {MCP_METADATA_API_NAME} serves sign-in metadata for every MCP "
                            "server MOSAIC publishes on this gateway. Unpublishing deletes it only "
                            "if no other MCP server still uses it."
                        ]
                        if any(_is_shared_metadata_api(item.kind, item.name) for item in removals)
                        else []
                    ),
                    *(
                        f"MOSAIC didn't create {_resource_label(publication, item)}, so it stays "
                        "in API Management."
                        for item in publication.resources
                        if not item.created_by_mosaic
                    ),
                ],
                actor_object_id=actor.object_id,
                mcp_access_snapshot=publication.applied_access,
                runtime_snapshot=publication.applied_runtime,
            )
            plan.review = build_review(publication, plan, publication.applied_access)
            await self._repository.save_publish_plan(plan)
            return plan

    async def unpublish(
        self, actor: Actor, publication_id: str, plan_id: str | None = None
    ) -> PublishRun:
        """Run a reviewed unpublish plan: exactly its steps, and only if it still matches."""

        if not plan_id:
            raise ConflictError(
                "Review what unpublishing removes before you unpublish. Plan the unpublish, check "
                "the resources and grants it lists, then unpublish that plan.",
                details={"id": publication_id, "reason": "planRequired"},
            )
        owner = new_id("publishrun")
        await self._repository.acquire_publication_lock(actor.tenant_id, publication_id, owner)
        self._active.add(publication_id)
        publication: McpPublication | None = None
        try:
            publication = await self.get_publication(actor, publication_id)
            await self._acquire_metadata_lock(publication, owner)
            gateway = await self._load_gateway(actor, publication.gateway_id)
            self._require_writable(gateway)
            plan = await self._repository.get_publish_plan(actor.tenant_id, plan_id)
            if (
                plan is None
                or plan.target != "mcp"
                or plan.operation != "unpublish"
                or plan.publication_id != publication.id
            ):
                raise NotFoundError("MCP unpublish plan was not found", details={"id": plan_id})
            if mcp_unpublish_digest(publication) != plan.digest or (
                publication.is_self_hosted()
                and plan.runtime_snapshot != publication.applied_runtime
            ):
                raise ConflictError(
                    "This MCP publication changed after its unpublish plan was made, so the plan "
                    "no longer says what unpublishing removes or who loses access. Review a new "
                    "plan before you unpublish.",
                    details={"planId": plan.id, "reason": "stalePlan"},
                )
            run = self._claim(actor, publication, plan, owner)
            if publication.is_self_hosted() and publication.runtime_target is not None:
                # Refused before the run is saved, so no lock is left to recover.
                run.fence_basis = await self._require_fence(
                    publication, self._client_factory(gateway.arm_resource()),
                    await require_runtime(self._repository, gateway, publication.runtime_target),
                )
            # If an operator released this lock meanwhile, stop before anything is saved.
            await self._assert_lock(publication, run)
            await save_new_run(self._repository, run)
            await self._mark_applying(publication, run.id)
            self._spawn(self._run_unpublish(publication, gateway, plan, run))
            return run
        except BaseException:
            self._active.discard(publication_id)
            if publication is not None:
                await release_if_held(
                    self._repository, actor.tenant_id, self._metadata_lock_id(publication), owner
                )
            await release_if_held(self._repository, actor.tenant_id, publication_id, owner)
            raise

    async def list_runs(self, actor: Actor, publication_id: str) -> list[PublishRun]:
        await self.get_publication(actor, publication_id)
        return [
            run
            for run in await self._repository.list_publish_runs(actor.tenant_id, publication_id)
            if run.target == "mcp"
        ]

    async def get_run(self, actor: Actor, publication_id: str, run_id: str) -> PublishRun:
        run = await self._repository.get_publish_run(actor.tenant_id, run_id)
        if run is None or run.publication_id != publication_id or run.target != "mcp":
            raise NotFoundError("MCP publish run was not found", details={"id": run_id})
        return run

    async def recover_interrupted(
        self, actor: Actor, publication_id: str, *, run_id: str, confirm_quiesced: bool
    ) -> PublishRun:
        publication = await self._repository.get_mcp_publication(actor.tenant_id, publication_id)
        run = await self._repository.get_publish_run(actor.tenant_id, run_id)
        # Read last. If it's still this lock, no later change is in what was just read.
        owner = await self._repository.get_publication_lock(actor.tenant_id, publication_id)
        if owner != run_id:
            raise ConflictError("Recovery must name the exact run holding this publication's lock")
        on_record = publication is not None
        if has_no_run(run_id, run, "mcp", publication_id, on_record=on_record):
            unsaved = taken_for_a_run(run_id)
            diagnostic = PublishRun(
                id=run_id,
                tenant_id=actor.tenant_id,
                publication_id=publication_id,
                target="mcp",
                gateway_id=publication.gateway_id if publication else "",
                plan_id="",
                plan_digest="",
                actor_object_id=actor.object_id,
                status=PublishRunStatus.INTERRUPTED,
                errors=[
                    (RELEASED_WITHOUT_A_RUN if confirm_quiesced else NO_SAVED_RUN)
                    if unsaved else
                    "Retained mutation lock; process liveness is unknown. Confirm the original "
                    "process is stopped before releasing this lock."
                ],
            )
            if not confirm_quiesced:
                return diagnostic
            if local_mutation_active(run_id):
                raise ConflictError("This process still has an active desired-state mutation")
            if unsaved and publication_id in self._active:
                raise ConflictError("This process still has an active writer.")
            diagnostic.completed_at = utc_now()
            run = await save_release(self._repository, diagnostic)
            if has_no_run(run_id, run, "mcp", publication_id, on_record=on_record):
                if publication:
                    await self._repository.replace_published(
                        publication.model_copy(
                            update={
                                "last_plan_id": None,
                                "last_plan_digest": None,
                                "updated_at": utc_now(),
                            }
                        ),
                        self._audit(
                            actor,
                            "mcpPublication.unsavedRunRecovered" if unsaved
                            else "mcpPublication.mutationRecovered",
                            publication_id,
                        ),
                        expected=publication,
                    )
                    # Every MCP server of the gateway waits for this one. A publication whose
                    # record is gone never got as far as taking it, because removing a record
                    # needs the lock.
                    await release_if_held(
                        self._repository, actor.tenant_id, self._metadata_lock_id(publication),
                        run_id,
                    )
                await release_if_held(self._repository, actor.tenant_id, publication_id, run_id)
                return run
            # A run was saved after all, so it's recovered like any other.
            publication = await self._repository.get_mcp_publication(
                actor.tenant_id, publication_id
            )
        if (
            run is None or publication is None or run.target != "mcp"
            or run.publication_id != publication_id or run.gateway_id != publication.gateway_id
        ):
            raise ConflictError("The retained lock has no matching MCP publication/run evidence")
        if not confirm_quiesced:
            return run
        if publication_id in self._active:
            raise ConflictError("This process still has an active writer.")
        gateway = await self._load_gateway(actor, publication.gateway_id)
        self._require_writable(gateway)
        # Pre-upgrade interrupted runs may hold only the publication lock.
        await self._acquire_metadata_lock(publication, run.id)
        client = self._client_factory(gateway.arm_resource())
        writer = self._writer_factory(gateway.arm_resource())
        resources = list(publication.resources)
        self_hosted = publication.is_self_hosted()
        if self_hosted:
            resources = await self._recover_discovery_resources(publication, client, run)
            publication = publication.model_copy(update={"resources": resources})
        runtime, basis = await self._teardown_runtime(
            publication, gateway, client, recovering=True
        )
        # An unpublish keeps what allowed it, and with that the wait it already passed.
        run.fence_basis = run.fence_basis or basis
        for step in run.steps:
            if step.kind in _EXACT_KINDS:
                if runtime is None:
                    raise ConflictError("Recovery has no matching registered MCP runtime.")
                await self._recover_runtime_resource(
                    publication, runtime, client, writer, step, run, resources,
                )
                continue
            if self_hosted and (
                step.kind in _DISCOVERY_OPERATION_KINDS
                or _is_shared_metadata_api(step.kind, step.name)
            ):
                # Do not let generic recovery adopt a resource without confirmed ownership.
                continue
            if not step.created_by_mosaic or step.action == PublishAction.DELETE:
                continue
            item = self._resource_for_step(publication, step)
            if await self._exists(client, publication, item):
                resources = _merge_resources(
                    resources,
                    [
                        PublishedResource(
                            kind=step.kind,
                            name=step.name,
                            resource_id=step.resource_id,
                            created_by_mosaic=True,
                        )
                    ],
                )
        actual = publication.model_copy(update={"resources": resources})
        journal = self._recovery_journal(actual, writer, run, list(run.steps), resources)
        if runtime is not None and publication.runtime_target is not None:
            # Reading what's there took a while, so look again before callers are denied.
            await self._require_fence(
                publication, client,
                await require_runtime(self._repository, gateway, publication.runtime_target),
                recovering=True,
            )
        denied, errors = await self._establish_deny(actual, client, writer, journal)
        if not denied:
            await self._interrupted(
                actual,
                run,
                "Explicit recovery could not confirm complete denial: " + "; ".join(errors),
            )
            return await self.get_run(actor, publication_id, run.id)
        snapshot = run.mcp_access_snapshot or publication.applied_access
        safe = (
            _disabled_snapshot(snapshot).model_copy(
                update={
                    "version": max(
                        snapshot.version,
                        publication.applied_access.version if publication.applied_access else 0,
                    )
                    + 1
                }
            )
            if snapshot
            else None
        )
        message = (
            "Operator-confirmed quiescence: MCP runtime access is denied. Re-plan and review "
            "before restoring any grants."
        )
        await self._record_state(
            publication,
            status=PublicationStatus.FAILED,
            resources=resources,
            run_id=run.id,
            error=message,
            applied=False,
            access_snapshot=safe,
            access_state="failed",
        )
        recovered = run.model_copy(
            update={
                "status": PublishRunStatus.INTERRUPTED,
                "errors": [*run.errors, message],
                "completed_at": utc_now(),
                "updated_at": utc_now(),
            }
        )
        await self._repository.save_publish_run(recovered)
        current = await self.get_publication(actor, publication_id)
        await self._repository.save_mcp_publication(
            current, self._audit(actor, "mcpPublication.recovered", publication_id)
        )
        await self._release_run(publication, run)
        return recovered

    async def _recover_discovery_resources(
        self, publication: McpPublication, client: ApimClient, run: PublishRun,
    ) -> list[PublishedResource]:
        # Progress saves the run before the publication. Recover this gap in memory only;
        # the caller still has to verify the fence and the live shared discovery API.
        completed_creates = {
            (step.kind, step.name, step.resource_id)
            for step in run.steps
            if step.status == PublishStepStatus.SUCCEEDED
            and step.action == PublishAction.CREATE and step.created_by_mosaic
        }
        recovered: list[PublishedResource] = []
        for item in _desired_resources(publication):
            shared_root = _is_shared_metadata_api(item.kind, item.name)
            shared_operation = (
                item.target_api == MCP_METADATA_API_NAME and item.kind in _DISCOVERY_OPERATION_KINDS
            )
            if not (shared_root or shared_operation) or self._owns(
                publication, item.kind, item.name,
            ):
                continue
            resource_id = f"{client.resource.canonical}/{item.segment}"
            if (item.kind, item.name, resource_id) not in completed_creates:
                continue
            if shared_root or item.kind == PublishedResourceKind.API_OPERATION:
                live = (
                    await client.get_api(item.name) if shared_root
                    else await client.get_api_operation(MCP_METADATA_API_NAME, item.name)
                )
                if live is None:
                    continue
                observed_id = live.get("id")
                if live.get("name") != item.name or (
                    "id" in live
                    and (
                        not isinstance(observed_id, str)
                        or observed_id.casefold() != resource_id.casefold()
                    )
                ):
                    kind = "API" if shared_root else "operation"
                    raise ConflictError(f"The live MCP discovery {kind} identity has changed.")
            elif await client.get_operation_policy(
                MCP_METADATA_API_NAME, item.name, strict=True,
            ) is None:
                continue
            recovered.append(PublishedResource(
                kind=item.kind, name=item.name, resource_id=resource_id, created_by_mosaic=True,
            ))
        return _merge_resources(publication.resources, recovered)

    async def _recover_runtime_resource(
        self, publication: McpPublication, runtime: SelfHostedGateway, client: ApimClient,
        writer: ApimWriter, step: PublishStepResult, run: PublishRun,
        resources: list[PublishedResource],
    ) -> None:
        item = next((
            item for item in self._runtime_resources(publication, runtime)
            if item.kind == step.kind and item.name == step.name
        ), None)
        if item is None or step.resource_id != writer.resource_id(item.segment):
            raise ConflictError("The recovery journal names a different MCP runtime resource.")
        if step.write_outcome not in {"pending", "created"}:
            return
        live = await self._live_runtime_resource(client, runtime, item)
        if live is None:
            return
        if step.write_outcome == "pending":
            raise ConflictError("Resolve the unconfirmed MCP resource before recovering ownership.")
        if item.kind == PublishedResourceKind.PUBLICATION_BINDING and not matching_binding(
            live, binding_value(publication, runtime.gateway_name),
        ):
            raise ConflictError("The APIM MCP binding has drifted.")
        if item.kind == PublishedResourceKind.GATEWAY_API and item.name == MCP_METADATA_API_NAME:
            if runtime.mcp_discovery_link not in {None, step.resource_id}:
                raise ConflictError("The recorded MCP discovery attachment has changed.")
            if runtime.mcp_discovery_link is None:
                await self._record_discovery_link(publication, runtime, step.resource_id, run)
        else:
            resources[:] = _merge_resources(resources, [PublishedResource(
                kind=item.kind, name=item.name, resource_id=step.resource_id,
                created_by_mosaic=True,
            )])

    async def reap_stale_publish_runs(self, tenant_id: str) -> int:
        stale = await self._repository.list_unfinished_publish_runs(tenant_id)
        active = set(self._active)
        reaped = 0
        for run in stale:
            if run.target != "mcp" or run.publication_id in active:
                continue
            if await self._repository.get_publication_lock(tenant_id, run.publication_id):
                continue
            completed = utc_now()
            await self._repository.save_publish_run(
                run.model_copy(
                    update={
                        "status": PublishRunStatus.FAILED,
                        "completed_at": completed,
                        "errors": [*run.errors, STALE_RUN_MESSAGE],
                        "updated_at": completed,
                    }
                )
            )
            publication = await self._repository.get_mcp_publication(tenant_id, run.publication_id)
            if publication and publication.status == PublicationStatus.APPLYING:
                await self._repository.record_mcp_publication_state(
                    publication.model_copy(
                        update={
                            "status": PublicationStatus.FAILED,
                            "last_error": STALE_RUN_MESSAGE,
                            "access_state": "unknown",
                            "updated_at": completed,
                        }
                    )
                )
            reaped += 1
        return reaped

    async def wait_for_idle(self) -> None:
        await asyncio.gather(*tuple(self._tasks), return_exceptions=True)
        if self._task_failures:
            error = self._task_failures.pop(0)
            self._task_failures.clear()
            raise error

    async def _load_gateway(self, actor: Actor, gateway_id: str) -> Gateway:
        gateway = await self._repository.get_gateway(actor.tenant_id, gateway_id)
        if gateway is None:
            raise NotFoundError("Gateway was not found", details={"id": gateway_id})
        return gateway

    async def _load_endpoint(self, actor: Actor, endpoint_id: str) -> McpEndpoint:
        endpoint = await self._endpoints.get_endpoint(actor.tenant_id, endpoint_id)
        if endpoint is None:
            raise NotFoundError("MCP endpoint was not found", details={"id": endpoint_id})
        return endpoint

    @staticmethod
    def _require_runtime_profile(
        gateway: Gateway, runtime: SelfHostedGateway, endpoint: McpEndpoint
    ) -> None:
        if (
            gateway.azure_cloud != "commercial"
            or (gateway.capabilities.sku_name or "").casefold() != "developer"
            or runtime.image_version != SELF_HOSTED_IMAGE
        ):
            raise ValidationError(
                f"Self-hosted MCP requires Commercial Developer APIM and image {SELF_HOSTED_IMAGE}."
            )
        if (
            endpoint.auth_mode != McpAuthMode.MANAGED_IDENTITY
            or endpoint.capabilities.transport_type != McpTransportType.STREAMABLE
            or not endpoint.resource_audience
        ):
            raise ValidationError(
                "Choose a confirmed Streamable HTTP MCP backend with a workload identity audience."
            )

    async def _compatible_runtime(self, publication: McpPublication) -> list[McpPublication]:
        others = await self._repository.list_mcp_publications(
            publication.tenant_id, gateway_id=publication.gateway_id
        )
        choice = publication.runtime_target
        local_id = choice.runtime_id if choice is not None else None
        for other in others:
            if other.id == publication.id:
                continue
            target = other.runtime_target
            if (target.runtime_id if target else None) != local_id:
                raise ConflictError(
                    "This APIM service's MCP sign-in metadata cannot be shared across runtimes. "
                    "Use a parent whose MCP publications all select this same runtime."
                )
        return others

    async def _publication_runtime(
        self, publication: McpPublication, gateway: Gateway, endpoint: McpEndpoint
    ) -> SelfHostedGateway | None:
        await self._compatible_runtime(publication)
        if not publication.is_self_hosted() or publication.runtime_target is None:
            return None
        if _uses_legacy_metadata(publication) or publication.model_caller_id is not None:
            raise ConflictError("This MCP publication cannot use the bounded self-hosted profile.")
        runtime = await require_runtime(self._repository, gateway, publication.runtime_target)
        self._require_runtime_profile(gateway, runtime, endpoint)
        return runtime

    @staticmethod
    def _target_digest(
        digest: str, snapshot: AppliedSelfHostedRuntime | None, steps: list[PublishPlanStep],
    ) -> str:
        if not steps:
            return digest
        return fingerprint({
            "intent": digest, "runtime": snapshot.model_dump(mode="json") if snapshot else None,
            "resources": [step.model_dump(mode="json") for step in steps],
        })

    @staticmethod
    def _runtime_resources(
        publication: McpPublication, runtime: SelfHostedGateway,
    ) -> tuple[_Resource, _Resource, _Resource]:
        marker = binding_name(publication)
        return (
            _Resource(PublishedResourceKind.PUBLICATION_BINDING, marker, f"namedValues/{marker}"),
            _Resource(PublishedResourceKind.GATEWAY_API, publication.api_name,
                      gateway_api_segment(runtime.gateway_name, publication.api_name)),
            _Resource(PublishedResourceKind.GATEWAY_API, MCP_METADATA_API_NAME,
                      gateway_api_segment(runtime.gateway_name, MCP_METADATA_API_NAME)),
        )

    async def _check_runtime_links(
        self, publication: McpPublication, gateway: Gateway, runtime: SelfHostedGateway,
        client: ApimClient, *, detached: str | None = None,
    ) -> None:
        selected_seen = False
        for row in await client.list_self_hosted_gateways():
            candidate = child_candidate(gateway, row)
            selected = candidate.gateway_name.casefold() == runtime.gateway_name.casefold()
            selected_seen |= selected
            for name in (publication.api_name, MCP_METADATA_API_NAME):
                if selected and detached != name:
                    continue
                if await client.get_gateway_api(candidate.gateway_name, name) is not None:
                    raise ConflictError("Another gateway attachment prevents safe MCP publication.")
        # A gateway resource that was deleted took its links with it.
        if not selected_seen and runtime.gone is None:
            raise ConflictError("APIM inventory does not include the selected MCP runtime.")

    @staticmethod
    async def _live_runtime_resource(
        client: ApimClient, runtime: SelfHostedGateway, item: _Resource
    ) -> JsonObject | None:
        if item.kind == PublishedResourceKind.PUBLICATION_BINDING:
            return await client.get_named_value(item.name)
        return await client.get_gateway_api(runtime.gateway_name, item.name)

    @staticmethod
    def _runtime_scope(
        runtime: SelfHostedGateway, publication: McpPublication, endpoint: McpEndpoint,
        inherited: str | None,
    ) -> str:
        return fingerprint({
            "runtime": runtime_fingerprint(runtime), "rules": MCP_RUNTIME_RULES,
            "publication": publication.id, "path": publication.api_path,
            # The URL alone doesn't say how the runtime signs in there.
            "backend": _backend_url(endpoint), "backendAuth": str(endpoint.auth_mode),
            "backendAudience": endpoint.resource_audience,
            "inherited": inherited, "binding": binding_value(publication, runtime.gateway_name),
        })

    async def _check_discovery_operations(
        self, publication: McpPublication, runtime: SelfHostedGateway, client: ApimClient,
        *, require_own_policy: str | None = None,
    ) -> None:
        root = await self._shared_metadata_api(publication, client)
        if root is None and require_own_policy is None:
            return
        if root is None or self._shared_metadata_api_drifted(root):
            raise ConflictError("The shared MCP discovery API changed outside this review.")
        peers = await self._compatible_runtime(publication)
        allowed = {publication.metadata_api_name: publication}
        allowed.update({
            item.metadata_api_name: item for item in peers if item.id != publication.id
        })
        found = False
        for row in await client.list_operations(MCP_METADATA_API_NAME, strict=True):
            name, props = row.get("name"), row.get("properties")
            owner = allowed.get(name) if isinstance(name, str) else None
            if (
                owner is None or not isinstance(props, dict)
                or not self._owns(
                    owner, PublishedResourceKind.API_OPERATION, owner.metadata_api_name,
                )
                or props.get("method") != "GET"
                or props.get("urlTemplate") != mcp_metadata_url_template(owner.api_path)
            ):
                raise ConflictError("The shared discovery API contains an unknown MCP operation.")
            if owner.id == publication.id and require_own_policy is None:
                continue
            guard = await client.get_operation_policy(
                MCP_METADATA_API_NAME, owner.metadata_api_name, strict=True,
            )
            if owner.id == publication.id:
                if require_own_policy is None or not same_policy(guard, require_own_policy):
                    raise ConflictError("The selected MCP discovery policy did not match review.")
                found = True
            elif owner.applied_access is None or not same_policy(guard, render_mcp_metadata_policy(
                owner, owner.applied_access, (runtime.gateway_name, runtime.ingress_origin),
            )):
                raise ConflictError("A sibling MCP discovery operation is not verified.")
        if require_own_policy is not None and not found:
            raise ConflictError("The selected MCP discovery operation is missing.")

    async def _review_runtime(
        self, publication: McpPublication, gateway: Gateway, runtime: SelfHostedGateway,
        client: ApimClient, endpoint: McpEndpoint, policy: McpPolicyDocuments,
        snapshot: McpAccessSnapshot | None, actor_object_id: str,
    ) -> tuple[SelfHostedRuntimeReview, AppliedSelfHostedRuntime | None, list[PublishPlanStep]]:
        child = await client.get_self_hosted_gateway(runtime.gateway_name)
        if child is None:
            raise ConflictError("The selected MCP runtime no longer exists in APIM.")
        child_candidate(gateway, child, expected_name=runtime.gateway_name)
        await self._check_runtime_links(publication, gateway, runtime, client)
        await self._check_discovery_operations(publication, runtime, client)
        resources = self._runtime_resources(publication, runtime)
        steps = []
        for item, reason in zip(resources, (
            "Record the registered MCP endpoint and runtime in APIM.",
            "Attach the native MCP API to the selected runtime.",
            "Attach the shared OAuth discovery API to the selected runtime.",
        ), strict=True):
            exact = f"{client.resource.canonical}/{item.segment}"
            live = await self._live_runtime_resource(client, runtime, item)
            owned = runtime.mcp_discovery_link == exact if item == resources[-1] else any(
                record.created_by_mosaic and record.kind == item.kind
                and record.resource_id == exact
                for record in publication.resources
            )
            if (live is not None) != owned or (
                item == resources[0] and live is not None
                and not matching_binding(live, binding_value(publication, runtime.gateway_name))
            ):
                raise ConflictError("An unowned or missing MCP runtime resource prevents review.")
            steps.append(PublishPlanStep(
                kind=item.kind, name=item.name, resource_id=exact, existed=owned,
                action=PublishAction.NO_CHANGE if owned else PublishAction.CREATE,
                reason="Retain the existing owned resource." if owned else reason, stage="policy",
            ))
        inherited = await client.get_service_policy(strict=True)
        scope = self._runtime_scope(runtime, publication, endpoint, inherited)
        qualification = await qualify(
            self._self_hosted_evidence, publication, snapshot, actor_object_id, scope,
            rules=MCP_RUNTIME_RULES,
            limits=policy_limits(policy.fragment_xml, policy.api_policy_xml), gone=runtime.gone,
        )
        blockers = list(qualification.blockers)
        if not simple_service_policy(inherited):
            blockers.insert(0, "Custom parent policy is outside the first self-hosted MCP profile.")
        if not runtime.image_digest:
            blockers.insert(0, "Record the running image digest before qualifying it.")
        permissions = await client.effective_permissions()
        if not all(arm_permits(permissions or [], action) for action in RUNTIME_ACTIONS):
            blockers.insert(0, "APIM association and binding permissions are unconfirmed.")
        parent_origin = str(gateway.capabilities.gateway_url).rstrip("/")
        if parent_origin.lower() == runtime.ingress_origin:
            blockers.insert(0, "The registered ingress is the parent Azure-managed ingress.")
        review = SelfHostedRuntimeReview(
            runtime_id=runtime.id, gateway_name=runtime.gateway_name,
            image_version=runtime.image_version, ingress_origin=runtime.ingress_origin,
            parent_name=gateway.name, parent_resource_id=client.resource.canonical,
            parent_ingress=parent_origin, api_name=publication.api_name,
            association_id=steps[1].resource_id, binding_id=steps[0].resource_id,
            discovery_association_id=steps[2].resource_id,
            operation_path=mcp_server_url("", publication.api_path),
            discovery_path=f"/{mcp_metadata_path(publication.api_path)}",
            blockers=blockers,
            stage=qualification.stage, narrowing=qualification.narrowing,
            applied_stage=(
                publication.applied_runtime.stage
                if publication.applied_runtime and publication.access_state == "applied" else None
            ),
            checks=qualification.checks, limits=qualification.limits,
            observed_limits=qualification.observed_limits,
        )
        applied = (
            None if blockers
            else applied_runtime_snapshot(runtime, scope, qualification, actor_object_id)
        )
        return review, applied, steps

    _require_writable = staticmethod(require_writable)

    @staticmethod
    def _validate_endpoint(endpoint: McpEndpoint) -> None:
        refuse_azure_service(str(endpoint.endpoint))
        if endpoint.auth_mode == McpAuthMode.API_KEY:
            raise ValidationError(
                "MOSAIC can't forward an API key to an MCP server yet; register it with managed "
                "identity or no authentication."
            )
        if endpoint.auth_mode == McpAuthMode.MANAGED_IDENTITY and not endpoint.resource_audience:
            raise ValidationError("Managed identity MCP endpoints need a resource audience.")
        if endpoint.auth_mode == McpAuthMode.MANAGED_IDENTITY:
            require_mcp_audience(str(endpoint.endpoint), endpoint.resource_audience)
        if endpoint.capabilities.transport_type == McpTransportType.SSE:
            raise ValidationError("MOSAIC can publish only streamable MCP servers.")
        if endpoint.status == McpEndpointStatus.UNSUPPORTED_TRANSPORT:
            raise ValidationError("This MCP server uses an unsupported transport.")
        # Refuse a URL that no backend URL serves through API Management.
        _backend_url(endpoint)

    async def _materialize_mcp_server(self, actor: Actor, publication: McpPublication) -> McpServer:
        existing = await self._repository.get_mcp_server(actor.tenant_id, publication.mcp_server_id)
        if existing and existing.publication_id not in {None, publication.id}:
            raise ConflictError("This MCP server already belongs to a different publication")
        endpoint = await self._load_endpoint(actor, publication.mcp_endpoint_id)
        changes: dict[str, Any] = {
            "publication_id": publication.id,
            "display_name": publication.display_name,
            "path": publication.api_path,
            "protocols": ["https"],
            "kind": McpServerKind.PASSTHROUGH,
            "transport_type": McpTransportType.STREAMABLE,
            "endpoints": [McpServerRoute(name="message", uri_template="/mcp")],
            "tool_count": endpoint.inventory.tools,
            "subscription_required": publication.azure_cloud == "government",
            "selection": "manual",
            "imported_by": actor.object_id,
            "updated_at": utc_now(),
        }
        if existing:
            record = existing.model_copy(update=changes)
        else:
            record = McpServer(
                id=publication.mcp_server_id,
                tenant_id=publication.tenant_id,
                gateway_id=publication.gateway_id,
                api_name=publication.api_name,
                service_url=None,
                product_names=[],
                **changes,
            )
        return await self._repository.save_mcp_server(
            record, self._audit(actor, "mcpServer.publicationLinked", record.id, "mcpServer")
        )

    async def _reject_desired_collisions(
        self, actor: Actor, publication: McpPublication, gateway: Gateway
    ) -> None:
        names = {
            publication.api_name,
            publication.backend_name,
            publication.fragment_name,
            publication.metadata_api_name,
        }
        for model_publication in await self._repository.list_publications(
            actor.tenant_id, gateway_id=gateway.id
        ):
            if (
                model_publication.api_name in names
                or model_publication.backend_name in names
                or model_publication.fragment_name in names
            ):
                raise ConflictError("A model publication already uses one of these APIM names.")
            if (
                model_publication.api_path.strip("/").casefold()
                == publication.api_path.strip("/").casefold()
            ):
                raise ConflictError("A model publication already uses this API path.")
        for mcp_publication in await self._repository.list_mcp_publications(
            actor.tenant_id, gateway_id=gateway.id
        ):
            if mcp_publication.id == publication.id:
                continue
            if (
                mcp_publication.api_name in names
                or mcp_publication.backend_name in names
                or mcp_publication.fragment_name in names
                or mcp_publication.metadata_api_name in names
            ):
                raise ConflictError("An MCP publication already uses one of these APIM names.")
            if (
                mcp_publication.api_path.strip("/").casefold()
                == publication.api_path.strip("/").casefold()
            ):
                raise ConflictError("An MCP publication already uses this API path.")
        existing_server = await self._repository.get_mcp_server(
            actor.tenant_id, publication.mcp_server_id
        )
        if existing_server and existing_server.publication_id != publication.id:
            raise ConflictError("An MCP server record with this deterministic ID already exists.")
        observed = await self._repository.list_observed(
            ObservedApi, actor.tenant_id, gateway.id, "observedApi"
        )
        paths = {
            publication.api_path.strip("/").casefold(),
            mcp_metadata_api_path(publication.api_path).strip("/").casefold(),
        }
        clash = next(
            (item for item in observed if item.path.strip("/").casefold() in paths),
            None,
        )
        if clash:
            raise ConflictError(
                "Another API in this gateway is already served at a planned MCP path.",
                details={"conflictingApi": clash.name},
            )
        self._reject_metadata_route_conflicts(
            publication, [(item.name, item.path) for item in observed]
        )

    def _reject_metadata_route_conflicts(
        self, publication: McpPublication, apis: list[tuple[str, str]]
    ) -> None:
        """Refuse APIs that would stop the shared metadata API serving this publication.

        API Management routes a request to the API whose path is the longest prefix of the
        request's path, and within a blank-path API only to its defined operations. So the shared
        metadata API answers ``/.well-known/oauth-protected-resource/{api_path}/mcp`` only while no
        other API's path is a prefix of it, and only one API can have the blank path. A legacy
        publication's own metadata API has the longest such prefix, so these checks don't apply to
        it.
        """

        if _uses_legacy_metadata(publication):
            return
        target = mcp_metadata_path(publication.api_path)
        for raw_name, raw_path in apis:
            name = raw_name.split(";", 1)[0]
            path = raw_path.strip("/")
            if name == MCP_METADATA_API_NAME:
                if path:
                    raise ConflictError(
                        f"API {MCP_METADATA_API_NAME} is served at /{path}, not at the gateway's "
                        "blank path. MOSAIC keeps that name for the API that serves MCP sign-in "
                        "metadata, and won't change an API it can't vouch for. Rename or delete "
                        "that API, then plan again.",
                        details={"conflictingApi": name, "path": path},
                    )
                continue
            if not path:
                raise ConflictError(
                    f"API {name} already uses this gateway's blank path. MOSAIC serves MCP "
                    f"sign-in metadata from its own blank-path API, {MCP_METADATA_API_NAME}, and "
                    "API Management allows only one API with that path. Give that API a path, "
                    "then plan again.",
                    details={"conflictingApi": name},
                )
            if _serves_under(path, target):
                raise ConflictError(
                    f"API {name} at /{path} would receive requests for this server's sign-in "
                    f"metadata at /{target}, so MCP clients couldn't discover where to sign in. "
                    "Move that API, or publish this server at another path.",
                    details={"conflictingApi": name, "path": path},
                )

    async def _shared_metadata_api_recorded(self, publication: McpPublication) -> bool:
        """Whether a MOSAIC MCP publication on this gateway recorded the shared metadata API.

        Every publication that serves its metadata through the shared API records it as created by
        MOSAIC, a fact first recorded by the apply that created it and carried forward by each one
        that reused it. MOSAIC never infers that ownership from the API's name.
        """

        def holds(item: McpPublication) -> bool:
            return any(
                _is_shared_metadata_api(resource.kind, resource.name) and resource.created_by_mosaic
                for resource in item.resources
            )

        if holds(publication):
            return True
        return any(
            holds(item)
            for item in await self._repository.list_mcp_publications(
                publication.tenant_id, gateway_id=publication.gateway_id
            )
        )

    async def _shared_metadata_api(
        self, publication: McpPublication, client: ApimClient
    ) -> JsonObject | None:
        """The live shared metadata API, or ``None``. Refuses one MOSAIC can't vouch for."""

        live = await client.get_api(MCP_METADATA_API_NAME)
        if live is None:
            return None
        path = _api_path(live)
        if path:
            raise ConflictError(
                f"API {MCP_METADATA_API_NAME} is served at /{path}, not at the gateway's blank "
                "path. MOSAIC keeps that name for the API that serves MCP sign-in metadata, and "
                "won't change an API it can't vouch for. Rename or delete that API, then plan "
                "again.",
                details={"conflictingApi": MCP_METADATA_API_NAME, "path": path},
            )
        if not await self._shared_metadata_api_recorded(publication):
            raise ConflictError(
                f"API {MCP_METADATA_API_NAME} is in this gateway, but no MOSAIC MCP publication "
                "recorded creating it, so MOSAIC won't use or change it. Delete that API if "
                "nothing else needs it, then plan again.",
                details={"conflictingApi": MCP_METADATA_API_NAME},
            )
        if await client.get_api_policy(
            MCP_METADATA_API_NAME, strict=publication.is_self_hosted(),
        ) is not None:
            raise ConflictError(
                f"API {MCP_METADATA_API_NAME} has an API-scoped policy. The shared metadata API "
                "must not have one because it can change metadata responses; remove that policy "
                "and plan again.",
                details={"conflictingApi": MCP_METADATA_API_NAME, "resource": "apiPolicy"},
            )
        return live

    @staticmethod
    def _shared_metadata_api_drifted(live: JsonObject) -> bool:
        properties = live.get("properties")
        protocols = properties.get("protocols") if isinstance(properties, dict) else None
        service_url = properties.get("serviceUrl") if isinstance(properties, dict) else None
        return (
            not isinstance(properties, dict)
            or properties.get("subscriptionRequired") is not False
            or protocols != ["https"]
            or service_url not in (None, "")
        )

    async def _reject_live_collisions(
        self, tenant_id: str, publication: McpPublication, gateway: Gateway
    ) -> None:
        resource = gateway.arm_resource()
        client = self._client_factory(resource)
        for item in _desired_resources(publication):
            if _is_shared_metadata_api(item.kind, item.name):
                await self._shared_metadata_api(publication, client)
                continue
            if await self._exists(client, publication, item) and not self._owns(
                publication, item.kind, item.name
            ):
                raise ConflictError(
                    "MOSAIC will not replace API Management resources it does not own.",
                    details={"kind": str(item.kind), "name": item.name},
                )
        owned_apis = {
            item.name
            for item in publication.resources
            if item.kind == PublishedResourceKind.API and item.created_by_mosaic
        }
        if not _uses_legacy_metadata(publication):
            self._reject_metadata_route_conflicts(
                publication,
                [
                    (_api_name(api), _api_path(api))
                    for api in await client.list_apis()
                    if _api_name(api) not in owned_apis
                ],
            )
        observed = await self._repository.list_observed(
            ObservedApi, tenant_id, gateway.id, "observedApi"
        )
        paths = {
            publication.api_path.strip("/").casefold(),
            mcp_metadata_api_path(publication.api_path).strip("/").casefold(),
        }
        clash = next(
            (
                item
                for item in observed
                if item.path.strip("/").casefold() in paths and item.name not in owned_apis
            ),
            None,
        )
        if clash:
            raise ConflictError(
                "Another API in this gateway is already served at a planned MCP path.",
                details={"conflictingApi": clash.name},
            )

    async def _access_snapshot(
        self, publication: McpPublication, endpoint: McpEndpoint, *,
        gateway: Gateway | None = None, boundary: PolicyBoundary = "plan",
    ) -> tuple[McpAccessSnapshot, list[str]]:
        if gateway is None:
            gateway = await self._repository.get_gateway(
                publication.tenant_id, publication.gateway_id
            )
        if gateway is None or gateway.azure_cloud != endpoint.azure_cloud:
            raise ValidationError("A gateway and its MCP backend must be in the same Azure cloud.")
        government = gateway.azure_cloud == "government"
        host_cloud = known_azure_host_cloud(str(endpoint.endpoint))
        if host_cloud is not None and host_cloud != gateway.azure_cloud:
            raise ValidationError("The MCP backend hostname belongs to another Azure cloud.")
        if government and endpoint.auth_mode != McpAuthMode.MANAGED_IDENTITY:
            raise ValidationError("Government MCP backends require Government managed identity.")
        if government and (endpoint.resource_audience or "").rstrip("/").removesuffix(
            "/.default"
        ).casefold() in {
            "https://cognitiveservices.azure.com",
            "https://ai.azure.com",
            "https://management.azure.com",
            "https://graph.microsoft.com",
        }:
            raise ValidationError(
                "A Government MCP backend cannot use a commercial token audience."
            )
        if not self._runtime_client_id and not government:
            raise ConflictError("The MCP runtime client ID is not configured.")
        warnings = [
            "This is a publication-wide batch: every direct and security-group grant listed in "
            "this snapshot will be applied together. MOSAIC groups remain desired-state only."
        ]
        grants: list[McpAccessGrant] = []
        pools: dict[str, AppliedCostCenterPool] = {}
        entitlements = await self._entitlements.list_entitlements(
            publication.tenant_id, resource_id=publication.mcp_server_id
        )
        book = await load_book(self._cost_centers, publication.tenant_id)
        saw_security_group_grant = False
        for entitlement in entitlements:
            if entitlement.resource.kind != "mcpServer":
                continue
            if entitlement.subject.kind == EntitlementSubjectKind.GROUP:
                warnings.append(
                    f"Grant {entitlement.id} names a MOSAIC group and will not be enforced."
                )
                continue
            if entitlement.enforcement is not None and entitlement.enforcement.tokens is not None:
                warnings.append(
                    f"Grant {entitlement.id} sets token limits; MCP servers are limited by calls, "
                    "so it is excluded from runtime access."
                )
                continue
            principal = await self._directory.get_principal(
                publication.tenant_id, entitlement.subject.id
            )
            if principal is None or entitlement.subject.kind != subject_kind_for(principal.kind):
                warnings.append(
                    f"Grant {entitlement.id} has a missing or mismatched principal; it is excluded "
                    "from runtime access."
                )
                continue
            intent = cost_center_intent(entitlement, principal, book, key_capable=government)
            if intent is None:
                warnings.append(
                    f"Grant {entitlement.id}'s cost center no longer exists; it is excluded from "
                    "runtime access."
                )
                continue
            charged = book.get(entitlement.cost_center_id)
            if not custom_grant_supported(
                entitlement,
                intent,
                azure_cloud=gateway.azure_cloud,
                settings=ModelAccessSettings(keys_enabled=government, entra_enabled=not government),
                group_claims_enabled=self._security_group_claims,
            ):
                warnings.append(
                    f"Grant {entitlement.id}'s custom cost-center authentication is not "
                    "supported; it is excluded from runtime access."
                )
                continue
            if (
                entitlement.managed_by != "costCenterAutomatic"
                and charged is not None
                and charged.recheck_pending(entitlement.id, entitlement.subject.id)
            ):
                # Its subject may have lost the right to charge the cost center, and MOSAIC
                # hasn't finished checking: it stays out rather than outlive that right.
                warnings.append(
                    f"Grant {entitlement.id} is waiting for MOSAIC to check that its subject "
                    f"may still charge {charged.name} ({charged.code}); it is excluded from "
                    "runtime access until then. Open the cost center and choose Check grants "
                    "again."
                )
                continue
            is_security_group = entitlement.subject.kind == EntitlementSubjectKind.SECURITY_GROUP
            if government and is_security_group:
                warnings.append(
                    f"Grant {entitlement.id} needs a direct Government key grant; "
                    "security-group bearer access is not supported."
                )
                continue
            enforcement = effective_enforcement(entitlement, intent)
            if entitlement.enabled:
                requirements = required_limit_policies(enforcement)
                if intent.pool is not None:
                    requirements += pooled_limit_policies(
                        intent.pool.monthly_tokens, intent.pool.monthly_calls,
                        field_prefix="costCenter.limits.pool",
                    )
                require_supported_limits(
                    assess_gateway_policy_capabilities(
                        gateway.id, gateway.capabilities.sku_name,
                        resource=entitlement.resource,
                    ),
                    requirements, boundary=boundary,
                )
            saw_security_group_grant = saw_security_group_grant or is_security_group
            grants.append(
                McpAccessGrant(
                    entitlement_id=entitlement.id,
                    subject=entitlement.subject,
                    object_id=(
                        principal.object_id.casefold() if is_security_group else principal.object_id
                    ),
                    display_name=principal.label or principal.object_id,
                    subscription_name=(
                        model_access_subscription_name(
                            publication.tenant_id, publication.id, entitlement.id
                        )
                        if government
                        else None
                    ),
                    keys_allowed=intent.keys_allowed,
                    revoked=entitlement.revocation is not None,
                    enabled=entitlement.enabled,
                    enforcement=enforcement,
                    limits_source="grant" if entitlement.enforcement else "costCenter",
                    intent_digest=entitlement_intent_digest(entitlement, principal, intent),
                    cost_center_id=intent.cost_center_id,
                    cost_center_code=intent.code,
                    default_cost_center=intent.default_for_subject,
                    granted_at=entitlement.created_at,
                    required_cost_center_group_id=intent.required_cost_center_group_id,
                    attribution=intent.attribution,
                )
            )
            if intent.pool is not None and intent.pool.monthly_calls is not None:
                pools[intent.cost_center_id] = AppliedCostCenterPool(
                    cost_center_id=intent.cost_center_id,
                    cost_center_code=intent.code,
                    monthly_calls=intent.pool.monthly_calls,
                )
        if saw_security_group_grant and not self._security_group_claims:
            warnings.append(
                "Group claims aren't configured for this deployment, so the gateway can't match "
                "grants to security groups."
            )
        if overlap := group_overlap_warning(grant for grant in grants if grant.enabled):
            warnings.append(overlap)
        included = {grant.entitlement_id for grant in grants}
        if publication.applied_access:
            grants.extend(
                grant.model_copy(update={"enabled": False})
                for grant in publication.applied_access.grants
                if grant.entitlement_id not in included
            )
        grants.sort(key=lambda grant: grant.entitlement_id)
        model_caller = await self._model_caller(publication, warnings)
        return (
            McpAccessSnapshot(
                version=publication.applied_access.version + 1 if publication.applied_access else 1,
                azure_cloud=gateway.azure_cloud,
                settings=ModelAccessSettings(keys_enabled=government, entra_enabled=not government),
                audience=self._runtime_client_id if not government else "",
                grants=grants,
                pools=sorted(pools.values(), key=lambda pool: pool.cost_center_id),
                model_caller=model_caller,
                tags=applied_tags(
                    await load_tags(self._cost_centers, publication.tenant_id),
                    grants,
                    tokens=not government,
                    resource=EntitlementResource(kind="mcpServer", id=publication.mcp_server_id),
                ),
            ),
            warnings,
        )

    async def _model_caller(
        self, publication: McpPublication, warnings: list[str]
    ) -> McpModelCaller | None:
        """The application the server calls models as, as the policy compiles it. See ADR 0025.

        One MOSAIC can no longer name as an application compiles to nothing, with a warning:
        attribution is never a reason to hold back the server's own access.
        """

        if publication.model_caller_id is None:
            return None
        principal = await self._directory.get_principal(
            publication.tenant_id, publication.model_caller_id
        )
        if principal is None or not _can_call_models(principal):
            warnings.append(
                "The application this MCP server calls models as is no longer one MOSAIC can "
                "name, so its model calls won't be attributed to the people it serves. Choose it "
                "again, or clear it."
            )
            return None
        caller = McpModelCaller(
            principal_id=principal.id,
            object_id=principal.object_id.lower(),
            display_name=principal.label or principal.object_id,
        )
        if not await self._has_model_grant_here(publication, principal):
            warnings.append(
                f"{caller.display_name} has no enabled direct grant on a model this gateway "
                "publishes. Unless a security group gives it access, its model calls will be "
                "refused. MOSAIC attributes only calls made through this gateway."
            )
        return caller

    async def _has_model_grant_here(
        self, publication: McpPublication, principal: Principal
    ) -> bool:
        """Whether the application holds an enabled grant on a model API or pool model here.

        A pool model counts only while its pool is governed, because only then does the pool's
        policy enforce grants and attribute calls (ADR 0024).
        """

        resources = [
            entitlement.resource
            for entitlement in await self._entitlements.list_entitlements(
                publication.tenant_id, subject_id=principal.id
            )
            if entitlement.enabled
        ]
        models = {resource.id for resource in resources if resource.kind == "modelApi"}
        pooled = {
            (resource.scope_id, resource.id)
            for resource in resources
            if resource.kind == "poolModel"
        }
        if models and any(
            model.id in models
            for model in await self._repository.list_model_apis(
                publication.tenant_id, gateway_id=publication.gateway_id
            )
        ):
            return True
        return bool(pooled) and any(
            (pool.id, model.id) in pooled
            for pool in await self._repository.list_model_pools(
                publication.tenant_id, gateway_id=publication.gateway_id
            )
            if pool.governed_access is not None
            for model in pool.models
        )

    @staticmethod
    def _warnings(
        publication: McpPublication,
        gateway: Gateway,
        endpoint: McpEndpoint,
        snapshot: McpAccessSnapshot,
    ) -> list[str]:
        warnings = [
            "API Management must log 0 bytes of response bodies for this API, or streaming breaks.",
        ]
        if snapshot.settings.entra_enabled:
            warnings.append(
                f"Interactive clients need consent for api://{snapshot.audience}/Mcp.Invoke."
            )
        else:
            warnings.append(
                "Government MCP clients must support a custom Ocp-Apim-Subscription-Key header "
                "and have network access to the gateway. No commercial OAuth sign-in is available."
            )
        if endpoint.status != McpEndpointStatus.CONNECTED:
            warnings.append("This MCP endpoint is not currently connected.")
        if endpoint.auth_mode == McpAuthMode.MANAGED_IDENTITY:
            warnings.append(
                f"The gateway's managed identity needs access to {endpoint.resource_audience}."
            )
        if gateway.capabilities.gateway_url is None:
            warnings.append(
                "The gateway URL is unknown, so clients cannot be shown a final MCP URL."
            )
        return warnings

    async def _steps(
        self,
        publication: McpPublication,
        endpoint: McpEndpoint,
        client: ApimClient,
        resource: ApimResourceId,
        *,
        snapshot: McpAccessSnapshot | None = None,
    ) -> list[PublishPlanStep]:
        if snapshot is not None and snapshot.settings.keys_enabled:
            await self._validate_key_ownership(publication, snapshot, client)
        base: dict[tuple[PublishedResourceKind, str], PublishPlanStep] = {}
        for item in _desired_resources(publication):
            if _is_shared_metadata_api(item.kind, item.name):
                live = await self._shared_metadata_api(publication, client)
                exists = live is not None
                action = (
                    PublishAction.CREATE
                    if live is None
                    else PublishAction.UPDATE
                    if self._shared_metadata_api_drifted(live)
                    else PublishAction.NO_CHANGE
                )
            else:
                exists = await self._exists(client, publication, item)
                if exists and not self._owns(publication, item.kind, item.name):
                    raise ConflictError(
                        "MOSAIC does not own an existing MCP publication resource.",
                        details={"kind": str(item.kind), "name": item.name},
                    )
                action = PublishAction.UPDATE if exists else PublishAction.CREATE
            base[(item.kind, item.name)] = PublishPlanStep(
                kind=item.kind,
                name=item.name,
                action=action,
                reason=self._reason(publication, item, existed=exists, action=action),
                resource_id=f"{resource.canonical}/{item.segment}",
                existed=exists,
                stage="prepare",
            )
        # First of all: every governed policy reads the gateway's blocked lists. See ADR 0023.
        steps: list[PublishPlanStep] = [*await gate_plan_steps(client, resource)]
        mcp_api = base[(PublishedResourceKind.API, publication.api_name)]
        mcp_policy = base[(PublishedResourceKind.API_POLICY, publication.api_name)]
        if mcp_api.existed and (
            publication.is_self_hosted()
            or await self._needs_backend_deny(client, publication, endpoint)
        ):
            steps.append(
                mcp_policy.model_copy(
                    update={
                        "stage": "prepare",
                        "reason": "Deny calls before changing the MCP backend.",
                    }
                )
            )
        steps.append(base[(PublishedResourceKind.BACKEND, publication.backend_name)])
        steps.append(
            base[(PublishedResourceKind.POLICY_FRAGMENT, publication.fragment_name)].model_copy(
                update={"stage": "policy"}
            )
        )
        if not mcp_api.existed or publication.is_self_hosted():
            steps.append(
                mcp_api.model_copy(
                    update={
                        "stage": "prepare",
                        "reason": (
                            "Create the MCP API requiring a subscription until its policy is "
                            "installed."
                        ),
                    }
                )
            )
        steps.append(
            mcp_policy.model_copy(
                update={"stage": "policy", "reason": "Install the reviewed MCP access policy."}
            )
        )
        if _uses_legacy_metadata(publication):
            steps.append(base[(PublishedResourceKind.API, publication.metadata_api_name)])
            steps.append(base[(PublishedResourceKind.API_OPERATION, MCP_METADATA_OPERATION)])
            steps.append(
                base[(PublishedResourceKind.API_POLICY, publication.metadata_api_name)].model_copy(
                    update={"stage": "policy"}
                )
            )
        else:
            steps.append(base[(PublishedResourceKind.API, MCP_METADATA_API_NAME)])
            steps.append(base[(PublishedResourceKind.API_OPERATION, publication.metadata_api_name)])
            steps.append(
                base[
                    (PublishedResourceKind.API_OPERATION_POLICY, publication.metadata_api_name)
                ].model_copy(update={"stage": "policy"})
            )
        steps.append(
            mcp_api.model_copy(
                update={
                    "stage": "activate",
                    "reason": (
                        "Allow token-authenticated MCP calls after installing the reviewed policy."
                    ),
                }
            )
        )
        if snapshot is not None and snapshot.settings.keys_enabled:
            grants = {grant.subscription_name: grant for grant in snapshot.grants}
            for recorded in publication.resources:
                if (
                    recorded.kind != PublishedResourceKind.SUBSCRIPTION
                    or not recorded.created_by_mosaic
                ):
                    continue
                live = await client.get_subscription(recorded.name)
                if live is None:
                    continue
                gateway = await self._repository.get_gateway(
                    publication.tenant_id, publication.gateway_id
                )
                if gateway is None:
                    raise ConflictError("The MCP publication's gateway disappeared.")
                require_key_scope(gateway, publication.api_name, live)
                grant = grants.get(recorded.name)
                revoked = grant is not None and grant.revoked
                steps.insert(
                    -1,
                    PublishPlanStep(
                        kind=PublishedResourceKind.SUBSCRIPTION,
                        name=recorded.name,
                        action=PublishAction.DELETE if revoked else PublishAction.UPDATE,
                        reason="Delete revoked key."
                        if revoked
                        else "Reconcile the applied grant's key.",
                        resource_id=recorded.resource_id,
                        existed=True,
                        stage="activate",
                    ),
                )
        return steps

    @staticmethod
    def _reason(
        publication: McpPublication,
        item: _Resource,
        *,
        existed: bool,
        action: PublishAction | None = None,
    ) -> str:
        if _is_shared_metadata_api(item.kind, item.name):
            if action == PublishAction.NO_CHANGE:
                return (
                    "Use the gateway's shared, blank-path API that serves MCP protected resource "
                    "metadata. MOSAIC leaves it as it is."
                )
            if existed:
                return (
                    "Restore the shared, blank-path API that serves MCP protected resource "
                    "metadata, so it needs no subscription."
                )
            return (
                "Create the shared, blank-path API that serves MCP protected resource metadata "
                "for every MCP server MOSAIC publishes on this gateway."
            )
        subject = {
            PublishedResourceKind.BACKEND: "the backend pointing at the registered MCP server",
            PublishedResourceKind.POLICY_FRAGMENT: "the MOSAIC MCP enforcement fragment",
            PublishedResourceKind.API: (
                "the MCP API"
                if item.name == publication.api_name
                else "the protected resource metadata API"
            ),
            PublishedResourceKind.API_OPERATION: "the protected resource metadata operation",
            PublishedResourceKind.API_OPERATION_POLICY: "the protected resource metadata policy",
            PublishedResourceKind.API_POLICY: (
                "the MCP API policy"
                if item.name == publication.api_name
                else "the protected resource metadata policy"
            ),
            PublishedResourceKind.PRODUCT: "unused MCP product",
            PublishedResourceKind.PRODUCT_API: "unused MCP product link",
            PublishedResourceKind.SUBSCRIPTION: "unused MCP subscription",
        }[item.kind]
        return f"{'Replace' if existed else 'Create'} {subject}."

    async def _needs_backend_deny(
        self, client: ApimClient, publication: McpPublication, endpoint: McpEndpoint
    ) -> bool:
        api = await client.get_mcp_api(publication.api_name)
        backend = await client.get_backend(publication.backend_name)
        if api is None:
            return False
        if backend is None:
            return True
        properties = backend.get("properties") if isinstance(backend, dict) else None
        return not isinstance(properties, dict) or properties.get("url") != _backend_url(endpoint)

    @staticmethod
    def _owns(publication: McpPublication, kind: PublishedResourceKind, name: str) -> bool:
        return any(
            item.kind == kind and item.name == name and item.created_by_mosaic
            for item in publication.resources
        )

    async def _exists(
        self, client: ApimClient, publication: McpPublication, item: _Resource
    ) -> bool:
        match item.kind:
            case PublishedResourceKind.POLICY_FRAGMENT:
                return await client.get_policy_fragment_resource(item.name) is not None
            case PublishedResourceKind.BACKEND:
                return await client.get_backend(item.name) is not None
            case PublishedResourceKind.API:
                return await client.get_mcp_api(item.name) is not None
            case PublishedResourceKind.API_OPERATION:
                api = item.target_api or publication.metadata_api_name
                return await client.get_api_operation(api, item.name) is not None
            case PublishedResourceKind.API_OPERATION_POLICY:
                api = item.target_api or MCP_METADATA_API_NAME
                return await client.get_operation_policy(api, item.name) is not None
            case PublishedResourceKind.API_POLICY:
                api = item.target_api or item.name
                if api == publication.api_name:
                    return await client.get_mcp_api_policy(api) is not None
                return await client.get_api_policy(api) is not None
            case PublishedResourceKind.SUBSCRIPTION:
                return await client.get_subscription(item.name) is not None
            case _:
                return False

    def _claim(
        self, actor: Actor, publication: McpPublication, plan: PublishPlan, owner: str
    ) -> PublishRun:
        return PublishRun(
            id=owner,
            tenant_id=publication.tenant_id,
            publication_id=publication.id,
            target="mcp",
            gateway_id=publication.gateway_id,
            plan_id=plan.id,
            plan_digest=plan.digest,
            actor_object_id=actor.object_id,
            mcp_access_snapshot=plan.mcp_access_snapshot,
            runtime_snapshot=plan.runtime_snapshot,
        )

    def _spawn(self, coroutine: Coroutine[Any, Any, None]) -> None:
        task: asyncio.Task[None] = asyncio.create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._task_finished)

    def _task_finished(self, task: asyncio.Task[None]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            self._task_failures.append(error)

    async def _assert_lock(self, publication: McpPublication, run: PublishRun) -> None:
        if (
            await self._repository.get_publication_lock(publication.tenant_id, publication.id)
            != run.id
        ):
            raise ConflictError("The MCP publication write lock is no longer owned by this run")
        if (
            await self._repository.get_publication_lock(
                publication.tenant_id, self._metadata_lock_id(publication)
            )
            != run.id
        ):
            raise ConflictError(
                "The gateway's MCP metadata write lock is no longer owned by this run"
            )

    @staticmethod
    def _metadata_lock_id(publication: McpPublication) -> str:
        # Reuse the durable non-expiring lock storage, with a gateway-scoped identity.
        return f"mcp-metadata:{publication.gateway_id}"

    async def _acquire_metadata_lock(self, publication: McpPublication, owner: str) -> None:
        lock_id = self._metadata_lock_id(publication)
        held = await self._repository.get_publication_lock(publication.tenant_id, lock_id)
        if held == owner:
            return
        try:
            await self._repository.acquire_publication_lock(publication.tenant_id, lock_id, owner)
        except ConflictError as error:
            raise ConflictError(
                "Another MCP apply or unpublish holds this gateway's shared metadata write lock. "
                "Wait for it to finish; an interrupted run requires explicit recovery.",
                details={"gatewayId": publication.gateway_id, **error.details},
            ) from error

    async def _release_metadata_lock(self, publication: McpPublication, owner: str) -> None:
        lock_id = self._metadata_lock_id(publication)
        if await self._repository.get_publication_lock(publication.tenant_id, lock_id) == owner:
            await self._repository.release_publication_lock(publication.tenant_id, lock_id, owner)

    async def _release_run(self, publication: McpPublication, run: PublishRun) -> None:
        await self._release_metadata_lock(publication, run.id)
        await self._repository.release_publication_lock(
            publication.tenant_id, publication.id, run.id
        )

    async def _progress(
        self,
        publication: McpPublication,
        run: PublishRun,
        results: list[PublishStepResult],
        resources: list[PublishedResource],
    ) -> None:
        await self._assert_lock(publication, run)
        # The run is saved first, so its own time has to say when that was. A process can die before
        # the publication is saved too, and a proof run made earlier would then still look current.
        await self._repository.save_publish_run(
            run.model_copy(update={"steps": list(results), "updated_at": utc_now()})
        )
        await self._record_state(
            publication,
            status=PublicationStatus.APPLYING,
            resources=resources,
            run_id=run.id,
            error=None,
            applied=False,
            access_state="applying",
        )

    async def _interrupted(
        self, publication: McpPublication, run: PublishRun, message: str
    ) -> None:
        try:
            current = await self._repository.get_publish_run(run.tenant_id, run.id) or run
            await self._repository.save_publish_run(
                current.model_copy(
                    update={
                        "status": PublishRunStatus.INTERRUPTED,
                        "errors": [*current.errors, message],
                        "updated_at": utc_now(),
                    }
                )
            )
            current_publication = await self._repository.get_mcp_publication(
                publication.tenant_id, publication.id
            )
            if current_publication and current_publication.last_run_id == run.id:
                await self._repository.record_mcp_publication_state(
                    current_publication.model_copy(
                        update={
                            "access_state": "unknown",
                            "status": PublicationStatus.FAILED,
                            "last_error": message,
                            "last_run_id": run.id,
                            "updated_at": utc_now(),
                        }
                    )
                )
        except Exception:
            logger.exception("mcp_publish_interruption_not_recorded", publication_id=publication.id)

    async def _run_apply(
        self,
        publication: McpPublication,
        gateway: Gateway,
        endpoint: McpEndpoint,
        plan: PublishPlan,
        policy: McpPolicyDocuments,
        run: PublishRun,
        resource: ApimResourceId,
        runtime: SelfHostedGateway | None = None,
    ) -> None:
        started = utc_now()
        client = self._client_factory(resource)
        writer = self._writer_factory(resource)
        results: list[PublishStepResult] = []
        owned = list(publication.resources)
        failure: str | None = None
        try:
            try:
                await self._reject_live_collisions(publication.tenant_id, publication, gateway)
                if plan.mcp_access_snapshot is not None:
                    await self._validate_key_ownership(
                        publication, plan.mcp_access_snapshot, client
                    )
                for step in plan.steps:
                    await self._assert_lock(publication, run)
                    result = PublishStepResult(
                        kind=step.kind,
                        name=step.name,
                        action=step.action,
                        resource_id=step.resource_id,
                        stage=step.stage,
                    )
                    results.append(result)
                    if is_blocked_list(step.kind, step.name):
                        # Before any policy that reads it. MOSAIC keeps it for the gateway, so the
                        # publication never owns it, and no recovery or unpublish deletes it.
                        try:
                            await ensure_blocked_list(
                                self._blocked_list, client, writer, publication.tenant_id
                            )
                        except Exception as error:
                            result.status = PublishStepStatus.FAILED
                            result.error = str(error)
                            failure = f"{step.kind} {step.name}: {error}"
                            break
                        result.status = PublishStepStatus.SUCCEEDED
                        await self._progress(publication, run, results, owned)
                        continue
                    item = self._resource_for_step(publication, step)
                    write_started = False
                    try:
                        if step.kind in _EXACT_KINDS:
                            if runtime is None:
                                raise ConflictError("MCP runtime was not selected in this plan.")
                            await self._write_runtime_step(
                                publication, runtime, client, writer, step, result, run,
                                results, owned,
                            )
                            continue
                        current = publication.model_copy(update={"resources": owned})
                        if runtime and step.stage == "activate":
                            await self._require_activation(
                                current, gateway, endpoint, client, policy, plan, run,
                                prepared=True,
                            )
                        shared = _is_shared_metadata_api(step.kind, step.name)
                        if shared:
                            # Refuses an API MOSAIC can't vouch for. Every publication that uses
                            # the shared API records it as MOSAIC's, so the last one deletes it.
                            live = await self._shared_metadata_api(current, client)
                            exists = live is not None
                            result.created_by_mosaic = True
                        else:
                            live = None
                            exists = await self._exists(client, publication, item)
                            if exists and not self._owns(current, step.kind, step.name):
                                raise ConflictError(
                                    f"{step.kind} {step.name} appeared without MOSAIC ownership."
                                )
                            result.created_by_mosaic = not exists
                        await self._progress(publication, run, results, owned)
                        write_started = True
                        if live is None or self._shared_metadata_api_drifted(live):
                            await self._write_step(
                                writer,
                                publication,
                                endpoint,
                                policy,
                                step,
                                snapshot=plan.mcp_access_snapshot,
                            )
                        if runtime and step.stage == "activate":
                            await self._require_activation(
                                current, gateway, endpoint, client, policy, plan, run,
                                prepared=False,
                            )
                        result.status = PublishStepStatus.SUCCEEDED
                        owned = _merge_resources(
                            owned,
                            [
                                PublishedResource(
                                    kind=result.kind,
                                    name=result.name,
                                    resource_id=result.resource_id,
                                    created_by_mosaic=result.created_by_mosaic,
                                )
                            ],
                        )
                        await self._progress(publication, run, results, owned)
                    except Exception as error:
                        result.status = PublishStepStatus.FAILED
                        result.error = str(error)
                        failure = f"{step.kind} {step.name}: {error}"
                        if result.write_outcome in {"pending", "created"} and (
                            step.kind in _EXACT_KINDS
                        ):
                            await self._progress(publication, run, results, owned)
                            actual = publication.model_copy(update={"resources": owned})
                            await self._establish_deny(actual, client, writer)
                            await self._interrupted(
                                publication, run, "The MCP runtime resource needs reconciliation."
                            )
                            return
                        if write_started and result.created_by_mosaic:
                            try:
                                if await self._exists(client, publication, item):
                                    owned = _merge_resources(
                                        owned,
                                        [
                                            PublishedResource(
                                                kind=result.kind,
                                                name=result.name,
                                                resource_id=result.resource_id,
                                                created_by_mosaic=True,
                                            )
                                        ],
                                    )
                            except Exception:
                                pass
                        break
                if failure is None:
                    if gateway.azure_cloud == "government":
                        await self._verify_key_runtime(publication, client, policy)
                    await self._finish_success(
                        publication, run, results, started, access_snapshot=plan.mcp_access_snapshot
                    )
            except Exception as error:
                failure = str(error)
            if failure is not None:
                await self._failure(
                    publication, client, writer, run, results, owned, started, failure
                )
            else:
                await self._release_run(publication, run)
        except asyncio.CancelledError:
            await self._interrupted(publication, run, STALE_RUN_MESSAGE)
            raise
        except Exception as error:
            await self._interrupted(
                publication, run, f"Apply outcome could not be durably established: {error}"
            )
            raise
        finally:
            self._active.discard(publication.id)

    async def _write_runtime_step(
        self, publication: McpPublication, runtime: SelfHostedGateway, client: ApimClient,
        writer: ApimWriter, step: PublishPlanStep, result: PublishStepResult, run: PublishRun,
        results: list[PublishStepResult], owned: list[PublishedResource],
    ) -> None:
        binding, native, shared = self._runtime_resources(publication, runtime)
        item = next((
            item for item in (binding, native, shared)
            if item.kind == step.kind and item.name == step.name
        ), None)
        if item is None or writer.resource_id(item.segment) != step.resource_id:
            raise ConflictError("The plan did not identify this exact MCP runtime resource.")
        stored = await self._repository.get_self_hosted_gateway(publication.tenant_id, runtime.id)
        if stored is None or runtime_fingerprint(stored) != runtime_fingerprint(runtime):
            raise ConflictError("The selected MCP runtime changed after review.")
        live = await self._live_runtime_resource(client, runtime, item)
        value = binding_value(publication, runtime.gateway_name)
        if step.action == PublishAction.NO_CHANGE:
            recorded = stored.mcp_discovery_link == step.resource_id if item == shared else any(
                row.created_by_mosaic and row.kind == item.kind
                and row.resource_id == step.resource_id
                for row in owned
            )
            if (
                not recorded or live is None
                or (item == binding and not matching_binding(live, value))
            ):
                raise ConflictError("The owned MCP runtime resource changed after review.")
            result.write_outcome = "retained"
        else:
            if step.action != PublishAction.CREATE or live is not None:
                result.write_outcome = "notCreated"
                raise ConflictError("An unowned MCP runtime resource appeared after review.")
            result.write_outcome = "pending"
            await self._progress(publication, run, results, owned)
            status = (
                await writer.create_publication_binding(item.name, value) if item == binding
                else await writer.attach_gateway_api(runtime.gateway_name, item.name)
            )
            if status != 201:
                result.write_outcome = "notCreated"
                raise ConflictError("APIM reported an existing MCP runtime resource; not adopted.")
            result.write_outcome = "created"
            result.created_by_mosaic = True
            if item != shared:
                owned[:] = _merge_resources(owned, [
                    PublishedResource(
                        kind=item.kind, name=item.name, resource_id=step.resource_id,
                        created_by_mosaic=True,
                    )
                ])
            await self._progress(publication, run, results, owned)
            if item == shared:
                await self._record_discovery_link(publication, stored, step.resource_id, run)
        result.status = PublishStepStatus.SUCCEEDED
        await self._progress(publication, run, results, owned)

    async def _record_discovery_link(
        self, publication: McpPublication, runtime: SelfHostedGateway,
        resource_id: str | None, run: PublishRun,
    ) -> None:
        await self._assert_lock(publication, run)
        await self._repository.save_self_hosted_gateway(
            runtime.model_copy(update={"mcp_discovery_link": resource_id}),
            self._audit(
                Actor(run.actor_object_id or "system:mcp-publishing", publication.tenant_id),
                "mcpPublication.discoveryLinkRecorded", runtime.id,
            ),
        )

    async def _require_activation(
        self, publication: McpPublication, gateway: Gateway, endpoint: McpEndpoint,
        client: ApimClient, policy: McpPolicyDocuments, plan: PublishPlan, run: PublishRun, *,
        prepared: bool,
    ) -> None:
        runtime = await self._publication_runtime(publication, gateway, endpoint)
        if runtime is None:
            raise ConflictError("MCP runtime no longer matches the plan.")
        _review, snapshot, _steps = await self._review_runtime(
            publication, gateway, runtime, client, endpoint, policy,
            plan.mcp_access_snapshot, run.actor_object_id or "",
        )
        if snapshot is None or snapshot != run.runtime_snapshot:
            raise ConflictError("MCP runtime qualification changed before activation.")
        await self._check_discovery_operations(
            publication, runtime, client, require_own_policy=policy.metadata_policy_xml,
        )
        native = await client.get_mcp_api(publication.api_name)
        props = native.get("properties") if native else None
        transport = props.get("mcpProperties") if isinstance(props, dict) else None
        expected_backend = None if prepared else publication.backend_name
        if (
            not isinstance(props, dict) or props.get("type") != "mcp"
            or props.get("path") != publication.api_path
            # Azure accepts the transport it's sent but doesn't report it, so only a different one
            # can be refused here. Whether calls stream is for the proof run to show.
            or not isinstance(transport, dict)
            or transport.get("transportType") not in {None, "streamable"}
            or props.get("serviceUrl") or (props.get("backendId") or None) != expected_backend
            or props.get("subscriptionRequired") is not prepared
            or await client.list_mcp_api_operations(publication.api_name)
            or not same_policy(
                await client.get_mcp_api_policy(publication.api_name, strict=True),
                policy.api_policy_xml,
            )
            or not same_policy(
                await client.get_policy_fragment(publication.fragment_name, strict=True),
                policy.fragment_xml,
            )
        ):
            raise ConflictError("The staged MCP configuration did not match the reviewed guards.")

    async def _validate_key_ownership(
        self, publication: McpPublication, snapshot: McpAccessSnapshot, client: ApimClient
    ) -> None:
        if not snapshot.settings.keys_enabled:
            return
        gateway = await self._repository.get_gateway(publication.tenant_id, publication.gateway_id)
        if gateway is None:
            raise ConflictError("The MCP publication's gateway disappeared.")
        for grant in snapshot.grants:
            if grant.subscription_name is None:
                continue
            live = await client.get_subscription(grant.subscription_name)
            if live is None:
                continue
            if not owns_key(publication, gateway, grant.subscription_name):
                raise ConflictError("An unowned subscription already uses this MCP grant's name.")
            require_key_scope(gateway, publication.api_name, live)

    async def _verify_key_runtime(
        self, publication: McpPublication, client: ApimClient, policy: McpPolicyDocuments
    ) -> None:
        await verify_key_runtime(
            client,
            publication,
            repository=self._repository,
            fragment_xml=policy.fragment_xml,
            api_policy_xml=policy.api_policy_xml,
            metadata_policy_xml=policy.metadata_policy_xml,
        )

    async def _write_step(
        self,
        writer: ApimWriter,
        publication: McpPublication,
        endpoint: McpEndpoint,
        policy: McpPolicyDocuments,
        step: PublishPlanStep,
        *,
        snapshot: McpAccessSnapshot | None = None,
    ) -> None:
        if step.kind == PublishedResourceKind.API_POLICY and step.stage == "prepare":
            await writer.put_mcp_api_policy(publication.api_name, DENY_ALL_POLICY)
        elif step.kind == PublishedResourceKind.BACKEND:
            await writer.put_backend(
                publication.backend_name,
                url=_backend_url(endpoint),
                title=f"MOSAIC backend for {publication.display_name}",
            )
        elif step.kind == PublishedResourceKind.POLICY_FRAGMENT:
            await writer.put_policy_fragment(
                publication.fragment_name,
                policy.fragment_xml,
                description=f"MOSAIC MCP enforcement for {publication.display_name}",
            )
        elif step.kind == PublishedResourceKind.API and step.name == publication.api_name:
            await writer.put_mcp_api(
                publication.api_name,
                display_name=publication.display_name,
                path=publication.api_path,
                backend_name=(
                    None if publication.is_self_hosted() and step.stage == "prepare"
                    else publication.backend_name
                ),
                subscription_required=(
                    step.stage != "activate" or publication.azure_cloud == "government"
                ),
                description=f"Published by MOSAIC for {publication.display_name}.",
                **(
                    {"use_default_subscription_key_names": True}
                    if publication.azure_cloud == "government"
                    else {}
                ),
            )
        elif step.kind == PublishedResourceKind.SUBSCRIPTION:
            gateway = await self._repository.get_gateway(
                publication.tenant_id, publication.gateway_id
            )
            if gateway is None or not owns_key(publication, gateway, step.name):
                raise ConflictError("MOSAIC does not own this exact MCP subscription resource.")
            if step.action == PublishAction.DELETE:
                await writer.delete_subscription(step.name)
            else:
                grant = (
                    next(
                        (
                            grant
                            for grant in snapshot.grants
                            if grant.subscription_name == step.name
                        ),
                        None,
                    )
                    if snapshot is not None
                    else None
                )
                await writer.put_api_subscription(
                    step.name,
                    api_name=publication.api_name,
                    display_name=grant.display_name if grant else step.name,
                    state="active"
                    if grant and grant.enabled and grant.keys_allowed
                    else "suspended",
                )
        elif step.kind == PublishedResourceKind.API_POLICY and step.name == publication.api_name:
            await writer.put_mcp_api_policy(publication.api_name, policy.api_policy_xml)
        elif step.kind == PublishedResourceKind.API and step.name == publication.metadata_api_name:
            await writer.put_api(
                publication.metadata_api_name,
                display_name=f"{publication.display_name} protected resource metadata",
                path=mcp_metadata_api_path(publication.api_path),
                subscription_required=False,
                description=f"Protected resource metadata for {publication.display_name}.",
            )
        elif (
            step.kind == PublishedResourceKind.API_OPERATION and step.name == MCP_METADATA_OPERATION
        ):
            await writer.put_api_operation(
                publication.metadata_api_name,
                MCP_METADATA_OPERATION,
                display_name="Protected resource metadata",
                method="GET",
                url_template="/mcp",
                description="Return OAuth protected resource metadata for this MCP server.",
            )
        elif (
            step.kind == PublishedResourceKind.API_POLICY
            and step.name == publication.metadata_api_name
        ):
            await writer.put_api_policy(publication.metadata_api_name, policy.metadata_policy_xml)
        elif _is_shared_metadata_api(step.kind, step.name):
            # API Management rejects an API path that starts with ".", so the well-known URL is
            # an operation on one blank-path API per gateway. A blank-path API receives only
            # requests no other API's path matches, and of those only its operations'.
            await writer.put_api(
                MCP_METADATA_API_NAME,
                display_name="MOSAIC MCP protected resource metadata",
                path="",
                subscription_required=False,
                description=(
                    "Protected resource metadata (RFC 9728) for the MCP servers MOSAIC publishes "
                    "on this gateway. Managed by MOSAIC."
                ),
            )
        elif step.kind == PublishedResourceKind.API_OPERATION:
            await writer.put_api_operation(
                MCP_METADATA_API_NAME,
                step.name,
                display_name=f"{publication.display_name} protected resource metadata",
                method="GET",
                url_template=mcp_metadata_url_template(publication.api_path),
                description=(
                    f"Return OAuth protected resource metadata for {publication.display_name}."
                ),
            )
        elif step.kind == PublishedResourceKind.API_OPERATION_POLICY:
            await writer.put_api_operation_policy(
                MCP_METADATA_API_NAME, step.name, policy.metadata_policy_xml
            )

    async def _establish_deny(
        self,
        publication: McpPublication,
        client: ApimClient,
        writer: ApimWriter,
        journal: RecoveryJournal | None = None,
    ) -> tuple[bool, list[str]]:
        errors: list[str] = []
        if publication.is_self_hosted() and self._owns(
            publication, PublishedResourceKind.API_OPERATION, publication.metadata_api_name,
        ):
            try:
                root = MCP_METADATA_API_NAME
                name = publication.metadata_api_name
                if await client.get_api_operation(root, name) is not None:
                    prior = await client.get_operation_policy(root, name, strict=True)
                    if prior is not None and not self._owns(
                        publication, PublishedResourceKind.API_OPERATION_POLICY, name,
                    ):
                        raise ConflictError("MOSAIC does not own this MCP discovery policy.")
                    await writer.put_api_operation_policy(root, name, DENY_ALL_POLICY)
                    if journal:
                        await journal(
                            PublishedResourceKind.API_OPERATION_POLICY, name, prior is None,
                            "policy",
                        )
            except Exception as error:
                errors.append(f"Installing the deny-all MCP discovery policy failed: {error}")
        if not self._owns(publication, PublishedResourceKind.API, publication.api_name):
            return not errors, errors
        try:
            if await client.get_mcp_api(publication.api_name) is None:
                return not errors, errors
            existed = await client.get_mcp_api_policy(
                publication.api_name, strict=publication.is_self_hosted(),
            ) is not None
            if publication.is_self_hosted() and existed and not self._owns(
                publication, PublishedResourceKind.API_POLICY, publication.api_name,
            ):
                raise ConflictError("MOSAIC does not own this MCP API policy.")
            await writer.put_mcp_api_policy(publication.api_name, DENY_ALL_POLICY)
            if journal:
                await journal(
                    PublishedResourceKind.API_POLICY, publication.api_name, not existed, "policy"
                )
            return not errors, errors
        except Exception as error:
            errors.append(f"Installing the deny-all MCP API policy failed: {error}")
        if self._owns(
            publication, PublishedResourceKind.POLICY_FRAGMENT, publication.fragment_name
        ):
            try:
                await writer.put_policy_fragment(
                    publication.fragment_name,
                    DENY_ALL_FRAGMENT,
                    description="MOSAIC MCP fail-closed recovery",
                )
                if journal:
                    await journal(
                        PublishedResourceKind.POLICY_FRAGMENT,
                        publication.fragment_name,
                        False,
                        "policy",
                    )
                return not errors or not publication.is_self_hosted(), errors
            except Exception as error:
                errors.append(f"Installing the deny-all MCP fragment failed: {error}")
        return False, errors

    async def _failure(
        self,
        publication: McpPublication,
        client: ApimClient,
        writer: ApimWriter,
        run: PublishRun,
        results: list[PublishStepResult],
        resources: list[PublishedResource],
        started: datetime,
        failure: str,
    ) -> None:
        target = run.mcp_access_snapshot
        if target is None:
            raise RuntimeError("An MCP run must record its reviewed access snapshot")
        await self._assert_lock(publication, run)
        actual = publication.model_copy(update={"resources": resources})
        journal = self._recovery_journal(publication, writer, run, results, resources)
        denied, recovery_errors = await self._establish_deny(actual, client, writer, journal)
        safe = _disabled_snapshot(target)
        await self._record_state(
            publication,
            status=PublicationStatus.FAILED,
            resources=resources,
            run_id=run.id,
            error=failure,
            applied=False,
            access_snapshot=safe if denied else None,
            access_state="failed" if denied else "unknown",
        )
        errors = [
            failure,
            *recovery_errors,
            (
                "Runtime access is denied. No grants were restored automatically; re-plan and "
                "apply after fixing the failure."
                if denied
                else "Runtime denial could not be confirmed. The durable lock is retained; stop "
                "the original writer and complete explicit recovery."
            ),
        ]
        await self._finish_run(
            run,
            PublishRunStatus.FAILED if denied else PublishRunStatus.INTERRUPTED,
            started,
            results=results,
            errors=errors,
            orphaned=resources if not denied else [],
        )
        if denied:
            await self._release_run(publication, run)

    async def _run_unpublish(
        self, publication: McpPublication, gateway: Gateway, plan: PublishPlan, run: PublishRun
    ) -> None:
        started = utc_now()
        resource = gateway.arm_resource()
        client = self._client_factory(resource)
        writer = self._writer_factory(resource)
        results: list[PublishStepResult] = []
        remaining = list(publication.resources)
        errors: list[str] = []
        denied_snapshot = (
            _disabled_snapshot(publication.applied_access).model_copy(
                update={"version": publication.applied_access.version + 1}
            )
            if publication.applied_access
            else None
        )
        try:
            await self._assert_lock(publication, run)
            # A proof run can expire, or arrive, after the request was accepted.
            runtime, run.fence_basis = await self._teardown_runtime(publication, gateway, client)
            denied, guard_errors = await self._establish_deny(publication, client, writer)
            errors.extend(guard_errors)
            if not denied:
                raise ConflictError("Unpublish could not establish a fail-closed runtime policy")
            for step in plan.steps:
                await self._assert_lock(publication, run)
                result = PublishStepResult(
                    kind=step.kind,
                    name=step.name,
                    action=PublishAction.DELETE,
                    resource_id=step.resource_id,
                )
                try:
                    await self._progress(publication, run, [*results, result], remaining)
                    if runtime is not None and step.kind in _EXACT_KINDS:
                        removed = await self._remove_runtime_step(
                            publication, runtime, client, writer, step, run, remaining,
                        )
                    else:
                        if runtime and step.kind == PublishedResourceKind.API:
                            if step.name != MCP_METADATA_API_NAME:
                                await self._check_runtime_links(
                                    publication, gateway, runtime, client, detached=step.name,
                                )
                            elif not await self._shared_metadata_api_in_use(client, publication):
                                await self._check_runtime_links(
                                    publication, gateway, runtime, client, detached=step.name,
                                )
                        removed = await self._remove(
                            client, writer, publication, step.kind, step.name,
                        )
                except Exception as error:
                    result.status = PublishStepStatus.FAILED
                    result.error = str(error)
                    errors.append(f"{step.kind} {step.name}: {error}")
                else:
                    # A shared resource another publication still uses is kept, not deleted. This
                    # publication stops recording it either way.
                    result.status = (
                        PublishStepStatus.SUCCEEDED if removed else PublishStepStatus.SKIPPED
                    )
                    remaining = [
                        item
                        for item in remaining
                        if not (item.kind == step.kind and item.name == step.name)
                    ]
                results.append(result)
                await self._progress(publication, run, results, remaining)
                if result.status == PublishStepStatus.FAILED:
                    break
        except asyncio.CancelledError:
            await self._interrupted(publication, run, STALE_RUN_MESSAGE)
            self._active.discard(publication.id)
            raise
        except Exception as error:
            await self._interrupted(publication, run, f"Unpublish outcome is unknown: {error}")
            self._active.discard(publication.id)
            raise
        try:
            succeeded = not errors
            await self._record_state(
                publication,
                status=PublicationStatus.DRAFT if succeeded else PublicationStatus.FAILED,
                resources=remaining,
                run_id=run.id,
                error="; ".join(errors) or None,
                applied=False,
                unpublished=succeeded,
                access_snapshot=denied_snapshot,
                access_state="applied" if succeeded else "failed",
            )
            if succeeded:
                await self._project_bindings(publication, None, run)
            await self._finish_run(
                run,
                PublishRunStatus.SUCCEEDED if succeeded else PublishRunStatus.FAILED,
                started,
                results=results,
                errors=errors,
                orphaned=[] if succeeded else remaining,
            )
            await self._release_run(publication, run)
        except asyncio.CancelledError:
            await self._interrupted(publication, run, STALE_RUN_MESSAGE)
            raise
        except Exception as error:
            await self._interrupted(publication, run, f"Unpublish result was not recorded: {error}")
            raise
        finally:
            self._active.discard(publication.id)

    async def _require_fence(
        self, publication: McpPublication, client: ApimClient, runtime: SelfHostedGateway, *,
        recovering: bool = False,
    ) -> PublishFenceBasis | None:
        return await require_fenced_or_gone(
            self._repository, self._self_hosted_evidence, self._counted_calls, client,
            publication, runtime, recovering=recovering,
        )

    async def _teardown_runtime(
        self, publication: McpPublication, gateway: Gateway, client: ApimClient, *,
        recovering: bool = False,
    ) -> tuple[SelfHostedGateway | None, PublishFenceBasis | None]:
        if not publication.is_self_hosted() or publication.runtime_target is None:
            return None, None
        runtime = await require_runtime(self._repository, gateway, publication.runtime_target)
        await self._check_runtime_links(publication, gateway, runtime, client)
        basis = await self._require_fence(publication, client, runtime, recovering=recovering)
        await self._check_discovery_operations(publication, runtime, client)
        return runtime, basis

    async def _remove_runtime_step(
        self, publication: McpPublication, runtime: SelfHostedGateway, client: ApimClient,
        writer: ApimWriter, step: PublishPlanStep, run: PublishRun,
        remaining: list[PublishedResource],
    ) -> bool:
        binding, native, shared = self._runtime_resources(publication, runtime)
        item = next((
            item for item in (binding, native, shared)
            if item.kind == step.kind and item.name == step.name
        ), None)
        if item is None or step.resource_id != writer.resource_id(item.segment):
            raise ConflictError("The removal does not match the reviewed MCP resource.")
        if item == shared:
            if runtime.mcp_discovery_link != step.resource_id:
                raise ConflictError("MOSAIC does not own this shared MCP discovery attachment.")
            if await self._shared_metadata_api_in_use(client, publication):
                return False
            await writer.detach_gateway_api(runtime.gateway_name, item.name)
            await self._record_discovery_link(publication, runtime, None, run)
            return True
        if not any(
            row.created_by_mosaic and row.kind == item.kind and row.resource_id == step.resource_id
            for row in remaining
        ):
            raise ConflictError("MOSAIC does not own this exact MCP resource.")
        if item == native:
            await writer.detach_gateway_api(runtime.gateway_name, item.name)
        else:
            live = await client.get_named_value(item.name)
            if live is not None and not matching_binding(
                live, binding_value(publication, runtime.gateway_name),
            ):
                raise ConflictError("The APIM MCP binding changed and will not be removed.")
            if live is not None:
                await writer.delete_named_value(item.name)
        return True

    def _recovery_journal(
        self,
        publication: McpPublication,
        writer: ApimWriter,
        run: PublishRun,
        results: list[PublishStepResult],
        resources: list[PublishedResource],
    ) -> RecoveryJournal:
        async def record(kind: PublishedResourceKind, name: str, created: bool, stage: str) -> None:
            item = next(
                (
                    desired
                    for desired in _desired_resources(publication)
                    if desired.kind == kind and desired.name == name
                ),
                _Resource(kind, name, f"apis/{publication.api_name}/policies/policy"),
            )
            resource_id = writer.resource_id(item.segment)
            results.append(
                PublishStepResult(
                    kind=kind,
                    name=name,
                    action=PublishAction.CREATE if created else PublishAction.UPDATE,
                    status=PublishStepStatus.SUCCEEDED,
                    resource_id=resource_id,
                    created_by_mosaic=created,
                    stage=stage,
                )
            )
            resources[:] = _merge_resources(
                resources,
                [
                    PublishedResource(
                        kind=kind,
                        name=name,
                        resource_id=resource_id,
                        created_by_mosaic=created,
                    )
                ],
            )
            await self._progress(publication, run, results, resources)

        return record

    async def _finish_success(
        self,
        publication: McpPublication,
        run: PublishRun,
        results: list[PublishStepResult],
        started: datetime,
        *,
        access_snapshot: McpAccessSnapshot | None,
    ) -> None:
        await self._assert_lock(publication, run)
        applied_at = utc_now()
        resources = _merge_resources(
            [
                item
                for item in publication.resources
                if not any(
                    result.kind == item.kind
                    and result.name == item.name
                    and result.action == PublishAction.DELETE
                    and result.status == PublishStepStatus.SUCCEEDED
                    for result in results
                )
            ],
            [
                PublishedResource(
                    kind=result.kind,
                    name=result.name,
                    resource_id=result.resource_id,
                    created_by_mosaic=result.created_by_mosaic,
                    applied_at=applied_at,
                )
                for result in results
                if result.status == PublishStepStatus.SUCCEEDED
                and result.action != PublishAction.DELETE
                # The gateway's blocked list is the gateway's, not this publication's.
                and not is_blocked_list(result.kind, result.name)
                and not (result.kind == PublishedResourceKind.GATEWAY_API
                         and result.name == MCP_METADATA_API_NAME)
            ],
        )
        async with recording_access(self._repository, publication, run.runtime_snapshot):
            await self._record_state(
                publication,
                status=PublicationStatus.PUBLISHED,
                resources=resources,
                run_id=run.id,
                error=None,
                applied=True,
                access_snapshot=access_snapshot,
                access_state="applied",
                applied_runtime=run.runtime_snapshot,
            )
        await self._project_bindings(publication, access_snapshot, run)
        gateway = await self._repository.get_gateway(publication.tenant_id, publication.gateway_id)
        current = await self._repository.get_mcp_publication(publication.tenant_id, publication.id)
        if current is not None and gateway is not None and gateway.azure_cloud == "government":
            resource = gateway.arm_resource()
            await reconcile_initial_keys(
                current,
                gateway,
                repository=self._repository,
                directory=self._directory,
                entitlements=self._entitlements,
                book=await load_book(self._cost_centers, publication.tenant_id),
                manager=ApimInitialKeyManager(
                    self._client_factory(resource), self._writer_factory(resource)
                ),
                actor_object_id=run.actor_object_id or "system:publishing",
            )
        await self._finish_run(
            run, PublishRunStatus.SUCCEEDED, started, results=results, errors=[], orphaned=[]
        )

    async def _finish_run(
        self,
        run: PublishRun,
        status: PublishRunStatus,
        started: datetime,
        *,
        results: list[PublishStepResult],
        errors: list[str],
        orphaned: list[PublishedResource],
    ) -> None:
        completed = utc_now()
        await self._repository.save_publish_run(
            run.model_copy(
                update={
                    "status": status,
                    "completed_at": completed,
                    "duration_ms": int((completed - started).total_seconds() * 1000),
                    "steps": results,
                    "rolled_back": False,
                    "orphaned_resources": orphaned,
                    "errors": errors,
                    "updated_at": completed,
                }
            )
        )

    async def _project_bindings(
        self,
        publication: McpPublication,
        snapshot: McpAccessSnapshot | None,
        run: PublishRun,
    ) -> None:
        """Record each grant's gateway binding once the publication's state is durable.

        Bindings only link usage to grants; the gateway already enforces the reviewed access. A
        storage error here is logged rather than failing the run, which would put a correctly
        published server behind the deny-all fragment. The next apply writes the bindings again.
        """
        grants = {grant.entitlement_id: grant for grant in snapshot.grants} if snapshot else {}
        try:
            records = await self._entitlements.list_entitlements(
                publication.tenant_id, resource_id=publication.mcp_server_id
            )
        except Exception:
            logger.exception(
                "mcp_binding_projection_failed", publication_id=publication.id, run_id=run.id
            )
            return
        actor = Actor(run.actor_object_id or "system:mcp-publishing", publication.tenant_id)
        for entitlement in records:
            grant = grants.get(entitlement.id)
            binding = entitlement.binding
            if grant and grant.enabled and snapshot:
                binding = EntitlementBinding(
                    gateway_id=publication.gateway_id,
                    apim_subscription_name=grant.subscription_name,
                    counter_key_expression=mcp_counter_key_expression(publication, grant),
                    source=BindingSource.ORCHESTRATED,
                    bound_at=utc_now(),
                    attribution_key=mcp_grant_counter_identity(publication, grant),
                    attribution_per_member=grant.is_group_grant,
                )
            elif binding and binding.source == BindingSource.ORCHESTRATED:
                binding = None
            else:
                continue
            try:
                await self._entitlements.save_entitlement(
                    entitlement.model_copy(update={"binding": binding, "runtime": None}),
                    self._audit(
                        actor, "entitlement.runtimeProjected", entitlement.id, "entitlement"
                    ),
                )
            except Exception:
                logger.exception(
                    "mcp_binding_projection_failed",
                    publication_id=publication.id,
                    run_id=run.id,
                    entitlement_id=entitlement.id,
                )

    async def _mark_applying(self, publication: McpPublication, run_id: str) -> None:
        await self._record_state(
            publication,
            status=PublicationStatus.APPLYING,
            resources=publication.resources,
            run_id=run_id,
            error=None,
            applied=False,
            access_state="applying",
        )

    async def _record_state(
        self,
        publication: McpPublication,
        *,
        status: PublicationStatus,
        resources: list[PublishedResource],
        run_id: str | None,
        error: str | None,
        applied: bool,
        unpublished: bool = False,
        access_snapshot: McpAccessSnapshot | None = None,
        access_state: str | None = None,
        applied_runtime: AppliedSelfHostedRuntime | None = None,
    ) -> None:
        current = await self._repository.get_mcp_publication(publication.tenant_id, publication.id)
        if current is None:
            raise ConflictError("The MCP publication disappeared while applying")
        updates: dict[str, object] = {
            "status": status,
            "resources": resources,
            "last_error": error,
            "updated_at": utc_now(),
        }
        if run_id is not None:
            updates["last_run_id"] = run_id
        if status in {PublicationStatus.FAILED, PublicationStatus.ROLLED_BACK}:
            updates["applied_review"] = None
            updates["applied_runtime"] = None
        if applied:
            updates["last_applied_at"] = utc_now()
            updates["unpublished_at"] = None
            updates["applied_review"] = review_snapshot(publication, access_snapshot)
            updates["applied_runtime"] = applied_runtime
        if unpublished:
            updates["applied_review"] = None
            updates["applied_runtime"] = None
            updates["unpublished_at"] = utc_now()
            updates["key_policy_hashes"] = {}
            updates["key_lifecycle"] = {
                name: "deleted" if state == "deleted" else "pending"
                for name, state in current.key_lifecycle.items()
            }
        if access_snapshot is not None:
            updates["applied_access"] = access_snapshot
        if access_state is not None:
            updates["access_state"] = access_state
            if access_state in {"failed", "unknown"}:
                updates["applied_review"] = None
        await self._repository.record_mcp_publication_state(current.model_copy(update=updates))

    async def _remove(
        self,
        client: ApimClient,
        writer: ApimWriter,
        publication: McpPublication,
        kind: PublishedResourceKind,
        name: str,
    ) -> bool:
        """Delete one resource. ``False`` means MOSAIC deliberately kept it."""

        match kind:
            case PublishedResourceKind.API if name == publication.api_name:
                await writer.delete_mcp_api(name)
            case PublishedResourceKind.API if name == MCP_METADATA_API_NAME:
                if publication.is_self_hosted() and await client.get_api(name) is None:
                    return True
                if await self._shared_metadata_api_in_use(client, publication):
                    return False
                await writer.delete_api(name)
            case PublishedResourceKind.API if name == publication.metadata_api_name:
                await writer.delete_api(name)
            case PublishedResourceKind.API_OPERATION if name == MCP_METADATA_OPERATION:
                await writer.delete_api_operation(publication.metadata_api_name, name)
            case PublishedResourceKind.API_OPERATION:
                await writer.delete_api_operation(MCP_METADATA_API_NAME, name)
            case PublishedResourceKind.API_OPERATION_POLICY:
                await writer.delete_api_operation_policy(MCP_METADATA_API_NAME, name)
            case PublishedResourceKind.API_POLICY if name == publication.metadata_api_name:
                await writer.delete_api_policy(publication.metadata_api_name)
            case PublishedResourceKind.API_POLICY:
                await writer.delete_mcp_api_policy(publication.api_name)
            case PublishedResourceKind.POLICY_FRAGMENT:
                await writer.delete_policy_fragment(name)
            case PublishedResourceKind.BACKEND:
                await writer.delete_backend(name)
            case PublishedResourceKind.SUBSCRIPTION:
                live = await client.get_subscription(name)
                if live is not None:
                    gateway = await self._repository.get_gateway(
                        publication.tenant_id, publication.gateway_id
                    )
                    if gateway is None:
                        raise ConflictError("The MCP publication's gateway disappeared.")
                    if not owns_key(publication, gateway, name):
                        raise ConflictError("MOSAIC does not own this exact MCP subscription.")
                    require_key_scope(gateway, publication.api_name, live)
                    await writer.delete_subscription(name)
            case _:
                return True
        return True

    async def _shared_metadata_api_in_use(
        self, client: ApimClient, publication: McpPublication
    ) -> bool:
        """Whether anything but this publication still needs the shared metadata API.

        It stays while it has any operation other than this publication's, or while another MCP
        publication on the gateway records it, even one that isn't applied yet.
        """

        mine = publication.metadata_api_name
        strict = publication.is_self_hosted()
        # A previous DELETE can have completed before progress was saved. Only the exact
        # root GET can establish absence; a collection failure on a known root cannot.
        root_exists = not strict or await client.get_api(MCP_METADATA_API_NAME) is not None
        if root_exists and any(
            str(operation.get("name") or "") != mine
            for operation in await client.list_operations(
                MCP_METADATA_API_NAME, strict=strict,
            )
        ):
            return True
        return any(
            other.id != publication.id
            and any(
                _is_shared_metadata_api(resource.kind, resource.name)
                for resource in other.resources
            )
            for other in await self._repository.list_mcp_publications(
                publication.tenant_id, gateway_id=publication.gateway_id
            )
        )

    def _unpublish_removals(self, publication: McpPublication) -> list[PublishedResource]:
        discovery = (
            PublishedResourceKind.API_OPERATION, PublishedResourceKind.API_OPERATION_POLICY,
        )
        if not publication.is_self_hosted():
            discovery = discovery[::-1]
        order = [
            (PublishedResourceKind.GATEWAY_API, publication.api_name),
            (PublishedResourceKind.API, publication.api_name),
            (PublishedResourceKind.API, publication.metadata_api_name),
            (PublishedResourceKind.API_OPERATION, MCP_METADATA_OPERATION),
            (PublishedResourceKind.API_POLICY, publication.metadata_api_name),
            *((kind, publication.metadata_api_name) for kind in discovery),
            (PublishedResourceKind.API, MCP_METADATA_API_NAME),
            (PublishedResourceKind.POLICY_FRAGMENT, publication.fragment_name),
            (PublishedResourceKind.BACKEND, publication.backend_name),
        ]
        rank = {key: index for index, key in enumerate(order)}
        return sorted(
            publication.created_resources(),
            key=lambda item: rank.get((item.kind, item.name), 99),
        )

    def _resource_for_step(
        self, publication: McpPublication, step: PublishPlanStep | PublishStepResult
    ) -> _Resource:
        return next(
            (
                item
                for item in _desired_resources(publication)
                if item.kind == step.kind and item.name == step.name
            ),
            _Resource(step.kind, step.name, step.resource_id.rsplit("/", 1)[-1]),
        )


def _is_guid(value: str) -> bool:
    parts = value.split("-")
    lengths = [8, 4, 4, 4, 12]
    return len(parts) == 5 and all(
        len(part) == length and all(char in "0123456789abcdefABCDEF" for char in part)
        for part, length in zip(parts, lengths, strict=True)
    )


def _can_call_models(principal: Principal) -> bool:
    """Whether an MCP server can call models as this principal: an application, by object ID."""

    return subject_kind_for(principal.kind) == EntitlementSubjectKind.APPLICATION and _is_guid(
        principal.object_id
    )
