"""Shared, secret-free model access state and publication mutation guards."""

import asyncio
import hashlib
import json
from collections.abc import AsyncIterator, Coroutine, Iterable, Sequence
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from dataclasses import dataclass
from typing import Any, Literal

import structlog

from mosaic_api.attribution import grant_attribution
from mosaic_api.cost_centers import CostCenterBook, CostCenterResourceAccessMode, PooledQuota
from mosaic_api.domain import (
    BindingSource,
    Entitlement,
    EntitlementBinding,
    EntitlementEnforcement,
    EntitlementResourceKind,
    EntitlementRuntime,
    EntitlementSubjectKind,
    GrantAttribution,
    McpConnection,
    ModelAccessGrant,
    ModelAccessSettings,
    ModelAccessSnapshot,
    ModelApi,
    ModelConnection,
    PortalEnforcement,
    PortalEntitlementBinding,
    PortalEntitlementRuntime,
    PortalEntitlementView,
    PortalMcpConnection,
    PortalModelConnection,
    PortalRequestLimits,
    PortalResolvedEntitlement,
    PortalResolvedEntitlementView,
    PortalTokenLimits,
    Principal,
    Publication,
    PublicationStatus,
    PublishedResourceKind,
    PublishRun,
    TokenEnforcement,
    model_access_subscription_name,
    new_id,
)
from mosaic_api.errors import ConflictError
from mosaic_api.repositories import GatewayRepository
from mosaic_api.repositories.base import LeaseFence, LeaseLostError

_LOCAL_MUTATIONS: set[str] = set()

ENVIRONMENTS_SCOPE = "environments"
ENVIRONMENT_BUSY_MESSAGE = "Another environment change is in progress. Try again in a moment."
logger = structlog.get_logger()

# Leases guard short critical sections made only of Cosmos reads and conditional writes, so a
# minute is generous; a holder that stalls past it can't overwrite newer state, because its
# writes carry etags and apply re-checks the environment verdict under its own publication lock.
SCOPE_LEASE_SECONDS = 60.0
# How long one check (or renewal) and one write may take while a lease guards them. Together they
# end before the lease can, so a stalled one gives up while nobody else can have taken over.
LEASED_CHECK_SECONDS = 20.0
LEASED_WRITE_SECONDS = 30.0
SCOPE_LEASE_ATTEMPTS = 5
SCOPE_LEASE_BACKOFF_SECONDS = 0.1
# Enough attempts to outlast a whole lease that nobody renews, for work that can't just be tried
# again from the start.
OUTLAST_LEASE_ATTEMPTS = 36


def local_mutation_active(owner_id: str) -> bool:
    return owner_id in _LOCAL_MUTATIONS


# What recovery says about a lock that an apply or an unpublish took and saved no run for, before
# an operator confirms that its process has stopped. Until then it could still save one.
NO_SAVED_RUN = (
    "This lock was taken for an apply or an unpublish, and no run has been saved for it. Nothing "
    "has been written to API Management yet. MOSAIC can't tell whether its process is still "
    "running. Make sure that it has stopped, then ask again before you release the lock."
)
RELEASED_WITHOUT_A_RUN = (
    "This apply or unpublish stopped before its run was saved. Nothing was written to API "
    "Management. An operator confirmed that its process had stopped, to release its lock."
)
_RECORD_IDS = {"model": "publication_", "mcp": "mcpPublication_", "pool": "modelPool_"}


def taken_for_a_run(owner_id: str) -> bool:
    return owner_id.startswith("publishrun_")


def has_no_run(
    owner_id: str, saved: PublishRun | None, target: Literal["model", "mcp", "pool"],
    target_id: str, *, on_record: bool,
) -> bool:
    """Whether a lock's owner left no run to recover, so recovery only has to let go of the lock.

    Every run is saved before anything is written to API Management. ``on_record`` says whether the
    publication or pool still exists. Without it, its ID has to show that it was of this kind.
    """

    if not owner_id.startswith("mutation_") and not taken_for_a_run(owner_id):
        return False
    if saved is not None:
        # Letting go leaves a record without a plan. It's there while the lock still is if that
        # recovery died in between.
        return not saved.plan_id and saved.target == target and saved.publication_id == target_id
    if not taken_for_a_run(owner_id):
        return True
    return on_record or target_id.startswith(_RECORD_IDS[target])


async def save_new_run(repository: GatewayRepository, run: PublishRun) -> None:
    """Save a run before it changes anything, unless its lock has been released without one."""

    if await repository.create_publish_run(run):
        return
    saved = await repository.get_publish_run(run.tenant_id, run.id)
    if saved is not None and saved.plan_id:
        # It's this run. Cosmos DB's client sends a save again if the first answer was a 503.
        return
    raise ConflictError(
        "An operator released this lock before the run was saved, so nothing was changed. Review "
        "a new plan to try again.",
        details={"id": run.publication_id},
    )


