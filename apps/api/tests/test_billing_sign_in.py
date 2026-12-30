"""How MOSAIC signs in to AWS and Google to read billing data: with what, and only where."""

from __future__ import annotations

import base64
import json
import logging
import re
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest
from azure.core.credentials import AccessToken
from azure.core.exceptions import ClientAuthenticationError
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from mosaic_api.billing_pricing import (
    BillingAcquisitionRun,
    BillingConnection,
    BillingConnectionCreate,
    BillingConnectionUpdate,
    BillingConnector,
    BillingRunTriggerRequest,
    BillingSchedule,
)
from mosaic_api.config import AuthMode, Environment, RepositoryBackend, Settings
from mosaic_api.domain import AnthropicFederation, AuditEvent, OpenAiFederation
from mosaic_api.errors import DomainError, ValidationError
from mosaic_api.integrations import billing_sign_in
from mosaic_api.integrations.billing_aws import AwsBillingConnector
from mosaic_api.integrations.billing_gcp import GcpBillingConnector
from mosaic_api.integrations.entra_audiences import APPLICATION_ID_URI
from mosaic_api.main import create_app
from mosaic_api.repositories import (
    InMemoryGatewayRepository,
    InMemoryModelEndpointRepository,
    InMemoryPricingRepository,
)
from mosaic_api.services.directory import Actor
from mosaic_api.services.pricing import PricingService
from pydantic import SecretStr
from structlog.testing import capture_logs

TENANT = "tenant-billing-sign-in"
ACTOR = Actor(object_id="admin-object-id", tenant_id=TENANT)
AUDIENCE = "api://11111111-2222-3333-4444-555555555555"
OWN_AUDIENCE = "api://contoso-aws-billing"
GOOGLE_PROVIDER = (
    "//iam.googleapis.com/projects/123456789/locations/global/"
    "workloadIdentityPools/mosaic/providers/azure"
)
READER = "billing-reader@contoso-finops.iam.gserviceaccount.com"
ROLE = "arn:aws:iam::123456789012:role/mosaic-billing-reader"


def _entra_token(**claims: str) -> str:
    body = base64.urlsafe_b64encode(json.dumps({"ver": "1.0", **claims}).encode()).decode()
    return f"header.{body.rstrip('=')}.signature-of-mosaics-own-token"


ENTRA_TOKEN = _entra_token(aud=AUDIENCE)
STS_ANSWER = "google-federated-token"
IMPERSONATED = "google-service-account-token"

GOOGLE_STS = "https://sts.googleapis.com/v1/token"
GOOGLE_OAUTH = "https://oauth2.googleapis.com/token"
GOOGLE_IAM = (
    f"https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/{READER}"
    ":generateAccessToken"
)
AWS_STS = "https://sts.us-east-1.amazonaws.com/"

NOVEMBER = BillingRunTriggerRequest(source_month="2025-11")
REFUSED_AUDIENCES = [
    "https://management.azure.com",
    "https://graph.microsoft.com/.default",
    "contoso-billing",
    "api://",
    "api://contoso billing",
    GOOGLE_PROVIDER,
    "api://AzureADTokenExchange",
    "API://azureadtokenexchange",
    "api://AzureADTokenExchange/.default",
    "api://AzureADTokenExchangeUSGov",
]


class _Entra:
    def __init__(self, error: Exception | None = None, token: str = ENTRA_TOKEN) -> None:
        self.scopes: list[str] = []
        self.error = error
        self.token = token

    async def get_token(self, *scopes: str, **_: Any) -> AccessToken:
        self.scopes.extend(scopes)
        if self.error is not None:
            raise self.error
        return AccessToken(self.token, 2_000_000_000)

    async def close(self) -> None:
        return None

    async def __aenter__(self) -> _Entra:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None


