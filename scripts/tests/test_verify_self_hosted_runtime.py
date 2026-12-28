"""The self-hosted verifier against a fictional runtime, Azure gateway and MOSAIC API."""

import contextlib
import errno
import hashlib
import io
import json
import os
import socket
import ssl
import tempfile
import unittest
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Thread
from typing import Any
from unittest.mock import patch

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

import scripts.tests  # noqa: F401 - keeps these tests on this computer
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
# MOSAIC's policy answers in plain text. Only API Management's own limits answer in JSON.
WRONG = "This API is not available on this gateway."
DENIED = "Model access denied."
MCP_PATH = "/mosaic/mcp/desk/mcp"
SECRET_OUTPUT = "MODEL-OUTPUT-FIXTURE"


def runtime_token(oid: str) -> str:
    return jwt(aud=AUDIENCE, oid=oid, tid=TENANT, scp="Models.Invoke Mcp.Invoke", ver="2.0",
               exp=4_000_000_000)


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
        # Each request to the local ingress: its trace ID, and what a trace of it would say.
        self.traced: dict[str, list[str]] = {}
        self.bodies: list[dict[str, Any]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        host = f"https://{request.url.host}"
        self.hosts.append(host)
        if host == MOSAIC:
            return self.mosaic(request)
        if host == MANAGED:
            return self.overrides.get("managed") or httpx.Response(403, text=WRONG)
        if host == LOCAL:
            return self.local(request)
        if host == verifier.INSIGHTS_ORIGIN:
            return self.insights(json.loads(request.content)["query"])
        raise AssertionError(f"unexpected host {host}")

    def insights(self, query: str) -> httpx.Response:
        """Count what the query asks for, among this run's traces and another API's."""

        traced = {**self.traced, "f" * 32: ["mosaic-deny v=1 r=no-grant"] * 9}
        if self.overrides.get("lost"):
            traced = {"f" * 32: traced["f" * 32]}
        served, refused = query.split("refused=")

        def count(clause: str, kind: str) -> int:
            return sum(
                entry.startswith(kind) for trace, entries in traced.items()
                if f"'{trace}'" in clause for entry in entries
            )

        return httpx.Response(200, json={"tables": [{"rows": [[
            count(served, "mosaic-attribution"), count(refused, "mosaic-deny v=1 r=no-grant")]]}]})

    def grants(self) -> list[dict[str, Any]]:
        return self.overrides.get("grants", [{
            "entitlementId": "grant_1", "objectId": ADMIN_OID, "costCenterCode": "CC-1",
            "enabled": self.stage not in {None, "closed"},
        }])

    def mosaic(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v1")
        if request.method == "POST":
            self.recorded.append(json.loads(request.content))
            return httpx.Response(201, json={"id": "evidence_1"})
        if path.endswith("/evidence"):
            return httpx.Response(200, json={"publications": [{
                "publicationId": "publication_1", "target": "model", "apiName": "mosaic-chat",
                "operationPath": PATH, "stage": self.stage, "rulesRevision": "self-hosted-chat/2",
                "evidenceScope": SCOPE if self.stage else None, "limits": ["callLimit"],
            }]})
        if path.endswith("/self-hosted"):
            return httpx.Response(200, json=[{
                "id": "runtime_1", "gatewayName": "plant-edge", "ingressOrigin": LOCAL,
                "imageDigest": DIGEST,
            }])
        if "connection" in path:
            raise AssertionError("connection details are withheld once evidence expires")
        if path in {"/publications/publication_1", "/mcp-publications/publication_1"}:
            return httpx.Response(200, json={"tenantId": TENANT, "appliedAccess": {
                "audience": AUDIENCE, "grants": self.grants()}})
        return httpx.Response(200, json={"capabilities": {"gatewayUrl": MANAGED}})

    def local(self, request: httpx.Request) -> httpx.Response:
        token = request.headers.get("Authorization", "").removeprefix("Bearer ")
        trace = request.headers["traceparent"].split("-")[1]
        assert request.headers["Request-Id"] == f"|{trace}."
        record = self.traced.setdefault(trace, [])
        self.bodies.append(json.loads(request.content))
        if token not in {OWN, STRANGER}:
            return httpx.Response(401, json={"message": "Unauthorized"})
        if token == STRANGER or self.stage in {None, "closed"}:
            record.append("mosaic-deny v=1 r=no-grant")
            return self.overrides.get("ungranted") or httpx.Response(403, text=DENIED)
        if request.url.params.get("api-version") != "2024-10-21":
            return httpx.Response(400, text="Send one api-version parameter")
        if self.overrides.get("blocked"):
            return self.overrides["blocked"]
        if not json.loads(request.content)["messages"]:
            return httpx.Response(400, json={"error": {"message": "[] is too short"}})
        record.append("mosaic-attribution v=1")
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


class VerifierCase(unittest.TestCase):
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

    def verify(
        self, estate: Estate, stage: str, *extra: str, sleep: Any = lambda _seconds: None
    ) -> tuple[int, dict[str, Any], str]:
        report = self.folder / "proof.json"
        report.unlink(missing_ok=True)
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = verifier.main([
                "--api-base-url", MOSAIC, "--gateway-id", "gateway_1", "--runtime", "plant-edge",
                "--publication", "mosaic-chat", "--ingress-origin", LOCAL, "--stage", stage,
                "--report", str(report), *extra,
            ], transport=httpx.MockTransport(estate), sleep=sleep)
        found = json.loads(report.read_text(encoding="utf-8")) if report.exists() else {}
        for secret in (OWN, STRANGER, CONTROL, SECRET_OUTPUT):
            self.assertNotIn(secret, output.getvalue())
            self.assertNotIn(secret, json.dumps(found))
        return code, found, output.getvalue()

    def traffic(
        self, estate: Estate, *extra: str, **options: Any
    ) -> tuple[int, dict[str, Any], str]:
        return self.verify(
            estate, "traffic", "--entitlement", "grant_1", "--send-model-requests", *extra,
            **options)


class SelfHostedVerifierTests(VerifierCase):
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
                       httpx.Response(403, text=DENIED)):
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
        estate = Estate("qualifying")
        waits: list[float] = []

        def block_later(seconds: float) -> None:
            waits.append(seconds)
            estate.overrides["blocked"] = httpx.Response(403, text=(
                "Access denied. Cost center CC-1 has used its monthly budget, so its calls are "
                "refused until an administrator raises the budget or the month ends."))

        _, report, output = self.traffic(
            estate, "--await-budget-block", "60", "--application-insights-app-id", APP_ID,
            sleep=block_later)
        self.assertEqual(report["results"]["telemetry"], "confirmed", output)
        self.assertEqual((len(waits), estate.served), (1, 2), "waiting costs no model call")

    def test_another_apis_refusals_never_confirm_attribution(self) -> None:
        _, report, output = self.traffic(
            Estate("qualifying", lost=True), "--application-insights-app-id", APP_ID,
            "--telemetry-timeout", "0")
        self.assertEqual(report["steps"]["S9"], "failed", output)

    def test_wrong_answers_fail_the_check_they_belong_to(self) -> None:
        cases: list[tuple[dict[str, Any], str]] = [
            ({"stream": Pieces("data: {}\n\ndata: [DONE]\n\n")}, "policy"),
            ({"stream": Pieces("data: {}\n\n", "data: {}\n\n")}, "policy"),
            ({"ungranted": httpx.Response(200, json={})}, "policy"),
            ({"ungranted": httpx.Response(403, text="Out of call volume quota.")}, "policy"),
            ({"blocked": httpx.Response(401, json={"error": {"code": "401"}})}, "backend"),
        ]
        for overrides, check in cases:
            with self.subTest(check=check, overrides=list(overrides)):
                code, report, _ = self.traffic(Estate("qualifying", **overrides))
                self.assertEqual((code, report["results"][check]), (1, "failed"))

    def test_a_token_quota_is_seen_in_both_of_the_gateways_wordings(self) -> None:
        # The second is what a live gateway answered: it refuses a call it expects to go over.
        for message in (
            "Token quota is exceeded. Try again in 54 minutes and 7 seconds.",
            "Token quota will exceed based on estimated request tokens. "
            "Try again in 54 minutes and 7 seconds.",
        ):
            with self.subTest(message=message):
                refusal = httpx.Response(403, json={"statusCode": 403, "message": message})
                code, report, _ = self.traffic(
                    Estate("qualifying", allowed=2, refusal=refusal), "--prove-limit")
                self.assertEqual(
                    (code, report["steps"]["S8"], report["observedLimits"]),
                    (0, "confirmed", ["tokenQuota"]))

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

    def test_a_fence_on_a_stale_runtime_fails_without_a_billed_call(self) -> None:
        estate = Estate("open", grants=[{"objectId": ADMIN_OID, "enabled": False}])
        code, report, _ = self.verify(estate, "fence")
        self.assertEqual((code, report["fence"], estate.served), (1, "failed", 0))
        self.assertTrue(all(body["messages"] == [] for body in estate.bodies))

    def test_a_refusal_that_can_lift_on_its_own_is_not_a_fence(self) -> None:
        for answer in (
            httpx.Response(403, json={"statusCode": 403, "message": "Out of call volume quota."}),
            httpx.Response(403, text="Access denied. Cost center CC-1 has used its monthly budget"),
            httpx.Response(403, json={"error": {"code": "PermissionDenied"}}),
            httpx.Response(429, json={"message": "Rate limit is exceeded."}),
        ):
            code, report, _ = self.verify(Estate("closed", ungranted=answer), "fence")
            self.assertEqual((code, report["fence"]), (1, "failed"))

    def test_a_fence_needs_someone_who_really_lost_access(self) -> None:
        estate = Estate("closed", grants=[{"objectId": STRANGER_OID, "enabled": False}])
        code, report, output = self.verify(estate, "fence")
        self.assertEqual((code, report), (1, {}))
        self.assertIn("grant was taken away", output)

    def test_traffic_needs_the_applied_grants_own_holder(self) -> None:
        for grants in ([], [{"entitlementId": "grant_1", "objectId": STRANGER_OID,
                             "enabled": True}]):
            code, report, _ = self.traffic(Estate("qualifying", grants=grants))
            self.assertEqual((code, report), (1, {}))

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
            httpx.MockTransport(answer), ("plant.edge.example.test", 443), ("127.0.0.1", 8443))
        with httpx.Client(transport=transport) as client:
            client.get(f"{LOCAL}/chat")
            client.get(f"{MANAGED}/chat")
        self.assertEqual((seen[0].url.host, seen[0].url.port), ("127.0.0.1", 8443))
        self.assertEqual(seen[0].headers["Host"], "plant.edge.example.test")
        self.assertEqual(seen[0].extensions["sni_hostname"], "plant.edge.example.test")
        self.assertNotIn("sni_hostname", seen[1].extensions)

    def test_an_override_never_applies_to_a_call_meant_for_mosaic(self) -> None:
        # MOSAIC, the ingress and the model server share one name, each on a port of its own.
        name = "plant.example.test"
        args = verifier.parse_arguments([
            "--api-base-url", f"https://{name}", "--gateway-id", "g", "--runtime", "runtime_1",
            "--publication", "publication_1", "--stage", "closed",
            "--ingress-origin", f"https://{name}:9443", "--connect-to", "127.0.0.1:19443",
            "--model-server", f"{name}:8443", "--model-server-connect-to", "10.20.0.9:18443",
        ])

        def answer(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, headers={
                "Set-Cookie": "session=administrator", "X-Reached": str(request.url),
            })

        def reached(client: httpx.Client) -> list[str]:
            return [
                client.get(f"https://{name}{port}/").headers["X-Reached"]
                for port in ("", ":9443", ":8443")
            ]

        own = [f"https://{name}/", f"https://{name}:9443/", f"https://{name}:8443/"]
        with verifier.open_clients(args, httpx.MockTransport(answer)) as clients:
            self.assertEqual(reached(clients.control), own)
            self.assertEqual(
                reached(clients.gateway), [own[0], "https://127.0.0.1:19443/", own[2]])
            self.assertEqual(clients.server.cookies, httpx.Cookies())
            self.assertEqual(
                reached(clients.server), [*own[:2], "https://10.20.0.9:18443/"])


