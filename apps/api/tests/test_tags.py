"""Defining tags: which claims they may read, where they're used, and what saving them changes."""

from collections.abc import AsyncIterator
from typing import Any, cast

import pytest
from azure.cosmos.aio import CosmosClient
from fastapi.testclient import TestClient
from mosaic_api.config import Settings
from mosaic_api.domain import EntitlementCreate, EntitlementSubject
from mosaic_api.errors import ConflictError, ValidationError
from mosaic_api.integrations.tag_policy import MAX_TAG_BYTES
from mosaic_api.main import create_app
from mosaic_api.repositories import CostCenterRepository, InMemoryCostCenterRepository
from mosaic_api.repositories.cosmos_cost_centers import CosmosCostCenterRepository
from mosaic_api.services.change_review import review_snapshot
from mosaic_api.services.model_access import safe_access_snapshot
from mosaic_api.services.tags import TagService
from mosaic_api.tags import (
    PERSONAL_CLAIMS,
    REFUSED_CLAIMS,
    TagDefinition,
    TagRules,
    TagSettingsUpdate,
    TagSettingsView,
    applied_tags,
    default_tag_settings,
    is_personal_claim,
    is_refused_claim,
    read_tags,
    recorded_value,
)
from test_access_policy import _grant
from test_cost_centers import ok
from test_entra_cost_center_runtime import CENTER, Estate, audit
from test_governed_lifecycle import ACTOR, TENANT
from test_model_access_repositories import Cosmos


def claim_tag(key: str = "department", **values: Any) -> dict[str, Any]:
    return {"key": key, "label": key.title(), "source": "claim", "claim": key, **values}


def on(kind: str, id_: str = "m", **scope: str) -> dict[str, Any]:
    return {"resource": {"kind": kind, "id": id_, **scope}}


def static_tag(key: str = "program", **values: Any) -> dict[str, Any]:
    return {"key": key, "label": key.title(), "source": "static", **values}


# -- what a definition may say -------------------------------------------------------------------


@pytest.mark.parametrize("claim", sorted(REFUSED_CLAIMS - {"_claim_names", "_claim_sources"}))
def test_claims_that_decide_access_or_never_repeat_are_refused(claim: str) -> None:
    for written in (claim, claim.upper(), f"http://schemas.example.com/identity/claims/{claim}"):
        with pytest.raises(ValueError, match="can't be a tag"):
            TagRules(personal_claims_allowed=True, definitions=[claim_tag("x", claim=written)])


@pytest.mark.parametrize(
    "claim",
    [
        "upn", "email", "preferred_username", "given_name", "onprem_sid", "UPN",
        "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/emailaddress",
        "extension_0123456789abcdef0123456789abcdef_employeeId", "extn.mail",
    ],
)
def test_a_personal_claim_needs_the_administrators_opt_in(claim: str) -> None:
    with pytest.raises(ValueError, match="Allow claims that identify a person first"):
        TagRules(definitions=[claim_tag("who", claim=claim)])
    allowed = TagRules(personal_claims_allowed=True, definitions=[claim_tag("who", claim=claim)])
    assert allowed.definitions[0].compiled().personal


