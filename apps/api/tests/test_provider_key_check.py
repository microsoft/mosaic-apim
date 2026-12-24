"""**Check key**: one request to a model provider, only when an administrator asks for it.

The provider is always a fake transport here. No test sends a request to a real one.
"""

import json
import subprocess
import sys

import httpx
import pytest
from fastapi.testclient import TestClient
from key_vault_double import FakeKeyStore
from mosaic_api.domain import (
    AccessEvaluation,
    ModelEndpointStatus,
    ModelEndpointUpdate,
)
from mosaic_api.integrations.anthropic import (
    ADMIN_KEY_MESSAGE,
    ANTHROPIC_ORIGIN,
    KEY_NOT_CHECKED_MESSAGE,
    key_concern,
)
from mosaic_api.integrations.anthropic_key_check import ANTHROPIC_KEY_CHECK
from mosaic_api.integrations.aoai.key_check import KeyCheckOutcome, KeyCheckResult
from mosaic_api.integrations.provider_key_check import (
    ProviderKeyCheck,
    ProviderKeyProbe,
    key_check_verdict,
)
from pydantic import SecretStr
from structlog.testing import capture_logs
from test_anthropic_api import ADMIN_KEY, _overrides
from test_key_endpoints import ACTOR, KEY, KeyWorld

# A second provider, to show a new one only has to describe itself.
CONTOSO = ProviderKeyCheck(
    provider="Contoso",
    hosts=frozenset({"api.contoso.example", "eu.api.contoso.example"}),
    headers=lambda key: {"Authorization": f"Bearer {key}"},
    path="/v2/models",
)


class FakeProvider:
    """A provider's API behind a fake transport, which records what it was sent."""

    def __init__(self, status: int = 200) -> None:
        self.status = status
        self.error: Exception | None = None
        self.headers: dict[str, str] = {}
        self.requests: list[httpx.Request] = []
        self.probe = ProviderKeyProbe(
            httpx.AsyncClient(transport=httpx.MockTransport(self.handle))
        )

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        # A body that repeats the key, which MOSAIC must never read or pass on.
        return httpx.Response(self.status, headers=self.headers, json={"echo": KEY})


@pytest.fixture
def provider() -> FakeProvider:
    return FakeProvider()


@pytest.fixture
def world(provider: FakeProvider) -> KeyWorld:
    built = KeyWorld(key_store=FakeKeyStore())
    built.service._provider_key_probe = provider.probe.check
    return built


# -- the request ---------------------------------------------------------------------------------


