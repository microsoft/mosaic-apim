"""Measure on a real API Management gateway what a pool's checks of a body cost.

``--compare names`` sends a 10 MB image through today's policy without its check for a repeated
name, then with it, then without it again, so a gateway that got slower or faster meanwhile shows.

``--compare sizes`` sends bodies of several sizes through the policy MOSAIC wrote before pull
request 274, which had no check of the body, and through today's. On 23 December 2026 a gateway
answered 400 to a valid 10 MB request, and nothing said why. If a check stops partway, the
gateway's log says where and why, and that's kept too.

Both keep every answer, and the gateway's load in the minutes of each policy. Both end with a pool
that has one deployment for each model, exactly as MOSAIC writes it, and call each model once it
works. API Management refused such a pool before pull request 295.

It uses the temporary items of ``verify_pool_body.py``, named for this run, and removes them. That
script's ``--cleanup`` removes what a run that was cut off left behind. No model is called. Without
``--run`` it only reads.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import secrets
import statistics
import sys
import time
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from mosaic_api.domain import ApimResourceId
from mosaic_api.errors import DomainError
from mosaic_api.integrations.apim.client import ArmClient
from mosaic_api.integrations.apim.credentials import ApimCredentialClient
from mosaic_api.integrations.body_fields import UNFINISHED_TRACE_PREFIX

try:
    from scripts import verify_pool_body as proof
    from scripts.proof_guard import GatewayBusy, RunGuard
except ModuleNotFoundError:  # Run as a file, the scripts folder itself is on the path.
    import verify_pool_body as proof  # type: ignore[no-redef]
    from proof_guard import GatewayBusy, RunGuard  # type: ignore[no-redef]

KB = 1024
IMAGE_SIZES = (256 * KB, 1024 * KB, 2048 * KB, 4096 * KB, 10_240 * KB)
CODE_SIZE = 4096 * KB
LOG_WAIT_SECONDS, LOG_PAUSE_SECONDS = 20 * 60, 30
POLICY_HEADER = "x-mosaic-proof-policy"
BEFORE, WITHOUT, TODAY = "before 274", "no names check", "today"
OTHER_POLICY = "Another policy answered this call."
UNNAMED_POLICY = "Nothing says which policy answered this call."
# The policies in turn, and how often each body is sent. One call says nothing about how steady the
# times are.
COMPARISONS = {
    "names": ((WITHOUT, 5), (TODAY, 5), (WITHOUT, 5)),
    "sizes": ((BEFORE, 1), (TODAY, 5)),
}
IDLE = "no calls"
# Azure Monitor has a minute's figures a few minutes after it.
LOAD_DELAY = timedelta(minutes=5)
# The models of a pool with one deployment for each. The last one's is always too busy.
ONE_EACH = (("proof-one-a", "a"), ("proof-one-b", "b"))
ONE_BUSY = ("proof-one-busy", "busy")
ONE_CHECK = "oneDeploymentEach"

# Neither belongs in what a person reads or a report keeps.
_PRIVATE = (
    (re.compile(r"[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}"), "<id>"),
    (re.compile(r"https?://[^\s\"']+"), "<address>"),
)


def named(written: tuple[str, str], label: str) -> tuple[str, str]:
    """The same policy, whose answers say which one it is, so none is measured as another.

    A refusal skips ``outbound``, and an error goes to ``on-error``, so each says it as well.
    """

    def says(parent: ET.Element, at: int) -> None:
        header = ET.Element("set-header", {"name": POLICY_HEADER, "exists-action": "override"})
        ET.SubElement(header, "value").text = label
        parent.insert(at, header)

    fragment, api_policy = (ET.fromstring(part) for part in written)
    for refusal in (*fragment.iter("return-response"), *api_policy.iter("return-response")):
        # API Management wants the status first.
        says(refusal, 1)
    for name in ("outbound", "on-error"):
        section = api_policy.find(name)
        assert section is not None
        says(section, len(section))
    return ET.tostring(fragment, encoding="unicode"), ET.tostring(api_policy, encoding="unicode")


def policies(names: proof.Names) -> dict[str, tuple[str, str]]:
    fragment, api_policy = proof.policies(names)
    return {
        BEFORE: named(proof.old_policies(names), BEFORE),
        WITHOUT: named((proof.without_the_names_check(fragment), api_policy), WITHOUT),
        TODAY: named((fragment, api_policy), TODAY),
    }


def one_deployment_each(names: proof.Names) -> tuple[str, str]:
    """A pool that never has a second attempt, as MOSAIC publishes it."""

    chosen = [
        proof.route(model, proof.member(names, name)) for model, name in (*ONE_EACH, ONE_BUSY)
    ]
    policy = proof.pool_policy(names, chosen)
    return policy.fragment_xml, policy.api_policy_xml


def image_rest(size: int) -> str:
    """A request after its model, with an image of this size in it: one long string."""

    image = {"type": "base64", "media_type": "image/png", "data": "A" * size}
    message = {"role": "user", "content": [{"type": "image", "source": image}]}
    return json.dumps({"max_tokens": 5, "messages": [message]})[1:]


def code_rest(size: int) -> str:
    """The same, with source code of this size as JSON writes it: quotes and escapes all over."""

    line = 'if (name == "a\\b") {\n\treturn "it\'s here";\n}\n'
    text = line * (size // (len(json.dumps(line)) - 2))
    return json.dumps({"max_tokens": 5, "messages": [{"role": "user", "content": text}]})[1:]


@dataclass
class Measured:
    policy: str
    body: str
    status: int
    arrived: bool
    seconds: float
    # The policy that the answer names.
    answered_by: str = ""
    answer: str = ""
    gateway_ms: int | None = None
    own_ms: int | None = None
    stopped: str = ""


@dataclass
class Turn:
    """The whole minutes in which one policy was measured, and the calls made in them."""

    policy: str
    begun: datetime
    ended: datetime
    calls: list[Measured]
    # The highest of its minutes, once Azure has them.
    load: float | None = None

    @property
    def minutes(self) -> int:
        return round((self.ended - self.begun).total_seconds() / 60)

    def own_ms(self) -> dict[str, float]:
        """The middle of the gateway's own times for each body."""

        times: dict[str, list[int]] = {}
        for call in self.calls:
            if call.own_ms is not None:
                times.setdefault(call.body, []).append(call.own_ms)
        return {body: statistics.median(found) for body, found in times.items()}

    def report(self) -> dict[str, Any]:
        return {
            "policy": self.policy,
            "minutes": self.minutes,
            "loadPercent": self.load,
            "middleOwnMs": self.own_ms(),
        }


