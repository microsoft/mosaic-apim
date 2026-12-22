"""Contacts ask, administrators decide, MOSAIC applies once."""

import asyncio
from typing import Any
from uuid import uuid4

import pytest
from mosaic_api.errors import ConflictError, DomainError
from test_budgets import OWNERS, budgets
from test_cost import ALICE, BOB, TENANT, harness, settings
from test_cost_center_analytics import RESEARCH
from test_cost_center_contacts import (
    BASE,
    CONTACT,
    OTHER,
    OTHER_CONTACT,
    Contacts,
    contacts,
)
from test_role_budgets import _daily, _engineer, _limit, roles

__all__ = ["budgets", "contacts", "harness", "roles", "settings"]

ADMIN_PATH = "/api/v1/cost-center-change-requests"


def _shared(amount: float, **values: Any) -> dict[str, Any]:
    return {"kind": "sharedBudget", "amount": amount, **values}


def _ask(
    contacts: Contacts,
    change: dict[str, Any],
    *,
    who: str = CONTACT,
    status: int = 201,
    key: str | None = None,
    center: str = RESEARCH,
) -> Any:
    contacts.contact(who)
    response = contacts.client.post(
        f"{BASE}/{center}/change-requests",
        json={
            "change": change,
            "justification": "The pilot runs through the month.",
            "idempotencyKey": key or str(uuid4()),
        },
    )
    assert response.status_code == status, response.text
    return response.json()


def _review(contacts: Contacts, request_id: str) -> Any:
    contacts.admin()
    return contacts.harness.get(f"{ADMIN_PATH}/{request_id}")


def _decide(
    contacts: Contacts,
    request_id: str,
    outcome: str,
    *,
    revision: str | None = None,
    status: int = 200,
    **payload: Any,
) -> Any:
    contacts.admin()
    response = contacts.client.post(
        f"{ADMIN_PATH}/{request_id}/{outcome}",
        json={"revision": revision or _review(contacts, request_id)["revision"], **payload},
    )
    assert response.status_code == status, response.text
    return response.json()


def _budget(contacts: Contacts) -> Any:
    contacts.admin()
    return contacts.harness.get(f"/api/v1/cost-centers/{RESEARCH}/budget")


def _audits(contacts: Contacts, action: str) -> list[Any]:
    return [
        event
        for source in (
            contacts.state.entitlement_repository,
            contacts.state.budget_repository,
        )
        for event in source.audit_events.values()
        if event.action == action
    ]


@pytest.mark.parametrize("role", ["technical", "billing"])
async def test_approving_a_budget_request_applies_only_its_amount(
    contacts: Contacts, role: str
) -> None:
    await contacts.assign(**{role: [CONTACT]})
    contacts.admin()
    contacts.budgets.budget(
        50, action="block", thresholds=[60, 90], recipients=["finance@contoso.com"]
    )
    asked = _ask(contacts, _shared(200))
    assert asked["state"] == "pending" and asked["before"]["amount"] == 50
    assert asked["requestedByYou"] is True
    # Asking changes nothing.
    assert _budget(contacts)["amount"] == 50

    review = _review(contacts, asked["id"])
    assert review["requesterRoles"] == [role] and review["requesterIsContact"] is True
    assert review["current"]["amount"] == 50 and review["changedSinceRequest"] is False
    assert contacts.harness.get("/api/v1/request-counts")["pendingChangeCount"] == 1
    decided = _decide(contacts, asked["id"], "approve", note="Agreed")
    assert (decided["state"], decided["applyState"]) == ("approved", "applied")
    budget = _budget(contacts)
    assert budget["amount"] == 200 and budget["action"] == "block"
    assert budget["thresholds"] == [60, 90] and budget["recipients"] == ["finance@contoso.com"]
    assert budget["owners"] == OWNERS
    assert contacts.harness.get("/api/v1/request-counts")["pendingChangeCount"] == 0

    [update] = _audits(contacts, "budget.updated")
    assert update.actor_object_id == ALICE
    assert update.details["changeRequestId"] == asked["id"]
    [approved] = _audits(contacts, "costCenterChangeRequest.approved")
    assert approved.actor_object_id == ALICE and approved.resource_id == asked["id"]
    assert approved.details["costCenterId"] == RESEARCH
    assert approved.details["outcome"] == "approved" and approved.details["reason"] == "Agreed"

    contacts.contact()
    seen = contacts.view(f"change-requests/{asked['id']}")
    assert seen["applyState"] == "applied" and seen["decisionNote"] == "Agreed"


