"""Which cost center a call is charged to when it names none. See ADR 0038.

An administrator's :class:`AttributionPolicy` is kept with the tenant's cost-center settings. It
compiles onto each grant as a :class:`GrantAttribution`, which the gateway policy enforces. This
module orders a resource's grants once, in :func:`ordered_grants`. The policy compiler renders
that order and :func:`resolve` evaluates it, so what MOSAIC explains is what the gateway does.

Everything here chooses among grants a caller's validated token already matches. No setting can
add one.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, Protocol, Self

from pydantic import Field, model_validator

from mosaic_api.domain import (
    _DIRECTORY_GROUP_ID_PATTERN,
    DEFAULT_ATTRIBUTION_MODE,
    AttributionMode,
    AttributionPreference,
    AttributionReason,
    Entitlement,
    EntitlementEnforcement,
    EntitlementResource,
    EntitlementResourceKind,
    EntitlementSubject,
    EntitlementSubjectKind,
    GrantAttribution,
    MosaicModel,
    Principal,
    grant_precedence_key,
)

MAX_PRIORITIES = 100
MAX_PRIORITY_COST_CENTERS = 20
MAX_EXCEPTIONS = 200
MAX_ORDER = 500

AttributionScope = Literal["organization", "resource", "costCenter", "entitlement"]
PriorityKind = Literal["user", "application", "securityGroup"]

# Denial reasons, and the codes the gateway returns in ``x-mosaic-error``.
COST_CENTER_REFUSED = "cost-center"
COST_CENTER_REQUIRED = "cost-center-required"
COST_CENTER_AMBIGUOUS = "cost-center-ambiguous"

_GOVERNED_KINDS = frozenset(
    {
        EntitlementResourceKind.MODEL_API,
        EntitlementResourceKind.MCP_SERVER,
        EntitlementResourceKind.POOL_MODEL,
    }
)


def _resource_key(resource: EntitlementResource) -> tuple[str, str | None, str]:
    return str(resource.kind), resource.scope_id, resource.id


# -- what an administrator sets ------------------------------------------------------------------


class AttributionPriority(MosaicModel):
    """The cost centers charged first for one caller, or for every member of a security group."""

    principal_id: str = Field(min_length=1, max_length=128)
    object_id: str = Field(pattern=_DIRECTORY_GROUP_ID_PATTERN)
    kind: PriorityKind
    display_name: str = Field(min_length=1, max_length=256)
    cost_center_ids: list[str] = Field(min_length=1, max_length=MAX_PRIORITY_COST_CENTERS)

    @model_validator(mode="after")
    def each_cost_center_once(self) -> Self:
        if len(set(self.cost_center_ids)) != len(self.cost_center_ids):
            raise ValueError("A priority names each cost center once")
        return self


class AttributionException(MosaicModel):
    """A mode for one grant, one cost center, or one model or MCP server."""

    scope: Literal["resource", "costCenter", "entitlement"]
    cost_center_id: str | None = Field(default=None, min_length=1, max_length=128)
    resource: EntitlementResource | None = None
    entitlement_id: str | None = Field(default=None, min_length=1, max_length=128)
    mode: AttributionMode
    # Who set the mode, for the administrators who read it later.
    set_by: str | None = Field(default=None, max_length=256)
    set_at: datetime | None = None

    @model_validator(mode="after")
    def names_its_scope(self) -> Self:
        named = {
            "costCenter": self.cost_center_id is not None,
            "resource": self.resource is not None,
            "entitlement": self.entitlement_id is not None,
        }
        if not named[self.scope] or sum(named.values()) != 1:
            raise ValueError(f"A {self.scope} exception names exactly one {self.scope}")
        if self.resource is not None and self.resource.kind not in _GOVERNED_KINDS:
            raise ValueError("An exception names an exact model API, MCP server or pool model")
        return self

    @property
    def key(self) -> tuple[object, ...]:
        if self.resource is not None:
            return ("resource", *_resource_key(self.resource))
        return (self.scope, self.cost_center_id or self.entitlement_id)


class AttributionPolicy(MosaicModel):
    """The organization's rules for calls that name no cost center."""

    mode: AttributionMode = DEFAULT_ATTRIBUTION_MODE
    # What happens when no priority, default or order decides between two cost centers.
    undecided: Literal["pick", "refuse"] = "pick"
    # Cost center IDs, the one charged first at the start. Any not listed come after them.
    order: list[str] = Field(default_factory=list, max_length=MAX_ORDER)
    priorities: list[AttributionPriority] = Field(default_factory=list, max_length=MAX_PRIORITIES)
    exceptions: list[AttributionException] = Field(default_factory=list, max_length=MAX_EXCEPTIONS)

    @model_validator(mode="after")
    def each_once(self) -> Self:
        if len(set(self.order)) != len(self.order):
            raise ValueError("The order lists each cost center once")
        if len({item.principal_id for item in self.priorities}) != len(self.priorities):
            raise ValueError("Each person or group has one priority")
        if len({item.key for item in self.exceptions}) != len(self.exceptions):
            raise ValueError("Each grant, cost center and resource has one exception")
        return self

    @property
    def is_default(self) -> bool:
        return self == AttributionPolicy()

    def mode_for(
        self, *, entitlement_id: str, cost_center_id: str, resource: EntitlementResource
    ) -> tuple[AttributionMode, AttributionScope]:
        """The mode that applies to a grant and the scope that set it: the most specific wins.

        A cost center's setting beats its resource's, because the cost center pays.
        """

        by_key = {item.key: item for item in self.exceptions}
        for key in (
            ("entitlement", entitlement_id),
            ("costCenter", cost_center_id),
            ("resource", *_resource_key(resource)),
        ):
            if (found := by_key.get(key)) is not None:
                return found.mode, found.scope
        return self.mode, "organization"


