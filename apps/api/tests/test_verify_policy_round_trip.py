"""The policy round-trip check, against the fake API Management.

The fake lays a policy out again when it's read, as the real one does. A pass here shows that the
script measures what it says, notices a gateway that behaves otherwise, and cleans up. It isn't
evidence about a real gateway.
"""

import copy
import importlib
import json
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from apim_double import CONTRIBUTOR_PERMISSIONS, RESOURCE_ID, FakeApim
from conftest import build_arm_client
from mosaic_api.domain import PublishedResourceKind
from mosaic_api.services.budget_gate import GATE_NAMED_VALUES, is_blocked_list

# The pytest console entry point doesn't put the repository root on sys.path.
sys.path.append(str(Path(__file__).parents[3]))
proof = importlib.import_module("scripts.verify_policy_round_trip")
guard_module = importlib.import_module("scripts.proof_guard")

RUN = "0a1b2c3d"
MARKER = f"namedValues/{guard_module.MARKER}"

TENANT = "11111111-1111-4111-8111-111111111111"
CONFIRMED = dict.fromkeys(proof.CHECKS, "confirmed")
# A 400 for the request itself, whose text happens to name the code a refused policy gets.
UNRELATED = {
    "code": "InvalidApiVersionParameter",
    "message": "The api-version isn't valid. This is not a ValidationError.",
}


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(proof, "REMOVAL_WAIT_SECONDS", 0)
    monkeypatch.setattr(guard_module, "WAIT_SECONDS", 0)
    monkeypatch.setattr(proof, "new_run", lambda: RUN)


class Gateway(FakeApim):
    """The fake API Management, on which one thing can be made to go wrong."""

    def __init__(self, broken: str = "") -> None:
        super().__init__(permissions=CONTRIBUTOR_PERMISSIONS)
        self.identity = {**(self.identity or {}), "tenantId": TENANT}
        self.broken = broken
        self.reads: dict[str, int] = {}
        # Writes of the pool member that carried a circuit breaker.
        self.breakers = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        suffix = request.url.path.removeprefix(RESOURCE_ID).strip("/")
        policy = suffix.startswith("policyFragments/") or suffix.endswith("policies/policy")
        if policy and request.method == "PUT":
            text = json.loads(request.content)["properties"]["value"]
            # Only the text a read returned has the tabs API Management lays a policy out with.
            if self.broken == "refusesItsOwnText" and "\t" in text:
                error = {"code": "ValidationError", "message": "Refused."}
                return httpx.Response(400, json={"error": error})
            if self.broken == "rejectsTheRequest" and "\t" in text:
                return httpx.Response(400, json={"error": UNRELATED})
            if self.broken == "savesAnything" and text == proof.UNCOMPILABLE:
                self.written[suffix] = json.loads(request.content)
                return httpx.Response(200, json={})
        if suffix == f"backends/{proof.MEMBER}" and request.method == "PUT":
            sent = json.loads(request.content)["properties"]
            self.breakers += "circuitBreaker" in sent
            if self.broken == "refusesItsBreaker" and self.breakers == 2:
                error = {"code": "ValidationError", "message": "Refused."}
                return httpx.Response(400, json={"error": error})
            if self.broken == "changesItsBreaker" and self.breakers == 2:
                sent["circuitBreaker"]["rules"][0]["tripDuration"] = "PT1H"
                self.written[suffix] = {"properties": sent}
                return httpx.Response(200, json={})
        response = super().handler(request)
        if request.method == "DELETE" and suffix not in self.written:
            # API Management deletes an API's policy with it, which the fake doesn't.
            for child in [path for path in self.written if path.startswith(f"{suffix}/")]:
                del self.written[child]
        if policy and request.method == "GET" and response.status_code == 200:
            self.reads[suffix] = self.reads.get(suffix, 0) + 1
            body = response.json()
            value = (body.get("properties") or {}).get("value")
            if self.broken == "driftsOnRead" and isinstance(value, str):
                body["properties"]["value"] = value + "\r\n" * self.reads[suffix]
                return httpx.Response(200, json=body)
        return response


