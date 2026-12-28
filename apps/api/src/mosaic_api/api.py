from typing import Annotated, cast

from fastapi import APIRouter, Depends, Query, Request, Response, status

from mosaic_api.auth import AuthContext, require_admin, require_mosaic_role, require_portal_user
from mosaic_api.clouds import AzureCloud
from mosaic_api.config import Settings
from mosaic_api.domain import (
    AccessRequest,
    AccessRequestApproval,
    AccessRequestCreate,
    AccessRequestDecision,
    AccessRequestState,
    AdminAccessRequestDetail,
    AdminAccessRequestListItem,
    CatalogEntry,
    CatalogEntryUpdate,
    ConsoleAccess,
    DeclaredDeploymentCreate,
    Entitlement,
    EntitlementCreate,
    EntitlementResource,
    EntitlementResourceKind,
    EntitlementUpdate,
    Gateway,
    GatewayCreate,
    GatewayPolicyCapabilities,
    GatewayRuntimeAccessView,
    GatewaySuggestion,
    GatewaySyncRun,
    GatewayUpdate,
    GrantKey,
    GrantOverlapReport,
    Group,
    GroupCreate,
    GroupMembership,
    GroupUpdate,
    ImportRequest,
    KeyRevealRequest,
    KeyRevealResult,
    KeyRotateRequest,
    McpConnection,
    McpEndpoint,
    McpEndpointCreate,
    McpEndpointSyncRun,
    McpEndpointUpdate,
    McpServer,
    McpServerCandidateList,
    ModelApi,
    ModelApiCandidateList,
    ModelApiCatalogUpdate,
    ModelConnection,
    ModelEndpoint,
    ModelEndpointCreate,
    ModelEndpointSuggestionView,
    ModelEndpointSyncRun,
    ModelEndpointUpdate,
    ModelEndpointView,
    PolicyPreview,
    PolicyPreviewRequest,
    PortalAccessRequest,
    PortalAccessRequestDetail,
    PortalEntitlementView,
    PortalMcpConnection,
    PortalModelConnection,
    PortalProfile,
    PortalResolvedEntitlementView,
    Principal,
    PrincipalCreate,
    PrincipalUpdate,
    Publication,
    PublicationCreate,
    PublicationLockInfo,
    PublicationUpdate,
    PublishableModel,
    PublishPlan,
    PublishRecoveryRequest,
    PublishRun,
    RequestFormConfiguration,
    RequestFormContextInput,
    RequestFormPreviewInput,
    RequestFormPublishInput,
    RequestFormResolution,
    RequestFormRevision,
    ResolvedEntitlement,
    SelfHostedEvidence,
    SelfHostedEvidenceCreate,
    SelfHostedEvidenceSummary,
    SelfHostedGateway,
    SelfHostedGatewayCandidate,
    SelfHostedGatewayCreate,
    SelfHostedGoneCreate,
    SelfHostedRetirement,
)
from mosaic_api.endpoint_readiness import model_endpoint_view, runtime_access_view
from mosaic_api.environments import (
    EnvironmentAssignmentRequest,
    EnvironmentAssignmentResult,
    EnvironmentCatalogView,
    EnvironmentCreate,
    EnvironmentSettingsUpdate,
    EnvironmentSuggestionList,
    EnvironmentUpdate,
    PortalEnvironment,
)
from mosaic_api.errors import ValidationError
from mosaic_api.integrations.policy import render_policy_preview
from mosaic_api.observed import (
    GatewayPolicyView,
    ObservedApi,
    ObservedApimGroup,
    ObservedApimUser,
    ObservedAvailableModel,
    ObservedBackend,
    ObservedMcpServer,
    ObservedMcpTool,
    ObservedModelDeployment,
    ObservedNamedValue,
    ObservedOperation,
    ObservedProduct,
    ObservedSubscription,
    ScopedPolicyView,
)
from mosaic_api.repositories import ModelEndpointRepository
from mosaic_api.services import (
    DirectoryService,
    EntitlementService,
    EnvironmentFindingsService,
    EnvironmentService,
    GatewayService,
    McpEndpointService,
    ModelEndpointService,
    PortalService,
    PublishingService,
    UsageService,
)
from mosaic_api.services.bedrock_keys import BedrockKeyService
from mosaic_api.services.directory import Actor
from mosaic_api.services.environment_findings import EnvironmentFindingList
from mosaic_api.services.model_access import (
    portal_entitlement_view,
    portal_mcp_connection,
    portal_model_connection,
    portal_resolved_entitlement_view,
)
from mosaic_api.services.portal_access import PortalAccessService
from mosaic_api.services.usage import MyUsageReport, UsagePeriod

Admin = Annotated[AuthContext, Depends(require_admin)]
PortalUser = Annotated[AuthContext, Depends(require_portal_user)]
AnyMosaicRole = Annotated[AuthContext, Depends(require_mosaic_role)]


def _service(request: Request) -> DirectoryService:
    return cast(DirectoryService, request.app.state.directory_service)


def _gateways(request: Request) -> GatewayService:
    return cast(GatewayService, request.app.state.gateway_service)


def _endpoints(request: Request) -> ModelEndpointService:
    return cast(ModelEndpointService, request.app.state.model_endpoint_service)


async def _follow_bedrock_key(request: Request, endpoint: ModelEndpoint) -> None:
    """Look at a Bedrock key that was just stored now, rather than when the worker next does."""

    if endpoint.is_bedrock():
        await cast(BedrockKeyService, request.app.state.bedrock_key_service).key_changed(endpoint)


def _entitlements(request: Request) -> EntitlementService:
    return cast(EntitlementService, request.app.state.entitlement_service)


def _environments(request: Request) -> EnvironmentService:
    return cast(EnvironmentService, request.app.state.environment_service)


def _environment_findings(request: Request) -> EnvironmentFindingsService:
    return cast(EnvironmentFindingsService, request.app.state.environment_findings_service)


def _publishing(request: Request) -> PublishingService:
    return cast(PublishingService, request.app.state.publishing_service)


def _portal_access(request: Request) -> PortalAccessService:
    return cast(PortalAccessService, request.app.state.portal_access_service)


def _portal(request: Request) -> PortalService:
    return cast(PortalService, request.app.state.portal_service)


def _usage(request: Request) -> UsageService:
    return cast(UsageService, request.app.state.usage_service)


def _mcp_endpoints(request: Request) -> McpEndpointService:
    return cast(McpEndpointService, request.app.state.mcp_endpoint_service)


def _actor(auth: AuthContext) -> Actor:
    return Actor(
        object_id=auth.object_id,
        tenant_id=auth.tenant_id,
        group_ids=auth.group_ids,
        groups_overage=auth.groups_overage,
        name=auth.name,
        username=auth.username,
    )


