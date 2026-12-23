"""Prove on a real API Management gateway that a pool sends a caller's body as it was sent.

A pool can set ``model`` in a request, and US-only processing sets ``inference_geo``. This writes a
small pool with MOSAIC's own policy renderer and writer, calls it, compares what arrived with what
was sent, and removes everything it wrote. The pool's members are an API on the same gateway that
answers with the body it received, so no model runs and nothing outside the gateway is called. See
"Pools and US-only models that set a field" in docs/verification.md.

It writes only resources whose names start with ``mosaic-proof-body``, and refuses to start if any
of them exists. Without ``--run`` it only reads, and ``--cleanup`` removes what a run that was cut
off left behind. The report holds results only: no key, no address and no resource ID.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import secrets
import sys
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from azure.core.credentials import AccessToken
from azure.identity.aio import AzureCliCredential
from mosaic_api.domain import ApimResourceId, ApiShape
from mosaic_api.errors import DomainError
from mosaic_api.integrations.anthropic import AnthropicTarget
from mosaic_api.integrations.apim import ApimClient, ApimWriter
from mosaic_api.integrations.apim.client import ArmClient
from mosaic_api.integrations.apim.credentials import ApimCredentialClient
from mosaic_api.integrations.policy import PublicationPolicy
from mosaic_api.integrations.pool_policy import (
    AMBIGUOUS_REQUEST_BODY,
    BODY_VARIABLE,
    PoolRoute,
    PoolTarget,
    pool_operations,
    render_pool_policy,
)
from mosaic_api.model_pools import BreakerPreset

try:
    from scripts.verify_compatible_chat import (
        GatewayLog,
        ProofFailed,
        Report,
        require,
        write_report,
    )
except ModuleNotFoundError:  # Run as a file, the scripts folder itself is on the path.
    from verify_compatible_chat import (  # type: ignore[no-redef]
        GatewayLog,
        ProofFailed,
        Report,
        require,
        write_report,
    )

NAME = "mosaic-proof-body"
ECHO = f"{NAME}-echo"
KEY = f"{NAME}-key"
# The pool's members: two that answer with the body they got, and one that is always too busy.
MEMBERS = ("a", "b", "busy")
SHAPE = ApiShape.ANTHROPIC_MESSAGES
PATH = "/anthropic/v1/messages"
SETTLE_SECONDS = 180
REMOVAL_ATTEMPTS = 4
LARGE_BYTES = 10 * 1024 * 1024
OLD, ACCEPTED, FIXED, RETRY, REFUSED, LARGE = CHECKS = (
    "oldBehavior",
    "policyAccepted",
    "unchangedBody",
    "retry",
    "refusedBody",
    "largeBody",
)
SENT_TIME, CHANGED_TIME = "2026-12-22T10:00:00.000Z", "2026-12-22T10:00:00Z"
# Everything reading JSON and writing it back would change: a message that is only a timestamp,
# numbers, escapes and spacing.
REST = (
    '"max_tokens" : 5,  "temperature": 1.10, "top_p":1.0,\n\t"metadata":{"user_id":"caf\\u00e9 '
    '\\u0041", "model":"nested"} ,"messages":[{"role":"user","content":"' + SENT_TIME + '"}]'
)
_US = AnthropicTarget(us_processing=True)


def member(name: str, *, us: bool = False) -> PoolTarget:
    return PoolTarget(
        f"{NAME}-{name}",
        f"member-{name}",
        key_named_value=KEY,
        anthropic=_US if us else None,
    )


def route(model: str, *targets: PoolTarget) -> PoolRoute:
    return PoolRoute(model, model, targets, len(targets))


RENAMED = route("proof-renamed", member("a"))
# The first member always answers 429, so an answer can only come from the second attempt.
RETRIED = route("proof-retried", member("busy"), member("b"))
US_FIRST = route("proof-us-first", member("busy", us=True), member("b"))
US_ONLY = route("proof-us-only", member("a", us=True))


def pool_policy(*routes: PoolRoute) -> PublicationPolicy:
    return render_pool_policy(
        pool_id=NAME,
        fragment_name=NAME,
        shape=SHAPE,
        routes=list(routes),
        preset=BreakerPreset.THROTTLING,
        safeguard=None,
    )


def policies() -> tuple[str, str]:
    policy = pool_policy(RENAMED, RETRIED, US_FIRST, US_ONLY)
    return policy.fragment_xml, policy.api_policy_xml


def old_policies() -> tuple[str, str]:
    """The policy MOSAIC wrote for the first two of these models before pull request 274.

    It had no check of the body, and each attempt read the body as JSON and wrote it back. The
    second model is there because it can be retried. MOSAIC puts everything in the backend section
    inside that retry, and API Management takes only one policy there.
    """

    routes = (RENAMED, RETRIED)
    policy = pool_policy(*routes)
    root = ET.fromstring(policy.api_policy_xml)
    inbound = root.find("inbound")
    assert inbound is not None
    for step in list(inbound):
        if step.tag not in {"base", "include-fragment"}:
            inbound.remove(step)
    bodies = [step for step in root.iter("set-body") if BODY_VARIABLE in (step.text or "")]
    targets = [target for route in routes for target in route.targets]
    for body, target in zip(bodies, targets, strict=True):
        name = json.dumps(target.deployment_name)
        assert f'{target.deployment_name}\\"' in (body.text or "")
        body.text = (
            "@{ var body = context.Request.Body.As<JObject>(preserveContent: true); "
            f'body["model"] = {name}; return body.ToString(); }}'
        )
    ET.indent(root)
    return policy.fragment_xml, ET.tostring(root, encoding="unicode")


def echo_policy() -> str:
    """Answers with the body it received, or 429 for the busy member. It needs the run's key."""

    policies = ET.Element("policies")
    inbound = ET.SubElement(policies, "inbound")

    def answer(parent: ET.Element, code: int, reason: str) -> ET.Element:
        response = ET.SubElement(parent, "return-response")
        ET.SubElement(response, "set-status", {"code": str(code), "reason": reason})
        return response

    choose = ET.SubElement(inbound, "choose")
    key = f'context.Request.Headers.GetValueOrDefault("x-api-key", "") != "{{{{{KEY}}}}}"'
    answer(ET.SubElement(choose, "when", {"condition": f"@({key})"}), 401, "Unauthorized")
    busy = 'context.Request.MatchedParameters["member"] == "busy"'
    answer(ET.SubElement(choose, "when", {"condition": f"@({busy})"}), 429, "Too Many Requests")
    echoed = answer(inbound, 200, "OK")
    header = ET.SubElement(
        echoed, "set-header", {"name": "Content-Type", "exists-action": "override"}
    )
    ET.SubElement(header, "value").text = "application/json"
    ET.SubElement(
        echoed, "set-body"
    ).text = "@(context.Request.Body.As<string>(preserveContent: true))"
    for section in ("backend", "outbound", "on-error"):
        ET.SubElement(ET.SubElement(policies, section), "base")
    return ET.tostring(policies, encoding="unicode")


