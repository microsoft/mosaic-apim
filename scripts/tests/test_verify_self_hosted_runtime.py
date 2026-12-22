"""The self-hosted verifier against a fictional runtime, Azure gateway and MOSAIC API."""

import contextlib
import hashlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx

from scripts import verify_model_access as model
from scripts import verify_self_hosted_runtime as verifier
from scripts.tests.test_verify_model_access import ADMIN_OID, AUDIENCE, STRANGER_OID, TENANT, jwt

MOSAIC = "https://mosaic.example"
LOCAL = "https://plant.edge.example.test"
MANAGED = "https://field-lab.azure-api.example"
DIGEST = f"sha256:{'a' * 64}"
SCOPE = "b" * 64
PATH = "/mosaic/chat/openai/deployments/gpt-4o-mini/chat/completions"
APP_ID = "12121212-1212-4212-8212-121212121212"
WRONG = {"message": "This API is not available on this gateway."}
SECRET_OUTPUT = "MODEL-OUTPUT-FIXTURE"


def runtime_token(oid: str) -> str:
    return jwt(aud=AUDIENCE, oid=oid, tid=TENANT, scp="Models.Invoke", ver="2.0", exp=4_000_000_000)


OWN, STRANGER = runtime_token(ADMIN_OID), runtime_token(STRANGER_OID)
CONTROL = jwt(aud="mosaic-api", oid=ADMIN_OID, tid=TENANT, exp=4_000_000_000)


class Pieces(httpx.SyncByteStream):
    def __init__(self, *pieces: str) -> None:
        self.pieces = pieces

    def __iter__(self):
        return (piece.encode() for piece in self.pieces)


