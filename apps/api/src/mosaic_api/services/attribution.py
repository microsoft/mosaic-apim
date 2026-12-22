"""Reads, saves and explains the organization's attribution policy. See ADR 0035.

Saving is a change of intent: each grant it affects is pending until its gateway is applied. What
MOSAIC explains is read from the last applied policy, never from what was saved since.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import structlog

from mosaic_api.attribution import (
    AttributionCaller,
    AttributionCheckCostCenter,
    AttributionCheckRequest,
    AttributionCheckResult,
    AttributionException,
    AttributionExceptionUpdate,
    AttributionPolicy,
    AttributionPolicyUpdate,
    AttributionPolicyView,
    AttributionPriority,
    AttributionPriorityUpdate,
    PriorityKind,
    attribution_mode,
    held_grants,
    resolve,
)
from mosaic_api.cost_centers import (
    COST_CENTERS_BUSY,
    COST_CENTERS_SCOPE,
    CostCenterBook,
    default_settings,
)
from mosaic_api.domain import (
    ConnectionAttribution,
    CostCenterRef,
    Entitlement,
    EntitlementResource,
    EntitlementResourceKind,
    McpAccessGrant,
    McpAccessSnapshot,
    ModelAccessGrant,
    ModelAccessSnapshot,
    PoolAccessGrant,
    PoolAccessSnapshot,
    Principal,
    PrincipalKind,
    utc_now,
)
from mosaic_api.errors import ConflictError, DirectoryError, NotFoundError, ValidationError
from mosaic_api.integrations.graph import DirectoryLookup
from mosaic_api.repositories import (
    CostCenterRepository,
    DirectoryRepository,
    EntitlementRepository,
    GatewayRepository,
)
from mosaic_api.services.cost_centers import cost_center_audit, load_book
from mosaic_api.services.directory import Actor
from mosaic_api.services.model_access import scope_lease

logger = structlog.get_logger()

AppliedGrant = ModelAccessGrant | McpAccessGrant | PoolAccessGrant
_GUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
_PRIORITY_KINDS: dict[PrincipalKind, PriorityKind] = {
    PrincipalKind.USER: "user",
    PrincipalKind.AGENT_USER: "user",
    PrincipalKind.SERVICE_PRINCIPAL: "application",
    PrincipalKind.MANAGED_IDENTITY: "application",
    PrincipalKind.AGENT_IDENTITY: "application",
    PrincipalKind.SECURITY_GROUP: "securityGroup",
}
CHANGED = "The attribution settings changed since you opened them. Reload and try again."


@dataclass(frozen=True)
class AppliedAccess:
    """What a resource's gateway last applied: its enabled grants, and whether it takes tokens."""

    grants: list[AppliedGrant]
    tokens_accepted: bool


async def applied_access(
    gateways: GatewayRepository, tenant_id: str, resource: EntitlementResource
) -> AppliedAccess | None:
    """The access the resource's gateway last applied; None when none ever was."""

    snapshot: ModelAccessSnapshot | PoolAccessSnapshot | McpAccessSnapshot | None = None
    grants: Sequence[AppliedGrant] = []
    if resource.kind == EntitlementResourceKind.MODEL_API:
        model = await gateways.get_model_api(tenant_id, resource.id)
        if model is None or model.publication_id is None:
            return None
        publication = await gateways.get_publication(tenant_id, model.publication_id)
        if publication is not None and publication.applied_access is not None:
            snapshot = publication.applied_access
            grants = snapshot.grants
    elif resource.kind == EntitlementResourceKind.POOL_MODEL:
        pool = await gateways.get_model_pool(tenant_id, resource.scope_id or "")
        if pool is not None and pool.applied_access is not None:
            snapshot = pool.applied_access
            grants = pool.applied_access.grants_for(resource.id)
    elif resource.kind == EntitlementResourceKind.MCP_SERVER:
        server = await gateways.get_mcp_server(tenant_id, resource.id)
        if server is None or server.publication_id is None:
            return None
        mcp = await gateways.get_mcp_publication(tenant_id, server.publication_id)
        if mcp is not None and mcp.applied_access is not None:
            snapshot = mcp.applied_access
            grants = mcp.applied_access.grants
    if snapshot is None:
        return None
    return AppliedAccess(
        [grant for grant in grants if grant.enabled], snapshot.settings.entra_enabled
    )


