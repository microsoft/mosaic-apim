"""What the size measurement writes, sends and reports, before it goes near a gateway.

Its changed checks run here as C# with the real JSON.NET, so a jump that lost its place, or a check
that hid why it stopped, would show.
"""

import importlib
import json
import sys
import xml.etree.ElementTree as ET
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from apim_double import CONTRIBUTOR_PERMISSIONS, RESOURCE_ID, FakeApim, FakeCredential
from conftest import build_arm_client
from json_net import Steps, run_expressions
from mosaic_api.integrations.body_fields import REFUSE
from test_verify_pool_body import ORIGIN, FakeGateway, FakeKeys

sys.path.append(str(Path(__file__).parents[3]))
measure = importlib.import_module("scripts.measure_body_size")
KB = measure.KB


def _checks(api_policy: str) -> list[tuple[str, str]]:
    """A policy's checks of the body. Only a gateway has the time since the call began."""

    return [
        (step.get("name", ""), step.get("value", "").replace("context.Elapsed", "TimeSpan.Zero"))
        for step in ET.fromstring(api_policy).findall("inbound/set-variable")
    ]


def test_the_jump_reads_every_body_as_today_does_and_a_failure_says_where(tmp_path: Path) -> None:
    written = measure.policies()
    published = _checks(measure.proof.policies()[1])
    jumping, today = (_checks(written[name][1]) for name in (measure.JUMPING, measure.TODAY))
    model = '{"model":"proof-renamed",'
    whole = [
        model + measure.image_rest(5000),
        model + measure.code_rest(5000),
        r'{"a":"","b":"\\","c":"\"","d":"\\\"","e":"\u0022","model":"proof-renamed","f":"x\\"}',
        '{ "messages":[{"model":"nested"}], "inference_geo" : "global" , "model" : "m" }',
    ]
    doubled = '{"model":"one","model":"two","x":"\\""}'
    cut_off = '{"model":"one","x":"never ends'
    bodies = [*whole, doubled, cut_off]

    given = run_expressions(
        tmp_path,
        [Steps(body, checks) for body in bodies for checks in (published, jumping, today)],
    )

    results = [given[index : index + 3] for index in range(0, len(given), 3)]
    for as_published, with_jump, as_today in results[: len(whole)]:
        assert REFUSE not in as_published
        assert as_published == with_jump == as_today
    assert results[len(whole)] == [[REFUSE] * 2] * 3
    as_published, *reported = results[-1]
    assert as_published == [REFUSE] * 2
    for values in reported:
        assert all(
            value.startswith("unfinished while reading the body, 0 ms into the call: ")
            for value in values
        )


def test_only_the_check_and_a_label_differ_from_what_mosaic_publishes() -> None:
    published = ET.fromstring(measure.proof.policies()[1])
    for name in (measure.JUMPING, measure.TODAY):
        changed = ET.fromstring(measure.policies()[name][1])
        inbound, outbound = changed.find("inbound"), changed.find("outbound")
        assert inbound is not None and outbound is not None
        steps = [step.get("name") for step in inbound.findall("set-variable")]
        assert steps == [step.get("name") for step in published.findall("inbound/set-variable")]
        told = inbound[list(inbound).index(inbound.findall("set-variable")[-1]) + 1]
        assert told.find("when/return-response/set-status[@code='500']") is not None
        inbound.remove(told)
        assert outbound[-1].get("name") == measure.POLICY_HEADER
        outbound.remove(outbound[-1])
        for step in (*inbound.findall("set-variable"), *published.findall("inbound/set-variable")):
            step.set("value", "")
        assert ET.canonicalize(ET.tostring(changed, encoding="unicode"), strip_text=True) == (
            ET.canonicalize(ET.tostring(published, encoding="unicode"), strip_text=True)
        )
    for _fragment, api_policy in measure.policies().values():
        backend = ET.fromstring(api_policy).find("backend")
        assert backend is not None and len(backend) == 1


class SizedGateway(FakeGateway):
    """Answers with the body and the policy's label, and today's gives up above 1 KB."""

    def __init__(self, apim: FakeApim, broken: str) -> None:
        super().__init__(apim, broken)
        self.answered: list[int] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.split("/")[1] == measure.proof.ECHO:
            return await super().handle_async_request(request)
        reply = self._pool((await request.aread()).decode())
        self.answered.append(reply.status_code)
        return reply

    def _pool(self, body: str) -> httpx.Response:
        policy = self._written(f"apis/{measure.proof.NAME}/policies/policy")
        label = policy.findtext("outbound/set-header[last()]/value", "")
        if label == measure.TODAY and len(body) > 1300:
            reason = f"unfinished at {ORIGIN}/x 00000000-1111-2222-3333-444444444444"
            return httpx.Response(500, text=reason)
        arrived = body.replace("proof-renamed", "member-a")
        if label == measure.BEFORE:
            arrived = json.dumps(json.loads(arrived), indent=2)
        elif self.broken == "respaces":
            arrived = arrived.replace(": ", ":")
        return httpx.Response(
            200, content=arrived.encode(), headers={measure.POLICY_HEADER: label}
        )