class TestProbe:
    async def test_sends_one_request_that_lists_models(self, provider: FakeProvider) -> None:
        result = await provider.probe.check(ANTHROPIC_KEY_CHECK, ANTHROPIC_ORIGIN, KEY)

        assert result == KeyCheckResult(KeyCheckOutcome.ACCEPTED, 200)
        [request] = provider.requests
        assert request.method == "GET"
        assert str(request.url) == "https://api.anthropic.com/v1/models"
        assert request.headers["x-api-key"] == KEY
        assert request.headers["anthropic-version"]
        # Anthropic takes the key in one header or the other, never both.
        assert "authorization" not in request.headers
        assert request.content == b""

    async def test_another_provider_only_describes_itself(self, provider: FakeProvider) -> None:
        await provider.probe.check(CONTOSO, "https://eu.api.contoso.example/v1", KEY)

        [request] = provider.requests
        assert str(request.url) == "https://eu.api.contoso.example/v2/models"
        assert request.headers["authorization"] == f"Bearer {KEY}"

    @pytest.mark.parametrize(
        "origin",
        [
            "http://api.anthropic.com",
            "https://api.anthropic.com:8443",
            "https://api.anthropic.com:abc",
            "https://admin@api.anthropic.com",
            "https://api.anthropic.com@evil.example",
            "https://api.anthropic.com.evil.example",
            "https://evil.example/api.anthropic.com",
            "https://api.contoso.example",
            "",
        ],
    )
    async def test_the_key_goes_to_no_other_host(
        self, provider: FakeProvider, origin: str
    ) -> None:
        result = await provider.probe.check(ANTHROPIC_KEY_CHECK, origin, KEY)
        assert result == KeyCheckResult(KeyCheckOutcome.INCONCLUSIVE)
        assert provider.requests == []

    async def test_a_redirect_is_never_followed(self) -> None:
        provider = FakeProvider(307)
        provider.headers = {"location": "https://evil.example/v1/models"}
        # Even over a client that would follow one.
        provider.probe = ProviderKeyProbe(
            httpx.AsyncClient(
                transport=httpx.MockTransport(provider.handle), follow_redirects=True
            )
        )

        result = await provider.probe.check(ANTHROPIC_KEY_CHECK, ANTHROPIC_ORIGIN, KEY)

        assert result == KeyCheckResult(KeyCheckOutcome.INCONCLUSIVE, 307)
        assert [request.url.host for request in provider.requests] == ["api.anthropic.com"]

    @pytest.mark.parametrize(
        ("status", "outcome"),
        [
            (200, KeyCheckOutcome.ACCEPTED),
            (401, KeyCheckOutcome.REFUSED),
            (403, KeyCheckOutcome.REFUSED),
            (400, KeyCheckOutcome.INCONCLUSIVE),
            (429, KeyCheckOutcome.INCONCLUSIVE),
            (529, KeyCheckOutcome.INCONCLUSIVE),
        ],
    )
    async def test_reads_only_the_status(self, status: int, outcome: KeyCheckOutcome) -> None:
        probe = ProviderKeyProbe(
            httpx.AsyncClient(
                transport=httpx.MockTransport(
                    lambda _request: httpx.Response(status, stream=_Unread())
                )
            )
        )
        result = await probe.check(ANTHROPIC_KEY_CHECK, ANTHROPIC_ORIGIN, KEY)
        assert result == KeyCheckResult(outcome, status)

    @pytest.mark.parametrize("key", ["", "sk ant", "sk-ant\nx: y", "sk-ant-\u00e9", "sk\x00"])
    async def test_a_value_that_cant_be_a_key_isnt_sent(
        self, provider: FakeProvider, key: str
    ) -> None:
        result = await provider.probe.check(ANTHROPIC_KEY_CHECK, ANTHROPIC_ORIGIN, key)
        assert result == KeyCheckResult(KeyCheckOutcome.REFUSED)
        assert provider.requests == []

    @pytest.mark.parametrize(
        "error", [httpx.ConnectError(f"no route {KEY}"), httpx.ReadTimeout(f"slow {KEY}")]
    )
    async def test_a_failure_is_logged_without_the_key(
        self, provider: FakeProvider, error: Exception
    ) -> None:
        provider.error = error
        with capture_logs() as logs:
            result = await provider.probe.check(ANTHROPIC_KEY_CHECK, ANTHROPIC_ORIGIN, KEY)
        assert result == KeyCheckResult(KeyCheckOutcome.UNREACHABLE)
        assert [entry["event"] for entry in logs] == ["provider_key_check_unreachable"]
        assert KEY not in json.dumps(logs, default=str)


class _Unread(httpx.AsyncByteStream):
    """A response body that fails the test if anything reads it."""

    async def __aiter__(self):  # type: ignore[no-untyped-def]
        raise AssertionError("the response body was read")
        yield b""


# -- what an administrator is told ---------------------------------------------------------------


