"""The pool body proof script, against a small gateway that runs the policies it writes.

The management calls go to the fake API Management, and a call to the pool or a model runs what
that holds in ``policy_double``. So a pass shows the script measures what it says and cleans up. It
isn't evidence about a real gateway.
"""

import asyncio
import importlib
import json
import sys
import time
import xml.etree.ElementTree as ET
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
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
from mosaic_api.integrations.body_fields import SCAN_VARIABLE
from mosaic_api.integrations.pool_policy import (
    ATTEMPT_VARIABLE,
    ATTEMPTS_VARIABLE,
    BACKEND_VARIABLE,
    MODEL_ID_VARIABLE,
    MODEL_VARIABLE,
    NOT_FOUND_BODY,
)
from policy_double import Answer, Call, _Json, json_net_object, run_policy
from pydantic import SecretStr

# The pytest console entry point doesn't put the repository root on sys.path.
sys.path.append(str(Path(__file__).parents[3]))
proof_module = importlib.import_module("scripts.verify_pool_body")
guard_module = importlib.import_module("scripts.proof_guard")

ORIGIN = "https://gateway.example.com"
KEY, SUBSCRIPTION = "run-key", "caller-key"
NAMES = proof_module.Names("0a1b2c3d")


class FakeGateway(httpx.AsyncBaseTransport):
    """Runs the policies the fake API Management holds, or breaks one thing about them."""

    def __init__(self, apim: FakeApim, broken: str = "") -> None:
        self.apim, self.broken = apim, broken
        self.arrived: list[tuple[str, str]] = []

    def _written(self, path: str) -> ET.Element:
        return ET.fromstring(self.apim.written[path]["properties"]["value"])

    def _run(self, attempt: int, body: str) -> Answer:
        policy = self._written(f"apis/{NAMES.pool}/policies/policy")
        steps = ET.Element("fragment")
        for step in (
            *self._written(f"policyFragments/{NAMES.pool}"),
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

    def _model(self, model: Any, body: str) -> httpx.Response:
        """A call to a governed model, by the one caller who may use it."""

        steps = ET.Element("fragment")
        traces = []
        for step in self._written(f"policyFragments/{NAMES.model(model.kind)}"):
            unchecked = self.broken == "unchecked" and SCAN_VARIABLE in ET.tostring(step, "unicode")
            if step.tag == "trace":
                traces.append(step)
            elif step.tag in {"set-variable", "choose"} and not unchecked:
                if step.find("when/rewrite-uri") is None:
                    steps.append(step)
        # The double stops at this trace, and the steps that change the body come after it.
        steps.append(traces[-1])
        operation = "chat-completions" if model.kind == "chat" else "messages"
        call = Call(subscription=NAMES.caller(model.kind), body=body, operation=operation)
        answer = run_policy(steps, call)
        if answer.status != 200:
            said = "<html>Bad Request</html>" if self.broken == "page" else answer.body
            return httpx.Response(answer.status, content=said.encode())
        forwarded = answer.forwarded
        if self.broken == "respaces":
            forwarded = forwarded.replace("1.10", "1.1")
        return self._echo("a", None, forwarded)

    def _echo(self, name: str, key: str | None, body: str) -> httpx.Response:
        held = self.apim.written[f"namedValues/{NAMES.key}"]["properties"]["value"]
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
        if self.broken == "shallow" and '{"a":' * 50 in body:
            # A gateway whose reader stops earlier than MOSAIC's limit.
            return httpx.Response(404, text=NOT_FOUND_BODY)
        if api == NAMES.echo:
            return self._echo(member, request.headers["x-api-key"], body)
        assert request.headers["ocp-apim-subscription-key"] == SUBSCRIPTION
        for model in proof_module.MODELS:
            if api == NAMES.model(model.kind):
                assert request.url.path == f"/{api}{model.path}"
                return self._model(model, body)
        attempt = 0
        while True:
            attempt += 1
            answer = self._run(attempt, body)
            if answer.status != 200:
                if self.broken == "page":
                    return httpx.Response(answer.status, text="<html>Bad Request</html>")
                if self.broken == "forwards" and answer.status == 400:
                    return self._echo("a", None, body)
                return httpx.Response(answer.status, content=answer.body.encode())
            backend = str(answer.variables[BACKEND_VARIABLE])
            forwarded = answer.forwarded
            if self.broken == "respaces":
                forwarded = forwarded.replace("1.10", "1.1")
            reply = self._echo(backend.removeprefix(f"{NAMES.pool}-"), None, forwarded)
            if reply.status_code != 429 or attempt >= int(answer.variables[ATTEMPTS_VARIABLE]):
                return reply


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    """No waiting between repeated calls, few of them, and a small large body."""

    ticks = iter(range(10_000))
    monkeypatch.setattr(proof_module, "SETTLE_SECONDS", 3)
    monkeypatch.setattr(proof_module, "LOG_WAIT_SECONDS", 3)
    monkeypatch.setattr(proof_module, "LARGE_BYTES", 2000)

    async def no_wait(_seconds: float) -> None:
        return None

    # The script's own references, so nothing else in this process loses its clock.
    clock = SimpleNamespace(monotonic=lambda: next(ticks), time=time.time)
    monkeypatch.setattr(proof_module, "time", clock)
    waits = SimpleNamespace(sleep=no_wait, gather=asyncio.gather)
    monkeypatch.setattr(proof_module, "asyncio", waits)


def _fixture(apim: FakeApim, names: Any = NAMES) -> Any:
    resource = ApimResourceId.parse(RESOURCE_ID)
    return proof_module.Fixture(build_arm_client(apim), resource, names)


async def _proof(broken: str = "") -> AsyncIterator[tuple[Any, Any, FakeGateway]]:
    apim = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS)
    fixture = _fixture(apim)
    await fixture.create(ORIGIN, KEY)
    gateway = FakeGateway(apim, broken)
    async with httpx.AsyncClient(transport=gateway) as http:
        yield proof_module.Proof(http, ORIGIN, SUBSCRIPTION, KEY, NAMES), fixture, gateway


