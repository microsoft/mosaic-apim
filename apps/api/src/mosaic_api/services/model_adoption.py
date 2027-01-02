"""Saves and previews cost centers' rules for new models. See ADR 0058.

Nothing here adds a model, or changes a cost center, a grant, a publication or a gateway. The
preview, the worker (``adoption_worker``) and the check of a held add (``adoption_review``) all read
the facts and decide here, so they give the same answer.
"""

import asyncio
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

import structlog

from mosaic_api.budgets import budget_id
from mosaic_api.cost_centers import (
    CostCenter,
    CostCenterBook,
    CostCenterResourceAccess,
    CostCenterResourceAccessMode,
    exact_resource_key,
)
from mosaic_api.domain import (
    AuditEvent,
    EntitlementResource,
    EntitlementResourceKind,
    Publication,
    new_id,
    utc_now,
)
from mosaic_api.environments import is_production
from mosaic_api.errors import ConflictError, DomainError, NotFoundError, ValidationError
from mosaic_api.model_adoption import (
    AdoptionDecision,
    AdoptionPolicy,
    AdoptionPolicyPreviewRequest,
    AdoptionPolicySave,
    AdoptionPolicyView,
    AdoptionPreview,
    AdoptionPreviewItem,
    AdoptionRule,
    AdoptionSettings,
    AdoptionSettingsUpdate,
    adoption_policy_id,
    adoption_settings_id,
)
from mosaic_api.model_classes import ModelClassSettingsView
from mosaic_api.pricing import deployment_key
from mosaic_api.repositories import (
    BudgetRepository,
    CostCenterRepository,
    EnvironmentRepository,
    GatewayRepository,
)
from mosaic_api.repositories.model_adoption import CHANGED, ModelAdoptionRepository
from mosaic_api.services.adoption_rules import (
    ModelFacts,
    Proposal,
    bound_checks,
    decide,
    effective_bounds,
    looser_bounds,
    propose,
    rule_limits,
)
from mosaic_api.services.cost_centers import load_book
from mosaic_api.services.directory import Actor
from mosaic_api.services.entitlements import EntitlementService, GovernedRecords
from mosaic_api.services.environments import load_environment_catalog
from mosaic_api.services.model_access import leased_write, model_api_offered, scope_lease
from mosaic_api.services.model_classes import (
    ADOPTION_BUSY,
    ADOPTION_SCOPE,
    ModelClassService,
    classes_by_model,
)
from mosaic_api.services.policy_capabilities import person_limit_policies, pooled_limit_policies
from mosaic_api.services.pricing import PricingService
from mosaic_api.tags import resource_place

logger = structlog.get_logger()

# Each model that a rule matches costs the checks a real add would make.
MAX_PREVIEWED = 50
MAX_GONE_NAMED = 10


@dataclass(frozen=True)
class PublishedModel:
    facts: ModelFacts
    publication: Publication
    # The model record's own, which no later change moves.
    created_at: datetime
    # When it got the class it has now.
    class_set_at: datetime | None = None


