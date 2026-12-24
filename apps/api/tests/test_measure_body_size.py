"""What the size measurement writes, sends and reports, before it goes near a gateway.

Its policies are the ones MOSAIC publishes, and ``test_body_fields`` runs those as C#.
"""

import importlib
import itertools
import json
import re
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
from conftest import build_arm_client
from mosaic_api.domain import ApimResourceId
from mosaic_api.integrations.body_fields import SCAN_VARIABLE
from test_verify_pool_body import NAMES, ORIGIN, FakeGateway, FakeKeys

sys.path.append(str(Path(__file__).parents[3]))
measure = importlib.import_module("scripts.measure_body_size")
guard_module = importlib.import_module("scripts.proof_guard")
KB = measure.KB


def test_only_a_label_differs_from_what_mosaic_publishes() -> None:
    fragment, api_policy = measure.policies(NAMES)[measure.TODAY]
    published_fragment, published = measure.proof.policies(NAMES)
    changed = ET.fromstring(api_policy)
    labelled = ET.fromstring(fragment)
    for part in (changed, labelled):
        for refusal in part.iter("return-response"):
            # Every answer has the label: a refusal, a reply, and an error the gateway raises.
            assert [item.tag for item in refusal][:2] == ["set-status", "set-header"]
            assert refusal[1].get("name") == measure.POLICY_HEADER
    for name in ("outbound", "on-error"):
        section = changed.find(name)
        assert section is not None and section[-1].get("name") == measure.POLICY_HEADER
    assert len(list(changed.iter("return-response"))) == 2
    for part, before in ((changed, published), (labelled, published_fragment)):
        for parent in list(part.iter()):
            for item in parent.findall(f"set-header[@name='{measure.POLICY_HEADER}']"):
                assert item.findtext("value") == measure.TODAY
                parent.remove(item)
        assert ET.canonicalize(ET.tostring(part, encoding="unicode"), strip_text=True) == (
            ET.canonicalize(before, strip_text=True)
        )


def test_the_policy_without_the_names_check_is_todays_in_everything_else() -> None:
    without, today = (measure.policies(NAMES)[label] for label in (measure.WITHOUT, measure.TODAY))

    def unlabelled(part: str) -> str:
        return ET.canonicalize(part, strip_text=True).replace(measure.WITHOUT, measure.TODAY)

    assert unlabelled(without[1]) == unlabelled(today[1])
    fragment = ET.fromstring(today[0])
    check = [step for step in fragment if SCAN_VARIABLE in ET.tostring(step, "unicode")]
    # The check, and the step with its refusals.
    assert [step.tag for step in check] == ["set-variable", "choose"]
    for step in check:
        fragment.remove(step)
    assert unlabelled(without[0]) == unlabelled(ET.tostring(fragment, "unicode"))


class SizedGateway(FakeGateway):
    """Answers with the body and the policy's label, and today's can give up above 1 KB.

    It runs the pool with one deployment for each model as the proof's own fake does.
    """

    def __init__(self, apim: FakeApim, broken: str, *, gives_up: bool) -> None:
        super().__init__(apim, broken)
        self.gives_up = gives_up
        self.answered: list[int] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.split("/")[1] == NAMES.echo:
            return await super().handle_async_request(request)
        policy = ET.tostring(self._written(f"apis/{NAMES.pool}/policies/policy"), "unicode")
        if measure.POLICY_HEADER in policy:
            reply = self._pool((await request.aread()).decode())
        else:
            reply = await super().handle_async_request(request)
            if self.broken == "retries" and reply.status_code == 429:
                reply = httpx.Response(503)
        self.answered.append(reply.status_code)
        return reply

    def _pool(self, body: str) -> httpx.Response:
        policy = self._written(f"apis/{NAMES.pool}/policies/policy")
        label = policy.findtext("outbound/set-header[last()]/value", "")
        if self.gives_up and label == measure.TODAY and len(body) > 1300:
            if self.broken == "unanswered":
                raise httpx.ReadTimeout("lost")
            if self.broken == "refuses itself":
                return httpx.Response(413, text="Too large for the gateway.")
            refusals = policy.findall(".//return-response/set-header")
            [named, *_] = [item for item in refusals if item.get("name") == measure.POLICY_HEADER]
            said = {measure.POLICY_HEADER: named.findtext("value", "")}
            return httpx.Response(500, text=f"See {ORIGIN}/x", headers=said)
        arrived = body.replace("proof-renamed", "member-a")
        if label == measure.BEFORE:
            arrived = json.dumps(json.loads(arrived), indent=2)
        elif self.broken == "respaces":
            arrived = arrived.replace(": ", ":")
        return httpx.Response(
            200, content=arrived.encode(), headers={measure.POLICY_HEADER: label}
        )