async def test_every_step_passes_against_a_gateway_that_runs_the_policies() -> None:
    async for proof, fixture, gateway in _proof():
        await proof.echo_is_exact()
        assert "arrived as 2026-12-22T10:00:00Z" in await proof.old_policy_changes_the_message()
        assert "saved" in await fixture.use(proof_module.policies(NAMES))
        assert "loops ran" in await proof.new_policy_is_running()
        assert "arrived as sent" in await proof.nothing_else_changes()
        assert "second member" in await proof.a_retry_starts_from_the_callers_body()
        assert "inference_geo us" in await proof.us_processing_stays_with_its_member()
        gateway.arrived.clear()
        assert "either order" in await proof.a_doubled_model_is_refused()
        assert "either order" in await proof.a_doubled_type_is_refused()
        assert gateway.arrived == []
        assert len(set(proof.refused + proof.repeated)) == 4
        assert "with a tool arrived as sent" in await proof.tools_arrive()
        gateway.arrived.clear()
        assert "65 levels deep got a 400" in await proof.nesting_stops_at_the_limit()
        assert len(gateway.arrived) == len(proof.deep) == 1
        assert proof.answers[proof.deep[0]] == 400
        assert "arrived as sent" in await proof.a_large_body_arrives()


async def test_the_policy_from_before_the_change_fails_every_check_of_it() -> None:
    async for proof, _written, _gateway in _proof():
        for step in (
            proof.new_policy_is_running,
            proof.nothing_else_changes,
            proof.a_retry_starts_from_the_callers_body,
            proof.us_processing_stays_with_its_member,
            proof.a_doubled_model_is_refused,
            proof.a_doubled_type_is_refused,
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
        ("respaces", "tools_arrive", "isn't what was sent"),
        ("idle", "a_retry_starts_from_the_callers_body", "isn't what was sent"),
        ("forwards", "a_doubled_model_is_refused", "got 200"),
        ("page", "a_doubled_model_is_refused", "answer to a doubled model isn't JSON"),
        ("page", "a_doubled_type_is_refused", "answer to a doubled type isn't JSON"),
    ],
)
async def test_a_gateway_that_does_something_else_fails(
    broken: str, step: str, failure: str
) -> None:
    async for proof, fixture, _gateway in _proof(broken):
        await fixture.use(proof_module.policies(NAMES))
        with pytest.raises(proof_module.ProofFailed, match=failure):
            await getattr(proof, step)()


async def _models(broken: str = "") -> AsyncIterator[tuple[Any, Any, FakeGateway]]:
    async for proof, fixture, gateway in _proof(broken):
        for model in proof_module.MODELS:
            assert "saved" in await fixture.put_model(ORIGIN, model)
            calls = proof_module.ModelCalls(proof.http, ORIGIN, SUBSCRIPTION, NAMES, model)
            yield calls, fixture, gateway


async def test_every_step_passes_for_each_governed_model() -> None:
    kinds = []
    async for calls, _written, gateway in _models():
        kinds.append(calls.model.kind)
        said = await calls.bodies_arrive()
        assert ("token counts" in said) == (calls.model.kind == "chat")
        gateway.arrived.clear()
        assert "either order" in await calls.a_doubled_type_is_refused()
        assert gateway.arrived == []
        assert "65 levels deep got a 400" in await calls.nesting_stops_at_the_limit()
        assert len(gateway.arrived) == 1 and calls.answers[calls.deep[0]] == 400
        assert [calls.answers[index] for index in calls.refused] == [400, 400]
    assert kinds == ["chat", "claude"]


@pytest.mark.parametrize(
    ("broken", "step", "failure"),
    [
        ("respaces", "bodies_arrive", "didn't arrive as it should"),
        ("unchecked", "a_doubled_type_is_refused", "got 200"),
        ("page", "a_doubled_type_is_refused", "Another error"),
    ],
)
async def test_a_governed_model_that_does_something_else_fails(
    broken: str, step: str, failure: str
) -> None:
    async for calls, _written, _gateway in _models(broken):
        with pytest.raises(proof_module.ProofFailed, match=failure):
            await getattr(calls, step)()


def test_the_two_bodies_name_the_type_twice_in_either_order() -> None:
    for model in proof_module.MODELS:
        own = json.loads(model.tool)["type"]
        pairs = [
            [value for name, value in json.loads(tool, object_pairs_hook=list) if name == "type"]
            for tool in proof_module.doubled(model.tool)
        ]
        assert pairs == [["web_search", own], [own, "web_search"]]


@pytest.mark.parametrize("levels", [64, 65])
def test_a_nested_body_goes_down_exactly_that_far(levels: int) -> None:
    def depth(value: object) -> int:
        inside = value.values() if isinstance(value, dict) else value
        return 1 + max(map(depth, inside), default=0) if isinstance(value, dict | list) else 0

    assert proof_module.DEEPEST == 64
    for model in proof_module.MODELS:
        plain = model.body()
        body = proof_module.nested(plain, levels)
        assert depth(json.loads(body)) == levels > depth(json.loads(plain))


@pytest.mark.parametrize(
    ("reply", "said"),
    [
        (httpx.Response(404, text=NOT_FOUND_BODY), "got 404 from the check for a model the pool"),
        (httpx.Response(500, text="Internal"), "got 500 from something other than a check of"),
        (httpx.Response(200, text="{}"), "didn't arrive as it should"),
    ],
)
def test_a_body_at_the_limit_that_doesnt_arrive_says_why(reply: Any, said: str) -> None:
    with pytest.raises(proof_module.ProofFailed, match=said):
        proof_module.arrived_at_the_limit(reply, '{"model":"a"}')


def test_past_the_limit_only_the_limits_own_answer_passes() -> None:
    deep = proof_module.TOO_DEEP_BODY
    proof_module.refused_past_the_limit(httpx.Response(400, text=deep))
    for reply in (
        httpx.Response(400, text=proof_module.REPEATED_NAMES),
        httpx.Response(500, text=deep),
        httpx.Response(200, text="{}"),
    ):
        with pytest.raises(proof_module.ProofFailed, match="65 levels deep got"):
            proof_module.refused_past_the_limit(reply)