async def save_release(repository: GatewayRepository, record: PublishRun) -> PublishRun:
    """Put recovery's record where the run would be, unless a run was saved there after all.

    Reading that there's no run isn't enough. The answer can be old, and the process can save its
    run right after it. That run isn't recovered in the same request, because the operator was told
    that nothing was written. They haven't confirmed that its Azure operations have ended.
    """

    if await repository.create_publish_run(record):
        return record
    saved = await repository.get_publish_run(record.tenant_id, record.id)
    if saved is None or saved.plan_id:
        raise ConflictError(
            "A run was saved for this lock after all, so the lock wasn't released. The run may "
            "have changed API Management. Ask about it again without confirming, then recover it "
            "as a saved run, once every Azure operation that it submitted has ended.",
            details={"id": record.publication_id},
        )
    return saved


async def even_if_stopped[T](work: Coroutine[Any, Any, T]) -> T:
    """Run one call to its end, even if this job is stopped meanwhile. Then stop.

    For the calls that take a lock that never expires, or let go of it. A restart of the API stops
    jobs, and so does a scheduled job's time limit. Stopped in the middle of such a call, nobody
    knows whether the store has done it, and the lock could stay behind. The call keeps the store's
    own time limits, so the job stops that much later at most.
    """

    # Started at once, so a call that has nothing to wait for gives no other job a turn. Python
    # 3.12 can only do that with the loop passed in.
    call = asyncio.Task(work, loop=asyncio.get_running_loop(), eager_start=True)
    stop: asyncio.CancelledError | None = None
    while not call.done():
        try:
            await asyncio.wait({call})
        except asyncio.CancelledError as error:
            stop = stop or error
    if stop is None:
        return call.result()
    if not call.cancelled() and (failure := call.exception()) is not None:
        raise stop from failure
    raise stop


async def take_lock(
    repository: GatewayRepository, tenant_id: str, item_id: str, owner_id: str
) -> None:
    """Take a lock that never expires, or leave none behind.

    ``owner_id`` belongs to this one attempt, so a lock that names it can only be this one. Without
    that, letting go could take the lock from another attempt.
    """

    try:
        await even_if_stopped(repository.acquire_publication_lock(tenant_id, item_id, owner_id))
    except ConflictError as error:
        if error.details.get("lockOwner") != owner_id:
            raise
        # The store had saved it. Its client asked again, because the answer didn't arrive.
    except BaseException:
        # Stopped, or the answer was lost. The store may have saved the lock all the same.
        try:
            await release_if_held(repository, tenant_id, item_id, owner_id)
        except Exception as error:
            # The stop, or why the lock wasn't taken, is what the caller has to hear.
            logger.warning(
                "publication_lock_not_released", item_id=item_id, owner_id=owner_id,
                error_type=type(error).__name__,
            )
        raise


async def release_if_held(
    repository: GatewayRepository, tenant_id: str, item_id: str, owner_id: str
) -> None:
    """Let go of a lock, unless its owner doesn't hold it any more."""

    await release_in_order(repository, tenant_id, [item_id], owner_id)


async def release_in_order(
    repository: GatewayRepository, tenant_id: str, item_ids: Sequence[str], owner_id: str
) -> None:
    """Let go of an owner's locks, one after the other. A stop waits until all of them are done.

    If one can't be let go of, the ones after it stay too. So the last is the one that recovery
    looks for, and as long as any is held, it's there to be found.
    """

    async def release() -> None:
        for item_id in item_ids:
            with suppress(ConflictError):
                await repository.release_publication_lock(tenant_id, item_id, owner_id)

    try:
        await even_if_stopped(release())
    except asyncio.CancelledError as stop:
        _log_kept_lock(stop, item_ids[-1], owner_id)
        raise


def _log_kept_lock(stop: asyncio.CancelledError, item_id: str, owner_id: str) -> None:
    """The stop is what's reported, so nobody would hear that a lock couldn't be let go of."""

    failure = stop.__cause__
    if failure is not None and not isinstance(failure, ConflictError):
        logger.warning(
            "publication_lock_not_released", item_id=item_id, owner_id=owner_id,
            error_type=type(failure).__name__,
        )


def gateway_mutation_scope(gateway_id: str) -> str:
    return f"gateway:{gateway_id}"


def endpoint_mutation_scope(endpoint_id: str) -> str:
    return f"endpoint:{endpoint_id}"


def model_list_scope(endpoint_id: str) -> str:
    """Held to save what a provider listed for an endpoint, and to remove the endpoint."""

    return f"modelList:{endpoint_id}"