async def run(gateway: Gateway, *argv: str) -> int:
    async with build_arm_client(gateway) as arm:
        return int(await proof.check(arm, proof.parse(["--gateway", RESOURCE_ID, *argv])))


def saved(path: Path) -> dict[str, Any]:
    content: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return content


async def test_a_gateway_that_behaves_passes_and_is_left_as_it_was(tmp_path: Path) -> None:
    gateway, report = Gateway(), tmp_path / "report.json"

    assert await run(gateway, "--run", "--report", str(report)) == 0

    content = saved(report)
    assert content["checks"] == CONFIRMED
    assert content["removed"] is True
    assert gateway.written == {}
    touched = {path for _, path in gateway.writes}
    assert MARKER in touched
    assert all(path.split("/")[1].startswith(proof.NAME) for path in touched - {MARKER}), touched


async def test_what_it_creates_cannot_be_called(tmp_path: Path) -> None:
    gateway = Gateway()
    await run(gateway, "--run")

    puts = {path for method, path in gateway.writes if method == "PUT"}
    assert not any("/operations" in path or path.startswith("subscriptions/") for path in puts)
    assert not any(path.startswith(("products/", "namedValues/")) for path in puts - {MARKER})
    # Every request went to Azure's management API, and none to a gateway or a model.
    assert proof.NOWHERE.endswith(".invalid")


async def test_every_call_is_refused_before_the_policy_goes_back() -> None:
    gateway = Gateway()
    await run(gateway, "--run")

    puts = [path for method, path in gateway.writes if method == "PUT"]
    api, fragment = f"apis/{proof.MODEL}/policies/policy", f"policyFragments/{proof.MODEL}"
    # Saved, then refused, then put back, and last the update API Management refuses.
    assert [path for path in puts if path in {api, fragment}] == [
        fragment, api, api, fragment, api, fragment,
    ]


async def test_the_report_holds_no_policy_and_no_identifier(tmp_path: Path) -> None:
    gateway, report = Gateway(), tmp_path / "report.json"
    await run(gateway, "--run", "--report", str(report))

    text = report.read_text(encoding="utf-8")
    for secret in (TENANT, RESOURCE_ID, proof.AUDIENCE, proof.NOWHERE, "<"):
        assert secret not in text


async def test_without_run_it_only_reads() -> None:
    gateway = Gateway()
    assert await run(gateway) == 0
    assert gateway.writes == []


async def test_it_refuses_to_start_over_something_already_there() -> None:
    gateway = Gateway()
    gateway.seed(f"backends/{proof.MODEL_BACKEND}")
    with pytest.raises(proof.ProofFailed, match="Already on this gateway"):
        await run(gateway, "--run")
    assert gateway.writes == []


async def test_it_needs_the_gateways_own_tenant() -> None:
    gateway = Gateway()
    gateway.identity = None
    with pytest.raises(proof.ProofFailed, match="no managed identity"):
        await run(gateway, "--run")
    assert gateway.writes == []


async def test_a_gateway_that_refuses_its_own_text_fails(tmp_path: Path) -> None:
    gateway, report = Gateway("refusesItsOwnText"), tmp_path / "report.json"
    assert await run(gateway, "--run", "--report", str(report)) == 1

    content = saved(report)
    assert content["checks"]["modelRoundTrip"] == content["checks"]["poolRoundTrip"] == "failed"
    assert "refused the text it had returned" in str(content["steps"])
    assert gateway.written == {}


async def test_a_second_read_that_differs_fails(tmp_path: Path) -> None:
    gateway, report = Gateway("driftsOnRead"), tmp_path / "report.json"
    assert await run(gateway, "--run", "--report", str(report)) == 1

    content = saved(report)
    assert content["checks"]["modelRoundTrip"] == "failed"
    assert "differs only in layout: API policy, fragment" in str(content["steps"])


