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
from mosaic_api.cost_centers import CostCenterUpdate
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
    general_cost_center_id,
)
from mosaic_api.integrations import access_policy
from mosaic_api.integrations.apim.client import MAX_ATTEMPTS
from mosaic_api.integrations.apim.model_apis import OperationSpec
from mosaic_api.services import publishing
from mosaic_api.services.apply_recovery import EARLIER_ACCESS_IN_FORCE
from mosaic_api.services.budget_gate import GATE_NAMED_VALUES
from mosaic_api.services.operational_notification_events import publish_run_event
from mosaic_api.services.publishing import (
    DENY_ALL_FRAGMENT,
    DENY_ALL_POLICY,
)
from mosaic_api.services.self_hosted import refuses_every_call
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
        assert "every call to this model is refused" in run.errors[-1]
        assert now.last_error and run.errors[-1] in now.last_error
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
    assert "MOSAIC couldn't read who can call it now" in run.errors[-1]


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
    assert "only the grants this plan keeps have access" in run.errors[-1]


async def _failing_early(model: Model, record: Publication) -> None:
    """Fail the apply's backend step, which comes before it suspends any key."""

    model.apim.fail_write(f"backends/{record.backend_name}", 500)


async def test_a_removed_persons_key_is_off_before_the_old_policy_lets_calls_in(
    model: Model,
) -> None:
    [removed, _] = await _governed(model, USER, APPLICATION)
    before = await model.before()
    await _remove(model, removed)
    # Changing how people sign in too means that the old policy goes back first, so nothing else
    # has suspended the key by then.
    await model.harness.govern(entra_enabled=False)
    await _failing_early(model, before.record)

    run = await model.harness.apply()

    await model.put_back(before, run)
    key = f"subscriptions/{model.harness.subscription(removed)}"
    policy = f"apis/{before.record.api_name}/policies/policy"
    paths = [path for method, path in model.apim.writes if method == "PUT"]
    assert model.key(model.harness.subscription(removed)) == "suspended"
    last = {path: len(paths) - 1 - paths[::-1].index(path) for path in (key, policy)}
    assert last[key] < last[policy]


async def test_a_removed_persons_key_that_cannot_be_suspended_is_never_called_suspended(
    model: Model, upgrade: Callable[[], None]
) -> None:
    [removed, _] = await _governed(model, USER, APPLICATION)
    before = await model.before()
    await _remove(model, removed)
    upgrade()
    model.refuse(before.record, UPGRADED, api_policy=True)
    await _failing_early(model, before.record)
    model.apim.fail_write(f"subscriptions/{model.harness.subscription(removed)}", 403)

    run = await model.harness.apply()

    # Nobody else is kept out over it.
    await model.put_back(before, run)
    assert model.key(model.harness.subscription(removed)) == "active"
    said = "1 key of grants this plan removes couldn't be suspended and may still work."
    now = await model.record()
    notice = publish_run_event(run)
    assert said in run.errors[-1] and "stay suspended" not in run.errors[-1]
    assert now.last_error and said in now.last_error
    assert notice and notice.data.summary and said in notice.data.summary
    assert f"Keys that couldn't be suspended: Principal {USER}." in run.errors
    [audit] = [
        event
        for event in model.harness.gateways.audit_events.values()
        if event.action == "publication.earlierAccessPutBack"
    ]
    assert audit.details["keysNotSuspended"] == 1


async def test_a_kept_persons_key_that_fails_never_undoes_a_removal(model: Model) -> None:
    [removed, kept, other] = await _governed(model, USER, APPLICATION, NEW_USER)
    record = await model.record()
    await _remove(model, removed)
    stuck = model.harness.subscription(kept)
    # The gateway takes the policy without the removed person. Only this key won't come back.
    model.apim.fail_activation = f"subscriptions/{stuck}"

    run = await model.harness.apply()

    now = await model.record()
    assert run.status == PublishRunStatus.FAILED
    assert USER not in model.fragment(record) and APPLICATION in model.fragment(record)
    assert now.applied_access
    assert {g.entitlement_id for g in now.applied_access.grants if g.enabled} == {
        kept.id, other.id
    }
    assert model.key(model.harness.subscription(other)) == "active"
    said = "1 key that worked before couldn't be turned back on."
    assert run.errors[-1].endswith(said) and now.last_error and said in now.last_error