@dataclass(frozen=True)
class CostCenterIntent:
    """What a grant's cost center compiles into its publication's policy. See ADR 0022.

    Part of the grant's intent, so changing the cost center's code, whether it allows keys, its
    limits on the resource, or the subject's default marks the grant pending until it's applied.
    """

    cost_center_id: str
    code: str
    keys_allowed: bool
    # Whether this is a direct grant under its subject's default cost center.
    default_for_subject: bool
    # The cost center's per-person limits, when the grant sets none of its own.
    inherited: EntitlementEnforcement | None
    pool: PooledQuota | None
    # Commercial MCP remains token-only; Government MCP includes key permission in its intent.
    keyed: bool = True
    required_cost_center_group_id: str | None = None
    directory_tenant_id: str | None = None
    access_mode: CostCenterResourceAccessMode | None = None
    # What the attribution policy says about the grant; None when it says nothing (ADR 0038).
    attribution: GrantAttribution | None = None

    def payload(self) -> dict[str, Any]:
        return {
            "id": self.cost_center_id,
            "code": self.code.casefold(),
            **({"keysAllowed": self.keys_allowed} if self.keyed else {}),
            "default": self.default_for_subject,
            "inherited": self.inherited.model_dump(mode="json") if self.inherited else None,
            "pool": self.pool.model_dump(mode="json") if self.pool else None,
            **(
                {
                    "requiredCostCenterGroupId": self.required_cost_center_group_id,
                    "directoryTenantId": self.directory_tenant_id,
                    "accessMode": self.access_mode,
                }
                if self.required_cost_center_group_id is not None
                else {}
            ),
            # Only when set, so a tenant with no attribution policy keeps every applied digest.
            **(
                {"attribution": self.attribution.model_dump(mode="json")}
                if self.attribution is not None
                else {}
            ),
        }


def cost_center_intent(
    entitlement: Entitlement,
    principal: Principal | None,
    book: CostCenterBook | None,
    *,
    key_capable: bool | None = None,
) -> CostCenterIntent | None:
    """The grant's cost center as its policy uses it; None when MOSAIC has no record of it."""

    if book is None:
        return None
    cost_center = book.get(entitlement.cost_center_id)
    if cost_center is None:
        return None
    group_id: str | None = None
    directory_tenant_id: str | None = None
    mode: CostCenterResourceAccessMode | None = None
    if not cost_center.is_general:
        binding = cost_center.entra_binding
        group_id = cost_center.verified_group_object_id
        mode = cost_center.access_mode_for(entitlement.resource)
        if (
            binding is None
            or group_id is None
            or binding.directory_tenant_id.casefold() != entitlement.tenant_id.casefold()
            or mode == CostCenterResourceAccessMode.NOT_AVAILABLE
            or entitlement.subject.kind == EntitlementSubjectKind.GROUP
        ):
            return None
        directory_tenant_id = binding.directory_tenant_id
        if entitlement.subject.kind == EntitlementSubjectKind.SECURITY_GROUP and (
            entitlement.managed_by != "costCenterAutomatic"
            or mode != CostCenterResourceAccessMode.AUTOMATIC
            or principal is None
            or principal.object_id.casefold() != group_id.casefold()
        ):
            return None
        if entitlement.managed_by == "costCenterAutomatic" and (
            entitlement.subject.kind != EntitlementSubjectKind.SECURITY_GROUP
        ):
            return None
    limit = cost_center.limit_for(entitlement.resource)
    direct = entitlement.subject.kind in {
        EntitlementSubjectKind.USER,
        EntitlementSubjectKind.APPLICATION,
    }
    default_for_subject = bool(
        direct and principal is not None and book.default_for(principal) == cost_center.id
    )
    return CostCenterIntent(
        cost_center_id=cost_center.id,
        code=cost_center.code,
        keys_allowed=cost_center.keys_allowed,
        default_for_subject=default_for_subject,
        inherited=(
            limit.person.enforcement()
            if entitlement.enforcement is None and limit is not None and limit.person is not None
            else None
        ),
        pool=limit.pool if limit is not None else None,
        keyed=direct
        and (
            key_capable
            if key_capable is not None
            else entitlement.resource.kind
            in {EntitlementResourceKind.MODEL_API, EntitlementResourceKind.POOL_MODEL}
        ),
        required_cost_center_group_id=group_id,
        directory_tenant_id=directory_tenant_id,
        access_mode=mode,
        attribution=grant_attribution(
            entitlement,
            principal,
            book.attribution,
            default_for_subject=default_for_subject,
            tenant_default_id=book.tenant_default_id,
        ),
    )


