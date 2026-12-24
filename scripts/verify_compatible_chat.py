"""Prove MOSAIC's OpenAI-compatible forwarding policy on a real API Management gateway.

It writes one publication with MOSAIC's own policy renderer and writer, in front of a pretend model
(scripts/compatible_chat_stub.py), calls it, checks what the pretend model received, and removes
everything it wrote. No model runs, and no provider is called: ``--provider openAi`` proves the
policy MOSAIC writes for the OpenAI API, still in front of the pretend model. See "Models outside
Azure" in docs/verification.md.

It writes only resources whose names start with ``mosaic-proof-chat``, and refuses to start if any
of them exists, or while another proof run holds the gateway (``proof_guard.py``). If it's killed,
run it again with ``--remove`` and the ID it printed. It never touches the budget lists a gateway's
publications share: its own policy holds an empty list in their place, so it also runs on a gateway
that doesn't have them yet.
The report holds results only: no key, no address and no tenant or resource ID.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from azure.core.credentials_async import AsyncTokenCredential
from azure.identity.aio import AzureCliCredential
from mosaic_api.budgets import NONE_BLOCKED
from mosaic_api.domain import (
    ApimResourceId,
    ApiShape,
    EntitlementEnforcement,
    EntitlementSubject,
    KeyVaultSecretId,
    ModelAccessGrant,
    ModelAccessSettings,
    ModelAccessSnapshot,
    ModelProvider,
    Publication,
    TokenEnforcement,
)
from mosaic_api.errors import DomainError
from mosaic_api.integrations.access_policy import render_governed_policy
from mosaic_api.integrations.apim import ApimClient, ApimWriter
from mosaic_api.integrations.apim.client import ArmClient
from mosaic_api.integrations.apim.credentials import ApimCredentialClient
from mosaic_api.integrations.apim.diagnostics import AZURE_MONITOR, api_diagnostic_payload
from mosaic_api.integrations.apim.model_apis import operations_for
from mosaic_api.integrations.generative_protocols import STREAM_USAGE_PROVIDERS, custom_base_url
from mosaic_api.services.budget_gate import GATE_NAMED_VALUES

try:
    from scripts.compatible_chat_stub import (
        BASE_PATH,
        COMPLETION_TOKENS,
        PROMPT_TOKENS,
        STREAMED_COMPLETION_TOKENS,
        digest,
    )
    from scripts.proof_guard import GatewayBusy, RunGuard, new_run, run_id
except ModuleNotFoundError:  # Run as a file, the scripts folder itself is on the path.
    from compatible_chat_stub import (  # type: ignore[no-redef]
        BASE_PATH,
        COMPLETION_TOKENS,
        PROMPT_TOKENS,
        STREAMED_COMPLETION_TOKENS,
        digest,
    )
    from proof_guard import (  # type: ignore[no-redef]
        GatewayBusy,
        RunGuard,
        new_run,
        run_id,
    )

NAME = "mosaic-proof-chat"
MODEL = "pretend/Model-1"
ROOMY, TIGHT = f"{NAME}-roomy", f"{NAME}-tight"
CALL_TOKENS = PROMPT_TOKENS + COMPLETION_TOKENS
# Two calls fit and the third takes the counter past its limit, so the fourth has to be refused.
TIGHT_TOKENS_PER_MINUTE = CALL_TOKENS * 2 + CALL_TOKENS // 2
REMAINING = "x-mosaic-remaining-tokens"
SETTLE_SECONDS = 90
LOG_WAIT_SECONDS = 20 * 60
CHECKS = ("forwarding", "egress", "tokenPolicies")
# Only for a provider whose streamed calls the gateway asks to report their tokens.
STREAM_USAGE = "streamUsage"
PROVIDERS = (ModelProvider.OPENAI_COMPATIBLE, ModelProvider.OPENAI)
# Sent by the caller, and none may arrive.
CALLER_HEADERS = {
    "x-api-key": "caller-key",
    "x-goog-api-key": "caller-google-key",
    "Cookie": "session=caller",
    "OpenAI-Organization": "caller-organization",
    "OpenAI-Project": "caller-project",
}
# One grey pixel, for a call with an image in it.
PICTURE = (
    "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAAAAAA6fptVAAAACklE"
    "QVR42mNgAAAAAgAB5Sfe/AAAAABJRU5ErkJggg=="
)
FORBIDDEN = {name.lower() for name in CALLER_HEADERS} | {
    "ocp-apim-subscription-key",
    "api-key",
    "proxy-authorization",
}


class ProofFailed(Exception):
    """The gateway did something other than what the check requires."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ProofFailed(message)


class NotMeasured(DomainError):
    """Azure didn't have the record a step needs, so the step shows nothing either way."""


