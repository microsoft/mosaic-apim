"""HTTP contract for model endpoint onboarding."""

import asyncio

import pytest
from aoai_double import (
    AI_PROJECT_ID,
    AI_RESOURCE_ID,
    AI_SUBSCRIPTION_ID,
    PARTIAL_PERMISSIONS,
    FakeCognitiveServices,
)
from fastapi.testclient import TestClient
from mosaic_api.domain import (
    READER_ROLE_ID,
    ModelProvider,
    Publication,
    PublicationStatus,
    PublishedResource,
    PublishedResourceKind,
)
from mosaic_api.repositories import InMemoryGatewayRepository, InMemoryModelEndpointRepository

VERTEX = {
    "azureResourceId": None,
    "provider": "googleVertex",
    "endpoint": "https://aiplatform.us.rep.googleapis.com",
    "environment": "development",
    "vertex": {
        "projectId": "fictional-vertex-project",
        "location": "us",
        "apiVersion": "v1",
        "authMode": "workloadIdentityFederation",
        "serviceAccount": "fictional@fictional-vertex-project.iam.gserviceaccount.com",
        "workloadIdentityAudience": "//iam.googleapis.com/projects/000000000000/locations/global/"
        "workloadIdentityPools/fictional/providers/fictional",
        "entraAudience": "api://00000000-1111-2222-3333-444444444444",
    },
}


