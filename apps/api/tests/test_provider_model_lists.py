"""Reading the Anthropic API's and the OpenAI API's model lists with an endpoint's own key.

The provider is always a fake transport, and its models are invented. No test sends a request to a
real one.
"""

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import timedelta
from typing import Any, cast, get_args
from unittest.mock import MagicMock
from uuid import uuid4

import httpx
import pytest
from azure.cosmos import exceptions
from azure.cosmos.aio import CosmosClient
from fastapi.testclient import TestClient
from key_vault_double import SECRET_URI, FakeKeyStore
from mosaic_api.domain import (
    AuditEvent,
    DeclaredDeployment,
    DeclaredDeploymentCreate,
    ModelEndpoint,
    ModelEndpointUpdate,
    ModelProvider,
    utc_now,
)
from mosaic_api.errors import (
    ConflictError,
    DomainError,
    NotFoundError,
    UpstreamAuthorizationError,
    UpstreamError,
    ValidationError,
)
from mosaic_api.integrations.anthropic_key_check import ANTHROPIC_MODEL_LIST
from mosaic_api.integrations.openai_key_check import OPENAI_MODEL_LIST
from mosaic_api.integrations.provider_list_source import (
    MODEL_LISTS,
    ProviderKey,
    ProviderListSource,
)
from mosaic_api.integrations.provider_model_list import (
    MAX_PAGE_BYTES,
    MAX_PAGES,
    ListedModel,
    ModelListReader,
    ProviderModelList,
)
from mosaic_api.model_lifecycle import (
    LIFECYCLE_ENTITY_TYPES,
    DeletedLists,
    DiscoveryRun,
    LifecycleRecord,
    ProposalContextUpdate,
    ProposalList,
)
from mosaic_api.model_onboarding import ONBOARDING_SYSTEM_ACTOR, WATCHED_PATHS
from mosaic_api.repositories import (
    InMemoryCostCenterRepository,
    InMemoryDirectoryRepository,
    InMemoryEnvironmentRepository,
    InMemoryMcpEndpointRepository,
)
from mosaic_api.repositories.cosmos_endpoints import CosmosModelEndpointRepository
from mosaic_api.services import model_access, model_endpoints, model_lifecycle
from mosaic_api.services.directory import Actor
from mosaic_api.services.model_endpoints import PROVIDER_KEY_CHECKS
from mosaic_api.services.model_lifecycle import ModelLifecycleService
from pydantic import ValidationError as SchemaError
from structlog.testing import capture_logs
from test_anthropic_api import ADMIN_KEY, _overrides
from test_key_endpoints import ACTOR, KEY, KeyWorld
from test_openai_api import EUROPE, _create

NEVER_KEPT = "contoso-private-organization"
SYSTEM = Actor(object_id=ONBOARDING_SYSTEM_ACTOR, tenant_id=ACTOR.tenant_id)


def claude(model_id: str, **changes: Any) -> dict[str, Any]:
    """One entry as Anthropic documents it, with invented values and facts MOSAIC doesn't keep."""

    return {
        "type": "model",
        "id": model_id,
        "display_name": f"Name of {model_id}",
        "created_at": "2026-03-01T00:00:00Z",
        "lifecycle": "active",
        "deprecated_at": None,
        "retires_at": None,
        "max_tokens": 64000,
        "capabilities": {"batch": {"supported": True}, "note": NEVER_KEPT},
        **changes,
    }


def gpt(model_id: str, **changes: Any) -> dict[str, Any]:
    return {
        "id": model_id,
        "object": "model",
        "created": 1772323200,
        "owned_by": NEVER_KEPT,
        "shutdown_date": None,
        **changes,
    }


class FakeLists:
    """A provider that serves one list in pages, and records what it was sent."""

    def __init__(self, *entries: dict[str, Any]) -> None:
        self.entries = list(entries)
        self.page_size = 100
        self.status = 200
        self.error: Exception | None = None
        self.raw: bytes | None = None
        self.requests: list[httpx.Request] = []
        self.reader = ModelListReader(
            httpx.AsyncClient(transport=httpx.MockTransport(self.handle))
        )

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        headers = {"anthropic-organization-id": NEVER_KEPT, "x-echo": KEY}
        if self.status != 200:
            # A body and a redirect that repeat the key, which must go no further.
            headers["location"] = f"https://evil.example/{KEY}"
            return httpx.Response(self.status, headers=headers, json={"error": KEY})
        if self.raw is not None:
            return httpx.Response(200, headers=headers, content=self.raw)
        query = request.url.params
        after = query.get("after_id") or query.get("after")
        ids = [item.get("id") for item in self.entries]
        start = ids.index(after) + 1 if after else 0
        page = self.entries[start : start + self.page_size]
        return httpx.Response(
            200,
            headers=headers,
            json={
                "data": page,
                "has_more": start + self.page_size < len(self.entries),
                "last_id": page[-1].get("id") if page else None,
            },
        )


class ListWorld:
    """MOSAIC with keyed endpoints, a Key Vault double and one fake provider."""

    def __init__(self) -> None:
        self.keys = KeyWorld(key_store=FakeKeyStore())
        self.provider = FakeLists(claude("claude-one"), claude("claude-two"))
        self.repository = self.keys.endpoint_repository
        self.lifecycle = ModelLifecycleService(
            self.repository,
            gateways=self.keys.gateway_repository,
            environments=InMemoryEnvironmentRepository(
                self.keys.gateway_repository, self.repository, InMemoryMcpEndpointRepository()
            ),
            cost_centers=InMemoryCostCenterRepository(InMemoryDirectoryRepository()),
            sources=[
                ProviderListSource(
                    self.provider.reader.read,
                    self.keys.service.provider_key,
                    self.keys.service.provider_secret,
                    self.repository.get_endpoint,
                )
            ],
        )

    async def anthropic(self, *, on: bool = True) -> ModelEndpoint:
        endpoint = await self.keys.register(**_overrides())
        return await self.turn(endpoint, on=True) if on else endpoint

    async def openai(self) -> ModelEndpoint:
        return await self.turn(await self.keys.service.register(ACTOR, _create()), on=True)

    async def turn(self, endpoint: ModelEndpoint, *, on: bool) -> ModelEndpoint:
        return await self.keys.service.update(
            ACTOR, endpoint.id, ModelEndpointUpdate(read_model_list=on)
        )

    async def read(self, endpoint: ModelEndpoint, actor: Actor = ACTOR) -> DiscoveryRun:
        return await self.lifecycle.discover(actor, endpoint.id, uuid4())

    async def listed(self, endpoint: ModelEndpoint) -> ProposalList:
        return await self.lifecycle.list_proposals(ACTOR, endpoint.id)

    def declare(self, endpoint: ModelEndpoint, *model_ids: str) -> None:
        stored = self.repository.endpoints[endpoint.id]
        shape = stored.declared_deployments[0].api_shape if stored.declared_deployments else None
        self.repository.endpoints[endpoint.id] = stored.model_copy(
            update={
                "declared_deployments": [
                    DeclaredDeployment(
                        deployment_name=item,
                        model_name=item,
                        api_shape=shape or "anthropicMessages",  # type: ignore[arg-type]
                    )
                    for item in model_ids
                ]
            }
        )

    def everything_saved(self) -> str:
        """All records and audit entries as text, to search for what must not be there."""

        return json.dumps(
            [
                item.model_dump(mode="json")
                for item in (
                    *self.repository._lifecycle.values(),
                    *self.repository.endpoints.values(),
                    *self.repository.audit_events.values(),
                )
            ]
        )