@dataclass
class Report:
    steps: list[dict[str, str]] = field(default_factory=list)

    async def step(self, check: str, label: str, action: Callable[[], Awaitable[str]]) -> None:
        """Run one step. A lost connection measured nothing, so it isn't a failure or a pass."""

        try:
            detail, result = await action(), "confirmed"
        except ProofFailed as error:
            detail, result = str(error), "failed"
        except NotMeasured as error:
            # The script's own words. Azure's could name a resource, so only their type is kept.
            detail, result = str(error), "notRun"
        except (httpx.HTTPError, DomainError) as error:
            detail, result = type(error).__name__, "notRun"
        self.add(check, label, result, detail)

    def add(self, check: str, label: str, result: str, detail: str) -> None:
        self.steps.append({"check": check, "step": label, "result": result, "detail": detail})
        print(f"{result:>9}  {check}: {label}. {detail}", flush=True)

    def withdraw(self, check: str, label: str, detail: str) -> None:
        """Take back a confirmed step that later turned out to have measured nothing sure."""

        for step in self.steps:
            if (step["check"], step["step"], step["result"]) == (check, label, "confirmed"):
                step.update(result="notRun", detail=detail)
                print(f"{'notRun':>9}  {check}: {label}. {detail}", flush=True)

    def result(self, check: str) -> str:
        results = {step["result"] for step in self.steps if step["check"] == check}
        if "failed" in results:
            return "failed"
        return "confirmed" if results == {"confirmed"} else "notRun"


def checks_for(provider: str) -> tuple[str, ...]:
    return (*CHECKS, STREAM_USAGE) if provider in STREAM_USAGE_PROVIDERS else CHECKS


def publication(provider: ModelProvider = ModelProvider.OPENAI_COMPATIBLE) -> Publication:
    return Publication(
        id="proof",
        tenant_id="proof",
        gateway_id="proof",
        model_endpoint_id="proof",
        deployment_name=MODEL,
        provider=provider,
        api_shape=ApiShape.OPENAI_CHAT,
        shape_version="1.0",
        display_name="MOSAIC forwarding proof",
        api_name=NAME,
        api_path=NAME,
        backend_name=NAME,
        backend_key_name=f"{NAME}-key",
        fragment_name=NAME,
        product_name=NAME,
        subscription_name=NAME,
    )


def snapshot() -> ModelAccessSnapshot:
    def grant(name: str, number: int, tokens: int) -> ModelAccessGrant:
        return ModelAccessGrant(
            entitlement_id=name,
            subject=EntitlementSubject(kind="user", id=name),
            object_id=f"{number:08d}-0000-0000-0000-000000000000",
            display_name=name,
            enabled=True,
            intent_digest="proof",
            subscription_name=name,
            cost_center_id=f"proof-{number}",
            cost_center_code=f"PROOF-{number}",
            enforcement=EntitlementEnforcement(tokens=_tokens(tokens)),
        )

    return ModelAccessSnapshot(
        version=1,
        settings=ModelAccessSettings(keys_enabled=True, entra_enabled=False),
        publication_enforcement=_tokens(100_000),
        grants=[grant(ROOMY, 1, 100_000), grant(TIGHT, 2, TIGHT_TOKENS_PER_MINUTE)],
    )


def _tokens(per_minute: int) -> TokenEnforcement:
    return TokenEnforcement(
        counter_key_expression="@(context.Subscription.Id)",
        tokens_per_minute=per_minute,
        estimate_prompt_tokens=False,
    )