SERVER = "vllm.plant.internal:8443"
PRIVATE_MODEL = "fictional/Model-1"
BOUNDARY = "self-hosted-openai-chat-boundary/1"


class PrivateEstate(Estate):
    """The same runtime in front of a private model server, which it calls in OpenAI's format."""

    def __init__(self, rules: str = "self-hosted-openai-chat/1", **overrides: Any) -> None:
        super().__init__("qualifying", **overrides)
        self.rules = rules
        self.direct: list[httpx.Request] = []
        self.versions: set[str | None] = set()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "vllm.plant.internal":
            self.direct.append(request)
            answer = self.overrides.get("direct", httpx.Response(401, json={"error": "No key"}))
            if isinstance(answer, Exception):
                raise answer
            return answer
        if f"https://{request.url.host}" == LOCAL:
            self.versions.add(request.url.params.get("api-version"))
            request = httpx.Request(
                "POST", request.url.copy_merge_params({"api-version": "2024-10-21"}),
                headers=request.headers, content=request.content)
        return super().__call__(request)

    def mosaic(self, request: httpx.Request) -> httpx.Response:
        response = super().mosaic(request)
        path = request.url.path.removeprefix("/api/v1")
        if request.method != "GET":
            return response
        body = json.loads(response.content)
        if path.endswith("/evidence"):
            body["publications"][0].update(
                rulesRevision=self.rules, operationPath="/private-chat/chat/completions")
        elif path == "/publications/publication_1":
            body.update(
                deploymentName=PRIVATE_MODEL, modelEndpointId="endpoint_1",
                privateBackend={"address": self.overrides.get("address", SERVER)})
        elif path == "/model-endpoints/endpoint_1":
            body = {"endpoint": f"https://{SERVER}/v1"}
        return httpx.Response(200, json=body)