@pytest.fixture
def world() -> ListWorld:
    return ListWorld()


async def always() -> None:
    return None


# -- what is sent, and what is kept ----------------------------------------------------------------


async def test_sends_the_check_key_request_and_keeps_only_the_named_fields(
    world: ListWorld,
) -> None:
    world.provider.entries = [
        claude(
            "claude-one",
            lifecycle="deprecated",
            deprecated_at="2026-10-01T00:00:00Z",
            retires_at="2027-02-14T00:00:00Z",
        )
    ]
    endpoint = await world.anthropic()
    with capture_logs() as logs:
        run = await world.read(endpoint)
    assert run.status == "complete", run.findings

    [request] = world.provider.requests
    assert (request.method, request.url.host, request.url.path) == (
        "GET", "api.anthropic.com", "/v1/models",
    )
    assert request.headers["x-api-key"] == KEY
    assert request.content == b""
    [item] = [row for row in (await world.listed(endpoint)).items if row.listed]
    assert (item.model.model_name, item.display_name) == ("claude-one", "Name of claude-one")
    assert item.lifecycle_status == "deprecated"
    assert [str(day) for day in (item.released_on, item.deprecated_on, item.retires_on)] == [
        "2026-03-01", "2026-10-01", "2027-02-14",
    ]
    saved = world.everything_saved()
    for unwanted in (NEVER_KEPT, KEY, "max_tokens", "64000"):
        assert unwanted not in saved
        assert unwanted not in json.dumps(logs)


async def test_openai_is_read_at_the_endpoints_own_region(world: ListWorld) -> None:
    world.provider.entries = [gpt("gpt-one", shutdown_date="2027-06-30"), gpt("gpt-two")]
    endpoint = await world.openai()
    assert (await world.read(endpoint)).status == "complete"
    [request] = world.provider.requests
    assert f"https://{request.url.host}" == EUROPE
    assert request.headers["authorization"] == f"Bearer {KEY}"
    rows = {row.model.model_name: row for row in (await world.listed(endpoint)).items}
    assert str(rows["gpt-one"].retires_on) == "2027-06-30"
    assert rows["gpt-two"].retires_on is None
    # OpenAI's list has no name or status, so none is made up.
    assert (rows["gpt-one"].display_name, rows["gpt-one"].lifecycle_status) == (None, None)
    assert NEVER_KEPT not in world.everything_saved()


async def test_every_page_is_read(world: ListWorld) -> None:
    world.provider.entries = [claude(f"claude-{index}") for index in range(5)]
    world.provider.page_size = 2
    endpoint = await world.anthropic()
    assert (await world.read(endpoint)).status == "complete"
    assert [item.url.params.get("after_id") for item in world.provider.requests] == [
        None, "claude-1", "claude-3",
    ]
    assert len([row for row in (await world.listed(endpoint)).items if row.listed]) == 5


async def test_openai_may_leave_out_whether_there_is_more(world: ListWorld) -> None:
    world.provider.raw = json.dumps({"object": "list", "data": [gpt("gpt-one")]}).encode()
    endpoint = await world.openai()
    assert (await world.read(endpoint)).status == "complete"


ODD_IDS = [
    "x" * 64, "x" * 65, "x" * 120, "x" * 121, "a/b", "a//b", "ft:gpt:org::id", " spaced",
    "has a space", "-dash", "",
]


@pytest.mark.parametrize("model_id", ODD_IDS)
@pytest.mark.parametrize("provider", ["anthropic", "openAi"])
async def test_an_id_is_shown_only_if_it_can_be_declared(
    world: ListWorld, provider: str, model_id: str
) -> None:
    """What is offered matches what declaring that exact ID on that endpoint does."""

    endpoint = await (world.anthropic() if provider == "anthropic" else world.openai())
    entry = claude if provider == "anthropic" else gpt
    world.provider.entries = [entry("known"), entry(model_id)]
    listing = MODEL_LISTS[ModelProvider(provider)]
    try:
        declared = await world.keys.service.declare_deployment(
            ACTOR,
            endpoint.id,
            DeclaredDeploymentCreate(
                deployment_name=model_id, model_name=model_id, api_shape=listing.api_shape
            ),
        )
        accepted = declared.declared(model_id) is not None
    except (DomainError, ValueError):
        accepted = False
    run = await world.read(endpoint)
    if not model_id:
        assert run.status == "partial" and not accepted
        return
    listed = {row.model.model_name for row in (await world.listed(endpoint)).items if row.listed}
    assert (model_id in listed) == accepted
    left_out = "1 listed model has an ID MOSAIC can't use, so it isn't shown."
    assert (left_out in run.findings) != accepted


def test_an_unknown_release_date_stays_unknown() -> None:
    entry = claude("claude-one", created_at="1970-01-01T00:00:00Z")
    assert ANTHROPIC_MODEL_LIST.parse("claude-one", entry).released_on is None
    # Older answers may have none of the newer fields.
    assert ANTHROPIC_MODEL_LIST.parse("claude-one", {}) == ListedModel("claude-one")


# -- the key ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("status", [302, 400, 401, 403, 404, 429, 500])
async def test_a_refused_read_says_nothing_of_the_key(world: ListWorld, status: int) -> None:
    world.provider.status = status
    endpoint = await world.anthropic()
    with capture_logs() as logs:
        run = await world.read(endpoint)
    assert run.status == "failed"
    [finding] = run.findings
    assert f"(HTTP {status})" in finding
    # A redirect isn't followed.
    assert len(world.provider.requests) == 1
    assert_key_is_nowhere(world, finding, logs)


@pytest.mark.parametrize(
    "error",
    [
        httpx.ConnectError(f"could not send x-api-key: {KEY}"),
        httpx.ReadTimeout(f"timed out with {KEY}"),
        httpx.LocalProtocolError(f"Illegal header value b'{KEY}'"),
    ],
)
async def test_a_transport_error_that_quotes_the_key_goes_no_further(
    world: ListWorld, error: Exception
) -> None:
    world.provider.error = error
    endpoint = await world.anthropic()
    with capture_logs() as logs:
        run = await world.read(endpoint)
    assert run.status == "failed"
    assert_key_is_nowhere(world, run.findings[0], logs)
    # Nothing that reports the error later can reach the one that quotes the key.
    with pytest.raises(DomainError) as raised:
        await world.provider.reader.read(
            ANTHROPIC_MODEL_LIST, "https://api.anthropic.com", KEY, always
        )
    assert raised.value.__cause__ is None and raised.value.__suppress_context__


