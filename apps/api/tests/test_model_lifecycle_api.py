from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
from aoai_double import AI_PROJECT_ID, AI_RESOURCE_ID, FakeCognitiveServices
from conftest import build_aoai_arm_client
from fastapi.testclient import TestClient
from mosaic_api.auth import LocalAuthenticator
from mosaic_api.cost_centers import CostCenter
from mosaic_api.domain import (
    AuditEvent,
    ModelEndpoint,
    ModelProvider,
    PublishedResource,
    PublishedResourceKind,
    general_cost_center_id,
    utc_now,
)
from mosaic_api.errors import ConflictError
from mosaic_api.integrations.aoai.client import CognitiveServicesClient
from mosaic_api.integrations.aoai.lifecycle_source import AzureAccountLifecycleSource
from mosaic_api.integrations.provider_list_source import MODEL_LISTS
from mosaic_api.model_deployments import DeploymentModelRef
from mosaic_api.model_lifecycle import (
    CatalogListing,
    DiscoveryRun,
    DiscoverySource,
    LifecycleRecord,
    SourceReading,
)
from mosaic_api.model_pools import ModelPool, PoolMember, PoolModel
from mosaic_api.services import model_lifecycle
from mosaic_api.services.directory import Actor
from mosaic_api.services.model_lifecycle import _UNSUPPORTED_REASONS, ModelLifecycleService

OLD = {"format": "OpenAI", "name": "gpt-4o", "version": "2024-08-06"}
NEW = {"format": "OpenAI", "name": "gpt-4o", "version": "2024-11-20"}


@pytest.fixture
def discovery(endpoint_client: TestClient) -> Iterator[tuple[TestClient, FakeCognitiveServices]]:
    state = endpoint_client.app.state
    fake = FakeCognitiveServices()
    fake.models = [OLD]
    fake.deployments = [
        {
            "name": "existing-chat",
            "properties": {"model": OLD, "provisioningState": "Succeeded"},
        }
    ]
    arm = build_aoai_arm_client(fake)
    state.model_lifecycle_service = ModelLifecycleService(
        state.model_endpoint_repository,
        gateways=state.gateway_repository,
        environments=state.environment_repository,
        cost_centers=state.cost_center_repository,
        sources=[AzureAccountLifecycleSource(lambda item: CognitiveServicesClient(arm, item))],
    )
    yield endpoint_client, fake


def register(client: TestClient, resource: str = AI_RESOURCE_ID) -> str:
    response = client.post("/api/v1/model-endpoints", json={"azureResourceId": resource})
    assert response.status_code == 201, response.text
    return f"/api/v1/model-endpoints/{response.json()['id']}/model-lifecycle"