router = APIRouter(prefix="/api/v1", tags=["admin"])
portal_router = APIRouter(prefix="/api/v1/me", tags=["portal"])


@portal_router.get("/entitlements", response_model=list[PortalEntitlementView])
async def my_entitlements(request: Request, auth: PortalUser) -> list[PortalEntitlementView]:
    return [
        portal_entitlement_view(item)
        for item in await _portal_access(request).list_for_caller(_actor(auth))
    ]


@portal_router.get("/usage", response_model=MyUsageReport)
async def my_usage(
    request: Request, auth: PortalUser, period: Annotated[UsagePeriod, Query()] = "30d"
) -> MyUsageReport:
    return await _usage(request).my_usage(_actor(auth), period)


@portal_router.get(
    "/entitlements/{entitlement_id}/connection", response_model=PortalModelConnection
)
async def my_model_connection(
    request: Request, auth: PortalUser, entitlement_id: str
) -> PortalModelConnection:
    return portal_model_connection(
        await _portal_access(request).connection(_actor(auth), entitlement_id)
    )


@portal_router.get(
    "/entitlements/{entitlement_id}/mcp-connection", response_model=PortalMcpConnection
)
async def my_mcp_connection(
    request: Request, auth: PortalUser, entitlement_id: str
) -> PortalMcpConnection:
    return portal_mcp_connection(
        await _portal_access(request).mcp_connection(_actor(auth), entitlement_id)
    )


@portal_router.post("/entitlements/{entitlement_id}/keys/reveal", response_model=KeyRevealResult)
async def reveal_my_key(
    request: Request, auth: PortalUser, entitlement_id: str, payload: KeyRevealRequest
) -> KeyRevealResult:
    return await _portal_access(request).reveal_key(_actor(auth), entitlement_id, payload.slot)


@portal_router.post(
    "/entitlements/{entitlement_id}/keys",
    response_model=GrantKey,
    status_code=status.HTTP_201_CREATED,
)
async def create_my_key(request: Request, auth: PortalUser, entitlement_id: str) -> GrantKey:
    """Create the key for one of the caller's own applied direct grants."""

    return await _portal_access(request).create_key(_actor(auth), entitlement_id)


@portal_router.post("/entitlements/{entitlement_id}/keys/rotate", response_model=GrantKey)
async def rotate_my_key(
    request: Request, auth: PortalUser, entitlement_id: str, payload: KeyRotateRequest
) -> GrantKey:
    return await _portal_access(request).rotate_key(_actor(auth), entitlement_id, payload.slot)


@portal_router.delete("/entitlements/{entitlement_id}/keys", response_model=GrantKey)
async def delete_my_key(request: Request, auth: PortalUser, entitlement_id: str) -> GrantKey:
    return await _portal_access(request).delete_key(_actor(auth), entitlement_id)


@router.get("/entitlements/{entitlement_id}/connection", response_model=ModelConnection)
async def model_connection(
    request: Request, auth: Admin, entitlement_id: str
) -> ModelConnection:
    return await _portal_access(request).connection(
        _actor(auth), entitlement_id, administrator=True
    )


@router.get("/entitlements/{entitlement_id}/mcp-connection", response_model=McpConnection)
async def mcp_connection(
    request: Request, auth: Admin, entitlement_id: str
) -> McpConnection:
    return await _portal_access(request).mcp_connection(
        _actor(auth), entitlement_id, administrator=True
    )


@router.post("/entitlements/{entitlement_id}/keys/reveal", response_model=KeyRevealResult)
async def reveal_grant_key(
    request: Request, auth: Admin, entitlement_id: str, payload: KeyRevealRequest
) -> KeyRevealResult:
    return await _portal_access(request).reveal_key(
        _actor(auth), entitlement_id, payload.slot, administrator=True
    )


@router.post(
    "/entitlements/{entitlement_id}/keys",
    response_model=GrantKey,
    status_code=status.HTTP_201_CREATED,
)
async def create_grant_key(request: Request, auth: Admin, entitlement_id: str) -> GrantKey:
    """Create the key for any applied direct grant, such as an application's or an agent's."""

    return await _portal_access(request).create_key(
        _actor(auth), entitlement_id, administrator=True
    )


@router.post("/entitlements/{entitlement_id}/keys/rotate", response_model=GrantKey)
async def rotate_grant_key(
    request: Request, auth: Admin, entitlement_id: str, payload: KeyRotateRequest
) -> GrantKey:
    return await _portal_access(request).rotate_key(
        _actor(auth), entitlement_id, payload.slot, administrator=True
    )


@router.delete("/entitlements/{entitlement_id}/keys", response_model=GrantKey)
async def delete_grant_key(request: Request, auth: Admin, entitlement_id: str) -> GrantKey:
    return await _portal_access(request).delete_key(
        _actor(auth), entitlement_id, administrator=True
    )


@router.post("/publications/{publication_id}/model-api", response_model=ModelApi)
async def link_published_model(
    request: Request, auth: Admin, publication_id: str
) -> ModelApi:
    return await _publishing(request).link_model_api(_actor(auth), publication_id)


@router.post("/publications/{publication_id}/recover", response_model=PublishRun)
async def recover_model_access(
    request: Request, auth: Admin, publication_id: str, payload: PublishRecoveryRequest
) -> PublishRun:
    return await _publishing(request).recover_interrupted(
        _actor(auth),
        publication_id,
        run_id=payload.run_id,
        confirm_quiesced=payload.confirm_quiesced,
    )


@router.get("/publications/{publication_id}/lock", response_model=PublicationLockInfo)
async def publication_lock_info(
    request: Request, auth: Admin, publication_id: str
) -> PublicationLockInfo:
    return PublicationLockInfo(
        publication_id=publication_id,
        owner_id=await _publishing(request).get_lock_owner(_actor(auth), publication_id),
    )


@router.get("/principals", response_model=list[Principal])
async def list_principals(request: Request, auth: Admin) -> list[Principal]:
    return await _service(request).list_principals(_actor(auth))


@router.post("/principals", response_model=Principal, status_code=status.HTTP_201_CREATED)
async def create_principal(request: Request, auth: Admin, payload: PrincipalCreate) -> Principal:
    return await _service(request).create_principal(_actor(auth), payload)


@router.get("/principals/{principal_id}", response_model=Principal)
async def get_principal(request: Request, auth: Admin, principal_id: str) -> Principal:
    return await _service(request).get_principal(_actor(auth), principal_id)


@router.patch("/principals/{principal_id}", response_model=Principal)
async def update_principal(
    request: Request, auth: Admin, principal_id: str, payload: PrincipalUpdate
) -> Principal:
    return await _service(request).update_principal(_actor(auth), principal_id, payload)