def server_certificate() -> tuple[bytes, bytes]:
    """A fictional server's own certificate, which is also its CA's, and its key."""

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Fictional plant CA")])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name)
        .public_key(key.public_key()).serial_number(1)
        .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("vllm.plant.internal")]), False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
        .sign(key, hashes.SHA256())
    )
    return certificate.public_bytes(serialization.Encoding.PEM), key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption())


@contextlib.contextmanager
def tls_server(ca: Path, key: Path, *, wants_certificate: bool) -> Iterator[tuple[str, int]]:
    """A TLS server on this machine that hangs up as soon as the handshake is over."""

    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(ca, key)
    if wants_certificate:
        context.verify_mode = ssl.CERT_REQUIRED
        context.load_verify_locations(ca)
    with socket.create_server(("127.0.0.1", 0)) as listening:
        def serve() -> None:
            with contextlib.suppress(OSError):
                while True:
                    accepted, _ = listening.accept()
                    with contextlib.suppress(ssl.SSLError), context.wrap_socket(
                        accepted, server_side=True):
                        pass

        Thread(target=serve, daemon=True).start()
        yield listening.getsockname()


class PrivateServerVerifierTests(VerifierCase):
    certificate: bytes
    key: bytes

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        # Each test clears the environment, and on Windows a key can't be made without it.
        cls.certificate, cls.key = server_certificate()

    def private(
        self, estate: PrivateEstate, *extra: str, connect: Any = None
    ) -> tuple[int, dict[str, Any], str]:
        def refused(address: tuple[str, int], _timeout: float) -> socket.socket:
            self.tried.append(address)
            raise ConnectionRefusedError

        self.tried: list[tuple[str, int]] = []
        with patch.object(verifier.main, "__kwdefaults__", {
            **verifier.main.__kwdefaults__, "connect": connect or refused,
        }):
            return self.traffic(estate, "--model-server", SERVER, *extra)

    def test_a_keyed_server_is_called_through_the_gateway_and_refuses_everyone_else(self) -> None:
        estate = PrivateEstate()
        code, report, output = self.private(estate, "--record")
        self.assertEqual(code, 0, output)
        self.assertEqual(report["rulesRevision"], "self-hosted-openai-chat/1")
        self.assertEqual(
            (report["results"]["backend"], report["results"]["policy"]), ("confirmed",) * 2)
        self.assertNotIn("boundary", report["results"])
        self.assertEqual(estate.versions, {None}, "OpenAI's format has no api-version")
        self.assertEqual({body["model"] for body in estate.bodies}, {PRIVATE_MODEL})
        uninvited = estate.direct[0]
        self.assertEqual(str(uninvited.url), f"https://{SERVER}/v1/chat/completions")
        self.assertFalse({"authorization", "api-key"} & set(uninvited.headers))
        self.assertEqual(self.tried, [])
        for private in (SERVER, "vllm.plant.internal", PRIVATE_MODEL):
            self.assertNotIn(private, json.dumps(estate.recorded))

    def test_a_server_that_answers_anyone_fails_even_though_the_gateway_reached_it(self) -> None:
        for answer in (
            httpx.Response(200, json={"choices": []}), httpx.Response(404),
            httpx.Response(302, headers={"Location": "https://elsewhere.example.test"}),
        ):
            with self.subTest(status=answer.status_code):
                code, report, _ = self.private(PrivateEstate(direct=answer))
                self.assertEqual((code, report["results"]["backend"]), (1, "failed"))
                self.assertEqual(report["steps"]["S7"], "confirmed")

    def test_a_missing_client_certificate_can_be_refused_in_the_handshake_or_after(self) -> None:
        alert = ssl.SSLError(1, "tlsv13 alert certificate required")
        alert.reason = "TLSV13_ALERT_CERTIFICATE_REQUIRED"
        refused = httpx.ReadError("closed")
        refused.__cause__ = alert
        for answer in (httpx.Response(400), refused):
            code, report, output = self.private(PrivateEstate(direct=answer))
            self.assertEqual((code, report["results"]["backend"]), (0, "confirmed"), output)
            self.assertEqual(self.tried, [])

    def test_a_certificate_the_server_asks_for_is_heard_even_if_the_call_just_drops(self) -> None:
        ca, key = self.folder / "ca.pem", self.folder / "key.pem"
        ca.write_bytes(self.certificate)
        key.write_bytes(self.key)
        dropped = httpx.RemoteProtocolError("Server disconnected without sending a response.")
        for wanted, expected in ((True, (0, "confirmed")), (False, (1, "notRun"))):
            with (self.subTest(wanted=wanted),
                  tls_server(ca, key, wants_certificate=wanted) as address):
                code, report, output = self.private(
                    PrivateEstate(direct=dropped), "--ca-bundle", str(ca),
                    connect=lambda _address, timeout, to=address: socket.create_connection(
                        to, timeout))
                self.assertEqual((code, report["results"]["backend"]), expected, output)

    def test_a_keyed_server_out_of_reach_from_here_is_measured(self) -> None:
        for error in (httpx.ConnectTimeout("no route"), httpx.ConnectError("refused")):
            code, report, output = self.private(PrivateEstate(direct=error))
            self.assertEqual((code, report["results"]["backend"]), (0, "confirmed"), output)
            self.assertEqual(self.tried, [("vllm.plant.internal", 8443)])

    def test_a_call_that_fails_for_another_reason_measures_nothing(self) -> None:
        def unknown(_address: tuple[str, int], _timeout: float) -> socket.socket:
            raise socket.gaierror

        lookup = httpx.ConnectError("getaddrinfo failed")
        code, report, output = self.private(PrivateEstate(direct=lookup), connect=unknown)
        self.assertEqual((code, report["results"]["backend"]), (1, "notRun"))
        self.assertIn("--model-server-connect-to", output)

        # The server was reached once, so not reaching it a moment later isn't being kept out.
        for error in (httpx.ReadTimeout("slow"), httpx.ReadError("reset"),
                      httpx.RemoteProtocolError("disconnected")):
            with self.subTest(error=type(error).__name__):
                code, report, output = self.private(PrivateEstate(direct=error))
                self.assertEqual((code, report["results"]["backend"]), (1, "notRun"))
                self.assertIn("didn't answer", output)

    def test_a_connection_that_only_times_out_measures_nothing(self) -> None:
        # A rule that drops the connection looks like a slow network, and a fault here is no rule.
        for error, said in (
            (TimeoutError(), "timed out"),
            (OSError(errno.ENETDOWN, "the network is down"), "couldn't try the connection"),
        ):
            def fails(
                _address: tuple[str, int], _timeout: float, error: OSError = error
            ) -> socket.socket:
                raise error

            for rules, check, direct in (
                (BOUNDARY, "boundary", None),
                ("self-hosted-openai-chat/1", "backend", httpx.ConnectTimeout("timed out")),
            ):
                with self.subTest(error=type(error).__name__, check=check):
                    estate = PrivateEstate(rules, **({"direct": direct} if direct else {}))
                    code, report, output = self.private(estate, connect=fails)
                    self.assertEqual((code, report["results"][check]), (1, "notRun"), output)
                    self.assertIn(said, output)

    def test_no_route_to_the_server_keeps_this_machine_out(self) -> None:
        def no_route(_address: tuple[str, int], _timeout: float) -> socket.socket:
            raise OSError(errno.EHOSTUNREACH, "no route to host")

        code, report, output = self.private(PrivateEstate(BOUNDARY), connect=no_route)
        self.assertEqual((code, report["results"]["boundary"]), (0, "confirmed"), output)

    def test_every_address_a_name_has_must_say_no(self) -> None:
        # Tried in order. Python's own default would raise only the last failure.
        slow, refused = TimeoutError(), ConnectionRefusedError()
        nowhere = OSError(errno.ENETUNREACH, "no such network here")
        for failures, result in (
            ([slow, nowhere], "notRun"), ([slow, refused], "notRun"),
            ([refused, nowhere], "confirmed"),
        ):
            with self.subTest(failures=failures), patch.object(
                socket, "create_connection", side_effect=ExceptionGroup("failed", failures)
            ) as tried:
                _, report, output = self.private(PrivateEstate(BOUNDARY), connect=verifier.dial)
                self.assertEqual(report["results"]["boundary"], result, output)
                self.assertTrue(tried.call_args.kwargs["all_errors"])
        self.assertIs(verifier.main.__kwdefaults__["connect"], verifier.dial)

    def test_a_server_that_shares_mosaics_name_never_gets_its_token_or_session(self) -> None:
        shared = f"{MOSAIC.removeprefix('https://')}:8443"
        direct: list[httpx.Request] = []

        class Shared(PrivateEstate):
            def __call__(self, request: httpx.Request) -> httpx.Response:
                if request.url.host == "10.20.0.9":
                    direct.append(request)
                    return httpx.Response(401)
                response = super().__call__(request)
                response.headers["Set-Cookie"] = "session=administrator"
                return response

        estate = Shared(address=shared)
        code, report, output = self.traffic(
            estate, "--model-server", shared, "--model-server-connect-to", "10.20.0.9:8443",
            "--record")
        self.assertEqual((code, report["results"]["backend"]), (0, "confirmed"), output)
        self.assertEqual(len(estate.recorded), 1)
        # One call, to the server, with nothing on it that says who is asking.
        [asked] = direct
        self.assertEqual(asked.url.path, "/v1/chat/completions")
        self.assertEqual(asked.headers["Host"], shared)
        self.assertFalse({"authorization", "cookie", "traceparent"} & set(asked.headers))

    def test_an_untrusted_server_certificate_measures_nothing(self) -> None:
        error = httpx.ConnectError("certificate")
        error.__cause__ = ssl.SSLCertVerificationError("self-signed")
        code, report, output = self.private(PrivateEstate(direct=error))
        self.assertEqual((code, report["results"]["backend"]), (1, "notRun"))
        self.assertIn("--ca-bundle", output)

    def test_a_network_boundary_holds_only_if_no_connection_opens(self) -> None:
        estate = PrivateEstate(BOUNDARY)
        code, report, output = self.private(estate)
        self.assertEqual(code, 0, output)
        self.assertEqual(report["rulesRevision"], BOUNDARY)
        self.assertEqual(
            (report["results"]["boundary"], report["results"]["backend"]), ("confirmed",) * 2)
        self.assertEqual((self.tried, estate.direct), ([("vllm.plant.internal", 8443)], []))

        here, there = socket.socketpair()
        self.addCleanup(there.close)
        code, report, _ = self.private(estate, connect=lambda _address, _timeout: here)
        self.assertEqual((code, report["results"]["boundary"]), (1, "failed"))
        self.assertEqual(here.fileno(), -1, "the connection is closed again")

    def test_a_name_that_is_not_in_dns_here_measures_nothing_until_its_address_is_given(
        self,
    ) -> None:
        def unknown(_address: tuple[str, int], _timeout: float) -> socket.socket:
            raise socket.gaierror

        _, report, output = self.private(PrivateEstate(BOUNDARY), connect=unknown)
        self.assertEqual(report["results"]["boundary"], "notRun")
        self.assertIn("--model-server-connect-to", output)
        self.private(PrivateEstate(BOUNDARY), "--model-server-connect-to", "10.20.0.9:8443")
        self.assertEqual(self.tried, [("10.20.0.9", 8443)])

    def test_a_server_that_was_down_never_passes_for_one_out_of_reach(self) -> None:
        down = httpx.Response(502)
        _, report, _ = self.private(PrivateEstate(BOUNDARY, blocked=down))
        self.assertEqual((report["results"]["boundary"], report["results"]["backend"]),
                         ("notRun", "failed"))
        self.assertEqual(self.tried, [])

    def test_only_the_model_server_named_on_the_command_line_is_contacted(self) -> None:
        estate = PrivateEstate()
        code, report, output = self.traffic(estate)
        self.assertEqual((code, report), (1, {}))
        self.assertIn("--model-server", output)
        moved = PrivateEstate(address="10.0.0.5:8443")
        code, report, output = self.private(moved)
        self.assertEqual((code, report, moved.direct + estate.direct), (1, {}, []))
        self.assertIn("isn't the --model-server", output)