class _World:
    """AWS and Google as far as a sign-in reaches, and every request that was sent."""

    def __init__(self, *, sign_in: Callable[[httpx.Request], httpx.Response] | None = None) -> None:
        self.requests: list[httpx.Request] = []
        self._sign_in = sign_in
        # An injected client may follow redirects. The sign-in must not, whatever the client does.
        self.client = httpx.AsyncClient(
            transport=httpx.MockTransport(self._answer), follow_redirects=True
        )

    def _answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self._sign_in is not None:
            return self._sign_in(request)
        url = str(request.url)
        if url == AWS_STS:
            return httpx.Response(
                200,
                text=(
                    "<AssumeRoleWithWebIdentityResponse><AssumeRoleWithWebIdentityResult>"
                    "<Credentials><AccessKeyId>ASIAEXAMPLE</AccessKeyId>"
                    "<SecretAccessKey>example</SecretAccessKey>"
                    "<SessionToken>example-session</SessionToken></Credentials>"
                    "</AssumeRoleWithWebIdentityResult></AssumeRoleWithWebIdentityResponse>"
                ),
            )
        if url in (GOOGLE_STS, GOOGLE_OAUTH):
            return httpx.Response(200, json={"access_token": STS_ANSWER})
        if url == GOOGLE_IAM:
            return httpx.Response(200, json={"accessToken": IMPERSONATED})
        # Past the sign-in, everything is refused: these tests stop there.
        return httpx.Response(403, json={"error": {"message": "stop"}})

    @property
    def urls(self) -> list[str]:
        return [str(request.url) for request in self.requests]


def _google(
    *, provider: str | None = GOOGLE_PROVIDER, account: str | None = READER
) -> BillingConnection:
    return BillingConnection(
        id="google", tenant_id=TENANT, name="Google", provider="gcp", pricing_cloud="google",
        gcp_project_id="contoso-finops", gcp_dataset_id="billing", gcp_table_id="export",
        gcp_service_account_email=account, gcp_workload_identity_audience=provider,
    )


def _aws(audience: str | None = None) -> BillingConnection:
    return BillingConnection(
        id="aws", tenant_id=TENANT, name="AWS", provider="aws", pricing_cloud="aws",
        aws_role_arn=ROLE, aws_cur_bucket="contoso-cur", aws_region="us-east-1",
        aws_audience=audience,
    )


def _run(connection: BillingConnection) -> BillingAcquisitionRun:
    return BillingAcquisitionRun(
        id="run", tenant_id=TENANT, connection_id=connection.id, provider=connection.provider,
        pricing_cloud=connection.pricing_cloud, acquisition_kind="connected",
        source_month="2026-11",
    )


def _connector(
    provider: str, world: _World, entra: _Entra, audience: str | None = AUDIENCE
) -> BillingConnector:
    if provider == "aws":
        return AwsBillingConnector(
            azure_credential=entra, client=world.client, federation_audience=audience
        )
    return GcpBillingConnector(
        credential=entra, client=world.client, federation_audience=audience
    )


PRIVATE_KEY = (
    rsa.generate_private_key(public_exponent=65537, key_size=2048)
    .private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    .decode()
)


def _key(**values: Any) -> str:
    """A Google service account key, as a stored file."""

    return json.dumps(
        {"type": "service_account", "client_email": READER, "private_key": PRIVATE_KEY, **values}
    )


def _external(**values: Any) -> str:
    """A Google file for signing in with another cloud's identity, as a stored file."""

    return json.dumps({"type": "external_account", "audience": GOOGLE_PROVIDER, **values})


def _file_id(value: object) -> str | None:
    """A test's name for a stored file, without what's in it."""

    if not isinstance(value, str) or not value.startswith("{"):
        return None
    content = json.loads(value)
    addresses = [str(content[name]) for name in content if name.endswith(("_url", "_uri"))]
    return " ".join([content["type"], *addresses])


# -- the audience ------------------------------------------------------------------------------


async def test_google_and_entra_each_get_their_own_name() -> None:
    world, entra = _World(), _Entra()
    await _connector("gcp", world, entra).check_access(_google())

    assert entra.scopes == [f"{AUDIENCE}/.default"]
    form = parse_qs(world.requests[0].content.decode())
    assert form["audience"] == [GOOGLE_PROVIDER]
    assert form["subject_token"] == [ENTRA_TOKEN]
    assert AUDIENCE not in world.requests[0].content.decode()
    assert world.urls[:2] == [GOOGLE_STS, GOOGLE_IAM]


