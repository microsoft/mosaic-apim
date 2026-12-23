"""Prove on a real API Management gateway that a pool sends a caller's body as it was sent.

A pool can set ``model`` in a request, and US-only processing sets ``inference_geo``. This writes a
small pool with MOSAIC's own policy renderer and writer, calls it, compares what arrived with what
was sent, and removes everything it wrote. The pool's members are an API on the same gateway that
answers with the body it received, so no model runs and nothing outside the gateway is called. See
"Pools and US-only models that set a field" in docs/verification.md.

Each run gives its resources a name of its own, ``mosaic-proof-body-`` and eight characters, so two
runs can't write over or remove each other's. It refuses to start while another run's are there, or
while another proof run holds the gateway (``proof_guard.py``).
Without ``--run`` it only reads, and ``--cleanup`` with those eight characters removes what a run
that was cut off left behind. The report holds results only: no key, no address and no resource ID.

Before and after, it compares the gateway's APIs, backends, policy fragments, named values,
subscriptions and products as Azure lists them. It doesn't read what is inside an API or a product,
such as its operations or its policy.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import secrets
import sys
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from azure.core.credentials import AccessToken
from azure.core.exceptions import AzureError
from azure.identity.aio import AzureCliCredential
from mosaic_api.domain import ApimResourceId, ApiShape
from mosaic_api.errors import DomainError
from mosaic_api.integrations.anthropic import AnthropicTarget
from mosaic_api.integrations.apim import ApimClient, ApimWriter
from mosaic_api.integrations.apim.client import APIM_API_VERSION, ArmClient
from mosaic_api.integrations.apim.credentials import ApimCredentialClient
from mosaic_api.integrations.apim.diagnostics import AZURE_MONITOR, api_diagnostic_payload
from mosaic_api.integrations.body_fields import SCAN_VARIABLE
from mosaic_api.integrations.policy import PublicationPolicy
from mosaic_api.integrations.pool_policy import (
    BODY_VARIABLE,
    REPEATED_NAMES_BODY,
    PoolRoute,
    PoolTarget,
    pool_operations,
    render_pool_policy,
)
from mosaic_api.model_pools import BreakerPreset

try:
    from scripts.proof_guard import MARKER, GatewayBusy, RunGuard
    from scripts.verify_compatible_chat import (
        NotMeasured,
        ProofFailed,
        Report,
        require,
        write_report,
    )
except ModuleNotFoundError:  # Run as a file, the scripts folder itself is on the path.
    from proof_guard import MARKER, GatewayBusy, RunGuard  # type: ignore[no-redef]
    from verify_compatible_chat import (  # type: ignore[no-redef]
        NotMeasured,
        ProofFailed,
        Report,
        require,
        write_report,
    )

PREFIX = "mosaic-proof-body"
_RUN_ITEM = re.compile(rf"{PREFIX}-[0-9a-f]{{8}}(-|$)")
# The pool's members: two that answer with the body they got, and one that is always too busy.
MEMBERS = ("a", "b", "busy")
SHAPE = ApiShape.ANTHROPIC_MESSAGES
PATH = "/anthropic/v1/messages"
SETTLE_SECONDS = 180
LOST = (
    "This run can't show that it held the gateway all along, so another run may have used it at "
    "the same time."
)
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
# The two models a refused body names.
RENAMED, RETRIED = "proof-renamed", "proof-retried"


@dataclass(frozen=True)
class Names:
    """What one run calls everything it writes. No other run uses the same names."""

    run: str

    @classmethod
    def new(cls) -> Names:
        return cls(secrets.token_hex(4))

    @property
    def pool(self) -> str:
        return f"{PREFIX}-{self.run}"

    @property
    def echo(self) -> str:
        return f"{self.pool}-echo"

    @property
    def key(self) -> str:
        return f"{self.pool}-key"

    def backend(self, member: str) -> str:
        return f"{self.pool}-{member}"

    def owns(self, name: str) -> bool:
        return name == self.pool or name.startswith(f"{self.pool}-")


def route(model: str, *targets: PoolTarget) -> PoolRoute:
    return PoolRoute(model, model, targets, len(targets))


def routes(names: Names) -> list[PoolRoute]:
    """The first two were possible before pull request 274. The others need US processing."""

    def member(name: str, *, us: bool = False) -> PoolTarget:
        return PoolTarget(
            names.backend(name),
            f"member-{name}",
            key_named_value=names.key,
            anthropic=_US if us else None,
        )

    return [
        route(RENAMED, member("a")),
        # The first member always answers 429, so an answer can only come from the second attempt.
        route(RETRIED, member("busy"), member("b")),
        route("proof-us-first", member("busy", us=True), member("b")),
        route("proof-us-only", member("a", us=True)),
    ]


def pool_policy(names: Names, chosen: list[PoolRoute]) -> PublicationPolicy:
    return render_pool_policy(
        pool_id=names.pool,
        fragment_name=names.pool,
        shape=SHAPE,
        routes=chosen,
        preset=BreakerPreset.THROTTLING,
        safeguard=None,
    )


def policies(names: Names) -> tuple[str, str]:
    policy = pool_policy(names, routes(names))
    return policy.fragment_xml, policy.api_policy_xml


def old_policies(names: Names) -> tuple[str, str]:
    """The policy MOSAIC wrote for the first two of these models before pull request 274.

    It had no check of the body, and each attempt read the body as JSON and wrote it back. The
    second model is there because it can be retried. MOSAIC puts everything in the backend section
    inside that retry, and API Management takes only one policy there.
    """

    chosen = routes(names)[:2]
    policy = pool_policy(names, chosen)
    root = ET.fromstring(policy.api_policy_xml)
    inbound = root.find("inbound")
    assert inbound is not None
    for step in list(inbound):
        if step.tag not in {"base", "include-fragment"}:
            inbound.remove(step)
    bodies = [step for step in root.iter("set-body") if BODY_VARIABLE in (step.text or "")]
    targets = [target for route in chosen for target in route.targets]
    for body, target in zip(bodies, targets, strict=True):
        name = json.dumps(target.deployment_name)
        assert f'{target.deployment_name}\\"' in (body.text or "")
        body.text = (
            "@{ var body = context.Request.Body.As<JObject>(preserveContent: true); "
            f'body["model"] = {name}; return body.ToString(); }}'
        )
    ET.indent(root)
    fragment = ET.fromstring(policy.fragment_xml)
    # The check for a repeated name came later still.
    for step in list(fragment):
        if SCAN_VARIABLE in ET.tostring(step, encoding="unicode"):
            fragment.remove(step)
    return ET.tostring(fragment, encoding="unicode"), ET.tostring(root, encoding="unicode")


def echo_policy(names: Names) -> str:
    """Answers with the body it received, or 429 for the busy member. It needs the run's key."""

    policies = ET.Element("policies")
    inbound = ET.SubElement(policies, "inbound")

    def answer(parent: ET.Element, code: int, reason: str) -> ET.Element:
        response = ET.SubElement(parent, "return-response")
        ET.SubElement(response, "set-status", {"code": str(code), "reason": reason})
        return response

    choose = ET.SubElement(inbound, "choose")
    key = f'context.Request.Headers.GetValueOrDefault("x-api-key", "") != "{{{{{names.key}}}}}"'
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


