"""Measure on a real API Management gateway how large a body a pool's check can read.

On 23 December 2026 a gateway answered 400 to a valid 10 MB request, and nothing said why. This
sends bodies of several sizes through three policies and keeps every answer:

- the one MOSAIC wrote before pull request 274, which had no check of the body;
- today's, whose check reads the body a character at a time;
- today's, with a jump over what's inside each string.

In the last two, a check that can't finish says so, and at which step, instead of refusing the body
as if the caller had written it badly. Nothing else in them differs from what MOSAIC publishes.

This only measures. It uses the temporary items of ``verify_pool_body.py`` and removes them, and
that script's ``--cleanup`` removes what a run that was cut off left behind. No model is called.
Without ``--run`` it only reads.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import secrets
import sys
import time
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from mosaic_api.domain import ApimResourceId
from mosaic_api.errors import DomainError
from mosaic_api.integrations.apim.client import ArmClient
from mosaic_api.integrations.apim.credentials import ApimCredentialClient
from mosaic_api.integrations.body_fields import REFUSE

try:
    from scripts import verify_pool_body as proof
except ModuleNotFoundError:  # Run as a file, the scripts folder itself is on the path.
    import verify_pool_body as proof  # type: ignore[no-redef]

KB = 1024
IMAGE_SIZES = (256 * KB, 1024 * KB, 2048 * KB, 4096 * KB, 10_240 * KB)
CODE_SIZE = 4096 * KB
LOG_WAIT_SECONDS, LOG_PAUSE_SECONDS = 20 * 60, 30
POLICY_HEADER = "x-mosaic-proof-policy"
BEFORE, JUMPING, TODAY = "before 274", "jumping", "today"
UNFINISHED = "unfinished"

_STEP = r"while (text[i] != '" + '"' + r"') { i = i + (text[i] == '\\' ? 2 : 1); }"
_JUMP = (
    r"while (text[i] != '" + '"' + r"') { i = text[i] == '\\' ? i + 2 : "
    r"text.IndexOfAny(new char[] { '" + '"' + r"', '\\' }, i); }"
)
# Neither belongs in what a person reads or a report keeps.
_PRIVATE = (
    (re.compile(r"[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}"), "<id>"),
    (re.compile(r"https?://[^\s\"']+"), "<address>"),
)


def _once(text: str, old: str, new: str) -> str:
    """Replace what must be there once, so a change to MOSAIC's policy can't be missed."""

    if text.count(old) != 1:
        raise ValueError(f"The policy has {text.count(old)} of: {old}")
    return text.replace(old, new)


def reporting(written: tuple[str, str], *, jump: bool) -> tuple[str, str]:
    """The same policy, whose check says when it couldn't finish, at which step, and why."""

    fragment, api_policy = written
    root = ET.fromstring(api_policy)
    inbound = root.find("inbound")
    assert inbound is not None
    checks = [
        step
        for step in inbound.findall("set-variable")
        if f'"{REFUSE}"' in (step.get("value") or "")
    ]
    assert checks
    for step in checks:
        code = step.get("value") or ""
        if jump:
            code = _once(code, _STEP, _JUMP)
        code = _once(code, "try {", 'var stage = "reading the body"; try {')
        code = _once(
            code, "var cutAt = 0;", 'stage = "looking for " + wanted; var cutAt = 0;'
        )
        code = _once(code, "var rest = (left", 'stage = "checking the result"; var rest = (left')
        code = _once(
            code,
            f'}} catch {{ return "{REFUSE}"; }}',
            f'}} catch (Exception error) {{ return "{UNFINISHED} while " + stage + ", " + '
            '(int)context.Elapsed.TotalMilliseconds + " ms into the call: " + error.Message; }',
        )
        step.set("value", code)
    held = [f'((string)context.Variables["{step.get("name")}"])' for step in checks]
    gave_up = [f'{value}.StartsWith("{UNFINISHED}", StringComparison.Ordinal)' for value in held]
    choose = ET.Element("choose")
    when = ET.SubElement(choose, "when", {"condition": f"@({' || '.join(gave_up)})"})
    response = ET.SubElement(when, "return-response")
    ET.SubElement(response, "set-status", {"code": "500", "reason": "Unfinished"})
    # Only what the check says about itself. The rest of the body it holds is never answered.
    parts = [
        f'"{step.get("name")}: " + ({test} ? {value} : "finished")'
        for step, value, test in zip(checks, held, gave_up, strict=True)
    ]
    ET.SubElement(response, "set-body").text = "@(" + ' + "; " + '.join(parts) + ")"
    inbound.insert(list(inbound).index(checks[-1]) + 1, choose)
    return fragment, ET.tostring(root, encoding="unicode")


