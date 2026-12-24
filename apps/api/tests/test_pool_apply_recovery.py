"""What callers are left with when a governed pool's apply fails (ADR 0011).

As ``test_apply_recovery.py`` does for a model. A pool adds members whose addresses, limits and keys
the old policy relies on, and keys that serve several models.
"""

import copy
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest
from mosaic_api.cost_centers import CostCenterUpdate
from mosaic_api.domain import (
    Entitlement,
    EntitlementResource,
    EntitlementSubject,
    ModelAccessSettings,
    PublicationStatus,
    PublishRun,
    PublishRunStatus,
    entitlement_id,
    subject_kind_for,
)
from mosaic_api.integrations import pool_policy
from mosaic_api.model_pools import ModelPool
from mosaic_api.services import model_pools
from mosaic_api.services.apply_recovery import EARLIER_ACCESS_IN_FORCE, Keys
from mosaic_api.services.budget_gate import GATE_NAMED_VALUES
from mosaic_api.services.cost_centers import CostCenterService
from mosaic_api.services.entitlements import EntitlementService
from mosaic_api.services.operational_notification_events import publish_run_event
from mosaic_api.services.pool_access import entitlement_key_name
from mosaic_api.services.publishing import DENY_ALL_FRAGMENT, DENY_ALL_POLICY
from test_model_pools import ACTOR, TENANT, _gpt4o, _member, _model
from test_pool_cost_centers import Charged
from test_pool_governed import GENERAL, KEYS_ONLY, GovernedEstate, _audit
from test_pool_keys import Portal

# In every policy a changed renderer writes, so in none that was live before the change.
UPGRADED = "mosaic-upgraded"
ROUTING = ("backends/", "namedValues/")


@dataclass
class Before:
    policy: str
    fragment: str
    routing: dict[str, Any]
    api: dict[str, Any]
    record: ModelPool


class Pool:
    def __init__(self, estate: GovernedEstate) -> None:
        self.estate, self.apim, self.id = estate, estate.apim, ""

    async def record(self) -> ModelPool:
        return await self.estate.pool(self.id)

    async def create(self, *endpoints: str, settings: ModelAccessSettings | None = None) -> None:
        pool = await self.estate.create("OpenAI", _gpt4o(*endpoints))
        self.id = pool.id
        await self.estate.update(pool.id, governed_access=settings or ModelAccessSettings())

    async def grant(self, label: str, *, key: bool = True) -> tuple[Entitlement, str, str]:
        """A grant to the pool's first model, its holder's object ID, and their key's name."""

        principal = await self.estate.principal(label)
        grant = await self.estate.grant(await self.record(), principal)
        name = entitlement_key_name(await self.record(), grant)
        assert name is not None
        return grant, principal.object_id, name

    async def publish(self, *keys: str) -> None:
        await self.estate.publish(self.id)
        for name in keys:
            await self.estate.issue_key(self.id, name)

    async def remove(self, grant: Entitlement) -> None:
        await self.estate.change_grant(grant, enabled=False)

    async def apply(self) -> PublishRun:
        return await self.estate.apply(self.id, await self.estate.service.plan(ACTOR, self.id))

    def routing(self) -> dict[str, Any]:
        """Where each member is and how calls are shared, as API Management holds it."""

        return copy.deepcopy(
            {
                path: body["properties"]
                for path, body in self.apim.written.items()
                if path.startswith(ROUTING)
            }
        )

    async def before(self) -> Before:
        record = await self.record()
        return Before(
            self.apim.returned_policy(f"apis/{record.api_name}/policies/policy"),
            self.apim.returned_policy(f"policyFragments/{record.fragment_name}"),
            self.routing(),
            dict(self.apim.written[f"apis/{record.api_name}"]["properties"]),
            record,
        )

    def refuse(self, record: ModelPool, text: str, *, api_policy: bool = False) -> None:
        self.apim.refuse_policy_containing(
            f"apis/{record.api_name}/policies/policy"
            if api_policy
            else f"policyFragments/{record.fragment_name}",
            text,
        )

    def key(self, name: str) -> str:
        state: str = self.apim.written[f"subscriptions/{name}"]["properties"]["state"]
        return state

    async def put_back(self, before: Before, run: PublishRun) -> None:
        now = await self.before()
        assert run.status == PublishRunStatus.ROLLED_BACK, run.errors
        assert now.record.status == PublicationStatus.ROLLED_BACK
        assert (now.policy, now.fragment) == (before.policy, before.fragment)
        # Everything the old policy can route to is as it was. What the run added may stay.
        assert {path: now.routing.get(path) for path in before.routing} == before.routing
        assert now.api["subscriptionRequired"] == before.api["subscriptionRequired"]
        for field in (
            "applied_access", "access_state", "applied_model_ids", "last_applied_at",
            "applied_intent_digest", "applied_policy_sha256", "applied_fragment_sha256",
            "applied_review",
        ):
            assert getattr(now.record, field) == getattr(before.record, field), field
        assert run.errors[-1].startswith(EARLIER_ACCESS_IN_FORCE)
        assert now.record.last_error and run.errors[-1] in now.record.last_error
        assert await self.estate.service.get_lock_owner(ACTOR, self.id) is None