class Fixture:
    """The one publication this script writes, and its removal."""

    def __init__(
        self,
        arm: ArmClient,
        resource: ApimResourceId,
        base_url: str,
        provider: ModelProvider = ModelProvider.OPENAI_COMPATIBLE,
    ) -> None:
        self.arm, self.resource, self.base_url = arm, resource, base_url
        self.client, self.writer = ApimClient(arm, resource), ApimWriter(arm, resource)
        self.publication = publication(provider)

    async def existing(self) -> list[str]:
        client = self.client
        reads = {
            "API": client.get_api(NAME),
            "backend": client.get_backend(NAME),
            "policy fragment": client.get_policy_fragment_resource(NAME),
            "named value": client.get_named_value(f"{NAME}-key"),
            "subscription (roomy)": client.get_subscription(ROOMY),
            "subscription (tight)": client.get_subscription(TIGHT),
        }
        return [label for label, read in reads.items() if await read is not None]

    async def require_untouched_gateway(self) -> None:
        found = await self.existing()
        require(not found, f"Already on this gateway: {', '.join(found)}. Nothing was changed.")

    def fragment(self) -> tuple[str, str]:
        """MOSAIC's own policy, with an empty budget list where it names each shared one.

        API Management replaces a named value's reference with its text before it compiles a
        policy, so this is the policy a gateway with nobody blocked runs.
        """

        policy = render_governed_policy(self.publication, snapshot())
        fragment = policy.fragment_xml
        for name in GATE_NAMED_VALUES:
            fragment = fragment.replace("{{" + name + "}}", NONE_BLOCKED)
        return fragment, policy.api_policy_xml

    async def put_key(self, provider_key: str, secret: KeyVaultSecretId | None) -> None:
        """The pretend model's key: from Key Vault as MOSAIC does it, or held by the gateway."""

        name = f"{NAME}-key"
        if secret is not None:
            await self.writer.put_named_value(name, secret_identifier=secret.versionless)
            return
        await self.arm.put(
            self.writer.resource_id(f"namedValues/{name}"),
            {"properties": {"displayName": name, "value": provider_key, "secret": True}},
            params=self.writer._params,
            redact=(provider_key,),
        )

    async def create(self, provider_key: str, secret: KeyVaultSecretId | None = None) -> None:
        fragment, api_policy = self.fragment()
        writer = self.writer
        await self.put_key(provider_key, secret)
        await self.point_at(self.base_url)
        await writer.put_api(
            NAME,
            display_name=self.publication.display_name,
            path=NAME,
            subscription_required=True,
            description="Temporary. Removed when the proof ends.",
            use_default_subscription_key_names=True,
        )
        await writer.put_policy_fragment(NAME, fragment, description="Temporary proof")
        await writer.put_api_policy(NAME, api_policy)
        for operation in operations_for(self.publication):
            await writer.put_api_operation(
                NAME,
                operation.name,
                display_name=operation.display_name,
                method=operation.method,
                url_template=operation.url_template,
                description=operation.description,
            )
        await writer.put_api_diagnostic(
            NAME,
            api_diagnostic_payload(writer.resource_id(f"loggers/{AZURE_MONITOR}"), llm=True),
        )
        for name in (ROOMY, TIGHT):
            await writer.put_api_subscription(
                name, display_name=name, api_name=NAME, state="active"
            )

    async def point_at(self, url: str) -> None:
        await self.writer.put_verified_backend(NAME, url=url, title="MOSAIC forwarding proof")

    async def point_at_unchecked(self, url: str) -> None:
        """The same backend with the name check off: the control for the certificate step."""

        await self.arm.put(
            self.writer.resource_id(f"backends/{NAME}"),
            {
                "properties": {
                    "title": "MOSAIC forwarding proof",
                    "url": url,
                    "protocol": "http",
                    "tls": {"validateCertificateChain": True, "validateCertificateName": False},
                }
            },
            params=self.writer._params,
        )

    async def remove(self) -> list[str]:
        """Delete callers' way in first, then what it used. Returns whatever is still there."""

        writer = self.writer
        for delete in (
            lambda: writer.delete_subscription(ROOMY),
            lambda: writer.delete_subscription(TIGHT),
            lambda: writer.delete_api(NAME),
            lambda: writer.delete_policy_fragment(NAME),
            lambda: writer.delete_backend(NAME),
            lambda: writer.delete_named_value(f"{NAME}-key"),
        ):
            try:
                await delete()
            except DomainError as error:
                print(f"Removal problem: {error.message}", file=sys.stderr)
        return await self.existing()


@dataclass(frozen=True)
class Stub:
    http: httpx.AsyncClient
    origin: str
    token: str

    async def seen(self) -> list[dict[str, Any]]:
        response = await self.http.get(self.origin, headers={"X-Reader-Token": self.token})
        response.raise_for_status()
        rows: list[dict[str, Any]] = response.json()
        return rows


Fingerprint = tuple[int, str]


def fingerprint(reply: httpx.Response) -> Fingerprint:
    """A reply's status and body, enough to tell one server's fixed page from another's."""

    return reply.status_code, hashlib.sha256(reply.content).hexdigest()


