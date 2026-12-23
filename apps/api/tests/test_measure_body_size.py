"""What the size measurement writes, sends and reports, before it goes near a gateway.

Its policies are the ones MOSAIC publishes, and ``test_body_fields`` runs those as C#.
"""

import importlib
import json
import re
import sys
import time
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
from test_verify_pool_body import NAMES, ORIGIN, FakeGateway, FakeKeys

sys.path.append(str(Path(__file__).parents[3]))
measure = importlib.import_module("scripts.measure_body_size")
KB = measure.KB


def test_only_a_label_differs_from_what_mosaic_publishes() -> None:
    fragment, api_policy = measure.policies(NAMES)[measure.TODAY]
    published_fragment, published = measure.proof.policies(NAMES)
    changed = ET.fromstring(api_policy)
    outbound = changed.find("outbound")
    assert outbound is not None and outbound[-1].get("name") == measure.POLICY_HEADER
    outbound.remove(outbound[-1])

    assert fragment == published_fragment
    assert ET.canonicalize(ET.tostring(changed, encoding="unicode"), strip_text=True) == (
        ET.canonicalize(published, strip_text=True)
    )


class SizedGateway(FakeGateway):
    """Answers with the body and the policy's label, and today's gives up above 1 KB."""

    def __init__(self, apim: FakeApim, broken: str) -> None:
        super().__init__(apim, broken)
        self.answered: list[int] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.split("/")[1] == NAMES.echo:
            return await super().handle_async_request(request)
        reply = self._pool((await request.aread()).decode())
        self.answered.append(reply.status_code)
        return reply

    def _pool(self, body: str) -> httpx.Response:
        policy = self._written(f"apis/{NAMES.pool}/policies/policy")
        label = policy.findtext("outbound/set-header[last()]/value", "")
        if label == measure.TODAY and len(body) > 1300:
            return httpx.Response(500, text=f"See {ORIGIN}/x")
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

    async def rows(*_args: Any) -> list[list[Any]]:
        # The log is behind at first.
        reads.append(1)
        held = gateway.answered if len(reads) > 1 else gateway.answered[:2]
        said = "step=walk ms=9 reason=00000000-1111-2222-3333-444444444444"
        return [
            [f"T{index:03}", status, 100 + index, 50 + index, said if status == 500 else ""]
            for index, status in enumerate(held)
        ]

    async def no_wait(_seconds: float) -> None:
        return None

    ticks = iter(range(100_000))
    monkeypatch.setattr(measure, "IMAGE_SIZES", (KB, 2 * KB, 4 * KB))
    monkeypatch.setattr(measure, "CODE_SIZE", KB)
    monkeypatch.setattr(measure, "TIMES", {measure.BEFORE: 1, measure.TODAY: 2})
    monkeypatch.setattr(measure.proof, "log_rows", rows)
    monkeypatch.setattr(measure.proof, "SETTLE_SECONDS", 30)
    # The scripts' own references, so nothing else in this process loses its clock.
    clock = SimpleNamespace(monotonic=lambda: next(ticks), time=time.time)
    waits = SimpleNamespace(sleep=no_wait)
    for script in (measure, measure.proof):
        monkeypatch.setattr(script, "time", clock)
        monkeypatch.setattr(script, "asyncio", waits)
    monkeypatch.setattr(measure.proof.Names, "new", lambda: NAMES)
    monkeypatch.setattr(measure.proof, "HeldCredential", credential)
    monkeypatch.setattr(measure, "ArmClient", lambda _credential: build_arm_client(apim))
    monkeypatch.setattr(measure, "ApimCredentialClient", FakeKeys)
    client = httpx.AsyncClient(transport=gateway)
    calls = SimpleNamespace(
        AsyncClient=lambda **_options: client, HTTPError=httpx.HTTPError, Response=httpx.Response
    )
    monkeypatch.setattr(measure, "httpx", calls)
    if broken == "unsaved":
        # The first policy goes on with the pool, and then again as the one before 274.
        apim.fail_write_after(f"apis/{NAMES.pool}/policies/policy", 2, 400)
    path = tmp_path / "report.json"

    code = await measure.run(
        measure.parse(["--gateway", RESOURCE_ID, "--run", "--report", str(path)])
    )

    report = json.loads(path.read_text(encoding="utf-8"))
    assert (report["removed"], report["otherListedItemsUnchanged"]) == (True, True)
    assert "Everything it wrote is gone." in capsys.readouterr().out
    sent = [call for call in report["calls"] if call["body"] != "settling"]
    found = [(call["policy"], call["body"], call["status"], call["arrived"]) for call in sent]
    images = ("image, 1 KB", "image, 2 KB", "image, 4 KB")
    expected = [(measure.BEFORE, body, 200, True) for body in (*images, "code, 1 KB")]
    if broken:
        # Neither a policy that never settles nor one that isn't saved is measured as another.
        assert (code, found) == (1, expected)
        assert [note.split(":")[0] for note in report["notes"]] == [measure.TODAY]
        return
    # A larger image isn't sent once one hasn't arrived.
    expected += [
        (measure.TODAY, images[0], 200, True),
        (measure.TODAY, images[0], 200, True),
        (measure.TODAY, images[1], 500, False),
        (measure.TODAY, images[1], 500, False),
        (measure.TODAY, "code, 1 KB", 200, True),
        (measure.TODAY, "code, 1 KB", 200, True),
    ]
    assert (code, found, report["notes"]) == (0, expected, [])
    assert sent[-3]["answer"] == "See <address>"
    assert sent[-3]["stopped"] == "step=walk ms=9 reason=<id>"
    assert all(call["gateway_ms"] >= 100 and call["own_ms"] >= 50 for call in report["calls"])
    assert len(reads) == 2
    assert "https://" not in path.read_text(encoding="utf-8")


