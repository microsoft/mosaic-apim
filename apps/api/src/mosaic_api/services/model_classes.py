"""Reads and saves the tenant's model classes. See ADR 0058.

Saving writes one MOSAIC record. It changes no cost center, grant, publication or gateway.
"""

import asyncio
from collections.abc import Callable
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
    model_class_settings_id,
)
from mosaic_api.repositories import CostCenterRepository, GatewayRepository
from mosaic_api.repositories.model_adoption import ModelAdoptionRepository
from mosaic_api.services.cost_centers import load_book
from mosaic_api.services.directory import Actor
from mosaic_api.tags import Place, resource_place

logger = structlog.get_logger()

CHANGED = "The model classes changed since you opened them. Reload and try again."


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
        settings = saved or default_model_class_settings(actor.tenant_id)
        current = _current(await self._models(actor.tenant_id))
        return ModelClassSettingsView(
            revision=settings.etag,
            classes=settings.classes,
            assignments=[item for item in settings.assignments if current(item)],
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
        """Replace every class over the revision that was read.

        The store refuses the write if another save landed after that read.
        """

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
        before = saved or ModelClassSettings(
            id=model_class_settings_id(actor.tenant_id), tenant_id=actor.tenant_id
        )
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
        if saved is None or changes:
            audit = AuditEvent(
                id=new_id("audit"),
                tenant_id=actor.tenant_id,
                action="modelClasses.updated",
                resource_type="modelAdoption",
                resource_id=settings.id,
                actor_object_id=actor.object_id,
                details=changes,
            )
            try:
                await self._repository.save_model_class_settings(settings, audit)
            except ConflictError as exc:
                raise _changed() from exc
            logger.info(
                "model_classes_updated",
                tenant_id=actor.tenant_id,
                classes=len(settings.classes),
                classified_models=len(settings.assignments),
            )
        view = await self.get(actor)
        if saved is not None and not changes and view.revision != request.revision:
            # Nothing to write, but someone else's save landed since. This isn't what was sent.
            raise _changed()
        return view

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
