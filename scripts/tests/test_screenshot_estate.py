import ast
import unittest
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient

import scripts.tests  # noqa: F401 - keeps these tests on this computer
from scripts.screenshots.demo_api import COST_CENTER_MEMBERS, build_demo_app

PORTAL_HEADERS = {"Origin": "http://127.0.0.1:15174"}
# Not taken from the capture script, which needs Playwright. These tests run without it.
BEDROCK_KEY = "demo-bedrock-key-not-a-real-key-0001"


class ScreenshotEstateTests(unittest.TestCase):
    client: TestClient

    @classmethod
    def setUpClass(cls) -> None:
        cls.client = cls.enterClassContext(TestClient(build_demo_app(15173, 15174)))

    def test_fictional_center_uses_shared_directory_membership(self) -> None:
        response = self.client.get("/api/v1/cost-centers")
        response.raise_for_status()
        center = next(item for item in response.json() if item["code"] == "CI-204")
        self.assertEqual(center["setupState"], "ready")

        response = self.client.get(f"/api/v1/cost-centers/{center['id']}/directory-members")
        response.raise_for_status()
        members = response.json()
        self.assertEqual(members["apiVersion"], "beta")
        self.assertIsNone(members["nextCursor"])
        self.assertEqual(
            {item["objectId"] for item in members["members"]},
            {person.object_id for person in COST_CENTER_MEMBERS["CI-204"]},
        )

    def test_fictional_models_have_a_class_or_are_left_for_someone_to_choose(self) -> None:
        response = self.client.get("/api/v1/model-classes")
        response.raise_for_status()
        given = [item["classKey"] for item in response.json()["assignments"]]
        self.assertEqual(sorted(given), ["frontier", "small", "small", "standard"])

    def test_fictional_new_models_show_each_kind_of_outcome(self) -> None:
        response = self.client.get("/api/v1/model-onboarding/events")
        response.raise_for_status()
        views = {item["event"]["model"]["modelName"]: item for item in response.json()}
        self.assertEqual(
            {name: item["outcome"] for name, item in views.items()},
            {
                "gpt-4.1": "staged",
                "o4-mini": "reported",
                "Phi-4-mini-instruct": "staged",
                "Llama-3.3-70B-Instruct": "applied",
            },
        )
        self.assertIsNone(views["gpt-4.1"]["plan"]["reason"])
        self.assertIn("no price", views["Phi-4-mini-instruct"]["plan"]["reason"])
        self.assertTrue(views["Llama-3.3-70B-Instruct"]["plan"]["automatic"])
        blocked = [
            check
            for item in views.values()
            if item["plan"]
            for check in item["plan"]["resolution"]["checks"]
            if check["result"] == "block"
        ]
        self.assertEqual(blocked, [])
        event = views["gpt-4.1"]["event"]["id"]
        summary = self.client.get(f"/api/v1/model-onboarding/events/{event}/summary").json()
        self.assertIn("gpt-4.1", summary["advisory"]["output"]["summary"])
        status = self.client.get("/api/v1/model-onboarding/status").json()
        self.assertTrue(status["settings"]["watchEnabled"])
        self.assertEqual(status["automaticPolicies"], 1)

    def test_fictional_automatic_access_has_one_group_grant_per_offering(self) -> None:
        response = self.client.get("/api/v1/entitlements")
        response.raise_for_status()
        automatic = [item for item in response.json() if item["managedBy"] == "costCenterAutomatic"]
        self.assertEqual(len(automatic), 2)
        self.assertEqual(
            {item["resource"]["kind"] for item in automatic}, {"modelApi", "mcpServer"}
        )
        self.assertEqual({item["subject"]["kind"] for item in automatic}, {"securityGroup"})
        self.assertEqual(len({item["subject"]["id"] for item in automatic}), 1)
        self.assertEqual(len({item["costCenterId"] for item in automatic}), 1)
        self.assertTrue(
            all(item["enabled"] and item["binding"]["attributionKey"] for item in automatic)
        )

    def test_fictional_direct_connection_grants_are_applied(self) -> None:
        response = self.client.get("/api/v1/portal/entitlements", headers=PORTAL_HEADERS)
        response.raise_for_status()
        grants = [
            item for item in response.json() if (item.get("model") or {}).get("name") == "gpt-4o"
        ]
        self.assertEqual(len(grants), 2)
        self.assertEqual(
            {item["costCenter"]["name"] for item in grants}, {"Customer Insights", "General"}
        )
        self.assertTrue(all(item["via"] == "direct" for item in grants))
        self.assertTrue(all(item["accessOrigin"] == "approvedIndividual" for item in grants))
        self.assertTrue(
            all(item["entitlement"]["runtime"]["status"] == "applied" for item in grants)
        )

    def test_fictional_runtime_reaches_each_stage_by_mosaics_own_rules(self) -> None:
        # A second estate: the shared one must stay as other tests expect it.
        with TestClient(build_demo_app(15173, 15174)) as client:
            parent = client.post("/_demo/self-hosted-parent").json()["id"]
            runtime = client.post(f"/api/v1/gateways/{parent}/self-hosted", json={
                "gatewayName": "plant-edge", "ingressOrigin": "https://plant.edge.example.test",
                "imageVersion": "2.13.2", "imageDigest": f"sha256:{'a' * 64}",
            }).json()
            for stage, expected, confirmed in (
                ("qualifying", "qualifying", 2), ("opening", "open", 5),
            ):
                publication = client.post(f"/_demo/self-hosted-stage/{stage}")
                publication.raise_for_status()
                identifier = publication.json()["publicationId"]
                plan = client.post(f"/api/v1/publications/{identifier}/plan")
                plan.raise_for_status()
                review = plan.json()["runtimeReview"]
                self.assertEqual((review["stage"], review["blockers"]), (expected, []))
                self.assertEqual(
                    sum(item["state"] == "confirmed" for item in review["checks"]), confirmed
                )
            client.post("/_demo/self-hosted-stage/open").raise_for_status()
            evidence = client.get(
                f"/api/v1/gateways/{parent}/self-hosted/{runtime['id']}/evidence"
            ).json()
            self.assertEqual(evidence["publications"][0]["stage"], "open")
            self.assertEqual(len(evidence["records"]), 2)
            # What the two retire shots do, without a browser. The second one closes it again.
            for _ in range(2):
                client.post("/_demo/self-hosted-stage/closed").raise_for_status()
            path = f"/api/v1/gateways/{parent}/self-hosted/{runtime['id']}"
            [closed] = client.get(f"{path}/retirement").json()["publications"]
            self.assertEqual((closed["state"], len(closed["callers"])), ("closed", 2))
            client.post(f"{path}/gone", json={
                "gatewayName": "plant-edge", "cause": "clusterDeleted", "noCopyRunning": True,
                "noInstanceInPortal": True,
            }).raise_for_status()
            [waiting] = client.get(f"{path}/retirement").json()["publications"]
            self.assertEqual(waiting["blockedReason"], "goneWaiting")

    def test_fictional_contact_sees_two_centers_and_one_waiting_change(self) -> None:
        with TestClient(build_demo_app(15173, 15174)) as client:
            ids = client.post("/_demo/contact-center").json()
            self.assertEqual(client.post("/_demo/contact-center").json(), ids)
            reviewer = {"Origin": "http://localhost:15174"}
            base = f"/api/v1/portal/contact-centers/{ids['centerId']}"
            names = {
                item["center"]["name"]
                for item in client.get("/api/v1/portal/contact-centers", headers=reviewer).json()
            }
            self.assertEqual(names, {"Customer Insights", "Customer Support"})
            requests = client.get(f"{base}/change-requests", headers=reviewer).json()
            self.assertEqual(
                {(item["state"], item["applyState"]) for item in requests},
                {("pending", "notApplicable"), ("approved", "applied")},
            )
            people = client.get(f"{base}/budgets", headers=reviewer).json()["roleBudgets"]["people"]
            self.assertTrue(people)
            # The portal's ordinary fictional user isn't a contact.
            self.assertEqual(client.get(f"{base}/summary", headers=PORTAL_HEADERS).status_code, 404)

    def test_fictional_rules_hold_two_new_models_for_three_centers(self) -> None:
        with TestClient(build_demo_app(15173, 15174)) as client:
            ids = client.post("/_demo/new-model-rules").json()
            self.assertEqual(client.post("/_demo/new-model-rules").json(), ids)
            held = client.get("/api/v1/model-adoption/adoptions").json()
            self.assertEqual(
                {(item["modelName"], item["costCenterName"], item["status"]) for item in held},
                {
                    ("Mistral Large", "Customer Support", "held"),
                    ("Mistral Large", "Finance", "held"),
                    ("o3-mini", "Customer Support", "held"),
                    ("o3-mini", "Claims Operations", "blocked"),
                },
            )
            added = client.get("/api/v1/model-adoption/adoptions?status=added").json()
            self.assertEqual(
                [(item["modelName"], item["costCenterName"]) for item in added],
                [("o3-mini", "Finance")],
            )

    def test_fictional_claude_month_shows_each_thing_the_comparison_can_say(self) -> None:
        with TestClient(build_demo_app(15173, 15174)) as client:
            for _ in range(2):
                client.post("/_demo/claude-month").raise_for_status()
            runs = client.get("/api/v1/pricing/billing/runs").json()
            [run] = [item for item in runs if item["pricingCloud"] == "anthropic"]
            self.assertEqual(run["status"], "readyForReview")
            detail = client.get(f"/api/v1/pricing/billing/runs/{run['id']}").json()
            self.assertEqual(
                [line["findings"] for line in detail["comparison"]["models"]],
                [
                    ["anthropicMore"], ["mosaicMore"], ["noEndpoint"], ["batch"], ["cache"],
                    ["usProcessing"], ["otherPrices"], ["priceDiffers"], ["chargeWithoutTokens"],
                    ["monthIncomplete"], ["partlyMeasured"], ["notMeasured"], ["noPrice"],
                    ["matches"],
                ],
            )
            self.assertEqual(
                [item["model"] for item in detail["comparison"]["unread"]], ["claude-opus-4-7"]
            )
            self.assertEqual(
                [
                    gateway["tier"]
                    for line in detail["comparison"]["models"] if line["measured"]
                    for gateway in line["measured"]["uncountedGateways"]
                ],
                ["Developer", "Developer"],
            )

    def test_fictional_aws_list_can_be_turned_on_and_read_twice(self) -> None:
        """What the two AWS list shots do, without a browser."""

        role = "arn:aws:iam::111122223333:role/fictional-bedrock-keys"
        model = "anthropic.claude-sonnet-5"
        response = self.client.post("/api/v1/model-endpoints", json={
            "provider": "awsBedrock", "apiKey": BEDROCK_KEY, "name": "Fictional Bedrock Test",
            "endpoint": "https://bedrock-mantle.us-east-1.api.aws", "environment": "production",
            "deployments": [{
                "deploymentName": model, "modelName": "claude-sonnet-5",
                "apiShape": "anthropicMessages",
            }],
        })
        response.raise_for_status()
        endpoint_id = response.json()["id"]
        endpoint = f"/api/v1/model-endpoints/{endpoint_id}"
        self.addCleanup(self.client.delete, endpoint)
        self.client.put(
            f"/api/v1/bedrock-keys/{endpoint_id}/renewal", json={"roleArn": role}
        ).raise_for_status()
        self.client.patch(
            endpoint, json={"readModelList": True, "modelListRole": role}
        ).raise_for_status()
        for _ in range(2):
            response = self.client.post(
                f"{endpoint}/model-lifecycle/discoveries", json={"requestId": str(uuid4())}
            )
            response.raise_for_status()
            self.assertEqual(response.json()["status"], "complete")
            self.assertEqual(response.json()["source"]["readAs"], role)
        items = self.client.get(f"{endpoint}/model-lifecycle/proposals").json()["items"]
        self.assertEqual(
            {item["model"]["modelName"]: item["change"] for item in items},
            {
                model: "unchanged",
                "anthropic.claude-example-3": "changed",
                "anthropic.claude-example-4": "new",
            },
        )

    def test_unapplied_model_review_is_captured_last(self) -> None:
        capture = Path(__file__).parents[1] / "screenshots" / "capture.py"
        source = ast.parse(capture.read_text(encoding="utf-8"))
        shots = next(
            node.value
            for node in source.body
            if isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == "SHOTS"
        )
        assert isinstance(shots, ast.List)
        last = shots.elts[-1]
        assert isinstance(last, ast.Call)
        assert isinstance(last.func, ast.Name) and last.func.id == "Shot"
        assert isinstance(last.args[0], ast.Constant)
        self.assertEqual(last.args[0].value, "console-model-change-review")
        mutation_actions = {
            "confirm_model_list", "read_model_list", "confirm_aws_list", "read_aws_list",
            "review_demo_changes", "review_vertex_release", "review_compatible_release",
            "review_bedrock_release",
            "open_anthropic_endpoint",
            "open_bedrock_key",
            "_fictional_edge", "_review_fictional_edge", "_review_fictional_edge_mcp",
            "self_hosted_stage", "_review_self_hosted_stage", "self_hosted_usage",
            "open_contact_center", "_register_private_server", "_review_private_server",
            "open_claude_month", "open_new_models",
        }
        mutates_estate = [
            any(
                isinstance(node, ast.Name) and node.id in mutation_actions
                for node in ast.walk(shot)
            )
            for shot in shots.elts
        ]
        self.assertEqual(mutates_estate, sorted(mutates_estate))

    def test_fictional_creation_requests_keep_incomplete_approval_honest(self) -> None:
        response = self.client.get("/api/v1/portal/cost-center-requests", headers=PORTAL_HEADERS)
        response.raise_for_status()
        proposals = response.json()
        self.assertEqual({item["state"] for item in proposals}, {"pending", "approved"})
        pending = next(item for item in proposals if item["state"] == "pending")
        self.assertEqual(pending["name"], "Responsible AI evaluation")
        self.assertTrue(pending["suggestedGroupObjectId"])
        approved = next(item for item in proposals if item["state"] == "approved")
        self.assertEqual(approved["name"], "Knowledge Engineering")
        self.assertEqual(approved["setupState"], "setupRequired")
        self.assertTrue(approved["requesterMembershipRequested"])
        self.assertEqual(approved["requesterMembershipState"], "pending")
        self.assertTrue(approved["needsAdministratorAttention"])

        response = self.client.get("/api/v1/entitlements")
        response.raise_for_status()
        self.assertFalse(
            any(item["costCenterId"] == approved["costCenter"]["id"] for item in response.json())
        )
        response = self.client.get("/api/v1/portal/request-counts", headers=PORTAL_HEADERS)
        response.raise_for_status()
        self.assertEqual(
            response.json(),
            {
                "pendingResourceCount": 1,
                "pendingCostCenterCount": 1,
                "pendingMembershipCount": 1,
                "pendingChangeCount": 0,
                "pendingCount": 3,
            },
        )

    def test_self_service_fixture_uses_published_centers_and_real_fake_membership(self) -> None:
        response = self.client.get(
            "/api/v1/portal/cost-center-self-service-settings", headers=PORTAL_HEADERS
        )
        response.raise_for_status()
        self.assertEqual(
            response.json(),
            {"creationRequestsEnabled": True, "membershipRequestsEnabled": True},
        )
        response = self.client.get(
            "/api/v1/portal/cost-center-directory", headers=PORTAL_HEADERS
        )
        response.raise_for_status()
        directory = response.json()
        self.assertIsNone(directory["membershipError"])
        self.assertEqual(
            {item["code"] for item in directory["items"]},
            {"CI-204", "CS-110", "FIN-310", "CLM-520"},
        )
        finance = next(item for item in directory["items"] if item["code"] == "FIN-310")
        self.assertEqual(finance["membershipState"], "member")
        self.assertFalse(finance["tokenEligible"])
        self.assertTrue(all(item["publicPurpose"] for item in directory["items"]))
        self.assertTrue(
            all("verifiedGroupObjectId" not in item for item in directory["items"])
        )
        response = self.client.get(
            "/api/v1/portal/cost-center-membership-requests", headers=PORTAL_HEADERS
        )
        response.raise_for_status()
        joins = response.json()
        self.assertEqual({item["state"] for item in joins}, {"pending", "approved"})
        approved = next(item for item in joins if item["state"] == "approved")
        self.assertEqual(approved["membershipState"], "succeeded")
        self.assertFalse(approved["needsAdministratorAttention"])
        response = self.client.get("/api/v1/portal/me", headers=PORTAL_HEADERS)
        response.raise_for_status()
        principal_id = response.json()["principalId"]
        response = self.client.get("/api/v1/entitlements")
        response.raise_for_status()
        self.assertFalse(
            any(
                item["costCenterId"] == finance["id"] and item["subject"]["id"] == principal_id
                for item in response.json()
            )
        )
