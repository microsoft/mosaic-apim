"""Reading Anthropic's figures with a sign-in of MOSAIC's own: its limits, storage and schedule.

Nothing here calls Anthropic or Microsoft Entra. ``Organization`` and ``Entra`` stand in for them.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import json
import logging
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from functools import partial
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
from azure.core.credentials import AccessToken
from azure.core.exceptions import ClientAuthenticationError, ServiceRequestError
from azure.cosmos.aio import CosmosClient
from fastapi.testclient import TestClient
from mosaic_api import main
from mosaic_api.billing_pricing import (
    AnthropicBillingConnectionCreate,
    AnthropicBillingConnectionUpdate,
    AnthropicBillingConnectionView,
    AnthropicBillingSignIn,
    BillingConnection,
    BillingRunTriggerRequest,
)
from mosaic_api.clouds import runs_in_government
from mosaic_api.config import AuthMode, Environment, RepositoryBackend, Settings
from mosaic_api.domain import AuditEvent, ModelEndpointUpdate, new_id, utc_now
from mosaic_api.errors import ConflictError, NotFoundError, UpstreamError, ValidationError
from mosaic_api.integrations import billing_anthropic, billing_anthropic_connection
from mosaic_api.integrations.anthropic import ANTHROPIC_LABEL
from mosaic_api.integrations.billing_anthropic import (
    LONGEST_WAIT_SECONDS,
    read_month,
    template_csv,
)
from mosaic_api.integrations.billing_anthropic_connection import (
    FETCH_SECONDS,
    GOVERNMENT_NOTICE,
    PERSON_WAIT_SECONDS,
    AnthropicBillingConnector,
)
from mosaic_api.main import create_app
from mosaic_api.repositories import InMemoryPricingRepository
from mosaic_api.repositories.cosmos_pricing import CosmosPricingRepository
from mosaic_api.services import anthropic_billing, anthropic_rules
from mosaic_api.services.anthropic_billing import FETCH_BUSY
from mosaic_api.services.anthropic_rules import RULE_SCOPE, billing_connections_with_rule
from mosaic_api.services.billing_scheduler import BillingPricingScheduler
from mosaic_api.services.pricing import PricingService
from pydantic import ValidationError as SchemaError
from structlog.testing import capture_logs
from test_anthropic_billing import MONTH, TOKEN, WORKSPACE, Reports
from test_anthropic_federation import AUDIENCE, ORGANIZATION, _create, _federation
from test_key_endpoints import ACTOR, KeyWorld
from test_model_access_repositories import Container, Cosmos

RULE, ENTRA_TOKEN = "fdrl_01Billing", "eyJ-fictional-entra-token"
SIGN_IN = AnthropicBillingSignIn(
    organization_id=ORGANIZATION, rule_id=RULE, workspace_id=WORKSPACE, entra_audience=AUDIENCE
)
SIGNED_IN = {
    "access_token": TOKEN, "token_type": "Bearer", "expires_in": 600, "scope": "org:admin"
}
PATH = "/api/v1/pricing/billing/anthropic-connections"
AZURES_OWN = (
    "https://management.azure.com",
    "https://vault.azure.net",
    "https://graph.microsoft.com",
    "api://AzureADTokenExchange",
    "api://AzureADTokenExchangeUSGov",
)


class Entra:
    """Gives the same token until told otherwise, as the managed identity endpoint does."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.error: Exception | None = None

    async def get_token(self, *scopes: str, **_: Any) -> AccessToken:
        self.asked.extend(scopes)
        if self.error is not None:
            raise self.error
        return AccessToken(ENTRA_TOKEN, 4102444800)


class Organization(Reports):
    """Anthropic: the sign-in, and the two reports of ``Reports``."""

    def __init__(self) -> None:
        super().__init__()
        self.sign_ins: list[httpx.Request] = []
        self.answers: list[httpx.Response] = []
        self.said: dict[str, Any] = dict(SIGNED_IN)
        # Set by a test that needs a fetch to stay unfinished.
        self.hold: asyncio.Event | None = None
        self.reached = asyncio.Event()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.reached.set()
        if self.hold is not None:
            await self.hold.wait()
        if request.method != "POST":
            return await super().handle_async_request(request)
        assert str(request.url) == "https://api.anthropic.com/v1/oauth/token"
        assert "authorization" not in request.headers
        self.sign_ins.append(request)
        return self.answers.pop(0) if self.answers else httpx.Response(200, json=self.said)


class World:
    """MOSAIC with one keyless-capable endpoint service, a billing service and its schedule."""

    def __init__(self, **limits: Any) -> None:
        self.now = datetime(2026, 12, 9, 5, 0, tzinfo=UTC)
        self.anthropic, self.entra = Organization(), Entra()
        self.anthropic.add(tokens={"output_tokens": 1_000_000}, cents={"output_tokens": "2000"})
        self.http = httpx.AsyncClient(transport=self.anthropic)
        self.repository = InMemoryPricingRepository()
        self.keys = KeyWorld()
        self.gateways = self.keys.gateway_repository
        self.connector = AnthropicBillingConnector(
            http=self.http, credential=cast(Any, self.entra), clock=self.clock, **limits
        )
        self.pricing = PricingService(
            self.repository,
            endpoint_repository=self.keys.endpoint_repository,
            gateway_repository=self.gateways,
            clock=self.clock,
            anthropic_billing=self.connector,
            scheduled_workers_always_on=True,
        )
        self.billing = self.pricing.anthropic_billing
        self.scheduler = BillingPricingScheduler(
            self.repository,
            self.gateways,
            self.pricing,
            tenant_id=ACTOR.tenant_id,
            scheduled_workers_always_on=True,
            clock=self.clock,
        )

    def clock(self) -> datetime:
        return self.now

    async def connect(self, name: str = "Claude", **changes: Any) -> AnthropicBillingConnectionView:
        return await self.billing.create(
            ACTOR,
            AnthropicBillingConnectionCreate.model_validate(
                {"name": name, "signIn": SIGN_IN.model_dump(by_alias=True), **changes}
            ),
        )

    async def fetch(self, connection_id: str, month: str | None = None) -> Any:
        return await self.pricing.start_billing_run(
            ACTOR, connection_id, BillingRunTriggerRequest(source_month=month)
        )

    async def read(
        self,
        sign_in: AnthropicBillingSignIn = SIGN_IN,
        month: str = MONTH,
        scheduled: bool = False,
    ) -> Any:
        """A fetch straight from the connector, whose rule nobody else took."""

        async def still_ours() -> None:
            return None

        return await self.connector.fetch(
            sign_in, month=month, scheduled=scheduled, before_signing_in_again=still_ours
        )

    async def runs(self) -> list[Any]:
        return await self.repository.list_billing_runs(ACTOR.tenant_id)


