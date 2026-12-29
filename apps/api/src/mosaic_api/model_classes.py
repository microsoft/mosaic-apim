"""Model classes: a label an administrator gives a model, such as frontier or small. See ADR 0058.

A class says what kind of model something is, so that a cost center's rule can name the kind and not
each model. No rule reads one yet, so a class changes nothing about who can call a model or what
limit applies.

Classes are a record of their own, not tags: a tag describes a call and decides nothing (ADR 0048).
"""

from datetime import datetime
from typing import Literal, Self

from pydantic import Field, field_validator, model_validator

from mosaic_api.domain import (
    EntitlementResource,
    EntitlementResourceKind,
    Entity,
    MosaicModel,
    deterministic_id,
)
from mosaic_api.tags import Place, _same_name, resource_place

MAX_CLASSES = 20
MAX_ASSIGNMENTS = 2000
CLASS_KEY_PATTERN = r"^[a-z][a-z0-9-]{0,31}$"


def readable(value: str) -> str:
    """Text on one line that prints, as people's names for things here must be."""

    text = " ".join(value.split())
    if not text or not text.isprintable():
        raise ValueError("Names and descriptions must be printable text")
    return text


def exact_model(resource: EntitlementResource) -> EntitlementResource:
    if resource.kind not in {
        EntitlementResourceKind.MODEL_API,
        EntitlementResourceKind.POOL_MODEL,
    }:
        raise ValueError("Name an exact model API or pool model")
    if resource.kind == EntitlementResourceKind.MODEL_API and resource.scope_id:
        raise ValueError("Only a pool model uses scopeId")
    return resource


class ModelClass(MosaicModel):
    key: str = Field(pattern=CLASS_KEY_PATTERN)
    label: str = Field(min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=300)

    @field_validator("label", "description")
    @classmethod
    def printable(cls, value: str | None) -> str | None:
        return None if value is None else readable(value)


class ModelClassChoice(MosaicModel):
    """The one class of one exact model, named as grants and limits name it.

    A model API's ID comes from its gateway and name, so a model that's removed and published again
    has the ID of the one before. When its record was made tells the two apart. A pool keeps no such
    time for its models.
    """

    resource: EntitlementResource
    class_key: str = Field(pattern=CLASS_KEY_PATTERN)
    # The model API's own ``createdAt``, as it was read. Kept with the class, and compared exactly.
    model_created_at: datetime | None = None

    _exact_model = field_validator("resource")(exact_model)

    @model_validator(mode="after")
    def names_when_it_was_made(self) -> Self:
        if (self.resource.kind == EntitlementResourceKind.MODEL_API) != (
            self.model_created_at is not None
        ):
            raise ValueError(
                "A model API's class needs modelCreatedAt, the model's own createdAt. A pool "
                "model has none"
            )
        return self

    @property
    def place(self) -> Place:
        return resource_place(self.resource)


class ModelClassAssignment(ModelClassChoice):
    """A choice as it's stored, with who made it. MOSAIC fills that in, never the caller."""

    set_by: str
    set_at: datetime


def _check(classes: list[ModelClass], assignments: list[ModelClassChoice]) -> None:
    keys = {item.key for item in classes}
    if len(keys) != len(classes):
        raise ValueError("Each class has its own key")
    names: dict[str, str] = {}
    for item in classes:
        name = _same_name(item.label)
        if name in names:
            raise ValueError(f"Two classes are named {names[name]}. Give each its own name")
        names[name] = item.label
    if len({item.place for item in assignments}) != len(assignments):
        raise ValueError("A model has one class")
    for choice in assignments:
        if choice.class_key not in keys:
            raise ValueError(f"{choice.class_key} isn't a class in the list")


class ModelClassSettings(Entity):
    """The tenant's classes, in ``desired-state``. Nothing older than them reads the document."""

    entity_type: Literal["modelClassSettings"] = "modelClassSettings"
    classes: list[ModelClass] = Field(default_factory=list, max_length=MAX_CLASSES)
    assignments: list[ModelClassAssignment] = Field(
        default_factory=list, max_length=MAX_ASSIGNMENTS
    )

    @model_validator(mode="after")
    def fits_together(self) -> Self:
        _check(self.classes, [*self.assignments])
        return self


def model_class_settings_id(tenant_id: str) -> str:
    return deterministic_id("modelClassSettings", tenant_id)


def default_model_class_settings(tenant_id: str) -> ModelClassSettings:
    """What a tenant starts from until someone saves. No model has a class."""

    return ModelClassSettings(
        id=model_class_settings_id(tenant_id),
        tenant_id=tenant_id,
        classes=[
            ModelClass(key="frontier", label="Frontier"),
            ModelClass(key="standard", label="Standard"),
            ModelClass(key="small", label="Small"),
            ModelClass(key="reasoning", label="Reasoning"),
            ModelClass(key="embedding", label="Embedding"),
            ModelClass(key="image", label="Image"),
        ],
    )


# -- API models ----------------------------------------------------------------------------------


class ModelClassSettingsUpdate(MosaicModel):
    """Replaces every class and every model's class, over the revision that was read."""

    revision: str | None = None
    classes: list[ModelClass] = Field(max_length=MAX_CLASSES)
    assignments: list[ModelClassChoice] = Field(max_length=MAX_ASSIGNMENTS)

    @model_validator(mode="after")
    def fits_together(self) -> Self:
        _check(self.classes, self.assignments)
        return self


class ModelClassSettingsView(MosaicModel):
    # None until someone saves. The classes are then the ones MOSAIC suggests starting from.
    revision: str | None = None
    classes: list[ModelClass]
    assignments: list[ModelClassAssignment]
