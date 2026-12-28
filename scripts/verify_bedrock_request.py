"""Prove the standalone Bedrock request check on a real API Management gateway.

MOSAIC's policy refuses a Messages request outside the reviewed contract, and now also records
whether the call could have used prompt caching. To do both from one read of the body, the check was
written another way. This puts the check from before and today's on the gateway side by side, sends
the same requests to both, and compares the answers. Then it reads what the gateway logged. See
"The standalone Bedrock request check" in docs/verification.md.

Both are MOSAIC's own policies, in front of an API on the same gateway that answers with the body it
received. So no model runs, AWS is never called, and nothing is billed for tokens. The requests are
the ones the offline tests send (``bedrock_requests.py``).

Every item has this run's own name, ``mosaic-proof-bedrock-`` and eight characters, and only one
proof run can hold the gateway at a time (``proof_guard.py``). Without ``--run`` it only reads.
``--cleanup`` with those eight characters removes what a run that was cut off left behind. The
report holds results only: no key, no address and no resource ID.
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
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from mosaic_api.budgets import NONE_BLOCKED
from mosaic_api.domain import (
    ApimResourceId,
    ApiShape,
    EntitlementEnforcement,
    EntitlementSubject,
    ModelAccessGrant,
    ModelAccessSettings,
    ModelAccessSnapshot,
    ModelProvider,
    Publication,
    RequestEnforcement,
)
from mosaic_api.errors import DomainError
from mosaic_api.integrations.access_policy import render_governed_policy
from mosaic_api.integrations.apim import ApimClient, ApimWriter
from mosaic_api.integrations.apim.client import APIM_API_VERSION, ArmClient
from mosaic_api.integrations.apim.credentials import ApimCredentialClient
from mosaic_api.integrations.apim.diagnostics import AZURE_MONITOR, api_diagnostic_payload
from mosaic_api.integrations.apim.model_apis import operations_for
from mosaic_api.integrations.bedrock import MESSAGES_PATH, STANDALONE_MODEL
from mosaic_api.integrations.bedrock_govcloud import standalone_contract
from mosaic_api.integrations.bedrock_request import (
    MAY_CACHE,
    NEVER_CACHES,
    REQUEST_VARIABLE,
    request_refused,
)
from mosaic_api.integrations.loganalytics.kql import _CACHE_FREE, QueryWindow, calls_query
from mosaic_api.services.budget_gate import GATE_NAMED_VALUES

try:
    from scripts.bedrock_requests import ACCEPTED, COMPARED, REFUSED, Request, body_of_size
    from scripts.proof_guard import MARKER, GatewayBusy, RunGuard, new_run, run_id
    from scripts.verify_compatible_chat import (
        NotMeasured,
        ProofFailed,
        Report,
        require,
        write_report,
    )
    from scripts.verify_pool_body import HeldCredential, compared, log_rows
except ModuleNotFoundError:  # Run as a file, the scripts folder itself is on the path.
    from bedrock_requests import (  # type: ignore[no-redef]
        ACCEPTED,
        COMPARED,
        REFUSED,
        Request,
        body_of_size,
    )
    from proof_guard import (  # type: ignore[no-redef]
        MARKER,
        GatewayBusy,
        RunGuard,
        new_run,
        run_id,
    )
    from verify_compatible_chat import (  # type: ignore[no-redef]
        NotMeasured,
        ProofFailed,
        Report,
        require,
        write_report,
    )
    from verify_pool_body import HeldCredential, compared, log_rows  # type: ignore[no-redef]

PREFIX = "mosaic-proof-bedrock"
# The check from before this change, and today's. The first never records anything.
BEFORE, NOW = FORMS = ("before", "now")
SAME, EVIDENCE, UNTOUCHED, LARGE, QUERY = CHECKS = (
    "sameAnswers",
    "cacheEvidence",
    "forwardedUnchanged",
    "largeBody",
    "usageQuery",
)
# What each check needs. One that a run never got to can't count as passed.
STEPS = {
    SAME: ("Saved", "Expected answers", "Odd bodies", "Never forwarded"),
    EVIDENCE: ("Logged", "Recorded"),
    UNTOUCHED: ("Arrives as sent",),
    LARGE: ("Arrives", "Recorded", "Time"),
    QUERY: ("The rollup's query", "Its rule"),
}
SIZES = (256 * 1024, 1024 * 1024, 10 * 1024 * 1024)
# Each size goes to each form this many times, and the middle time counts.
REPEATS = 3
# A header the gateway logs, so a call's own record can be found. The echo API ignores it.
CASE_HEADER = "x-mosaic-proof-case"
AT_ONCE = 4
SETTLE_SECONDS, REMOVAL_ATTEMPTS = 180, 4
LOG_WAIT_SECONDS, LOG_PAUSE_SECONDS = 20 * 60, 20
SHORT = "Not every large call was sent and let through."
LOST = (
    "This run can't show that it held the gateway all along, so another run may have used it at "
    "the same time."
)


@dataclass(frozen=True)
class Names:
    """What one run calls everything it writes. No other run uses the same names."""

    run: str

    @property
    def base(self) -> str:
        return f"{PREFIX}-{self.run}"

    @property
    def echo(self) -> str:
        return f"{self.base}-echo"

    @property
    def key(self) -> str:
        return f"{self.base}-key"

    def form(self, form: str) -> str:
        return f"{self.base}-{form}"

    def owns(self, name: str) -> bool:
        return name == self.base or name.startswith(f"{self.base}-")


# -- the two policies -----------------------------------------------------------------------------


def publication(names: Names, form: str) -> Publication:
    name = names.form(form)
    return Publication(
        id=name,
        tenant_id="proof",
        gateway_id="proof",
        model_endpoint_id="proof",
        deployment_name=STANDALONE_MODEL,
        provider=ModelProvider.AWS_BEDROCK,
        api_shape=ApiShape.ANTHROPIC_MESSAGES,
        shape_version="1.0",
        display_name="MOSAIC Bedrock request proof",
        api_name=name,
        api_path=name,
        backend_name=names.echo,
        backend_key_name=names.key,
        fragment_name=name,
        product_name=name,
        # The publication's own key, which a grant can't use. This run never makes it.
        subscription_name=f"{name}-unused",
    )


def snapshot(names: Names, form: str) -> ModelAccessSnapshot:
    """One grant with a key. It limits calls and not tokens, which not every tier can count."""

    return ModelAccessSnapshot(
        version=1,
        settings=ModelAccessSettings(keys_enabled=True, entra_enabled=False),
        grants=[
            ModelAccessGrant(
                entitlement_id=names.form(form),
                subject=EntitlementSubject(kind="user", id=names.form(form)),
                object_id="00000001-0000-0000-0000-000000000000",
                display_name="Proof",
                enabled=True,
                intent_digest="proof",
                subscription_name=names.form(form),
                cost_center_id="proof",
                cost_center_code="PROOF",
                enforcement=EntitlementEnforcement(
                    requests=RequestEnforcement(
                        counter_key_expression="@(context.Subscription.Id)",
                        calls=10_000,
                        renewal_period_seconds=60,
                    )
                ),
            )
        ],
    )


def policies(names: Names, form: str) -> tuple[str, str]:
    """MOSAIC's own fragment and API policy, with an empty budget list for each shared one."""

    policy = render_governed_policy(publication(names, form), snapshot(names, form))
    fragment = policy.fragment_xml
    for name in GATE_NAMED_VALUES:
        fragment = fragment.replace("{{" + name + "}}", NONE_BLOCKED)
    return (fragment if form == NOW else before(fragment)), policy.api_policy_xml