def custom_grant_supported(
    entitlement: Entitlement,
    intent: CostCenterIntent,
    *,
    azure_cloud: str,
    settings: ModelAccessSettings,
    group_claims_enabled: bool,
) -> bool:
    """Keep unsupported custom-center paths out of every publication type, including old data."""

    if intent.required_cost_center_group_id is None:
        return True
    if azure_cloud != "commercial":
        return False
    tokens = settings.entra_enabled and group_claims_enabled
    if entitlement.managed_by == "costCenterAutomatic":
        return tokens
    return tokens or (settings.keys_enabled and intent.keys_allowed)


def with_inherited_limits(entitlement: Entitlement, book: CostCenterBook) -> Entitlement:
    """The grant with the limits that apply to it: its own, or its cost center's per person."""

    if entitlement.enforcement is not None:
        return entitlement
    cost_center = book.get(entitlement.cost_center_id)
    limit = cost_center.limit_for(entitlement.resource) if cost_center else None
    if limit is None or limit.person is None:
        return entitlement
    return entitlement.model_copy(update={"enforcement": limit.person.enforcement()})


def effective_enforcement(
    entitlement: Entitlement, intent: CostCenterIntent | None
) -> EntitlementEnforcement | None:
    """The grant's own limits, or its cost center's per-person limits when it sets none."""

    if entitlement.enforcement is not None:
        return entitlement.enforcement
    return intent.inherited if intent is not None else None


