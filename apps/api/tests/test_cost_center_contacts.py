"""A cost-center contact reads their own center, and nothing about any other."""

from typing import Any

import pytest
from mosaic_api.cost_center_requests import CostCenterRequest
from mosaic_api.cost_centers import CostCenter, CostCenterPoc
from mosaic_api.domain import utc_now
from mosaic_api.services.contact_access import shown_name
from mosaic_api.services.cost_center_change_requests import CostCenterChangeRequestService
from mosaic_api.services.cost_center_contacts import CostCenterContactService
from test_budgets import OWNERS, Budgets, budgets
from test_cost import ALICE, BOB, TENANT, Harness, _audit, harness, settings
from test_cost_center_analytics import GENERAL, RESEARCH
from test_role_budgets import Roles, _daily, _engineer, _limit, roles
from test_runtime_usage_reports import Edge, _two_calls

__all__ = ["budgets", "harness", "roles", "settings"]

CONTACT = "90000000-0000-4000-8000-000000000009"
OTHER_CONTACT = "90000000-0000-4000-8000-000000000008"
OTHER = "costCenter_other"
BASE = "/api/v1/portal/contact-centers"
VIEWS = ("summary", "usage", "budgets", "change-requests")


class Contacts:
    def __init__(self, roles: Roles) -> None:
        self.roles = roles
        self.budgets: Budgets = roles.budgets
        self.harness: Harness = roles.harness
        self.state = self.harness.state
        self.client = self.harness.client
        delegation = self.state.cost_center_delegation_service
        self.state.cost_center_contact_service = CostCenterContactService(
            delegation,
            analytics=self.state.analytics_service,
            budgets=self.budgets.service,
            role_budgets=roles.service,
            usage=self.state.usage_service,
            entitlements=self.state.entitlement_service,
            clock=lambda: self.harness.now,
        )
        self.changes = CostCenterChangeRequestService(
            self.state.entitlement_repository,
            self.state.cost_center_repository,
            delegation,
            budgets=self.budgets.service,
            role_budgets=roles.service,
        )
        self.state.cost_center_change_request_service = self.changes

    async def assign(self, center_id: str = RESEARCH, **people: list[str]) -> None:
        """``technical=[...]`` and ``billing=[...]`` replace the center's contacts."""

        centers = self.state.cost_center_repository
        center = await centers.get_cost_center(TENANT, center_id)
        assert center is not None
        await centers.save_cost_center(
            center.model_copy(
                update={
                    "pocs": [
                        CostCenterPoc(
                            role=role,
                            object_id=object_id,
                            display_name="Contact",
                            approved_by=ALICE,
                        )
                        for role, ids in people.items()
                        for object_id in ids
                    ]
                }
            ),
            _audit("costCenter"),
        )

    def contact(self, object_id: str = CONTACT) -> None:
        self.harness.sign_in(object_id, ["User"], frozenset())

    def admin(self) -> None:
        self.harness.sign_in(ALICE, ["User", "Admin"])

    def view(self, name: str, center_id: str = RESEARCH, status: int = 200, **params: Any) -> Any:
        response = self.client.get(f"{BASE}/{center_id}/{name}", params=params)
        assert response.status_code == status, response.text
        return response.json()


@pytest.fixture
async def contacts(roles: Roles) -> Contacts:
    found = Contacts(roles)
    await found.state.cost_center_repository.create_cost_center(
        CostCenter(id=OTHER, tenant_id=TENANT, name="Other", code="OTH"), _audit("costCenter")
    )
    await found.assign(technical=[CONTACT])
    return found