async def test_every_answer_a_check_of_the_body_gives_has_a_name() -> None:
    """Otherwise a limit of the JSON reader could be taken for the check for a repeated name."""

    reads = ("Request.Body.As", SCAN_VARIABLE, "mosaic-body-rest", "stream-body", "pool-model")
    answers = {
        body.text or ""
        for written in (
            proof_module.policies(NAMES),
            *(proof_module.model_policies(NAMES, model) for model in proof_module.MODELS),
        )
        for xml in written
        for choose in ET.fromstring(xml).iter("choose")
        if any(name in when.get("condition", "") for when in choose for name in reads)
        for path in ("when/return-response/set-body", "otherwise/return-response/set-body")
        for body in choose.findall(path)
    }
    named = {proof_module.answered_by(httpx.Response(400, text=text)) for text in answers}

    # Every answer a check of the body can give has a name, and only those do.
    assert {said.split(" from ")[1] for said in named} == {
        *proof_module.ANSWERS.values()
    }


def test_a_digest_is_the_same_in_every_run_and_changes_with_the_policy() -> None:
    names = [proof_module.Names.new() for _ in range(2)]
    for write in (
        proof_module.policies,
        *(
            lambda own, model=model: proof_module.model_policies(own, model)
            for model in proof_module.MODELS
        ),
    ):
        first, second = (proof_module.digest(own, write(own)) for own in names)
        assert first == second and write(names[0]) != write(names[1])
        fragment, api = write(names[0])
        changed = proof_module.digest(names[0], (fragment.replace("400", "401", 1), api))
        assert changed["fragment"] != first["fragment"]
        assert changed["apiPolicy"] == first["apiPolicy"]


def test_the_digests_need_no_gateway(capsys: pytest.CaptureFixture[str]) -> None:
    assert proof_module.parse(["--digests"]).digests
    assert set(proof_module.digests()) == {"pool", "chat", "claude"}
    for given in ([], ["--run"], ["--gateway", RESOURCE_ID, "--digests", "--run"]):
        with pytest.raises(SystemExit):
            proof_module.parse(given)
    assert "--gateway is needed" in capsys.readouterr().err


async def test_the_echo_api_takes_the_key_in_either_place_and_no_other() -> None:
    [condition] = [
        when.get("condition", "")
        for when in ET.fromstring(proof_module.echo_policy(NAMES)).iter("when")
        if "x-api-key" in (when.get("condition") or "")
    ]
    held = "{{" + NAMES.key + "}}"
    assert f'"x-api-key", "") != "{held}" && ' in condition
    assert f'"Authorization", "") != "Bearer {held}"' in condition


# -- the marker ---------------------------------------------------------------------------------


async def _held() -> tuple[FakeApim, Any, Any, Any]:
    apim = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS)
    fixture = _fixture(apim)
    arm = proof_module.MarkerArm(fixture.arm)
    guard = guard_module.RunGuard(arm, fixture.resource, NAMES.run, "verify_pool_body")
    await guard.take()
    return apim, fixture, guard, arm


async def test_the_marker_is_only_deleted_by_its_version() -> None:
    apim, fixture, guard, arm = await _held()
    with pytest.raises(proof_module.NotMeasured):
        await proof_module.how_the_marker_went(arm)

    assert "got a 412" in await proof_module.marker_keeps_its_version(fixture, guard)

    # Its own delete isn't the guard's, so it says nothing about the removal.
    assert arm.deletes == [] and f"namedValues/{guard_module.MARKER}" in apim.written
    assert await guard.release()
    assert "was answered 200." in await proof_module.how_the_marker_went(arm)


async def test_any_answer_to_the_markers_delete_is_only_reported() -> None:
    assert proof_module.REMOVAL not in proof_module.CHECKS
    arm = proof_module.MarkerArm(None)
    arm.deletes = [None, 204]
    assert "answered 404, then 204." in await proof_module.how_the_marker_went(arm)


@pytest.mark.parametrize("breaks", ["no version", "any version", "gone"])
async def test_a_gateway_the_guard_cant_rely_on_doesnt_pass(
    breaks: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _apim, fixture, guard, _arm = await _held()
    write_once, expected = fixture.arm.write_once, (proof_module.ProofFailed, "version")
    if breaks == "no version":
        monkeypatch.setattr(
            guard, "holder", _answers(guard_module.Holder(NAMES.run, "verify_pool_body", "now"))
        )
    else:

        async def ignores(method: str, url: str, **options: Any) -> int | None:
            options.pop("if_match")
            status = await write_once(method, url, **options)
            return None if breaks == "gone" else int(status)

        monkeypatch.setattr(fixture.arm, "write_once", ignores)
        if breaks == "gone":
            expected = (proof_module.NotMeasured, "another run may have used it")
    with pytest.raises(expected[0], match=expected[1]):
        await proof_module.marker_keeps_its_version(fixture, guard)


def _answers(value: Any) -> Any:
    async def answer() -> Any:
        return value

    return answer


async def test_another_runs_marker_is_left_alone() -> None:
    apim, fixture, guard, _arm = await _held()
    held = f"namedValues/{guard_module.MARKER}"
    apim.written[held]["properties"]["value"] = "ffffffff other now"
    deletes = apim.write_paths("DELETE")

    with pytest.raises(proof_module.NotMeasured):
        await proof_module.marker_keeps_its_version(fixture, guard)

    assert apim.write_paths("DELETE") == deletes and held in apim.written


@pytest.mark.parametrize(
    ("answer", "failure"),
    [("<html>OK</html>", "isn't JSON"), ('{"model":"member-a"}', "no model or no message")],
)
async def test_an_answer_that_cannot_be_compared_is_a_failed_check(
    answer: str, failure: str
) -> None:
    transport = httpx.MockTransport(lambda _request: httpx.Response(200, text=answer))
    async with httpx.AsyncClient(transport=transport) as http:
        proof = proof_module.Proof(http, ORIGIN, SUBSCRIPTION, KEY, NAMES)
        report = proof_module.Report()
        await report.step(
            proof_module.OLD, "Before the change", proof.old_policy_changes_the_message
        )

    assert report.result(proof_module.OLD) == "failed"
    assert failure in report.steps[0]["detail"]


async def test_one_run_never_touches_the_items_of_another() -> None:
    """Both can pass the check at the start, if neither has written anything yet."""

    apim = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS)
    first, second = (_fixture(apim, proof_module.Names.new()) for _ in range(2))
    await first.require_untouched_gateway()
    await second.require_untouched_gateway()
    await first.create(ORIGIN, "first-key")
    held = {path: value for path, value in apim.written.items() if first.names.pool in path}

    await second.create(ORIGIN, "second-key")
    with pytest.raises(proof_module.ProofFailed, match=first.names.pool):
        await _fixture(apim).require_untouched_gateway()
    assert await second.remove() == []

    assert {path: apim.written.get(path) for path in held} == held
    assert await first.existing() != []
    assert await first.remove() == []


