"""Reading AWS's list of Anthropic models with the role that renews a Bedrock endpoint's key.

AWS is always a fake transport, its answers follow AWS's API reference, and its models are invented.
No test sends a request to AWS.
"""

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, cast
from uuid import uuid4

import httpx
import pytest
from aoai_double import FakeCognitiveServices
from azure.core.credentials import AccessToken
from azure.core.credentials_async import AsyncTokenCredential
from conftest import build_endpoint_service
from key_vault_double import FakeKeyStore
from mosaic_api.bedrock_key_lifecycle import RenewalInUse
from mosaic_api.domain import (
    ApiShape,
    AuditEvent,
    DeclaredDeployment,
    ModelEndpoint,
    ModelEndpointUpdate,
)
from mosaic_api.errors import ConflictError, DomainError, ValidationError
from mosaic_api.integrations.aws_federation import AwsRoleSignIn
from mosaic_api.integrations.bedrock_list_source import BedrockListSource
from mosaic_api.integrations.bedrock_model_list import LIST_STATEMENT, BedrockCatalogReader
from mosaic_api.integrations.billing_aws import AwsSessionCredentials, sign_aws_sigv4_headers
from mosaic_api.integrations.provider_model_list import MAX_PAGE_BYTES, MAX_PAGES
from mosaic_api.model_lifecycle import (
    DiscoveryRun,
    ProposalContextUpdate,
    ProposalList,
    ProposalSummary,
)
from mosaic_api.model_onboarding import ONBOARDING_SYSTEM_ACTOR, WATCHED_PATHS
from mosaic_api.repositories import (
    InMemoryCostCenterRepository,
    InMemoryDirectoryRepository,
    InMemoryEnvironmentRepository,
    InMemoryMcpEndpointRepository,
)
from mosaic_api.services import model_endpoints
from mosaic_api.services.directory import Actor
from mosaic_api.services.model_lifecycle import ModelLifecycleService
from pydantic import ValidationError as SchemaError
from structlog.testing import capture_logs
from test_bedrock_keys import (
    ACCESS_KEY,
    ACTOR,
    AUDIENCE,
    ENTRA_TOKEN,
    ROLE,
    SECRET_KEY,
    SESSION_TOKEN,
    TENANT,
    Entra,
    World,
    entra_token,
)
from test_observability import Startup, startup  # noqa: F401

RUNTIME = "https://bedrock-runtime.us-east-1.amazonaws.com"
MANTLE_HOST = "https://bedrock-mantle.us-east-1.api.aws"
OTHER_ROLE = "arn:aws:iam::111122223333:role/another-role"
NEVER_KEPT = "fictional-fact-mosaic-does-not-keep"
SONNET, OLD, FRESH = (
    f"anthropic.claude-{name}-v1:0" for name in ("example-5", "example-3", "example-6")
)


def model(model_id: str, **changes: Any) -> dict[str, Any]:
    """One FoundationModelSummary as AWS documents it, with facts MOSAIC doesn't keep."""

    return {
        "modelArn": f"arn:aws:bedrock:us-east-1::foundation-model/{model_id}",
        "modelId": model_id,
        "modelName": f"Name of {model_id}",
        "providerName": "Anthropic",
        "inputModalities": ["TEXT", NEVER_KEPT],
        "inferenceTypesSupported": ["ON_DEMAND"],
        "modelLifecycle": {"status": "ACTIVE", "startOfLifeTime": "2026-01-02T00:00:00Z"},
        **changes,
    }


def profile(profile_id: str, *model_ids: str, **changes: Any) -> dict[str, Any]:
    """One InferenceProfileSummary. The same model in two regions is one model."""

    return {
        "inferenceProfileId": profile_id,
        "inferenceProfileArn": f"arn:aws:bedrock:us-east-1:111122223333:x/{profile_id}",
        "inferenceProfileName": NEVER_KEPT,
        "description": NEVER_KEPT,
        "status": "ACTIVE",
        "type": "SYSTEM_DEFINED",
        "models": [
            {"modelArn": f"arn:aws:bedrock:{region}::foundation-model/{model_id}"}
            for model_id in model_ids for region in ("us-east-1", "us-west-2")
        ],
        **changes,
    }