class HeldCredential(AzureCliCredential):
    """Asks the Azure CLI once for each token and keeps it in memory.

    The CLI starts anew for every request. On a busy computer one can take longer than it's given,
    and a run mustn't lose its token halfway or while it removes what it wrote.
    """

    def __init__(self) -> None:
        super().__init__(process_timeout=90)
        self._held: dict[tuple[str, ...], AccessToken] = {}

    async def get_token(self, *scopes: str, **options: Any) -> AccessToken:
        held = self._held.get(scopes)
        if held is None or held.expires_on < time.time() + 300:
            held = self._held[scopes] = await super().get_token(*scopes, **options)
        return held


def compared(before: dict[str, str], after: dict[str, str]) -> str:
    """What a run changed among the gateway's other items, in words."""

    changes = {
        "added": sorted(after.keys() - before.keys()),
        "removed": sorted(before.keys() - after.keys()),
        "changed": sorted(
            name for name in before.keys() & after.keys() if before[name] != after[name]
        ),
    }
    found = [f"{kind}: {', '.join(names)}" for kind, names in changes.items() if names]
    return "; ".join(found) or f"the same {len(before)} items as before, and none had changed"


class Fixture:
    """The echo API and the one pool this script writes, and their removal."""

    def __init__(self, arm: ArmClient, resource: ApimResourceId) -> None:
        self.arm = arm
        self.client, self.writer = ApimClient(arm, resource), ApimWriter(arm, resource)

    async def inventory(self) -> dict[str, str]:
        """Everything a run could touch, each with a digest of how Azure describes it."""

        client = self.client
        return {
            f"{kind} {item.get('name')}": hashlib.sha256(
                json.dumps(item, sort_keys=True).encode()
            ).hexdigest()
            for kind, listed in (
                ("API", client.list_apis),
                ("backend", client.list_backends),
                ("policy fragment", client.list_policy_fragments),
                ("named value", client.list_named_values),
                ("subscription", client.list_subscriptions),
                ("product", client.list_products),
            )
            for item in await listed()
        }

    async def existing(self) -> list[str]:
        """Everything on the gateway whose name starts with this script's."""

        client = self.client
        found = {item for item in await self.inventory() if item.split(" ")[-1].startswith(NAME)}
        # Asked for by name as well, in case a list hasn't caught up with a change.
        for kind, name, read in (
            ("API", NAME, client.get_api),
            ("API", ECHO, client.get_api),
            *(("backend", f"{NAME}-{name}", client.get_backend) for name in MEMBERS),
            ("policy fragment", NAME, client.get_policy_fragment_resource),
            ("named value", KEY, client.get_named_value),
            ("subscription", NAME, client.get_subscription),
        ):
            if await read(name) is not None:
                found.add(f"{kind} {name}")
        return sorted(found)

    async def require_untouched_gateway(self) -> None:
        found = await self.existing()
        require(not found, f"Already on this gateway: {', '.join(found)}. Nothing was changed.")

    async def create(self, origin: str, key: str) -> None:
        """The echo API, and the pool with the policy from before the change."""

        writer = self.writer
        await self.arm.put(
            writer.resource_id(f"namedValues/{KEY}"),
            {"properties": {"displayName": KEY, "value": key, "secret": True}},
            params=writer._params,
            redact=(key,),
        )
        await writer.put_api(
            ECHO,
            display_name=ECHO,
            path=ECHO,
            subscription_required=False,
            description="Temporary. Answers with the body it gets. Removed when the proof ends.",
        )
        # The policy goes on before the operation, so there's never a call it doesn't check.
        await writer.put_api_policy(ECHO, echo_policy())
        await writer.put_api_operation(
            ECHO,
            "echo",
            display_name="Echo",
            method="POST",
            url_template="/{member}/*",
            description="Temporary",
            template_parameters=["member"],
        )
        for name in MEMBERS:
            await writer.put_verified_backend(
                f"{NAME}-{name}", url=f"{origin}/{ECHO}/{name}", title="MOSAIC body proof"
            )
        await writer.put_api(
            NAME,
            display_name=NAME,
            path=NAME,
            subscription_required=True,
            description="Temporary. Removed when the proof ends.",
            use_default_subscription_key_names=True,
        )
        await self.use(old_policies())
        for operation in pool_operations(SHAPE):
            await writer.put_api_operation(
                NAME,
                operation.name,
                display_name=operation.display_name,
                method=operation.method,
                url_template=operation.url_template,
                description=operation.description,
            )
        await writer.put_api_subscription(NAME, display_name=NAME, api_name=NAME, state="active")

    async def use(self, written: tuple[str, str]) -> str:
        """Put a policy on the pool. One API Management won't save is a failed check."""

        fragment, api_policy = written
        try:
            await self.writer.put_policy_fragment(NAME, fragment, description="Temporary proof")
            await self.writer.put_api_policy(NAME, api_policy)
        except DomainError as error:
            if (error.details or {}).get("statusCode") == 400:
                # Its reason can name the resource, so it's for the person here, not the report.
                print(f"API Management's reason: {error.message}", file=sys.stderr)
                raise ProofFailed("API Management refused to save the policy.") from None
            raise
        return "API Management saved the fragment and the API policy."

    async def remove(self) -> list[str]:
        """Delete callers' way in first, then what it used. Returns whatever is still there.

        It tries again for a while, because API Management can hold on to a named value or a
        backend for a moment after the policy that named it is gone.
        """

        writer = self.writer
        deletes: list[tuple[Callable[[str], Any], str]] = [
            (writer.delete_subscription, NAME),
            (writer.delete_api_policy, NAME),
            (writer.delete_api, NAME),
            (writer.delete_policy_fragment, NAME),
            *((writer.delete_backend, f"{NAME}-{name}") for name in MEMBERS),
            (writer.delete_api_policy, ECHO),
            (writer.delete_api, ECHO),
            (writer.delete_named_value, KEY),
        ]
        left: list[str] = []
        for attempt in range(REMOVAL_ATTEMPTS):
            if attempt:
                await asyncio.sleep(15)
            problems = []
            for delete, name in deletes:
                try:
                    await delete(name)
                except DomainError as error:
                    problems.append(f"Removal problem with {name}: {error.message}")
            left = await self.existing()
            if not left:
                return []
        print("\n".join(problems), file=sys.stderr)
        return left


