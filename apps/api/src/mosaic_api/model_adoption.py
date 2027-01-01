"""Cost centers' rules for new models, and what administrators let a rule do. See ADR 0058.

An *adoption policy* is one cost center's list of rules, in order: for a new model of these classes,
add it with these limits, or hold it for approval. *Bounds* are what any rule may do. A cost
center's own bounds can only tighten the tenant's.

A *model availability event* says that one new model was looked at. An *adoption* is what a cost
center's rules came to for it: an add that waits for a person, or one that something blocks.

Turning on noticing new models is when "new" begins. Each add then waits for an administrator.
Adding without asking, and rules written by contacts, can't be turned on yet.

The records are complete for the parts still to come, because an earlier version refuses a stored
record with a field or a value it doesn't know. ``contacts_may_write``, ``started_at``,
``saved_as``, ``automatic`` and ``access_synced`` are there for that reason.
"""

import hashlib
import json
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import Field, field_validator, model_validator

from mosaic_api.cost_centers import PersonLimits, PooledQuota
from mosaic_api.domain import (
    EntitlementResource,
    Entity,
    ModelProvider,
    MosaicModel,
    deterministic_id,
)
from mosaic_api.model_classes import (
    CLASS_KEY_PATTERN,
    MAX_CLASSES,
    exact_model,
    readable,
)

MAX_RULES = 20
# What one save may hold, so that the record and its audit entry always fit one transaction. The
# stored record has no such limit, because one that couldn't be read couldn't be corrected either.
MAX_CENTER_BOUNDS = 200
MAX_COUNT = 1_000_000_000_000_000

ClassKey = Annotated[str, Field(pattern=CLASS_KEY_PATTERN)]
RecordId = Annotated[str, Field(min_length=1, max_length=128)]
Count = Annotated[int, Field(ge=1, strict=True)]
Dollars = Annotated[float, Field(ge=0, le=100_000_000, allow_inf_nan=False)]
# ``hold`` prepares the add and waits for a person. ``add`` doesn't ask.
AdoptionMode = Literal["hold", "add"]
AdoptedAccess = Literal["requestOnly", "automatic"]


# -- bounds --------------------------------------------------------------------------------------


class ClassBound(MosaicModel):
    """The most a rule may do with models of one class. A class with no bound can't be adopted."""

    class_key: ClassKey
    most: AdoptionMode


class Ceilings(MosaicModel):
    """The highest a rule may go. None is no ceiling. With one, a rule must set that limit."""

    max_person_tokens_per_minute: Count | None = None
    # A quota for any other period counts as the most it could let through in a month.
    max_person_monthly_tokens: Count | None = None
    max_person_calls_per_minute: Count | None = None
    max_person_monthly_calls: Count | None = None
    max_pooled_monthly_tokens: Count | None = None
    max_pooled_monthly_calls: Count | None = None
    # US dollars per million tokens, and for the whole pooled quota at the dearer of the two.
    max_input_price: Dollars | None = None
    max_output_price: Dollars | None = None
    max_monthly_cost: Dollars | None = None


def _once(classes: list[ClassBound] | None) -> list[ClassBound] | None:
    if classes is not None and len({item.class_key for item in classes}) != len(classes):
        raise ValueError("Each class has one bound")
    return classes


class AdoptionBounds(Ceilings):
    """What any rule may do in the tenant. These defaults let a rule do nothing."""

    classes: list[ClassBound] = Field(default_factory=list, max_length=MAX_CLASSES)
    automatic_access_allowed: bool = False
    production_allowed: bool = False
    pooled_quota_required: bool = True
    budget_required: bool = True
    # Adds without asking, for each cost center in any 30 days.
    max_adds: int = Field(default=3, ge=0, le=100, strict=True)

    _validate_classes = field_validator("classes")(_once)