def before(fragment_xml: str) -> str:
    """The same fragment with the request check as it was before this change.

    The check goes back into the condition of its refusal, in the form an Azure Government gateway
    still gets, and the trace loses its record. Everything else is today's. So it isn't what MOSAIC
    v0.3.0 wrote: that had no check for repeated names, and it deleted ``Host``, which API
    Management refuses to save.
    """

    root = ET.fromstring(fragment_xml)
    [step] = root.findall(f"set-variable[@name='{REQUEST_VARIABLE}']")
    root.remove(step)
    [refusal] = [
        when for when in root.iter("when") if REQUEST_VARIABLE in when.attrib["condition"]
    ]
    refusal.set("condition", request_refused(standalone_contract(STANDALONE_MODEL)))
    [trace] = [item for item in root.iter("trace") if "mosaic-attribution" in _message(item)]
    recorded = f' + " p=" + (string)context.Variables["{REQUEST_VARIABLE}"]'
    message = trace.find("message")
    assert message is not None and _message(trace).count(recorded) == 1
    message.text = _message(trace).replace(recorded, "")
    [metadata] = [
        item for item in trace.findall("metadata") if REQUEST_VARIABLE in item.attrib["value"]
    ]
    trace.remove(metadata)
    return ET.tostring(root, encoding="unicode")