def test_the_log_is_only_used_when_it_holds_exactly_these_calls() -> None:
    made = [measure.Measured("p", "b", status, True, 1.0) for status in (200, 0, 400)]

    first, last = ["T1", 200, 1, 1, ""], ["T2", 400, 9, 8, ""]
    assert not measure.add_gateway_times(made, [first])
    assert not measure.add_gateway_times(made, [first, ["T2", 200, 2, 2, ""]])
    # With one time for both, their order says nothing.
    assert not measure.add_gateway_times(made, [first, ["T1", *last[1:]]])
    assert measure.add_gateway_times(made, [first, last])
    # A call without an answer has no row to go with it.
    assert [call.own_ms for call in made] == [1, None, 8]


def test_the_log_query_finds_where_a_check_stopped() -> None:
    """The service refuses a pattern that isn't valid, and then nothing of the log can be read."""

    pattern = r'extract\(@"((?:[^"]|"")*)", 1, tostring\(TraceRecords\)\)'
    written = re.search(pattern, measure.LOG_QUERY)
    assert written is not None
    stopped = "step=walk ms=9 reason=Something went wrong."
    records = json.dumps([{"source": "mosaic", "message": f"mosaic-unfinished v=1 {stopped}"}])
    found = re.search(written[1].replace('""', '"'), records)
    assert found is not None and found[1] == stopped


async def test_without_run_nothing_is_written(monkeypatch: pytest.MonkeyPatch) -> None:
    apim = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS)

    @asynccontextmanager
    async def credential() -> AsyncIterator[FakeCredential]:
        yield FakeCredential()

    async def rows(*_args: Any) -> list[list[Any]]:
        return []

    monkeypatch.setattr(measure.proof, "HeldCredential", credential)
    monkeypatch.setattr(measure, "ArmClient", lambda _credential: build_arm_client(apim))
    monkeypatch.setattr(measure.proof, "log_rows", rows)

    assert await measure.run(measure.parse(["--gateway", RESOURCE_ID])) == 0
    assert apim.write_paths("PUT") == [] and apim.write_paths("DELETE") == []