async def next_minute() -> datetime:
    """Wait for a minute to start. Azure has the load by the minute, so a turn needs whole ones."""

    now = datetime.now(UTC)
    start = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
    await asyncio.sleep((start - now).total_seconds())
    return start


def told(text: str) -> str:
    for pattern, instead in _PRIVATE:
        text = pattern.sub(instead, text)
    return text[:400]


def same(policy: str, arrived: bytes, expected: str) -> bool:
    if policy != BEFORE:
        return arrived == expected.encode()
    # It wrote the body back its own way, so only what the JSON says can be compared.
    try:
        return bool(json.loads(arrived) == json.loads(expected))
    except ValueError:
        return False


class Measurement:
    def __init__(self, calls: proof.Proof) -> None:
        self.calls = calls
        # Every call to the pool in order, because that's how the gateway's log is matched to them.
        self.made: list[Measured] = []

    async def send(self, policy: str, label: str, rest: str) -> Measured:
        started = time.monotonic()
        sent = '{"model":"proof-renamed",' + rest
        expected = '{"model":"member-a",' + rest
        result = Measured(policy, label, 0, False, 0.0)
        self.made.append(result)
        try:
            reply = await self.calls.pool(sent)
        except httpx.HTTPError as error:
            result.seconds = round(time.monotonic() - started, 1)
            result.answer = f"No answer: {type(error).__name__}"
            return result
        result.seconds = round(time.monotonic() - started, 1)
        result.status = reply.status_code
        result.answered_by = reply.headers.get(POLICY_HEADER, "")
        if result.answered_by != policy:
            # Part of the gateway can still run the last policy after another part has changed, and
            # the gateway itself can refuse a call before any policy runs.
            result.answer = OTHER_POLICY if result.answered_by else UNNAMED_POLICY
            if reply.status_code != 200:
                result.answer += f" {told(reply.text)}"
        elif reply.status_code != 200:
            result.answer = told(reply.text)
        else:
            result.arrived = same(policy, reply.content, expected)
            if not result.arrived:
                result.answer = f"Something else arrived, of {len(reply.content)} bytes."
        return result

    async def settle(self, policy: str) -> bool:
        """Wait until the gateway answers with this policy."""

        deadline = time.monotonic() + proof.SETTLE_SECONDS
        while time.monotonic() < deadline:
            if (await self.send(policy, "settling", image_rest(10))).arrived:
                return True
            await asyncio.sleep(10)
        return False

    async def measure(self, policy: str, times: int, compare: str) -> None:
        """Each size in turn. Once an image doesn't arrive, a larger one isn't sent."""

        for size in IMAGE_SIZES if compare == "sizes" else IMAGE_SIZES[-1:]:
            if not await self.several(policy, times, f"image, {size // KB} KB", image_rest(size)):
                break
        if compare == "sizes":
            await self.several(policy, times, f"code, {CODE_SIZE // KB} KB", code_rest(CODE_SIZE))

    async def several(self, policy: str, times: int, label: str, rest: str) -> bool:
        """Send one body as often as its policy is measured, and say whether every one arrived."""

        arrived = True
        for _ in range(times):
            result = await self.send(policy, label, rest)
            show(result)
            arrived = arrived and result.arrived
        return arrived


