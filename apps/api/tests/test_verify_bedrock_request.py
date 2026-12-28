"""The Bedrock request proof script, against a small gateway that runs the policies it writes.

The management calls go to the fake API Management. A call runs the fragment that holds, in
``policy_double``, and its log is what the script reads. So a pass shows the script measures what it
says and cleans up. It isn't evidence about a real gateway.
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
from mosaic_api.domain import ApimResourceId
from policy_double import Call, run_policy
from pydantic import SecretStr

# The pytest console entry point doesn't put the repository root on sys.path.
sys.path.append(str(Path(__file__).parents[3]))
proof_module = importlib.import_module("scripts.verify_bedrock_request")
guard_module = importlib.import_module("scripts.proof_guard")
cases = importlib.import_module("scripts.bedrock_requests")

RUN = "0a1b2c3d"
NAMES = proof_module.Names(RUN)
BEFORE, NOW = proof_module.FORMS
ORIGIN = "https://gateway.example.com"


class FakeGateway(httpx.AsyncBaseTransport):
    """Runs the policies the fake API Management holds and logs each call, or breaks one thing."""

    def __init__(self, apim: FakeApim, broken: str = "") -> None:
        self.apim, self.broken = apim, broken
        self.rows: list[list[Any]] = []
        self.large: list[int] = []
        # The calls today's policy let through, numbered or not.
        self.ok = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = (await request.aread()).decode()
        api = request.url.path.split("/")[1]
        if api == NAMES.echo:
            held = self.apim.written[f"namedValues/{NAMES.key}"]["properties"]["value"]
            known = request.headers["x-api-key"] == held
            return httpx.Response(200 if known else 401, content=body.encode())
        form = api.removeprefix(f"{NAMES.base}-")
        assert request.headers["ocp-apim-subscription-key"] == f"key-{form}"
        assert request.url.path == f"/{api}/anthropic/v1/messages"
        if self.broken == "drops" and "a comment" in _label(body):
            raise httpx.ConnectError("The connection was lost.")
        if self.broken == "drops early" and body == cases.ACCEPTED["cached and streamed"].body:
            raise httpx.ConnectError("The connection was lost.")
        fragment = ET.fromstring(
            self.apim.written[f"policyFragments/{api}"]["properties"]["value"]
        )
        headers = {
            name: value for name, value in request.headers.items() if name.startswith("anthropic")
        }
        answer = run_policy(
            fragment,
            Call(subscription=api, headers=headers, operation="messages", body=body),
        )
        status, recorded = answer.status, answer.trace.get("p", "") if answer.allowed else ""
        if form == NOW:
            if self.broken == "refuses more" and "stream" in body:
                status = 400
            if self.broken == "reads loosely" and _label(body) == "text after the request":
                status = 200
            if self.broken == "says never" and recorded:
                recorded = "0"
            if self.broken == "says nothing":
                recorded = ""
            if self.broken == "misreads a mark" and _label(body) == "a byte-order mark":
                recorded = "1"
        if self.broken == "both read loosely" and _label(body) == "single quotes":
            status, recorded = 200, "0" if form == NOW else ""
        if self.broken == f"fails a large one {form}" and len(body) >= proof_module.SIZES[-1]:
            status, recorded = 500, ""
        reached = status == 200 or (self.broken == "forwards" and status == 400)
        self.ok += form == NOW and status == 200
        if (case := request.headers.get("x-mosaic-proof-case")) is not None:
            total: int | None = 140 if form == NOW else 130
            # The log has no backend time for the first large call.
            if self.broken == "untimed" and len(body) > 1000:
                self.large.append(int(case))
            backend = None if self.broken == "untimed" and self.large[:1] == [int(case)] else 90
            self.rows.append(
                [int(case), f"id-{len(self.rows)}", status, reached, total, backend, 10, recorded]
            )
        content = answer.forwarded if status == 200 else answer.body
        if self.broken == "respaces" and form == NOW:
            content = content.replace(" ", "")
        return httpx.Response(status, content=content.encode())

    async def query(self, _http: Any, _credential: Any, _resource: str, text: str) -> Any:
        if text.startswith("datatable"):
            return [[2, 30, 12]]
        if "cacheFreeRequests = countif" in text:
            return [[self.ok, *((1, 10, 2) if self.broken == "makes up tokens" else (0, 0, 0))]]
        if self.broken == "unread":
            return None
        rows = self.rows[:-1] if self.broken == "late" else self.rows
        # Azure can store a record twice.
        return [*rows, *rows[:1]]


def _label(body: str) -> str:
    return next((label for label, sent in cases.COMPARED.items() if sent.body == body), "")


class FakeKeys:
    def __init__(self, *_: Any) -> None:
        pass

    async def read_key(self, name: str, api: str, _which: str) -> SecretStr:
        assert name == api
        return SecretStr(f"key-{name.removeprefix(f'{NAMES.base}-')}")


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    """Small large bodies, and no long wait for a log that never has every call."""

    monkeypatch.setattr(proof_module, "SIZES", (1000, 2000))
    monkeypatch.setattr(proof_module, "SETTLE_SECONDS", 1)
    monkeypatch.setattr(proof_module, "LOG_WAIT_SECONDS", 0)
    monkeypatch.setattr(proof_module, "LOG_PAUSE_SECONDS", 0)


def _fixture(apim: FakeApim, names: Any = NAMES) -> Any:
    return proof_module.Fixture(build_arm_client(apim), ApimResourceId.parse(RESOURCE_ID), names)


async def _run(
    monkeypatch: pytest.MonkeyPatch, apim: FakeApim, broken: str = "", *arguments: str
) -> int:
    gateway = FakeGateway(apim, broken)
    client = httpx.AsyncClient(transport=gateway)

    @asynccontextmanager
    async def credential() -> AsyncIterator[FakeCredential]:
        yield FakeCredential()

    async def can_log(_self: Any) -> bool:
        return broken != "no logger"

    monkeypatch.setattr(proof_module, "HeldCredential", credential)
    monkeypatch.setattr(proof_module, "ArmClient", lambda _credential: build_arm_client(apim))
    # Its own client only: the fake API Management is called through another.
    monkeypatch.setattr(proof_module, "httpx", SimpleNamespace(
        AsyncClient=lambda **_options: client, HTTPError=httpx.HTTPError
    ))
    monkeypatch.setattr(proof_module, "ApimCredentialClient", FakeKeys)
    monkeypatch.setattr(proof_module, "log_rows", gateway.query)
    monkeypatch.setattr(proof_module, "new_run", lambda: RUN)
    monkeypatch.setattr(proof_module.Fixture, "can_log", can_log)
    given = proof_module.parse(["--gateway", RESOURCE_ID, *(arguments or ("--run",))])
    code: int = await proof_module.run(given)
    return code


def _left(apim: FakeApim) -> list[str]:
    # The fake keeps a deleted API's operations and diagnostics, which API Management deletes too.
    return [
        path for path in apim.written
        if NAMES.base in path and "/operations/" not in path and "/diagnostics/" not in path
    ]


# -- the policies ---------------------------------------------------------------------------------


def test_the_two_policies_differ_only_in_the_check_and_its_record() -> None:
    fragment, _ = proof_module.policies(NAMES, NOW)
    old, new = ET.fromstring(proof_module.before(fragment)), ET.fromstring(fragment)
    marked = proof_module.REQUEST_VARIABLE
    assert marked not in ET.tostring(old, "unicode")

    def rest(root: ET.Element) -> list[str]:
        """Every element's own text but the check, its refusal's condition, and its record."""

        lines = []
        for item in root.iter():
            values = [item.tag, item.text or "", *item.attrib.values()]
            if marked in " ".join(item.attrib.values()) and item.tag != "when":
                continue
            lines.append(" ".join(
                "the check" if marked in value or 'body["max_tokens"]' in value else value
                for value in values if "mosaic-attribution" not in value
            ))
        return lines

    assert rest(old) == rest(new)
    [recorded] = [m.text for m in new.iter("message") if "mosaic-attribution" in (m.text or "")]
    [silent] = [m.text for m in old.iter("message") if "mosaic-attribution" in (m.text or "")]
    assert recorded == silent[:-1] + f' + " p=" + (string)context.Variables["{marked}"])'


# -- a whole run ----------------------------------------------------------------------------------


async def test_a_run_confirms_every_check_and_leaves_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    apim, path = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS), tmp_path / "report.json"

    code = await _run(monkeypatch, apim, "", "--run", "--report", str(path))

    report = json.loads(path.read_text(encoding="utf-8"))
    assert (code, report["checks"]) == (0, dict.fromkeys(proof_module.CHECKS, "confirmed"))
    assert not [step for step in report["steps"] if step["step"] not in proof_module.STEPS[
        step["check"]
    ]]
    assert report["removed"] and report["otherListedItemsUnchanged"] and report["heldTheGateway"]
    marker = f"namedValues/{guard_module.MARKER}"
    # It held the gateway while it ran, wrote only its own items, and let go last.
    assert (apim.writes[0], apim.writes[-1]) == (("PUT", marker), ("DELETE", marker))
    assert all(NAMES.base in path or path == marker for _, path in apim.writes)
    assert _left(apim) == [] and marker not in apim.written
    assert apim.dangling_references == []
    # Each odd body is reported as it was answered before and now, and none differs from what the
    # offline tests expect, because this gateway is the double they run in.
    [odd] = [step["detail"] for step in report["steps"] if step["step"] == "Odd bodies"]
    assert "text after the request: 400 before, 400 now;" in odd
    assert "a byte-order mark: 200 before, 200 now;" in odd and "(expected" not in odd
    [recorded] = [
        step["detail"] for step in report["steps"]
        if (step["check"], step["step"]) == ("cacheEvidence", "Recorded")
    ]
    let_through = [
        *cases.ACCEPTED.values(),
        *(request for request in cases.COMPARED.values() if request.answer == 200),
    ]
    large = len(proof_module.SIZES) * proof_module.REPEATS
    asked = sum(request.may_cache for request in let_through) + len(proof_module.SIZES)
    assert f"All {len(let_through) + large} calls" in recorded
    assert f"{asked} as 1 and {len(let_through) + large - asked} as 0" in recorded
    # Neither a key nor an address is in what gets published.
    text = path.read_text(encoding="utf-8")
    assert "https://" not in text and "key-" not in text


@pytest.mark.parametrize(
    ("broken", "check", "result"),
    [
        ("refuses more", "sameAnswers", "failed"),
        ("reads loosely", "sameAnswers", "failed"),
        ("both read loosely", "sameAnswers", "failed"),
        ("forwards", "sameAnswers", "failed"),
        ("respaces", "forwardedUnchanged", "failed"),
        ("says never", "cacheEvidence", "failed"),
        ("says nothing", "cacheEvidence", "failed"),
        ("misreads a mark", "cacheEvidence", "failed"),
        ("makes up tokens", "usageQuery", "failed"),
        ("drops", "sameAnswers", "notRun"),
        # Some of the accepted requests were never answered, so nothing arrived changed.
        ("drops early", "sameAnswers", "notRun"),
        ("drops early", "forwardedUnchanged", "notRun"),
        ("late", "cacheEvidence", "notRun"),
    ],
)
async def test_a_gateway_that_does_something_else_never_passes(
    broken: str, check: str, result: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    apim, path = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS), tmp_path / "report.json"

    code = await _run(monkeypatch, apim, broken, "--run", "--report", str(path))

    checks = json.loads(path.read_text(encoding="utf-8"))["checks"]
    assert (code, checks[check]) == (1, result)
    assert _left(apim) == []


@pytest.mark.parametrize(
    ("broken", "passed"), [("stops", set()), ("late", {"forwardedUnchanged"})]
)
async def test_a_check_with_a_step_the_run_never_got_to_isnt_confirmed(
    broken: str, passed: set[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    apim, path = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS), tmp_path / "report.json"

    async def never_ready(_self: Any) -> None:
        raise proof_module.ProofFailed("The gateway never served the APIs.")

    if broken == "stops":
        monkeypatch.setattr(proof_module.Proof, "ready", never_ready)

    assert await _run(monkeypatch, apim, broken, "--run", "--report", str(path)) == 1

    report = json.loads(path.read_text(encoding="utf-8"))
    assert {name for name, result in report["checks"].items() if result == "confirmed"} == passed
    assert {(step["check"], step["step"]) for step in report["steps"]} == {
        (check, label) for check, labels in proof_module.STEPS.items() for label in labels
    }


@pytest.mark.parametrize("broken", ["no logger", "unread"])
async def test_a_gateway_whose_log_cant_be_read_is_never_written_to(
    broken: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    apim = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS)
    with pytest.raises(proof_module.ProofFailed, match="log"):
        await _run(monkeypatch, apim, broken)
    assert apim.writes == []


async def test_without_run_it_only_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    apim = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS)
    assert await _run(monkeypatch, apim, "", "--gateway", RESOURCE_ID) == 0
    assert apim.writes == []


# -- keeping runs apart ---------------------------------------------------------------------------


async def test_another_proof_run_keeps_this_one_out(monkeypatch: pytest.MonkeyPatch) -> None:
    apim = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS)
    other = guard_module.RunGuard(
        build_arm_client(apim), ApimResourceId.parse(RESOURCE_ID), "ffffffff", "verify_pool_body"
    )
    await other.take()
    held = list(apim.writes)
    with pytest.raises(guard_module.GatewayBusy, match="ffffffff"):
        await _run(monkeypatch, apim)
    assert apim.writes == held


async def test_a_run_that_lost_the_gateway_never_passes_or_counts_its_times(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    apim, path = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS), tmp_path / "report.json"
    marker = f"namedValues/{guard_module.MARKER}"
    arrive = proof_module.Proof.large_bodies_arrive

    async def then_lost(self: Any) -> str:
        said: str = await arrive(self)
        apim.written[marker]["properties"]["value"] = "ffffffff verify_pool_body now"
        return said

    monkeypatch.setattr(proof_module.Proof, "large_bodies_arrive", then_lost)

    assert await _run(monkeypatch, apim, "", "--run", "--report", str(path)) == 1

    report = json.loads(path.read_text(encoding="utf-8"))
    assert (report["heldTheGateway"], report["checks"]["largeBody"]) == (False, "notRun")
    assert report["checks"]["sameAnswers"] == "confirmed"
    # Its own items are gone, and the other run's marker isn't touched.
    assert _left(apim) == [] and apim.written[marker]["properties"]["value"].startswith("ffffffff")


def test_the_lock_names_this_scripts_own_cleanup() -> None:
    command = guard_module.CLEANUPS["verify_bedrock_request"]
    script, option = command.split(" ")
    assert (Path(proof_module.__file__).name, option) == (script, "--cleanup")
    assert proof_module.parse(["--gateway", RESOURCE_ID, option, RUN]).cleanup == RUN


async def test_a_cleanup_removes_that_run_and_no_other(monkeypatch: pytest.MonkeyPatch) -> None:
    apim = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS)
    other = proof_module.Names("ffffffff")
    for names in (NAMES, other):
        fixture = _fixture(apim, names)
        await fixture.create(ORIGIN, "a key")
        await fixture.create_form(NOW)
    with pytest.raises(proof_module.ProofFailed, match="Another run's items"):
        await _fixture(apim).require_untouched_gateway()

    assert await _run(monkeypatch, apim, "", "--cleanup", RUN) == 0

    assert _left(apim) == []
    assert f"apis/{other.form(NOW)}" in apim.written
    assert f"namedValues/{guard_module.MARKER}" not in apim.written


@pytest.mark.parametrize(
    ("form", "said"), [(BEFORE, "the policy from before"), (NOW, "today's policy")]
)
async def test_a_policy_the_gateway_refuses_fails_the_check_and_is_removed(
    form: str,
    said: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    apim, path = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS), tmp_path / "report.json"
    apim.fail_write(f"apis/{NAMES.form(form)}/policies/policy", 400)

    assert await _run(monkeypatch, apim, "", "--run", "--report", str(path)) == 1

    report = json.loads(path.read_text(encoding="utf-8"))
    assert report["checks"] == {
        **dict.fromkeys(proof_module.CHECKS, "notRun"), "sameAnswers": "failed"
    }
    [saved] = [step for step in report["steps"] if step["step"] == "Saved"]
    assert saved["detail"] == f"API Management refused to save {said}."
    assert "Stopped: The policies aren't both on the gateway." in capsys.readouterr().err
    assert _left(apim) == []


async def test_a_write_that_fails_for_another_reason_is_not_a_refused_policy(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    apim, path = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS), tmp_path / "report.json"
    apim.fail_write(f"apis/{NAMES.form(BEFORE)}/policies/policy", 403)

    assert await _run(monkeypatch, apim, "", "--run", "--report", str(path)) == 1

    report = json.loads(path.read_text(encoding="utf-8"))
    assert set(report["checks"].values()) == {"notRun"}
    # The person who runs it is told why. The report isn't, because the reason can name the gateway.
    assert "couldn't be written" in capsys.readouterr().err
    assert _left(apim) == []


async def test_a_large_call_without_a_time_is_named_with_what_the_log_didnt_have(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    apim, path = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS), tmp_path / "report.json"

    assert await _run(monkeypatch, apim, "untimed", "--run", "--report", str(path)) == 1

    report = json.loads(path.read_text(encoding="utf-8"))
    assert report["checks"] == {
        **dict.fromkeys(proof_module.CHECKS, "confirmed"), "largeBody": "notRun"
    }
    [time] = [step["detail"] for step in report["steps"] if step["step"] == "Time"]
    assert time == (
        "The log has no time for 1 of the 12 large calls. 0 KB, call 1, before: BackendTime."
    )


@pytest.mark.parametrize("form", [BEFORE, NOW])
async def test_a_large_call_that_fails_part_way_leaves_nothing_measured_for_its_size(
    form: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    apim, path = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS), tmp_path / "report.json"

    broken = f"fails a large one {form}"
    code = await _run(monkeypatch, apim, broken, "--run", "--report", str(path))

    # The one that failed was answered too, so the log has every call that was made.
    report = json.loads(path.read_text(encoding="utf-8"))
    assert (code, report["checks"]) == (
        1, {**dict.fromkeys(proof_module.CHECKS, "confirmed"), "largeBody": "failed"}
    )
    steps = {
        step["step"]: (step["result"], step["detail"])
        for step in report["steps"] if step["check"] == "largeBody"
    }
    assert steps == {
        "Arrives": ("failed", f"{form}: 2000 bytes got 500."),
        "Recorded": ("notRun", "Not every large call was sent and let through."),
        "Time": ("notRun", "Not every large call was sent and let through."),
    }
    assert _left(apim) == []