def named(written: tuple[str, str], label: str) -> tuple[str, str]:
    """The same policy, whose answers say which one it is, so none is measured as another."""

    fragment, api_policy = written
    root = ET.fromstring(api_policy)
    outbound = root.find("outbound")
    assert outbound is not None
    header = ET.SubElement(
        outbound, "set-header", {"name": POLICY_HEADER, "exists-action": "override"}
    )
    ET.SubElement(header, "value").text = label
    return fragment, ET.tostring(root, encoding="unicode")


def policies() -> dict[str, tuple[str, str]]:
    """In the order they're measured. Today's is last, because it's the one that gave up."""

    return {
        BEFORE: named(proof.old_policies(), BEFORE),
        JUMPING: named(reporting(proof.policies(), jump=True), JUMPING),
        TODAY: named(reporting(proof.policies(), jump=False), TODAY),
    }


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
    answer: str = ""
    gateway_ms: int | None = None
    own_ms: int | None = None


def told(text: str) -> str:
    for pattern, instead in _PRIVATE:
        text = pattern.sub(instead, text)
    return text[:400]


class Measurement:
    def __init__(self, calls: proof.Proof) -> None:
        self.calls = calls
        # Every call to the pool in order, because that's how the gateway's log is matched to them.
        self.made: list[Measured] = []

    async def send(self, policy: str, label: str, rest: str) -> tuple[Measured, str | None]:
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
            return result, None
        result.seconds = round(time.monotonic() - started, 1)
        result.status = reply.status_code
        if reply.status_code != 200:
            result.answer = told(reply.text)
        elif policy == BEFORE:
            # It wrote the body back its own way, so only what the JSON says can be compared.
            result.arrived = reply.json() == json.loads(expected)
        else:
            result.arrived = reply.content == expected.encode()
        if reply.status_code == 200 and not result.arrived:
            result.answer = f"Something else arrived, of {len(reply.content)} bytes."
        return result, reply.headers.get(POLICY_HEADER)

    async def settle(self, policy: str) -> bool:
        """Wait until the gateway answers with this policy."""

        deadline = time.monotonic() + proof.SETTLE_SECONDS
        while time.monotonic() < deadline:
            result, running = await self.send(policy, "settling", image_rest(10))
            if result.arrived and running == policy:
                return True
            await asyncio.sleep(10)
        return False

    async def measure(self, policy: str) -> None:
        """Each size in turn. Once an image doesn't arrive, a larger one isn't sent."""

        for size in IMAGE_SIZES:
            result, _ = await self.send(policy, f"image, {size // KB} KB", image_rest(size))
            show(result)
            if not result.arrived:
                break
        result, _ = await self.send(policy, f"code, {CODE_SIZE // KB} KB", code_rest(CODE_SIZE))
        show(result)


def show(result: Measured) -> None:
    print(
        f"{result.policy:10}  {result.body:15}  {result.status}  "
        f"{'arrived' if result.arrived else 'did not arrive'}  {result.seconds} s  {result.answer}",
        flush=True,
    )


LOG_QUERY = f"""ApiManagementGatewayLogs
| where TimeGenerated >= datetime({{started}}) and ApiId == "{proof.NAME}"
| order by TimeGenerated asc
| project code = toint(ResponseCode), total = tolong(TotalTime),
    own = tolong(TotalTime - BackendTime - ClientTime)"""


async def log_rows(
    http: httpx.AsyncClient, credential: Any, resource: str, started: datetime
) -> list[list[int]] | None:
    token = await credential.get_token("https://api.loganalytics.io/.default")
    response = await http.post(
        f"https://api.loganalytics.io/v1{resource}/query",
        json={"query": LOG_QUERY.format(started=started.isoformat())},
        headers={"Authorization": f"Bearer {token.token}"},
    )
    if response.status_code != 200:
        return None
    return (response.json().get("tables") or [{}])[0].get("rows") or []