async def test_items_from_before_runs_had_names_are_never_blamed_on_cleanup() -> None:
    apim = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS)
    fixture = _fixture(apim, proof_module.Names.new())
    old = [proof_module.PREFIX, *(f"{proof_module.PREFIX}-{end}" for end in ("a", "echo", "key"))]

    async def inventory() -> dict[str, str]:
        return {f"backend {name}": "" for name in (*old, NAMES.backend("a"))}

    fixture.inventory = inventory  # type: ignore[method-assign]
    with pytest.raises(proof_module.ProofFailed) as refused:
        await fixture.require_untouched_gateway()

    by_run, by_hand = str(refused.value).split("No run of this version wrote ")
    assert NAMES.backend("a") in by_run and "--cleanup and the eight characters" in by_run
    assert [f"backend {name}" for name in old] == by_hand.split(", so ")[0].split(", ")
    assert "--cleanup can't remove them" in by_hand and "Azure portal" in by_hand


async def test_it_writes_only_its_own_items_and_removes_all_of_them() -> None:
    apim = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS)
    fixture = _fixture(apim)

    await fixture.require_untouched_gateway()
    await fixture.create(ORIGIN, KEY)
    await fixture.use(proof_module.policies(NAMES))

    held = apim.written[f"namedValues/{NAMES.key}"]["properties"]
    assert (held["secret"], held["value"]) == (True, KEY)
    assert all(NAMES.pool in path for path in apim.write_paths("PUT"))
    # Nothing is written before what it names, and no member is anywhere but on this gateway.
    assert apim.dangling_references == []
    for name in proof_module.MEMBERS:
        url = apim.written[f"backends/{NAMES.pool}-{name}"]["properties"]["url"]
        assert url == f"{ORIGIN}/{NAMES.echo}/{name}"
    with pytest.raises(proof_module.ProofFailed, match="Another run's items are on this"):
        await _fixture(apim, proof_module.Names.new()).require_untouched_gateway()
    assert await fixture.remove() == []
    assert all(NAMES.pool in path for path in apim.write_paths("DELETE"))


async def test_a_policy_the_gateway_refuses_is_a_failed_check_and_is_still_removed() -> None:
    apim = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS)
    fixture = _fixture(apim)
    await fixture.create(ORIGIN, KEY)
    apim.fail_write(f"apis/{NAMES.pool}/policies/policy", 400)

    report = proof_module.Report()
    await report.step("policyAccepted", "Saved", lambda: fixture.use(proof_module.policies(NAMES)))

    assert report.result("policyAccepted") == "failed"
    assert await fixture.remove() == []


async def test_a_policy_refused_after_the_write_was_accepted_is_a_failed_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """API Management compiles a fragment after it answers, so there's no status to go by."""

    fixture = _fixture(FakeApim(permissions=CONTRIBUTOR_PERMISSIONS))

    async def refused(*_args: object, **_options: object) -> None:
        raise proof_module.DomainError("Refused", details={"code": "ValidationError"})

    async def lost(*_args: object, **_options: object) -> None:
        raise proof_module.DomainError("Lost", details={"code": "InternalServerError"})

    for write, result in ((refused, "failed"), (lost, "notRun")):
        monkeypatch.setattr(fixture.writer, "put_policy_fragment", write)
        report = proof_module.Report()
        await report.step("policyAccepted", "Saved", lambda: fixture.use(("", "")))
        assert report.result("policyAccepted") == result


async def test_what_is_left_behind_is_named() -> None:
    apim = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS)
    fixture = _fixture(apim)
    await fixture.create(ORIGIN, KEY)
    apim.fail_delete(f"backends/{NAMES.pool}-b", 400)

    assert await fixture.remove() == [f"backend {NAMES.pool}-b"]


@pytest.mark.parametrize(
    "segment",
    ["apis", "backends", "policyFragments", "namedValues", "subscriptions", "products"],
)
async def test_a_list_azure_cut_short_is_never_compared(
    segment: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    apim = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS)
    fixture = _fixture(apim)
    await fixture.create(ORIGIN, KEY)
    assert await fixture.inventory()
    read = fixture.arm.get

    async def endless(url: str, **options: Any) -> Any:
        page = await read(url, **options)
        return {**page, "nextLink": url} if url.endswith(f"/{segment}") else page

    monkeypatch.setattr(fixture.arm, "get", endless)
    with pytest.raises(proof_module.DomainError, match="incomplete"):
        await fixture.inventory()
    with pytest.raises(proof_module.DomainError, match="incomplete"):
        await fixture.require_untouched_gateway()
    # The removal still happens, and doesn't claim more than it could see.
    left = await fixture.remove()
    assert len(left) == 1 and "couldn't list" in left[0]
    monkeypatch.setattr(fixture.arm, "get", read)
    assert await fixture.existing() == []


def test_a_change_to_anything_else_is_named() -> None:
    before = {"API one": "1", "API two": "1", "product p": "1"}
    after = {"API one": "2", "product p": "1", "backend new": "1"}

    unchanged, said = proof_module.compared(before, before)
    assert unchanged and said.startswith("the same 3 items")
    assert proof_module.compared(before, after) == (
        False,
        "added: backend new; removed: API two; changed: API one",
    )


def test_only_a_run_writes_and_cleanup_is_separate() -> None:
    assert not proof_module.parse(["--gateway", RESOURCE_ID]).run
    with pytest.raises(SystemExit):
        proof_module.parse(["--gateway", RESOURCE_ID, "--run", "--cleanup", NAMES.run])