class Proof:
    def __init__(
        self,
        http: httpx.AsyncClient,
        url: str,
        keys: dict[str, str],
        stub: Stub,
        provider_key: str,
        report: Report,
    ) -> None:
        self.http, self.url, self.keys, self.stub = http, url, keys, stub
        self.credential = hashlib.sha256(f"Bearer {provider_key}".encode()).hexdigest()
        self.report = report

    async def call(
        self,
        *,
        key: str | None = ROOMY,
        text: str = "hello",
        path: str = "/v1/chat/completions",
        headers: dict[str, str] | None = None,
        **body: Any,
    ) -> httpx.Response:
        sent = dict(headers or {})
        if key is not None:
            sent["Ocp-Apim-Subscription-Key"] = self.keys[key]
        payload = {"model": MODEL, "messages": [{"role": "user", "content": text}], **body}
        return await self.http.post(self.url + path, json=payload, headers=sent)

    async def until(self, expected: Callable[[httpx.Response], bool], **call: Any) -> bool:
        """Repeat a call while the gateway picks up a change. True once it answers as expected."""

        deadline = time.monotonic() + SETTLE_SECONDS
        while time.monotonic() < deadline:
            if expected(await self.call(**call)):
                return True
            await asyncio.sleep(5)
        return False

    # -- forwarding ---------------------------------------------------------------------------

    async def only_the_gateways_key(self) -> str:
        await self.stub.seen()
        response = await self.call(headers=CALLER_HEADERS, path="/v1/chat/completions?code=caller")
        require(response.status_code == 200, f"An ordinary call got {response.status_code}.")
        arrived = await self.stub.seen()
        require(len(arrived) == 1, f"One call arrived at the backend {len(arrived)} times.")
        seen = arrived[0]
        require(seen["path"] == f"{BASE_PATH}/chat/completions", "It reached another path.")
        require(seen["query"] == "", "A query parameter was forwarded.")
        require(seen["credential"] == self.credential, "The gateway's key didn't arrive.")
        leaked = FORBIDDEN & set(seen["headers"])
        require(not leaked, f"Caller headers were forwarded: {', '.join(sorted(leaked))}.")
        return "One call, on the base path, with the gateway's key and no caller credential."

    async def refused_before_forwarding(self) -> str:
        await self.stub.seen()
        image = {"type": "image_url", "image_url": {"url": "https://example.com/image.png"}}
        text = {"type": "text", "text": "hello"}

        def message(**fields: Any) -> tuple[set[int], dict[str, Any]]:
            return {400}, {"messages": [{"role": "user", **fields}]}

        cases: dict[str, tuple[set[int], dict[str, Any]]] = {
            "no key": ({401, 403}, {"key": None}),
            "another model": ({403}, {"model": "pretend/model-1"}),
            "an unknown field": ({400}, {"web_search_options": {}}),
            "a remote image": message(content=[image]),
            "a tool the provider runs": ({400}, {"tools": [{"type": "web_search"}]}),
            # A server that ignores case in names could use the second of each pair.
            "a second content": message(content="hello", Content=[image]),
            "a second type on a part": message(content=[{**text, "Type": "image_url"}]),
            "a second address on an image": message(
                content=[{**image, "image_url": {"url": PICTURE, "URL": "https://example.com/a"}}]
            ),
            "a second type on a tool": (
                {400},
                {"tools": [{"type": "function", "function": {"name": "a"}, "Type": "web_search"}]},
            ),
            "content that is a number": message(content=42),
            "another operation": ({404}, {"path": "/v1/embeddings"}),
        }
        for label, (statuses, call) in cases.items():
            status = (await self.call(**call)).status_code
            require(status in statuses, f"A call with {label} got {status}.")
        require(not await self.stub.seen(), "A refused call reached the backend.")
        return f"{len(cases)} kinds of call were refused, and none reached the backend."

    async def ordinary_fields_arrive(self) -> str:
        """The fields ordinary clients send, to notice a check that refuses too much."""

        call = {"id": "call", "type": "function", "function": {"name": "look", "arguments": "{}"}}
        schema = {"type": "object", "properties": {"id": {}, "ID": {}}}
        text = json.dumps(
            {
                "model": MODEL,
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "hello"},
                            {"type": "image_url", "image_url": {"url": PICTURE, "detail": "low"}},
                        ],
                    },
                    # Sent back as a server gave it, with its unused fields.
                    {
                        "role": "assistant",
                        "content": None,
                        "refusal": None,
                        "audio": None,
                        "reasoning": "Because.",
                        "tool_calls": [call],
                    },
                    {"role": "tool", "tool_call_id": "call", "content": "done"},
                ],
                "tools": [
                    {"type": "function", "function": {"name": "look", "parameters": schema}}
                ],
                "tool_choice": {"type": "function", "function": {"name": "look"}},
            }
        )
        response, arrived = await self.raw(text)
        require(response.status_code == 200, f"An ordinary call got {response.status_code}.")
        require(len(arrived) == 1, f"One call arrived at the backend {len(arrived)} times.")
        require(arrived[0]["restOfBody"] == digest(text), "Something in the call changed.")
        return "A call with an image, a tool and a replayed answer arrived as it was sent."

    async def streams_in_pieces(self) -> str:
        started, arrivals = time.monotonic(), []
        async with self.http.stream(
            "POST",
            f"{self.url}/v1/chat/completions",
            headers={"Ocp-Apim-Subscription-Key": self.keys[ROOMY]},
            json={
                "model": MODEL,
                "stream": True,
                "stream_options": {"include_usage": True},
                "messages": [{"role": "user", "content": "hello"}],
            },
        ) as response:
            require(response.status_code == 200, f"A streamed call got {response.status_code}.")
            async for line in response.aiter_lines():
                if line.startswith("data: "):
                    arrivals.append(time.monotonic() - started)
        require(len(arrivals) >= 3, "The stream ended early.")
        spread = arrivals[-1] - arrivals[0]
        require(spread > 0.8, "The stream arrived all at once, so the gateway buffered it.")
        return f"{len(arrivals)} events over {spread:.1f} seconds."

    # -- streamed usage -----------------------------------------------------------------------

    async def raw(self, text: str) -> tuple[httpx.Response, list[dict[str, Any]]]:
        """Send a body exactly as written, and return the reply and what the backend received."""

        await self.stub.seen()
        headers = {
            "Ocp-Apim-Subscription-Key": self.keys[ROOMY],
            "Content-Type": "application/json",
        }
        response = await self.http.post(
            f"{self.url}/v1/chat/completions", content=text.encode(), headers=headers
        )
        return response, await self.stub.seen()

    async def asks_for_counts(self) -> str:
        text = _body('"stream": true, ')
        response, arrived = await self.raw(text)
        require(response.status_code == 200, f"A streamed call got {response.status_code}.")
        require(len(arrived) == 1, f"One call arrived at the backend {len(arrived)} times.")
        require(
            arrived[0]["streamOptions"] == {"include_usage": True},
            "The backend wasn't asked for token counts.",
        )
        require(arrived[0]["restOfBody"] == digest(text), "Something else in the call changed.")
        events = [
            json.loads(line.removeprefix("data: "))
            for line in response.text.splitlines()
            if line.startswith("data: {")
        ]
        last = events[-1] if events else {}
        require(
            last.get("choices") == [] and bool(last.get("usage")),
            "The stream didn't end with a chunk that has the counts and no choices.",
        )
        return "The field was added, the rest arrived unchanged as text, and counts came back."

    async def keeps_other_options(self) -> str:
        def text(options: str) -> str:
            return _body(f'"stream": true, "stream_options": {options}, ')

        cases = {
            '{"include_usage": false}': '{"include_usage": true}',
            '{"include_obfuscation": false}': (
                '{"include_usage":true,"include_obfuscation": false}'
            ),
            "null": '{"include_usage":true}',
        }
        for sent, expected in cases.items():
            response, arrived = await self.raw(text(sent))
            require(response.status_code == 200, f"A streamed call got {response.status_code}.")
            require(
                len(arrived) == 1 and arrived[0]["streamOptions"] == json.loads(expected),
                f"Stream options {sent} didn't arrive as they should.",
            )
            require(
                arrived[0]["body"] == digest(text(expected)),
                f"With stream options {sent}, something else in the call changed.",
            )
        return (
            "A caller's other stream options arrived, turning the counts off didn't work, and the "
            "rest arrived unchanged as text."
        )

    async def leaves_other_calls_alone(self) -> str:
        cases = {
            "an ordinary call": _body(""),
            "a call with streaming off": _body('"stream": false, '),
            "a call that already asks": _body(
                '"stream": true, "stream_options": {"include_usage": true}, '
            ),
        }
        for label, text in cases.items():
            response, arrived = await self.raw(text)
            status = response.status_code
            require(status == 200, f"{label.capitalize()} got {status}.")
            require(
                len(arrived) == 1 and arrived[0]["body"] == digest(text),
                f"{label.capitalize()} didn't arrive as it was sent.",
            )
        return f"{len(cases)} kinds of call arrived character for character."

    async def refuses_unusable_options(self) -> str:
        for options in ("[]", '"include_usage"'):
            response, arrived = await self.raw(
                _body(f'"stream": true, "stream_options": {options}, ')
            )
            require(response.status_code == 400, f"A bad option got {response.status_code}.")
            require(not arrived, "A streamed call that couldn't be counted reached the backend.")
        # Servers can keep different ones, so one could stream a call another took as ordinary.
        for twice in ('"stream": true, "stream": false, ', '"stream": false, "stream": true, '):
            response, arrived = await self.raw(_body(twice))
            require(response.status_code == 400, f"A doubled field got {response.status_code}.")
            require(not arrived, "A call that names a field twice reached the backend.")
        return (
            "A stream the field can't be added to got a 400, and so did a call that names a field "
            "twice. Neither reached the backend."
        )

    # -- egress -------------------------------------------------------------------------------

    async def redirect_is_not_followed(self) -> str:
        await self.stub.seen()
        response = await self.call(text="redirect")
        require(response.status_code == 502, f"A redirect got {response.status_code}, not 502.")
        require("location" not in response.headers, "The redirect's address reached the caller.")
        seen = [row["path"] for row in await self.stub.seen()]
        require(seen == [f"{BASE_PATH}/chat/completions"], "The gateway followed the redirect.")
        return "The caller got a 502, and the redirect's target was never called."

    async def wrong_certificate_fails(
        self,
        fixture: Fixture,
        mismatched_host: str,
        reason: Callable[[datetime], Awaitable[str]],
    ) -> str:
        """The same address with the name check off, then on, so the check is what decides.

        A gateway can answer an error of its own, so neither half trusts a status alone. With the
        check off, the reply has to be the very one the other server gives this script directly.
        With it on, the gateway's log has to say that the certificate was the reason.
        """

        url = f"https://{mismatched_host}{BASE_PATH}"
        expected = await self.known_reply(f"{url}/chat/completions")
        try:
            await fixture.point_at_unchecked(url)
            reached = await self.until(lambda reply: fingerprint(reply) == expected)
            require(reached, "The other server's own reply never came back, so this shows nothing.")
            blocked_from = datetime.now(UTC)
            await fixture.point_at(url)
            blocked = await self.until(
                lambda reply: reply.status_code >= 500 and fingerprint(reply) != expected
            )
            require(blocked, "The gateway called a server whose certificate has another name.")
        finally:
            await fixture.point_at(fixture.base_url)
            await self.until(lambda reply: reply.status_code == 200)
        return (
            "With the check off, the other server's own reply came back. With it on, the call "
            f"failed. {await reason(blocked_from)}"
        )

    async def known_reply(self, url: str) -> Fingerprint:
        """What the other server answers this script, and proof that its certificate is wrong."""

        try:
            await self.http.post(url, json={})
        except httpx.ConnectError as error:
            require("certificate" in str(error).lower(), "The other server couldn't be reached.")
        else:
            raise ProofFailed("The other server's certificate covers that name. Use another host.")
        async with httpx.AsyncClient(verify=False, timeout=60) as unchecked:
            return fingerprint(await unchecked.post(url, json={}))

    # -- token policies -----------------------------------------------------------------------

    async def counts_reported_tokens(self) -> str:
        await asyncio.sleep(61)  # A whole minute, so earlier calls don't share the counter.
        remaining = []
        for _ in range(2):
            response = await self.call(key=TIGHT)
            require(response.status_code == 200, f"An allowed call got {response.status_code}.")
            remaining.append(int(response.headers.get(REMAINING, "-1")))
        require(
            remaining[0] - remaining[1] == CALL_TOKENS,
            f"The counter went from {remaining[0]} to {remaining[1]} for {CALL_TOKENS} tokens.",
        )
        statuses = [(await self.call(key=TIGHT)).status_code for _ in range(2)]
        require(429 in statuses, f"Calls past the limit got {statuses}.")
        return f"Each call counted its reported {CALL_TOKENS} tokens, then the limit answered 429."

    async def limits_streams(self) -> str:
        await asyncio.sleep(61)
        statuses = [
            (await self.call(key=TIGHT, stream=True, text="word " * 60)).status_code
            for _ in range(8)
        ]
        require(statuses[0] == 200, f"The first streamed call got {statuses[0]}.")
        require(429 in statuses, "Streamed calls never reached the limit.")
        return f"The limit answered 429 after {statuses.index(429)} streamed calls (estimated)."


