"""Per-person budgets, by role, inside a cost center. See ADR 0033.

A cost center, General included, can define roles such as Daily user or Engineer. Each role gives
every person who holds it their own budgets, in US dollars or tokens, per UTC day, week or month.
They sit beneath the cost center's shared budget (ADR 0023), which still applies to everyone
together.

A person holds the first role, in the administrator's order, that names them or an Entra group
they belong to, and otherwise the default role if there is one. Someone no role covers has no
budget of their own here. Reaching any one of a role's budgets uses it up. When the cost center
blocks, only that person's calls under that cost center are refused, until the period ends or an
administrator changes the roles.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Literal, Self

from pydantic import Field, field_validator, model_validator

from mosaic_api.budgets import (
    BUDGET_KEY_LENGTH,
    HOT_PERCENT,
    MAX_AMOUNT,
    MIN_AMOUNT,
    BudgetAction,
    BudgetGatewayView,
    BudgetLevel,
    blocked_list,
    budget_key,
)
from mosaic_api.domain import CostCenterRef, Entity, MosaicModel, deterministic_id, new_id

# One named value holds 315 keys, so blocked people are spread over several, by their key's first
# digit. Every governed policy reads all of them, so changing how many means applying every
# publication again.
BLOCKED_PEOPLE_LISTS = 4
BLOCKED_PEOPLE_NAMED_VALUES = tuple(
    f"mosaic-blocked-people-{number}" for number in range(1, BLOCKED_PEOPLE_LISTS + 1)
)
MAX_ROLES = 20
MAX_ROLE_MEMBERS = 50
MAX_TOKENS = 1_000_000_000_000
WARN_PERCENT = 80.0
_OBJECT_ID = re.compile(r"[0-9A-Za-z-]{1,64}")

BudgetUnit = Literal["usd", "tokens"]
BudgetPeriod = Literal["day", "week", "month"]
RoleMemberKind = Literal["group", "person"]


def person_key(cost_center_id: str, object_id: str) -> str:
    """One person's short key under one cost center. The governed policy computes the same key."""

    identity = f"{budget_key(cost_center_id)}:{object_id.lower()}"
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:BUDGET_KEY_LENGTH]


def blocked_people_lists(keys: Iterable[str]) -> tuple[dict[str, str], list[str]]:
    """Each named value's content for these keys, oldest block first, and the keys left out."""

    shards: list[list[str]] = [[] for _ in BLOCKED_PEOPLE_NAMED_VALUES]
    for key in keys:
        shards[int(key[0], 16) % BLOCKED_PEOPLE_LISTS].append(key)
    values: dict[str, str] = {}
    left: list[str] = []
    for name, shard in zip(BLOCKED_PEOPLE_NAMED_VALUES, shards, strict=True):
        values[name], over = blocked_list(shard)
        left.extend(over)
    return values, left


def role_budgets_id(tenant_id: str, cost_center_id: str) -> str:
    return deterministic_id("roleBudgets", tenant_id, cost_center_id)


def role_budget_state_id(tenant_id: str, cost_center_id: str) -> str:
    return deterministic_id("roleBudgetState", tenant_id, cost_center_id)


def period_start(period: BudgetPeriod, moment: datetime) -> date:
    """The first UTC day of the period a moment falls in. Weeks start on Monday."""

    today = moment.astimezone(UTC).date()
    if period == "day":
        return today
    if period == "week":
        return today - timedelta(days=today.weekday())
    return today.replace(day=1)


def period_end(period: BudgetPeriod, moment: datetime) -> datetime:
    """When the period ends and its budget starts afresh."""

    start = period_start(period, moment)
    if period == "day":
        following = start + timedelta(days=1)
    elif period == "week":
        following = start + timedelta(days=7)
    else:
        following = (start + timedelta(days=32)).replace(day=1)
    return datetime(following.year, following.month, following.day, tzinfo=UTC)