async def caller_from_directory(
    lookup: DirectoryLookup | None, principal: Principal, grants: Sequence[AppliedGrant]
) -> tuple[AttributionCaller, bool]:
    """The caller as their token would describe them, and whether their groups could be read.

    Reads only the groups these grants name. It is for explaining: the gateway reads the token.
    """

    application = _PRIORITY_KINDS[principal.kind] == "application"
    named = {
        *(grant.object_id.casefold() for grant in grants if grant.is_group_grant),
        *(
            grant.required_cost_center_group_id.casefold()
            for grant in grants
            if grant.required_cost_center_group_id
        ),
        *(
            item.object_id.casefold()
            for grant in grants
            if grant.attribution
            for item in grant.attribution.preferences
            if item.kind == "group"
        ),
    }
    if not named:
        return AttributionCaller(principal.object_id, application), True
    if lookup is None:
        return AttributionCaller(principal.object_id, application), False
    try:
        found = await lookup.member_groups(principal.object_id, sorted(named))
    except DirectoryError as error:
        logger.warning("attribution_membership_lookup_failed", error_code=error.code)
        return AttributionCaller(principal.object_id, application), False
    groups = frozenset(item.casefold() for item in found)
    return AttributionCaller(principal.object_id, application, groups), True


def connection_attribution(
    grants: Sequence[AppliedGrant],
    entitlement: Entitlement,
    caller: AttributionCaller | None,
    book: CostCenterBook,
    *,
    groups_known: bool = True,
) -> ConnectionAttribution | None:
    """What the header does for one grant, and who pays without it. ``caller`` None is anyone.

    None until the grant is applied, because then the gateway doesn't yet know it.
    """

    grant = next((item for item in grants if item.entitlement_id == entitlement.id), None)
    if grant is None:
        return None
    mode = attribution_mode(grant)
    policy = book.attribution or AttributionPolicy()
    saved, scope = policy.mode_for(
        entitlement_id=entitlement.id,
        cost_center_id=entitlement.cost_center_id,
        resource=entitlement.resource,
    )
    base = ConnectionAttribution(
        mode=mode,
        header={"header-required": "required", "infer-only": "ignored"}.get(mode, "optional"),
        mode_scope=scope if saved == mode else None,
        groups_known=groups_known,
    )
    if caller is None:
        return base.model_copy(update={"groups_known": False})
    held = held_grants(grants, caller)
    if any(attribution_mode(item) == "infer-only" for item, _ in held):
        base.header = "ignored"
    outcome = resolve(grants, caller)
    centers: dict[str, CostCenterRef] = {}
    for item, _ in held:
        if (ref := book.ref(item.cost_center_id)) is not None:
            centers.setdefault(ref.id, ref)
    return base.model_copy(
        update={
            "without_header": book.ref(outcome.grant.cost_center_id) if outcome.grant else None,
            "reason": outcome.reason,
            "refusal": outcome.refusal,
            "cost_centers": list(centers.values()),
        }
    )