class CenterBounds(Ceilings):
    """One cost center's own bounds. None keeps the tenant's."""

    cost_center_id: RecordId
    classes: list[ClassBound] | None = Field(default=None, max_length=MAX_CLASSES)
    automatic_access_allowed: bool | None = None
    production_allowed: bool | None = None
    pooled_quota_required: bool | None = None
    budget_required: bool | None = None
    max_adds: int | None = Field(default=None, ge=0, le=100, strict=True)

    _validate_classes = field_validator("classes")(_once)


class AdoptionBoundsSettings(MosaicModel):
    bounds: AdoptionBounds = Field(default_factory=AdoptionBounds)
    center_bounds: list[CenterBounds] = Field(default_factory=list)

    @model_validator(mode="after")
    def names_each_center_once(self) -> Self:
        if len({item.cost_center_id for item in self.center_bounds}) != len(self.center_bounds):
            raise ValueError("Each cost center has its own bounds once")
        return self

    def own(self, cost_center_id: str) -> CenterBounds | None:
        return next(
            (item for item in self.center_bounds if item.cost_center_id == cost_center_id), None
        )


class AdoptionSettings(AdoptionBoundsSettings, Entity):
    """The tenant's switches and bounds, in ``desired-state``. Every switch starts off."""

    entity_type: Literal["modelAdoptionSettings"] = "modelAdoptionSettings"
    revision: int = Field(default=0, ge=0)
    # Notice newly published models and run the rules on them.
    enabled: bool = False
    # Let a rule add without asking. Off, every add is held.
    automation_enabled: bool = False
    # Let a cost center's contacts write its rules.
    contacts_may_write: bool = False
    # When ``enabled`` was last turned on. A model published before this is never new.
    started_at: datetime | None = None
    updated_by: str | None = None


def adoption_settings_id(tenant_id: str) -> str:
    return deterministic_id("modelAdoptionSettings", tenant_id)


class AdoptionSettingsUpdate(AdoptionBoundsSettings):
    """Replaces the bounds, over the revision that was read."""

    expected_revision: int = Field(ge=0)
    enabled: bool = False
    automation_enabled: bool = False
    contacts_may_write: bool = False

    @model_validator(mode="after")
    def fits_one_save(self) -> Self:
        if len(self.center_bounds) > MAX_CENTER_BOUNDS:
            raise ValueError(f"At most {MAX_CENTER_BOUNDS} cost centers can have their own bounds")
        for bounds in (self.bounds, *self.center_bounds):
            for name in Ceilings.model_fields:
                if (getattr(bounds, name) or 0) > MAX_COUNT:
                    raise ValueError(f"A limit can be {MAX_COUNT:,} at most")
        return self


# -- a cost center's rules -----------------------------------------------------------------------


class ExplicitLimits(MosaicModel):
    kind: Literal["explicit"] = "explicit"
    person: PersonLimits | None = None
    pool: PooledQuota | None = None

    @model_validator(mode="after")
    def limits_something(self) -> Self:
        if self.person is None and self.pool is None:
            raise ValueError("Set per-person limits, a pooled quota, or both")
        return self


class CopiedLimits(MosaicModel):
    """Whatever this cost center's limits on another model are when the rule runs."""

    kind: Literal["copy"] = "copy"
    resource: EntitlementResource

    _exact_model = field_validator("resource")(exact_model)


class AdoptionRule(MosaicModel):
    name: str = Field(min_length=1, max_length=120)
    classes: list[ClassKey] = Field(min_length=1, max_length=MAX_CLASSES)
    # Empty means any.
    providers: list[ModelProvider] = Field(default_factory=list, max_length=20)
    mode: AdoptionMode = "hold"
    # How members get the model. General has none: anyone can already ask for any model there.
    access: AdoptedAccess | None = None
    limits: Annotated[ExplicitLimits | CopiedLimits, Field(discriminator="kind")]

    _validate_name = field_validator("name")(readable)


def _named_apart(rules: list[AdoptionRule]) -> list[AdoptionRule]:
    if len({item.name.casefold() for item in rules}) != len(rules):
        raise ValueError("Give each rule its own name")
    return rules


