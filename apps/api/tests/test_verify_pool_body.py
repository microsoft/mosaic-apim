"""The pool body proof script, against a small gateway that runs the policies it writes.

The management calls go to the fake API Management, and a call to the pool runs what that holds in
``policy_double``. So a pass shows the script measures what it says and cleans up. It isn't
evidence about a real gateway.
"""

import importlib
import json
import sys
import time
import xml.etree.ElementTree as ET
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from apim_double import CONTRIBUTOR_PERMISSIONS, RESOURCE_ID, FakeApim, FakeCredential
from azure.core.credentials import AccessToken
from azure.identity.aio import AzureCliCredential
from conftest import build_arm_client
from mosaic_api.domain import ApimResourceId
from mosaic_api.integrations.pool_policy import (
    ATTEMPT_VARIABLE,
    ATTEMPTS_VARIABLE,
    BACKEND_VARIABLE,
    MODEL_ID_VARIABLE,
    MODEL_VARIABLE,
)
from policy_double import Answer, Call, _Json, json_net_object, run_policy
from pydantic import SecretStr

# The pytest console entry point doesn't put the repository root on sys.path.
sys.path.append(str(Path(__file__).parents[3]))
proof_module = importlib.import_module("scripts.verify_pool_body")

ORIGIN = "https://gateway.example.com"
KEY, SUBSCRIPTION = "run-key", "caller-key"


class FakeGateway(httpx.AsyncBaseTransport):
    """Runs the policies the fake API Management holds, or breaks one thing about them."""

    def __init__(self, apim: FakeApim, broken: str = "") -> None:
        self.apim, self.broken = apim, broken
        self.arrived: list[tuple[str, str]] = []

    def _written(self, path: str) -> ET.Element:
        return ET.fromstring(self.apim.written[path]["properties"]["value"])

    def _run(self, attempt: int, body: str) -> Answer:
        policy = self._written(f"apis/{proof_module.NAME}/policies/policy")
        steps = ET.Element("fragment")
        for step in (
            *self._written(f"policyFragments/{proof_module.NAME}"),
            *policy.findall("inbound/*"),
        ):
            if step.tag in {"set-variable", "choose"} and step.find("when/rewrite-uri") is None:
                steps.append(step)
        [members] = [
            choose
            for parent in (*policy.findall("backend"), *policy.findall("backend/retry"))
            for choose in parent.findall("choose")
            if MODEL_ID_VARIABLE in (choose[0].get("condition") or "")
        ]
        for number in range(1, attempt + 1):
            ET.SubElement(
                steps, "set-variable", {"name": ATTEMPT_VARIABLE, "value": f"@({number})"}
            )
            steps.append(members)
        ET.SubElement(ET.SubElement(steps, "trace"), "message").text = "mosaic-attribution"
        # The double can't run the lookup of the model, so this reads it as JSON.NET would.
        given = {MODEL_VARIABLE: json_net_object(body)["model"]}
        old = [step for step in members.iter("when") if "ToString" in step.findtext("set-body", "")]
        for step in old:
            # Nor can it run the old step, which set the model in the JSON and wrote it all back.
            step.remove(step.find("set-body"))  # type: ignore[arg-type]
        answer = run_policy(steps, Call(body=body, operation="messages", given=given))
        if old:
            answer.forwarded = _Json({**json_net_object(body), "model": "member-a"}).written()
        return answer

    def _echo(self, name: str, key: str | None, body: str) -> httpx.Response:
        held = self.apim.written[f"namedValues/{proof_module.KEY}"]["properties"]["value"]
        if key not in {None, held} and self.broken != "open":
            return httpx.Response(401)
        if name == "busy" and self.broken != "idle":
            return httpx.Response(429)
        self.arrived.append((name, body))
        if self.broken == "echo":
            body = body.replace("  ", " ")
        return httpx.Response(200, content=body.encode())

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = (await request.aread()).decode()
        api, member = request.url.path.split("/")[1:3]
        if api == proof_module.ECHO:
            return self._echo(member, request.headers["x-api-key"], body)
        assert request.headers["ocp-apim-subscription-key"] == SUBSCRIPTION
        attempt = 0
        while True:
            attempt += 1
            answer = self._run(attempt, body)
            if answer.status != 200:
                if self.broken == "forwards" and answer.status == 400:
                    return self._echo("a", None, body)
                return httpx.Response(answer.status, content=answer.body.encode())
            backend = str(answer.variables[BACKEND_VARIABLE])
            forwarded = answer.forwarded
            if self.broken == "respaces":
                forwarded = forwarded.replace("1.10", "1.1")
            reply = self._echo(backend.removeprefix(f"{proof_module.NAME}-"), None, forwarded)
            if reply.status_code != 429 or attempt >= int(answer.variables[ATTEMPTS_VARIABLE]):
                return reply


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    """No waiting between repeated calls, few of them, and a small large body."""

    ticks = iter(range(10_000))
    monkeypatch.setattr(proof_module, "SETTLE_SECONDS", 3)
    monkeypatch.setattr(proof_module, "LARGE_BYTES", 2000)
    monkeypatch.setattr(proof_module.time, "monotonic", lambda: next(ticks))

    async def no_wait(_seconds: float) -> None:
        return None

    monkeypatch.setattr(proof_module.asyncio, "sleep", no_wait)


