"""Contacts are told to review a request, and only while they are its center's contacts."""

import asyncio
from typing import Any, cast
from uuid import uuid4

import pytest
from azure.cosmos.aio import CosmosClient
from mosaic_api.cost_center_change_requests import CostCenterChangeRequest
from mosaic_api.cost_center_membership_requests import MembershipRequest, MembershipRequestCreate
from mosaic_api.cost_centers import CostCenter
from mosaic_api.domain import (
    AccessRequest,
    AccessRequestState,
    AuditEvent,
    EntitlementResource,
    new_id,
    utc_now,
)
from mosaic_api.errors import ConflictError
from mosaic_api.notifications import NotificationEvent, NotificationPersona, NotificationSubject
from mosaic_api.repositories.base import DirectoryRepository
from mosaic_api.repositories.cosmos_entitlements import CosmosEntitlementRepository
from mosaic_api.services.contact_access import active_contact_ids
from mosaic_api.services.directory import Actor
from mosaic_api.services.notification_events import (
    access_request_event,
    change_request_event,
    review_needed_events,
)
from mosaic_api.services.notification_links import request_path
from mosaic_api.services.notification_visibility import NotificationVisibility
from mosaic_api.services.notifications import notification_title
from test_cost_center_delegation import REVIEWER, TENANT, USER, api, assign, sign_in
from test_model_access_repositories import Cosmos

__all__ = ["api"]


def _visibility(h: Any) -> NotificationVisibility:
    async def nobody(_event: NotificationEvent) -> list[str]:
        return []

    return NotificationVisibility(
        h.entitlements,
        cast(DirectoryRepository, h.local_directory),
        grant_recipients=nobody,
        cost_centers=h.repository,
    )


def _events(h: Any, request_id: str) -> dict[str, NotificationEvent]:
    return {
        str(event.event_type): event
        for event in h.entitlements.notification_events.values()
        if event.source_id == request_id
    }


def _join(membership: Any, object_id: str = USER) -> MembershipRequest:
    return cast(
        MembershipRequest,
        asyncio.run(
            membership.submit(
                Actor(object_id, TENANT, name="Fictional Requester"),
                MembershipRequestCreate(
                    cost_center_id="center",
                    justification="Private reasons",
                    idempotency_key=uuid4(),
                ),
            )
        ),
    )


def test_contacts_are_told_once_and_never_the_requester_or_administrators(api: Any) -> None:
    h, membership, _, auth, client = api
    # One person holding both roles is told once.
    assign(h, auth, client, "technical", "billing")
    request = _join(membership)
    review = _events(h, request.id)["request.pendingReview"]
    assert review.audience.user_object_ids == [REVIEWER]
    assert review.audience.include_administrators is False
    assert review.subject.review_kind == "costCenterMembership"
    assert "Private reasons" not in review.model_dump_json()
    assert "needs your review" in notification_title(review)
    submitted = _events(h, request.id)["request.submitted"]
    assert submitted.audience.user_object_ids == [USER]
    assert submitted.audience.include_administrators is True


def test_a_center_without_contacts_leaves_review_to_administrators(api: Any) -> None:
    h, membership, _, _, _ = api
    request = _join(membership)
    assert set(_events(h, request.id)) == {"request.submitted"}


def test_removing_a_contact_hides_old_notices_and_the_page_they_open(api: Any) -> None:
    h, membership, _, auth, client = api
    assign(h, auth, client, "technical")
    request = _join(membership)
    review = _events(h, request.id)["request.pendingReview"]
    visibility = _visibility(h)
    assert asyncio.run(visibility.authorize(review, REVIEWER, "portal"))
    # Addressing or knowing a request isn't enough: not its requester, nor anyone else.
    assert not asyncio.run(visibility.authorize(review, USER, "portal"))
    assert not asyncio.run(visibility.authorize(review, "someone-else", "portal"))
    link = request_path(review.subject, "portal")
    assert link == f"/approvals/costCenterMembership/{request.id}"
    page = f"/api/v1/portal{link}"
    sign_in(auth, REVIEWER, "User")
    assert client.get(page).status_code == 200

    assign(h, auth, client)
    assert not asyncio.run(visibility.authorize(review, REVIEWER, "portal"))
    sign_in(auth, REVIEWER, "User")
    assert client.get(page).status_code == 404
    auth.context = None
    assert client.get(page).status_code == 401
    assert client.post(f"{page}/approve", json={}).status_code == 401