async def test_a_cleanup_doesnt_need_every_list(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    apim = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS)
    await _fixture(apim).create(ORIGIN, KEY)

    @asynccontextmanager
    async def credential() -> AsyncIterator[FakeCredential]:
        yield FakeCredential()

    monkeypatch.setattr(proof_module, "HeldCredential", credential)
    monkeypatch.setattr(proof_module, "ArmClient", lambda _credential: build_arm_client(apim))
    cleanup = proof_module.parse(["--gateway", RESOURCE_ID, "--cleanup", NAMES.run])
    apim.fail_always("products", 500)
    # It can't say that nothing is left, but everything is gone.
    assert await proof_module.run(cleanup) == 1
    assert "couldn't list" in capsys.readouterr().out
    # The fake keeps an API's operations when the API goes. API Management doesn't.
    assert not [path for path in apim.written if NAMES.pool in path and path.count("/") == 1]


async def test_a_cleanup_removes_a_size_measurements_run_and_no_other_scripts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    apim = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS)
    held = f"namedValues/{guard_module.MARKER}"

    @asynccontextmanager
    async def credential() -> AsyncIterator[FakeCredential]:
        yield FakeCredential()

    monkeypatch.setattr(proof_module, "HeldCredential", credential)
    monkeypatch.setattr(proof_module, "ArmClient", lambda _credential: build_arm_client(apim))
    cleanup = proof_module.parse(["--gateway", RESOURCE_ID, "--cleanup", NAMES.run])
    await _fixture(apim).create(ORIGIN, KEY)
    for holder in ("ffffffff measure_body_size", f"{NAMES.run} verify_compatible_chat"):
        apim.seed(held, {"properties": {"value": f"{holder} now"}})
        with pytest.raises(guard_module.GatewayBusy, match=holder.replace(" ", " of ")):
            await proof_module.run(cleanup)
    assert apim.write_paths("DELETE") == [] and held in apim.written

    apim.seed(held, {"properties": {"value": f"{NAMES.run} measure_body_size now"}})
    assert await proof_module.run(cleanup) == 0
    assert apim.writes[-1] == ("DELETE", held) and held not in apim.written
    # The fake keeps an API's operations when the API goes. API Management doesn't.
    assert not [path for path in apim.written if NAMES.pool in path and path.count("/") == 1]


@pytest.mark.parametrize("given", [[], [""], ["mosaic"], ["0A1B2C3D"], ["0a1b2c3d-echo"]])
def test_a_cleanup_has_to_say_which_run(given: list[str]) -> None:
    with pytest.raises(SystemExit):
        proof_module.parse(["--gateway", RESOURCE_ID, "--cleanup", *given])
    assert proof_module.parse(["--gateway", RESOURCE_ID, "--cleanup", NAMES.run]).cleanup


def test_the_policies_differ_where_the_change_was_made() -> None:
    (old_fragment, old), (_, new) = proof_module.old_policies(NAMES), proof_module.policies(NAMES)
    assert "body.ToString()" in old and "body.ToString()" not in new
    assert "for (var i" in new and "for (var i" not in old
    assert "mosaic-body-rest" not in old + old_fragment
    for name in ("member-a", "member-busy", "member-b"):
        assert old.count(f'body["model"] = "{name}"') == 1


def test_each_backend_section_has_the_one_policy_a_gateway_takes() -> None:
    """A gateway refused the first run on 23 December 2026, because one of these had four."""

    for written in (
        proof_module.old_policies(NAMES)[1],
        proof_module.policies(NAMES)[1],
        proof_module.echo_policy(NAMES),
    ):
        backend = ET.fromstring(written).find("backend")
        assert backend is not None and len(backend) == 1


class FakeKeys:
    def __init__(self, *_args: object) -> None:
        pass

    async def read_key(self, *_names: str) -> SecretStr:
        return SecretStr(SUBSCRIPTION)


def _log(
    rows: list[list[Any]] | None,
    reads: list[str] | None = None,
    times: list[str] | None = None,
    ids: list[str] | None = None,
    **more: Any,
) -> Any:
    """The log of one run's calls. None stands for a log that can't be read."""

    marks = [
        ((times or "0123456789")[index], (ids or "abcdefghij")[index])
        for index in range(len(rows or []))
    ]
    dated = [[*mark, *row] for mark, row in zip(marks, rows or [], strict=True)]

    def answer(request: httpx.Request) -> httpx.Response:
        if reads is not None:
            reads.append(json.loads(request.content)["query"])
        if rows is None:
            return httpx.Response(403)
        return httpx.Response(200, json={"tables": [{"rows": dated}], **more})

    http = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    started = datetime(2026, 12, 23, tzinfo=UTC)
    return proof_module.CallLog(http, FakeCredential(), RESOURCE_ID, NAMES.pool, started)


def _called(answers: list[int], refused: list[int]) -> Any:
    return SimpleNamespace(answers=answers, refused=refused, large=len(answers) - 1)


async def test_each_refused_body_is_judged_by_its_own_record() -> None:
    called = _called([200, 400, 400, 200], [1, 2])
    fine = [[200, True, 9, 1], [400, False, 0, 0], [400, False, 1, 1], [200, True, 900, 200]]
    reads: list[str] = []
    log = _log(fine, reads)

    assert "each of the two" in await proof_module.refused_calls_stopped(log, called)
    assert "900 ms on it, 200 ms" in await proof_module.large_call_times(log, called)
    # Read once for both, and only this run's calls.
    assert len(reads) == 1 and f'ApiId == "{NAMES.pool}"' in reads[0]

    for index in (1, 2):
        rows = [[*row] for row in fine]
        rows[index][1] = True
        with pytest.raises(proof_module.ProofFailed, match=f"body {index} reached the backend"):
            await proof_module.refused_calls_stopped(_log(rows), called)