class Proof:
    def __init__(
        self, http: httpx.AsyncClient, origin: str, subscription_key: str, key: str
    ) -> None:
        self.http, self.origin, self.key = http, origin, key
        self.subscription_key = subscription_key
        # In each call's query, so the gateway's log says which calls reached the echo API.
        self.marker = f"proof{secrets.token_hex(6)}"
        self.large_at: datetime | None = None

    async def pool(self, body: str, label: str = "sent") -> httpx.Response:
        return await self.http.post(
            f"{self.origin}/{NAME}{PATH}",
            params={"proof": f"{self.marker}{label}"},
            content=body.encode(),
            headers={
                "Ocp-Apim-Subscription-Key": self.subscription_key,
                "Content-Type": "application/json",
            },
        )

    async def echo(self, name: str, body: str, key: str | None = None) -> httpx.Response:
        return await self.http.post(
            f"{self.origin}/{ECHO}/{name}{PATH}",
            content=body.encode(),
            headers={"x-api-key": key or self.key, "Content-Type": "application/json"},
        )

    @staticmethod
    async def until(
        expected: Callable[[httpx.Response], bool], call: Callable[[], Any]
    ) -> httpx.Response | None:
        """Repeat a call while the gateway picks up a change. None if it never answers as asked."""

        deadline = time.monotonic() + SETTLE_SECONDS
        while time.monotonic() < deadline:
            reply: httpx.Response = await call()
            if expected(reply):
                return reply
            await asyncio.sleep(10)
        return None

    async def echo_is_exact(self) -> None:
        """The control for every other step: the echo API itself changes nothing."""

        body = f"{{{REST}}}"
        ready = await self.until(
            lambda reply: reply.status_code == 200, lambda: self.echo("a", body)
        )
        require(ready is not None, "The echo API never answered. Nothing was measured.")
        assert ready is not None
        require(ready.content == body.encode(), "The echo API itself changed the body.")
        require((await self.echo("busy", body)).status_code == 429, "The busy member isn't busy.")
        require((await self.echo("a", body, "wrong")).status_code == 401, "The echo API is open.")

    async def answered(self, body: str, expected: str, label: str = "sent") -> None:
        reply = await self.pool(body, label)
        require(reply.status_code == 200, f"A call got {reply.status_code}.")
        require(
            reply.content == expected.encode(),
            f"What arrived isn't what was sent. It has {len(reply.content)} bytes, "
            f"and {len(expected.encode())} were expected.",
        )

    async def old_policy_changes_the_message(self) -> str:
        body = f'{{"model":"proof-renamed",{REST}}}'
        reply = await self.until(lambda reply: reply.status_code == 200, lambda: self.pool(body))
        require(reply is not None, "The pool never answered. The gateway may not reach itself.")
        assert reply is not None
        arrived = reply.json()
        require(arrived["model"] == "member-a", "The member got another model name.")
        content = arrived["messages"][0]["content"]
        require(content == CHANGED_TIME, f"The message arrived as {content}.")
        return f"A message that was only {SENT_TIME} arrived as {CHANGED_TIME}."

    async def new_policy_is_running(self) -> str:
        """Its loops ran if a call came through it with nothing but the model changed."""

        body, expected = (f'{{"model":"{name}",{REST}}}' for name in ("proof-renamed", "member-a"))
        ready = await self.until(
            lambda reply: reply.content == expected.encode(), lambda: self.pool(body)
        )
        require(ready is not None, "No call came through the new policy as expected.")
        return "Its for and while loops ran, and a call came through it."

    async def nothing_else_changes(self) -> str:
        expected = f'{{"model":"member-a",{REST}}}'
        await self.answered(f'{{"model":"proof-renamed",{REST}}}', expected, "forwarded")
        # The comma before the last field goes with it, and the spaces around the two stay.
        await self.answered(
            f'{{ {REST} , "model" : "proof-renamed" }}', f'{{"model":"member-a", {REST} }}'
        )
        return (
            "The same message, 1.10, 1.0, escapes and unusual spacing arrived as sent, with the "
            "model first and last in the body."
        )

    async def a_retry_starts_from_the_callers_body(self) -> str:
        await self.answered(f'{{"model":"proof-retried",{REST}}}', f'{{"model":"member-b",{REST}}}')
        return "After a 429, the second member got its own model and the same text."

    async def us_processing_stays_with_its_member(self) -> str:
        await self.answered(
            f'{{"model":"proof-us-only","inference_geo":"global",{REST}}}',
            f'{{"model":"member-a","inference_geo":"us",{REST}}}',
        )
        for own in ('"inference_geo" : "global",', ""):
            await self.answered(
                f'{{"model":"proof-us-first",{own}{REST}}}', f'{{"model":"member-b",{own}{REST}}}'
            )
        return (
            "A member that requires US processing got inference_geo us. After it answered 429, "
            "the next member got the caller's own inference_geo, or none."
        )

    async def a_doubled_model_is_refused(self) -> str:
        names = (RENAMED.public_name, RETRIED.public_name)
        for first, second in (names, names[::-1]):
            reply = await self.pool(f'{{"model":"{first}","model":"{second}",{REST}}}', "refused")
            require(reply.status_code == 400, f"A doubled model got {reply.status_code}.")
            require(reply.json() == json.loads(AMBIGUOUS_REQUEST_BODY), "Another error came back.")
        return "A body that named model twice was refused, in either order."

    async def a_large_body_arrives(self) -> str:
        image = '{"type":"image","source":{"type":"base64","media_type":"image/png","data":"'
        rest = (
            '"max_tokens":5,"messages":[{"role":"user","content":['
            + image
            + "A" * LARGE_BYTES
            + '"}}]}]'
        )
        self.large_at, started = datetime.now(UTC), time.monotonic()
        await self.answered(
            f'{{"model":"proof-renamed",{rest}}}', f'{{"model":"member-a",{rest}}}', "large"
        )
        took = time.monotonic() - started
        return f"{LARGE_BYTES // 2**20} MB arrived as sent. The call took {took:.1f} s end to end."