async def test_a_different_amount_can_be_approved_and_a_first_budget_created(
    contacts: Contacts,
) -> None:
    asked = _ask(contacts, _shared(200))
    assert asked["before"]["amount"] is None
    decided = _decide(contacts, asked["id"], "approve", amount=120)
    assert decided["approvedAmount"] == 120 and decided["applyState"] == "applied"
    budget = _budget(contacts)
    assert budget["amount"] == 120 and budget["action"] == "continue"
    # Repeating the decision converges; another amount doesn't rewrite it.
    assert _decide(contacts, asked["id"], "approve", amount=120)["approvedAmount"] == 120
    _decide(contacts, asked["id"], "approve", amount=130, status=409)
    assert len(_audits(contacts, "budget.created")) == 1


async def test_a_role_request_changes_that_role_only(contacts: Contacts) -> None:
    contacts.admin()
    before = contacts.roles.save(
        [
            _engineer(_limit(80, "usd"), kind="person", objectId=BOB, name="Bob"),
            _daily(_limit(20, "usd")),
        ],
        action="continue",
    )
    _ask(contacts, {"kind": "roleBudget", "roleId": "missing", "limits": [_limit(5)]}, status=404)
    asked = _ask(
        contacts, {"kind": "roleBudget", "roleId": "daily", "limits": [_limit(30, "usd")]}
    )
    assert asked["before"]["roleName"] == "Daily user"
    _decide(contacts, asked["id"], "approve", amount=5, status=422)
    assert _decide(contacts, asked["id"], "approve")["applyState"] == "applied"
    after = contacts.harness.get(f"/api/v1/cost-centers/{RESEARCH}/role-budgets")
    assert after["roles"][0] == before["roles"][0] and after["action"] == "continue"
    assert after["roles"][1]["limits"][0]["amount"] == 30


async def test_other_settings_are_recorded_for_an_administrator_to_make(
    contacts: Contacts,
) -> None:
    change = {"kind": "other", "topic": "limits", "description": "Raise GPT-4o's rate."}
    asked = _ask(contacts, change)
    decided = _decide(contacts, asked["id"], "approve", note="Done by hand")
    assert (decided["state"], decided["applyState"]) == ("approved", "notApplicable")
    assert contacts.harness.get("/api/v1/request-counts")["pendingChangeCount"] == 0
    _decide(contacts, asked["id"], "apply", status=409)


async def test_submission_is_bounded_idempotent_and_one_at_a_time(contacts: Contacts) -> None:
    contacts.admin()
    contacts.budgets.budget(50)
    for change in (
        _shared(0),
        _shared(2e9),
        _shared(50),
        {"kind": "other", "topic": "limits", "description": "  "},
        {"kind": "roleBudget", "roleId": "daily", "limits": []},
    ):
        _ask(contacts, change, status=422)
    key = str(uuid4())
    first = _ask(contacts, _shared(80), key=key)
    assert _ask(contacts, _shared(80), key=key)["id"] == first["id"]
    _ask(contacts, _shared(90), key=key, status=409)
    # Another contact can't stack a second request on the same budget.
    await contacts.assign(technical=[CONTACT], billing=[OTHER_CONTACT])
    _ask(contacts, _shared(90), who=OTHER_CONTACT, status=409)
    seen = contacts.view(f"change-requests/{first['id']}")
    assert seen["requestedByYou"] is False
    withdraw = f"{BASE}/{RESEARCH}/change-requests/{first['id']}/withdraw"
    assert contacts.client.post(withdraw).status_code == 409
    contacts.contact()
    assert contacts.client.post(withdraw).json()["state"] == "withdrawn"
    assert contacts.client.post(withdraw).json()["state"] == "withdrawn"
    _ask(contacts, _shared(90), who=OTHER_CONTACT)