def test_ordinary_claims_are_neither_refused_nor_personal() -> None:
    for claim in (
        "department", "azp", "appid", "tid", "project", "ctry", "acr",
        "extension_0123456789abcdef0123456789abcdef_department", "extn.costCenter",
    ):
        assert not is_refused_claim(claim) and not is_personal_claim(claim), claim
    assert not PERSONAL_CLAIMS & REFUSED_CLAIMS


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"key": "Department"}, "pattern"),
        ({"key": "a b"}, "pattern"),
        ({"key": "a" * 25}, "pattern"),
        ({"claim": None}, "needs the claim"),
        ({"claim": 'dep"artment'}, "pattern"),
        ({"claim": "dep\\artment"}, "pattern"),
        ({"claim": "department\n"}, "pattern"),
        ({"claim": "dep artment"}, "pattern"),
        ({"fallback": "not set"}, "pattern"),
        ({"fallback": "a,b:c"}, "pattern"),
        ({"max_length": 65}, "less than or equal"),
        ({"values": [{"match": "a\nb", "value": "a"}]}, "printable"),
        ({"values": [{"match": " ", "value": "a"}]}, "printable"),
        ({"values": [{"match": "a", "value": "A B"}]}, "pattern"),
        ({"values": [{"match": "Sales", "value": "a"}, {"match": "SALES", "value": "b"}]}, "once"),
        ({"values": [{"match": str(n), "value": "a"} for n in range(51)]}, "at most 50"),
        ({"uses": [{**on("modelApi"), "value": "x"}]}, "from the caller's token"),
        ({"uses": [on("modelApi"), on("modelApi")]}, "once"),
        ({"uses": [{**on("mcpServer"), "cost_center_id": "c"}]}, "at a time"),
        ({"uses": [{}]}, "at a time"),
        ({"uses": [on("poolModel")]}, "scopeId naming its model pool"),
        ({"uses": [on("product", scope_id="gateway")]}, "exact model API, pool model or MCP"),
    ],
)
def test_a_claim_tag_is_bounded_when_it_is_saved(values: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        TagDefinition.model_validate({**claim_tag(), **values})


@pytest.mark.parametrize(
    "values",
    [
        {"everywhere": True},
        {"claim": "department"},
        {"uses": [{"cost_center_id": "c"}]},
        {"uses": [{"cost_center_id": "c", "value": "Not Plain"}]},
    ],
)
def test_a_static_tag_has_a_plain_value_wherever_it_is_used(values: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        TagDefinition.model_validate(static_tag(**values))


def test_one_model_id_in_two_pools_is_two_places() -> None:
    uses = [on("poolModel", "m", scope_id=pool) for pool in ("first", "second")]
    assert len(TagDefinition.model_validate(claim_tag(uses=uses)).uses) == 2
    with pytest.raises(ValueError, match="once"):
        TagDefinition.model_validate(claim_tag(uses=[*uses, uses[0]]))


def test_an_application_id_is_kept_whole_by_default() -> None:
    application = "12345678-ABCD-4bcd-8bcd-1234567890ab"
    applied = TagDefinition.model_validate(claim_tag("app", claim="azp")).compiled()
    assert recorded_value(applied, {"azp": [application]}) == application.lower()


def test_the_tenant_has_a_limited_number_of_tags() -> None:
    TagRules(definitions=[claim_tag(f"t{index}") for index in range(8)])
    with pytest.raises(ValueError, match="At most 8"):
        TagRules(definitions=[claim_tag(f"t{index}") for index in range(9)])
    with pytest.raises(ValueError, match="at most 20"):
        TagRules(definitions=[static_tag(f"t{index}") for index in range(21)])
    with pytest.raises(ValueError, match="its own key"):
        TagRules(definitions=[claim_tag("same"), static_tag("same")])


@pytest.mark.parametrize(
    "again",
    ["Team", "TEAM", " Team ", "\uff34eam"],
    ids=["same", "case", "spaces", "wide letter"],
)
def test_two_tags_cannot_share_a_name(again: str) -> None:
    """Reports, filters and exported columns show the name and not the key."""

    for other in (static_tag("squad", label=again), claim_tag("squad", label=again)):
        with pytest.raises(ValueError, match="Two tags are named Team"):
            TagRules(definitions=[static_tag("team", label="Team"), other])


def test_a_name_is_tidied_and_has_something_to_read() -> None:
    assert TagDefinition.model_validate(static_tag(label="  Cost \n type ")).label == "Cost type"
    # The same letter, written as one character and as two.
    for one, two in (("Equip\u00e9", "Equipe\u0301"), ("STRASSE", "stra\u00dfe")):
        with pytest.raises(ValueError, match="Two tags are named"):
            TagRules(definitions=[static_tag("a", label=one), static_tag("b", label=two)])
    for label in ("  ", "\u200b", "Team\x07"):
        with pytest.raises(ValueError, match="printable"):
            TagDefinition.model_validate(static_tag(label=label))


def test_a_trace_is_read_back_without_anything_the_policy_could_not_write() -> None:
    assert read_tags("") == {}
    assert read_tags("department:finance,app:0-9._x") == {"department": "finance", "app": "0-9._x"}
    assert read_tags("department:Finance,x,:y,a:,b:c:d,ok:1") == {"ok": "1"}
    assert read_tags("a:" + "x" * 65) == {}


# -- the service ---------------------------------------------------------------------------------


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


def service(estate: Estate) -> TagService:
    return TagService(estate.cost_center_records, gateway_repository=estate.gateways)


async def save(estate: Estate, *definitions: dict[str, Any], **values: Any) -> TagSettingsView:
    tags = service(estate)
    revision = (await tags.get(ACTOR)).revision
    update = {"revision": revision, "definitions": list(definitions), **values}
    return await tags.save(ACTOR, TagSettingsUpdate.model_validate(update))


async def test_a_tag_waits_for_an_apply_and_never_makes_a_grant_pending(estate: Estate) -> None:
    unset = await service(estate).get(ACTOR)
    assert (unset.enabled, unset.definitions, unset.publications, unset.policy_bytes) == (
        True, [], [], 0
    )
    view = await save(estate, claim_tag(uses=[{"cost_center_id": CENTER}]))
    [model] = [item for item in view.publications if item.kind == "model"]
    assert model.id == estate.publication_id
    assert (model.applied_keys, model.waiting_keys) == ([], ["department"])
    assert 0 < view.policy_bytes < view.policy_limit_bytes == MAX_TAG_BYTES

    async def statuses() -> set[str]:
        return {
            item.runtime.status
            for item in await estate.grants.list_entitlements(ACTOR)
            if item.runtime and item.resource == estate.resources[0]
        }

    # A tag isn't part of any grant, so no key, connection or status depends on one.
    assert await statuses() == {"applied"}
    await estate.apply()
    [model] = [
        item for item in (await service(estate).get(ACTOR)).publications if item.kind == "model"
    ]
    assert (model.applied_keys, model.waiting_keys) == (["department"], [])
    publication = await estate.service.get_publication(ACTOR, estate.publication_id)
    assert publication.applied_access is not None
    [applied] = publication.applied_access.tags
    assert (applied.key, applied.cost_center_codes) == ("department", ["res"])
    # Only what changed waits: this tag keeps fewer characters, and another is new.
    view = await save(
        estate, claim_tag(uses=[{"cost_center_id": CENTER}], max_length=10), claim_tag("team")
    )
    [model] = [item for item in view.publications if item.kind == "model"]
    assert (model.applied_keys, model.waiting_keys) == (["department"], ["department"])
    # Turning tags off waits for an apply too, and then the policy forgets them.
    await save(estate, claim_tag(uses=[{"cost_center_id": CENTER}]), enabled=False)
    assert await statuses() == {"applied"}
    await estate.apply()
    publication = await estate.service.get_publication(ACTOR, estate.publication_id)
    assert publication.applied_access is not None
    # Left out, not empty, so a release from before tags reads the publication again.
    assert "tags" not in publication.applied_access.model_dump(mode="json")
    assert (await service(estate).get(ACTOR)).publications == []


async def test_a_tag_that_reaches_nothing_leaves_every_policy_as_it_was(estate: Estate) -> None:
    before = await estate.fragments()
    await save(
        estate,
        static_tag(
            uses=[
                {"cost_center_id": CENTER, "value": "apollo"},
                *({"resource": item.model_dump(), "value": "x"} for item in estate.resources),
            ]
        ),
        claim_tag(),
    )
    assert await estate.fragments() == before
    await save(estate, claim_tag(everywhere=True))
    changed = await estate.fragments()
    assert all(new != old for new, old in zip(changed, before, strict=True))


async def test_every_kind_of_resource_records_the_tags_that_reach_it(estate: Estate) -> None:
    await save(
        estate,
        claim_tag("department", uses=[{"cost_center_id": CENTER}]),
        claim_tag("project", uses=[{"resource": estate.resources[0].model_dump()}]),
        claim_tag("tool", uses=[{"resource": estate.resources[1].model_dump()}]),
        claim_tag("pooled", uses=[{"resource": estate.resources[2].model_dump()}]),
        claim_tag("app", claim="azp", everywhere=True),
    )
    model, mcp, pool = await estate.snapshots()
    reached = [
        {tag.key: (tag.cost_center_codes, tag.pool_model_ids) for tag in snapshot.tags}
        for snapshot in (model, mcp, pool)
    ]
    shared = {"app": ([], []), "department": (["res"], [])}
    assert reached == [
        {**shared, "project": ([], [])},
        {**shared, "tool": ([], [])},
        # A pool serves several models, so its policy checks which one was called.
        {**shared, "pooled": ([], ["pool-model"])},
    ]
    for fragment in await estate.fragments():
        assert fragment.count('name="mosaic-tags"') == 2


async def test_a_failed_apply_keeps_every_grant_when_only_a_tag_changed(estate: Estate) -> None:
    """Recovery turns off only the grants a plan ends. A tag must never cost anyone access."""

    await save(estate, claim_tag(everywhere=True))
    publication = await estate.service.get_publication(ACTOR, estate.publication_id)
    [target, _, _] = await estate.snapshots()
    recovered = safe_access_snapshot(publication, target)
    assert target.tags and recovered.tags == []
    assert publication.applied_access is not None
    assert [(grant.entitlement_id, grant.enabled) for grant in recovered.grants] == [
        (grant.entitlement_id, grant.enabled) for grant in publication.applied_access.grants
    ]
    assert any(grant.enabled for grant in recovered.grants)


async def test_the_apply_review_names_the_claim_and_says_when_it_is_personal(
    estate: Estate,
) -> None:
    await save(
        estate,
        claim_tag("who", claim="upn", everywhere=True),
        personal_claims_allowed=True,
    )
    publication = await estate.service.get_publication(ACTOR, estate.publication_id)
    [target, _, _] = await estate.snapshots()
    [field] = [
        field for field in review_snapshot(publication, target).fields if field.key == "tags/who"
    ]
    assert field.category == "Telemetry"
    assert "upn claim; which identifies a person" in field.value


async def test_saving_is_audited_and_never_overwrites_another_save(estate: Estate) -> None:
    stale = (await service(estate).get(ACTOR)).revision
    await save(estate, claim_tag())
    with pytest.raises(ConflictError) as refused:
        await service(estate).save(ACTOR, TagSettingsUpdate(revision=stale))
    assert refused.value.details["reason"] == "tagsChanged"
    await save(estate, claim_tag(), static_tag(), personal_claims_allowed=True)
    events = [
        item
        for item in estate.cost_center_records.audit_events.values()
        if item.action == "tags.updated"
    ]
    assert [sorted(item.details["tags"]) for item in events] == [["department"], ["program"]]
    assert events[1].details["personal_claims_allowed"] == {"from": False, "to": True}
    assert events[1].details["tags"]["program"]["from"] is None


async def test_a_place_that_is_gone_is_refused_when_saved_and_left_out_when_read(
    estate: Estate,
) -> None:
    for gone in (
        {"cost_center_id": "costCenter-gone"},
        on("modelApi", "gone"),
        on("mcpServer", "gone"),
        # The model exists, in another pool.
        on("poolModel", "pool-model", scope_id="pool-gone"),
    ):
        with pytest.raises(ValidationError) as refused:
            await save(estate, claim_tag(uses=[gone]))
        assert refused.value.details["reason"] == "unknownPlace"
    await save(estate, static_tag(uses=[{"cost_center_id": CENTER, "value": "apollo"}]))
    center = await estate.cost_center_records.get_cost_center(TENANT, CENTER)
    assert center is not None
    await estate.cost_center_records.delete_cost_center(center, audit())
    view = await service(estate).get(ACTOR)
    assert view.definitions[0].uses == []


async def test_tags_together_may_only_take_so_much_of_a_policy(estate: Estate) -> None:
    crowded = [
        claim_tag(
            f"t{index}",
            everywhere=True,
            values=[{"match": f"{n}-" + "x" * 60, "value": f"v{n}"} for n in range(50)],
        )
        for index in range(8)
    ]
    with pytest.raises(ValidationError) as refused:
        await save(estate, *crowded)
    assert refused.value.details["reason"] == "tagsTooLarge"


def test_nothing_applies_without_rules_grants_or_tokens() -> None:
    rules, grants = TagRules(definitions=[claim_tag(everywhere=True)]), [_grant(1)]
    assert [tag.key for tag in applied_tags(rules, grants, tokens=True)] == ["department"]
    assert applied_tags(None, grants, tokens=True) == []
    assert applied_tags(rules, [], tokens=True) == []
    off = [grant.model_copy(update={"enabled": False}) for grant in grants]
    assert applied_tags(rules, off, tokens=True) == []
    # A publication that only takes keys has no claims, so its policy doesn't change for a tag.
    assert applied_tags(rules, grants, tokens=False) == []


@pytest.mark.parametrize("backend", ["memory", "cosmos"])
async def test_tags_are_one_conditional_document_with_its_audit_event(backend: str) -> None:
    cosmos = Cosmos()
    repository: CostCenterRepository = (
        InMemoryCostCenterRepository()
        if backend == "memory"
        else CosmosCostCenterRepository(cast(CosmosClient, cosmos), "db", "desired", "audit")
    )
    assert await repository.get_tag_settings(TENANT) is None
    first = default_tag_settings(TENANT)
    await repository.save_tag_settings(first, audit())
    with pytest.raises(ConflictError):
        await repository.save_tag_settings(first, audit())
    read = await repository.get_tag_settings(TENANT)
    assert read is not None and read.etag
    changed = read.model_copy(
        update={"definitions": [TagDefinition.model_validate(claim_tag())]}
    )
    await repository.save_tag_settings(changed, audit())
    with pytest.raises(ConflictError):
        await repository.save_tag_settings(changed, audit())
    stored = await repository.get_tag_settings(TENANT)
    assert stored is not None and stored.definitions == changed.definitions
    # Nothing an older release reads has changed: tags are a document of their own.
    assert await repository.get_settings(TENANT) is None


# -- the routes ----------------------------------------------------------------------------------


@pytest.fixture
def client() -> Any:
    settings = Settings(
        _env_file=None,
        environment="test",
        auth_mode="local",
        repository_backend="memory",
        tenant_id=TENANT,
    )
    with TestClient(create_app(settings)) as value:
        yield value


def test_the_routes_round_trip_preview_and_refuse(client: TestClient) -> None:
    route = "/api/v1/tags"
    unset = ok(client.get(route))
    body = {"revision": unset["revision"], "definitions": [claim_tag(maxLength=8)]}
    saved = ok(client.put(route, json=body))
    assert saved["definitions"][0]["claim"] == "department"
    assert ok(client.get(route)) == saved
    # What's read can be sent straight back, with the revision it was read at.
    again = {"revision": saved["revision"], "definitions": saved["definitions"]}
    assert ok(client.put(route, json=again))["revision"] != saved["revision"]
    assert client.put(route, json=body).status_code == 409

    preview = {"definition": saved["definitions"][0], "text": "Human Resources"}
    assert ok(client.post(f"{route}/preview", json=preview)) == {
        "value": "human-re",
        "personal": False,
    }
    # Trying a personal claim is allowed, so the console can warn before anything is saved.
    who = {"definition": claim_tag("who", claim="upn"), "text": "megan@contoso.com"}
    assert ok(client.post(f"{route}/preview", json=who))["personal"] is True
    static = client.post(f"{route}/preview", json={"definition": static_tag(), "text": "x"})
    assert static.status_code == 422

    for claim in ("oid", "sub", "groups", "roles", "scp", "wids", "upn"):
        refused = client.put(
            route,
            json={"revision": saved["revision"], "definitions": [claim_tag("x", claim=claim)]},
        )
        assert refused.status_code == 422, claim
