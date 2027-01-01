"""Entitlement and access-request orchestration.

Cosmos is the source of truth for who may use what and under which limits. This service never
reads API Management to answer that question; it reads observed state only to *infer* the APIM
product or subscription that realizes a grant, because gateway telemetry is keyed on the
subscription and a grant with no binding cannot be joined to a usage row.
"""

import hashlib
import json
from asyncio import sleep
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from random import uniform
from typing import Any, cast

import structlog
from pydantic import ValidationError as SchemaValidationError

from mosaic_api.approval_answers import audit_provenance, require_policy_answer_evidence
from mosaic_api.approvals import (
    ApprovalBlocker,
    ApprovalContextRevision,
    ApprovalDecisionProvenance,
    ApprovalPolicy,
    ApprovalPreview,
)
from mosaic_api.cost_centers import (
    CostCenter,
    CostCenterBook,
    CostCenterResourceAccessMode,
    PendingRecheck,
    RecheckReason,
    delegated_audit,
    exact_resource_key,
    may_charge,
)
from mosaic_api.domain import (
    AccessRequest,
    AccessRequestApproval,
    AccessRequestCreate,
    AccessRequestResourceSnapshot,
    AccessRequestState,
    AdminAccessRequestDetail,
    AdminAccessRequestListItem,
    AuditEvent,
    BindingSource,
    CapabilitySupport,
    CatalogCostCenterAccess,
    CatalogVisibility,
    Entitlement,
    EntitlementBinding,
    EntitlementCreate,
    EntitlementEnforcement,
    EntitlementResource,
    EntitlementSubject,
    EntitlementSubjectKind,
    EntitlementUpdate,
    Gateway,
    GatewayPolicyCapabilities,
    GrantOverlapReport,
    GrantPath,
    GrantRevocation,
    GroupPurpose,
    McpPublication,
    McpServer,
    ModelAccessSettings,
    ModelApi,
    PolicyCapabilityIssue,
    Principal,
    PrincipalCreate,
    PrincipalKind,
    Publication,
    RequestFormConfiguration,
    RequestFormContextInput,
    RequestFormPreviewInput,
    RequestFormPublishInput,
    RequestFormResolution,
    ResolvedEntitlement,
    ResourceSummary,
    canonical_object_id,
    deterministic_id,
    entitlement_id,
    grant_precedence_key,
    new_id,
    subject_kind_for,
    utc_now,
)
from mosaic_api.environments import EnvironmentCatalog
from mosaic_api.errors import ConflictError, DirectoryError, NotFoundError, ValidationError
from mosaic_api.integrations.apim.policy_capabilities import (
    LimitPolicyRequirement,
    PolicyBoundary,
    changed_limit_policies,
    require_supported_limits,
    required_limit_policies,
)
from mosaic_api.integrations.graph import DirectoryLookup
from mosaic_api.model_pools import ModelPool
from mosaic_api.observed import (
    ObservedApimUser,
    ObservedModelDeployment,
    ObservedProduct,
    ObservedSubscription,
)
from mosaic_api.repositories import (
    CostCenterRepository,
    DirectoryRepository,
    EntitlementRepository,
    EnvironmentRepository,
    GatewayRepository,
    ModelEndpointRepository,
)
from mosaic_api.repositories.approvals import AccessRequestEventRepository
from mosaic_api.request_forms import (
    MANUAL_FORM_REVIEW,
    form_hash,
    form_summary,
    resolve_form,
    snapshot_view,
    validate_submission,
)
from mosaic_api.services.contact_access import active_contact_ids
from mosaic_api.services.cost_center_access import verified_cost_center_members
from mosaic_api.services.cost_centers import load_book, record_recheck
from mosaic_api.services.directory import Actor, DirectoryService, find_unique_principal
from mosaic_api.services.mcp_access import (
    decorate_mcp_entitlement,
    entitlement_mcp_publication,
    mcp_grant_needs_retention,
    mcp_server_offered,
)
from mosaic_api.services.model_access import (
    cost_center_intent,
    decorate_entitlement,
    entitlement_publication,
    managed_grant_needs_retention,
    model_api_offered,
    publication_lock,
)
from mosaic_api.services.notification_events import access_request_event, review_needed_events
from mosaic_api.services.policy_capabilities import (
    person_limit_policies,
    pooled_limit_policies,
    resolve_resource_policy_capabilities,
    safeguard_limit_policies,
)
from mosaic_api.services.pool_access import (
    decorate_pool_entitlement,
    entitlement_model_pool,
    pool_grant_needs_retention,
    pool_model_listed,
    pool_model_offered,
)
from mosaic_api.services.request_forms import RequestFormsService

logger = structlog.get_logger()


@dataclass(frozen=True)
class ResourceDescriptor:
    """A governed resource resolved to something a human can read."""

    kind: str
    id: str
    display_name: str
    gateway_id: str | None = None
    product_names: tuple[str, ...] = ()
    gateway_name: str | None = None
    environment: str | None = None


class GovernedRecords:
    """Gateway, model API, MCP server, publication, and model pool records, each kind read at most
    once.

    Naming, summarising, and scoping one list of grants or requests all need the same records.
    Sharing one of these across those lookups keeps a response to one read per kind however many
    lookups it makes, and reading on first use keeps an empty list free. It lives for one response
    only, so it never serves a later response a stale record.
    """

    def __init__(self, repository: GatewayRepository, tenant_id: str) -> None:
        self._repository = repository
        self._tenant_id = tenant_id
        self._gateways: dict[str, Gateway] | None = None
        self._model_apis: dict[str, ModelApi] | None = None
        self._mcp_servers: dict[str, McpServer] | None = None
        self._publications: dict[str, Publication] | None = None
        self._mcp_publications: dict[str, McpPublication] | None = None
        self._model_pools: dict[str, ModelPool] | None = None

    async def gateways(self) -> dict[str, Gateway]:
        if self._gateways is None:
            self._gateways = {
                item.id: item for item in await self._repository.list_gateways(self._tenant_id)
            }
        return self._gateways

    async def model_apis(self) -> dict[str, ModelApi]:
        if self._model_apis is None:
            self._model_apis = {
                item.id: item for item in await self._repository.list_model_apis(self._tenant_id)
            }
        return self._model_apis

    async def mcp_servers(self) -> dict[str, McpServer]:
        if self._mcp_servers is None:
            self._mcp_servers = {
                item.id: item for item in await self._repository.list_mcp_servers(self._tenant_id)
            }
        return self._mcp_servers

    async def publications(self) -> dict[str, Publication]:
        if self._publications is None:
            self._publications = {
                item.id: item for item in await self._repository.list_publications(self._tenant_id)
            }
        return self._publications

    async def mcp_publications(self) -> dict[str, McpPublication]:
        if self._mcp_publications is None:
            self._mcp_publications = {
                item.id: item
                for item in await self._repository.list_mcp_publications(self._tenant_id)
            }
        return self._mcp_publications

    async def model_pools(self) -> dict[str, ModelPool]:
        if self._model_pools is None:
            self._model_pools = {
                item.id: item for item in await self._repository.list_model_pools(self._tenant_id)
            }
        return self._model_pools

    async def model_api_offered(self, model_api: ModelApi) -> bool:
        """See :func:`model_api_offered`. Reads publications only for a published model API."""

        if model_api.publication_id is None:
            return True
        return model_api_offered(
            model_api, (await self.publications()).get(model_api.publication_id)
        )

    async def mcp_server_offered(self, server: McpServer) -> bool:
        """See :func:`mcp_server_offered`. Reads publications only for a published MCP server."""

        if server.publication_id is None:
            return True
        return mcp_server_offered(
            server, (await self.mcp_publications()).get(server.publication_id)
        )


def _subscription_owner(subscription: ObservedSubscription) -> str | None:
    """The APIM user name that owns a subscription.

    API Management reports ``ownerId`` as a resource path ending in ``/users/{name}``, while an
    ``ObservedApimUser`` is keyed on the bare name, so the two are only comparable after the path
    is reduced.
    """

    if subscription.owner_label:
        return subscription.owner_label
    if subscription.owner_id:
        return subscription.owner_id.rsplit("/", 1)[-1]
    return None


def _resource_key(resource: EntitlementResource) -> tuple[str, str, str]:
    return (str(resource.kind), resource.id, resource.scope_id or "")


def _grant_key(entitlement: Entitlement) -> tuple[str, str, str, str]:
    """A resource under one cost center: each has one effective grant per caller."""

    return (*_resource_key(entitlement.resource), entitlement.cost_center_id)


def _outranks(item: ResolvedEntitlement, current: ResolvedEntitlement) -> bool:
    """Whether ``item`` decides access to its resource ahead of ``current``.

    An enabled grant beats a disabled one. Then a direct grant beats any group grant, and a
    security-group grant beats a MOSAIC group grant. Among security-group grants the most generous
    wins, and among MOSAIC group grants the lowest ID, so the choice never depends on read order.
    """

    if item.entitlement.enabled != current.entitlement.enabled:
        return item.entitlement.enabled
    if item.via == GrantPath.DIRECT:
        return current.via != GrantPath.DIRECT
    if item.via == GrantPath.SECURITY_GROUP:
        if current.via == GrantPath.GROUP:
            return True
        if current.via == GrantPath.SECURITY_GROUP:
            return grant_precedence_key(
                item.entitlement.enforcement, item.entitlement.id
            ) < grant_precedence_key(current.entitlement.enforcement, current.entitlement.id)
        return False
    return current.via == GrantPath.GROUP and item.entitlement.id < current.entitlement.id


def _environment_confirmation_value(environment: str | None) -> str:
    return environment if environment is not None else "unclassified"


def _subject_for(principal: Principal) -> EntitlementSubject:
    return EntitlementSubject(kind=subject_kind_for(principal.kind), id=principal.id)


def _principal_label(principal: Principal) -> str:
    return principal.label or principal.object_id


def _approved_with_grant(access_request: AccessRequest) -> bool:
    return (
        access_request.state == AccessRequestState.APPROVED
        and access_request.granted_entitlement_id is not None
    )


def _existing_grant_conflict(existing: Entitlement) -> ConflictError:
    # Refused rather than linked. The administrator confirmed limits for a new grant, and linking
    # would silently discard them. Linking could also report a disabled grant as access.
    return ConflictError(
        "The requester already has a direct grant for this resource under this cost center. Deny "
        "this request, or change the existing grant instead.",
        details={
            "entitlementId": existing.id,
            "enabled": existing.enabled,
            "costCenterId": existing.cost_center_id,
        },
    )


def _reject_mcp_token_limits(resource: EntitlementResource, enforcement: Any) -> None:
    if resource.kind == "mcpServer" and enforcement is not None and enforcement.tokens is not None:
        raise ValidationError(
            "MCP servers are limited by calls, not tokens. Remove the token limits."
        )


