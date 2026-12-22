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
from pathlib import Path
from typing import Any

import httpx
import pytest
from apim_double import CONTRIBUTOR_PERMISSIONS, RESOURCE_ID, FakeApim
from conftest import build_arm_client
from mosaic_api.domain import ApimResourceId, KeyVaultSecretId
from mosaic_api.integrations.chat_policy import CHAT_REMOVED_HEADERS
from mosaic_api.integrations.generative_protocols import validate_request
from mosaic_api.services.budget_gate import GATE_NAMED_VALUES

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
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


class FakeGateway(httpx.AsyncBaseTransport):
    """Does to a call what the published policy does, or skips one part to act as a bad gateway."""

    def __init__(self, stub: str, *, broken: str = "") -> None:
        self.stub, self.broken = stub, broken
        self.inner = httpx.AsyncHTTPTransport()
        self.used = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.host != "gateway.example.com":
            return await self.inner.handle_async_request(request)
        key = request.headers.get("ocp-apim-subscription-key")
        body = json.loads(await request.aread())
        if key is None:
            return httpx.Response(401)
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
        response = await self.inner.handle_async_request(
            httpx.Request(
                "POST",
                f"{self.stub}{stub_module.BASE_PATH}/chat/completions",
                headers=headers,
                json=body,
            )
        )
        if response.status_code == 302:
            if self.broken == "redirect":
                await self.inner.handle_async_request(httpx.Request("GET", f"{self.stub}/trap"))
            return httpx.Response(502)
        left = max(0, proof_module.TIGHT_TOKENS_PER_MINUTE - self.used)
        response.headers[proof_module.REMAINING] = str(left)
        return response


async def _proof(stub: str, broken: str = "") -> AsyncIterator[Any]:
    async with httpx.AsyncClient(transport=FakeGateway(stub, broken=broken)) as http:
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
        assert "6 kinds of call" in await proof.refused_before_forwarding()
        assert "events over" in await proof.streams_in_pieces()
        assert "502" in await proof.redirect_is_not_followed()
        monkeypatch.setattr(proof_module.asyncio, "sleep", no_wait)
        assert "429" in await proof.counts_reported_tokens()


async def test_a_gateway_that_forwards_caller_headers_or_follows_redirects_fails(
    stub: str,
) -> None:
    async for proof in _proof(stub, "headers"):
        with pytest.raises(proof_module.ProofFailed, match="cookie, openai-organization"):
            await proof.only_the_gateways_key()
    async for proof in _proof(stub, "redirect"):
        with pytest.raises(proof_module.ProofFailed, match="followed the redirect"):
            await proof.redirect_is_not_followed()


async def test_the_fixture_writes_one_publication_and_removes_all_of_it() -> None:
    apim = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS)
    for name in GATE_NAMED_VALUES:
        apim.seed(f"namedValues/{name}", {"properties": {"value": "none"}})
    fixture = proof_module.Fixture(
        build_arm_client(apim),
        ApimResourceId.parse(RESOURCE_ID),
        "https://stub.example.com/openai/v1",
    )

    await fixture.require_untouched_gateway()
    await fixture.create(SECRET)

    written = {path for path in apim.write_paths("PUT")}
    assert all(proof_module.NAME in path for path in written), written
    backend = apim.written[f"backends/{proof_module.NAME}"]["properties"]
    assert backend["url"] == "https://stub.example.com/openai/v1"
    with pytest.raises(proof_module.ProofFailed, match="Already on this gateway"):
        await fixture.require_untouched_gateway()
    assert await fixture.remove() == []
    assert all(proof_module.NAME in path for path in apim.write_paths("DELETE"))


async def test_a_gateway_without_mosaics_lists_is_left_alone() -> None:
    apim = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS)
    fixture = proof_module.Fixture(
        build_arm_client(apim), ApimResourceId.parse(RESOURCE_ID), "https://stub.example.com/v1"
    )
    with pytest.raises(proof_module.ProofFailed, match="won't add them"):
        await fixture.require_untouched_gateway()
    assert apim.write_paths("PUT") == []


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