class AwsLists:
    """AWS's control plane in one region. It refuses a request whose signature isn't right."""

    def __init__(self, world: World) -> None:
        self.world = world
        self.models = [model(SONNET), model(OLD)]
        self.profiles = [
            profile(f"us.{SONNET}", SONNET),
            profile(f"global.{SONNET}", SONNET),
            profile(f"us.{OLD}", OLD),
            profile("us.meta.llama-example-v1:0", "meta.llama-example-v1:0"),
        ]
        self.page_size = 100
        self.refuse: dict[str, int] = {}
        self.raw: dict[str, bytes] = {}
        self.error: Exception | None = None
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if not request.url.host.startswith("bedrock."):
            return self.world.aws.handler(request)
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        path = request.url.path
        secrets = {"x-echo": SESSION_TOKEN}
        if not self.signed(request):
            return httpx.Response(403, json={"message": "SignatureDoesNotMatch"})
        if path in self.refuse:
            return httpx.Response(
                self.refuse[path],
                headers={**secrets, "location": f"https://evil.example/{SECRET_KEY}"},
                json={"message": f"{ROLE} is not authorized {SESSION_TOKEN}"},
            )
        if path in self.raw:
            return httpx.Response(200, headers=secrets, content=self.raw[path])
        if path == "/foundation-models":
            assert dict(request.url.params) == {"byProvider": "Anthropic"}
            return httpx.Response(200, headers=secrets, json={"modelSummaries": self.models})
        assert path == "/inference-profiles"
        assert request.url.params["type"] == "SYSTEM_DEFINED"
        token = request.url.params.get("nextToken")
        start = int(token.rpartition("/")[2]) if token else 0
        body: dict[str, Any] = {
            "inferenceProfileSummaries": self.profiles[start : start + self.page_size]
        }
        if start + self.page_size < len(self.profiles):
            # Characters that a wrong encoding would sign differently from how they're sent.
            body["nextToken"] = f"a+b=c&d /{start + self.page_size}".replace(" ", "~")
        return httpx.Response(200, headers=secrets, json=body)

    @staticmethod
    def signed(request: httpx.Request) -> bool:
        """The signature AWS would compute from the request it received."""

        region = request.url.host.split(".")[1]
        expected = sign_aws_sigv4_headers(
            method=request.method,
            url=str(request.url),
            region=region,
            credentials=AwsSessionCredentials(ACCESS_KEY, SECRET_KEY, SESSION_TOKEN),
            timestamp=datetime.strptime(
                request.headers["x-amz-date"], "%Y%m%dT%H%M%SZ"
            ).replace(tzinfo=UTC),
            service="bedrock",
        )
        return (
            request.headers["authorization"] == expected["Authorization"]
            and request.headers["x-amz-security-token"] == SESSION_TOKEN
        )


class BedrockWorld:
    """MOSAIC with Bedrock endpoints, the role that renews their keys, and a fake AWS."""

    def __init__(self, audience: str = AUDIENCE) -> None:
        self.keys = World()
        self.aws = AwsLists(self.keys)
        self.http = httpx.AsyncClient(transport=httpx.MockTransport(self.aws.handler))
        self.repository = self.keys.endpoints
        self.service = build_endpoint_service(
            FakeCognitiveServices(),
            repository=self.repository,
            gateway_repository=self.keys.gateways,
            key_store=FakeKeyStore(),
        )
        sign_in = AwsRoleSignIn(
            cast(AsyncTokenCredential, self.keys.entra),
            audience=audience,
            client=self.http,
        )
        self.source = BedrockListSource(
            sign_in.session,
            BedrockCatalogReader(self.http).read,
            self.service.renewal_in_use,
            self.repository.get_endpoint,
        )
        self.lifecycle = ModelLifecycleService(
            self.repository,
            gateways=self.keys.gateways,
            environments=InMemoryEnvironmentRepository(
                self.keys.gateways, self.repository, InMemoryMcpEndpointRepository()
            ),
            cost_centers=InMemoryCostCenterRepository(InMemoryDirectoryRepository()),
            sources=[self.source],
        )

    @property
    def sign_ins(self) -> list[dict[str, str]]:
        return self.keys.aws.sign_ins

    async def endpoint(
        self, *declared: str, url: str = RUNTIME, role: str | None = ROLE, on: bool = True,
        **changes: Any,
    ) -> ModelEndpoint:
        endpoint = await self.keys.add(url=url, published=False, **changes)
        self.declare(endpoint, *(declared or (f"us.{SONNET}",)))
        if role is not None:
            await self.renew(endpoint, role)
        return await self.turn(endpoint, on=True) if on else self.stored(endpoint)

    def stored(self, endpoint: ModelEndpoint) -> ModelEndpoint:
        return self.repository.endpoints[endpoint.id]

    async def renew(self, endpoint: ModelEndpoint, role: str | None) -> None:
        """Key renewal as it is once someone turned it on with a role, or off."""

        record = await self.repository.get_bedrock_key(TENANT, endpoint.id)
        blank = record or self.keys.service._blank(endpoint)
        await self.repository.save_bedrock_key(
            blank.model_copy(update={
                "renews": role is not None, "role_arn": role, "setting_id": f"setting-{uuid4()}",
            })
        )

    async def turn(
        self, endpoint: ModelEndpoint, *, on: bool, shown: str | None = None
    ) -> ModelEndpoint:
        """Use the switch, as a page does that shows the role renewing the key now."""

        if on and shown is None:
            renewal = await self.service.renewal_in_use(endpoint)
            shown = renewal.role_arn if renewal else ROLE
        return await self.service.update(
            ACTOR, endpoint.id, ModelEndpointUpdate(read_model_list=on, model_list_role=shown)
            if on else ModelEndpointUpdate(read_model_list=False),
        )

    async def read(self, endpoint: ModelEndpoint, actor: Actor = ACTOR) -> DiscoveryRun:
        return await self.lifecycle.discover(actor, endpoint.id, uuid4())

    async def listed(self, endpoint: ModelEndpoint) -> ProposalList:
        return await self.lifecycle.list_proposals(ACTOR, endpoint.id)

    async def rows(self, endpoint: ModelEndpoint) -> dict[str, ProposalSummary]:
        return {row.model.model_name: row for row in (await self.listed(endpoint)).items}

    def declare(self, endpoint: ModelEndpoint, *model_ids: str) -> None:
        self.repository.endpoints[endpoint.id] = self.stored(endpoint).model_copy(
            update={
                "declared_deployments": [
                    DeclaredDeployment(
                        deployment_name=item, model_name="claude-example",
                        api_shape=ApiShape.ANTHROPIC_MESSAGES,
                    )
                    for item in model_ids
                ]
            }
        )

    def everything_saved(self) -> str:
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
def world() -> BedrockWorld:
    return BedrockWorld()


