"""A contact's request to change their cost center. Never an entitlement or a budget write.

A contact proposes; an administrator decides. Approving a budget proposal applies it through the
same budget services administrators use, and the outcome is recorded here.
"""

from datetime import datetime, timedelta
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from mosaic_api.budgets import MAX_AMOUNT, BudgetAction, _amount
from mosaic_api.cost_centers import PocRole
from mosaic_api.domain import (
    AccessRequestState,
    CostCenterRef,
    Entity,
    MosaicModel,
    deterministic_id,
)
from mosaic_api.role_budgets import RoleLimit

# "closed" is an approved change an administrator gave up on applying, such as one for a role that
# has since been removed.
ChangeApplyState = Literal["notApplicable", "pending", "applied", "failed", "closed"]
# How long an apply holds the request. The budget is written moments after it starts; one that
# stopped partway can be finished or closed after this.
APPLY_LEASE = timedelta(minutes=5)
ChangeTopic = Literal["limits", "resourceAccess", "members", "other"]


def _nonblank(value: str) -> str:
    if not value.strip():
        raise ValueError("This can't be blank")
    return value.strip()


class SharedBudgetChange(MosaicModel):
    kind: Literal["sharedBudget"] = "sharedBudget"
    amount: float = Field(gt=0, le=MAX_AMOUNT, allow_inf_nan=False)
    # None keeps today's behavior at 100%, or warns only when there is no budget yet.
    action: BudgetAction | None = None

    _validate_amount = field_validator("amount")(_amount)


class RoleBudgetChange(MosaicModel):
    kind: Literal["roleBudget"] = "roleBudget"
    role_id: str = Field(min_length=1, max_length=80)
    limits: list[RoleLimit] = Field(min_length=1, max_length=6)

    @model_validator(mode="after")
    def _unique_limits(self) -> Self:
        kinds = [(limit.unit, limit.period) for limit in self.limits]
        if len(set(kinds)) != len(kinds):
            raise ValueError("The role has two budgets for the same unit and period")
        return self


class OtherChange(MosaicModel):
    kind: Literal["other"] = "other"
    topic: ChangeTopic
    description: str = Field(min_length=1, max_length=2000)

    _validate_description = field_validator("description")(_nonblank)


ProposedChange = Annotated[
    SharedBudgetChange | RoleBudgetChange | OtherChange, Field(discriminator="kind")
]


class ChangeValue(MosaicModel):
    """The value a change would replace, as it stood when this was read."""

    amount: float | None = None
    action: BudgetAction | None = None
    role_name: str | None = None
    limits: list[RoleLimit] = Field(default_factory=list)


class ChangeRequestCreate(MosaicModel):
    change: ProposedChange
    justification: str = Field(min_length=1, max_length=2000)
    idempotency_key: UUID

    _validate_justification = field_validator("justification")(_nonblank)


