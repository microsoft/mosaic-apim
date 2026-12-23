"""What callers are left with when a governed model's apply fails (ADR 0011).

API Management refuses a policy for what it says, so ``refuse_policy_containing`` lets the old text
go back where ``fail_write`` would refuse that too.
"""

import json
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any

import pytest
from conftest import reviewed_unpublish
from mosaic_api.domain import (
    Entitlement,
    EntitlementEnforcement,
    EntitlementUpdate,
    Publication,
    PublicationStatus,
    PublicationUpdate,
    PublishRun,
    PublishRunStatus,
    RequestEnforcement,
    TokenEnforcement,
)
from mosaic_api.integrations import access_policy
from mosaic_api.integrations.apim.client import MAX_ATTEMPTS
from mosaic_api.integrations.apim.model_apis import OperationSpec
from mosaic_api.services import publishing
from mosaic_api.services.apply_recovery import EARLIER_ACCESS_IN_FORCE
from mosaic_api.services.budget_gate import GATE_NAMED_VALUES
from mosaic_api.services.operational_notification_events import publish_run_event
from mosaic_api.services.publishing import DENY_ALL_POLICY
from test_governed_lifecycle import ACTOR, APPLICATION, NEW_USER, TENANT, USER, Harness

# In every policy a changed renderer writes, so in none that was live before the change.
UPGRADED = "mosaic-upgraded"


@dataclass
class Before:
    """What served callers before the apply under test."""

    policy: str
    fragment: str
    api: dict[str, Any]
    backend: dict[str, Any]
    record: Publication


class Model:
    def __init__(self, harness: Harness) -> None:
        self.harness, self.apim = harness, harness.apim

    async def record(self) -> Publication:
        return await self.harness.service.get_publication(ACTOR, self.harness.publication_id)

    async def before(self) -> Before:
        record = await self.record()
        written = self.apim.written
        return Before(
            self.policy(record),
            self.fragment(record),
            dict(written[f"apis/{record.api_name}"]["properties"]),
            dict(written[f"backends/{record.backend_name}"]["properties"]),
            record,
        )

    def policy(self, record: Publication) -> str:
        return self.value(f"apis/{record.api_name}/policies/policy")

    def fragment(self, record: Publication) -> str:
        return self.value(f"policyFragments/{record.fragment_name}")

    def value(self, path: str) -> str:
        """The policy's meaning, whichever way API Management laid it out."""

        text: str = self.apim.returned_policy(path)
        return text

    def key(self, name: str) -> str:
        state: str = self.apim.written[f"subscriptions/{name}"]["properties"]["state"]
        return state

    def refuse(self, record: Publication, text: str, *, api_policy: bool = False) -> None:
        self.apim.refuse_policy_containing(
            f"apis/{record.api_name}/policies/policy"
            if api_policy
            else f"policyFragments/{record.fragment_name}",
            text,
        )

    async def put_back(self, before: Before, run: PublishRun) -> None:
        """Callers have exactly what they had, and the record says so."""

        now = await self.record()
        assert run.status == PublishRunStatus.ROLLED_BACK
        assert now.status == PublicationStatus.ROLLED_BACK
        assert self.policy(now) == before.policy
        assert self.fragment(now) == before.fragment
        api = self.apim.written[f"apis/{now.api_name}"]["properties"]
        assert api["subscriptionRequired"] == before.api["subscriptionRequired"]
        backend = self.apim.written[f"backends/{now.backend_name}"]["properties"]
        assert backend["url"] == before.backend["url"]
        assert now.applied_access == before.record.applied_access
        assert now.access_state == before.record.access_state
        assert now.last_applied_at == before.record.last_applied_at
        assert run.errors[-1].startswith(EARLIER_ACCESS_IN_FORCE)
        # Wherever the model shows its last error, it says so too.
        assert now.last_error and run.errors[-1] in now.last_error
        assert await self.harness.gateways.get_publication_lock(TENANT, now.id) is None

    async def refused(self, run: PublishRun) -> None:
        now = await self.record()
        assert run.status == PublishRunStatus.FAILED
        assert self.apim.written[f"apis/{now.api_name}/policies/policy"]["properties"][
            "value"
        ] == DENY_ALL_POLICY
        assert now.access_state == "failed"
        assert run.errors[-1].startswith("Every call to this model is refused")
        assert await self.harness.gateways.get_publication_lock(TENANT, now.id) is None


