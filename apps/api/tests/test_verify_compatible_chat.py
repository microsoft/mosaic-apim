"""The forwarding proof script, against the real stub and doubles for everything in Azure.

A small fake gateway stands in for API Management here, so a pass shows the script measures what it
says and cleans up. It isn't evidence about a real gateway.
"""

import asyncio
import importlib
import json
import sys
import threading
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from apim_double import CONTRIBUTOR_PERMISSIONS, RESOURCE_ID, FakeApim, FakeCredential
from conftest import build_arm_client
from mosaic_api.domain import ApimResourceId, KeyVaultSecretId
from mosaic_api.integrations.chat_policy import CHAT_REMOVED_HEADERS
from mosaic_api.integrations.generative_protocols import runtime_proofs, validate_request
from mosaic_api.services.budget_gate import GATE_NAMED_VALUES
from pydantic import SecretStr

# The pytest console entry point doesn't put the repository root on sys.path.
sys.path.append(str(Path(__file__).parents[3]))
stub_module = importlib.import_module("scripts.compatible_chat_stub")
proof_module = importlib.import_module("scripts.verify_compatible_chat")

READER = "reader-token"
PROVIDER_KEY = "pretend-provider-key"
KEYS = {proof_module.ROOMY: "roomy-key", proof_module.TIGHT: "tight-key"}
SECRET = KeyVaultSecretId.parse("https://kv-fictional.vault.azure.net/secrets/proof-key")


@pytest.fixture
def stub() -> Iterator[str]:
    server = stub_module.Stub(("127.0.0.1", 0), READER)
    # Closing the server then waits for every connection's thread, so none outlives the test.
    server.daemon_threads = False
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


class FakeGateway(httpx.AsyncBaseTransport):
    """Does to a call what the published policy does, or skips one part to act as a bad gateway."""

    def __init__(self, stub: str, *, broken: str = "", asks: bool = False) -> None:
        self.stub, self.broken, self.asks = stub, broken, asks
        self.inner = httpx.AsyncHTTPTransport()
        self.used = 0
        # None forwards to the pretend model. Otherwise what a wrong-certificate backend does.
        self.detour: httpx.Response | None = None

    async def aclose(self) -> None:
        await self.inner.aclose()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.host != "gateway.example.com":
            return await self.inner.handle_async_request(request)
        key = request.headers.get("ocp-apim-subscription-key")
        text = (await request.aread()).decode()
        body = json.loads(text)
        if key is None:
            return httpx.Response(401)
        if self.detour is not None:
            return httpx.Response(self.detour.status_code, content=self.detour.content)
        if not request.url.path.endswith("/v1/chat/completions"):
            return httpx.Response(404)
        if body["model"] != proof_module.MODEL:
            return httpx.Response(403)
        try:
            validate_request(
                "openAiChat", proof_module.MODEL, body, streaming=body.get("stream", False)
            )
        except ValueError:
            return httpx.Response(400)
        if self.asks and text.count('"stream":') > 1 and self.broken != "doubled":
            return httpx.Response(400)
        if self.asks and body.get("stream"):
            options = body.get("stream_options")
            if not isinstance(options, dict | None) and self.broken != "uncounted":
                return httpx.Response(400)
            if self.broken == "rewrites":
                text = json.dumps({**body, "stream_options": {"include_usage": True}})
            elif "stream_options" not in body:
                text = '{ "stream_options": { "include_usage": true },' + text.split("{", 1)[1]
            elif options is None:
                text = text.replace("null", '{"include_usage":true}', 1)
            elif "include_usage" in options:
                text = text.replace('"include_usage": false', '"include_usage": true')
            elif self.broken == "drops":
                text = json.dumps({**body, "stream_options": {"include_usage": True}})
            else:
                text = text.replace(
                    '"stream_options": {', '"stream_options": {"include_usage":true,'
                )
        elif self.asks and self.broken == "always":
            text = json.dumps(body)
        if key == KEYS[proof_module.TIGHT]:
            if self.used >= proof_module.TIGHT_TOKENS_PER_MINUTE:
                return httpx.Response(429)
            self.used += proof_module.CALL_TOKENS
        dropped = {"host", "content-length", "ocp-apim-subscription-key", "x-api-key"}
        if self.broken != "headers":
            dropped |= {name.lower() for name in CHAT_REMOVED_HEADERS}
        headers = {
            name: value for name, value in request.headers.items() if name.lower() not in dropped
        }
        headers["Authorization"] = f"Bearer {PROVIDER_KEY}"
        headers["Content-Type"] = "application/json"
        if self.broken == "twice":
            await self.inner.handle_async_request(
                httpx.Request(
                    "POST",
                    f"{self.stub}{stub_module.BASE_PATH}/chat/completions",
                    headers=headers,
                    content=text.encode(),
                )
            )
        response = await self.inner.handle_async_request(
            httpx.Request(
                "POST",
                f"{self.stub}{stub_module.BASE_PATH}/chat/completions",
                headers=headers,
                content=text.encode(),
            )
        )
        if response.status_code == 302:
            if self.broken == "redirect":
                await self.inner.handle_async_request(httpx.Request("GET", f"{self.stub}/trap"))
            return httpx.Response(502)
        left = max(0, proof_module.TIGHT_TOKENS_PER_MINUTE - self.used)
        response.headers[proof_module.REMAINING] = str(left)
        return response


