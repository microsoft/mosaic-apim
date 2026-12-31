"""A Bedrock key's life: read, made, stored, picked up, checked, renewed and lost (issue #191).

These drive the real service, AWS sign-in and key check. AWS, Key Vault and API Management are
in-process doubles and the clock is the test's, so nothing here reaches a network.
"""

import asyncio
import base64
import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import httpx
import pytest
from azure.core.credentials import AccessToken
from azure.core.credentials_async import AsyncTokenCredential
from fastapi.testclient import TestClient
from mosaic_api.bedrock_key_lifecycle import (
    RENEW_LEAD,
    RETRY_WINDOW,
    SAFE_MARGIN,
    BedrockKeyFacts,
    BedrockKeyRecord,
    BedrockKeyStatus,
    KeyCheckAnswer,
    KeyOrigin,
    RenewalSwitch,
    key_status,
    retry_delay,
)
from mosaic_api.config import AuthMode, Environment, RepositoryBackend, Settings
from mosaic_api.domain import (
    ApiShape,
    AuditEvent,
    CredentialReference,
    DeclaredDeployment,
    EndpointAuthMode,
    Gateway,
    GatewayCapabilities,
    KeyVaultSecretId,
    ManagementMode,
    ModelEndpoint,
    ModelEndpointCreate,
    ModelProvider,
    Publication,
    PublishedResource,
    PublishedResourceKind,
    bedrock_key_id,
)
from mosaic_api.errors import ConflictError, DomainError, UpstreamError, ValidationError
from mosaic_api.integrations.aoai.backend_key_access import SecretDates
from mosaic_api.integrations.aws_federation import AwsRole, AwsRoleSignIn, KeyStepError
from mosaic_api.integrations.bedrock_key_check import BedrockKeyCheck
from mosaic_api.integrations.bedrock_keys import (
    KEY_PREFIX,
    make_short_term_key,
    presigned_query,
    read_key_dates,
)
from mosaic_api.integrations.billing_aws import AwsSessionCredentials
from mosaic_api.integrations.key_vault import SecretMaybeStoredError
from mosaic_api.integrations.mcp.credentials import SecretVersion
from mosaic_api.main import create_app
from mosaic_api.repositories import InMemoryGatewayRepository, InMemoryModelEndpointRepository
from mosaic_api.services.bedrock_keys import RENEWAL_TAG, BedrockKeyService
from mosaic_api.services.directory import Actor
from mosaic_api.services.model_access import endpoint_mutation_scope
from pydantic import SecretStr
from structlog.testing import capture_logs

TENANT = "tenant-test"
ACTOR = Actor(object_id="admin-object-id", tenant_id=TENANT)
START = datetime(2026, 12, 22, 8, 40, tzinfo=UTC)
MANTLE = "https://bedrock-mantle.us-east-1.api.aws"
RUNTIME = "https://bedrock-runtime.us-east-1.amazonaws.com"
ROLE = "arn:aws:iam::111122223333:role/mosaic-bedrock-keys"
MODEL = "anthropic.claude-sonnet-5"
SECRET_URI = "https://kv-contoso-ai.vault.azure.net/secrets/mosaic-apikey-bedrock"
NAMED_VALUE = "mosaic-bedrock-key"
RESOURCE_ID = (
    "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-contoso-dev"
    "/providers/Microsoft.ApiManagement/service/apim-contoso-dev"
)
# Fictional, and recognisable: no test may find one of these anywhere MOSAIC writes.
ACCESS_KEY = "ASIAFICTIONALACCESS0"
SECRET_KEY = "fictional-SECRET-access-key-value-000001"
SESSION_TOKEN = "fictional-SESSION-token/" + "x" * 900
LONG_TERM_KEY = "ABSKfictional-LONG-term-key-value-000001"
AUDIENCE = "api://11111111-2222-3333-4444-555555555555"
SETTING = "MOSAIC_AWS_FEDERATION_AUDIENCE"
# None of these may ever be asked of Entra to sign in to AWS.
REFUSED_AUDIENCES = (
    "", "  ", "contoso", "api://", "https://management.azure.com",
    "https://graph.microsoft.com/.default", "11111111-2222-3333-4444-555555555555",
    "api://AzureADTokenExchange", "API://azureadtokenexchange",
    "api://AzureADTokenExchange/.default", "api://AzureADTokenExchangeUSGov",
    "api://" + "a" * 600,
)
CLAIMS = {
    "iss": f"https://sts.windows.net/{TENANT}/", "aud": "fictional-audience", "sub": "mosaic-id",
    "ver": "1.0",
}
# What tells AWS to compare the caller and not the audience. Either alone is enough to refuse.
VERSION_2 = (
    {"ver": "2.0", "azp": "identity-client-id", "aud": "app-id",
     "iss": f"https://login.microsoftonline.com/{TENANT}/v2.0"},
    {"azp": "identity-client-id"}, {"azp": ""}, {"ver": "2.0"},
)


def entra_token(**claims: str) -> str:
    body = base64.urlsafe_b64encode(json.dumps({**CLAIMS, **claims}).encode()).decode()
    return f"header.{body.rstrip('=')}.fictional-ENTRA-signature"


ENTRA_TOKEN = entra_token()
SECRETS = (ACCESS_KEY, SECRET_KEY, SESSION_TOKEN[:40], LONG_TERM_KEY, "ENTRA-signature", KEY_PREFIX)


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now

    def forward(self, **parts: float) -> datetime:
        self.now += timedelta(**parts)
        return self.now


class Vault:
    """One Key Vault secret and its versions, written and read as MOSAIC does."""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.versions: list[SecretVersion] = []
        self.reads = 0
        self.read_error: DomainError | None = None
        self.put_error: DomainError | None = None
        # Key Vault stores the key, and MOSAIC never hears that it did.
        self.answer_lost = False

    def paste(self, value: str, **details: Any) -> None:
        self.versions.append(SecretVersion(
            SecretStr(value), version=f"version-{len(self.versions) + 1}",
            created_at=self.clock().replace(microsecond=0), **details,
        ))

    async def read_version(self, uri: str) -> SecretVersion:
        self.reads += 1
        if self.read_error is not None:
            raise self.read_error
        if uri != SECRET_URI or not self.versions:
            raise ValidationError("That Key Vault secret does not exist.")
        return self.versions[-1]

    async def put(
        self, secret: KeyVaultSecretId, value: SecretStr, *, tags: dict[str, str],
        expires_at: datetime | None = None,
    ) -> None:
        assert secret.versionless == SECRET_URI
        if self.put_error is not None:
            raise self.put_error
        self.paste(value.get_secret_value(), tags=dict(tags), expires_at=expires_at)
        if self.answer_lost:
            raise SecretMaybeStoredError("MOSAIC lost touch with Key Vault.")

    @property
    def made_by_mosaic(self) -> int:
        return sum(RENEWAL_TAG in version.tags for version in self.versions)