def _fixture(apim: FakeApim) -> Any:
    return proof_module.Fixture(build_arm_client(apim), ApimResourceId.parse(RESOURCE_ID))


async def _proof(broken: str = "") -> AsyncIterator[tuple[Any, Any, FakeGateway]]:
    apim = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS)
    fixture = _fixture(apim)
    await fixture.create(ORIGIN, KEY)
    gateway = FakeGateway(apim, broken)
    async with httpx.AsyncClient(transport=gateway) as http:
        yield proof_module.Proof(http, ORIGIN, SUBSCRIPTION, KEY), fixture, gateway


async def test_every_step_passes_against_a_gateway_that_runs_the_policies() -> None:
    async for proof, fixture, gateway in _proof():
        await proof.echo_is_exact()
        assert "arrived as 2026-12-22T10:00:00Z" in await proof.old_policy_changes_the_message()
        assert "saved" in await fixture.use(proof_module.policies())
        assert "loops ran" in await proof.new_policy_is_running()
        assert "arrived as sent" in await proof.nothing_else_changes()
        assert "second member" in await proof.a_retry_starts_from_the_callers_body()
        assert "inference_geo us" in await proof.us_processing_stays_with_its_member()
        gateway.arrived.clear()
        assert "either order" in await proof.a_doubled_model_is_refused()
        assert gateway.arrived == []
        assert "arrived as sent" in await proof.a_large_body_arrives()


async def test_the_policy_from_before_the_change_fails_every_check_of_it() -> None:
    async for proof, _written, _gateway in _proof():
        for step in (
            proof.new_policy_is_running,
            proof.nothing_else_changes,
            proof.a_retry_starts_from_the_callers_body,
            proof.us_processing_stays_with_its_member,
            proof.a_doubled_model_is_refused,
            proof.a_large_body_arrives,
        ):
            with pytest.raises(proof_module.ProofFailed):
                await step()


@pytest.mark.parametrize(
    ("broken", "step", "failure"),
    [
        ("echo", "echo_is_exact", "echo API itself changed"),
        ("open", "echo_is_exact", "echo API is open"),
        ("idle", "echo_is_exact", "busy member isn't busy"),
        ("respaces", "nothing_else_changes", "isn't what was sent"),
        ("idle", "a_retry_starts_from_the_callers_body", "isn't what was sent"),
        ("forwards", "a_doubled_model_is_refused", "got 200"),
    ],
)
async def test_a_gateway_that_does_something_else_fails(
    broken: str, step: str, failure: str
) -> None:
    async for proof, fixture, _gateway in _proof(broken):
        await fixture.use(proof_module.policies())
        with pytest.raises(proof_module.ProofFailed, match=failure):
            await getattr(proof, step)()