@pytest.fixture
def world() -> World:
    return World()


@pytest.fixture
def both_sides(world: World) -> World:
    look = partial(billing_connections_with_rule, world.repository)
    world.keys.service._billing_rule_users = look
    return world


@pytest.fixture
def time(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[float]]:
    """The connector's own clock, which a test moves by hand."""

    now = [0.0]
    monkeypatch.setattr(billing_anthropic_connection, "monotonic", lambda: now[0])
    yield now


def _refusal(status: int) -> httpx.Response:
    body = {"error": {"message": f"Authentication failed for {ENTRA_TOKEN} and {TOKEN}"}}
    return httpx.Response(status, json=body, headers={"request-id": "req_01Fictional"})


# -- the sign-in ----------------------------------------------------------------------------------


async def test_a_fetch_signs_in_once_and_asks_only_for_the_two_reports(world: World) -> None:
    step = await world.read()

    assert world.entra.asked == [f"{AUDIENCE}/.default"]
    assert [json.loads(request.content) for request in world.anthropic.sign_ins] == [
        {
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "federation_rule_id": RULE,
            "organization_id": ORGANIZATION,
            "workspace_id": WORKSPACE,
            "assertion": ENTRA_TOKEN,
        }
    ]
    assert [request.url.path for request in world.anthropic.asked] == [
        "/v1/organizations/analytics/usage",
        "/v1/organizations/analytics/cost",
    ]
    # The file is the one the export script writes, so everything after it is the same too.
    figures = await read_month(world.http, TOKEN, workspace_id=WORKSPACE, month=MONTH)
    assert (step.status, [part.content for part in step.parts]) == (
        "completed",
        [template_csv(figures).encode()],
    )
    assert step.warnings == []


@pytest.mark.parametrize("audience", AZURES_OWN)
async def test_no_token_for_azure_itself_is_ever_asked_for(world: World, audience: str) -> None:
    said = {**SIGN_IN.model_dump(by_alias=True), "entraAudience": audience}
    with pytest.raises(SchemaError):
        AnthropicBillingSignIn.model_validate(said)
    # A record that got past that, however it did.
    sign_in = SIGN_IN.model_copy(update={"entra_audience": audience})
    with pytest.raises(ValidationError):
        await world.read(sign_in)
    assert (world.entra.asked, world.anthropic.sign_ins, world.anthropic.asked) == ([], [], [])


@pytest.mark.parametrize(
    "change", [{"workspaceId": None}, {"workspaceId": "default"}, {"ruleId": "rule"}]
)
def test_the_sign_in_needs_every_id(change: dict[str, Any]) -> None:
    with pytest.raises(SchemaError):
        AnthropicBillingSignIn.model_validate({**SIGN_IN.model_dump(by_alias=True), **change})


@pytest.mark.parametrize("status", [302, 400, 401, 403, 429, 500])
async def test_a_refused_sign_in_is_not_repeated_or_quoted(world: World, status: int) -> None:
    world.anthropic.answers = [_refusal(status)]
    with pytest.raises(UpstreamError) as raised:
        await world.read()
    said = str(raised.value)
    assert f"Anthropic answered {status} when MOSAIC signed in." in said
    assert "Its request ID is req_01Fictional." in said
    assert ("jti_reused, Anthropic takes each Microsoft Entra token only once" in said) == (
        status == 401
    )
    assert "Authentication failed" not in said
    assert (len(world.anthropic.sign_ins), world.anthropic.asked) == (1, [])


@pytest.mark.parametrize(
    "number", [ENTRA_TOKEN, f"req_{TOKEN}", "req_1 and more", "req_" + "1" * 65]
)
@pytest.mark.parametrize("refused", ["answers", "first"])
async def test_only_a_request_id_is_repeated_as_one(
    world: World, refused: str, number: str
) -> None:
    setattr(world.anthropic, refused, [httpx.Response(403, headers={"request-id": number})])
    with pytest.raises(UpstreamError) as raised:
        await world.read()
    said = f"{raised.value} {raised.value.details}"
    assert "Anthropic answered 403" in said
    assert ("request ID" in said, number in said) == (False, False)


@pytest.mark.parametrize(
    "answer",
    [
        {**SIGNED_IN, "token_type": "mac"},
        {**SIGNED_IN, "token_type": None},
        {**SIGNED_IN, "access_token": ""},
        {**SIGNED_IN, "access_token": 7},
        {**SIGNED_IN, "access_token": f"{TOKEN} more"},
        [TOKEN],
        None,
    ],
)
async def test_only_a_bearer_token_is_used(world: World, answer: Any) -> None:
    world.anthropic.answers = [
        httpx.Response(200, json=answer) if answer else httpx.Response(200, text="<html>")
    ]
    with pytest.raises(UpstreamError, match="isn't in the form") as raised:
        await world.read()
    assert TOKEN not in f"{raised.value}{raised.value.details}"
    assert world.anthropic.asked == []


@pytest.mark.parametrize("lasts", [None, "600", True, -1, 1.5])
async def test_an_unknown_lifetime_is_said_and_not_guessed(world: World, lasts: Any) -> None:
    world.anthropic.said["expires_in"] = lasts
    result = await world.connector.check(SIGN_IN)
    assert (result.status, result.details["tokenLifetimeSeconds"]) == ("ready", None)
    assert result.message.endswith("Anthropic didn't say how long the token lasts.")


@pytest.mark.parametrize(
    ("scope", "shown"),
    [
        ("workspace:inference", "gives the scope workspace:inference."),
        # Not all of it is fit to show, and none of it is the one that's needed.
        ("workspace:inference foo:read-only", "gives the scope workspace:inference and 1 more."),
        (f"org:admins {TOKEN}", "gives the scope org:admins and 1 more."),
        (TOKEN, "doesn't give MOSAIC the scope it needs."),
    ],
)
async def test_a_rule_without_the_admin_scope_is_refused_before_the_reports(
    world: World, scope: str, shown: str
) -> None:
    world.anthropic.said["scope"] = scope
    with pytest.raises(UpstreamError, match="needs the org:admin scope") as raised:
        await world.read()
    assert shown in str(raised.value)
    assert TOKEN not in f"{raised.value}{raised.value.details}"
    assert world.anthropic.asked == []