def assert_key_is_nowhere(world: ListWorld, message: str, logs: Any) -> None:
    # Any stretch of it, not only the whole key.
    pieces = {KEY[index : index + 8] for index in range(len(KEY) - 7)}
    for place in (message, json.dumps(logs, default=str), world.everything_saved()):
        assert not [piece for piece in pieces if piece in place]


@pytest.mark.parametrize("stored", [ADMIN_KEY, "has a space", "", "line\nbreak"])
async def test_a_value_that_isnt_a_usable_key_is_never_sent(
    world: ListWorld, stored: str
) -> None:
    endpoint = await world.anthropic()
    world.keys.key_store = None
    world.keys.secret_value = stored
    run = await world.read(endpoint)
    assert run.status == "failed"
    assert world.provider.requests == []
    assert not stored or stored not in run.findings[0]


async def test_an_unreadable_vault_is_reported_without_a_request(world: ListWorld) -> None:
    endpoint = await world.anthropic()
    world.keys.secret_error = UpstreamAuthorizationError(f"denied for {KEY}")
    run = await world.read(endpoint)
    assert run.status == "failed"
    assert KEY not in run.findings[0]
    assert world.provider.requests == []


# -- where it goes ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "address",
    [
        "https://evil.example",
        "https://api.anthropic.com.evil.example",
        "https://api.anthropic.com:8443",
        "http://api.anthropic.com",
        "https://api.openai.com",
    ],
)
async def test_an_altered_address_is_refused_before_the_key_is_read(
    world: ListWorld, address: str
) -> None:
    endpoint = await world.anthropic()
    stored = world.repository.endpoints[endpoint.id]
    world.repository.endpoints[endpoint.id] = ModelEndpoint.model_validate(
        {**stored.model_dump(), "endpoint": address}
    )
    reads = len(world.keys.secret_reads)
    with pytest.raises(ValidationError, match="isn't one MOSAIC sends a key"):
        await world.read(endpoint)
    assert world.provider.requests == []
    assert len(world.keys.secret_reads) == reads
    # The reader refuses it too, whoever calls it.
    with pytest.raises(ValidationError, match="nothing was sent"):
        await world.provider.reader.read(ANTHROPIC_MODEL_LIST, address, KEY, always)
    assert world.provider.requests == []


def test_a_list_goes_only_where_check_key_goes() -> None:
    assert {provider: listing.check for provider, listing in MODEL_LISTS.items()} == {
        ModelProvider(provider): check for provider, check in PROVIDER_KEY_CHECKS.items()
    }


# -- the switch ------------------------------------------------------------------------------------


async def test_reading_is_off_until_an_administrator_turns_it_on(world: ListWorld) -> None:
    endpoint = await world.anthropic(on=False)
    assert endpoint.model_list is None and not endpoint.reads_model_list()
    reads = len(world.keys.secret_reads)
    with pytest.raises(ConflictError, match="turned off"):
        await world.read(endpoint)
    assert world.provider.requests == [] and len(world.keys.secret_reads) == reads
    assert (await world.listed(endpoint)).latest_attempt is None


async def test_a_record_from_before_the_switch_reads_as_off(world: ListWorld) -> None:
    endpoint = await world.anthropic(on=False)
    stored = endpoint.model_dump(mode="json", by_alias=True)
    assert "modelList" not in stored
    assert not ModelEndpoint.model_validate(stored).reads_model_list()


async def test_turning_it_on_and_off_records_who_and_when_and_sends_nothing(
    world: ListWorld,
) -> None:
    endpoint = await world.anthropic(on=False)

    def decisions() -> list[AuditEvent]:
        return [
            item for item in world.repository.audit_events.values()
            if item.action.startswith("modelEndpoint.modelListReading")
        ]

    on = await world.turn(endpoint, on=True)
    assert on.model_list is not None and on.reads_model_list()
    assert on.model_list.changed_by == ACTOR.object_id
    [event] = decisions()
    assert (event.action, event.actor_object_id, event.resource_id) == (
        "modelEndpoint.modelListReadingTurnedOn", ACTOR.object_id, endpoint.id,
    )
    # Asking for what already holds changes nothing, so it can't replace who decided.
    other = replace(ACTOR, object_id="someone-else")
    again = await world.keys.service.update(
        other, endpoint.id, ModelEndpointUpdate(read_model_list=True)
    )
    assert again.model_list == on.model_list and len(decisions()) == 1
    off = await world.turn(endpoint, on=False)
    assert not off.reads_model_list()
    assert decisions()[-1].action == "modelEndpoint.modelListReadingTurnedOff"
    assert world.provider.requests == []


async def test_a_check_that_was_already_running_cant_turn_it_back_on(world: ListWorld) -> None:
    seen_while_on = await world.anthropic()
    await world.turn(seen_while_on, on=False)
    recorded = await world.repository.record_endpoint_state(seen_while_on)
    assert recorded is not None and not recorded.reads_model_list()


def test_the_switch_is_changed_on_its_own() -> None:
    for body in ({"readModelList": None}, {"readModelList": True, "name": "New name"}):
        with pytest.raises(SchemaError):
            ModelEndpointUpdate.model_validate(body)


async def test_other_endpoints_have_no_switch(world: ListWorld) -> None:
    keyed = await world.keys.register()
    with pytest.raises(ValidationError, match="Only an Anthropic API or OpenAI API endpoint"):
        await world.turn(keyed, on=True)


CHANGES = ["off", "address", "anotherSecret", "newKey", "registeredAgain", "removed"]


async def make(world: ListWorld, endpoint: ModelEndpoint, change: str) -> None:
    """What an administrator can do to an endpoint, the way they do it."""

    if change == "off":
        await world.turn(endpoint, on=False)
    elif change == "removed":
        await world.keys.service.delete(ACTOR, endpoint.id)
    elif change == "registeredAgain":
        await world.keys.service.delete(ACTOR, endpoint.id)
        await world.anthropic()
    elif change == "anotherSecret":
        # The endpoint keeps the same credential reference, and this secret has the same value.
        before = world.repository.endpoints[endpoint.id].credential_reference_id
        await world.keys.service.update(
            ACTOR,
            endpoint.id,
            ModelEndpointUpdate.model_validate({"credential_secret_uri": f"{SECRET_URI}-other"}),
        )
        assert world.repository.endpoints[endpoint.id].credential_reference_id == before
    elif change == "newKey":
        world.keys.secret_value = "another-key-that-is-not-real"
    else:
        stored = world.repository.endpoints[endpoint.id]
        world.repository.endpoints[endpoint.id] = ModelEndpoint.model_validate(
            {**stored.model_dump(), "endpoint": "https://evil.example"}
        )


def model_rows(world: ListWorld) -> list[object]:
    return [
        item for item in world.repository._lifecycle.values()
        if item.entity_type == "modelDiscoveryRow"
    ]