def _message(trace: ET.Element) -> str:
    return trace.findtext("message") or ""


def echo_policy(names: Names) -> str:
    """Answers with the body it received. It needs the run's key, so nobody else can use it."""

    policies = ET.Element("policies")
    inbound = ET.SubElement(policies, "inbound")
    key = f'context.Request.Headers.GetValueOrDefault("x-api-key", "") != "{{{{{names.key}}}}}"'
    when = ET.SubElement(ET.SubElement(inbound, "choose"), "when", {"condition": f"@({key})"})
    refused = ET.SubElement(when, "return-response")
    ET.SubElement(refused, "set-status", {"code": "401", "reason": "Unauthorized"})
    echoed = ET.SubElement(inbound, "return-response")
    ET.SubElement(echoed, "set-status", {"code": "200", "reason": "OK"})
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


# -- what a run writes ----------------------------------------------------------------------------


class Fixture:
    """The echo API and the two standalone Bedrock APIs a run writes, and their removal."""

    def __init__(self, arm: ArmClient, resource: ApimResourceId, names: Names) -> None:
        self.arm, self.resource, self.names = arm, resource, names
        self.client, self.writer = ApimClient(arm, resource), ApimWriter(arm, resource)
        # What else was on the gateway, whether it stayed the same, and that in words.
        self.before: dict[str, str] = {}
        self.unchanged, self.others = False, "not compared"

    async def inventory(self) -> dict[str, str]:
        """The gateway's top-level items, each with a digest of how Azure lists it."""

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
            ("API", names.echo, client.get_api),
            ("backend", names.echo, client.get_backend),
            ("named value", names.key, client.get_named_value),
            *(("API", names.form(form), client.get_api) for form in FORMS),
            *(
                ("policy fragment", names.form(form), client.get_policy_fragment_resource)
                for form in FORMS
            ),
            *(("subscription", names.form(form), client.get_subscription) for form in FORMS),
        ):
            if await read(name) is not None:
                found.add(f"{kind} {name}")
        return sorted(found)

    async def require_untouched_gateway(self) -> None:
        """Stop if another run's items are there, which one that was cut off can leave."""

        found = [
            item for item in sorted(await self.inventory())
            if item.split(" ")[-1].startswith(PREFIX)
        ]
        require(
            not found,
            f"Another run's items are on this gateway: {', '.join(found)}. Nothing was changed. If "
            "that run is over, remove them with --cleanup and the eight characters after "
            f"{PREFIX}-.",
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

    async def can_log(self) -> bool:
        """Whether the gateway has the logger that this run's evidence is read from."""

        try:
            return await self.client.get_logger(AZURE_MONITOR) is not None
        except DomainError:
            return False

    async def save(self, origin: str, key: str) -> str:
        """Everything the run needs. A refusal of either policy is a result, not an accident."""

        try:
            await self.create(origin, key)
            return await self.create_form(NOW)
        except (DomainError, httpx.HTTPError) as error:
            # The reason can name the resource, so it's for the person here, not the report.
            print(f"What the run needs couldn't be written: {error}", file=sys.stderr)
            raise

    async def create(self, origin: str, key: str) -> None:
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
            url_template=MESSAGES_PATH,
            description="Temporary",
        )
        await writer.put_verified_backend(
            names.echo, url=f"{origin}/{names.echo}", title="MOSAIC Bedrock request proof"
        )
        await self.create_form(BEFORE)

    async def create_form(self, form: str) -> str:
        writer, published = self.writer, publication(self.names, form)
        name = published.api_name
        await writer.put_api(
            name,
            display_name=name,
            path=name,
            subscription_required=True,
            description="Temporary. Removed when the proof ends.",
            use_default_subscription_key_names=True,
        )
        # What MOSAIC sets on every API it publishes, and the one header that tells calls apart.
        diagnostic = api_diagnostic_payload(
            writer.resource_id(f"loggers/{AZURE_MONITOR}"), llm=False
        )
        diagnostic["properties"]["frontend"]["request"]["headers"] = [CASE_HEADER]
        await writer.put_api_diagnostic(name, diagnostic)
        await self.use(form, policies(self.names, form))
        for operation in operations_for(published):
            await writer.put_api_operation(
                name,
                operation.name,
                display_name=operation.display_name,
                method=operation.method,
                url_template=operation.url_template,
                description=operation.description,
            )
        await writer.put_api_subscription(name, display_name=name, api_name=name, state="active")
        return "API Management saved the fragment and the API policy, before and now."

    async def use(self, form: str, written: tuple[str, str]) -> None:
        """Put a policy on an API. One API Management won't save is a failed check."""

        name, (fragment, api_policy) = self.names.form(form), written
        try:
            await self.writer.put_policy_fragment(name, fragment, description="Temporary proof")
            await self.writer.put_api_policy(name, api_policy)
        except DomainError as error:
            details = error.details or {}
            if details.get("statusCode") == 400 or details.get("code") == "ValidationError":
                # Its reason can name the resource, so it's for the person here, not the report.
                print(f"API Management's reason: {error.message}", file=sys.stderr)
                said = "the policy from before" if form == BEFORE else "today's policy"
                raise ProofFailed(f"API Management refused to save {said}.") from None
            raise

    async def remove(self) -> list[str]:
        """Delete callers' way in first, then what it used. Returns whatever is still there."""

        writer, names = self.writer, self.names
        forms = [names.form(form) for form in FORMS]
        deletes: list[tuple[Callable[[str], Awaitable[Any]], str]] = [
            (delete, name)
            for delete in (
                writer.delete_subscription,
                writer.delete_api_policy,
                writer.delete_api,
                writer.delete_policy_fragment,
            )
            for name in forms
        ]
        deletes += [
            (writer.delete_backend, names.echo),
            (writer.delete_api_policy, names.echo),
            (writer.delete_api, names.echo),
            (writer.delete_named_value, names.key),
        ]
        left: list[str] = []
        problems: list[str] = []
        for attempt in range(REMOVAL_ATTEMPTS):
            if attempt:
                # API Management can hold on to an item for a moment after what named it is gone.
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