async def test_a_gateway_that_saves_a_broken_policy_fails(tmp_path: Path) -> None:
    gateway, report = Gateway("savesAnything"), tmp_path / "report.json"
    assert await run(gateway, "--run", "--report", str(report)) == 1

    assert saved(report)["checks"] == {**CONFIRMED, "refusal": "failed"}
    assert gateway.written == {}


async def test_an_error_that_is_not_a_refusal_is_not_a_result(tmp_path: Path) -> None:
    gateway, report = Gateway(), tmp_path / "report.json"
    gateway.fail_write(f"policyFragments/{proof.REFUSED}", 409)
    assert await run(gateway, "--run", "--report", str(report)) == 1

    assert saved(report)["checks"] == {**CONFIRMED, "refusal": "notRun"}


async def test_a_rejected_request_is_not_a_refused_policy(tmp_path: Path) -> None:
    gateway, report = Gateway(), tmp_path / "report.json"
    gateway.fail_write(f"policyFragments/{proof.REFUSED}", 400, error=UNRELATED)
    assert await run(gateway, "--run", "--report", str(report)) == 1

    assert saved(report)["checks"] == {**CONFIRMED, "refusal": "notRun"}


async def test_a_put_back_whose_request_is_rejected_shows_nothing(tmp_path: Path) -> None:
    gateway, report = Gateway("rejectsTheRequest"), tmp_path / "report.json"
    assert await run(gateway, "--run", "--report", str(report)) == 1

    assert saved(report)["checks"] == {
        **dict.fromkeys(proof.CHECKS, "notRun"), "memberRoundTrip": "confirmed"
    }


async def test_refusal_is_not_confirmed_without_a_live_fragment_to_update(tmp_path: Path) -> None:
    gateway, report = Gateway(), tmp_path / "report.json"
    gateway.fail_write(f"apis/{proof.MODEL}/policies/policy", 400)
    assert await run(gateway, "--run", "--report", str(report)) == 1

    content = saved(report)
    assert content["checks"] == {
        "modelRoundTrip": "notRun",
        "poolRoundTrip": "confirmed",
        "refusal": "notRun",
        "memberRoundTrip": "confirmed",
    }
    refusal = [step["result"] for step in content["steps"] if step["check"] == "refusal"]
    assert refusal == ["confirmed", "notRun"]


async def test_a_policy_that_never_saves_leaves_its_check_not_run(tmp_path: Path) -> None:
    gateway, report = Gateway(), tmp_path / "report.json"
    gateway.fail_write(f"apis/{proof.POOL}/policies/policy", 400)
    assert await run(gateway, "--run", "--report", str(report)) == 1

    assert saved(report)["checks"] == {**CONFIRMED, "poolRoundTrip": "notRun"}
    assert gateway.written == {}


async def test_the_member_check_alone_writes_two_backends(tmp_path: Path) -> None:
    gateway, report = Gateway(), tmp_path / "report.json"

    assert await run(gateway, "--run", "--members", "--report", str(report)) == 0

    assert saved(report)["checks"] == {"memberRoundTrip": "confirmed"}
    member, shared = f"backends/{proof.MEMBER}", f"backends/{proof.SHARED}"
    puts = [path for method, path in gateway.writes if method == "PUT"]
    assert puts == [MARKER, *[member, shared] * 3]
    assert gateway.written == {}


@pytest.mark.parametrize(
    ("broken", "said"),
    [
        ("refusesItsBreaker", "refused the settings it returned"),
        ("changesItsBreaker", "The second read differs from the first"),
    ],
)
async def test_a_gateway_that_does_not_take_a_breaker_back_fails(
    broken: str, said: str, tmp_path: Path
) -> None:
    gateway, report = Gateway(broken), tmp_path / "report.json"

    assert await run(gateway, "--run", "--members", "--report", str(report)) == 1

    content = saved(report)
    assert content["checks"] == {"memberRoundTrip": "failed"}
    assert said in str(content["steps"])
    assert gateway.written == {}


async def test_the_member_check_needs_no_tenant() -> None:
    gateway = Gateway()
    gateway.identity = None

    assert await run(gateway, "--run", "--members") == 0