def grant_attribution(
    entitlement: Entitlement,
    principal: Principal | None,
    policy: AttributionPolicy | None,
    *,
    default_for_subject: bool,
    tenant_default_id: str,
) -> GrantAttribution | None:
    """What the policy says about one grant; None when it says nothing.

    A rule is recorded on a grant only when it can apply to it: a person's rule on that person's
    own grants and on group grants, a group's rule on every grant under the cost centers it names.
    So changing one person's priority leaves other people's direct grants as they were applied.
    """

    if policy is None or policy.is_default or entitlement.resource.kind not in _GOVERNED_KINDS:
        return None
    center = entitlement.cost_center_id
    mode, _ = policy.mode_for(
        entitlement_id=entitlement.id, cost_center_id=center, resource=entitlement.resource
    )
    is_group = entitlement.subject.kind == EntitlementSubjectKind.SECURITY_GROUP
    preferences: list[AttributionPreference] = []
    groups_before = 0
    for rule in policy.priorities:
        caller = rule.kind != "securityGroup"
        order = 0 if caller else (groups_before := groups_before + 1)
        if center not in rule.cost_center_ids:
            continue
        if caller and not is_group and (
            principal is None or principal.object_id.casefold() != rule.object_id.casefold()
        ):
            continue
        preferences.append(
            AttributionPreference(
                kind="caller" if caller else "group",
                object_id=rule.object_id.casefold(),
                order=order,
                position=rule.cost_center_ids.index(center),
            )
        )
    value = GrantAttribution(
        mode=mode,
        rank=policy.order.index(center) if center in policy.order else None,
        # Onboarding records the organization's default on everyone, so only a default that
        # differs from it is that person's own choice, which the organization's order respects.
        own_default=bool(policy.order) and default_for_subject and center != tenant_default_id,
        refuse_undecided=policy.undecided == "refuse",
        preferences=sorted(preferences, key=lambda item: (item.order, item.object_id)),
    )
    return None if value == GrantAttribution() else value


