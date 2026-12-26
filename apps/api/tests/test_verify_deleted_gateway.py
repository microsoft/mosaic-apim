"""The deleted-gateway check, against the fake API Management.

A pass here shows that the script measures what it says, notices a service that behaves otherwise,
and cleans up. It isn't evidence about a real service.
"""

import asyncio
import importlib
import json
import sys
from pathlib import Path

import httpx
import pytest
from apim_double import CONTRIBUTOR_PERMISSIONS, RESOURCE_ID, FakeApim
from conftest import build_arm_client

# The pytest console entry point doesn't put the repository root on sys.path.
sys.path.append(str(Path(__file__).parents[3]))
proof = importlib.import_module("scripts.verify_deleted_gateway")
guard_module = importlib.import_module("scripts.proof_guard")

RUN = "0a1b2c3d"
MARKER = f"namedValues/{guard_module.MARKER}"
GATEWAY, API = f"gateways/{proof.NAME}", f"apis/{proof.NAME}"
LINK = f"{GATEWAY}/apis/{proof.NAME}"
CONFIRMED = dict.fromkeys(proof.CHECKS, "confirmed")


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(proof, "REMOVAL_WAIT_SECONDS", 0)
    monkeypatch.setattr(guard_module, "WAIT_SECONDS", 0)
    monkeypatch.setattr(proof, "new_run", lambda: RUN)


class Service(FakeApim):
    """The fake API Management, on which one thing can be made to go wrong."""

    def __init__(self, broken: str = "") -> None:
        super().__init__(permissions=CONTRIBUTOR_PERMISSIONS)
        self.broken, self.deleted = broken, False
        # A link this service still holds while its gateway is absent, and doesn't list.
        self.held = False
        self.order: list[tuple[str, str]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        suffix = request.url.path.removeprefix(RESOURCE_ID).strip("/")
        if request.method != "GET":
            self.order.append((request.method, suffix))
        if request.method == "DELETE" and suffix == GATEWAY and GATEWAY in self.written:
            self.held = self.broken == "hidesTheLink" and LINK in self.written
            self.delete_self_hosted(proof.NAME)
            self.deleted = True
            if self.broken == "takesTheApi":
                self.written.pop(API, None)
            return httpx.Response(200)
        if self.deleted and self.broken == "refusesTheRead" and suffix == f"{GATEWAY}/apis":
            return httpx.Response(400, json={"error": {"code": "Bad", "message": "Refused."}})
        if self.deleted and self.broken == "refusesTheRemoval" and suffix == LINK:
            return httpx.Response(400, json={"error": {"code": "Bad", "message": "Refused."}})
        if request.method == "DELETE" and suffix == LINK:
            self.held = False
        if request.method == "PUT" and suffix == GATEWAY:
            answer = super().handler(request)
            if self.held or (self.deleted and self.broken == "keepsTheLink"):
                self.written[LINK] = {"properties": {}}
            return answer
        return super().handler(request)


async def run(service: FakeApim, *arguments: str) -> int:
    args = proof.parse(["--gateway", RESOURCE_ID, *arguments])
    async with build_arm_client(service) as arm:
        return int(await proof.check(arm, args))


def left_behind(service: FakeApim) -> list[str]:
    return [name for name in service.written if name in {GATEWAY, API, LINK, MARKER}]


async def test_it_confirms_each_check_and_removes_what_it_wrote(tmp_path: Path) -> None:
    service, report = Service(), tmp_path / "report.json"
    assert await run(service, "--run", "--report", str(report)) == 0
    content = json.loads(report.read_text(encoding="utf-8"))
    assert content["checks"] == CONFIRMED and content["removed"] is True
    assert not left_behind(service)
    assert RESOURCE_ID not in report.read_text(encoding="utf-8")


async def test_the_removal_is_tried_while_the_gateway_is_absent() -> None:
    """That's when MOSAIC does it, and the check in between puts the gateway back."""

    service = Service()
    assert await run(service, "--run") == 0
    calls = [call for call in service.order if call[1] in {GATEWAY, LINK}]
    linked = max(index for index, call in enumerate(calls) if call == ("PUT", LINK))
    assert calls[linked + 1:linked + 5] == [
        ("DELETE", GATEWAY), ("PUT", GATEWAY), ("DELETE", GATEWAY), ("DELETE", LINK),
    ]


@pytest.mark.parametrize(
    ("broken", "expected"),
    [
        # Without a readable list, neither check that reads it can pass.
        ("refusesTheRead", {"linkGone": "error", "madeAgainIsEmpty": "error"}),
        ("refusesTheRemoval", {"removalAccepted": "error"}),
        ("takesTheApi", {"apiStays": "failed"}),
        ("keepsTheLink", {"madeAgainIsEmpty": "failed"}),
        # Removing the link first would clear it, and this would pass.
        ("hidesTheLink", {"madeAgainIsEmpty": "failed"}),
    ],
)
async def test_it_notices_a_service_that_behaves_otherwise(
    broken: str, expected: dict[str, str], tmp_path: Path
) -> None:
    service, report = Service(broken), tmp_path / "report.json"
    assert await run(service, "--run", "--report", str(report)) == 1
    assert json.loads(report.read_text(encoding="utf-8"))["checks"] == {**CONFIRMED, **expected}
    assert not left_behind(service)


async def test_without_run_it_only_reads() -> None:
    service = Service()
    before = dict(service.written)
    assert await run(service) == 0
    assert service.written == before


async def test_it_wont_touch_a_gateway_that_was_already_there() -> None:
    service = Service()
    service.seed_self_hosted(proof.NAME)
    with pytest.raises(proof.ProofFailed, match="Already there"):
        await run(service, "--run")
    assert GATEWAY in service.written and MARKER not in service.written


async def test_it_removes_what_a_killed_run_left(monkeypatch: pytest.MonkeyPatch) -> None:
    service = Service()

    async def killed(self: object, *_args: object, **_kwargs: object) -> list[str]:
        return ["killed"]

    async def killed_midway(self: object) -> bool:
        raise asyncio.CancelledError

    with monkeypatch.context() as patched:
        patched.setattr(proof.Fixture, "is_linked", killed_midway)
        patched.setattr(proof.Fixture, "remove", killed)
        with pytest.raises(asyncio.CancelledError):
            await run(service, "--run")
    assert {GATEWAY, API, MARKER} <= set(service.written)
    assert await run(service, "--remove", RUN) == 0
    assert not left_behind(service)