async def test_a_key_suspended_before_the_apply_stays_suspended(model: Model) -> None:
    [removed, kept, _] = await _governed(model, USER, APPLICATION, NEW_USER)
    # An administrator had suspended it in API Management.
    key = model.harness.subscription(kept)
    model.apim.written[f"subscriptions/{key}"]["properties"]["state"] = "suspended"
    await _remove(model, removed)
    model.apim.fail_activation = f"subscriptions/{key}"
    model.apim.activation_failures = MAX_ATTEMPTS

    run = await model.harness.apply()

    assert "only the grants this plan keeps have access" in run.errors[-1]
    assert model.key(key) == "suspended"


async def test_a_plan_that_turns_off_every_way_to_sign_in_never_puts_access_back(
    model: Model, upgrade: Callable[[], None]
) -> None:
    [grant] = await _governed(model, USER)
    record = await model.record()
    await model.harness.govern(keys_enabled=False, entra_enabled=False)
    upgrade()
    model.refuse(record, UPGRADED)

    run = await model.harness.apply()

    await model.refused(run)
    assert model.key(model.harness.subscription(grant)) == "suspended"


async def test_a_cost_center_that_turns_keys_off_leaves_nobody_to_put_back(
    model: Model,
) -> None:
    grant = await model.harness.grant(USER)
    await model.harness.govern(entra_enabled=False)
    assert (await model.harness.apply()).status == PublishRunStatus.SUCCEEDED
    await model.harness.key(grant)
    record = await model.record()
    await model.harness.cost_centers.update_cost_center(
        ACTOR, general_cost_center_id(TENANT), CostCenterUpdate(keys_allowed=False)
    )
    model.apim.fail_write_after(f"products/{record.product_name}", 0, 500)

    run = await model.harness.apply()

    await model.refused(run)
    assert model.key(model.harness.subscription(grant)) == "suspended"


async def test_a_kept_persons_key_that_the_plan_turns_off_stays_off(model: Model) -> None:
    [removed, kept] = await _governed(model, USER, APPLICATION)
    record = await model.record()
    await _remove(model, removed)
    await model.harness.cost_centers.update_cost_center(
        ACTOR, general_cost_center_id(TENANT), CostCenterUpdate(keys_allowed=False)
    )
    await model.harness.grant(NEW_USER)
    model.refuse(record, NEW_USER)

    run = await model.harness.apply()

    # The policy without the removed person allows only what both plans do: a token.
    assert "only the grants this plan keeps have access" in run.errors[-1]
    now = await model.record()
    assert now.applied_access
    [grant] = [g for g in now.applied_access.grants if g.enabled]
    assert (grant.entitlement_id, grant.keys_allowed) == (kept.id, False)
    assert model.key(model.harness.subscription(kept)) == "suspended"


BY_HAND = "<return-response><set-status code='503' reason='Closed for now'/></return-response>"


@pytest.mark.parametrize(
    ("path", "shut"),
    [
        ("policy", DENY_ALL_POLICY),
        ("policy", f"<policies><inbound><base/>{BY_HAND}</inbound><backend><base/></backend>"
         "<outbound><base/></outbound><on-error><base/></on-error></policies>"),
        ("fragment", f"<fragment>{BY_HAND}</fragment>"),
        ("policy", f"<policies><inbound><base/></inbound><backend>{BY_HAND}</backend>"
         "<outbound><base/></outbound><on-error><base/></on-error></policies>"),
        ("policy", "<policies><inbound><base/></inbound><backend><base/></backend>"
         f"<outbound><base/>{BY_HAND}</outbound><on-error><base/></on-error></policies>"),
    ],
    ids=["as MOSAIC does", "in other words", "in the fragment", "in backend", "in outbound"],
)
async def test_a_model_an_administrator_shut_by_hand_is_never_reopened(
    model: Model, path: str, shut: str
) -> None:
    [removed, kept] = await _governed(model, USER, APPLICATION)
    record = await model.record()
    # MOSAIC's record still says that people have access.
    where = {
        "policy": f"apis/{record.api_name}/policies/policy",
        "fragment": f"policyFragments/{record.fragment_name}",
    }[path]
    model.apim.written[where]["properties"]["value"] = shut
    await _remove(model, removed)
    model.apim.fail_activation = f"subscriptions/{model.harness.subscription(kept)}"
    model.apim.activation_failures = MAX_ATTEMPTS

    run = await model.harness.apply()

    await model.refused(run)