REFUSED_QUERY = """ApiManagementGatewayLogs
| where TimeGenerated >= datetime({started}) and Url contains "{marker}"
| summarize forwarded = countif(Url contains "{marker}forwarded" and ApiId contains "echo"),
    refused = countif(Url contains "{marker}refused" and ApiId !contains "echo"),
    reached = countif(Url contains "{marker}refused" and ApiId contains "echo")
| project ready = iff(forwarded > 0 and refused >= 2, 1, 0), reached"""
LARGE_QUERY = """ApiManagementGatewayLogs
| where TimeGenerated >= datetime({started})
| where Url contains "{marker}large" and ApiId !contains "echo"
| project total = tolong(TotalTime), own = tolong(TotalTime - BackendTime - ClientTime)
| take 1"""


class NotMeasured(DomainError):
    """Azure didn't have the record a step needs, so the step shows nothing either way."""


async def log_is_readable(
    http: httpx.AsyncClient, credential: AzureCliCredential, resource: str
) -> bool:
    """Whether both log queries run, so a mistake in one shows before anything is written."""

    token = await credential.get_token("https://api.loganalytics.io/.default")
    for query in (REFUSED_QUERY, LARGE_QUERY):
        response = await http.post(
            f"https://api.loganalytics.io/v1{resource}/query",
            json={"query": query.format(started=datetime.now(UTC).isoformat(), marker="none")},
            headers={"Authorization": f"Bearer {token.token}"},
        )
        if response.status_code != 200:
            return False
    return True


