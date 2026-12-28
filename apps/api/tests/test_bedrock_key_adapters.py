"""The edges of the Bedrock key lifecycle: Key Vault, API Management, Cosmos DB and the routes."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import httpx
import pytest
from apim_double import RESOURCE_ID, FakeCredential
from azure.core import MatchConditions
from azure.core.credentials_async import AsyncTokenCredential
from azure.cosmos import exceptions
from azure.cosmos.aio import CosmosClient
from fastapi.testclient import TestClient
from key_vault_double import SECRET_NAME, SECRET_URI, VAULT_ID
from mosaic_api import main
from mosaic_api.bedrock_key_lifecycle import BedrockKeyRecord
from mosaic_api.config import Settings
from mosaic_api.domain import (
    ApimResourceId,
    AuditEvent,
    KeyVaultSecretId,
    ModelEndpoint,
    bedrock_key_id,
)
from mosaic_api.errors import ConflictError, UpstreamAuthorizationError, UpstreamError
from mosaic_api.integrations import key_vault
from mosaic_api.integrations.aoai.backend_key_access import KeyVaultLocator
from mosaic_api.integrations.apim import ApimWriter, ArmClient
from mosaic_api.integrations.key_vault import KeyVaultSecretWriter
from mosaic_api.integrations.mcp.credentials import KeyVaultSecretReader
from mosaic_api.main import create_app
from mosaic_api.repositories.cosmos_endpoints import CosmosModelEndpointRepository
from mosaic_api.services.model_access import SCOPE_LEASE_SECONDS
from pydantic import SecretStr
from test_model_deployments import DeploymentCosmos
from test_notification_repository import NotificationContainer

KEY = "fictional-key-VALUE-never-logged-1234"
ENDS = datetime(2026, 12, 22, 20, 40, tzinfo=UTC)
MANTLE = "https://bedrock-mantle.us-east-1.api.aws"
TENANT = "tenant-test"


def _client(handler: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _credential() -> AsyncTokenCredential:
    return cast(AsyncTokenCredential, FakeCredential())


async def _no_sleep(_seconds: float) -> None:
    return None


def _arm(handler: Any) -> ArmClient:
    return ArmClient(_credential(), client=_client(handler), sleep=_no_sleep)


class TestKeyVault:
    async def test_a_key_is_stored_with_the_date_it_ends(self) -> None:
        sent: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            sent.append(json.loads(request.content))
            return httpx.Response(200, json={"value": KEY})

        writer = KeyVaultSecretWriter(
            _credential(), "https://kv-contoso-ai.vault.azure.net", client=_client(handler)
        )
        secret = KeyVaultSecretId.parse(SECRET_URI)
        await writer.put(secret, SecretStr(KEY), tags={"a": "b"}, expires_at=ENDS)
        await writer.put(secret, SecretStr(KEY), tags={})
        assert sent[0]["attributes"] == {"enabled": True, "exp": int(ENDS.timestamp())}
        assert "attributes" not in sent[1]

    async def test_a_write_is_given_up_well_before_the_lease_ends(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assert key_vault.STORE_LIMIT_SECONDS <= SCOPE_LEASE_SECONDS / 2

        async def never(_request: httpx.Request) -> httpx.Response:
            await asyncio.sleep(60)
            raise AssertionError("unreachable")

        monkeypatch.setattr(key_vault, "STORE_LIMIT_SECONDS", 0.02)
        writer = KeyVaultSecretWriter(
            _credential(), "https://kv-contoso-ai.vault.azure.net", client=_client(never)
        )
        with pytest.raises(UpstreamError, match="can't tell whether it stored") as slow:
            await writer.put(KeyVaultSecretId.parse(SECRET_URI), SecretStr(KEY), tags={})
        assert KEY not in f"{slow.value} {slow.value.details}"

    async def test_a_version_is_read_with_its_dates_and_a_masked_value(self) -> None:
        created = ENDS - timedelta(hours=12)
        reader = KeyVaultSecretReader(_credential(), client=_client(lambda _: httpx.Response(
            200, json={
                "value": KEY, "id": f"{SECRET_URI}/0123456789abcdef0123456789abcdef",
                "attributes": {
                    "created": int(created.timestamp()), "exp": int(ENDS.timestamp()),
                },
                "tags": {"mosaicRenewal": "renewal_1", "odd": 3},
            },
        )))
        found = await reader.read_version(SECRET_URI)
        assert found.version == "0123456789abcdef0123456789abcdef"
        assert (found.created_at, found.expires_at) == (created, ENDS)
        assert found.tags == {"mosaicRenewal": "renewal_1"}
        assert found.value.get_secret_value() == KEY
        assert KEY not in repr(found)
        assert await reader.read(SECRET_URI) == KEY

    @pytest.mark.parametrize("attributes", [None, {}, {"exp": True, "created": "x"}, {"exp": -1}])
    async def test_missing_dates_are_unknown(self, attributes: object) -> None:
        reader = KeyVaultSecretReader(_credential(), client=_client(
            lambda _: httpx.Response(200, json={"value": KEY, "attributes": attributes})
        ))
        found = await reader.read_version(SECRET_URI)
        assert (found.version, found.created_at, found.expires_at) == (None, None, None)

    async def test_resource_manager_describes_a_secret_without_its_value(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.path == f"{VAULT_ID}/secrets/{SECRET_NAME}"
            return httpx.Response(200, json={"properties": {
                "secretUriWithVersion": f"{SECRET_URI}/version-2",
                "attributes": {"created": 1_766_392_800, "exp": int(ENDS.timestamp())},
            }})

        dates = await KeyVaultLocator(_arm(handler)).client(VAULT_ID).secret_dates(SECRET_NAME)
        assert dates is not None
        assert (dates.version, dates.expires_at) == ("version-2", ENDS)

    @pytest.mark.parametrize("status", [403, 404])
    async def test_a_secret_it_cant_describe_is_unknown(self, status: int) -> None:
        client = KeyVaultLocator(
            _arm(lambda _: httpx.Response(status, json={"error": {"message": "no"}}))
        ).client(VAULT_ID)
        assert await client.secret_dates(SECRET_NAME) is None


class TestGatewayRefresh:
    @pytest.mark.parametrize("status", [200, 202])
    async def test_it_asks_for_one_named_value(self, status: int) -> None:
        seen: list[tuple[str, str]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append((request.method, request.url.path))
            return httpx.Response(status, json={"properties": {"value": KEY}})

        writer = ApimWriter(_arm(handler), ApimResourceId.parse(RESOURCE_ID))
        assert await writer.refresh_named_value("mosaic-key") is None
        assert seen == [("POST", f"{RESOURCE_ID}/namedValues/mosaic-key/refreshSecret")]

    async def test_a_refusal_never_repeats_the_answer(self) -> None:
        writer = ApimWriter(
            _arm(lambda _: httpx.Response(403, json={"error": {"message": KEY}})),
            ApimResourceId.parse(RESOURCE_ID),
        )
        with pytest.raises(UpstreamAuthorizationError) as refused:
            await writer.refresh_named_value("mosaic-key")
        assert KEY not in f"{refused.value} {refused.value.details}"


def _record(**changes: Any) -> BedrockKeyRecord:
    return BedrockKeyRecord(
        id=bedrock_key_id("endpoint-1"), tenant_id=TENANT, endpoint_id="endpoint-1", **changes
    )


def _event(name: str) -> AuditEvent:
    return AuditEvent(
        id=name, tenant_id=TENANT, action="bedrockKey.renewed", resource_type="modelEndpoint",
        resource_id="endpoint-1", actor_object_id="system:bedrock-key-renewal",
    )


class _SyncContainer(NotificationContainer):
    async def replace_item(
        self, *, item: str, body: dict[str, Any], etag: str, match_condition: MatchConditions
    ) -> dict[str, Any]:
        assert match_condition == MatchConditions.IfNotModified
        current = self.items.get((body["tenantId"], item))
        if current is None or current["_etag"] != etag:
            raise exceptions.CosmosAccessConditionFailedError(status_code=412)
        self.version += 1
        self.items[body["tenantId"], item] = {**body, "_etag": str(self.version)}
        return self.items[body["tenantId"], item]


async def test_cosmos_keeps_one_record_and_refuses_a_stale_write() -> None:
    cosmos = DeploymentCosmos()
    cosmos.containers["sync"] = _SyncContainer()
    repository = CosmosModelEndpointRepository(
        cast(CosmosClient, cosmos), "mosaic", "desired", "audit", "sync", "observed"
    )
    assert await repository.get_bedrock_key(TENANT, "endpoint-1") is None
    first = await repository.save_bedrock_key(_record())
    with pytest.raises(ConflictError):
        await repository.save_bedrock_key(_record())
    second = await repository.save_bedrock_key(
        first.model_copy(update={"renews": True, "role_arn": "arn"}), _event("audit-1")
    )
    with pytest.raises(ConflictError):
        await repository.save_bedrock_key(first)
    third = await repository.save_bedrock_key(second.model_copy(update={"renews": False}))
    with pytest.raises(ConflictError):
        await repository.save_bedrock_key(second)
    stored = await repository.get_bedrock_key(TENANT, "endpoint-1")
    assert stored is not None
    assert (stored.renews, stored.role_arn, stored.etag) == (False, "arn", third.etag)
    assert await repository.get_bedrock_key("another-tenant", "endpoint-1") is None


class TestRoutes:
    @pytest.fixture(autouse=True)
    def azure_has_neither(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """No subscription to look for the vault in, and no such secret in it."""

        def answer(status: int) -> httpx.AsyncClient:
            return _client(lambda _: httpx.Response(status, json={"value": []}))

        monkeypatch.setattr(
            main, "ArmClient", lambda credential: ArmClient(credential, client=answer(200))
        )
        monkeypatch.setattr(
            main,
            "KeyVaultSecretReader",
            lambda credential: KeyVaultSecretReader(credential, client=answer(404)),
        )

    def register(self, client: TestClient) -> str:
        answer = client.post("/api/v1/model-endpoints", json={
            "endpoint": MANTLE, "name": "Bedrock", "credentialSecretUri": SECRET_URI,
            "provider": "awsBedrock",
        })
        assert answer.status_code == 201, answer.text
        return str(answer.json()["id"])

    def test_a_registered_endpoint_is_listed_and_forgotten_with_it(
        self, settings: Settings
    ) -> None:
        app = create_app(settings)
        with TestClient(app) as client:
            endpoint_id = self.register(client)
            [view] = client.get("/api/v1/bedrock-keys").json()
            assert view["endpointId"] == endpoint_id
            assert view["renewal"] == "ownSecret"
            assert "version" not in json.dumps(view)
            assert "vault.azure.net" not in json.dumps(view)
            assert client.delete(f"/api/v1/model-endpoints/{endpoint_id}").status_code == 204
            assert client.get("/api/v1/bedrock-keys").json() == []

    def test_what_cant_be_done_says_why(self, client: TestClient) -> None:
        endpoint_id = self.register(client)
        base = f"/api/v1/bedrock-keys/{endpoint_id}"
        role = {"roleArn": "arn:aws:iam::111122223333:role/mosaic"}
        assert client.put(f"{base}/renewal", json=role).json()["details"]["reason"] == (
            "ownSecret"
        )
        assert client.post(f"{base}/check").json()["details"]["reason"] == "noModel"
        assert client.post(f"{base}/renew").status_code == 409
        assert client.put(f"{base}/renewal", json={"roleArn": "x"}).status_code == 422
        assert client.delete(f"{base}/renewal").status_code == 200
        assert client.post("/api/v1/bedrock-keys/missing/refresh").status_code == 404
        assert client.post("/api/v1/bedrock-keys/missing/look").status_code == 404


def test_a_record_holds_nothing_that_identifies_the_secret() -> None:
    fields = set(BedrockKeyRecord.model_fields) | set(ModelEndpoint.model_fields)
    assert not {name for name in fields if "secret" in name or name in {"value", "api_key"}}