class Apim:
    """What API Management says about one named value, and the refreshes it's asked for."""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.last_read: datetime | None = None
        self.code = "Success"
        # The secret the published route names.
        self.secret = SECRET_URI
        # Someone deleted the named value, or typed a plain value into it.
        self.deleted = self.plain = False
        # Whether a requested refresh happens at once. Microsoft gives no figure for it.
        self.prompt = True
        self.asked: list[datetime] = []
        self.refresh_error: DomainError | None = None
        self.read_error: DomainError | None = None

    async def get_named_value(self, name: str) -> dict[str, Any] | None:
        assert name == NAMED_VALUE
        if self.read_error is not None:
            raise self.read_error
        if self.deleted:
            return None
        if self.plain:
            return {"properties": {"displayName": name, "secret": True}}
        status: dict[str, Any] = {"code": self.code, "message": f"about {SECRET_URI}"}
        if self.last_read is not None:
            status["timeStampUtc"] = self.last_read.strftime("%Y-%m-%dT%H:%M:%SZ")
        return {"properties": {"keyVault": {"secretIdentifier": self.secret, "lastStatus": status}}}

    async def refresh_named_value(self, name: str) -> None:
        assert name == NAMED_VALUE
        if self.refresh_error is not None:
            raise self.refresh_error
        self.asked.append(self.clock())
        if self.prompt:
            # A moment after the key was stored, as it would be.
            self.last_read = self.clock() + timedelta(seconds=1)


class Entra:
    def __init__(self, token: str = ENTRA_TOKEN) -> None:
        self.token = token
        self.asked = 0

    async def get_token(self, *scopes: str, **_: Any) -> AccessToken:
        assert scopes == (f"{AUDIENCE}/.default",)
        self.asked += 1
        return AccessToken(self.token, 0)


class Aws:
    """STS and the token-counting route."""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.session = timedelta(hours=12)
        self.sts_error: tuple[int, str] | None = None
        self.sts_down = False
        self.count_status = 200
        self.sign_ins: list[dict[str, str]] = []
        self.counts: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.host.startswith("sts."):
            if self.sts_down:
                raise httpx.ConnectError(f"refused with {ENTRA_TOKEN}")
            self.sign_ins.append(dict(httpx.QueryParams(request.content.decode())))
            if self.sts_error is not None:
                status, code = self.sts_error
                return httpx.Response(status, text=(
                    '<ErrorResponse xmlns="https://sts.amazonaws.com/doc/2011-06-15/"><Error>'
                    f"<Code>{code}</Code><Message>{ENTRA_TOKEN}</Message></Error></ErrorResponse>"
                ))
            ends = (self.clock() + self.session).strftime("%Y-%m-%dT%H:%M:%SZ")
            return httpx.Response(200, text=(
                '<AssumeRoleWithWebIdentityResponse xmlns="https://sts.amazonaws.com/doc/'
                '2011-06-15/"><AssumeRoleWithWebIdentityResult><Credentials>'
                f"<AccessKeyId>{ACCESS_KEY}</AccessKeyId>"
                f"<SecretAccessKey>{SECRET_KEY}</SecretAccessKey>"
                f"<SessionToken>{SESSION_TOKEN}</SessionToken><Expiration>{ends}</Expiration>"
                "</Credentials></AssumeRoleWithWebIdentityResult>"
                "</AssumeRoleWithWebIdentityResponse>"
            ))
        self.counts.append(request)
        return httpx.Response(self.count_status, json={"echo": request.headers["x-api-key"]})


def _event(resource_id: str) -> AuditEvent:
    return AuditEvent(
        id=f"audit-{resource_id}", tenant_id=TENANT, action="test", resource_type="test",
        resource_id=resource_id, actor_object_id="test",
    )


class World:
    def __init__(self) -> None:
        self.clock = Clock()
        self.vault = Vault(self.clock)
        self.apim = Apim(self.clock)
        self.aws = Aws(self.clock)
        self.endpoints = InMemoryModelEndpointRepository()
        self.gateways = InMemoryGatewayRepository()
        self.billing_roles: set[str] = set()
        self.government: SecretDates | None = None
        self.http = httpx.AsyncClient(transport=httpx.MockTransport(self.aws.handler))
        self.entra = Entra()
        self.audience = AUDIENCE
        self.service = self.start()

    def start(self) -> BedrockKeyService:
        """MOSAIC as it is after a restart: the same stores, nothing remembered."""

        async def billing(_tenant: str) -> set[str]:
            return self.billing_roles

        world = self

        class Locator:
            async def locate(self, _name: str) -> str:
                return "vault"

            def client(self, _vault: str) -> "Locator":
                return self

            async def secret_dates(self, _name: str) -> SecretDates | None:
                return world.government

        return BedrockKeyService(
            self.endpoints, self.gateways,
            secret_reader=self.vault.read_version,
            key_store=self.vault,
            sign_in=AwsRoleSignIn(
                cast(AsyncTokenCredential, self.entra), audience=self.audience, client=self.http,
            ),
            key_check=BedrockKeyCheck(self.http),
            client_factory=lambda _resource: cast(Any, self.apim),
            writer_factory=lambda _resource: cast(Any, self.apim),
            vault_locator_factory=lambda _context: cast(Any, Locator()),
            billing_roles=billing,
            tenant_id=TENANT,
            clock=self.clock,
            pause=self.pause,
        )

    async def add(
        self, endpoint_id: str = "endpoint-east", *, url: str = MANTLE, published: bool = True,
        **changes: Any,
    ) -> ModelEndpoint:
        endpoint = ModelEndpoint.model_validate({
            "id": endpoint_id, "tenant_id": TENANT, "name": endpoint_id,
            "provider": ModelProvider.AWS_BEDROCK, "endpoint": url,
            "auth_mode": EndpointAuthMode.API_KEY, "key_stored_by_mosaic": True,
            "credential_reference_id": f"credential-{endpoint_id}",
            "declared_deployments": [DeclaredDeployment(
                deployment_name=MODEL, model_name="claude-sonnet-5",
                api_shape=ApiShape.ANTHROPIC_MESSAGES,
            )],
            **changes,
        })
        await self.endpoints.create_endpoint(endpoint, _event(endpoint_id))
        await self.endpoints.save_credential(
            CredentialReference(
                id=f"credential-{endpoint_id}", tenant_id=TENANT, name="key",
                secret_uri=cast(Any, SECRET_URI),
            ),
            _event(f"credential-{endpoint_id}"),
        )
        if published:
            await self.add_gateway()
            await self.gateways.save_publication(
                Publication(
                    id="publication", tenant_id=TENANT, gateway_id="gateway",
                    model_endpoint_id=endpoint_id, deployment_name=MODEL,
                    provider=ModelProvider.AWS_BEDROCK, display_name="Claude", api_name="claude",
                    api_path="claude", backend_name="claude", fragment_name="claude",
                    product_name="claude", subscription_name="claude", shape_version="1",
                    backend_key_name=NAMED_VALUE,
                    resources=[PublishedResource(
                        kind=PublishedResourceKind.NAMED_VALUE, name=NAMED_VALUE,
                        resource_id=f"{RESOURCE_ID}/namedValues/{NAMED_VALUE}",
                    )],
                ),
                _event("publication"),
            )
        return endpoint

    async def pause(self, seconds: float) -> None:
        self.clock.forward(seconds=seconds)

    async def follow(self, endpoint_id: str = "endpoint-east") -> None:
        """Renewal is on for this endpoint, so MOSAIC follows its key. It made none of them yet."""

        endpoint = await self.endpoints.get_endpoint(TENANT, endpoint_id)
        assert endpoint is not None
        await self.endpoints.save_bedrock_key(self.service._blank(endpoint).model_copy(update={
            "renews": True, "role_arn": ROLE, "renews_since": self.clock(), "setting_id": "setting",
        }))

    async def add_gateway(self) -> None:
        await self.gateways.create_gateway(
            Gateway(
                id="gateway", tenant_id=TENANT, name="Contoso AI Gateway",
                azure_resource_id=RESOURCE_ID,
                subscription_id="00000000-0000-0000-0000-000000000000",
                resource_group="rg-contoso-dev", service_name="apim-contoso-dev",
                management_mode=ManagementMode.MANAGE, capabilities=GatewayCapabilities(),
            ),
            _event("gateway"),
        )

    async def record(self, endpoint_id: str = "endpoint-east") -> BedrockKeyRecord:
        record = await self.endpoints.get_bedrock_key(TENANT, endpoint_id)
        assert record is not None
        return record

    async def view(self) -> Any:
        [view] = await self.service.list_keys(ACTOR)
        return view

    async def status(self) -> str:
        return str((await self.view()).status)

    async def renewing(self) -> None:
        """An endpoint whose pasted key MOSAIC took over at ``START``."""

        await self.add()
        self.vault.paste(LONG_TERM_KEY)
        await self.service.turn_on(ACTOR, "endpoint-east", ROLE)