def _body(fields: str) -> str:
    """A call as text, with values that change if a gateway reads the JSON and writes it back."""

    return (
        f'{{ {fields}"model": "{MODEL}",  "temperature": 1.0,'
        ' "messages": [{"role": "user", "content": "2026-12-22T09:30:00.000Z"},'
        ' {"role": "user", "content": "caf\\u00e9"}] }'
    )


LOG_QUERY = """ApiManagementGatewayLogs
| where TimeGenerated >= datetime({started}) and ApiId has "{api}" and BackendResponseCode == 200
| project CorrelationId
| join kind=inner (ApiManagementGatewayLlmLog
    | where TimeGenerated >= datetime({started})
    | summarize prompt = max(PromptTokens), completion = max(CompletionTokens)
        by CorrelationId) on CorrelationId
| where prompt == {prompt}
| summarize ordinary = countif(completion == {ordinary}),
    streams = countif(completion == {streamed})"""


CERTIFICATE_QUERY = """ApiManagementGatewayLogs
| where TimeGenerated >= datetime({started}) and ApiId has "{api}" and ResponseCode >= 500
| extend reason = strcat(LastErrorReason, " ", LastErrorMessage, " ", tostring(Errors))
| summarize failed = count(), certificate = countif(reason has "certificate")"""