def nothing_secret_in(world: BedrockWorld, *places: str) -> None:
    for secret in (SECRET_KEY, SESSION_TOKEN[:40], ACCESS_KEY, ENTRA_TOKEN):
        for place in (world.everything_saved(), *places):
            assert secret not in place


# -- what is sent, and what is kept ----------------------------------------------------------------


@pytest.mark.parametrize("url", [RUNTIME, MANTLE_HOST])
async def test_reads_two_lists_with_the_role_and_sends_no_key(
    world: BedrockWorld, url: str
) -> None:
    world.aws.models = [
        model(OLD, modelLifecycle={"status": "LEGACY", "endOfLifeTime": "2027-02-14T00:00:00Z"})
    ]
    world.aws.profiles = [profile(f"us.{OLD}", OLD)]
    endpoint = await world.endpoint(f"us.{OLD}", url=url)
    with capture_logs() as logs:
        run = await world.read(endpoint)
    assert run.status == "complete", run.findings

    [sign_in] = world.sign_ins
    assert sign_in["RoleArn"] == ROLE
    assert [(item.method, item.url.host, item.url.path) for item in world.aws.requests] == [
        ("GET", "bedrock.us-east-1.amazonaws.com", "/foundation-models"),
        ("GET", "bedrock.us-east-1.amazonaws.com", "/inference-profiles"),
    ]
    for request in world.aws.requests:
        assert request.content == b"" and "x-api-key" not in request.headers
        assert request.headers["authorization"].startswith("AWS4-HMAC-SHA256 ")
    # The endpoint's key wasn't even read.
    assert world.keys.vault.reads == 0

    row = (await world.rows(endpoint))[OLD]
    assert (row.display_name, row.lifecycle_status, str(row.retires_on), row.profiles) == (
        f"Name of {OLD}", "LEGACY", "2027-02-14", [f"us.{OLD}"],
    )
    assert [item.name for item in row.deployments] == [f"us.{OLD}"]
    saved = world.everything_saved()
    assert NEVER_KEPT not in saved and "2026-01-02" not in saved
    nothing_secret_in(world, json.dumps(logs, default=str))


async def test_govcloud_is_read_in_its_own_region_and_partition(world: BedrockWorld) -> None:
    role = "arn:aws-us-gov:iam::111122223333:role/mosaic-bedrock-keys"
    arn = f"arn:aws-us-gov:bedrock:us-gov-west-1::foundation-model/{SONNET}"
    world.aws.profiles = [profile(f"us-gov.{SONNET}", models=[{"modelArn": arn}])]
    endpoint = await world.endpoint(
        f"us-gov.{SONNET}", url="https://bedrock-runtime.us-gov-west-1.amazonaws.com", role=role
    )
    assert (await world.read(endpoint)).status == "complete"
    assert {item.url.host for item in world.aws.requests} == {
        "bedrock.us-gov-west-1.amazonaws.com"
    }
    assert (await world.rows(endpoint))[SONNET].profiles == [f"us-gov.{SONNET}"]


async def test_every_page_of_profiles_is_read(world: BedrockWorld) -> None:
    world.aws.page_size = 1
    endpoint = await world.endpoint()
    run = await world.read(endpoint)
    assert run.status == "complete", run.findings
    assert len(world.aws.requests) == 1 + len(world.aws.profiles)
    # One sign-in serves the whole read.
    assert len(world.sign_ins) == 1


