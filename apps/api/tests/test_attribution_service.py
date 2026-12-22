"""Saving the attribution policy, what it makes pending, and what MOSAIC says about it."""

import json
from collections.abc import AsyncIterator

import pytest
from mosaic_api.attribution import (
    AttributionCheckRequest,
    AttributionExceptionUpdate,
    AttributionPolicyUpdate,
    AttributionPriorityUpdate,
)
from mosaic_api.domain import EntitlementCreate, EntitlementSubject, Principal
from mosaic_api.errors import ConflictError, DirectoryError, ValidationError
from mosaic_api.services.attribution import AttributionService
from mosaic_api.services.directory import Actor
from mosaic_api.services.model_access import cost_center_intent
from test_entra_cost_center_runtime import CENTER, GROUP, Estate, audit
from test_governed_lifecycle import ACTOR, TENANT, USER

GENERAL_CALLER = Actor(USER, TENANT, group_ids=frozenset({GROUP}))


@pytest.fixture
async def estate() -> AsyncIterator[Estate]:
    """Ada holds one model twice: her own grant under General, and Research's Automatic access."""

    built = Estate()
    await built.setup_all()
    await built.center()
    await built.grants.sync_cost_center_access(ACTOR, CENTER)
    await built.grants.create_entitlement(
        ACTOR,
        EntitlementCreate(
            subject=EntitlementSubject(kind="user", id=built.person.id),
            resource=built.resources[0],
        ),
    )
    await built.apply()
    yield built
    await built.mcps.aclose()
    await built.pools.aclose()
    await built.close()


def service(estate: Estate, *, directory: bool = True) -> AttributionService:
    return AttributionService(
        estate.cost_center_records,
        directory_repository=estate.directory,
        entitlement_repository=estate.entitlements,
        gateway_repository=estate.gateways,
        directory_lookup=estate.graph if directory else None,
    )


async def save(estate: Estate, **values: object) -> None:
    policies = service(estate)
    revision = (await policies.get(ACTOR)).revision
    update = {"mode": "header-optional", "undecided": "pick", "revision": revision, **values}
    await policies.save(ACTOR, AttributionPolicyUpdate.model_validate(update))


async def statuses(estate: Estate) -> dict[str, str]:
    return {
        item.cost_center_id: item.runtime.status
        for item in await estate.grants.list_entitlements(ACTOR)
        if item.runtime is not None and item.resource == estate.resources[0]
    }


async def model_grant(estate: Estate, center: str) -> str:
    return next(
        item.id
        for item in await estate.entitlements.list_entitlements(TENANT)
        if item.resource == estate.resources[0] and item.cost_center_id == center
    )


async def test_nothing_set_leaves_every_grants_intent_as_it_was(estate: Estate) -> None:
    view = await service(estate).get(ACTOR)
    assert (view.mode, view.undecided, view.order, view.exceptions) == (
        "header-optional",
        "pick",
        [],
        [],
    )
    book = await estate.grants.cost_center_book(TENANT)
    for item in await estate.entitlements.list_entitlements(TENANT):
        principal = await estate.directory.get_principal(TENANT, item.subject.id)
        intent = cost_center_intent(item, principal, book)
        # An absent key, not a null one, so a digest applied before this feature still matches.
        assert intent is not None and "attribution" not in intent.payload()
    # Saving the defaults is the same as never saving.
    await save(estate)
    settings = await estate.cost_center_records.get_settings(TENANT)
    assert settings is not None and "attribution" not in settings.model_dump(mode="json")
    assert set((await statuses(estate)).values()) == {"applied"}


async def test_an_order_waits_for_an_apply_and_then_moves_the_charge(estate: Estate) -> None:
    check = AttributionCheckRequest(principal_id=estate.person.id, resource=estate.resources[0])
    policies = service(estate)
    before = await policies.check(ACTOR, check)
    assert before.charged is not None and before.charged.code == "general"
    assert (before.reason, [item.code for item in before.held]) == ("default", ["general", "RES"])

    await save(estate, order=[CENTER])
    states = await statuses(estate)
    # The ranked center's grant waits for an apply. General's says nothing new, so it doesn't.
    assert states.pop(CENTER) == "pending"
    assert set(states.values()) == {"applied"}
    unapplied = await policies.check(ACTOR, check)
    assert unapplied.charged is not None and unapplied.charged.code == "general"

    await estate.apply()
    after = await policies.check(ACTOR, check)
    assert after.charged is not None and (after.charged.code, after.reason) == ("RES", "order")
    assert after.charged.via_group_name is not None
    assert set((await statuses(estate)).values()) == {"applied"}