class TestVerdict:
    @pytest.mark.parametrize(
        ("result", "status", "evaluation", "message"),
        [
            (
                KeyCheckResult(KeyCheckOutcome.ACCEPTED, 200),
                ModelEndpointStatus.CONNECTED,
                AccessEvaluation.PROBE,
                "Anthropic accepted the API key.",
            ),
            (
                KeyCheckResult(KeyCheckOutcome.REFUSED, 401),
                ModelEndpointStatus.UNAUTHORIZED,
                AccessEvaluation.PROBE,
                "Anthropic refused the API key (HTTP 401). It may be wrong, expired or turned off. "
                "Replace the key, then check it again.",
            ),
            (
                KeyCheckResult(KeyCheckOutcome.REFUSED),
                ModelEndpointStatus.UNAUTHORIZED,
                AccessEvaluation.PROBE,
                "The value in Key Vault has characters no API key has, so MOSAIC didn't send it to "
                "Anthropic. Store the key alone.",
            ),
            (
                KeyCheckResult(KeyCheckOutcome.INCONCLUSIVE, 400),
                ModelEndpointStatus.DEGRADED,
                AccessEvaluation.NOT_EVALUATED,
                "Anthropic's answer (HTTP 400) didn't say whether it accepts the API key. This "
                "isn't a denial. A key scoped to the whole organization gets this answer. Use a "
                "key scoped to one workspace.",
            ),
            (
                KeyCheckResult(KeyCheckOutcome.UNREACHABLE),
                ModelEndpointStatus.UNREACHABLE,
                AccessEvaluation.NOT_EVALUATED,
                "MOSAIC couldn't reach Anthropic to check the API key. This isn't a denial. Check "
                "it again shortly.",
            ),
        ],
    )
    def test_says_what_the_answer_means(
        self,
        result: KeyCheckResult,
        status: ModelEndpointStatus,
        evaluation: AccessEvaluation,
        message: str,
    ) -> None:
        access, recorded = key_check_verdict(ANTHROPIC_KEY_CHECK, result)
        assert (recorded, access.evaluation, access.message) == (status, evaluation, message)
        assert access.can_read is (result.outcome == KeyCheckOutcome.ACCEPTED)

    def test_a_403_may_be_about_mosaics_address_and_not_the_gateways(self) -> None:
        access, _ = key_check_verdict(
            ANTHROPIC_KEY_CHECK, KeyCheckResult(KeyCheckOutcome.REFUSED, 403)
        )
        assert access.message is not None
        assert "IP allowlist" in access.message
        assert "A gateway calls from its own address" in access.message


# -- when it's sent ------------------------------------------------------------------------------