@pytest.mark.parametrize(
    ("compare", "broken"),
    [
        *(
            ("sizes", broken)
            for broken in (
                "", "respaces", "unsaved", "unlogged", "uncompared", "refuses itself",
                "unanswered", "lost",
            )
        ),
        *(("names", broken) for broken in ("", "one refused", "retries", "no load")),
    ],
)
async def test_a_run_keeps_every_answer_and_leaves_nothing(
    compare: str,
    broken: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    apim = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS)
    gateway = SizedGateway(apim, broken, gives_up=compare == "sizes")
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
            [f"T{index:03}", f"id-{index}", status, 100 + index, 50 + index, stopped]
            for index, status in enumerate(held)
            for stopped in [said if status == 500 else ""]
        ]

    async def no_wait(_seconds: float) -> None:
        return None

    minutes = iter(datetime(2026, 12, 24, 15, minute, tzinfo=UTC) for minute in range(60))

    async def next_minute() -> datetime:
        return next(minutes)

    async def load_by_minute(
        _arm: Any, _resource: str, start: datetime, end: datetime
    ) -> tuple[str, dict[datetime, float]]:
        every = range(round((end - start).total_seconds() / 60))
        found = {start + timedelta(minutes=late): 10.0 + late for late in every}
        if broken == "no load":
            found.popitem()
        return "Capacity", found

    ticks = iter(range(100_000))
    monkeypatch.setattr(measure, "next_minute", next_minute)
    monkeypatch.setattr(measure.proof, "load_by_minute", load_by_minute)
    monkeypatch.setattr(measure, "IMAGE_SIZES", (KB, 2 * KB, 4 * KB))
    monkeypatch.setattr(measure, "CODE_SIZE", KB)
    few = {
        "sizes": ((measure.BEFORE, 1), (measure.TODAY, 2)),
        "names": ((measure.WITHOUT, 2), (measure.TODAY, 2), (measure.WITHOUT, 2)),
    }
    monkeypatch.setattr(measure, "COMPARISONS", few)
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
    if broken == "one refused":
        # After that first one come the three that are measured.
        apim.fail_write_after(f"apis/{NAMES.pool}/policies/policy", 4, 400)
    if broken != "unlogged":
        await measure.proof.ApimWriter(
            build_arm_client(apim), ApimResourceId.parse(RESOURCE_ID)
        ).put_azure_monitor_logger()
    if broken == "uncompared":
        remove = measure.proof.Fixture.remove

        async def then_lost(self: Any) -> list[str]:
            left: list[str] = await remove(self)
            apim.fail_always("products", 500)
            return left

        monkeypatch.setattr(measure.proof.Fixture, "remove", then_lost)
    path = tmp_path / "report.json"
    held, before, looks = f"namedValues/{guard_module.MARKER}", len(apim.writes), []
    other = guard_module.RunGuard(
        build_arm_client(apim), ApimResourceId.parse(RESOURCE_ID), "ffffffff", "verify_pool_body"
    )
    inventory = measure.proof.Fixture.inventory

    async def looking(self: Any) -> dict[str, str]:
        looks.append(held in apim.written)
        if looks[-1]:
            with pytest.raises(guard_module.GatewayBusy, match="in use by run"):
                await other.take()
        found: dict[str, str] = await inventory(self)
        return found

    monkeypatch.setattr(measure.proof.Fixture, "inventory", looking)
    if broken == "lost":
        use = measure.proof.Fixture.use

        async def then_taken(self: Any, *written: Any) -> Any:
            apim.written[held]["properties"]["value"] = "eeeeeeee another_script now"
            return await use(self, *written)

        monkeypatch.setattr(measure.proof.Fixture, "use", then_taken)

    code = await measure.run(
        measure.parse(
            ["--gateway", RESOURCE_ID, "--run", "--report", str(path), "--compare", compare]
        )
    )

    report = json.loads(path.read_text(encoding="utf-8"))
    assert (report["removed"], report["otherListedItemsUnchanged"]) == (
        True, broken != "uncompared"
    )
    printed = capsys.readouterr().out
    assert "Everything it wrote is gone." in printed
    # It held the gateway from its first write to its last comparison, and then let it go.
    assert apim.writes[before] == ("PUT", held)
    if broken == "lost":
        # Its own items are gone, and the other run's marker isn't.
        assert code == 1 and measure.proof.LOST in report["notes"]
        assert report["heldTheGateway"] is False
        assert ("DELETE", held) not in apim.writes and held in apim.written
        return
    assert apim.writes[-1] == ("DELETE", held)
    assert len(looks) > 2 and looks == [False, *[True] * (len(looks) - 1)]
    assert report["heldTheGateway"] is True
    sent = [call for call in report["calls"] if call["body"] != "settling"]
    found = [(call["policy"], call["body"], call["status"], call["arrived"]) for call in sent]
    images = ("image, 1 KB", "image, 2 KB", "image, 4 KB")
    [one] = [step for step in report["steps"] if step["check"] == measure.ONE_CHECK]
    if compare == "names":
        # The largest image only, through each policy in turn.
        turns = [measure.WITHOUT, measure.TODAY, measure.WITHOUT]
        assert found == [(turn, images[2], 200, True) for turn in turns for _ in range(2)]
        assert [turn["policy"] for turn in report["turns"]] == [measure.IDLE, *turns]
        assert [turn["minutes"] for turn in report["turns"]] == [1] * 4
        assert [bool(turn["middleOwnMs"]) for turn in report["turns"]] == [False, *[True] * 3]
        assert all(call["own_ms"] >= 50 for call in report["calls"])
        loads = [turn["loadPercent"] for turn in report["turns"]]
        if broken == "no load":
            assert (code, loads[-1], report["load"]) == (1, None, "")
            assert ["the gateway's load" in note for note in report["notes"]] == [True]
            return
        assert (loads, report["load"]) == ([10.0, 12.0, 14.0, 16.0], "Capacity")
        assert re.search(rf"^{measure.TODAY} +14\.0%$", printed, re.M)
        if broken:
            # Refused by API Management, or answered with something else than the 429.
            assert (code, one["result"]) == (1, "failed")
            assert ["wasn't confirmed" in note for note in report["notes"]] == [True]
            return
        assert (code, one["result"], report["notes"]) == (0, "confirmed", [])
        # What API Management accepted is MOSAIC's own text, with no label in it.
        mine = measure.proof.digest(NAMES, measure.one_deployment_each(NAMES))
        assert report["policies"][measure.ONE_CHECK] == mine
        return
    expected = [(measure.BEFORE, body, 200, True) for body in (*images, "code, 1 KB")]
    if broken in {"respaces", "unsaved"}:
        # Neither a policy that never settles nor one that isn't saved is measured as another.
        assert (code, found) == (1, expected)
        assert [note.split(":")[0] for note in report["notes"]] == [
            measure.TODAY, "The pool with one deployment for each model wasn't confirmed."
        ]
        assert one["result"] == "failed"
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
    if broken == "refuses itself":
        # The gateway's own refusal has no policy's name, so it isn't put down to today's.
        assert code == 1
        assert [call["status"] for call in sent if not call["answered_by"]] == [413, 413]
        assert sent[-3]["answer"] == f"{measure.UNNAMED_POLICY} Too large for the gateway."
        assert ["didn't answer some of its calls" in note for note in report["notes"]] == [True]
        return
    if broken == "unanswered":
        # Its record can't be told from the others', so the log isn't waited for.
        assert (code, len(reads)) == (1, 0)
        assert [call["status"] for call in sent if not call["answered_by"]] == [0, 0]
        assert report["notes"][-1].endswith(f"missing. {measure.proof.UNANSWERED}")
        return
    if broken:
        # What couldn't be read afterward is named, and what was measured is still there.
        assert (code, found) == (1, expected)
        missing = {"unlogged": measure.proof.NOT_LOGGED, "uncompared": "couldn't be compared"}
        assert [missing[broken] in note for note in report["notes"]] == [True]
        assert len(reads) == (0 if broken == "unlogged" else 2)
        return
    assert (code, found, report["notes"]) == (0, expected, [])
    assert sent[-3]["answer"] == "See <address>"
    assert sent[-3]["stopped"] == "step=walk ms=9 reason=<id>"
    assert all(call["gateway_ms"] >= 100 and call["own_ms"] >= 50 for call in report["calls"])
    assert len(reads) == 2
    assert "https://" not in path.read_text(encoding="utf-8")