@pytest.mark.parametrize("returned", ["no rules", "no numbers"])
async def test_what_azure_leaves_out_of_a_member_is_never_a_crash(
    returned: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway, report = Gateway(), tmp_path / "report.json"
    read = proof.ApimClient.get_backend

    async def reading(self: Any, name: str) -> Any:
        held = copy.deepcopy(await read(self, name))
        properties = (held or {}).get("properties") or {}
        if returned == "no rules" and "circuitBreaker" in properties:
            properties["circuitBreaker"] = {"rules": []}
        for item in (properties.get("pool") or {}).get("services") or []:
            if returned == "no numbers":
                del item["priority"], item["weight"]
        return held

    monkeypatch.setattr(proof.ApimClient, "get_backend", reading)

    assert await run(gateway, "--run", "--members", "--report", str(report)) == 1

    content = saved(report)
    # A breaker without a rule isn't evidence, and a share it can't see isn't what was written.
    assert content["checks"]["memberRoundTrip"] != "confirmed"
    said = "no circuit breaker" if returned == "no rules" else "other shares"
    assert said in str(content["steps"])
    assert gateway.written == {}


async def test_it_removes_nothing_once_the_gateway_is_another_runs(tmp_path: Path) -> None:
    """Both would use the same names, so what's there may be the other run's."""

    gateway, report = Gateway(), tmp_path / "report.json"
    finish = proof.Proof.refused_under_another_name

    async def taken(self: Any) -> str:
        gateway.written[MARKER]["properties"]["value"] = "ffffffff other now"
        return str(await finish(self))

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(proof.Proof, "refused_under_another_name", taken)
        assert await run(gateway, "--run", "--report", str(report)) == 1

    assert saved(report)["removed"] is False
    assert not [path for method, path in gateway.writes if method == "DELETE"]


async def test_what_cannot_be_removed_is_named_and_is_not_a_pass(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    gateway, report = Gateway(), tmp_path / "report.json"
    gateway.fail_delete(f"backends/{proof.MODEL_BACKEND}", 409)
    assert await run(gateway, "--run", "--report", str(report)) == 1

    assert saved(report)["removed"] is False
    assert f"backend {proof.MODEL_BACKEND}" in capsys.readouterr().out
    # Once whatever stopped it is gone, this alone finishes the job.
    gateway.delete_failures.clear()
    # Until then its marker stays, so no other run starts, and only its own ID clears it.
    with pytest.raises(guard_module.GatewayBusy, match=RUN):
        await run(gateway, "--run")
    with pytest.raises(guard_module.GatewayBusy, match=RUN):
        await run(gateway, "--remove", "ffffffff")
    assert await run(gateway, "--remove", RUN) == 0
    assert gateway.written == {}


async def test_an_interrupted_run_still_removes_what_it_wrote(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway = Gateway()

    async def interrupted(self: Any) -> str:
        raise KeyboardInterrupt

    monkeypatch.setattr(proof.Proof, "refused_under_another_name", interrupted)
    with pytest.raises(KeyboardInterrupt):
        await run(gateway, "--run")
    assert gateway.written == {}


@pytest.mark.parametrize("lists", [0, 1, len(GATE_NAMED_VALUES)])
async def test_the_budget_lists_are_read_if_there_and_never_written(
    lists: int, tmp_path: Path
) -> None:
    gateway, report = Gateway(), tmp_path / "report.json"
    present = GATE_NAMED_VALUES[:lists]
    for name in present:
        assert is_blocked_list(PublishedResourceKind.NAMED_VALUE, name)
        gateway.seed(f"namedValues/{name}")
    assert await run(gateway, "--run", "--report", str(report)) == 0

    assert saved(report)["budgetLists"] == {0: "absent", 1: "some"}.get(lists, "referenced")
    assert set(gateway.written) == {f"namedValues/{name}" for name in present}
    assert {path for _, path in gateway.writes if path.startswith("namedValues/")} == {MARKER}
