"""The onboarding routes, their storage in Cosmos, notification links, and the AI summary."""

import json
from typing import Any, cast

import pytest
from azure.cosmos.aio import CosmosClient
from fastapi.testclient import TestClient
from mosaic_api.auth import LocalAuthenticator
from mosaic_api.errors import ConflictError, ValidationError
from mosaic_api.model_onboarding import (
    ModelAdvisory,
    OnboardingPlan,
    OnboardingSettings,
    PlanStatus,
)
from mosaic_api.notifications import NotificationDelivery
from mosaic_api.repositories.cosmos_model_onboarding import CosmosModelOnboardingRepository
from mosaic_api.repositories.memory_model_onboarding import InMemoryModelOnboardingRepository
from mosaic_api.services.approval_ai import AdvisoryContract
from mosaic_api.services.model_advisor import ModelAdvisorService
from mosaic_api.services.notification_email import _notification_path
from mosaic_api.services.notifications import notification_title
from mosaic_api.services.onboarding_records import (
    detected_notification,
    onboarding_audit,
    plan_notification,
)
from mosaic_api.services.teams import _subject_path
from onboarding_estate import NEW, OnboardingEstate, catalog_model
from test_approval_workflows import ADMIN as AI_ADMIN
from test_approval_workflows import ai_harness, enable_ai
from test_model_onboarding_rules import NOW, event, policy, resolution
from test_notification_repository import NotificationContainer

BASE = "/api/v1/model-onboarding"


def plan(**changes: Any) -> OnboardingPlan:
    return OnboardingPlan.model_validate(
        {
            "id": "plan",
            "tenant_id": "tenant",
            "event_id": "event",
            "endpoint_id": "endpoint",
            "model": event().model,
            "policy_id": "policy",
            "policy_revision": 1,
            "policy": policy(),
            "status": "staged",
            "resolution": resolution(input_per_million=1),
            "steps": [{"kind": "deploy"}],
            **changes,
        }
    )


def test_routes_start_off_and_need_an_administrator(client: TestClient) -> None:
    status = client.get(f"{BASE}/status").json()
    assert status["settings"]["watchEnabled"] is False
    assert status["settings"]["automationEnabled"] is False
    assert client.get(f"{BASE}/events").json() == []
    assert client.get(f"{BASE}/policies").json() == []
    assert client.get(f"{BASE}/choices").json()["endpoints"] == []
    preview = client.post(
        f"{BASE}/policies/preview",
        json={
            "policyId": "onboardingpolicy_saved",
            "name": "Preview",
            "endpointIds": ["endpoint"],
            "deployment": {"skuPreference": ["GlobalStandard"]},
        },
    )
    assert preview.status_code == 200 and preview.json() == {"items": [], "truncated": False}
    assert client.get(f"{BASE}/events/missing").status_code == 404
    assert client.get(f"{BASE}/events/missing/summary").status_code == 404

    saved = client.put(
        f"{BASE}/settings",
        json={"expectedRevision": 0, "watchEnabled": True, "automationEnabled": False},
    )
    assert saved.status_code == 200 and saved.json()["settings"]["revision"] == 1
    stale = client.put(
        f"{BASE}/settings",
        json={"expectedRevision": 0, "watchEnabled": False, "automationEnabled": False},
    )
    assert stale.status_code == 409
    # Nothing in this test host says the API is always running.
    refused = client.put(
        f"{BASE}/settings",
        json={"expectedRevision": 1, "watchEnabled": True, "automationEnabled": True},
    )
    assert refused.status_code == 409

    client.app.state.authenticator = LocalAuthenticator("tenant-test", roles=("User",))
    for method, path, body in (
        ("GET", "/status", None),
        ("PUT", "/settings", {}),
        ("GET", "/choices", None),
        ("GET", "/policies", None),
        ("POST", "/policies", {}),
        ("POST", "/policies/preview", {}),
        ("PUT", "/policies/x", {}),
        ("DELETE", "/policies/x?expected_revision=1", None),
        ("GET", "/events", None),
        ("GET", "/events/x", None),
        ("POST", "/events/x/acknowledge", None),
        ("POST", "/events/x/plan/approve", {}),
        ("POST", "/events/x/plan/dismiss", None),
        ("POST", "/events/x/plan/refresh", None),
        ("POST", "/events/x/plan/continue", None),
        ("GET", "/events/x/summary", None),
        ("POST", "/events/x/summary", None),
    ):
        response = client.request(method, f"{BASE}{path}", json=body)
        assert response.status_code == 403, (method, path, response.status_code)