@pytest.mark.parametrize("change", CHANGES)
@pytest.mark.parametrize("when", ["betweenPages", "afterTheLast"])
async def test_a_change_during_the_read_stops_it_and_saves_nothing(
    world: ListWorld, change: str, when: str
) -> None:
    world.provider.entries = [claude(f"claude-{index}") for index in range(2)]
    world.provider.page_size = 1 if when == "betweenPages" else 100
    endpoint = await world.anthropic()
    send = world.provider.reader._client.stream
    changed = False

    @asynccontextmanager
    async def then_change(*args: Any, **kwargs: Any) -> AsyncIterator[httpx.Response]:
        nonlocal changed
        async with send(*args, **kwargs) as response:
            yield response
        if not changed:
            changed = True
            await make(world, endpoint, change)

    world.provider.reader._client.stream = then_change  # type: ignore[method-assign]
    try:
        assert (await world.read(endpoint)).status == "failed"
    except DomainError:
        assert change in {"address", "registeredAgain", "removed"}
    assert changed and len(world.provider.requests) == 1
    assert model_rows(world) == []
    if change == "removed":
        assert world.repository._lifecycle == {}


# -- automation ------------------------------------------------------------------------------------


async def test_automation_is_refused_twice(world: ListWorld) -> None:
    endpoint = await world.anthropic()
    # The named list keeps the schedule, events and policies away from this source.
    path = world.lifecycle.path(endpoint)
    assert path is not None and path.source == "providerModelList"
    assert path not in WATCHED_PATHS
    # If someone named it there, the source would still refuse MOSAIC's own workers.
    reads = len(world.keys.secret_reads)
    for system in (SYSTEM, Actor(object_id="system:anything", tenant_id=ACTOR.tenant_id)):
        with pytest.raises(ValidationError, match="only when an administrator asks"):
            await world.read(endpoint, system)
        source = world.lifecycle._sources[0]
        with pytest.raises(ValidationError, match="only when an administrator asks"):
            await source.read(system, endpoint)
    assert world.provider.requests == [] and len(world.keys.secret_reads) == reads
    assert (await world.listed(endpoint)).latest_attempt is None


# -- partial reads ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        (b"not json", "wasn't a list"),
        (b"[]", "wasn't a list"),
        (b'{"data":' + b"[" * 200_000, "wasn't a list"),
        (b'{"data": {}}', "wasn't a list"),
        (b'{"data": [{"display_name": "No ID"}]}', "without an ID"),
        (b'{"data": [], "has_more": true}', "next page"),
        (b'{"data": [], "has_more": "yes", "last_id": "a"}', "whether it has more"),
        # Anthropic always says, so an answer that doesn't may have been cut short.
        (b'{"data": [{"id": "claude-one"}]}', "whether it has more"),
        (b'{"data": [{"id": "claude-one", "retires_at": "soon"}]}', "date"),
        (b" " * (MAX_PAGE_BYTES + 1), "larger"),
        # A page that always points at itself.
        (b'{"data": [], "has_more": true, "last_id": "a"}', "next page"),
    ],
    ids=[
        "notJson", "notAnObject", "tooDeep", "noList", "noId", "noCursor", "oddFlag", "noFlag",
        "badDate", "tooLarge", "loop",
    ],
)
async def test_a_partial_read_leaves_the_last_complete_one(
    world: ListWorld, raw: bytes, reason: str
) -> None:
    endpoint = await world.anthropic()
    complete = await world.read(endpoint)
    before = (await world.listed(endpoint)).items
    world.provider.raw = raw
    run = await world.read(endpoint)
    assert run.status == "partial"
    assert reason in run.findings[0]
    after = await world.listed(endpoint)
    assert after.last_complete is not None and after.last_complete.id == complete.id
    assert after.items == before and not after.evidence_current


async def test_a_list_that_never_ends_is_partial(world: ListWorld) -> None:
    world.provider.entries = [claude(f"claude-{index}") for index in range(MAX_PAGES + 1)]
    world.provider.page_size = 1
    endpoint = await world.anthropic()
    run = await world.read(endpoint)
    assert (run.status, len(world.provider.requests)) == ("partial", MAX_PAGES)


# -- beside what was declared ----------------------------------------------------------------------


async def test_listed_and_declared_models_are_told_apart(world: ListWorld) -> None:
    endpoint = await world.anthropic()
    world.declare(endpoint, "claude-one", "Claude-Two", "claude-alias")
    await world.read(endpoint)

    async def rows() -> dict[str, tuple[bool, bool]]:
        found = (await world.listed(endpoint)).items
        return {row.model.model_name: (row.listed, bool(row.deployments)) for row in found}

    assert await rows() == {
        "claude-one": (True, True),
        "claude-two": (True, False),
        # An ID matches only as it's written.
        "Claude-Two": (False, True),
        "claude-alias": (False, True),
    }
    # What is declared is shown as it is now, without another read.
    world.declare(endpoint, "claude-two")
    assert await rows() == {"claude-one": (True, False), "claude-two": (True, True)}
    assert len(world.provider.requests) == 1


async def test_a_read_changes_nothing_but_its_own_records(world: ListWorld) -> None:
    endpoint = await world.anthropic()
    before = world.repository.endpoints[endpoint.id].model_dump()
    world.provider.entries = []
    await world.read(endpoint)
    assert world.repository.endpoints[endpoint.id].model_dump() == before
    assert not world.keys.gateway_repository.publications


async def test_a_retirement_date_that_appears_is_a_change_that_stays_on(world: ListWorld) -> None:
    dated = claude("claude-two", retires_at="2027-01-30T00:00:00Z")
    world.provider.entries = [claude("claude-one"), dated]
    endpoint = await world.anthropic()
    await world.read(endpoint)
    world.provider.entries = [claude("claude-one", retires_at="2027-02-14T00:00:00Z"), dated]
    for _ in range(2):
        await world.read(endpoint)
        rows = {
            row.model.model_name: (row.change, row.retirement_added)
            for row in (await world.listed(endpoint)).items if row.listed
        }
        # The second had its date when MOSAIC first looked.
        assert rows == {"claude-one": ("changed", True), "claude-two": ("unchanged", False)}


# -- turning it off, and removing the endpoint -----------------------------------------------------


async def test_turning_it_off_keeps_the_last_list(world: ListWorld) -> None:
    endpoint = await world.anthropic()
    run = await world.read(endpoint)
    await world.turn(endpoint, on=False)
    listed = await world.listed(endpoint)
    assert listed.supported and listed.last_complete is not None
    assert listed.last_complete.catalog_observed_at == run.catalog_observed_at
    assert len([row for row in listed.items if row.listed]) == 2


async def test_removing_the_endpoint_deletes_what_was_read(world: ListWorld) -> None:
    endpoint, other = await world.anthropic(), await world.openai()
    await world.read(endpoint)
    world.provider.entries = [gpt("gpt-one")]
    await world.read(other)
    await world.keys.service.delete(ACTOR, endpoint.id)
    left = {item.endpoint_id for item in world.repository._lifecycle.values()}
    assert left == {other.id}