async def test_scopes_not_fit_to_show_are_only_counted(world: World) -> None:
    connection = await world.connect()
    world.anthropic.said["scope"] = f"foo:read-only org:admin {TOKEN}"
    result = await world.billing.check(ACTOR, connection.id)
    assert (result.status, result.warnings) == ("ready", [])
    assert result.details["scope"] == "org:admin and 2 more"


@pytest.mark.parametrize("scope", [[], {}, False, 0, True, 7, ["org:admin"], {"org:admin": True}])
async def test_a_scope_that_is_not_text_is_not_an_answer(world: World, scope: Any) -> None:
    world.anthropic.said["scope"] = scope
    for ask in (world.read, partial(world.connector.check, SIGN_IN)):
        with pytest.raises(UpstreamError, match="isn't in the form"):
            await ask()
    assert world.anthropic.asked == []


@pytest.mark.parametrize("said", [{"scope": None}, {"scope": ""}, {}])
async def test_a_scope_anthropic_leaves_out_is_a_warning(
    world: World, said: dict[str, Any]
) -> None:
    del world.anthropic.said["scope"]
    world.anthropic.said |= said
    result = await world.connector.check(SIGN_IN)
    assert (result.status, result.details["scope"]) == ("ready", None)
    assert result.warnings == ["Anthropic didn't say which scope the token has."]


@pytest.mark.parametrize("token", ["admin", "org:admin"])
async def test_a_scope_that_cannot_be_shown_was_still_said(
    world: World, monkeypatch: pytest.MonkeyPatch, token: str
) -> None:
    # The one the reports take.
    monkeypatch.setattr("test_anthropic_billing.TOKEN", token)
    world.anthropic.said["access_token"] = token
    result = await world.connector.check(SIGN_IN)
    assert (result.status, result.details["scope"], result.warnings) == ("ready", None, [])


@pytest.mark.parametrize("others", [9, 10, 12])
async def test_a_long_list_of_scopes_keeps_the_one_that_counts(world: World, others: int) -> None:
    names = [f"scope_{letter}:read" for letter in "abcdefghijkl"[:others]]
    world.anthropic.said["scope"] = " ".join([*names, "org:admin"])
    result = await world.connector.check(SIGN_IN)
    cut = {9: "", 10: " and 1 more", 12: " and 3 more"}[others]
    assert result.status == "ready"
    assert result.details["scope"] == " ".join(["org:admin", *names[:9]]) + cut

    world.anthropic.said["scope"] = " ".join(names)
    with pytest.raises(UpstreamError) as raised:
        await world.read()
    cut = " and 2 more" if others == 12 else ""
    assert f"The rule gives the scope {' '.join(names[:10])}{cut}. " in str(raised.value)


@pytest.mark.parametrize("scope", ["private:key", "a_private:key_too"])
@pytest.mark.parametrize("ready", [False, True])
async def test_a_token_that_looks_like_a_scope_is_never_shown(
    world: World, monkeypatch: pytest.MonkeyPatch, scope: str, ready: bool
) -> None:
    connection = await world.connect()
    # The one the reports take.
    monkeypatch.setattr("test_anthropic_billing.TOKEN", "private:key")
    world.anthropic.said |= {
        "access_token": "private:key",
        "scope": f"{scope} foo:read {'org:admin' if ready else 'foo:read-only'}",
    }
    result = await world.billing.check(ACTOR, connection.id)
    assert result.status == ("ready" if ready else "failed")
    assert "foo:read" in f"{result.message} {result.details}"
    # What the check says is stored too, in the connection and in the audit record.
    stored = [
        await world.billing.get(ACTOR, connection.id), *world.repository.audit_events.values()
    ]
    assert "pricing.billingConnectionChecked" in str(stored)
    assert "private:key" not in f"{result!r} {stored!r}"


@pytest.mark.parametrize("scheduled", [False, True])
async def test_a_month_before_the_reports_start_costs_no_sign_in(
    world: World, scheduled: bool
) -> None:
    with pytest.raises(ValidationError, match="reports start in January 2026"):
        await world.read(month="2025-12", scheduled=scheduled)
    assert (world.entra.asked, world.anthropic.sign_ins) == ([], [])


@pytest.mark.parametrize("time_zone", ["Asia/Tokyo", "America/New_York"])
async def test_a_person_gets_the_month_that_is_complete_in_utc(
    world: World, time_zone: str
) -> None:
    connection = await world.connect(schedule={"enabled": False, "timeZone": time_zone})
    # Already January in Tokyo, and still December where Anthropic counts.
    world.now = datetime(2026, 12, 31, 15, 0, tzinfo=UTC)
    assert (await world.fetch(connection.id)).source_month == MONTH == "2026-11"
    with pytest.raises(ValidationError, match="2026-12 is not yet complete"):
        await world.fetch(connection.id, "2026-12")


@pytest.mark.parametrize(
    "error",
    [
        ClientAuthenticationError("AADSTS500011: tenant contoso"),
        ServiceRequestError("AADSTS500011: tenant contoso"),
    ],
)
async def test_entras_own_reason_is_not_repeated(world: World, error: Exception) -> None:
    world.entra.error = error
    with pytest.raises(UpstreamError, match="gave MOSAIC's API no token") as raised:
        await world.read()
    assert "AADSTS" not in f"{raised.value}{raised.value.details}"
    assert world.anthropic.sign_ins == []


# -- a token that runs out ------------------------------------------------------------------------


