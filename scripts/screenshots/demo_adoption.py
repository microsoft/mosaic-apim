"""Seed fictional rules for new models, and what they hold, for the console's New models pages.

Everything comes from MOSAIC's own services. The switch is turned on, two more fictional models are
published, and the real worker then holds them for the cost centers whose rules match. The captures
add this on demand, because it changes the models and notices that every other page shows.
"""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import FastAPI
from mosaic_api.cost_centers import PersonLimits, PooledQuota
from mosaic_api.domain import EntitlementResource, EntitlementResourceKind
from mosaic_api.model_adoption import (
    AdoptedAccess,
    Adoption,
    AdoptionApproval,
    AdoptionBounds,
    AdoptionMode,
    AdoptionPolicySave,
    AdoptionRule,
    AdoptionSettingsUpdate,
    ClassBound,
    ExplicitLimits,
)
from mosaic_api.model_classes import ModelClassChoice, ModelClassSettingsUpdate
from mosaic_api.services.adoption_review import AdoptionReviewService
from mosaic_api.services.adoption_worker import AdoptionWorker
from mosaic_api.services.directory import Actor
from mosaic_api.services.model_adoption import ModelAdoptionService

BOUNDS = AdoptionBounds(
    classes=[
        ClassBound(class_key="frontier", most="hold"),
        ClassBound(class_key="standard", most="hold"),
        ClassBound(class_key="small", most="add"),
    ],
    automatic_access_allowed=True,
    max_person_tokens_per_minute=50_000,
    max_pooled_monthly_tokens=200_000_000,
    max_input_price=10,
    max_output_price=40,
)
# Display name, and the class that someone gives it.
NEW_MODELS = {"o3-mini": "small", "Mistral Large": "standard"}


def _rule(
    name: str,
    classes: list[str],
    mode: AdoptionMode,
    access: AdoptedAccess | None,
    tokens: int,
    pool: int,
) -> AdoptionRule:
    return AdoptionRule(
        name=name,
        classes=classes,
        mode=mode,
        access=access,
        limits=ExplicitLimits(
            person=PersonLimits(tokens_per_minute=tokens),
            pool=PooledQuota(monthly_tokens=pool),
        ),
    )


SUPPORT_SMALL = _rule("Small models", ["small"], "add", "automatic", 20_000, 50_000_000)
BIGGER = ["standard", "frontier"]
RULES: dict[str, list[AdoptionRule]] = {
    "CS-110": [
        SUPPORT_SMALL,
        _rule("Bigger models", BIGGER, "hold", "requestOnly", 10_000, 20_000_000),
    ],
    "FIN-310": [
        _rule("Everyday models", ["small", "standard"], "hold", "requestOnly", 8_000, 10_000_000)
    ],
    "CLM-520": [_rule("Small models", ["small"], "add", "requestOnly", 15_000, 30_000_000)],
}


async def seed_new_model_rules(
    app: FastAPI,
    services: Any,
    estate: Any,
    actor: Actor,
    publish: Callable[[str], Awaitable[str]],
) -> None:
    """``publish`` publishes one of ``NEW_MODELS`` and returns its model API's ID."""

    state = app.state
    # On the demo's own services, which never call Azure.
    rules = ModelAdoptionService(
        state.model_adoption_repository,
        centers=state.cost_center_repository,
        classes=state.model_class_service,
        gateways=state.gateway_repository,
        environments=state.environment_repository,
        budgets=state.budget_repository,
        pricing=services.pricing,
        entitlements=services.entitlements,
    )
    review = AdoptionReviewService(
        state.model_adoption_repository,
        adoption=rules,
        centers=state.cost_center_repository,
        gateways=state.gateway_repository,
        budgets=state.budget_repository,
        entitlements=services.entitlements,
    )
    state.model_adoption_service, state.adoption_review_service = rules, review

    current = await rules.settings(actor)
    await rules.update_settings(
        actor,
        AdoptionSettingsUpdate(expected_revision=current.revision, enabled=True, bounds=BOUNDS),
    )
    for code, written in RULES.items():
        await rules.save_policy(
            actor,
            estate.cost_centers[code],
            AdoptionPolicySave(enabled=True, enable_confirmed=True, rules=written),
        )
    # A model published in the same second as the switch can be taken for an older one.
    await asyncio.sleep(1.1)
    published = {await publish(name): key for name, key in NEW_MODELS.items()}
    made = {
        item.id: item for item in await state.gateway_repository.list_model_apis(actor.tenant_id)
    }
    classes = await state.model_class_service.get(actor)
    await state.model_class_service.save(
        actor,
        ModelClassSettingsUpdate(
            revision=classes.revision,
            classes=classes.classes,
            assignments=[
                *(
                    ModelClassChoice(
                        resource=item.resource,
                        class_key=item.class_key,
                        model_created_at=item.model_created_at,
                    )
                    for item in classes.assignments
                ),
                *(
                    ModelClassChoice(
                        resource=EntitlementResource(
                            kind=EntitlementResourceKind.MODEL_API, id=model_id
                        ),
                        class_key=key,
                        model_created_at=made[model_id].created_at,
                    )
                    for model_id, key in published.items()
                ),
            ],
        ),
    )
    worker = AdoptionWorker(
        state.model_adoption_repository,
        adoption=rules,
        review=review,
        centers=state.cost_center_repository,
        budgets=state.budget_repository,
        entitlements=services.entitlements,
        tenant_id=actor.tenant_id,
    )
    for _ in NEW_MODELS:
        await worker.run()
    held = await review.list_adoptions(actor)

    def find(model: str, code: str) -> Adoption:
        return next(
            item
            for item in held
            if item.model_name == model and item.cost_center_id == estate.cost_centers[code]
        )

    approved = find("o3-mini", "FIN-310")
    await review.approve(actor, approved.id, AdoptionApproval(expected_digest=approved.digest))
    # Customer Support rewrites a rule after its model was held, so one of them says so.
    support = await rules.get_policy(actor, estate.cost_centers["CS-110"])
    await rules.save_policy(
        actor,
        support.cost_center_id,
        AdoptionPolicySave(
            expected_version=support.version,
            enabled=True,
            enable_confirmed=True,
            rules=[
                SUPPORT_SMALL,
                _rule("Bigger models", BIGGER, "hold", "requestOnly", 6_000, 20_000_000),
            ],
        ),
    )
    await review.check(actor, find("Mistral Large", "CS-110").id)
