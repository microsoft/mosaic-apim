"""Reads and saves the tenant's model classes. See ADR 0058.

Saving writes one MOSAIC record. It changes no cost center, grant, publication or gateway.
"""

import asyncio
from collections.abc import Callable, Iterable
from datetime import datetime
from typing import Any

import structlog

from mosaic_api.domain import (
    AuditEvent,
    EntitlementResource,
    EntitlementResourceKind,
    new_id,
    utc_now,
)
from mosaic_api.errors import ConflictError, ValidationError
from mosaic_api.model_classes import (
    ModelClassAssignment,
    ModelClassSettings,
    ModelClassSettingsUpdate,
    ModelClassSettingsView,
    default_model_class_settings,
)
from mosaic_api.repositories import CostCenterRepository, GatewayRepository
from mosaic_api.repositories.model_adoption import ModelAdoptionRepository
from mosaic_api.services.cost_centers import load_book
from mosaic_api.services.directory import Actor
from mosaic_api.services.model_access import keep_lease, leased_write, scope_lease
from mosaic_api.tags import Place, resource_place

logger = structlog.get_logger()

CHANGED = "The model classes changed since you opened them. Reload and try again."
# Classes, bounds and rules name each other, so one save at a time may check and change them.
ADOPTION_SCOPE = "model-adoption"
ADOPTION_BUSY = "Someone is changing classes or rules for new models. Try again in a moment."


def classes_by_model(
    assignments: Iterable[ModelClassAssignment],
) -> dict[tuple[Place, datetime | None], ModelClassAssignment]:
    """Each class under the exact model it was given to: its place, and when its record was made.

    Anything that joins classes with models it read separately looks them up this way. By place
    alone, a model that was replaced between the two reads would get the old one's class.
    """

    return {(item.place, item.model_created_at): item for item in assignments}


class ModelClassService:
    def __init__(
        self,
        repository: CostCenterRepository,
        *,
        gateway_repository: GatewayRepository,
        adoption_repository: ModelAdoptionRepository,
    ) -> None:
        self._repository = repository
        self._gateways = gateway_repository
        self._adoption = adoption_repository

    async def get(self, actor: Actor) -> ModelClassSettingsView:
        """The saved classes, without models that have been removed since they were classified."""

        saved = await self._repository.get_model_class_settings(actor.tenant_id)
        return _view(
            saved or default_model_class_settings(actor.tenant_id),
            await self._models(actor.tenant_id),
        )

    async def _models(self, tenant_id: str) -> dict[Place, datetime | None]:
        """Every model a class can be given to, and when its record was made, where that's kept."""

        apis, pools = await asyncio.gather(
            self._gateways.list_model_apis(tenant_id), self._gateways.list_model_pools(tenant_id)
        )
        models: dict[Place, datetime | None] = {
            resource_place(
                EntitlementResource(kind=EntitlementResourceKind.MODEL_API, id=item.id)
            ): item.created_at
            for item in apis
        }
        for pool in pools:
            for model in pool.models:
                resource = EntitlementResource(
                    kind=EntitlementResourceKind.POOL_MODEL, id=model.id, scope_id=pool.id
                )
                models[resource_place(resource)] = None
        return models

    async def save(
        self, actor: Actor, request: ModelClassSettingsUpdate
    ) -> ModelClassSettingsView:
        """Replace every class over the revision that was read, and answer with what was saved.

        The lease keeps a class from being removed while a save of rules or bounds names it. The
        store refuses the write if another save landed after the read, or if the lease is gone.
        """

        async with scope_lease(
            self._gateways, actor.tenant_id, ADOPTION_SCOPE, busy_message=ADOPTION_BUSY
        ) as lease:
            return await self._save(actor, request, lease)

    async def _save(
        self, actor: Actor, request: ModelClassSettingsUpdate, lease: str
    ) -> ModelClassSettingsView:
        saved = await self._repository.get_model_class_settings(actor.tenant_id)
        if (saved.etag if saved else None) != request.revision:
            raise _changed()
        models = await self._models(actor.tenant_id)
        for choice in request.assignments:
            if choice.place not in models:
                raise ValidationError(
                    "One of these models no longer exists. Reload and try again.",
                    details={
                        "reason": "unknownModel",
                        "resource": choice.resource.model_dump(mode="json", by_alias=True),
                    },
                )
            if choice.model_created_at != models[choice.place]:
                raise ConflictError(
                    "One of these models was removed and published again since you read it. "
                    "Reload, and choose its class again.",
                    details={
                        "reason": "modelReplaced",
                        "resource": choice.resource.model_dump(mode="json", by_alias=True),
                    },
                )
        # Until someone saves, these are the classes everyone sees, and bounds can already name one.
        before = saved or default_model_class_settings(actor.tenant_id)
        current = _current(models)
        held = {item.place: item for item in before.assignments if current(item)}
        removed = {item.key for item in before.classes} - {item.key for item in request.classes}
        in_use = [item.class_key for item in held.values() if item.class_key in removed]
        if in_use:
            raise ConflictError(
                "Models still have a class you're removing. Give them another class, or none, "
                "and save that first.",
                details={
                    "reason": "classInUse",
                    "classes": sorted(set(in_use)),
                    "models": len(in_use),
                },
            )
        if removed and (named := removed & await self._named_by_rules(actor.tenant_id)):
            raise ConflictError(
                "Cost centers' rules, or the bounds on them, still name a class you're removing. "
                "Change those first.",
                details={"reason": "classInRules", "classes": sorted(named)},
            )
        now = utc_now()
        assignments = [
            kept
            if (kept := held.get(choice.place)) and kept.class_key == choice.class_key
            else ModelClassAssignment(
                resource=choice.resource,
                class_key=choice.class_key,
                model_created_at=models[choice.place],
                set_by=actor.object_id,
                set_at=now,
            )
            for choice in request.assignments
        ]
        settings = before.model_copy(
            update={"classes": request.classes, "assignments": assignments, "updated_at": now}
        )
        changes = _changes(before, settings, held)
        if saved is None:
            changes["firstSave"] = True
        if changes:
            audit = AuditEvent(
                id=new_id("audit"),
                tenant_id=actor.tenant_id,
                action="modelClasses.updated",
                resource_type="modelAdoption",
                resource_id=settings.id,
                actor_object_id=actor.object_id,
                details=changes,
            )
            async with leased_write(
                self._gateways, actor.tenant_id, ADOPTION_SCOPE, lease
            ) as fence:
                try:
                    settings = await self._repository.save_model_class_settings(
                        settings, audit, fence
                    )
                except ConflictError as exc:
                    raise _changed() from exc
            logger.info(
                "model_classes_updated",
                tenant_id=actor.tenant_id,
                classes=len(settings.classes),
                classified_models=len(settings.assignments),
            )
        else:
            # Nothing to write, but the answer says this is what's saved. That's only certain while
            # nobody else could have saved since it was read.
            await keep_lease(self._gateways, actor.tenant_id, ADOPTION_SCOPE, lease)
        return _view(settings, models)

    async def _named_by_rules(self, tenant_id: str) -> set[str]:
        """The classes that adoption rules and bounds name, in cost centers that still exist."""

        settings, policies, book = await asyncio.gather(
            self._adoption.get_settings(tenant_id),
            self._adoption.list_policies(tenant_id),
            load_book(self._repository, tenant_id),
        )
        named = {
            key
            for policy in policies
            if book.get(policy.cost_center_id)
            for rule in policy.rules
            for key in rule.classes
        }
        if settings is not None:
            named |= {item.class_key for item in settings.bounds.classes}
            named |= {
                item.class_key
                for own in settings.center_bounds
                if book.get(own.cost_center_id)
                for item in own.classes or []
            }
        return named