async def test_a_request_cannot_be_reached_through_another_center_or_after_removal(
    contacts: Contacts,
) -> None:
    asked = _ask(contacts, _shared(80))
    await contacts.assign(OTHER, technical=[CONTACT])
    path = f"change-requests/{asked['id']}"
    contacts.contact()
    contacts.view(path, OTHER, 404)
    assert contacts.view("change-requests", OTHER) == []
    _ask(contacts, _shared(80), who=OTHER_CONTACT, status=404)

    await contacts.assign(technical=[])
    contacts.contact()
    contacts.view(path, status=404)
    withdraw = f"{BASE}/{RESEARCH}/{path}/withdraw"
    assert contacts.client.post(withdraw).status_code == 404
    contacts.view(path, OTHER, 404)
    # The administrator still sees it, and that its author is no longer a contact.
    assert _review(contacts, asked["id"])["requesterIsContact"] is False


async def test_a_decision_needs_the_value_it_was_reviewed_against(contacts: Contacts) -> None:
    contacts.admin()
    contacts.budgets.budget(50)
    asked = _ask(contacts, _shared(80))
    stale = _review(contacts, asked["id"])["revision"]
    contacts.harness.now = contacts.harness.now.replace(minute=contacts.harness.now.minute + 1)
    contacts.budgets.budget(60)
    review = _review(contacts, asked["id"])
    assert review["changedSinceRequest"] is True and review["current"]["amount"] == 60
    _decide(contacts, asked["id"], "approve", revision=stale, status=409)
    _decide(contacts, asked["id"], "deny", revision=stale, note="No", status=409)
    assert _budget(contacts)["amount"] == 60


async def test_a_denial_is_final_and_needs_a_reason(contacts: Contacts) -> None:
    asked = _ask(contacts, _shared(80))
    _decide(contacts, asked["id"], "deny", status=422)
    revision = _review(contacts, asked["id"])["revision"]
    denied = _decide(contacts, asked["id"], "deny", note="Not this quarter")
    assert denied["state"] == "denied" and denied["applyState"] == "notApplicable"
    assert _decide(contacts, asked["id"], "deny", note="Again")["decisionNote"] == (
        "Not this quarter"
    )
    _decide(contacts, asked["id"], "approve", status=409)
    _decide(contacts, asked["id"], "approve", revision=revision, status=409)
    assert _budget(contacts) is None


async def test_concurrent_decisions_leave_one_outcome_and_at_most_one_write(
    contacts: Contacts,
) -> None:
    from mosaic_api.cost_center_change_requests import ChangeApproval, ChangeDenial
    from mosaic_api.services.directory import Actor

    asked = _ask(contacts, _shared(80))
    revision = _review(contacts, asked["id"])["revision"]
    first, second = Actor(ALICE, TENANT, name="Alice"), Actor(BOB, TENANT, name="Bob")
    results = await asyncio.gather(
        contacts.changes.approve(first, asked["id"], ChangeApproval(revision=revision)),
        contacts.changes.deny(second, asked["id"], ChangeDenial(revision=revision, note="No")),
        contacts.changes.approve(second, asked["id"], ChangeApproval(revision=revision)),
        return_exceptions=True,
    )
    failures = [item for item in results if isinstance(item, BaseException)]
    assert all(isinstance(item, ConflictError) for item in failures)
    final = _review(contacts, asked["id"])
    decisions = _audits(contacts, "costCenterChangeRequest.approved") + _audits(
        contacts, "costCenterChangeRequest.denied"
    )
    assert len(decisions) == 1
    writes = len(_audits(contacts, "budget.created"))
    assert writes == (1 if final["state"] == "approved" else 0)