def test_the_log_is_only_used_when_it_holds_exactly_these_calls() -> None:
    def called(*statuses: int) -> list[Any]:
        return [measure.Measured("p", "b", status, True, 1.0) for status in statuses]

    def add(calls: list[Any], rows: list[list[Any]], *later: int) -> bool:
        return bool(
            measure.add_gateway_times(calls, rows, [*(call.status for call in calls), *later])
        )

    made = called(200, 400)
    first, last = ["T1", "x", 200, 1, 1, ""], ["T2", "y", 400, 9, 8, ""]
    assert not add(made, [first])
    assert not add(made, [first, ["T2", "y", 200, 2, 2, ""]])
    # With one time for both, their order says nothing. With one ID, a record is missing.
    assert not add(made, [first, ["T1", *last[1:]]])
    assert not add(made, [first, ["T2", "x", *last[2:]]])
    # A call without an answer may have a record, so the others' can't be told from it.
    assert not add(called(200, 0, 400), [first, last])
    assert not add(called(200, 0), [first, last])
    assert add(made, [first, last])
    assert [call.own_ms for call in made] == [1, 8]
    # The calls after the measured ones have to be there too, and get no times here.
    assert not add(called(200, 400), [first, last], 200)
    assert add(called(200, 400), [first, last, ["T3", "z", 200, 7, 7, ""]], 200)
    # The first call came before the gateway knew the API, so the log may not have it.
    late = called(401, 200, 400)
    assert add(late, [first, last])
    assert [call.own_ms for call in late] == [None, 1, 8]