@router.delete("/principals/{principal_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_principal(request: Request, auth: Admin, principal_id: str) -> Response:
    await _service(request).delete_principal(_actor(auth), principal_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/groups", response_model=list[Group])
async def list_groups(request: Request, auth: Admin) -> list[Group]:
    return await _service(request).list_groups(_actor(auth))


@router.post("/groups", response_model=Group, status_code=status.HTTP_201_CREATED)
async def create_group(request: Request, auth: Admin, payload: GroupCreate) -> Group:
    return await _service(request).create_group(_actor(auth), payload)


@router.get("/groups/{group_id}", response_model=Group)
async def get_group(request: Request, auth: Admin, group_id: str) -> Group:
    return await _service(request).get_group(_actor(auth), group_id)


@router.patch("/groups/{group_id}", response_model=Group)
async def update_group(request: Request, auth: Admin, group_id: str, payload: GroupUpdate) -> Group:
    return await _service(request).update_group(_actor(auth), group_id, payload)


@router.delete("/groups/{group_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_group(request: Request, auth: Admin, group_id: str) -> Response:
    await _service(request).delete_group(_actor(auth), group_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/groups/{group_id}/members", response_model=list[GroupMembership])
async def list_memberships(request: Request, auth: Admin, group_id: str) -> list[GroupMembership]:
    return await _service(request).list_memberships(_actor(auth), group_id)


@router.put("/groups/{group_id}/members/{principal_id}", response_model=GroupMembership)
async def add_membership(
    request: Request,
    auth: Admin,
    group_id: str,
    principal_id: str,
    response: Response,
) -> GroupMembership:
    membership, created = await _service(request).add_membership(
        _actor(auth), group_id, principal_id
    )
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return membership


@router.delete(
    "/groups/{group_id}/members/{principal_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def remove_membership(
    request: Request, auth: Admin, group_id: str, principal_id: str
) -> Response:
    await _service(request).remove_membership(_actor(auth), group_id, principal_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/policies/preview", response_model=PolicyPreview)
async def preview_policy(payload: PolicyPreviewRequest, _auth: Admin) -> PolicyPreview:
    return render_policy_preview(payload)


@router.get("/environment-catalog", response_model=EnvironmentCatalogView)
async def environment_catalog(request: Request, auth: Admin) -> EnvironmentCatalogView:
    return await _environments(request).view(_actor(auth))


@router.post(
    "/environment-catalog/environments",
    response_model=EnvironmentCatalogView,
    status_code=status.HTTP_201_CREATED,
)
async def create_environment(
    request: Request, auth: Admin, payload: EnvironmentCreate
) -> EnvironmentCatalogView:
    return await _environments(request).create_environment(_actor(auth), payload)


@router.patch(
    "/environment-catalog/environments/{key}",
    response_model=EnvironmentCatalogView,
)
async def update_environment(
    request: Request, auth: Admin, key: str, payload: EnvironmentUpdate
) -> EnvironmentCatalogView:
    return await _environments(request).update_environment(_actor(auth), key, payload)


@router.delete(
    "/environment-catalog/environments/{key}",
    response_model=EnvironmentCatalogView,
)
async def delete_environment(
    request: Request, auth: Admin, key: str
) -> EnvironmentCatalogView:
    return await _environments(request).delete_environment(_actor(auth), key)


@router.patch(
    "/environment-catalog/settings",
    response_model=EnvironmentCatalogView,
)
async def update_environment_settings(
    request: Request, auth: Admin, payload: EnvironmentSettingsUpdate
) -> EnvironmentCatalogView:
    return await _environments(request).update_settings(_actor(auth), payload)


@router.get("/environment-suggestions", response_model=EnvironmentSuggestionList)
async def list_environment_suggestions(
    request: Request, auth: Admin
) -> EnvironmentSuggestionList:
    return await _environments(request).suggestions(_actor(auth))


@router.post("/environment-assignments", response_model=EnvironmentAssignmentResult)
async def assign_environments(
    request: Request, auth: Admin, payload: EnvironmentAssignmentRequest
) -> EnvironmentAssignmentResult:
    return await _environments(request).assign_environments(_actor(auth), payload)


@router.get("/environment-findings", response_model=EnvironmentFindingList)
async def list_environment_findings(
    request: Request,
    auth: Admin,
    gateway_id: Annotated[str | None, Query(alias="gatewayId")] = None,
) -> EnvironmentFindingList:
    return await _environment_findings(request).list_findings(_actor(auth), gateway_id=gateway_id)


@router.get("/gateways", response_model=list[Gateway])
async def list_gateways(request: Request, auth: Admin) -> list[Gateway]:
    return await _gateways(request).list_gateways(_actor(auth))


@router.post("/gateways", response_model=Gateway, status_code=status.HTTP_201_CREATED)
async def register_gateway(request: Request, auth: Admin, payload: GatewayCreate) -> Gateway:
    return await _gateways(request).register(_actor(auth), payload)


@router.get("/gateways/suggested", response_model=list[GatewaySuggestion])
async def suggested_gateways(
    request: Request, auth: Admin,
    azure_cloud: Annotated[AzureCloud, Query(alias="azureCloud")] = "commercial",
    azure_connection_id: Annotated[str | None, Query(alias="azureConnectionId")] = None,
) -> list[GatewaySuggestion]:
    return await _gateways(request).suggestions(
        _actor(auth), azure_cloud=azure_cloud, azure_connection_id=azure_connection_id
    )


@router.get("/gateways/{gateway_id}", response_model=Gateway)
async def get_gateway(request: Request, auth: Admin, gateway_id: str) -> Gateway:
    return await _gateways(request).get_gateway(_actor(auth), gateway_id)


@router.get("/gateways/{gateway_id}/self-hosted", response_model=list[SelfHostedGateway])
async def list_self_hosted_gateways(
    request: Request, auth: Admin, gateway_id: str
) -> list[SelfHostedGateway]:
    return await _gateways(request).self_hosted_gateways(_actor(auth), gateway_id)


@router.get(
    "/gateways/{gateway_id}/self-hosted/candidates", response_model=list[SelfHostedGatewayCandidate]
)
async def list_self_hosted_gateway_candidates(
    request: Request, auth: Admin, gateway_id: str
) -> list[SelfHostedGatewayCandidate]:
    return await _gateways(request).self_hosted_candidates(_actor(auth), gateway_id)


@router.post(
    "/gateways/{gateway_id}/self-hosted",
    response_model=SelfHostedGateway,
    status_code=status.HTTP_201_CREATED,
)
async def register_self_hosted_gateway(
    request: Request, auth: Admin, gateway_id: str, payload: SelfHostedGatewayCreate
) -> SelfHostedGateway:
    return await _gateways(request).register_self_hosted(_actor(auth), gateway_id, payload)


@router.get(
    "/gateways/{gateway_id}/self-hosted/{runtime_id}/evidence",
    response_model=SelfHostedEvidenceSummary,
)
async def list_self_hosted_evidence(
    request: Request, auth: Admin, gateway_id: str, runtime_id: str
) -> SelfHostedEvidenceSummary:
    return await _gateways(request).self_hosted_evidence(_actor(auth), gateway_id, runtime_id)


@router.post(
    "/gateways/{gateway_id}/self-hosted/{runtime_id}/evidence",
    response_model=SelfHostedEvidence,
    status_code=status.HTTP_201_CREATED,
)
async def record_self_hosted_evidence(
    request: Request, auth: Admin, gateway_id: str, runtime_id: str,
    payload: SelfHostedEvidenceCreate,
) -> SelfHostedEvidence:
    return await _gateways(request).record_self_hosted_evidence(
        _actor(auth), gateway_id, runtime_id, payload
    )


@router.get(
    "/gateways/{gateway_id}/self-hosted/{runtime_id}/retirement",
    response_model=SelfHostedRetirement,
)
async def get_self_hosted_retirement(
    request: Request, auth: Admin, gateway_id: str, runtime_id: str
) -> SelfHostedRetirement:
    return await _gateways(request).self_hosted_retirement(_actor(auth), gateway_id, runtime_id)


@router.post(
    "/gateways/{gateway_id}/self-hosted/{runtime_id}/gone", response_model=SelfHostedGateway
)
async def mark_self_hosted_gateway_gone(
    request: Request, auth: Admin, gateway_id: str, runtime_id: str,
    payload: SelfHostedGoneCreate,
) -> SelfHostedGateway:
    return await _gateways(request).mark_self_hosted_gone(
        _actor(auth), gateway_id, runtime_id, payload
    )


@router.delete("/gateways/{gateway_id}/self-hosted/{runtime_id}/gone", status_code=204)
async def withdraw_self_hosted_gateway_gone(
    request: Request, auth: Admin, gateway_id: str, runtime_id: str
) -> Response:
    await _gateways(request).withdraw_self_hosted_gone(_actor(auth), gateway_id, runtime_id)
    return Response(status_code=204)


@router.delete("/gateways/{gateway_id}/self-hosted/{runtime_id}", status_code=204)
async def remove_self_hosted_gateway(
    request: Request, auth: Admin, gateway_id: str, runtime_id: str
) -> Response:
    await _gateways(request).remove_self_hosted(_actor(auth), gateway_id, runtime_id)
    return Response(status_code=204)


@router.get(
    "/gateways/{gateway_id}/policy-capabilities", response_model=GatewayPolicyCapabilities
)
async def gateway_policy_capabilities(
    request: Request,
    auth: Admin,
    gateway_id: str,
    resource_kind: Annotated[EntitlementResourceKind | None, Query(alias="resourceKind")] = None,
    resource_id: Annotated[str | None, Query(alias="resourceId")] = None,
    scope_id: Annotated[str | None, Query(alias="scopeId")] = None,
) -> GatewayPolicyCapabilities:
    if "apiShape" in request.query_params:
        raise ValidationError("API shape is resolved from resource records, not a caller hint.")
    if (resource_kind is None) != (resource_id is None):
        raise ValidationError("A policy target needs both resourceKind and resourceId.")
    if resource_kind in {"poolModel", "product", "modelDeployment"} and not scope_id:
        raise ValidationError("This policy target needs its exact scopeId.")
    if scope_id is not None and resource_kind is None:
        raise ValidationError("scopeId needs a resource target.")
    resource = (
        EntitlementResource(kind=resource_kind, id=resource_id, scope_id=scope_id)
        if resource_kind is not None and resource_id is not None else None
    )
    endpoints = cast(ModelEndpointRepository, request.app.state.model_endpoint_repository)
    return await _gateways(request).policy_capabilities(
        _actor(auth), gateway_id, resource, endpoints=endpoints
    )


@router.patch("/gateways/{gateway_id}", response_model=Gateway)
async def update_gateway(
    request: Request, auth: Admin, gateway_id: str, payload: GatewayUpdate
) -> Gateway:
    return await _gateways(request).update(_actor(auth), gateway_id, payload)


@router.delete("/gateways/{gateway_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_gateway(request: Request, auth: Admin, gateway_id: str) -> Response:
    await _gateways(request).delete(_actor(auth), gateway_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/gateways/{gateway_id}/preflight", response_model=Gateway)
async def preflight_gateway(request: Request, auth: Admin, gateway_id: str) -> Gateway:
    return await _gateways(request).preflight(_actor(auth), gateway_id)


@router.post(
    "/gateways/{gateway_id}/sync",
    response_model=GatewaySyncRun,
    status_code=status.HTTP_202_ACCEPTED,
)
async def sync_gateway(request: Request, auth: Admin, gateway_id: str) -> GatewaySyncRun:
    return await _gateways(request).start_sync(_actor(auth), gateway_id)


@router.get("/gateways/{gateway_id}/sync-runs", response_model=list[GatewaySyncRun])
async def list_sync_runs(request: Request, auth: Admin, gateway_id: str) -> list[GatewaySyncRun]:
    return await _gateways(request).list_sync_runs(_actor(auth), gateway_id)


@router.get("/gateways/{gateway_id}/sync-runs/{run_id}", response_model=GatewaySyncRun)
async def get_sync_run(
    request: Request, auth: Admin, gateway_id: str, run_id: str
) -> GatewaySyncRun:
    return await _gateways(request).get_sync_run(_actor(auth), run_id, gateway_id=gateway_id)


@router.get("/gateways/{gateway_id}/apis", response_model=list[ObservedApi])
async def list_gateway_apis(request: Request, auth: Admin, gateway_id: str) -> list[ObservedApi]:
    return await _gateways(request).list_apis(_actor(auth), gateway_id)


@router.get("/gateways/{gateway_id}/operations", response_model=list[ObservedOperation])
async def list_gateway_operations(
    request: Request, auth: Admin, gateway_id: str, api: str | None = None
) -> list[ObservedOperation]:
    return await _gateways(request).list_operations(_actor(auth), gateway_id, api)


@router.get("/gateways/{gateway_id}/products", response_model=list[ObservedProduct])
async def list_gateway_products(
    request: Request, auth: Admin, gateway_id: str
) -> list[ObservedProduct]:
    return await _gateways(request).list_products(_actor(auth), gateway_id)


@router.get("/gateways/{gateway_id}/subscriptions", response_model=list[ObservedSubscription])
async def list_gateway_subscriptions(
    request: Request, auth: Admin, gateway_id: str
) -> list[ObservedSubscription]:
    return await _gateways(request).list_subscriptions(_actor(auth), gateway_id)


@router.get("/gateways/{gateway_id}/users", response_model=list[ObservedApimUser])
async def list_gateway_users(
    request: Request, auth: Admin, gateway_id: str
) -> list[ObservedApimUser]:
    return await _gateways(request).list_users(_actor(auth), gateway_id)


@router.get("/gateways/{gateway_id}/groups", response_model=list[ObservedApimGroup])
async def list_gateway_groups(
    request: Request, auth: Admin, gateway_id: str
) -> list[ObservedApimGroup]:
    return await _gateways(request).list_groups(_actor(auth), gateway_id)


@router.get("/gateways/{gateway_id}/backends", response_model=list[ObservedBackend])
async def list_gateway_backends(
    request: Request, auth: Admin, gateway_id: str
) -> list[ObservedBackend]:
    return await _gateways(request).list_backends(_actor(auth), gateway_id)


@router.get("/gateways/{gateway_id}/named-values", response_model=list[ObservedNamedValue])
async def list_gateway_named_values(
    request: Request, auth: Admin, gateway_id: str
) -> list[ObservedNamedValue]:
    return await _gateways(request).list_named_values(_actor(auth), gateway_id)


@router.get("/gateways/{gateway_id}/policies", response_model=GatewayPolicyView)
async def get_gateway_policies(
    request: Request, auth: Admin, gateway_id: str
) -> GatewayPolicyView:
    return await _gateways(request).policy_view(_actor(auth), gateway_id)


@router.get(
    "/gateways/{gateway_id}/apis/{api_name}/operations/{operation_name}/policy",
    response_model=ScopedPolicyView,
)
async def get_operation_policy(
    request: Request, auth: Admin, gateway_id: str, api_name: str, operation_name: str
) -> ScopedPolicyView:
    return await _gateways(request).operation_policy(
        _actor(auth), gateway_id, api_name, operation_name
    )


@router.get("/model-endpoints", response_model=list[ModelEndpointView])
async def list_model_endpoints(request: Request, auth: Admin) -> list[ModelEndpointView]:
    return [
        model_endpoint_view(endpoint)
        for endpoint in await _endpoints(request).list_endpoints(_actor(auth))
    ]


@router.post(
    "/model-endpoints", response_model=ModelEndpointView, status_code=status.HTTP_201_CREATED
)
async def register_model_endpoint(
    request: Request, auth: Admin, payload: ModelEndpointCreate
) -> ModelEndpointView:
    endpoint = await _endpoints(request).register(_actor(auth), payload)
    await _follow_bedrock_key(request, endpoint)
    return model_endpoint_view(endpoint)


@router.get("/model-endpoints/suggested", response_model=ModelEndpointSuggestionView)
async def suggested_model_endpoints(
    request: Request, auth: Admin,
    azure_cloud: Annotated[AzureCloud, Query(alias="azureCloud")] = "commercial",
    azure_connection_id: Annotated[str | None, Query(alias="azureConnectionId")] = None,
) -> ModelEndpointSuggestionView:
    return await _endpoints(request).suggestions(
        _actor(auth), azure_cloud=azure_cloud, azure_connection_id=azure_connection_id
    )


@router.get("/model-endpoints/{endpoint_id}", response_model=ModelEndpointView)
async def get_model_endpoint(request: Request, auth: Admin, endpoint_id: str) -> ModelEndpointView:
    return model_endpoint_view(await _endpoints(request).get_endpoint(_actor(auth), endpoint_id))


@router.patch("/model-endpoints/{endpoint_id}", response_model=ModelEndpointView)
async def update_model_endpoint(
    request: Request, auth: Admin, endpoint_id: str, payload: ModelEndpointUpdate
) -> ModelEndpointView:
    endpoint = await _endpoints(request).update(_actor(auth), endpoint_id, payload)
    if payload.api_key is not None or payload.credential_secret_uri is not None:
        await _follow_bedrock_key(request, endpoint)
    return model_endpoint_view(endpoint)


@router.delete("/model-endpoints/{endpoint_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_model_endpoint(request: Request, auth: Admin, endpoint_id: str) -> Response:
    await _endpoints(request).delete(_actor(auth), endpoint_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/model-endpoints/{endpoint_id}/preflight", response_model=ModelEndpointView)
async def preflight_model_endpoint(
    request: Request, auth: Admin, endpoint_id: str
) -> ModelEndpointView:
    return model_endpoint_view(
        await _endpoints(request).preflight(_actor(auth), endpoint_id, check_provider_key=True)
    )


@router.post(
    "/model-endpoints/{endpoint_id}/sync",
    response_model=ModelEndpointSyncRun,
    status_code=status.HTTP_202_ACCEPTED,
)
async def sync_model_endpoint(
    request: Request, auth: Admin, endpoint_id: str
) -> ModelEndpointSyncRun:
    return await _endpoints(request).start_sync(_actor(auth), endpoint_id)


@router.get(
    "/model-endpoints/{endpoint_id}/sync-runs", response_model=list[ModelEndpointSyncRun]
)
async def list_model_endpoint_sync_runs(
    request: Request, auth: Admin, endpoint_id: str
) -> list[ModelEndpointSyncRun]:
    return await _endpoints(request).list_sync_runs(_actor(auth), endpoint_id)


@router.get(
    "/model-endpoints/{endpoint_id}/sync-runs/{run_id}", response_model=ModelEndpointSyncRun
)
async def get_model_endpoint_sync_run(
    request: Request, auth: Admin, endpoint_id: str, run_id: str
) -> ModelEndpointSyncRun:
    return await _endpoints(request).get_sync_run(_actor(auth), run_id)


@router.get(
    "/model-endpoints/{endpoint_id}/deployments", response_model=list[ObservedModelDeployment]
)
async def list_model_endpoint_deployments(
    request: Request, auth: Admin, endpoint_id: str
) -> list[ObservedModelDeployment]:
    return await _endpoints(request).list_deployments(_actor(auth), endpoint_id)


@router.post(
    "/model-endpoints/{endpoint_id}/declared-deployments",
    response_model=ModelEndpointView,
    status_code=status.HTTP_201_CREATED,
)
async def declare_model_endpoint_deployment(
    request: Request, auth: Admin, endpoint_id: str, payload: DeclaredDeploymentCreate
) -> ModelEndpointView:
    return model_endpoint_view(
        await _endpoints(request).declare_deployment(_actor(auth), endpoint_id, payload)
    )


@router.delete(
    "/model-endpoints/{endpoint_id}/declared-deployments/{deployment_name:path}",
    response_model=ModelEndpointView,
)
async def remove_model_endpoint_declared_deployment(
    request: Request, auth: Admin, endpoint_id: str, deployment_name: str
) -> ModelEndpointView:
    return model_endpoint_view(
        await _endpoints(request).remove_declared_deployment(
            _actor(auth), endpoint_id, deployment_name
        )
    )


@router.get(
    "/model-endpoints/{endpoint_id}/available-models",
    response_model=list[ObservedAvailableModel],
)
async def list_model_endpoint_available_models(
    request: Request, auth: Admin, endpoint_id: str
) -> list[ObservedAvailableModel]:
    return await _endpoints(request).list_available_models(_actor(auth), endpoint_id)


@router.get(
    "/model-endpoints/{endpoint_id}/runtime-access", response_model=list[GatewayRuntimeAccessView]
)
async def get_model_endpoint_runtime_access(
    request: Request, auth: Admin, endpoint_id: str
) -> list[GatewayRuntimeAccessView]:
    return [
        runtime_access_view(row)
        for row in await _endpoints(request).runtime_access(_actor(auth), endpoint_id)
    ]


@router.get("/mcp-endpoints", response_model=list[McpEndpoint])
async def list_mcp_endpoints(request: Request, auth: Admin) -> list[McpEndpoint]:
    return await _mcp_endpoints(request).list_endpoints(_actor(auth))


@router.post("/mcp-endpoints", response_model=McpEndpoint, status_code=status.HTTP_201_CREATED)
async def register_mcp_endpoint(
    request: Request, auth: Admin, payload: McpEndpointCreate
) -> McpEndpoint:
    return await _mcp_endpoints(request).register(_actor(auth), payload)


@router.get("/mcp-endpoints/{endpoint_id}", response_model=McpEndpoint)
async def get_mcp_endpoint(request: Request, auth: Admin, endpoint_id: str) -> McpEndpoint:
    return await _mcp_endpoints(request).get_endpoint(_actor(auth), endpoint_id)


@router.patch("/mcp-endpoints/{endpoint_id}", response_model=McpEndpoint)
async def update_mcp_endpoint(
    request: Request, auth: Admin, endpoint_id: str, payload: McpEndpointUpdate
) -> McpEndpoint:
    return await _mcp_endpoints(request).update(_actor(auth), endpoint_id, payload)


@router.delete("/mcp-endpoints/{endpoint_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_mcp_endpoint(request: Request, auth: Admin, endpoint_id: str) -> Response:
    await _mcp_endpoints(request).delete(_actor(auth), endpoint_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/mcp-endpoints/{endpoint_id}/preflight", response_model=McpEndpoint)
async def preflight_mcp_endpoint(request: Request, auth: Admin, endpoint_id: str) -> McpEndpoint:
    return await _mcp_endpoints(request).preflight(_actor(auth), endpoint_id)


@router.post(
    "/mcp-endpoints/{endpoint_id}/sync",
    response_model=McpEndpointSyncRun,
    status_code=status.HTTP_202_ACCEPTED,
)
async def sync_mcp_endpoint(
    request: Request, auth: Admin, endpoint_id: str
) -> McpEndpointSyncRun:
    return await _mcp_endpoints(request).start_sync(_actor(auth), endpoint_id)


@router.get("/mcp-endpoints/{endpoint_id}/sync-runs", response_model=list[McpEndpointSyncRun])
async def list_mcp_endpoint_sync_runs(
    request: Request, auth: Admin, endpoint_id: str
) -> list[McpEndpointSyncRun]:
    return await _mcp_endpoints(request).list_sync_runs(_actor(auth), endpoint_id)


@router.get(
    "/mcp-endpoints/{endpoint_id}/sync-runs/{run_id}", response_model=McpEndpointSyncRun
)
async def get_mcp_endpoint_sync_run(
    request: Request, auth: Admin, endpoint_id: str, run_id: str
) -> McpEndpointSyncRun:
    return await _mcp_endpoints(request).get_sync_run(_actor(auth), run_id)


@router.get("/mcp-endpoints/{endpoint_id}/tools", response_model=list[ObservedMcpTool])
async def list_mcp_endpoint_tools(
    request: Request, auth: Admin, endpoint_id: str
) -> list[ObservedMcpTool]:
    return await _mcp_endpoints(request).list_tools(_actor(auth), endpoint_id)


@router.get("/gateways/{gateway_id}/mcp-servers", response_model=list[ObservedMcpServer])
async def list_gateway_mcp_servers(
    request: Request, auth: Admin, gateway_id: str
) -> list[ObservedMcpServer]:
    return await _gateways(request).list_observed_mcp_servers(_actor(auth), gateway_id)


@router.get("/gateways/{gateway_id}/importable-apis", response_model=ModelApiCandidateList)
async def list_importable_apis(
    request: Request, auth: Admin, gateway_id: str
) -> ModelApiCandidateList:
    return await _gateways(request).list_importable_apis(_actor(auth), gateway_id)


@router.get(
    "/gateways/{gateway_id}/importable-mcp-servers", response_model=McpServerCandidateList
)
async def list_importable_mcp_servers(
    request: Request, auth: Admin, gateway_id: str
) -> McpServerCandidateList:
    return await _gateways(request).list_importable_mcp_servers(_actor(auth), gateway_id)


@router.post(
    "/gateways/{gateway_id}/import-apis",
    response_model=list[ModelApi],
    status_code=status.HTTP_201_CREATED,
)
async def import_model_apis(
    request: Request, auth: Admin, gateway_id: str, payload: ImportRequest
) -> list[ModelApi]:
    """Record that MOSAIC governs these APIs as models. Nothing changes in API Management.

    Answers 409, and imports none of them, when one is already governed as an ordinary API or an
    MCP server.
    """

    return await _gateways(request).import_model_apis(_actor(auth), gateway_id, payload)


@router.post(
    "/gateways/{gateway_id}/import-mcp-servers",
    response_model=list[McpServer],
    status_code=status.HTTP_201_CREATED,
)
async def import_mcp_servers(
    request: Request, auth: Admin, gateway_id: str, payload: ImportRequest
) -> list[McpServer]:
    """Record that MOSAIC governs these MCP servers. Nothing changes in API Management.

    Answers 409, and imports none of them, when one is already governed as an ordinary API or a
    model.
    """

    return await _gateways(request).import_mcp_servers(_actor(auth), gateway_id, payload)


@router.get("/model-apis", response_model=list[ModelApi])
async def list_model_apis(
    request: Request, auth: Admin, gateway: str | None = None
) -> list[ModelApi]:
    return await _gateways(request).list_model_apis(_actor(auth), gateway)


@router.get("/mcp-servers", response_model=list[McpServer])
async def list_mcp_servers(
    request: Request, auth: Admin, gateway: str | None = None
) -> list[McpServer]:
    return await _gateways(request).list_mcp_servers(_actor(auth), gateway)


@router.delete("/model-apis/{model_api_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_model_api(request: Request, auth: Admin, model_api_id: str) -> Response:
    await _gateways(request).delete_model_api(_actor(auth), model_api_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/mcp-servers/{mcp_server_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_mcp_server(request: Request, auth: Admin, mcp_server_id: str) -> Response:
    await _gateways(request).delete_mcp_server(_actor(auth), mcp_server_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.patch("/model-apis/{model_api_id}/catalog", response_model=ModelApi)
async def update_model_api_catalog(
    request: Request, auth: Admin, model_api_id: str, payload: ModelApiCatalogUpdate
) -> ModelApi:
    return await _gateways(request).update_model_api_catalog(_actor(auth), model_api_id, payload)


@router.patch("/mcp-servers/{mcp_server_id}/catalog", response_model=McpServer)
async def update_mcp_server_catalog(
    request: Request, auth: Admin, mcp_server_id: str, payload: CatalogEntryUpdate
) -> McpServer:
    return await _gateways(request).update_mcp_server_catalog(
        _actor(auth), mcp_server_id, payload
    )


@router.get("/entitlements", response_model=list[Entitlement])
async def list_entitlements(
    request: Request,
    auth: Admin,
    subject: str | None = None,
    resource: str | None = None,
    cost_center: Annotated[str | None, Query(alias="costCenter")] = None,
) -> list[Entitlement]:
    return await _entitlements(request).list_entitlements(
        _actor(auth), subject_id=subject, resource_id=resource, cost_center_id=cost_center
    )


@router.post("/entitlements", response_model=Entitlement, status_code=status.HTTP_201_CREATED)
async def create_entitlement(
    request: Request, auth: Admin, payload: EntitlementCreate
) -> Entitlement:
    return await _entitlements(request).create_entitlement(_actor(auth), payload)


@router.get("/entitlements/resolve", response_model=list[ResolvedEntitlement])
async def resolve_entitlements(
    request: Request,
    auth: Admin,
    principal_id: Annotated[str, Query(alias="principalId")],
) -> list[ResolvedEntitlement]:
    """Effective access for one principal, including what a group grant contributes."""

    return await _entitlements(request).resolve_for_principal(_actor(auth), principal_id)


@router.get("/entitlements/overlaps", response_model=GrantOverlapReport)
async def grant_overlaps(
    request: Request,
    auth: Admin,
    resource: str | None = None,
) -> GrantOverlapReport:
    return await _entitlements(request).list_overlaps(_actor(auth), resource_id=resource)


@router.get("/entitlements/{entitlement_id}", response_model=Entitlement)
async def get_entitlement(request: Request, auth: Admin, entitlement_id: str) -> Entitlement:
    return await _entitlements(request).get_entitlement(_actor(auth), entitlement_id)


@router.patch("/entitlements/{entitlement_id}", response_model=Entitlement)
async def update_entitlement(
    request: Request, auth: Admin, entitlement_id: str, payload: EntitlementUpdate
) -> Entitlement:
    return await _entitlements(request).update_entitlement(
        _actor(auth), entitlement_id, payload
    )


@router.delete("/entitlements/{entitlement_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_entitlement(request: Request, auth: Admin, entitlement_id: str) -> Response:
    await _entitlements(request).delete_entitlement(_actor(auth), entitlement_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/access-requests", response_model=list[AdminAccessRequestListItem])
async def list_access_requests(
    request: Request, auth: Admin, state: str | None = None
) -> list[AdminAccessRequestListItem]:
    return await _entitlements(request).list_access_request_items(_actor(auth), state=state)

@router.get("/request-form", response_model=RequestFormConfiguration)
async def get_request_form(request: Request, auth: Admin) -> RequestFormConfiguration:
    return (await _entitlements(request).request_forms.current(auth.tenant_id))[1]


@router.put("/request-form", response_model=RequestFormConfiguration)
async def publish_request_form(
    request: Request, auth: Admin, payload: RequestFormPublishInput,
) -> RequestFormConfiguration:
    return await _entitlements(request).publish_request_form(_actor(auth), payload)


@router.get("/request-form/revisions/{revision}", response_model=RequestFormRevision)
async def get_request_form_revision(
    request: Request, auth: Admin, revision: int,
) -> RequestFormRevision:
    return await _entitlements(request).request_forms.revision(_actor(auth), revision)


@router.post("/request-form/preview", response_model=RequestFormResolution)
async def preview_request_form(
    request: Request, auth: Admin, payload: RequestFormPreviewInput,
) -> RequestFormResolution:
    return await _entitlements(request).preview_request_form(_actor(auth), payload)


@router.get("/access-requests/{request_id}", response_model=AdminAccessRequestDetail)
async def access_request_detail(
    request: Request, auth: Admin, request_id: str,
) -> AdminAccessRequestDetail:
    return await _entitlements(request).access_request_detail(_actor(auth), request_id)


@router.post("/access-requests/{request_id}/approve", response_model=AccessRequest)
async def approve_access_request(
    request: Request, auth: Admin, request_id: str, payload: AccessRequestApproval
) -> AccessRequest:
    """Approve a request and create the requester's grant intent in the same write.

    The grant is desired state. API Management changes only when its model plan is reviewed and
    applied. Approving an already approved request returns it unchanged.
    """

    return await _entitlements(request).approve_access_request(
        _actor(auth), request_id, payload
    )


@router.post("/access-requests/{request_id}/deny", response_model=AccessRequest)
async def deny_access_request(
    request: Request, auth: Admin, request_id: str, payload: AccessRequestDecision
) -> AccessRequest:
    return await _entitlements(request).decide_access_request(
        _actor(auth), request_id, state=AccessRequestState.DENIED, note=payload.note
    )


@router.get("/gateways/{gateway_id}/publishable-models", response_model=list[PublishableModel])
async def list_publishable_models(
    request: Request, auth: Admin, gateway_id: str
) -> list[PublishableModel]:
    return await _publishing(request).publishable_models(_actor(auth), gateway_id)


@router.get("/publications", response_model=list[Publication])
async def list_publications(
    request: Request, auth: Admin, gateway: str | None = None
) -> list[Publication]:
    return await _publishing(request).list_publications(_actor(auth), gateway)


@router.post("/publications", response_model=Publication, status_code=status.HTTP_201_CREATED)
async def create_publication(
    request: Request, auth: Admin, payload: PublicationCreate
) -> Publication:
    return await _publishing(request).create(_actor(auth), payload)


@router.get("/publications/{publication_id}", response_model=Publication)
async def get_publication(request: Request, auth: Admin, publication_id: str) -> Publication:
    return await _publishing(request).get_publication(_actor(auth), publication_id)


@router.patch("/publications/{publication_id}", response_model=Publication)
async def update_publication(
    request: Request, auth: Admin, publication_id: str, payload: PublicationUpdate
) -> Publication:
    return await _publishing(request).update(_actor(auth), publication_id, payload)


@router.delete("/publications/{publication_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_publication(request: Request, auth: Admin, publication_id: str) -> Response:
    await _publishing(request).delete(_actor(auth), publication_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/publications/{publication_id}/plan", response_model=PublishPlan)
async def plan_publication(request: Request, auth: Admin, publication_id: str) -> PublishPlan:
    return await _publishing(request).plan(_actor(auth), publication_id)


@router.post(
    "/publications/{publication_id}/apply",
    response_model=PublishRun,
    status_code=status.HTTP_202_ACCEPTED,
)
async def apply_publication(
    request: Request, auth: Admin, publication_id: str, plan: str | None = None
) -> PublishRun:
    return await _publishing(request).apply(_actor(auth), publication_id, plan)


@router.post("/publications/{publication_id}/unpublish-plan", response_model=PublishPlan)
async def plan_unpublish_publication(
    request: Request, auth: Admin, publication_id: str
) -> PublishPlan:
    """Plan an unpublish for review: what it deletes and whose access it ends. Deletes nothing."""

    return await _publishing(request).plan_unpublish(_actor(auth), publication_id)


@router.post(
    "/publications/{publication_id}/unpublish",
    response_model=PublishRun,
    status_code=status.HTTP_202_ACCEPTED,
)
async def unpublish_publication(
    request: Request, auth: Admin, publication_id: str, plan: str | None = None
) -> PublishRun:
    """Run the reviewed unpublish plan named by ``plan``. Without one, nothing is removed."""

    return await _publishing(request).unpublish(_actor(auth), publication_id, plan)


@router.get("/publications/{publication_id}/runs", response_model=list[PublishRun])
async def list_publish_runs(
    request: Request, auth: Admin, publication_id: str
) -> list[PublishRun]:
    return await _publishing(request).list_runs(_actor(auth), publication_id)


@router.get("/publications/{publication_id}/runs/{run_id}", response_model=PublishRun)
async def get_publish_run(
    request: Request, auth: Admin, publication_id: str, run_id: str
) -> PublishRun:
    return await _publishing(request).get_run(_actor(auth), run_id)


@router.get("/publish-plans/{plan_id}", response_model=PublishPlan)
async def get_publish_plan(request: Request, auth: Admin, plan_id: str) -> PublishPlan:
    return await _publishing(request).get_plan(_actor(auth), plan_id)


# --- Administrator console -------------------------------------------------------------------
# The one console route that does not demand ``Admin``. The console calls it before showing
# anything, so a caller holding only ``User`` is told the console is not for them instead of being
# shown an administrator shell whose every request is refused. It returns the caller's own roles
# and nothing else.


@router.get("/console/me", response_model=ConsoleAccess, tags=["console"])
async def console_access(request: Request, auth: AnyMosaicRole) -> ConsoleAccess:
    settings: Settings = request.app.state.settings
    mosaic_roles = auth.roles & {settings.required_role, settings.portal_role}
    return ConsoleAccess(
        roles=sorted(mosaic_roles),
        is_admin=settings.required_role in auth.roles,
    )


# --- End-user portal -------------------------------------------------------------------------
# Every route below is scoped to the caller's own token. None of them accept a subject or requester
# parameter, because the only thing separating one portal user from another's grants is that these
# handlers never ask who to look up.


@router.get("/portal/me", response_model=PortalProfile, tags=["portal"])
async def portal_profile(request: Request, auth: PortalUser) -> PortalProfile:
    settings: Settings = request.app.state.settings
    return await _portal(request).profile(
        _actor(auth),
        roles=list(auth.roles),
        is_admin=settings.required_role in auth.roles,
    )


@router.get(
    "/portal/entitlements", response_model=list[PortalResolvedEntitlementView], tags=["portal"]
)
async def portal_entitlements(
    request: Request, auth: PortalUser
) -> list[PortalResolvedEntitlementView]:
    return [
        portal_resolved_entitlement_view(item)
        for item in await _portal(request).my_entitlements(_actor(auth))
    ]


@router.get("/portal/catalog", response_model=list[CatalogEntry], tags=["portal"])
async def portal_catalog(request: Request, auth: PortalUser) -> list[CatalogEntry]:
    return await _portal(request).catalog(_actor(auth))


@router.get("/portal/environments", response_model=list[PortalEnvironment], tags=["portal"])
async def portal_environments(request: Request, auth: PortalUser) -> list[PortalEnvironment]:
    return await _environments(request).portal_environments(_actor(auth))


@router.get("/portal/access-requests", response_model=list[PortalAccessRequest], tags=["portal"])
async def portal_access_requests(request: Request, auth: PortalUser) -> list[PortalAccessRequest]:
    return await _portal(request).my_access_requests(_actor(auth))

@router.post(
    "/portal/access-requests/form", response_model=RequestFormResolution, tags=["portal"],
)
async def portal_request_form(
    request: Request, auth: PortalUser, payload: RequestFormContextInput,
) -> RequestFormResolution:
    return await _entitlements(request).resolve_request_form(_actor(auth), payload)


@router.get(
    "/portal/access-requests/{request_id}",
    response_model=PortalAccessRequestDetail,
    tags=["portal"],
)
async def portal_access_request_detail(
    request: Request, auth: PortalUser, request_id: str,
) -> PortalAccessRequestDetail:
    return await _portal(request).access_request_detail(_actor(auth), request_id)


@router.post(
    "/portal/access-requests",
    response_model=PortalAccessRequest,
    status_code=status.HTTP_201_CREATED,
    tags=["portal"],
)
async def create_portal_access_request(
    request: Request, auth: PortalUser, payload: AccessRequestCreate
) -> PortalAccessRequest:
    return await _portal(request).create_access_request(_actor(auth), payload)


@router.post(
    "/portal/access-requests/{request_id}/withdraw",
    response_model=PortalAccessRequest,
    tags=["portal"],
)
async def withdraw_portal_access_request(
    request: Request, auth: PortalUser, request_id: str
) -> PortalAccessRequest:
    return await _portal(request).withdraw_access_request(_actor(auth), request_id)
