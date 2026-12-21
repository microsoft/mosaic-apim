"""Per-person budgets by role: who holds which, what a check blocks, and what the gateway refuses.

Built on ``test_budgets``' estate. Research has Bob's direct grant, 100,000 tokens a day on 16, 17
and 18 March 2026, and the Analysts group's, through which Carol used the same on the 17th. The
18th, a Wednesday, is today. See ADR 0033.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any, cast
from uuid import UUID

import pytest
from apim_double import policy_expression_error
from mosaic_api.budgets import NONE_BLOCKED, budget_key, parse_blocked_list
from mosaic_api.domain import DirectoryObject, PrincipalKind
from mosaic_api.integrations.access_policy import (
    BLOCKED_PEOPLE_UNREADABLE,
    PERSON_BUDGET_DENIED,
    grant_counter_identity,
    render_governed_policy,
)
from mosaic_api.role_budgets import (
    BLOCKED_PEOPLE_NAMED_VALUES,
    BudgetRole,
    PeriodUse,
    PersonUse,
    RoleBudgetsUpdate,
    RoleMember,
    blocked_people_lists,
    judge_person,
    limit_statuses,
    period_end,
    period_start,
    person_key,
    role_for,
)
from mosaic_api.services.analytics import NameCache
from mosaic_api.services.cost_centers import load_book
from mosaic_api.services.role_budgets import RoleBudgetService
from pydantic import ValidationError
from test_access_policy import _fragment, _publication, _snapshot, _variable_values
from test_budgets import Budgets, budgets
from test_cost import ALICE, BOB, CAROL, GATEWAY, TENANT, Harness, harness, settings
from test_cost_center_analytics import GENERAL, RESEARCH
from test_cost_center_policy import _rejection, _same_person_grants, _status

__all__ = ["budgets", "harness", "settings"]

ENGINEERS = "77777777-7777-4777-8777-777777777777"
NOW = datetime(2026, 3, 18, 15, 30, tzinfo=UTC)
PATH = f"/api/v1/cost-centers/{RESEARCH}/role-budgets"


class Directory:
    """Graph's group membership, as far as roles need it."""

    def __init__(self) -> None:
        self.groups: dict[str, set[str]] = {}
        self.failing = False
        self.reads = 0

    async def member_groups(self, object_id: str, group_object_ids: Sequence[str]) -> set[str]:
        self.reads += 1
        if self.failing:
            raise RuntimeError("Graph is unavailable")
        return self.groups.get(object_id, set()) & set(group_object_ids)


class Roles:
    def __init__(self, budgets: Budgets) -> None:
        self.budgets = budgets
        self.harness: Harness = budgets.harness
        self.directory = Directory()
        state = self.harness.state
        self.service = RoleBudgetService(
            state.budget_repository,
            cost_center_repository=state.cost_center_repository,
            gate=budgets.gate,
            analytics=state.analytics_service,
            directory=cast(Any, self.directory),
            portal=state.portal_service,
            tenant_id=TENANT,
            clock=lambda: self.harness.now,
        )
        budgets.service.use_roles(self.service)
        state.role_budget_service = self.service

    def save(self, roles: list[dict[str, Any]], action: str = "block", status: int = 200) -> Any:
        return self.budgets.put(PATH, {"roles": roles, "action": action}, status)

    @property
    def blocked(self) -> set[str]:
        found: set[str] = set()
        for name in BLOCKED_PEOPLE_NAMED_VALUES:
            value = self.budgets.gateway.values.get(name, NONE_BLOCKED)
            found |= parse_blocked_list(value) or set()
        return found


@pytest.fixture
async def roles(budgets: Budgets) -> Roles:
    await budgets.manage_gateway()
    return Roles(budgets)


def _limit(amount: float, unit: str = "tokens", period: str = "month") -> dict[str, Any]:
    return {"unit": unit, "period": period, "amount": amount}


def _daily(*limits: dict[str, Any]) -> dict[str, Any]:
    return {"id": "daily", "name": "Daily user", "default": True, "limits": list(limits)}


def _engineer(*limits: dict[str, Any], **member: Any) -> dict[str, Any]:
    who = member or {"kind": "group", "objectId": ENGINEERS, "name": "Engineers"}
    return {"id": "engineer", "name": "Engineer", "members": [who], "limits": list(limits)}


# -- the rules -------------------------------------------------------------------------------