async def test_a_turn_without_all_its_minutes_has_no_load(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    at = datetime(2026, 12, 24, 15, 0, tzinfo=UTC)
    load = {at + timedelta(minutes=late): 10.0 * late for late in range(1, 5)}

    async def load_by_minute(*_args: Any) -> tuple[str, dict[datetime, float]]:
        return "Capacity", load

    async def no_wait(_seconds: float) -> None:
        return None

    def turns() -> list[Any]:
        times = [at + timedelta(minutes=late) for late in (1, 2, 4)]
        return [measure.Turn("p", begun, ended, []) for begun, ended in itertools.pairwise(times)]

    monkeypatch.setattr(measure.proof, "load_by_minute", load_by_minute)
    monkeypatch.setattr(measure, "asyncio", SimpleNamespace(sleep=no_wait))
    whole = turns()
    assert await measure.add_loads(None, RESOURCE_ID, whole) == "Capacity"
    # The highest of a turn's own minutes, and nothing from the minute after it.
    assert [turn.load for turn in whole] == [10.0, 30.0]
    del load[at + timedelta(minutes=2)]
    partly = turns()
    assert await measure.add_loads(None, RESOURCE_ID, partly) == ""
    assert [turn.load for turn in partly] == [10.0, None]


async def test_a_turn_starts_with_a_minute(monkeypatch: pytest.MonkeyPatch) -> None:
    waited: list[float] = []

    async def wait(seconds: float) -> None:
        waited.append(seconds)

    monkeypatch.setattr(measure, "asyncio", SimpleNamespace(sleep=wait))
    now = datetime.now(UTC)
    start = await measure.next_minute()
    assert (start.second, start.microsecond) == (0, 0)
    assert now < start <= now + timedelta(minutes=1, seconds=1) and 0 < waited[0] <= 60


@pytest.mark.parametrize(
    ("reply", "arrived", "answer"),
    [
        (httpx.Response(200, content=b"<html>"), False, "Something else arrived, of 6 bytes."),
        (httpx.Response(200, content=b"{}"), False, measure.OTHER_POLICY),
        (httpx.Response(200, content=b'{"model":"member-a", "a":1}'), True, ""),
        (httpx.Response(500, content=b"No"), False, "No"),
        (httpx.Response(500, content=b"No"), False, f"{measure.OTHER_POLICY} No"),
        (httpx.Response(413, content=b"No"), False, f"{measure.UNNAMED_POLICY} No"),
    ],
)
async def test_an_answer_counts_only_from_the_policy_being_measured(
    reply: httpx.Response, arrived: bool, answer: str
) -> None:
    async def pool(_body: str) -> httpx.Response:
        return reply

    if not answer.startswith(measure.UNNAMED_POLICY):
        other = answer.startswith(measure.OTHER_POLICY)
        reply.headers[measure.POLICY_HEADER] = measure.TODAY if other else measure.BEFORE
    result = await measure.Measurement(SimpleNamespace(pool=pool)).send(
        measure.BEFORE, "body", '"a":1}'
    )
    assert (result.status, result.arrived, result.answer) == (reply.status_code, arrived, answer)


def test_the_log_query_finds_where_a_check_stopped() -> None:
    """The service refuses a pattern that isn't valid, and then nothing of the log can be read."""

    pattern = r'extract\(@"((?:[^"]|"")*)", 1, tostring\(TraceRecords\)\)'
    written = re.search(pattern, measure.LOG_QUERY)
    assert written is not None
    stopped = "step=walk ms=9 reason=Something went wrong."
    records = json.dumps([{"source": "mosaic", "message": f"mosaic-unfinished v=1 {stopped}"}])
    found = re.search(written[1].replace('""', '"'), records)
    assert found is not None and found[1] == stopped


async def test_it_writes_nothing_while_another_run_has_the_gateway(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    apim = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS)

    @asynccontextmanager
    async def credential() -> AsyncIterator[FakeCredential]:
        yield FakeCredential()

    monkeypatch.setattr(measure.proof, "HeldCredential", credential)
    monkeypatch.setattr(measure, "ArmClient", lambda _credential: build_arm_client(apim))
    held = f"namedValues/{guard_module.MARKER}"
    apim.seed(held, {"properties": {"value": "ffffffff verify_pool_body now"}})

    with pytest.raises(guard_module.GatewayBusy, match="ffffffff"):
        await measure.run(measure.parse(["--gateway", RESOURCE_ID, "--run"]))
    assert apim.writes == []


async def test_without_run_nothing_is_written(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    apim = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS)

    @asynccontextmanager
    async def credential() -> AsyncIterator[FakeCredential]:
        yield FakeCredential()

    async def rows(*_args: Any) -> list[list[Any]]:
        return []

    monkeypatch.setattr(measure.proof, "HeldCredential", credential)
    monkeypatch.setattr(measure, "ArmClient", lambda _credential: build_arm_client(apim))
    answers = iter([("Capacity", {datetime.now(UTC): 12.0}), ("", {})])

    async def load_by_minute(*_args: Any) -> Any:
        return next(answers)

    monkeypatch.setattr(measure.proof, "log_rows", rows)
    monkeypatch.setattr(measure.proof, "load_by_minute", load_by_minute)

    for said in (
        "Capacity was 12.0% to 12.0% in the last hour.",
        "Azure has no reading of its load for the last hour.",
    ):
        assert await measure.run(measure.parse(["--gateway", RESOURCE_ID])) == 0
        assert said in capsys.readouterr().out
    assert apim.write_paths("PUT") == [] and apim.write_paths("DELETE") == []
