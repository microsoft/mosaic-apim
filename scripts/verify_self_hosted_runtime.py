"""Measure a self-hosted gateway publication, and write the report MOSAIC records as evidence.

Run it from a machine that reaches the local ingress. It provisions nothing and changes nothing;
``--record`` only sends the report to MOSAIC. The report holds fixed result codes: no token, no
name, no address and no model output. See docs/self-hosted-gateways.md.
"""

from __future__ import annotations

import argparse
import contextlib
import errno
import hashlib
import json
import re
import secrets
import socket
import ssl
import sys
import time
from collections.abc import Callable, Iterator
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
RULES = {"model": "self-hosted-chat/2", "mcp": "self-hosted-mcp/2"}
# A private model server, by what protects it. Only the second is protected by its network alone.
PRIVATE_RULES = "self-hosted-openai-chat/1"
PRIVATE_BOUNDARY_RULES = "self-hosted-openai-chat-boundary/1"
API_VERSION = "2024-10-21"
OTHER_API_VERSION = "2024-06-01"
MAX_OUTPUT_TOKENS = 16
INSIGHTS_ORIGIN = "https://api.applicationinsights.io"
INSIGHTS_TOKEN = "MOSAIC_SMOKE_APPLICATION_INSIGHTS_TOKEN"
WRONG_RUNTIME = ("This API is not available on this gateway.",
                 "This MCP resource is not available on this gateway.")
# What the grant lookup answers someone with no grant. A budget, quota or limit words its own
# refusal, and those can lift on their own, so they never show that access is gone.
MODEL_LOOKUP_REFUSAL = "Model access denied."
BUDGET_MESSAGE = "has used its monthly budget"
# The gateway refuses a call that would go over as well as one made after the quota is spent.
TOKEN_QUOTA_MESSAGES = ("Token quota is exceeded", "Token quota will exceed")
FENCE_CONFIRMATIONS = 3
IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,128}")
OPERATION = re.compile(r"(?:/[A-Za-z0-9_~-][A-Za-z0-9._~-]*)+")
TOOL_NAME = re.compile(r"[A-Za-z0-9_./-]{1,128}")
SERVER_ADDRESS = re.compile(r"(?:[A-Za-z0-9.-]{1,253}|\[[0-9A-Fa-f:]{2,39}\]):[0-9]{1,5}")
# What a model server, or the proxy in front of it, answers a call that brings no key or
# certificate. nginx says 400 when a client certificate is missing.
UNINVITED = {400, 401, 403}
# How TLS says that a client certificate is missing. A TLS 1.2 server built on OpenSSL says only
# that the handshake failed, which has other causes, so that isn't here.
CERTIFICATE_MISSING = {"TLSV13_ALERT_CERTIFICATE_REQUIRED", "SSLV3_ALERT_BAD_CERTIFICATE"}
CONNECT_SECONDS = 10
# With a refused connection, the errors that mean this machine was turned away.
KEPT_OUT = {errno.EHOSTUNREACH, errno.ENETUNREACH}
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")

Outcome = Literal["confirmed", "failed", "notRun"]
VerificationFailed = model.VerificationFailed
say = model.say


class NotMeasured(Exception):
    """A step that couldn't be tried, so it shows nothing either way."""


class LocalIngress(httpx.BaseTransport):
    """Reach the ingress at another address, still validating its certificate for its own name.

    A private ingress is often only reachable through a port-forward. Rewriting the connection
    here keeps the Host header, SNI and certificate check exactly as a caller's would be, with no
    DNS or hosts-file change. Only this one HTTPS host and port is moved, because another service
    can share the name on a port of its own.
    """

    def __init__(
        self, inner: httpx.BaseTransport, origin: tuple[str, int], connect: tuple[str, int]
    ) -> None:
        self._inner, self._origin, self._connect = inner, origin, connect

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        if url.scheme == "https" and (url.host, url.port or 443) == self._origin:
            address, port = self._connect
            request.extensions = {**request.extensions, "sni_hostname": url.host}
            request.url = request.url.copy_with(host=address, port=port)
        return self._inner.handle_request(request)

    def close(self) -> None:
        self._inner.close()