async def test_it_writes_only_its_own_items_and_removes_all_of_them() -> None:
    apim = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS)
    fixture = _fixture(apim)

    await fixture.require_untouched_gateway()
    await fixture.create(ORIGIN, KEY)
    await fixture.use(proof_module.policies())

    held = apim.written[f"namedValues/{proof_module.KEY}"]["properties"]
    assert (held["secret"], held["value"]) == (True, KEY)
    assert all(proof_module.NAME in path for path in apim.write_paths("PUT"))
    # Nothing is written before what it names, and no member is anywhere but on this gateway.
    assert apim.dangling_references == []
    for name in proof_module.MEMBERS:
        url = apim.written[f"backends/{proof_module.NAME}-{name}"]["properties"]["url"]
        assert url == f"{ORIGIN}/{proof_module.ECHO}/{name}"
    with pytest.raises(proof_module.ProofFailed, match="Already on this gateway"):
        await fixture.require_untouched_gateway()
    assert await fixture.remove() == []
    assert all(proof_module.NAME in path for path in apim.write_paths("DELETE"))


async def test_a_policy_the_gateway_refuses_is_a_failed_check_and_is_still_removed() -> None:
    apim = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS)
    fixture = _fixture(apim)
    await fixture.create(ORIGIN, KEY)
    apim.fail_write(f"apis/{proof_module.NAME}/policies/policy", 400)

    report = proof_module.Report()
    await report.step("policyAccepted", "Saved", lambda: fixture.use(proof_module.policies()))

    assert report.result("policyAccepted") == "failed"
    assert await fixture.remove() == []


async def test_what_is_left_behind_is_named() -> None:
    apim = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS)
    fixture = _fixture(apim)
    await fixture.create(ORIGIN, KEY)
    apim.fail_delete(f"backends/{proof_module.NAME}-b", 400)

    assert await fixture.remove() == [f"backend {proof_module.NAME}-b"]


def test_a_change_to_anything_else_is_named() -> None:
    before = {"API one": "1", "API two": "1", "product p": "1"}
    after = {"API one": "2", "product p": "1", "backend new": "1"}

    assert proof_module.compared(before, before).startswith("the same 3 items")
    assert proof_module.compared(before, after) == (
        "added: backend new; removed: API two; changed: API one"
    )


def test_only_a_run_writes_and_cleanup_is_separate() -> None:
    assert not proof_module.parse(["--gateway", RESOURCE_ID]).run
    with pytest.raises(SystemExit):
        proof_module.parse(["--gateway", RESOURCE_ID, "--run", "--cleanup"])


def test_the_policies_differ_where_the_change_was_made() -> None:
    (old_fragment, old), (_, new) = proof_module.old_policies(), proof_module.policies()
    assert "body.ToString()" in old and "body.ToString()" not in new
    assert "for (var i" in new and "for (var i" not in old
    assert "mosaic-body-rest" not in old + old_fragment
    for name in ("member-a", "member-busy", "member-b"):
        assert old.count(f'body["model"] = "{name}"') == 1


def test_each_backend_section_has_the_one_policy_a_gateway_takes() -> None:
    """A gateway refused the first run on 23 December 2026, because one of these had four."""

    for written in (
        proof_module.old_policies()[1], proof_module.policies()[1], proof_module.echo_policy()
    ):
        backend = ET.fromstring(written).find("backend")
        assert backend is not None and len(backend) == 1


class FakeKeys:
    def __init__(self, *_args: object) -> None:
        pass

    async def read_key(self, *_names: str) -> SecretStr:
        return SecretStr(SUBSCRIPTION)


class FakeLog:
    """The gateway's log, once it has the calls."""

    def __init__(self, *_args: object) -> None:
        pass

    async def until(self, query: str, enough: Any) -> tuple[bool, int, int]:
        counts = (900, 200) if "own" in query else (1, 0)
        return enough(*counts), *counts