class RoleLimit(MosaicModel):
    """What each person in a role may use in one period, in dollars or in tokens."""

    unit: BudgetUnit
    period: BudgetPeriod
    amount: float = Field(gt=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def _validate_amount(self) -> Self:
        if self.unit == "usd":
            self.amount = round(self.amount, 2)
            if not MIN_AMOUNT <= self.amount <= MAX_AMOUNT:
                raise ValueError("A dollar budget is at least $0.01")
        elif self.amount != int(self.amount) or not 1 <= self.amount <= MAX_TOKENS:
            raise ValueError("A token budget is a whole number of tokens, at least 1")
        return self

    def reached(self, value: float) -> bool:
        # Dollars are compared in cents, as the cost center's own budget is.
        if self.unit == "usd":
            return round(value * 100) >= round(self.amount * 100)
        return value >= self.amount


class RoleMember(MosaicModel):
    """An Entra group whose members hold the role, or one person who does."""

    kind: RoleMemberKind
    object_id: str
    name: str = Field(default="", max_length=256)

    @field_validator("object_id")
    @classmethod
    def _validate_object_id(cls, value: str) -> str:
        candidate = value.strip().lower()
        if not _OBJECT_ID.fullmatch(candidate):
            raise ValueError("Use the group's or person's Entra object ID")
        return candidate


class BudgetRole(MosaicModel):
    id: str = Field(default_factory=lambda: new_id("role"), max_length=80)
    name: str = Field(min_length=1, max_length=80)
    # Held by everyone in the cost center whom no other role covers.
    default: bool = False
    members: list[RoleMember] = Field(default_factory=list, max_length=MAX_ROLE_MEMBERS)
    limits: list[RoleLimit] = Field(min_length=1, max_length=6)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Name the role")
        return value.strip()

    @model_validator(mode="after")
    def _validate_role(self) -> Self:
        if self.default and self.members:
            raise ValueError("The default role covers everyone else, so it names no one")
        if not self.default and not self.members:
            raise ValueError(f"Add a group or a person to {self.name}, or make it the default role")
        kinds = [(limit.unit, limit.period) for limit in self.limits]
        if len(set(kinds)) != len(kinds):
            raise ValueError(f"{self.name} has two budgets for the same unit and period")
        if len({(item.kind, item.object_id) for item in self.members}) != len(self.members):
            raise ValueError(f"{self.name} names the same group or person twice")
        return self


def _roles(roles: list[BudgetRole]) -> list[BudgetRole]:
    if len({role.id for role in roles}) != len(roles):
        raise ValueError("Two roles have the same ID")
    if len({role.name.casefold() for role in roles}) != len(roles):
        raise ValueError("Two roles have the same name")
    if sum(role.default for role in roles) > 1:
        raise ValueError("Only one role can be the default")
    return roles


class RoleBudgets(Entity):
    """A cost center's roles, in the order they're matched."""

    entity_type: Literal["roleBudgets"] = "roleBudgets"
    cost_center_id: str
    roles: list[BudgetRole] = Field(min_length=1, max_length=MAX_ROLES)
    # What happens when a person reaches one of their role's budgets.
    action: BudgetAction = "continue"
    updated_by: str | None = None

    _validate_roles = field_validator("roles")(_roles)


class RoleBudgetsUpdate(MosaicModel):
    roles: list[BudgetRole] = Field(min_length=1, max_length=MAX_ROLES)
    action: BudgetAction = "continue"

    _validate_roles = field_validator("roles")(_roles)


class PersonBlockCause(MosaicModel):
    unit: BudgetUnit
    period: BudgetPeriod
    # The first day of the period whose budget is used up. The block ends with it.
    period_start: date


class PersonBlock(MosaicModel):
    """Why one person's calls under one cost center are refused."""

    role_id: str
    causes: list[PersonBlockCause]
    blocked_at: datetime

    def active(self, moment: datetime) -> bool:
        return any(
            cause.period_start == period_start(cause.period, moment) for cause in self.causes
        )


class RoleBudgetState(Entity):
    """Who is blocked under one cost center. Kept in ``usage-rollups``, beside budget states.

    Only blocked people are kept. Everyone's figures are worked out from the rollups when read.
    """

    entity_type: Literal["roleBudgetState"] = "roleBudgetState"
    cost_center_id: str
    # By the person's object ID, in lowercase.
    blocked: dict[str, PersonBlock] = Field(default_factory=dict)
    evaluated_at: datetime | None = None
    error: str | None = None


@dataclass
class PeriodUse:
    """One person's use under one cost center in one period so far."""

    tokens: int = 0
    # None when some tokens were used and none of them has a price.
    cost: float | None = 0.0
    # Whether ``cost`` may leave out usage, so that it proves a budget is reached but never that
    # there's room left.
    lower_bound: bool = False
    # Whether some of this use came through a self-hosted gateway, whose calls can go unreported.
    # Judged like any other use: it's shown as a minimum, but a raised budget still lifts a block.
    best_effort: bool = False


@dataclass
class PersonUse:
    object_id: str
    name: str
    detail: str | None = None
    # False for applications and agents, None when MOSAIC can't tell what the caller is.
    person: bool | None = True
    periods: dict[BudgetPeriod, PeriodUse] = field(default_factory=dict)
    # False for someone no use was reported for. They're here because it could be missing, so they
    # aren't among the people who used the cost center.
    reported: bool = True

    def use(self, limit: RoleLimit) -> float | None:
        use = self.periods.get(limit.period) or PeriodUse()
        return float(use.tokens) if limit.unit == "tokens" else use.cost


def role_for(
    roles: Sequence[BudgetRole], object_id: str, groups: Iterable[str] | None
) -> BudgetRole | None:
    """The role a person holds: the first that names them or a group of theirs, else the default.

    ``groups`` is None when their membership couldn't be read. Raises ``LookupError`` if the
    answer then depends on it.
    """

    held = None if groups is None else {group.lower() for group in groups}
    for role in roles:
        for member in role.members:
            if member.kind == "person" and member.object_id == object_id.lower():
                return role
        wanted = {member.object_id for member in role.members if member.kind == "group"}
        if wanted and held is None:
            raise LookupError(object_id)
        if held is not None and wanted & held:
            return role
    return next((role for role in roles if role.default), None)


def judge_person(
    role: BudgetRole, use: PersonUse, previous: PersonBlock | None, now: datetime
) -> PersonBlock | None:
    """The block a person's use earns now, or None.

    Use MOSAIC can't price, or can price only in part, never lifts a block it already has.
    """

    before = {
        (cause.unit, cause.period, cause.period_start)
        for cause in (previous.causes if previous is not None else [])
    }
    causes: list[PersonBlockCause] = []
    for limit in role.limits:
        start = period_start(limit.period, now)
        value = use.use(limit)
        period = use.periods.get(limit.period) or PeriodUse()
        uncertain = value is None or (limit.unit == "usd" and period.lower_bound)
        if (value is not None and limit.reached(value)) or (
            uncertain and (limit.unit, limit.period, start) in before
        ):
            causes.append(
                PersonBlockCause(unit=limit.unit, period=limit.period, period_start=start)
            )
    if not causes:
        return None
    still = previous is not None and previous.active(now)
    return PersonBlock(
        role_id=role.id,
        causes=causes,
        blocked_at=previous.blocked_at if still and previous is not None else now,
    )


def worst_share(role: BudgetRole, use: PersonUse) -> float:
    """The largest share of any of the role's budgets a person has used: 0.5 is half."""

    return max(((use.use(limit) or 0.0) / limit.amount for limit in role.limits), default=0.0)


def level_for(role: BudgetRole, use: PersonUse, *, blocked: bool) -> BudgetLevel:
    if blocked:
        return "blocked"
    if any((value := use.use(limit)) is not None and limit.reached(value) for limit in role.limits):
        return "exceeded"
    return "warning" if worst_share(role, use) * 100 >= WARN_PERCENT else "ok"


def is_hot_person(role: BudgetRole, use: PersonUse) -> bool:
    return worst_share(role, use) * 100 >= HOT_PERCENT


class RoleLimitStatus(MosaicModel):
    """One of a person's budgets, and how much of it they've used."""

    unit: BudgetUnit
    period: BudgetPeriod
    amount: float
    # None when MOSAIC can't price what they used.
    used: float | None
    share: float | None
    # Whether some of their usage has no price, so ``used`` is at least this much, or unknown.
    lower_bound: bool = False
    # Whether some of their calls may not have been reported, so ``used`` is at least this much.
    best_effort: bool = False
    resets_at: datetime


def limit_statuses(role: BudgetRole, use: PersonUse, now: datetime) -> list[RoleLimitStatus]:
    found: list[RoleLimitStatus] = []
    for limit in role.limits:
        value = use.use(limit)
        found.append(
            RoleLimitStatus(
                unit=limit.unit,
                period=limit.period,
                amount=limit.amount,
                used=None if value is None else round(value, 4),
                share=None if value is None else round(value / limit.amount, 4),
                lower_bound=limit.unit == "usd"
                and (use.periods.get(limit.period) or PeriodUse()).lower_bound,
                best_effort=(use.periods.get(limit.period) or PeriodUse()).best_effort,
                resets_at=period_end(limit.period, now),
            )
        )
    return found


class RolePersonView(MosaicModel):
    object_id: str
    name: str
    detail: str | None = None
    role_id: str
    role_name: str
    level: BudgetLevel
    blocked_at: datetime | None = None
    limits: list[RoleLimitStatus]


class RoleBudgetsView(MosaicModel):
    """A cost center's roles, and where each person who has used it stands."""

    cost_center: CostCenterRef
    # Empty when the cost center has no roles.
    roles: list[BudgetRole] = Field(default_factory=list)
    action: BudgetAction = "continue"
    updated_at: datetime | None = None
    updated_by: str | None = None
    # People who used the cost center this month or week, nearest their budget first.
    people: list[RolePersonView] = Field(default_factory=list)
    people_total: int = 0
    near: int = 0
    over: int = 0
    blocked: int = 0
    # People no role covers, so nothing limits them here.
    uncovered: int = 0
    # Callers MOSAIC couldn't identify, or whose groups it couldn't read, so couldn't judge.
    unresolved: int = 0
    evaluated_at: datetime | None = None
    gateways: list[BudgetGatewayView] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class PortalRoleBudget(MosaicModel):
    """The caller's own budgets under one of their cost centers. Never anyone else's."""

    cost_center: CostCenterRef
    role_name: str
    level: BudgetLevel
    action: BudgetAction
    limits: list[RoleLimitStatus]


def active_blocks(state: RoleBudgetState, now: datetime) -> Mapping[str, PersonBlock]:
    return {key: block for key, block in state.blocked.items() if block.active(now)}