def _view(
    settings: ModelClassSettings, models: dict[Place, datetime | None]
) -> ModelClassSettingsView:
    current = _current(models)
    return ModelClassSettingsView(
        revision=settings.etag,
        classes=settings.classes,
        assignments=[item for item in settings.assignments if current(item)],
    )


def _changed() -> ConflictError:
    return ConflictError(CHANGED, details={"reason": "modelClassesChanged"})


def _current(models: dict[Place, datetime | None]) -> Callable[[ModelClassAssignment], bool]:
    """Whether the model that was classified is still the one its ID names, by when it was made."""

    def check(item: ModelClassAssignment) -> bool:
        return item.place in models and item.model_created_at == models[item.place]

    return check


def _changes(
    before: ModelClassSettings,
    after: ModelClassSettings,
    held: dict[Place, ModelClassAssignment],
) -> dict[str, Any]:
    """What an audit reader needs: class keys and models, and none of the text people typed."""

    old, new = ({item.key: item for item in side.classes} for side in (before, after))
    changes: dict[str, Any] = {
        "classesAdded": [key for key in new if key not in old],
        "classesRemoved": [key for key in old if key not in new],
        "classesEdited": [key for key in new if key in old and new[key] != old[key]],
    }
    if [key for key in old if key in new] != [key for key in new if key in old]:
        changes["classOrder"] = list(new)
    now = {item.place: item for item in after.assignments}
    # A model that's gone is written down once, as it leaves the record.
    was = {**{item.place: item for item in before.assignments if item.place not in now}, **held}
    changes["models"] = [
        {
            "resource": (now.get(place) or was[place]).resource.model_dump(
                mode="json", by_alias=True, exclude_none=True
            ),
            "from": was[place].class_key if place in was else None,
            "to": now[place].class_key if place in now else None,
        }
        for place in sorted({*was, *now}, key=lambda item: tuple(part or "" for part in item))
        if (was[place].class_key if place in was else None)
        != (now[place].class_key if place in now else None)
    ]
    return {name: value for name, value in changes.items() if value}