def test_periods_are_utc_and_weeks_start_on_monday() -> None:
    assert period_start("day", NOW) == date(2026, 3, 18)
    assert period_start("week", NOW) == date(2026, 3, 16)
    assert period_start("month", NOW) == date(2026, 3, 1)
    assert period_end("day", NOW) == datetime(2026, 3, 19, tzinfo=UTC)
    assert period_end("week", NOW) == datetime(2026, 3, 23, tzinfo=UTC)
    assert period_end("month", datetime(2026, 12, 31, tzinfo=UTC)) == datetime(
        2027, 1, 1, tzinfo=UTC
    )


@pytest.mark.parametrize(
    "roles",
    [
        [],
        [_daily()],
        [_daily(_limit(0))],
        [_daily(_limit(1.5))],
        [_daily(_limit(10), _limit(20))],
        [_daily(_limit(10)), {**_daily(_limit(10)), "id": "b", "name": "Other"}],
        [_daily(_limit(10)), {**_engineer(_limit(10)), "name": "daily USER"}],
        [{"id": "x", "name": "Nobody", "limits": [_limit(10)]}],
        [{**_engineer(_limit(10)), "default": True}],
    ],
)
def test_roles_that_make_no_sense_are_refused(roles: list[dict[str, Any]]) -> None:
    with pytest.raises(ValidationError):
        RoleBudgetsUpdate.model_validate({"roles": roles})


def _role(name: str, *members: RoleMember, default: bool = False) -> BudgetRole:
    return BudgetRole.model_validate(
        {"name": name, "default": default, "members": list(members), "limits": [_limit(10)]}
    )


def test_a_person_holds_the_first_role_that_covers_them() -> None:
    default = _role("Daily", default=True)
    power = _role("Power", RoleMember(kind="group", object_id="g-power"))
    named = _role("Named", RoleMember(kind="person", object_id="ADA"))
    order = [default, named, power]

    assert role_for(order, "Ada", {"g-power"}) is named
    assert role_for(order, "ben", {"G-POWER"}) is power
    assert role_for(order, "cat", set()) is default
    assert role_for([named, power], "cat", set()) is None
    # Named before any group: their groups don't matter. Otherwise not knowing them is an error.
    assert role_for(order, "ada", None) is named
    with pytest.raises(LookupError):
        role_for(order, "ben", None)


def test_unpriced_use_never_lifts_a_block_or_starts_one() -> None:
    role = BudgetRole.model_validate(_daily(_limit(5, "usd")))
    over = PersonUse("ada", "Ada", periods={"month": PeriodUse(tokens=9, cost=5.0)})
    unknown = PersonUse("ada", "Ada", periods={"month": PeriodUse(tokens=9, cost=None)})
    partly = PersonUse(
        "ada", "Ada", periods={"month": PeriodUse(tokens=9, cost=1.0, lower_bound=True)}
    )
    block = judge_person(role, over, None, NOW)

    assert block is not None
    assert judge_person(role, unknown, None, NOW) is None
    for uncertain in (unknown, partly):
        kept = judge_person(role, uncertain, block, NOW)
        assert kept is not None
        assert kept.blocked_at == block.blocked_at
        assert judge_person(role, uncertain, block, NOW + timedelta(days=31)) is None


def test_blocked_people_spread_over_the_lists_and_the_newest_are_left_out_when_full() -> None:
    keys = [person_key(RESEARCH, f"person-{number}") for number in range(3000)]

    values, left = blocked_people_lists(keys)

    held = {key for value in values.values() for key in parse_blocked_list(value) or set()}
    assert set(values) == set(BLOCKED_PEOPLE_NAMED_VALUES)
    assert all(len(value) <= 4096 for value in values.values())
    assert len(held) == 4 * 315
    assert held | set(left) == set(keys)
    assert set(keys[:500]) <= held


# -- the check -------------------------------------------------------------------------------


async def test_person_use_is_what_analytics_priced_for_each_person(roles: Roles) -> None:
    analytics = roles.harness.state.analytics_service

    usage = await analytics.person_use(TENANT, [RESEARCH, GENERAL])
    spend = await analytics.cost_center_spend(TENANT, GENERAL)

    assert usage is not None and spend is not None
    bob = usage[RESEARCH][BOB]
    assert bob.person is True
    assert [bob.periods[item].tokens for item in ("day", "week", "month")] == [
        100_000,
        300_000,
        300_000,
    ]
    assert "day" not in usage[RESEARCH][CAROL].periods
    assert ALICE not in usage[RESEARCH]
    alice = usage[GENERAL][ALICE].periods["month"].cost
    assert alice is not None and 0 < alice <= spend.month_to_date


