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
from mosaic_api.services.apply_recovery import EARLIER_ACCESS_IN_FORCE
from mosaic_api.services.budget_gate import GATE_NAMED_VALUES
from mosaic_api.services.operational_notification_events import publish_run_event
from mosaic_api.services.pool_access import entitlement_key_name
from mosaic_api.services.publishing import DENY_ALL_POLICY
from test_model_pools import ACTOR, TENANT, _gpt4o, _member, _model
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
        "token. Any other keys they have stay suspended."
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
    assert run.errors[-1].startswith("The grants this plan keeps have the access they had")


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


@pytest.mark.parametrize("settings", [ModelAccessSettings(), KEYS_ONLY], ids=["both", "keys"])
async def test_a_key_that_serves_a_model_its_holder_keeps_comes_back(
    pool: Pool, upgrade: Callable[[], None], settings: ModelAccessSettings
) -> None:
    """One key serves every model its holder has in the pool, so suspending it for the model they
    lose would take the others too."""

    await pool.create("aoai-east", settings=settings)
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