def test_a_contacts_decision_says_so_to_the_requester(api: Any) -> None:
    h, membership, _, auth, client = api
    assign(h, auth, client, "billing")
    request = _join(membership)
    sign_in(auth, REVIEWER, "User")
    page = f"/api/v1/portal/approvals/costCenterMembership/{request.id}"
    revision = client.get(page).json()["revision"]
    assert client.post(
        f"{page}/deny", json={"revision": revision, "reason": "Not this team"}
    ).is_success
    denied = _events(h, request.id)["request.denied"]
    assert denied.audience.user_object_ids == [USER]
    assert denied.audience.include_administrators is True
    assert "cost-center contact" in (denied.data.summary or "")
    assert "Not this team" not in denied.model_dump_json()


def _access(state: str = "pending") -> AccessRequest:
    return AccessRequest(
        id="request/1",
        tenant_id=TENANT,
        requester_object_id=USER,
        cost_center_id="center",
        resource=EntitlementResource(kind="modelApi", id="model"),
        state=AccessRequestState(state),
    )


def test_a_contacts_resource_decision_is_named_and_an_administrators_is_unchanged() -> None:
    assert access_request_event(_access("denied")).data.summary is None
    named = access_request_event(_access("approved"), by_contact=True)
    assert "A cost-center contact approved" in (named.data.summary or "")
    assert named.data.requires_plan_apply is True


def _change(center: CostCenter, **values: Any) -> CostCenterChangeRequest:
    return CostCenterChangeRequest.model_validate(
        {
            "id": "change-1",
            "tenant_id": TENANT,
            "cost_center": center.ref(),
            "requester_object_id": REVIEWER,
            "requester_roles": ["technical"],
            "change": {"kind": "sharedBudget", "amount": 80},
            "before": {},
            "justification": "Fictional reason",
            **values,
        }
    )


@pytest.mark.parametrize(
    ("subject", "persona", "expected"),
    [
        (
            NotificationSubject(request_id="r/1", review_kind="resourceAccess"),
            "portal",
            "/approvals/resourceAccess/r%2F1",
        ),
        (
            NotificationSubject(
                request_id="r1",
                request_kind="costCenterChange",
                cost_center_id="center 1",
            ),
            "portal",
            "/managed-cost-centers/center%201?tab=changes&request=r1",
        ),
        (
            NotificationSubject(
                request_id="r1", request_kind="costCenterChange", cost_center_id="c"
            ),
            "admin",
            "/entitlements?tab=requests&selected=r1&requestKind=costCenterChange",
        ),
        (NotificationSubject(request_id="r1"), "portal", "/requests?request=r1"),
        (
            NotificationSubject(request_id="r1", request_kind="costCenterMembership"),
            "portal",
            "/requests?request=r1&requestKind=costCenterMembership",
        ),
        (NotificationSubject(request_id="r1"), "admin", "/entitlements?tab=requests&selected=r1"),
        (NotificationSubject(entitlement_id="grant"), "portal", None),
    ],
)
def test_each_notice_opens_its_exact_request(
    subject: NotificationSubject, persona: NotificationPersona, expected: str | None
) -> None:
    assert request_path(subject, persona) == expected


def test_change_notices_follow_current_contacts(api: Any) -> None:
    h, _, _, auth, client = api
    assign(h, auth, client, "technical")
    center = asyncio.run(h.repository.get_cost_center(TENANT, "center"))
    change = _change(center)
    h.entitlements.change_requests[(TENANT, change.id)] = change
    event = change_request_event(change, [])
    visibility = _visibility(h)
    assert asyncio.run(visibility.authorize(event, REVIEWER, "portal"))
    assert not asyncio.run(visibility.authorize(event, USER, "portal"))
    assign(h, auth, client)
    assert not asyncio.run(visibility.authorize(event, REVIEWER, "portal"))
    assert asyncio.run(visibility.authorize(event, "administrator", "admin"))


