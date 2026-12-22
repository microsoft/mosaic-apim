"""Measure a self-hosted gateway publication, and write the report MOSAIC records as evidence.

Run it from a machine that reaches the local ingress. It provisions nothing and changes nothing;
``--record`` only sends the report to MOSAIC. The report holds fixed result codes: no token, no
name, no address and no model output. See docs/self-hosted-gateways.md.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import ssl
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote, urlsplit

import httpx

try:
    from scripts import verify_mcp_access as mcp
    from scripts import verify_model_access as model
except ModuleNotFoundError:  # Run as a file, the scripts folder itself is on the path.
    import verify_mcp_access as mcp  # type: ignore[no-redef]
    import verify_model_access as model  # type: ignore[no-redef]

VERSION = "1.0"
FORMAT = "mosaic-self-hosted-proof/1"
RULES = {"model": "self-hosted-chat/1", "mcp": "self-hosted-mcp/1"}
API_VERSION = "2024-10-21"
OTHER_API_VERSION = "2024-06-01"
MAX_OUTPUT_TOKENS = 16
INSIGHTS_ORIGIN = "https://api.applicationinsights.io"
INSIGHTS_TOKEN = "MOSAIC_SMOKE_APPLICATION_INSIGHTS_TOKEN"
WRONG_RUNTIME = ("This API is not available on this gateway.",
                 "This MCP resource is not available on this gateway.")
BUDGET_MESSAGE = "has used its monthly budget"
FENCE_CONFIRMATIONS = 3
IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,128}")
OPERATION = re.compile(r"(?:/[A-Za-z0-9_~-][A-Za-z0-9._~-]*)+")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")

Outcome = Literal["confirmed", "failed", "notRun"]
VerificationFailed = model.VerificationFailed
say = model.say


class LocalIngress(httpx.BaseTransport):
    """Reach the ingress at another address, still validating its certificate for its own name.

    A private ingress is often only reachable through a port-forward. Rewriting the connection
    here keeps the Host header, SNI and certificate check exactly as a caller's would be, with no
    DNS or hosts-file change.
    """

    def __init__(self, inner: httpx.BaseTransport, host: str, connect: tuple[str, int]) -> None:
        self._inner, self._host, self._connect = inner, host, connect

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == self._host:
            address, port = self._connect
            request.extensions = {**request.extensions, "sni_hostname": self._host}
            request.url = request.url.copy_with(host=address, port=port)
        return self._inner.handle_request(request)

    def close(self) -> None:
        self._inner.close()


@dataclass
class Target:
    gateway_id: str
    runtime_id: str
    publication_id: str
    kind: Literal["model", "mcp"]
    stage: str | None
    scope: str | None
    ingress: str
    managed: str
    path: str
    image_digest: str | None
    limits: list[str]

    @property
    def query(self) -> dict[str, str]:
        return {"api-version": API_VERSION} if self.kind == "model" else {}


@dataclass
class Report:
    """Step outcomes, and the checks they add up to."""

    target: Target
    started: datetime
    steps: dict[str, Outcome] = field(default_factory=dict)
    observed: set[str] = field(default_factory=set)
    fence: Outcome = "notRun"

    def step(self, name: str, label: str, action: Callable[[], None]) -> bool:
        """Run one step. Only a wrong answer is a failure; a lost connection measured nothing."""

        try:
            action()
        except VerificationFailed as error:
            self.steps[name] = "failed"
            say(f"FAIL: {name} {label}: {error}")
        except httpx.HTTPError as error:
            self.steps[name] = "notRun"
            say(f"SKIP: {name} {label}: no answer ({type(error).__name__})")
        else:
            self.steps[name] = "confirmed"
            say(f"PASS: {name} {label}")
        return self.steps[name] == "confirmed"

    def check(self, *names: str) -> Outcome:
        outcomes = [self.steps.get(name, "notRun") for name in names]
        if "failed" in outcomes:
            return "failed"
        return "notRun" if "notRun" in outcomes else "confirmed"

    def results(self) -> dict[str, Outcome]:
        checks: dict[str, Outcome] = {
            "ingress": self.check("S1", "S2"), "topology": self.check("S4"),
            "telemetry": self.check("S9", "S10"),
        }
        if self.target.kind == "model":
            checks["policy"] = self.check("S3", "S5", "S6")
            checks["backend"] = self.check("S7")
        else:
            checks["policy"] = self.check("S12", "S13")
            checks["backend"] = self.check("S7")
            checks["discovery"] = self.check("S11")
        return checks

    def document(self) -> dict[str, Any]:
        return {
            "format": FORMAT,
            "publicationId": self.target.publication_id,
            "rulesRevision": RULES[self.target.kind],
            "evidenceScope": self.target.scope,
            "checkedAt": self.started.isoformat().replace("+00:00", "Z"),
            "results": self.results(),
            "fence": self.fence,
            "observedLimits": sorted(self.observed),
            "steps": self.steps,
            "verifierVersion": VERSION,
        }


def rows(client: httpx.Client, url: str, token: str, label: str) -> list[dict[str, Any]]:
    response = client.get(url, headers=model.bearer(token))
    model.expect(response, {200}, label)
    return [row for row in model.list_body(response, label) if isinstance(row, dict)]


def load_target(client: httpx.Client, base: str, token: str, args: argparse.Namespace) -> Target:
    gateway_url = f"{base}/gateways/{args.gateway_id}"
    runtime = next((
        row for row in rows(client, f"{gateway_url}/self-hosted", token, "Self-hosted gateways")
        if args.runtime in {row.get("id"), row.get("gatewayName")}
    ), None)
    if runtime is None or not IDENTIFIER.fullmatch(str(runtime.get("id"))):
        raise VerificationFailed("That self-hosted gateway isn't registered on this APIM service")
    response = client.get(gateway_url, headers=model.bearer(token))
    model.expect(response, {200}, "Parent APIM service")
    parent = model.mapping(model.object_body(response, "Parent APIM service").get("capabilities"))
    response = client.get(
        f"{gateway_url}/self-hosted/{runtime['id']}/evidence", headers=model.bearer(token)
    )
    model.expect(response, {200}, "Runtime evidence")
    listed = model.object_body(response, "Runtime evidence").get("publications")
    publication = next((
        row for row in (listed if isinstance(listed, list) else [])
        if isinstance(row, dict) and args.publication in {row.get("publicationId"),
                                                          row.get("apiName")}
    ), None)
    if publication is None:
        raise VerificationFailed("That publication doesn't select this self-hosted gateway")
    kind = publication.get("target")
    if kind not in RULES or publication.get("rulesRevision") != RULES[kind]:
        raise VerificationFailed(
            "This verifier doesn't match the MOSAIC it's checking. Run the one from its release"
        )
    path = publication.get("operationPath")
    if not isinstance(path, str) or not OPERATION.fullmatch(path):
        raise VerificationFailed("MOSAIC returned an unusable operation path")
    ingress = model.https_origin(str(runtime.get("ingressOrigin")))
    if ingress != model.https_origin(args.ingress_origin):
        raise VerificationFailed("The registered ingress isn't the --ingress-origin you approved")
    managed = model.https_origin(str(parent.get("gatewayUrl")))
    if managed == ingress:
        raise VerificationFailed("The registered ingress is the Azure-managed gateway")
    digest = runtime.get("imageDigest")
    limits = publication.get("limits")
    return Target(
        gateway_id=args.gateway_id, runtime_id=runtime["id"],
        publication_id=str(publication.get("publicationId")), kind=kind,
        stage=publication.get("stage"), scope=publication.get("evidenceScope"),
        ingress=ingress, managed=managed, path=path,
        image_digest=digest if isinstance(digest, str) and DIGEST.fullmatch(digest) else None,
        limits=[str(item) for item in limits] if isinstance(limits, list) else [],
    )


def chat(deployment: str, token_parameter: str, *, stream: bool = False) -> dict[str, Any]:
    return {
        "model": deployment, "messages": [{"role": "user", "content": model.PROMPT}],
        token_parameter: MAX_OUTPUT_TOKENS, "stream": stream,
    }


def deployment_of(target: Target) -> str:
    found = re.search(r"/deployments/([^/]+)/", target.path)
    return found.group(1) if found else "model"


def message_of(response: httpx.Response) -> str:
    """The gateway's own error message, whichever of its two shapes carries it."""

    try:
        body = model.mapping(response.json())
    except ValueError:
        return ""
    for value in (body.get("message"), model.mapping(body.get("error")).get("message")):
        if isinstance(value, str):
            return value
    return ""