async def one_deployment_works(fixture: proof.Fixture, calls: proof.Proof) -> str:
    """Save such a pool and call each model. None of them is in a policy measured before."""

    await fixture.use(one_deployment_each(fixture.names), ONE_CHECK)

    async def arrives(model: str, name: str) -> None:
        expected = f'{{"model":"member-{name}",{proof.REST}}}'.encode()
        reply = await calls.until(
            lambda reply: reply.content == expected,
            lambda: calls.pool(f'{{"model":"{model}",{proof.REST}}}'),
        )
        proof.require(reply is not None, "A call didn't arrive as it should.")

    for model, name in ONE_EACH:
        await arrives(model, name)
    busy = await calls.pool(f'{{"model":"{ONE_BUSY[0]}",{proof.REST}}}')
    proof.require(busy.status_code == 429, f"The busy one's caller got {busy.status_code}.")
    return (
        "API Management saved the pool. A call to each of two models arrived as sent, except for "
        "the model the pool sets. The caller of a model whose one deployment is busy got its 429."
    )


def show(result: Measured) -> None:
    print(
        f"{result.policy:14}  {result.body:15}  {result.status}  "
        f"{'arrived' if result.arrived else 'did not arrive'}  {result.seconds} s  {result.answer}",
        flush=True,
    )


LOG_QUERY = f"""ApiManagementGatewayLogs
| where TimeGenerated >= datetime({{started}}) and ApiId == "{{api}}"
| order by TimeGenerated asc
| project TimeGenerated, CorrelationId, code = toint(ResponseCode), total = tolong(TotalTime),
    own = tolong(TotalTime - BackendTime - ClientTime),
    stopped = extract(@"{UNFINISHED_TRACE_PREFIX} ([^""\\\\]*)", 1, tostring(TraceRecords))"""