async def test_a_token_that_ran_out_is_replaced_once(
    world: World, time: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    refusals = 1

    async def answer(request: httpx.Request) -> httpx.Response:
        nonlocal refusals
        if request.method == "GET" and refusals:
            refusals -= 1
            time[0] += 600
            return _refusal(401)
        return await Organization.handle_async_request(world.anthropic, request)

    monkeypatch.setattr(world.anthropic, "handle_async_request", answer)
    step = await world.read()
    assert (step.status, len(world.anthropic.sign_ins)) == ("completed", 2)

    refusals = 5
    world.anthropic.sign_ins.clear()
    with pytest.raises(UpstreamError, match="stopped accepting the token twice"):
        await world.read()
    assert (len(world.anthropic.sign_ins), refusals) == (2, 3)


@pytest.mark.parametrize("scheduled", [False, True])
async def test_the_rule_is_looked_at_again_before_a_second_sign_in(
    world: World, time: list[float], monkeypatch: pytest.MonkeyPatch, scheduled: bool
) -> None:
    connection = await world.connect(schedule={"enabled": scheduled})

    async def answer(request: httpx.Request) -> httpx.Response:
        if request.method != "GET" or time[0]:
            return await Organization.handle_async_request(world.anthropic, request)
        # While it reads, gateways get the rule. Their own guard isn't connected here.
        await world.keys.service.register(ACTOR, _create(_federation(ruleId=RULE)))
        time[0] = 600
        return _refusal(401)

    monkeypatch.setattr(world.anthropic, "handle_async_request", answer)
    if scheduled:
        await world.scheduler.run_once()
        [run] = await world.runs()
        assert run.status == "failed"
        assert "sign in with this rule" in run.status_message
    else:
        with pytest.raises(ValidationError, match="sign in with this rule") as refused:
            await world.fetch(connection.id)
        assert refused.value.details["reason"] == "ruleInUse"
    assert len(world.anthropic.sign_ins) == 1


async def test_the_time_entra_takes_is_not_the_tokens(
    world: World, time: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    give = world.entra.get_token

    async def slowly(*scopes: str, **options: Any) -> AccessToken:
        time[0] += 600
        return await give(*scopes, **options)

    monkeypatch.setattr(world.entra, "get_token", slowly)
    world.anthropic.first = [_refusal(401)]
    # The token is seconds old, so another one would be refused as well.
    with pytest.raises(UpstreamError, match="It refused the token it had just given MOSAIC"):
        await world.read()
    assert len(world.anthropic.sign_ins) == 1


async def test_a_token_refused_before_its_time_is_not_replaced(
    world: World, time: list[float]
) -> None:
    world.anthropic.first = [_refusal(401)]
    time[0] = 599
    with pytest.raises(UpstreamError, match="It refused the token it had just given MOSAIC"):
        await world.read()
    assert len(world.anthropic.sign_ins) == 1


# -- a time limit, and one fetch at a time --------------------------------------------------------


def test_a_persons_fetch_ends_well_before_the_host_ends_the_request() -> None:
    assert FETCH_SECONDS <= 230 - 60
    assert PERSON_WAIT_SECONDS <= FETCH_SECONDS / 10


@pytest.mark.parametrize(
    ("scheduled", "longest"), [(False, PERSON_WAIT_SECONDS), (True, LONGEST_WAIT_SECONDS)]
)
async def test_a_wait_anthropic_asks_for_is_cut_short(
    world: World, monkeypatch: pytest.MonkeyPatch, scheduled: bool, longest: float
) -> None:
    waited: list[float] = []

    async def sleep(seconds: float) -> None:
        waited.append(seconds)

    monkeypatch.setattr(billing_anthropic, "asyncio", SimpleNamespace(sleep=sleep))
    world.anthropic.first = [httpx.Response(429, headers={"retry-after": "600"})] * 3
    await world.read(scheduled=scheduled)
    assert waited == [longest] * 3
    assert longest == (60 if scheduled else 15)


async def test_a_fetch_that_runs_out_of_time_leaves_nothing_behind() -> None:
    world = World(fetch_seconds=0.05)
    connection = await world.connect()
    world.anthropic.hold = asyncio.Event()
    async with asyncio.timeout(10):
        with pytest.raises(UpstreamError, match="so MOSAIC stopped and kept nothing"):
            await world.fetch(connection.id)
    assert await world.runs() == []
    # The connection is free again at once.
    world.anthropic.hold = None
    assert (await world.fetch(connection.id)).status == "readyForReview"


async def test_one_connection_fetches_once_at_a_time(world: World) -> None:
    connection = await world.connect(schedule={"enabled": True})
    other = await world.connect("Another", signIn={
        **SIGN_IN.model_dump(by_alias=True), "ruleId": "fdrl_01Another"
    })
    world.anthropic.hold = asyncio.Event()
    first = asyncio.create_task(world.fetch(connection.id))
    await world.anthropic.reached.wait()

    # A second one that isn't refused would wait with the first, so give it a moment only.
    async with asyncio.timeout(10):
        with pytest.raises(ConflictError) as raised:
            await world.fetch(connection.id)
        tick = await world.scheduler.run_once()
    assert raised.value.message == FETCH_BUSY
    assert (len(tick.lease_conflicts), tick.failed_run_ids) == (1, [])
    second = asyncio.create_task(world.fetch(other.id))
    world.anthropic.hold.set()
    assert {(await first).status, (await second).status} == {"readyForReview"}
    assert len(world.anthropic.sign_ins) == 2


# -- what is stored, shown and written down -------------------------------------------------------


async def test_neither_token_is_stored_logged_or_shown(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    connection = await world.connect(schedule={"enabled": True})
    seen: list[Any] = []
    with capture_logs() as logs:
        seen.append(await world.billing.check(ACTOR, connection.id))
        assert len((await world.scheduler.run_once()).completed_run_ids) == 1
        # Refused at the sign-in, and then at a report: by the schedule, a check and a person.
        for refused in ("answers", "first"):
            for scheduled in (True, False):
                setattr(world.anthropic, refused, [_refusal(403)])
                if scheduled:
                    run = await world.pricing.start_billing_run(
                        ACTOR,
                        connection.id,
                        BillingRunTriggerRequest(source_month=MONTH, force_rerun=True),
                        acquisition_kind="scheduled",
                    )
                    assert run.status == "failed"
                    continue
                with pytest.raises(UpstreamError) as raised:
                    await world.fetch(connection.id, MONTH)
                seen += [raised.value, raised.value.details, raised.getrepr(style="long")]
            setattr(world.anthropic, refused, [_refusal(403)])
            seen.append(await world.billing.check(ACTOR, connection.id))
    seen += [
        await world.billing.get(ACTOR, connection.id),
        vars(world.repository),
        vars(world.connector),
        logs,
        caplog.text,
        billing_anthropic_connection._SignedIn(TOKEN, True, "org:admin", 600, 0.0),
        billing_anthropic._caller(world.http, TOKEN, 1, None),
    ]
    everything = "\n".join(f"{item!r} {item}" for item in seen)
    assert "Anthropic answered 403 when MOSAIC signed in." in everything
    assert "Anthropic answered 403 to the usage report." in everything
    assert len(await world.runs()) == 3
    for secret in (ENTRA_TOKEN, TOKEN, "Authentication failed"):
        assert secret not in everything


async def test_a_check_is_kept_and_says_what_the_token_is(world: World) -> None:
    world.anthropic.said["expires_in"] = 86400
    connection = await world.connect()
    result = await world.billing.check(ACTOR, connection.id)
    assert result.message == (
        "Signed in to Anthropic and read both reports. The token lasts 24 hours."
    )
    assert result.details == {"scope": "org:admin", "tokenLifetimeSeconds": 86400}
    assert [warning.partition(".")[0] for warning in result.warnings] == [
        "Each token lasts 24 hours"
    ]
    saved = await world.billing.get(ACTOR, connection.id)
    assert (saved.status, saved.status_message, saved.checked_at) == (
        "ready", result.message, world.now
    )
    # One row of each report is enough to know that both can be read.
    assert [request.url.params["limit"] for request in world.anthropic.asked] == ["1", "1"]
    assert await world.runs() == []

    changed = await world.billing.update(
        ACTOR,
        connection.id,
        AnthropicBillingConnectionUpdate(
            sign_in=SIGN_IN.model_copy(update={"rule_id": "fdrl_01Newer"})
        ),
    )
    assert (changed.status, changed.status_message, changed.checked_at) == ("untested", None, None)


@pytest.mark.parametrize(
    "other", [{"workspaceId": "wrkspc_01Other"}, {"organizationId": ORGANIZATION[:-1] + "9"}]
)
async def test_a_connection_stays_with_its_workspace(world: World, other: dict[str, str]) -> None:
    connection = await world.connect()
    await world.fetch(connection.id)
    before = await world.billing.get(ACTOR, connection.id)

    async def change(sign_in: dict[str, str]) -> AnthropicBillingConnectionView:
        body = {"name": "New", "signIn": {**SIGN_IN.model_dump(by_alias=True), **sign_in}}
        update = AnthropicBillingConnectionUpdate.model_validate(body)
        return await world.billing.update(ACTOR, connection.id, update)

    with pytest.raises(ValidationError, match="Add a new connection for another one"):
        await change(other)
    assert await world.billing.get(ACTOR, connection.id) == before
    # How it signs in to the same workspace can change.
    changed = await change({"ruleId": "fdrl_01Newer", "entraAudience": "api://another"})
    assert (changed.name, changed.sign_in.rule_id, changed.sign_in.entra_audience) == (
        "New", "fdrl_01Newer", "api://another"
    )


async def test_in_azure_government_a_check_says_where_it_goes() -> None:
    world = World(in_government=True)
    connection = await world.connect()
    assert (await world.billing.check(ACTOR, connection.id)).warnings == [GOVERNMENT_NOTICE]
    # Also when it fails, and nothing is refused because of it.
    world.anthropic.answers = [_refusal(401)]
    result = await world.billing.check(ACTOR, connection.id)
    assert (result.status, result.warnings) == ("failed", [GOVERNMENT_NOTICE])
    assert (await world.fetch(connection.id)).status == "readyForReview"


@pytest.mark.parametrize(
    ("database", "government"),
    [
        ("https://mosaic.documents.azure.us:443/", True),
        ("https://MOSAIC.Documents.Azure.US", True),
        ("https://mosaic.documents.azure.com:443/", False),
        ("https://mosaic.documents.azure.us.example.com", False),
        ("https://localhost:8081", False),
        (None, False),
    ],
)
def test_the_api_knows_its_cloud_from_its_own_database(
    database: str | None, government: bool
) -> None:
    assert runs_in_government(database) is government
    with _app(["Admin"], cosmos_endpoint=database) as client:
        connector = client.app.state.pricing_service.anthropic_billing._connector
        assert connector.in_government is government
        # The console shows it before a connection exists.
        overview = client.get("/api/v1/pricing").json()
        assert overview["anthropicBillingNotice"] == (GOVERNMENT_NOTICE if government else None)


async def test_a_workspace_without_figures_passes_with_a_warning(world: World) -> None:
    world.anthropic.rows = {"usage": [], "cost": []}
    result = await world.connector.check(SIGN_IN)
    assert result.status == "ready"
    assert "same answer for a workspace ID it doesn't know" in result.warnings[0]


async def test_figures_that_can_still_change_say_so_in_the_review(world: World) -> None:
    connection = await world.connect()
    world.now = datetime(2026, 12, 7, 23, 0, tzinfo=UTC)
    run = await world.fetch(connection.id)
    warnings = [issue.message for issue in run.issues if issue.code == "connectorWarning"]
    assert warnings == [
        "Anthropic can still correct November's figures, until about 8 December 2026. Fetch the "
        "month again after that."
    ]
    # From here on it's the review of a file: the same comparison, and nothing published.
    assert (run.status, run.provider, run.pricing_cloud) == (
        "readyForReview", "mosaicTemplate", "anthropic"
    )
    assert run.comparison is not None


async def test_deleting_a_connection_keeps_what_it_fetched(world: World) -> None:
    connection = await world.connect()
    run = await world.fetch(connection.id)
    with pytest.raises(ConflictError):
        await world.billing.delete(ACTOR, connection.id, version="stale")
    await world.billing.delete(ACTOR, connection.id)
    with pytest.raises(NotFoundError):
        await world.fetch(connection.id)
    assert (await world.pricing.get_billing_run(ACTOR, run.id)).connection_name == "Claude"


# -- the monthly schedule -------------------------------------------------------------------------


async def test_the_schedule_fetches_last_month_on_the_eighth(world: World) -> None:
    connection = await world.connect(schedule={"enabled": True})
    assert connection.schedule.day_of_month == 8
    world.now = datetime(2026, 12, 8, 3, 59, tzinfo=UTC)
    assert (await world.scheduler.run_once()).triggered_run_ids == []
    world.now = datetime(2026, 12, 8, 4, 0, tzinfo=UTC)
    [run_id] = (await world.scheduler.run_once()).completed_run_ids

    run = await world.pricing.get_billing_run(ACTOR, run_id)
    assert (run.source_month, run.acquisition_kind, run.status) == (
        MONTH, "scheduled", "readyForReview"
    )
    schedule = (await world.billing.get(ACTOR, connection.id)).schedule
    assert (schedule.last_run_id, schedule.last_triggered_source_month, schedule.last_error) == (
        run_id, MONTH, None
    )
    assert (await world.scheduler.run_once()).triggered_run_ids == []
    # Even if it were asked again, a month in review isn't fetched twice.
    again = await world.pricing.start_billing_run(
        ACTOR, connection.id, acquisition_kind="scheduled"
    )
    assert (again.id, len(world.anthropic.sign_ins)) == (run_id, 1)
    assert (await world.scheduler.readiness()).active_scheduled_connections == 1
    overview = await world.pricing.overview(ACTOR)
    assert (overview.billing_connections, overview.scheduled_billing_connections) == (1, 1)


async def test_a_scheduled_fetch_that_fails_says_why_and_keeps_its_settings(world: World) -> None:
    connection = await world.connect(schedule={"enabled": True, "dayOfMonth": 9})
    world.anthropic.answers = [_refusal(401)]
    [run_id] = (await world.scheduler.run_once()).failed_run_ids
    [run] = await world.runs()
    schedule = (await world.billing.get(ACTOR, connection.id)).schedule
    assert (run.id, run.status) == (run_id, "failed")
    assert schedule.last_error == run.status_message
    assert "Anthropic answered 401 when MOSAIC signed in." in str(schedule.last_error)

    # Turning it off changes only that.
    changed = await world.billing.update(
        ACTOR,
        connection.id,
        AnthropicBillingConnectionUpdate.model_validate({"schedule": {"enabled": False}}),
    )
    assert changed.schedule == schedule.model_copy(update={"enabled": False})


# -- a rule is for billing or for gateways, never both --------------------------------------------


async def test_a_connection_refuses_a_rule_that_gateways_use(world: World) -> None:
    connection = await world.connect(schedule={"enabled": True})
    await world.keys.service.register(ACTOR, _create(_federation(ruleId="fdrl_01Gateways")))
    shared = {**SIGN_IN.model_dump(by_alias=True), "ruleId": "fdrl_01GATEWAYS"}
    with pytest.raises(ConflictError, match="Claude without a key sign in with this rule") as new:
        await world.connect("Second", signIn=shared)
    assert new.value.summary.endswith(", so create one that only MOSAIC's API uses.")
    with pytest.raises(ConflictError, match="Claude without a key sign in with this rule"):
        await world.billing.update(
            ACTOR,
            connection.id,
            AnthropicBillingConnectionUpdate.model_validate({"signIn": shared}),
        )

    # Two records that came to share a rule some other way: MOSAIC doesn't sign in, and says why.
    saved = world.repository.anthropic_billing_connections[(ACTOR.tenant_id, connection.id)]
    saved.sign_in = SIGN_IN.model_copy(update={"rule_id": "fdrl_01Gateways"})
    result = await world.billing.check(ACTOR, connection.id)
    assert (result.status, "sign in with this rule" in result.message) == ("failed", True)
    # Once it has left the rule, nothing in MOSAIC tells that the gateways' rule is billing's too.
    assert result.message.endswith(
        ", so first take the org:admin scope off this rule in the Claude Console, and only then "
        "give this connection another rule, one that only MOSAIC's API uses."
    )
    assert len((await world.scheduler.run_once()).failed_run_ids) == 1
    assert "sign in with this rule" in str(
        (await world.billing.get(ACTOR, connection.id)).schedule.last_error
    )
    assert (world.entra.asked, world.anthropic.sign_ins) == ([], [])


async def test_a_schedule_that_can_only_fail_can_be_turned_off(world: World) -> None:
    connection = await world.connect(schedule={"enabled": True})
    # An API from before this guard let gateways have the rule.
    await world.keys.service.register(ACTOR, _create(_federation(ruleId=RULE)))

    async def change(**body: Any) -> AnthropicBillingConnectionView:
        update = AnthropicBillingConnectionUpdate.model_validate(body)
        return await world.billing.update(ACTOR, connection.id, update)

    same = SIGN_IN.model_dump(by_alias=True)
    assert not (await change(schedule={"enabled": False})).schedule.enabled
    # A page sends every field back.
    assert (await change(name="Old", signIn=same)).name == "Old"
    # Any change to how it signs in is still looked at, and so is each sign-in.
    with pytest.raises(ConflictError, match="sign in with this rule"):
        await change(signIn={**same, "entraAudience": "api://another"})
    assert (await world.billing.check(ACTOR, connection.id)).status == "failed"
    with pytest.raises(ValidationError, match="sign in with this rule"):
        await world.fetch(connection.id)
    assert (world.entra.asked, world.anthropic.sign_ins) == ([], [])


async def test_an_endpoint_refuses_a_rule_that_billing_uses(both_sides: World) -> None:
    world, service = both_sides, both_sides.keys.service
    kept = await service.register(ACTOR, _create(_federation(ruleId="fdrl_01Gateways")))
    await world.connect()
    with pytest.raises(ConflictError, match="The billing connection Claude signs in with this"):
        await service.register(ACTOR, _create(_federation(ruleId="fdrl_01BILLING"), name="Second"))
    assert [item.id for item in await service.list_endpoints(ACTOR)] == [kept.id]

    change = ModelEndpointUpdate.model_validate({"anthropic": {"usProcessingOnly": True}})
    assert (await service.update(ACTOR, kept.id, change)).anthropic.us_processing_only
    [saved] = world.repository.anthropic_billing_connections.values()
    saved.sign_in = SIGN_IN.model_copy(update={"rule_id": "fdrl_01Gateways"})
    with pytest.raises(ConflictError, match="The billing connection Claude signs in with this"):
        await service.update(ACTOR, kept.id, change)


@pytest.mark.parametrize("name", ["", " "])
async def test_a_name_that_says_nothing_hides_no_shared_rule(world: World, name: str) -> None:
    service = world.keys.service
    connection = await world.connect()
    # Saved before an endpoint had this guard, or a name of its own.
    endpoint = await service.register(ACTOR, _create(_federation(ruleId=RULE)))
    world.keys.endpoint_repository.endpoints[endpoint.id].name = name
    with pytest.raises(ConflictError, match="gateways of an endpoint without a name sign in"):
        await world.connect()
    checked = await world.billing.check(ACTOR, connection.id)
    assert checked.status == "failed"
    assert "gateways of an endpoint without a name" in checked.message
    with pytest.raises(ValidationError, match="gateways of an endpoint without a name"):
        await world.fetch(connection.id)
    assert world.anthropic.sign_ins == []

    world.keys.endpoint_repository.endpoints.clear()
    service._billing_rule_users = partial(billing_connections_with_rule, world.repository)
    [saved] = world.repository.anthropic_billing_connections.values()
    saved.name = name
    with pytest.raises(ConflictError, match="which can manage the whole Anthropic organization"):
        await service.register(ACTOR, _create(_federation(ruleId=RULE)))


@pytest.mark.parametrize("name", [None, "", "   "])
async def test_a_keyless_endpoint_is_never_saved_without_a_name(
    both_sides: World, name: str | None
) -> None:
    service = both_sides.keys.service
    endpoint = await service.register(ACTOR, _create(name=name))
    assert endpoint.name == ANTHROPIC_LABEL
    with pytest.raises(ConflictError, match="already registered"):
        await service.register(ACTOR, _create(name=ANTHROPIC_LABEL))


def _run_out(world: World) -> None:
    key = (ACTOR.tenant_id, RULE_SCOPE)
    owner, _ = world.gateways.scope_leases[key]
    world.gateways.scope_leases[key] = (owner, utc_now() - timedelta(seconds=1))


async def test_a_connection_saves_nothing_once_its_lease_ran_out(
    both_sides: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, service = both_sides, both_sides.keys.service
    look = anthropic_billing.endpoint_with_rule

    async def slow(*asked: Any) -> str | None:
        found = await look(*asked)
        monkeypatch.setattr(anthropic_billing, "endpoint_with_rule", look)
        _run_out(world)
        await service.register(ACTOR, _create(_federation(ruleId=RULE)))
        return found

    monkeypatch.setattr(anthropic_billing, "endpoint_with_rule", slow)
    with pytest.raises(ConflictError, match="This took too long"):
        await world.connect()
    assert world.repository.anthropic_billing_connections == {}
    assert len(await service.list_endpoints(ACTOR)) == 1


@pytest.mark.parametrize("environment", [None, "production"])
async def test_an_endpoint_saves_nothing_once_its_lease_ran_out(
    both_sides: World, environment: str | None
) -> None:
    world, service = both_sides, both_sides.keys.service
    look = service._billing_rule_users

    async def slow(*asked: Any) -> list[str]:
        found = await look(*asked)
        _run_out(world)
        await world.connect()
        return found

    service._billing_rule_users = slow
    with pytest.raises(ConflictError, match="This took too long"):
        await service.register(ACTOR, _create(_federation(ruleId=RULE), environment=environment))
    assert await service.list_endpoints(ACTOR) == []
    assert len(world.repository.anthropic_billing_connections) == 1


async def test_a_save_is_given_up_before_its_lease_runs_out(
    both_sides: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert anthropic_rules.LEASED_WRITE_SECONDS < 60

    async def never(*_: Any, **__: Any) -> None:
        await asyncio.sleep(10)

    monkeypatch.setattr(anthropic_rules, "LEASED_WRITE_SECONDS", 0.05)
    monkeypatch.setattr(both_sides.repository, "create_billing_connection", never)
    monkeypatch.setattr(both_sides.keys.endpoint_repository, "create_endpoint", never)
    async with asyncio.timeout(5):
        with pytest.raises(UpstreamError, match="couldn't tell whether this was saved"):
            await both_sides.connect()
        with pytest.raises(UpstreamError, match="couldn't tell whether this was saved"):
            await both_sides.keys.service.register(ACTOR, _create(_federation(ruleId=RULE)))


@pytest.mark.parametrize("change", [{"name": "Renamed"}, {"schedule": {"enabled": True}}])
async def test_a_save_that_leaves_the_rule_alone_is_given_up_too(
    world: World, monkeypatch: pytest.MonkeyPatch, change: dict[str, Any]
) -> None:
    connection = await world.connect()
    # Someone else is saving a rule, and this doesn't wait for them.
    held = ("someone-else", utc_now() + timedelta(minutes=1))
    world.gateways.scope_leases[(ACTOR.tenant_id, RULE_SCOPE)] = held

    async def never(*_: Any, **__: Any) -> None:
        await asyncio.sleep(10)

    monkeypatch.setattr(anthropic_rules, "LEASED_WRITE_SECONDS", 0.05)
    monkeypatch.setattr(world.repository, "save_billing_connection", never)
    async with asyncio.timeout(5):
        with pytest.raises(UpstreamError, match="couldn't tell whether this was saved"):
            await world.billing.update(
                ACTOR, connection.id, AnthropicBillingConnectionUpdate.model_validate(change)
            )
    assert world.gateways.scope_leases == {(ACTOR.tenant_id, RULE_SCOPE): held}


# -- who may do it --------------------------------------------------------------------------------


def _app(roles: list[str], **settings: Any) -> TestClient:
    return TestClient(
        create_app(
            Settings(
                environment=Environment.TEST,
                auth_mode=AuthMode.LOCAL,
                repository_backend=RepositoryBackend.MEMORY,
                tenant_id=ACTOR.tenant_id,
                local_roles=roles,
                **settings,
            )
        )
    )


BODY = {"name": " Claude ", "signIn": SIGN_IN.model_dump(by_alias=True)}


def test_only_an_administrator_reaches_a_connection() -> None:
    with _app(["User"]) as client:
        for method, path, body in [
            ("GET", PATH, None),
            ("POST", PATH, BODY),
            ("GET", f"{PATH}/x", None),
            ("PATCH", f"{PATH}/x", {"name": "y"}),
            ("DELETE", f"{PATH}/x", None),
            ("POST", f"{PATH}/x/check", None),
            ("POST", f"{PATH}/x/runs", None),
        ]:
            assert client.request(method, path, json=body).status_code == 403, (method, path)


def test_the_routes_keep_to_their_own_tenant_and_kind() -> None:
    with _app(["Admin"]) as client:
        made = client.post(PATH, json=BODY)
        assert (made.status_code, made.json()["name"]) == (201, "Claude")
        mine = made.json()
        assert "provider" not in mine and "tenantId" not in mine
        assert [item["id"] for item in client.get(PATH).json()] == [mine["id"]]
        clouds = "/api/v1/pricing/billing/connections"
        assert client.get(clouds).json() == []

        repository = client.app.state.pricing_repository
        [saved] = repository.anthropic_billing_connections.values()
        repository.anthropic_billing_connections[("another", "billconn_theirs")] = saved.model_copy(
            update={"tenant_id": "another", "id": "billconn_theirs"}
        )
        aws = BillingConnection(
            id="billconn_aws", tenant_id=ACTOR.tenant_id, name="AWS", provider="aws",
            pricing_cloud="aws", aws_role_arn="arn:aws:iam::111122223333:role/billing",
            aws_cur_bucket="billing",
        )
        repository.billing_connections[(ACTOR.tenant_id, aws.id)] = aws
        for path in (f"{PATH}/billconn_theirs", f"{PATH}/billconn_aws", f"{clouds}/{mine['id']}"):
            assert client.get(path).status_code == 404, path
            assert client.patch(path, json={"name": "y"}).status_code == 404, path
            assert client.delete(path).status_code == 404, path
            for action in ("check", "runs"):
                assert client.post(f"{path}/{action}").status_code == 404, (path, action)
                assert client.get(f"{path}/{action}").status_code == 405, (path, action)

        mine_path = f"{PATH}/{mine['id']}"
        for state in ({"lastError": "x"}, {"lastRunId": "x"}):
            assert client.patch(mine_path, json={"schedule": state}).status_code == 422
        stale = client.patch(mine_path, json={"name": "New"}, headers={"If-Match": '"stale"'})
        assert stale.status_code == 409
        current = {"If-Match": f'"{mine["version"]}"'}
        renamed = client.patch(mine_path, json={"name": "New"}, headers=current)
        assert (renamed.json()["name"], renamed.json()["signIn"]) == ("New", mine["signIn"])
        assert client.delete(mine_path, headers=current).status_code == 409
        assert client.delete(mine_path).status_code == 204


class QuotedContainer(Container):
    """Keeps versions as Cosmos DB does, with the quotes in them."""

    def _quote(self) -> None:
        for item in self.items.values():
            item["_etag"] = '"' + item["_etag"].strip('"') + '"'

    async def create_item(self, body: dict[str, Any]) -> dict[str, Any]:
        document = await super().create_item(body)
        self._quote()
        return document

    async def execute_item_batch(self, **options: Any) -> list[dict[str, Any]]:
        done = await super().execute_item_batch(**options)
        self._quote()
        return done


@pytest.mark.parametrize("kind", ["anthropic-connections", "connections"])
def test_a_version_can_be_sent_back_as_it_was_read(kind: str) -> None:
    cosmos = Cosmos()
    cosmos.containers["desired"] = QuotedContainer()
    repository = CosmosPricingRepository(
        cast(CosmosClient, cosmos), "db", "desired", "audit", owns_client=False
    )
    with _app(["Admin"]) as client:
        pricing = client.app.state.pricing_service
        pricing._repository = pricing.anthropic_billing._repository = repository
        body = BODY if kind == "anthropic-connections" else {
            "name": "Azure", "provider": "azure", "pricingCloud": "azure",
            "azureScope": f"/subscriptions/{ORGANIZATION}",
        }
        path = f"/api/v1/pricing/billing/{kind}"
        made = client.post(path, json=body)
        assert made.status_code == 201, made.text
        path, first = f"{path}/{made.json()['id']}", made.json()["version"]
        assert first.startswith('"') and first.endswith('"')

        named = client.patch(path, json={"name": "Second", "version": first})
        assert named.status_code == 200, named.text
        second = named.json()["version"]
        for stale in ({"json": {"name": "x", "version": first}},
                      {"json": {"name": "x"}, "headers": {"If-Match": first}}):
            assert client.patch(path, **stale).status_code == 409
        again = client.patch(path, json={"name": "Third"}, headers={"If-Match": second})
        assert again.status_code == 200, again.text
        third = again.json()["version"]
        # As the console sends it.
        assert client.delete(path, params={"version": second}).status_code == 409
        assert client.delete(path, params={"version": third}).status_code == 204
        assert client.get(path).status_code == 404


def test_a_person_and_the_schedule_sign_in_as_the_same_identity() -> None:
    with _app(["Admin"]) as client:
        state = client.app.state
        assert state.billing_pricing_scheduler._pricing is state.pricing_service
        connector = state.pricing_service.anthropic_billing._connector
        # The identity the AWS connection signs in as too: the API's own.
        aws = state.pricing_service._billing_connectors["aws"]
        assert connector._entra._credential is aws._azure_credential
        assert state.model_endpoint_service._billing_rule_users is not None


def test_in_azure_that_identity_is_the_one_its_host_gives_the_api() -> None:
    # From the source, because the tests' configuration replaces the function itself.
    [source] = [
        item
        for item in ast.parse(inspect.getsource(main)).body
        if isinstance(item, ast.FunctionDef) and item.name == "_credential"
    ]
    given: list[dict[str, Any]] = []
    names: dict[str, Any] = {
        **vars(main), "ManagedIdentityCredential": lambda **options: given.append(options)
    }
    exec(compile(ast.Module([source], []), "main.py", "exec"), names)
    names["_credential"](SimpleNamespace(environment=Environment.AZURE))
    # No client ID, which would name an identity that was assigned to the API besides its own.
    assert given == [{}]


# -- storage --------------------------------------------------------------------------------------


async def test_cosmos_keeps_the_two_kinds_apart(world: World) -> None:
    cosmos = Cosmos()
    repository = CosmosPricingRepository(
        cast(CosmosClient, cosmos), "db", "desired", "audit", owns_client=False
    )
    audit = AuditEvent(
        id=new_id("audit"), tenant_id=ACTOR.tenant_id, action="test.seed", resource_type="seed",
        resource_id="seed", actor_object_id="tester",
    )
    await world.connect()
    [connection] = world.repository.anthropic_billing_connections.values()
    created = await repository.create_billing_connection(
        connection.model_copy(update={"etag": None}), audit
    )
    assert (created.sign_in, created.etag is not None) == (SIGN_IN, True)
    assert await repository.get_billing_connection(ACTOR.tenant_id, created.id) is None
    saved = await repository.save_billing_connection(
        created.model_copy(update={"name": "Renamed"}), audit
    )
    assert saved.name == "Renamed"
    with pytest.raises(ConflictError):
        await repository.save_billing_connection(created, audit)
    await repository.delete_billing_connection(saved, audit)
    assert (
        await repository.get_anthropic_billing_connection(ACTOR.tenant_id, created.id) is None
    )