# -- the calls ------------------------------------------------------------------------------------


@dataclass
class Sent:
    """One request to one form, and how it was answered. ``case`` is its number in the log."""

    case: int
    form: str
    label: str
    request: Request
    status: int = 0
    answer: bytes = b""


# The gateway's own time is the first without the other two. The log can lack any of them.
TIMES = ("TotalTime", "BackendTime", "ClientTime")


@dataclass(frozen=True)
class Logged:
    code: int
    reached: bool
    times: tuple[int | None, ...]
    recorded: str

    @property
    def own_ms(self) -> int | None:
        total, backend, client = self.times
        if total is None or backend is None or client is None:
            return None
        return total - backend - client

    @property
    def missing(self) -> str:
        named = zip(TIMES, self.times, strict=True)
        return " and ".join(name for name, value in named if value is None)


@dataclass
class Proof:
    http: httpx.AsyncClient
    origin: str
    names: Names
    # Each form's own key, and the key only the echo API takes.
    keys: Mapping[str, str]
    echo_key: str
    sent: list[Sent] = field(default_factory=list)

    async def _post(self, form: str, request: Request, **numbered: str) -> httpx.Response:
        return await self.http.post(
            f"{self.origin}/{self.names.form(form)}{MESSAGES_PATH}",
            content=request.body.encode(),
            headers={
                "Ocp-Apim-Subscription-Key": self.keys[form],
                "Content-Type": "application/json",
                **numbered,
                **request.headers,
            },
        )

    async def send(self, form: str, label: str, request: Request) -> Sent:
        call = Sent(len(self.sent) + 1, form, label, request)
        self.sent.append(call)
        reply = await self._post(form, request, **{CASE_HEADER: str(call.case)})
        call.status, call.answer = reply.status_code, reply.content
        return call

    async def both(self, requests: Iterable[tuple[str, Request]]) -> list[tuple[Sent, Sent]]:
        """Each request to both forms, a few at a time."""

        room = asyncio.Semaphore(AT_ONCE)

        async def pair(label: str, request: Request) -> tuple[Sent, Sent]:
            async with room:
                return (
                    await self.send(BEFORE, label, request),
                    await self.send(NOW, label, request),
                )

        try:
            async with asyncio.TaskGroup() as group:
                made = [group.create_task(pair(label, request)) for label, request in requests]
        except* httpx.HTTPError as lost:
            # The rest were stopped with it. The report names one, as for a call made alone.
            raise lost.exceptions[0] from None
        return [task.result() for task in made]

    def of(self, form: str, labels: Iterable[str]) -> list[Sent]:
        wanted = set(labels)
        return [call for call in self.sent if call.form == form and call.label in wanted]

    async def ready(self) -> None:
        """Wait for both forms to answer, and check the echo API changes nothing itself.

        These calls have no number. The gateway may not log one it answers before it has the API.
        """

        request = ACCEPTED["ordinary"]
        deadline = time.monotonic() + SETTLE_SECONDS
        waiting = list(FORMS)
        while waiting and time.monotonic() < deadline:
            if (await self._post(waiting[0], request)).status_code == 200:
                waiting.pop(0)
            else:
                await asyncio.sleep(5)
        require(not waiting, "The gateway never answered. It may not reach itself.")
        url = f"{self.origin}/{self.names.echo}{MESSAGES_PATH}"
        body = request.body.encode()
        direct = await self.http.post(url, content=body, headers={"x-api-key": self.echo_key})
        require(direct.content == body, "The echo API itself changed the body.")
        closed = await self.http.post(url, content=body, headers={"x-api-key": "wrong"})
        require(closed.status_code == 401, "The echo API is open.")

    async def the_same_requests_get_the_same_answers(self) -> str:
        pairs = await self.both([*ACCEPTED.items(), *REFUSED.items()])
        for old, new in pairs:
            expected = REFUSED[new.label].answer if new.label in REFUSED else 200
            require(old.status == expected, f"Before: {old.label!r} got {old.status}.")
            require(new.status == expected, f"Now: {new.label!r} got {new.status}.")
            require(old.answer == new.answer, f"{new.label!r} was answered another way.")
        return (
            f"{len(ACCEPTED)} requests were accepted and {len(REFUSED)} refused by both, each with "
            "the expected answer."
        )

    async def odd_bodies_are_read_as_before(self) -> str:
        """Each is reported as before and now, and has to be what the tests expect."""

        pairs = await self.both(COMPARED.items())
        said = "; ".join(
            f"{new.label}: {old.status} before, {new.status} now"
            + ("" if new.status == new.request.answer else f" (expected {new.request.answer})")
            for old, new in pairs
        )
        require(
            all((old.status, old.answer) == (new.status, new.answer) for old, new in pairs),
            f"Some got another answer than before. {said}.",
        )
        # Two wrong answers can be alike, for one if the check for repeated names did nothing.
        require(
            all(new.status == new.request.answer for _, new in pairs),
            f"Some got an answer that isn't the expected one. {said}.",
        )
        return f"Each got the expected answer, the same as before. {said}."

    async def bodies_arrive_as_sent(self) -> str:
        # Not the odd ones: the echo API reads a body too, and may change one of those itself.
        # A call without a status was never answered, and one that wasn't sent isn't here at all.
        calls = [call for form in FORMS for call in self.of(form, ACCEPTED) if call.status]
        for call in calls:
            require(call.status == 200, f"{call.form}: {call.label!r} wasn't let through.")
            require(
                call.answer == call.request.body.encode(),
                f"{call.label!r} didn't arrive as it was sent.",
            )
        if len(calls) != len(FORMS) * len(ACCEPTED):
            raise NotMeasured("Not every accepted request was sent and answered.")
        return f"All {len(calls)} accepted bodies arrived character for character."

    async def large_bodies_arrive(self) -> str:
        """One at a time, so one call's time isn't another's."""

        for size in SIZES:
            for repeat in range(REPEATS):
                # Half of them ask for caching, in the last field of the body.
                request = body_of_size(size, may_cache=repeat % 2 == 1)
                for form in FORMS:
                    call = await self.send(form, f"{size} bytes", request)
                    require(call.status == 200, f"{form}: {call.label} got {call.status}.")
                    require(call.answer == request.body.encode(), f"{call.label} didn't arrive.")
                    call.answer = b""
        sizes = ", ".join(_size(size) for size in SIZES)
        return f"Bodies of {sizes} arrived as sent through both."