def add_gateway_times(made: list[Measured], rows: list[list[Any]], answers: list[int]) -> bool:
    """Put the gateway's own times beside the calls, if the log holds exactly those calls.

    ``answers`` has the status of every call to the pool: the measured ones, and then those that
    only check a policy. Calls from before the first answer may be in the log or not, so they
    aren't compared and get no times (``proof.settled``). A call without an answer never matches.
    """

    codes = [row[2] for row in rows]
    early, late = proof.settled(answers), proof.settled(codes)
    if not proof.told_apart(rows) or 0 in answers or codes[late:] != answers[early:]:
        return False
    for result, (_, _, _, total, own, stopped) in zip(made[early:], rows[late:], strict=False):
        result.gateway_ms, result.own_ms, result.stopped = total, own, told(stopped)
    return True


async def add_loads(arm: ArmClient, resource: str, turns: list[Turn]) -> str:
    """Each turn's load, and what that is in words. Every one of its minutes has to be there."""

    ready = turns[-1].ended + LOAD_DELAY
    await asyncio.sleep(max(0.0, (ready - datetime.now(UTC)).total_seconds()))
    said, load = await proof.load_by_minute(arm, resource, turns[0].begun, turns[-1].ended)
    for turn in turns:
        found = [value for when, value in load.items() if turn.begun <= when < turn.ended]
        if found and len(found) == turn.minutes:
            turn.load = max(found)
    return said if all(turn.load is not None for turn in turns) else ""