def add_gateway_times(made: list[Measured], rows: list[list[int]]) -> bool:
    """Put the gateway's own times beside the calls, if the log holds exactly those calls."""

    answered = [result for result in made if result.status]
    if [row[0] for row in rows] != [result.status for result in answered]:
        return False
    for result, (_, total, own) in zip(answered, rows, strict=True):
        result.gateway_ms, result.own_ms = total, own
    return True


async def run(args: argparse.Namespace) -> int:
    resource, started = ApimResourceId.parse(args.gateway), datetime.now(UTC)
    async with (
        proof.HeldCredential() as credential,
        ArmClient(credential) as arm,
        httpx.AsyncClient(timeout=180) as http,
    ):
        fixture = proof.Fixture(arm, resource)
        service = await fixture.client.get_service() or {}
        origin = str((service.get("properties") or {}).get("gatewayUrl") or "").rstrip("/")
        proof.require(origin.startswith("https://"), "The gateway's address couldn't be read.")
        await fixture.require_untouched_gateway()
        if not args.run:
            readable = await log_rows(http, credential, resource.canonical, started) is not None
            print("The gateway's log can be read." if readable else "Its log can't be read.")
            print("Ready. The gateway has none of the temporary items. Nothing was changed.")
            return 0
        key, measurement = secrets.token_urlsafe(32), None
        before, notes = await fixture.inventory(), []
        try:
            await fixture.create(origin, key)
            reader = ApimCredentialClient(arm, resource)
            subscription = await reader.read_key(proof.NAME, proof.NAME, "primary")
            calls = proof.Proof(http, origin, subscription.get_secret_value(), key)
            await calls.echo_is_exact()
            measurement = Measurement(calls)
            for label, written in policies().items():
                try:
                    await fixture.use(written)
                except proof.ProofFailed as error:
                    notes.append(f"{label}: {error}")
                    print(notes[-1], flush=True)
                    continue
                if not await measurement.settle(label):
                    notes.append(f"{label}: the gateway never answered with it.")
                    print(notes[-1], flush=True)
                    continue
                await measurement.measure(label)
        except (proof.ProofFailed, DomainError, httpx.HTTPError) as error:
            notes.append(f"Stopped: {told(str(error))}")
            print(notes[-1], file=sys.stderr)
        finally:
            left = await fixture.remove()
            print(
                f"Still on the gateway: {', '.join(left)}"
                if left
                else "Everything it wrote is gone.",
                flush=True,
            )
        others = proof.compared(before, await fixture.inventory())
        print(f"Afterward the gateway held {others}.", flush=True)
        made = measurement.made if measurement else []
        matched, deadline = False, time.monotonic() + LOG_WAIT_SECONDS
        while made and not matched and time.monotonic() < deadline:
            await asyncio.sleep(LOG_PAUSE_SECONDS)
            rows = await log_rows(http, credential, resource.canonical, started)
            matched = add_gateway_times(made, rows or [])
    print("The gateway's own times:" if matched else "The log never held exactly these calls.")
    for result in made:
        if matched and result.body != "settling":
            print(
                f"{result.policy:10}  {result.body:15}  {result.gateway_ms} ms in all, "
                f"{result.own_ms} ms of it the gateway's own work"
            )
    if args.report:
        proof.write_report(
            Path(args.report),
            {
                "startedAt": started.isoformat(timespec="seconds"),
                "calls": [asdict(result) for result in made],
                "notes": notes,
                "removed": not left,
                "otherItemsUnchanged": others.startswith("the same"),
            },
        )
    return 1 if left or notes else 0


def parse(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--gateway", required=True, help="API Management resource ID")
    parser.add_argument("--report", help="Write the measurements to this JSON file")
    parser.add_argument(
        "--run", action="store_true", help="Write to the gateway. Without it, only read"
    )
    return parser.parse_args(argv)


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(run(parse())))
    except proof.ProofFailed as error:
        sys.exit(f"Stopped: {error}")
