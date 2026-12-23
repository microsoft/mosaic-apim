"""What a cost-center contact may read about their own center.

These are narrower than the administrator views on purpose. They carry display names and figures,
never an object ID, email address, role member, gateway detail or grant ID.
"""

from datetime import datetime
from typing import Literal

from pydantic import Field

from mosaic_api.budgets import BudgetAction, BudgetLevel
from mosaic_api.cost_center_delegation import ReviewCenter
from mosaic_api.cost_centers import PersonLimits, PooledQuota
from mosaic_api.domain import EntitlementResourceKind, MosaicModel
from mosaic_api.role_budgets import RoleLimit, RoleLimitStatus

ContactUsageRange = Literal["7d", "30d", "90d"]
ContactCallerKind = Literal["person", "application", "agent"]


class ContactBudget(MosaicModel):
    """The shared monthly budget and where it stands, without who is emailed about it."""

    amount: float
    currency: Literal["USD"] = "USD"
    thresholds: list[int]
    action: BudgetAction
    level: BudgetLevel
    month: str
    month_to_date: float | None = None
    forecast: float | None = None
    # A share of the amount: 0.5 is half.
    used: float | None = None
    unpriced_tokens: int = 0
    blocked: bool = False
    # Whether the spend covers a self-hosted gateway, whose calls can go unreported.
    best_effort: bool = False
    evaluated_at: datetime | None = None


class ContactFigures(MosaicModel):
    requests: int
    total_tokens: int
    # None when MOSAIC has no price for it, which is never the same as $0.
    cost: float | None = None
    # Whether they cover a self-hosted gateway, so they're at least this much.
    best_effort: bool = False


class ContactSummary(MosaicModel):
    """This UTC month so far. Exactly what an administrator sees for the center."""

    scope: ReviewCenter
    month: ContactFigures
    forecast: float | None = None
    budget: ContactBudget | None = None
    data_source: str
    notes: list[str] = Field(default_factory=list)


class ContactTrendPoint(MosaicModel):
    start: datetime
    # None where MOSAIC has no figures for the day.
    requests: int | None = None
    total_tokens: int | None = None
    cost: float | None = None


class ContactCaller(ContactFigures):
    name: str | None = None
    kind: ContactCallerKind
    cost_share: float | None = None


class ContactResource(ContactFigures):
    name: str
    kind: Literal["model", "mcp", "pool"] | None = None
    gateway_name: str
    cost_share: float | None = None


class ContactUsage(MosaicModel):
    scope: ReviewCenter
    range: ContactUsageRange
    totals: ContactFigures
    previous: ContactFigures | None = None
    trend: list[ContactTrendPoint]
    callers: list[ContactCaller]
    # Linked calls MOSAIC couldn't tie to one person or application.
    unidentified_requests: int = 0
    resources: list[ContactResource]
    # Only the busiest callers are listed. The totals still count everyone.
    truncated: bool = False
    data_source: str
    notes: list[str] = Field(default_factory=list)


class ContactRole(MosaicModel):
    id: str
    name: str
    # Held by everyone in the center whom no other role covers.
    default: bool
    limits: list[RoleLimit]


class ContactRolePerson(MosaicModel):
    name: str | None = None
    role_id: str
    role_name: str
    level: BudgetLevel
    limits: list[RoleLimitStatus]


class ContactRoleBudgets(MosaicModel):
    action: BudgetAction = "continue"
    roles: list[ContactRole] = Field(default_factory=list)
    people: list[ContactRolePerson] = Field(default_factory=list)
    people_total: int = 0
    uncovered: int = 0
    unresolved: int = 0
    notes: list[str] = Field(default_factory=list)


class ContactLimit(MosaicModel):
    name: str | None = None
    kind: EntitlementResourceKind
    person: PersonLimits | None = None
    pool: PooledQuota | None = None
    # This month's use of the pool by everyone. None when usage isn't measured.
    used_tokens: int | None = None
    used_calls: int | None = None
    used: float | None = None
    # Whether a self-hosted gateway serves some of it, so its use is at least this much.
    best_effort: bool = False


class ContactBudgets(MosaicModel):
    scope: ReviewCenter
    budget: ContactBudget | None = None
    role_budgets: ContactRoleBudgets
    limits: list[ContactLimit] = Field(default_factory=list)
    keys_allowed: bool