def _register(client: TestClient, **overrides: object) -> dict:
    payload: dict[str, object] = {"azureResourceId": AI_RESOURCE_ID}
    payload.update(overrides)
    response = client.post("/api/v1/model-endpoints", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


class TestModelEndpointApi:
    def test_unsupported_preflight_is_not_reported_as_a_completed_check(
        self,
        endpoint_client: TestClient,
        endpoint_repository: InMemoryModelEndpointRepository,
        fake_aoai: FakeCognitiveServices,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        created = _register(
            endpoint_client,
            azureResourceId=None, endpoint="https://models.example.com/v1",
            credentialSecretUri="https://kv-contoso.vault.azure.net/secrets/model-key",
        )
        before = endpoint_repository.endpoints[created["id"]].model_dump_json()
        fake_aoai.requests.clear()

        async def unexpected_write(*args: object, **kwargs: object) -> None:
            pytest.fail("An unsupported check must not record a completed evaluation")

        monkeypatch.setattr(endpoint_repository, "record_endpoint_state", unexpected_write)

        response = endpoint_client.post(
            f"/api/v1/model-endpoints/{created['id']}/preflight"
        )

        assert response.status_code == 409
        assert response.json()["details"]["reason"] == "accessCheckUnsupported"
        assert fake_aoai.requests == []
        assert endpoint_repository.endpoints[created["id"]].model_dump_json() == before

    def test_clients_cannot_supply_endpoint_verification_evidence(
        self, endpoint_client: TestClient
    ) -> None:
        evidence = {"detailEvidence": {"endpointSource": "account"}}
        response = endpoint_client.post(
            "/api/v1/model-endpoints",
            json={"azureResourceId": AI_RESOURCE_ID, **evidence},
        )
        assert response.status_code == 422
        created = _register(endpoint_client)
        response = endpoint_client.patch(
            f"/api/v1/model-endpoints/{created['id']}", json=evidence,
        )
        assert response.status_code == 422

    def test_reads_project_stale_evidence_without_cloud_calls_or_writes(
        self,
        endpoint_client: TestClient,
        endpoint_repository: InMemoryModelEndpointRepository,
        fake_aoai: FakeCognitiveServices,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        created = _register(endpoint_client)
        stored = endpoint_repository.endpoints[created["id"]]
        legacy = stored.model_copy(update={
            "detail_evidence": None,
            "access": stored.access.model_copy(update={"rules_revision": None}),
        })
        endpoint_repository.endpoints[stored.id] = legacy
        before = legacy.model_dump_json()
        fake_aoai.requests.clear()
        fake_aoai.account_status = 403

        async def unexpected_write(*args: object, **kwargs: object) -> None:
            pytest.fail("A saved-evidence GET attempted to record a check")

        monkeypatch.setattr(endpoint_repository, "record_endpoint_state", unexpected_write)
        for _ in range(2):
            listed = endpoint_client.get("/api/v1/model-endpoints")
            detail = endpoint_client.get(f"/api/v1/model-endpoints/{stored.id}")
            runtime = endpoint_client.get(f"/api/v1/model-endpoints/{stored.id}/runtime-access")
            assert listed.status_code == detail.status_code == runtime.status_code == 200
            assert detail.json()["access"]["freshness"] == "stale"
            assert detail.json()["access"]["checkedAt"] == created["access"]["checkedAt"]
            assert detail.json()["endpoint"] == created["endpoint"]
            assert runtime.json() == []
        assert endpoint_client.get(
            "/api/v1/model-endpoints/missing/runtime-access"
        ).status_code == 404
        assert fake_aoai.requests == []
        assert endpoint_repository.endpoints[stored.id].model_dump_json() == before

    def test_reasons_publishing_is_blocked_are_not_an_old_check(
        self, endpoint_client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Blocked whatever a real gateway has proven by the time this runs.
        monkeypatch.setattr(
            "mosaic_api.services.model_endpoints.publication_blockers",
            lambda *_: ("Not proven on a real gateway: a fictional check.",),
        )
        created = _register(endpoint_client, **VERTEX)
        path = f"/api/v1/model-endpoints/{created['id']}"
        [listed] = endpoint_client.get("/api/v1/model-endpoints").json()
        checked = endpoint_client.post(f"{path}/preflight").json()

        # Checking it again only repeats why it's blocked: nothing is read or called.
        for shown in (created, listed, endpoint_client.get(path).json(), checked):
            assert shown["access"]["message"]
            assert shown["access"]["checkedAt"] is None
            assert shown["access"]["freshness"] == "neverChecked"

    def test_registers_and_lists(self, endpoint_client: TestClient) -> None:
        created = _register(endpoint_client, name="Contoso models")

        assert created["status"] == "connected"
        assert created["provider"] == "azureOpenAi"
        assert created["access"]["canRead"] is True

        listed = endpoint_client.get("/api/v1/model-endpoints")
        assert listed.status_code == 200
        assert [item["name"] for item in listed.json()] == ["Contoso models"]

    def test_rejects_a_non_cognitive_services_resource_id(
        self, endpoint_client: TestClient
    ) -> None:
        response = endpoint_client.post(
            "/api/v1/model-endpoints",
            json={"azureResourceId": "/subscriptions/x/resourceGroups/y"},
        )
        assert response.status_code == 422

    def test_duplicate_registration_conflicts(self, endpoint_client: TestClient) -> None:
        _register(endpoint_client)
        response = endpoint_client.post(
            "/api/v1/model-endpoints", json={"azureResourceId": AI_RESOURCE_ID}
        )
        assert response.status_code == 409

    def test_overlapping_registration_names_the_existing_endpoint(
        self, endpoint_client: TestClient
    ) -> None:
        project = _register(
            endpoint_client, azureResourceId=AI_PROJECT_ID, name="Team A project"
        )

        response = endpoint_client.post(
            "/api/v1/model-endpoints", json={"azureResourceId": AI_RESOURCE_ID}
        )

        assert response.status_code == 409
        body = response.json()
        assert body["code"] == "conflict"
        assert body["message"].startswith(
            "MOSAIC already lists this resource's models through Team A project"
        )
        assert body["details"] == {"id": project["id"], "name": "Team A project"}

    def test_delete_refused_while_a_model_is_published(
        self, endpoint_client: TestClient, gateway_repository: InMemoryGatewayRepository
    ) -> None:
        created = _register(endpoint_client, name="Contoso models")
        publication = Publication(
            id="publication_1",
            tenant_id=created["tenantId"],
            gateway_id="gateway_1",
            model_endpoint_id=created["id"],
            deployment_name="gpt-4o-prod",
            provider=ModelProvider.AZURE_OPENAI,
            display_name="GPT-4o production",
            api_name="gpt-4o",
            api_path="gpt-4o",
            backend_name="gpt-4o",
            fragment_name="gpt-4o",
            product_name="gpt-4o",
            subscription_name="gpt-4o",
            shape_version="1",
            status=PublicationStatus.PUBLISHED,
            resources=[
                PublishedResource(
                    kind=PublishedResourceKind.API,
                    name="gpt-4o",
                    resource_id="/apis/gpt-4o",
                    created_by_mosaic=True,
                )
            ],
        )
        asyncio.run(gateway_repository.record_publication_state(publication))

        response = endpoint_client.delete(f"/api/v1/model-endpoints/{created['id']}")

        assert response.status_code == 409
        body = response.json()
        assert body["message"].startswith(
            "Unpublish the model published from Contoso models before removing it."
        )
        assert body["details"]["publications"] == [
            {
                "id": "publication_1",
                "displayName": "GPT-4o production",
                "status": "published",
                "gatewayId": "gateway_1",
            }
        ]
        assert endpoint_client.get(f"/api/v1/model-endpoints/{created['id']}").status_code == 200

    def test_sync_then_read_deployments(self, endpoint_client: TestClient) -> None:
        created = _register(endpoint_client)
        endpoint_id = created["id"]

        sync = endpoint_client.post(f"/api/v1/model-endpoints/{endpoint_id}/sync")
        assert sync.status_code == 202

        runs = endpoint_client.get(f"/api/v1/model-endpoints/{endpoint_id}/sync-runs")
        assert runs.status_code == 200
        assert len(runs.json()) == 1

        deployments = endpoint_client.get(
            f"/api/v1/model-endpoints/{endpoint_id}/deployments"
        )
        assert deployments.status_code == 200
        by_name = {item["deploymentName"]: item for item in deployments.json()}
        assert "gpt-4o-prod" in by_name
        chat = by_name["gpt-4o-prod"]
        assert chat["capacityType"] == "payAsYouGo"
        assert chat["processingScope"] == "regional"
        assert chat["spilloverDeploymentName"] is None

    def test_available_models_endpoint(self, endpoint_client: TestClient) -> None:
        created = _register(endpoint_client)
        endpoint_id = created["id"]
        endpoint_client.post(f"/api/v1/model-endpoints/{endpoint_id}/sync")

        response = endpoint_client.get(
            f"/api/v1/model-endpoints/{endpoint_id}/available-models"
        )
        assert response.status_code == 200
        assert {item["modelName"] for item in response.json()} == {"gpt-4o", "gpt-35-turbo"}

    def test_preflight_refreshes_access(self, endpoint_client: TestClient) -> None:
        created = _register(endpoint_client)
        response = endpoint_client.post(
            f"/api/v1/model-endpoints/{created['id']}/preflight"
        )
        assert response.status_code == 200
        assert response.json()["access"]["canRead"] is True

    def test_delete_removes_the_endpoint(self, endpoint_client: TestClient) -> None:
        created = _register(endpoint_client)
        assert (
            endpoint_client.delete(f"/api/v1/model-endpoints/{created['id']}").status_code
            == 204
        )
        assert (
            endpoint_client.get(f"/api/v1/model-endpoints/{created['id']}").status_code == 404
        )

    def test_unknown_endpoint_returns_404(self, endpoint_client: TestClient) -> None:
        assert endpoint_client.get("/api/v1/model-endpoints/missing").status_code == 404

    def test_suggestions_include_the_scanned_account(
        self, endpoint_client: TestClient
    ) -> None:
        response = endpoint_client.get("/api/v1/model-endpoints/suggested")
        assert response.status_code == 200
        body = response.json()
        assert body["subscriptionsScanned"] == 1
        assert body["scanStatus"] == "scanned"
        assert body["scanRemediation"] == []
        assert body["partialScans"] == []
        assert any(
            item["source"] == "subscriptionScan" and item["accountName"] == "contoso-aoai"
            for item in body["suggestions"]
        )

    def test_suggestions_say_when_a_subscription_is_readable_only_in_part(
        self, endpoint_client: TestClient, fake_aoai: FakeCognitiveServices
    ) -> None:
        fake_aoai.subscription_permissions[AI_SUBSCRIPTION_ID] = []

        response = endpoint_client.get("/api/v1/model-endpoints/suggested")

        assert response.status_code == 200
        body = response.json()
        assert body["scanStatus"] == "scanned"
        assert body["subscriptionsScanned"] == 1
        assert body["scanIssues"] == []
        [partial] = body["partialScans"]
        assert partial["subscriptionId"] == AI_SUBSCRIPTION_ID
        assert partial["displayName"] == "Contoso dev"
        assert partial["message"].startswith(
            "MOSAIC can read only some resources in this subscription"
        )
        assert partial["remediation"]["roleName"] == "Reader"
        assert partial["remediation"]["scope"] == f"/subscriptions/{AI_SUBSCRIPTION_ID}"
        assert partial["remediation"]["command"].startswith("az role assignment create")
        assert any(item["accountName"] == "contoso-aoai" for item in body["suggestions"])

    def test_suggestions_explain_when_no_subscription_is_visible(
        self, endpoint_client: TestClient, fake_aoai: FakeCognitiveServices
    ) -> None:
        fake_aoai.subscriptions = []

        response = endpoint_client.get("/api/v1/model-endpoints/suggested")

        assert response.status_code == 200
        body = response.json()
        assert body["scanStatus"] == "noVisibleSubscriptions"
        assert body["subscriptionsScanned"] == 0
        assert body["scanIssues"] == []
        assert body["scanMessage"] is None
        [remediation] = body["scanRemediation"]
        assert remediation["roleName"] == "Reader"
        assert remediation["roleDefinitionId"] == READER_ROLE_ID
        assert remediation["scope"] == "/subscriptions/<subscription-id>"
        assert remediation["command"].startswith("az role assignment create")
        assert remediation["command"].endswith('--scope "/subscriptions/<subscription-id>"')

    def test_runtime_access_endpoint(self, endpoint_client: TestClient) -> None:
        created = _register(endpoint_client)
        response = endpoint_client.get(
            f"/api/v1/model-endpoints/{created['id']}/runtime-access"
        )
        assert response.status_code == 200
        # No gateways registered in this fixture, so there is nothing to report.
        assert response.json() == []

    def test_rename_is_persisted(self, endpoint_client: TestClient) -> None:
        created = _register(endpoint_client)
        response = endpoint_client.patch(
            f"/api/v1/model-endpoints/{created['id']}", json={"name": "Renamed"}
        )
        assert response.status_code == 200
        assert response.json()["name"] == "Renamed"

    def test_null_name_is_rejected_not_a_server_error(
        self, endpoint_client: TestClient
    ) -> None:
        created = _register(endpoint_client)
        response = endpoint_client.patch(
            f"/api/v1/model-endpoints/{created['id']}", json={"name": None}
        )
        # An explicit null would otherwise reach the entity's required field and surface as a 500.
        assert response.status_code == 422


class TestRemediationIsActionable:
    def test_unauthorized_endpoint_returns_a_runnable_command(
        self,
        settings,
        fake_aoai,
        endpoint_repository,
        gateway_repository,
    ) -> None:
        from conftest import build_endpoint_service
        from fastapi.testclient import TestClient as Client
        from mosaic_api.main import create_app

        fake_aoai.permissions = PARTIAL_PERMISSIONS
        app = create_app(settings)
        with Client(app) as client:
            app.state.model_endpoint_repository = endpoint_repository
            app.state.model_endpoint_service = build_endpoint_service(
                fake_aoai,
                repository=endpoint_repository,
                gateway_repository=gateway_repository,
            )
            created = client.post(
                "/api/v1/model-endpoints", json={"azureResourceId": AI_RESOURCE_ID}
            ).json()

        assert created["status"] == "unauthorized"
        remediation = created["access"]["remediation"]
        assert remediation["roleName"] == "Reader"
        assert remediation["roleDefinitionId"] == READER_ROLE_ID
        assert remediation["command"].startswith("az role assignment create")
        assert remediation["scope"] == AI_RESOURCE_ID
        # The narrower alternative is offered, never applied.
        assert remediation["customRoleDefinition"]["properties"]["permissions"][0][
            "dataActions"
        ] == []