@pytest.mark.parametrize("broken", ["", "respaces", "unsaved"])
async def test_a_run_keeps_every_answer_and_leaves_nothing(
    broken: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    apim = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS)
    gateway = SizedGateway(apim, broken)
    reads: list[int] = []

    @asynccontextmanager
    async def credential() -> AsyncIterator[FakeCredential]:
        yield FakeCredential()

    async def rows(*_args: Any) -> list[list[int]]:
        # The log is behind at first.
        reads.append(1)
        held = gateway.answered if len(reads) > 1 else gateway.answered[:2]
        return [[status, 100 + index, 50 + index] for index, status in enumerate(held)]

    async def no_wait(_seconds: float) -> None:
        return None

    ticks = iter(range(100_000))
    monkeypatch.setattr(measure, "IMAGE_SIZES", (KB, 2 * KB, 4 * KB))
    monkeypatch.setattr(measure, "CODE_SIZE", KB)
    monkeypatch.setattr(measure, "log_rows", rows)
    monkeypatch.setattr(measure.proof, "SETTLE_SECONDS", 30)
    monkeypatch.setattr(measure.time, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(measure.asyncio, "sleep", no_wait)
    monkeypatch.setattr(measure.proof, "HeldCredential", credential)
    monkeypatch.setattr(measure, "ArmClient", lambda _credential: build_arm_client(apim))
    monkeypatch.setattr(measure, "ApimCredentialClient", FakeKeys)
    client = httpx.AsyncClient(transport=gateway)
    calls = SimpleNamespace(
        AsyncClient=lambda **_options: client, HTTPError=httpx.HTTPError, Response=httpx.Response
    )
    monkeypatch.setattr(measure, "httpx", calls)
    if broken == "unsaved":
        # The first policy goes on with the pool. The one after it, before 274, is saved too.
        apim.fail_write_after(f"apis/{measure.proof.NAME}/policies/policy", 2, 400)
    path = tmp_path / "report.json"

    code = await measure.run(
        measure.parse(["--gateway", RESOURCE_ID, "--run", "--report", str(path)])
    )

    report = json.loads(path.read_text(encoding="utf-8"))
    assert (report["removed"], report["otherItemsUnchanged"]) == (True, True)
    assert "Everything it wrote is gone." in capsys.readouterr().out
    sent = [call for call in report["calls"] if call["body"] != "settling"]
    found = [(call["policy"], call["body"], call["status"], call["arrived"]) for call in sent]
    images = ("image, 1 KB", "image, 2 KB", "image, 4 KB")
    expected = [(measure.BEFORE, body, 200, True) for body in (*images, "code, 1 KB")]
    if broken:
        # Neither a policy that never settles nor one that isn't saved is measured as another.
        assert (code, found) == (1, expected)
        assert [note.split(":")[0] for note in report["notes"]] == [measure.JUMPING, measure.TODAY]
        return
    expected += [(measure.JUMPING, body, 200, True) for body in (*images, "code, 1 KB")]
    # A larger image isn't sent once one hasn't arrived.
    expected += [
        (measure.TODAY, images[0], 200, True),
        (measure.TODAY, images[1], 500, False),
        (measure.TODAY, "code, 1 KB", 200, True),
    ]
    assert (code, found, report["notes"]) == (0, expected, [])
    assert sent[-2]["answer"] == "unfinished at <address> <id>"
    assert all(call["gateway_ms"] >= 100 and call["own_ms"] >= 50 for call in report["calls"])
    assert len(reads) == 2
    assert "https://" not in path.read_text(encoding="utf-8")


def test_the_log_is_only_used_when_it_holds_exactly_these_calls() -> None:
    made = [measure.Measured("p", "b", status, True, 1.0) for status in (200, 0, 400)]

    assert not measure.add_gateway_times(made, [[200, 1, 1]])
    assert not measure.add_gateway_times(made, [[200, 1, 1], [200, 2, 2]])
    assert measure.add_gateway_times(made, [[200, 1, 1], [400, 9, 8]])
    # A call without an answer has no row to go with it.
    assert [call.own_ms for call in made] == [1, None, 8]


async def test_without_run_nothing_is_written(monkeypatch: pytest.MonkeyPatch) -> None:
    apim = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS)

    @asynccontextmanager
    async def credential() -> AsyncIterator[FakeCredential]:
        yield FakeCredential()

    async def rows(*_args: Any) -> list[list[int]]:
        return []

    monkeypatch.setattr(measure.proof, "HeldCredential", credential)
    monkeypatch.setattr(measure, "ArmClient", lambda _credential: build_arm_client(apim))
    monkeypatch.setattr(measure, "log_rows", rows)

    assert await measure.run(measure.parse(["--gateway", RESOURCE_ID])) == 0
    assert apim.write_paths("PUT") == [] and apim.write_paths("DELETE") == []