def _size(size: int) -> str:
    return f"{size // 2**20} MB" if size >= 2**20 else f"{size // 1024} KB"


# -- what the gateway logged ----------------------------------------------------------------------

CALLS_QUERY = """ApiManagementGatewayLogs
| where TimeGenerated >= datetime({started}) and ApiId in ({apis})
| extend found = toint(extract(@"{header}\\W+([0-9]+)", 1, tostring(RequestHeaders)))
| where isnotnull(found)
| extend trace = extract(@"mosaic-attribution ([^""\\\\]*)", 1, tostring(TraceRecords))
| project found, CorrelationId, code = toint(ResponseCode),
    reached = isnotnull(BackendResponseCode),
    total = tolong(TotalTime), backend = tolong(BackendTime), client = tolong(ClientTime),
    recorded = extract(@"(?:^| )p=([^ ]*)", 1, trace)"""
# MOSAIC's own rule for a call known to have used no cache, run on made-up calls: the workspace
# gives the right answer or it doesn't, without a model that reports its tokens.
RULE_QUERY = (
    """datatable(n: int, v: string, attribution: string, promptTokens: long,
    completionTokens: long)[
    1, "1", "v=1 g=a p=0", 10, 5,
    2, "1", "v=1 g=a p=0 t=team:x", 20, 7,
    3, "1", "v=1 g=a p=1", 100, 100,
    4, "1", "v=1 g=a", 100, 100,
    5, "2", "v=2 g=a p=0", 100, 100,
    6, "1", "v=1 g=a p=0", long(null), long(null),
    7, "1", "v=1 g=a p=0", 100, long(null),
    8, "1", "v=1 g=a p=0", 0, 100]
"""
    + _CACHE_FREE
    + """| summarize countif(cacheFree), sumif(promptTokens, cacheFree),
    sumif(completionTokens, cacheFree)"""
)
RULE_ANSWER = [2, 30, 12]