# -- storage --------------------------------------------------------------------------------------


class Database:
    def __init__(self) -> None:
        self.containers = {name: NotificationContainer() for name in ("desired", "audit")}

    def get_database_client(self, _name: str) -> "Database":
        return self

    def get_container_client(self, name: str) -> NotificationContainer:
        return self.containers[name]


@pytest.mark.parametrize("backend", ["memory", "cosmos"])
async def test_records_audit_and_notifications_commit_together(backend: str) -> None:
    database = Database()
    repository = (
        InMemoryModelOnboardingRepository()
        if backend == "memory"
        else CosmosModelOnboardingRepository(
            cast(CosmosClient, database), "mosaic", "desired", "audit"
        )
    )
    audit = onboarding_audit("admin", "tenant", "modelOnboardingPlan.prepared", "plan")
    notice = plan_notification(plan(), NOW)
    assert notice is not None
    await repository.save([event(), plan()], [audit], [notice])
    stored = await repository.get_plan("tenant", "plan")
    assert stored is not None and stored.etag
    assert stored.policy == policy()
    assert (await repository.get_event("tenant", "event")) is not None
    assert await repository.get_plan("other", "plan") is None

    # A second worker writing from an older read commits nothing, not even its notification.
    await repository.save(
        [stored.model_copy(update={"status": PlanStatus.APPLYING})],
        [onboarding_audit("admin", "tenant", "modelOnboardingPlan.approved", "plan")],
    )
    late = stored.model_copy(update={"status": PlanStatus.FAILED, "revision": 7})
    failure = plan_notification(late, NOW)
    assert failure is not None
    with pytest.raises(ConflictError):
        await repository.save(
            [late], [onboarding_audit("x", "tenant", "modelOnboardingPlan.failed", "plan")],
            [failure],
        )
    current = await repository.get_plan("tenant", "plan")
    assert current is not None and current.status == "applying"
    with pytest.raises(ConflictError):
        await repository.save([event()], [onboarding_audit("x", "tenant", "again", "event")])
    if backend == "cosmos":
        kinds = [item["entityType"] for item in database.containers["desired"].items.values()]
        assert sorted(kinds) == [
            "modelCatalogEvent", "modelOnboardingPlan", "notificationEvent",
        ]
        assert len(database.containers["audit"].items) == 2


async def test_settings_and_policies_round_trip_in_memory() -> None:
    repository = InMemoryModelOnboardingRepository()
    audit = onboarding_audit("admin", "tenant", "modelOnboarding.settingsUpdated", "settings")
    await repository.save(
        [OnboardingSettings(id="settings", tenant_id="tenant", watch_enabled=True)], [audit]
    )
    settings = await repository.get_settings("tenant")
    assert settings is not None and settings.watch_enabled
    assert await repository.get_settings("other") is None


# -- notifications --------------------------------------------------------------------------------


