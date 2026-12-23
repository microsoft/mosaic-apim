"""What the Key Vault writer accepts as proof that Key Vault stored or deleted a key (ADR 0021).

MOSAIC follows no redirects, so only a 2xx answer confirms the operation. Treating a 3xx as success
would register an endpoint whose secret was never written, or forget one whose secret is still live.
"""

import json
from typing import Any

import httpx
import pytest
from apim_double import FakeCredential
from mosaic_api.errors import DomainError, UpstreamError
from mosaic_api.integrations.key_vault import KeyVaultSecretWriter, SecretMaybeStoredError
from pydantic import SecretStr

KEY = "fictional-key-VALUE-never-logged-1234"
VAULT_URI = "https://kv-contoso-ai.vault.azure.net"


def _fails_with(error: type[httpx.TransportError]) -> Any:
    def handler(request: httpx.Request) -> httpx.Response:
        raise error(f"about {KEY}", request=request)

    return handler


class TestWriter:
    def writer(self, handler: Any) -> KeyVaultSecretWriter:
        return KeyVaultSecretWriter(
            FakeCredential(),  # type: ignore[arg-type]
            f"{VAULT_URI}/",
            client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        )

    @pytest.mark.parametrize("error", [
        httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout,
    ])
    async def test_a_request_that_never_left_stored_nothing(
        self, error: type[httpx.TransportError]
    ) -> None:
        writer = self.writer(_fails_with(error))
        with pytest.raises(UpstreamError, match="Nothing was stored") as failed:
            await writer.put(writer.new_secret("mosaic-apikey-x-0a1b2c3d"), SecretStr(KEY), tags={})
        assert KEY not in str(failed.value)

    @pytest.mark.parametrize("error", [
        httpx.ReadTimeout, httpx.ReadError, httpx.WriteError, httpx.RemoteProtocolError,
    ])
    async def test_a_lost_answer_is_never_called_nothing_stored(
        self, error: type[httpx.TransportError]
    ) -> None:
        writer = self.writer(_fails_with(error))
        with pytest.raises(UpstreamError, match="can't tell whether it stored") as failed:
            await writer.put(writer.new_secret("mosaic-apikey-x-0a1b2c3d"), SecretStr(KEY), tags={})
        assert "Nothing was stored" not in str(failed.value)
        assert KEY not in f"{failed.value} {failed.value.details}"

    @pytest.mark.parametrize(("answer", "unsure"), [
        # The request never left, or Key Vault turned it down.
        (httpx.ConnectError, False), (httpx.ConnectTimeout, False), (httpx.PoolTimeout, False),
        (400, False), (401, False), (403, False), (404, False), (409, False), (429, False),
        # It may have stored the secret first, or still may.
        (httpx.ReadTimeout, True), (httpx.ReadError, True), (httpx.WriteError, True),
        (302, True), (408, True), (500, True), (502, True), (503, True), (504, True),
    ])
    async def test_the_type_says_whether_the_secret_may_be_there(
        self, answer: int | type[httpx.TransportError], unsure: bool
    ) -> None:
        writer = self.writer(
            (lambda _: httpx.Response(answer)) if isinstance(answer, int) else _fails_with(answer)
        )
        with pytest.raises(DomainError) as failed:
            await writer.put(writer.new_secret("mosaic-apikey-x-0a1b2c3d"), SecretStr(KEY), tags={})
        assert isinstance(failed.value, SecretMaybeStoredError) is unsure

    @pytest.mark.parametrize("status", [301, 302, 307])
    async def test_a_redirect_never_counts_as_a_stored_key(self, status: int) -> None:
        writer = self.writer(lambda _: httpx.Response(status, json={"value": KEY}))

        with pytest.raises(UpstreamError) as refused:
            await writer.put(writer.new_secret("mosaic-apikey-x-0a1b2c3d"), SecretStr(KEY), tags={})

        assert "redirect" in str(refused.value)
        assert "stored" in str(refused.value)
        assert KEY not in str(refused.value)
        assert KEY not in json.dumps(refused.value.details)

    async def test_a_successful_put_still_succeeds(self) -> None:
        writer = self.writer(lambda _: httpx.Response(200, json={"value": KEY}))

        await writer.put(writer.new_secret("mosaic-apikey-x-0a1b2c3d"), SecretStr(KEY), tags={})

    @pytest.mark.parametrize("status", [301, 302, 307])
    async def test_a_redirect_never_counts_as_a_deleted_key(self, status: int) -> None:
        writer = self.writer(lambda _: httpx.Response(status, json={"value": KEY}))

        with pytest.raises(UpstreamError) as refused:
            await writer.delete(writer.new_secret("mosaic-apikey-x-0a1b2c3d"))

        assert "redirect" in str(refused.value)
        assert "deleted" in str(refused.value)
        assert KEY not in str(refused.value)
        assert KEY not in json.dumps(refused.value.details)

    @pytest.mark.parametrize(("status", "deleted"), [(200, True), (404, False)])
    async def test_delete_keeps_success_and_already_gone_behaviour(
        self, status: int, deleted: bool
    ) -> None:
        writer = self.writer(lambda _: httpx.Response(status, json={}))

        assert await writer.delete(writer.new_secret("mosaic-apikey-x-0a1b2c3d")) is deleted