@pytest.mark.parametrize(
    ("rows", "answers"),
    [
        (None, [400, 400]),
        ([[400, False, 0, 0]], [400, 400]),
        ([[400, False, 0, 0], [200, True, 0, 0]], [400, 400]),
        # One call had no answer, so its record could be anyone's.
        ([[400, False, 0, 0], [400, False, 0, 0]], [400, 0]),
    ],
)
async def test_a_log_without_exactly_these_calls_shows_nothing(
    rows: list[list[Any]] | None, answers: list[int]
) -> None:
    with pytest.raises(proof_module.NotMeasured):
        await proof_module.refused_calls_stopped(_log(rows), _called(answers, [0, 1]))


async def test_the_body_past_the_limit_is_judged_by_its_own_record() -> None:
    made = SimpleNamespace(answers=[200, 200, 400], deep=[2])
    rows = [[200, True, 9, 1], [200, True, 9, 1], [400, False, 1, 1]]
    assert "no backend" in await proof_module.deep_call_stopped(_log(rows), made)

    rows[2] = [400, True, 9, 1]
    with pytest.raises(proof_module.ProofFailed, match="reached the backend"):
        await proof_module.deep_call_stopped(_log(rows), made)
    made.deep = []
    with pytest.raises(proof_module.ProofFailed, match="wasn't sent"):
        await proof_module.deep_call_stopped(_log(rows), made)


async def test_calls_from_before_the_first_answer_may_be_in_the_log_or_not() -> None:
    """Until then the gateway may not know the API yet, and may log such a call or not."""

    answers = [404, 401, 200, 400]
    later = [[200, True, 9, 1], [400, False, 1, 1]]
    for early in ([], [[401, False, 0, 0]], [[404, False, 0, 0], [401, False, 0, 0]]):
        calls = await _log([*early, *later]).of(answers)
        assert [call.code for call in calls] == answers
        assert (calls[2].total_ms, calls[3].reached) == (9, False)
        assert calls[0].total_ms is None
    # One that's missing after that still counts.
    with pytest.raises(proof_module.NotMeasured):
        await _log(later[:1]).of(answers)


async def test_records_that_could_be_one_calls_are_never_used() -> None:
    """Two calls can both answer 400, so a swapped, lost or doubled record would go unnoticed."""

    rows = [[400, False, 0, 0], [400, True, 9, 1]]
    for same in ({"times": ["T1", "T1"]}, {"ids": ["x", "x"]}, {"ids": ["x", ""]}):
        with pytest.raises(proof_module.NotMeasured, match="can't be told apart"):
            await _log(rows, **same).of([400, 400])
    assert len(await _log(rows).of([400, 400])) == 2


async def test_a_log_that_never_has_the_calls_is_waited_for_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    waits: list[float] = []

    async def wait(seconds: float) -> None:
        waits.append(seconds)

    clock = SimpleNamespace(monotonic=lambda: sum(waits), time=time.time)
    monkeypatch.setattr(proof_module, "time", clock)
    monkeypatch.setattr(proof_module, "asyncio", SimpleNamespace(sleep=wait))
    log = _log([])
    for _ in range(2):
        with pytest.raises(proof_module.NotMeasured, match="never held"):
            await log.of([200])
    assert waits == [proof_module.LOG_PAUSE_SECONDS]


async def test_a_log_that_cant_be_reached_is_not_an_error() -> None:
    def lost(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("lost")

    for answer in (lost, lambda _request: httpx.Response(200, content=b"<html>")):
        http = httpx.AsyncClient(transport=httpx.MockTransport(answer))
        assert await proof_module.log_rows(http, FakeCredential(), RESOURCE_ID, "query") is None


async def test_the_runs_own_api_is_logged_when_the_gateway_can() -> None:
    """A gateway can log only the APIs that have a setting of their own."""

    setting = f"apis/{NAMES.pool}/diagnostics/azuremonitor"
    apim = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS)
    fixture = _fixture(apim)
    await fixture.create(ORIGIN, KEY)
    assert not fixture.logged and setting not in apim.written
    assert await fixture.remove() == []

    await fixture.writer.put_azure_monitor_logger()
    await fixture.create(ORIGIN, KEY)
    assert fixture.logged and apim.written[setting]["properties"]["verbosity"] == "information"
    assert await fixture.remove() == []


@pytest.mark.parametrize("fails", ["reading the logger", "writing the setting"])
async def test_a_run_goes_on_without_logging_it_cant_turn_on(fails: str) -> None:
    apim = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS)
    fixture = _fixture(apim)
    await fixture.writer.put_azure_monitor_logger()
    if fails == "reading the logger":
        apim.fail_always("loggers/azuremonitor", 403)
    else:
        apim.fail_write(f"apis/{NAMES.pool}/diagnostics/azuremonitor", 400)

    await fixture.create(ORIGIN, KEY)

    # The pool is whole, and nothing waits for a log that won't have its calls.
    assert not fixture.logged and f"subscriptions/{NAMES.pool}" in apim.written
    assert await fixture.remove() == []


async def test_a_step_that_measured_nothing_says_why_in_the_scripts_own_words() -> None:
    async def nothing() -> str:
        raise proof_module.NotMeasured(proof_module.NOT_LOGGED)

    async def lost() -> str:
        raise proof_module.DomainError(f"No route to {ORIGIN}")

    report = proof_module.Report()
    await report.step("a", "Time", nothing)
    await report.step("b", "Load", lost)

    kept = [(step["result"], step["detail"]) for step in report.steps]
    assert kept == [("notRun", proof_module.NOT_LOGGED), ("notRun", "DomainError")]


async def test_why_the_log_says_nothing_is_kept_from_step_to_step() -> None:
    unlogged, unanswered = _log([]), _log([])
    unlogged.missing = proof_module.NOT_LOGGED
    for log, answers, why in (
        (unlogged, [200, 0], proof_module.NOT_LOGGED),
        (unanswered, [200, 0], proof_module.UNANSWERED),
    ):
        with pytest.raises(proof_module.NotMeasured) as refused:
            await log.of(answers)
        assert str(refused.value) == why