async def test_someone_over_their_budget_is_blocked_and_the_rest_of_the_team_isnt(
    roles: Roles,
) -> None:
    view = roles.save([_daily(_limit(200_000))])

    people = {row["objectId"]: row for row in view["people"]}
    assert people[BOB]["level"] == "blocked"
    assert people[BOB]["roleName"] == "Daily user"
    assert people[BOB]["limits"][0]["used"] == 300_000
    assert people[BOB]["limits"][0]["resetsAt"].startswith("2026-04-01T00:00:00")
    assert people[CAROL]["level"] == "ok"
    assert roles.blocked == {person_key(RESEARCH, BOB)}
    # The cost center itself isn't blocked.
    assert roles.budgets.gateway.blocked == NONE_BLOCKED
    [gateway] = view["gateways"]
    assert (gateway["gatewayId"], gateway["enforcing"]) == (GATEWAY, True)
    writes = len(roles.budgets.gateway.writes)
    await roles.budgets.check()
    assert len(roles.budgets.gateway.writes) == writes


async def test_the_cost_centers_own_budget_applies_above_its_roles(roles: Roles) -> None:
    roles.save([_daily(_limit(10_000_000))])
    roles.budgets.budget(4000, action="block")

    # No one is over their own budget, and the shared one still stops everyone.
    assert roles.blocked == set()
    assert roles.budgets.gateway.blocked == budget_key(RESEARCH)
    # Either can exist without the other.
    assert roles.harness.client.delete(PATH).status_code == 204
    shared = roles.harness.get(f"/api/v1/cost-centers/{RESEARCH}/budget")
    assert shared["status"]["level"] == "blocked"


async def test_a_role_that_only_warns_blocks_no_one(roles: Roles) -> None:
    view = roles.save([_daily(_limit(200_000))], action="continue")

    assert view["people"][0]["level"] == "exceeded"
    assert (view["over"], view["blocked"]) == (1, 0)
    assert roles.blocked == set()


async def test_an_entra_group_gives_its_members_their_own_amount(roles: Roles) -> None:
    roles.directory.groups[BOB] = {ENGINEERS}

    view = roles.save([_engineer(_limit(900_000)), _daily(_limit(50_000))])

    people = {row["objectId"]: row for row in view["people"]}
    assert (people[BOB]["roleName"], people[BOB]["level"]) == ("Engineer", "ok")
    assert (people[CAROL]["roleName"], people[CAROL]["level"]) == ("Daily user", "blocked")
    assert roles.blocked == {person_key(RESEARCH, CAROL)}


async def test_dollar_budgets_use_the_cost_tabs_prices(roles: Roles) -> None:
    usage = await roles.harness.state.analytics_service.person_use(TENANT, [RESEARCH])
    assert usage is not None
    cost = usage[RESEARCH][BOB].periods["month"].cost
    assert cost is not None and cost > 1

    roles.save([_daily(_limit(round(cost + 1, 2), "usd"))])
    assert person_key(RESEARCH, BOB) not in roles.blocked
    roles.save([_daily(_limit(round(cost - 1, 2), "usd"))])
    assert person_key(RESEARCH, BOB) in roles.blocked


async def test_a_daily_block_ends_with_its_day_without_new_figures(roles: Roles) -> None:
    roles.save([_daily(_limit(100_000, period="day"))])
    assert roles.blocked == {person_key(RESEARCH, BOB)}
    service = roles.budgets.service
    await service._tick()

    # The loop wakes for midnight UTC, and that pass is a full one.
    roles.harness.now = datetime(2026, 3, 18, 23, 59, 58, tzinfo=UTC)
    assert service._delay(roles.harness.now) <= 3
    roles.harness.now = datetime(2026, 3, 19, 0, 0, 1, tzinfo=UTC)
    await service._tick()

    assert roles.blocked == set()