class McpEstate(Estate):
    """The same estate, publishing a stateful MCP server whose only tool is ``lookup``."""

    def __init__(self, stage: str = "qualifying", **overrides: Any) -> None:
        super().__init__(stage, **overrides)
        self.sessions: set[str] = set()
        self.calls = 0

    def mosaic(self, request: httpx.Request) -> httpx.Response:
        response = super().mosaic(request)
        if request.method == "GET" and request.url.path.endswith("/evidence"):
            row = json.loads(response.content)["publications"][0]
            row.update(target="mcp", rulesRevision="self-hosted-mcp/2", operationPath=MCP_PATH)
            return httpx.Response(200, json={"publications": [row]})
        return response

    def local(self, request: httpx.Request) -> httpx.Response:
        metadata = f"{LOCAL}/.well-known/oauth-protected-resource{MCP_PATH}"
        if request.url.path.startswith("/.well-known/"):
            return httpx.Response(200, json={
                "resource": f"{LOCAL}{MCP_PATH}", "scopes_supported": [f"api://{AUDIENCE}/Mcp.Invoke"],
                "authorization_servers": [f"https://login.microsoftonline.com/{TENANT}/v2.0"]})
        token = request.headers.get("Authorization", "").removeprefix("Bearer ")
        named = f'Bearer resource_metadata="{metadata}"'
        if token not in {OWN, STRANGER}:
            return httpx.Response(401, headers={"WWW-Authenticate": named})
        code = request.headers.get("x-mosaic-cost-center")
        if code is not None and code.casefold() != "cc-1":
            return httpx.Response(403, text="No grant under the x-mosaic-cost-center header")
        if token == STRANGER:
            return httpx.Response(403, text="MCP access denied.", headers={
                "WWW-Authenticate": f'Bearer error="insufficient_scope", {named}'})
        self.calls += 1
        if self.calls > self.overrides.get("quota", 100):
            return httpx.Response(403, json={"message": "Out of call volume quota."})
        session = request.headers.get("Mcp-Session-Id")
        if request.method == "DELETE":
            self.sessions.discard(session or "")
            return httpx.Response(204)
        body = json.loads(request.content)
        if body["method"] == "initialize":
            self.sessions.add("session-1")
            return self.answer(body, {
                "protocolVersion": "2025-11-25", "capabilities": {"tools": {}},
                "serverInfo": {"name": "desk", "version": "1"}}, {"Mcp-Session-Id": "session-1"})
        if session not in self.sessions:
            return httpx.Response(400, json={"error": {"message": "no session"}})
        if "id" not in body:
            return httpx.Response(202)
        if body["method"] == "tools/list":
            return self.answer(body, {"tools": [{"name": "lookup", "inputSchema": {}}]})
        assert body["params"] == {"name": "lookup", "arguments": {"ticket": "1"}}
        return self.answer(body, {
            "content": [{"type": "text", "text": SECRET_OUTPUT}],
            "isError": self.overrides.get("tool_fails", False)})

    @staticmethod
    def answer(
        body: dict[str, Any], result: dict[str, Any], headers: dict[str, str] | None = None
    ) -> httpx.Response:
        return httpx.Response(
            200, headers=headers, json={"jsonrpc": "2.0", "id": body["id"], "result": result})