class GatewayLog:
    """The gateway's own logs, read as the signed-in person, about this script's API only."""

    def __init__(
        self, http: httpx.AsyncClient, credential: AsyncTokenCredential, resource: str
    ) -> None:
        self.http, self.credential, self.resource = http, credential, resource

    async def until(
        self, query: str, enough: Callable[[int, int], bool]
    ) -> tuple[bool, int, int]:
        """Repeat a query that answers one row of two counts, until they are enough."""

        deadline = time.monotonic() + LOG_WAIT_SECONDS
        first = second = 0
        while time.monotonic() < deadline:
            token = await self.credential.get_token("https://api.loganalytics.io/.default")
            response = await self.http.post(
                f"https://api.loganalytics.io/v1{self.resource}/query",
                json={"query": query},
                headers={"Authorization": f"Bearer {token.token}"},
            )
            if response.status_code == 200:
                for row in (response.json().get("tables") or [{}])[0].get("rows") or []:
                    first, second = int(row[0]), int(row[1])
                if enough(first, second):
                    return True, first, second
            await asyncio.sleep(30)
        return False, first, second

    async def certificate_was_the_reason(self, since: datetime) -> str:
        query = CERTIFICATE_QUERY.format(started=since.isoformat(), api=NAME)
        found, failed, _ = await self.until(query, lambda _failed, certificate: certificate > 0)
        require(
            found,
            f"The log has {failed} failed calls, but none names the certificate as the reason.",
        )
        return "The gateway's log names the certificate as the reason."

    async def tokens_were_logged(self, since: datetime) -> str:
        """Wait for the token log to hold the pretend model's exact counts."""

        query = LOG_QUERY.format(
            started=since.isoformat(),
            api=NAME,
            prompt=PROMPT_TOKENS,
            ordinary=COMPLETION_TOKENS,
            streamed=STREAMED_COMPLETION_TOKENS,
        )
        found, ordinary, streams = await self.until(query, lambda one, two: one > 0 and two > 0)
        require(
            found,
            f"After {LOG_WAIT_SECONDS // 60} minutes the token log had {ordinary} ordinary and "
            f"{streams} streamed calls with the right counts.",
        )
        return "Ordinary and streamed calls were logged with their exact token counts."