class AttributionService:
    def __init__(
        self,
        repository: CostCenterRepository,
        *,
        directory_repository: DirectoryRepository,
        entitlement_repository: EntitlementRepository,
        gateway_repository: GatewayRepository,
        directory_lookup: DirectoryLookup | None = None,
    ) -> None:
        self._repository = repository
        self._directory = directory_repository
        self._entitlements = entitlement_repository
        self._gateways = gateway_repository
        self._lookup = directory_lookup

    async def get(self, actor: Actor) -> AttributionPolicyView:
        """The saved policy, without anything that has been deleted since it was saved."""

        book = await load_book(self._repository, actor.tenant_id)
        policy = book.attribution or AttributionPolicy()
        principals = {
            item.id: item for item in await self._directory.list_principals(actor.tenant_id)
        }
        priorities = [
            item.model_copy(
                update={
                    "display_name": principals[item.principal_id].label or item.display_name,
                    "cost_center_ids": kept,
                }
            )
            for item in policy.priorities
            if item.principal_id in principals
            and (kept := [center for center in item.cost_center_ids if book.get(center)])
        ]
        exceptions = [
            item for item in policy.exceptions if await self._names_something(actor, item, book)
        ]
        modes = {policy.mode, *(item.mode for item in exceptions)}
        return AttributionPolicyView(
            revision=book.settings.etag if book.settings else None,
            mode=policy.mode,
            undecided=policy.undecided,
            order=[item for item in policy.order if book.get(item)],
            priorities=priorities,
            exceptions=exceptions,
            header_conflict={"header-required", "infer-only"} <= modes,
        )

    async def _names_something(
        self,
        actor: Actor,
        item: AttributionException | AttributionExceptionUpdate,
        book: CostCenterBook,
    ) -> bool:
        tenant = actor.tenant_id
        if item.cost_center_id is not None:
            return book.get(item.cost_center_id) is not None
        if item.entitlement_id is not None:
            found = await self._entitlements.get_entitlement(tenant, item.entitlement_id)
            return found is not None
        resource = item.resource
        if resource is None:
            return False
        if resource.kind == EntitlementResourceKind.MODEL_API:
            return await self._gateways.get_model_api(tenant, resource.id) is not None
        if resource.kind == EntitlementResourceKind.MCP_SERVER:
            return await self._gateways.get_mcp_server(tenant, resource.id) is not None
        if resource.kind == EntitlementResourceKind.POOL_MODEL:
            pool = await self._gateways.get_model_pool(tenant, resource.scope_id or "")
            return pool is not None and pool.pool_model(resource.id) is not None
        return False

    async def save(self, actor: Actor, request: AttributionPolicyUpdate) -> AttributionPolicyView:
        """Replace the policy over the revision that was read. Nothing reaches a gateway yet."""

        async with scope_lease(
            self._gateways, actor.tenant_id, COST_CENTERS_SCOPE, busy_message=COST_CENTERS_BUSY
        ):
            book = await load_book(self._repository, actor.tenant_id)
            current = book.settings
            if (current.etag if current else None) != request.revision:
                raise ConflictError(CHANGED, details={"reason": "attributionChanged"})
            before = book.attribution or AttributionPolicy()
            policy = await self._validated(actor, request, book, before)
            settings = (current or default_settings(actor.tenant_id)).model_copy(
                update={
                    "attribution": None if policy.is_default else policy,
                    "updated_at": utc_now(),
                }
            )
            await self._repository.save_settings(
                settings,
                cost_center_audit(
                    actor,
                    "costCenter.attributionUpdated",
                    settings.id,
                    _changes(before, policy),
                    resource_type="costCenterSettings",
                ),
            )
        logger.info(
            "cost_center_attribution_updated",
            tenant_id=actor.tenant_id,
            mode=policy.mode,
            undecided=policy.undecided,
            exceptions=len(policy.exceptions),
            priorities=len(policy.priorities),
        )
        return await self.get(actor)

    async def _validated(
        self,
        actor: Actor,
        request: AttributionPolicyUpdate,
        book: CostCenterBook,
        before: AttributionPolicy,
    ) -> AttributionPolicy:
        named = {*request.order, *(c for item in request.priorities for c in item.cost_center_ids)}
        if unknown := sorted(item for item in named if book.get(item) is None):
            raise ValidationError(
                "The settings name a cost center that no longer exists. Reload and try again.",
                details={"reason": "unknownCostCenter", "costCenterIds": unknown},
            )
        kept = {(item.key, item.mode): item for item in before.exceptions}
        exceptions: list[AttributionException] = []
        for item in request.exceptions:
            if not await self._names_something(actor, item, book):
                raise ValidationError(
                    "An exception names something that no longer exists. Reload and try again.",
                    details={"reason": "unknownException", "scope": item.scope},
                )
            wanted = _model(AttributionException, item.model_dump())
            exceptions.append(
                kept.get((wanted.key, wanted.mode))
                or wanted.model_copy(
                    update={
                        "set_by": actor.name or actor.username or actor.object_id,
                        "set_at": utc_now(),
                    }
                )
            )
        return _model(
            AttributionPolicy,
            {
                "mode": request.mode,
                "undecided": request.undecided,
                "order": request.order,
                "priorities": [await self._priority(actor, item) for item in request.priorities],
                "exceptions": exceptions,
            },
        )

    async def _priority(self, actor: Actor, item: AttributionPriorityUpdate) -> AttributionPriority:
        principal = await self._directory.get_principal(actor.tenant_id, item.principal_id)
        if principal is None:
            raise ValidationError(
                "A priority names someone who is no longer registered. Reload and try again.",
                details={"reason": "unknownPrincipal", "principalId": item.principal_id},
            )
        if _GUID.fullmatch(principal.object_id) is None:
            raise ValidationError(
                "A priority needs a person, application or group with an Entra object ID",
                details={"reason": "noObjectId", "principalId": principal.id},
            )
        return _model(
            AttributionPriority,
            {
                "principal_id": principal.id,
                "object_id": principal.object_id.casefold(),
                "kind": _PRIORITY_KINDS[principal.kind],
                "display_name": principal.label or principal.object_id,
                "cost_center_ids": item.cost_center_ids,
            },
        )

    async def check(self, actor: Actor, request: AttributionCheckRequest) -> AttributionCheckResult:
        """Who pays when this caller names no cost center. Nothing is called or changed."""

        principal = await self._directory.get_principal(actor.tenant_id, request.principal_id)
        if principal is None:
            raise NotFoundError("The caller was not found", details={"id": request.principal_id})
        if principal.kind == PrincipalKind.SECURITY_GROUP:
            raise ValidationError(
                "A security group never calls. Choose one of its members.",
                details={"reason": "groupIsNotACaller"},
            )
        access = await applied_access(self._gateways, actor.tenant_id, request.resource)
        if access is None:
            return AttributionCheckResult(applied=False)
        if not access.tokens_accepted:
            # The gateway refuses a token before it looks for a grant, so nobody pays this way.
            return AttributionCheckResult(tokens_accepted=False)
        grants = access.grants
        book = await load_book(self._repository, actor.tenant_id)
        caller, groups_known = await caller_from_directory(self._lookup, principal, grants)
        outcome = resolve(grants, caller)

        matched = [grant for grant, _ in held_grants(grants, caller)]

        def described(grant: AppliedGrant) -> AttributionCheckCostCenter:
            ref = book.ref(grant.cost_center_id)
            # A caller can hold a center twice, directly and through a group, on different terms.
            modes = {
                attribution_mode(item)
                for item in matched
                if item.cost_center_id == grant.cost_center_id
            }
            return AttributionCheckCostCenter(
                id=grant.cost_center_id,
                name=ref.name if ref else grant.cost_center_code,
                code=ref.code if ref else grant.cost_center_code,
                mode=(
                    "infer-only"
                    if "infer-only" in modes
                    else "header-required"
                    if modes == {"header-required"}
                    else "header-optional"
                ),
                via_group_name=grant.display_name if grant.is_group_grant else None,
            )

        held: dict[str, AttributionCheckCostCenter] = {}
        for grant in matched:
            held.setdefault(grant.cost_center_id, described(grant))
        return AttributionCheckResult(
            charged=described(outcome.grant) if outcome.grant else None,
            reason=outcome.reason,
            refusal=outcome.refusal,
            header_ignored=any(attribution_mode(grant) == "infer-only" for grant in matched),
            held=list(held.values()),
            groups_known=groups_known,
        )


def _model[T: Any](kind: type[T], values: dict[str, Any]) -> T:
    try:
        return kind.model_validate(values)  # type: ignore[no-any-return]
    except ValueError as error:
        reason = str(error).split("Value error, ")[-1].split(" [type=")[0]
        raise ValidationError(reason) from error


def _changes(before: AttributionPolicy, after: AttributionPolicy) -> dict[str, Any]:
    """What an audit reader needs: every setting that changed, before and after."""

    old, new = before.model_dump(mode="json"), after.model_dump(mode="json")
    return {name: {"from": old[name], "to": new[name]} for name in new if old[name] != new[name]}