async def test_the_token_for_the_next_page_isnt_logged(
    world: BedrockWorld,
    startup: Startup,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The HTTP client logs each request's address, and AWS's token is part of it."""

    startup.run("INFO")
    world.aws.page_size = 1
    endpoint = await world.endpoint()
    caplog.clear()
    assert (await world.read(endpoint)).status == "complete"
    assert any("nextToken" in str(item.url) for item in world.aws.requests)
    logged = " ".join(record.getMessage() for record in caplog.records)
    assert "nextToken" not in logged and "bedrock.us-east-1" not in logged


# -- beside what was declared ----------------------------------------------------------------------


async def test_a_declared_profile_is_shown_on_the_model_aws_says_it_reaches(
    world: BedrockWorld,
) -> None:
    endpoint = await world.endpoint(f"us.{SONNET}", OLD, "us.anthropic.claude-mistyped-v1:0")
    await world.read(endpoint)
    rows = await world.rows(endpoint)
    assert {
        name: (row.listed, row.change, [item.name for item in row.deployments])
        for name, row in rows.items()
    } == {
        SONNET: (True, "baseline", [f"us.{SONNET}"]),
        # Declared by the model's own ID.
        OLD: (True, "baseline", [OLD]),
        "us.anthropic.claude-mistyped-v1:0": (
            False, "deploymentOnly", ["us.anthropic.claude-mistyped-v1:0"],
        ),
    }
    assert rows[SONNET].profiles == [f"global.{SONNET}", f"us.{SONNET}"]
    # What is declared is shown as it is now, without another read.
    world.declare(endpoint, f"global.{SONNET}")
    rows = await world.rows(endpoint)
    assert set(rows) == {SONNET, OLD}
    assert [item.name for item in rows[SONNET].deployments] == [f"global.{SONNET}"]


async def test_a_profile_can_name_a_model_the_regions_own_list_leaves_out(
    world: BedrockWorld,
) -> None:
    world.aws.profiles.append(profile(f"global.{FRESH}", FRESH))
    endpoint = await world.endpoint(f"global.{FRESH}")
    await world.read(endpoint)
    row = (await world.rows(endpoint))[FRESH]
    assert row.listed and row.deployments
    # AWS gave no name or status for it here, so none is made up.
    assert (row.display_name, row.lifecycle_status, row.retires_on) == (None, None, None)


async def test_what_changes_between_reads(world: BedrockWorld) -> None:
    waiting = f"us.{FRESH}"
    endpoint = await world.endpoint(f"us.{OLD}", waiting)
    await world.read(endpoint)
    assert (await world.rows(endpoint))[waiting].change == "deploymentOnly"

    # The declared profile appears, with its model. A date is set for another model.
    world.aws.models = [
        model(SONNET, modelLifecycle={"status": "LEGACY", "endOfLifeTime": "2027-02-14"}),
        model(OLD), model(FRESH),
    ]
    world.aws.profiles.append(profile(waiting, FRESH))
    await world.read(endpoint)
    rows = await world.rows(endpoint)
    assert waiting not in rows
    assert (rows[FRESH].change, [item.name for item in rows[FRESH].deployments]) == (
        "new", [waiting],
    )
    assert (rows[SONNET].change, rows[SONNET].retirement_added) == ("changed", True)

    # A model leaves with its profile. What was declared still says which model that was.
    world.aws.models = [model(SONNET), model(FRESH)]
    world.aws.profiles = [item for item in world.aws.profiles
                          if item["inferenceProfileId"] != f"us.{OLD}"]
    await world.read(endpoint)
    rows = await world.rows(endpoint)
    assert (rows[OLD].listed, rows[OLD].change, [item.name for item in rows[OLD].deployments]) == (
        False, "unlisted", [f"us.{OLD}"],
    )
    assert f"us.{OLD}" not in rows
    # If AWS sends the profile to another model, only that one has it.
    world.aws.profiles.append(profile(f"us.{OLD}", FRESH))
    await world.read(endpoint)
    rows = await world.rows(endpoint)
    assert rows[OLD].deployments == []
    assert {item.name for item in rows[FRESH].deployments} == {waiting, f"us.{OLD}"}


# -- partial and refused reads ---------------------------------------------------------------------


PROFILE_WITHOUT_MODELS = {"inferenceProfileId": "us.x"}
PROFILE_WITH_NONE = profile("us.x")


@pytest.mark.parametrize(
    ("path", "body", "reason"),
    [
        ("/foundation-models", b"not json", "wasn't a list"),
        ("/foundation-models", b'{"modelSummaries": {}}', "wasn't a list"),
        ("/foundation-models", b'{"modelSummaries": [1]}', "wasn't a list"),
        ("/foundation-models", b'{"modelSummaries": [{"modelName": "x"}]}', "without an ID"),
        ("/foundation-models", {"modelSummaries": [model(OLD), model(OLD)]}, "repeated"),
        (
            "/foundation-models",
            {"modelSummaries": [model(OLD, modelLifecycle={"endOfLifeTime": "soon"})]},
            "date",
        ),
        ("/foundation-models", {"modelSummaries": [model(OLD, modelLifecycle="LEGACY")]}, "status"),
        ("/foundation-models", {"modelSummaries": [model(OLD, modelLifecycle=[])]}, "status"),
        ("/foundation-models", b" " * (MAX_PAGE_BYTES + 1), "larger"),
        ("/inference-profiles", b"{}", "wasn't a list"),
        (
            "/inference-profiles",
            {"inferenceProfileSummaries": [PROFILE_WITHOUT_MODELS]},
            "wasn't a list",
        ),
        (
            "/inference-profiles",
            {"inferenceProfileSummaries": [PROFILE_WITH_NONE]},
            "without a model",
        ),
        (
            "/inference-profiles",
            {"inferenceProfileSummaries": [profile("us.x", models=[{"modelArn": "?"}])]},
            "couldn't read",
        ),
        (
            "/inference-profiles",
            {"inferenceProfileSummaries": [], "nextToken": "always-the-same"},
            "next page",
        ),
        ("/inference-profiles", {"inferenceProfileSummaries": [], "nextToken": 7}, "next page"),
    ],
    ids=[
        "notJson", "noList", "oddEntry", "noId", "repeated", "badDate",
        "textStatus", "listStatus", "tooLarge", "noProfiles",
        "noModels", "emptyModels", "badArn", "loop", "oddToken",
    ],
)
async def test_a_partial_read_leaves_the_last_complete_one(
    world: BedrockWorld, path: str, body: Any, reason: str
) -> None:
    endpoint = await world.endpoint()
    complete = await world.read(endpoint)
    before = (await world.listed(endpoint)).items
    world.aws.raw[path] = body if isinstance(body, bytes) else json.dumps(body).encode()
    run = await world.read(endpoint)
    assert run.status == "partial" and reason in run.findings[0]
    after = await world.listed(endpoint)
    assert after.last_complete is not None and after.last_complete.id == complete.id
    assert after.items == before


async def test_a_list_that_never_ends_is_partial(world: BedrockWorld) -> None:
    world.aws.page_size = 1
    world.aws.profiles = [profile(f"us.x{index}", SONNET) for index in range(MAX_PAGES + 1)]
    endpoint = await world.endpoint()
    run = await world.read(endpoint)
    assert run.status == "partial" and "more pages" in run.findings[0]
    assert len(world.aws.requests) == 1 + MAX_PAGES


async def test_a_profile_on_two_pages_makes_the_read_partial(world: BedrockWorld) -> None:
    """Its two answers can name different models, and neither is known to be the right one."""

    endpoint = await world.endpoint()
    await world.read(endpoint)
    before = (await world.listed(endpoint)).items
    world.aws.page_size = 1
    world.aws.profiles = [profile(f"us.{SONNET}", SONNET), profile(f"us.{SONNET}", OLD)]
    run = await world.read(endpoint)
    assert run.status == "partial" and "repeated an inference profile" in run.findings[0]
    assert (await world.listed(endpoint)).items == before


@pytest.mark.parametrize("changes", [{"modelLifecycle": None}, {}])
async def test_a_model_without_a_lifecycle_has_an_unknown_status(
    world: BedrockWorld, changes: dict[str, Any]
) -> None:
    entry = {**model(SONNET), **changes}
    if not changes:
        del entry["modelLifecycle"]
    world.aws.models = [entry]
    endpoint = await world.endpoint()
    assert (await world.read(endpoint)).status == "complete"
    row = (await world.rows(endpoint))[SONNET]
    assert row.listed and (row.lifecycle_status, row.retires_on) == (None, None)


async def test_an_id_that_cant_be_declared_is_counted_and_left_out(world: BedrockWorld) -> None:
    world.aws.models.append(model("anthropic." + "x" * 60))
    world.aws.profiles.append(profile("us." + "y" * 70, SONNET))
    endpoint = await world.endpoint()
    run = await world.read(endpoint)
    assert run.status == "complete"
    assert run.findings == ["2 listed models have IDs MOSAIC can't use, so they aren't shown."]


@pytest.mark.parametrize(
    ("path", "action"),
    [
        ("/foundation-models", "bedrock:ListFoundationModels"),
        ("/inference-profiles", "bedrock:ListInferenceProfiles"),
    ],
)
async def test_a_missing_permission_is_named(
    world: BedrockWorld, path: str, action: str
) -> None:
    world.aws.refuse[path] = 403
    endpoint = await world.endpoint()
    with capture_logs() as logs:
        run = await world.read(endpoint)
    assert run.status == "failed"
    assert f"AWS refused {action}." in run.findings[0]
    nothing_secret_in(world, run.findings[0], json.dumps(logs, default=str))


@pytest.mark.parametrize("status", [302, 400, 429, 500])
async def test_another_refusal_repeats_nothing_aws_said(
    world: BedrockWorld, status: int
) -> None:
    world.aws.refuse["/foundation-models"] = status
    endpoint = await world.endpoint()
    run = await world.read(endpoint)
    assert run.status == "failed" and f"(HTTP {status})" in run.findings[0]
    # A redirect isn't followed.
    assert len(world.aws.requests) == 1
    assert "not authorized" not in run.findings[0]
    nothing_secret_in(world, run.findings[0])


async def test_a_transport_error_that_quotes_the_session_goes_no_further(
    world: BedrockWorld,
) -> None:
    world.aws.error = httpx.ConnectError(f"could not send {SESSION_TOKEN}")
    endpoint = await world.endpoint()
    with capture_logs() as logs:
        run = await world.read(endpoint)
    assert run.status == "failed"
    nothing_secret_in(world, run.findings[0], json.dumps(logs, default=str))


async def test_a_refused_sign_in_says_what_to_check_and_reads_nothing(
    world: BedrockWorld,
) -> None:
    world.keys.aws.sts_error = (403, "AccessDenied")
    endpoint = await world.endpoint()
    run = await world.read(endpoint)
    assert run.status == "failed" and "trust policy" in run.findings[0]
    assert world.aws.requests == []
    nothing_secret_in(world, run.findings[0])


@pytest.mark.parametrize("audience", ["", "api://AzureADTokenExchange"])
async def test_a_read_without_a_safe_audience_says_what_to_set_and_asks_nobody(
    audience: str,
) -> None:
    world = BedrockWorld(audience)
    run = await world.read(await world.endpoint())
    assert run.status == "failed"
    assert "MOSAIC_AWS_FEDERATION_AUDIENCE" in run.findings[0]
    assert "application ID URI" in run.findings[0]
    assert (world.keys.entra.asked, world.sign_ins, world.aws.requests) == (0, [], [])


async def test_a_version_2_token_reads_nothing_at_aws(world: BedrockWorld) -> None:
    world.keys.entra.token = entra_token(ver="2.0", azp="identity-client-id")
    run = await world.read(await world.endpoint())
    assert run.status == "failed"
    assert "version 2 token" in run.findings[0]
    assert "requestedAccessTokenVersion" in run.findings[0]
    assert (world.sign_ins, world.aws.requests) == ([], [])
    nothing_secret_in(world, run.findings[0])


# -- the switch, and the role it was turned on for -------------------------------------------------


async def test_reading_is_off_until_an_administrator_turns_it_on(world: BedrockWorld) -> None:
    endpoint = await world.endpoint(on=False)
    assert not endpoint.reads_model_list()
    with pytest.raises(ConflictError, match="turned off"):
        await world.read(endpoint)
    on = await world.turn(endpoint, on=True)
    assert on.model_list is not None and on.model_list.role_arn == ROLE
    assert on.model_list.changed_by == ACTOR.object_id
    off = await world.turn(endpoint, on=False)
    assert not off.reads_model_list()
    events: list[AuditEvent] = [
        item for item in world.repository.audit_events.values()
        if item.action.startswith("modelEndpoint.modelListReading")
    ]
    assert [(item.action.rpartition("Turned")[2], item.details) for item in events] == [
        ("On", {"roleArn": ROLE}), ("Off", {"roleArn": ROLE}),
    ]
    # Turning it on or off signs in to nothing.
    assert world.sign_ins == [] and world.aws.requests == []


async def test_it_needs_the_role_that_renews_the_key(world: BedrockWorld) -> None:
    endpoint = await world.endpoint(role=None, on=False)
    with pytest.raises(ConflictError, match="Turn on Renew automatically first"):
        await world.turn(endpoint, on=True)
    assert not world.stored(endpoint).reads_model_list()


async def test_agreeing_to_one_role_never_turns_it_on_for_another(world: BedrockWorld) -> None:
    """Renewal can move to another role while the page that names the first one is open."""

    endpoint = await world.endpoint(on=False)
    await world.renew(endpoint, OTHER_ROLE)
    with pytest.raises(ConflictError, match="Another AWS role renews"):
        await world.turn(endpoint, on=True, shown=ROLE)
    with pytest.raises(ConflictError, match="Name the AWS role"):
        await world.service.update(
            ACTOR, endpoint.id, ModelEndpointUpdate(read_model_list=True)
        )
    assert world.stored(endpoint).model_list is None


def test_the_role_is_sent_only_to_turn_it_on() -> None:
    for body in (
        {"modelListRole": ROLE},
        {"readModelList": False, "modelListRole": ROLE},
        {"readModelList": True, "modelListRole": ROLE, "name": "New name"},
    ):
        with pytest.raises(SchemaError):
            ModelEndpointUpdate.model_validate(body)


@pytest.mark.parametrize("through", [[None], [OTHER_ROLE]])
async def test_the_same_role_after_renewal_changed_has_to_be_agreed_to_again(
    world: BedrockWorld, through: list[str | None]
) -> None:
    """Off and on again, or to another role and back."""

    endpoint = await world.endpoint()
    await world.read(endpoint)
    signed_in = len(world.sign_ins)
    for role in (*through, ROLE):
        await world.renew(endpoint, role)
    run = await world.read(endpoint)
    assert run.status == "failed" and "Key renewal was changed" in run.findings[0]
    assert len(world.sign_ins) == signed_in
    await world.turn(endpoint, on=True)
    assert (await world.read(endpoint)).status == "complete"
    # It's the same role, so the list is compared with the last one as before.
    assert {row.change for row in (await world.rows(endpoint)).values()} == {"unchanged"}


@pytest.mark.parametrize("role", [OTHER_ROLE, None])
async def test_another_role_has_to_be_agreed_to_again(
    world: BedrockWorld, role: str | None
) -> None:
    endpoint = await world.endpoint()
    complete = await world.read(endpoint)
    signed_in = len(world.sign_ins)
    await world.renew(endpoint, role)
    run = await world.read(endpoint)
    assert run.status == "failed" and "Turn on reading AWS's model list again" in run.findings[0]
    before = await world.rows(endpoint)
    assert len(world.sign_ins) == signed_in
    # The last list stays until a list is read with the new role.
    listed = await world.listed(endpoint)
    assert listed.last_complete is not None and listed.last_complete.id == complete.id
    if role is not None:
        again = await world.turn(endpoint, on=True)
        assert again.model_list is not None and again.model_list.role_arn == role
        # The earlier role's list is still there until this one's has been read in full.
        world.aws.refuse["/foundation-models"] = 403
        assert (await world.read(endpoint)).status == "failed"
        assert await world.rows(endpoint) == before
        world.aws.refuse.clear()
        assert (await world.read(endpoint)).status == "complete"
        assert world.sign_ins[-1]["RoleArn"] == role
        # It may be another AWS account's, so it's a first read, not a list of changes.
        assert {row.change for row in (await world.rows(endpoint)).values()} == {"baseline"}


async def test_nothing_new_is_drafted_from_an_earlier_roles_list(world: BedrockWorld) -> None:
    """Before the new role's first read, the earlier list is only something to look at."""

    endpoint = await world.endpoint()
    await world.read(endpoint)
    shown = await world.rows(endpoint)

    async def save(revision: int) -> None:
        row = shown[SONNET]
        detail = await world.lifecycle.get_proposal(ACTOR, endpoint.id, row.id)
        await world.lifecycle.save_context(
            ACTOR, endpoint.id, row.id,
            ProposalContextUpdate(
                evidence_run_id=detail.evidence.id, evidence_digest=detail.evidence_digest,
                expected_revision=revision,
            ),
        )

    await save(0)
    await world.renew(endpoint, OTHER_ROLE)
    await world.turn(endpoint, on=True)
    listed = await world.listed(endpoint)
    assert not listed.evidence_current and {item.model.model_name for item in listed.items} == {
        *shown
    }
    assert (await world.rows(endpoint))[SONNET].context_status == "outOfDate"
    with pytest.raises(ConflictError, match="Evidence changed"):
        await save(1)
    await world.read(endpoint)
    assert (await world.listed(endpoint)).evidence_current
    await save(1)


async def test_a_draft_isnt_saved_if_the_role_changes_while_it_waits(
    world: BedrockWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    endpoint = await world.endpoint()
    await world.read(endpoint)
    row = (await world.rows(endpoint))[SONNET]
    detail = await world.lifecycle.get_proposal(ACTOR, endpoint.id, row.id)
    estate = world.lifecycle._estate

    async def slowly(current: ModelEndpoint) -> Any:
        # After the first check, and before the lease.
        monkeypatch.setattr(world.lifecycle, "_estate", estate)
        await world.renew(endpoint, OTHER_ROLE)
        await world.turn(endpoint, on=True)
        return await estate(current)

    monkeypatch.setattr(world.lifecycle, "_estate", slowly)
    with pytest.raises(ConflictError, match="Evidence changed"):
        await world.lifecycle.save_context(
            ACTOR, endpoint.id, row.id,
            ProposalContextUpdate(
                evidence_run_id=detail.evidence.id, evidence_digest=detail.evidence_digest,
                expected_revision=0,
            ),
        )
    assert (await world.rows(endpoint))[SONNET].context_status == "notSaved"


async def test_turning_it_off_isnt_lost_while_someone_else_turns_it_on(
    world: BedrockWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second person sees it still off. If they're told it's off, it has to stay off."""

    endpoint = await world.endpoint(on=False)
    find = world.service.renewal_in_use
    waiting, go_on = asyncio.Event(), asyncio.Event()

    async def slowly(endpoint: ModelEndpoint) -> RenewalInUse | None:
        waiting.set()
        await go_on.wait()
        return await find(endpoint)

    monkeypatch.setattr(world.service, "renewal_in_use", slowly)
    turning_on = asyncio.create_task(world.turn(endpoint, on=True, shown=ROLE))
    await waiting.wait()
    turning_off = asyncio.create_task(world.turn(endpoint, on=False))
    await asyncio.wait({turning_off}, timeout=0.05)
    go_on.set()
    await turning_on
    told_off = await turning_off
    assert not told_off.reads_model_list()
    assert not world.stored(endpoint).reads_model_list()


async def off(world: BedrockWorld, endpoint: ModelEndpoint) -> None:
    await world.turn(endpoint, on=False)


async def off_and_on(world: BedrockWorld, endpoint: ModelEndpoint) -> None:
    """The same role again, but a decision made after this read began."""

    await world.turn(endpoint, on=False)
    await world.turn(endpoint, on=True)


async def role_changed(world: BedrockWorld, endpoint: ModelEndpoint) -> None:
    await world.renew(endpoint, OTHER_ROLE)


async def renewal_off(world: BedrockWorld, endpoint: ModelEndpoint) -> None:
    await world.renew(endpoint, None)


async def address(world: BedrockWorld, endpoint: ModelEndpoint) -> None:
    world.repository.endpoints[endpoint.id] = ModelEndpoint.model_validate(
        {**world.stored(endpoint).model_dump(), "endpoint": MANTLE_HOST}
    )


async def removed(world: BedrockWorld, endpoint: ModelEndpoint) -> None:
    await world.service.delete(ACTOR, endpoint.id)


@pytest.mark.parametrize(
    "change", [off, off_and_on, role_changed, renewal_off, address, removed]
)
@pytest.mark.parametrize("after", [0, 1, 2])
async def test_a_change_during_the_read_stops_it_and_saves_nothing(
    world: BedrockWorld,
    change: Callable[[BedrockWorld, ModelEndpoint], Awaitable[None]],
    after: int,
) -> None:
    """After the sign-in, after the first list, and after the last."""

    endpoint = await world.endpoint()
    send = world.http.send
    answered = -1

    async def then_change(request: httpx.Request, **kwargs: Any) -> httpx.Response:
        nonlocal answered
        response = await send(request, **kwargs)
        answered += 1
        if answered == after:
            await change(world, endpoint)
        return response

    world.http.send = then_change  # type: ignore[method-assign]
    try:
        assert (await world.read(endpoint)).status == "failed"
    except DomainError:
        assert change in {address, removed}
    assert len(world.aws.requests) == after
    assert not [
        item for item in world.repository._lifecycle.values()
        if item.entity_type == "modelDiscoveryRow"
    ]
    if change is removed:
        assert endpoint.id not in world.repository.endpoints
        assert world.repository._lifecycle == {}


@pytest.mark.parametrize("change", [off, off_and_on, role_changed, renewal_off, removed])
async def test_a_change_while_entra_answers_stops_the_sign_in(
    world: BedrockWorld,
    monkeypatch: pytest.MonkeyPatch,
    change: Callable[[BedrockWorld, ModelEndpoint], Awaitable[None]],
) -> None:
    """MOSAIC needs its own token first, and that can take a while."""

    endpoint = await world.endpoint()
    answer = Entra.get_token

    async def slowly(self: Entra, *scopes: str, **options: Any) -> AccessToken:
        await change(world, endpoint)
        return await answer(self, *scopes, **options)

    monkeypatch.setattr(Entra, "get_token", slowly)
    try:
        assert (await world.read(endpoint)).status == "failed"
    except DomainError:
        assert change is removed
    assert world.sign_ins == [] and world.aws.requests == []


async def test_the_key_view_says_which_renewal_is_on(world: BedrockWorld) -> None:
    """The console compares it with the one reading was turned on for."""

    endpoint = await world.endpoint()
    agreed = world.stored(endpoint).model_list
    [view] = await world.keys.service.list_keys(ACTOR)
    assert agreed is not None and view.renewal_id == agreed.renewal_id is not None
    await world.renew(endpoint, None)
    [view] = await world.keys.service.list_keys(ACTOR)
    assert view.renewal_id is None


async def test_each_decision_is_told_apart_when_the_clock_stands_still(
    world: BedrockWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A coarse clock gives two quick decisions the same time."""

    still = datetime(2026, 12, 23, 12, tzinfo=UTC)
    monkeypatch.setattr(model_endpoints, "utc_now", lambda: still)
    endpoint = await world.endpoint()
    times = []
    for on in (False, True, False, True):
        settings = (await world.turn(endpoint, on=on)).model_list
        assert settings is not None
        times.append(settings.changed_at)
    assert times == sorted(set(times)) and times[0] > still


async def test_an_altered_address_never_gets_a_sign_in(world: BedrockWorld) -> None:
    endpoint = await world.endpoint()
    world.repository.endpoints[endpoint.id] = ModelEndpoint.model_validate(
        {**world.stored(endpoint).model_dump(), "endpoint": "https://bedrock.evil.example"}
    )
    with pytest.raises(ValidationError, match="didn't sign in"):
        await world.read(endpoint)
    assert world.sign_ins == [] and world.aws.requests == []


async def test_automation_is_refused_twice(world: BedrockWorld) -> None:
    endpoint = await world.endpoint()
    path = world.lifecycle.path(endpoint)
    assert path is not None and path.source == "bedrockCatalog" and path not in WATCHED_PATHS
    system = replace(ACTOR, object_id=ONBOARDING_SYSTEM_ACTOR)
    with pytest.raises(ValidationError, match="only when an administrator asks"):
        await world.read(endpoint, system)
    with pytest.raises(ValidationError, match="only when an administrator asks"):
        await world.source.read(system, endpoint)
    assert world.sign_ins == []


async def test_turning_it_off_keeps_the_last_list_and_removal_deletes_it(
    world: BedrockWorld,
) -> None:
    endpoint = await world.endpoint()
    run = await world.read(endpoint)
    await world.turn(endpoint, on=False)
    listed = await world.listed(endpoint)
    assert listed.last_complete is not None and listed.last_complete.id == run.id
    assert SONNET in await world.rows(endpoint)
    await world.service.delete(ACTOR, endpoint.id)
    assert world.repository._lifecycle == {}


@pytest.mark.parametrize(
    "changes", [{"azure_cloud": "government"}, {"key_stored_by_mosaic": False}]
)
async def test_an_endpoint_that_cant_have_a_role_says_so(
    world: BedrockWorld, changes: dict[str, Any]
) -> None:
    endpoint = await world.endpoint(role=None, on=False, **changes)
    listed = await world.listed(endpoint)
    assert not listed.supported
    assert "can't renew this one's" in (listed.unsupported_reason or "")
    with pytest.raises(ValidationError, match="whose key MOSAIC can renew"):
        await world.turn(endpoint, on=True)


# -- the role's policy -----------------------------------------------------------------------------


@pytest.mark.parametrize("url", [RUNTIME, MANTLE_HOST])
async def test_the_policy_has_the_two_list_actions_only_while_reading_is_on(
    world: BedrockWorld, url: str
) -> None:
    # The console shows the same statement in ``provider-model-list.ts``.
    assert LIST_STATEMENT == {
        "Effect": "Allow",
        "Action": ["bedrock:ListFoundationModels", "bedrock:ListInferenceProfiles"],
        "Resource": "*",
    }

    endpoint = await world.endpoint(url=url, on=False)

    async def policy(role: str | None = ROLE) -> list[Any]:
        setup = await world.keys.service.role_setup(ACTOR, endpoint.id, role)
        return cast(list[Any], json.loads(setup.permissions_policy)["Statement"])

    without = await policy()
    await world.turn(endpoint, on=True)
    assert await policy() == [*without, LIST_STATEMENT]
    # Nobody agreed to give them to a role that would replace it, or to one not named yet.
    assert await policy(OTHER_ROLE) == without
    assert LIST_STATEMENT not in await policy(None)
    await world.turn(endpoint, on=False)
    assert await policy() == without
    # What was agreed to ends when renewal does, even if the same role comes back.
    await world.turn(endpoint, on=True)
    for role in (None, ROLE):
        await world.renew(endpoint, role)
        assert await policy() == without
    await world.turn(endpoint, on=True)
    assert await policy() == [*without, LIST_STATEMENT]
    if url == MANTLE_HOST:
        # Until then, this role can do nothing on AWS's main Bedrock service.
        assert '"bedrock:' not in json.dumps([item["Action"] for item in without])