class TestEndpoint:
    async def test_nothing_sends_the_key_until_an_administrator_asks(
        self, world: KeyWorld, provider: FakeProvider
    ) -> None:
        endpoint = await world.register(**_overrides(credential_secret_uri=None, api_key=KEY))
        assert endpoint.access.message == ANTHROPIC_KEY_CHECK.not_checked_message
        assert endpoint.status == ModelEndpointStatus.PENDING
        assert key_concern(endpoint) == KEY_NOT_CHECKED_MESSAGE

        # Any check nobody asked for by hand.
        await world.service.preflight(ACTOR, endpoint.id)
        assert provider.requests == []

        checked = await world.service.preflight(ACTOR, endpoint.id, check_provider_key=True)

        assert len(provider.requests) == 1
        assert checked.status == ModelEndpointStatus.CONNECTED
        assert checked.access.can_read is True
        assert checked.access.checked_at is not None
        assert key_concern(checked) is None
        # The Azure key check is a different one, and never sees this key.
        assert world.probes == []
        assert KEY not in checked.model_dump_json()

    async def test_a_replaced_key_is_unchecked_again(
        self, world: KeyWorld, provider: FakeProvider
    ) -> None:
        endpoint = await world.register(**_overrides(credential_secret_uri=None, api_key=KEY))
        await world.service.preflight(ACTOR, endpoint.id, check_provider_key=True)

        replaced = await world.service.update(
            ACTOR, endpoint.id, ModelEndpointUpdate(api_key=SecretStr("sk-ant-api03-another"))
        )

        assert len(provider.requests) == 1
        assert replaced.status == ModelEndpointStatus.PENDING
        assert replaced.access.can_read is False
        assert replaced.access.message == ANTHROPIC_KEY_CHECK.not_checked_message

    async def test_a_refusal_is_kept_as_the_reason_the_key_may_not_work(
        self, world: KeyWorld, provider: FakeProvider
    ) -> None:
        provider.status = 401
        endpoint = await world.register(**_overrides())

        checked = await world.service.preflight(ACTOR, endpoint.id, check_provider_key=True)

        assert checked.status == ModelEndpointStatus.UNAUTHORIZED
        assert key_concern(checked) == checked.access.message
        assert "refused the API key (HTTP 401)" in (checked.access.message or "")

    async def test_an_administrator_key_is_never_sent(
        self, world: KeyWorld, provider: FakeProvider
    ) -> None:
        world.secret_value = ADMIN_KEY
        endpoint = await world.register(**_overrides())

        checked = await world.service.preflight(ACTOR, endpoint.id, check_provider_key=True)

        assert provider.requests == []
        assert checked.access.message == ADMIN_KEY_MESSAGE

    async def test_requiring_us_processing_during_a_check_is_kept(
        self, world: KeyWorld, provider: FakeProvider
    ) -> None:
        endpoint = await world.register(**_overrides())

        async def slow_check(check: ProviderKeyCheck, origin: str, key: str) -> KeyCheckResult:
            await world.service.update(
                ACTOR,
                endpoint.id,
                ModelEndpointUpdate.model_validate({"anthropic": {"usProcessingOnly": True}}),
            )
            return await provider.probe.check(check, origin, key)

        world.service._provider_key_probe = slow_check
        await world.service.preflight(ACTOR, endpoint.id, check_provider_key=True)

        saved = await world.service.get_endpoint(ACTOR, endpoint.id)
        assert saved.status == ModelEndpointStatus.CONNECTED
        assert saved.anthropic is not None and saved.anthropic.us_processing_only

    async def test_an_azure_endpoint_is_checked_as_before(
        self, world: KeyWorld, provider: FakeProvider
    ) -> None:
        endpoint = await world.register()
        await world.service.preflight(ACTOR, endpoint.id, check_provider_key=True)

        assert provider.requests == []
        assert len(world.probes) == 2


def test_the_button_is_the_only_route_that_sends_a_provider_key(
    endpoint_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[bool] = []
    service = endpoint_client.app.state.model_endpoint_service  # type: ignore[attr-defined]
    original = service.preflight

    async def preflight(actor: object, endpoint_id: str, *, check_provider_key: bool) -> object:
        asked.append(check_provider_key)
        return await original(actor, endpoint_id, check_provider_key=check_provider_key)

    monkeypatch.setattr(service, "preflight", preflight)
    endpoint_client.post("/api/v1/model-endpoints/missing/preflight")
    assert asked == [True]


@pytest.mark.parametrize(
    "module",
    [
        "mosaic_api.pricing",
        "mosaic_api.azure_connections",
        "mosaic_api.integrations.anthropic",
        "mosaic_api.integrations.anthropic_key_check",
        "mosaic_api.integrations.openai_api",
        "mosaic_api.integrations.openai_key_check",
        "mosaic_api.integrations.provider_key_check",
        "mosaic_api.integrations.aoai",
        "mosaic_api.integrations.apim.model_apis",
        "mosaic_api.services.model_endpoints",
        "mosaic_api.integrations.provider_list_source",
        "mosaic_api.integrations.provider_model_list",
        "mosaic_api.integrations.bedrock_list_source",
        "mosaic_api.integrations.bedrock_model_list",
    ],
)
def test_each_module_can_be_the_first_one_loaded(module: str) -> None:
    """Pricing and policy import the provider's rules, so those can't import the check's client."""

    loaded = subprocess.run(
        [sys.executable, "-c", f"import {module}"], capture_output=True, text=True, check=False
    )
    assert loaded.returncode == 0, loaded.stderr