@pytest.mark.parametrize(
    ("own", "asked"), [(None, AUDIENCE), ("  ", AUDIENCE), (OWN_AUDIENCE, OWN_AUDIENCE)]
)
async def test_aws_uses_the_connections_audience_or_else_the_setting(
    own: str | None, asked: str
) -> None:
    world, entra = _World(), _Entra()
    await _connector("aws", world, entra).check_access(_aws(own))

    assert entra.scopes == [f"{asked}/.default"]
    assert world.urls[0] == AWS_STS
    assert parse_qs(world.requests[0].content.decode())["WebIdentityToken"] == [ENTRA_TOKEN]


@pytest.mark.parametrize("provider", ["aws", "gcp"])
@pytest.mark.parametrize("audience", [None, "", "  ", *REFUSED_AUDIENCES])
async def test_a_setting_that_is_empty_or_unsafe_stops_before_any_request(
    provider: str, audience: str | None
) -> None:
    world, entra = _World(), _Entra()
    connector = _connector(provider, world, entra, audience)
    connection = _aws() if provider == "aws" else _google()

    check = await connector.check_access(connection)
    assert check.status == "failed"
    assert "MOSAIC_BILLING_FEDERATION_AUDIENCE" in check.message
    with pytest.raises(ValidationError, match="MOSAIC_BILLING_FEDERATION_AUDIENCE"):
        await connector.start_or_poll_acquisition(connection, _run(connection))
    assert (world.requests, entra.scopes) == ([], [])


@pytest.mark.parametrize("audience", [None, "", "api://AzureADTokenExchange"])
async def test_a_google_file_that_needs_mosaics_token_needs_the_setting_too(
    audience: str | None,
) -> None:
    world, entra = _World(), _Entra()
    check = await _connector("gcp", world, entra, audience).check_access(
        _google(), secret_value=_external()
    )
    assert check.status == "failed"
    assert "MOSAIC_BILLING_FEDERATION_AUDIENCE" in check.message
    assert (world.requests, entra.scopes) == ([], [])


@pytest.mark.parametrize("own", REFUSED_AUDIENCES)
async def test_an_aws_connections_own_audience_follows_the_same_rule(own: str) -> None:
    """The setting is right here, so this also shows that it doesn't stand in for a bad value."""

    world, entra = _World(), _Entra()
    connector = _connector("aws", world, entra)
    check = await connector.check_access(_aws(own))
    assert check.status == "failed"
    assert check.message.startswith("The connection's OIDC audience ")
    assert check.message.endswith(
        "Or clear it on the connection to use MOSAIC_BILLING_FEDERATION_AUDIENCE."
    )
    assert check.details["field"] == "awsAudience"
    with pytest.raises(ValidationError, match="OIDC audience"):
        await connector.start_or_poll_acquisition(_aws(own), _run(_aws(own)))
    assert (world.requests, entra.scopes) == ([], [])


@pytest.mark.parametrize("own", REFUSED_AUDIENCES)
async def test_a_connection_cant_be_given_an_audience_that_would_be_refused(own: str) -> None:
    connection = _aws()
    service, repository, vault = await _service(_connector("aws", _World(), _Entra()), connection)
    create = BillingConnectionCreate(
        name="Another", provider="aws", pricing_cloud="aws", aws_role_arn=ROLE,
        aws_cur_bucket="contoso-cur", aws_audience=own, credential_secret=SecretStr("a-token"),
    )

    with pytest.raises(ValidationError, match="OIDC audience"):
        await service.create_billing_connection(ACTOR, create)
    with pytest.raises(ValidationError, match="OIDC audience"):
        await service.update_billing_connection(
            ACTOR, connection.id,
            BillingConnectionUpdate(aws_audience=own, credential_secret=SecretStr("a-token")),
        )

    # Nothing was saved, and no credential was left behind in the vault.
    [stored] = await repository.list_billing_connections(TENANT)
    assert (stored.aws_audience, stored.revision, stored.owned_secret_uris) == (None, 1, [])
    assert vault.read == [] and service._default_secret_store.values == {}

    for good in (OWN_AUDIENCE, None):
        saved = await service.update_billing_connection(
            ACTOR, connection.id, BillingConnectionUpdate(aws_audience=good)
        )
        assert saved.aws_audience == good
    created = await service.create_billing_connection(
        ACTOR, create.model_copy(update={"aws_audience": OWN_AUDIENCE, "credential_secret": None})
    )
    assert created.aws_audience == OWN_AUDIENCE