# -- the order the gateway tries grants in ---------------------------------------------------------


class AttributionGrant(Protocol):
    entitlement_id: str
    subject: EntitlementSubject
    object_id: str
    display_name: str
    enforcement: EntitlementEnforcement | None
    cost_center_id: str
    cost_center_code: str
    required_cost_center_group_id: str | None
    default_cost_center: bool
    granted_at: datetime | None
    attribution: GrantAttribution | None

    @property
    def is_group_grant(self) -> bool: ...


def attribution_mode(grant: AttributionGrant) -> AttributionMode:
    return grant.attribution.mode if grant.attribution is not None else DEFAULT_ATTRIBUTION_MODE


def _placed(grant: AttributionGrant) -> tuple[tuple[object, ...], AttributionReason]:
    """A grant's place among those one caller holds, and why it has it.

    1. A direct grant under the caller's own default.
    2. The organization's order: direct grants before group grants, group grants most generous
       first.
    3. A direct grant under the organization's default.
    4. Other direct grants, oldest first.
    5. Other group grants, most generous first.

    Within one cost center a direct grant always comes before a group grant.
    """

    attribution = grant.attribution
    generous = grant_precedence_key(grant.enforcement, grant.entitlement_id)
    granted = grant.granted_at or datetime.min.replace(tzinfo=UTC)
    age = (granted, grant.entitlement_id)
    if attribution is not None and attribution.own_default and not grant.is_group_grant:
        return (0, *age), "default"
    if attribution is not None and attribution.rank is not None:
        detail = generous if grant.is_group_grant else age
        return (1, attribution.rank, grant.is_group_grant, *detail), "order"
    if grant.is_group_grant:
        return (4, *generous), "generous"
    return ((2, *age), "default") if grant.default_cost_center else ((3, *age), "oldest")


def describe_attribution(grant: AttributionGrant) -> str:
    """One grant's attribution in words, for reviewing a gateway change."""

    value = grant.attribution or GrantAttribution()
    words = {
        "header-optional": "Header optional",
        "header-required": "Header required",
        "infer-only": "Chosen automatically only; the header is ignored",
    }
    parts = [words[value.mode]]
    if value.rank is not None:
        parts.append(f"position {value.rank + 1} in the organization's order")
    if value.own_default:
        parts.append("the holder's own default goes first")
    # Whose priority, and where in it, so a review shows a reordering and not only a new rule.
    parts += [
        f"position {item.position + 1} in the priority for "
        + (
            f"caller {item.object_id}"
            if item.kind == "caller"
            else f"group {item.object_id}, group rule {item.order}"
        )
        for item in value.preferences
    ]
    if value.refuse_undecided:
        parts.append("undecided calls are refused")
    return "; ".join(parts)


def ordered_grants[G: AttributionGrant](grants: Iterable[G]) -> list[tuple[G, AttributionReason]]:
    """A resource's grants in the order a call that names no cost center tries them."""

    placed = [(*_placed(grant), grant) for grant in grants]
    placed.sort(key=lambda item: item[0])
    return [(grant, reason) for _, reason, grant in placed]


def preferred_codes(
    grants: Iterable[AttributionGrant],
) -> list[tuple[AttributionPreference, list[str]]]:
    """Each priority rule that reaches ``grants``: who it is for, and its codes in order."""

    rules: dict[tuple[int, str, str], tuple[AttributionPreference, dict[int, str]]] = {}
    for grant in grants:
        if grant.attribution is None:
            continue
        for item in grant.attribution.preferences:
            key = (item.order, item.kind, item.object_id.casefold())
            rules.setdefault(key, (item, {}))[1][item.position] = grant.cost_center_code.casefold()
    return [
        (preference, [codes[position] for position in sorted(codes)])
        for _, (preference, codes) in sorted(rules.items(), key=lambda entry: entry[0])
    ]


def refuses_undecided(grants: Iterable[AttributionGrant]) -> bool:
    return any(
        grant.attribution is not None and grant.attribution.refuse_undecided for grant in grants
    )