async def test_unreadable_groups_or_figures_leave_blocks_as_they_were(
    roles: Roles, monkeypatch: pytest.MonkeyPatch
) -> None:
    roles.save([_engineer(_limit(200_000)), _daily(_limit(200_000))])
    assert roles.blocked == {person_key(RESEARCH, BOB)}

    roles.service._groups.clear()
    roles.directory.failing = True
    await roles.budgets.check()
    assert roles.blocked == {person_key(RESEARCH, BOB)}
    assert roles.harness.get(PATH)["unresolved"] == 2

    async def broken(*_args: Any) -> None:
        raise RuntimeError("Cosmos is unavailable")

    monkeypatch.setattr(roles.harness.state.analytics_service, "person_use", broken)
    await roles.budgets.check()
    assert roles.blocked == {person_key(RESEARCH, BOB)}


async def test_groups_are_read_once_for_a_while(roles: Roles) -> None:
    roles.save([_engineer(_limit(1_000_000))])
    reads = roles.directory.reads

    await roles.budgets.check()

    assert roles.directory.reads == reads
    # No role covers them, so nothing limits them here.
    assert roles.harness.get(PATH)["uncovered"] == 2


async def test_removing_the_roles_lifts_every_block(roles: Roles) -> None:
    roles.save([_daily(_limit(1))])
    assert len(roles.blocked) == 2

    assert roles.harness.client.delete(PATH).status_code == 204

    assert roles.blocked == set()
    assert roles.harness.get(PATH)["roles"] == []
    assert roles.harness.client.delete(PATH).status_code == 404
    actions = [
        item.action for item in roles.harness.state.budget_repository.audit_events.values()
    ]
    assert {
        "roleBudgets.created",
        "roleBudgets.deleted",
        "budget.personBlocked",
        "gateway.blockedPeopleUpdated",
    } <= set(actions)


def _unblocked(roles: Roles) -> list[tuple[Any, Any, Any]]:
    return sorted(
        (item.details["personObjectId"], item.details["roleId"], item.details.get("reason"))
        for item in roles.harness.state.budget_repository.audit_events.values()
        if item.action == "budget.personUnblocked"
    )


async def test_removing_the_roles_records_each_person_it_unblocks(roles: Roles) -> None:
    roles.save([_daily(_limit(1))])

    assert roles.harness.client.delete(PATH).status_code == 204

    expected = sorted((person, "daily", "removed") for person in (BOB, CAROL))
    assert _unblocked(roles) == expected
    await roles.budgets.check()
    assert _unblocked(roles) == expected


async def test_roles_set_again_during_a_removal_keep_their_blocks(
    roles: Roles, monkeypatch: pytest.MonkeyPatch
) -> None:
    roles.save([_daily(_limit(1))])
    repository = roles.harness.state.budget_repository
    remove = repository.delete_role_budget_state
    old = await repository.get_role_budgets(TENANT, RESEARCH)
    assert old is not None

    async def set_again_first(tenant_id: str, cost_center_id: str, **options: Any) -> bool:
        monkeypatch.setattr(repository, "delete_role_budget_state", remove)
        await repository.save_role_budgets(
            old.model_copy(update={"etag": None}),
            roles.service._event(cost_center_id, "roleBudgets.created", "admin", {}),
        )
        book = await load_book(roles.harness.state.cost_center_repository, tenant_id)
        await roles.service.judge(book, only=[cost_center_id])
        return bool(await remove(tenant_id, cost_center_id, **options))

    monkeypatch.setattr(repository, "delete_role_budget_state", set_again_first)
    await roles.service._remove(old, "admin", reason="removed")

    state = await repository.get_role_budget_state(TENANT, RESEARCH)
    assert state is not None
    assert set(state.blocked) == {BOB, CAROL}
    assert _unblocked(roles) == []


async def test_blocks_left_without_roles_are_cleared_and_recorded(roles: Roles) -> None:
    roles.save([_daily(_limit(1))])
    repository = roles.harness.state.budget_repository
    repository.role_budgets.clear()

    await roles.budgets.check()

    assert await repository.get_role_budget_state(TENANT, RESEARCH) is None
    assert len(_unblocked(roles)) == 2


def test_partly_priced_spend_is_a_lower_bound() -> None:
    role = BudgetRole.model_validate(_daily(_limit(100, "usd"), _limit(1_000)))
    use = PersonUse(BOB, "Bob", periods={"month": PeriodUse(500, 20.0, lower_bound=True)})

    dollars, tokens = limit_statuses(role, use, NOW)

    assert (dollars.used, dollars.lower_bound) == (20.0, True)
    assert (tokens.used, tokens.lower_bound) == (500, False)