@dataclass
class CallLog:
    """The gateway's own record of each call this run made, found by its number."""

    query: Callable[[str], Awaitable[list[list[Any]] | None]]
    names: Names
    started: datetime
    held: dict[int, Logged] = field(default_factory=dict)

    def _calls(self) -> str:
        return CALLS_QUERY.format(
            started=self.started.isoformat(),
            apis=", ".join(f'"{self.names.form(form)}"' for form in FORMS),
            header=CASE_HEADER,
        )

    async def wait(self, sent: list[Sent]) -> str:
        """Until the log has every call, once each, as the caller saw it answered."""

        if any(call.status == 0 for call in sent):
            raise NotMeasured("A call got no answer, so the log can't be matched to the calls.")
        deadline = time.monotonic() + LOG_WAIT_SECONDS
        while True:
            rows = await self.query(self._calls())
            if rows is not None:
                # Azure can store a record twice, so one call is one ID and not one row.
                found = {
                    int(case): Logged(code, bool(reached), tuple(times), str(recorded or ""))
                    for case, _, code, reached, *times, recorded in rows
                }
                calls = {(case, correlation) for case, correlation, *_ in rows}
                if len(calls) == len(found) and found.keys() == {call.case for call in sent}:
                    self.held = found
                    break
            if time.monotonic() >= deadline:
                raise NotMeasured("The gateway's log never held exactly the calls this run made.")
            await asyncio.sleep(LOG_PAUSE_SECONDS)
        for call in sent:
            require(
                self.held[call.case].code == call.status,
                f"{call.label!r} is logged with {self.held[call.case].code}.",
            )
        return f"The gateway's log has all {len(sent)} calls, each with the status the caller got."


async def refused_calls_never_left(log: CallLog, proof: Proof) -> str:
    for form in FORMS:
        for call in proof.of(form, REFUSED):
            require(not log.held[call.case].reached, f"{form}: {call.label!r} reached the backend.")
        for call in proof.of(form, ACCEPTED):
            require(log.held[call.case].reached, f"{form}: {call.label!r} never left.")
    return f"None of the {len(REFUSED)} refused requests reached the backend, before or now."


async def each_call_is_recorded(log: CallLog, proof: Proof) -> str:
    """Each call's record against its own request, the odd and the large ones included."""

    asked = []
    for call in proof.sent:
        silent = call.form == BEFORE or call.status != 200
        expected = "" if silent else MAY_CACHE if call.request.may_cache else NEVER_CACHES
        recorded = log.held[call.case].recorded
        require(
            recorded == expected,
            f"{call.form}: {call.label!r} is recorded as {recorded or 'nothing'!r}, not "
            f"{expected or 'nothing'!r}.",
        )
        if not silent:
            asked.append(call.request.may_cache)
    return (
        f"All {len(asked)} calls that today's check let through are recorded as their requests "
        f"should be, {sum(asked)} as 1 and {len(asked) - sum(asked)} as 0. A refused call and the "
        "check from before record nothing."
    )