async def refused_calls_stopped(log: GatewayLog, proof: Proof, started: datetime) -> str:
    query = REFUSED_QUERY.format(started=started.isoformat(), marker=proof.marker)
    found, _, reached = await log.until(query, lambda ready, _reached: ready > 0)
    if not found:
        raise NotMeasured("The gateway's log never showed the refused and the forwarded calls.")
    require(reached == 0, f"{reached} refused calls reached the backend.")
    return "The gateway's log shows the refused calls, and none at the backend."


async def large_call_times(log: GatewayLog, proof: Proof, started: datetime) -> str:
    query = LARGE_QUERY.format(started=started.isoformat(), marker=proof.marker)
    found, total, own = await log.until(query, lambda total, _own: total > 0)
    if not found:
        raise NotMeasured("The gateway's log never showed the large call.")
    return (
        f"The gateway spent {total} ms on it, {own} ms of that on its own work and not on "
        "sending or receiving."
    )


async def gateway_load(arm: ArmClient, resource: str, at: datetime) -> str:
    """The gateway's highest memory use, or its capacity figure, around the large call."""

    # Azure Monitor has a minute's figures a few minutes after it.
    await asyncio.sleep(max(0.0, (at + timedelta(minutes=5) - datetime.now(UTC)).total_seconds()))
    window = f"{(at - timedelta(minutes=10)).isoformat()}/{(at + timedelta(minutes=5)).isoformat()}"
    for metric in ("MemoryPercent_Gateway", "Capacity"):
        try:
            answer = await arm.get(
                f"{resource}/providers/Microsoft.Insights/metrics",
                params={
                    "api-version": "2023-10-01",
                    "metricnames": metric,
                    "timespan": window.replace("+00:00", "Z"),
                    "interval": "PT1M",
                    "aggregation": "Maximum",
                },
            )
        except DomainError:
            continue
        points = [
            (datetime.fromisoformat(point["timeStamp"]), float(point["maximum"]))
            for item in (answer or {}).get("value") or []
            for series in item.get("timeseries") or []
            for point in series.get("data") or []
            if point.get("maximum") is not None
        ]
        minute = at.replace(second=0, microsecond=0)
        before = [value for when, value in points if when < minute]
        during = [value for when, value in points if when >= minute]
        if before and during:
            return (
                f"{metric} was at most {max(before):.0f}% in the ten minutes before, and "
                f"{max(during):.0f}% during the call and the minutes after."
            )
    raise NotMeasured("The gateway reported neither its memory nor its capacity for that time.")