async def run(args: argparse.Namespace) -> int:
    resource, started = ApimResourceId.parse(args.gateway), datetime.now(UTC)
    async with (
        proof.HeldCredential() as credential,
        ArmClient(credential) as arm,
        httpx.AsyncClient(timeout=180) as http,
    ):
        names = proof.Names.new()
        fixture = proof.Fixture(arm, resource, names)
        query = LOG_QUERY.format(started=started.isoformat(), api=names.pool)
        guard = RunGuard(arm, resource, names.run, "measure_body_size")
        service = await fixture.client.get_service() or {}
        origin = str((service.get("properties") or {}).get("gatewayUrl") or "").rstrip("/")
        proof.require(origin.startswith("https://"), "The gateway's address couldn't be read.")
        await guard.require_free()
        await fixture.require_untouched_gateway()
        if not args.run:
            rows = await proof.log_rows(http, credential, resource.canonical, query)
            readable = rows is not None and await fixture.can_log()
            print("The gateway's log can be read." if readable else "Its log can't be read.")
            said, load = await proof.load_by_minute(
                arm, resource.canonical, started - timedelta(hours=1), started
            )
            print(
                f"{said} was {min(load.values()):.1f}% to {max(load.values()):.1f}% in the last "
                "hour."
                if load
                else "Azure has no reading of its load for the last hour."
            )
            print("Ready. The gateway has none of the temporary items. Nothing was changed.")
            return 0
        key, measurement = secrets.token_urlsafe(32), None
        notes: list[str] = []
        turns: list[Turn] = []
        report = proof.Report()
        print(f"This run's items are named {names.pool}.", flush=True)
        await guard.start(fixture.begin)
        try:
            await fixture.create(origin, key)
            await fixture.require_untouched_gateway(written=True)
            reader = ApimCredentialClient(arm, resource)
            subscription = await reader.read_key(names.pool, names.pool, "primary")
            calls = proof.Proof(http, origin, subscription.get_secret_value(), key, names)
            await calls.echo_is_exact()
            measurement = Measurement(calls)
            turns.append(Turn(IDLE, await next_minute(), await next_minute(), []))
            for label, times in COMPARISONS[args.compare]:
                try:
                    await fixture.use(policies(names)[label], label)
                except proof.ProofFailed as error:
                    notes.append(f"{label}: {error}")
                    print(notes[-1], flush=True)
                    continue
                if not await measurement.settle(label):
                    notes.append(f"{label}: the gateway never answered with it.")
                    print(notes[-1], flush=True)
                    continue
                begun, first = await next_minute(), len(measurement.made)
                await measurement.measure(label, times, args.compare)
                turns.append(Turn(label, begun, await next_minute(), measurement.made[first:]))
            await report.step(ONE_CHECK, "Works", lambda: one_deployment_works(fixture, calls))
        except (proof.ProofFailed, DomainError, httpx.HTTPError) as error:
            notes.append(f"Stopped: {told(str(error))}")
            print(notes[-1], file=sys.stderr)
        finally:
            left = await guard.finish(fixture.end, own_names=True)
            print(
                f"Still on the gateway: {', '.join(left)}"
                if left
                else "Everything it wrote is gone.",
                flush=True,
            )
        if guard.lost:
            notes.append(proof.LOST)
            print(notes[-1], file=sys.stderr)
        if "couldn't be compared" in fixture.others:
            notes.append(f"The gateway's other items: {fixture.others}")
        made = measurement.made if measurement else []
        answers = measurement.calls.answers if measurement else []
        if report.result(ONE_CHECK) != "confirmed":
            notes.append("The pool with one deployment for each model wasn't confirmed.")
        if any(call.answered_by != call.policy for call in made if call.body != "settling"):
            notes.append("The policy being measured didn't answer some of its calls.")
        missing = "" if fixture.logged else proof.NOT_LOGGED
        if not missing and 0 in answers:
            missing = proof.UNANSWERED
        matched, deadline = False, time.monotonic() + LOG_WAIT_SECONDS
        while made and not missing and not matched and time.monotonic() < deadline:
            await asyncio.sleep(LOG_PAUSE_SECONDS)
            rows = await proof.log_rows(http, credential, resource.canonical, query)
            matched = add_gateway_times(made, rows or [], answers)
        if made and not matched:
            notes.append(f"The gateway's own times are missing. {missing or proof.NEVER_HELD}")
        measured = ""
        if len(turns) > 1:
            measured = await add_loads(arm, resource.canonical, turns)
            if not measured:
                notes.append("Azure doesn't have the gateway's load for all of those minutes.")
    print("The gateway's own times:" if matched else "There are no times from the gateway's log.")
    for result in made:
        if matched and result.body != "settling":
            print(
                f"{result.policy:14}  {result.body:15}  {result.gateway_ms} ms in all, "
                f"{result.own_ms} ms of it the gateway's own work  {result.stopped}"
            )
    for turn in turns:
        for body, middle in turn.own_ms().items():
            print(f"{turn.policy:14}  {body:15}  {middle:.0f} ms of its own work, in the middle")
    if measured:
        print(f"{measured} was at most:")
        for turn in turns:
            print(f"{turn.policy:14}  {turn.load:.1f}%")
    if args.report:
        proof.write_report(
            Path(args.report),
            {
                "startedAt": started.isoformat(timespec="seconds"),
                "compared": args.compare,
                "calls": [asdict(result) for result in made],
                "load": measured,
                "turns": [turn.report() for turn in turns],
                "steps": report.steps,
                "policies": fixture.accepted,
                "notes": notes,
                "removed": not left,
                "heldTheGateway": not guard.lost,
                "otherListedItemsUnchanged": fixture.unchanged,
            },
        )
    return 0 if fixture.unchanged and not left and not notes else 1


def parse(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--gateway", required=True, help="API Management resource ID")
    parser.add_argument("--report", help="Write the measurements to this JSON file")
    parser.add_argument(
        "--compare",
        choices=sorted(COMPARISONS),
        default="names",
        help="What to measure: the check for a repeated name, or several sizes",
    )
    parser.add_argument(
        "--run", action="store_true", help="Write to the gateway. Without it, only read"
    )
    return parser.parse_args(argv)


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(run(parse())))
    except (proof.ProofFailed, GatewayBusy) as error:
        sys.exit(f"Stopped: {error}")