def _large_calls() -> int:
    return len(SIZES) * len(FORMS) * REPEATS


def _let_through(proof: Proof) -> list[Sent]:
    """The large calls that got a 200. One that didn't has no record, and its time says nothing."""

    large = [f"{size} bytes" for size in SIZES]
    return [call for form in FORMS for call in proof.of(form, large) if call.status == 200]


async def large_calls_are_recorded(log: CallLog, proof: Proof) -> str:
    calls = _let_through(proof)
    for call in calls:
        if call.form == BEFORE:
            continue
        expected = MAY_CACHE if call.request.may_cache else NEVER_CACHES
        recorded = log.held[call.case].recorded
        require(recorded == expected, f"{call.label} is recorded as {recorded or 'nothing'!r}.")
    if len(calls) != _large_calls():
        raise NotMeasured(SHORT)
    return "Each large body is recorded correctly, with what asks for caching at its end."


async def large_call_times(log: CallLog, proof: Proof, lost: bool) -> str:
    if lost:
        # Another run may have slowed these. What the calls were answered is still this run's own.
        raise NotMeasured(LOST)
    calls = _let_through(proof)
    untimed, middles = [], []
    for size in SIZES:
        middle = []
        for form in FORMS:
            times = []
            mine = [call for call in calls if (call.form, call.label) == (form, f"{size} bytes")]
            for number, call in enumerate(mine, 1):
                logged = log.held[call.case]
                if logged.own_ms is None:
                    untimed.append(f"{_size(size)}, call {number}, {form}: {logged.missing}")
                else:
                    times.append(logged.own_ms)
            if len(times) == REPEATS:
                middle.append(f"{sorted(times)[REPEATS // 2] / 1000:.2f} s {form}")
        middles.append(f"{_size(size)}: {', '.join(middle)}")
    if untimed:
        # Which call, and which of the log's columns, because nothing else shows why.
        raise NotMeasured(
            f"The log has no time for {len(untimed)} of the {len(calls)} large calls. "
            f"{'; '.join(untimed)}."
        )
    if len(calls) != _large_calls():
        raise NotMeasured(SHORT)
    return f"The gateway's own work, middle of {REPEATS}. {'; '.join(middles)}."


async def the_rule_is_right(log: CallLog) -> str:
    rows = await log.query(RULE_QUERY)
    if rows is None:
        raise NotMeasured("The workspace didn't answer the query.")
    require([list(row) for row in rows] == [RULE_ANSWER], f"It answered {rows}.")
    return "On eight made-up calls, it counted the two that used no cache, and their tokens."


async def mosaics_query_runs(log: CallLog, proof: Proof) -> str:
    """The query the rollup job sends, over the hours of this run."""

    first = log.started.replace(minute=0, second=0, microsecond=0)
    last = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    api = proof.names.form(NOW)
    query = calls_query(QueryWindow(first, last), [api])
    columns = "ok, cacheFreeRequests, cacheFreePromptTokens, cacheFreeCompletionTokens"
    rows = await log.query(f"{query}| project {columns}")
    if rows is None:
        raise NotMeasured("The workspace didn't answer the query.")
    # And the one that showed the gateway was ready.
    made = 1 + sum(call.form == NOW and call.status == 200 for call in proof.sent)
    counted = sum(int(row[0] or 0) for row in rows)
    require(counted == made, f"It counted {counted} of {made} calls.")
    known = [sum(int(row[column] or 0) for row in rows) for column in (1, 2, 3)]
    require(
        known == [0, 0, 0],
        f"The echo API reports no tokens, but it found {known[0]} calls that used no cache, with "
        f"{known[1]} prompt and {known[2]} completion tokens.",
    )
    return (
        f"It counted all {made} calls, and none as known to have used no cache, because the echo "
        "API reports no tokens."
    )


# -- the run --------------------------------------------------------------------------------------