async def run(args: argparse.Namespace) -> int:
    resource = ApimResourceId.parse(args.gateway)
    report, started = Report(), datetime.now(UTC)
    left: list[str] = []
    async with (
        HeldCredential() as credential,
        ArmClient(credential) as arm,
        httpx.AsyncClient(timeout=180) as http,
    ):
        fixture = Fixture(arm, resource)
        if args.cleanup:
            left = await fixture.remove()
            print(f"Still there: {', '.join(left)}" if left else "Nothing of it is left.")
            return 1 if left else 0
        service = await fixture.client.get_service() or {}
        properties = service.get("properties") or {}
        origin = str(properties.get("gatewayUrl") or "").rstrip("/")
        require(origin.startswith("https://"), "The gateway's address couldn't be read.")
        sku = (service.get("sku") or {}).get("name")
        await fixture.require_untouched_gateway()
        if not args.run:
            readable = await log_is_readable(http, credential, resource.canonical)
            print("The gateway's log can be read." if readable else "Its log can't be read.")
            print(
                f"Ready. Tier {sku}, virtual network {properties.get('virtualNetworkType')}. The "
                "gateway has none of this script's resources. Nothing was changed."
            )
            return 0
        key, proof = secrets.token_urlsafe(32), None
        before = await fixture.inventory()
        step = report.step
        try:
            await fixture.create(origin, key)
            reader = ApimCredentialClient(arm, resource)
            subscription = (await reader.read_key(NAME, NAME, "primary")).get_secret_value()
            proof = Proof(http, origin, subscription, key)
            await proof.echo_is_exact()
            await step(OLD, "Before the change", proof.old_policy_changes_the_message)
            require(report.result(OLD) != "notRun", "The pool couldn't be called.")
            await step(ACCEPTED, "Saved", lambda: fixture.use(policies()))
            require(report.result(ACCEPTED) == "confirmed", "The new policy isn't on the gateway.")
            await step(ACCEPTED, "Runs", proof.new_policy_is_running)
            await step(FIXED, "Nothing else changes", proof.nothing_else_changes)
            await step(RETRY, "Own model", proof.a_retry_starts_from_the_callers_body)
            await step(RETRY, "US processing", proof.us_processing_stays_with_its_member)
            await step(REFUSED, "Answered 400", proof.a_doubled_model_is_refused)
            await step(LARGE, "Arrives", proof.a_large_body_arrives)
        except (ProofFailed, DomainError, httpx.HTTPError) as error:
            print(f"Stopped: {error}", file=sys.stderr)
        finally:
            left = await fixture.remove()
            print(
                f"Still on the gateway: {', '.join(left)}"
                if left
                else "Everything it wrote is gone.",
                flush=True,
            )
        try:
            others = compared(before, await fixture.inventory())
        except DomainError as error:
            others = f"items that couldn't be compared: {type(error).__name__}"
        print(f"Afterward the gateway held {others}.", flush=True)
        # The log and the metrics outlive what they describe, so they're read after the removal.
        if proof is not None and proof.large_at is not None:
            log, sent, large_at = (
                GatewayLog(http, credential, resource.canonical),
                proof,
                (proof.large_at),
            )
            await step(
                REFUSED, "Never forwarded", lambda: refused_calls_stopped(log, sent, started)
            )
            await step(LARGE, "Time", lambda: large_call_times(log, sent, started))
            await step(LARGE, "Load", lambda: gateway_load(arm, resource.canonical, large_at))
    results = {check: report.result(check) for check in CHECKS}
    if args.report:
        write_report(
            Path(args.report),
            {
                "startedAt": started.isoformat(timespec="seconds"),
                "gatewaySku": sku,
                "checks": results,
                "steps": report.steps,
                "removed": not left,
                "otherItemsUnchanged": others.startswith("the same"),
            },
        )
    print(json.dumps(results))
    return 0 if not left and set(results.values()) == {"confirmed"} else 1


def parse(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--gateway", required=True, help="API Management resource ID")
    parser.add_argument("--report", help="Write the results to this JSON file")
    action = parser.add_mutually_exclusive_group()
    action.add_argument(
        "--run", action="store_true", help="Write to the gateway. Without it, only read"
    )
    action.add_argument(
        "--cleanup", action="store_true", help="Only remove what a run that was cut off left"
    )
    return parser.parse_args(argv)


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(run(parse())))
    except ProofFailed as error:
        sys.exit(str(error))