@pytest.fixture
async def pool() -> Pool:
    estate = GovernedEstate()
    await estate.setup()
    return Pool(estate)


@pytest.fixture
def upgrade(monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
    """Make MOSAIC write different text from now on, as a new version of it would."""

    def change() -> None:
        serialize = pool_policy._serialize

        def upgraded(root: Any) -> str:
            root.set("data-note", UPGRADED)
            return serialize(root)

        monkeypatch.setattr(pool_policy, "_serialize", upgraded)

    return change


@pytest.mark.parametrize("api_policy", [False, True])
async def test_a_new_version_whose_policy_is_refused_cuts_nobody_off(
    pool: Pool, upgrade: Callable[[], None], api_policy: bool
) -> None:
    await pool.create("aoai-east", "aoai-sweden")
    grant, _, key = await pool.grant("Ada")
    await pool.publish(key)
    before = await pool.before()
    upgrade()
    pool.refuse(before.record, UPGRADED, api_policy=api_policy)

    run = await pool.apply()

    await pool.put_back(before, run)
    assert pool.key(key) == "active"
    # Usage is still charged to the grant.
    assert (await pool.estate.entitlement(grant.id)).binding is not None
    # Nothing looks edited by hand, so the next plan doesn't warn that it was.
    plan = await pool.estate.service.plan(ACTOR, pool.id)
    assert not any("outside MOSAIC" in warning for warning in plan.warnings)


async def test_a_refused_new_grant_leaves_everyone_as_they_were(pool: Pool) -> None:
    await pool.create("aoai-east")
    _, _, key = await pool.grant("Ada")
    await pool.publish(key)
    before = await pool.before()
    newcomer, object_id, _ = await pool.grant("Grace")
    pool.refuse(before.record, object_id)

    run = await pool.apply()

    await pool.put_back(before, run)
    assert pool.key(key) == "active"
    assert (await pool.estate.entitlement(newcomer.id)).binding is None


async def test_members_go_back_to_the_addresses_and_shares_the_old_policy_uses(
    pool: Pool, upgrade: Callable[[], None]
) -> None:
    await pool.create("aoai-east", "aoai-sweden")
    _, _, key = await pool.grant("Ada")
    await pool.publish(key)
    record = await pool.record()
    first, second = (member.backend_name for member in record.models[0].members)
    # As if the pool had last been applied with other settings for its members.
    held = pool.apim.written
    held[f"backends/{first}"]["properties"]["url"] = "https://earlier.openai.azure.com/openai"
    held[f"backends/{second}"]["properties"]["circuitBreaker"] = {"rules": [{"name": "earlier"}]}
    shared = f"backends/{record.models[0].backend_pool_name}"
    held[shared]["properties"]["pool"]["services"][0]["weight"] = 7
    before = await pool.before()
    upgrade()
    pool.refuse(record, UPGRADED, api_policy=True)
    # Someone deletes a member while the apply runs.
    pool.apim.remove_before_write(f"products/{record.product_name}", f"backends/{second}")

    run = await pool.apply()

    await pool.put_back(before, run)
    writes = [path for method, path in pool.apim.writes if method == "PUT"]
    policy = f"apis/{record.api_name}/policies/policy"
    last = len(writes) - 1 - writes[::-1].index(policy)
    # A backend pool names its members, and nothing is served until all of them are back.
    assert writes.index(f"backends/{second}") < last
    assert max(i for i, path in enumerate(writes) if path == shared) < last
    assert pool.apim.dangling_references == []
    # The pool still owns the member it had to make again.
    now = await pool.record()
    assert any(item.name == second and item.created_by_mosaic for item in now.resources)


async def test_a_failure_before_the_first_write_changes_nothing(pool: Pool) -> None:
    await pool.create("aoai-east")
    _, _, key = await pool.grant("Ada")
    await pool.publish(key)
    before = await pool.before()
    missing = f"namedValues/{GATE_NAMED_VALUES[-1]}"
    del pool.apim.written[missing]
    del before.routing[missing]
    pool.apim.fail_write(missing, 403)
    writes = len(pool.apim.writes)

    run = await pool.apply()

    assert {path for _, path in pool.apim.writes[writes:]} == {missing}
    await pool.put_back(before, run)
    assert pool.key(key) == "active"


async def test_one_persons_removal_never_takes_the_pool_from_everyone_else(
    pool: Pool, upgrade: Callable[[], None]
) -> None:
    await pool.create("aoai-east")
    removed, removed_id, removed_key = await pool.grant("Ada")
    _, kept_id, kept_key = await pool.grant("Grace")
    await pool.publish(removed_key, kept_key)
    before = await pool.before()
    await pool.remove(removed)
    upgrade()
    pool.refuse(before.record, UPGRADED)

    run = await pool.apply()

    await pool.put_back(before, run)
    assert removed_id in before.fragment
    assert pool.key(kept_key) == "active"
    assert pool.key(removed_key) == "suspended"
    said = (
        "Until then, 1 grant this plan removes can still call this pool with a Microsoft Entra "
        "token. Any keys they have stay suspended."
    )
    assert run.errors[-1].endswith(said)
    model = before.record.models[0].public_name
    assert run.errors[-2] == f"Not removed yet, and can still call this pool: Ada ({model})."
    notice = publish_run_event(run)
    assert notice and notice.data.summary and said in notice.data.summary
    assert "Ada" not in notice.model_dump_json()
    [audit] = [
        event
        for event in pool.estate.gateway_repository.audit_events.values()
        if event.action == "modelPool.earlierAccessPutBack"
    ]
    assert audit.details["removalsNotInForce"] == [
        {
            "entitlementId": removed.id,
            "poolModelId": before.record.models[0].id,
            "subjectKind": "user",
            "subjectId": removed.subject.id,
        }
    ]

    pool.apim.refused_text.clear()
    assert (await pool.apply()).status == PublishRunStatus.SUCCEEDED
    now = await pool.before()
    assert removed_id not in now.fragment and kept_id in now.fragment
    assert pool.key(removed_key) == "suspended"
    assert now.record.last_error is None


async def test_a_removal_holds_when_the_gateway_takes_the_recovery_policy(pool: Pool) -> None:
    await pool.create("aoai-east")
    removed, removed_id, removed_key = await pool.grant("Ada")
    kept, kept_id, kept_key = await pool.grant("Grace")
    await pool.publish(removed_key, kept_key)
    await pool.remove(removed)
    _, newcomer_id, _ = await pool.grant("Lin")
    pool.refuse(await pool.record(), newcomer_id)

    run = await pool.apply()

    now = await pool.before()
    assert run.status == PublishRunStatus.FAILED
    assert removed_id not in now.fragment and kept_id in now.fragment
    assert now.record.applied_access
    assert [g.entitlement_id for g in now.record.applied_access.grants if g.enabled] == [kept.id]
    assert (pool.key(removed_key), pool.key(kept_key)) == ("suspended", "active")
    assert "only the grants this plan keeps have access" in run.errors[-1]


async def _two(pool: Pool) -> tuple[Entitlement, str, str, Before]:
    """Ada, whom the plan will remove, and Grace, whom it keeps, each with a key."""

    await pool.create("aoai-east")
    removed, _, removed_key = await pool.grant("Ada")
    _, _, kept_key = await pool.grant("Grace")
    await pool.publish(removed_key, kept_key)
    return removed, removed_key, kept_key, await pool.before()


def _failing_early(pool: Pool, record: ModelPool) -> None:
    """Fail the apply's first backend step, which comes before it suspends any key."""

    pool.apim.fail_write(f"backends/{record.models[0].members[0].backend_name}", 500)


async def test_a_removed_persons_key_is_off_before_the_old_policy_lets_calls_in(
    pool: Pool,
) -> None:
    removed, removed_key, _, before = await _two(pool)
    await pool.remove(removed)
    # Changing how people sign in too means that the old policy goes back first.
    await pool.estate.update(pool.id, governed_access=KEYS_ONLY)
    _failing_early(pool, before.record)

    run = await pool.apply()

    await pool.put_back(before, run)
    assert pool.key(removed_key) == "suspended"
    paths = [path for method, path in pool.apim.writes if method == "PUT"]
    policy = f"apis/{before.record.api_name}/policies/policy"
    last = {
        path: len(paths) - 1 - paths[::-1].index(path)
        for path in (f"subscriptions/{removed_key}", policy)
    }
    assert last[f"subscriptions/{removed_key}"] < last[policy]


async def test_a_removed_persons_key_that_cannot_be_suspended_is_never_called_suspended(
    pool: Pool, upgrade: Callable[[], None]
) -> None:
    removed, removed_key, _, before = await _two(pool)
    await pool.remove(removed)
    upgrade()
    pool.refuse(before.record, UPGRADED, api_policy=True)
    _failing_early(pool, before.record)
    pool.apim.fail_write(f"subscriptions/{removed_key}", 403)

    run = await pool.apply()

    await pool.put_back(before, run)
    said = "1 key of grants this plan removes couldn't be suspended and may still work."
    notice = publish_run_event(run)
    assert said in run.errors[-1] and "stay suspended" not in run.errors[-1]
    assert notice and notice.data.summary and said in notice.data.summary
    assert "Keys that couldn't be suspended: Ada." in run.errors


async def test_a_kept_persons_key_that_fails_never_undoes_a_removal(pool: Pool) -> None:
    removed, _, kept_key, before = await _two(pool)
    await pool.remove(removed)
    # It can be suspended, and then never turned on again.
    pool.apim.fail_write_after(f"subscriptions/{kept_key}", 1, 500)

    run = await pool.apply()

    now = await pool.record()
    assert run.status == PublishRunStatus.FAILED
    assert now.applied_access
    assert removed.id not in {g.entitlement_id for g in now.applied_access.grants if g.enabled}
    assert "only the grants this plan keeps have access" in run.errors[-1]
    said = "1 key that worked before couldn't be turned back on."
    assert run.errors[-1].endswith(said) and now.last_error and said in now.last_error
    assert (await pool.before()).fragment != before.fragment


async def test_a_key_suspended_before_the_apply_stays_suspended(pool: Pool) -> None:
    removed, _, kept_key, before = await _two(pool)
    pool.apim.written[f"subscriptions/{kept_key}"]["properties"]["state"] = "suspended"
    await pool.remove(removed)
    _, newcomer_id, _ = await pool.grant("Lin")
    pool.refuse(before.record, newcomer_id)

    run = await pool.apply()

    assert "only the grants this plan keeps have access" in run.errors[-1]
    assert pool.key(kept_key) == "suspended"


async def test_a_plan_that_turns_off_every_way_to_sign_in_never_puts_access_back(
    pool: Pool, upgrade: Callable[[], None]
) -> None:
    _, _, kept_key, before = await _two(pool)
    neither = ModelAccessSettings(keys_enabled=False, entra_enabled=False)
    await pool.estate.update(pool.id, governed_access=neither)
    upgrade()
    pool.refuse(before.record, UPGRADED)

    run = await pool.apply()

    path = f"apis/{before.record.api_name}/policies/policy"
    assert pool.apim.written[path]["properties"]["value"] == DENY_ALL_POLICY
    assert "every call to this pool is refused" in run.errors[-1]
    assert pool.key(kept_key) == "suspended"


async def _keys_off(estate: GovernedEstate) -> None:
    """Turn keys off for the cost center every grant here uses."""

    book = CostCenterService(
        estate.cost_centers,
        directory_repository=estate.directory,
        entitlement_repository=estate.entitlements,
        gateway_repository=estate.gateway_repository,
        entitlements=EntitlementService(
            estate.entitlements,
            directory_repository=estate.directory,
            gateway_repository=estate.gateway_repository,
            endpoint_repository=estate.endpoint_repository,
            cost_center_repository=estate.cost_centers,
        ),
    )
    await book.update_cost_center(ACTOR, GENERAL, CostCenterUpdate(keys_allowed=False))


async def test_a_kept_persons_key_that_the_plan_turns_off_stays_off(pool: Pool) -> None:
    removed, _, kept_key, before = await _two(pool)
    await pool.remove(removed)
    await _keys_off(pool.estate)
    _, newcomer_id, _ = await pool.grant("Lin")
    pool.refuse(before.record, newcomer_id)

    run = await pool.apply()

    assert "only the grants this plan keeps have access" in run.errors[-1]
    now = await pool.record()
    assert now.applied_access
    assert [g.keys_allowed for g in now.applied_access.grants if g.enabled] == [False]
    assert pool.key(kept_key) == "suspended"


async def test_a_missing_audit_event_does_not_cost_anyone_access(
    pool: Pool, upgrade: Callable[[], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, _, before = await _two(pool)
    upgrade()
    pool.refuse(before.record, UPGRADED)

    async def unavailable(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("audit storage unavailable")

    monkeypatch.setattr(pool.estate.service, "_audit_put_back", unavailable)

    run = await pool.apply()

    await pool.put_back(before, run)
    assert "The audit log has no record of this: RuntimeError." in run.errors


async def test_a_cost_center_that_turns_keys_off_leaves_nobody_to_put_back(pool: Pool) -> None:
    await pool.create("aoai-east", settings=KEYS_ONLY)
    _, _, key = await pool.grant("Ada")
    await pool.publish(key)
    record = await pool.record()
    await _keys_off(pool.estate)
    pool.apim.fail_write(f"products/{record.product_name}")

    run = await pool.apply()

    path = f"apis/{record.api_name}/policies/policy"
    assert pool.apim.written[path]["properties"]["value"] == DENY_ALL_POLICY
    assert "every call to this pool is refused" in run.errors[-1]
    assert pool.key(key) == "suspended"


def _by_hand(section: str) -> str:
    """A policy an administrator wrote to shut the pool, with the refusal in one section."""

    refusal = "<return-response><set-status code='503' reason='Closed'/></return-response>"
    sections = "".join(
        f"<{name}><base/>{refusal if name == section else ''}</{name}>"
        for name in ("inbound", "backend", "outbound", "on-error")
    )
    return f"<policies>{sections}</policies>"


@pytest.mark.parametrize(
    "shut",
    [DENY_ALL_POLICY, _by_hand("inbound"), _by_hand("backend"), _by_hand("outbound")],
    ids=["as MOSAIC does", "inbound", "backend", "outbound"],
)
async def test_a_pool_an_administrator_shut_by_hand_is_never_reopened(
    pool: Pool, shut: str
) -> None:
    removed, _, _, before = await _two(pool)
    path = f"apis/{before.record.api_name}/policies/policy"
    # MOSAIC's record still says that people have access.
    pool.apim.written[path]["properties"]["value"] = shut
    await pool.remove(removed)
    pool.apim.fail_write(f"products/{before.record.product_name}")

    run = await pool.apply()

    assert pool.apim.written[path]["properties"]["value"] == DENY_ALL_POLICY
    assert "every call to this pool is refused" in run.errors[-1]


async def test_a_key_the_run_turned_on_goes_back_to_suspended(pool: Pool) -> None:
    _, first, second, _ = await _two(pool)
    # Keys are turned on in order, so the first is on when the second fails.
    was_off, fails = sorted((first, second))
    pool.apim.written[f"subscriptions/{was_off}"]["properties"]["state"] = "suspended"
    before = await pool.before()
    pool.apim.fail_write_after(f"subscriptions/{fails}", 1, 500)

    run = await pool.apply()

    await pool.put_back(before, run)
    states = [
        call["body"]["properties"]["state"]
        for call in pool.apim.http_calls
        if call["method"] == "PUT" and call["path"] == f"subscriptions/{was_off}"
    ]
    assert states[-2:] == ["active", "suspended"]
    assert "1 key that worked before couldn't be turned back on." in run.errors[-1]


async def test_the_only_guard_is_never_removed_while_going_back(pool: Pool) -> None:
    _, _, kept_key, before = await _two(pool)
    record = before.record
    # The deny and the new policy go in. After that only the fragment can refuse calls.
    pool.apim.fail_write_after(f"apis/{record.api_name}/policies/policy", 2, 403)
    pool.apim.fail_write_after(f"subscriptions/{kept_key}", 1, 500)

    run = await pool.apply()

    fragment = pool.apim.written[f"policyFragments/{record.fragment_name}"]["properties"]["value"]
    assert fragment == DENY_ALL_FRAGMENT
    assert "every call to this pool is refused" in run.errors[-1]


async def test_an_operation_the_apply_changed_goes_back(
    pool: Pool, upgrade: Callable[[], None]
) -> None:
    _, _, _, before = await _two(pool)
    record = before.record
    operation = next(item.name for item in record.resources if item.kind == "apiOperation")
    path = f"apis/{record.api_name}/operations/{operation}"
    # As if an earlier version of MOSAIC had published it differently.
    pool.apim.written[path]["properties"]["description"] = "Earlier"
    earlier = copy.deepcopy(pool.apim.written[path]["properties"])
    upgrade()
    pool.refuse(record, UPGRADED, api_policy=True)

    run = await pool.apply()

    await pool.put_back(before, run)
    assert pool.apim.written[path]["properties"] == earlier
    assert pool.apim.writes.count(("PUT", path)) >= 2


async def test_a_failure_before_any_write_says_when_every_call_was_already_refused(
    pool: Pool, upgrade: Callable[[], None]
) -> None:
    _, _, _, before = await _two(pool)
    upgrade()
    pool.refuse(before.record, "include-fragment", api_policy=True)
    assert "every call to this pool is refused" in (await pool.apply()).errors[-1]
    missing = f"namedValues/{GATE_NAMED_VALUES[-1]}"
    del pool.apim.written[missing]
    pool.apim.fail_write(missing, 403)

    run = await pool.apply()

    assert "Every call to it is still refused, as before" in run.errors[-1]
    now = await pool.record()
    assert (run.status, now.status) == (PublishRunStatus.FAILED, PublicationStatus.FAILED)
    assert now.access_state == "failed"


async def test_removing_the_only_person_never_gives_them_access_back(
    pool: Pool, upgrade: Callable[[], None]
) -> None:
    await pool.create("aoai-east")
    removed, _, key = await pool.grant("Ada")
    await pool.publish(key)
    record = await pool.record()
    await pool.remove(removed)
    upgrade()
    pool.refuse(record, UPGRADED)

    run = await pool.apply()

    assert run.status == PublishRunStatus.FAILED
    policy = pool.apim.written[f"apis/{record.api_name}/policies/policy"]["properties"]["value"]
    assert policy == DENY_ALL_POLICY
    assert pool.key(key) == "suspended"
    assert (await pool.estate.entitlement(removed.id)).binding is None


async def _two_models_one_key(
    pool: Pool, settings: ModelAccessSettings | None = None
) -> tuple[Entitlement, str, ModelPool]:
    """Ada holds both of the pool's models with one key. Returns her grant to the second."""

    await pool.create("aoai-east", settings=settings or ModelAccessSettings())
    second = _model(_member("aoai-east", "gpt-4o-mini"))
    await pool.estate.update(pool.id, models=[_gpt4o("aoai-east"), second])
    record = await pool.record()
    ada = await pool.estate.principal("Ada")
    kept = await pool.estate.grant(record, ada)
    subject = EntitlementSubject(kind=subject_kind_for(ada.kind), id=ada.id)
    resource = EntitlementResource(kind="poolModel", id=record.models[1].id, scope_id=record.id)
    removed = Entitlement(
        id=entitlement_id(TENANT, subject, resource, GENERAL),
        tenant_id=TENANT, subject=subject, resource=resource, enabled=True,
    )
    await pool.estate.entitlements.create_entitlement(removed, _audit())
    key = entitlement_key_name(record, kept)
    assert key is not None and key == entitlement_key_name(record, removed)
    await pool.publish(key)
    return removed, key, record


@pytest.mark.parametrize("settings", [ModelAccessSettings(), KEYS_ONLY], ids=["both", "keys"])
async def test_a_key_that_serves_a_model_its_holder_keeps_comes_back(
    pool: Pool, upgrade: Callable[[], None], settings: ModelAccessSettings
) -> None:
    """One key serves every model its holder has in the pool, so suspending it for the model they
    lose would take the others too."""

    removed, key, record = await _two_models_one_key(pool, settings)
    before = await pool.before()
    await pool.remove(removed)
    upgrade()
    pool.refuse(record, UPGRADED)

    run = await pool.apply()

    await pool.put_back(before, run)
    assert pool.key(key) == "active"
    # So the run can't say that every key of the removed grant is off.
    assert "a key that also serves a model its holder keeps" in run.errors[-1]
    assert f"Ada ({record.models[1].public_name})" in run.errors[-2]


@pytest.mark.parametrize("settings", [ModelAccessSettings(), KEYS_ONLY], ids=["both", "keys"])
async def test_a_removed_persons_key_stays_off_if_nothing_they_keep_needs_it(
    pool: Pool, settings: ModelAccessSettings
) -> None:
    """The plan ends one of Ada's two models, and turns keys off for everyone."""

    removed, key, record = await _two_models_one_key(pool, settings)
    _, _, other_key = await pool.grant("Grace")
    await pool.publish(other_key)
    before = await pool.before()
    await pool.remove(removed)
    await pool.estate.update(
        pool.id, governed_access=ModelAccessSettings(keys_enabled=False, entra_enabled=True)
    )
    pool.apim.fail_write(f"products/{record.product_name}")

    run = await pool.apply()

    # Her key would open the model she's losing, and the one she keeps no longer takes keys.
    await pool.put_back(before, run)
    assert pool.key(key) == "suspended"
    assert "with a key that also serves" not in run.errors[-1]
    # That stops the model she keeps too, and the run doesn't hide it.
    lost, without = ("use a key", "a key") if settings.entra_enabled else (
        "call this pool", "access"
    )
    assert f"1 grant this plan keeps can't {lost} until then either" in run.errors[-1]
    kept = f"Ada ({record.models[0].public_name})"
    said = f"Kept by this plan, but without {without} until an apply succeeds: {kept}."
    assert said in run.errors
    # Nobody is removing Grace, so she has what she had.
    assert pool.key(other_key) == "active"


@pytest.mark.parametrize("settings", [ModelAccessSettings(), KEYS_ONLY], ids=["both", "keys"])
async def test_a_kept_model_whose_shared_key_is_in_doubt_is_not_hidden(
    pool: Pool, settings: ModelAccessSettings
) -> None:
    """The key also serves the model she's losing, and nobody can say if it's on or off."""

    removed, key, record = await _two_models_one_key(pool, settings)
    before = await pool.before()
    await pool.remove(removed)
    await pool.estate.update(
        pool.id, governed_access=ModelAccessSettings(keys_enabled=False, entra_enabled=True)
    )
    pool.apim.fail_write(f"products/{record.product_name}")
    pool.apim.fail_write(f"subscriptions/{key}")

    run = await pool.apply()

    await pool.put_back(before, run)
    assert "couldn't be suspended and may still work" in run.errors[-1]
    lost, without = ("use a key", "a key") if settings.entra_enabled else (
        "call this pool", "access"
    )
    assert f"1 grant this plan keeps may not be able to {lost} until then" in run.errors[-1]
    kept = f"Ada ({record.models[0].public_name})"
    said = f"Kept by this plan, but maybe without {without} until an apply succeeds: {kept}."
    assert said in run.errors


async def test_a_pool_governed_for_the_first_time_goes_back_to_open(
    pool: Pool, upgrade: Callable[[], None]
) -> None:
    created = await pool.estate.create("OpenAI", _gpt4o("aoai-east"))
    pool.id = created.id
    await pool.estate.publish(created.id)
    before = await pool.before()
    await pool.estate.update(created.id, governed_access=ModelAccessSettings())
    await pool.grant("Ada")
    upgrade()
    pool.refuse(before.record, UPGRADED)

    run = await pool.apply()

    await pool.put_back(before, run)
    assert pool.key(before.record.subscription_name) == "active"
    assert "The pool isn't governed yet" in run.errors[-1]


async def test_a_key_can_be_deleted_while_the_old_policy_is_back(
    upgrade: Callable[[], None],
) -> None:
    estate = Portal()
    await estate.setup()
    pool = Pool(estate)
    await pool.create("aoai-east")
    removed, _, key = await pool.grant("Ada")
    await pool.grant("Grace")
    await pool.publish(key)
    before = await pool.before()
    await pool.remove(removed)
    upgrade()
    pool.refuse(before.record, UPGRADED)
    await pool.put_back(before, await pool.apply())

    await estate.access.delete_key(ACTOR, removed.id, administrator=True)

    assert f"subscriptions/{key}" not in pool.apim.written


async def test_a_product_link_the_run_made_goes_before_an_open_policy_returns(
    pool: Pool, upgrade: Callable[[], None]
) -> None:
    created = await pool.estate.create("OpenAI", _gpt4o("aoai-east"))
    pool.id = created.id
    await pool.estate.publish(created.id)
    before = await pool.before()
    link = f"products/{before.record.product_name}/apis/{before.record.api_name}"
    # An administrator cut the product's subscribers off by removing it.
    del pool.apim.written[link]
    await pool.estate.update(created.id, governed_access=ModelAccessSettings())
    await pool.grant("Ada")
    upgrade()
    pool.refuse(before.record, UPGRADED, api_policy=True)

    run = await pool.apply()

    await pool.put_back(before, run)
    assert ("PUT", link) in pool.apim.writes and link not in pool.apim.written


async def test_a_policy_nobody_kept_could_use_is_never_the_way_back() -> None:
    """The plan ends one grant, turns keys off for the others, and adds someone who has a key."""

    estate = Charged()
    await estate.setup()
    pool = Pool(estate)
    await pool.create("aoai-east", settings=KEYS_ONLY)
    removed, _, removed_key = await pool.grant("Ada")
    _, _, kept_key = await pool.grant("Grace")
    await pool.publish(removed_key, kept_key)
    before = await pool.before()
    await pool.remove(removed)
    lin = await estate.principal("Lin")
    center = await estate.research(lin)
    await estate.charged_grant(await pool.record(), lin, center.id)
    await _keys_off(estate)
    pool.refuse(before.record, lin.object_id)

    run = await pool.apply()

    # Without the removed person nobody could call, so the old policy goes back for Grace.
    await pool.put_back(before, run)
    assert (pool.key(removed_key), pool.key(kept_key)) == ("suspended", "active")


@pytest.mark.parametrize("was", ["active", "suspended"])
@pytest.mark.parametrize("settled", [True, False])
async def test_a_shared_key_is_described_by_what_it_does_now(
    pool: Pool, was: str, settled: bool
) -> None:
    removed, key, _ = await _two_models_one_key(pool, KEYS_ONLY)
    live = model_pools._LivePool("", "", {}, {}, {}, None, {})
    keys = Keys() if settled else Keys(unsettled={key})

    summary, _ = pool.estate.service._kept_access(
        await pool.record(), live, {key: was}, frozenset({removed.id}), frozenset(), keys
    )

    # It works if it did before and came back, or if it couldn't be suspended again.
    works = (was == "active") is settled
    assert ("with a key that also serves a model its holder keeps" in summary) is works


async def test_a_storage_failure_after_success_puts_the_old_policy_back(
    pool: Pool, upgrade: Callable[[], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, kept_key, before = await _two(pool)
    upgrade()

    async def unavailable(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("entitlement storage unavailable")

    # This fails after the run has already recorded its own access as applied. It works again by
    # the time recovery needs it.
    project = pool.estate.service._project_bindings
    calls: list[int] = []

    async def failing_once(*args: Any, **kwargs: Any) -> None:
        calls.append(1)
        if len(calls) == 1:
            await unavailable()
        await project(*args, **kwargs)

    monkeypatch.setattr(pool.estate.service, "_project_bindings", failing_once)

    run = await pool.apply()

    await pool.put_back(before, run)
    assert pool.key(kept_key) == "active"


async def test_unpublishing_ends_access_when_no_apply_works(
    pool: Pool, upgrade: Callable[[], None]
) -> None:
    await pool.create("aoai-east")
    removed, _, _ = await pool.grant("Ada")
    await pool.grant("Grace")
    await pool.publish()
    before = await pool.before()
    await pool.remove(removed)
    upgrade()
    pool.refuse(before.record, UPGRADED)
    await pool.put_back(before, await pool.apply())

    run = await pool.estate.unpublish(pool.id)

    assert run.status == PublishRunStatus.SUCCEEDED, run.errors
    assert f"apis/{before.record.api_name}" not in pool.apim.written


async def test_the_old_policy_is_never_stored(pool: Pool, upgrade: Callable[[], None]) -> None:
    await pool.create("aoai-east")
    await pool.grant("Ada")
    await pool.publish()
    before = await pool.before()
    upgrade()
    pool.refuse(before.record, UPGRADED)

    run = await pool.apply()

    stored = json.dumps([item.model_dump(mode="json") for item in (run, await pool.record())])
    for markup in ("<policies", "<fragment", "<inbound", "set-variable"):
        assert markup not in stored
    live = model_pools._LivePool("<policies/>", "<fragment/>", {}, {}, {}, None, {})
    assert "<policies" not in repr(live)