@pytest.mark.parametrize("role", ["technical", "billing"])
async def test_each_contact_role_sees_what_an_administrator_sees(
    contacts: Contacts, role: str
) -> None:
    await contacts.assign(**{role: [CONTACT]})
    contacts.admin()
    contacts.budgets.budget(50, action="block")
    month = contacts.harness.get(
        "/api/v1/analytics/overview",
        range="custom",
        start=contacts.harness.now.date().replace(day=1).isoformat(),
        end=contacts.harness.now.date().isoformat(),
        costCenterId=RESEARCH,
    )
    window = contacts.harness.get("/api/v1/analytics/consumers", costCenterId=RESEARCH)

    contacts.contact()
    assert [item["roles"] for item in contacts.client.get(BASE).json()] == [[role]]
    summary = contacts.view("summary")
    assert summary["scope"]["center"]["id"] == RESEARCH
    assert summary["month"] == {
        "requests": month["kpis"]["requests"],
        "totalTokens": month["kpis"]["totalTokens"],
        "cost": month["kpis"]["cost"],
        "bestEffort": False,
    }
    assert summary["month"]["requests"] > 0
    assert summary["budget"]["amount"] == 50 and summary["budget"]["action"] == "block"

    usage = contacts.view("usage", range="30d")
    assert len(usage["trend"]) == 30
    named = {row["label"] for row in [*window["people"], *window["applications"]]}
    assert {row["name"] for row in usage["callers"]} == named
    assert sum(row["requests"] for row in usage["resources"]) == usage["totals"]["requests"]


async def test_a_contact_sees_each_persons_role_budget_and_pooled_use(contacts: Contacts) -> None:
    contacts.admin()
    contacts.roles.save(
        [
            _engineer(_limit(80, "usd"), kind="person", objectId=BOB, name="Bob"),
            _daily(_limit(1_000_000_000)),
        ],
        action="continue",
    )
    admin = contacts.harness.get(f"/api/v1/cost-centers/{RESEARCH}/role-budgets")

    contacts.contact()
    found = contacts.view("budgets")
    assert [role["name"] for role in found["roleBudgets"]["roles"]] == ["Engineer", "Daily user"]
    assert [
        (person["name"], person["roleName"], person["level"], person["limits"])
        for person in found["roleBudgets"]["people"]
    ] == [
        (person["name"], person["roleName"], person["level"], person["limits"])
        for person in admin["people"]
    ]
    assert found["roleBudgets"]["people"]
    [limit] = found["limits"]
    assert limit["pool"]["monthlyTokens"] == 1_000_000
    assert limit["usedTokens"] > 0
    assert limit["used"] == round(limit["usedTokens"] / 1_000_000, 4)


async def test_a_contact_is_told_which_figures_may_be_missing_calls(contacts: Contacts) -> None:
    edge = Edge(contacts.budgets)
    await edge.publish()
    _two_calls(edge)
    await edge.roll_up()
    contacts.admin()
    # The deployment the self-hosted gateway calls, whose pooled quota it therefore uses.
    contacts.budgets.budget(50)

    contacts.contact()
    summary = contacts.view("summary")
    assert summary["month"]["bestEffort"] and summary["budget"]["bestEffort"]
    usage = contacts.view("usage", range="30d")
    assert usage["totals"]["bestEffort"]
    marked = {row["name"]: row["bestEffort"] for row in usage["resources"]}
    assert marked.pop("Plant assistant") and marked and not any(marked.values())
    callers = {row["name"]: row["bestEffort"] for row in usage["callers"]}
    assert callers["Bob"] and not all(callers.values())
    assert any("“At least” marks" in note for note in usage["notes"])


async def test_a_contact_isnt_sent_to_a_page_only_administrators_have(contacts: Contacts) -> None:
    edge = Edge(contacts.budgets)
    edge.sources = []
    await edge.publish()
    await edge.roll_up()
    contacts.contact()
    for name in ("summary", "usage"):
        notes = " ".join(contacts.view(name)["notes"])
        assert "aren't counted yet. An administrator can turn that on." in notes
        assert "under Gateways" not in notes


async def test_nothing_a_contact_reads_names_ids_addresses_or_members(contacts: Contacts) -> None:
    contacts.admin()
    contacts.budgets.budget(50, recipients=["finance@contoso.com"], action="block")
    contacts.roles.save([_engineer(_limit(80, "usd")), _daily(_limit(1_000_000_000))])
    contacts.contact()
    for name in VIEWS:
        text = contacts.client.get(f"{BASE}/{RESEARCH}/{name}").text.casefold()
        assert "@" not in text, name
        for hidden in (BOB, ALICE, CONTACT, "gatewayid", "members", "recipients", "owners"):
            assert hidden.casefold() not in text, (name, hidden)
        assert not any(owner.casefold() in text for owner in OWNERS)