async def certificate_step(
    report: Report,
    proof: Proof,
    fixture: Fixture,
    mismatched_host: str | None,
    log: GatewayLog,
) -> None:
    """Without another server to point at, the step isn't run, and neither is its check."""

    check, label = CHECKS[1], "A wrong certificate stops the call"
    if not mismatched_host:
        report.add(check, label, "notRun", "Skipped: no --mismatched-host was given.")
        return
    await report.step(
        check,
        label,
        lambda: proof.wrong_certificate_fails(
            fixture, mismatched_host, log.certificate_was_the_reason
        ),
    )


def write_report(path: Path, content: dict[str, Any]) -> None:
    path.write_text(json.dumps(content, indent=2) + "\n", encoding="utf-8")


async def remove_only(args: argparse.Namespace) -> int:
    """Delete what a run that was cut off left. It needs neither of the pretend model's secrets."""

    resource = ApimResourceId.parse(args.gateway)
    async with AzureCliCredential() as credential, ArmClient(credential) as arm:
        fixture = Fixture(arm, resource, "")
        guard = RunGuard(arm, resource, args.remove, "verify_compatible_chat")
        await guard.take_over()
        left = await guard.finish(fixture.remove)
    print(f"Still on the gateway: {', '.join(left)}" if left else "None of it is there.")
    return 1 if left else 0