class AdoptionPolicy(Entity):
    """One cost center's rules, in ``desired-state``. The first rule that matches is used."""

    entity_type: Literal["costCenterAdoptionPolicy"] = "costCenterAdoptionPolicy"
    cost_center_id: RecordId
    revision: int = Field(default=1, ge=1)
    enabled: bool = False
    rules: list[AdoptionRule] = Field(default_factory=list, max_length=MAX_RULES)
    saved_by: str
    # What let them save it. A contact's rules count only while they're still a contact.
    saved_as: Literal["administrator", "contact"] = "administrator"
    saved_at: datetime


def adoption_policy_id(tenant_id: str, cost_center_id: str) -> str:
    return deterministic_id("costCenterAdoptionPolicy", tenant_id, cost_center_id)


class AdoptionPolicyView(AdoptionPolicy):
    """The rules, with the version that a save or a removal has to name.

    ``revision`` counts saves, and starts again if the rules are removed and written anew. The
    version never comes back.
    """

    version: str


class AdoptionPolicySave(MosaicModel):
    # None when the cost center has no policy yet.
    expected_version: str | None = Field(default=None, min_length=1, max_length=256)
    enabled: bool = False
    # Required to save rules that are on, so nothing starts from an unread form.
    enable_confirmed: bool = False
    rules: list[AdoptionRule] = Field(max_length=MAX_RULES)

    _validate_rules = field_validator("rules")(_named_apart)


class AdoptionPolicyPreviewRequest(MosaicModel):
    """Rules to try, saved or not."""

    enabled: bool = False
    rules: list[AdoptionRule] = Field(max_length=MAX_RULES)
    # Only this model. Without it, the classified models in order, from ``skip``.
    resource: EntitlementResource | None = None
    skip: int = Field(default=0, ge=0, le=100_000)

    _validate_rules = field_validator("rules")(_named_apart)


# -- what a rule comes to ------------------------------------------------------------------------


class AdoptionOutcome(StrEnum):
    NOTHING = "nothing"
    HOLD = "hold"
    ADD = "add"
    # A person can't approve it either, until the cause is fixed.
    BLOCKED = "blocked"


class AdoptionCheck(MosaicModel):
    """Why a model isn't simply added. ``hold`` leaves it to a person, and ``block`` stops it."""

    code: str
    result: Literal["hold", "block"]
    message: str = Field(max_length=1000)


class AdoptionDecision(MosaicModel):
    outcome: AdoptionOutcome
    # Why nothing happens, when nothing does.
    reason: str | None = None
    checks: list[AdoptionCheck] = Field(default_factory=list)


class AdoptionPreviewItem(MosaicModel):
    """What would happen to one published model if it were published now."""

    resource: EntitlementResource
    model_name: str
    class_key: str
    rule: str | None = None
    access: AdoptedAccess | None = None
    person: PersonLimits | None = None
    pool: PooledQuota | None = None
    # As everything is set now.
    decision: AdoptionDecision
    # With both switches and the rules on.
    when_on: AdoptionDecision


class AdoptionPreview(MosaicModel):
    items: list[AdoptionPreviewItem] = Field(default_factory=list)
    # Published models no rule can match until someone gives them a class.
    unclassified_models: int = 0
    # What to send as ``skip`` for the models that come next. None when there are no more.
    next_skip: int | None = None


# -- new models, and what the rules came to for them ----------------------------------------------


class AvailabilityEvent(Entity):
    """One new model was looked at, once, in ``desired-state``. No model has a second one."""

    entity_type: Literal["modelAvailabilityEvent"] = "modelAvailabilityEvent"
    resource: EntitlementResource
    # The model record's own ``createdAt``. A model that's removed and published again is new.
    model_created_at: datetime
    model_name: str
    publication_id: str
    provider: ModelProvider | None = None
    # ``started``: more cost centers matched than one save takes, and ``waiting`` names those still
    # to come. ``expired``: nobody gave it a class in time, so no rule ever looks at it.
    state: Literal["started", "evaluated", "expired"]
    waiting: list[str] = Field(default_factory=list)
    class_key: str | None = None
    class_set_at: datetime | None = None
    bounds_revision: int = Field(ge=0)
    evaluated_at: datetime
    # How many cost centers had it in each state when the last of them was saved.
    held: int = Field(default=0, ge=0)
    blocked: int = Field(default=0, ge=0)
    added: int = Field(default=0, ge=0)