class Lookup:
    """The directory, which knows everyone as a person."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    async def get_object(self, object_id: str) -> DirectoryObject | None:
        self.asked.append(object_id)
        return DirectoryObject(
            object_id=object_id, kind=PrincipalKind.USER, display_name="Someone", detail=None
        )


async def test_someone_known_only_by_a_past_grants_name_is_looked_up(
    roles: Roles, monkeypatch: pytest.MonkeyPatch
) -> None:
    analytics = roles.harness.state.analytics_service
    lookup = Lookup()

    # The cache itself only looks up real object IDs, which this estate's people don't have.
    async def resolve(object_ids: Sequence[str], *, limit: int) -> dict[str, Any]:
        return {item: await lookup.get_object(item) for item in object_ids}

    monkeypatch.setattr(analytics._people, "resolve", resolve)
    scoped = analytics._scope

    async def without_bob(*args: Any, **options: Any) -> Any:
        scope = await scoped(*args, **options)
        scope.principals_by_object.pop(BOB, None)
        scope.subject_names[BOB] = "Bob"
        return scope

    monkeypatch.setattr(analytics, "_scope", without_bob)

    usage = await analytics.person_use(TENANT, [RESEARCH])

    assert usage is not None
    assert BOB in lookup.asked
    assert usage[RESEARCH][BOB].person is True


async def test_lookups_get_further_through_a_large_estate_at_each_check() -> None:
    lookup = Lookup()
    callers = [str(UUID(int=number)) for number in range(1, 13)]
    cache = NameCache(cast(Any, lookup), max_entries=20)

    for _ in range(3):
        found = await cache.resolve(callers, limit=4)

    assert set(found) == set(callers)
    assert lookup.asked == callers

    # When it's full, only the oldest go.
    small = NameCache(cast(Any, lookup), max_entries=6)
    await small.resolve(callers[:4], limit=4)
    await small.resolve(callers[4:8], limit=4)
    lookup.asked.clear()
    assert set(await small.resolve(callers[2:8], limit=4)) == set(callers[2:8])
    assert lookup.asked == []


async def test_roles_are_for_administrators_and_people_see_only_their_own(roles: Roles) -> None:
    roles.save([_daily(_limit(400_000), _limit(150_000, period="day"))])

    roles.harness.sign_in(BOB, ["User"])
    assert roles.harness.client.get(PATH).status_code == 403
    [mine] = roles.harness.get("/api/v1/me/role-budgets")
    assert mine["costCenter"]["id"] == RESEARCH
    assert mine["roleName"] == "Daily user"
    assert [(item["period"], item["used"]) for item in mine["limits"]] == [
        ("month", 300_000),
        ("day", 100_000),
    ]
    assert CAROL not in json.dumps(mine)


# -- the gateway -----------------------------------------------------------------------------


def test_the_policy_refuses_only_a_listed_person_and_fails_closed() -> None:
    grants = _same_person_grants()
    publication = _publication()
    fragment = _fragment(_snapshot(grants=grants))

    [key] = _variable_values(fragment, "mosaic-person-key")
    # The same key MOSAIC lists: the first digits of SHA-256 over the cost center's key and the
    # person's object ID.
    assert '(string)context.Variables["mosaic-budget-key"]' in key
    assert 'GetBytes(center + ":" + person)' in key
    assert "Substring(0, 12).ToLowerInvariant()" in key
    # A key alone names its grant's own person.
    for grant in grants:
        assert (
            f'grant == "{grant_counter_identity(publication, grant)}") '
            f'{{ person = "{grant.object_id.lower()}"; }}'
        ) in key
    unreadable = _rejection(fragment, "person-budget-list")
    blocked = _rejection(fragment, "person-budget")
    for when in (unreadable, blocked):
        assert re.findall(r"\{\{(.+?)\}\}", when.attrib["condition"]) == list(
            BLOCKED_PEOPLE_NAMED_VALUES
        )
    assert _status(unreadable) == ("503", BLOCKED_PEOPLE_UNREADABLE)
    assert _status(blocked) == ("403", PERSON_BUDGET_DENIED)
    rendered = render_governed_policy(publication, _snapshot(grants=grants))
    assert policy_expression_error(rendered.fragment_xml) is None