class ModelAdoptionService:
    def __init__(
        self,
        repository: ModelAdoptionRepository,
        *,
        centers: CostCenterRepository,
        classes: ModelClassService,
        gateways: GatewayRepository,
        environments: EnvironmentRepository,
        budgets: BudgetRepository,
        pricing: PricingService,
        entitlements: EntitlementService,
        always_running: bool = False,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._repository = repository
        self._centers = centers
        self._classes = classes
        self._gateways = gateways
        self._environments = environments
        self._budgets = budgets
        self._pricing = pricing
        self._entitlements = entitlements
        self._always_running = always_running
        self._clock = clock

    # -- switches and bounds --------------------------------------------------------------------

    async def current_settings(self, tenant_id: str) -> AdoptionSettings:
        return await self._repository.get_settings(tenant_id) or AdoptionSettings(
            id=adoption_settings_id(tenant_id), tenant_id=tenant_id
        )

    async def settings(self, actor: Actor) -> AdoptionSettings:
        """The switches and bounds, without cost centers deleted since they were saved."""

        settings, book = await asyncio.gather(
            self.current_settings(actor.tenant_id), load_book(self._centers, actor.tenant_id)
        )
        return _shown(settings, book)

    def lease(self, tenant_id: str) -> AbstractAsyncContextManager[str]:
        """Held by every save of classes, bounds or rules, and by every approval, because each
        checks what the others hold."""

        return scope_lease(self._gateways, tenant_id, ADOPTION_SCOPE, busy_message=ADOPTION_BUSY)

    async def _commit[R: (AdoptionSettings, AdoptionPolicy)](
        self, record: R, audit: AuditEvent, lease: str, reason: str
    ) -> R:
        """Save over the version that was read, while the lease still holds."""

        async with leased_write(
            self._gateways, record.tenant_id, ADOPTION_SCOPE, lease
        ) as fence:
            try:
                return await self._repository.save(record, audit, fence)
            except ConflictError as exc:
                raise ConflictError(CHANGED, details={"reason": reason}) from exc

    async def update_settings(
        self, actor: Actor, payload: AdoptionSettingsUpdate
    ) -> AdoptionSettings:
        if payload.automation_enabled or payload.contacts_may_write:
            raise ConflictError(
                "This can't be turned on yet. MOSAIC can hold new models for administrators to "
                "approve, but it can't add one without asking or let contacts write rules.",
                details={"reason": "notBuilt"},
            )
        async with self.lease(actor.tenant_id) as lease:
            return await self._update_settings(actor, payload, lease)

    async def _update_settings(
        self, actor: Actor, payload: AdoptionSettingsUpdate, lease: str
    ) -> AdoptionSettings:
        current, book, classes = await asyncio.gather(
            self.current_settings(actor.tenant_id),
            load_book(self._centers, actor.tenant_id),
            self._classes.get(actor),
        )
        if current.revision != payload.expected_revision:
            raise ConflictError(CHANGED, details={"reason": "adoptionSettingsChanged"})
        _require_classes(
            classes,
            [
                item.class_key
                for named in (
                    payload.bounds.classes,
                    *(own.classes for own in payload.center_bounds),
                )
                for item in named or []
            ],
        )
        for own in payload.center_bounds:
            center = book.get(own.cost_center_id)
            if center is None:
                raise ValidationError(
                    "One of these cost centers no longer exists. Reload and try again.",
                    details={"reason": "unknownCostCenter", "costCenterId": own.cost_center_id},
                )
            looser = looser_bounds(payload.bounds, own)
            # One saved before stays, so tightening the tenant's bounds is never refused. It
            # changes nothing, because the stricter bound is the one that counts.
            if looser and own != current.own(own.cost_center_id):
                raise ValidationError(
                    f"{center.name}'s own bounds can only be stricter than the tenant's.",
                    details={
                        "reason": "looserThanTenant",
                        "costCenterId": center.id,
                        "fields": looser,
                    },
                )
        now = self._clock()
        updated = current.model_copy(
            update={
                "enabled": payload.enabled,
                # Only a model made after this is new. Saving again while it's on doesn't move it.
                "started_at": (
                    now if payload.enabled and not current.enabled else current.started_at
                ),
                "bounds": payload.bounds,
                "center_bounds": payload.center_bounds,
                "revision": current.revision + 1,
                "updated_by": actor.object_id,
                "updated_at": now,
            }
        )
        committed = await self._commit(
            updated,
            adoption_audit(
                actor,
                "modelAdoption.settingsUpdated",
                updated.id,
                {
                    "revision": updated.revision,
                    "enabled": updated.enabled,
                    "startedAt": updated.started_at.isoformat() if updated.started_at else None,
                    "automationEnabled": updated.automation_enabled,
                    "contactsMayWrite": updated.contacts_may_write,
                    **_bounds_changed(current, updated),
                },
            ),
            lease,
            "adoptionSettingsChanged",
        )
        return _shown(committed, book)

    # -- a cost center's rules ------------------------------------------------------------------

    async def list_policies(self, actor: Actor) -> list[AdoptionPolicyView]:
        policies, book = await asyncio.gather(
            self._repository.list_policies(actor.tenant_id),
            load_book(self._centers, actor.tenant_id),
        )
        return [_versioned(item) for item in policies if book.get(item.cost_center_id)]

    async def get_policy(self, actor: Actor, cost_center_id: str) -> AdoptionPolicyView:
        return _versioned(await self._policy(actor, cost_center_id))

    async def _policy(self, actor: Actor, cost_center_id: str) -> AdoptionPolicy:
        await self._center(actor, cost_center_id)
        policy = await self._repository.get_policy(actor.tenant_id, cost_center_id)
        if policy is None:
            raise NotFoundError("This cost center has no rules for new models")
        return policy

    async def _center(self, actor: Actor, cost_center_id: str) -> CostCenter:
        book: CostCenterBook = await load_book(self._centers, actor.tenant_id)
        center = book.get(cost_center_id)
        if center is None:
            raise NotFoundError("Cost center not found", details={"id": cost_center_id})
        return center

    async def save_policy(
        self, actor: Actor, cost_center_id: str, payload: AdoptionPolicySave
    ) -> AdoptionPolicyView:
        async with self.lease(actor.tenant_id) as lease:
            return await self._save_policy(actor, cost_center_id, payload, lease)

    async def _save_policy(
        self, actor: Actor, cost_center_id: str, payload: AdoptionPolicySave, lease: str
    ) -> AdoptionPolicyView:
        center = await self._center(actor, cost_center_id)
        current, settings, classes = await asyncio.gather(
            self._repository.get_policy(actor.tenant_id, center.id),
            self.current_settings(actor.tenant_id),
            self._classes.get(actor),
        )
        if (current.etag if current else None) != payload.expected_version:
            raise ConflictError(CHANGED, details={"reason": "adoptionPolicyChanged"})
        if payload.enabled and not payload.enable_confirmed:
            raise ValidationError(
                "Confirm what these rules may do before turning them on",
                details={"reason": "confirmationRequired"},
            )
        _require_access(payload.rules, center)
        _require_classes(classes, [key for rule in payload.rules for key in rule.classes])
        self._require_within_bounds(payload.rules, center, settings)
        now = self._clock()
        policy = AdoptionPolicy(
            id=adoption_policy_id(actor.tenant_id, center.id),
            tenant_id=actor.tenant_id,
            etag=current.etag if current else None,
            created_at=current.created_at if current else now,
            updated_at=now,
            cost_center_id=center.id,
            revision=current.revision + 1 if current else 1,
            enabled=payload.enabled,
            rules=payload.rules,
            saved_by=actor.object_id,
            saved_as="administrator",
            saved_at=now,
        )
        committed = await self._commit(
            policy,
            adoption_audit(
                actor,
                f"modelAdoptionPolicy.{'updated' if current else 'created'}",
                policy.id,
                {
                    **_described(policy),
                    "savedAs": policy.saved_as,
                    "boundsRevision": settings.revision,
                },
            ),
            lease,
            "adoptionPolicyChanged",
        )
        return _versioned(committed)

    @staticmethod
    def _require_within_bounds(
        rules: Sequence[AdoptionRule], center: CostCenter, settings: AdoptionSettings
    ) -> None:
        bounds = effective_bounds(settings.bounds, settings.own(center.id))
        held = {item.class_key for item in bounds.classes if item.most == "hold"}
        problems: dict[tuple[str, str], None] = {}
        for rule in rules:
            person, pool = rule_limits(rule, center)
            for key in rule.classes:
                for check in bound_checks(key, rule.access, person, pool, bounds):
                    problems[(rule.name, check.message)] = None
                if rule.mode == "add" and key in held:
                    problems[
                        (rule.name, f"The bounds hold every {key} model for approval.")
                    ] = None
        if problems:
            raise ValidationError(
                "These rules go past what an administrator allows.",
                details={
                    "reason": "outsideBounds",
                    "problems": [{"rule": name, "message": text} for name, text in problems],
                },
            )

    async def delete_policy(
        self, actor: Actor, cost_center_id: str, expected_version: str
    ) -> None:
        async with self.lease(actor.tenant_id) as lease:
            policy = await self._policy(actor, cost_center_id)
            changed = ConflictError(CHANGED, details={"reason": "adoptionPolicyChanged"})
            if policy.etag != expected_version:
                raise changed
            audit = adoption_audit(
                actor, "modelAdoptionPolicy.removed", policy.id, _described(policy)
            )
            async with leased_write(
                self._gateways, actor.tenant_id, ADOPTION_SCOPE, lease
            ) as fence:
                try:
                    await self._repository.delete_policy(policy, audit, fence)
                except ConflictError as exc:
                    raise changed from exc

    # -- the preview ----------------------------------------------------------------------------

    async def preview(
        self, actor: Actor, cost_center_id: str, payload: AdoptionPolicyPreviewRequest
    ) -> AdoptionPreview:
        """What these rules would do with each published model, if it were published now.

        Reads only. Nothing is saved, and no model, cost center or gateway changes. The tenant's
        lists are read once, however many models there are.
        """

        center = await self._center(actor, cost_center_id)
        _require_access(payload.rules, center)
        records = self._entitlements.governed_records(actor.tenant_id)
        settings, published, budget = await asyncio.gather(
            self.current_settings(actor.tenant_id),
            self.published_models(actor.tenant_id, records),
            self._budgets.get_budget(actor.tenant_id, budget_id(actor.tenant_id, center.id)),
        )
        models = await self.classified(actor, published)
        stale = await self.stale_limits(center, records)
        if payload.resource is not None:
            asked = exact_resource_key(payload.resource)
            models = [item for item in models if exact_resource_key(item.facts.resource) == asked]
            if not models:
                raise ValidationError(
                    "MOSAIC doesn't publish that model by itself, so no rule can cover it.",
                    details={"reason": "unknownModel"},
                )
        classified = [item for item in models if item.facts.class_key is not None]
        end = payload.skip + MAX_PREVIEWED
        on = settings.model_copy(update={"enabled": True, "automation_enabled": True})
        items: list[AdoptionPreviewItem] = []
        for model in await self.priced(actor.tenant_id, classified[payload.skip : end]):
            proposal = propose(payload.rules, center, model)
            refused = (
                [*stale, *await self.refused(actor, center, model.resource, proposal, records)]
                if isinstance(proposal, Proposal)
                else []
            )

            def answer(
                using: AdoptionSettings,
                rules_enabled: bool,
                model: ModelFacts = model,
                proposal: Proposal | str = proposal,
                refused: list[str] = refused,
            ) -> AdoptionDecision:
                return self.decide(
                    using,
                    center,
                    model,
                    proposal,
                    refused,
                    has_budget=budget is not None,
                    rules_enabled=rules_enabled,
                )

            found = proposal if isinstance(proposal, Proposal) else None
            items.append(
                AdoptionPreviewItem(
                    resource=model.resource,
                    model_name=model.name,
                    class_key=model.class_key or "",
                    rule=found.rule.name if found else None,
                    access=found.access if found else None,
                    person=found.person if found else None,
                    pool=found.pool if found else None,
                    decision=answer(settings, payload.enabled),
                    when_on=answer(on, True),
                )
            )
        return AdoptionPreview(
            items=items,
            unclassified_models=len(models) - len(classified),
            next_skip=end if len(classified) > end else None,
        )

    def decide(
        self,
        settings: AdoptionSettings,
        center: CostCenter,
        model: ModelFacts,
        proposal: Proposal | str,
        refused: Sequence[str],
        *,
        has_budget: bool,
        rules_enabled: bool = True,
    ) -> AdoptionDecision:
        return decide(
            settings,
            rules_enabled=rules_enabled,
            bounds=effective_bounds(settings.bounds, settings.own(center.id)),
            center=center,
            model=model,
            proposal=proposal,
            refused=refused,
            has_budget=has_budget,
            # Nothing is added without asking yet, and what a person approved doesn't count.
            recent_adds=0,
            always_running=self._always_running,
        )

    async def published_models(
        self, tenant_id: str, records: GovernedRecords
    ) -> list[PublishedModel]:
        """Every model MOSAIC publishes by itself, without its class or its price.

        Pools' models can't be adopted by rule yet.
        """

        apis, published, on, catalog = await asyncio.gather(
            records.model_apis(),
            records.publications(),
            records.gateways(),
            load_environment_catalog(self._environments, tenant_id),
        )
        found: list[PublishedModel] = []
        for api in apis.values():
            publication = published.get(api.publication_id or "")
            if publication is None or not model_api_offered(api, publication):
                continue
            resource = EntitlementResource(kind=EntitlementResourceKind.MODEL_API, id=api.id)
            gateway = on.get(api.gateway_id)
            environment = gateway.environment if gateway else None
            facts = ModelFacts(
                resource=resource,
                name=api.display_name,
                provider=publication.provider,
                class_key=None,
                published=True,
                government="government"
                in {publication.azure_cloud, gateway.azure_cloud if gateway else None},
                production=is_production(catalog, environment) if environment else None,
            )
            found.append(PublishedModel(facts, publication, api.created_at))
        return sorted(
            found, key=lambda item: (item.facts.name.casefold(), item.facts.resource.id)
        )

    async def classified(
        self, actor: Actor, models: Sequence[PublishedModel]
    ) -> list[PublishedModel]:
        """These models with the class each has now.

        Classes are read apart from the models, so each is matched to the exact model.
        """

        given = classes_by_model((await self._classes.get(actor)).assignments)
        found: list[PublishedModel] = []
        for item in models:
            has = given.get((resource_place(item.facts.resource), item.created_at))
            facts = replace(item.facts, class_key=has.class_key if has else None)
            found.append(replace(item, facts=facts, class_set_at=has.set_at if has else None))
        return found

    async def priced(self, tenant_id: str, models: Sequence[PublishedModel]) -> list[ModelFacts]:
        """These models with today's price, reading only the endpoints they're deployed on."""

        if not models:
            return []
        pricer = await self._pricing.pricer(
            tenant_id, {item.publication.model_endpoint_id for item in models}
        )
        today = self._clock().astimezone(UTC).date()
        priced: list[ModelFacts] = []
        for item in models:
            key = deployment_key(
                item.publication.model_endpoint_id, item.publication.deployment_name
            )
            rate = pricer.rate(key, today)
            # Reserved capacity has no price for a token, so a person decides about it.
            entry = rate.entry if rate.kind == "tokens" else None
            priced.append(
                replace(
                    item.facts,
                    input_price=entry.input_per_million if entry else None,
                    output_price=entry.output_per_million if entry else None,
                )
            )
        return priced

    @staticmethod
    async def stale_limits(center: CostCenter, records: GovernedRecords) -> list[str]:
        """Which of the cost center's own limits would stop any add, because their target is gone.

        By hand, limits are saved as one list, so one that names something gone stops them all.
        ``require_limit_target`` says the same, with a read for each limit.
        """

        gone: list[str] = []
        for limit in center.limits:
            resource = limit.resource
            where = ""
            if resource.kind == EntitlementResourceKind.MODEL_API:
                kind, known = "a model", resource.id in await records.model_apis()
            elif resource.kind == EntitlementResourceKind.POOL_MODEL:
                pool = (await records.model_pools()).get(resource.scope_id or "")
                kind = "a model"
                known = pool is not None and any(item.id == resource.id for item in pool.models)
                where = f" in the pool {pool.display_name if pool else resource.scope_id}"
            else:
                kind, known = "an MCP server", resource.id in await records.mcp_servers()
            if not known:
                gone.append(
                    f"{center.name} has a limit on {kind}{where} that MOSAIC no longer has. "
                    f"Remove that limit first. Its ID is {resource.id}."
                )
        if len(gone) > MAX_GONE_NAMED:
            # Each of these is saved with every add it blocks.
            more = len(gone) - MAX_GONE_NAMED
            gone = [*gone[:MAX_GONE_NAMED], f"{more} more of its limits are like that."]
        return gone

    async def refused(
        self,
        actor: Actor,
        center: CostCenter,
        resource: EntitlementResource,
        proposal: Proposal,
        records: GovernedRecords,
    ) -> list[str]:
        """What stops an administrator making the same add by hand. These checks only read.

        They get the cost center as it would be, with everything it has now. By hand, a setting it
        already has that is no longer valid stops the next one too.
        """

        limit = proposal.limit(resource)
        if limit is None:
            return []
        changes: dict[str, Any] = {"limits": [*center.limits, limit]}
        if proposal.access is not None:
            changes["resource_access"] = [
                *center.resource_access,
                CostCenterResourceAccess(
                    resource=resource, mode=CostCenterResourceAccessMode(proposal.access)
                ),
            ]
        try:
            await self._entitlements.validate_cost_center_access(
                actor, center.model_copy(update=changes), records=records
            )
            await self._entitlements.require_resource_limit_policies(
                actor,
                resource,
                person_limit_policies(limit.person, field_prefix="limits.person")
                + pooled_limit_policies(
                    limit.pool.monthly_tokens if limit.pool else None,
                    limit.pool.monthly_calls if limit.pool else None,
                    field_prefix="limits.pool",
                ),
            )
        except DomainError as error:
            return [error.message]
        return []


def _require_access(rules: Sequence[AdoptionRule], center: CostCenter) -> None:
    for rule in rules:
        if (rule.access is None) != center.is_general:
            raise ValidationError(
                "In General, a rule sets limits only, because anyone can ask for any model there."
                if center.is_general
                else f"Choose how members get the models the rule {rule.name} adds.",
                details={"reason": "ruleAccess", "rule": rule.name},
            )


def _require_classes(classes: ModelClassSettingsView, named: Sequence[str]) -> None:
    unknown = sorted(set(named) - {item.key for item in classes.classes})
    if unknown:
        raise ValidationError(
            "One of these classes no longer exists. Reload and try again.",
            details={"reason": "unknownClass", "classes": unknown},
        )


def _shown(settings: AdoptionSettings, book: CostCenterBook) -> AdoptionSettings:
    kept = [item for item in settings.center_bounds if book.get(item.cost_center_id)]
    return settings.model_copy(update={"center_bounds": kept})


def _versioned(policy: AdoptionPolicy) -> AdoptionPolicyView:
    return AdoptionPolicyView(**policy.model_dump(by_alias=False), version=policy.etag or "")


def _json(record: Any) -> Any:
    return record.model_dump(mode="json", by_alias=True, exclude_none=True)


def _differences(old: Mapping[str, Any], new: Mapping[str, Any]) -> dict[str, Any]:
    return {
        name: {"from": old.get(name), "to": new.get(name)}
        for name in sorted({*old, *new})
        if old.get(name) != new.get(name)
    }


def _bounds_changed(before: AdoptionSettings, after: AdoptionSettings) -> dict[str, Any]:
    """Each bound that changed, before and after. Cost centers whose bounds didn't are left out."""

    old, new = (
        {item.cost_center_id: _json(item) for item in side.center_bounds}
        for side in (before, after)
    )
    centers = []
    for center in sorted({*old, *new}):
        if old.get(center) == new.get(center):
            continue
        fields = _differences(old.get(center, {}), new.get(center, {}))
        fields.pop("costCenterId", None)
        change = "added" if center not in old else "changed" if center in new else "removed"
        centers.append({"costCenterId": center, "change": change, "fields": fields})
    changes = {
        "bounds": _differences(_json(before.bounds), _json(after.bounds)),
        "centerBounds": centers,
    }
    return {name: value for name, value in changes.items() if value}


def _described(policy: AdoptionPolicy) -> dict[str, Any]:
    """The rules as they were, without the names people typed."""

    return {
        "costCenterId": policy.cost_center_id,
        "revision": policy.revision,
        "enabled": policy.enabled,
        "rules": [
            item.model_dump(mode="json", by_alias=True, exclude_none=True, exclude={"name"})
            for item in policy.rules
        ],
    }


def adoption_audit(
    actor: Actor, action: str, record_id: str, details: Mapping[str, Any]
) -> AuditEvent:
    return AuditEvent(
        id=new_id("audit"),
        tenant_id=actor.tenant_id,
        action=action,
        resource_type="modelAdoption",
        resource_id=record_id,
        actor_object_id=actor.object_id,
        details=dict(details),
    )
