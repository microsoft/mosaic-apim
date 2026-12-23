from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

import structlog
from pydantic import SecretStr

from mosaic_api.attribution import AttributionCaller
from mosaic_api.cost_centers import CostCenterBook
from mosaic_api.domain import (
    MCP_APPLICATION_ROLE,
    MCP_DELEGATED_SCOPE,
    SELF_HOSTED_CHAT_API_VERSION,
    ApimResourceId,
    AuditEvent,
    ConnectionAttribution,
    ConnectionOperation,
    Entitlement,
    Gateway,
    GrantKey,
    KeyRevealResult,
    KeySharedModel,
    KeyState,
    ManagementMode,
    McpAccessGrant,
    McpConnection,
    McpPublication,
    McpServer,
    McpTransportType,
    ModelAccessGrant,
    ModelConnection,
    PoolAccessGrant,
    Principal,
    PrincipalKind,
    Publication,
    PublicationStatus,
    PublishedResource,
    PublishedResourceKind,
    TokenEnforcement,
    mcp_resource_metadata_url,
    mcp_server_url,
    model_access_subscription_name,
    new_id,
    principal_object_id_key,
    subject_kind_for,
)
from mosaic_api.errors import ConflictError, DomainError, NotFoundError, ValidationError
from mosaic_api.integrations.access_policy import governed_operations
from mosaic_api.integrations.apim.model_apis import operations_for
from mosaic_api.integrations.graph import DirectoryLookup
from mosaic_api.integrations.pool_policy import DEPLOYMENT_PARAMETER, governed_pool_operations
from mosaic_api.model_pools import ModelPool, PoolModel
from mosaic_api.repositories import (
    DirectoryRepository,
    EntitlementRepository,
    GatewayRepository,
)
from mosaic_api.services.attribution import (
    AppliedGrant,
    caller_from_directory,
    connection_attribution,
)
from mosaic_api.services.automatic_keys import (
    KeyOwner,
    reconcile_initial_keys,
    record_key_owner,
    validate_owner_runtime,
)
from mosaic_api.services.directory import Actor, find_unique_principal
from mosaic_api.services.entitlements import EntitlementService
from mosaic_api.services.mcp_access import entitlement_mcp_publication
from mosaic_api.services.model_access import (
    CostCenterIntent,
    cost_center_intent,
    effective_enforcement,
    entitlement_intent_digest,
    grant_key_display_name,
    owns_grant_subscription,
    portal_entitlement,
    portal_runtime,
    publication_lock,
)
from mosaic_api.services.pool_access import (
    entitlement_key_name,
    entitlement_model_pool,
    is_pool_model_entitlement,
    key_shared_models,
    pool_key_display_name,
)
from mosaic_api.services.self_hosted import (
    EvidenceReader,
    require_applied_ingress,
)

logger = structlog.get_logger()

APPLICATION_ROLE = "Models.Invoke.Application"

_ENTRA_ONLY = "Access granted to a security group uses Entra tokens only; there's no key to reveal."


def _direct_key_required(gateway: Gateway) -> str:
    if gateway.azure_cloud == "government":
        return (
            "Government keys require an eligible direct grant; group grants cannot authorize calls."
        )
    return _ENTRA_ONLY


def _keys_disallowed(gateway: Gateway) -> str:
    if gateway.azure_cloud == "government":
        return "Keys are turned off for this cost center; Government key access is unavailable."
    return "Keys are turned off for this grant's cost center. Use a Microsoft Entra token."


# A pool model grant's routes never say "pool": the portal shows users models (ADR 0024).
_NOT_PUBLISHED = (
    "This model isn't published in API Management right now, so there's nothing to connect to"
)


def _mcp_status_message(status: str) -> str:
    if status == "applied":
        return "The gateway enforces this grant."
    if status == "applying":
        return "An administrator is applying this MCP server's access. Try again after it finishes."
    if status == "failed":
        return (
            "The last apply failed, so the gateway denies every call to this MCP server until an "
            "administrator applies it again."
        )
    if status == "unknown":
        return (
            "The gateway state is uncertain after an interrupted apply. An administrator needs "
            "to recover and apply this MCP server's access."
        )
    if status == "revocationPending":
        return (
            "This grant is disabled in MOSAIC but still applied at the gateway. An administrator "
            "needs to apply this MCP server's access to revoke it."
        )
    if status == "revoked":
        return "This grant is not enforced at the gateway."
    return (
        "This grant isn't applied yet. An administrator needs to plan and apply this MCP "
        "server's access."
    )


class CredentialReader(Protocol):
    async def read_key(
        self, subscription_name: str, api_name: str, slot: Literal["primary", "secondary"]
    ) -> SecretStr: ...


class KeyManager(Protocol):
    """Creates, rotates and deletes a grant's key in API Management. It never reads a key."""

    async def get_subscription(self, name: str) -> dict[str, Any] | None: ...

    async def create(self, name: str, *, display_name: str, api_name: str) -> None: ...

    async def regenerate(self, name: str, slot: Literal["primary", "secondary"]) -> None: ...

    async def delete(self, name: str) -> None: ...

    async def verify_runtime(
        self,
        *,
        api_name: str,
        fragment_name: str,
        policy_hashes: dict[str, str],
        mcp: bool = False,
        metadata_name: str | None = None,
        legacy_metadata: bool = False,
    ) -> None: ...


def _owns_subscription(gateway: Gateway, resources: list[PublishedResource], name: str) -> bool:
    """Whether the record says MOSAIC created this subscription, at its exact resource ID."""

    resource = gateway.arm_resource()
    expected_id = f"{resource.canonical}/subscriptions/{name}"
    return any(
        item.kind == PublishedResourceKind.SUBSCRIPTION
        and item.name == name
        and item.resource_id.casefold() == expected_id.casefold()
        and item.created_by_mosaic
        for item in resources
    )


def _owns_key(context: "_AccessContext", name: str) -> bool:
    """Whether the publication records creating this grant's key, at its exact resource ID."""

    return _owns_subscription(context.gateway, context.publication.resources, name)


def _owns_pool_key(context: "_PoolAccessContext", name: str) -> bool:
    """Whether the pool records creating this key, at its exact resource ID."""

    return _owns_subscription(context.gateway, context.pool.resources, name)


def _with_subscription(
    resources: list[PublishedResource], gateway: Gateway, name: str, *, present: bool
) -> list[PublishedResource]:
    """The resources, recording that MOSAIC created a key, or that it's gone."""

    resource = gateway.arm_resource()
    kept = [
        item
        for item in resources
        if not (item.kind == PublishedResourceKind.SUBSCRIPTION and item.name == name)
    ]
    if present:
        kept.append(
            PublishedResource(
                kind=PublishedResourceKind.SUBSCRIPTION,
                name=name,
                resource_id=f"{resource.canonical}/subscriptions/{name}",
                created_by_mosaic=True,
            )
        )
    return kept


def _require_scope(gateway: Gateway, api_name: str, live: dict[str, Any]) -> None:
    """Refuse to touch a subscription that isn't scoped to this grant's model API."""

    resource = gateway.arm_resource()
    relative = f"/apis/{api_name}"
    properties = live.get("properties") or {}
    scope = str(properties.get("scope", "") if isinstance(properties, dict) else "")
    if scope.rstrip("/").casefold() not in {
        relative.casefold(),
        f"{resource.canonical}{relative}".casefold(),
    }:
        raise ConflictError(
            "This grant's key is no longer scoped to its model in API Management. Ask an "
            "administrator to re-plan its access.",
            details={"reason": "keyScopeChanged"},
        )


def _require_key_scope(context: "_AccessContext", live: dict[str, Any]) -> None:
    _require_scope(context.gateway, context.publication.api_name, live)


def _key_exists_message(shared: list[KeySharedModel]) -> str:
    """Why a key can't be created again, naming the other models it already unlocks."""

    if not shared:
        return "This grant already has a key. Rotate it, or delete it first."
    names = [model.display_name for model in shared]
    listed = names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"
    return (
        f"This grant already has a key, which it shares with {listed}. Rotate it, or delete it "
        "first."
    )


@dataclass(frozen=True)
class _AccessContext:
    entitlement: Entitlement
    principal: Principal
    publication: Publication
    gateway: Gateway


@dataclass(frozen=True)
class _PoolAccessContext:
    """A grant on a pool model, with the pool and model it names (ADR 0024)."""

    entitlement: Entitlement
    principal: Principal
    pool: ModelPool
    model: PoolModel
    gateway: Gateway