class CostCenterChangeRequest(Entity):
    entity_type: Literal["costCenterChangeRequest"] = "costCenterChangeRequest"
    request_kind: Literal["costCenterChange"] = "costCenterChange"
    cost_center: CostCenterRef
    requester_object_id: str = Field(min_length=1, max_length=256)
    requester_name: str | None = Field(default=None, max_length=256)
    # The assignments that let them ask, as they stood then.
    requester_roles: list[PocRole] = Field(min_length=1)
    change: ProposedChange
    before: ChangeValue
    justification: str = Field(min_length=1, max_length=2000)
    state: AccessRequestState = AccessRequestState.PENDING
    decided_by_object_id: str | None = None
    decided_by_name: str | None = Field(default=None, max_length=256)
    decided_at: datetime | None = None
    decision_note: str | None = Field(default=None, max_length=2000)
    # Set only when an administrator approved a different shared amount than the one asked for.
    approved_amount: float | None = Field(default=None, gt=0, le=MAX_AMOUNT)
    apply_state: ChangeApplyState = "notApplicable"
    apply_started_at: datetime | None = None
    applied_at: datetime | None = None
    apply_error: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.state == AccessRequestState.PENDING:
            if self.decided_at is not None or self.decided_by_object_id is not None:
                raise ValueError("A pending request has no decision")
        elif self.decided_at is None or not self.decided_by_object_id:
            raise ValueError("A decided request needs its decision time and actor")
        applies = self.state == AccessRequestState.APPROVED and self.change.kind != "other"
        if applies == (self.apply_state == "notApplicable"):
            raise ValueError("Only an approved budget change is applied")
        if self.approved_amount is not None and not (
            applies and self.change.kind == "sharedBudget"
        ):
            raise ValueError("Only an approved shared budget can carry a different amount")
        if (self.apply_state == "pending") != (self.apply_started_at is not None):
            raise ValueError("A change being applied records when that started")
        if (self.apply_state == "applied") != (self.applied_at is not None):
            raise ValueError("An applied change records when it was applied")
        if (self.apply_state == "failed") != (self.apply_error is not None):
            raise ValueError("A failed change records why")
        return self

    @property
    def subject_key(self) -> str:
        """What the change is about. A center has one open request about each."""

        if isinstance(self.change, SharedBudgetChange):
            return "sharedBudget"
        if isinstance(self.change, RoleBudgetChange):
            return f"roleBudget:{self.change.role_id}"
        return f"other:{self.id}"

    @property
    def pending(self) -> bool:
        return self.state == AccessRequestState.PENDING

    @property
    def needs_apply(self) -> bool:
        return self.apply_state in {"pending", "failed"}

    def applying_at(self, now: datetime) -> bool:
        """Whether an apply claimed this request and may still be writing the budget."""

        return self.apply_started_at is not None and now - self.apply_started_at < APPLY_LEASE

    @property
    def target_amount(self) -> float | None:
        if not isinstance(self.change, SharedBudgetChange):
            return None
        return self.approved_amount or self.change.amount


def change_guard_id(request: CostCenterChangeRequest) -> str:
    return deterministic_id(
        "costCenterChangeGuard",
        request.tenant_id,
        request.cost_center.id,
        request.subject_key,
    )


class ChangeRequestGuard(Entity):
    entity_type: Literal["costCenterChangeGuard"] = "costCenterChangeGuard"
    request_id: str


class ContactChangeRequest(MosaicModel):
    """What any current contact of the center sees."""

    id: str
    request_kind: Literal["costCenterChange"] = "costCenterChange"
    cost_center: CostCenterRef
    change: ProposedChange
    before: ChangeValue
    justification: str
    requester_name: str | None = None
    requested_by_you: bool
    state: AccessRequestState
    created_at: datetime
    decided_at: datetime | None = None
    decided_by_name: str | None = None
    decision_note: str | None = None
    approved_amount: float | None = None
    apply_state: ChangeApplyState
    applied_at: datetime | None = None


class AdminChangeRequest(CostCenterChangeRequest):
    """An administrator's list row."""

    needs_administrator_attention: bool = False


class ChangeStanding(MosaicModel):
    """This month against the shared budget, for judging a proposed amount."""

    month_to_date: float | None = None
    forecast: float | None = None
    used: float | None = None


class AdminChangeRequestDetail(AdminChangeRequest):
    # None when the center, or the role, no longer exists.
    current: ChangeValue | None = None
    changed_since_request: bool = False
    standing: ChangeStanding | None = None
    requester_is_contact: bool
    # An apply is under way, so nobody can apply or close this yet.
    applying: bool = False
    # Why approving or applying is refused right now, in words for the administrator.
    blocked_reason: str | None = None
    revision: str


class ChangeApproval(MosaicModel):
    revision: str = Field(min_length=1, max_length=128)
    note: str | None = Field(default=None, max_length=2000)
    amount: float | None = Field(default=None, gt=0, le=MAX_AMOUNT, allow_inf_nan=False)

    @field_validator("amount")
    @classmethod
    def _round(cls, value: float | None) -> float | None:
        return None if value is None else _amount(value)


class ChangeDenial(MosaicModel):
    revision: str = Field(min_length=1, max_length=128)
    note: str = Field(min_length=1, max_length=2000)

    _validate_note = field_validator("note")(_nonblank)


class ChangeApply(MosaicModel):
    revision: str = Field(min_length=1, max_length=128)