async def test_another_center_does_not_exist_to_a_contact(contacts: Contacts) -> None:
    await contacts.assign(OTHER, billing=[OTHER_CONTACT])
    contacts.contact()
    for center_id in (OTHER, GENERAL, "costCenter_missing"):
        for name in VIEWS:
            assert contacts.view(name, center_id, 404)["message"] == "Cost center not found"
    # Neither a query parameter nor the administrator's own route opens another center.
    assert contacts.view("usage", costCenterId=OTHER)["scope"]["center"]["id"] == RESEARCH
    assert contacts.client.get("/api/v1/analytics/overview").status_code == 403
    assert contacts.client.get(f"/api/v1/cost-centers/{RESEARCH}/budget").status_code == 403
    assert contacts.client.get("/api/v1/cost-center-change-requests").status_code == 403


async def test_an_administrator_without_an_assignment_uses_the_console(contacts: Contacts) -> None:
    contacts.admin()
    for name in VIEWS:
        contacts.view(name, status=404)
    contacts.harness.get(f"/api/v1/cost-centers/{RESEARCH}/role-budgets")


async def test_removing_a_contact_ends_their_access_even_mid_read(contacts: Contacts) -> None:
    contacts.contact()
    contacts.view("summary")
    original = contacts.budgets.service.get_budget

    async def remove_then_read(*args: Any) -> Any:
        found = await original(*args)
        await contacts.assign(technical=[])
        return found

    contacts.budgets.service.get_budget = remove_then_read  # type: ignore[method-assign]
    contacts.view("summary", status=404)
    assert contacts.client.get(BASE).json() == []
    for name in VIEWS:
        contacts.view(name, status=404)


async def test_contacts_of_an_unapproved_center_see_nothing(contacts: Contacts) -> None:
    requests = contacts.state.entitlement_repository
    origin = CostCenterRequest(
        id="request-origin",
        tenant_id=TENANT,
        requester_object_id=CONTACT,
        name="Research",
        justification="Needed",
        created_at=utc_now(),
    )
    requests.cost_center_requests[(TENANT, origin.id)] = origin
    centers = contacts.state.cost_center_repository
    center = await centers.get_cost_center(TENANT, RESEARCH)
    await centers.save_cost_center(
        center.model_copy(update={"poc_creation_request_id": origin.id}), _audit("costCenter")
    )
    contacts.contact()
    for name in VIEWS:
        contacts.view(name, status=404)


async def test_a_contact_is_not_told_about_blocks_elsewhere_or_a_cut_off_list(
    contacts: Contacts, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mosaic_api.services import cost_center_contacts
    from mosaic_api.services.role_budgets import CHECKS_OFF

    original = contacts.roles.service.view

    async def with_estate_note(*args: Any) -> Any:
        view = await original(*args)
        view.notes = [CHECKS_OFF, "7 blocked people, across every cost center, don't fit."]
        return view

    monkeypatch.setattr(contacts.roles.service, "view", with_estate_note)
    contacts.contact()
    assert contacts.view("budgets")["roleBudgets"]["notes"] == [CHECKS_OFF]
    assert contacts.view("usage")["truncated"] is False
    monkeypatch.setattr(cost_center_contacts, "ROW_LIMIT", 1)
    assert contacts.view("usage")["truncated"] is True


def test_a_caller_without_a_display_name_is_never_shown_as_an_object_id() -> None:
    assert shown_name("Bob", BOB) == "Bob"
    assert shown_name(BOB.upper(), BOB) is None
    assert shown_name(CONTACT, "another-key") is None
    assert shown_name("  ", BOB) is None
    assert shown_name("bob@contoso.com", BOB) is None