@dataclass(frozen=True)
class _EntraDetails:
    """How a grant's holder signs in to its model with Microsoft Entra ID."""

    scope: str | None
    client_id: str | None
    required_app_role: str | None
    application_scope: str | None
    keys_available: bool
    via_group_id: str | None
    via_group_name: str | None


@dataclass(frozen=True)
class _KeyTarget:
    """The key a reveal reads, and what must not change while it reads it."""

    entitlement: Entitlement
    gateway: Gateway
    api_name: str
    subscription_name: str
    fingerprint: tuple[object, ...]


@dataclass
class _KeyChange:
    """What a key change has learned so far, for its audit records."""

    subscription_name: str | None = None
    cost_center_id: str | None = None


@dataclass(frozen=True)
class _McpAccessContext:
    entitlement: Entitlement
    principal: Principal
    server: McpServer
    gateway: Gateway
    publication: McpPublication | None


class PortalAccessService:
    def __init__(
        self,
        entitlements: EntitlementService,
        *,
        repository: EntitlementRepository,
        directory_repository: DirectoryRepository,
        gateway_repository: GatewayRepository,
        credential_factory: Callable[[ApimResourceId], CredentialReader],
        model_runtime_client_id: str | None = None,
        model_client_id: str | None = None,
        key_manager_factory: Callable[[ApimResourceId], KeyManager] | None = None,
        self_hosted_evidence: EvidenceReader | None = None,
        directory_lookup: DirectoryLookup | None = None,
    ) -> None:
        self._directory_lookup = directory_lookup
        self._entitlements = entitlements
        self._repository = repository
        self._directory = directory_repository
        self._gateways = gateway_repository
        self._credential_factory = credential_factory
        self._key_manager_factory = key_manager_factory
        self._runtime_client_id = model_runtime_client_id
        self._model_client_id = model_client_id
        self._self_hosted_evidence = self_hosted_evidence

    async def resume_automatic_keys(self, tenant_id: str) -> None:
        """Resume durable Government key setup, without applying policy or recovering runs.

        Call after the model, MCP and pool ``reap_stale_publish_runs`` startup passes. Retained
        durable locks are never stolen: interrupted applies still need explicit, quiesced
        recovery and a reviewed apply. Only published, applied owners are eligible.

        A sequential maintenance pass every five minutes is sufficient; there is no internal
        timer or background task. Key-operation failures persist safe per-grant status, and
        owner-level domain errors defer that owner. Repository/unexpected errors can propagate,
        so the caller should log a failed pass and retry later. Cancellation is not swallowed;
        cancel and await the caller's maintenance task before closing repositories/ARM clients.
        """

        if self._key_manager_factory is None:
            return
        owners: list[KeyOwner] = [
            *await self._gateways.list_publications(tenant_id),
            *await self._gateways.list_mcp_publications(tenant_id),
            *await self._gateways.list_model_pools(tenant_id),
        ]
        for owner in owners:
            gateway = await self._gateways.get_gateway(tenant_id, owner.gateway_id)
            if gateway is None or gateway.azure_cloud != "government":
                continue
            try:
                async with publication_lock(self._gateways, tenant_id, owner.id):
                    if isinstance(owner, ModelPool):
                        current: KeyOwner | None = await self._gateways.get_model_pool(
                            tenant_id, owner.id
                        )
                    elif isinstance(owner, McpPublication):
                        current = await self._gateways.get_mcp_publication(tenant_id, owner.id)
                    else:
                        current = await self._gateways.get_publication(tenant_id, owner.id)
                    if current is not None:
                        await reconcile_initial_keys(
                            current,
                            gateway,
                            repository=self._gateways,
                            directory=self._directory,
                            entitlements=self._repository,
                            book=await self._entitlements.cost_center_book(tenant_id),
                            manager=self._key_manager(gateway),
                        )
            except DomainError:
                logger.warning(
                    "automatic_key_retry_deferred", tenant_id=tenant_id, owner_id=owner.id
                )

    async def list_for_caller(self, actor: Actor) -> list[Entitlement]:
        group_object_ids = frozenset() if actor.groups_overage else actor.group_ids
        principal = await find_unique_principal(
            self._directory, actor.tenant_id, actor.object_id
        )
        direct: list[Entitlement] = []
        # A grant is effective per resource and cost center: a group grant under another cost
        # center than the caller's direct grant is still theirs to select with the header.
        direct_resource_keys: set[tuple[str, str, str, str]] = set()
        if principal is not None:
            expected_kind = subject_kind_for(principal.kind)
            direct = [
                entitlement
                for entitlement in await self._entitlements.list_entitlements(
                    actor, subject_id=principal.id
                )
                if entitlement.subject.kind == expected_kind
            ]
            direct_resource_keys = {
                (
                    str(entitlement.resource.kind),
                    entitlement.resource.id,
                    entitlement.resource.scope_id or "",
                    entitlement.cost_center_id,
                )
                for entitlement in direct
                if entitlement.enabled
            }
        security_groups = {
            item.id: item
            for item in await self._directory.list_principals(actor.tenant_id)
            if item.kind == PrincipalKind.SECURITY_GROUP
            and item.object_id.casefold() in group_object_ids
        }
        group_candidates = [
            entitlement
            for entitlement in await self._entitlements.list_entitlements(actor)
            if entitlement.enabled
            and entitlement.subject.kind == "securityGroup"
            and entitlement.subject.id in security_groups
            and (
                str(entitlement.resource.kind),
                entitlement.resource.id,
                entitlement.resource.scope_id or "",
                entitlement.cost_center_id,
            )
            not in direct_resource_keys
        ]
        effective = {
            item.entitlement.id
            for item in await self._entitlements.resolve_for_object_id(
                actor, actor.object_id, group_object_ids=group_object_ids
            )
        }
        return [
            portal_entitlement(item)
            for item in sorted(
                [*direct, *[item for item in group_candidates if item.id in effective]],
                key=lambda item: item.id,
            )
        ]

    async def _holder(
        self, actor: Actor, entitlement_id: str, *, administrator: bool
    ) -> tuple[Entitlement, Principal]:
        """The grant and its principal, when the caller holds it or uses an administrator route."""

        entitlement = await self._entitlements.get_entitlement(actor, entitlement_id)
        principal = await self._directory.get_principal(actor.tenant_id, entitlement.subject.id)
        if (
            principal is None
            or entitlement.subject.kind == "group"
            or (
                not administrator
                and principal.kind != PrincipalKind.SECURITY_GROUP
                and principal_object_id_key(principal.object_id)
                != principal_object_id_key(actor.object_id)
            )
            or (
                not administrator
                and principal.kind == PrincipalKind.SECURITY_GROUP
                and (actor.groups_overage or principal.object_id.casefold() not in actor.group_ids)
            )
        ):
            raise NotFoundError("Entitlement was not found")
        if not administrator and principal.kind != PrincipalKind.SECURITY_GROUP:
            caller = await find_unique_principal(
                self._directory, actor.tenant_id, actor.object_id
            )
            if caller is None or caller.id != principal.id:
                raise NotFoundError("Entitlement was not found")
            principal = caller
        expected_kind = subject_kind_for(principal.kind)
        if entitlement.subject.kind != expected_kind:
            raise ConflictError("The grant no longer matches its principal's identity kind")
        return entitlement, principal

    async def _grant_pool_id(self, actor: Actor, entitlement_id: str) -> str | None:
        """The pool a pool model grant names, or None for any other grant.

        Read before the caller's access is checked: it chooses only which path checks it, and
        what the audit records. An entitlement's resource never changes.
        """

        entitlement = await self._repository.get_entitlement(actor.tenant_id, entitlement_id)
        if entitlement is None or not is_pool_model_entitlement(entitlement):
            return None
        return entitlement.resource.scope_id or ""

    async def _context(
        self, actor: Actor, entitlement_id: str, *, administrator: bool
    ) -> _AccessContext:
        entitlement, principal = await self._holder(
            actor, entitlement_id, administrator=administrator
        )
        if entitlement.resource.kind != "modelApi":
            raise ConflictError("Connection details are available for published model grants only")
        model_api = await self._gateways.get_model_api(actor.tenant_id, entitlement.resource.id)
        if model_api is None or model_api.publication_id is None:
            raise ConflictError("This model API is not linked to a MOSAIC publication")
        publication = await self._gateways.get_publication(
            actor.tenant_id, model_api.publication_id
        )
        if (
            publication is None
            or publication.model_api_id != model_api.id
            or publication.gateway_id != model_api.gateway_id
            or publication.api_name != model_api.api_name
        ):
            raise ConflictError("The publication binding changed; re-plan model access")
        if not publication.has_applied_api():
            # Unpublished: the gateway no longer serves the endpoint these details would describe.
            raise ConflictError(
                "This model isn't published in API Management right now, so there's nothing to "
                "connect to",
                details={"reason": "notPublished"},
            )
        gateway = await self._gateways.get_gateway(actor.tenant_id, publication.gateway_id)
        if gateway is None:
            raise ConflictError("The publication's gateway is no longer registered")
        return _AccessContext(entitlement, principal, publication, gateway)

    async def connection(
        self, actor: Actor, entitlement_id: str, *, administrator: bool = False
    ) -> ModelConnection:
        if await self._grant_pool_id(actor, entitlement_id) is not None:
            return await self._pool_connection(actor, entitlement_id, administrator=administrator)
        context = await self._context(actor, entitlement_id, administrator=administrator)
        publication = context.publication
        url = (
            await require_applied_ingress(
                self._gateways, context.gateway, publication, self._self_hosted_evidence,
                actor.object_id,
            )
            if publication.is_self_hosted() else context.gateway.capabilities.gateway_url
        )
        if url is None:
            raise ConflictError("Synchronize the gateway to discover its model API endpoint")
        snapshot = publication.applied_access
        audience = snapshot.audience if snapshot else self._runtime_client_id
        entra = self._entra_details(context.entitlement, context.principal, audience)
        if context.gateway.azure_cloud == "government":
            audience = None
            entra = _EntraDetails(
                None,
                None,
                None,
                None,
                entra.keys_available,
                entra.via_group_id,
                entra.via_group_name,
            )
        operations = (
            governed_operations(publication)
            if publication.governed_access is not None or snapshot is not None
            else operations_for(publication)
        )
        book = await self._entitlements.cost_center_book(actor.tenant_id)
        intent = cost_center_intent(context.entitlement, context.principal, book)
        if publication.is_self_hosted():
            matches = [
                grant for grant in snapshot.grants
                if grant.entitlement_id == entitlement_id and grant.enabled
            ] if snapshot and snapshot.settings.entra_enabled else []
            if (
                len(matches) != 1 or intent is None or not context.entitlement.enabled
                or matches[0].subject != context.entitlement.subject
                or matches[0].object_id.casefold() != context.principal.object_id.casefold()
                or matches[0].intent_digest != entitlement_intent_digest(
                    context.entitlement, context.principal, intent
                )
            ):
                raise ConflictError(
                    "This grant has not been applied to the selected local gateway.",
                    details={"reason": "localGatewayNotReady"},
                )
        return ModelConnection(
            entitlement_id=entitlement_id,
            azure_cloud=context.gateway.azure_cloud,
            publication_id=publication.id,
            gateway_id=publication.gateway_id,
            endpoint=f"{str(url).rstrip('/')}/{publication.api_path.strip('/')}",
            self_hosted=True if publication.is_self_hosted() else None,
            api_version=(
                SELF_HOSTED_CHAT_API_VERSION
                if publication.is_self_hosted() and publication.private_backend is None else None
            ),
            deployment_name=publication.deployment_name,
            tenant_id=actor.tenant_id,
            # The route decides, not the caller's role: an administrator reading their own grant
            # through /api/v1/me gets the end-user response.
            runtime=(
                context.entitlement.runtime
                if administrator
                else portal_runtime(context.entitlement.runtime)
            ),
            applied_methods=snapshot.settings if snapshot else None,
            entra_audience=audience,
            entra_scope=entra.scope,
            entra_client_id=entra.client_id,
            api_shape=publication.api_shape,
            operations=[
                ConnectionOperation(
                    name=operation.name, method=operation.method, path=operation.url_template
                )
                for operation in operations
            ],
            publication_limits=(
                snapshot.publication_enforcement if snapshot else publication.enforcement
            ),
            grant_limits=context.entitlement.enforcement,
            principal_kind=context.principal.kind,
            required_app_role=entra.required_app_role,
            entra_application_scope=entra.application_scope,
            keys_available=entra.keys_available and not publication.is_self_hosted(),
            via_group_id=entra.via_group_id,
            via_group_name=entra.via_group_name,
            cost_center=book.ref(context.entitlement.cost_center_id),
            key_exists=entra.keys_available
            and owns_grant_subscription(publication, context.entitlement.id)
            and (
                context.gateway.azure_cloud == "commercial"
                or publication.key_lifecycle.get(
                    model_access_subscription_name(
                        publication.tenant_id, publication.id, context.entitlement.id
                    )
                )
                == "ready"
            ),
            keys_allowed_by_cost_center=intent.keys_allowed if intent else False,
            attribution=(
                await self._attribution(
                    actor,
                    context.entitlement,
                    context.principal,
                    snapshot.grants,
                    book,
                    administrator=administrator,
                )
                if snapshot is not None and snapshot.settings.entra_enabled
                else None
            ),
        )

    async def _attribution(
        self,
        actor: Actor,
        entitlement: Entitlement,
        principal: Principal,
        grants: Sequence[AppliedGrant],
        book: CostCenterBook,
        *,
        administrator: bool,
    ) -> ConnectionAttribution | None:
        """Who pays when this grant's holder names no cost center.

        The holder's own request is answered from their token's groups, as the gateway would. An
        administrator's is answered from the directory; a group's grant is anyone's, so it says
        only what the header does.
        """

        enabled = [grant for grant in grants if grant.enabled]
        if not administrator:
            caller = AttributionCaller(
                actor.object_id, group_ids=actor.group_ids, groups_missing=actor.groups_overage
            )
            return connection_attribution(enabled, entitlement, caller, book)
        if principal.kind == PrincipalKind.SECURITY_GROUP:
            return connection_attribution(enabled, entitlement, None, book)
        caller, known = await caller_from_directory(self._directory_lookup, principal, enabled)
        return connection_attribution(enabled, entitlement, caller, book, groups_known=known)

    def _entra_details(
        self, entitlement: Entitlement, principal: Principal, audience: str | None
    ) -> _EntraDetails:
        current_audience = bool(
            audience and audience.casefold() == (self._runtime_client_id or "").casefold()
        )
        delegated = entitlement.subject.kind == "user"
        scope_suffix = "Models.Invoke" if delegated else ".default"
        client_id: str | None = None
        required_app_role: str | None = None
        application_scope: str | None = None
        keys_available = True
        via_group_id: str | None = None
        via_group_name: str | None = None
        if principal.kind == PrincipalKind.AGENT_IDENTITY:
            client_id = principal.object_id
            required_app_role = APPLICATION_ROLE
        elif principal.kind == PrincipalKind.AGENT_USER:
            client_id = principal.identity_parent_id
        elif entitlement.subject.kind == "application":
            required_app_role = APPLICATION_ROLE
        elif delegated and current_audience:
            client_id = self._model_client_id
        if entitlement.subject.kind == "securityGroup":
            scope_suffix = "Models.Invoke"
            client_id = self._model_client_id if current_audience else None
            application_scope = f"api://{audience}/.default" if audience else None
            required_app_role = APPLICATION_ROLE
            keys_available = False
            via_group_id = principal.id
            via_group_name = principal.label or principal.object_id
        return _EntraDetails(
            scope=f"api://{audience}/{scope_suffix}" if audience else None,
            client_id=client_id,
            required_app_role=required_app_role,
            application_scope=application_scope,
            keys_available=keys_available,
            via_group_id=via_group_id,
            via_group_name=via_group_name,
        )

    # -- pool models (ADR 0024) -------------------------------------------------------------

    async def _pool_context(
        self, actor: Actor, entitlement_id: str, *, administrator: bool
    ) -> _PoolAccessContext:
        entitlement, principal = await self._holder(
            actor, entitlement_id, administrator=administrator
        )
        pool = await entitlement_model_pool(self._gateways, entitlement)
        if pool is None:
            raise ConflictError("This model is no longer registered")
        model = pool.pool_model(entitlement.resource.id)
        # Only a governed pool serves its grants, and only the models its last apply wrote.
        if pool.governed_access is None or model is None or not pool.serves_model(model.id):
            raise ConflictError(_NOT_PUBLISHED, details={"reason": "notPublished"})
        gateway = await self._gateways.get_gateway(actor.tenant_id, pool.gateway_id)
        if gateway is None:
            raise ConflictError("This model's gateway is no longer registered")
        return _PoolAccessContext(entitlement, principal, pool, model, gateway)

    async def _pool_connection(
        self, actor: Actor, entitlement_id: str, *, administrator: bool
    ) -> ModelConnection:
        """A pool model's connection: the pool's endpoint, and the model's name to send.

        Every model in the pool shares the endpoint, and under one cost center a key too. The
        response never names the pool's members, their endpoints, or their regions.
        """

        context = await self._pool_context(actor, entitlement_id, administrator=administrator)
        pool = context.pool
        model = context.model
        url = context.gateway.capabilities.gateway_url
        if url is None:
            raise ConflictError("Synchronize the gateway to discover its model API endpoint")
        if pool.api_shape is None:
            raise ConflictError(_NOT_PUBLISHED, details={"reason": "notPublished"})
        try:
            specs = governed_pool_operations(pool.api_shape)
        except ValidationError as error:
            raise ConflictError(
                "This model's API style has no operations governed access supports"
            ) from error
        placeholder = f"{{{DEPLOYMENT_PARAMETER}}}"
        snapshot = pool.applied_access
        audience = snapshot.audience if snapshot else self._runtime_client_id
        entra = self._entra_details(context.entitlement, context.principal, audience)
        if context.gateway.azure_cloud == "government":
            audience = None
            entra = _EntraDetails(
                None,
                None,
                None,
                None,
                entra.keys_available,
                entra.via_group_id,
                entra.via_group_name,
            )
        book = await self._entitlements.cost_center_book(actor.tenant_id)
        intent = cost_center_intent(context.entitlement, context.principal, book)
        key_name = entitlement_key_name(pool, context.entitlement) if entra.keys_available else None
        safeguard = pool.safeguard
        return ModelConnection(
            entitlement_id=entitlement_id,
            azure_cloud=context.gateway.azure_cloud,
            publication_id=pool.id,
            gateway_id=pool.gateway_id,
            endpoint=f"{str(url).rstrip('/')}/{pool.api_path.strip('/')}",
            deployment_name=model.public_name,
            tenant_id=actor.tenant_id,
            runtime=(
                context.entitlement.runtime
                if administrator
                else portal_runtime(context.entitlement.runtime)
            ),
            applied_methods=snapshot.settings if snapshot else None,
            entra_audience=audience,
            entra_scope=entra.scope,
            entra_client_id=entra.client_id,
            api_shape=pool.api_shape,
            operations=[
                ConnectionOperation(
                    name=spec.name,
                    method=spec.method,
                    path=spec.url_template.replace(placeholder, model.public_name),
                )
                for spec in specs
            ],
            # The safeguard every caller of the model shares, counted per pool model.
            publication_limits=(
                TokenEnforcement(
                    counter_key_expression=model.id,
                    tokens_per_minute=safeguard.tokens_per_minute,
                    token_quota=safeguard.token_quota,
                    token_quota_period=safeguard.token_quota_period,
                    estimate_prompt_tokens=False,
                )
                if safeguard is not None
                else None
            ),
            grant_limits=context.entitlement.enforcement,
            principal_kind=context.principal.kind,
            required_app_role=entra.required_app_role,
            entra_application_scope=entra.application_scope,
            keys_available=entra.keys_available,
            via_group_id=entra.via_group_id,
            via_group_name=entra.via_group_name,
            cost_center=book.ref(context.entitlement.cost_center_id),
            key_exists=key_name is not None
            and _owns_pool_key(context, key_name)
            and (
                context.gateway.azure_cloud == "commercial"
                or pool.key_lifecycle.get(key_name) == "ready"
            ),
            keys_allowed_by_cost_center=intent.keys_allowed if intent else False,
            attribution=(
                await self._attribution(
                    actor,
                    context.entitlement,
                    context.principal,
                    snapshot.grants_for(model.id),
                    book,
                    administrator=administrator,
                )
                if snapshot is not None and snapshot.settings.entra_enabled
                else None
            ),
            pool_id=pool.id,
            # Administrators manage pools; the portal shows users only models.
            pool_name=pool.display_name if administrator else None,
            pool_model_id=model.id,
            key_shared_with=key_shared_models(pool, key_name, context.entitlement.id),
            token_metering=snapshot.token_metering if snapshot else True,
        )

    @staticmethod
    def _applied_pool_grant(
        context: _PoolAccessContext,
        intent: CostCenterIntent | None,
        *,
        require_key: bool = True,
    ) -> PoolAccessGrant:
        """The applied direct grant a pool key serves, refusing anything not exactly applied.

        ``require_key`` False is for creating the key, which can't be owned yet.
        """

        entitlement = context.entitlement
        pool = context.pool
        snapshot = pool.applied_access
        if (
            not entitlement.enabled
            or (
                context.gateway.azure_cloud == "government"
                and context.gateway.management_mode != ManagementMode.MANAGE
            )
            or pool.status != PublicationStatus.PUBLISHED
            or pool.access_state != "applied"
            or pool.governed_access is None
            or not pool.governed_access.keys_enabled
            or snapshot is None
            or not snapshot.settings.keys_enabled
            or snapshot.settings != pool.governed_access
        ):
            raise ConflictError(
                "Key access requires an enabled grant successfully applied to API Management"
            )
        matches = [grant for grant in snapshot.grants if grant.entitlement_id == entitlement.id]
        if len(matches) != 1:
            raise ConflictError("This grant has not been applied to API Management")
        grant = matches[0]
        if grant.is_group_grant or grant.key_name is None:
            raise ConflictError(_direct_key_required(context.gateway))
        expected_name = entitlement_key_name(pool, entitlement)
        if (
            not grant.enabled
            or grant.revoked
            or intent is None
            or grant.subject != entitlement.subject
            or grant.object_id.casefold() != context.principal.object_id.casefold()
            or grant.pool_model_id != context.model.id
            or grant.enforcement != effective_enforcement(entitlement, intent)
            or grant.intent_digest
            != entitlement_intent_digest(entitlement, context.principal, intent)
            or grant.required_cost_center_group_id != intent.required_cost_center_group_id
            or grant.key_name != expected_name
        ):
            raise ConflictError("Apply the pending changes to this grant before using its key")
        if not grant.keys_allowed or not intent.keys_allowed:
            raise ConflictError(
                _keys_disallowed(context.gateway),
                details={"reason": "costCenterKeysOff"},
            )
        if require_key and not _owns_pool_key(context, grant.key_name):
            raise ConflictError(
                "This grant has no key yet. Create one first.",
                details={"reason": "noKey"},
            )
        return grant

    async def _verify_government_runtime(
        self, gateway: Gateway, owner: Publication | McpPublication | ModelPool
    ) -> None:
        if gateway.azure_cloud == "government":
            await validate_owner_runtime(self._key_manager(gateway), owner)

    async def _pool_key_context(
        self, actor: Actor, entitlement_id: str, *, administrator: bool
    ) -> tuple[_PoolAccessContext, PoolAccessGrant]:
        context = await self._pool_context(actor, entitlement_id, administrator=administrator)
        if await self._gateways.get_publication_lock(actor.tenant_id, context.pool.id) is not None:
            raise ConflictError(
                "A change to this model's access is in progress or needs recovery; key retrieval "
                "is blocked"
            )
        return context, self._applied_pool_grant(
            context, await self._intent(actor, context, require_current=True)
        )

    async def _mcp_context(
        self, actor: Actor, entitlement_id: str, *, administrator: bool
    ) -> _McpAccessContext:
        entitlement, principal = await self._holder(
            actor, entitlement_id, administrator=administrator
        )
        if entitlement.resource.kind != "mcpServer":
            raise ConflictError("Connection details are available for MCP server grants only")
        server = await self._gateways.get_mcp_server(actor.tenant_id, entitlement.resource.id)
        if server is None:
            raise ConflictError("This MCP server is no longer registered")
        publication = await entitlement_mcp_publication(self._gateways, entitlement)
        if server.publication_id is not None and publication is None:
            raise ConflictError("The publication binding changed; re-plan MCP access")
        if publication is not None and not publication.has_applied_api():
            # Never applied, or unpublished: there's no MCP API at the URL these details would give.
            raise ConflictError(
                "This MCP server isn't published in API Management right now, so there's nothing "
                "to connect to",
                details={"reason": "notPublished"},
            )
        gateway = await self._gateways.get_gateway(actor.tenant_id, server.gateway_id)
        if gateway is None:
            raise ConflictError("The MCP server's gateway is no longer registered")
        return _McpAccessContext(entitlement, principal, server, gateway, publication)

    async def mcp_connection(
        self, actor: Actor, entitlement_id: str, *, administrator: bool = False
    ) -> McpConnection:
        context = await self._mcp_context(actor, entitlement_id, administrator=administrator)
        if context.publication is None:
            connection = self._adopted_mcp_connection(actor, context, administrator=administrator)
        else:
            local = None
            if context.publication.is_self_hosted():
                local = await require_applied_ingress(
                    self._gateways, context.gateway, context.publication,
                    self._self_hosted_evidence, actor.object_id,
                )
                snapshot = context.publication.applied_access
                intent = await self._intent(actor, context, require_current=True)
                if (
                    snapshot is None or not snapshot.settings.entra_enabled or intent is None
                    or not context.entitlement.enabled or not any(
                        grant.entitlement_id == entitlement_id and grant.enabled
                        and grant.subject == context.entitlement.subject
                        and grant.object_id.casefold() == context.principal.object_id.casefold()
                        and grant.intent_digest == entitlement_intent_digest(
                            context.entitlement, context.principal, intent,
                        )
                        for grant in snapshot.grants
                    )
                ):
                    raise ConflictError(
                        "This grant has not been applied to the selected local MCP gateway.",
                        details={"reason": "localGatewayNotReady"},
                    )
            connection = self._published_mcp_connection(
                actor, context, administrator=administrator, local_ingress=local,
            )
        book = await self._entitlements.cost_center_book(actor.tenant_id)
        intent = cost_center_intent(context.entitlement, context.principal, book)
        applied = context.publication.applied_access if context.publication else None
        attribution = (
            await self._attribution(
                actor,
                context.entitlement,
                context.principal,
                applied.grants,
                book,
                administrator=administrator,
            )
            if applied is not None and applied.settings.entra_enabled
            else None
        )
        return connection.model_copy(
            update={
                "cost_center": book.ref(context.entitlement.cost_center_id),
                "keys_allowed_by_cost_center": intent.keys_allowed if intent else False,
                "attribution": attribution,
            }
        )

    def _adopted_mcp_connection(
        self, actor: Actor, context: _McpAccessContext, *, administrator: bool
    ) -> McpConnection:
        gateway_url = context.gateway.capabilities.gateway_url
        route_name = "sse" if context.server.transport_type == McpTransportType.SSE else "message"
        route = next(
            (item for item in context.server.endpoints if item.name == route_name),
            None,
        )
        template = route.uri_template if route else "/sse" if route_name == "sse" else "/mcp"
        server_url = None
        if gateway_url is not None:
            server_url = (
                f"{str(gateway_url).rstrip('/')}/{context.server.path.strip('/')}"
                f"/{template.strip('/')}"
            )
        return McpConnection(
            entitlement_id=context.entitlement.id,
            azure_cloud=context.gateway.azure_cloud,
            mcp_server_id=context.server.id,
            gateway_id=context.server.gateway_id,
            display_name=context.server.display_name,
            tenant_id=actor.tenant_id,
            server_url=server_url,
            transport=context.server.transport_type,
            enforced=False,
            status_message=(
                "MOSAIC records this grant but doesn't enforce it. This MCP server was imported "
                "from the gateway, so its own policy decides who can call it."
            ),
            # The route decides, as it does for model connections: see portal_runtime.
            runtime=(
                context.entitlement.runtime
                if administrator
                else portal_runtime(context.entitlement.runtime)
            ),
            principal_kind=context.principal.kind,
            limits=context.entitlement.enforcement,
        )

    def _published_mcp_connection(
        self, actor: Actor, context: _McpAccessContext, *, administrator: bool,
        local_ingress: str | None = None,
    ) -> McpConnection:
        publication = context.publication
        assert publication is not None
        gateway_url = local_ingress if publication.is_self_hosted() else (
            context.gateway.capabilities.gateway_url
        )
        snapshot = publication.applied_access
        government = context.gateway.azure_cloud == "government"
        audience = snapshot.audience if snapshot else self._runtime_client_id
        current_audience = bool(
            audience and audience.casefold() == (self._runtime_client_id or "").casefold()
        )
        delegated_scope: str | None = None
        application_scope: str | None = None
        required_app_role: str | None = None
        client_id: str | None = None
        via_group_id: str | None = None
        via_group_name: str | None = None

        if context.entitlement.subject.kind in {"user", "securityGroup"} and audience:
            delegated_scope = f"api://{audience}/{MCP_DELEGATED_SCOPE}"
        if context.entitlement.subject.kind in {"application", "securityGroup"} and audience:
            application_scope = f"api://{audience}/.default"
            required_app_role = MCP_APPLICATION_ROLE
        if context.principal.kind == PrincipalKind.AGENT_IDENTITY:
            client_id = context.principal.object_id
            required_app_role = MCP_APPLICATION_ROLE
        elif context.principal.kind == PrincipalKind.AGENT_USER:
            client_id = context.principal.identity_parent_id
        elif context.entitlement.subject.kind in {"user", "securityGroup"} and current_audience:
            client_id = self._model_client_id
        if context.entitlement.subject.kind == "securityGroup":
            via_group_id = context.principal.id
            via_group_name = context.principal.label or context.principal.object_id
            required_app_role = MCP_APPLICATION_ROLE

        runtime = context.entitlement.runtime
        enforced = bool(
            runtime and runtime.status == "applied" and (not government or runtime.key_exists)
        )
        status_message = _mcp_status_message(runtime.status if runtime else "pending")
        if government and runtime and runtime.status == "applied" and not runtime.key_exists:
            status_message = {
                "deleted": "Your key was deleted. Explicitly create a new key to reconnect.",
                "failed": "Key setup failed. Ask an administrator to retry automatic key setup.",
                "ineligible": (
                    "Government access requires a direct grant whose cost center allows keys."
                ),
            }.get(
                runtime.key_state or "", "Approved access is applied; MOSAIC is preparing your key."
            )
        return McpConnection(
            entitlement_id=context.entitlement.id,
            azure_cloud=context.gateway.azure_cloud,
            applied_methods=snapshot.settings if snapshot else None,
            self_hosted=True if publication.is_self_hosted() else None,
            keys_available=government
            and context.entitlement.subject.kind in {"user", "application"},
            key_exists=bool(runtime and runtime.key_exists),
            mcp_server_id=context.server.id,
            publication_id=publication.id,
            gateway_id=publication.gateway_id,
            display_name=publication.display_name,
            tenant_id=actor.tenant_id,
            server_url=(
                mcp_server_url(str(gateway_url), publication.api_path)
                if gateway_url is not None
                else None
            ),
            transport=context.server.transport_type,
            enforced=enforced,
            status_message=status_message,
            runtime=runtime if administrator else portal_runtime(runtime),
            entra_audience=audience if not government else None,
            delegated_scope=delegated_scope if not government else None,
            application_scope=application_scope if not government else None,
            required_app_role=required_app_role if not government else None,
            client_id=client_id if not government else None,
            principal_kind=context.principal.kind,
            via_group_id=via_group_id,
            via_group_name=via_group_name,
            resource_metadata_url=(
                mcp_resource_metadata_url(str(gateway_url), publication.api_path)
                if gateway_url is not None and not government
                else None
            ),
            limits=context.entitlement.enforcement,
        )

    @staticmethod
    def _applied_grant(
        context: _AccessContext,
        intent: CostCenterIntent | None,
        *,
        require_key: bool = True,
    ) -> ModelAccessGrant:
        """The applied direct grant a key belongs to, refusing anything not exactly applied.

        ``require_key`` False is for creating the key, which can't be owned yet.
        """

        entitlement = context.entitlement
        publication = context.publication
        snapshot = publication.applied_access
        if (
            (
                context.gateway.azure_cloud == "government"
                and context.gateway.management_mode != ManagementMode.MANAGE
            )
            or not entitlement.enabled
            or publication.status != PublicationStatus.PUBLISHED
            or publication.access_state != "applied"
            or publication.governed_access is None
            or not publication.governed_access.keys_enabled
            or snapshot is None
            or not snapshot.settings.keys_enabled
            or snapshot.settings != publication.governed_access
            or snapshot.publication_enforcement != publication.enforcement
        ):
            raise ConflictError(
                "Key access requires an enabled grant successfully applied to API Management"
            )
        matches = [grant for grant in snapshot.grants if grant.entitlement_id == entitlement.id]
        if len(matches) != 1:
            raise ConflictError("This grant has not been applied to API Management")
        grant = matches[0]
        if grant.is_group_grant or grant.subscription_name is None:
            raise ConflictError(_direct_key_required(context.gateway))
        expected_name = model_access_subscription_name(
            publication.tenant_id, publication.id, entitlement.id
        )
        if (
            not grant.enabled
            or intent is None
            or grant.subject != entitlement.subject
            or grant.object_id.casefold() != context.principal.object_id.casefold()
            or grant.enforcement != effective_enforcement(entitlement, intent)
            or grant.intent_digest
            != entitlement_intent_digest(entitlement, context.principal, intent)
            or grant.required_cost_center_group_id != intent.required_cost_center_group_id
            or grant.subscription_name != expected_name
        ):
            raise ConflictError("Apply the pending changes to this grant before using its key")
        if not grant.keys_allowed or not intent.keys_allowed:
            raise ConflictError(
                _keys_disallowed(context.gateway),
                details={"reason": "costCenterKeysOff"},
            )
        if require_key and not _owns_key(context, expected_name):
            raise ConflictError(
                "This grant has no key yet. Create one first.",
                details={"reason": "noKey"},
            )
        return grant

    async def _key_context(
        self, actor: Actor, entitlement_id: str, *, administrator: bool
    ) -> tuple[_AccessContext, ModelAccessGrant]:
        context = await self._context(actor, entitlement_id, administrator=administrator)
        if (
            await self._gateways.get_publication_lock(actor.tenant_id, context.publication.id)
            is not None
        ):
            raise ConflictError(
                "A publication operation is in progress or needs recovery; key retrieval is blocked"
            )
        return context, self._applied_grant(
            context, await self._intent(actor, context, require_current=True)
        )

    async def _intent(
        self,
        actor: Actor,
        context: _AccessContext | _PoolAccessContext | _McpAccessContext,
        *,
        require_current: bool = False,
    ) -> CostCenterIntent | None:
        book = await self._entitlements.cost_center_book(context.entitlement.tenant_id)
        charged = book.get(context.entitlement.cost_center_id)
        if (
            require_current
            and charged is not None
            and charged.recheck_pending(context.entitlement.id, context.principal.id)
        ):
            raise ConflictError(
                "This grant's cost-center access needs review before using its key."
            )
        if require_current:
            await self._entitlements.require_current_key_eligibility(actor, context.entitlement)
        intent = cost_center_intent(
            context.entitlement,
            context.principal,
            book,
            key_capable=True
            if (
                isinstance(context, _McpAccessContext)
                and context.gateway.azure_cloud == "government"
            )
            else None,
        )
        if require_current and isinstance(context, _PoolAccessContext):
            name = entitlement_key_name(context.pool, context.entitlement)
            snapshot = context.pool.applied_access
            for shared in snapshot.key_grants().get(name or "", []) if snapshot else []:
                if not shared.enabled or shared.revoked:
                    continue
                current = await self._repository.get_entitlement(
                    context.entitlement.tenant_id, shared.entitlement_id
                )
                current_intent = (
                    cost_center_intent(current, context.principal, book) if current else None
                )
                if (
                    current is None
                    or not current.enabled
                    or current.subject != context.entitlement.subject
                    or current.cost_center_id != context.entitlement.cost_center_id
                    or current_intent is None
                    or shared.intent_digest
                    != entitlement_intent_digest(current, context.principal, current_intent)
                    or shared.required_cost_center_group_id
                    != current_intent.required_cost_center_group_id
                    or (
                        charged is not None
                        and charged.recheck_pending(current.id, current.subject.id)
                    )
                ):
                    raise ConflictError(
                        "Apply the pending changes to all models sharing this key before using it."
                    )
        return intent

    async def _audit(
        self,
        actor: Actor,
        entitlement_id: str,
        slot: Literal["primary", "secondary"],
        outcome: str,
        *,
        subscription_name: str | None = None,
        error_code: str | None = None,
        pool_id: str | None = None,
    ) -> None:
        details: dict[str, Any] = {
            "slot": slot,
            "subscriptionName": subscription_name,
            "errorCode": error_code,
        }
        if pool_id:
            details["poolId"] = pool_id
        await self._repository.record_audit(
            AuditEvent(
                id=new_id("audit"),
                tenant_id=actor.tenant_id,
                action=f"credential.reveal.{outcome}",
                resource_type="entitlement",
                resource_id=entitlement_id,
                actor_object_id=actor.object_id,
                details=details,
            )
        )

    async def _key_target(
        self, actor: Actor, entitlement_id: str, *, administrator: bool, pool: bool
    ) -> _KeyTarget:
        """The key a reveal reads, refusing anything not exactly applied."""

        entitlement = await self._repository.get_entitlement(actor.tenant_id, entitlement_id)
        if entitlement is not None and entitlement.resource.kind == "mcpServer":
            mcp_context = await self._mcp_context(
                actor, entitlement_id, administrator=administrator
            )
            publication = mcp_context.publication
            if publication is None:
                raise ConflictError("Imported MCP grants do not have MOSAIC-managed keys.")
            if await self._gateways.get_publication_lock(actor.tenant_id, publication.id):
                raise ConflictError("An MCP publication operation is in progress; try again later.")
            mcp_grant = self._applied_mcp_grant(
                mcp_context, await self._intent(actor, mcp_context, require_current=True)
            )
            await self._verify_government_runtime(mcp_context.gateway, publication)
            assert mcp_grant.subscription_name is not None
            return _KeyTarget(
                entitlement=mcp_context.entitlement,
                gateway=mcp_context.gateway,
                api_name=publication.api_name,
                subscription_name=mcp_grant.subscription_name,
                fingerprint=(publication.applied_access, mcp_grant),
            )
        if pool:
            pool_context, pool_grant = await self._pool_key_context(
                actor, entitlement_id, administrator=administrator
            )
            if pool_grant.key_name is None:
                raise ConflictError(_direct_key_required(pool_context.gateway))
            await self._verify_government_runtime(pool_context.gateway, pool_context.pool)
            return _KeyTarget(
                entitlement=pool_context.entitlement,
                gateway=pool_context.gateway,
                api_name=pool_context.pool.api_name,
                subscription_name=pool_grant.key_name,
                fingerprint=(pool_context.pool.applied_access, pool_grant),
            )
        context, grant = await self._key_context(actor, entitlement_id, administrator=administrator)
        await self._verify_government_runtime(context.gateway, context.publication)
        if grant.subscription_name is None:
            raise ConflictError(_direct_key_required(context.gateway))
        return _KeyTarget(
            entitlement=context.entitlement,
            gateway=context.gateway,
            api_name=context.publication.api_name,
            subscription_name=grant.subscription_name,
            fingerprint=(context.publication.applied_access, grant),
        )

    async def reveal_key(
        self,
        actor: Actor,
        entitlement_id: str,
        slot: Literal["primary", "secondary"],
        *,
        administrator: bool = False,
    ) -> KeyRevealResult:
        pool_id = await self._grant_pool_id(actor, entitlement_id)
        await self._audit(actor, entitlement_id, slot, "requested", pool_id=pool_id)
        subscription_name: str | None = None
        try:
            target = await self._key_target(
                actor, entitlement_id, administrator=administrator, pool=pool_id is not None
            )
            subscription_name = target.subscription_name
            reader = self._credential_factory(target.gateway.arm_resource())
            key = await reader.read_key(subscription_name, target.api_name, slot)

            # A revoke or identity/configuration change can arrive during the ARM round trip.
            latest = await self._key_target(
                actor, entitlement_id, administrator=administrator, pool=pool_id is not None
            )
            if latest.fingerprint != target.fingerprint:
                raise ConflictError("Model access changed during key retrieval; reload and retry")
            await self._audit(
                actor,
                entitlement_id,
                slot,
                "succeeded",
                subscription_name=subscription_name,
                pool_id=pool_id,
            )
        except DomainError as error:
            await self._audit(
                actor,
                entitlement_id,
                slot,
                "denied" if error.status_code < 500 else "failed",
                subscription_name=subscription_name,
                error_code=error.code,
                pool_id=pool_id,
            )
            logger.warning(
                "credential_reveal_failed",
                tenant_id=actor.tenant_id,
                entitlement_id=entitlement_id,
                error_code=error.code,
            )
            raise
        book = await self._entitlements.cost_center_book(actor.tenant_id)
        return KeyRevealResult(
            entitlement_id=entitlement_id,
            subscription_name=subscription_name,
            slot=slot,
            key=key.get_secret_value(),
            cost_center=book.ref(target.entitlement.cost_center_id),
        )

    # -- keys on request --------------------------------------------------------------------

    async def _key_audit(
        self,
        actor: Actor,
        entitlement_id: str,
        action: Literal["created", "rotated", "deleted"],
        outcome: str,
        *,
        subscription_name: str | None = None,
        slot: Literal["primary", "secondary"] | None = None,
        error_code: str | None = None,
        cost_center_id: str | None = None,
        pool_id: str | None = None,
    ) -> None:
        details: dict[str, Any] = {
            "slot": slot,
            "subscriptionName": subscription_name,
            "costCenterId": cost_center_id,
            "errorCode": error_code,
        }
        if pool_id:
            details["poolId"] = pool_id
        await self._repository.record_audit(
            AuditEvent(
                id=new_id("audit"),
                tenant_id=actor.tenant_id,
                action=f"credential.{action}.{outcome}",
                resource_type="entitlement",
                resource_id=entitlement_id,
                actor_object_id=actor.object_id,
                details=details,
            )
        )

    def _key_manager(self, gateway: Gateway) -> KeyManager:
        if self._key_manager_factory is None:
            raise ConflictError("This deployment can't manage keys")
        return self._key_manager_factory(gateway.arm_resource())

    async def _record_key(
        self,
        context: _AccessContext,
        name: str,
        *,
        present: bool,
        state: KeyState | None = None,
    ) -> None:
        """Record that the publication owns, or no longer owns, a grant's key."""

        current = await self._gateways.get_publication(
            context.publication.tenant_id, context.publication.id
        )
        if current is None:
            raise ConflictError("The publication disappeared while managing this key")
        await self._gateways.record_publication_state(
            current.model_copy(
                update={
                    "key_lifecycle": {
                        **current.key_lifecycle,
                        name: state or ("ready" if present else "deleted"),
                    },
                    "resources": _with_subscription(
                        current.resources, context.gateway, name, present=present
                    ),
                }
            )
        )

    async def _record_pool_key(
        self,
        context: _PoolAccessContext,
        name: str,
        *,
        present: bool,
        state: KeyState | None = None,
    ) -> None:
        """Record that the pool owns, or no longer owns, a key.

        Called under the pool's lock, which every change to the pool's record also holds.
        """

        current = await self._gateways.get_model_pool(context.pool.tenant_id, context.pool.id)
        if current is None:
            raise ConflictError("The model disappeared while managing this key")
        await self._gateways.record_model_pool_state(
            current.model_copy(
                update={
                    "key_lifecycle": {
                        **current.key_lifecycle,
                        name: state or ("ready" if present else "deleted"),
                    },
                    "resources": _with_subscription(
                        current.resources, context.gateway, name, present=present
                    ),
                }
            )
        )

    async def _manage_key(
        self,
        actor: Actor,
        entitlement_id: str,
        action: Literal["created", "rotated", "deleted"],
        *,
        administrator: bool,
        slot: Literal["primary", "secondary"] | None = None,
    ) -> GrantKey:
        """Create, rotate or delete a grant's key, under its publication's or pool's lock.

        The caller must hold the grant, or use the administrator route. Creating needs an enabled,
        applied direct grant whose cost center allows keys. The subscription's name is fixed by
        the grant, so the gateway's policy already recognizes it and nothing is applied again.
        """

        pool_id = await self._grant_pool_id(actor, entitlement_id)
        await self._key_audit(
            actor, entitlement_id, action, "requested", slot=slot, pool_id=pool_id
        )
        change = _KeyChange()
        try:
            entitlement = await self._repository.get_entitlement(actor.tenant_id, entitlement_id)
            if entitlement is not None and entitlement.resource.kind == "mcpServer":
                result = await self._change_mcp_key(
                    actor,
                    entitlement_id,
                    action,
                    administrator=administrator,
                    slot=slot,
                    change=change,
                )
            elif pool_id is None:
                result = await self._change_publication_key(
                    actor,
                    entitlement_id,
                    action,
                    administrator=administrator,
                    slot=slot,
                    change=change,
                )
            else:
                result = await self._change_pool_key(
                    actor,
                    entitlement_id,
                    action,
                    administrator=administrator,
                    slot=slot,
                    change=change,
                )
            await self._key_audit(
                actor,
                entitlement_id,
                action,
                "succeeded",
                subscription_name=change.subscription_name,
                slot=slot,
                cost_center_id=change.cost_center_id,
                pool_id=pool_id,
            )
        except DomainError as error:
            await self._key_audit(
                actor,
                entitlement_id,
                action,
                "denied" if error.status_code < 500 else "failed",
                subscription_name=change.subscription_name,
                slot=slot,
                error_code=error.code,
                cost_center_id=change.cost_center_id,
                pool_id=pool_id,
            )
            logger.warning(
                "credential_key_change_failed",
                tenant_id=actor.tenant_id,
                entitlement_id=entitlement_id,
                action=action,
                error_code=error.code,
            )
            raise
        book = await self._entitlements.cost_center_book(actor.tenant_id)
        return result.model_copy(update={"cost_center": book.ref(change.cost_center_id)})

    async def _change_publication_key(
        self,
        actor: Actor,
        entitlement_id: str,
        action: Literal["created", "rotated", "deleted"],
        *,
        administrator: bool,
        slot: Literal["primary", "secondary"] | None,
        change: _KeyChange,
    ) -> GrantKey:
        context = await self._context(actor, entitlement_id, administrator=administrator)
        change.cost_center_id = context.entitlement.cost_center_id
        manager = self._key_manager(context.gateway)
        async with publication_lock(self._gateways, actor.tenant_id, context.publication.id):
            # Read again under the lock, which an apply also holds.
            context = await self._context(actor, entitlement_id, administrator=administrator)
            name = model_access_subscription_name(
                context.publication.tenant_id, context.publication.id, context.entitlement.id
            )
            change.subscription_name = name
            if action == "deleted":
                if not _owns_key(context, name):
                    raise ConflictError(
                        "This grant has no key to delete.", details={"reason": "noKey"}
                    )
                live = await manager.get_subscription(name)
                if live is not None:
                    _require_key_scope(context, live)
                await self._record_key(context, name, present=True, state="deleted")
                if live is not None:
                    await manager.delete(name)
                await self._record_key(context, name, present=False)
            else:
                intent = await self._intent(actor, context, require_current=True)
                grant = self._applied_grant(context, intent, require_key=action == "rotated")
                await self._verify_government_runtime(context.gateway, context.publication)
                live = await manager.get_subscription(name)
                if action == "rotated":
                    if live is None:
                        raise ConflictError(
                            "This grant's key is missing from API Management. Delete it and "
                            "create a new one.",
                            details={"reason": "keyMissing"},
                        )
                    _require_key_scope(context, live)
                    assert slot is not None
                    await manager.regenerate(name, slot)
                else:
                    if live is not None and _owns_key(context, name):
                        raise ConflictError(
                            "This grant already has a key. Rotate it, or delete it first.",
                            details={"reason": "keyExists"},
                        )
                    if live is not None:
                        raise ConflictError(
                            "A subscription with this grant's key name already exists in API "
                            "Management, and MOSAIC didn't create it.",
                            details={"reason": "keyNotOwned"},
                        )
                    # Recorded before it's created, so a create that fails part way is still
                    # MOSAIC's to delete, and unpublish removes it.
                    await self._record_key(context, name, present=True, state="preparing")
                    assert intent is not None
                    await manager.create(
                        name,
                        display_name=grant_key_display_name(grant.display_name, intent.code),
                        api_name=context.publication.api_name,
                    )
                    if context.gateway.azure_cloud == "government":
                        live = await manager.get_subscription(name)
                        if live is None or (live.get("properties") or {}).get("state") != "active":
                            raise ConflictError("APIM has not confirmed this key is active.")
                        _require_key_scope(context, live)
                    await self._record_key(context, name, present=True)
        return GrantKey(
            entitlement_id=entitlement_id,
            subscription_name=name,
            exists=action != "deleted",
            rotated=slot if action == "rotated" else None,
        )

    async def _change_pool_key(
        self,
        actor: Actor,
        entitlement_id: str,
        action: Literal["created", "rotated", "deleted"],
        *,
        administrator: bool,
        slot: Literal["primary", "secondary"] | None,
        change: _KeyChange,
    ) -> GrantKey:
        """Change a pool model grant's key, which every model its holder holds directly in the
        pool under the same cost center shares (ADR 0024).
        """

        context = await self._pool_context(actor, entitlement_id, administrator=administrator)
        change.cost_center_id = context.entitlement.cost_center_id
        manager = self._key_manager(context.gateway)
        async with publication_lock(self._gateways, actor.tenant_id, context.pool.id):
            # Read again under the lock, which every apply and change to the pool also holds.
            context = await self._pool_context(actor, entitlement_id, administrator=administrator)
            pool = context.pool
            name = entitlement_key_name(pool, context.entitlement)
            if name is None:
                raise ConflictError(_direct_key_required(context.gateway))
            change.subscription_name = name
            if action == "deleted":
                if not _owns_pool_key(context, name):
                    raise ConflictError(
                        "This grant has no key to delete.", details={"reason": "noKey"}
                    )
                live = await manager.get_subscription(name)
                if live is not None:
                    _require_scope(context.gateway, pool.api_name, live)
                await self._record_pool_key(context, name, present=True, state="deleted")
                if live is not None:
                    await manager.delete(name)
                await self._record_pool_key(context, name, present=False)
            else:
                grant = self._applied_pool_grant(
                    context,
                    await self._intent(actor, context, require_current=True),
                    require_key=action == "rotated",
                )
                await self._verify_government_runtime(context.gateway, pool)
                live = await manager.get_subscription(name)
                if action == "rotated":
                    if live is None:
                        raise ConflictError(
                            "This grant's key is missing from API Management. Delete it and "
                            "create a new one.",
                            details={"reason": "keyMissing"},
                        )
                    _require_scope(context.gateway, pool.api_name, live)
                    assert slot is not None
                    await manager.regenerate(name, slot)
                else:
                    if live is not None and _owns_pool_key(context, name):
                        raise ConflictError(
                            _key_exists_message(
                                key_shared_models(pool, name, context.entitlement.id)
                            ),
                            details={"reason": "keyExists"},
                        )
                    if live is not None:
                        raise ConflictError(
                            "A subscription with this grant's key name already exists in API "
                            "Management, and MOSAIC didn't create it.",
                            details={"reason": "keyNotOwned"},
                        )
                    # Recorded before it's created, so a create that fails part way is still
                    # MOSAIC's to delete, and the pool's next apply or unpublish removes it.
                    await self._record_pool_key(context, name, present=True, state="preparing")
                    snapshot = pool.applied_access
                    grants = (snapshot.key_grants().get(name) if snapshot else None) or [grant]
                    await manager.create(
                        name,
                        display_name=pool_key_display_name(pool, grants),
                        api_name=pool.api_name,
                    )
                    if context.gateway.azure_cloud == "government":
                        live = await manager.get_subscription(name)
                        if live is None or (live.get("properties") or {}).get("state") != "active":
                            raise ConflictError("APIM has not confirmed this key is active.")
                        _require_scope(context.gateway, pool.api_name, live)
                    await self._record_pool_key(context, name, present=True)
        return GrantKey(
            entitlement_id=entitlement_id,
            subscription_name=name,
            exists=action != "deleted",
            rotated=slot if action == "rotated" else None,
            pool_id=context.pool.id,
            key_shared_with=key_shared_models(context.pool, name, context.entitlement.id),
        )

    async def create_key(
        self, actor: Actor, entitlement_id: str, *, administrator: bool = False
    ) -> GrantKey:
        return await self._manage_key(actor, entitlement_id, "created", administrator=administrator)

    @staticmethod
    def _applied_mcp_grant(
        context: _McpAccessContext, intent: CostCenterIntent | None, *, require_key: bool = True
    ) -> McpAccessGrant:
        if context.gateway.azure_cloud != "government":
            raise ConflictError(
                "This MCP publication supports Entra tokens only, not subscription keys."
            )
        publication = context.publication
        entitlement = context.entitlement
        snapshot = publication.applied_access if publication is not None else None
        if (
            publication is None
            or snapshot is None
            or context.gateway.management_mode != ManagementMode.MANAGE
            or publication.status != PublicationStatus.PUBLISHED
            or publication.access_state != "applied"
            or not publication.has_applied_api()
            or not snapshot.settings.keys_enabled
            or not entitlement.enabled
        ):
            raise ConflictError("MCP keys require an enabled, successfully applied direct grant.")
        matches = [grant for grant in snapshot.grants if grant.entitlement_id == entitlement.id]
        expected = model_access_subscription_name(
            publication.tenant_id, publication.id, entitlement.id
        )
        if len(matches) != 1:
            raise ConflictError("This MCP grant has not been applied to API Management.")
        grant = matches[0]
        if grant.is_group_grant:
            raise ConflictError(_direct_key_required(context.gateway))
        if (
            not grant.enabled
            or grant.revoked
            or intent is None
            or grant.subject != entitlement.subject
            or grant.object_id.casefold() != context.principal.object_id.casefold()
            or grant.subscription_name != expected
            or grant.intent_digest
            != entitlement_intent_digest(entitlement, context.principal, intent)
            or grant.required_cost_center_group_id != intent.required_cost_center_group_id
            or grant.enforcement != effective_enforcement(entitlement, intent)
            or grant.cost_center_id != entitlement.cost_center_id
        ):
            raise ConflictError("Apply pending changes to this MCP grant before using its key.")
        if not intent.keys_allowed or not grant.keys_allowed:
            raise ConflictError(
                "Keys are turned off for this cost center; Government access is unavailable.",
                details={"reason": "costCenterKeysOff"},
            )
        if require_key and not _owns_subscription(context.gateway, publication.resources, expected):
            raise ConflictError("This MCP grant has no key.", details={"reason": "noKey"})
        return grant

    async def _change_mcp_key(
        self,
        actor: Actor,
        entitlement_id: str,
        action: Literal["created", "rotated", "deleted"],
        *,
        administrator: bool,
        slot: Literal["primary", "secondary"] | None,
        change: _KeyChange,
    ) -> GrantKey:
        context = await self._mcp_context(actor, entitlement_id, administrator=administrator)
        if context.publication is None:
            raise ConflictError("Imported MCP grants do not have MOSAIC-managed keys.")
        async with publication_lock(self._gateways, actor.tenant_id, context.publication.id):
            context = await self._mcp_context(actor, entitlement_id, administrator=administrator)
            publication = context.publication
            if publication is None:
                raise ConflictError("The MCP publication disappeared.")
            name = model_access_subscription_name(
                publication.tenant_id, publication.id, entitlement_id
            )
            change.subscription_name = name
            change.cost_center_id = context.entitlement.cost_center_id
            manager = self._key_manager(context.gateway)
            owned = _owns_subscription(context.gateway, publication.resources, name)
            live = await manager.get_subscription(name)
            if live is not None and not owned:
                raise ConflictError("MOSAIC did not create this MCP subscription.")
            if live is not None:
                _require_scope(context.gateway, publication.api_name, live)
            if action == "deleted":
                if not owned:
                    raise ConflictError("This MCP grant has no key.", details={"reason": "noKey"})
                publication = publication.model_copy(
                    update={"key_lifecycle": {**publication.key_lifecycle, name: "deleted"}}
                )
                await record_key_owner(self._gateways, publication)
                if live is not None:
                    await manager.delete(name)
                present, state = False, "deleted"
            else:
                grant = self._applied_mcp_grant(
                    context,
                    await self._intent(actor, context, require_current=True),
                    require_key=action == "rotated",
                )
                await self._verify_government_runtime(context.gateway, publication)
                if action == "rotated":
                    if live is None:
                        raise ConflictError("The MCP key is missing. Delete and reprovision it.")
                    assert slot is not None
                    await manager.regenerate(name, slot)
                else:
                    if live is not None:
                        raise ConflictError(
                            "This MCP grant already has a key.", details={"reason": "keyExists"}
                        )
                    publication = publication.model_copy(
                        update={
                            "resources": _with_subscription(
                                publication.resources, context.gateway, name, present=True
                            ),
                            "key_lifecycle": {**publication.key_lifecycle, name: "preparing"},
                        }
                    )
                    await record_key_owner(self._gateways, publication)
                    await manager.create(
                        name,
                        api_name=publication.api_name,
                        display_name=grant_key_display_name(
                            grant.display_name, grant.cost_center_code
                        ),
                    )
                    live = await manager.get_subscription(name)
                    if live is None or (live.get("properties") or {}).get("state") != "active":
                        raise ConflictError("APIM has not confirmed this MCP key is active.")
                    _require_scope(context.gateway, publication.api_name, live)
                present, state = True, "ready"
            await record_key_owner(
                self._gateways,
                publication.model_copy(
                    update={
                        "resources": _with_subscription(
                            publication.resources, context.gateway, name, present=present
                        ),
                        "key_lifecycle": {**publication.key_lifecycle, name: state},
                    }
                ),
            )
        return GrantKey(
            entitlement_id=entitlement_id,
            subscription_name=name,
            exists=present,
            rotated=slot if action == "rotated" else None,
        )

    async def rotate_key(
        self,
        actor: Actor,
        entitlement_id: str,
        slot: Literal["primary", "secondary"],
        *,
        administrator: bool = False,
    ) -> GrantKey:
        return await self._manage_key(
            actor, entitlement_id, "rotated", administrator=administrator, slot=slot
        )

    async def delete_key(
        self, actor: Actor, entitlement_id: str, *, administrator: bool = False
    ) -> GrantKey:
        return await self._manage_key(actor, entitlement_id, "deleted", administrator=administrator)