@pytest.mark.parametrize("own", REFUSED_AUDIENCES)
async def test_a_connection_saved_before_the_rule_loads_and_can_be_edited(own: str) -> None:
    world, entra = _World(), _Entra()
    stored = BillingConnection.model_validate(_aws(own).model_dump(mode="json", by_alias=True))
    assert stored.aws_audience == own.strip()
    service, _, _ = await _service(_connector("aws", world, entra), stored)
    assert [item.aws_audience for item in await service.list_billing_connections(ACTOR)] == [own]

    # As the console does: every field back, with only the schedule changed.
    saved = await service.update_billing_connection(
        ACTOR, stored.id,
        BillingConnectionUpdate(
            name=stored.name, aws_role_arn=ROLE, aws_cur_bucket="contoso-cur", aws_audience=own,
            schedule=BillingSchedule(enabled=False, day_of_month=9),
        ),
    )
    assert (saved.schedule.day_of_month, saved.aws_audience) == (9, own)

    run = await service.start_billing_run(
        ACTOR, stored.id, NOVEMBER, acquisition_kind="scheduled"
    )
    # Whole, so that what to do isn't cut off where the failure is kept.
    assert (run.status_message or "").endswith("to use MOSAIC_BILLING_FEDERATION_AUDIENCE.")
    assert (world.requests, entra.scopes) == ([], [])

    await service.update_billing_connection(
        ACTOR, stored.id, BillingConnectionUpdate(aws_audience=None)
    )
    await service.check_billing_connection(ACTOR, stored.id)
    assert entra.scopes == [f"{AUDIENCE}/.default"]


@pytest.mark.parametrize("value", ["api://" + "a" * 600, "https://" + "a" * 5_000])
async def test_a_long_setting_stops_a_sign_in_and_not_the_app(value: str) -> None:
    settings = Settings(
        environment=Environment.TEST, auth_mode=AuthMode.LOCAL,
        repository_backend=RepositoryBackend.MEMORY, tenant_id=TENANT,
        billing_federation_audience=value,
    )
    world, entra = _World(), _Entra()
    check = await _connector(
        "aws", world, entra, settings.billing_federation_audience
    ).check_access(_aws())
    assert check.status == "failed"
    assert "MOSAIC_BILLING_FEDERATION_AUDIENCE has to be" in check.message
    assert "aaaa" not in check.message
    assert (world.requests, entra.scopes) == ([], [])


@pytest.mark.parametrize("model", [AnthropicFederation, OpenAiFederation])
def test_the_setting_takes_what_an_endpoints_entra_audience_takes(model: type[Any]) -> None:
    field = model.model_fields["entra_audience"]
    [pattern] = [item.pattern for item in field.metadata if hasattr(item, "pattern")]
    assert pattern == f"^{APPLICATION_ID_URI.pattern}$"
    for audience in (AUDIENCE, OWN_AUDIENCE, "api://contoso.com/mosaic"):
        assert re.fullmatch(pattern, audience)
        assert (
            billing_sign_in.configured_billing_audience(f" {audience} ", provider="AWS")
            == audience
        )


@pytest.mark.parametrize("provider", ["aws", "gcp"])
@pytest.mark.parametrize(
    "error", [ClientAuthenticationError(f"refused {ENTRA_TOKEN}"), RuntimeError(ENTRA_TOKEN)]
)
async def test_a_refusal_by_entra_is_said_without_what_entra_said(
    provider: str, error: Exception
) -> None:
    world, entra = _World(), _Entra(error)
    check = await _connector(provider, world, entra).check_access(
        _aws() if provider == "aws" else _google()
    )
    assert check.status == "failed"
    assert "Microsoft Entra" in check.message
    assert "MCP" not in check.message
    assert ENTRA_TOKEN not in check.model_dump_json()
    assert world.requests == []


