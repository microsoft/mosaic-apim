"""Governed access to model pools: grants on pool models, and the keys they share (ADR 0024).

A grant names one pool model, with its pool as the resource's scope. Runtime state is derived from
the pool's applied snapshot, never from a stored annotation, exactly as a publication's grants are.
"""

from mosaic_api.domain import (
    BindingSource,
    Entitlement,
    EntitlementResourceKind,
    EntitlementRuntime,
    EntitlementSubjectKind,
    KeySharedModel,
    ModelAccessSettings,
    Principal,
    PublicationStatus,
)
from mosaic_api.model_pools import (
    ModelPool,
    ModelPoolVisibility,
    PoolAccessGrant,
    PoolAccessSnapshot,
    pool_key_name,
)
from mosaic_api.repositories import GatewayRepository
from mosaic_api.services.model_access import (
    CostCenterIntent,
    entitlement_intent_digest,
    grant_key_display_name,
)


def is_pool_model_entitlement(entitlement: Entitlement) -> bool:
    return entitlement.resource.kind == EntitlementResourceKind.POOL_MODEL


async def entitlement_model_pool(
    repository: GatewayRepository, entitlement: Entitlement
) -> ModelPool | None:
    """The pool a pool model grant's scope names, whether or not it still has the model.

    A removed model's grant still needs its pool: the gateway may serve the model until the pool
    is applied again.
    """

    if not is_pool_model_entitlement(entitlement) or not entitlement.resource.scope_id:
        return None
    return await repository.get_model_pool(entitlement.tenant_id, entitlement.resource.scope_id)


def pool_model_listed(pool: ModelPool | None, pool_model_id: str) -> bool:
    """Whether an administrator made the pool model discoverable in the portal's catalog."""

    if pool is None or pool.visibility != ModelPoolVisibility.LISTED:
        return False
    model = pool.pool_model(pool_model_id)
    return model is not None and model.listed


def pool_model_offered(pool: ModelPool | None, pool_model_id: str) -> bool:
    """Whether end users may be offered the pool model, to request or to connect to.

    Only a governed pool's models are, and only while its gateway serves them. Before an
    administrator opts a pool into governed access, it's reachable only through its bootstrap
    subscription, as ADR 0024 says.
    """

    return (
        pool is not None and pool.governed_access is not None and pool.serves_model(pool_model_id)
    )


def applied_pool_grant(pool: ModelPool, entitlement_id: str) -> PoolAccessGrant | None:
    if pool.applied_access is None:
        return None
    return next(
        (grant for grant in pool.applied_access.grants if grant.entitlement_id == entitlement_id),
        None,
    )


def entitlement_key_name(pool: ModelPool, entitlement: Entitlement) -> str | None:
    """The key a direct grant shares with the subject's other grants under its cost center."""

    if entitlement.subject.kind not in {
        EntitlementSubjectKind.USER,
        EntitlementSubjectKind.APPLICATION,
    }:
        return None
    return pool_key_name(
        pool.tenant_id, pool.id, entitlement.subject.id, entitlement.cost_center_id
    )


def pool_key_display_name(pool: ModelPool, grants: list[PoolAccessGrant]) -> str:
    """What API Management calls a key: whose it is and the cost center it charges.

    Every grant sharing a key has the same subject and cost center, so any of them says it.
    """

    if not grants:
        return pool.display_name[:100]
    first = min(grants, key=lambda grant: grant.entitlement_id)
    return grant_key_display_name(first.display_name, first.cost_center_code)


def key_shared_models(
    pool: ModelPool, key_name: str | None, entitlement_id: str
) -> list[KeySharedModel]:
    """The pool's other models a grant's key unlocks, as the pool's last apply enforces them.

    Rotating or deleting the key affects each of them, so the portal names them first.
    """

    if key_name is None or pool.applied_access is None:
        return []
    current = applied_pool_grant(pool, entitlement_id)
    shared: dict[str, KeySharedModel] = {}
    for grant in pool.applied_access.key_grants().get(key_name, []):
        if (
            grant.entitlement_id == entitlement_id
            or not grant.enabled
            or grant.revoked
            or (current is not None and grant.pool_model_id == current.pool_model_id)
        ):
            continue
        model = pool.pool_model(grant.pool_model_id)
        if model is not None:
            shared[model.id] = KeySharedModel(
                pool_model_id=model.id,
                display_name=model.display_name,
                public_name=model.public_name,
            )
    return sorted(shared.values(), key=lambda item: (item.public_name, item.pool_model_id))


def pool_grant_needs_retention(pool: ModelPool, entitlement_id: str) -> bool:
    """Whether a grant must stay until an apply has taken its access away.

    A key is shared, so deleting a disabled grant never orphans it: the key stays the pool's,
    suspended unless another of its grants is enabled, until every grant it serves is revoked or
    the pool is unpublished.
    """

    grant = applied_pool_grant(pool, entitlement_id)
    return (
        (grant is not None and grant.enabled)
        or pool.status == PublicationStatus.APPLYING
        or pool.access_state in {"applying", "unknown"}
    )