class EntitlementService:
    def __init__(
        self,
        repository: EntitlementRepository,
        *,
        directory_repository: DirectoryRepository,
        gateway_repository: GatewayRepository,
        endpoint_repository: ModelEndpointRepository,
        directory_lookup: DirectoryLookup | None = None,
        cost_center_repository: CostCenterRepository | None = None,
        environment_repository: EnvironmentRepository | None = None,
        entra_group_claims_enabled: bool = True,
    ) -> None:
        self._repository = repository
        self._directory = directory_repository
        self._gateways = gateway_repository
        self._endpoints = endpoint_repository
        self._directory_lookup = directory_lookup
        self._cost_centers = cost_center_repository
        self._environments = environment_repository
        self._entra_group_claims_enabled = entra_group_claims_enabled
        self.request_forms = RequestFormsService(repository)

    def governed_records(self, tenant_id: str) -> GovernedRecords:
        """Records to share across the lookups that serve one response."""

        return GovernedRecords(self._gateways, tenant_id)

    async def cost_center_book(self, tenant_id: str) -> CostCenterBook:
        """Every cost center and the tenant's settings, read once for one operation."""

        return await load_book(self._cost_centers, tenant_id)

    # ------------------------------------------------------------------ cost centers

    async def _resource_access_settings(
        self,
        tenant_id: str,
        resource: EntitlementResource,
        *,
        records: GovernedRecords | None = None,
        general: bool = False,
    ) -> ModelAccessSettings:
        records = records or self.governed_records(tenant_id)
        gateway_id: str | None = None
        settings: ModelAccessSettings | None = None
        available = False
        if resource.kind == "modelApi":
            model = (await records.model_apis()).get(resource.id)
            publication = (
                (await records.publications()).get(model.publication_id)
                if model is not None and model.publication_id
                else None
            )
            if model is not None:
                gateway_id = model.gateway_id
                available = publication is not None and model_api_offered(model, publication)
                settings = publication.governed_access if publication else None
        elif resource.kind == "mcpServer":
            server = (await records.mcp_servers()).get(resource.id)
            mcp_publication = (
                (await records.mcp_publications()).get(server.publication_id)
                if server is not None and server.publication_id
                else None
            )
            if server is not None:
                gateway_id = server.gateway_id
                available = mcp_publication is not None and mcp_server_offered(
                    server, mcp_publication
                )
                settings = ModelAccessSettings(keys_enabled=False, entra_enabled=True)
        elif resource.kind == "poolModel":
            pool = (await records.model_pools()).get(resource.scope_id or "")
            if pool is not None:
                gateway_id = pool.gateway_id
                available = pool_model_offered(pool, resource.id)
                settings = pool.governed_access
        gateway = (await records.gateways()).get(gateway_id or "")
        if gateway is not None and gateway.azure_cloud != "commercial":
            if not general:
                raise ValidationError(
                    "Government resources are not available in Entra-backed cost-center workflows.",
                    details={"reason": "governmentCostCenterUnsupported"},
                )
            if resource.kind == "mcpServer":
                settings = ModelAccessSettings(keys_enabled=True, entra_enabled=False)
        if gateway is None or (not available and not general) or settings is None:
            raise ValidationError(
                "Custom cost-center access requires an available, governed publication.",
                details={"reason": "resourceUnavailable", "resourceId": resource.id},
            )
        return settings

    def _validate_access_methods(
        self,
        center: CostCenter,
        mode: CostCenterResourceAccessMode,
        settings: ModelAccessSettings,
    ) -> None:
        tokens = settings.entra_enabled and self._entra_group_claims_enabled
        if mode == CostCenterResourceAccessMode.AUTOMATIC and not tokens:
            raise ValidationError(
                "Automatic access requires caller-side Entra tokens and configured group claims. "
                "Enable them explicitly on the publication and deployment first.",
                details={"reason": "automaticEntraRequired"},
            )
        if not tokens and not (settings.keys_enabled and center.keys_allowed):
            raise ValidationError(
                "No supported credential is enabled for this resource and cost center.",
                details={"reason": "costCenterAuthenticationUnavailable"},
            )

    async def validate_cost_center_access(
        self,
        actor: Actor,
        proposed_center: CostCenter,
        *,
        records: GovernedRecords | None = None,
    ) -> None:
        """Read-only pre-save validation; no grants, Graph writes, or gateway writes.

        ``records`` shares one set of reads between several checks for one response.
        """

        if proposed_center.tenant_id != actor.tenant_id:
            raise ValidationError("The cost center belongs to another tenant.")
        if proposed_center.is_general:
            return
        previous = (
            await self._cost_centers.get_cost_center(actor.tenant_id, proposed_center.id)
            if self._cost_centers is not None else None
        )
        records = records or self.governed_records(actor.tenant_id)
        for definition in proposed_center.resource_access:
            if definition.mode == CostCenterResourceAccessMode.NOT_AVAILABLE:
                continue
            settings = await self._resource_access_settings(
                actor.tenant_id, definition.resource, records=records
            )
            self._validate_access_methods(proposed_center, definition.mode, settings)
            if (
                definition.mode == CostCenterResourceAccessMode.AUTOMATIC
                and (
                    previous is None
                    or previous.access_mode_for(definition.resource)
                    != CostCenterResourceAccessMode.AUTOMATIC
                )
            ):
                await self.require_resource_limit_policies(
                    actor, definition.resource,
                    await self._intent_limit_policies(
                        actor.tenant_id, definition.resource, None, proposed_center
                    ),
                )

    async def _require_resource_access(
        self,
        actor: Actor,
        center: CostCenter,
        resource: EntitlementResource,
        *,
        request_only: bool = False,
        subject: EntitlementSubject | None = None,
    ) -> None:
        if center.is_general:
            return
        binding = center.entra_binding
        if (
            center.verified_group_object_id is None
            or binding is None
            or binding.directory_tenant_id.casefold() != actor.tenant_id.casefold()
        ):
            raise ValidationError(
                "This cost center needs a verified Entra group before it can be used.",
                details={"reason": "costCenterSetupRequired", "costCenterId": center.id},
            )
        mode = center.access_mode_for(resource)
        if mode == CostCenterResourceAccessMode.NOT_AVAILABLE:
            raise ValidationError(
                "This resource is Not available under the selected cost center.",
                details={"reason": "resourceNotAvailable", "costCenterId": center.id},
            )
        if request_only and mode != CostCenterResourceAccessMode.REQUEST_ONLY:
            raise ValidationError(
                "Access requests require a Request-only resource under this cost center. "
                "Automatic access is inherited through its Entra group.",
                details={"reason": "requestOnlyRequired", "costCenterId": center.id},
            )
        if subject is not None and subject.kind not in {
            EntitlementSubjectKind.USER,
            EntitlementSubjectKind.APPLICATION,
        }:
            raise ValidationError(
                "Custom-center group grants are managed by its Automatic resource definitions.",
                details={"reason": "managedAutomaticGrantRequired"},
            )
        settings = await self._resource_access_settings(actor.tenant_id, resource)
        self._validate_access_methods(center, mode, settings)

    async def _automatic_group_principal(self, actor: Actor, center: CostCenter) -> Principal:
        assert center.verified_group_object_id is not None
        group_id = canonical_object_id(center.verified_group_object_id)
        existing = await find_unique_principal(self._directory, actor.tenant_id, group_id)
        if existing and existing.kind != PrincipalKind.SECURITY_GROUP:
            raise ConflictError("The center's Entra group has conflicting principal metadata.")
        if existing:
            return existing
        principal = Principal(
            id=deterministic_id("principal", actor.tenant_id, group_id),
            tenant_id=actor.tenant_id,
            object_id=group_id,
            kind=PrincipalKind.SECURITY_GROUP,
            label=f"{center.name} members",
            directory_verified_at=(
                center.entra_binding.verified_at if center.entra_binding else None
            ),
        )
        try:
            return await self._directory.create_principal(
                principal, self._audit(actor, "principal.created", "principal", principal.id)
            )
        except ConflictError:
            found = await find_unique_principal(self._directory, actor.tenant_id, group_id)
            if found is None or found.kind != PrincipalKind.SECURITY_GROUP:
                raise
            return found

    async def automatic_access_blocked(
        self, center: CostCenter, resource: EntitlementResource, records: GovernedRecords
    ) -> str | None:
        """Why the group can't be given this at the moment, or None if it can. Reads only records.

        The sync leaves out what this says no to. So someone who waits for a grant can ask first.
        """

        if (
            center.is_general
            or center.verified_group_object_id is None
            or center.entra_binding is None
            or center.entra_binding.directory_tenant_id.casefold() != center.tenant_id.casefold()
        ):
            return f"{center.name} has no verified Entra group."
        try:
            settings = await self._resource_access_settings(
                center.tenant_id, resource, records=records
            )
            self._validate_access_methods(
                center, CostCenterResourceAccessMode.AUTOMATIC, settings
            )
        except ValidationError as error:
            return str(error)
        return None

    async def make_automatic_access(
        self, actor: Actor, cost_center_id: str
    ) -> set[tuple[str, str | None, str]]:
        """Run the sync, and name what this cost center's verified group certainly has now."""

        grants = await self.sync_cost_center_access(actor, cost_center_id)
        center = (
            await self._cost_centers.get_cost_center(actor.tenant_id, cost_center_id)
            if self._cost_centers is not None
            else None
        )
        group = center.verified_group_object_id if center is not None else None
        if center is None or group is None:
            return set()
        # Access can be taken away during the sync. Its grant is on then, but it isn't wanted.
        on = [
            grant
            for grant in grants
            if grant.enabled
            and grant.revocation is None
            and center.access_mode_for(grant.resource) == CostCenterResourceAccessMode.AUTOMATIC
        ]
        # They nearly always share one group, so each is looked up once.
        principals = {
            item: await self._directory.get_principal(actor.tenant_id, item)
            for item in {grant.subject.id for grant in on}
        }
        return {
            exact_resource_key(grant.resource)
            for grant in on
            if (principal := principals[grant.subject.id]) is not None
            and principal.object_id.casefold() == group.casefold()
        }

    async def sync_cost_center_access(self, actor: Actor, cost_center_id: str) -> list[Entitlement]:
        """Reconcile only our stable automatic group grants as desired state; never call APIM.

        A distinct managed identity avoids adopting, broadening, or disabling an unrelated grant
        on the same group/resource. Retired managed grants remain disabled until reviewed apply.
        """

        book = await self.cost_center_book(actor.tenant_id)
        center = self._require_cost_center(book, cost_center_id)
        managed = {
            item.id: item
            for item in await self._repository.list_entitlements(actor.tenant_id)
            if item.cost_center_id == center.id and item.managed_by == "costCenterAutomatic"
        }
        desired: dict[str, Entitlement] = {}
        records = self.governed_records(actor.tenant_id)
        if (
            not center.is_general
            and center.verified_group_object_id is not None
            and center.entra_binding is not None
            and center.entra_binding.directory_tenant_id.casefold() == actor.tenant_id.casefold()
        ):
            automatic = [
                definition
                for definition in center.resource_access
                if definition.mode == CostCenterResourceAccessMode.AUTOMATIC
                and await self.automatic_access_blocked(center, definition.resource, records)
                is None
            ]
            if automatic:
                for definition in automatic:
                    retained = False
                    for grant in managed.values():
                        if (
                            not grant.enabled or grant.revocation is not None
                            or exact_resource_key(grant.resource)
                            != exact_resource_key(definition.resource)
                        ):
                            continue
                        existing_principal = await self._directory.get_principal(
                            actor.tenant_id, grant.subject.id
                        )
                        if (
                            existing_principal is not None
                            and existing_principal.object_id.casefold()
                            == center.verified_group_object_id.casefold()
                        ):
                            retained = True
                            break
                    if not retained:
                        await self.require_resource_limit_policies(
                            actor, definition.resource,
                            await self._intent_limit_policies(
                                actor.tenant_id, definition.resource, None, center
                            ),
                        )
                principal = await self._automatic_group_principal(actor, center)
                subject = EntitlementSubject(
                    kind=EntitlementSubjectKind.SECURITY_GROUP, id=principal.id
                )
                for definition in automatic:
                    grant_id = deterministic_id(
                        "entitlement",
                        "costCenterAutomatic",
                        actor.tenant_id,
                        center.id,
                        principal.object_id,
                        *[part or "" for part in exact_resource_key(definition.resource)],
                    )
                    desired[grant_id] = Entitlement(
                        id=grant_id,
                        tenant_id=actor.tenant_id,
                        subject=subject,
                        resource=definition.resource,
                        cost_center_id=center.id,
                        managed_by="costCenterAutomatic",
                    )
        results: list[Entitlement] = []
        for grant_id in sorted(managed.keys() | desired.keys()):
            target = desired.get(grant_id) or managed[grant_id].model_copy(
                update={"enabled": False}
            )
            async with self._mutation(target):
                latest = (
                    await self._cost_centers.get_cost_center(actor.tenant_id, center.id)
                    if self._cost_centers is not None
                    else None
                )
                current_principal = await self._directory.get_principal(
                    actor.tenant_id, target.subject.id
                )
                wanted = bool(
                    latest is not None
                    and latest.verified_group_object_id is not None
                    and latest.entra_binding is not None
                    and latest.entra_binding.directory_tenant_id.casefold()
                    == actor.tenant_id.casefold()
                    and current_principal is not None
                    and current_principal.object_id.casefold()
                    == latest.verified_group_object_id.casefold()
                    and latest.access_mode_for(target.resource)
                    == CostCenterResourceAccessMode.AUTOMATIC
                )
                if wanted and latest is not None:
                    wanted = (
                        await self.automatic_access_blocked(latest, target.resource, records)
                        is None
                    )
                target = target.model_copy(update={"enabled": wanted})
                current = await self._repository.get_entitlement(actor.tenant_id, grant_id)
                await self._require_grant_limit_change(actor, target, current)
                if current is None:
                    saved = await self._repository.create_entitlement(
                        target, self._audit(actor, "entitlement.created", "entitlement", grant_id)
                    )
                elif current.managed_by != "costCenterAutomatic":
                    raise ConflictError("An unmanaged grant occupies the managed grant identity.")
                elif current.enabled == target.enabled and current.revocation is None:
                    saved = current
                else:
                    saved = await self._repository.save_entitlement(
                        current.model_copy(
                            update={
                                "enabled": target.enabled,
                                "revocation": None,
                                "runtime": None,
                                "updated_at": utc_now(),
                            }
                        ),
                        self._audit(actor, "entitlement.updated", "entitlement", grant_id),
                    )
            results.append(saved)
        return results

    async def member_removed_from_cost_center(
        self,
        actor: Actor,
        cost_center_id: str,
        member_object_id: str,
        member_kind: PrincipalKind | None,
    ) -> None:
        """Schedule affected individual/key grants, never automatic group access.

        A nested-group removal can affect multiple people, so verify the direct-grant cohort.
        Failed/incomplete evidence retains pending work; copied keys need a subsequent apply.
        """

        if self._cost_centers is None:
            return
        principals = {
            item.id: item for item in await self._directory.list_principals(actor.tenant_id)
        }
        affected = [
            grant.id
            for grant in await self._repository.list_entitlements(actor.tenant_id)
            if grant.cost_center_id == cost_center_id
            and grant.subject.kind
            in {EntitlementSubjectKind.USER, EntitlementSubjectKind.APPLICATION}
            and grant.revocation is None
            and (
                member_kind in {None, PrincipalKind.SECURITY_GROUP}
                or (
                    (principal := principals.get(grant.subject.id)) is not None
                    and principal.object_id.casefold() == member_object_id.casefold()
                )
            )
        ]
        if not affected:
            return
        await record_recheck(
            self._cost_centers,
            actor,
            cost_center_id,
            PendingRecheck(
                reason="memberRemoved",
                entitlement_ids=sorted(affected),
                requested_by=actor.object_id,
            ),
        )
        await self.resume_rechecks(actor, cost_center_id)

    async def require_current_key_eligibility(self, actor: Actor, grant: Entitlement) -> None:
        """Gate every new/revealed individual credential on current complete Entra evidence."""

        book = await self.cost_center_book(actor.tenant_id)
        center = self._require_cost_center(book, grant.cost_center_id)
        if center.is_general:
            return
        await self._require_resource_access(actor, center, grant.resource, subject=grant.subject)
        if not grant.enabled or center.recheck_pending(grant.id, grant.subject.id):
            raise ConflictError(
                "This grant's cost-center access needs review before using its key."
            )
        principal = await self._directory.get_principal(actor.tenant_id, grant.subject.id)
        if principal is None:
            raise ConflictError("The individual grant's principal no longer exists.")
        members = await verified_cost_center_members(center, [principal], self._directory_lookup)
        if principal.object_id.casefold() not in members:
            await self.member_removed_from_cost_center(
                actor, center.id, principal.object_id, principal.kind
            )
            raise ValidationError(
                "Current Entra membership does not permit this individual key.",
                details={"reason": "notACostCenterMember", "costCenterId": center.id},
            )

    async def cost_center_access_options(
        self,
        actor: Actor,
        resource: EntitlementResource,
        *,
        centers: Sequence[CostCenter],
        default_cost_center_id: str,
        records: GovernedRecords | None = None,
    ) -> list[CatalogCostCenterAccess]:
        """Resource modes for already-eligible centers, sharing the catalog's metadata reads."""

        records = records or self.governed_records(actor.tenant_id)
        try:
            settings = await self._resource_access_settings(
                actor.tenant_id, resource, records=records
            )
        except ValidationError:
            settings = None
        general_settings = settings
        if general_settings is None and any(center.is_general for center in centers):
            try:
                general_settings = await self._resource_access_settings(
                    actor.tenant_id, resource, records=records, general=True
                )
            except ValidationError:
                pass
        result: list[CatalogCostCenterAccess] = []
        for center in centers:
            mode = center.access_mode_for(resource)
            if mode == CostCenterResourceAccessMode.NOT_AVAILABLE:
                continue
            if not center.is_general:
                if settings is None:
                    continue
                try:
                    self._validate_access_methods(center, mode, settings)
                except ValidationError:
                    continue
            access_settings = general_settings if center.is_general else settings
            result.append(
                CatalogCostCenterAccess(
                    cost_center=center.ref(),
                    mode=cast(Any, mode),
                    is_default=center.id == default_cost_center_id,
                    keys_allowed=center.keys_allowed
                    and bool(access_settings and access_settings.keys_enabled),
                )
            )
        return result

    async def _group_principal_ids(
        self, actor: Actor, principal: Principal, cost_center: CostCenter
    ) -> list[str]:
        """Complete primary-group evidence for custom centers, legacy group IDs for General."""

        if not cost_center.is_general:
            if principal.kind == PrincipalKind.SECURITY_GROUP:
                return []
            members = await verified_cost_center_members(
                cost_center, [principal], self._directory_lookup
            )
            return (
                [cost_center.verified_group_object_id]
                if principal.object_id.casefold() in members
                and cost_center.verified_group_object_id is not None
                else []
            )
        if principal.kind == PrincipalKind.SECURITY_GROUP or self._directory_lookup is None:
            return []
        listed = cost_center.member_ids()
        groups = [
            item
            for item in await self._directory.list_principals(actor.tenant_id)
            if item.kind == PrincipalKind.SECURITY_GROUP and item.id in listed
        ]
        if not groups:
            return []
        try:
            found = {
                object_id.casefold()
                for object_id in await self._directory_lookup.member_groups(
                    principal.object_id, [item.object_id for item in groups]
                )
            }
        except DirectoryError as error:
            logger.warning(
                "cost_center_membership_lookup_failed",
                tenant_id=actor.tenant_id,
                error_code=error.code,
            )
            return []
        return [item.id for item in groups if item.object_id.casefold() in found]

    async def _require_may_charge(
        self,
        actor: Actor,
        subject: EntitlementSubject,
        cost_center: CostCenter,
        book: CostCenterBook,
        *,
        group_principal_ids: list[str] | None = None,
    ) -> None:
        """Refuse a grant to a subject that may not charge its cost center.

        MOSAIC groups aren't principals and never reach the gateway, so they're not checked.
        """

        if subject.kind == EntitlementSubjectKind.GROUP and cost_center.is_general:
            return
        principal = await self._directory.get_principal(actor.tenant_id, subject.id)
        if principal is None:
            raise ValidationError("The grant's principal no longer exists.")
        groups = group_principal_ids
        if groups is None and not may_charge(
            cost_center, principal=principal, settings=book.settings
        ):
            groups = await self._group_principal_ids(actor, principal, cost_center)
        if may_charge(
            cost_center,
            principal=principal,
            settings=book.settings,
            group_principal_ids=groups or [],
            group_object_ids=groups or [],
        ):
            return
        raise ValidationError(
            f"{_principal_label(principal)} can't charge {cost_center.name} ({cost_center.code}). "
            "Verify their actual membership in its bound Entra security group first.",
            details={
                "reason": "notACostCenterMember",
                "costCenterId": cost_center.id,
                "subjectId": subject.id,
            },
        )

    def _require_cost_center(self, book: CostCenterBook, cost_center_id: str) -> CostCenter:
        cost_center = book.get(cost_center_id)
        if cost_center is None:
            raise ValidationError(
                "No cost center has that ID", details={"costCenterId": cost_center_id}
            )
        return cost_center

    @staticmethod
    def _audit(
        actor: Actor,
        action: str,
        resource_type: str,
        resource_id: str,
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

    # ------------------------------------------------------------------ validation

    async def _validate_subject(self, actor: Actor, subject: EntitlementSubject) -> None:
        if subject.kind == "group":
            group = await self._directory.get_group(actor.tenant_id, subject.id)
            if group is None:
                raise ValidationError(
                    "The group named by this entitlement does not exist",
                    details={"subjectId": subject.id},
                )
            if group.purpose == GroupPurpose.COST_CENTER:
                raise ValidationError(
                    "Legacy local cost-center groups cannot grant gateway access. Configure a "
                    "verified primary Entra group and Automatic resource definitions instead.",
                    details={
                        "reason": "managedCostCenterAccessUnavailable",
                        "costCenterId": group.cost_center_id,
                    },
                )
            return
        principal = await self._directory.get_principal(actor.tenant_id, subject.id)
        if not principal:
            raise ValidationError(
                "The principal named by this entitlement does not exist",
                details={"subjectId": subject.id},
            )
        expected = subject_kind_for(principal.kind)
        if subject.kind != expected:
            raise ValidationError(
                f"This principal is a {principal.kind}, so the entitlement subject must be "
                f"{expected!r}",
                details={"subjectId": subject.id, "principalKind": str(principal.kind)},
            )
        if subject.kind == EntitlementSubjectKind.SECURITY_GROUP and (
            principal.kind != PrincipalKind.SECURITY_GROUP
        ):
            raise ValidationError(
                "A securityGroup entitlement subject must name a securityGroup principal",
                details={"subjectId": subject.id, "principalKind": str(principal.kind)},
            )

    async def _describe_resource(
        self, actor: Actor, resource: EntitlementResource
    ) -> ResourceDescriptor:
        """Resolve a resource reference, failing when it names something MOSAIC does not govern."""

        if resource.kind == "modelApi":
            model_api = await self._gateways.get_model_api(actor.tenant_id, resource.id)
            if model_api:
                return ResourceDescriptor(
                    kind="modelApi",
                    id=model_api.id,
                    display_name=model_api.display_name,
                    gateway_id=model_api.gateway_id,
                    product_names=tuple(model_api.product_names),
                )
        elif resource.kind == "mcpServer":
            mcp_server = await self._gateways.get_mcp_server(actor.tenant_id, resource.id)
            if mcp_server:
                return ResourceDescriptor(
                    kind="mcpServer",
                    id=mcp_server.id,
                    display_name=mcp_server.display_name,
                    gateway_id=mcp_server.gateway_id,
                    product_names=tuple(mcp_server.product_names),
                )
        elif resource.kind == "product":
            scope_id = resource.scope_id or ""
            products = await self._gateways.list_observed(
                ObservedProduct, actor.tenant_id, scope_id, "observedProduct"
            )
            product = next((item for item in products if item.id == resource.id), None)
            if product:
                return ResourceDescriptor(
                    kind="product",
                    id=product.id,
                    display_name=product.display_name,
                    gateway_id=scope_id,
                    product_names=(product.name,),
                )
        elif resource.kind == "modelDeployment":
            scope_id = resource.scope_id or ""
            deployments = await self._endpoints.list_observed_for_endpoint(
                ObservedModelDeployment, actor.tenant_id, scope_id, "observedModelDeployment"
            )
            deployment = next((item for item in deployments if item.id == resource.id), None)
            if deployment:
                return ResourceDescriptor(
                    kind="modelDeployment",
                    id=deployment.id,
                    display_name=deployment.deployment_name,
                )
        elif resource.kind == "poolModel":
            pool = await self._gateways.get_model_pool(actor.tenant_id, resource.scope_id or "")
            pool_model = pool.pool_model(resource.id) if pool else None
            if pool and pool_model:
                return ResourceDescriptor(
                    kind="poolModel",
                    id=pool_model.id,
                    display_name=pool_model.display_name,
                    gateway_id=pool.gateway_id,
                )

        raise ValidationError(
            "MOSAIC does not govern the resource named by this entitlement",
            details={"resourceKind": str(resource.kind), "resourceId": resource.id},
        )

    async def _catalog_visible_resource(
        self, tenant_id: str, resource: EntitlementResource
    ) -> ResourceSummary | None:
        """The summary of a model API, MCP server, or pool model the catalog shows or would show.

        None unless the resource exists, an administrator made it discoverable, and its gateway is
        registered. It may still be unavailable: see :class:`ResourceSummary`.
        """

        if resource.kind not in {"modelApi", "mcpServer", "poolModel"}:
            return None
        summary = await self.resource_summary(tenant_id, resource)
        if summary.gateway_name is None:
            return None
        if resource.kind == "modelApi":
            model_api = await self._gateways.get_model_api(tenant_id, resource.id)
            if model_api is None or model_api.visibility != CatalogVisibility.CATALOG:
                return None
        elif resource.kind == "mcpServer":
            mcp_server = await self._gateways.get_mcp_server(tenant_id, resource.id)
            if mcp_server is None or mcp_server.visibility != CatalogVisibility.CATALOG:
                return None
        elif resource.kind == "poolModel":
            pool = await self._gateways.get_model_pool(tenant_id, resource.scope_id or "")
            if not pool_model_listed(pool, resource.id):
                return None
        return summary

    @staticmethod
    def _snapshot_from_summary(summary: ResourceSummary) -> AccessRequestResourceSnapshot:
        return AccessRequestResourceSnapshot(
            azure_cloud=summary.azure_cloud,
            display_name=summary.display_name,
            gateway_id=summary.gateway_id,
            gateway_name=summary.gateway_name,
        )

    @staticmethod
    def _snapshot_summary(
        resource: EntitlementResource,
        *,
        snapshot: AccessRequestResourceSnapshot | None,
        requested_environment: str | None,
    ) -> ResourceSummary:
        return ResourceSummary(
            kind=resource.kind,
            id=resource.id,
            scope_id=resource.scope_id,
            display_name=snapshot.display_name if snapshot else None,
            gateway_id=snapshot.gateway_id if snapshot else None,
            gateway_name=snapshot.gateway_name if snapshot else None,
            environment=requested_environment,
            azure_cloud=snapshot.azure_cloud if snapshot else "commercial",
            available=False,
        )

    async def resource_summary(
        self,
        tenant_id: str,
        resource: EntitlementResource,
        *,
        snapshot: AccessRequestResourceSnapshot | None = None,
        requested_environment: str | None = None,
        visible: bool | None = None,
    ) -> ResourceSummary:
        """Build a human-safe summary for one entitlement resource.

        ``visible=False`` is the portal privacy path: live data is deliberately ignored and only
        the request snapshot may be shown. ``visible=None`` is the administrative path and may show
        any live governed resource.
        """

        if visible is False:
            return self._snapshot_summary(
                resource, snapshot=snapshot, requested_environment=requested_environment
            )
        return (
            await self.resource_summaries(
                tenant_id,
                [resource],
                snapshots=[snapshot],
                requested_environments=[requested_environment],
                visible=visible,
            )
        )[0]

    async def resource_summaries(
        self,
        tenant_id: str,
        resources: list[EntitlementResource],
        *,
        snapshots: list[AccessRequestResourceSnapshot | None] | None = None,
        requested_environments: list[str | None] | None = None,
        visible: bool | dict[tuple[str, str, str], bool] | None = None,
        records: GovernedRecords | None = None,
    ) -> list[ResourceSummary]:
        """Build summaries for several resources with shared repository reads.

        Each list is read once, and only for the kinds present, so an empty list reads nothing.
        Pass ``records`` to share those reads with other lookups that serve the same response.
        """

        if not resources:
            return []
        if records is None:
            records = self.governed_records(tenant_id)
        snapshots = snapshots or [None] * len(resources)
        requested_environments = requested_environments or [None] * len(resources)
        kinds = {str(resource.kind) for resource in resources}
        gateways = await records.gateways() if kinds - {"modelDeployment"} else {}
        endpoints = (
            {endpoint.id: endpoint for endpoint in await self._endpoints.list_endpoints(tenant_id)}
            if "modelDeployment" in kinds
            else {}
        )
        model_apis = await records.model_apis() if "modelApi" in kinds else {}
        mcp_servers = await records.mcp_servers() if "mcpServer" in kinds else {}
        model_pools = await records.model_pools() if "poolModel" in kinds else {}
        product_scopes = {
            resource.scope_id or ""
            for resource in resources
            if resource.kind == "product" and resource.scope_id
        }
        deployment_scopes = {
            resource.scope_id or ""
            for resource in resources
            if resource.kind == "modelDeployment" and resource.scope_id
        }
        products_by_scope: dict[str, dict[str, ObservedProduct]] = {}
        for scope_id in product_scopes:
            products_by_scope[scope_id] = {
                item.id: item
                for item in await self._gateways.list_observed(
                    ObservedProduct, tenant_id, scope_id, "observedProduct"
                )
            }
        deployments_by_scope: dict[str, dict[str, ObservedModelDeployment]] = {}
        for scope_id in deployment_scopes:
            deployments_by_scope[scope_id] = {
                item.id: item
                for item in await self._endpoints.list_observed_for_endpoint(
                    ObservedModelDeployment,
                    tenant_id,
                    scope_id,
                    "observedModelDeployment",
                )
            }

        result: list[ResourceSummary] = []
        for index, resource in enumerate(resources):
            snapshot = snapshots[index]
            resource_visible = visible
            if isinstance(visible, dict):
                resource_visible = visible.get(_resource_key(resource), False)
            if resource_visible is False:
                result.append(
                    self._snapshot_summary(
                        resource,
                        snapshot=snapshots[index],
                        requested_environment=requested_environments[index],
                    )
                )
                continue

            summary: ResourceSummary | None = None
            if resource.kind == "modelApi":
                model_api = model_apis.get(resource.id)
                gateway = gateways.get(model_api.gateway_id) if model_api else None
                if model_api and gateway:
                    summary = ResourceSummary(
                        kind=resource.kind,
                        id=resource.id,
                        scope_id=resource.scope_id,
                        display_name=model_api.display_name,
                        azure_cloud=gateway.azure_cloud,
                        gateway_id=gateway.id,
                        gateway_name=gateway.name,
                        environment=gateway.environment,
                        available=await records.model_api_offered(model_api),
                    )
                elif model_api:
                    publication = (await records.publications()).get(model_api.publication_id or "")
                    summary = ResourceSummary(
                        kind=resource.kind,
                        id=resource.id,
                        scope_id=resource.scope_id,
                        display_name=model_api.display_name,
                        azure_cloud=(
                            publication.azure_cloud
                            if publication
                            else snapshot.azure_cloud
                            if snapshot
                            else "commercial"
                        ),
                        gateway_id=model_api.gateway_id,
                        available=False,
                    )
            elif resource.kind == "mcpServer":
                mcp_server = mcp_servers.get(resource.id)
                gateway = gateways.get(mcp_server.gateway_id) if mcp_server else None
                if mcp_server and gateway:
                    summary = ResourceSummary(
                        kind=resource.kind,
                        id=resource.id,
                        scope_id=resource.scope_id,
                        display_name=mcp_server.display_name,
                        azure_cloud=gateway.azure_cloud,
                        gateway_id=gateway.id,
                        gateway_name=gateway.name,
                        environment=gateway.environment,
                        available=await records.mcp_server_offered(mcp_server),
                    )
                elif mcp_server:
                    mcp_publication = (await records.mcp_publications()).get(
                        mcp_server.publication_id or ""
                    )
                    summary = ResourceSummary(
                        kind=resource.kind,
                        id=resource.id,
                        scope_id=resource.scope_id,
                        display_name=mcp_server.display_name,
                        azure_cloud=(
                            mcp_publication.azure_cloud
                            if mcp_publication
                            else snapshot.azure_cloud
                            if snapshot
                            else "commercial"
                        ),
                        gateway_id=mcp_server.gateway_id,
                        available=False,
                    )
            elif resource.kind == "product":
                scope_id = resource.scope_id or ""
                product = products_by_scope.get(scope_id, {}).get(resource.id)
                gateway = gateways.get(scope_id)
                if product and gateway:
                    summary = ResourceSummary(
                        kind=resource.kind,
                        id=resource.id,
                        scope_id=resource.scope_id,
                        display_name=product.display_name,
                        azure_cloud=gateway.azure_cloud,
                        gateway_id=gateway.id,
                        gateway_name=gateway.name,
                        environment=gateway.environment,
                        available=True,
                    )
            elif resource.kind == "modelDeployment":
                scope_id = resource.scope_id or ""
                deployment = deployments_by_scope.get(scope_id, {}).get(resource.id)
                endpoint = endpoints.get(scope_id)
                if deployment and endpoint:
                    summary = ResourceSummary(
                        kind=resource.kind,
                        id=resource.id,
                        scope_id=resource.scope_id,
                        display_name=f"{deployment.deployment_name} on {endpoint.name}",
                        azure_cloud=endpoint.azure_cloud,
                        gateway_id=None,
                        gateway_name=None,
                        environment=endpoint.environment,
                        available=True,
                    )
            elif resource.kind == "poolModel":
                pool = model_pools.get(resource.scope_id or "")
                pool_model = pool.pool_model(resource.id) if pool else None
                gateway = gateways.get(pool.gateway_id) if pool else None
                if pool and pool_model and gateway:
                    summary = ResourceSummary(
                        kind=resource.kind,
                        id=resource.id,
                        scope_id=resource.scope_id,
                        display_name=pool_model.display_name,
                        azure_cloud=gateway.azure_cloud,
                        gateway_id=gateway.id,
                        gateway_name=gateway.name,
                        environment=gateway.environment,
                        available=pool_model_offered(pool, resource.id),
                    )
                elif pool and pool_model:
                    summary = ResourceSummary(
                        kind=resource.kind,
                        id=resource.id,
                        scope_id=resource.scope_id,
                        display_name=pool_model.display_name,
                        azure_cloud=pool.azure_cloud,
                        gateway_id=pool.gateway_id,
                        available=False,
                    )

            if summary is None:
                summary = self._snapshot_summary(
                    resource,
                    snapshot=snapshots[index],
                    requested_environment=requested_environments[index],
                )
            result.append(summary)
        return result

    async def resource_display_names(
        self,
        actor: Actor,
        resources: Sequence[EntitlementResource],
        *,
        records: GovernedRecords | None = None,
    ) -> list[str | None]:
        """Name many resources at once, in the order given, for a list a person will read.

        Each name comes from the record :meth:`_describe_resource` reads for the same reference,
        so it is the name the catalog and the administrator console show. Reads are batched: one
        per desired-state kind, and one per gateway or model endpoint for observed resources,
        however many references there are. Pass ``records`` to share the desired-state reads with
        other lookups that serve the same response. A resource that no longer exists, or whose
        name is blank, is ``None`` rather than an error, because a grant or request can outlive
        the resource it names.

        Only the resources passed in are named, so a caller that passes its own grants and
        requests learns nothing about anything else.
        """

        keys = [_resource_key(resource) for resource in resources]
        kinds = {kind for kind, _, _ in keys}
        if records is None:
            records = self.governed_records(actor.tenant_id)
        # Desired-state records carry their own gateway, so a scope never distinguishes them.
        desired: dict[tuple[str, str], str] = {}
        if "modelApi" in kinds:
            for model_api in (await records.model_apis()).values():
                desired[("modelApi", model_api.id)] = model_api.display_name
        if "mcpServer" in kinds:
            for mcp_server in (await records.mcp_servers()).values():
                desired[("mcpServer", mcp_server.id)] = mcp_server.display_name

        observed: dict[tuple[str, str, str], str] = {}
        if "poolModel" in kinds:
            # A pool model's ID is only unique with its pool, so it's named like an observed one.
            for pool in (await records.model_pools()).values():
                for pool_model in pool.models:
                    observed[("poolModel", pool_model.id, pool.id)] = pool_model.display_name
        for scope_id in {scope for kind, _, scope in keys if kind == "product" and scope}:
            for product in await self._gateways.list_observed(
                ObservedProduct, actor.tenant_id, scope_id, "observedProduct"
            ):
                observed[("product", product.id, scope_id)] = product.display_name
        for scope_id in {scope for kind, _, scope in keys if kind == "modelDeployment" and scope}:
            for deployment in await self._endpoints.list_observed_for_endpoint(
                ObservedModelDeployment, actor.tenant_id, scope_id, "observedModelDeployment"
            ):
                observed[("modelDeployment", deployment.id, scope_id)] = deployment.deployment_name

        names: list[str | None] = []
        for kind, resource_id, scope_id in keys:
            if kind in {"modelApi", "mcpServer"}:
                name = desired.get((kind, resource_id))
            else:
                name = observed.get((kind, resource_id, scope_id))
            names.append(name if name and name.strip() else None)
        return names

    # ------------------------------------------------------------------ binding

    async def infer_binding(
        self, actor: Actor, descriptor: ResourceDescriptor, subject: EntitlementSubject
    ) -> EntitlementBinding | None:
        """Match a grant to the APIM subscription its usage will be logged against.

        Inference is best effort and deliberately conservative: it only claims a subscription when
        exactly one candidate matches, because attributing a user's consumption to the wrong
        subscription is worse than reporting that MOSAIC could not determine it.
        """

        if not descriptor.gateway_id or subject.kind == "group":
            return None
        # A pool model's grant is bound only by the apply that issues its key.
        if descriptor.kind == "poolModel":
            return None
        principal = await self._directory.get_principal(actor.tenant_id, subject.id)
        if not principal:
            return None

        apim_user = await self._find_apim_user(actor, descriptor.gateway_id, principal)
        if not apim_user:
            return None

        subscriptions = await self._gateways.list_observed(
            ObservedSubscription, actor.tenant_id, descriptor.gateway_id, "observedSubscription"
        )
        owned = [item for item in subscriptions if _subscription_owner(item) == apim_user.name]
        candidates = [
            item
            for item in owned
            if item.scope_kind == "allApis"
            or (item.scope_kind == "product" and item.scope_name in descriptor.product_names)
        ]
        if len(candidates) != 1:
            return None
        match = candidates[0]
        return EntitlementBinding(
            gateway_id=descriptor.gateway_id,
            apim_product_name=match.scope_name if match.scope_kind == "product" else None,
            apim_subscription_name=match.name,
            source=BindingSource.INFERRED,
            bound_at=utc_now(),
        )

    async def _find_apim_user(
        self, actor: Actor, gateway_id: str, principal: Principal
    ) -> ObservedApimUser | None:
        users = await self._gateways.list_observed(
            ObservedApimUser, actor.tenant_id, gateway_id, "observedApimUser"
        )
        return next(
            (user for user in users if user.entra_object_id == principal.object_id),
            None,
        )

    # ------------------------------------------------------------------ CRUD

    async def _decorate(
        self, entitlement: Entitlement, book: CostCenterBook | None = None
    ) -> Entitlement:
        publication = await entitlement_publication(self._gateways, entitlement)
        mcp_publication = await entitlement_mcp_publication(self._gateways, entitlement)
        model_pool = await entitlement_model_pool(self._gateways, entitlement)
        principal = (
            await self._directory.get_principal(entitlement.tenant_id, entitlement.subject.id)
            if entitlement.subject.kind != "group"
            else None
        )
        if (
            publication is not None or mcp_publication is not None or model_pool is not None
        ) and book is None:
            book = await self.cost_center_book(entitlement.tenant_id)
        intent = cost_center_intent(
            entitlement,
            principal,
            book,
            key_capable=True
            if (mcp_publication is not None and mcp_publication.azure_cloud == "government")
            else None,
        )
        charged = book.get(entitlement.cost_center_id) if book is not None else None
        recheck_pending = bool(
            principal is not None
            and charged is not None
            and entitlement.managed_by != "costCenterAutomatic"
            and charged.recheck_pending(entitlement.id, principal.id)
        )
        if recheck_pending:
            intent = None
        if entitlement.resource.kind == "poolModel":
            pool_locked = bool(
                model_pool
                and await self._gateways.get_publication_lock(entitlement.tenant_id, model_pool.id)
            )
            decorated = decorate_pool_entitlement(
                entitlement, model_pool, principal, locked=pool_locked, cost_center=intent
            )
        else:
            locked = bool(
                publication
                and await self._gateways.get_publication_lock(entitlement.tenant_id, publication.id)
            )
            mcp_locked = bool(
                mcp_publication
                and await self._gateways.get_publication_lock(
                    entitlement.tenant_id, mcp_publication.id
                )
            )
            if entitlement.resource.kind == "mcpServer":
                decorated = decorate_mcp_entitlement(
                    entitlement, mcp_publication, principal, locked=mcp_locked, cost_center=intent
                )
            else:
                decorated = decorate_entitlement(
                    entitlement, publication, principal, locked=locked, cost_center=intent
                )
        if decorated.runtime is not None:
            decorated.runtime.eligibility_recheck_pending = recheck_pending
            if recheck_pending:
                decorated.runtime.key_error = (
                    "Current Entra membership needs a complete eligibility recheck. "
                    "Existing copied keys require revoke/apply; a directory change alone "
                    "does not revoke them."
                )
            decorated.runtime.key_revocation_pending = bool(
                decorated.runtime.key_exists
                and (
                    recheck_pending
                    or not entitlement.enabled
                    or intent is None
                    or not intent.keys_allowed
                )
                and decorated.runtime.status != "revoked"
            )
        return decorated

    @asynccontextmanager
    async def _mutation(self, entitlement: Entitlement) -> AsyncIterator[None]:
        publication = await entitlement_publication(self._gateways, entitlement)
        mcp_publication = await entitlement_mcp_publication(self._gateways, entitlement)
        model_pool = await entitlement_model_pool(self._gateways, entitlement)
        target = publication or mcp_publication or model_pool
        if target is None:
            yield
        else:
            async with publication_lock(self._gateways, entitlement.tenant_id, target.id):
                yield

    async def list_entitlements(
        self,
        actor: Actor,
        *,
        subject_id: str | None = None,
        resource_id: str | None = None,
        cost_center_id: str | None = None,
    ) -> list[Entitlement]:
        records = await self._repository.list_entitlements(
            actor.tenant_id, subject_id=subject_id, resource_id=resource_id
        )
        if cost_center_id is not None:
            records = [item for item in records if item.cost_center_id == cost_center_id]
        book = await self.cost_center_book(actor.tenant_id) if records else None
        return [await self._decorate(record, book) for record in records]

    async def get_entitlement(self, actor: Actor, entitlement_ref: str) -> Entitlement:
        entitlement = await self._repository.get_entitlement(actor.tenant_id, entitlement_ref)
        if not entitlement:
            raise NotFoundError("Entitlement was not found", details={"id": entitlement_ref})
        return await self._decorate(entitlement)

    async def _subject_default(
        self, actor: Actor, subject: EntitlementSubject, book: CostCenterBook
    ) -> str:
        """The cost center a grant made without one is charged to: its subject's default."""

        if subject.kind in {EntitlementSubjectKind.GROUP, EntitlementSubjectKind.SECURITY_GROUP}:
            return book.tenant_default_id
        principal = await self._directory.get_principal(actor.tenant_id, subject.id)
        return book.default_for(principal)

    async def _prepare_entitlement(
        self,
        actor: Actor,
        request: EntitlementCreate,
        descriptor: ResourceDescriptor | None = None,
        *,
        book: CostCenterBook | None = None,
        group_principal_ids: list[str] | None = None,
    ) -> Entitlement:
        """Validate a grant and build its record without writing it.

        Shared by direct creation and by access-request approval, so an approved request's grant
        passes exactly the same subject, resource, cost center, and binding checks as one created
        directly.
        """

        if request.binding and request.binding.source == BindingSource.ORCHESTRATED:
            raise ValidationError("Orchestrated bindings are server-managed")
        await self._validate_subject(actor, request.subject)
        if descriptor is None:
            descriptor = await self._describe_resource(actor, request.resource)
        _reject_mcp_token_limits(request.resource, request.enforcement)
        if book is None:
            book = await self.cost_center_book(actor.tenant_id)
        cost_center_id = request.cost_center_id or await self._subject_default(
            actor, request.subject, book
        )
        cost_center = self._require_cost_center(book, cost_center_id)
        await self._require_resource_access(
            actor, cost_center, request.resource, subject=request.subject
        )
        await self._require_may_charge(
            actor,
            request.subject,
            cost_center,
            book,
            group_principal_ids=group_principal_ids,
        )
        binding = request.binding
        if binding is None:
            binding = await self.infer_binding(actor, descriptor, request.subject)
        record = Entitlement(
            id=entitlement_id(actor.tenant_id, request.subject, request.resource, cost_center.id),
            tenant_id=actor.tenant_id,
            subject=request.subject,
            resource=request.resource,
            cost_center_id=cost_center.id,
            enabled=request.enabled,
            enforcement=request.enforcement,
            binding=binding,
            notes=request.notes,
        )
        await self._require_grant_limit_change(actor, record, None, book=book)
        return record

    async def resource_policy_capabilities(
        self, actor: Actor, resource: EntitlementResource, *, gateway: Gateway | None = None
    ) -> GatewayPolicyCapabilities:
        return await resolve_resource_policy_capabilities(
            self._gateways, self._endpoints, actor.tenant_id, resource, gateway=gateway
        )

    async def require_resource_limit_policies(
        self,
        actor: Actor,
        resource: EntitlementResource,
        requirements: Sequence[LimitPolicyRequirement],
        *,
        boundary: PolicyBoundary = "save",
        gateway: Gateway | None = None,
    ) -> None:
        if not requirements:
            return
        capabilities = await self.resource_policy_capabilities(actor, resource, gateway=gateway)
        if resource.kind in {"product", "modelDeployment"}:
            require_supported_limits(
                capabilities, requirements, boundary=boundary, intrinsic_only=True
            )
            requests = tuple(
                requirement for requirement in requirements
                if requirement.policy in {"rate-limit-by-key", "quota-by-key"}
                and capabilities.policies[requirement.policy].support != CapabilitySupport.UNKNOWN
            )
            require_supported_limits(capabilities, requests, boundary=boundary)
            return
        require_supported_limits(capabilities, requirements, boundary=boundary)

    async def _shared_resource_limit_policies(
        self, tenant_id: str, resource: EntitlementResource
    ) -> tuple[LimitPolicyRequirement, ...]:
        if resource.kind == "modelApi":
            model = await self._gateways.get_model_api(tenant_id, resource.id)
            if model is not None and model.publication_id is not None:
                publication = await self._gateways.get_publication(tenant_id, model.publication_id)
                if publication is not None:
                    return required_limit_policies(
                        publication.enforcement, field_prefix="publication.enforcement",
                        counter_key_effective=publication.governed_access is None,
                    )
        elif resource.kind == "poolModel":
            pool = await self._gateways.get_model_pool(tenant_id, resource.scope_id or "")
            if pool is not None:
                return safeguard_limit_policies(pool.safeguard, field_prefix="pool.safeguard")
        return ()

    @staticmethod
    def _grant_enforcement_policies(
        resource: EntitlementResource,
        enforcement: EntitlementEnforcement | None,
        center: CostCenter | None,
    ) -> tuple[LimitPolicyRequirement, ...]:
        if enforcement is not None:
            return required_limit_policies(enforcement)
        limit = center.limit_for(resource) if center is not None else None
        return person_limit_policies(
            limit.person if limit else None, field_prefix="costCenter.limits.person"
        )

    async def _intent_limit_policies(
        self,
        tenant_id: str,
        resource: EntitlementResource,
        enforcement: EntitlementEnforcement | None,
        center: CostCenter | None,
    ) -> tuple[LimitPolicyRequirement, ...]:
        requirements = self._grant_enforcement_policies(resource, enforcement, center)
        limit = center.limit_for(resource) if center is not None else None
        if limit is not None and limit.pool is not None:
            requirements += pooled_limit_policies(
                limit.pool.monthly_tokens, limit.pool.monthly_calls,
                field_prefix="costCenter.limits.pool",
            )
        return requirements + await self._shared_resource_limit_policies(tenant_id, resource)

    async def _require_grant_limit_change(
        self,
        actor: Actor,
        updated: Entitlement,
        before: Entitlement | None,
        *,
        book: CostCenterBook | None = None,
    ) -> None:
        if book is None:
            book = await self.cost_center_book(actor.tenant_id)
        center = book.get(updated.cost_center_id)
        after = (
            await self._intent_limit_policies(
                actor.tenant_id, updated.resource, updated.enforcement, center
            )
            if updated.enabled else required_limit_policies(updated.enforcement)
        )
        previous: tuple[LimitPolicyRequirement, ...] = ()
        if before is not None:
            previous = (
                await self._intent_limit_policies(
                    actor.tenant_id, before.resource, before.enforcement,
                    book.get(before.cost_center_id),
                )
                if before.enabled else required_limit_policies(before.enforcement)
            )
        requirements = (
            after if before is not None and updated.enabled and not before.enabled
            else changed_limit_policies(previous, after)
        )
        await self.require_resource_limit_policies(actor, updated.resource, requirements)

    async def create_entitlement(self, actor: Actor, request: EntitlementCreate) -> Entitlement:
        record = await self._prepare_entitlement(actor, request)
        async with self._mutation(record):
            await self._validate_subject(actor, request.subject)
            await self._require_grant_limit_change(actor, record, None)
            saved = await self._repository.create_entitlement(
                record,
                self._audit(
                    actor,
                    "entitlement.created",
                    "entitlement",
                    record.id,
                    {"costCenterId": record.cost_center_id},
                ),
            )
            saved = await self._revoke_held_if_ineligible(actor, saved)
        logger.info(
            "entitlement_created",
            entitlement_id=record.id,
            subject_kind=str(request.subject.kind),
            resource_kind=str(request.resource.kind),
            cost_center_id=record.cost_center_id,
            bound=record.binding is not None,
            tenant_id=actor.tenant_id,
        )
        return await self._decorate(saved)

    async def update_entitlement(
        self, actor: Actor, entitlement_ref: str, request: EntitlementUpdate
    ) -> Entitlement:
        entitlement = await self.get_entitlement(actor, entitlement_ref)
        async with self._mutation(entitlement):
            saved = await self._update_entitlement(actor, entitlement_ref, request)
            if saved.enabled and not entitlement.enabled:
                saved = await self._revoke_held_if_ineligible(
                    actor, saved, group_principal_ids=await self._recorded_groups(actor, saved.id)
                )
        return await self._decorate(saved)

    async def _update_entitlement(
        self, actor: Actor, entitlement_ref: str, request: EntitlementUpdate
    ) -> Entitlement:
        entitlement = await self.get_entitlement(actor, entitlement_ref)
        if entitlement.managed_by == "costCenterAutomatic":
            raise ConflictError(
                "Change Automatic access in the cost center's resource definitions, not its "
                "managed group grant."
            )
        changes = request.model_dump(exclude_unset=True)
        publication = await entitlement_publication(self._gateways, entitlement)
        mcp_publication = await entitlement_mcp_publication(self._gateways, entitlement)
        model_pool = await entitlement_model_pool(self._gateways, entitlement)
        if "enforcement" in changes:
            _reject_mcp_token_limits(entitlement.resource, request.enforcement)
        if "binding" in changes and (
            (entitlement.binding and entitlement.binding.source == BindingSource.ORCHESTRATED)
            or (
                publication is not None
                and managed_grant_needs_retention(publication, entitlement.id)
            )
            or (
                mcp_publication is not None
                and mcp_grant_needs_retention(mcp_publication, entitlement.id)
            )
            or (model_pool is not None and pool_grant_needs_retention(model_pool, entitlement.id))
            or (request.binding and request.binding.source == BindingSource.ORCHESTRATED)
        ):
            raise ConflictError(
                "This grant's runtime binding is server-managed and cannot be cleared or replaced"
            )
        # ``enabled`` is not nullable on the stored record, so an explicit null means "leave it
        # alone" rather than a validation crash. ``enforcement``, ``binding``, and ``notes`` are
        # nullable and keep their clear-on-null behaviour.
        if changes.get("enabled") is None:
            changes.pop("enabled", None)
        if changes.get("enabled", entitlement.enabled):
            book = await self.cost_center_book(actor.tenant_id)
            await self._require_resource_access(
                actor,
                self._require_cost_center(book, entitlement.cost_center_id),
                entitlement.resource,
                subject=entitlement.subject,
            )
        if changes.get("enabled") is True and not entitlement.enabled:
            # A grant comes back on only while its subject may charge its cost center, whether it
            # was revoked when the subject left it or turned off by hand before they did.
            book = await self.cost_center_book(actor.tenant_id)
            await self._require_may_charge(
                actor,
                entitlement.subject,
                self._require_cost_center(book, entitlement.cost_center_id),
                book,
                group_principal_ids=await self._recorded_groups(actor, entitlement.id),
            )
            changes["revocation"] = None
        updated = Entitlement.model_validate(
            {
                **entitlement.model_dump(by_alias=False),
                **changes,
                "etag": entitlement.etag,
                "updated_at": utc_now(),
                "runtime": None,
            }
        )
        await self._require_grant_limit_change(actor, updated, entitlement)
        return await self._repository.save_entitlement(
            updated,
            self._audit(actor, "entitlement.updated", "entitlement", updated.id),
        )

    async def _may_still_charge(
        self,
        actor: Actor,
        grant: Entitlement,
        *,
        group_principal_ids: list[str] | None = None,
    ) -> bool:
        """Whether the grant's subject may still charge its cost center.

        MOSAIC groups never reach the gateway, so their grants aren't checked, and a revoked grant
        has nothing left to lose.
        """

        if grant.revocation is not None:
            return True
        book = await self.cost_center_book(actor.tenant_id)
        cost_center = book.get(grant.cost_center_id)
        if cost_center is None:
            return False
        if grant.managed_by == "costCenterAutomatic":
            principal = await self._directory.get_principal(actor.tenant_id, grant.subject.id)
            return cost_center_intent(grant, principal, book) is not None
        try:
            await self._require_resource_access(
                actor, cost_center, grant.resource, subject=grant.subject
            )
            await self._require_may_charge(
                actor, grant.subject, cost_center, book, group_principal_ids=group_principal_ids
            )
        except ValidationError:
            return False
        return True

    async def _revoke_held_if_ineligible(
        self,
        actor: Actor,
        saved: Entitlement,
        *,
        group_principal_ids: list[str] | None = None,
    ) -> Entitlement:
        """Check again, after writing a grant and before its publication's lock is released, that
        its subject may still charge its cost center, and revoke it if not.

        A change that can stop subjects charging a cost center records a recheck and saves the
        change before the recheck lists the grants it covers. A grant written meanwhile was either
        checked here against the change, or already saved when the recheck listed the grants, so
        it can't outlive the right it relied on. The lock is still held, so no apply can take the
        grant before it's checked.
        """

        try:
            if await self._may_still_charge(actor, saved, group_principal_ids=group_principal_ids):
                return saved
        except DirectoryError:
            await self.request_recheck(
                actor, saved.cost_center_id, reason="memberRemoved", subject_id=saved.subject.id
            )
            raise
        current = await self._repository.get_entitlement(actor.tenant_id, saved.id)
        if current is None or current.revocation is not None:
            return current or saved
        return await self._write_revocation(actor, current, current.cost_center_id)

    async def _revoke_if_ineligible(
        self,
        actor: Actor,
        grant: Entitlement,
        *,
        group_principal_ids: list[str] | None = None,
    ) -> Entitlement:
        """Revoke the grant if its subject may no longer charge its cost center.

        Takes the lock of the grant's publication to revoke it, so it raises ``ConflictError``
        while that publication is busy, for example while its model is applied.
        """

        if await self._may_still_charge(actor, grant, group_principal_ids=group_principal_ids):
            return grant
        return await self.revoke_for_cost_center(actor, grant.id, grant.cost_center_id)

    async def _recorded_group_map(self, tenant_id: str) -> dict[str, list[str]] | None:
        """Without Microsoft Graph, the security groups each approved request recorded, by grant.

        None when Graph can say which groups a subject is in now.
        """

        if self._directory_lookup is not None:
            return None
        return {
            item.granted_entitlement_id: item.cost_center_group_ids
            for item in await self._repository.list_access_requests(
                tenant_id, state=str(AccessRequestState.APPROVED)
            )
            if item.granted_entitlement_id
        }

    async def _recorded_groups(self, actor: Actor, entitlement_id: str) -> list[str] | None:
        recorded = await self._recorded_group_map(actor.tenant_id)
        return None if recorded is None else recorded.get(entitlement_id, [])

    async def request_recheck(
        self,
        actor: Actor,
        cost_center_id: str,
        *,
        reason: RecheckReason,
        subject_id: str | None = None,
    ) -> None:
        """Record that grants under a cost center need checking again: ``subject_id``'s, or
        everyone's.

        Called before a change that may stop subjects charging the cost center, so the recheck
        survives a failure after the change. ``resume_rechecks`` then checks them. A cost center
        MOSAIC has no record of has no grants to check.
        """

        if self._cost_centers is None:
            return
        try:
            await record_recheck(
                self._cost_centers,
                actor,
                cost_center_id,
                PendingRecheck(reason=reason, subject_id=subject_id, requested_by=actor.object_id),
            )
        except NotFoundError:
            return

    async def resume_rechecks(self, actor: Actor, cost_center_id: str | None = None) -> list[str]:
        """Check the grants each pending recheck covers, the cost center's or the tenant's, and
        settle the rechecks. Returns the grants it revoked.

        Custom-center direct grants share one complete, tenant-bound cohort verification. Failed
        evidence stays pending, never silently keeps a grant or authorizes another key. General
        retains its legacy eligibility rules. Automatic group grants never depend on roster
        checks. A busy publication retains the affected direct grants as pending desired work;
        only a reviewed apply removes existing runtime access and copied keys.
        """

        if self._cost_centers is None:
            return []
        if cost_center_id is None:
            candidates = await self._cost_centers.list_cost_centers(actor.tenant_id)
        else:
            found = await self._cost_centers.get_cost_center(actor.tenant_id, cost_center_id)
            candidates = [] if found is None else [found]
        pending = [item for item in candidates if item.pending_rechecks]
        if not pending:
            return []
        recorded = await self._recorded_group_map(actor.tenant_id)
        everyone = await self._repository.list_entitlements(actor.tenant_id)
        principals: dict[str, Principal] | None = None
        revoked: list[str] = []
        for cost_center in pending:
            grants = [
                grant
                for grant in everyone
                if grant.cost_center_id == cost_center.id
                and grant.revocation is None
                and grant.managed_by != "costCenterAutomatic"
                and (
                    grant.subject.kind != EntitlementSubjectKind.GROUP
                    if cost_center.is_general
                    else grant.subject.kind
                    in {EntitlementSubjectKind.USER, EntitlementSubjectKind.APPLICATION}
                )
            ]
            verified_groups: dict[str, list[str]] | None = recorded
            verification_failed = False
            if not cost_center.is_general:
                verified_groups = {}
                if principals is None:
                    principals = {
                        item.id: item
                        for item in await self._directory.list_principals(actor.tenant_id)
                    }
                cohort = {
                    grant.subject.id: principals[grant.subject.id]
                    for grant in grants
                    if grant.subject.id in principals
                    and any(
                        recheck.covers(grant.id, grant.subject.id)
                        for recheck in cost_center.pending_rechecks
                    )
                }
                if cohort and cost_center.verified_group_object_id is not None:
                    try:
                        members = await verified_cost_center_members(
                            cost_center, list(cohort.values()), self._directory_lookup
                        )
                        verified_groups = {
                            grant.id: (
                                [cost_center.verified_group_object_id]
                                if (principal := cohort.get(grant.subject.id)) is not None
                                and principal.object_id.casefold() in members
                                else []
                            )
                            for grant in grants
                        }
                    except DirectoryError:
                        verification_failed = True
            outcomes: dict[str, str] = {}
            left: dict[str, list[str]] = {}
            for recheck in cost_center.pending_rechecks:
                unchecked: list[str] = []
                for grant in grants:
                    if not recheck.covers(grant.id, grant.subject.id):
                        continue
                    if grant.id not in outcomes:
                        outcomes[grant.id] = (
                            "unchecked"
                            if verification_failed
                            else await self._recheck_grant(actor, grant, verified_groups)
                        )
                    if outcomes[grant.id] == "unchecked":
                        unchecked.append(grant.id)
                left[recheck.id] = unchecked
            revoked.extend(
                grant_id for grant_id, outcome in outcomes.items() if outcome == "revoked"
            )
            await self._settle_rechecks(
                actor,
                cost_center.id,
                left,
                verification_error=(
                    "Current complete Entra membership verification failed or returned "
                    "incomplete evidence. Retry Check grants again."
                    if verification_failed
                    else None
                ),
            )
        return revoked

    async def _recheck_grant(
        self, actor: Actor, grant: Entitlement, recorded: dict[str, list[str]] | None
    ) -> str:
        """``revoked``, ``kept``, or ``unchecked`` when its publication is busy."""

        try:
            result = await self._revoke_if_ineligible(
                actor,
                grant,
                group_principal_ids=None if recorded is None else recorded.get(grant.id, []),
            )
        except NotFoundError:
            return "kept"
        except (ConflictError, DirectoryError):
            return "unchecked"
        return "revoked" if result.revocation is not None else "kept"

    async def _settle_rechecks(
        self,
        actor: Actor,
        cost_center_id: str,
        left: dict[str, list[str]],
        *,
        verification_error: str | None = None,
    ) -> None:
        """Remove the rechecks that finished, and narrow the rest to the grants they have left.

        A recheck recorded while this ran stays for the next pass. If the cost center keeps
        changing meanwhile, the rechecks stay as they were: their grants stay out of applies, and
        a later pass settles them.
        """

        assert self._cost_centers is not None
        for _ in range(3):
            current = await self._cost_centers.get_cost_center(actor.tenant_id, cost_center_id)
            if current is None:
                return
            pending: list[PendingRecheck] = []
            for recheck in current.pending_rechecks:
                if recheck.id not in left:
                    pending.append(recheck)
                elif left[recheck.id]:
                    pending.append(
                        recheck.model_copy(
                            update={
                                "entitlement_ids": sorted(left[recheck.id]),
                                "last_checked_at": utc_now(),
                                "verification_error": verification_error,
                            }
                        )
                    )
            if pending == current.pending_rechecks:
                return
            try:
                await self._cost_centers.save_cost_center(
                    current.model_copy(
                        update={"pending_rechecks": pending, "updated_at": utc_now()}, deep=True
                    ),
                    self._audit(
                        actor,
                        "costCenter.rechecked",
                        "costCenter",
                        cost_center_id,
                        {
                            "finished": sorted(key for key, items in left.items() if not items),
                            "pending": [recheck.id for recheck in pending],
                        },
                    ),
                )
                return
            except ConflictError:
                continue
        logger.warning(
            "cost_center_recheck_unsettled",
            cost_center_id=cost_center_id,
            tenant_id=actor.tenant_id,
        )

    async def revoke_for_cost_center(
        self, actor: Actor, entitlement_ref: str, cost_center_id: str
    ) -> Entitlement:
        """Turn a grant off because its subject left its cost center.

        Saved as desired state under the grant's publication lock, like any grant change. The
        next apply of its model removes its access and deletes its key.
        """

        entitlement = await self.get_entitlement(actor, entitlement_ref)
        async with self._mutation(entitlement):
            current = await self._repository.get_entitlement(actor.tenant_id, entitlement_ref)
            if current is None:
                raise NotFoundError("Entitlement was not found", details={"id": entitlement_ref})
            if current.revocation is not None:
                return await self._decorate(current)
            saved = await self._write_revocation(actor, current, cost_center_id)
        return await self._decorate(saved)

    async def _write_revocation(
        self, actor: Actor, current: Entitlement, cost_center_id: str
    ) -> Entitlement:
        """Turn the grant off and record why. The caller holds its publication's lock."""

        saved = await self._repository.save_entitlement(
            current.model_copy(
                update={
                    "enabled": False,
                    "revocation": GrantRevocation(
                        cost_center_id=cost_center_id, revoked_by=actor.object_id
                    ),
                    "updated_at": utc_now(),
                    "runtime": None,
                }
            ),
            self._audit(
                actor,
                "entitlement.revoked",
                "entitlement",
                current.id,
                {"reason": "costCenterMembership", "costCenterId": cost_center_id},
            ),
        )
        logger.warning(
            "entitlement_revoked_for_cost_center",
            entitlement_id=current.id,
            cost_center_id=cost_center_id,
            tenant_id=actor.tenant_id,
        )
        return saved

    async def delete_entitlement(self, actor: Actor, entitlement_ref: str) -> None:
        entitlement = await self.get_entitlement(actor, entitlement_ref)
        if entitlement.managed_by == "costCenterAutomatic":
            raise ConflictError("Managed Automatic grants are retained for reviewed gateway apply.")
        async with self._mutation(entitlement):
            entitlement = await self.get_entitlement(actor, entitlement_ref)
            publication = await entitlement_publication(self._gateways, entitlement)
            if publication and managed_grant_needs_retention(publication, entitlement.id):
                raise ConflictError(
                    "This grant still has managed or uncertain runtime access. Disable and apply "
                    "it to revoke access; retain the disabled grant until its publication is "
                    "unpublished so its subscription is not orphaned.",
                    details={"publicationId": publication.id},
                )
            mcp_publication = await entitlement_mcp_publication(self._gateways, entitlement)
            if mcp_publication and mcp_grant_needs_retention(mcp_publication, entitlement.id):
                raise ConflictError(
                    "This MCP grant is still applied or its runtime state is uncertain. Disable "
                    "the grant and apply the MCP server's access before deleting it.",
                    details={"publicationId": mcp_publication.id},
                )
            model_pool = await entitlement_model_pool(self._gateways, entitlement)
            if model_pool and pool_grant_needs_retention(model_pool, entitlement.id):
                raise ConflictError(
                    "This pool model grant is still applied or its runtime state is uncertain. "
                    "Disable the grant and apply the pool before deleting it.",
                    details={"modelPoolId": model_pool.id},
                )
            await self._repository.delete_entitlement(
                entitlement,
                self._audit(actor, "entitlement.deleted", "entitlement", entitlement_ref),
            )

    # ------------------------------------------------------------------ resolution

    async def resolve_for_object_id(
        self,
        actor: Actor,
        object_id: str,
        *,
        group_object_ids: frozenset[str] | None = None,
        include_disabled: bool = False,
        records: GovernedRecords | None = None,
    ) -> list[ResolvedEntitlement]:
        """Effective access for an Entra object ID: one grant per resource.

        A principal MOSAIC has never seen has no grants of their own, which is an empty list rather
        than an error: the portal renders that as "nothing has been granted to you yet". They can
        still reach grants made to the security groups in ``group_object_ids``. Disabled grants
        are left out unless ``include_disabled`` is set, as :meth:`resolve_for_principal` explains.
        """

        principal = await self._directory.find_principal_by_object_id(actor.tenant_id, object_id)
        if principal:
            return await self.resolve_for_principal(
                actor,
                principal.id,
                group_object_ids=group_object_ids,
                only_effective=True,
                include_disabled=include_disabled,
                records=records,
            )
        if not group_object_ids:
            return []
        groups = {
            item.id: item
            for item in await self._directory.list_principals(actor.tenant_id)
            if item.kind == PrincipalKind.SECURITY_GROUP
            and item.object_id.casefold() in group_object_ids
        }
        book = await self.cost_center_book(actor.tenant_id)
        winners: dict[tuple[str, str, str, str], ResolvedEntitlement] = {}
        for entitlement in await self._repository.list_entitlements(actor.tenant_id):
            if (
                entitlement.subject.kind != EntitlementSubjectKind.SECURITY_GROUP
                or entitlement.subject.id not in groups
                or not (entitlement.enabled or include_disabled)
            ):
                continue
            center = book.get(entitlement.cost_center_id)
            if center is None or (
                not center.is_general
                and cost_center_intent(entitlement, groups[entitlement.subject.id], book) is None
            ):
                continue
            item = ResolvedEntitlement(
                entitlement=await self._decorate(entitlement, book),
                via=GrantPath.SECURITY_GROUP,
                via_group_id=groups[entitlement.subject.id].id,
                via_group_name=_principal_label(groups[entitlement.subject.id]),
                effective=entitlement.enabled,
            )
            key = _grant_key(entitlement)
            current = winners.get(key)
            if current is None or _outranks(item, current):
                winners[key] = item
        return await self._with_resource_summaries(
            actor, sorted(winners.values(), key=lambda item: item.entitlement.id), records, book
        )

    async def resolve_for_principal(
        self,
        actor: Actor,
        principal_id: str,
        *,
        group_object_ids: frozenset[str] | None = None,
        only_effective: bool = False,
        include_disabled: bool = False,
        records: GovernedRecords | None = None,
    ) -> list[ResolvedEntitlement]:
        """Every grant that reaches a principal, each marked with whether it decides their access.

        A grant reaches a principal directly, through a MOSAIC group they belong to, or through a
        security group they belong to. One grant per resource and cost center is effective: a
        direct grant wins, then a security-group grant over a MOSAIC group grant, then the most
        generous of several security-group grants. The others are marked with the grant that
        shadows them. Grants under different cost centers don't compete: the caller picks one with
        the cost-center header.

        ``only_effective`` keeps just the grant that decides each resource. Disabled grants never
        decide access; with ``include_disabled`` a resource that only disabled grants cover keeps
        one of them, not effective, so a report can show that the grant exists but is off.
        """

        principal = await self._directory.get_principal(actor.tenant_id, principal_id)
        if principal is None:
            raise NotFoundError("Principal was not found", details={"id": principal_id})
        book = await self.cost_center_book(actor.tenant_id)
        reached: list[ResolvedEntitlement] = []
        for entitlement in await self._repository.list_entitlements(
            actor.tenant_id, subject_id=principal_id
        ):
            if entitlement.subject.kind == subject_kind_for(principal.kind):
                reached.append(
                    ResolvedEntitlement(
                        entitlement=await self._decorate(entitlement, book),
                        via=GrantPath.DIRECT,
                    )
                )

        memberships = await self._directory.list_memberships(
            actor.tenant_id, principal_id=principal_id
        )
        for membership in memberships:
            group = await self._directory.get_group(actor.tenant_id, membership.group_id)
            for entitlement in await self._repository.list_entitlements(
                actor.tenant_id, subject_id=membership.group_id
            ):
                if entitlement.subject.kind != "group":
                    continue
                if not entitlement.enabled and not include_disabled:
                    continue
                reached.append(
                    ResolvedEntitlement(
                        entitlement=entitlement,
                        via=GrantPath.GROUP,
                        via_group_id=membership.group_id,
                        via_group_name=group.name if group else None,
                    )
                )
        security_group_principals = [
            item
            for item in await self._directory.list_principals(actor.tenant_id)
            if item.kind == PrincipalKind.SECURITY_GROUP
        ]
        security_groups_by_principal_id = {item.id: item for item in security_group_principals}
        group_grants = [
            item
            for item in await self._repository.list_entitlements(actor.tenant_id)
            if item.subject.kind == EntitlementSubjectKind.SECURITY_GROUP
            and item.subject.id in security_groups_by_principal_id
        ]
        if principal.kind != PrincipalKind.SECURITY_GROUP:
            matched_group_object_ids = group_object_ids
            if matched_group_object_ids is None and group_grants:
                if self._directory_lookup is None:
                    logger.warning(
                        "security_group_resolution_skipped",
                        tenant_id=actor.tenant_id,
                        principal_id=principal_id,
                        reason="directory_lookup_not_configured",
                    )
                    matched_group_object_ids = frozenset()
                else:
                    try:
                        matched_group_object_ids = frozenset(
                            object_id.casefold()
                            for object_id in await self._directory_lookup.member_groups(
                                principal.object_id,
                                [
                                    security_groups_by_principal_id[
                                        entitlement.subject.id
                                    ].object_id
                                    for entitlement in group_grants
                                ],
                            )
                        )
                    except DirectoryError as error:
                        logger.warning(
                            "security_group_resolution_failed",
                            tenant_id=actor.tenant_id,
                            principal_id=principal_id,
                            error_code=error.code,
                        )
                        matched_group_object_ids = frozenset()
            matched_group_object_ids = matched_group_object_ids or frozenset()
            for entitlement in group_grants:
                security_group = security_groups_by_principal_id[entitlement.subject.id]
                if security_group.object_id.casefold() not in matched_group_object_ids:
                    continue
                reached.append(
                    ResolvedEntitlement(
                        entitlement=await self._decorate(entitlement, book),
                        via=GrantPath.SECURITY_GROUP,
                        via_group_id=security_group.id,
                        via_group_name=_principal_label(security_group),
                    )
                )

        winners: dict[tuple[str, str, str, str], ResolvedEntitlement] = {}
        for item in reached:
            if not item.entitlement.enabled and not include_disabled:
                continue
            center = book.get(item.entitlement.cost_center_id)
            if center is None:
                continue
            if not center.is_general:
                subject_principal = (
                    security_groups_by_principal_id.get(item.entitlement.subject.id)
                    if item.via == GrantPath.SECURITY_GROUP
                    else principal
                )
                if cost_center_intent(item.entitlement, subject_principal, book) is None:
                    continue
                if group_object_ids is not None and not may_charge(
                    center,
                    principal=principal,
                    settings=book.settings,
                    group_object_ids=group_object_ids,
                ):
                    continue
            key = _grant_key(item.entitlement)
            current = winners.get(key)
            if current is None or _outranks(item, current):
                winners[key] = item

        resolved: list[ResolvedEntitlement] = []
        for item in reached:
            winner = winners.get(_grant_key(item.entitlement))
            decides = winner is not None and winner.entitlement.id == item.entitlement.id
            if only_effective and not decides:
                continue
            effective = item.entitlement.enabled and decides
            resolved.append(
                item.model_copy(
                    update={
                        "effective": effective,
                        "shadowed_by": None
                        if effective or not item.entitlement.enabled or winner is None
                        else winner.entitlement.id,
                    }
                )
            )
        return await self._with_resource_summaries(
            actor, sorted(resolved, key=lambda item: item.entitlement.id), records, book
        )

    async def _with_resource_summaries(
        self,
        actor: Actor,
        items: list[ResolvedEntitlement],
        records: GovernedRecords | None,
        book: CostCenterBook | None = None,
    ) -> list[ResolvedEntitlement]:
        summaries = await self.resource_summaries(
            actor.tenant_id,
            [item.entitlement.resource for item in items],
            visible=True,
            records=records,
        )
        if book is None and items:
            book = await self.cost_center_book(actor.tenant_id)
        return [
            item.model_copy(
                update={
                    "resource_summary": summaries[index],
                    "cost_center": book.ref(item.entitlement.cost_center_id) if book else None,
                }
            )
            for index, item in enumerate(items)
        ]

    async def list_overlaps(
        self, actor: Actor, resource_id: str | None = None
    ) -> GrantOverlapReport:
        from mosaic_api.services.overlaps import GrantOverlapService

        return await GrantOverlapService(
            self._repository,
            directory_repository=self._directory,
            gateway_repository=self._gateways,
            directory_lookup=self._directory_lookup,
        ).list_overlaps(actor, resource_id=resource_id)

    # ------------------------------------------------------------------ access requests

    async def list_access_requests(
        self,
        actor: Actor,
        *,
        requester_object_id: str | None = None,
        state: str | None = None,
    ) -> list[AccessRequest]:
        try:
            return await self._repository.list_access_requests(
                actor.tenant_id, requester_object_id=requester_object_id, state=state
            )
        except SchemaValidationError:
            raise ConflictError(
                "Recorded request evidence is unavailable. Contact an administrator; "
                "the current form cannot replace historical answers.",
                details={"reason": "requestEvidenceUnavailable"},
            ) from None

    async def list_access_request_items(
        self,
        actor: Actor,
        *,
        requester_object_id: str | None = None,
        state: str | None = None,
    ) -> list[AdminAccessRequestListItem]:
        requests = await self.list_access_requests(
            actor, requester_object_id=requester_object_id, state=state
        )
        return await self._access_request_items(actor, requests)

    async def _access_request_items(
        self, actor: Actor, requests: list[AccessRequest],
    ) -> list[AdminAccessRequestListItem]:
        summaries = await self.resource_summaries(
            actor.tenant_id,
            [item.resource for item in requests],
            snapshots=[item.resource_snapshot for item in requests],
            requested_environments=[item.requested_environment for item in requests],
        )
        book = await self.cost_center_book(actor.tenant_id) if requests else None
        return [
            AdminAccessRequestListItem.model_validate(
                {
                    **item.model_dump(by_alias=False),
                    "resource_summary": summaries[index],
                    "cost_center": book.ref(item.cost_center_id) if book else None,
                    "request_form_summary": form_summary(item.request_form),
                    # Like the answers, the options a policy accepted are read one at a time.
                    "approval_provenance": {
                        key: value
                        for key, value in item.approval_provenance.items()
                        if key != "answerEvidence"
                    }
                    if item.approval_provenance
                    else None,
                }
            )
            for index, item in enumerate(requests)
        ]

    async def access_request_detail(
        self, actor: Actor, request_id: str,
    ) -> AdminAccessRequestDetail:
        record = await self.get_access_request(actor, request_id)
        item = (await self._access_request_items(actor, [record]))[0]
        return AdminAccessRequestDetail(
            **{
                **item.model_dump(by_alias=False),
                "approval_provenance": record.approval_provenance,
            },
            recorded_form=snapshot_view(record.request_form),
        )

    async def publish_request_form(
        self, actor: Actor, payload: RequestFormPublishInput,
    ) -> RequestFormConfiguration:
        catalog = (
            await self._environments.get_environment_catalog(actor.tenant_id)
            if self._environments else None
        ) or EnvironmentCatalog.new(actor.tenant_id)
        known = {item.key for item in catalog.environments} | {"unclassified"}
        for question in payload.definition.questions:
            if set(question.scope.environments) - known:
                raise ValidationError(
                    "Choose existing environments for every question.",
                    details={"reason": "invalidRequestFormScope", "questionId": question.id},
                )
            for resource in question.scope.resources:
                await self._describe_resource(actor, resource)
        return await self.request_forms.publish(actor, payload)

    async def preview_request_form(
        self, actor: Actor, payload: RequestFormPreviewInput,
    ) -> RequestFormResolution:
        await self._describe_resource(actor, payload.resource)
        summary = await self.resource_summary(actor.tenant_id, payload.resource)
        return resolve_form(payload.definition, 0, payload.resource, summary.environment, "")

    async def resolve_request_form(
        self, actor: Actor, context: RequestFormContextInput,
    ) -> RequestFormResolution:
        summary = await self._catalog_request_summary(actor, context.resource)
        _, _, center, _ = await self._request_eligibility(
            actor, context.resource, context.cost_center_id
        )
        head, config = await self.request_forms.current(actor.tenant_id)
        return resolve_form(
            config.definition, head.revision, context.resource, summary.environment, center.id
        )

    async def caller_group_principal_ids(self, actor: Actor) -> list[str]:
        """The security groups MOSAIC records that the caller's own token says they're in."""

        if not actor.group_ids or actor.groups_overage:
            return []
        return [
            item.id
            for item in await self._directory.list_principals(actor.tenant_id)
            if item.kind == PrincipalKind.SECURITY_GROUP
            and item.object_id.casefold() in actor.group_ids
        ]

    async def get_access_request(
        self, actor: Actor, request_id: str, *, requester_object_id: str | None = None,
    ) -> AccessRequest:
        try:
            access_request = (
                await self._repository.get_access_request(
                    actor.tenant_id, request_id, requester_object_id=requester_object_id
                )
                if requester_object_id is not None
                else await self._repository.get_access_request(actor.tenant_id, request_id)
            )
        except SchemaValidationError:
            raise ConflictError(
                "Recorded request evidence is unavailable. Contact an administrator; "
                "do not approve using an empty or current form.",
                details={"reason": "requestEvidenceUnavailable"},
            ) from None
        if not access_request:
            raise NotFoundError("Access request was not found", details={"id": request_id})
        return access_request

    async def _request_eligibility(
        self,
        actor: Actor,
        resource: EntitlementResource,
        selected_cost_center_id: str | None,
    ) -> tuple[Principal | None, CostCenterBook, CostCenter, list[str]]:
        principal = await self._directory.find_principal_by_object_id(
            actor.tenant_id, actor.object_id
        )
        book = await self.cost_center_book(actor.tenant_id)
        cost_center_id = selected_cost_center_id or book.default_for(principal)
        cost_center = book.get(cost_center_id)
        groups = await self.caller_group_principal_ids(actor)
        if cost_center is not None:
            await self._require_resource_access(
                actor, cost_center, resource, request_only=True
            )
            if not cost_center.is_general and actor.groups_overage:
                raise ValidationError(
                    "This token has group overage and cannot prove cost-center membership.",
                    details={"reason": "groupClaimsOverage"},
                )
            if (
                not cost_center.is_general
                and await self._catalog_visible_resource(actor.tenant_id, resource) is None
            ):
                raise NotFoundError("That resource isn't in your catalog.")
        # Only the caller's own token decides which groups they're in, so a person can name only
        # a cost center they may charge.
        if cost_center is None or not may_charge(
            cost_center,
            principal=principal,
            settings=book.settings,
            group_principal_ids=groups,
            group_object_ids=() if actor.groups_overage else actor.group_ids,
        ):
            raise ValidationError(
                "You can't charge that cost center. Choose one of yours.",
                details={"reason": "notACostCenterMember", "costCenterId": cost_center_id},
            )
        return principal, book, cost_center, groups

    async def create_access_request(
        self,
        actor: Actor,
        request: AccessRequestCreate,
        *,
        summary: ResourceSummary | None = None,
    ) -> AccessRequest:
        catalog_request = summary is not None
        descriptor = await self._describe_resource(actor, request.resource)
        if summary is None:
            summary = await self.resource_summary(actor.tenant_id, request.resource)
        principal, book, cost_center, groups = await self._request_eligibility(
            actor, request.resource, request.cost_center_id
        )
        if principal is not None:
            existing = await self._repository.get_entitlement(
                actor.tenant_id,
                entitlement_id(
                    actor.tenant_id, _subject_for(principal), request.resource, cost_center.id
                ),
            )
            if existing is not None and existing.enabled:
                raise ConflictError(
                    f"You already have access to this under {cost_center.name}.",
                    details={"reason": "alreadyGranted", "costCenterId": cost_center.id},
                )
        record = AccessRequest(
            id=deterministic_id(
                "accessRequest",
                actor.tenant_id,
                actor.object_id,
                descriptor.id,
                cost_center.id,
                utc_now().isoformat(),
            ),
            tenant_id=actor.tenant_id,
            requester_object_id=actor.object_id,
            requester_principal_id=principal.id if principal else None,
            requester_name=actor.name,
            requester_username=actor.username,
            resource=request.resource,
            cost_center_id=cost_center.id,
            cost_center_group_ids=(
                sorted(set(groups) & cost_center.member_ids()) if cost_center.is_general else []
            ),
            justification=request.justification,
            requested_environment=summary.environment,
            resource_snapshot=self._snapshot_from_summary(summary),
        )
        for attempt in range(8):
            head, config = await self.request_forms.current(actor.tenant_id)
            if attempt:
                principal, book, cost_center, groups = await self._request_eligibility(
                    actor, request.resource, request.cost_center_id
                )
            open_requests = [
                item for item in await self.list_access_requests(
                    actor, requester_object_id=actor.object_id, state="pending"
                )
                if _resource_key(item.resource) == _resource_key(request.resource)
                and (item.cost_center_id or book.default_for(principal)) == cost_center.id
            ]
            if open_requests:
                raise ConflictError(
                    "You already have an open request for this resource under this cost center",
                    details={"id": open_requests[0].id, "costCenterId": cost_center.id},
                )
            fresh = (
                await self._catalog_request_summary(actor, request.resource)
                if catalog_request else
                await self.resource_summary(actor.tenant_id, request.resource)
            )
            resolution = resolve_form(
                config.definition, head.revision, request.resource,
                fresh.environment, cost_center.id,
            )
            snapshot = validate_submission(
                resolution, request.request_form, schema_hash=form_hash(config.definition),
                resource=request.resource, environment=fresh.environment,
                cost_center_id=cost_center.id,
            )
            record = AccessRequest.model_validate({
                **record.model_dump(by_alias=False),
                "request_form": snapshot,
                "requested_environment": fresh.environment,
                "resource_snapshot": self._snapshot_from_summary(fresh),
                "cost_center_id": cost_center.id,
                "requester_principal_id": principal.id if principal else None,
                "cost_center_group_ids": (
                    sorted(set(groups) & cost_center.member_ids()) if cost_center.is_general else []
                ),
            })
            try:
                return await self._repository.create_access_request(
                    record,
                    self._audit(
                        actor, "accessRequest.created", "accessRequest", record.id,
                        {
                            "requestedEnvironment": record.requested_environment,
                            "costCenterId": cost_center.id,
                            **({"requestFormRevision": snapshot.revision} if snapshot else {}),
                        },
                    ),
                    form_guard=head,
                    review_events=review_needed_events(
                        record,
                        cost_center.ref(),
                        await active_contact_ids(
                            self._repository, cost_center, excluding=actor.object_id
                        ),
                    ),
                )
            except ConflictError as error:
                if error.details.get("reason") != "requestFormWriteConflict":
                    raise
                if attempt == 7:
                    raise ConflictError(
                        "Concurrent updates prevented saving this request. Nothing was saved; "
                        "retry the request shortly.",
                        details={"reason": "requestFormWriteConflict"},
                    ) from error
                await sleep(uniform(0, min(0.4, 0.025 * 2**attempt)))
        raise AssertionError("The bounded request-form write did not return")

    async def create_catalog_access_request(
        self, actor: Actor, request: AccessRequestCreate
    ) -> AccessRequest:
        summary = await self._catalog_request_summary(actor, request.resource)
        return await self.create_access_request(actor, request, summary=summary)

    async def _catalog_request_summary(
        self, actor: Actor, resource: EntitlementResource,
    ) -> ResourceSummary:
        # Only what the caller's catalog shows may be requested, and a private, unknown, product,
        # or deployment resource all get the same answer, so a guessed ID confirms nothing.
        summary = await self._catalog_visible_resource(actor.tenant_id, resource)
        if summary is None:
            raise NotFoundError("That resource isn't in your catalog.")
        # A discoverable model or MCP server whose API isn't in API Management right now: the
        # catalog leaves it out, and a request made from a page loaded earlier gets the reason.
        if not summary.available:
            raise ConflictError(
                f"{summary.display_name or 'This resource'} isn't published right now, so MOSAIC "
                "can't take access requests for it. Try again once an administrator publishes it.",
                details={
                    "reason": "notPublished",
                    "resourceKind": str(resource.kind),
                    "resourceId": resource.id,
                },
            )
        return summary

    async def decide_access_request(
        self,
        actor: Actor,
        request_id: str,
        *,
        state: AccessRequestState,
        note: str | None = None,
        center_guard: CostCenter | None = None,
        reviewed_etag: str | None = None,
    ) -> AccessRequest:
        """Close a pending request without granting anything: deny or withdraw it.

        Approval goes through :meth:`approve_access_request` instead. That is the only path that
        writes the grant together with the decision, so an approved request cannot exist
        without its grant.
        """

        if state not in {AccessRequestState.DENIED, AccessRequestState.WITHDRAWN}:
            raise ValueError("Only a denial or withdrawal closes a request without a grant")
        access_request = await self.get_access_request(actor, request_id)
        if center_guard is not None and access_request.etag != reviewed_etag:
            raise ConflictError("The access request changed; reload the approval")
        if access_request.state != AccessRequestState.PENDING:
            raise ConflictError(
                f"This request was already {access_request.state}",
                details={"id": request_id, "state": str(access_request.state)},
            )
        updated = AccessRequest.model_validate(
            {
                **access_request.model_dump(by_alias=False),
                "state": state,
                "decided_by_object_id": actor.object_id,
                "decided_at": utc_now(),
                "decision_note": note,
                "etag": access_request.etag,
                "updated_at": utc_now(),
            }
        )
        audit = self._audit(
            actor, f"accessRequest.{state}", "accessRequest", request_id,
            delegated_audit(center_guard, actor.object_id, note) if center_guard else None,
        )
        if center_guard is not None:
            return await self._repository.save_access_request(
                updated, audit, center_guard=center_guard,
            )
        return await self._repository.save_access_request(updated, audit)

    async def approve_access_request(
        self,
        actor: Actor,
        request_id: str,
        approval: AccessRequestApproval,
        *,
        expected_context: ApprovalContextRevision | None = None,
        provenance: ApprovalDecisionProvenance | None = None,
        decision_guard: Callable[[], Awaitable[ApprovalPolicy | None]] | None = None,
        center_guard: CostCenter | None = None,
    ) -> AccessRequest:
        """Approve a pending request by creating the requester's grant and linking it.

        The grant is desired state. API Management is unchanged until its model plan is reviewed
        and applied. The grant and the decision are written in one atomic repository call, so
        neither exists without the other. A requester MOSAIC has never registered becomes a
        ``user`` principal first. That registration is idempotent and grants nothing on its
        own, so it is safe to leave in place if the approval then fails.

        Approving an already approved request returns it unchanged. That makes a retry after an
        ambiguous failure safe, and the first decision's limits stand.
        """

        access_request = await self.get_access_request(actor, request_id)
        if _approved_with_grant(access_request):
            return access_request
        self._require_pending(access_request)
        require_policy_answer_evidence(access_request, provenance)
        if expected_context:
            await self.require_approval_context(actor, request_id, expected_context)
        descriptor = await self._describe_resource(actor, access_request.resource)
        await self._require_environment_confirmation(actor, access_request, approval)

        principal = await self._requester_principal(actor, access_request.requester_object_id)
        book = await self.cost_center_book(actor.tenant_id)
        cost_center = self._require_cost_center(
            book,
            approval.cost_center_id or access_request.cost_center_id or book.default_for(principal),
        )
        await self._require_resource_access(
            actor, cost_center, access_request.resource, request_only=True
        )
        if principal is not None:
            existing = await self._repository.get_entitlement(
                actor.tenant_id,
                entitlement_id(
                    actor.tenant_id,
                    _subject_for(principal),
                    access_request.resource,
                    cost_center.id,
                ),
            )
            if existing is not None:
                raise _existing_grant_conflict(existing)
        await self.require_resource_limit_policies(
            actor, access_request.resource,
            await self._intent_limit_policies(
                actor.tenant_id, access_request.resource, approval.enforcement, cost_center
            ),
        )
        principal_created = principal is None
        if principal is None:
            principal = await self._register_requester(
                actor,
                access_request.requester_object_id,
                label=access_request.requester_name or access_request.requester_username,
            )

        # The requester's token showed which of the cost center's groups they were in when they
        # asked. Without Microsoft Graph to check again, that's the only evidence there is, and it
        # counts only for the cost center they chose and only while it still lists those groups.
        trusted_groups = (
            sorted(set(access_request.cost_center_group_ids) & cost_center.member_ids())
            if cost_center.is_general
            and self._directory_lookup is None
            and cost_center.id == access_request.cost_center_id
            else None
        )
        subject = _subject_for(principal)
        entitlement = await self._prepare_entitlement(
            actor,
            EntitlementCreate(
                subject=subject,
                resource=access_request.resource,
                cost_center_id=cost_center.id,
                enforcement=approval.enforcement,
            ),
            descriptor,
            book=book,
            group_principal_ids=trusted_groups,
        )
        decided_at = utc_now()
        inherited_limits = cost_center.limit_for(access_request.resource)
        decision_provenance = (
            provenance or ApprovalDecisionProvenance(actor_object_id=actor.object_id)
        ).model_copy(
            update={
                "effective_cost_center_id": cost_center.id,
                "effective_enforcement": approval.enforcement
                or (
                    inherited_limits.person.enforcement()
                    if inherited_limits and inherited_limits.person
                    else None
                ),
            }
        )
        approved = AccessRequest.model_validate(
            {
                **access_request.model_dump(by_alias=False),
                "state": AccessRequestState.APPROVED,
                "requester_principal_id": principal.id,
                "decided_by_object_id": actor.object_id,
                "decided_at": decided_at,
                "decision_note": approval.note,
                "granted_entitlement_id": entitlement.id,
                "etag": access_request.etag,
                "updated_at": decided_at,
                "approval_provenance": decision_provenance.model_dump(mode="json", by_alias=True),
            }
        )
        audit_events = [
            self._audit(
                actor,
                "entitlement.created",
                "entitlement",
                entitlement.id,
                {"accessRequestId": request_id, "costCenterId": entitlement.cost_center_id},
            ),
            self._audit(
                actor,
                "accessRequest.approved",
                "accessRequest",
                request_id,
                {
                    "grantedEntitlementId": entitlement.id,
                    "principalId": principal.id,
                    "principalCreated": principal_created,
                    "costCenterId": entitlement.cost_center_id,
                    "requestedCostCenterId": access_request.cost_center_id,
                    "approvalProvenance": audit_provenance(decision_provenance),
                    **(
                        delegated_audit(center_guard, actor.object_id, approval.note)
                        if center_guard else {}
                    ),
                },
            ),
        ]
        written = False
        try:
            async with self._mutation(entitlement):
                # Re-read eligibility and environment while coordinated with publish/apply.
                await self._require_environment_confirmation(actor, access_request, approval)
                fresh_book = await self.cost_center_book(actor.tenant_id)
                await self._require_resource_access(
                    actor,
                    self._require_cost_center(fresh_book, cost_center.id),
                    access_request.resource,
                    request_only=True,
                )
                await self._require_may_charge(
                    actor,
                    subject,
                    self._require_cost_center(fresh_book, cost_center.id),
                    fresh_book,
                    group_principal_ids=trusted_groups,
                )
                await self._validate_subject(actor, subject)
                if expected_context:
                    await self.require_approval_context(actor, request_id, expected_context)
                policy_guard = await decision_guard() if decision_guard else None
                if policy_guard:
                    saved = await cast(
                        AccessRequestEventRepository, self._repository
                    ).approve_access_request_with_events(
                        approved,
                        entitlement,
                        audit_events,
                        [
                            access_request_event(
                                approved,
                                origin="approval-policies",
                                correlation_id=provenance.batch_id if provenance else None,
                            )
                        ],
                        provenance=decision_provenance,
                        policy_guard=policy_guard,
                    )
                elif center_guard is not None:
                    saved = await self._repository.approve_access_request(
                        approved, entitlement, audit_events, center_guard=center_guard,
                    )
                else:
                    saved = await self._repository.approve_access_request(
                        approved, entitlement, audit_events
                    )
                written = True
                granted = await self._repository.get_entitlement(actor.tenant_id, entitlement.id)
                if granted is not None:
                    await self._revoke_held_if_ineligible(
                        actor, granted, group_principal_ids=trusted_groups
                    )
        except ConflictError:
            if written:
                raise
            # Nothing was written. Work out why, so a concurrent approval converges on its
            # result instead of failing, and any other conflict is reported precisely.
            current = await self.get_access_request(actor, request_id)
            if _approved_with_grant(current):
                return current
            self._require_pending(current)
            existing = await self._repository.get_entitlement(actor.tenant_id, entitlement.id)
            if existing is not None:
                raise _existing_grant_conflict(existing) from None
            raise
        logger.info(
            "access_request_approved",
            access_request_id=request_id,
            entitlement_id=entitlement.id,
            principal_id=principal.id,
            principal_created=principal_created,
            resource_kind=str(access_request.resource.kind),
            limited=approval.enforcement is not None,
            tenant_id=actor.tenant_id,
        )
        return saved

    async def require_approval_context(
        self, actor: Actor, request_id: str, expected: ApprovalContextRevision
    ) -> None:
        current = await self.preview_access_request(actor, request_id)
        if current.revision.context_revision != expected.context_revision:
            raise ConflictError(
                "The request or its approval context changed. Preview it again before approving.",
                details={"reason": "approvalContextChanged", "id": request_id},
            )

    async def preview_access_request(
        self,
        actor: Actor,
        request_id: str,
        approval: AccessRequestApproval | None = None,
        *,
        automation: bool = False,
        answers_checked: bool = False,
    ) -> ApprovalPreview:
        approval = approval or AccessRequestApproval()
        request = await self.get_access_request(actor, request_id)
        summary = await self.resource_summary(actor.tenant_id, request.resource)
        book = await self.cost_center_book(actor.tenant_id)
        principal = await self._requester_principal(actor, request.requester_object_id)
        center_id = approval.cost_center_id or request.cost_center_id or book.default_for(principal)
        center = book.get(center_id)
        catalog = (
            await self._environments.get_environment_catalog(actor.tenant_id)
            if self._environments
            else None
        ) or EnvironmentCatalog.new(actor.tenant_id)
        definition = next(
            (item for item in catalog.environments if item.key == summary.environment), None
        )
        probe = Entitlement(
            id="preview",
            tenant_id=actor.tenant_id,
            resource=request.resource,
            subject=EntitlementSubject(kind="user", id=principal.id if principal else "preview"),
            cost_center_id=center_id,
        )
        publication = await entitlement_publication(self._gateways, probe)
        mcp_publication = await entitlement_mcp_publication(self._gateways, probe)
        pool = await entitlement_model_pool(self._gateways, probe)
        target = publication or mcp_publication or pool
        locked = bool(
            target and await self._gateways.get_publication_lock(actor.tenant_id, target.id)
        )
        if request.resource.kind == "modelApi":
            resource: Any = await self._gateways.get_model_api(actor.tenant_id, request.resource.id)
        elif request.resource.kind == "mcpServer":
            resource = await self._gateways.get_mcp_server(actor.tenant_id, request.resource.id)
        else:
            resource = pool or summary
        material: dict[str, Any] = {
            "request": request.model_dump(mode="json"),
            "resource": resource.model_dump(mode="json") if resource else None,
            "target": target.model_dump(mode="json") if target else None,
            "summary": summary.model_dump(mode="json"),
            "centers": [value.model_dump(mode="json") for _, value in sorted(book.by_id.items())],
            "settings": book.settings.model_dump(mode="json") if book.settings else None,
            "environment": catalog.model_dump(mode="json"),
            "requesterDefaultCostCenterId": book.default_for(principal),
        }
        # Newly synthesised defaults have timestamps; only authored facts enter the fingerprint.
        for value in [material["environment"], *material["centers"]]:
            if isinstance(value, dict):
                value.pop("createdAt", None)
                value.pop("updatedAt", None)
        revision = ApprovalContextRevision(
            context_revision=hashlib.sha256(
                json.dumps(material, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest(),
            request_etag=request.etag,
            resource_etag=getattr(resource, "etag", None),
            cost_center_etag=center.etag if center else None,
            environment_revision=catalog.etag,
            eligibility_checked_at=utc_now(),
        )
        blockers: list[ApprovalBlocker] = []

        def block(code: str, message: str) -> None:
            blockers.append(
                ApprovalBlocker(
                    code=code, message=message, next_action="Review this request individually."
                )
            )

        if request.state != AccessRequestState.PENDING:
            block("requestFinal", f"This request is {request.state}.")
        if automation and request.request_form is not None and not answers_checked:
            block(
                MANUAL_FORM_REVIEW,
                "This request has recorded answers that this policy does not check.",
            )
        if not summary.available:
            block("resourceUnavailable", "The requested resource is not currently available.")
        if locked:
            block("mutationLocked", "An apply or another resource mutation is in progress.")
        if summary.environment != request.requested_environment:
            block(
                "environmentChanged",
                "The resource moved environments; manual confirmation is required.",
            )
        existing = None
        if center is None:
            block("costCenterMissing", "The selected cost center no longer exists.")
        else:
            groups: list[str] = []
            try:
                await self._require_resource_access(
                    actor, center, request.resource, request_only=True
                )
            except ValidationError as error:
                block(str(error.details.get("reason", "resourceUnavailable")), str(error))
            direct = may_charge(center, principal=principal, settings=book.settings)
            if not direct:
                candidate = principal or Principal(
                    id="preview",
                    tenant_id=actor.tenant_id,
                    object_id=request.requester_object_id,
                    kind=PrincipalKind.USER,
                )
                if not center.is_general or (principal and self._directory_lookup):
                    try:
                        groups = await self._group_principal_ids(actor, candidate, center)
                    except DirectoryError:
                        block(
                            "eligibilityUnverified",
                            "Fresh complete directory membership evidence is unavailable.",
                        )
                elif not automation and center.id == request.cost_center_id:
                    groups = request.cost_center_group_ids
                elif automation:
                    block(
                        "eligibilityUnverified",
                        "Fresh directory membership evidence is unavailable.",
                    )
            if not may_charge(
                center,
                principal=principal,
                settings=book.settings,
                group_principal_ids=groups,
                group_object_ids=groups,
            ):
                block(
                    "notACostCenterMember", "The requester cannot charge the selected cost center."
                )
            if principal:
                existing = await self._repository.get_entitlement(
                    actor.tenant_id,
                    entitlement_id(
                        actor.tenant_id, _subject_for(principal), request.resource, center.id
                    ),
                )
                if existing:
                    block("existingGrant", "A direct grant already exists under this cost center.")
        enforcement = approval.enforcement
        source = "explicit" if enforcement else "unrestricted"
        if enforcement is None and center:
            inherited = center.limit_for(request.resource)
            if inherited and inherited.person:
                enforcement = inherited.person.enforcement()
                source = "costCenter"
        if request.resource.kind == "mcpServer" and enforcement and enforcement.tokens:
            block("mcpTokenLimits", "MCP servers support call limits, not token limits.")
        if summary.available and center is not None:
            try:
                await self.require_resource_limit_policies(
                    actor, request.resource,
                    await self._intent_limit_policies(
                        actor.tenant_id, request.resource, approval.enforcement, center
                    ),
                )
            except ValidationError as error:
                if error.details.get("reason") != "gatewayPolicyLimitsRejected":
                    raise
                for detail in error.details["issues"]:
                    issue = PolicyCapabilityIssue.model_validate(detail)
                    blockers.append(ApprovalBlocker(
                        code="gatewayPolicyLimitsRejected",
                        message=f"{issue.field}: {issue.message}",
                        next_action="Review this request's limits and gateway support.",
                    ))
        return ApprovalPreview(
            request=request,
            resource_summary=summary,
            revision=revision,
            current_environment=summary.environment,
            production=definition.production if definition else None,
            effective_cost_center_id=center_id,
            effective_enforcement=enforcement,
            limits_source=cast(Any, source),
            existing_entitlement_id=existing.id if existing else None,
            mutation_locked=locked,
            blockers=blockers,
        )

    async def _require_environment_confirmation(
        self,
        actor: Actor,
        access_request: AccessRequest,
        approval: AccessRequestApproval,
    ) -> None:
        summary = await self.resource_summary(actor.tenant_id, access_request.resource)
        current_environment = summary.environment
        requested_environment = access_request.requested_environment
        confirmed = approval.confirmed_environment
        if confirmed is not None and confirmed != _environment_confirmation_value(
            current_environment
        ):
            raise ConflictError(
                "The resource's environment changed. Confirm the current environment to approve.",
                details={
                    "reason": "environmentChanged",
                    "requestedEnvironment": requested_environment,
                    "currentEnvironment": current_environment,
                },
            )
        if current_environment != requested_environment and confirmed is None:
            raise ConflictError(
                "The resource's environment changed. Confirm the current environment to approve.",
                details={
                    "reason": "environmentChanged",
                    "requestedEnvironment": requested_environment,
                    "currentEnvironment": current_environment,
                },
            )

    @staticmethod
    def _require_pending(access_request: AccessRequest) -> None:
        if access_request.state == AccessRequestState.PENDING:
            return
        if access_request.state == AccessRequestState.APPROVED:
            raise ConflictError(
                "This request was approved before approval created grants, so no grant is linked "
                "to it. Grant access from Entitlements, or ask the requester to submit a new "
                "request.",
                details={"id": access_request.id, "state": str(access_request.state)},
            )
        raise ConflictError(
            f"This request was already {access_request.state}",
            details={"id": access_request.id, "state": str(access_request.state)},
        )

    async def _requester_principal(self, actor: Actor, object_id: str) -> Principal | None:
        return await find_unique_principal(self._directory, actor.tenant_id, object_id)

    async def _register_requester(
        self, actor: Actor, object_id: str, *, label: str | None = None
    ) -> Principal:
        try:
            request = PrincipalCreate(object_id=object_id, kind=PrincipalKind.USER, label=label)
        except SchemaValidationError as exc:
            raise ValidationError(
                "The requester's Entra object ID cannot be registered as a principal",
                details={"objectId": object_id},
            ) from exc
        try:
            return await DirectoryService(
                self._directory,
                gateway_repository=self._gateways,
                cost_center_repository=self._cost_centers,
            ).create_principal(actor, request)
        except ConflictError:
            # A concurrent approval for the same person registered them first.
            principal = await self._requester_principal(actor, object_id)
            if principal is None:
                raise
            return principal

    async def withdraw_access_request(self, actor: Actor, request_id: str) -> AccessRequest:
        access_request = await self.get_access_request(actor, request_id)
        if access_request.requester_object_id != actor.object_id:
            raise NotFoundError("Access request was not found", details={"id": request_id})
        return await self.decide_access_request(
            actor, request_id, state=AccessRequestState.WITHDRAWN
        )