# -- the same decision, for explaining it ----------------------------------------------------------


@dataclass(frozen=True)
class AttributionCaller:
    """A validated token as the gateway reads it: who it is, its kind, and its groups."""

    object_id: str
    application: bool = False
    group_ids: frozenset[str] = frozenset()
    groups_missing: bool = False


@dataclass(frozen=True)
class AttributionOutcome[G]:
    grant: G | None
    # ``ignored`` is a header the caller sent that a grant they hold says never to follow.
    source: Literal["header", "key", "inferred", "ignored"]
    reason: AttributionReason | None = None
    refusal: str | None = None
    # The cost centers the caller can name, as their codes.
    codes: tuple[str, ...] = ()


def held_grants[G: AttributionGrant](
    grants: Iterable[G], caller: AttributionCaller
) -> list[tuple[G, AttributionReason]]:
    """The grants a token matches, in the order the gateway tries them.

    A custom cost center needs its group in the token on every path. A token whose groups are
    missing matches no group and no custom cost center, which is how overage fails closed.
    """

    groups = (
        frozenset()
        if caller.groups_missing
        else frozenset(item.casefold() for item in caller.group_ids)
    )
    oid = caller.object_id.casefold()

    def matches(grant: AttributionGrant) -> bool:
        required = grant.required_cost_center_group_id
        if required is not None and required.casefold() not in groups:
            return False
        if grant.is_group_grant:
            return grant.object_id.casefold() in groups
        is_application = grant.subject.kind != EntitlementSubjectKind.USER
        return grant.object_id.casefold() == oid and is_application == caller.application

    return [(grant, reason) for grant, reason in ordered_grants(grants) if matches(grant)]


def resolve[G: AttributionGrant](
    grants: Sequence[G],
    caller: AttributionCaller,
    *,
    header: str = "",
    key_code: str | None = None,
) -> AttributionOutcome[G]:
    """The grant a call is charged to, exactly as the compiled gateway policy decides it.

    ``key_code`` is the cost center of the key presented with the token, which decides on its own.
    """

    held = held_grants(grants, caller)
    codes = tuple(dict.fromkeys(grant.cost_center_code.casefold() for grant, _ in held))
    selected = (key_code if key_code is not None else header).casefold()
    ignored = key_code is None and any(attribution_mode(grant) == "infer-only" for grant, _ in held)
    source: Literal["header", "key", "inferred", "ignored"] = (
        "key"
        if key_code is not None
        else "inferred"
        if not header
        else "ignored"
        if ignored
        else "header"
    )
    if selected and not ignored:
        found = next(
            (grant for grant, _ in held if grant.cost_center_code.casefold() == selected), None
        )
        refusal = None if found is not None else COST_CENTER_REFUSED
        return AttributionOutcome(found, source, refusal=refusal, codes=codes)
    candidates = [item for item in held if attribution_mode(item[0]) != "header-required"]
    if not candidates:
        return AttributionOutcome(
            None, source, refusal=COST_CENTER_REQUIRED if held else None, codes=codes
        )
    refuse = refuses_undecided(grants)
    # Groups the token leaves out could have put another cost center first, whatever the caller's
    # own priority says: it can list a custom cost center the token can't show they belong to.
    if refuse and caller.groups_missing and depends_on_groups(grants):
        return AttributionOutcome(None, source, refusal=COST_CENTER_AMBIGUOUS, codes=codes)
    groups = (
        frozenset()
        if caller.groups_missing
        else frozenset(item.casefold() for item in caller.group_ids)
    )
    for preference, preferred in preferred_codes(grants):
        applies = (
            preference.object_id.casefold() == caller.object_id.casefold()
            if preference.kind == "caller"
            else preference.object_id.casefold() in groups
        )
        for code in preferred if applies else ():
            for grant, _ in candidates:
                if grant.cost_center_code.casefold() == code:
                    return AttributionOutcome(grant, source, "priority", codes=codes)
    grant, reason = candidates[0]
    others = {item.cost_center_code.casefold() for item, _ in candidates}
    if refuse and reason in {"oldest", "generous"} and len(others) > 1:
        return AttributionOutcome(None, source, refusal=COST_CENTER_AMBIGUOUS, codes=codes)
    return AttributionOutcome(grant, source, reason, codes=codes)