def test_notifications_read_plainly_and_open_the_model() -> None:
    delivery = cast(NotificationDelivery, type("Delivery", (), {"persona": "admin"})())
    link = "/models?tab=newModels&selected=event"
    for status, title in (
        ("staged", "waiting for you"),
        ("applied", "was deployed"),
        ("failed", "failed"),
        ("needsAttention", "needs attention"),
    ):
        notice = plan_notification(plan(status=status, reason="Because."), NOW)
        assert notice is not None and title in notification_title(notice)
        assert _notification_path(delivery, notice) == link
        assert _subject_path(notice, "admin") == link
        assert _subject_path(notice, "portal") is None
        assert notice.audience.include_administrators and not notice.audience.user_object_ids
    for quiet in ("waiting", "applying", "dismissed", "superseded"):
        assert plan_notification(plan(status=quiet), NOW) is None

    several = detected_notification([event(), event(id="second")], 2)
    assert _notification_path(delivery, several) == "/models?tab=newModels"
    assert "gpt-4.1 (2025-04-14)" in (several.data.summary or "")


# -- the AI summary -------------------------------------------------------------------------------


class Assistant:
    """Stands in for the governed model, which has its own tests."""

    def __init__(self, answer: dict[str, Any]) -> None:
        self.answer = answer
        self.evidence: dict[str, Any] = {}

    async def readiness(self, _actor: Any) -> Any:
        return type("Ready", (), {"ready": True, "configured": True, "blockers": []})()

    async def offerings(self, _actor: Any) -> list[Any]:
        return []

    async def advise(self, _actor: Any, contract: AdvisoryContract, evidence: Any) -> Any:
        assert contract.name == "model_onboarding_summary"
        self.evidence = evidence
        return json.dumps(self.answer), type("Settings", (), {"resource": None, "revision": 1})()


async def test_the_summary_is_kept_advises_only_and_goes_out_of_date() -> None:
    estate = OnboardingEstate()
    await estate.setup()
    try:
        await estate.save_policy()
        await estate.release(catalog_model(**NEW))
        await estate.run_pass()
        view = await estate.view()
        assistant = Assistant(
            {
                "summary": "A chat model.",
                "points": [{"explanation": "It does chat.", "evidenceIds": ["capabilities"]}],
                "missingInformation": [],
            }
        )
        advisor = ModelAdvisorService(
            estate.repository, endpoints=estate.endpoints, assistant=cast(Any, assistant)
        )
        actor = AI_ADMIN.__class__(object_id="admin", tenant_id=view.event.tenant_id)
        assert (await advisor.get(actor, view)).advisory is None
        written = await advisor.summarise(actor, view)
        assert isinstance(written.advisory, ModelAdvisory) and not written.out_of_date
        # It sees models by name, never a resource ID, tenant, or person.
        sent = json.dumps(assistant.evidence)
        assert "gpt-4.1" in sent and "/subscriptions/" not in sent
        assert view.event.tenant_id not in sent and "admin" not in sent
        # Writing one decides nothing.
        assert (await estate.view()).outcome == "staged" and estate.azure.writes == []

        assistant.answer = {
            "summary": "x", "points": [{"explanation": "x", "evidenceIds": ["madeUp"]}],
        }
        with pytest.raises(ValidationError, match="wasn't given"):
            await advisor.summarise(actor, view)
        assistant.answer = {"approve": True}
        with pytest.raises(ValidationError, match="shape"):
            await advisor.summarise(actor, view)
        kept = await advisor.get(actor, view)
        assert kept.advisory is not None and kept.advisory.output.summary == "A chat model."

        await estate.approve()
        assert (await advisor.get(actor, await estate.view())).out_of_date
    finally:
        await estate.aclose()


async def test_a_summary_needs_the_enabled_and_verified_governed_model() -> None:
    _, ai, model = await ai_harness()
    contract = AdvisoryContract(name="x", prompt="y", output=ModelAdvisory)
    with pytest.raises(ConflictError, match="turned off"):
        await ai.advise(AI_ADMIN, contract, {"a": 1})
    await enable_ai(ai)
    seen: list[AdvisoryContract] = []

    async def invoke(_connection: Any, _settings: Any, _evidence: Any, asked: Any = None) -> str:
        seen.append(asked)
        return "{}"

    model.invoke = invoke  # type: ignore[assignment]
    raw, _settings = await ai.advise(AI_ADMIN, contract, {"a": 1})
    assert raw == "{}" and seen == [contract]