@dataclass(frozen=True)
class Clients:
    """A client for each kind of place a run calls, so none can get what is meant for another.

    An override says where a name really leads, and a client keeps cookies by name without the
    port. MOSAIC can share a name with the ingress or a model server, so one client for them all
    could send MOSAIC's calls, with an administrator's token, to either.
    """

    # MOSAIC and Azure, with an administrator's tokens. No override ever applies here.
    control: httpx.Client
    # The two gateways, as a caller. --connect-to applies here. The local one is also shown an
    # administrator's token once, on purpose, to see that it's refused.
    gateway: httpx.Client
    # The model server, with no credentials at all. --model-server-connect-to applies here.
    server: httpx.Client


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
    # What the last apply compiled, read as an administrator. It says who holds access without
    # asking for connection details, which MOSAIC withholds once evidence expires.
    tenant: str = ""
    access: dict[str, Any] = field(default_factory=dict)
    rules: str = ""
    deployment: str = "model"
    # A private model server's approved host:port, and where it takes a chat call. Azure OpenAI is
    # never called directly.
    server: str | None = None
    server_url: str = ""

    @property
    def query(self) -> dict[str, str]:
        # OpenAI's own request format has no API version, so MOSAIC asks for none.
        return {"api-version": API_VERSION} if self.kind == "model" and not self.server else {}

    @property
    def boundary(self) -> bool:
        return self.rules == PRIVATE_BOUNDARY_RULES