async def test_a_removal_says_how_much_it_deleted_and_not_what(world: ListWorld) -> None:
    endpoint = await world.anthropic()
    run = await world.read(endpoint)
    await world.read(endpoint)
    [row, *_] = (await world.listed(endpoint)).items
    detail = await world.lifecycle.get_proposal(ACTOR, endpoint.id, row.id)
    await world.lifecycle.save_context(
        ACTOR,
        endpoint.id,
        row.id,
        ProposalContextUpdate(
            evidence_run_id=detail.evidence.id,
            evidence_digest=detail.evidence_digest,
            expected_revision=0,
        ),
    )
    await world.keys.service.delete(ACTOR, endpoint.id)
    [event] = [
        item for item in world.repository.audit_events.values()
        if item.action == "modelEndpoint.removed"
    ]
    assert event.details == {"modelListReadsDeleted": 2, "onboardingDraftsDeleted": 1}
    assert "claude" not in event.model_dump_json().casefold()
    assert run.id not in event.model_dump_json()


async def test_if_the_lists_cant_be_deleted_the_endpoint_stays_and_can_be_removed_again(
    world: ListWorld,
) -> None:
    endpoint = await world.anthropic()
    await world.read(endpoint)
    delete = world.repository.delete_lifecycle

    async def interrupted(*_: Any) -> DeletedLists:
        # One record went before the store stopped answering.
        world.repository._lifecycle.pop(next(iter(world.repository._lifecycle)))
        raise UpstreamError("The store stopped answering")

    world.repository.delete_lifecycle = interrupted  # type: ignore[method-assign]
    with pytest.raises(UpstreamError):
        await world.keys.service.delete(ACTOR, endpoint.id)
    assert endpoint.id in world.repository.endpoints and world.repository._lifecycle
    assert "modelEndpoint.removed" not in {
        item.action for item in world.repository.audit_events.values()
    }
    world.repository.delete_lifecycle = delete  # type: ignore[method-assign]
    await world.keys.service.delete(ACTOR, endpoint.id)
    assert endpoint.id not in world.repository.endpoints and world.repository._lifecycle == {}


async def test_only_that_tenants_records_for_that_endpoint_are_deleted(world: ListWorld) -> None:
    endpoint = await world.anthropic()
    await world.read(endpoint)
    store = world.repository._lifecycle
    # The same endpoint ID in another tenant.
    elsewhere = {
        ("tenant-elsewhere", key[1]): record.model_copy(update={"tenant_id": "tenant-elsewhere"})
        for key, record in store.items()
    }
    store.update(elsewhere)
    assert (await world.repository.delete_lifecycle(ACTOR.tenant_id, endpoint.id)).reads == 1
    assert world.repository._lifecycle == elsewhere
    assert await world.repository.delete_lifecycle(ACTOR.tenant_id, endpoint.id) == (0, 0)


async def test_registering_it_again_starts_off_and_empty(world: ListWorld) -> None:
    endpoint = await world.anthropic()
    await world.read(endpoint)
    await world.keys.service.delete(ACTOR, endpoint.id)
    again = await world.anthropic(on=False)
    assert again.id == endpoint.id and not again.reads_model_list()
    listed = await world.listed(again)
    assert listed.latest_attempt is None and listed.items == []


async def the_list_in_place(world: ListWorld, endpoint: ModelEndpoint) -> tuple[str, list[str]]:
    listed = await world.listed(endpoint)
    assert listed.last_complete is not None
    return listed.last_complete.id, sorted(
        row.model.model_name for row in listed.items if row.listed
    )


@pytest.mark.parametrize("change", ["off", "anotherSecret", "newKey", "address"])
async def test_a_change_during_the_last_key_lookup_leaves_the_last_list(
    world: ListWorld, change: str
) -> None:
    """The lookup comes after the switch is checked, so only a check while saving can see it."""

    endpoint = await world.anthropic()
    await world.read(endpoint)
    before = await the_list_in_place(world, endpoint)
    world.provider.entries = [claude("claude-three")]
    source = world.lifecycle._sources[0]
    read_key = source._read_key  # type: ignore[attr-defined]
    lookups = 0

    async def change_at_the_last(current: ModelEndpoint) -> ProviderKey:
        nonlocal lookups
        lookups += 1
        key: ProviderKey = await read_key(current)
        if lookups == 3:
            # To start, before the one request, and now after its answer.
            assert len(world.provider.requests) == 2
            await make(world, endpoint, change)
        return key

    source._read_key = change_at_the_last  # type: ignore[attr-defined]
    try:
        assert (await world.read(endpoint)).status == "failed"
    except DomainError:
        assert change == "address"
    assert lookups >= 3
    if change == "address":
        world.repository.endpoints[endpoint.id] = endpoint
    assert await the_list_in_place(world, endpoint) == before


@pytest.mark.parametrize("change", ["off", "address", "anotherSecret"])
async def test_a_change_during_a_key_lookup_stops_the_request_after_it(
    world: ListWorld, change: str
) -> None:
    """The key isn't sent once reading is off, even if it was on when the lookup began."""

    endpoint = await world.anthropic()
    source = world.lifecycle._sources[0]
    read_key = source._read_key  # type: ignore[attr-defined]
    lookups = 0

    async def change_before_the_request(current: ModelEndpoint) -> ProviderKey:
        nonlocal lookups
        lookups += 1
        key: ProviderKey = await read_key(current)
        if lookups == 2:
            await make(world, endpoint, change)
        return key

    source._read_key = change_before_the_request  # type: ignore[attr-defined]
    try:
        assert (await world.read(endpoint)).status == "failed"
    except DomainError:
        assert change == "address"
    assert lookups == 2 and world.provider.requests == []


def lapse(world: ListWorld) -> None:
    """Let the lease that is held now run out, as it would under something that stalled."""

    leases = world.keys.gateway_repository.scope_leases
    [key] = [item for item in leases if item[1].startswith("modelList:")]
    leases[key] = (leases[key][0], utc_now() - timedelta(seconds=1))


async def during_the_check_while_saving(
    world: ListWorld, act: Callable[[], Awaitable[None]]
) -> None:
    """Act in the key lookup made while the models are being saved, which is the fourth."""

    source = world.lifecycle._sources[0]
    read_key = source._read_key  # type: ignore[attr-defined]
    lookups = 0

    async def then_act(current: ModelEndpoint) -> ProviderKey:
        nonlocal lookups
        lookups += 1
        if lookups == 4:
            await act()
        key: ProviderKey = await read_key(current)
        return key

    source._read_key = then_act  # type: ignore[attr-defined]