class Estate:
    """Answers as each host would. ``overrides`` replaces one behaviour to show it's caught."""

    def __init__(self, stage: str | None = "closed", **overrides: Any) -> None:
        self.stage, self.overrides = stage, overrides
        self.recorded: list[dict[str, Any]] = []
        self.served = 0
        self.hosts: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        host = f"https://{request.url.host}"
        self.hosts.append(host)
        if host == MOSAIC:
            return self.mosaic(request)
        if host == MANAGED:
            return self.overrides.get("managed") or httpx.Response(403, json=WRONG)
        if host == LOCAL:
            return self.local(request)
        if host == verifier.INSIGHTS_ORIGIN:
            return httpx.Response(200, json={"tables": [{"rows": [self.overrides.get(
                "traces", [2, 3])]}]})
        raise AssertionError(f"unexpected host {host}")

    def mosaic(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v1")
        if request.method == "POST":
            self.recorded.append(json.loads(request.content))
            return httpx.Response(201, json={"id": "evidence_1"})
        if path.endswith("/evidence"):
            return httpx.Response(200, json={"publications": [{
                "publicationId": "publication_1", "target": "model", "apiName": "mosaic-chat",
                "operationPath": PATH, "stage": self.stage, "rulesRevision": "self-hosted-chat/1",
                "evidenceScope": SCOPE if self.stage else None, "limits": ["callLimit"],
            }]})
        if path.endswith("/self-hosted"):
            return httpx.Response(200, json=[{
                "id": "runtime_1", "gatewayName": "plant-edge", "ingressOrigin": LOCAL,
                "imageDigest": DIGEST,
            }])
        if path.endswith("/connection"):
            return httpx.Response(200, json={"endpoint": self.overrides.get(
                "endpoint", f"{LOCAL}/mosaic/chat")})
        return httpx.Response(200, json={"capabilities": {"gatewayUrl": MANAGED}})

    def local(self, request: httpx.Request) -> httpx.Response:
        token = request.headers.get("Authorization", "").removeprefix("Bearer ")
        if token not in {OWN, STRANGER}:
            return httpx.Response(401, json={"message": "Unauthorized"})
        if token == STRANGER or self.stage in {None, "closed"}:
            return self.overrides.get("ungranted") or httpx.Response(
                403, json={"message": "Access denied."})
        if request.url.params.get("api-version") != "2024-10-21":
            return httpx.Response(400, json={"message": "Send one api-version parameter"})
        self.served += 1
        if self.served > self.overrides.get("allowed", 100):
            return self.overrides.get("refusal") or httpx.Response(
                429, json={"message": "Rate limit is exceeded. Try again in 60 seconds."})
        if json.loads(request.content)["stream"]:
            return httpx.Response(
                200, headers={"Content-Type": "text/event-stream"},
                stream=self.overrides.get("stream") or Pieces(
                    f'data: {{"x":"{SECRET_OUTPUT}"}}\n\n', "data: [DONE]\n\n"))
        return httpx.Response(200, json={"choices": [{"message": {"content": SECRET_OUTPUT}}]})


class SelfHostedVerifierTests(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {
            model.ADMIN_CONTROL_TOKEN: CONTROL, model.USER_RUNTIME_TOKEN: OWN,
            model.UNGRANTED_USER_RUNTIME_TOKEN: STRANGER, verifier.INSIGHTS_TOKEN: "insights",
        }, clear=True))

    def pods(self, *digests: str) -> str:
        path = self.folder / "pods.json"
        path.write_text(json.dumps({"items": [{"status": {
            "phase": "Running", "containerStatuses": [{"imageID": f"mcr.example/gateway@{digest}"}],
        }} for digest in digests]}), encoding="utf-8")
        return str(path)

    def verify(self, estate: Estate, stage: str, *extra: str) -> tuple[int, dict[str, Any], str]:
        report = self.folder / "proof.json"
        report.unlink(missing_ok=True)
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = verifier.main([
                "--api-base-url", MOSAIC, "--gateway-id", "gateway_1", "--runtime", "plant-edge",
                "--publication", "mosaic-chat", "--ingress-origin", LOCAL, "--stage", stage,
                "--report", str(report), *extra,
            ], transport=httpx.MockTransport(estate), sleep=lambda _seconds: None)
        found = json.loads(report.read_text(encoding="utf-8")) if report.exists() else {}
        for secret in (OWN, STRANGER, CONTROL, SECRET_OUTPUT):
            self.assertNotIn(secret, output.getvalue())
            self.assertNotIn(secret, json.dumps(found))
        return code, found, output.getvalue()

    def traffic(self, estate: Estate, *extra: str) -> tuple[int, dict[str, Any], str]:
        return self.verify(
            estate, "traffic", "--entitlement", "grant_1", "--send-model-requests", *extra)

    def test_a_closed_publication_proves_ingress_and_topology_and_is_recorded(self) -> None:
        estate = Estate()
        code, report, output = self.verify(
            estate, "closed", "--pods-json", self.pods(DIGEST), "--record")
        self.assertEqual(code, 0, output)
        self.assertEqual(report["results"], {
            "ingress": "confirmed", "topology": "confirmed", "policy": "notRun",
            "backend": "notRun", "telemetry": "notRun"})
        self.assertEqual(report["evidenceScope"], SCOPE)
        self.assertEqual(estate.served, 0, "a closed check never reaches the model")
        sent = estate.recorded[0]
        self.assertEqual(sent["reportSha256"], hashlib.sha256(
            (self.folder / "proof.json").read_bytes()).hexdigest())
        self.assertNotIn("format", sent)

    def test_an_azure_ingress_that_judges_the_token_first_is_not_a_refusal(self) -> None:
        for answer in (httpx.Response(401), httpx.Response(200, json={}),
                       httpx.Response(403, json={"message": "Access denied."})):
            code, report, _ = self.verify(Estate(managed=answer), "closed")
            self.assertEqual((code, report["results"]["ingress"]), (1, "failed"))
        code, report, _ = self.verify(Estate(managed=httpx.Response(404)), "closed")
        self.assertEqual((code, report["results"]["ingress"]), (0, "confirmed"))

    def test_topology_needs_one_replica_of_the_registered_image(self) -> None:
        for digests in ((DIGEST, DIGEST), (), (f"sha256:{'c' * 64}",)):
            _, report, _ = self.verify(Estate(), "closed", "--pods-json", self.pods(*digests))
            self.assertEqual(report["results"]["topology"], "failed")

    def test_traffic_proves_the_policy_identity_and_an_observed_limit(self) -> None:
        estate = Estate("qualifying", allowed=4)
        code, report, output = self.traffic(
            estate, "--prove-limit", "--application-insights-app-id", APP_ID)
        self.assertEqual(code, 0, output)
        self.assertEqual(report["results"]["policy"], "confirmed")
        self.assertEqual(report["results"]["backend"], "confirmed")
        self.assertEqual(report["observedLimits"], ["callLimit"])
        self.assertEqual(report["steps"]["S9"], "confirmed")
        self.assertEqual(
            report["results"]["telemetry"], "notRun", "a budget block was never watched for")

    def test_a_budget_block_completes_attribution(self) -> None:
        blocked = httpx.Response(403, json={"error": {
            "message": 'Cost center "CC-1" has used its monthly budget, so its calls are refused'}})
        _, report, output = self.traffic(
            Estate("qualifying", allowed=3, refusal=blocked), "--await-budget-block", "60",
            "--application-insights-app-id", APP_ID)
        self.assertEqual(report["results"]["telemetry"], "confirmed", output)

    def test_wrong_answers_fail_the_check_they_belong_to(self) -> None:
        cases: list[tuple[dict[str, Any], str]] = [
            ({"stream": Pieces("data: {}\n\ndata: [DONE]\n\n")}, "policy"),
            ({"stream": Pieces("data: {}\n\n", "data: {}\n\n")}, "policy"),
            ({"ungranted": httpx.Response(200, json={})}, "policy"),
            ({"endpoint": f"{MANAGED}/mosaic/chat"}, "backend"),
        ]
        for overrides, check in cases:
            with self.subTest(check=check, overrides=list(overrides)):
                code, report, _ = self.traffic(Estate("qualifying", **overrides))
                self.assertEqual((code, report["results"][check]), (1, "failed"))

    def test_a_throttled_model_is_not_a_gateway_limit(self) -> None:
        throttled = httpx.Response(429, json={"error": {"code": "429", "message": "Slow down"}})
        _, report, _ = self.traffic(
            Estate("qualifying", allowed=2, refusal=throttled), "--prove-limit")
        self.assertEqual((report["steps"]["S8"], report["observedLimits"]), ("failed", []))

    def test_paid_calls_need_consent_and_stay_bounded(self) -> None:
        estate = Estate("qualifying")
        code, report, output = self.verify(estate, "traffic", "--entitlement", "grant_1")
        self.assertEqual((code, report, estate.served), (1, {}, 0))
        self.assertIn("--send-model-requests", output)
        self.traffic(estate, "--prove-limit", "--max-model-calls", "5")
        self.assertEqual(estate.served, 5)

    def test_a_fence_needs_the_former_caller_refused_every_time(self) -> None:
        code, report, _ = self.verify(Estate("closed"), "fence")
        self.assertEqual((code, report["fence"]), (0, "confirmed"))
        code, report, _ = self.verify(Estate("open"), "fence")
        self.assertEqual((code, report["fence"]), (1, "failed"))

    def test_a_lost_connection_is_not_a_failed_check(self) -> None:
        estate = Estate()

        def answer(request: httpx.Request) -> httpx.Response:
            if request.url.host == "plant.edge.example.test":
                raise httpx.ConnectError("no route", request=request)
            return estate(request)

        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = verifier.main([
                "--api-base-url", MOSAIC, "--gateway-id", "g", "--runtime", "runtime_1",
                "--publication", "publication_1", "--ingress-origin", LOCAL, "--stage", "closed",
                "--report", str(self.folder / "proof.json"),
            ], transport=httpx.MockTransport(answer))
        report = json.loads((self.folder / "proof.json").read_text(encoding="utf-8"))
        self.assertEqual((code, report["results"]["ingress"]), (1, "notRun"))

    def test_only_the_approved_ingress_is_called(self) -> None:
        estate = Estate()
        output = io.StringIO()
        with contextlib.redirect_stderr(output):
            code = verifier.main([
                "--api-base-url", MOSAIC, "--gateway-id", "g", "--runtime", "runtime_1",
                "--publication", "publication_1", "--ingress-origin", "https://other.example.test",
                "--stage", "closed",
            ], transport=httpx.MockTransport(estate))
        self.assertEqual((code, set(estate.hosts)), (1, {MOSAIC}))

    def test_a_private_ingress_keeps_its_own_name_for_tls_and_routing(self) -> None:
        seen: list[httpx.Request] = []

        def answer(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200)

        transport = verifier.LocalIngress(
            httpx.MockTransport(answer), "plant.edge.example.test", ("127.0.0.1", 8443))
        with httpx.Client(transport=transport) as client:
            client.get(f"{LOCAL}/chat")
            client.get(f"{MANAGED}/chat")
        self.assertEqual((seen[0].url.host, seen[0].url.port), ("127.0.0.1", 8443))
        self.assertEqual(seen[0].headers["Host"], "plant.edge.example.test")
        self.assertEqual(seen[0].extensions["sni_hostname"], "plant.edge.example.test")
        self.assertNotIn("sni_hostname", seen[1].extensions)


if __name__ == "__main__":
    unittest.main()