async def run(args: argparse.Namespace) -> int:
    resource = ApimResourceId.parse(args.gateway)
    report, started = Report(), datetime.now(UTC)
    left: list[str] = []
    async with (
        HeldCredential() as credential,
        ArmClient(credential) as arm,
        httpx.AsyncClient(timeout=180) as http,
    ):
        names = Names(args.cleanup or new_run())
        fixture = Fixture(arm, resource, names)
        guard = RunGuard(arm, resource, names.run, "verify_bedrock_request")
        if args.cleanup:
            await guard.take_over()
            print(f"Removing everything named {names.base}, if there is any.")
            left = await guard.finish(fixture.remove, own_names=True)
            print(f"Still there: {', '.join(left)}" if left else "Nothing of it is left.")
            if guard.lost:
                print(LOST)
            return 1 if left or guard.lost else 0

        async def query(text: str) -> list[list[Any]] | None:
            return await log_rows(http, credential, resource.canonical, text)

        log = CallLog(query, names, started)
        service = await fixture.client.get_service() or {}
        properties = service.get("properties") or {}
        origin = str(properties.get("gatewayUrl") or "").rstrip("/")
        require(origin.startswith("https://"), "The gateway's address couldn't be read.")
        sku = (service.get("sku") or {}).get("name")
        await guard.require_free()
        await fixture.require_untouched_gateway()
        # What a call recorded is only ever in the log, so a run without it would show too little.
        require(await fixture.can_log(), "The gateway has no Azure Monitor logger to log with.")
        require(await query(log._calls()) is not None, "The gateway's log can't be read.")
        if not args.run:
            print(
                f"Ready. Tier {sku}, virtual network {properties.get('virtualNetworkType')}. The "
                "gateway has none of this script's resources, and its log can be read. Nothing was "
                "changed."
            )
            return 0
        key, proof, complete = secrets.token_urlsafe(32), None, False
        print(f"This run's items are named {names.base}.", flush=True)
        await guard.start(fixture.begin)
        step = report.step
        try:
            await step(SAME, "Saved", lambda: fixture.save(origin, key))
            require(
                report.result(SAME) == "confirmed", "The policies aren't both on the gateway."
            )
            reader = ApimCredentialClient(arm, resource)
            keys = {
                form: (
                    await reader.read_key(names.form(form), names.form(form), "primary")
                ).get_secret_value()
                for form in FORMS
            }
            proof = Proof(http, origin, names, keys, key)
            await proof.ready()
            await step(SAME, "Expected answers", proof.the_same_requests_get_the_same_answers)
            await step(SAME, "Odd bodies", proof.odd_bodies_are_read_as_before)
            await step(UNTOUCHED, "Arrives as sent", proof.bodies_arrive_as_sent)
            await step(LARGE, "Arrives", proof.large_bodies_arrive)
            complete = True
        except (ProofFailed, DomainError, httpx.HTTPError) as error:
            print(f"Stopped: {error}", file=sys.stderr)
        finally:
            left = await guard.finish(fixture.end, own_names=True)
            gone = "Everything it wrote is gone."
            print(f"Still on the gateway: {', '.join(left)}" if left else gone, flush=True)
        if guard.lost:
            print(LOST, file=sys.stderr)
        # The log outlives what it describes, and has this run's own calls by name.
        if proof is not None and complete:
            made = proof
            await step(EVIDENCE, "Logged", lambda: log.wait(made.sent))
            if log.held:
                await step(SAME, "Never forwarded", lambda: refused_calls_never_left(log, made))
                await step(EVIDENCE, "Recorded", lambda: each_call_is_recorded(log, made))
                await step(LARGE, "Recorded", lambda: large_calls_are_recorded(log, made))
                await step(LARGE, "Time", lambda: large_call_times(log, made, guard.lost))
                await step(QUERY, "The rollup's query", lambda: mosaics_query_runs(log, made))
            await step(QUERY, "Its rule", lambda: the_rule_is_right(log))
    taken = {(step["check"], step["step"]) for step in report.steps}
    for check, labels in STEPS.items():
        for label in labels:
            if (check, label) not in taken:
                report.add(check, label, "notRun", "The run didn't get this far.")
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
    return 0 if passed and complete and fixture.unchanged and not left and not guard.lost else 1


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
        type=run_id,
        metavar="RUN",
        help=f"Only remove what the run {PREFIX}-RUN left when it was cut off",
    )
    return parser.parse_args(argv)


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(run(parse())))
    except (ProofFailed, GatewayBusy) as error:
        sys.exit(str(error))