def entitlement_intent_digest(
    entitlement: Entitlement,
    principal: Principal | None,
    cost_center: CostCenterIntent | None = None,
) -> str:
    """Hash authorization inputs, not annotations, bindings, timestamps, or quota counters."""

    payload = {
        "tenantId": entitlement.tenant_id,
        "entitlementId": entitlement.id,
        "subject": entitlement.subject.model_dump(mode="json"),
        "resource": entitlement.resource.model_dump(mode="json"),
        "enabled": entitlement.enabled,
        "revoked": entitlement.revocation is not None,
        "enforcement": (
            entitlement.enforcement.model_dump(mode="json") if entitlement.enforcement else None
        ),
        "principal": (
            {"id": principal.id, "objectId": principal.object_id, "kind": str(principal.kind)}
            if principal
            else None
        ),
        "costCenter": cost_center.payload() if cost_center else None,
        **({"managedBy": entitlement.managed_by} if entitlement.managed_by else {}),
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


@asynccontextmanager
async def publication_lock(
    repository: GatewayRepository, tenant_id: str, publication_id: str
) -> AsyncIterator[str]:
    """Serialize mutations or credential reads; yield the owner for checks inside the lock."""

    owner = new_id("mutation")
    # Known here before the store has it, so that recovery can't release it while it's being taken.
    _LOCAL_MUTATIONS.add(owner)
    try:
        await take_lock(repository, tenant_id, publication_id, owner)
        try:
            yield owner
        finally:
            try:
                await even_if_stopped(
                    repository.release_publication_lock(tenant_id, publication_id, owner)
                )
            except asyncio.CancelledError as stop:
                _log_kept_lock(stop, publication_id, owner)
                raise
    finally:
        _LOCAL_MUTATIONS.discard(owner)


class ScopeBusyError(ConflictError):
    """Someone else held a scope for as long as this could wait for it."""


def _lease_ran_out(scope: str) -> ConflictError:
    return ConflictError(
        "This took too long, so MOSAIC stopped before changing anything more. Try again.",
        details={"scope": scope},
    )


@asynccontextmanager
async def scope_lease(
    repository: GatewayRepository,
    tenant_id: str,
    scope: str,
    *,
    busy_message: str = ENVIRONMENT_BUSY_MESSAGE,
    attempts: int = SCOPE_LEASE_ATTEMPTS,
) -> AsyncIterator[str]:
    """Hold an expiring lease on a scope, retrying briefly so concurrent admin actions queue.

    For critical sections that touch only MOSAIC's records. A restart can't strand the tenant,
    because an abandoned lease expires; anything that calls Azure uses ``publication_lock``.
    """

    owner = new_id("lease")
    for attempt in range(attempts):
        try:
            await repository.acquire_scope_lease(
                tenant_id, scope, owner, lease_seconds=SCOPE_LEASE_SECONDS
            )
            break
        except ConflictError as error:
            if attempt + 1 >= attempts:
                raise ScopeBusyError(busy_message, details={"scope": scope}) from error
            await asyncio.sleep(SCOPE_LEASE_BACKOFF_SECONDS * (attempt + 1))
    try:
        yield owner
    finally:
        try:
            await repository.release_scope_lease(tenant_id, scope, owner)
        except Exception as error:
            # It expires by itself. What was done under it, or why it wasn't, is what counts.
            logger.warning(
                "scope_lease_not_released", scope=scope, error_type=type(error).__name__
            )


async def keep_lease(
    repository: GatewayRepository, tenant_id: str, scope: str, owner: str
) -> LeaseFence:
    """Renew a lease just before a write it guards. Raises if it ran out, so nothing is written.

    An expired lease can't be renewed, so success also means nobody else has held it since.
    """

    try:
        async with asyncio.timeout(LEASED_CHECK_SECONDS):
            return await repository.renew_scope_lease(
                tenant_id, scope, owner, lease_seconds=SCOPE_LEASE_SECONDS
            )
    except (ConflictError, TimeoutError) as error:
        raise _lease_ran_out(scope) from error


@asynccontextmanager
async def leased_write(
    repository: GatewayRepository, tenant_id: str, scope: str, owner: str
) -> AsyncIterator[LeaseFence]:
    """Make one write only while a lease is certainly held.

    The lease is renewed first, and the write gives up before the renewed lease can run out. So a
    holder that stalled can't write over what the next one decided.

    Giving up can't take back what was already sent. A write that carries the fence is refused by
    the store if it arrives after the lease is gone. One that doesn't carry it can still land.
    """

    fence = await keep_lease(repository, tenant_id, scope, owner)
    try:
        async with asyncio.timeout(LEASED_WRITE_SECONDS):
            yield fence
    except LeaseLostError as error:
        raise _lease_ran_out(scope) from error
    except TimeoutError as error:
        raise ConflictError(
            "This took too long, so MOSAIC stopped. Reload to see what was saved, then try again.",
            details={"scope": scope},
        ) from error


@asynccontextmanager
async def environment_guard(
    repository: GatewayRepository,
    tenant_id: str,
    *,
    environments: bool = True,
    gateway_ids: Iterable[str] = (),
    endpoint_ids: Iterable[str] = (),
    publication_ids: Iterable[str] = (),
) -> AsyncIterator[None]:
    """Take environment-related scopes in the one order every path uses.

    The tenant ``environments`` lease comes first, then gateway scopes, endpoint leases and
    publication locks, each group sorted by ID. Locks fail fast rather than wait, so a shared
    order keeps two changes from each holding what the other needs.
    """

    async with AsyncExitStack() as stack:
        if environments:
            await stack.enter_async_context(scope_lease(repository, tenant_id, ENVIRONMENTS_SCOPE))
        for gateway_id in sorted(set(gateway_ids)):
            await stack.enter_async_context(
                publication_lock(repository, tenant_id, gateway_mutation_scope(gateway_id))
            )
        for endpoint_id in sorted(set(endpoint_ids)):
            await stack.enter_async_context(
                scope_lease(repository, tenant_id, endpoint_mutation_scope(endpoint_id))
            )
        for publication_id in sorted(set(publication_ids)):
            await stack.enter_async_context(publication_lock(repository, tenant_id, publication_id))
        yield


async def entitlement_publication(
    repository: GatewayRepository, entitlement: Entitlement
) -> Publication | None:
    if entitlement.resource.kind != "modelApi":
        return None
    model = await repository.get_model_api(entitlement.tenant_id, entitlement.resource.id)
    if model is None or model.publication_id is None:
        return None
    publication = await repository.get_publication(entitlement.tenant_id, model.publication_id)
    if publication is None or publication.model_api_id != model.id:
        return None
    if publication.gateway_id != model.gateway_id or publication.api_name != model.api_name:
        return None
    return publication


def model_api_offered(model_api: ModelApi, publication: Publication | None) -> bool:
    """Whether end users may be offered this model API, to request or to connect to.

    A model API imported from a gateway is, as it always was: its gateway serves it whatever
    MOSAIC does. One MOSAIC publishes is offered only while its publication, ``publication``
    (the record ``model_api.publication_id`` names, if any), holds its API in API Management.
    After an unpublish, or once that publication is removed, the gateway doesn't serve it.
    """

    if model_api.publication_id is None:
        return True
    return (
        publication is not None
        and publication.id == model_api.publication_id
        and publication.gateway_id == model_api.gateway_id
        and publication.api_name == model_api.api_name
        and publication.has_applied_api()
    )


def applied_grant(publication: Publication, entitlement_id: str) -> ModelAccessGrant | None:
    if publication.applied_access is None:
        return None
    return next(
        (
            grant
            for grant in publication.applied_access.grants
            if grant.entitlement_id == entitlement_id
        ),
        None,
    )


GRANT_KEY_DISPLAY_NAME_LENGTH = 100


def grant_key_display_name(display_name: str, cost_center_code: str) -> str:
    """A grant key's name in API Management: who holds it and the cost center it charges.

    API Management allows 100 characters. A long name is cut to fit, never the cost center's code,
    so every key still names the cost center it charges.
    """

    if not cost_center_code:
        return display_name[:GRANT_KEY_DISPLAY_NAME_LENGTH]
    suffix = f" ({cost_center_code})"
    return f"{display_name[: GRANT_KEY_DISPLAY_NAME_LENGTH - len(suffix)]}{suffix}"


def owns_grant_subscription(publication: Publication, entitlement_id: str) -> bool:
    expected = model_access_subscription_name(publication.tenant_id, publication.id, entitlement_id)
    return any(
        item.kind == PublishedResourceKind.SUBSCRIPTION
        and item.name == expected
        and item.created_by_mosaic
        for item in publication.resources
    )


def managed_grant_needs_retention(publication: Publication, entitlement_id: str) -> bool:
    grant = applied_grant(publication, entitlement_id)
    return (
        owns_grant_subscription(publication, entitlement_id)
        or (grant is not None and grant.enabled)
        or publication.status == PublicationStatus.APPLYING
        or publication.access_state in {"applying", "unknown"}
    )


def decorate_entitlement(
    entitlement: Entitlement,
    publication: Publication | None,
    principal: Principal | None,
    *,
    locked: bool = False,
    cost_center: CostCenterIntent | None = None,
) -> Entitlement:
    """Derive runtime state from trusted publication state; never trust a stored annotation."""

    if (
        publication is None
        or (publication.governed_access is None and publication.applied_access is None)
        or entitlement.subject.kind == "group"
        or entitlement.resource.kind != "modelApi"
        or publication.model_api_id != entitlement.resource.id
    ):
        return entitlement.model_copy(update={"runtime": None})

    snapshot = publication.applied_access
    grant = applied_grant(publication, entitlement.id)
    methods = snapshot.settings if snapshot else None
    status: str
    if publication.access_state == "unknown":
        status = "unknown"
    elif locked or publication.access_state == "applying":
        status = "applying"
    elif publication.access_state == "failed":
        status = "failed"
    elif snapshot is None:
        status = "pending"
    elif publication.status == PublicationStatus.DRAFT and not publication.created_resources():
        status = "revoked"
    elif not entitlement.enabled and grant is not None and grant.enabled:
        status = "revocationPending"
    elif (
        grant is None
        or principal is None
        or grant.intent_digest != entitlement_intent_digest(entitlement, principal, cost_center)
        or snapshot.settings != publication.governed_access
        or snapshot.publication_enforcement != publication.enforcement
    ):
        status = "pending"
    elif not grant.enabled or not (
        snapshot.settings.keys_enabled or snapshot.settings.entra_enabled
    ):
        status = "revoked"
    else:
        status = "applied"
    runtime = EntitlementRuntime(
        publication_id=publication.id,
        status=status,
        applied_methods=methods,
        subscription_name=grant.subscription_name if grant else None,
        key_exists=owns_grant_subscription(publication, entitlement.id),
        key_state=(
            (
                "ineligible"
                if not entitlement.enabled
                or cost_center is None
                or not cost_center.keys_allowed
                or (grant is not None and (grant.is_group_grant or not grant.keys_allowed))
                else (
                    "pending"
                    if grant is None
                    else publication.key_lifecycle.get(grant.subscription_name or "", "pending")
                )
            )
            if publication.azure_cloud == "government"
            else None
        ),
        key_error=(
            "Key setup needs an administrator retry; no key has been revealed."
            if grant is not None
            and publication.key_lifecycle.get(grant.subscription_name or "") == "failed"
            else None
        ),
        applied_at=publication.last_applied_at,
        error=publication.last_error,
    )
    if publication.azure_cloud == "government":
        runtime.key_exists = runtime.key_exists and runtime.key_state == "ready"
    binding = entitlement.binding
    if binding and binding.source == BindingSource.ORCHESTRATED and grant is None:
        binding = None
    return entitlement.model_copy(update={"runtime": runtime, "binding": binding})


def portal_runtime(runtime: EntitlementRuntime | None) -> EntitlementRuntime | None:
    """Runtime state as the end-user routes return it: everything except API Management's error.

    ``error`` is the publication's last apply error as API Management reported it. It names
    MOSAIC's internal resources, such as the policy fragment, and quotes APIM's validation text.
    It is also stored once per publication, so every grantee on the model would see the same text,
    and that text can describe other people's grants. ``status`` already tells the grantee that the
    apply failed; administrators read the error on their own routes.
    """

    if runtime is None or runtime.error is None:
        return runtime
    return runtime.model_copy(update={"error": None})


def portal_entitlement(entitlement: Entitlement) -> Entitlement:
    """An entitlement as the end-user routes return it; see :func:`portal_runtime`."""

    runtime = portal_runtime(entitlement.runtime)
    if runtime is entitlement.runtime:
        return entitlement
    return entitlement.model_copy(update={"runtime": runtime})


def _portal_token_limits(tokens: TokenEnforcement | None) -> PortalTokenLimits | None:
    if tokens is None:
        return None
    return PortalTokenLimits(
        tokens_per_minute=tokens.tokens_per_minute,
        token_quota=tokens.token_quota,
        token_quota_period=tokens.token_quota_period,
        estimate_prompt_tokens=tokens.estimate_prompt_tokens,
    )


def _portal_enforcement(
    enforcement: EntitlementEnforcement | None,
) -> PortalEnforcement | None:
    if enforcement is None:
        return None
    requests = enforcement.requests
    return PortalEnforcement(
        tokens=_portal_token_limits(enforcement.tokens),
        requests=(
            PortalRequestLimits(
                calls=requests.calls,
                renewal_period_seconds=requests.renewal_period_seconds,
                call_quota=requests.call_quota,
                call_quota_period=requests.call_quota_period,
            )
            if requests is not None
            else None
        ),
    )


def _portal_binding(binding: EntitlementBinding | None) -> PortalEntitlementBinding | None:
    if binding is None:
        return None
    show_subscription = not binding.attribution_key and bool(binding.apim_subscription_name)
    return PortalEntitlementBinding(
        attribution_key=binding.attribution_key,
        attribution_per_member=binding.attribution_per_member,
        apim_product_name=binding.apim_product_name if show_subscription else None,
        apim_subscription_name=binding.apim_subscription_name if show_subscription else None,
    )


def _portal_runtime_view(
    runtime: EntitlementRuntime | None,
) -> PortalEntitlementRuntime | None:
    runtime = portal_runtime(runtime)
    if runtime is None:
        return None
    return PortalEntitlementRuntime(
        publication_id=runtime.publication_id,
        key_state=runtime.key_state,
        key_error=runtime.key_error,
        status=runtime.status,
        applied_methods=runtime.applied_methods,
        subscription_name=runtime.subscription_name,
        key_exists=runtime.key_exists,
        eligibility_recheck_pending=runtime.eligibility_recheck_pending,
        key_revocation_pending=runtime.key_revocation_pending,
        applied_at=runtime.applied_at,
    )


def portal_entitlement_view(entitlement: Entitlement) -> PortalEntitlementView:
    """Project only at the HTTP edge; usage and budgets still need the full binding."""

    return PortalEntitlementView(
        id=entitlement.id,
        tenant_id=entitlement.tenant_id,
        entity_type=entitlement.entity_type,
        created_at=entitlement.created_at,
        updated_at=entitlement.updated_at,
        subject=entitlement.subject,
        resource=entitlement.resource,
        cost_center_id=entitlement.cost_center_id,
        enabled=entitlement.enabled,
        managed_by=entitlement.managed_by,
        enforcement=_portal_enforcement(entitlement.enforcement),
        binding=_portal_binding(entitlement.binding),
        runtime=_portal_runtime_view(entitlement.runtime),
        revocation=entitlement.revocation,
    )


def portal_resolved_entitlement_view(
    resolved: PortalResolvedEntitlement,
) -> PortalResolvedEntitlementView:
    return PortalResolvedEntitlementView(
        entitlement=portal_entitlement_view(resolved.entitlement),
        via=resolved.via,
        via_group_id=resolved.via_group_id,
        via_group_name=resolved.via_group_name,
        effective=resolved.effective,
        shadowed_by=resolved.shadowed_by,
        resource_summary=resolved.resource_summary,
        cost_center=resolved.cost_center,
        resource_display_name=resolved.resource_display_name,
        model=resolved.model,
        access_origin=resolved.access_origin,
    )


def portal_model_connection(connection: ModelConnection) -> PortalModelConnection:
    return PortalModelConnection(
        entitlement_id=connection.entitlement_id,
        azure_cloud=connection.azure_cloud,
        publication_id=connection.publication_id,
        gateway_id=connection.gateway_id,
        endpoint=connection.endpoint,
        deployment_name=connection.deployment_name,
        tenant_id=connection.tenant_id,
        runtime=_portal_runtime_view(connection.runtime),
        applied_methods=connection.applied_methods,
        entra_audience=connection.entra_audience,
        entra_scope=connection.entra_scope,
        entra_client_id=connection.entra_client_id,
        subscription_header=connection.subscription_header,
        api_shape=connection.api_shape,
        operations=connection.operations,
        publication_limits=_portal_token_limits(connection.publication_limits),
        grant_limits=_portal_enforcement(connection.grant_limits),
        principal_kind=connection.principal_kind,
        required_app_role=connection.required_app_role,
        entra_application_scope=connection.entra_application_scope,
        keys_available=connection.keys_available,
        via_group_id=connection.via_group_id,
        via_group_name=connection.via_group_name,
        cost_center=connection.cost_center,
        cost_center_header=connection.cost_center_header,
        attribution=connection.attribution,
        key_exists=connection.key_exists,
        keys_allowed_by_cost_center=connection.keys_allowed_by_cost_center,
        pool_id=connection.pool_id,
        pool_model_id=connection.pool_model_id,
        key_shared_with=connection.key_shared_with,
        token_metering=connection.token_metering,
    )


def portal_mcp_connection(connection: McpConnection) -> PortalMcpConnection:
    return PortalMcpConnection(
        entitlement_id=connection.entitlement_id,
        azure_cloud=connection.azure_cloud,
        applied_methods=connection.applied_methods,
        subscription_header=connection.subscription_header,
        keys_available=connection.keys_available,
        key_exists=connection.key_exists,
        keys_allowed_by_cost_center=connection.keys_allowed_by_cost_center,
        mcp_server_id=connection.mcp_server_id,
        publication_id=connection.publication_id,
        gateway_id=connection.gateway_id,
        display_name=connection.display_name,
        tenant_id=connection.tenant_id,
        server_url=connection.server_url,
        transport=connection.transport,
        enforced=connection.enforced,
        status_message=connection.status_message,
        runtime=_portal_runtime_view(connection.runtime),
        entra_audience=connection.entra_audience,
        delegated_scope=connection.delegated_scope,
        application_scope=connection.application_scope,
        required_app_role=connection.required_app_role,
        client_id=connection.client_id,
        principal_kind=connection.principal_kind,
        via_group_id=connection.via_group_id,
        via_group_name=connection.via_group_name,
        resource_metadata_url=connection.resource_metadata_url,
        limits=_portal_enforcement(connection.limits),
        cost_center=connection.cost_center,
        cost_center_header=connection.cost_center_header,
        attribution=connection.attribution,
    )


def safe_access_snapshot(
    publication: Publication, target: ModelAccessSnapshot
) -> ModelAccessSnapshot:
    """What was applied, less the grants the reviewed plan ends. It never introduces access.

    A grant the plan only changes keeps what it had, such as its old limits, so a failed apply
    doesn't cost anyone access they were meant to keep. Ways to sign in are the exception: a
    method, or one grant's key, is on only if both snapshots allow it.
    """

    previous = publication.applied_access
    if previous is None or publication.access_state == "unknown":
        return denied_access_snapshot(target)
    ended = ended_grants(previous, target)
    keys_off = {grant.entitlement_id for grant in target.grants if not grant.keys_allowed}
    grants = [
        grant.model_copy(
            update={
                "enabled": grant.enabled and grant.entitlement_id not in ended,
                "keys_allowed": grant.keys_allowed and grant.entitlement_id not in keys_off,
            }
        )
        for grant in previous.grants
    ]
    return ModelAccessSnapshot(
        version=target.version,
        azure_cloud=target.azure_cloud,
        settings=ModelAccessSettings(
            keys_enabled=previous.settings.keys_enabled and target.settings.keys_enabled,
            entra_enabled=(
                previous.settings.entra_enabled
                and target.settings.entra_enabled
                and previous.audience == target.audience
            ),
        ),
        audience=previous.audience,
        publication_enforcement=previous.publication_enforcement,
        grants=grants,
        pools=previous.pools,
        tags=previous.tags,
        # It's rendered with the endpoint's settings of today, as the plan was.
        open_ai_sign_in=target.open_ai_sign_in,
    )


def ended_grants(
    previous: ModelAccessSnapshot | None, target: ModelAccessSnapshot
) -> frozenset[str]:
    """The applied grants a reviewed plan takes away, or gives to someone else."""

    if previous is None:
        return frozenset()
    kept = {
        (grant.entitlement_id, grant.object_id, grant.subject.kind, grant.subject.id)
        for grant in target.grants
        if grant.enabled
    }
    return frozenset(
        grant.entitlement_id
        for grant in previous.grants
        if grant.enabled
        and (grant.entitlement_id, grant.object_id, grant.subject.kind, grant.subject.id)
        not in kept
    )


def leaves_callers(target: ModelAccessSnapshot) -> bool:
    """Whether a reviewed plan leaves anyone able to call, by a way of signing in it allows."""

    settings = target.settings
    return any(
        grant.enabled
        and (
            settings.entra_enabled
            or (settings.keys_enabled and grant.keys_allowed and not grant.is_group_grant)
        )
        for grant in target.grants
    )


def denied_access_snapshot(snapshot: ModelAccessSnapshot) -> ModelAccessSnapshot:
    return snapshot.model_copy(
        update={
            "settings": ModelAccessSettings(keys_enabled=False, entra_enabled=False),
            "grants": [grant.model_copy(update={"enabled": False}) for grant in snapshot.grants],
            # Nothing is recorded about a call that's always refused, and a record that kept tags
            # after an unpublish couldn't be read by a version from before them (ADR 0048).
            "tags": [],
        }
    )