async def test_a_priority_leaves_other_peoples_direct_grants_alone(estate: Estate) -> None:
    other = await estate.directory.create_principal(
        Principal(
            id="other",
            tenant_id=TENANT,
            object_id="77777777-7777-7777-7777-777777777777",
            kind="user",
            label="Grace",
        ),
        audit(),
    )
    general = next(iter(set(await statuses(estate)) - {CENTER}))
    await save(
        estate,
        priorities=[
            AttributionPriorityUpdate(principal_id=other.id, cost_center_ids=[general, CENTER])
        ],
    )
    states = await statuses(estate)
    # Research's group grant could be Grace's, so it's compiled again. Ada's own grant couldn't.
    assert states == {general: "applied", CENTER: "pending"}


async def test_every_kind_of_resource_compiles_the_policy(estate: Estate) -> None:
    await save(
        estate,
        exceptions=[
            AttributionExceptionUpdate(
                scope="costCenter", cost_center_id=CENTER, mode="header-required"
            )
        ],
    )
    for snapshot, fragment in zip(
        await estate.snapshots(), await estate.fragments(), strict=True
    ):
        modes = {
            grant.cost_center_id: grant.attribution.mode
            for grant in snapshot.grants
            if grant.attribution
        }
        assert modes == {CENTER: "header-required"}
        assert "mosaic-held" in fragment and "cost-center-required" in fragment


@pytest.mark.parametrize("scope", ["resource", "entitlement"])
async def test_the_narrower_setting_wins(estate: Estate, scope: str) -> None:
    grant = await model_grant(estate, CENTER)
    narrow = (
        {"scope": "resource", "resource": estate.resources[0].model_dump(mode="json")}
        if scope == "resource"
        else {"scope": "entitlement", "entitlement_id": grant}
    )
    await save(
        estate,
        mode="infer-only",
        exceptions=[
            {**narrow, "mode": "header-required"},
            {"scope": "costCenter", "cost_center_id": CENTER, "mode": "header-optional"},
        ],
    )
    [model, mcp, _] = await estate.snapshots()
    # A cost center's setting beats its resource's, and one grant's beats both.
    applied = {item.entitlement_id: item.attribution for item in model.grants}
    if scope == "entitlement":
        found = applied[grant]
        assert found is not None and found.mode == "header-required"
    else:
        assert applied[grant] is None
    assert mcp.grants[0].attribution is None


async def test_a_change_is_audited_and_never_overwrites_another(estate: Estate) -> None:
    policies = service(estate)
    stale = (await policies.get(ACTOR)).revision
    await save(estate, order=[CENTER])
    with pytest.raises(ConflictError) as refused:
        await policies.save(
            ACTOR,
            AttributionPolicyUpdate(revision=stale, mode="infer-only", undecided="pick"),
        )
    assert refused.value.details["reason"] == "attributionChanged"
    [event] = [
        item
        for item in estate.cost_center_records.audit_events.values()
        if item.action == "costCenter.attributionUpdated"
    ]
    assert event.details == {"order": {"from": [], "to": [CENTER]}}


async def test_an_unchanged_exception_keeps_who_set_it(estate: Estate) -> None:
    exception = {"scope": "costCenter", "cost_center_id": CENTER, "mode": "header-required"}
    policies = service(estate)
    first = Actor("admin-1", TENANT, name="Adele Vance")
    second = Actor("admin-2", TENANT, name="Lee Gu")
    for actor, order in ((first, []), (second, [CENTER])):
        view = await policies.get(actor)
        view = await policies.save(
            actor,
            AttributionPolicyUpdate.model_validate(
                {
                    "revision": view.revision,
                    "mode": "header-optional",
                    "undecided": "pick",
                    "order": order,
                    "exceptions": [exception],
                }
            ),
        )
        assert [item.set_by for item in view.exceptions] == ["Adele Vance"]
        assert view.exceptions[0].set_at is not None


@pytest.mark.parametrize(
    ("values", "reason"),
    [
        ({"order": ["costCenter-gone"]}, "unknownCostCenter"),
        (
            {"priorities": [{"principal_id": "person", "cost_center_ids": ["costCenter-gone"]}]},
            "unknownCostCenter",
        ),
        (
            {"priorities": [{"principal_id": "nobody", "cost_center_ids": [CENTER]}]},
            "unknownPrincipal",
        ),
        (
            {
                "exceptions": [
                    {"scope": "entitlement", "entitlement_id": "gone", "mode": "infer-only"}
                ]
            },
            "unknownException",
        ),
        ({"order": [CENTER, CENTER]}, None),
        ({"exceptions": [{"scope": "costCenter", "mode": "infer-only"}]}, "unknownException"),
    ],
)
async def test_a_policy_names_only_things_that_exist_and_each_once(
    estate: Estate, values: dict[str, object], reason: str | None
) -> None:
    with pytest.raises(ValidationError) as refused:
        await save(estate, **values)
    assert refused.value.details.get("reason") == reason