class AdoptionStatus(StrEnum):
    # It waits for a person.
    HELD = "held"
    # A person can't approve it until the cause is fixed and it's checked again.
    BLOCKED = "blocked"
    ADDED = "added"
    DISMISSED = "dismissed"
    # The model or the cost center is gone, or someone has set the model there by hand.
    SUPERSEDED = "superseded"


# What a notice about an add names as its source.
ADOPTION_INTEGRATION = "modelAdoption"
OPEN_ADOPTIONS = (AdoptionStatus.HELD, AdoptionStatus.BLOCKED)
MAX_ADOPTION_HISTORY = 20


class AdoptionHistoryEntry(MosaicModel):
    at: datetime
    actor: str
    action: str
    note: str | None = Field(default=None, max_length=500)


class Adoption(Entity):
    """What one cost center's rules came to for one new model, in ``desired-state``.

    It's a proposal. Everything in it is worked out again before anything is added.
    """

    entity_type: Literal["modelAdoption"] = "modelAdoption"
    cost_center_id: str
    cost_center_name: str
    resource: EntitlementResource
    model_created_at: datetime
    model_name: str
    class_key: str
    event_id: str
    policy_id: str
    policy_revision: int = Field(ge=1)
    # The rule as it was, and who wrote it.
    rule: AdoptionRule
    saved_by: str
    saved_as: Literal["administrator", "contact"]
    bounds_revision: int = Field(ge=0)
    # What would be added.
    access: AdoptedAccess | None = None
    person: PersonLimits | None = None
    pool: PooledQuota | None = None
    # US dollars per million tokens, as the price list had it.
    input_price: float | None = None
    output_price: float | None = None
    checks: list[AdoptionCheck] = Field(default_factory=list)
    digest: str
    status: AdoptionStatus
    # Added without asking.
    automatic: bool = False
    # Whether the group's grant for Automatic access has been made. None when it needs none.
    access_synced: bool | None = None
    decided_by: str | None = None
    decided_as: Literal["administrator", "contact", "system"] | None = None
    decided_at: datetime | None = None
    history: list[AdoptionHistoryEntry] = Field(default_factory=list)


def availability_event_id(tenant_id: str, model_id: str, created_at: datetime) -> str:
    return deterministic_id("modelAvailabilityEvent", tenant_id, model_id, created_at.isoformat())


def adoption_id(event_id: str, cost_center_id: str) -> str:
    """One for each new model in each cost center. The event's ID names the exact model."""

    return deterministic_id("modelAdoption", event_id, cost_center_id)


def adoption_digest(adoption: Adoption) -> str:
    """Everything a person approves. If any of it changes, they have to look again.

    That includes a rule that was changed or turned off since. The add still uses the rule as it
    was, but they have to see that first.
    """

    seen = adoption.model_dump(
        mode="json",
        include={
            *("cost_center_id", "resource", "model_created_at", "class_key", "rule"),
            *("access", "person", "pool", "input_price", "output_price", "checks"),
        },
    )
    return hashlib.sha256(json.dumps(seen, sort_keys=True).encode()).hexdigest()


class AdoptionApproval(MosaicModel):
    # What the person saw. Anything else that has come of it since is refused.
    expected_digest: str = Field(min_length=1, max_length=128)


class AdoptionDismissal(MosaicModel):
    note: str | None = Field(default=None, max_length=500)

    @field_validator("note")
    @classmethod
    def printable(cls, value: str | None) -> str | None:
        return readable(value) if value and value.strip() else None


AdoptionRecord = AdoptionSettings | AdoptionPolicy | AvailabilityEvent | Adoption