async def _proof(stub: str, broken: str = "", *, asks: bool = False) -> AsyncIterator[Any]:
    async with httpx.AsyncClient(transport=FakeGateway(stub, broken=broken, asks=asks)) as http:
        yield proof_module.Proof(
            http,
            "https://gateway.example.com/proof",
            KEYS,
            proof_module.Stub(http, stub, READER),
            PROVIDER_KEY,
            proof_module.Report(),
        )


async def test_every_call_step_passes_against_a_gateway_that_behaves(
    stub: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def no_wait(_seconds: float) -> None:
        return None

    async for proof in _proof(stub):
        assert "no caller credential" in await proof.only_the_gateways_key()
        assert "11 kinds of call" in await proof.refused_before_forwarding()
        assert "as it was sent" in await proof.ordinary_fields_arrive()
        assert "events over" in await proof.streams_in_pieces()
        assert "502" in await proof.redirect_is_not_followed()
        monkeypatch.setattr(proof_module.asyncio, "sleep", no_wait)
        assert "429" in await proof.counts_reported_tokens()


async def test_a_gateway_that_forwards_caller_headers_or_follows_redirects_fails(
    stub: str,
) -> None:
    async for proof in _proof(stub, "headers"):
        with pytest.raises(proof_module.ProofFailed, match=r"cookie, .*, x-goog-api-key"):
            await proof.only_the_gateways_key()
    async for proof in _proof(stub, "redirect"):
        with pytest.raises(proof_module.ProofFailed, match="followed the redirect"):
            await proof.redirect_is_not_followed()


async def test_a_call_forwarded_twice_is_a_failed_check_and_not_a_crash(stub: str) -> None:
    async for proof in _proof(stub, "twice"):
        await proof.report.step("forwarding", "one", proof.only_the_gateways_key)
        assert proof.report.result("forwarding") == "failed"
        assert "arrived at the backend 2 times" in proof.report.steps[0]["detail"]


STREAM_USAGE_STEPS = (
    "asks_for_counts",
    "keeps_other_options",
    "leaves_other_calls_alone",
    "refuses_unusable_options",
)


@pytest.fixture
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    """A stream without its pauses, for steps that don't measure them."""

    monkeypatch.setattr(stub_module, "STREAM_GAP_SECONDS", 0)


async def test_the_streamed_usage_steps_pass_against_a_gateway_that_asks(
    stub: str, quick: None
) -> None:
    async for proof in _proof(stub, asks=True):
        for step in STREAM_USAGE_STEPS:
            assert await getattr(proof, step)()


@pytest.mark.parametrize(
    ("broken", "asks", "step", "failure"),
    [
        # As the compatible provider's policy leaves it: the call goes through, uncounted.
        ("", False, "asks_for_counts", "wasn't asked"),
        # Reading the JSON and writing it back is the change this looks for.
        ("rewrites", True, "asks_for_counts", "Something else in the call changed"),
        ("rewrites", True, "keeps_other_options", "something else in the call changed"),
        ("drops", True, "keeps_other_options", "include_obfuscation"),
        ("always", True, "leaves_other_calls_alone", "didn't arrive as it was sent"),
        ("uncounted", True, "refuses_unusable_options", "A bad option got 200"),
        ("doubled", True, "refuses_unusable_options", "A doubled field got 200"),
    ],
)
async def test_a_gateway_that_edits_a_call_wrongly_fails(
    stub: str, quick: None, broken: str, asks: bool, step: str, failure: str
) -> None:
    async for proof in _proof(stub, broken, asks=asks):
        with pytest.raises(proof_module.ProofFailed, match=failure):
            await getattr(proof, step)()


def test_the_provider_decides_the_policy_and_its_checks() -> None:
    compatible, openai = proof_module.PROVIDERS
    for provider, expected in ((compatible, False), (openai, True)):
        fixture = proof_module.Fixture(
            build_arm_client(FakeApim()),
            ApimResourceId.parse(RESOURCE_ID),
            "https://stub.example.com/openai/v1",
            provider,
        )
        assert ("include_usage" in fixture.fragment()[0]) is expected
        proofs = {proof.key for proof in runtime_proofs(provider)}
        assert set(proof_module.checks_for(provider)) == proofs


class SwitchedBackend:
    """Stands in for the fixture's backend: which reply the gateway gives at each address."""

    base_url = "https://stub.example.com/openai/v1"

    def __init__(self, gateway: FakeGateway, unchecked: httpx.Response, checked: httpx.Response):
        self.gateway, self.unchecked, self.checked = gateway, unchecked, checked

    async def point_at_unchecked(self, _url: str) -> None:
        self.gateway.detour = self.unchecked

    async def point_at(self, url: str) -> None:
        self.gateway.detour = None if url == self.base_url else self.checked


OTHER_PAGE = httpx.Response(404, content=b"The other server's own page")
REFUSED = httpx.Response(500, content=b"The gateway could not connect")


@pytest.mark.parametrize(
    ("unchecked", "checked", "failure"),
    [
        (OTHER_PAGE, REFUSED, None),
        # A gateway's own refusal isn't a sign that the other server was reached.
        (httpx.Response(401), REFUSED, "own reply never came back"),
        # With the check on, the other server still answering is the failure this looks for.
        (OTHER_PAGE, OTHER_PAGE, "whose certificate has another name"),
    ],
)
async def test_the_certificate_step_trusts_only_the_other_servers_own_reply(
    stub: str,
    monkeypatch: pytest.MonkeyPatch,
    unchecked: httpx.Response,
    checked: httpx.Response,
    failure: str | None,
) -> None:
    monkeypatch.setattr(proof_module, "SETTLE_SECONDS", 0.2)

    async def no_wait(_seconds: float) -> None:
        return None

    async def reason(_since: object) -> str:
        return "The gateway's log names the certificate as the reason."

    async def known(_url: str) -> object:
        return proof_module.fingerprint(OTHER_PAGE)

    monkeypatch.setattr(proof_module.asyncio, "sleep", no_wait)
    async for proof in _proof(stub):
        gateway = proof.http._transport
        backend = SwitchedBackend(gateway, unchecked, checked)
        monkeypatch.setattr(proof, "known_reply", known)
        step = proof.wrong_certificate_fails(backend, "other.example.com", reason)
        if failure is None:
            assert "log names the certificate" in await step
        else:
            with pytest.raises(proof_module.ProofFailed, match=failure):
                await step
        # The approved address is always put back.
        assert gateway.detour is None


async def test_without_another_server_the_certificate_step_is_not_a_pass(
    stub: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    args = proof_module.parse(["--gateway", RESOURCE_ID, "--stub-origin", "https://stub.example"])
    assert args.mismatched_host is None

    async def called(*_args: object) -> str:
        raise AssertionError("Nothing may be pointed at another server.")

    async for proof in _proof(stub):
        monkeypatch.setattr(proof, "wrong_certificate_fails", called)
        await proof.report.step("egress", "redirect", proof.redirect_is_not_followed)
        assert proof.report.result("egress") == "confirmed"
        await proof_module.certificate_step(
            proof.report, proof, object(), args.mismatched_host, object()
        )
        assert proof.report.steps[-1]["result"] == "notRun"
        # One step that passed doesn't confirm a check whose other step was skipped.
        assert proof.report.result("egress") == "notRun"


@pytest.mark.parametrize("secret", [None, SECRET])
async def test_the_fixture_writes_one_publication_and_removes_all_of_it(secret: Any) -> None:
    apim = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS)
    fixture = proof_module.Fixture(
        build_arm_client(apim),
        ApimResourceId.parse(RESOURCE_ID),
        "https://stub.example.com/openai/v1",
    )

    await fixture.require_untouched_gateway()
    await fixture.create(PROVIDER_KEY, secret)

    # The shared budget lists aren't there, and aren't added: the policy holds an empty one.
    assert not any(name in str(apim.written) for name in GATE_NAMED_VALUES)
    held = apim.written[f"namedValues/{proof_module.NAME}-key"]["properties"]
    assert held["secret"] is True
    assert ("keyVault" in held) is (secret is not None)
    assert held.get("value") == (None if secret is not None else PROVIDER_KEY)
    written = {path for path in apim.write_paths("PUT")}
    assert all(proof_module.NAME in path for path in written), written
    backend = apim.written[f"backends/{proof_module.NAME}"]["properties"]
    assert backend["url"] == "https://stub.example.com/openai/v1"
    with pytest.raises(proof_module.ProofFailed, match="Already on this gateway"):
        await fixture.require_untouched_gateway()
    assert await fixture.remove() == []
    assert all(proof_module.NAME in path for path in apim.write_paths("DELETE"))


async def test_a_lost_connection_is_not_a_pass_or_a_failure() -> None:
    report = proof_module.Report()

    async def lost() -> str:
        raise httpx.ConnectError("offline")

    async def fine() -> str:
        await asyncio.sleep(0)
        return "ok"

    await report.step("egress", "one", fine)
    await report.step("egress", "two", lost)
    await report.step("forwarding", "one", fine)
    assert report.result("egress") == "notRun"
    assert report.result("forwarding") == "confirmed"
    assert report.result("tokenPolicies") == "notRun"


async def test_a_cut_off_run_is_removed_with_only_its_id(monkeypatch: pytest.MonkeyPatch) -> None:
    apim = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS)
    guard_module = importlib.import_module("scripts.proof_guard")
    arm, resource = build_arm_client(apim), ApimResourceId.parse(RESOURCE_ID)
    cut_off = guard_module.RunGuard(arm, resource, "0a1b2c3d", "verify_compatible_chat")
    fixture = proof_module.Fixture(arm, resource, "https://stub.example.com/openai/v1")
    await cut_off.start(fixture.require_untouched_gateway)
    await fixture.create(PROVIDER_KEY, None)

    @asynccontextmanager
    async def credential() -> AsyncIterator[FakeCredential]:
        yield FakeCredential()

    monkeypatch.setattr(proof_module, "AzureCliCredential", credential)
    monkeypatch.setattr(proof_module, "ArmClient", lambda _credential: build_arm_client(apim))
    # Neither the pretend model's address nor its secrets are needed.
    for name in ("MOSAIC_PROOF_PROVIDER_KEY", "MOSAIC_PROOF_READER_TOKEN"):
        monkeypatch.delenv(name, raising=False)

    def remove(run: str) -> Any:
        return proof_module.run(proof_module.parse(["--gateway", RESOURCE_ID, "--remove", run]))

    with pytest.raises(guard_module.GatewayBusy, match="0a1b2c3d"):
        await remove("ffffffff")
    assert await fixture.existing() != []
    assert await remove("0a1b2c3d") == 0
    assert await fixture.existing() == []
    assert f"namedValues/{guard_module.MARKER}" not in apim.written