def group_overlap_warning(grants: Iterable[AttributionGrant], *, model: str = "") -> str | None:
    """A plan's warning when members of several groups hold one resource more than once.

    Within a cost center only the most generous applies. Across cost centers it's the first the
    gateway tries, unless the call names another.
    """

    ordered = [grant for grant, _ in ordered_grants(grants) if grant.is_group_grant]
    if len(ordered) < 2:
        return None
    names = ", ".join(grant.display_name for grant in ordered)
    if len({grant.cost_center_id for grant in ordered}) == 1:
        which = "get only the most generous grant"
    else:
        which = "are charged to the first of these when a call names no cost center"
    return (
        f"Members of more than one of these groups {which}{model}: {names}. "
        f"{ordered[0].display_name} wins."
    )


def depends_on_groups(grants: Iterable[AttributionGrant]) -> bool:
    return any(
        grant.is_group_grant
        or grant.required_cost_center_group_id is not None
        or (
            grant.attribution is not None
            and any(item.kind == "group" for item in grant.attribution.preferences)
        )
        for grant in grants
    )


# -- the console's view ----------------------------------------------------------------------------


class AttributionPriorityUpdate(MosaicModel):
    principal_id: str = Field(min_length=1, max_length=128)
    cost_center_ids: list[str] = Field(min_length=1, max_length=MAX_PRIORITY_COST_CENTERS)


class AttributionExceptionUpdate(MosaicModel):
    scope: Literal["resource", "costCenter", "entitlement"]
    cost_center_id: str | None = Field(default=None, min_length=1, max_length=128)
    resource: EntitlementResource | None = None
    entitlement_id: str | None = Field(default=None, min_length=1, max_length=128)
    mode: AttributionMode


class AttributionPolicyUpdate(MosaicModel):
    """The whole policy, saved over the revision the administrator read."""

    revision: str | None = Field(default=None, max_length=256)
    mode: AttributionMode
    undecided: Literal["pick", "refuse"]
    order: list[str] = Field(default_factory=list, max_length=MAX_ORDER)
    priorities: list[AttributionPriorityUpdate] = Field(
        default_factory=list, max_length=MAX_PRIORITIES
    )
    exceptions: list[AttributionExceptionUpdate] = Field(
        default_factory=list, max_length=MAX_EXCEPTIONS
    )


class AttributionPolicyView(MosaicModel):
    revision: str | None = None
    mode: AttributionMode
    undecided: Literal["pick", "refuse"]
    order: list[str]
    priorities: list[AttributionPriority]
    exceptions: list[AttributionException]
    # True when some grants are chosen only by header while others make the gateway ignore it, so
    # a caller holding both can never be charged to the first.
    header_conflict: bool = False


class AttributionCheckRequest(MosaicModel):
    principal_id: str = Field(min_length=1, max_length=128)
    resource: EntitlementResource


class AttributionCheckCostCenter(MosaicModel):
    id: str
    name: str
    code: str
    mode: AttributionMode
    via_group_name: str | None = None


class AttributionCheckResult(MosaicModel):
    """Who pays when this caller names no cost center, from the last applied policy."""

    charged: AttributionCheckCostCenter | None = None
    reason: AttributionReason | None = None
    refusal: str | None = None
    header_ignored: bool = False
    held: list[AttributionCheckCostCenter] = Field(default_factory=list)
    groups_known: bool = True
    applied: bool = True
    # False when the resource takes keys only. A key charges its own cost center.
    tokens_accepted: bool = True