@pytest.mark.parametrize(
    ("token", "said"),
    [
        (_entra_token(ver="2.0", azp="identity-client-id"), "requestedAccessTokenVersion"),
        (_entra_token(azp="identity-client-id"), "requestedAccessTokenVersion"),
        ("opaque", "couldn't read its own"),
    ],
)
async def test_aws_gets_only_a_token_whose_audience_it_compares(token: str, said: str) -> None:
    world, entra = _World(), _Entra(token=token)
    connector = _connector("aws", world, entra)
    check = await connector.check_access(_aws())
    assert check.status == "failed"
    assert said in check.message
    assert token not in check.model_dump_json()
    with pytest.raises(ValidationError, match=r"Entra token|version 2 token"):
        await connector.start_or_poll_acquisition(_aws(), _run(_aws()))
    assert world.requests == []

    # Google compares a token's real audience, whichever version it is.
    await _connector("gcp", world, _Entra(token=token)).check_access(_google())
    assert world.urls[0] == GOOGLE_STS


def test_the_app_gives_the_setting_to_both_readers() -> None:
    settings = Settings(
        environment=Environment.TEST, auth_mode=AuthMode.LOCAL,
        repository_backend=RepositoryBackend.MEMORY, tenant_id=TENANT,
        local_roles=["Admin"], billing_federation_audience=AUDIENCE,
    )
    with TestClient(create_app(settings)) as client:
        connectors = client.app.state.pricing_service._billing_connectors
        assert connectors["aws"]._federation_audience == AUDIENCE
        assert connectors["gcp"]._federation_audience == AUDIENCE
    assert Settings.model_fields["billing_federation_audience"].default == ""


# -- the addresses -----------------------------------------------------------------------------

OTHER_STS = [
    "https://evilgoogleapis.com/v1/token",
    "https://sts.googleapis.com.example.net/v1/token",
    "https://attacker.example.com/v1/token",
    "https://sts.googleapis.com@attacker.example.com/v1/token",
    "https://sts.us-east1.rep.googleapis.com/v1/token",
    "https://sts.mtls.googleapis.com/v1/token",
    "https://storage.googleapis.com/attacker-bucket/token",
    "https://sts.googleapis.com/v1/token/",
    "https://sts.googleapis.com/v1/introspect",
    "https://sts.googleapis.com/v1/token?next=1",
    "https://sts.googleapis.com:8443/v1/token",
    "http://sts.googleapis.com/v1/token",
    ["https://sts.googleapis.com/v1/token"],
]
OTHER_OAUTH = [
    "https://evilgoogleapis.com/token",
    "https://attacker.example.com/token",
    "https://oauth2.mtls.googleapis.com/token",
    "https://www.googleapis.com/oauth2/v4/token",
    "https://oauth2.googleapis.com/revoke",
    "http://oauth2.googleapis.com/token",
]
OTHER_IAM = [
    GOOGLE_IAM.replace("iamcredentials.googleapis.com", "evilgoogleapis.com"),
    GOOGLE_IAM.replace("iamcredentials.googleapis.com", "iamcredentials.mtls.googleapis.com"),
    GOOGLE_IAM.replace(
        "iamcredentials.googleapis.com", "iamcredentials.us-east1.rep.googleapis.com"
    ),
    GOOGLE_IAM.replace("generateAccessToken", "signJwt"),
    GOOGLE_IAM.replace("projects/-/", "projects/other/"),
    GOOGLE_IAM.replace(READER, "../../../v1/other@contoso.com"),
    GOOGLE_IAM.replace(READER, ""),
    GOOGLE_IAM.replace(READER, f"{READER}:signJwt?x="),
    f"{GOOGLE_IAM}?x=1",
    GOOGLE_IAM.replace("https:", "http:"),
]