@pytest.mark.parametrize("lost", [False, True])
async def test_a_run_holds_the_gateway_until_its_items_are_gone(
    lost: bool, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    apim = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS)
    guard_module = importlib.import_module("scripts.proof_guard")
    arm, resource = build_arm_client(apim), ApimResourceId.parse(RESOURCE_ID)
    held, path = f"namedValues/{guard_module.MARKER}", tmp_path / "report.json"
    fixture = proof_module.Fixture(arm, resource, "https://stub.example.com/openai/v1")

    @asynccontextmanager
    async def credential() -> AsyncIterator[FakeCredential]:
        yield FakeCredential()

    class Reader:
        def __init__(self, *_args: object) -> None:
            pass

        async def read_key(self, *_names: str) -> SecretStr:
            return SecretStr("a-key")

    async def never_answers(_self: Any, _enough: Any) -> bool:
        # Everything is written by now, and another run is still refused.
        with pytest.raises(guard_module.GatewayBusy, match="of verify_compatible_chat"):
            await guard_module.RunGuard(arm, resource, "ffffffff", "another_script").take()
        if lost:
            apim.written[held]["properties"]["value"] = "ffffffff another_script now"
        return False

    monkeypatch.setattr(proof_module, "AzureCliCredential", credential)
    monkeypatch.setattr(proof_module, "ArmClient", lambda _credential: build_arm_client(apim))
    monkeypatch.setattr(proof_module, "ApimCredentialClient", Reader)
    monkeypatch.setattr(proof_module.Proof, "until", never_answers)
    monkeypatch.setenv("MOSAIC_PROOF_PROVIDER_KEY", PROVIDER_KEY)
    monkeypatch.setenv("MOSAIC_PROOF_READER_TOKEN", READER)

    # Nothing was measured, so neither run passes.
    assert await proof_module.run(
        proof_module.parse(
            ["--gateway", RESOURCE_ID, "--stub-origin", "https://stub.example.com", "--run",
             "--report", str(path)]
        )
    ) == 1

    assert apim.writes[0] == ("PUT", held)
    assert json.loads(path.read_text(encoding="utf-8"))["removed"] is not lost
    if lost:
        # The other run uses the same names, so what's there may be its own.
        assert apim.write_paths("DELETE") == [] and held in apim.written
        assert len(await fixture.existing()) == 6
    else:
        assert apim.writes[-1] == ("DELETE", held) and held not in apim.written
        assert await fixture.existing() == []


def test_only_a_removal_can_leave_out_the_pretend_model() -> None:
    with pytest.raises(SystemExit):
        proof_module.parse(["--gateway", RESOURCE_ID, "--run"])