async def test_general_never_has_contacts_to_tell() -> None:
    from mosaic_api.cost_centers import general_cost_center

    general = general_cost_center(TENANT).model_copy(update={"etag": "etag"})
    assert await active_contact_ids(cast(Any, None), general) == []


def _audit(change: CostCenterChangeRequest, actor: str) -> AuditEvent:
    return AuditEvent(
        id=new_id("audit"),
        tenant_id=TENANT,
        actor_object_id=actor,
        action="costCenterChangeRequest.submitted",
        resource_type="costCenterChangeRequest",
        resource_id=change.id,
    )


async def test_cosmos_keeps_one_open_change_per_subject_and_fences_the_assignment() -> None:
    cosmos = Cosmos()
    repo = CosmosEntitlementRepository(cast(CosmosClient, cosmos), "db", "desired", "audit")
    desired = cosmos.containers["desired"]
    document = await desired.create_item(
        {
            "id": "center",
            "entityType": "costCenter",
            "tenantId": TENANT,
            "name": "Fictional",
            "code": "FAKE",
        }
    )
    center = repo._model(CostCenter, document)
    first = _change(center)
    saved = await repo.create_change_request(
        first, _audit(first, REVIEWER), [change_request_event(first, [])], center_guard=center
    )
    assert saved.etag and saved.pending
    center = repo._model(CostCenter, desired.items[(TENANT, "center")])
    second = _change(center, id="change-2")
    with pytest.raises(ConflictError, match="already waiting"):
        await repo.create_change_request(
            second, _audit(second, REVIEWER), [], center_guard=center
        )
    # An assignment changed since the gate read it stops the write.
    role = _change(
        center,
        id="change-3",
        change={
            "kind": "roleBudget",
            "role_id": "daily",
            "limits": [{"unit": "usd", "period": "month", "amount": 5}],
        },
    )
    stale = center.model_copy(update={"etag": "older"})
    with pytest.raises(ConflictError):
        await repo.create_change_request(role, _audit(role, REVIEWER), [], center_guard=stale)
    assert await repo.get_change_request(TENANT, role.id) is None

    denied = saved.model_copy(
        update={
            "state": AccessRequestState.DENIED,
            "decided_by_object_id": "admin",
            "decided_at": utc_now(),
            "updated_at": utc_now(),
        }
    )
    decided = await repo.save_change_request(
        denied, _audit(denied, "admin"), [change_request_event(denied, [REVIEWER])]
    )
    with pytest.raises(ConflictError):
        await repo.save_change_request(denied, _audit(denied, "admin"), [])
    with pytest.raises(ConflictError, match="already been decided"):
        await repo.save_change_request(
            decided.model_copy(update={"decision_note": "Rewritten"}),
            _audit(decided, "admin"),
            [],
        )
    # The subject is free again once its request is decided.
    center = repo._model(CostCenter, desired.items[(TENANT, "center")])
    assert await repo.create_change_request(
        second, _audit(second, REVIEWER), [], center_guard=center
    )


async def test_a_change_write_rejects_another_requests_audit_or_notice(api: Any) -> None:
    from mosaic_api.repositories.change_request_writes import validate_change_write

    h = api[0]
    center = await h.repository.get_cost_center(TENANT, "center")
    change = _change(center)
    other = _change(center, id="change-2")
    with pytest.raises(ValueError, match="same request"):
        validate_change_write(change, _audit(other, REVIEWER), [])
    with pytest.raises(ValueError, match="same request"):
        validate_change_write(
            change, _audit(change, REVIEWER), [change_request_event(other, [])]
        )
    with pytest.raises(ValueError, match="belongs to the person"):
        validate_change_write(change, _audit(change, USER), [])


def test_review_notices_need_someone_to_tell(api: Any) -> None:
    h = api[0]
    center = asyncio.run(h.repository.get_cost_center(TENANT, "center"))
    assert review_needed_events(_access(), center.ref(), []) == []
    [event] = review_needed_events(_access(), center.ref(), [REVIEWER])
    assert event.id != access_request_event(_access()).id