@pytest.fixture
def world() -> World:
    return World()


def short_term(clock: Clock, hours: float = 12) -> str:
    value, _ = make_short_term_key(
        AwsSessionCredentials(ACCESS_KEY, SECRET_KEY, SESSION_TOKEN), region="us-east-1",
        now=clock(), session_ends=clock() + timedelta(hours=hours),
    )
    return value.get_secret_value()


class TestTiming:
    def test_the_lead_adds_the_gateways_refresh_the_clock_and_the_retry_window(self) -> None:
        assert timedelta(hours=4, minutes=5) == SAFE_MARGIN
        assert timedelta(hours=6, minutes=5) == RENEW_LEAD

    def test_retries_slow_down_and_many_fit_before_the_safe_line(self) -> None:
        assert [retry_delay(n) / timedelta(minutes=1) for n in range(1, 8)] == [
            1, 2, 4, 8, 15, 15, 15,
        ]
        spent, tries = timedelta(0), 1
        while spent + retry_delay(tries) <= RETRY_WINDOW:
            spent += retry_delay(tries)
            tries += 1
        assert tries >= 9

    @pytest.mark.parametrize(
        ("left", "status"),
        [
            (RENEW_LEAD + timedelta(seconds=1), BedrockKeyStatus.CURRENT),
            (RENEW_LEAD, BedrockKeyStatus.RENEW_NOW),
            (SAFE_MARGIN + timedelta(seconds=1), BedrockKeyStatus.RENEW_NOW),
            (SAFE_MARGIN, BedrockKeyStatus.AT_RISK),
            (timedelta(seconds=1), BedrockKeyStatus.AT_RISK),
            (timedelta(0), BedrockKeyStatus.EXPIRED),
        ],
    )
    def test_a_key_someone_renews_by_hand(
        self, left: timedelta, status: BedrockKeyStatus
    ) -> None:
        record = BedrockKeyRecord(
            id="r", tenant_id=TENANT, endpoint_id="e",
            key=BedrockKeyFacts(origin=KeyOrigin.PASTED, expires_at=START + left),
        )
        assert key_status(record, START) == status


class TestKeyFormat:
    def test_signing_matches_the_example_aws_publishes(self) -> None:
        # AWS's documented presigned request: Signature Version 4, query parameters, S3 GET Object.
        query = presigned_query(
            method="GET", host="examplebucket.s3.amazonaws.com", path="/test.txt", operation=[],
            credentials=AwsSessionCredentials(
                "AKIAIOSFODNN7EXAMPLE", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
            ),
            region="us-east-1", service="s3", now=datetime(2013, 5, 24, tzinfo=UTC),
            expires=timedelta(days=1), payload_hash="UNSIGNED-PAYLOAD",
        )
        assert query.endswith(
            "X-Amz-Signature=aeeed9bbccd4d02ee5c0109b86d86835f995330da4c265957d157751f604d404"
        )

    def test_a_key_carries_its_region_dates_and_version(self) -> None:
        key = short_term(Clock())
        request = base64.b64decode(key.removeprefix(KEY_PREFIX)).decode()
        assert request.startswith("bedrock.amazonaws.com/?Action=CallWithBearerToken&X-Amz-Alg")
        assert request.endswith("&Version=1")
        assert f"{ACCESS_KEY}%2F20261222%2Fus-east-1%2Fbedrock%2Faws4_request" in request
        assert "X-Amz-Expires=43200" in request
        dates = read_key_dates(key)
        assert dates is not None
        assert (dates.made_at, dates.expires_at) == (START, START + timedelta(hours=12))

    def test_a_key_never_outlasts_its_session(self) -> None:
        dates = read_key_dates(short_term(Clock(), hours=7))
        assert dates is not None
        assert dates.expires_at == START + timedelta(hours=7)

    @pytest.mark.parametrize("value", [
        LONG_TERM_KEY, "", KEY_PREFIX, KEY_PREFIX + "!!!", KEY_PREFIX + "QUJD",
        KEY_PREFIX + base64.b64encode(
            b"h/?X-Amz-Date=20261222T084000Z&X-Amz-Expires=999999"
        ).decode(),
    ])
    def test_anything_else_has_no_dates(self, value: str) -> None:
        assert read_key_dates(value) is None

    def test_a_short_term_key_from_a_role_fits_a_bedrock_endpoint_only(self) -> None:
        key = short_term(Clock())
        assert len(key) > 512
        model = {"deploymentName": MODEL, "modelName": "claude-sonnet-5",
                 "apiShape": "anthropicMessages"}
        ModelEndpointCreate.model_validate(
            {"endpoint": MANTLE, "apiKey": key, "deployments": [model]}
        )
        with pytest.raises(ValueError, match="16 to 512") as refused:
            ModelEndpointCreate.model_validate(
                {"endpoint": "https://fabrikam.openai.azure.com", "apiKey": key}
            )
        assert key not in str(refused.value)

    @pytest.mark.parametrize("broken", ["x" * 700 + "\n" + "x" * 700, "x" * 4097])
    def test_a_long_key_that_cant_be_used_is_told_the_longer_limit(self, broken: str) -> None:
        with pytest.raises(ValueError, match="16 to 4096"):
            ModelEndpointCreate.model_validate({"endpoint": MANTLE, "apiKey": broken})