@pytest.mark.parametrize("stuck", [False, True])
async def test_a_key_the_run_turned_on_goes_back_to_suspended(
    model: Model, monkeypatch: pytest.MonkeyPatch, stuck: bool
) -> None:
    [grant] = await _governed(model, USER)
    name = model.harness.subscription(grant)
    model.apim.written[f"subscriptions/{name}"]["properties"]["state"] = "suspended"
    before = await model.before()

    async def unavailable(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("desired state storage unavailable")

    monkeypatch.setattr(model.harness.service, "_materialize_model_api", unavailable)
    if stuck:
        # The run suspends it and turns it on. It can't be suspended after that.
        model.apim.fail_write_after(f"subscriptions/{name}", 2, 403)

    run = await model.harness.apply()

    await model.put_back(before, run)
    assert model.key(name) == ("active" if stuck else "suspended")
    said = "1 key that was suspended before couldn't be suspended again and may work."
    assert (said in run.errors[-1]) is stuck


async def test_a_missing_audit_event_does_not_cost_anyone_access(
    model: Model, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _governed(model, USER)
    before = await model.before()
    await model.harness.grant(NEW_USER)
    model.refuse(before.record, NEW_USER)

    async def unavailable(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("audit storage unavailable")

    monkeypatch.setattr(model.harness.service, "_audit_put_back", unavailable)

    run = await model.harness.apply()

    await model.put_back(before, run)
    assert "The audit log has no record of this: RuntimeError." in run.errors


async def test_the_only_guard_is_never_removed_while_going_back(
    model: Model, upgrade: Callable[[], None]
) -> None:
    [grant] = await _governed(model, USER)
    record = await model.record()
    path = f"apis/{record.api_name}/policies/policy"
    # The deny and the new policy go in. After that the API's policy can't be written, so only the
    # fragment can refuse calls, and going back would replace it.
    model.apim.fail_write_after(path, 2, 403)
    model.apim.fail_activation = f"subscriptions/{model.harness.subscription(grant)}"
    model.apim.activation_failures = MAX_ATTEMPTS

    run = await model.harness.apply()

    assert run.status == PublishRunStatus.FAILED
    fragment = model.apim.written[f"policyFragments/{record.fragment_name}"]["properties"]["value"]
    assert fragment == DENY_ALL_FRAGMENT
    assert "every call to this model is refused" in run.errors[-1]


async def test_an_operation_the_apply_changed_goes_back(
    model: Model, upgrade: Callable[[], None]
) -> None:
    await _governed(model, USER)
    record = await model.record()
    operation = next(item.name for item in record.resources if item.kind == "apiOperation")
    path = f"apis/{record.api_name}/operations/{operation}"
    # As if an earlier version of MOSAIC had published it with another route.
    model.apim.written[path]["properties"]["urlTemplate"] = "/earlier/{deployment}"
    model.apim.written[path]["properties"]["templateParameters"] = [
        {"name": "deployment", "type": "string", "required": True}
    ]
    earlier = json.loads(json.dumps(model.apim.written[path]["properties"]))
    before = await model.before()
    upgrade()
    # The operations are written before this.
    model.refuse(record, UPGRADED, api_policy=True)

    run = await model.harness.apply()

    await model.put_back(before, run)
    assert model.apim.writes.count(("PUT", path)) >= 2
    assert model.apim.written[path]["properties"] == earlier


async def _failing_before_any_write(model: Model) -> PublishRun:
    missing = f"namedValues/{GATE_NAMED_VALUES[-1]}"
    model.apim.written.pop(missing, None)
    model.apim.fail_write(missing, 403)
    return await model.harness.apply()


async def test_a_failure_before_any_write_says_when_every_call_was_already_refused(
    model: Model, upgrade: Callable[[], None]
) -> None:
    await _governed(model, USER)
    upgrade()
    model.refuse(await model.record(), "include-fragment", api_policy=True)
    await model.refused(await model.harness.apply())

    run = await _failing_before_any_write(model)

    assert "Every call to it is still refused, as before" in run.errors[-1]
    now = await model.record()
    assert (run.status, now.status) == (PublishRunStatus.FAILED, PublicationStatus.FAILED)
    assert now.access_state == "failed"


async def test_a_failure_before_any_write_says_when_the_model_is_not_published(
    model: Model,
) -> None:
    await _governed(model, USER)
    record = await model.record()
    await reviewed_unpublish(model.harness.service, ACTOR, record.id)
    await model.harness.service.wait_for_idle()

    run = await _failing_before_any_write(model)

    assert "It isn't in API Management yet, so nobody can call it." in run.errors[-1]


async def test_an_open_model_that_needs_no_key_is_described_as_it_is(
    model: Model, upgrade: Callable[[], None]
) -> None:
    record = await model.record()
    model.apim.written[f"apis/{record.api_name}"]["properties"]["subscriptionRequired"] = False
    before = await model.before()
    await model.harness.grant(USER)
    await model.harness.govern()
    upgrade()
    model.refuse(record, UPGRADED)

    run = await model.harness.apply()

    await model.put_back(before, run)
    assert "anyone can call it without a key" in run.errors[-1]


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
    # Whoever reads only the model's error or the notification learns that someone lost their key.
    said = "1 key that worked before couldn't be turned back on."
    now = await model.record()
    notice = publish_run_event(run)
    assert run.errors[-1].endswith(said) and now.last_error and said in now.last_error
    assert notice and notice.data.summary and said in notice.data.summary
    assert f"Keys that couldn't be turned back on: Principal {USER}." in run.errors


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


async def test_a_product_link_the_run_made_goes_before_an_open_policy_returns(
    model: Model, upgrade: Callable[[], None]
) -> None:
    before = await model.before()
    link = f"products/{before.record.product_name}/apis/{before.record.api_name}"
    # An administrator cut the product's subscribers off by removing it.
    del model.apim.written[link]
    await model.harness.grant(USER)
    await model.harness.govern()
    upgrade()
    model.refuse(before.record, UPGRADED, api_policy=True)

    run = await model.harness.apply()

    await model.put_back(before, run)
    policy = ("PUT", f"apis/{before.record.api_name}/policies/policy")
    writes = model.apim.writes
    assert ("PUT", link) in writes and link not in model.apim.written
    assert writes.index(("DELETE", link)) < len(writes) - 1 - writes[::-1].index(policy)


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
    assert not any("earlier access is in force" in error for error in run.errors)


async def test_if_the_old_policy_is_refused_the_access_it_gave_is_tried_again(
    model: Model,
) -> None:
    """The gateway may still take a policy MOSAIC writes now, so refusing everyone comes last."""

    [grant] = await _governed(model, USER)
    record = await model.record()
    # Only text the gateway laid out, as a read returns it, is refused.
    model.refuse(record, "\t<include-fragment", api_policy=True)
    model.apim.fail_activation = f"subscriptions/{model.harness.subscription(grant)}"
    model.apim.activation_failures = MAX_ATTEMPTS

    run = await model.harness.apply()

    assert any("Putting back the policy that was live failed" in error for error in run.errors)
    assert "only the grants this plan keeps have access" in run.errors[-1]
    assert USER in model.fragment(record)
    assert model.key(model.harness.subscription(grant)) == "active"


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



@pytest.mark.parametrize(
    ("document", "refuses"),
    [
        (f"<policies><on-error>{BY_HAND}</on-error></policies>", False),
        (f"<policies><inbound><choose><when condition='@(true)'>{BY_HAND}</when></choose>"
         "</inbound></policies>", False),
        ("not a policy", False),
        (None, False),
        (f"<policies><backend>{BY_HAND}</backend></policies>", True),
    ],
)
def test_only_a_refusal_nothing_guards_counts_as_shut(
    document: str | None, refuses: bool
) -> None:
    assert refuses_every_call(document) is refuses