async def test_what_was_deleted_since_is_left_out_and_harmless(estate: Estate) -> None:
    grant = await model_grant(estate, CENTER)
    await save(
        estate,
        order=[CENTER],
        exceptions=[{"scope": "entitlement", "entitlement_id": grant, "mode": "header-required"}],
    )
    del estate.entitlements.entitlements[grant]
    view = await service(estate).get(ACTOR)
    assert view.exceptions == [] and view.order == [CENTER]


async def test_a_conflict_between_required_and_ignored_is_flagged(estate: Estate) -> None:
    exception = {"scope": "costCenter", "cost_center_id": CENTER, "mode": "header-required"}
    await save(estate, mode="infer-only", exceptions=[exception])
    assert (await service(estate).get(ACTOR)).header_conflict


async def test_a_check_says_when_groups_or_the_apply_are_missing(estate: Estate) -> None:
    check = AttributionCheckRequest(principal_id=estate.person.id, resource=estate.resources[0])
    unread = await service(estate, directory=False).check(ACTOR, check)
    assert not unread.groups_known and [item.code for item in unread.held] == ["general"]

    async def unavailable(*_args: object) -> set[str]:
        raise DirectoryError("Fictional Graph is unavailable")

    estate.graph.member_groups = unavailable  # type: ignore[method-assign]
    assert not (await service(estate).check(ACTOR, check)).groups_known
    pool = check.model_copy(update={"resource": estate.resources[2]})
    assert not (await service(estate).check(ACTOR, pool)).applied
    group = next(
        item
        for item in await estate.directory.list_principals(TENANT)
        if item.kind == "securityGroup"
    )
    with pytest.raises(ValidationError):
        await service(estate).check(ACTOR, check.model_copy(update={"principal_id": group.id}))


async def test_a_check_names_nobody_where_tokens_are_refused(estate: Estate) -> None:
    """Grants can stay applied on a resource that takes only keys."""

    snapshot = (await estate.snapshots())[2]
    keys_only = snapshot.settings.model_copy(update={"entra_enabled": False})
    await estate.gateways.record_model_pool_state(
        estate.pool.model_copy(
            update={
                "applied_access": snapshot.model_copy(update={"settings": keys_only}),
                "access_state": "applied",
            }
        )
    )
    assert snapshot.grants
    check = AttributionCheckRequest(principal_id=estate.person.id, resource=estate.resources[2])
    result = await service(estate).check(ACTOR, check)
    assert not result.tokens_accepted and result.charged is None and result.held == []


async def test_a_check_sees_every_grant_a_center_is_held_through(estate: Estate) -> None:
    """A direct and a group grant under one center: either can have the header ignored."""

    direct = await estate.direct(estate.resources[0])
    group = next(
        item.id
        for item in await estate.entitlements.list_entitlements(TENANT)
        if item.resource == estate.resources[0]
        and item.cost_center_id == CENTER
        and item.id != direct.id
    )
    await save(
        estate,
        exceptions=[{"scope": "entitlement", "entitlement_id": group, "mode": "infer-only"}],
    )
    await estate.apply()
    check = AttributionCheckRequest(principal_id=estate.person.id, resource=estate.resources[0])
    result = await service(estate).check(ACTOR, check)
    assert result.header_ignored
    assert {item.code: item.mode for item in result.held}["RES"] == "infer-only"


async def test_connection_details_say_who_pays_without_the_header(estate: Estate) -> None:
    keys = estate.keys()
    keys._directory_lookup = estate.graph
    grant = await model_grant(estate, CENTER)
    mine = await keys.connection(GENERAL_CALLER, grant)
    assert mine.attribution is not None and mine.attribution.without_header is not None
    assert (mine.attribution.header, mine.attribution.without_header.code) == (
        "optional",
        "general",
    )
    assert mine.attribution.reason == "default"
    assert [item.code for item in mine.attribution.cost_centers] == ["general", "RES"]

    exception = {"scope": "costCenter", "cost_center_id": CENTER, "mode": "infer-only"}
    await save(estate, order=[CENTER], exceptions=[exception])
    await estate.apply()
    ignored = (await keys.connection(GENERAL_CALLER, grant)).attribution
    assert ignored is not None and ignored.without_header is not None
    assert (ignored.header, ignored.mode_scope, ignored.without_header.code) == (
        "ignored",
        "costCenter",
        "RES",
    )
    # An administrator reads the same from the directory. A group's grant is anyone's.
    general = next(
        item.id
        for item in await estate.entitlements.list_entitlements(TENANT)
        if item.subject.id == estate.person.id
    )
    seen = (await keys.connection(ACTOR, general, administrator=True)).attribution
    assert seen is not None and seen.header == "ignored" and seen.without_header is not None
    anyone = (await keys.connection(ACTOR, grant, administrator=True)).attribution
    assert anyone is not None and anyone.without_header is None and not anyone.groups_known
    # What a caller reads names only cost centers they hold a grant under.
    body = json.loads(ignored.model_dump_json(by_alias=True))
    assert {item["code"] for item in body["costCenters"]} == {"general", "RES"}