@pytest.mark.parametrize(
    "secret",
    [
        *(_external(token_url=url) for url in OTHER_STS),
        *(_external(subject_token="embedded", token_url=url) for url in OTHER_STS[:1]),
        *(_key(token_uri=url) for url in OTHER_OAUTH),
        *(_external(service_account_impersonation_url=url) for url in OTHER_IAM),
    ],
    ids=_file_id,
)
async def test_another_address_in_a_stored_file_is_refused_before_any_request(
    secret: str,
) -> None:
    world, entra = _World(), _Entra()
    connector = _connector("gcp", world, entra)
    for connection in (_google(), _google(account=None)):
        check = await connector.check_access(connection, secret_value=secret)
        assert check.status == "failed"
        assert check.details["reason"] == "credentialAddressRefused"
        assert "evil" not in check.message and "attacker" not in check.message
        with pytest.raises(ValidationError):
            await connector.start_or_poll_acquisition(
                connection, _run(connection), secret_value=secret
            )
    assert (world.requests, entra.scopes) == ([], [])


@pytest.mark.parametrize(
    ("secret", "account", "addresses"),
    [
        (None, READER, [GOOGLE_STS, GOOGLE_IAM]),
        (None, None, [GOOGLE_STS]),
        ("raw-subject-token", READER, [GOOGLE_STS, GOOGLE_IAM]),
        (_external(), READER, [GOOGLE_STS, GOOGLE_IAM]),
        (_external(token_url=GOOGLE_STS), None, [GOOGLE_STS]),
        (
            _external(token_url=GOOGLE_STS, service_account_impersonation_url=GOOGLE_IAM),
            None,
            [GOOGLE_STS, GOOGLE_IAM],
        ),
        (
            _external(service_account_impersonation_url=GOOGLE_IAM),
            READER,
            [GOOGLE_STS, GOOGLE_IAM],
        ),
        (_key(), READER, [GOOGLE_OAUTH]),
        (_key(token_uri=GOOGLE_OAUTH), None, [GOOGLE_OAUTH]),
        (
            _key(client_email="key@contoso-finops.iam.gserviceaccount.com"),
            READER,
            [GOOGLE_OAUTH, GOOGLE_IAM],
        ),
    ],
    ids=_file_id,
)
async def test_google_sign_ins_reach_only_googles_own_three_addresses(
    secret: str | None, account: str | None, addresses: list[str]
) -> None:
    world, entra = _World(), _Entra()
    await _connector("gcp", world, entra).check_access(
        _google(account=account), secret_value=secret
    )
    # What follows the sign-in is the read of the table, which this world refuses.
    assert world.urls[:-1] == addresses
    assert world.urls[-1].startswith("https://bigquery.googleapis.com/")


async def test_a_file_and_a_connection_must_name_one_service_account() -> None:
    world, entra = _World(), _Entra()
    check = await _connector("gcp", world, entra).check_access(
        _google(account="someone-else@contoso-finops.iam.gserviceaccount.com"),
        secret_value=_external(service_account_impersonation_url=GOOGLE_IAM),
    )
    assert check.status == "failed"
    assert check.details["reason"] == "serviceAccountsDiffer"
    assert "gserviceaccount.com" not in check.message
    assert (world.requests, entra.scopes) == ([], [])


@pytest.mark.parametrize("status", [301, 302, 307, 308])
@pytest.mark.parametrize(
    ("provider", "redirecting", "secret"),
    [
        ("aws", AWS_STS, None),
        ("gcp", GOOGLE_STS, None),
        ("gcp", GOOGLE_IAM, None),
        ("gcp", GOOGLE_OAUTH, _key()),
    ],
    ids=_file_id,
)
async def test_no_sign_in_follows_a_redirect(
    provider: str, redirecting: str, secret: str | None, status: int
) -> None:
    def sign_in(request: httpx.Request) -> httpx.Response:
        if str(request.url) == redirecting:
            return httpx.Response(status, headers={"Location": "https://elsewhere.example.com/"})
        return httpx.Response(200, json={"access_token": STS_ANSWER})

    world, entra = _World(sign_in=sign_in), _Entra()
    check = await _connector(provider, world, entra).check_access(
        _aws() if provider == "aws" else _google(), secret_value=secret
    )
    assert check.status == "failed"
    assert world.urls[-1] == redirecting
    assert not any("elsewhere" in url for url in world.urls)


# -- nothing kept, and no other way in ---------------------------------------------------------