def decorate_pool_entitlement(
    entitlement: Entitlement,
    pool: ModelPool | None,
    principal: Principal | None,
    *,
    locked: bool = False,
    cost_center: CostCenterIntent | None = None,
) -> Entitlement:
    """Derive a pool model grant's runtime state from its pool's trusted state."""

    if (
        pool is None
        or (pool.governed_access is None and pool.applied_access is None)
        or entitlement.subject.kind == EntitlementSubjectKind.GROUP
        or not is_pool_model_entitlement(entitlement)
        or entitlement.resource.scope_id != pool.id
    ):
        return entitlement.model_copy(update={"runtime": None})

    snapshot = pool.applied_access
    grant = applied_pool_grant(pool, entitlement.id)
    methods = snapshot.settings if snapshot else None
    # A pool model with applied grants can't be removed, so a grant whose model left the pool is
    # one an apply already revoked, or one that was never applied. No apply will grant it now.
    model_removed = pool.pool_model(entitlement.resource.id) is None
    status: str
    if pool.access_state == "unknown":
        status = "unknown"
    elif locked or pool.access_state == "applying":
        status = "applying"
    elif pool.access_state == "failed":
        status = "failed"
    elif snapshot is None:
        status = "pending"
    elif pool.status == PublicationStatus.DRAFT and not pool.created_resources():
        status = "revoked"
    elif grant is not None and grant.enabled and (not entitlement.enabled or model_removed):
        status = "revocationPending"
    elif model_removed:
        status = "revoked"
    elif (
        grant is None
        or principal is None
        or grant.intent_digest != entitlement_intent_digest(entitlement, principal, cost_center)
        or snapshot.settings != pool.governed_access
    ):
        status = "pending"
    elif not grant.enabled or not (
        snapshot.settings.keys_enabled or snapshot.settings.entra_enabled
    ):
        status = "revoked"
    else:
        status = "applied"
    key_name = entitlement_key_name(pool, entitlement)
    runtime = EntitlementRuntime(
        publication_id=pool.id,
        status=status,
        applied_methods=methods,
        subscription_name=grant.key_name if grant else None,
        key_exists=key_name is not None and pool.owns_key(key_name),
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
                    else pool.key_lifecycle.get(key_name or "", "pending")
                )
            )
            if pool.azure_cloud == "government"
            else None
        ),
        key_error=(
            "Key setup needs an administrator retry; no key has been revealed."
            if pool.key_lifecycle.get(key_name or "") == "failed"
            else None
        ),
        applied_at=pool.last_applied_at,
        error=pool.last_error,
    )
    if pool.azure_cloud == "government":
        runtime.key_exists = runtime.key_exists and runtime.key_state == "ready"
    binding = entitlement.binding
    if binding and binding.source == BindingSource.ORCHESTRATED and grant is None:
        binding = None
    return entitlement.model_copy(update={"runtime": runtime, "binding": binding})


def safe_pool_access_snapshot(pool: ModelPool, target: PoolAccessSnapshot) -> PoolAccessSnapshot:
    """What was applied, less the grants the reviewed plan ends. It never introduces access.

    A grant the plan only changes keeps what it had, and its key is on only if both snapshots
    allow it, as in ``safe_access_snapshot``.
    """

    previous = pool.applied_access
    if previous is None or pool.access_state == "unknown":
        return denied_pool_access_snapshot(target)
    ended = ended_pool_grants(previous, target)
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
    return PoolAccessSnapshot(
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
        token_metering=previous.token_metering,
        grants=grants,
        quotas=previous.quotas,
        tags=previous.tags,
    )


def ended_pool_grants(
    previous: PoolAccessSnapshot | None, target: PoolAccessSnapshot
) -> frozenset[str]:
    """The applied grants a reviewed plan takes away, or gives to someone else."""

    def identity(grant: PoolAccessGrant) -> tuple[str, str, str, str, str]:
        subject = grant.subject
        return (
            grant.entitlement_id, grant.pool_model_id, grant.object_id, subject.kind, subject.id
        )

    if previous is None:
        return frozenset()
    kept = {identity(grant) for grant in target.grants if grant.enabled}
    return frozenset(
        grant.entitlement_id
        for grant in previous.grants
        if grant.enabled and identity(grant) not in kept
    )


def ending_pool_keys(
    previous: PoolAccessSnapshot | None, target: PoolAccessSnapshot
) -> frozenset[str]:
    """The keys that must stay off if what was applied goes back, although the plan failed.

    One key can serve several models. A key that served a grant the plan ends would open that
    model again, so it's needed only if another grant it served is kept and still takes keys. A
    key that served no ended grant isn't here, even if the plan turns keys off.
    """

    if previous is None:
        return frozenset()
    ended = ended_pool_grants(previous, target)
    by_key = {
        grant.entitlement_id
        for grant in target.grants
        if target.settings.keys_enabled
        and grant.enabled
        and grant.keys_allowed
        and not grant.is_group_grant
    }
    return frozenset(
        name
        for name, grants in previous.key_grants().items()
        if (served := {grant.entitlement_id for grant in grants if grant.enabled}) & ended
        and not (served - ended) & by_key
    )


def pool_leaves_callers(target: PoolAccessSnapshot) -> bool:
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


def denied_pool_access_snapshot(snapshot: PoolAccessSnapshot) -> PoolAccessSnapshot:
    return snapshot.model_copy(
        update={
            "settings": ModelAccessSettings(keys_enabled=False, entra_enabled=False),
            "grants": [grant.model_copy(update={"enabled": False}) for grant in snapshot.grants],
            # As ``denied_access_snapshot`` does, and why.
            "tags": [],
        }
    )


__all__ = [
    "applied_pool_grant",
    "decorate_pool_entitlement",
    "denied_pool_access_snapshot",
    "ended_pool_grants",
    "entitlement_key_name",
    "entitlement_model_pool",
    "is_pool_model_entitlement",
    "key_shared_models",
    "pool_grant_needs_retention",
    "pool_key_display_name",
    "pool_leaves_callers",
    "pool_model_listed",
    "pool_model_offered",
    "safe_pool_access_snapshot",
]