def compared(before: dict[str, str], after: dict[str, str]) -> tuple[bool, str]:
    """Whether the gateway's other items are as they were, and that in words."""

    changes = {
        "added": sorted(after.keys() - before.keys()),
        "removed": sorted(before.keys() - after.keys()),
        "changed": sorted(
            name for name in before.keys() & after.keys() if before[name] != after[name]
        ),
    }
    found = [f"{kind}: {', '.join(names)}" for kind, names in changes.items() if names]
    if found:
        return False, "; ".join(found)
    return True, f"the same {len(before)} items as before, and none had changed"


class Fixture:
    """The echo API and the one pool a run writes, and their removal."""

    def __init__(self, arm: ArmClient, resource: ApimResourceId, names: Names) -> None:
        self.arm, self.resource, self.names = arm, resource, names
        self.client, self.writer = ApimClient(arm, resource), ApimWriter(arm, resource)
        # Whether the gateway's log gets this run's calls.
        self.logged = False
        # What else was on the gateway, whether it stayed the same, and that in words.
        self.before: dict[str, str] = {}
        self.unchanged, self.others = False, "not compared"

    async def inventory(self) -> dict[str, str]:
        """The gateway's top-level items, each with a digest of how Azure lists it.

        An incomplete list is an error here, because it could hide a change or another run.
        The marker that a proof run holds isn't in it, because it comes and goes with the run.
        """

        return {
            f"{kind} {item.get('name')}": hashlib.sha256(
                json.dumps(item, sort_keys=True).encode()
            ).hexdigest()
            for kind, segment in (
                ("API", "apis"),
                ("backend", "backends"),
                ("policy fragment", "policyFragments"),
                ("named value", "namedValues"),
                ("subscription", "subscriptions"),
                ("product", "products"),
            )
            for item in await self.arm.list(
                f"{self.resource.canonical}/{segment}",
                params={"api-version": APIM_API_VERSION},
                require_complete=True,
            )
            if (segment, item.get("name")) != ("namedValues", MARKER)
        }

    async def existing(self) -> list[str]:
        """Everything this run wrote that is still on the gateway."""

        client, names = self.client, self.names
        found = {item for item in await self.inventory() if names.owns(item.split(" ")[-1])}
        # Asked for by name as well, in case a list hasn't caught up with a change.
        for kind, name, read in (
            ("API", names.pool, client.get_api),
            ("API", names.echo, client.get_api),
            *(("backend", names.backend(name), client.get_backend) for name in MEMBERS),
            ("policy fragment", names.pool, client.get_policy_fragment_resource),
            ("named value", names.key, client.get_named_value),
            ("subscription", names.pool, client.get_subscription),
        ):
            if await read(name) is not None:
                found.add(f"{kind} {name}")
        return sorted(found)

    async def can_log(self) -> bool:
        """Whether the gateway has the logger that a diagnostic on this run's API needs."""

        try:
            return await self.client.get_logger(AZURE_MONITOR) is not None
        except DomainError:
            return False

    async def require_untouched_gateway(self, *, written: bool = False) -> None:
        """Stop if another run's items are on the gateway.

        This isn't what keeps two runs apart: the marker does that (``proof_guard``). This finds
        what a run that was cut off left, and a run of an earlier version, which took no marker.
        It's asked again once this run has ``written``, and could still miss a run of an earlier
        version that writes later. Until then, items with its own name are another run's too, and
        it would replace and then remove them.
        """

        items = await self.inventory()
        found = sorted(
            item
            for item in items
            if (name := item.split(" ")[-1]).startswith(PREFIX)
            and not (written and self.names.owns(name))
        )
        # Before 23 December 2026 every run used the same names, with no characters of its own.
        unnamed = [item for item in found if not _RUN_ITEM.match(item.split(" ")[-1])]
        named = [item for item in found if item not in unnamed]
        steps = []
        if named:
            steps.append(
                f"If the run that wrote {', '.join(named)} is over, remove them with --cleanup and "
                f"the eight characters after {PREFIX}-."
            )
        if unnamed:
            steps.append(
                f"No run of this version wrote {', '.join(unnamed)}, so --cleanup can't remove "
                "them. If nobody uses them, delete them in the Azure portal: APIs and "
                "subscriptions first, then policy fragments and backends, and named values last."
            )
        require(
            not found,
            "Another run's items are on this gateway. "
            f"{'This run stops here.' if written else 'Nothing was changed.'} {' '.join(steps)}",
        )

    async def begin(self) -> None:
        """Look at the gateway once this run holds it, so no other run can change what it sees."""

        await self.require_untouched_gateway()
        self.before = await self.inventory()

    async def end(self) -> list[str]:
        """Remove this run's items and compare the rest, while it still holds the gateway."""

        left = await self.remove()
        try:
            self.unchanged, self.others = compared(self.before, await self.inventory())
        except DomainError as error:
            self.others = f"items that couldn't be compared: {type(error).__name__}"
        print(f"The gateway's other items, as Azure lists them: {self.others}.", flush=True)
        return left

    async def create(self, origin: str, key: str) -> None:
        """The echo API, and the pool with the policy from before the change."""

        writer, names = self.writer, self.names
        await self.arm.put(
            writer.resource_id(f"namedValues/{names.key}"),
            {"properties": {"displayName": names.key, "value": key, "secret": True}},
            params=writer._params,
            redact=(key,),
        )
        await writer.put_api(
            names.echo,
            display_name=names.echo,
            path=names.echo,
            subscription_required=False,
            description="Temporary. Answers with the body it gets. Removed when the proof ends.",
        )
        # The policy goes on before the operation, so there's never a call it doesn't check.
        await writer.put_api_policy(names.echo, echo_policy(names))
        await writer.put_api_operation(
            names.echo,
            "echo",
            display_name="Echo",
            method="POST",
            url_template="/{member}/*",
            description="Temporary",
            template_parameters=["member"],
        )
        for name in MEMBERS:
            await writer.put_verified_backend(
                names.backend(name), url=f"{origin}/{names.echo}/{name}", title="MOSAIC body proof"
            )
        await writer.put_api(
            names.pool,
            display_name=names.pool,
            path=names.pool,
            subscription_required=True,
            description="Temporary. Removed when the proof ends.",
            use_default_subscription_key_names=True,
        )
        if await self.can_log():
            # Its own setting, because a gateway may log only the APIs that have one. The checks of
            # the body don't need the log, so they go on without it.
            logger = writer.resource_id(f"loggers/{AZURE_MONITOR}")
            payload = api_diagnostic_payload(logger, llm=False)
            try:
                await writer.put_api_diagnostic(names.pool, payload)
                self.logged = True
            except DomainError as error:
                print(f"This run's calls won't be logged: {type(error).__name__}", flush=True)
        await self.use(old_policies(names))
        for operation in pool_operations(SHAPE):
            await writer.put_api_operation(
                names.pool,
                operation.name,
                display_name=operation.display_name,
                method=operation.method,
                url_template=operation.url_template,
                description=operation.description,
            )
        await writer.put_api_subscription(
            names.pool, display_name=names.pool, api_name=names.pool, state="active"
        )

    async def use(self, written: tuple[str, str]) -> str:
        """Put a policy on the pool. One API Management won't save is a failed check."""

        fragment, api_policy = written
        name = self.names.pool
        try:
            await self.writer.put_policy_fragment(name, fragment, description="Temporary proof")
            await self.writer.put_api_policy(name, api_policy)
        except DomainError as error:
            details = error.details or {}
            # It refuses some at once, and others only after it has accepted the write.
            if details.get("statusCode") == 400 or details.get("code") == "ValidationError":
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

        writer, names = self.writer, self.names
        deletes: list[tuple[Callable[[str], Any], str]] = [
            (writer.delete_subscription, names.pool),
            (writer.delete_api_policy, names.pool),
            (writer.delete_api, names.pool),
            (writer.delete_policy_fragment, names.pool),
            *((writer.delete_backend, names.backend(name)) for name in MEMBERS),
            (writer.delete_api_policy, names.echo),
            (writer.delete_api, names.echo),
            (writer.delete_named_value, names.key),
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
            try:
                left = await self.existing()
            except DomainError as error:
                left = [f"whatever Azure couldn't list ({error.message})"]
            if not left:
                return []
        print("\n".join(problems), file=sys.stderr)
        return left


def as_json(reply: httpx.Response, what: str) -> Any:
    """What a reply says as JSON. One that isn't JSON fails the check that needed it."""

    try:
        return reply.json()
    except ValueError:
        raise ProofFailed(f"{what} isn't JSON.") from None


class Proof:
    def __init__(
        self,
        http: httpx.AsyncClient,
        origin: str,
        subscription_key: str,
        key: str,
        names: Names,
    ) -> None:
        self.http, self.origin, self.key, self.names = http, origin, key, names
        self.subscription_key = subscription_key
        self.large_at: datetime | None = None
        # How every call to the pool was answered, in order. The gateway's log keeps no body, so
        # that's how a call's own record is found.
        self.answers: list[int] = []
        self.refused: list[int] = []
        self.large: int | None = None

    async def pool(self, body: str) -> httpx.Response:
        self.answers.append(0)
        reply = await self.http.post(
            f"{self.origin}/{self.names.pool}{PATH}",
            content=body.encode(),
            headers={
                "Ocp-Apim-Subscription-Key": self.subscription_key,
                "Content-Type": "application/json",
            },
        )
        self.answers[-1] = reply.status_code
        return reply

    async def echo(self, name: str, body: str, key: str | None = None) -> httpx.Response:
        return await self.http.post(
            f"{self.origin}/{self.names.echo}/{name}{PATH}",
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

    async def answered(self, body: str, expected: str) -> None:
        reply = await self.pool(body)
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
        arrived = as_json(reply, "What arrived")
        try:
            model, content = arrived["model"], arrived["messages"][0]["content"]
        except (KeyError, IndexError, TypeError):
            raise ProofFailed("What arrived has no model or no message.") from None
        require(model == "member-a", "The member got another model name.")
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
        await self.answered(f'{{"model":"proof-renamed",{REST}}}', expected)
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
        models = (RENAMED, RETRIED)
        for first, second in (models, models[::-1]):
            reply = await self.pool(f'{{"model":"{first}","model":"{second}",{REST}}}')
            self.refused.append(len(self.answers) - 1)
            require(reply.status_code == 400, f"A doubled model got {reply.status_code}.")
            answer = as_json(reply, "The answer to a doubled model")
            require(answer == json.loads(REPEATED_NAMES_BODY), "Another error came back.")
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
        self.large = len(self.answers)
        await self.answered(
            f'{{"model":"proof-renamed",{rest}}}', f'{{"model":"member-a",{rest}}}'
        )
        took = time.monotonic() - started
        return f"{LARGE_BYTES // 2**20} MB arrived as sent. The call took {took:.1f} s end to end."


# One row for each call to the pool, in order.
CALLS_QUERY = """ApiManagementGatewayLogs
| where TimeGenerated >= datetime({started}) and ApiId == "{api}"
| order by TimeGenerated asc
| project TimeGenerated, CorrelationId, code = toint(ResponseCode),
    reached = isnotnull(BackendResponseCode), total = tolong(TotalTime),
    own = tolong(TotalTime - BackendTime - ClientTime)"""
LOG_WAIT_SECONDS, LOG_PAUSE_SECONDS = 20 * 60, 30
# Why the log can say nothing about a run's calls.
NOT_LOGGED = "The gateway has no Azure Monitor logger, or this run couldn't turn on logging."
UNANSWERED = "A call got no answer, so the log's records can't be matched to the calls."
NEVER_HELD = "The gateway's log never held exactly the calls this run made."


@dataclass(frozen=True)
class Logged:
    code: int
    reached: bool
    total_ms: int | None
    own_ms: int | None


async def log_rows(
    http: httpx.AsyncClient, credential: Any, resource: str, query: str
) -> list[list[Any]] | None:
    """A query's rows from the gateway's log, or None if it can't be read or isn't complete."""

    try:
        token = await credential.get_token("https://api.loganalytics.io/.default")
        response = await http.post(
            f"https://api.loganalytics.io/v1{resource}/query",
            json={"query": query},
            headers={"Authorization": f"Bearer {token.token}"},
        )
        answer = response.json() if response.status_code == 200 else None
    except (httpx.HTTPError, AzureError, ValueError):
        return None
    # Azure answers 200 with part of the rows and an error when it couldn't finish the query.
    if not isinstance(answer, dict) or answer.get("error"):
        return None
    return (answer.get("tables") or [{}])[0].get("rows") or []


def told_apart(rows: list[list[Any]]) -> bool:
    """Whether every row is another call's, by the time and the ID that rows start with.

    Calls are matched to their records by order, and records with the same time have none. Azure
    can also store a record twice or lose one, and the ID is what shows that two are one call's.
    """

    return all(
        all(values) and len(set(values)) == len(rows)
        for values in ([row[column] for row in rows] for column in (0, 1))
    )


class CallLog:
    """The gateway's own record of each call to this run's pool."""

    def __init__(
        self,
        http: httpx.AsyncClient,
        credential: AzureCliCredential,
        resource: str,
        api: str,
        started: datetime,
    ) -> None:
        self.http, self.credential, self.resource = http, credential, resource
        self.query = CALLS_QUERY.format(started=started.isoformat(), api=api)
        self.held: list[Logged] | None = None
        # Why no step should wait for the log, once that's known.
        self.missing = ""

    async def read(self) -> list[Logged] | None:
        """The records so far, or None if the log can't be read."""

        rows = await log_rows(self.http, self.credential, self.resource, self.query)
        if rows is None:
            return None
        if not told_apart(rows):
            raise NotMeasured("Two of the log's records can't be told apart.")
        return [Logged(code, bool(reached), total, own) for *_, code, reached, total, own in rows]

    async def of(self, answers: list[int]) -> list[Logged]:
        """Each call's record, once the log holds exactly these calls in this order.

        A call that got no answer may or may not have a record, so then none can be told apart.
        """

        if 0 in answers:
            self.missing = self.missing or UNANSWERED
        if self.held is None and not self.missing:
            self.missing = NEVER_HELD
            deadline = time.monotonic() + LOG_WAIT_SECONDS
            while time.monotonic() < deadline:
                found = await self.read()
                if found is not None and [call.code for call in found] == answers:
                    self.held = found
                    break
                await asyncio.sleep(LOG_PAUSE_SECONDS)
        if self.held is None:
            raise NotMeasured(self.missing)
        return self.held


async def refused_calls_stopped(log: CallLog, proof: Proof) -> str:
    calls = await log.of(proof.answers)
    require(len(proof.refused) == 2, "The two bodies weren't both sent.")
    for number, index in enumerate(proof.refused, 1):
        call = calls[index]
        require(call.code == 400, f"Refused body {number} is logged with {call.code}.")
        require(not call.reached, f"Refused body {number} reached the backend.")
    return "The log's record of each of the two refused bodies shows no backend."


async def large_call_times(log: CallLog, proof: Proof) -> str:
    calls = await log.of(proof.answers)
    assert proof.large is not None
    call = calls[proof.large]
    if call.total_ms is None or call.own_ms is None:
        raise NotMeasured("The log has no time for the large call.")
    return (
        f"The gateway spent {call.total_ms} ms on it, {call.own_ms} ms of that on its own work "
        "and not on sending or receiving."
    )


async def a_whole_minute_since(taken: datetime) -> None:
    """Wait until one whole minute of the gateway's load is this run's, to compare a call with."""

    whole = taken.replace(second=0, microsecond=0) + timedelta(minutes=2)
    await asyncio.sleep(max(0.0, (whole - datetime.now(UTC)).total_seconds()))


async def gateway_load(arm: ArmClient, resource: str, at: datetime, since: datetime) -> str:
    """The gateway's highest memory use, or its capacity figure, around the large call.

    Only from when this run held the gateway, ``since``, so an earlier run's load isn't in it.
    """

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
        before = [value for when, value in points if since <= when < minute]
        during = [value for when, value in points if when >= minute]
        if before and during:
            return (
                f"{metric} was at most {max(before):.0f}% in the minutes before, and "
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
        names = Names(args.cleanup) if args.cleanup else Names.new()
        fixture = Fixture(arm, resource, names)
        # measure_body_size.py has no cleanup of its own. Its items have the same names.
        also = ("measure_body_size",) if args.cleanup else ()
        guard = RunGuard(arm, resource, names.run, "verify_pool_body", also=also)
        if args.cleanup:
            await guard.take_over()
            # The names are known, so a list that can't be read is no reason to leave them there.
            print(f"Removing everything named {names.pool}, if there is any.")
            left = await guard.finish(fixture.remove, own_names=True)
            print(f"Still there: {', '.join(left)}" if left else "Nothing of it is left.")
            if guard.lost:
                print(LOST)
            return 1 if left or guard.lost else 0
        service = await fixture.client.get_service() or {}
        properties = service.get("properties") or {}
        origin = str(properties.get("gatewayUrl") or "").rstrip("/")
        require(origin.startswith("https://"), "The gateway's address couldn't be read.")
        sku = (service.get("sku") or {}).get("name")
        await guard.require_free()
        await fixture.require_untouched_gateway()
        if not args.run:
            log = CallLog(http, credential, resource.canonical, names.pool, started)
            readable = await fixture.can_log() and await log.read() is not None
            print("The gateway's log can be read." if readable else "Its log can't be read.")
            print(
                f"Ready. Tier {sku}, virtual network {properties.get('virtualNetworkType')}. The "
                "gateway has none of this script's resources. Nothing was changed."
            )
            return 0
        key, proof = secrets.token_urlsafe(32), None
        print(f"This run's items are named {names.pool}.", flush=True)
        await guard.start(fixture.begin)
        step = report.step

        async def end() -> list[str]:
            """The gateway is held until its load is read, so no other run's load is in it."""

            left = await fixture.end()
            if proof is None or (at := proof.large_at) is None:
                return left

            async def load() -> str:
                if guard.lost:
                    raise NotMeasured(LOST)
                print("Reading the gateway's load, which can take five minutes.", flush=True)
                said = await gateway_load(arm, resource.canonical, at, guard.taken)
                if not await guard.is_held_after_all():
                    raise NotMeasured(LOST)
                return said

            await step(LARGE, "Load", load)
            return left

        arrived = False
        try:
            await fixture.create(origin, key)
            await fixture.require_untouched_gateway(written=True)
            reader = ApimCredentialClient(arm, resource)
            subscription = (
                await reader.read_key(names.pool, names.pool, "primary")
            ).get_secret_value()
            proof = Proof(http, origin, subscription, key, names)
            await proof.echo_is_exact()
            await step(OLD, "Before the change", proof.old_policy_changes_the_message)
            require(report.result(OLD) != "notRun", "The pool couldn't be called.")
            await step(ACCEPTED, "Saved", lambda: fixture.use(policies(names)))
            require(report.result(ACCEPTED) == "confirmed", "The new policy isn't on the gateway.")
            await step(ACCEPTED, "Runs", proof.new_policy_is_running)
            await step(FIXED, "Nothing else changes", proof.nothing_else_changes)
            await step(RETRY, "Own model", proof.a_retry_starts_from_the_callers_body)
            await step(RETRY, "US processing", proof.us_processing_stays_with_its_member)
            await step(REFUSED, "Answered 400", proof.a_doubled_model_is_refused)
            await a_whole_minute_since(guard.taken)
            await step(LARGE, "Arrives", proof.a_large_body_arrives)
            arrived = report.result(LARGE) == "confirmed"
        except (ProofFailed, DomainError, httpx.HTTPError) as error:
            print(f"Stopped: {error}", file=sys.stderr)
        finally:
            left = await guard.finish(end, own_names=True)
            print(
                f"Still on the gateway: {', '.join(left)}"
                if left
                else "Everything it wrote is gone.",
                flush=True,
            )
        if guard.lost:
            print(LOST, file=sys.stderr)
        # The log outlives what it describes, and has this run's own calls by name.
        if proof is not None and proof.large_at is not None:
            log = CallLog(http, credential, resource.canonical, names.pool, started)
            log.missing = "" if fixture.logged else NOT_LOGGED
            made = proof
            await step(REFUSED, "Never forwarded", lambda: refused_calls_stopped(log, made))
            if arrived:
                await step(LARGE, "Time", lambda: large_call_times(log, made))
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
                "heldTheGateway": not guard.lost,
                # Only what Azure lists: not what is inside an API or a product.
                "otherListedItemsUnchanged": fixture.unchanged,
            },
        )
    print(json.dumps(results))
    passed = set(results.values()) == {"confirmed"}
    return 0 if passed and fixture.unchanged and not left and not guard.lost else 1


def run_name(text: str) -> str:
    """The eight characters of one run's name, so a cleanup can't reach further than that run."""

    if not re.fullmatch(r"[0-9a-f]{8}", text):
        raise argparse.ArgumentTypeError(f"use the eight characters after {PREFIX}-")
    return text


def parse(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--gateway", required=True, help="API Management resource ID")
    parser.add_argument("--report", help="Write the results to this JSON file")
    action = parser.add_mutually_exclusive_group()
    action.add_argument(
        "--run", action="store_true", help="Write to the gateway. Without it, only read"
    )
    action.add_argument(
        "--cleanup",
        type=run_name,
        metavar="RUN",
        help=f"Only remove what the run {PREFIX}-RUN left when it was cut off",
    )
    return parser.parse_args(argv)


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(run(parse())))
    except (ProofFailed, GatewayBusy) as error:
        sys.exit(str(error))