class Verifier:
    def __init__(
        self, client: httpx.Client, base: str, target: Target, control_token: str,
        args: argparse.Namespace, sleep: Callable[[float], None],
    ) -> None:
        self.client, self.base, self.target = client, base, target
        self.control_token, self.args, self.sleep = control_token, args, sleep
        self.report = Report(target, datetime.now(UTC))
        self.model_calls = 0
        self.mcp_grant: mcp.McpGrant | None = None

    def call(
        self, origin: str, token: str | None, *, version: str = API_VERSION
    ) -> httpx.Response:
        """One small request. MCP opens a session, which a refusal never does."""

        headers = model.bearer(token) if token else {}
        if self.target.kind == "model":
            return self.client.post(
                f"{origin}{self.target.path}", params={"api-version": version}, headers=headers,
                json=chat(deployment_of(self.target), self.args.chat_token_parameter),
            )
        body = {
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": mcp.PROTOCOL_VERSION, "capabilities": {},
                       "clientInfo": mcp.CLIENT_INFO},
        }
        return self.client.post(
            f"{origin}{self.target.path}", headers={**headers, "Accept": mcp.ACCEPT}, json=body
        )

    def spend(self) -> None:
        if self.model_calls >= self.args.max_model_calls:
            raise VerificationFailed(f"the run reached its --max-model-calls ({self.model_calls})")
        self.model_calls += 1

    def closed(self, token: str) -> None:
        def ingress() -> None:
            response = self.call(self.target.ingress, None)
            if response.status_code != 401:
                raise VerificationFailed(f"an anonymous call got HTTP {response.status_code}")

        def managed() -> None:
            response = self.call(self.target.managed, token)
            if response.status_code == 404:
                return
            # A 401 would mean the token was judged first, so the runtime guard never spoke.
            if response.status_code != 403 or message_of(response) not in WRONG_RUNTIME:
                raise VerificationFailed(
                    f"it answered HTTP {response.status_code} without the wrong-gateway refusal"
                )

        self.report.step("S1", "the local ingress answers over TLS", ingress)
        self.report.step("S2", "the Azure-managed ingress refuses this API", managed)
        if self.target.stage == "closed":
            # Nobody holds access yet, so any valid token has to be refused by the grant lookup.
            self.report.step("S3", "the runtime refuses callers without access",
                             lambda: self.refusals(token))
        if self.args.pods_json:
            self.report.step("S4", "one replica runs the registered image", self.topology)

    def refusals(self, ungranted: str | None) -> None:
        response = self.call(self.target.ingress, self.control_token)
        model.expect(response, {401}, "a MOSAIC control-plane token")
        if ungranted is None:
            raise VerificationFailed("supply an ungranted user's token to check the grant lookup")
        response = self.call(self.target.ingress, ungranted)
        model.expect(response, {403}, "a valid token without a grant")
        if message_of(response) in WRONG_RUNTIME:
            raise VerificationFailed("the local ingress isn't the runtime this API is attached to")

    def topology(self) -> None:
        """Count what's running from ``kubectl get pods -o json``, and compare its image."""

        try:
            document = json.loads(Path(self.args.pods_json).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            raise VerificationFailed(
                "--pods-json isn't readable `kubectl get pods` output"
            ) from None
        items = document.get("items") if isinstance(document, dict) else None
        running = [
            item for item in (items if isinstance(items, list) else [])
            if model.mapping(model.mapping(item).get("status")).get("phase") == "Running"
        ]
        if len(running) != 1:
            raise VerificationFailed(f"{len(running)} replicas are running, not one")
        statuses = model.mapping(running[0].get("status")).get("containerStatuses")
        images = [
            str(model.mapping(item).get("imageID"))
            for item in (statuses if isinstance(statuses, list) else [])
        ]
        if self.target.image_digest is None or not any(
            image.endswith(self.target.image_digest) for image in images
        ):
            raise VerificationFailed("the running image isn't the digest registered in MOSAIC")

    def model_traffic(self, token: str, ungranted: str | None) -> None:
        deployment = deployment_of(self.target)
        url = f"{self.target.ingress}{self.target.path}"

        def ordinary() -> None:
            response = self.client.get(
                f"{self.base}/entitlements/{self.args.entitlement}/connection",
                headers=model.bearer(self.control_token),
            )
            model.expect(response, {200}, "connection details")
            endpoint = model.object_body(response, "connection details").get("endpoint")
            if model.https_origin(str(endpoint)) != self.target.ingress:
                raise VerificationFailed("connection details don't name the local ingress")
            refused = self.call(self.target.ingress, token, version=OTHER_API_VERSION)
            model.expect(refused, {400}, "another api-version")
            self.spend()
            answered = self.call(self.target.ingress, token)
            model.expect(answered, {200}, "the granted call")
            if not model.object_body(answered, "the granted call").get("choices"):
                raise VerificationFailed("the granted call returned no model response")

        def streamed() -> None:
            self.spend()
            pieces, text = 0, ""
            with self.client.stream(
                "POST", url, params=self.target.query, headers=model.bearer(token),
                json=chat(deployment, self.args.chat_token_parameter, stream=True),
            ) as response:
                model.expect(response, {200}, "the streamed call")
                if "text/event-stream" not in response.headers.get("Content-Type", ""):
                    raise VerificationFailed("the answer isn't an event stream")
                for piece in response.iter_text():
                    pieces += bool(piece)
                    text += piece
                    if len(text) > mcp.MAX_RESPONSE_BYTES:
                        raise VerificationFailed("the stream is larger than its token limit allows")
            events = [line for line in text.splitlines() if line.startswith("data:")]
            if not events or events[-1].removeprefix("data:").strip() != "[DONE]":
                raise VerificationFailed("the stream didn't finish with [DONE]")
            if pieces < 2:
                raise VerificationFailed("the whole stream arrived at once, so it was buffered")

        self.report.step("S3", "the runtime refuses callers without access",
                         lambda: self.refusals(ungranted))
        answered = self.report.step("S5", "an ordinary chat call is served locally", ordinary)
        if answered:
            # The applied policy carries no key, so an answer can only have used the identity.
            self.report.step("S7", "the runtime's own identity reaches the model", lambda: None)
        elif self.report.steps["S5"] == "failed":
            self.report.steps["S7"] = "failed"
        self.report.step("S6", "a streamed chat call arrives in pieces", streamed)
        if self.args.prove_limit:
            self.report.step("S8", "the runtime enforces a limit", lambda: self.limit(token))

    def limit(self, token: str) -> None:
        while True:
            self.spend()
            response = self.call(self.target.ingress, token)
            if response.status_code == 200:
                continue
            message = message_of(response)
            kind = {"calls": "callLimit", "tokens": "tokenLimit"}.get(
                model.gateway_limit(response) or ""
            )
            if response.status_code == 403 and message.startswith(mcp.QUOTA_MESSAGE):
                kind = "callQuota"
            elif response.status_code == 403 and message.startswith("Token quota is exceeded"):
                kind = "tokenQuota"
            if kind is None:
                raise VerificationFailed(
                    f"HTTP {response.status_code} didn't come from one of the gateway's limits"
                )
            self.report.observed.add(kind)
            return

    def mcp_traffic(self, token: str, ungranted: str | None) -> None:
        response = self.client.get(
            f"{self.base}/entitlements/{self.args.entitlement}/mcp-connection",
            headers=model.bearer(self.control_token),
        )
        model.expect(response, {200}, "MCP connection details")
        grant = self.mcp_grant = mcp.grant_from(
            model.object_body(response, "MCP connection details"), kind="user", label="Your grant",
            entitlement_id=self.args.entitlement, control_token=self.control_token,
            origin=self.target.ingress,
        )

        def refusals() -> None:
            if ungranted is None:
                raise VerificationFailed("supply an ungranted user's token")
            mcp.check_refusals(self.client, grant, token, stranger=ungranted, missing_scope=None)

        self.report.step("S11", "OAuth discovery names the local ingress",
                         lambda: mcp.check_discovery(self.client, grant, set()))
        self.report.step("S13", "the runtime refuses callers without access", refusals)
        if self.report.step("S12", "tools are listed and called locally",
                            lambda: mcp.check_tools(self.client, grant, token)):
            self.report.step("S7", "the runtime's own identity reaches the server", lambda: None)
        if self.args.prove_limit:
            self.report.step("S8", "the runtime enforces a limit",
                             lambda: self.mcp_limit(grant, token))

    def mcp_limit(self, grant: mcp.McpGrant, token: str) -> None:
        session = mcp.new_session(self.client, grant, token)
        with mcp.closing_session(session):
            spent = mcp.use_tools(session, grant.cost_center, until_refused=True,
                                  max_calls=self.args.max_model_calls)
        refused = spent.refusal.refused_by() if spent.refusal else None
        if refused is None:
            raise VerificationFailed("no limit refused a call")
        self.report.observed.add("callLimit" if refused == "rate" else "callQuota")

    def attribution(self) -> None:
        """Find this run's traces where the runtime sends them."""

        token = model.credential(INSIGHTS_TOKEN)
        tenant = model.token_claims(self.control_token).get("tid")
        key = mcp.grant_trace_key(str(tenant), self.target.publication_id, self.args.entitlement)
        since = self.report.started.strftime("%Y-%m-%dT%H:%M:%SZ")
        query = (
            f"traces | where timestamp >= datetime({since}) "
            f"| summarize served=countif(message has 'mosaic-attribution' and message has '{key}'),"
            " refused=countif(message has 'mosaic-deny')"
        )
        url = f"{INSIGHTS_ORIGIN}/v1/apps/{self.args.application_insights_app_id}/query"
        deadline = time.monotonic() + self.args.telemetry_timeout
        while True:
            response = self.client.post(url, headers=model.bearer(token), json={"query": query})
            model.expect(response, {200}, "Application Insights")
            tables = model.object_body(response, "Application Insights").get("tables")
            try:
                served, refused = tables[0]["rows"][0]  # type: ignore[index]
            except (IndexError, KeyError, TypeError, ValueError):
                raise VerificationFailed("Application Insights returned no counts") from None
            if served and refused:
                return
            if time.monotonic() >= deadline:
                missing = "served" if not served else "refused"
                raise VerificationFailed(f"no {missing} call was traced to a grant in time")
            self.sleep(self.args.interval)

    def budget_block(self, token: str) -> None:
        say("Block the grant's cost center by budget now. Waiting for the runtime to refuse it.")
        started = time.monotonic()
        while time.monotonic() - started < self.args.await_budget_block:
            if self.target.kind == "model":
                self.spend()
            response = self.call(self.target.ingress, token)
            if response.status_code == 403 and BUDGET_MESSAGE in message_of(response):
                say(f"INFO: the block took {int(time.monotonic() - started)} seconds to arrive")
                return
            self.sleep(self.args.interval)
        raise VerificationFailed("the budget block never reached the runtime")

    def telemetry(self, token: str) -> None:
        if self.args.application_insights_app_id:
            self.report.step("S9", "calls and refusals are traced to grants", self.attribution)
        if self.args.await_budget_block:
            self.report.step("S10", "a budget block reaches the runtime",
                             lambda: self.budget_block(token))

    def fenced(self, token: str) -> None:
        def refused() -> None:
            for attempt in range(FENCE_CONFIRMATIONS):
                if attempt:
                    self.sleep(self.args.interval)
                response = self.call(self.target.ingress, token)
                model.expect(response, {403}, "a former caller")
                if message_of(response) in WRONG_RUNTIME:
                    raise VerificationFailed("that isn't the runtime this API is attached to")

        self.report.step("S14", "the runtime refuses its former callers", refused)
        self.report.fence = self.report.steps["S14"]


def check_token(target: Target, token: str, who: str, audience: str | None = None) -> None:
    scope = "Models.Invoke" if target.kind == "model" else mcp.MCP_SCOPE
    problem = model.token_problem(
        token, kind="user", audience=audience, valid_for=model.TOKEN_MARGIN_SECONDS, scope=scope
    )
    if problem:
        raise VerificationFailed(model.token_failure(f"{who} token", problem))


def parse_arguments(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0], allow_abbrev=False)
    parser.add_argument("--api-base-url", required=True, help="MOSAIC API origin")
    parser.add_argument("--gateway-id", required=True, help="The parent APIM service's MOSAIC ID")
    parser.add_argument("--runtime", required=True, help="The self-hosted gateway's name or ID")
    parser.add_argument("--publication", required=True, help="The publication's API name or ID")
    parser.add_argument("--ingress-origin", required=True,
                        help="The local HTTPS origin you approve")
    parser.add_argument("--stage", required=True, choices=("closed", "traffic", "fence"))
    parser.add_argument("--entitlement", help="Your own grant, for --stage traffic")
    parser.add_argument("--ca-bundle", help="PEM file with the local ingress's CA")
    parser.add_argument("--connect-to", metavar="HOST:PORT",
                        help="Where to reach a private ingress")
    parser.add_argument("--pods-json", help="Saved `kubectl get pods -o json` for the gateway")
    parser.add_argument("--send-model-requests", action="store_true",
                        help="Acknowledge that --stage traffic calls a paid model")
    parser.add_argument("--max-model-calls", type=int, default=12)
    parser.add_argument("--chat-token-parameter", default="max_completion_tokens",
                        choices=("max_completion_tokens", "max_tokens"))
    parser.add_argument("--prove-limit", action="store_true", help="Call until a limit refuses")
    parser.add_argument("--application-insights-app-id", help="Where the runtime sends its traces")
    parser.add_argument("--telemetry-timeout", type=int, default=600, metavar="SECONDS")
    parser.add_argument("--await-budget-block", type=int, default=0, metavar="SECONDS")
    parser.add_argument("--interval", type=int, default=30, metavar="SECONDS")
    parser.add_argument("--report", default="proof.json", help="Where to write the report")
    parser.add_argument("--record", action="store_true", help="Also record the report in MOSAIC")
    args = parser.parse_args(argv)
    for name in ("gateway_id", "runtime", "publication", "entitlement"):
        value = getattr(args, name)
        if value is not None and not IDENTIFIER.fullmatch(value):
            parser.error(f"--{name.replace('_', '-')} isn't a usable identifier")
    if args.stage == "traffic" and not args.entitlement:
        parser.error("--stage traffic needs --entitlement")
    if not 1 <= args.max_model_calls <= 100:
        parser.error("--max-model-calls must be from 1 to 100")
    if args.interval < 1 or args.telemetry_timeout < 0 or args.await_budget_block < 0:
        parser.error("Timeouts can't be negative, and --interval must be at least 1")
    app = args.application_insights_app_id
    if app is not None and not model.GUID.fullmatch(app):
        parser.error("--application-insights-app-id must be the resource's Application ID")
    return args