@dataclass
class Report:
    """Step outcomes, and the checks they add up to."""

    target: Target
    started: datetime
    # The trace ID every request of a step carries, so telemetry can be matched to this run.
    traces: dict[str, str] = field(default_factory=dict)
    current: str = ""
    steps: dict[str, Outcome] = field(default_factory=dict)
    observed: set[str] = field(default_factory=set)
    fence: Outcome = "notRun"

    def step(self, name: str, label: str, action: Callable[[], None]) -> bool:
        """Run one step. Only a wrong answer is a failure; a lost connection measured nothing."""

        self.current = self.traces[name] = secrets.token_hex(16)
        try:
            action()
        except VerificationFailed as error:
            self.steps[name] = "failed"
            say(f"FAIL: {name} {label}: {error}")
        except httpx.HTTPError as error:
            self.steps[name] = "notRun"
            say(f"SKIP: {name} {label}: no answer ({type(error).__name__})")
        except NotMeasured as error:
            self.steps[name] = "notRun"
            say(f"SKIP: {name} {label}: {error}")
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
            if self.target.boundary:
                checks["boundary"] = self.check("S16")
            elif self.target.server:
                # A key or certificate protects nothing if the server answers without it.
                checks["backend"] = self.check("S7", "S16")
        else:
            checks["policy"] = self.check("S12", "S13")
            checks["backend"] = self.check("S7")
            checks["discovery"] = self.check("S11")
        return checks

    def document(self) -> dict[str, Any]:
        return {
            "format": FORMAT,
            "publicationId": self.target.publication_id,
            "rulesRevision": self.target.rules,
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
    rules = publication.get("rulesRevision")
    private = kind == "model" and rules in {PRIVATE_RULES, PRIVATE_BOUNDARY_RULES}
    if kind not in RULES or (rules != RULES[kind] and not private):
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
    identifier = str(publication.get("publicationId"))
    kind_path = "publications" if kind == "model" else "mcp-publications"
    response = client.get(f"{base}/{kind_path}/{quote(identifier)}", headers=model.bearer(token))
    model.expect(response, {200}, "Applied publication")
    applied = model.object_body(response, "Applied publication")
    server, server_url = None, ""
    if private:
        server = model.mapping(applied.get("privateBackend")).get("address")
        if not isinstance(server, str) or not SERVER_ADDRESS.fullmatch(server):
            raise VerificationFailed("MOSAIC returned an unusable model server address")
        if args.model_server is not None and args.model_server.casefold() != server.casefold():
            raise VerificationFailed(
                "The address approved in MOSAIC isn't the --model-server you approve"
            )
        response = client.get(
            f"{base}/model-endpoints/{quote(str(applied.get('modelEndpointId')))}",
            headers=model.bearer(token),
        )
        model.expect(response, {200}, "Model endpoint")
        registered = urlsplit(str(model.object_body(response, "Model endpoint").get("endpoint")))
        server_url = f"https://{server}{registered.path.rstrip('/')}/chat/completions"
    return Target(
        gateway_id=args.gateway_id, runtime_id=runtime["id"],
        publication_id=identifier, kind=kind,
        stage=publication.get("stage"), scope=publication.get("evidenceScope"),
        ingress=ingress, managed=managed, path=path,
        image_digest=digest if isinstance(digest, str) and DIGEST.fullmatch(digest) else None,
        limits=[str(item) for item in limits] if isinstance(limits, list) else [],
        tenant=str(applied.get("tenantId") or ""),
        access=model.mapping(applied.get("appliedAccess")),
        rules=str(rules), server=server, server_url=server_url,
        deployment=str(applied.get("deploymentName")) if private else deployment_in(path),
    )


def grants_of(target: Target) -> list[dict[str, Any]]:
    grants = target.access.get("grants")
    return [model.mapping(item) for item in grants] if isinstance(grants, list) else []


def applied_grant(target: Target, entitlement: str, token: str) -> dict[str, Any]:
    """The enabled grant this run uses, which must belong to the person whose token it sends."""

    grant = next((
        item for item in grants_of(target)
        if item.get("entitlementId") == entitlement and item.get("enabled") is True
    ), None)
    if grant is None:
        raise VerificationFailed("That grant isn't enabled in what was last applied")
    if model.guid(grant.get("objectId")) != model.object_id(token):
        raise VerificationFailed("The runtime token isn't the grant holder's")
    return grant


def unbillable(deployment: str) -> dict[str, Any]:
    """A chat request a model refuses before doing any work, because it has no messages.

    Every probe that should be refused by the gateway sends this. If a gateway lets one through
    by mistake, the model answers 400 and nothing is generated or billed.
    """

    return {"model": deployment, "messages": [], "stream": False}


def chat(deployment: str, token_parameter: str, *, stream: bool = False) -> dict[str, Any]:
    return {
        "model": deployment, "messages": [{"role": "user", "content": model.PROMPT}],
        token_parameter: MAX_OUTPUT_TOKENS, "stream": stream,
    }


def deployment_in(path: str) -> str:
    found = re.search(r"/deployments/([^/]+)/", path)
    return found.group(1) if found else "model"


def message_of(response: httpx.Response) -> str:
    """The gateway's own error message: plain text from MOSAIC's policy, JSON from its limits."""

    try:
        body = model.mapping(response.json())
    except ValueError:
        return response.text[:1000].strip()
    for value in (body.get("message"), model.mapping(body.get("error")).get("message")):
        if isinstance(value, str):
            return value
    return ""


def lookup_refused(target: Target, response: httpx.Response) -> bool:
    """Whether the grant lookup made this refusal, rather than a limit, a budget or the backend."""

    if response.status_code != 403:
        return False
    if target.kind == "mcp":
        # The token was checked for the scope first, so this can only mean no grant.
        return "insufficient_scope" in response.headers.get("WWW-Authenticate", "")
    return message_of(response) == MODEL_LOOKUP_REFUSAL


class Verifier:
    def __init__(
        self, clients: Clients, base: str, target: Target, control_token: str,
        args: argparse.Namespace, sleep: Callable[[float], None],
        connect: Callable[[tuple[str, int], float], socket.socket],
    ) -> None:
        self.clients, self.base, self.target = clients, base, target
        self.control_token, self.args, self.sleep = control_token, args, sleep
        self.connect = connect
        self.report = Report(target, datetime.now(UTC))
        self.model_calls = 0
        clients.gateway.event_hooks["request"].append(self.trace)

    def trace(self, request: httpx.Request) -> None:
        """Name the step in both correlation formats API Management can record."""

        if self.report.current and str(request.url).startswith(f"{self.target.ingress}/"):
            request.headers["traceparent"] = (
                f"00-{self.report.current}-{secrets.token_hex(8)}-01"
            )
            request.headers["Request-Id"] = f"|{self.report.current}."

    def call(
        self, origin: str, token: str | None, *, version: str | None = None,
        billable: bool = False,
    ) -> httpx.Response:
        """One request. Unless it's meant to be served, it can't cost anything or hold a session."""

        headers = model.bearer(token) if token else {}
        if self.target.kind == "model":
            return self.clients.gateway.post(
                f"{origin}{self.target.path}", headers=headers,
                params={"api-version": version} if version else self.target.query,
                json=(
                    chat(self.target.deployment, self.args.chat_token_parameter) if billable
                    else unbillable(self.target.deployment)
                ),
            )
        body = {"jsonrpc": "2.0", "id": 1, "method": mcp.POOL_PROBE}
        return self.clients.gateway.post(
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
        if message_of(response) in WRONG_RUNTIME:
            raise VerificationFailed("the local ingress isn't the runtime this API is attached to")
        if not lookup_refused(self.target, response):
            raise VerificationFailed(
                f"a valid token without a grant got HTTP {response.status_code}, not the grant "
                "lookup's refusal"
            )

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
        deployment = self.target.deployment
        url = f"{self.target.ingress}{self.target.path}"

        def ordinary() -> None:
            if self.target.query:
                refused = self.call(self.target.ingress, token, version=OTHER_API_VERSION)
                model.expect(refused, {400}, "another api-version")
            self.spend()
            answered = self.call(self.target.ingress, token, billable=True)
            model.expect(answered, {200}, "the granted call")
            if not model.object_body(answered, "the granted call").get("choices"):
                raise VerificationFailed("the granted call returned no model response")

        def streamed() -> None:
            self.spend()
            pieces, text = 0, ""
            with self.clients.gateway.stream(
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
            # Without a private server the applied policy carries no key, so an answer can only
            # have used the identity. With one, it used the sign-in MOSAIC wrote for that server.
            self.report.step(
                "S7", "the runtime reaches the approved model server" if self.target.server
                else "the runtime's own identity reaches the model", lambda: None)
            # Straight after an answer, so a server that's down can't pass for one out of reach.
            self.direct()
        elif self.report.steps["S5"] == "failed":
            self.report.steps["S7"] = "failed"
        self.report.step("S6", "a streamed chat call arrives in pieces", streamed)
        if self.args.prove_limit:
            self.report.step("S8", "the runtime enforces a limit", lambda: self.limit(token))

    def direct(self) -> None:
        """Try the model server from here, past the gateway, as someone on this network could."""

        if self.target.server is None:
            return
        host, port = connect_to(self.target.server, "The approved address")
        reach = (
            connect_to(self.args.model_server_connect_to, "--model-server-connect-to")
            if self.args.model_server_connect_to else (host.strip("[]"), port)
        )

        def opens() -> bool:
            try:
                self.connect(reach, CONNECT_SECONDS).close()
            except socket.gaierror:
                # A name this machine can't look up says nothing about the address behind it.
                raise NotMeasured(
                    "this machine can't look up the server's name. Give its IP address with "
                    "--model-server-connect-to"
                ) from None
            except OSError as error:
                if not kept_out(error):
                    raise NotMeasured(
                        "the connection timed out. A rule that drops it without an answer looks "
                        "the same as a slow network"
                        if isinstance(error, TimeoutError)
                        else f"this machine couldn't try the connection ({type(error).__name__})"
                    ) from None
                return False
            return True

        def wants_certificate() -> bool:
            """Connect, send nothing, and hear whether the server asks for a certificate.

            With TLS 1.3 it says so only once this side has finished the handshake. A request sent
            by then can hide the answer behind a dropped connection.
            """

            try:
                with (
                    self.connect(reach, CONNECT_SECONDS) as opened,
                    trusted_roots(self.args).wrap_socket(
                        opened, server_hostname=host.strip("[]")) as secured,
                ):
                    secured.recv(1)
            except OSError as error:
                return certificate_missing(error)
            return False

        def unreachable() -> None:
            if opens():
                raise VerificationFailed("this machine can open a connection to the model server")

        def unanswered() -> None:
            self.spend()
            try:
                response = self.clients.server.post(
                    self.target.server_url,
                    json=chat(self.target.deployment, self.args.chat_token_parameter),
                )
            except httpx.HTTPError as error:
                if untrusted(error):
                    raise NotMeasured(
                        "the server's certificate isn't trusted here. Add its CA to --ca-bundle"
                    ) from None
                if certificate_missing(error):
                    return
                if isinstance(error, httpx.ConnectError | httpx.ConnectTimeout) and not opens():
                    return
                if wants_certificate():
                    return
                # A slow, broken or restarting server gives no answer either.
                raise NotMeasured(
                    "the server took the connection but didn't answer, so nothing shows that it "
                    "wants a key or a certificate. Over TLS 1.3 a server says when a certificate "
                    "is missing"
                ) from None
            if response.status_code not in UNINVITED:
                raise VerificationFailed(
                    f"without a key or certificate the server answered HTTP {response.status_code}"
                )

        if self.target.boundary:
            self.report.step("S16", "callers can't reach the model server directly", unreachable)
        else:
            self.report.step("S16", "nobody here can use the model server without its key or "
                             "certificate", unanswered)

    def limit(self, token: str) -> None:
        while True:
            self.spend()
            response = self.call(self.target.ingress, token, billable=True)
            if response.status_code == 200:
                continue
            message = message_of(response)
            kind = {"calls": "callLimit", "tokens": "tokenLimit"}.get(
                model.gateway_limit(response) or ""
            )
            if response.status_code == 403 and message.startswith(mcp.QUOTA_MESSAGE):
                kind = "callQuota"
            elif response.status_code == 403 and message.startswith(TOKEN_QUOTA_MESSAGES):
                kind = "tokenQuota"
            if kind is None:
                raise VerificationFailed(
                    f"HTTP {response.status_code} didn't come from one of the gateway's limits"
                )
            self.report.observed.add(kind)
            return

    def mcp_grant(self, token: str) -> mcp.McpGrant:
        """The grant as the MCP verifier needs it, built from what was applied."""

        applied = applied_grant(self.target, self.args.entitlement, token)
        audience = model.guid(self.target.access.get("audience"))
        tenant = model.guid(self.target.tenant)
        if audience is None or tenant is None:
            raise VerificationFailed("The applied publication has no usable tenant or audience")
        code = applied.get("costCenterCode")
        return mcp.McpGrant(
            kind="user", entitlement_id=self.args.entitlement, label="Your grant",
            server_id="", publication_id=self.target.publication_id, tenant_id=tenant,
            audience=audience, server_url=f"{self.target.ingress}{self.target.path}",
            metadata_url=f"{self.target.ingress}{mcp.METADATA_PREFIX}{self.target.path}",
            scope=f"api://{audience}/{mcp.MCP_SCOPE}", client_id=None,
            cost_center=code if isinstance(code, str) and mcp.COST_CENTER_CODE.fullmatch(code)
            else None,
            via_group=False, limits={}, control_token=self.control_token,
        )

    def mcp_traffic(self, token: str, ungranted: str | None) -> None:
        grant = self.mcp_grant(token)

        def refusals() -> None:
            if ungranted is None:
                raise VerificationFailed("supply an ungranted user's token")
            mcp.check_refusals(
                self.clients.gateway, grant, token, stranger=ungranted, missing_scope=None
            )

        def tools() -> None:
            if self.args.tool:
                self.approved_tool(grant, token)
            else:
                mcp.check_tools(self.clients.gateway, grant, token)

        self.report.step("S11", "OAuth discovery names the local ingress",
                         lambda: mcp.check_discovery(self.clients.gateway, grant, set()))
        self.report.step("S13", "the runtime refuses callers without access", refusals)
        if self.report.step("S12", "tools are listed and called locally", tools):
            self.report.step("S7", "the runtime's own identity reaches the server", lambda: None)
        if self.args.prove_limit:
            self.report.step("S8", "the runtime enforces a limit",
                             lambda: self.mcp_limit(grant, token))

    def approved_tool(self, grant: mcp.McpGrant, token: str) -> None:
        """Call the one tool the administrator named. Its output is never printed or kept."""

        session = mcp.new_session(self.clients.gateway, grant, token)
        session.cost_center = grant.cost_center
        with mcp.closing_session(session):
            mcp.open_session(session)
            if self.args.tool not in mcp.list_tools(session):
                raise VerificationFailed("the server doesn't list the --tool you named")
            called = session.send(
                "tools/call", {"name": self.args.tool, "arguments": self.args.tool_arguments}
            )
            mcp.tool_result(called, session, self.args.tool)

    def mcp_limit(self, grant: mcp.McpGrant, token: str) -> None:
        """Call until a limit refuses, naming no session, so a spent quota leaves none open."""

        for _ in range(self.args.max_model_calls):
            answer = mcp.pool_probe(self.clients.gateway, grant, token, None)
            refused = answer.refused_by()
            if refused is not None:
                self.report.observed.add("callLimit" if refused == "rate" else "callQuota")
                return
            # Neither MOSAIC's policy nor a limit answers 400, so that one is the server's.
            if not answer.ok and answer.status != 400:
                raise VerificationFailed(
                    f"HTTP {answer.status} didn't come from one of the gateway's limits"
                )
        raise VerificationFailed(f"no limit refused {self.args.max_model_calls} calls")

    def attribution(self) -> None:
        """Find this run's traces where the runtime sends them."""

        token = model.credential(INSIGHTS_TOKEN)
        key = mcp.grant_trace_key(
            self.target.tenant, self.target.publication_id, self.args.entitlement
        )
        # A shared resource holds other APIs' traces, so count only this run's own requests.
        steps = (("S5", "S6"), ("S3",)) if self.target.kind == "model" else (("S12",), ("S13",))
        served_ids, refused_ids = (
            ",".join(f"'{self.report.traces[name]}'" for name in names
                     if self.report.steps.get(name) == "confirmed")
            for names in steps
        )
        if not served_ids or not refused_ids:
            raise VerificationFailed("this run has no served and refused calls to look for")
        since = self.report.started.strftime("%Y-%m-%dT%H:%M:%SZ")
        query = (
            f"traces | where timestamp >= datetime({since}) "
            f"| summarize served=countif(operation_Id in ({served_ids})"
            f" and message contains 'mosaic-attribution' and message contains '{key}'),"
            f" refused=countif(operation_Id in ({refused_ids})"
            " and message contains 'mosaic-deny' and message contains 'r=no-grant')"
        )
        url = f"{INSIGHTS_ORIGIN}/v1/apps/{self.args.application_insights_app_id}/query"
        deadline = time.monotonic() + self.args.telemetry_timeout
        while True:
            response = self.clients.control.post(
                url, headers=model.bearer(token), json={"query": query}
            )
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
            # These can't be billed: the gateway checks the budget before it calls the backend.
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
        former = {
            model.guid(item.get("objectId")) for item in grants_of(self.target)
            if item.get("enabled") is not True
        }
        if former and model.object_id(token) not in former:
            raise VerificationFailed(
                "--stage fence needs the token of someone whose grant was taken away. Anyone else "
                "was always refused, so their refusal shows nothing"
            )

        def refused() -> None:
            for attempt in range(FENCE_CONFIRMATIONS):
                if attempt:
                    self.sleep(self.args.interval)
                response = self.call(self.target.ingress, token)
                if message_of(response) in WRONG_RUNTIME:
                    raise VerificationFailed("that isn't the runtime this API is attached to")
                if not lookup_refused(self.target, response):
                    raise VerificationFailed(
                        f"a former caller got HTTP {response.status_code}, not the grant lookup's "
                        "refusal, so access may only be blocked for now"
                    )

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
    parser.add_argument("--max-model-calls", type=int, default=12,
                        help="Most billed model calls in the run, or MCP calls for --prove-limit")
    parser.add_argument("--chat-token-parameter", default="max_completion_tokens",
                        choices=("max_completion_tokens", "max_tokens"))
    parser.add_argument("--prove-limit", action="store_true", help="Call until a limit refuses")
    parser.add_argument("--tool", help="A safe, read-only tool to call on an MCP server that "
                        "doesn't have the test fixture's echo and add")
    parser.add_argument("--tool-arguments", default="{}", metavar="JSON",
                        help="Arguments for --tool, as a JSON object")
    parser.add_argument("--model-server", metavar="HOST:PORT",
                        help="A private model server's address, as you approve it")
    parser.add_argument("--model-server-connect-to", metavar="HOST:PORT",
                        help="Where to try that server from here, if its name isn't in DNS here")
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
    if args.model_server is not None and not SERVER_ADDRESS.fullmatch(args.model_server):
        parser.error("--model-server must be HOST:PORT")
    if args.tool is not None and not TOOL_NAME.fullmatch(args.tool):
        parser.error("--tool isn't a usable tool name")
    try:
        args.tool_arguments = json.loads(args.tool_arguments)
    except ValueError:
        args.tool_arguments = None
    if not isinstance(args.tool_arguments, dict):
        parser.error("--tool-arguments must be a JSON object")
    app = args.application_insights_app_id
    if app is not None and not model.GUID.fullmatch(app):
        parser.error("--application-insights-app-id must be the resource's Application ID")
    return args


def connect_to(value: str, name: str = "--connect-to") -> tuple[str, int]:
    host, _, port = value.rpartition(":")
    if not host or not port.isdigit() or not 1 <= int(port) <= 65535:
        raise VerificationFailed(f"{name} must be HOST:PORT")
    return host, int(port)


def untrusted(error: BaseException | None) -> bool:
    """Whether a connection failed because this machine doesn't trust the server's certificate."""

    while error is not None:
        if isinstance(error, ssl.SSLCertVerificationError):
            return True
        error = error.__cause__ or error.__context__
    return False


def certificate_missing(error: BaseException | None) -> bool:
    """Whether a server ended a connection because it was offered no client certificate."""

    while error is not None:
        if isinstance(error, ssl.SSLError) and error.reason in CERTIFICATE_MISSING:
            return True
        error = error.__cause__ or error.__context__
    return False


def kept_out(error: BaseException) -> bool:
    """Whether a failed connection was an answer that says no, and not a timeout or a fault here."""

    return isinstance(error, ConnectionRefusedError) or (
        isinstance(error, OSError) and error.errno in KEPT_OUT
    )


def dial(address: tuple[str, int], timeout: float) -> socket.socket:
    """Connect, or raise the failure that shows the least.

    A name can have several addresses. One that refuses says nothing about another that timed out,
    and by default only the last failure is raised.
    """

    try:
        return socket.create_connection(address, timeout, all_errors=True)
    except ExceptionGroup as failed:
        raise next(
            (error for error in failed.exceptions if not kept_out(error)), failed.exceptions[0]
        ) from None


def trusted_roots(args: argparse.Namespace) -> ssl.SSLContext:
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    if args.ca_bundle:
        try:
            # Added to the public roots, because the same run calls MOSAIC and Azure.
            context.load_verify_locations(cafile=args.ca_bundle)
        except (OSError, ssl.SSLError):
            raise VerificationFailed("--ca-bundle isn't a readable PEM certificate file") from None
    return context


@contextlib.contextmanager
def open_clients(
    args: argparse.Namespace, transport: httpx.BaseTransport | None = None
) -> Iterator[Clients]:
    def client(override: tuple[tuple[str, int], tuple[str, int]] | None = None) -> httpx.Client:
        reached = transport or httpx.HTTPTransport(verify=trusted_roots(args))
        return httpx.Client(
            timeout=60, follow_redirects=False, trust_env=False,
            transport=LocalIngress(reached, *override) if override else reached,
        )

    ingress = server = None
    if args.connect_to:
        origin = urlsplit(model.https_origin(args.ingress_origin))
        ingress = (origin.hostname or "", origin.port or 443), connect_to(args.connect_to)
    if args.model_server and args.model_server_connect_to:
        host, port = connect_to(args.model_server)
        server = (host.strip("[]").casefold(), port), connect_to(
            args.model_server_connect_to, "--model-server-connect-to")
    with client() as control, client(ingress) as gateway, client(server) as direct:
        yield Clients(control, gateway, direct)


def run(
    clients: Clients, args: argparse.Namespace, sleep: Callable[[float], None],
    connect: Callable[[tuple[str, int], float], socket.socket],
) -> Report:
    control = model.credential(model.ADMIN_CONTROL_TOKEN)
    base = f"{control_origin(args.api_base_url)}/api/v1"
    target = load_target(clients.control, base, control, args)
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
    verifier = Verifier(clients, base, target, control, args, sleep, connect)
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
    if target.server and not args.model_server:
        # The run contacts this address itself, so it has to be one the person running it named.
        raise VerificationFailed(
            "This API calls a private model server. Give its address with --model-server"
        )
    applied_grant(target, args.entitlement, token)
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
    connect: Callable[[tuple[str, int], float], socket.socket] = dial,
) -> int:
    args = parse_arguments(argv)
    try:
        with open_clients(args, transport) as clients:
            report = run(clients, args, sleep, connect)
            content = json.dumps(report.document(), indent=2, sort_keys=True).encode()
            Path(args.report).write_bytes(content)
            say(f"Wrote {args.report}")
            if args.record:
                record(clients.control, args, report, content)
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