async def test_without_the_marker_a_run_still_stops_at_the_items_of_another() -> None:
    """As with a run of an earlier version of the script, which takes no marker."""

    apim = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS)
    first, second = (_fixture(apim, proof_module.Names.new()) for _ in range(2))
    for run in (first, second):
        await run.require_untouched_gateway()
    for run in (first, second):
        await run.create(ORIGIN, KEY)
    for run, other in ((first, second), (second, first)):
        with pytest.raises(proof_module.ProofFailed, match=other.names.pool) as refused:
            await run.require_untouched_gateway(written=True)
        assert run.names.pool not in str(refused.value)
        # By now this run has written its own items.
        assert "Nothing was changed" not in str(refused.value)
    assert await first.remove() == []
    await second.require_untouched_gateway(written=True)
    assert await second.remove() == []


async def test_a_run_whose_name_is_taken_stops_before_it_writes() -> None:
    """It would otherwise replace what an earlier run left, and then remove it as its own."""

    apim = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS)
    await _fixture(apim).create(ORIGIN, KEY)
    written = len(apim.write_paths("PUT"))

    with pytest.raises(proof_module.ProofFailed, match=NAMES.pool) as refused:
        await _fixture(apim).require_untouched_gateway()

    assert "Nothing was changed" in str(refused.value)
    assert (len(apim.write_paths("PUT")), apim.write_paths("DELETE")) == (written, [])


async def test_part_of_a_log_is_not_read_as_all_of_it() -> None:
    rows = [[400, False, 0, 0], [400, False, 0, 0]]
    error = {"code": "PartialError", "message": "The query stopped early."}

    assert await _log(rows, error=error).read() is None
    assert len(await _log(rows).read()) == 2


@pytest.mark.parametrize("times", [(None, None), (900, None), (None, 200)])
async def test_a_large_call_without_a_time_is_not_measured(times: tuple[Any, Any]) -> None:
    with pytest.raises(proof_module.NotMeasured, match="no time"):
        await proof_module.large_call_times(_log([[200, True, *times]]), _called([200], []))


class FakeCallLog(proof_module.CallLog):  # type: ignore[misc,name-defined]
    """The gateway's log, once it has the calls."""

    asked: list[str]

    async def of(self, answers: list[int]) -> list[Any]:
        self.asked.append(self.query.split('ApiId == "')[1].split('"')[0])
        return [proof_module.Logged(code, code == 200, 900, 200) for code in answers]


@pytest.mark.parametrize(
    "broken",
    [
        "", "respaces", "echo", "neighbor", "lost", "lost late", "lost unread", "lost last",
        "no chat", "shallow",
    ],
)
async def test_a_whole_run_reports_each_check_and_leaves_nothing(
    broken: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    apim = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS)

    @asynccontextmanager
    async def credential() -> AsyncIterator[FakeCredential]:
        yield FakeCredential()

    held = f"namedValues/{guard_module.MARKER}"
    other = guard_module.RunGuard(
        build_arm_client(apim), ApimResourceId.parse(RESOURCE_ID), "ffffffff", "measure_body_size"
    )

    async def no_wait(taken: datetime) -> None:
        waited.append(taken)

    async def unread(_self: Any) -> bool:
        return False

    async def load(*args: Any) -> str:
        assert args[-1] == waited[0]
        if broken == "lost late":
            apim.written[held]["properties"]["value"] = "ffffffff other now"
            return "Capacity was at most 1% before and 2% during."
        if broken == "lost unread":
            monkeypatch.setattr(guard_module.RunGuard, "is_held_after_all", unread)
            return "Capacity was at most 1% before and 2% during."
        # By now its items are gone, but another run would still add to the load it's reading.
        assert ("DELETE", f"apis/{NAMES.pool}") in apim.writes
        with pytest.raises(guard_module.GatewayBusy, match=NAMES.run):
            await other.take()
        return "Capacity was at most 1% before and 2% during."

    if broken == "lost last":
        release = guard_module.RunGuard.release

        async def then_taken(self: Any) -> bool:
            # The load has been read by now, and counted.
            apim.written[held]["properties"]["value"] = "ffffffff other now"
            gone: bool = await release(self)
            return gone

        monkeypatch.setattr(guard_module.RunGuard, "release", then_taken)

    waited: list[datetime] = []
    monkeypatch.setattr(proof_module, "a_whole_minute_since", no_wait)
    if broken == "lost":
        arrives = proof_module.Proof.a_large_body_arrives

        async def then_lost(self: Any) -> str:
            said: str = await arrives(self)
            apim.written[held]["properties"]["value"] = "ffffffff other now"
            return said

        monkeypatch.setattr(proof_module.Proof, "a_large_body_arrives", then_lost)
    if broken == "no chat":
        apim.fail_write(f"apis/{NAMES.model('chat')}/policies/policy", 400)
    client = httpx.AsyncClient(transport=FakeGateway(apim, broken))
    monkeypatch.setattr(proof_module, "HeldCredential", credential)
    monkeypatch.setattr(proof_module, "ArmClient", lambda _credential: build_arm_client(apim))
    # Its own client only: the fake API Management is called through another.
    calls = SimpleNamespace(AsyncClient=lambda **_options: client, HTTPError=httpx.HTTPError)
    monkeypatch.setattr(proof_module, "httpx", calls)
    monkeypatch.setattr(proof_module, "ApimCredentialClient", FakeKeys)
    monkeypatch.setattr(proof_module, "CallLog", FakeCallLog)
    monkeypatch.setattr(FakeCallLog, "asked", [], raising=False)
    monkeypatch.setattr(proof_module.Names, "new", lambda: NAMES)
    monkeypatch.setattr(proof_module, "gateway_load", load)
    path = tmp_path / "report.json"
    if broken == "neighbor":
        # Somebody else's change while it ran, which the comparison has to report.
        inventory = proof_module.Fixture.inventory

        async def changing(self: Any) -> dict[str, str]:
            own = await inventory(self)
            looks.append(held in apim.written)
            return own if any(NAMES.owns(item.split(" ")[-1]) for item in own) else next(changes)

        looks: list[bool] = []
        changes = iter([{}, {}, {"API other": "1"}, {}, {"API other": "2"}])
        monkeypatch.setattr(proof_module.Fixture, "inventory", changing)

    code = await proof_module.run(
        proof_module.parse(["--gateway", RESOURCE_ID, "--run", "--report", str(path)])
    )

    report = json.loads(path.read_text(encoding="utf-8"))
    unchanged = broken != "neighbor"
    assert (report["removed"], report["otherListedItemsUnchanged"]) == (True, unchanged)
    # The fake keeps a deleted API's operations, which API Management deletes with it.
    assert not [
        path for path in apim.written if NAMES.pool in path and "/operations/" not in path
    ]
    # It held the gateway while it ran, and let it go.
    if broken == "neighbor":
        # Everything it compares, it saw while no other run could change it.
        assert looks[0] is False and all(looks[1:])
    assert apim.writes[0] == ("PUT", held)
    assert report["heldTheGateway"] is not broken.startswith("lost")
    if broken.startswith("lost"):
        # Its own items are gone, but it can't vouch for the load. Another's marker stays.
        assert code == 1 and report["checks"][proof_module.LARGE] == "notRun"
        assert (held in apim.written) is (broken != "lost unread")
        return
    assert apim.writes[-1] == ("DELETE", held)
    assert "Everything it wrote is gone." in capsys.readouterr().out
    if broken == "echo":
        # Without a working control nothing is measured, so nothing passes or fails. The marker
        # doesn't depend on it.
        assert report["checks"].pop(proof_module.MARKED) == "confirmed"
        assert (code, set(report["checks"].values())) == (1, {"notRun"})
        return
    expected = dict.fromkeys(proof_module.CHECKS, "confirmed")
    steps = {step["step"]: step["result"] for step in report["steps"]}
    if broken == "shallow":
        # A limit that the gateway's own reader can't keep is a failed check, for each of the three.
        assert (code, report["checks"]) == (1, {**expected, proof_module.DEPTH: "failed"})
        said = [step["detail"] for step in report["steps"] if step["check"] == proof_module.DEPTH]
        assert sum("from the check for a model the pool has" in text for text in said) == 3
        return
    if broken == "no chat":
        # One policy the gateway refuses is a failed check, and the others are still proven.
        assert (code, report["checks"]) == (1, {**expected, proof_module.GOVERNED: "failed"})
        assert set(report["policies"]) == {"poolBeforeTheChange", "pool", "claude"}
        assert steps["US-only Claude: never forwarded"] == "confirmed"
        return
    if broken == "neighbor":
        # Every check passed, but the run can't vouch for the rest of the gateway.
        assert (code, report["checks"]) == (1, expected)
        return
    if broken:
        # Its new policy never sends what was expected, so the checks of it fail.
        assert code == 1 and report["checks"][proof_module.FIXED] != "confirmed"
        return
    assert (code, report["checks"]) == (0, expected)
    # Each API's calls are looked up in its own log.
    kinds = [NAMES.model(model.kind) for model in proof_module.MODELS]
    assert set(FakeCallLog.asked) == {NAMES.pool, *kinds}
    # What the gateway saved is what this version writes, in any run.
    before = report["policies"].pop("poolBeforeTheChange")
    assert report["policies"] == proof_module.digests() and before != report["policies"]["pool"]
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