@pytest.mark.parametrize("broken", ["", "respaces", "echo"])
async def test_a_whole_run_reports_each_check_and_leaves_nothing(
    broken: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    apim = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS)

    @asynccontextmanager
    async def credential() -> AsyncIterator[FakeCredential]:
        yield FakeCredential()

    async def load(*_args: object) -> str:
        return "Capacity was at most 1% before and 2% during."

    client = httpx.AsyncClient(transport=FakeGateway(apim, broken))
    monkeypatch.setattr(proof_module, "HeldCredential", credential)
    monkeypatch.setattr(proof_module, "ArmClient", lambda _credential: build_arm_client(apim))
    # Its own client only: the fake API Management is called through another.
    calls = SimpleNamespace(AsyncClient=lambda **_options: client, HTTPError=httpx.HTTPError)
    monkeypatch.setattr(proof_module, "httpx", calls)
    monkeypatch.setattr(proof_module, "ApimCredentialClient", FakeKeys)
    monkeypatch.setattr(proof_module, "GatewayLog", FakeLog)
    monkeypatch.setattr(proof_module, "gateway_load", load)
    path = tmp_path / "report.json"

    code = await proof_module.run(
        proof_module.parse(["--gateway", RESOURCE_ID, "--run", "--report", str(path)])
    )

    report = json.loads(path.read_text(encoding="utf-8"))
    assert (report["removed"], report["otherItemsUnchanged"]) == (True, True)
    # The fake keeps a deleted API's operations, which API Management deletes with it.
    assert not [
        path for path in apim.written if proof_module.NAME in path and "/operations/" not in path
    ]
    assert "Everything it wrote is gone." in capsys.readouterr().out
    if broken == "echo":
        # Without a working control nothing is measured, so nothing passes or fails.
        assert (code, set(report["checks"].values())) == (1, {"notRun"})
        return
    expected = dict.fromkeys(proof_module.CHECKS, "confirmed")
    if broken:
        # Its new policy never sends what was expected, so the checks of it fail.
        assert code == 1 and report["checks"][proof_module.FIXED] != "confirmed"
        return
    assert (code, report["checks"]) == (0, expected)
    # Neither a key nor an address is in what gets published.
    assert "https://" not in path.read_text(encoding="utf-8")


async def test_each_token_is_asked_for_once_until_it_nears_its_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []
    lasts = 3600

    async def ask(self: object, *scopes: str, **options: object) -> AccessToken:
        asked.append(scopes[0])
        return AccessToken(f"token-{len(asked)}", int(time.time()) + lasts)

    monkeypatch.setattr(AzureCliCredential, "get_token", ask)
    credential = proof_module.HeldCredential()
    first = await credential.get_token("one")
    assert (await credential.get_token("one")).token == first.token
    assert (await credential.get_token("two")).token != first.token
    assert asked == ["one", "two"]

    lasts = 200
    credential = proof_module.HeldCredential()
    assert (await credential.get_token("one")).token != (await credential.get_token("one")).token


async def test_the_load_step_compares_the_call_with_the_minutes_before() -> None:
    at = datetime(2026, 12, 23, 15, 0, 30, tzinfo=UTC)
    points = {"14:58": 20, "14:59": 24, "15:00": 41, "15:01": 30}

    class Metrics:
        async def get(self, _url: str, *, params: dict[str, str]) -> dict[str, Any]:
            if params["metricnames"] != "Capacity":
                raise proof_module.DomainError("This tier has no such metric.")
            data = [
                {"timeStamp": f"2026-12-23T{minute}:00Z", "maximum": value}
                for minute, value in points.items()
            ]
            return {"value": [{"timeseries": [{"data": data}]}]}

    assert "24% in the ten minutes before, and 41%" in await proof_module.gateway_load(
        Metrics(), RESOURCE_ID, at
    )
    points.clear()
    with pytest.raises(proof_module.NotMeasured):
        await proof_module.gateway_load(Metrics(), RESOURCE_ID, at)