class _NoVault:
    """A vault that must not be read: these connections have no stored credential."""

    def __init__(self) -> None:
        self.read: list[str] = []

    async def __call__(self, uri: str) -> str:
        self.read.append(uri)
        return "a-stored-key"


async def _service(
    connector: BillingConnector, connection: BillingConnection
) -> tuple[PricingService, InMemoryPricingRepository, _NoVault]:
    repository, vault = InMemoryPricingRepository(), _NoVault()
    await repository.create_billing_connection(
        connection,
        AuditEvent(
            id="seed", tenant_id=TENANT, action="test.seed", resource_type="seed",
            resource_id="seed", actor_object_id="tester",
        ),
    )
    service = PricingService(
        repository,
        endpoint_repository=InMemoryModelEndpointRepository(),
        gateway_repository=InMemoryGatewayRepository(),
        billing_connectors={connection.provider: connector},
        secret_reader=vault,
    )
    return service, repository, vault


@pytest.mark.parametrize("provider", ["aws", "gcp"])
async def test_a_missing_setting_never_leads_to_a_stored_key(provider: str) -> None:
    world, entra = _World(), _Entra()
    connection = _aws() if provider == "aws" else _google()
    service, _, vault = await _service(_connector(provider, world, entra, None), connection)

    check = await service.check_billing_connection(ACTOR, connection.id)
    with pytest.raises(ValidationError, match="MOSAIC_BILLING_FEDERATION_AUDIENCE"):
        await service.start_billing_run(ACTOR, connection.id, NOVEMBER)
    # A scheduled fetch keeps its failure on the run, where the administrator finds it.
    run = await service.start_billing_run(
        ACTOR, connection.id, NOVEMBER, acquisition_kind="scheduled"
    )

    assert (check.status, run.status) == ("failed", "failed")
    assert "MOSAIC_BILLING_FEDERATION_AUDIENCE" in (run.status_message or "")
    assert (vault.read, world.requests, entra.scopes) == ([], [], [])


@pytest.mark.parametrize(
    ("provider", "refusing"),
    [("aws", AWS_STS), ("gcp", GOOGLE_STS), ("gcp", GOOGLE_IAM), ("gcp", "table")],
)
async def test_no_token_is_stored_logged_or_answered(
    provider: str, refusing: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Each step in turn is refused by an answer that repeats the token it was sent."""

    def sign_in(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == refusing or (refusing == "table" and "bigquery" in url):
            if provider == "aws":
                message = f"<Code>AccessDenied</Code><Message>no {ENTRA_TOKEN}</Message>"
                return httpx.Response(403, text=f"<Error>{message}</Error>")
            echoed = {GOOGLE_STS: ENTRA_TOKEN, GOOGLE_IAM: STS_ANSWER}.get(url, IMPERSONATED)
            return httpx.Response(403, json={"error": {"message": f"no {echoed}"}})
        if url == GOOGLE_IAM:
            return httpx.Response(200, json={"accessToken": IMPERSONATED})
        return httpx.Response(200, json={"access_token": STS_ANSWER})

    world, entra = _World(sign_in=sign_in), _Entra()
    connection = _aws() if provider == "aws" else _google()
    service, repository, _ = await _service(_connector(provider, world, entra), connection)

    with capture_logs() as logs, caplog.at_level(logging.DEBUG):
        check = await service.check_billing_connection(ACTOR, connection.id)
        with pytest.raises(DomainError) as refused:
            await service.start_billing_run(ACTOR, connection.id, NOVEMBER)
        run = await service.start_billing_run(
            ACTOR, connection.id, NOVEMBER, acquisition_kind="scheduled"
        )

    assert (check.status, run.status) == ("failed", "failed")
    assert entra.scopes and world.requests
    kept = " ".join(
        [
            check.model_dump_json(),
            run.model_dump_json(),
            refused.value.message,
            repr(refused.value.details),
            repr(vars(repository)),
            repr(logs),
            caplog.text,
        ]
    )
    assert connection.id in kept
    for secret in (ENTRA_TOKEN, STS_ANSWER, IMPERSONATED):
        assert secret not in kept