def test_read_only_diff_retry_context_and_catalog_loss(
    discovery: tuple[TestClient, FakeCognitiveServices],
) -> None:
    client, fake = discovery
    base = register(client)
    fake.requests.clear()
    assert client.get(f"{base}/proposals").json()["lastComplete"] is None
    assert not fake.requests

    def scan(token: str | None = None) -> dict[str, Any]:
        response = client.post(f"{base}/discoveries", json={"requestId": token or str(uuid4())})
        assert response.status_code == 200, response.text
        return response.json()

    token = str(uuid4())
    baseline = scan(token)
    assert baseline["status"] == "complete", baseline
    assert baseline["requestId"] == token
    reads = fake.requests.copy()
    assert scan(token)["id"] == baseline["id"]
    assert fake.requests == reads
    listed = client.get(f"{base}/proposals").json()
    assert listed["latestAttempt"]["requestId"] == token
    assert [(item["change"], item["deploymentStatus"]) for item in listed["items"]] == [
        ("baseline", "observed"),
    ]

    fake.models = [NEW]
    run = scan()
    listed = client.get(f"{base}/proposals").json()
    newest, old = listed["items"]
    assert (newest["change"], newest["deploymentStatus"]) == ("new", "notObserved")
    assert (old["change"], old["deploymentStatus"]) == ("unlisted", "observed")
    proposal = f"{base}/proposals/{newest['id']}"
    detail = client.get(proposal).json()
    assert detail["deployments"] == detail["publications"] == []
    assert detail["contextStatus"] == "notSaved"
    payload = {
        "expectedRevision": 0,
        "evidenceRunId": run["id"],
        "evidenceDigest": detail["evidenceDigest"],
        "environment": "development",
    }
    refused = client.put(f"{proposal}/context", json={**payload, "gatewayId": "missing"})
    assert refused.status_code == 422, refused.text
    saved = client.put(f"{proposal}/context", json=payload)
    assert saved.status_code == 200, saved.text
    assert saved.json()["contextStatus"] == "incomplete"
    assert client.put(f"{proposal}/context", json=payload).json()["contextRevision"] == 1

    assert scan()["status"] == "complete"
    assert client.get(proposal).json()["contextStatus"] == "incomplete"
    assert client.put(f"{proposal}/context", json=payload).status_code == 409
    fake.persistent_failures["deployments"] = 404
    partial = scan()
    assert partial["status"] == "partial", partial
    result = client.get(f"{base}/proposals").json()
    assert not result["evidenceCurrent"]
    assert result["lastComplete"]["id"] != partial["id"]
    assert [(item["id"], item["change"]) for item in result["items"]] == [
        (newest["id"], "new"),
        (old["id"], "unlisted"),
    ]
    assert client.get(proposal).json()["contextStatus"] == "outOfDate"
    assert client.put(f"{proposal}/context", json=payload).status_code == 409
    assert set(fake.requests) <= {
        AI_RESOURCE_ID,
        f"{AI_RESOURCE_ID}/models",
        f"{AI_RESOURCE_ID}/deployments",
    }
    assert fake.deployments[0]["name"] == "existing-chat"
    assert not client.app.state.gateway_repository.publications


def test_foundry_uses_parent_and_never_treats_ambiguous_evidence_as_absence(
    discovery: tuple[TestClient, FakeCognitiveServices],
) -> None:
    client, fake = discovery
    base = register(client, AI_PROJECT_ID)
    fake.kind = "AIServices"
    fake.models = [OLD, {**OLD, "source": "a", "publisher": "custom"}]
    response = client.post(f"{base}/discoveries", json={"requestId": str(uuid4())})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["source"]["provider"] == "azureAiFoundry"
    assert result["source"]["accountScope"] == AI_RESOURCE_ID.casefold()
    listed = client.get(f"{base}/proposals").json()
    assert len({item["id"] for item in listed["items"]}) == 2
    assert {item["deploymentStatus"] for item in listed["items"]} == {"unconfirmed"}
    assert any("could not be matched" in line for line in result["findings"])

    fake.models = [OLD]
    fake.deployments[0]["properties"]["model"] = {**OLD, "publisher": "OpenAI"}
    assert client.post(f"{base}/discoveries", json={"requestId": str(uuid4())}).status_code == 200
    reduced = client.get(f"{base}/proposals").json()
    listed_items = [item for item in reduced["items"] if item["listed"]]
    assert len(listed_items) == 1
    # Only the deployment names a publisher, and one version fits, so it's the same model.
    assert listed_items[0]["deploymentStatus"] == "observed"
    assert len(reduced["items"]) == 2

    fake.models = [{**OLD, "publisher": "Other"}]
    assert client.post(f"{base}/discoveries", json={"requestId": str(uuid4())}).status_code == 200
    conflicting = client.get(f"{base}/proposals").json()["items"]
    other = next(item for item in conflicting if item["model"]["modelPublisher"] == "Other")
    assert other["deploymentStatus"] == "notObserved"

    fake.models = [OLD]
    assert client.post(f"{base}/discoveries", json={"requestId": str(uuid4())}).status_code == 200
    reduced = client.get(f"{base}/proposals").json()

    fake.models = [OLD, OLD]
    on_duplicate = client.post(f"{base}/discoveries", json={"requestId": str(uuid4())}).json()
    assert on_duplicate["status"] == "partial"
    last_complete = client.get(f"{base}/proposals").json()["lastComplete"]
    assert last_complete["id"] == reduced["lastComplete"]["id"]