async def run(args: argparse.Namespace) -> int:
    if args.remove:
        return await remove_only(args)
    provider_key = os.environ["MOSAIC_PROOF_PROVIDER_KEY"]
    reader_token = os.environ["MOSAIC_PROOF_READER_TOKEN"]
    resource = ApimResourceId.parse(args.gateway)
    secret = KeyVaultSecretId.parse(args.key_secret_uri) if args.key_secret_uri else None
    base_url = custom_base_url(args.stub_origin.rstrip("/") + BASE_PATH)
    provider = ModelProvider(args.provider)
    report, started = Report(), datetime.now(UTC)
    left: list[str] = []
    async with (
        AzureCliCredential() as credential,
        ArmClient(credential) as arm,
        httpx.AsyncClient(timeout=60) as http,
    ):
        fixture = Fixture(arm, resource, base_url, provider)
        guard = RunGuard(arm, resource, new_run(), "verify_compatible_chat")
        service = await fixture.client.get_service()
        origin = str(((service or {}).get("properties") or {}).get("gatewayUrl") or "").rstrip("/")
        require(origin.startswith("https://"), "The gateway's address couldn't be read.")
        await guard.require_free()
        await fixture.require_untouched_gateway()
        if not args.run:
            print("Ready. The gateway has none of this script's resources. Nothing was changed.")
            return 0
        print(f"This is run {guard.run}. If it's cut off, use --remove {guard.run}.", flush=True)
        await guard.start(fixture.require_untouched_gateway)
        try:
            await fixture.create(provider_key, secret)
            reader = ApimCredentialClient(arm, resource)
            keys = {
                name: (await reader.read_key(name, NAME, "primary")).get_secret_value()
                for name in (ROOMY, TIGHT)
            }
            stub = Stub(http, args.stub_origin.rstrip("/"), reader_token)
            proof = Proof(http, f"{origin}/{NAME}", keys, stub, provider_key, report)
            require(
                await proof.until(lambda reply: reply.status_code == 200),
                "The publication never answered. Nothing was measured.",
            )
            step = report.step
            log = GatewayLog(http, credential, resource.canonical)
            await step(CHECKS[0], "Only the gateway's key arrives", proof.only_the_gateways_key)
            await step(CHECKS[0], "Bad calls stop at the gateway", proof.refused_before_forwarding)
            await step(CHECKS[0], "Ordinary calls get through", proof.ordinary_fields_arrive)
            await step(CHECKS[0], "Streams aren't buffered", proof.streams_in_pieces)
            await step(CHECKS[1], "Redirects aren't followed", proof.redirect_is_not_followed)
            await certificate_step(report, proof, fixture, args.mismatched_host, log)
            if STREAM_USAGE in checks_for(provider):
                await step(STREAM_USAGE, "Streams are asked to count", proof.asks_for_counts)
                await step(STREAM_USAGE, "Other options are kept", proof.keeps_other_options)
                await step(
                    STREAM_USAGE, "Other calls aren't changed", proof.leaves_other_calls_alone
                )
                await step(
                    STREAM_USAGE, "Uncountable streams stop", proof.refuses_unusable_options
                )
            await step(CHECKS[2], "Reported tokens are counted", proof.counts_reported_tokens)
            await step(CHECKS[2], "Streams are limited", proof.limits_streams)
            await step(
                CHECKS[2],
                "Token counts are logged",
                lambda: log.tokens_were_logged(started),
            )
        except (ProofFailed, DomainError) as error:
            print(f"Stopped: {error}", file=sys.stderr)
        finally:
            left = await guard.finish(fixture.remove)
    print(f"Still on the gateway: {', '.join(left)}" if left else "Everything it wrote is gone.")
    results = {check: report.result(check) for check in checks_for(provider)}
    if args.report:
        write_report(
            Path(args.report),
            {
                "startedAt": started.isoformat(timespec="seconds"),
                "provider": str(provider),
                "gatewaySku": ((service or {}).get("sku") or {}).get("name"),
                "checks": results,
                "steps": report.steps,
                "removed": not left,
            },
        )
    print(json.dumps(results))
    return 0 if not left and set(results.values()) == {"confirmed"} else 1


def parse(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--gateway", required=True, help="API Management resource ID")
    parser.add_argument("--stub-origin", help="https:// origin of the pretend model")
    parser.add_argument(
        "--provider",
        choices=[str(provider) for provider in PROVIDERS],
        default=str(ModelProvider.OPENAI_COMPATIBLE),
        help="Whose policy to prove. The calls go to the pretend model either way",
    )
    parser.add_argument(
        "--key-secret-uri",
        help="Key Vault secret holding the pretend model's key. Without it, the gateway holds the "
        "key itself for the length of the run",
    )
    parser.add_argument(
        "--mismatched-host",
        help="A host you own that answers HTTPS with a certificate for another name. Without it, "
        "the certificate step is skipped and the egress check counts as not run",
    )
    parser.add_argument("--report", help="Write the results to this JSON file")
    action = parser.add_mutually_exclusive_group()
    action.add_argument(
        "--run", action="store_true", help="Write to the gateway. Without it, only read"
    )
    action.add_argument(
        "--remove", type=run_id, metavar="RUN", help="Only delete what the killed run RUN left"
    )
    args = parser.parse_args(argv)
    if not args.stub_origin and not args.remove:
        parser.error("--stub-origin is needed, except with --remove")
    return args


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(run(parse())))
    except (ProofFailed, GatewayBusy) as error:
        sys.exit(str(error))