class SelfHostedMcpVerifierTests(VerifierCase):
    TOOL = ("--tool", "lookup", "--tool-arguments", '{"ticket": "1"}')

    def setUp(self) -> None:
        super().setUp()
        os.environ[verifier.mcp.USER_RUNTIME_TOKEN] = OWN
        os.environ[verifier.mcp.UNGRANTED_USER_RUNTIME_TOKEN] = STRANGER

    def mcp(self, estate: McpEstate, *extra: str) -> tuple[int, dict[str, Any], str]:
        return self.verify(estate, "traffic", "--entitlement", "grant_1", *extra)

    def test_an_administrator_names_the_tool_a_real_server_has(self) -> None:
        estate = McpEstate()
        code, report, output = self.mcp(estate, *self.TOOL)
        self.assertEqual(code, 0, output)
        for check in ("policy", "backend", "discovery"):
            self.assertEqual(report["results"][check], "confirmed")
        self.assertEqual(estate.sessions, set(), "the session is closed")

    def test_a_server_without_the_fixture_tools_needs_a_named_one(self) -> None:
        _, report, _ = self.mcp(McpEstate())
        self.assertEqual(report["steps"]["S12"], "failed")
        _, report, _ = self.mcp(McpEstate(tool_fails=True), *self.TOOL)
        self.assertEqual(report["steps"]["S12"], "failed")

    def test_a_spent_quota_is_observed_without_leaving_a_session_open(self) -> None:
        estate = McpEstate(quota=9)
        _, report, output = self.mcp(estate, *self.TOOL, "--prove-limit")
        self.assertEqual(
            (report["steps"]["S8"], report["observedLimits"]), ("confirmed", ["callQuota"]), output)
        self.assertEqual(estate.sessions, set())


if __name__ == "__main__":
    unittest.main()