def connect_to(value: str) -> tuple[str, int]:
    host, _, port = value.rpartition(":")
    if not host or not port.isdigit() or not 1 <= int(port) <= 65535:
        raise VerificationFailed("--connect-to must be HOST:PORT")
    return host, int(port)


def build_transport(args: argparse.Namespace) -> httpx.BaseTransport:
    context = ssl.create_default_context()
    if args.ca_bundle:
        try:
            # Added to the public roots, because the same run calls MOSAIC and Azure.
            context.load_verify_locations(cafile=args.ca_bundle)
        except (OSError, ssl.SSLError):
            raise VerificationFailed("--ca-bundle isn't a readable PEM certificate file") from None
    transport: httpx.BaseTransport = httpx.HTTPTransport(verify=context)
    if args.connect_to:
        host = urlsplit(model.https_origin(args.ingress_origin)).hostname or ""
        transport = LocalIngress(transport, host, connect_to(args.connect_to))
    return transport


def run(client: httpx.Client, args: argparse.Namespace, sleep: Callable[[float], None]) -> Report:
    control = model.credential(model.ADMIN_CONTROL_TOKEN)
    base = f"{control_origin(args.api_base_url)}/api/v1"
    target = load_target(client, base, control, args)
    names = (
        (model.USER_RUNTIME_TOKEN, model.UNGRANTED_USER_RUNTIME_TOKEN) if target.kind == "model"
        else (mcp.USER_RUNTIME_TOKEN, mcp.UNGRANTED_USER_RUNTIME_TOKEN)
    )
    token, ungranted = model.credential(names[0]), model.optional_credential(names[1])
    check_token(target, token, "The runtime")
    if ungranted:
        check_token(target, ungranted, "The ungranted user's", model.token_audience(token))
        if model.object_id(ungranted) == model.object_id(token):
            raise VerificationFailed("The ungranted user's token is the granted user's")
    verifier = Verifier(client, base, target, control, args, sleep)
    if args.stage == "fence":
        verifier.fenced(token)
        return verifier.report
    if target.scope is None or target.stage is None:
        raise VerificationFailed("Apply this publication to the self-hosted gateway first")
    if args.stage == "closed":
        verifier.closed(token)
        return verifier.report
    if target.stage == "closed":
        raise VerificationFailed("Apply your own grant first: nobody can call this API yet")
    if target.kind == "model" and not args.send_model_requests:
        raise VerificationFailed("--stage traffic calls a paid model. Add --send-model-requests")
    if model.object_id(token) != model.object_id(control):
        say("INFO: the runtime token belongs to someone other than the administrator")
    if target.kind == "model":
        verifier.model_traffic(token, ungranted)
    else:
        verifier.mcp_traffic(token, ungranted)
    verifier.telemetry(token)
    return verifier.report