async def test_a_failed_apply_keeps_the_decision_and_can_be_finished_or_closed(
    contacts: Contacts, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = contacts.budgets.service.set_budget
    calls = 0

    async def refuse(*_args: Any, **_values: Any) -> Any:
        nonlocal calls
        calls += 1
        raise DomainError("MOSAIC is checking budgets right now. Try again in a moment.")

    monkeypatch.setattr(contacts.budgets.service, "set_budget", refuse)
    asked = _ask(contacts, _shared(80))
    decided = _decide(contacts, asked["id"], "approve")
    assert (decided["state"], decided["applyState"]) == ("approved", "failed")
    assert "Try again" in decided["applyError"] and calls == 1
    assert contacts.harness.get("/api/v1/request-counts")["pendingChangeCount"] == 1
    _decide(contacts, asked["id"], "deny", note="No", status=409)
    contacts.contact()
    # The contact learns it isn't applied, not the internal error.
    seen = contacts.view(f"change-requests/{asked['id']}")
    assert seen["applyState"] == "failed" and "applyError" not in seen

    monkeypatch.setattr(contacts.budgets.service, "set_budget", original)
    assert _decide(contacts, asked["id"], "apply")["applyState"] == "applied"
    assert _budget(contacts)["amount"] == 80
    assert _decide(contacts, asked["id"], "apply")["applyState"] == "applied"
    assert len(_audits(contacts, "budget.created")) == 1

    monkeypatch.setattr(contacts.budgets.service, "set_budget", refuse)
    again = _ask(contacts, _shared(90))
    _decide(contacts, again["id"], "approve")
    assert _decide(contacts, again["id"], "close")["applyState"] == "closed"
    _decide(contacts, again["id"], "apply", status=409)
    assert contacts.harness.get("/api/v1/request-counts")["pendingChangeCount"] == 0


async def test_nobody_can_close_or_repeat_a_change_while_it_is_being_applied(
    contacts: Contacts, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import timedelta

    from mosaic_api import cost_center_change_requests as domain
    from mosaic_api.cost_center_change_requests import ChangeApproval
    from mosaic_api.services.directory import Actor

    original = contacts.budgets.service.set_budget
    writing, release = asyncio.Event(), asyncio.Event()

    async def slow(*args: Any, **values: Any) -> Any:
        writing.set()
        await release.wait()
        return await original(*args, **values)

    monkeypatch.setattr(contacts.budgets.service, "set_budget", slow)
    asked = _ask(contacts, _shared(80))
    first, second = Actor(ALICE, TENANT, name="Alice"), Actor(BOB, TENANT, name="Bob")
    revision = _review(contacts, asked["id"])["revision"]
    applying = asyncio.create_task(
        contacts.changes.approve(first, asked["id"], ChangeApproval(revision=revision))
    )
    await writing.wait()
    # A second administrator with a fresh review still can't close or apply it.
    fresh = await contacts.changes.get_admin(second, asked["id"])
    assert fresh.state == "approved" and fresh.applying is True
    with pytest.raises(ConflictError, match="being applied right now"):
        await contacts.changes.close(second, asked["id"], fresh.revision)
    with pytest.raises(ConflictError, match="being applied right now"):
        await contacts.changes.apply(second, asked["id"], fresh.revision)
    release.set()
    assert (await applying).apply_state == "applied"
    assert _budget(contacts)["amount"] == 80
    assert len(_audits(contacts, "budget.created")) == 1

    # One that stopped partway can be finished once its hold runs out.
    repository = contacts.state.entitlement_repository
    stored = repository.change_requests[(TENANT, asked["id"])]
    repository.change_requests[(TENANT, asked["id"])] = stored.model_copy(
        update={
            "apply_state": "pending",
            "applied_at": None,
            "apply_started_at": stored.applied_at - domain.APPLY_LEASE - timedelta(seconds=1),
        }
    )
    assert _decide(contacts, asked["id"], "apply")["applyState"] == "applied"
    assert len(_audits(contacts, "budget.created")) == 1


async def test_a_removal_during_a_read_or_withdrawal_wins(
    contacts: Contacts, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = _ask(contacts, _shared(80))
    repository = contacts.state.entitlement_repository
    read, save = repository.get_change_request, repository.save_change_request

    async def remove_after_read(*args: Any) -> Any:
        found = await read(*args)
        await contacts.assign(technical=[])
        return found

    monkeypatch.setattr(repository, "get_change_request", remove_after_read)
    contacts.view(f"change-requests/{asked['id']}", status=404)
    monkeypatch.setattr(repository, "get_change_request", read)

    async def remove_before_save(*args: Any, **values: Any) -> Any:
        await contacts.assign(technical=[])
        return await save(*args, **values)

    await contacts.assign(technical=[CONTACT])
    monkeypatch.setattr(repository, "save_change_request", remove_before_save)
    path = f"{BASE}/{RESEARCH}/change-requests/{asked['id']}/withdraw"
    assert contacts.client.post(path).status_code == 409
    monkeypatch.setattr(repository, "save_change_request", save)
    assert _review(contacts, asked["id"])["state"] == "pending"


async def test_contacts_never_see_a_sign_in_address_as_a_name(contacts: Contacts) -> None:
    asked = _ask(contacts, _shared(80))
    repository = contacts.state.entitlement_repository
    key = (TENANT, asked["id"])
    repository.change_requests[key] = repository.change_requests[key].model_copy(
        update={"requester_name": "contact@contoso.com"}
    )
    contacts.contact()
    seen = contacts.view(f"change-requests/{asked['id']}")
    assert seen["requesterName"] is None
    # Administrators keep the recorded address.
    assert _review(contacts, asked["id"])["requesterName"] == "contact@contoso.com"


async def test_an_apply_that_failed_after_saving_is_recorded_as_applied(
    contacts: Contacts, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = contacts.budgets.service.set_budget

    async def save_then_fail(*args: Any, **values: Any) -> Any:
        await original(*args, **values)
        raise RuntimeError("The gateway didn't answer")

    monkeypatch.setattr(contacts.budgets.service, "set_budget", save_then_fail)
    asked = _ask(contacts, _shared(80))
    assert _decide(contacts, asked["id"], "approve")["applyState"] == "applied"


async def test_a_removed_role_blocks_approval_but_not_denial(contacts: Contacts) -> None:
    contacts.admin()
    contacts.roles.save([_daily(_limit(20, "usd"))])
    asked = _ask(
        contacts, {"kind": "roleBudget", "roleId": "daily", "limits": [_limit(30, "usd")]}
    )
    contacts.admin()
    assert contacts.client.delete(f"/api/v1/cost-centers/{RESEARCH}/role-budgets").is_success
    assert _review(contacts, asked["id"])["blockedReason"]
    _decide(contacts, asked["id"], "approve", status=409)
    assert _decide(contacts, asked["id"], "deny", note="The role is gone")["state"] == "denied"


async def test_notices_reach_administrators_then_the_centers_contacts(contacts: Contacts) -> None:
    await contacts.assign(technical=[CONTACT], billing=[OTHER_CONTACT])
    asked = _ask(contacts, _shared(80))
    _decide(contacts, asked["id"], "approve")
    events = [
        event
        for event in contacts.state.entitlement_repository.notification_events.values()
        if event.source_id == asked["id"]
    ]
    submitted, decided = sorted(events, key=lambda event: event.occurred_at)
    assert submitted.event_type == "request.submitted"
    assert submitted.audience.user_object_ids == [CONTACT]
    assert decided.event_type == "request.approved"
    assert set(decided.audience.user_object_ids) == {CONTACT, OTHER_CONTACT}
    assert all(event.audience.include_administrators for event in events)
    assert all("pilot" not in event.model_dump_json() for event in events)