async def test_a_large_call_waits_for_a_whole_minute_of_its_own(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    monkeypatch.setattr(proof_module, "asyncio", SimpleNamespace(sleep=sleep))
    now = datetime.now(UTC)
    await proof_module.a_whole_minute_since(now)
    await proof_module.a_whole_minute_since(now - timedelta(minutes=2))

    # Until the end of the first minute that starts after it took the gateway.
    assert 60 - 1 <= waits[0] <= 120 and waits[1] == 0


async def test_only_the_marker_itself_is_left_out_of_the_comparison() -> None:
    apim = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS)
    arm, name = build_arm_client(apim), guard_module.MARKER
    listed = {"namedValues", "backends"}

    async def items(url: str, **_options: Any) -> list[dict[str, Any]]:
        return [{"name": name}] if url.rsplit("/", 1)[-1] in listed else []

    arm.list = items
    fixture = proof_module.Fixture(arm, ApimResourceId.parse(RESOURCE_ID), NAMES)
    assert set(await fixture.inventory()) == {f"backend {name}"}


async def test_the_load_step_compares_the_call_with_the_minutes_before() -> None:
    at = datetime(2026, 12, 23, 15, 0, 30, tzinfo=UTC)
    since = datetime(2026, 12, 23, 14, 57, 30, tzinfo=UTC)
    # An earlier run's load, from before this one held the gateway, isn't compared.
    points = {"14:56": 90, "14:57": 80, "14:58": 20, "14:59": 24, "15:00": 41, "15:01": 30}

    class Metrics:
        """As Azure documents them. What a tier doesn't have reads 0, or is refused."""

        def __init__(self, tier: str) -> None:
            self.tier = tier

        async def get(self, _url: str, *, params: dict[str, str]) -> dict[str, Any]:
            asked = params["metricnames"], params["aggregation"]
            if self.tier == "refused" and asked[0] != "Capacity":
                raise proof_module.DomainError("This tier has no such metric.")
            has = ("Capacity", "Average")
            if self.tier == "StandardV2":
                has = ("MemoryPercent_Gateway", "Maximum")
            data = [
                {
                    "timeStamp": f"2026-12-23T{minute}:00Z",
                    asked[1].lower(): value if asked == has else 0,
                }
                for minute, value in points.items()
            ]
            return {"value": [{"timeseries": [{"data": data}]}]}

    for tier, said in (
        ("Developer", "Capacity, averaged"), ("refused", "Capacity, averaged"),
        ("StandardV2", "Memory use"),
    ):
        load = await proof_module.gateway_load(Metrics(tier), RESOURCE_ID, at, since)
        assert load.startswith(said)
        assert "24.0% in the minutes before, and 41.0%" in load
    # Azure shows 0 for a figure it doesn't have, so 0 all the time isn't a reading.
    points.update(dict.fromkeys(points, 0))
    with pytest.raises(proof_module.NotMeasured):
        await proof_module.gateway_load(Metrics("Developer"), RESOURCE_ID, at, since)
    points.clear()
    with pytest.raises(proof_module.NotMeasured):
        await proof_module.gateway_load(Metrics("Developer"), RESOURCE_ID, at, since)