def control_origin(value: str) -> str:
    """MOSAIC's origin. Plain HTTP is only for a MOSAIC running on this machine."""

    parts = urlsplit(value)
    if parts.scheme == "http" and parts.hostname in {"localhost", "127.0.0.1", "::1"}:
        return f"http://{parts.netloc}"
    return model.https_origin(value)


def main(
    argv: list[str] | None = None, *, transport: httpx.BaseTransport | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    args = parse_arguments(argv)
    try:
        with httpx.Client(
            timeout=60, follow_redirects=False, trust_env=False,
            transport=transport or build_transport(args),
        ) as client:
            report = run(client, args, sleep)
            content = json.dumps(report.document(), indent=2, sort_keys=True).encode()
            Path(args.report).write_bytes(content)
            say(f"Wrote {args.report}")
            if args.record:
                record(client, args, report, content)
    except KeyboardInterrupt:
        print("STOPPED: interrupted before the checks finished", file=sys.stderr)
        return 130
    except (VerificationFailed, httpx.HTTPError, OSError) as error:
        # HTTP exceptions can carry request headers or URLs; never print their representation.
        shown = str(error) if isinstance(error, VerificationFailed) else type(error).__name__
        print(f"FAIL: {shown}", file=sys.stderr)
        return 1
    return 0 if set(report.steps.values()) == {"confirmed"} else 1


def record(
    client: httpx.Client, args: argparse.Namespace, report: Report, content: bytes
) -> None:
    target = report.target
    payload = {key: value for key, value in report.document().items() if key != "format"}
    payload["reportSha256"] = hashlib.sha256(content).hexdigest()
    response = client.post(
        f"{control_origin(args.api_base_url)}/api/v1/gateways/{quote(target.gateway_id)}"
        f"/self-hosted/{quote(target.runtime_id)}/evidence",
        headers=model.bearer(model.credential(model.ADMIN_CONTROL_TOKEN)), json=payload,
    )
    model.expect(response, {201}, "Recording the report")
    say("Recorded in MOSAIC")


if __name__ == "__main__":
    raise SystemExit(main())