@pytest.fixture
async def model() -> AsyncIterator[Model]:
    harness = Harness()
    await harness.setup()
    yield Model(harness)
    await harness.close()


@pytest.fixture
def upgrade(monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
    """Make MOSAIC write different text from now on, as a new version of it would."""

    def change() -> None:
        serialize = access_policy._serialize

        def upgraded(element: Any) -> str:
            element.set("data-note", UPGRADED)
            return serialize(element)

        monkeypatch.setattr(access_policy, "_serialize", upgraded)

    return change


async def _governed(model: Model, *object_ids: str) -> list[Entitlement]:
    grants = [
        await model.harness.grant(object_id, application=object_id == APPLICATION)
        for object_id in object_ids
    ]
    await model.harness.govern()
    assert (await model.harness.apply()).status == PublishRunStatus.SUCCEEDED
    await model.harness.key(*grants)
    return grants


async def _remove(model: Model, grant: Entitlement) -> None:
    await model.harness.grants.update_entitlement(
        ACTOR, grant.id, EntitlementUpdate(enabled=False)
    )


async def test_a_refused_new_grant_leaves_everyone_as_they_were(model: Model) -> None:
    [grant] = await _governed(model, USER)
    before = await model.before()
    await model.harness.grant(NEW_USER)
    model.refuse(before.record, NEW_USER)

    run = await model.harness.apply()

    await model.put_back(before, run)
    assert model.key(model.harness.subscription(grant)) == "active"


@pytest.mark.parametrize("api_policy", [False, True])
async def test_a_new_version_whose_policy_is_refused_cuts_nobody_off(
    model: Model, upgrade: Callable[[], None], api_policy: bool
) -> None:
    [grant] = await _governed(model, USER)
    before = await model.before()
    upgrade()
    model.refuse(before.record, UPGRADED, api_policy=api_policy)

    run = await model.harness.apply()

    await model.put_back(before, run)
    assert model.key(model.harness.subscription(grant)) == "active"
    # A fragment the gateway kept isn't written again: that only refuses calls for longer.
    fragment = f"policyFragments/{before.record.fragment_name}"
    start = len(model.apim.writes) - model.apim.writes[::-1].index(
        ("PUT", f"apis/{before.record.api_name}/policies/policy")
    )
    assert ("PUT", fragment) not in model.apim.writes[start:]


async def test_a_failure_after_the_new_policy_is_live_puts_the_old_one_back(model: Model) -> None:
    [grant] = await _governed(model, USER)
    before = await model.before()
    await model.harness.grant(NEW_USER)
    model.apim.fail_activation = f"subscriptions/{model.harness.subscription(grant)}"
    model.apim.activation_failures = MAX_ATTEMPTS

    run = await model.harness.apply()

    await model.put_back(before, run)
    assert model.key(model.harness.subscription(grant)) == "active"


async def test_a_failure_before_the_first_write_changes_nothing(model: Model) -> None:
    [grant] = await _governed(model, USER)
    before = await model.before()
    await model.harness.grant(NEW_USER)
    missing = f"namedValues/{GATE_NAMED_VALUES[-1]}"
    del model.apim.written[missing]
    model.apim.fail_write(missing, 403)
    plan = await model.harness.service.plan(ACTOR, model.harness.publication_id)
    writes = len(model.apim.writes)

    run = await model.harness.service.apply(ACTOR, model.harness.publication_id, plan.id)
    await model.harness.service.wait_for_idle()
    run = await model.harness.service.get_run(ACTOR, run.id)

    assert {path for _, path in model.apim.writes[writes:]} == {missing}
    assert run.errors[-1].startswith(EARLIER_ACCESS_IN_FORCE)
    now = await model.record()
    assert (model.policy(now), model.fragment(now)) == (before.policy, before.fragment)
    assert now.applied_access == before.record.applied_access
    assert now.access_state == "applied"
    assert model.key(model.harness.subscription(grant)) == "active"


async def test_a_policy_that_cannot_be_read_first_changes_nothing(model: Model) -> None:
    await _governed(model, USER)
    before = await model.before()
    plan = await model.harness.service.plan(ACTOR, model.harness.publication_id)
    writes = len(model.apim.writes)
    model.apim.fail_always(f"policyFragments/{before.record.fragment_name}", 403)

    run = await model.harness.service.apply(ACTOR, model.harness.publication_id, plan.id)
    await model.harness.service.wait_for_idle()

    run = await model.harness.service.get_run(ACTOR, run.id)
    assert run.status == PublishRunStatus.ROLLED_BACK
    assert model.apim.writes[writes:] == []


async def test_one_persons_removal_never_takes_the_model_from_everyone_else(
    model: Model, upgrade: Callable[[], None]
) -> None:
    [removed, kept] = await _governed(model, USER, APPLICATION)
    before = await model.before()
    await _remove(model, removed)
    upgrade()
    model.refuse(before.record, UPGRADED)

    run = await model.harness.apply()

    await model.put_back(before, run)
    assert model.key(model.harness.subscription(kept)) == "active"
    # Their token still works, because the old policy names them. A key doesn't depend on the
    # policy, so the removal holds for it.
    assert USER in model.fragment(before.record)
    assert model.key(model.harness.subscription(removed)) == "suspended"
    pending = await model.harness.grants.get_entitlement(ACTOR, removed.id)
    assert pending.runtime and pending.runtime.status == "revocationPending"

    # Everywhere an administrator might look says that the removal isn't in force.
    said = (
        "Until then, 1 grant this plan removes can still call this model with a Microsoft Entra "
        "token. Any keys they have stay suspended."
    )
    assert run.errors[-1].endswith(said)
    assert run.errors[-2] == (
        f"Not removed yet, and can still call this model: Principal {USER}."
    )
    assert (await model.record()).last_error == f"{run.errors[0]} {run.errors[-1]}"
    notice = publish_run_event(run)
    assert notice and notice.data.summary and said in notice.data.summary
    assert notice.audience.include_administrators and USER not in notice.model_dump_json()
    [audit] = [
        event
        for event in model.harness.gateways.audit_events.values()
        if event.action == "publication.earlierAccessPutBack"
    ]
    assert audit.actor_object_id == ACTOR.object_id and audit.details["runId"] == run.id
    assert audit.details["removalsNotInForce"] == [
        {
            "entitlementId": removed.id,
            "subjectKind": "user",
            "subjectId": removed.subject.id,
        }
    ]

    # The next apply that succeeds removes them, and the model stops saying so.
    model.apim.refused_text.clear()
    assert (await model.harness.apply()).status == PublishRunStatus.SUCCEEDED
    now = await model.record()
    assert USER not in model.fragment(now) and APPLICATION in model.fragment(now)
    assert model.key(model.harness.subscription(removed)) == "suspended"
    assert now.last_error is None


async def test_a_removal_that_never_started_says_who_still_has_access(model: Model) -> None:
    [removed, _] = await _governed(model, USER, APPLICATION)
    await _remove(model, removed)
    missing = f"namedValues/{GATE_NAMED_VALUES[-1]}"
    del model.apim.written[missing]
    model.apim.fail_write(missing, 403)

    run = await model.harness.apply()

    assert run.errors[-1].endswith("1 grant this plan removes can still call this model as before.")
    assert model.key(model.harness.subscription(removed)) == "active"


async def test_with_keys_only_nobody_removed_can_still_call(
    model: Model, upgrade: Callable[[], None]
) -> None:
    removed = await model.harness.grant(USER)
    kept = await model.harness.grant(APPLICATION, application=True)
    await model.harness.govern(entra_enabled=False)
    assert (await model.harness.apply()).status == PublishRunStatus.SUCCEEDED
    await model.harness.key(removed, kept)
    before = await model.before()
    await _remove(model, removed)
    upgrade()
    model.refuse(before.record, UPGRADED)

    run = await model.harness.apply()

    await model.put_back(before, run)
    assert run.errors[-1].endswith("The keys of 1 grant this plan removes stay suspended.")
    assert "still call" not in " ".join(run.errors)


async def test_a_removal_holds_when_the_gateway_takes_the_recovery_policy(model: Model) -> None:
    [removed, kept] = await _governed(model, USER, APPLICATION)
    await _remove(model, removed)
    await model.harness.grant(NEW_USER)
    record = await model.record()
    model.refuse(record, NEW_USER)

    run = await model.harness.apply()

    now = await model.record()
    assert run.status == PublishRunStatus.FAILED
    assert USER not in model.fragment(now) and APPLICATION in model.fragment(now)
    assert now.applied_access
    assert [g.entitlement_id for g in now.applied_access.grants if g.enabled] == [kept.id]
    assert model.key(model.harness.subscription(kept)) == "active"
    assert model.key(model.harness.subscription(removed)) == "suspended"
    assert run.errors[-1].startswith("The grants this plan keeps have the access they had")


async def test_removing_the_only_person_never_gives_them_access_back(
    model: Model, upgrade: Callable[[], None]
) -> None:
    [removed] = await _governed(model, USER)
    record = await model.record()
    await _remove(model, removed)
    upgrade()
    model.refuse(record, UPGRADED)

    run = await model.harness.apply()

    await model.refused(run)
    assert model.key(model.harness.subscription(removed)) == "suspended"


async def test_new_limits_that_fail_leave_the_old_ones(model: Model) -> None:
    [grant] = await _governed(model, USER)
    before = await model.before()
    await model.harness.grants.update_entitlement(
        ACTOR,
        grant.id,
        EntitlementUpdate(
            enforcement=EntitlementEnforcement(
                requests=RequestEnforcement(
                    counter_key_expression="@(context.Subscription.Id)",
                    calls=1,
                    renewal_period_seconds=61,
                )
            )
        ),
    )
    await model.harness.service.update(
        ACTOR,
        model.harness.publication_id,
        PublicationUpdate(
            enforcement=TokenEnforcement(
                counter_key_expression="@(context.Subscription.Id)", tokens_per_minute=77
            )
        ),
    )
    model.refuse(before.record, 'renewal-period="61"')

    run = await model.harness.apply()

    await model.put_back(before, run)


async def test_a_key_that_will_not_come_back_is_reported_and_stops_nobody_else(
    model: Model,
) -> None:
    [stuck, other] = await _governed(model, USER, APPLICATION)
    before = await model.before()
    await model.harness.grant(NEW_USER)
    model.refuse(before.record, NEW_USER)
    model.apim.fail_activation = f"subscriptions/{model.harness.subscription(stuck)}"

    run = await model.harness.apply()

    await model.put_back(before, run)
    assert model.key(model.harness.subscription(other)) == "active"
    name = model.harness.subscription(stuck)
    assert any(f"Subscription {name} couldn't be made active" in error for error in run.errors)


async def test_unpublishing_ends_access_when_no_apply_works(
    model: Model, upgrade: Callable[[], None]
) -> None:
    [removed, _] = await _governed(model, USER, APPLICATION)
    before = await model.before()
    await _remove(model, removed)
    upgrade()
    model.refuse(before.record, UPGRADED)
    await model.put_back(before, await model.harness.apply())

    run = await reviewed_unpublish(model.harness.service, ACTOR, before.record.id)
    await model.harness.service.wait_for_idle()

    run = await model.harness.service.get_run(ACTOR, run.id)
    assert run.status == PublishRunStatus.SUCCEEDED
    assert f"apis/{before.record.api_name}" not in model.apim.written


async def test_a_model_governed_for_the_first_time_goes_back_to_open(
    model: Model, upgrade: Callable[[], None]
) -> None:
    before = await model.before()
    await model.harness.grant(USER)
    await model.harness.govern()
    upgrade()
    model.refuse(before.record, UPGRADED)

    run = await model.harness.apply()

    await model.put_back(before, run)
    # The API's own settings go back while every call is still refused, and the policy last.
    api = ("PUT", f"apis/{before.record.api_name}")
    policy = ("PUT", f"apis/{before.record.api_name}/policies/policy")
    order = [write for write in model.apim.writes if write in {api, policy}]
    assert order[-3:] == [policy, api, policy]
    assert model.key(before.record.subscription_name) == "active"
    assert "isn't governed yet" in run.errors[-1]
    # The same plan's changes are still waiting, and apply once the gateway takes them.
    model.apim.refused_text.clear()
    assert (await model.harness.apply()).status == PublishRunStatus.SUCCEEDED


async def test_an_operation_the_run_added_goes_before_the_old_policy_returns(
    model: Model, upgrade: Callable[[], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    before = await model.before()
    await model.harness.grant(USER)
    await model.harness.govern()
    operations = publishing.operations_for

    def more(publication: Publication, *args: Any) -> Any:
        extra = OperationSpec(
            name="added", display_name="Added", method="POST", url_template="/added",
            description="Added by a new version.", data_action=None,
        )
        return [*operations(publication, *args), extra]

    monkeypatch.setattr(publishing, "operations_for", more)
    upgrade()
    # The operations are written before this.
    model.refuse(before.record, UPGRADED, api_policy=True)

    run = await model.harness.apply()

    await model.put_back(before, run)
    added = f"apis/{before.record.api_name}/operations/added"
    assert added not in model.apim.written
    assert ("PUT", added) in model.apim.writes
    policy = ("PUT", f"apis/{before.record.api_name}/policies/policy")
    writes = model.apim.writes[model.apim.writes.index(("DELETE", added)) :]
    assert writes.count(policy) == 1
    now = await model.record()
    assert "added" not in {item.name for item in now.resources}


async def test_a_moved_backend_goes_back_with_the_policy(model: Model) -> None:
    [_] = await _governed(model, USER)
    record = await model.record()
    # As if the model had last been applied when its endpoint was at another address.
    path = f"backends/{record.backend_name}"
    model.apim.written[path]["properties"]["url"] = "https://earlier.openai.azure.com/openai"
    before = await model.before()
    await model.harness.grant(NEW_USER)
    model.refuse(record, NEW_USER)

    run = await model.harness.apply()

    await model.put_back(before, run)


async def test_when_nothing_can_go_back_every_call_is_refused(
    model: Model, upgrade: Callable[[], None]
) -> None:
    [grant] = await _governed(model, USER)
    record = await model.record()
    upgrade()
    # Anything but the policy that refuses every call.
    model.refuse(record, "include-fragment", api_policy=True)

    run = await model.harness.apply()

    await model.refused(run)
    assert model.key(model.harness.subscription(grant)) == "suspended"
    assert any("Putting back the policy that was live failed" in error for error in run.errors)
    # It never claims that anyone kept access.
    assert not any("have the access they had" in error for error in run.errors)


async def test_the_old_policy_is_never_stored(model: Model) -> None:
    await _governed(model, USER)
    before = await model.before()
    await model.harness.grant(NEW_USER)
    model.refuse(before.record, NEW_USER)

    run = await model.harness.apply()

    record = await model.record()
    stored = json.dumps([item.model_dump(mode="json") for item in (run, record)])
    for markup in ("<policies", "<fragment", "<inbound", "set-variable"):
        assert markup not in stored


async def test_a_storage_failure_after_success_records_the_access_that_went_back(
    model: Model, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _governed(model, USER)
    before = await model.before()
    await model.harness.grant(NEW_USER)

    async def unavailable(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("desired state storage unavailable")

    # This fails after the run has already recorded its own access as applied.
    monkeypatch.setattr(model.harness.service, "_materialize_model_api", unavailable)

    run = await model.harness.apply()

    await model.put_back(before, run)


def test_the_old_policy_has_no_text_form() -> None:
    live = publishing._LiveModel("<policies/>", "<fragment/>", {}, None, None, None, {})
    assert "<policies" not in repr(live) and "<fragment" not in str(live)