class TestSignIn:
    async def test_it_asks_for_a_twelve_hour_session_in_the_region(self, world: World) -> None:
        await world.renewing()
        [sent] = world.aws.sign_ins
        assert sent["RoleArn"] == ROLE
        assert sent["DurationSeconds"] == "43200"
        assert sent["WebIdentityToken"] == ENTRA_TOKEN

    @pytest.mark.parametrize(("value", "region"), [
        ("arn:aws:iam::111122223333:user/someone", "us-east-1"),
        ("arn:aws:iam::1:role/x", "us-east-1"),
        ("https://example.com", "us-east-1"),
        (ROLE, "us-gov-west-1"),
        ("arn:aws-us-gov:iam::111122223333:role/x", "us-east-1"),
    ])
    def test_it_takes_only_a_role_in_the_right_part_of_aws(self, value: str, region: str) -> None:
        with pytest.raises(ValueError, match="role"):
            AwsRole.parse(value, region=region)

    @pytest.mark.parametrize("body", [
        "", "not xml", "<a/>", "<!DOCTYPE x [<!ENTITY a 'b'>]><a>&a;</a>",
    ])
    async def test_an_incomplete_answer_is_a_failure(self, body: str) -> None:
        client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _request: httpx.Response(200, text=body))
        )
        sign_in = AwsRoleSignIn(
            cast(AsyncTokenCredential, Entra()), audience=AUDIENCE,
            client=client,
        )
        with pytest.raises(KeyStepError, match="complete session"):
            await sign_in.session(AwsRole.parse(ROLE, region="us-east-1"), region="us-east-1",
                                  name="x")

    async def test_renewal_sends_one_request_as_soon_as_it_has_the_token(
        self, world: World, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Only reading a model list has something to check in between."""

        await world.add()
        world.vault.paste(LONG_TERM_KEY)
        world.clock.forward(minutes=1)
        steps: list[Any] = []
        answer, handle = Entra.get_token, world.aws.handler

        async def token(self: Entra, *scopes: str, **options: Any) -> AccessToken:
            steps.append("token")
            return await answer(self, *scopes, **options)

        def aws(request: httpx.Request) -> httpx.Response:
            if request.url.host.startswith("sts."):
                steps.append((
                    request.method, str(request.url), request.headers["accept"],
                    dict(httpx.QueryParams(request.content.decode())),
                ))
            return handle(request)

        monkeypatch.setattr(Entra, "get_token", token)
        world.http = httpx.AsyncClient(transport=httpx.MockTransport(aws))
        world.service = world.start()
        await world.service.turn_on(ACTOR, "endpoint-east", ROLE)
        assert steps == ["token", (
            "POST", "https://sts.us-east-1.amazonaws.com/", "application/xml", {
                "Action": "AssumeRoleWithWebIdentity",
                "Version": "2011-06-15",
                "RoleArn": ROLE,
                "RoleSessionName": "mosaic-bedrock-ndpoint-east",
                "WebIdentityToken": ENTRA_TOKEN,
                "DurationSeconds": "43200",
            },
        )]

    async def test_a_check_that_refuses_stops_the_request_to_aws(self) -> None:
        steps: list[str] = []

        class Credential(Entra):
            async def get_token(self, *scopes: str, **options: Any) -> AccessToken:
                steps.append("token")
                return await super().get_token(*scopes, **options)

        def aws(_request: httpx.Request) -> httpx.Response:
            steps.append("aws")
            return httpx.Response(500)

        async def refuse() -> None:
            steps.append("check")
            raise ConflictError("Turned off meanwhile.")

        sign_in = AwsRoleSignIn(
            cast(AsyncTokenCredential, Credential()), audience=AUDIENCE,
            client=httpx.AsyncClient(transport=httpx.MockTransport(aws)),
        )
        with pytest.raises(ConflictError, match="Turned off meanwhile"):
            await sign_in.session(AwsRole.parse(ROLE, region="us-east-1"), region="us-east-1",
                                  name="x", allow=refuse)
        assert steps == ["token", "check"]


class TestTheAudience:
    """The setting is checked when it's used, before Entra or AWS is asked."""

    @pytest.mark.parametrize("audience", REFUSED_AUDIENCES)
    async def test_a_sign_in_without_a_safe_audience_asks_nobody(
        self, world: World, audience: str
    ) -> None:
        sign_in = AwsRoleSignIn(
            cast(AsyncTokenCredential, world.entra), audience=audience, client=world.http
        )
        role = AwsRole.parse(ROLE, region="us-east-1")
        for attempt in (
            sign_in.identity(), sign_in.session(role, region="us-east-1", name="x"),
        ):
            with pytest.raises(KeyStepError, match=SETTING) as refused:
                await attempt
            assert refused.value.step == "signIn"
            assert "application ID URI" in str(refused.value.remedy)
            # True whether renewal is on or off, and never a reason to turn it off.
            assert "If renewal is off, turning it on shows" in str(refused.value.remedy)
            assert "If it's on, leave it on" in str(refused.value.remedy)
        assert (world.entra.asked, world.aws.sign_ins) == (0, [])

    @pytest.mark.parametrize("audience", ["", "api://AzureADTokenExchange"])
    async def test_turning_on_and_the_policies_say_what_to_set(
        self, world: World, audience: str
    ) -> None:
        await world.add()
        world.vault.paste(LONG_TERM_KEY)
        world.audience = audience
        world.service = world.start()
        with pytest.raises(UpstreamError, match=SETTING):
            await world.service.turn_on(ACTOR, "endpoint-east", ROLE)
        # No policy at all, so that nobody pastes one that names an audience MOSAIC won't use.
        with pytest.raises(UpstreamError, match=SETTING):
            await world.service.role_setup(ACTOR, "endpoint-east", ROLE)
        assert (await world.view()).renewal == RenewalSwitch.OFF
        assert len(world.vault.versions) == 1
        assert (world.entra.asked, world.aws.sign_ins) == (0, [])

    @pytest.mark.parametrize("audience", ["", "api://AzureADTokenExchange"])
    async def test_an_upgrade_without_it_keeps_the_key_in_use_and_says_why(
        self, world: World, audience: str
    ) -> None:
        await world.renewing()
        before = (await world.view()).key
        world.audience = audience
        world.service = world.start()

        # Nothing fails while the key isn't due, so nothing warns of it yet either.
        world.clock.forward(hours=5, minutes=54)
        await world.service.run_once()
        assert (await world.view()).failure is None

        world.clock.forward(minutes=1)
        await world.service.run_once()
        view = await world.view()
        assert (view.failure.step, view.renewal) == ("signIn", RenewalSwitch.ON)
        assert SETTING in view.failure.message
        assert "application ID URI" in view.failure.remedy
        assert view.failure.next_attempt_at is not None
        assert view.key == before
        again = await world.service.renew_now(ACTOR, "endpoint-east")
        assert (again.outcome, again.failure.attempts, again.key) == ("failed", 2, before)
        assert world.vault.made_by_mosaic == 1
        assert (world.entra.asked, len(world.aws.sign_ins)) == (1, 1)

        # Set, and MOSAIC started again: it needs no switching off and on.
        world.audience = AUDIENCE
        world.service = world.start()
        await world.service.renew_now(ACTOR, "endpoint-east")
        view = await world.view()
        assert (view.status, view.failure) == (BedrockKeyStatus.CURRENT, None)
        assert world.vault.made_by_mosaic == 2

    async def test_the_policies_can_be_read_while_renewal_is_on(self, world: World) -> None:
        """The upgrade guide's two calls, made as an administrator would. They change nothing."""

        await world.renewing()
        settings = Settings(
            environment=Environment.TEST, auth_mode=AuthMode.LOCAL,
            repository_backend=RepositoryBackend.MEMORY, tenant_id=TENANT, local_roles=["Admin"],
        )
        app = create_app(settings)
        with TestClient(app) as client:
            app.state.bedrock_key_service = world.service
            before = client.get("/api/v1/bedrock-keys").json()
            [key] = before
            assert (key["endpointId"], key["renewal"]) == ("endpoint-east", "on")
            answer = client.get(
                f"/api/v1/bedrock-keys/{key['endpointId']}/role-setup",
                params={"roleArn": key["roleArn"]},
            )
            assert answer.status_code == 200
            after = client.get("/api/v1/bedrock-keys").json()
        setup = answer.json()
        assert set(setup) == {
            "issuer", "audience", "subject", "trustPolicy", "permissionsPolicy"
        }
        assert f'"arn:aws:iam::{ROLE.split(":")[4]}:oidc-provider/' in setup["trustPolicy"]
        assert after == before
        assert (world.vault.made_by_mosaic, len(world.aws.sign_ins)) == (1, 1)

    async def test_renewal_goes_on_by_itself_once_it_is_set(self, world: World) -> None:
        await world.renewing()
        world.audience = ""
        world.service = world.start()
        world.clock.forward(hours=6)
        await world.service.run_once()
        failure = (await world.view()).failure
        world.audience = AUDIENCE
        world.service = world.start()
        world.clock.now = failure.next_attempt_at
        await world.service.run_once()
        assert world.vault.made_by_mosaic == 2
        assert (await world.view()).failure is None

    async def test_the_policies_name_the_audience_of_a_version_1_token(self, world: World) -> None:
        await world.add()
        world.entra.token = entra_token(aud=AUDIENCE)
        setup = await world.service.role_setup(ACTOR, "endpoint-east", ROLE)
        assert setup.audience == AUDIENCE
        [statement] = json.loads(setup.trust_policy)["Statement"]
        assert statement == {
            "Effect": "Allow",
            "Principal": {"Federated": f"arn:aws:iam::{ROLE.split(':')[4]}:oidc-provider/"
                                       f"sts.windows.net/{TENANT}/"},
            "Action": "sts:AssumeRoleWithWebIdentity",
            "Condition": {"StringEquals": {
                f"sts.windows.net/{TENANT}/:aud": AUDIENCE,
                f"sts.windows.net/{TENANT}/:sub": "mosaic-id",
            }},
        }

    @pytest.mark.parametrize("claims", VERSION_2)
    async def test_a_version_2_token_never_reaches_aws_or_a_policy(
        self, world: World, claims: dict[str, str]
    ) -> None:
        await world.renewing()
        signed_in = len(world.aws.sign_ins)
        world.entra.token = entra_token(**claims)

        with pytest.raises(UpstreamError, match="version 2 token") as refused:
            await world.service.role_setup(ACTOR, "endpoint-east", ROLE)
        assert "requestedAccessTokenVersion" in refused.value.message
        # Changing a registration that Google trusts would stop MOSAIC from reading Google's bill.
        assert "make a separate one for AWS" in refused.value.message
        assert "identity-client-id" not in refused.value.message

        again = await world.service.renew_now(ACTOR, "endpoint-east")
        assert (again.outcome, again.failure.step) == ("failed", "signIn")
        assert again.failure.code == "TokenVersion2"
        assert "requestedAccessTokenVersion" in again.failure.remedy

        await world.add("endpoint-west", url="https://bedrock-mantle.us-west-2.api.aws",
                        published=False)
        with pytest.raises(UpstreamError, match="version 2 token"):
            await world.service.turn_on(
                ACTOR, "endpoint-west", ROLE.replace("mosaic-bedrock-keys", "west")
            )
        assert len(world.aws.sign_ins) == signed_in
        assert world.vault.made_by_mosaic == 1

        # Nothing has to be turned off and on once the registration gives the other version.
        world.entra.token = ENTRA_TOKEN
        fixed = await world.service.renew_now(ACTOR, "endpoint-east")
        assert (fixed.outcome, fixed.failure) == ("stored", None)

    @pytest.mark.parametrize("token", ["", "opaque", "a.b.c", "a.W10.c"])
    async def test_a_token_that_cant_be_read_isnt_sent(self, world: World, token: str) -> None:
        sign_in = AwsRoleSignIn(
            cast(AsyncTokenCredential, Entra(token)), audience=AUDIENCE, client=world.http
        )
        with pytest.raises(KeyStepError, match="couldn't read its own") as refused:
            await sign_in.session(
                AwsRole.parse(ROLE, region="us-east-1"), region="us-east-1", name="x"
            )
        assert refused.value.code == "TokenUnreadable"
        assert world.aws.sign_ins == []

    def test_nothing_is_set_by_default_and_the_app_hands_it_over(self) -> None:
        assert Settings.model_fields["aws_federation_audience"].default == ""
        # A bad value is judged when it's used, and never keeps the app from starting.
        for value in ("", "api://" + "a" * 5_000, AUDIENCE):
            settings = Settings(
                environment=Environment.TEST, auth_mode=AuthMode.LOCAL,
                repository_backend=RepositoryBackend.MEMORY, tenant_id=TENANT,
                aws_federation_audience=value,
            )
            assert settings.aws_federation_audience == value
        app = create_app(settings)
        with TestClient(app):
            assert app.state.bedrock_key_service._sign_in._audience == AUDIENCE


class TestTurningOn:
    async def test_the_first_key_goes_through_all_five_steps(self, world: World) -> None:
        await world.add()
        world.vault.paste(LONG_TERM_KEY)
        world.clock.forward(minutes=1)
        view = await world.service.turn_on(ACTOR, "endpoint-east", ROLE)

        assert view.status == BedrockKeyStatus.CURRENT
        assert view.renewal == RenewalSwitch.ON
        assert view.key.origin == KeyOrigin.MOSAIC
        assert view.key.expires_at == world.clock() + timedelta(hours=12)
        assert view.renew_at == view.key.expires_at - RENEW_LEAD
        assert view.gateways[0].requested_at == world.clock()
        assert view.gateways[0].read_since_stored is True
        assert view.check.answer == KeyCheckAnswer.ACCEPTED

        stored = world.vault.versions[-1]
        assert stored.expires_at == view.key.expires_at
        assert stored.tags["mosaicModelEndpoint"] == "endpoint-east"
        actions = [event.action for event in world.endpoints.audit_events.values()]
        assert actions.count("bedrockKey.renewalTurnedOn") == 1

    async def test_the_key_is_checked_before_it_replaces_a_working_one(self, world: World) -> None:
        await world.add()
        world.vault.paste(LONG_TERM_KEY)
        world.aws.count_status = 403
        with pytest.raises(UpstreamError, match=r"AWS refused the new key.*Nothing was changed"):
            await world.service.turn_on(ACTOR, "endpoint-east", ROLE)
        assert len(world.vault.versions) == 1
        assert (await world.record()).renews is False

    @pytest.mark.parametrize(("status", "code", "remedy"), [
        (403, "AccessDenied", "trust policy"),
        (400, "InvalidIdentityToken", "identity provider"),
        (400, "ValidationError", "12 hours"),
    ])
    async def test_a_role_that_doesnt_work_changes_nothing(
        self, world: World, status: int, code: str, remedy: str
    ) -> None:
        await world.add()
        world.vault.paste(LONG_TERM_KEY)
        world.aws.sts_error = (status, code)
        with pytest.raises(UpstreamError, match=remedy) as refused:
            await world.service.turn_on(ACTOR, "endpoint-east", ROLE)
        assert refused.value.details == {"step": "signIn", "code": code}
        assert len(world.vault.versions) == 1
        assert (await world.view()).renewal == RenewalSwitch.OFF

    @pytest.mark.parametrize("session", [timedelta(hours=1), RENEW_LEAD])
    async def test_a_session_too_short_to_be_safe_is_refused(
        self, world: World, session: timedelta
    ) -> None:
        await world.add()
        world.vault.paste(LONG_TERM_KEY)
        world.aws.session = session
        with pytest.raises(UpstreamError, match="maximum session duration to 12 hours"):
            await world.service.turn_on(ACTOR, "endpoint-east", ROLE)
        assert len(world.vault.versions) == 1

    async def test_a_role_belongs_to_one_endpoint(self, world: World) -> None:
        await world.renewing()
        await world.add("endpoint-west", url="https://bedrock-mantle.us-west-2.api.aws",
                        published=False)
        with pytest.raises(ConflictError, match="Another endpoint already uses"):
            await world.service.turn_on(ACTOR, "endpoint-west", ROLE)
        other = ROLE.replace("mosaic-bedrock-keys", "billing")
        world.billing_roles = {other}
        with pytest.raises(ConflictError, match="billing connection already uses"):
            await world.service.turn_on(ACTOR, "endpoint-west", other)
        assert len(world.aws.sign_ins) == 1

    async def test_a_secret_someone_else_manages_is_never_written(self, world: World) -> None:
        await world.add(key_stored_by_mosaic=False)
        world.vault.paste(LONG_TERM_KEY)
        with pytest.raises(ConflictError, match="you manage"):
            await world.service.turn_on(ACTOR, "endpoint-east", ROLE)
        assert (await world.view()).renewal == RenewalSwitch.OWN_SECRET

    async def test_turning_it_off_leaves_the_key_working(self, world: World) -> None:
        await world.renewing()
        view = await world.service.turn_off(ACTOR, "endpoint-east")
        assert (view.renewal, view.role_arn) == (RenewalSwitch.OFF, None)
        world.clock.forward(hours=7)
        await world.service.run_once()
        assert world.vault.made_by_mosaic == 1
        assert await world.status() == BedrockKeyStatus.RENEW_NOW

    async def test_the_policies_name_this_identity_region_and_model(self, world: World) -> None:
        await world.add()
        setup = await world.service.role_setup(ACTOR, "endpoint-east", ROLE)
        trust = json.loads(setup.trust_policy)["Statement"][0]
        assert trust["Condition"]["StringEquals"] == {
            f"sts.windows.net/{TENANT}/:aud": "fictional-audience",
            f"sts.windows.net/{TENANT}/:sub": "mosaic-id",
        }
        bearer, use = json.loads(setup.permissions_policy)["Statement"]
        assert bearer["Condition"]["StringEquals"] == {
            "bedrock-mantle:BearerTokenType": "SHORT_TERM"
        }
        assert use["Resource"] == "arn:aws:bedrock-mantle:us-east-1:111122223333:project/*"
        assert use["Condition"]["StringEquals"] == {"bedrock-mantle:Model": [MODEL]}

    async def test_the_runtime_host_policy_names_the_model_itself(self, world: World) -> None:
        await world.add(url=RUNTIME, declared_deployments=[
            DeclaredDeployment(deployment_name=name, model_name="c",
                               api_shape=ApiShape.ANTHROPIC_MESSAGES)
            for name in ("anthropic.claude-a", "us.anthropic.claude-b")
        ])
        setup = await world.service.role_setup(ACTOR, "endpoint-east", ROLE)
        assert json.loads(setup.permissions_policy)["Statement"][1]["Resource"] == [
            "arn:aws:bedrock:us-east-1::foundation-model/anthropic.claude-a",
            "arn:aws:bedrock:us-east-1:111122223333:inference-profile/us.anthropic.claude-b",
            "arn:aws:bedrock:*::foundation-model/anthropic.claude-b",
        ]


class TestRenewing:
    async def test_it_renews_when_six_hours_and_five_minutes_are_left(self, world: World) -> None:
        await world.renewing()
        world.clock.forward(hours=5, minutes=54)
        await world.service.run_once()
        assert world.vault.made_by_mosaic == 1
        world.clock.forward(minutes=1)
        await world.service.run_once()
        assert world.vault.made_by_mosaic == 2
        view = await world.view()
        assert view.status == BedrockKeyStatus.CURRENT
        assert view.key.expires_at == world.clock() + timedelta(hours=12)
        assert view.gateways[0].old_key_ends is None

    async def test_failures_are_retried_shown_and_then_cleared(self, world: World) -> None:
        await world.renewing()
        due = world.clock.forward(hours=5, minutes=55)
        world.aws.sts_error = (403, "AccessDenied")
        tried = len(world.aws.sign_ins)
        for _ in range(120):
            await world.service.run_once()
            world.clock.forward(minutes=1)
        # 14:35, then after 1, 2, 4 and 8 minutes, then every 15 up to the safe line.
        assert len(world.aws.sign_ins) - tried == 11
        view = await world.view()
        assert view.failure.since == due
        assert view.failure.attempts == 11
        assert (view.failure.step, view.failure.code) == ("signIn", "AccessDenied")
        assert view.status == BedrockKeyStatus.AT_RISK
        failed = [event for event in world.endpoints.audit_events.values()
                  if event.action == "bedrockKey.renewalFailed"]
        assert len(failed) == 1

        world.aws.sts_error = None
        world.clock.now = view.failure.next_attempt_at
        await world.service.run_once()
        view = await world.view()
        assert (view.status, view.failure) == (BedrockKeyStatus.CURRENT, None)

    async def test_a_failure_with_time_to_spare_is_not_an_alarm_yet(self, world: World) -> None:
        await world.renewing()
        world.clock.forward(hours=6)
        world.aws.sts_down = True
        await world.service.run_once()
        view = await world.view()
        assert view.status == BedrockKeyStatus.RETRYING
        assert view.failure.code == "ConnectError"

    async def test_a_vault_that_refuses_the_key_is_a_failure_at_that_step(
        self, world: World
    ) -> None:
        await world.renewing()
        world.clock.forward(hours=6)
        world.vault.put_error = UpstreamError("Key Vault kv-contoso-ai refused.")
        await world.service.run_once()
        assert (await world.view()).failure.step == "store"
        assert world.vault.made_by_mosaic == 1

    async def test_an_expired_key_is_named_and_nothing_is_taken_away(self, world: World) -> None:
        await world.renewing()
        world.aws.sts_down = True
        for _ in range(13):
            await world.service.run_once()
            world.clock.forward(hours=1)
        view = await world.view()
        assert view.status == BedrockKeyStatus.EXPIRED
        assert view.renewal == RenewalSwitch.ON
        [publication] = await world.gateways.list_publications(TENANT)
        assert publication.resources
        world.aws.sts_down = False
        await world.service.renew_now(ACTOR, "endpoint-east")
        assert await world.status() == BedrockKeyStatus.CURRENT

    async def test_pasting_a_key_ends_a_failing_run(self, world: World) -> None:
        await world.renewing()
        endpoint = await world.endpoints.get_endpoint(TENANT, "endpoint-east")
        assert endpoint is not None
        world.clock.forward(hours=8)
        world.aws.sts_down = True
        await world.service.run_once()
        world.vault.paste(short_term(world.clock))
        await world.service.key_changed(endpoint)
        view = await world.view()
        assert (view.status, view.failure) == (BedrockKeyStatus.CURRENT, None)
        assert view.key.origin == KeyOrigin.PASTED
        assert view.renewal == RenewalSwitch.ON

    async def test_a_pasted_key_without_dates_is_left_alone_until_asked(self, world: World) -> None:
        await world.renewing()
        world.clock.forward(hours=2)
        world.vault.paste(LONG_TERM_KEY)
        for _ in range(4):
            await world.service.run_once()
            world.clock.forward(hours=6)
        assert world.vault.made_by_mosaic == 1
        assert await world.status() == BedrockKeyStatus.EXPIRY_UNKNOWN
        await world.service.renew_now(ACTOR, "endpoint-east")
        assert world.vault.made_by_mosaic == 2


class TestTwoAtOnceAndRestarts:
    async def test_two_renewals_at_once_store_one_key(self, world: World) -> None:
        await world.renewing()
        world.clock.forward(hours=6)
        both = asyncio.Barrier(2)
        answer = world.aws.handler

        async def together(request: httpx.Request) -> httpx.Response:
            if request.url.host.startswith("sts."):
                await both.wait()
            return answer(request)

        world.http._transport = httpx.MockTransport(together)
        await asyncio.gather(world.service.run_once(), world.start().run_once())
        assert len(world.aws.sign_ins) == 3
        assert world.vault.made_by_mosaic == 2
        assert await world.status() == BedrockKeyStatus.CURRENT

    async def test_a_key_pasted_during_a_renewal_is_kept(self, world: World) -> None:
        await world.renewing()
        world.clock.forward(hours=6)
        pasted = short_term(world.clock)
        answer = world.aws.handler

        def meanwhile(request: httpx.Request) -> httpx.Response:
            response = answer(request)
            if request.url.host.startswith("bedrock-mantle"):
                world.vault.paste(pasted)
            return response

        world.http._transport = httpx.MockTransport(meanwhile)
        await world.service.run_once()
        assert world.vault.versions[-1].value.get_secret_value() == pasted
        assert (await world.view()).key.origin == KeyOrigin.PASTED

    async def test_a_restart_after_storing_finds_the_key_instead_of_making_another(
        self, world: World, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        await world.renewing()
        world.clock.forward(hours=6)
        save = world.endpoints.save_bedrock_key

        async def dies(record: BedrockKeyRecord, audit: AuditEvent | None = None) -> Any:
            if world.vault.made_by_mosaic == 2:
                raise RuntimeError("the process stopped here")
            return await save(record, audit)

        monkeypatch.setattr(world.endpoints, "save_bedrock_key", dies)
        await world.service.run_once()
        assert (await world.record()).key.expires_at == START + timedelta(hours=12)  # type: ignore[union-attr]

        monkeypatch.setattr(world.endpoints, "save_bedrock_key", save)
        world.clock.forward(minutes=1)
        await world.start().run_once()
        assert world.vault.made_by_mosaic == 2
        view = await world.view()
        assert view.status == BedrockKeyStatus.CURRENT
        assert view.key.origin == KeyOrigin.MOSAIC
        assert view.key.expires_at == world.vault.versions[-1].expires_at
        actions = [event.action for event in world.endpoints.audit_events.values()]
        assert actions.count("bedrockKey.found") == 1

    async def test_a_renewal_that_meets_another_change_says_so_and_tries_again(
        self, world: World
    ) -> None:
        await world.renewing()
        world.clock.forward(hours=6)
        scope = endpoint_mutation_scope("endpoint-east")
        await world.gateways.acquire_scope_lease(TENANT, scope, "someone", lease_seconds=60)
        await world.service.run_once()
        view = await world.view()
        assert (view.failure.step, view.failure.code) == ("store", "Busy")
        assert world.vault.made_by_mosaic == 1
        await world.gateways.release_scope_lease(TENANT, scope, "someone")
        world.clock.forward(minutes=1)
        await world.service.run_once()
        assert world.vault.made_by_mosaic == 2

    async def test_an_endpoint_removed_during_a_renewal_leaves_nothing(self, world: World) -> None:
        await world.renewing()
        world.clock.forward(hours=6)
        endpoint = await world.endpoints.get_endpoint(TENANT, "endpoint-east")
        assert endpoint is not None
        answer = world.aws.handler

        async def removed(request: httpx.Request) -> httpx.Response:
            if request.url.host.startswith("sts."):
                await world.endpoints.delete_endpoint(endpoint, _event("removed"))
            return answer(request)

        world.http._transport = httpx.MockTransport(removed)
        await world.service.run_once()
        assert world.vault.made_by_mosaic == 1
        assert await world.endpoints.list_bedrock_keys(TENANT) == []

    async def test_an_endpoint_registered_again_starts_with_renewal_off(self, world: World) -> None:
        await world.renewing()
        endpoint = await world.endpoints.get_endpoint(TENANT, "endpoint-east")
        assert endpoint is not None
        await world.endpoints.delete_endpoint(endpoint, _event("removed"))
        await world.add(published=False)
        assert (await world.view()).renewal == RenewalSwitch.OFF


class TestGateways:
    async def test_a_gateway_that_hasnt_read_the_vault_is_waited_for_and_asked_again(
        self, world: World
    ) -> None:
        await world.renewing()
        world.apim.prompt = False
        world.clock.forward(hours=5, minutes=55)
        world.apim.asked.clear()
        for _ in range(31):
            await world.service.run_once()
            world.clock.forward(minutes=1)
        assert await world.status() == BedrockKeyStatus.WAITING_FOR_GATEWAY
        view = await world.view()
        assert view.gateways[0].read_since_stored is False
        # AWS taking the key is never shown as the gateway having it.
        assert view.check.answer == KeyCheckAnswer.ACCEPTED
        assert len(world.apim.asked) == 3

        world.apim.last_read = world.clock()
        await world.service.run_once()
        assert await world.status() == BedrockKeyStatus.CURRENT

    async def test_a_gateway_past_its_own_refresh_is_late(self, world: World) -> None:
        await world.renewing()
        world.apim.prompt = False
        world.clock.forward(hours=5, minutes=55)
        await world.service.run_once()
        world.clock.forward(hours=4, minutes=4)
        await world.service.run_once()
        assert await world.status() == BedrockKeyStatus.WAITING_FOR_GATEWAY
        world.clock.forward(minutes=1)
        assert await world.status() == BedrockKeyStatus.GATEWAY_LATE

    async def test_a_read_from_before_the_key_was_stored_proves_nothing(self, world: World) -> None:
        await world.add()
        await world.follow()
        world.apim.prompt = False
        world.apim.last_read = START - timedelta(seconds=1)
        world.vault.paste(short_term(world.clock))
        await world.service.run_once()
        assert await world.status() == BedrockKeyStatus.WAITING_FOR_GATEWAY

    async def test_a_failed_read_is_not_a_read_and_its_message_stays_out(
        self, world: World
    ) -> None:
        await world.add()
        await world.follow()
        world.apim.code = "Forbidden"
        world.vault.paste(short_term(world.clock))
        await world.service.run_once()
        view = await world.view()
        assert view.status == BedrockKeyStatus.WAITING_FOR_GATEWAY
        assert view.gateways[0].read_error == "Forbidden"
        assert SECRET_URI not in view.model_dump_json()

    async def test_a_gateway_that_read_it_already_isnt_asked(self, world: World) -> None:
        await world.add()
        world.vault.paste(short_term(world.clock))
        world.clock.forward(minutes=5)
        world.apim.last_read = world.clock()
        await world.service.refresh(ACTOR, "endpoint-east")
        assert world.apim.asked == []
        assert await world.status() == BedrockKeyStatus.CURRENT

    async def test_a_refused_request_is_said_and_doesnt_stop_the_renewal(
        self, world: World
    ) -> None:
        await world.renewing()
        world.apim.prompt = False
        world.apim.refresh_error = UpstreamError("no")
        world.clock.forward(hours=6)
        await world.service.run_once()
        view = await world.view()
        assert world.vault.made_by_mosaic == 2
        assert view.gateways[0].requested_at is None
        assert "didn't accept" in view.gateways[0].request_error

    async def test_a_key_nothing_uses_waits_for_no_gateway(self, world: World) -> None:
        await world.add(published=False)
        world.vault.paste(short_term(world.clock))
        await world.service.look(ACTOR, "endpoint-east")
        view = await world.view()
        assert (view.status, view.gateways) == (BedrockKeyStatus.CURRENT, [])


class TestKeysPeopleManage:
    async def test_a_new_version_in_the_vault_is_noticed_and_passed_on(self, world: World) -> None:
        await world.add(key_stored_by_mosaic=False)
        world.vault.paste(LONG_TERM_KEY)
        await world.service.refresh(ACTOR, "endpoint-east")
        assert await world.status() == BedrockKeyStatus.EXPIRY_UNKNOWN
        world.clock.forward(minutes=16)
        world.vault.paste(short_term(world.clock))
        world.apim.asked.clear()
        await world.service.refresh(ACTOR, "endpoint-east")
        view = await world.view()
        assert view.key.expiry_source == "keyDates"
        assert view.key.origin == KeyOrigin.VAULT
        assert len(world.apim.asked) == 1

    async def test_the_sooner_of_two_dates_counts(self, world: World) -> None:
        await world.add(key_stored_by_mosaic=False)
        world.vault.paste(
            short_term(world.clock), expires_at=START + timedelta(hours=8)
        )
        await world.service.look(ACTOR, "endpoint-east")
        view = await world.view()
        assert view.key.expiry_source == "vaultDate"
        assert view.key.expires_at == START + timedelta(hours=8)

    async def test_an_unreadable_vault_keeps_what_was_known(self, world: World) -> None:
        await world.renewing()
        world.clock.forward(minutes=20)
        world.vault.read_error = UpstreamError("down")
        await world.service.run_once()
        view = await world.view()
        assert "couldn't reach Key Vault" in view.observe_error
        assert view.key.expires_at == START + timedelta(hours=12)

    async def test_a_government_key_is_looked_at_and_never_read(self, world: World) -> None:
        await world.add(azure_cloud="government", key_stored_by_mosaic=False)
        world.government = SecretDates("v1", START, START + timedelta(hours=5))
        await world.service.refresh(ACTOR, "endpoint-east")
        view = await world.view()
        assert view.status == BedrockKeyStatus.RENEW_NOW
        assert (view.renewal, view.key_check) == ("government", "government")
        assert world.vault.reads == 0
        for attempt in (
            world.service.check_key(ACTOR, "endpoint-east"),
            world.service.turn_on(ACTOR, "endpoint-east", ROLE),
            world.service.renew_now(ACTOR, "endpoint-east"),
        ):
            with pytest.raises(ConflictError):
                await attempt
        assert (world.aws.sign_ins, world.aws.counts) == ([], [])


class TestCheckingAKey:
    async def test_it_counts_tokens_and_never_calls_a_model(self, world: World) -> None:
        await world.add()
        world.vault.paste(LONG_TERM_KEY)
        view = await world.service.check_key(ACTOR, "endpoint-east")
        assert view.check.answer == KeyCheckAnswer.ACCEPTED
        [request] = world.aws.counts
        assert str(request.url) == f"{MANTLE}/anthropic/v1/messages/count_tokens"
        assert request.headers["x-api-key"] == LONG_TERM_KEY
        assert json.loads(request.content)["model"] == MODEL

    @pytest.mark.parametrize(("status", "answer", "shown"), [
        (401, KeyCheckAnswer.REFUSED, BedrockKeyStatus.REFUSED),
        (403, KeyCheckAnswer.REFUSED, BedrockKeyStatus.REFUSED),
        (302, KeyCheckAnswer.NO_ANSWER, BedrockKeyStatus.CURRENT),
        (404, KeyCheckAnswer.NO_ANSWER, BedrockKeyStatus.CURRENT),
        (429, KeyCheckAnswer.NO_ANSWER, BedrockKeyStatus.CURRENT),
        (500, KeyCheckAnswer.NO_ANSWER, BedrockKeyStatus.CURRENT),
    ])
    async def test_only_a_refusal_is_a_refusal(
        self, world: World, status: int, answer: KeyCheckAnswer, shown: BedrockKeyStatus
    ) -> None:
        await world.add()
        world.vault.paste(short_term(world.clock))
        world.aws.count_status = status
        await world.service.refresh(ACTOR, "endpoint-east")
        view = await world.service.check_key(ACTOR, "endpoint-east")
        assert (view.check.answer, view.status) == (answer, shown)

    async def test_nothing_is_sent_unless_someone_asks_or_renewal_is_on(self, world: World) -> None:
        await world.add()
        world.vault.paste(short_term(world.clock))
        for _ in range(3):
            await world.service.run_once()
            world.clock.forward(hours=1)
        await world.service.refresh(ACTOR, "endpoint-east")
        assert (world.aws.counts, world.aws.sign_ins) == ([], [])

    async def test_a_runtime_host_is_never_sent_a_key(self, world: World) -> None:
        await world.add(url=RUNTIME)
        world.vault.paste(LONG_TERM_KEY)
        with pytest.raises(ConflictError, match="bedrock-mantle"):
            await world.service.check_key(ACTOR, "endpoint-east")
        view = await world.service.turn_on(ACTOR, "endpoint-east", ROLE)
        assert (view.key_check, view.check) == ("host", None)
        assert world.aws.counts == []

    async def test_a_new_key_starts_with_no_answer(self, world: World) -> None:
        await world.add()
        world.vault.paste(short_term(world.clock))
        await world.service.check_key(ACTOR, "endpoint-east")
        world.clock.forward(minutes=1)
        world.vault.paste(short_term(world.clock))
        assert (await world.service.refresh(ACTOR, "endpoint-east")).check is None


async def test_no_secret_reaches_a_record_response_audit_event_or_log(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    written: list[str] = []
    with capture_logs() as logs, caplog.at_level(logging.DEBUG):
        await world.renewing()
        for change in (
            lambda: setattr(world.aws, "sts_error", (403, "AccessDenied")),
            lambda: setattr(world.aws, "sts_error", (400, f"<b>{ENTRA_TOKEN}</b>")),
            lambda: (setattr(world.aws, "sts_error", None), setattr(world.aws, "sts_down", True)),
            lambda: (setattr(world.aws, "sts_down", False),
                     setattr(world.aws, "count_status", 401)),
            lambda: (setattr(world.aws, "count_status", 200),
                     setattr(world.vault, "put_error", UpstreamError("vault"))),
            lambda: setattr(world.vault, "put_error", None),
        ):
            change()
            world.clock.forward(hours=6)
            await world.service.run_once()
            view = await world.service.renew_now(ACTOR, "endpoint-east")
            written += [view.model_dump_json(), (await world.record()).model_dump_json()]
        written.append((await world.service.role_setup(ACTOR, "endpoint-east")).model_dump_json())
        written.append((await world.service.check_key(ACTOR, "endpoint-east")).model_dump_json())
        world.aws.sts_error = (403, "AccessDenied")
        world.vault.paste(LONG_TERM_KEY)
        with pytest.raises(UpstreamError) as refused:
            await world.service.turn_on(ACTOR, "endpoint-east", ROLE)
    written += [str(refused.value), json.dumps(refused.value.details)]
    written += [json.dumps(logs, default=str), caplog.text]
    written += [event.model_dump_json() for event in world.endpoints.audit_events.values()]
    everything = "\n".join(written)
    assert "bedrockKey.renewed" in everything
    for secret in SECRETS:
        assert secret not in everything
    assert "version-" not in "\n".join(item for item in written if '"endpointId"' in item
                                       and '"status"' in item)
    assert bedrock_key_id("endpoint-east") in everything