def test_admin_and_tenant_boundary_precede_discovery(
    discovery: tuple[TestClient, FakeCognitiveServices],
) -> None:
    client, fake = discovery
    base = register(client)
    fake.requests.clear()
    client.app.state.authenticator = LocalAuthenticator("tenant-test", roles=("User",))
    assert client.post(f"{base}/discoveries", json={"requestId": str(uuid4())}).status_code == 403
    assert client.get(f"{base}/proposals").status_code == 403
    client.app.state.authenticator = LocalAuthenticator("different-tenant")
    assert client.get(f"{base}/proposals").status_code == 404
    assert client.post(f"{base}/discoveries", json={"requestId": str(uuid4())}).status_code == 404
    assert not fake.requests


def test_uncommitted_rows_stay_hidden_and_interrupted_read_can_be_retried(
    discovery: tuple[TestClient, FakeCognitiveServices], monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, fake = discovery
    base = register(client)
    repo = client.app.state.model_endpoint_repository
    save_lifecycle = repo.save_lifecycle

    async def fail_finalization(records: list[LifecycleRecord], audit: Any = None) -> None:
        if any(
            isinstance(record, DiscoveryRun) and record.status == "complete" for record in records
        ):
            raise ConflictError("Simulated snapshot commit failure")
        await save_lifecycle(records, audit)

    monkeypatch.setattr(repo, "save_lifecycle", fail_finalization)
    token = str(uuid4())
    assert client.post(f"{base}/discoveries", json={"requestId": token}).status_code == 409
    stored = client.get(f"{base}/proposals").json()
    assert stored["items"] == [] and stored["lastComplete"] is None
    assert stored["latestAttempt"]["status"] == "running"
    assert client.post(
        f"{base}/discoveries", json={"requestId": str(uuid4())},
    ).status_code == 409
    monkeypatch.setattr(model_lifecycle, "_TIMEOUT", timedelta(0))
    fake.requests.clear()
    assert client.post(
        f"{base}/discoveries", json={"requestId": token},
    ).json()["status"] == "interrupted"
    assert not fake.requests


def test_unsupported_registration_does_not_read_azure(
    discovery: tuple[TestClient, FakeCognitiveServices], monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, fake = discovery
    base = register(client)
    repo = client.app.state.model_endpoint_repository
    get_endpoint = repo.get_endpoint

    async def with_a_key(tenant_id: str, endpoint_id: str) -> Any:
        endpoint = await get_endpoint(tenant_id, endpoint_id)
        return endpoint.model_copy(update={"auth_mode": "apiKey"}) if endpoint else None

    monkeypatch.setattr(repo, "get_endpoint", with_a_key)
    fake.requests.clear()
    listed = client.get(f"{base}/proposals").json()
    assert listed["supported"] is False
    assert "registered with an API key" in listed["unsupportedReason"]
    refused = client.post(f"{base}/discoveries", json={"requestId": str(uuid4())})
    assert refused.status_code == 422
    assert "registered with an API key" in refused.text
    assert not fake.requests


def test_every_provider_says_why_it_cannot_be_read() -> None:
    """A new provider names its reason here, or gets a source."""
    # Bedrock has both: only an endpoint whose key MOSAIC can renew has a list it can read.
    assert set(_UNSUPPORTED_REASONS) | set(MODEL_LISTS) == set(ModelProvider)


def scan(client: TestClient, base: str) -> dict[str, Any]:
    response = client.post(f"{base}/discoveries", json={"requestId": str(uuid4())})
    assert response.status_code == 200, response.text
    return response.json()


def draft(client: TestClient, url: str, **context: Any) -> Any:
    detail = client.get(url).json()
    return client.put(
        f"{url}/context",
        json={
            "expectedRevision": detail["contextRevision"],
            "evidenceRunId": detail["evidence"]["id"],
            "evidenceDigest": detail["evidenceDigest"],
            **context,
        },
    )


def test_a_draft_takes_none_several_or_all_cost_centers(
    discovery: tuple[TestClient, FakeCognitiveServices],
) -> None:
    client, _ = discovery
    base = register(client)
    scan(client, base)
    url = f"{base}/proposals/{client.get(f'{base}/proposals').json()['items'][0]['id']}"
    tenant = client.get("/api/v1/model-endpoints").json()[0]["tenantId"]
    general = general_cost_center_id(tenant)
    centers = client.app.state.cost_center_repository

    async def add(name: str) -> str:
        center = CostCenter(
            id=f"costCenter_{name.lower()}", tenant_id=tenant, name=name, code=name.lower()
        )
        await centers.create_cost_center(
            center,
            AuditEvent(
                id=f"audit_{name.lower()}",
                tenant_id=tenant, actor_object_id="test", action="costCenter.created",
                resource_type="costCenter", resource_id=center.id,
            ),
        )
        return center.id

    # Publishing needs no cost center, so none is saved as it is.
    none = draft(client, url, environment="development")
    assert none.status_code == 200, none.text
    assert none.json()["savedContext"]["context"]["costCenterIds"] == []

    assert client.portal is not None
    finance = client.portal.call(add, "Finance")
    several = draft(client, url, costCenterIds=[finance, general, finance])
    assert several.status_code == 200, several.text
    context = several.json()["savedContext"]["context"]
    assert context["costCenterIds"] == sorted([finance, general])
    assert context["allCostCenters"] is False
    assert any("Finance" in note for note in several.json()["contextNotes"])
    assert draft(client, url, costCenterIds=[finance, "missing"]).status_code == 422
    assert draft(client, url, allCostCenters=True, costCenterIds=[finance]).status_code == 422

    everyone = draft(client, url, allCostCenters=True)
    assert everyone.status_code == 200, everyone.text
    status = everyone.json()["contextStatus"]
    client.portal.call(add, "Marketing")
    later = client.get(url).json()
    assert later["contextStatus"] == status  # "All" still covers a center added afterwards.
    assert any("Marketing" in note for note in later["contextNotes"])
    listed = client.get(f"{base}/proposals").json()["items"][0]
    assert (listed["contextStatus"], listed["contextRevision"]) == (status, 3)


def test_repeated_sku_rows_are_not_a_catalog_change(
    discovery: tuple[TestClient, FakeCognitiveServices],
) -> None:
    client, fake = discovery
    base = register(client)
    sku = {"name": "GlobalStandard", "usageName": "OpenAI.GlobalStandard.gpt-4o"}
    tuned = {**sku, "usageName": f"{sku['usageName']}-Finetune"}
    fake.models = [{**OLD, "skus": [sku, tuned]}]
    scan(client, base)
    fake.models = [{**OLD, "skus": [tuned, sku, dict(sku)]}]
    scan(client, base)
    assert client.get(f"{base}/proposals").json()["items"][0]["change"] == "unchanged"
    fake.models = [{**OLD, "skus": [sku, tuned], "lifecycleStatus": "Deprecated"}]
    scan(client, base)
    item = client.get(f"{base}/proposals").json()["items"][0]
    assert (item["change"], item["lifecycleStatus"]) == ("changed", "Deprecated")


def test_a_pool_that_uses_the_deployment_is_shown(
    discovery: tuple[TestClient, FakeCognitiveServices], monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _ = discovery
    base = register(client)
    scan(client, base)
    endpoint_id = base.split("/")[4]
    pool = ModelPool(
        id="pool_shared",
        tenant_id="tenant", gateway_id="gateway", display_name="Shared chat",
        api_name="api", api_path="path", fragment_name="fragment", product_name="product",
        subscription_name="subscription",
        models=[
            PoolModel(
                id="gpt-4o", public_name="gpt-4o", display_name="GPT-4o",
                backend_pool_name="backend-pool",
                members=[
                    PoolMember(
                        model_endpoint_id=endpoint_id, deployment_name="Existing-Chat",
                        backend_name="backend", drained=True,
                    )
                ],
            )
        ],
    )

    async def pools(*_: Any, **__: Any) -> list[ModelPool]:
        return [pool]

    monkeypatch.setattr(client.app.state.gateway_repository, "list_model_pools", pools)
    item = client.get(f"{base}/proposals").json()["items"][0]
    assert item["publications"] == []
    assert item["pools"] == [
        {
            "id": pool.id, "displayName": "Shared chat", "gatewayId": "gateway",
            "drained": True, "servesModel": False,
        }
    ]


@pytest.mark.parametrize(
    ("changes", "serves"),
    [
        ({}, True),
        # A first apply that was interrupted leaves the member's backend, and may leave the API.
        ({"resources": ["backend"], "applied_model_ids": []}, False),
        ({"applied_model_ids": []}, False),
        ({"resources": ["backend"]}, False),
        # The pool serves the model, but not from this deployment.
        ({"resources": ["api"]}, False),
        ({"drained": [True, False]}, False),
        ({"drained": [False, True]}, True),
        # Two members on this deployment: the drained one has a backend, the other has none yet.
        ({"drained": [True, False], "same_endpoint": True}, False),
    ],
    ids=[
        "applied", "backendOnly", "noModel", "noApi", "noBackend", "drained", "otherDrained",
        "split",
    ],
)
def test_a_pool_serves_the_version_only_once_its_apply_finished(
    discovery: tuple[TestClient, FakeCognitiveServices],
    monkeypatch: pytest.MonkeyPatch,
    changes: dict[str, Any],
    serves: bool,
) -> None:
    client, _ = discovery
    base = register(client)
    scan(client, base)
    drained = changes.get("drained", [False, False])
    kinds = {"api": PublishedResourceKind.API, "backend": PublishedResourceKind.BACKEND}

    def member(endpoint_id: str, backend_name: str, is_drained: bool) -> PoolMember:
        return PoolMember(
            model_endpoint_id=endpoint_id, deployment_name="existing-chat",
            backend_name=backend_name, drained=is_drained,
        )

    pool = ModelPool(
        id="pool_shared",
        tenant_id="tenant", gateway_id="gateway", display_name="Shared chat",
        api_name="api", api_path="path", fragment_name="fragment", product_name="product",
        subscription_name="subscription",
        models=[
            PoolModel(
                id="gpt-4o", public_name="gpt-4o", display_name="GPT-4o",
                backend_pool_name="backend-pool",
                members=[
                    member(base.split("/")[4], "backend", drained[0]),
                    member(
                        base.split("/")[4] if "same_endpoint" in changes else "another-endpoint",
                        "other-backend", drained[1],
                    ),
                ],
            )
        ],
        applied_model_ids=changes.get("applied_model_ids", ["gpt-4o"]),
        resources=[
            PublishedResource(
                kind=kinds[name], name=name, resource_id=name, created_by_mosaic=True
            )
            for name in changes.get("resources", ["api", "backend"])
        ],
    )

    async def pools(*_: Any, **__: Any) -> list[ModelPool]:
        return [pool]

    monkeypatch.setattr(client.app.state.gateway_repository, "list_model_pools", pools)
    item = client.get(f"{base}/proposals").json()["items"][0]
    assert [found["servesModel"] for found in item["pools"]] == [serves]


def test_another_provider_plugs_in_as_a_source(
    discovery: tuple[TestClient, FakeCognitiveServices],
) -> None:
    """#188 adds providers as sources; comparing and drafting must not need Azure facts."""
    client, fake = discovery
    base = register(client)
    fake.requests.clear()

    class OtherSource:
        kind = "other"

        def supports(self, endpoint: ModelEndpoint) -> bool:
            return True

        def describe(self, endpoint: ModelEndpoint) -> DiscoverySource:
            return DiscoverySource(
                registration_at=endpoint.created_at, account_scope="other/account",
                provider=ModelProvider.AZURE_OPENAI, api_version="1",
            )

        def admit(self, actor: Actor, endpoint: ModelEndpoint) -> None:
            return None

        async def read(self, actor: Actor, endpoint: ModelEndpoint) -> SourceReading:
            model = DeploymentModelRef(
                model_format="Other", model_name="other-chat", model_version="1"
            )
            return SourceReading(
                source=self.describe(endpoint), observed_at=utc_now(),
                catalog=[CatalogListing(model=model, facts_digest="a")], deployments=[],
            )

    client.app.state.model_lifecycle_service._sources = (OtherSource(),)
    assert scan(client, base)["status"] == "complete"
    items = client.get(f"{base}/proposals").json()["items"]
    assert [(item["model"]["modelName"], item["change"]) for item in items] == [
        ("other-chat", "baseline")
    ]
    assert not fake.requests