@pytest.mark.parametrize("stall", ["leaseLapses", "limitReached"])
async def test_a_check_that_stalls_while_saving_writes_nothing(
    world: ListWorld, stall: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    endpoint = await world.anthropic()
    await world.read(endpoint)
    before = await the_list_in_place(world, endpoint)
    rows = len(model_rows(world))
    world.provider.entries = [claude("claude-three")]

    if stall == "limitReached":
        monkeypatch.setattr(model_lifecycle, "LEASED_CHECK_SECONDS", 0.5)

    async def act() -> None:
        if stall == "leaseLapses":
            lapse(world)
        else:
            await asyncio.sleep(60)

    await during_the_check_while_saving(world, act)
    run = await world.read(endpoint)
    assert run.status == "failed"
    assert ("took too long" if stall == "leaseLapses" else "in time") in run.findings[0]
    assert len(model_rows(world)) == rows
    assert await the_list_in_place(world, endpoint) == before


async def test_a_write_that_stalls_is_given_up_before_its_lease_ends(
    world: ListWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    endpoint = await world.anthropic()
    monkeypatch.setattr(model_lifecycle, "LEASED_WRITE_SECONDS", 0.5)

    async def stalled(*_: Any) -> None:
        await asyncio.sleep(60)

    world.repository.save_lifecycle = stalled  # type: ignore[method-assign]
    with pytest.raises(UpstreamError, match="in time"):
        await world.read(endpoint)
    assert world.provider.requests == []


def test_a_started_read_waits_longer_than_a_lease_can_last() -> None:
    waits = range(1, model_access.OUTLAST_LEASE_ATTEMPTS)
    longest = sum(model_access.SCOPE_LEASE_BACKOFF_SECONDS * attempt for attempt in waits)
    assert longest > model_access.SCOPE_LEASE_SECONDS


def test_a_check_and_a_write_end_before_the_lease_can() -> None:
    limits = model_access.LEASED_CHECK_SECONDS + model_access.LEASED_WRITE_SECONDS
    assert limits < model_access.SCOPE_LEASE_SECONDS


@pytest.mark.parametrize("stall", ["leaseLapses", "limitReached"])
async def test_a_removal_that_stalls_keeps_the_endpoint_and_can_be_tried_again(
    world: ListWorld, stall: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without the lease, a read could save again before the endpoint went."""

    endpoint = await world.anthropic()
    await world.read(endpoint)
    delete = world.repository.delete_lifecycle
    calls = 0

    async def stall_under_the_lease(*args: Any) -> DeletedLists:
        nonlocal calls
        calls += 1
        if calls == 2:
            if stall == "leaseLapses":
                lapse(world)
            else:
                await asyncio.sleep(60)
        return await delete(*args)

    if stall == "limitReached":
        monkeypatch.setattr(model_endpoints, "LEASED_WRITE_SECONDS", 0.5)
    world.repository.delete_lifecycle = stall_under_the_lease  # type: ignore[method-assign]
    with pytest.raises(DomainError):
        await world.keys.service.delete(ACTOR, endpoint.id)
    assert endpoint.id in world.repository.endpoints
    await world.keys.service.delete(ACTOR, endpoint.id)
    assert endpoint.id not in world.repository.endpoints and world.repository._lifecycle == {}


@pytest.mark.parametrize("change", ["off", "anotherSecret", "newKey"])
@pytest.mark.parametrize("after_save", [2, 3])
async def test_a_change_while_saving_leaves_the_last_list(
    world: ListWorld, change: str, after_save: int
) -> None:
    """The second save is the first forty models, and the third is the rest."""

    endpoint = await world.anthropic()
    await world.read(endpoint)
    before = await the_list_in_place(world, endpoint)
    world.provider.entries = [claude(f"claude-later-{index}") for index in range(60)]
    save = world.lifecycle._save
    saves = 0

    async def then_change(*args: Any, **kwargs: Any) -> None:
        nonlocal saves
        await save(*args, **kwargs)
        saves += 1
        if saves == after_save:
            await make(world, endpoint, change)

    world.lifecycle._save = then_change  # type: ignore[method-assign]
    run = await world.read(endpoint)
    assert run.status == "failed" and len(run.findings) == 1
    assert await the_list_in_place(world, endpoint) == before
    latest = (await world.listed(endpoint)).latest_attempt
    assert latest is not None and (latest.id, latest.status) == (run.id, "failed")


@pytest.mark.parametrize("change", ["off", "anotherSecret", "storedKey"])
async def test_a_change_cant_overtake_a_save(world: ListWorld, change: str) -> None:
    """Between checking the switch, secret and key and saving, changing them waits."""

    endpoint = (
        await world.anthropic()
        if change != "storedKey"
        else await world.turn(
            await world.keys.register(
                **_overrides(credential_secret_uri=None, api_key=KEY)
            ),
            on=True,
        )
    )
    save = world.repository.save_lifecycle
    wanted: dict[str, dict[str, Any]] = {
        "off": {"read_model_list": False},
        "anotherSecret": {"credential_secret_uri": f"{SECRET_URI}-other"},
        "storedKey": {"api_key": "another-key-that-is-not-real"},
    }
    update = ModelEndpointUpdate.model_validate(wanted[change])
    refused = 0

    async def try_to_turn_off(records: Any, audit: Any = None) -> None:
        nonlocal refused
        with pytest.raises(ConflictError, match="being saved"):
            await world.keys.service.update(ACTOR, endpoint.id, update)
        refused += 1
        await save(records, audit)

    world.repository.save_lifecycle = try_to_turn_off  # type: ignore[method-assign]
    assert (await world.read(endpoint)).status == "complete"
    assert refused == 3
    # It works as soon as the read is saved, and that list stays.
    await world.keys.service.update(ACTOR, endpoint.id, update)
    assert (await the_list_in_place(world, endpoint))[1] == ["claude-one", "claude-two"]


@pytest.mark.parametrize("stall", ["leaseLapses", "limitReached"])
async def test_turning_it_off_that_stalls_says_so_and_changes_nothing(
    world: ListWorld, stall: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If it went on after losing the lease, a list could land after it returned."""

    endpoint = await world.anthropic()
    if stall == "leaseLapses":
        gateways = world.keys.gateway_repository
        acquire = gateways.acquire_scope_lease

        async def slowly(tenant_id: str, scope: str, owner: str, **kwargs: Any) -> None:
            await acquire(tenant_id, scope, owner, **kwargs)
            lapse(world)

        monkeypatch.setattr(gateways, "acquire_scope_lease", slowly)
    else:

        async def stalled(*_: Any) -> None:
            await asyncio.sleep(60)

        monkeypatch.setattr(model_endpoints, "LEASED_WRITE_SECONDS", 0.5)
        monkeypatch.setattr(world.repository, "save_endpoint", stalled)
    with pytest.raises(DomainError, match=r"too long|in time"):
        await world.turn(endpoint, on=False)
    assert world.repository.endpoints[endpoint.id].reads_model_list()


@pytest.mark.parametrize("save_number", [1, 2, 3])
async def test_a_removal_at_any_save_leaves_nothing_behind(
    world: ListWorld, save_number: int
) -> None:
    """The three saves are the read's own record, the models, and the finished read."""

    endpoint = await world.anthropic()
    save = world.lifecycle._save
    saves = 0

    async def remove_before(*args: Any, **kwargs: Any) -> None:
        nonlocal saves
        saves += 1
        if saves == save_number:
            await world.keys.service.delete(ACTOR, endpoint.id)
        await save(*args, **kwargs)

    world.lifecycle._save = remove_before  # type: ignore[method-assign]
    with pytest.raises(DomainError):
        await world.read(endpoint)
    assert world.repository._lifecycle == {}


async def test_a_read_that_starts_during_a_removal_leaves_nothing_behind(
    world: ListWorld,
) -> None:
    """The lists are deleted while the endpoint can still be read, so a new read can start then."""

    endpoint = await world.anthropic()
    await world.read(endpoint)
    delete = world.repository.delete_lifecycle
    outcomes: list[str] = []

    async def then_read(*args: Any) -> DeletedLists:
        deleted = await delete(*args)
        try:
            outcomes.append((await world.read(endpoint)).status)
        except DomainError as error:
            outcomes.append(type(error).__name__)
        return deleted

    world.repository.delete_lifecycle = then_read  # type: ignore[method-assign]
    await world.keys.service.delete(ACTOR, endpoint.id)
    # The first finished and was deleted. The second couldn't save while the endpoint was going.
    assert outcomes == ["complete", "ScopeBusyError"]
    assert endpoint.id not in world.repository.endpoints
    assert world.repository._lifecycle == {}
    [event] = [
        item for item in world.repository.audit_events.values()
        if item.action == "modelEndpoint.removed"
    ]
    assert event.details["modelListReadsDeleted"] == 2


@pytest.mark.parametrize("stalls", ["beforeTheLists", "findingTheLists", "deletingTheLists"])
async def test_a_removal_that_outlives_its_lease_spares_a_new_registration(
    world: ListWorld, stalls: str
) -> None:
    """Registering the endpoint again gives it the same ID, so only the registration tells."""

    endpoint = await world.anthropic()
    await world.read(endpoint)
    # The last step before the lists, the check made once they're found, or the first delete.
    owner, name, before = {
        "beforeTheLists": (world.keys.service, "_forget_pool_members", False),
        "findingTheLists": (world.keys.service, "_require_same_registration", True),
        "deletingTheLists": (world.repository, "delete_lifecycle", False),
    }[stalls]

    async def someone_else_finishes() -> None:
        again = await world.anthropic()
        assert again.id == endpoint.id
        assert (await world.read(again)).status == "complete"

    stall_once(world, endpoint, owner, name, someone_else_finishes, before=before)
    with pytest.raises(DomainError, match="registered again"):
        await world.keys.service.delete(ACTOR, endpoint.id)
    left = world.repository.endpoints[endpoint.id]
    assert left.reads_model_list()
    assert (await the_list_in_place(world, left))[1] == ["claude-one", "claude-two"]


def stall_once(
    world: ListWorld,
    endpoint: ModelEndpoint,
    owner: object,
    name: str,
    then: Callable[[], Awaitable[None]],
    *,
    before: bool = False,
) -> None:
    """Make one step of a removal outlast its lease, while someone else removes the endpoint."""

    step = getattr(owner, name)
    stalled = False

    async def slowly(*args: Any, **kwargs: Any) -> Any:
        nonlocal stalled
        result = None if before and not stalled else await step(*args, **kwargs)
        if not stalled:
            stalled = True
            world.keys.gateway_repository.scope_leases.clear()
            await world.keys.service.delete(ACTOR, endpoint.id)
            await then()
            if before:
                result = await step(*args, **kwargs)
        return result

    setattr(owner, name, slowly)


async def test_a_stalled_removal_never_deletes_a_new_registrations_key(world: ListWorld) -> None:
    """A deleted key can't be read again, so this one must not even be looked for by its ID."""

    async def register() -> ModelEndpoint:
        return await world.keys.register(**_overrides(credential_secret_uri=None, api_key=KEY))

    async def secret(endpoint: ModelEndpoint) -> str:
        found = await world.keys.service.provider_secret(endpoint)
        assert found is not None
        return found

    endpoint = await register()
    store = world.keys.key_store
    assert store is not None and endpoint.key_stored_by_mosaic
    old, new = await secret(endpoint), ""

    async def someone_else_finishes() -> None:
        nonlocal new
        again = await register()
        assert again.id == endpoint.id
        new = await secret(again)

    stall_once(world, endpoint, world.keys.service, "_lock_pools", someone_else_finishes)
    with pytest.raises(ConflictError, match="registered again"):
        await world.keys.service.delete(ACTOR, endpoint.id)
    assert new and new != old
    assert store.current(new) == KEY and store.current(old) is None
    # The other removal deleted the old one. This one stopped before it tried to delete any.
    assert [call for call, _ in store.calls].count("delete") == 1


async def test_the_key_deleted_is_the_one_the_removal_began_with(world: ListWorld) -> None:
    """Even if the check passed just before another registration, its key isn't the one deleted."""

    endpoint = await world.keys.register(**_overrides(credential_secret_uri=None, api_key=KEY))
    service, store = world.keys.service, world.keys.key_store
    assert store is not None
    old = await service.provider_secret(endpoint)
    find = service._key_secret

    async def another_registrations(*_: Any) -> Any:
        return store.new_secret("mosaic-apikey-another")

    delete = service._delete_stored_key

    async def after_the_ids_are_reused(*args: Any) -> None:
        service._key_secret = another_registrations  # type: ignore[method-assign]
        await delete(*args)
        service._key_secret = find  # type: ignore[method-assign]

    service._delete_stored_key = after_the_ids_are_reused  # type: ignore[method-assign]
    await service.delete(ACTOR, endpoint.id)
    assert old is not None and store.current(old) is None


@pytest.mark.parametrize("save_number", [2, 3])
async def test_a_read_that_never_gets_the_lease_is_ended_with_a_reason(
    world: ListWorld, save_number: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A holder can renew its lease, so no wait is always long enough."""

    endpoint = await world.anthropic()
    await world.read(endpoint)
    before = await the_list_in_place(world, endpoint)
    monkeypatch.setattr(model_lifecycle, "OUTLAST_LEASE_ATTEMPTS", 4)
    gateways, scope = world.keys.gateway_repository, model_access.model_list_scope(endpoint.id)
    save = world.lifecycle._save
    saves = 0

    async def renew() -> None:
        while True:
            await gateways.renew_scope_lease(
                ACTOR.tenant_id, scope, "someone-else", lease_seconds=60
            )
            await asyncio.sleep(0.05)

    holder: list[asyncio.Task[None]] = []

    async def held_by_another(*args: Any, **kwargs: Any) -> None:
        nonlocal saves
        saves += 1
        if saves == save_number:
            await gateways.acquire_scope_lease(
                ACTOR.tenant_id, scope, "someone-else", lease_seconds=60
            )
            holder.append(asyncio.create_task(renew()))
        await save(*args, **kwargs)

    world.lifecycle._save = held_by_another  # type: ignore[method-assign]
    run = await world.read(endpoint)
    assert run.status == "interrupted" and "for too long" in run.findings[0]
    assert run.completed_at is not None
    assert await the_list_in_place(world, endpoint) == before
    # Nothing is left running, so the next read can start as soon as the other change is done.
    holder[0].cancel()
    await gateways.release_scope_lease(ACTOR.tenant_id, scope, "someone-else")
    world.lifecycle._save = save  # type: ignore[method-assign]
    assert (await world.read(endpoint)).status == "complete"


async def test_a_read_that_waits_past_its_deadline_isnt_called_complete(world: ListWorld) -> None:
    endpoint = await world.anthropic()
    await world.read(endpoint)
    before = await the_list_in_place(world, endpoint)
    save = world.lifecycle._save
    saves = 0

    async def after_a_long_wait(*args: Any, **kwargs: Any) -> None:
        nonlocal saves
        saves += 1
        if saves == 3:
            late = utc_now() + timedelta(minutes=5, seconds=10)
            world.lifecycle._clock = lambda: late
        await save(*args, **kwargs)

    world.lifecycle._save = after_a_long_wait  # type: ignore[method-assign]
    run = await world.read(endpoint)
    assert run.status == "interrupted" and "timed out" in run.findings[0]
    assert run.completed_at is not None
    assert run.completed_at - run.started_at > timedelta(minutes=5)
    assert await the_list_in_place(world, endpoint) == before


@pytest.mark.parametrize("save_number", [2, 3])
async def test_a_read_waits_for_someone_elses_change_to_finish(
    world: ListWorld, save_number: int
) -> None:
    """Once a read has started, giving up would leave it running and block the next one."""

    endpoint = await world.anthropic()
    gateways = world.keys.gateway_repository
    save = world.lifecycle._save
    saves = 0
    others: list[asyncio.Task[None]] = []

    async def hold(scope: str) -> None:
        # Longer than an administrator's own change waits.
        await asyncio.sleep(1.5)
        await gateways.release_scope_lease(ACTOR.tenant_id, scope, "someone-else")

    async def held_by_another(*args: Any, **kwargs: Any) -> None:
        nonlocal saves
        saves += 1
        if saves == save_number:
            scope = model_access.model_list_scope(endpoint.id)
            await gateways.acquire_scope_lease(
                ACTOR.tenant_id, scope, "someone-else", lease_seconds=60
            )
            others.append(asyncio.create_task(hold(scope)))
        await save(*args, **kwargs)

    world.lifecycle._save = held_by_another  # type: ignore[method-assign]
    assert (await world.read(endpoint)).status == "complete"
    await asyncio.gather(*others)
    assert (await the_list_in_place(world, endpoint))[1] == ["claude-one", "claude-two"]


async def test_a_draft_saved_during_a_removal_isnt_left_behind(world: ListWorld) -> None:
    endpoint = await world.anthropic()
    await world.read(endpoint)
    [row, *_] = (await world.listed(endpoint)).items
    detail = await world.lifecycle.get_proposal(ACTOR, endpoint.id, row.id)
    save = world.lifecycle._save

    async def remove_before(*args: Any, **kwargs: Any) -> None:
        await world.keys.service.delete(ACTOR, endpoint.id)
        await save(*args, **kwargs)

    world.lifecycle._save = remove_before  # type: ignore[method-assign]
    with pytest.raises(NotFoundError):
        await world.lifecycle.save_context(
            ACTOR,
            endpoint.id,
            row.id,
            ProposalContextUpdate(
                evidence_run_id=detail.evidence.id,
                evidence_digest=detail.evidence_digest,
                expected_revision=0,
            ),
        )
    assert world.repository._lifecycle == {}


def test_a_key_isnt_shown_when_its_holder_is_printed() -> None:
    assert KEY not in repr(ProviderKey(SECRET_URI, KEY))


def test_each_provider_is_described_once() -> None:
    listings: list[ProviderModelList] = [ANTHROPIC_MODEL_LIST, OPENAI_MODEL_LIST]
    assert list(MODEL_LISTS.values()) == listings
    assert len({item.model_format for item in listings}) == 2


# -- through the app -------------------------------------------------------------------------------


def test_the_app_reads_lists_only_through_this_source(endpoint_client: TestClient) -> None:
    """The real wiring, so a list can't be reached any other way. Nothing here sends anything."""

    sources = endpoint_client.app.state.model_lifecycle_service._sources  # type: ignore[attr-defined]
    assert [source.kind for source in sources] == [
        "azureAccount", "providerModelList", "bedrockCatalog",
    ]


async def test_cosmos_deletes_every_discovery_record_of_one_endpoint() -> None:
    class Records:
        """The sync container, holding discovery records another API worker has just saved.

        With session consistency, a client sees another's latest records only once it has written to
        the same partition itself.
        """

        def __init__(self) -> None:
            self.caught_up = False
            self.items = {
                f"{kind}-{endpoint}": {"entityType": kind, "endpointId": endpoint}
                for kind in (*LIFECYCLE_ENTITY_TYPES, "modelEndpointSyncRun")
                for endpoint in ("one", "two")
            }

        async def query_items(
            self, *, query: str, parameters: list[dict[str, Any]], partition_key: str
        ) -> AsyncIterator[dict[str, str]]:
            if not self.caught_up:
                return
            values = {item["name"]: item["value"] for item in parameters}
            assert partition_key == values["@tenantId"] == "tenant"
            assert "c.endpointId = @id" in query and "@types" in query
            for record_id, item in list(self.items.items()):
                if item["endpointId"] == values["@id"] and item["entityType"] in values["@types"]:
                    yield {"id": record_id, "entityType": item["entityType"]}

        async def upsert_item(self, body: dict[str, Any]) -> None:
            assert body["tenantId"] == "tenant" and body["entityType"] not in LIFECYCLE_ENTITY_TYPES
            self.items[body["id"]] = body
            self.caught_up = True

        async def delete_item(self, *, item: str, partition_key: str) -> None:
            assert partition_key == "tenant"
            del self.items[item]
            if item.startswith("modelDiscoveryRun"):
                # Someone else deleted it first, which is as good.
                raise exceptions.CosmosResourceNotFoundError

    repository = CosmosModelEndpointRepository(
        cast(CosmosClient, MagicMock()), "db", "desired", "audit", "sync", "observed"
    )
    records = Records()
    repository._sync = records  # type: ignore[assignment]
    # The run was already gone, so it isn't counted.
    assert await repository.delete_lifecycle("tenant", "one") == DeletedLists(reads=0, drafts=1)
    assert await repository.delete_lifecycle("tenant", "one") == DeletedLists()

    async def registered_again() -> None:
        assert records.caught_up
        raise ConflictError("It's another registration now")

    before = dict(records.items)
    with pytest.raises(ConflictError):
        await repository.delete_lifecycle("tenant", "two", registered_again)
    assert {key for key in before if key not in records.items} == set()
    assert sorted(records.items) == sorted(
        [*(f"{kind}-two" for kind in LIFECYCLE_ENTITY_TYPES),
         "modelEndpointSyncRun-one", "modelEndpointSyncRun-two"]
    )


def test_every_saved_kind_of_record_is_one_that_removal_deletes() -> None:
    kinds = {
        record.model_fields["entity_type"].default for record in get_args(LifecycleRecord)
    }
    assert kinds == set(LIFECYCLE_ENTITY_TYPES)
