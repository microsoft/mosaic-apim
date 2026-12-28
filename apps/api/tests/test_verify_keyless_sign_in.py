"""The keyless sign-in proof script, against a pretend gateway, Entra, Anthropic and OpenAI.

The pretend gateway follows the policies the script wrote, step by step. A pass shows that the
script measures what it says and cleans up. It isn't evidence about a real gateway or a provider.
"""

import base64
import hashlib
import importlib
import json
import re
import sys
import xml.etree.ElementTree as ET
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import httpx
import pytest
from apim_double import (
    APIM_PRINCIPAL_ID,
    CONTRIBUTOR_PERMISSIONS,
    RESOURCE_ID,
    FakeApim,
    FakeCredential,
)
from conftest import build_arm_client
from json_net import Steps, run_expressions
from mosaic_api.domain import ApimResourceId
from mosaic_api.integrations import openai_federation
from mosaic_api.integrations.access_policy import render_governed_policy
from mosaic_api.integrations.anthropic_federation import SIGN_IN_REFUSED_BODY, TOKEN_URL
from mosaic_api.integrations.token_exchange import (
    KEEP_VARIABLE,
    REPLY_VARIABLE,
    SUBJECT_VARIABLE,
    TOKEN_VARIABLE,
)
from policy_double import Call, run_policy
from pydantic import SecretStr

# The pytest console entry point doesn't put the repository root on sys.path.
sys.path.append(str(Path(__file__).parents[3]))
proof_module = importlib.import_module("scripts.verify_keyless_sign_in")
guard_module = importlib.import_module("scripts.proof_guard")

RUN = "0a1b2c3d"
NAMES = proof_module.Names(RUN)
MODEL = "claude-fictional-1"
RULE, OTHER_RULE = "fdrl_01Covers", "fdrl_01Another"
ORGANIZATION = "00000000-1111-2222-3333-444444444444"
AUDIENCE = "api://00000000-1111-2222-3333-555555555555"
USER_ASSIGNED = "99999999-8888-7777-6666-555555555555"
ARGUMENTS = [
    "--gateway", RESOURCE_ID, "--organization-id", ORGANIZATION, "--rule-id", RULE,
    "--audience", AUDIENCE, "--model", MODEL,
]
BOTH = {
    "type": "SystemAssigned, UserAssigned",
    "principalId": APIM_PRINCIPAL_ID,
    "userAssignedIdentities": {"/fictional": {"principalId": USER_ASSIGNED}},
}


# The event of a streamed message that holds a piece of it.
DELTAS = {"content_block_delta"}
# What a gateway may say about a sign-in that can't be used: cut off, or with a part missing.
UNREADABLE = {
    "cut off header": '{"signedIn": tr',
    "no credential": '{"signedIn": true}',
    "no result": '{"keep": 60}',
}


def _hash(text: str) -> str:
    return base64.b64encode(hashlib.sha256(text.encode()).digest()).decode()


def _entra_token(holder: str, number: int) -> str:
    claims = base64.urlsafe_b64encode(json.dumps({"oid": holder, "n": number}).encode()).decode()
    return f"eyJhbGciOiJub25lIn0.{claims.rstrip('=')}.signature"


class PretendGateway(httpx.AsyncBaseTransport):
    """Follows the sign-in in the policies the script wrote. ``broken`` names what it gets wrong."""

    # What is Anthropic's. ``PretendOpenAi`` has OpenAI's.
    arguments, model = ARGUMENTS, MODEL
    calls, token_url = "https://api.anthropic.com/v1", TOKEN_URL
    refused_body, covered = SIGN_IN_REFUSED_BODY, RULE
    # Its tokens, a header of its own, and one of the caller's that it forwards by mistake.
    token, own_header, forwarded = "sk-ant-oat01-{}", "request-id", "X-Api-Key"
    # The status of each answer that isn't a token.
    refuses: ClassVar[dict[str, int]] = {"silent": 0, "malformed": 400}

    def __init__(self, apim: FakeApim, broken: str = "", *, lasts: int | None = 120) -> None:
        self.apim, self.broken, self.lasts = apim, broken, lasts
        self.now = 0.0
        # A token, when a later call can first find it, and when it leaves the cache.
        self.cache: dict[str, tuple[str, float, float]] = {}
        # When each of the provider's tokens expires, and the Entra tokens it has already traded.
        self.issued: dict[str, float] = {}
        self.traded: list[str] = []
        self.billed = 0
        self.lost = False
        # How often a new API answers as if it weren't there yet.
        self.missing = {NAMES.echo: 2, **{NAMES.model(kind): 2 for kind in ("real", "seen")}}

    async def sleep(self, seconds: float) -> None:
        self.now += seconds

    def _policy(self, name: str) -> ET.Element:
        value = self.apim.written[f"apis/{name}/policies/policy"]["properties"]["value"]
        return ET.fromstring(value)

    def _operation(self, name: str, path: str) -> str | None:
        """The operation of a published API that serves this address."""

        prefix = f"apis/{name}/operations/"
        for key, item in self.apim.written.items():
            if key.startswith(prefix) and item["properties"]["urlTemplate"] == f"/{path}":
                return key.removeprefix(prefix)
        return None

    def _refused(
        self, name: str, operation: str, request: httpx.Request, body: str
    ) -> httpx.Response | None:
        """What MOSAIC's own policy answers, if it doesn't let the call through."""

        value = self.apim.written[f"policyFragments/{name}"]["properties"]["value"]
        steps, traces = ET.Element("fragment"), []
        for step in ET.fromstring(value):
            if step.tag == "trace":
                traces.append(step)
            elif step.tag in {"set-variable", "choose"} and step.find("when/rewrite-uri") is None:
                steps.append(step)
        # The double stops here, once every check has let the call through.
        steps.append(traces[-1])
        query: dict[str, list[str]] = {}
        for key, value in request.url.params.multi_items():
            query.setdefault(key, []).append(value)
        answer = run_policy(
            steps,
            Call(
                subscription=f"{name}-caller",
                key=request.headers["Ocp-Apim-Subscription-Key"],
                query=query,
                headers=dict(request.headers),
                operation=operation,
                body=body,
            ),
        )
        return None if answer.allowed else httpx.Response(answer.status, text=answer.body)

    def _ended(self, inbound: ET.Element, step: int, status: int) -> httpx.Response:
        """The answer the policy gives when that step of the sign-in fails."""

        [answer] = [
            when.find("return-response")
            for when in inbound.iter("when")
            if (when.findtext("trace/message") or "").endswith(f"step={step}")
        ]
        assert answer is not None
        said = answer.find(f"set-header[@name='{proof_module.WITNESS}']/value")
        assert said is not None and f'"step", {step})' in (said.text or "")
        text = answer.findtext("set-body") or ""
        assert text == self.refused_body
        headers = {proof_module.WITNESS: json.dumps({"step": step, "status": status})}
        if self.broken == "leaks headers":
            headers[self.own_header] = "req_1"
        if self.broken == "leaks":
            text = '{"error":"invalid_grant"}'
        return httpx.Response(502, text=text, headers=headers)

    def _exchange(self, inbound: ET.Element) -> tuple[str, dict[str, Any]] | httpx.Response:
        """The token to send and what the witness says, or the answer that ends the call."""

        lookup = inbound.find("cache-lookup-value")
        assert lookup is not None
        key = lookup.attrib["key"]
        token, since, until = self.cache.get(key, ("", 0.0, 0.0))
        held = since <= self.now < until or self.broken == "stale"
        if token and held and self.broken != "uncached":
            return token, {"signedIn": False, "credential": _hash(f"Bearer {token}")}
        body = inbound.findtext(".//send-request/set-body") or ""
        covered = self.covered in body
        if not covered and self.broken == "no entra":
            return self._ended(inbound, 0, 0)
        # Azure gives the same token again for hours. Near that one's end, the provider's token can
        # be shorter than the ones it gives for Azure's next.
        near_its_end = self.broken == "short first" and not self.traded
        number = len(self.traded) if self.broken == "new subject" else 0
        if self.broken == "short first":
            number = min(len(self.traded), 1)
        holder = USER_ASSIGNED if self.broken == "other identity" else APIM_PRINCIPAL_ID
        subject = _entra_token(holder, number)
        assert inbound.findtext(".//send-request/set-url") == self.token_url
        if self.broken == "lets nobody in" or (not covered and self.broken in self.refuses):
            return self._ended(inbound, 1, self.refuses.get(self.broken, 401))
        used_up = self.broken == "once" and subject in self.traded
        if used_up or not (covered or self.broken == "covers all"):
            return self._ended(inbound, 1, 401)
        later = bool(self.traded)
        self.traded.append(subject)
        token = self.token.format(len(self.issued))
        lasts = (self.lasts or 0) // (4 if near_its_end else 1)
        if self.broken == "later unknown" and later:
            lasts = 0
        self.issued[token] = self.now + (lasts or 3600)
        keep = max(lasts // 2 if lasts < 600 else lasts - 300, 30)
        # API Management stores it a moment after the call has gone on.
        self.cache[key] = (token, self.now + 1.5, self.now + keep)
        return token, {
            "signedIn": True, "credential": _hash(f"Bearer {token}"), "holder": holder,
            "subject": _hash(subject), "keep": keep,
        }

    def _answers(
        self, token: str, sent: dict[str, Any], headers: dict[str, str]
    ) -> httpx.Response:
        if self.issued.get(token, 0.0) <= self.now:
            return httpx.Response(401, json={"type": "error"}, headers=headers)
        self.billed += 1
        if self.broken == "no answer":
            return httpx.Response(200, json={"type": "error"}, headers=headers)
        if not sent.get("stream"):
            message = {
                "type": "message", "content": [{"type": "text", "text": "ready"}],
                "stop_reason": "end_turn", "usage": {"output_tokens": 3},
            }
            if self.broken == "no text":
                message = {
                    "type": "message", "content": [{"type": "thinking", "thinking": ""}],
                    "stop_reason": "max_tokens",
                    "usage": {
                        "output_tokens": 16, "output_tokens_details": {"thinking_tokens": 16}
                    },
                }
            return httpx.Response(200, json=message, headers=headers)
        events = [
            "message_start", "ping", "content_block_start", "content_block_delta",
            "content_block_stop", "message_delta", "message_stop",
        ]
        delta = {"type": "text_delta", "text": "ready"}
        if self.broken == "no text streamed":
            delta = {"type": "signature_delta", "signature": "fictional"}
        if self.broken == "only the end":
            events = events[-1:]
        if self.broken == "cut off":
            events = events[:-1]
        if self.broken == "empty":
            events = ["message_start", "message_delta", "message_stop"]
        text = "".join(
            f"event: {name}\ndata: "
            f"{json.dumps({'type': name, **({'delta': delta} if name in DELTAS else {})})}\n\n"
            for name in events
        )
        kind = {"Content-Type": "text/event-stream; charset=utf-8"}
        return httpx.Response(200, text=text, headers={**headers, **kind})

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        name, _, path = request.url.path.strip("/").partition("/")
        body = (await request.aread()).decode()
        if self.missing.get(name):
            self.missing[name] -= 1
            return httpx.Response(404 if self.missing[name] else 401)
        if name == NAMES.echo:
            # Called on its own, before anything signs in.
            assert "authorization" not in request.headers
            return httpx.Response(200, json={"kind": "none"})
        policy, sent = self._policy(name), json.loads(body)
        assert sent["model"] == self.model
        operation = self._operation(name, path)
        if operation is None:
            return httpx.Response(404)
        refused = self._refused(name, operation, request, body)
        if refused is not None:
            return refused
        inbound = policy.find("inbound")
        assert inbound is not None
        signed_in = self._exchange(inbound)
        if isinstance(signed_in, httpx.Response):
            return signed_in
        token, witness = signed_in
        if self.broken == "lost" and len(self.traded) == 2 and not self.lost:
            self.lost = True
            raise httpx.ReadTimeout("", request=request)
        if self.broken == "says nothing" and len(self.traded) == 2 and not self.lost:
            self.lost = True
            return httpx.Response(500)
        assert policy.find(f"outbound/set-header[@name='{proof_module.WITNESS}']") is not None
        said = {proof_module.WITNESS: json.dumps(witness)}
        if self.broken in UNREADABLE and len(self.traded) == 2 and not self.lost:
            self.lost = True
            said = {proof_module.WITNESS: UNREADABLE[self.broken]}
        url = self.apim.written[f"backends/{name}"]["properties"]["url"]
        if url == self.calls:
            return self._answers(token, sent, said)
        assert url.endswith(f"/{NAMES.echo}/v1")
        if self.missing[NAMES.echo]:
            # The gateway has signed in by now, so the first sign-in is spent on this answer.
            return httpx.Response(404, headers=said)
        credential = f"Bearer {token}"
        if self.broken == "entra":
            credential = f"Bearer {self.traded[-1]}"
        if self.broken == "swaps":
            credential = f"Bearer {self.token.format('another')}"
        headers = ["Host", "Content-Type", "Authorization", "anthropic-version"]
        if self.broken == "forwards":
            headers.append(self.forwarded)
        query = request.url.params.keys() if self.broken == "forwards query" else []
        arrived = {"credential": _hash(credential), "headers": headers, "query": list(query)}
        return httpx.Response(200, json={**self._kind(credential), **arrived}, headers=said)

    def _kind(self, _credential: str) -> dict[str, str]:
        """What kind of credential the API behind the model takes this for."""

        return {"kind": "entra" if self.broken == "entra" else "anthropic"}


class FakeKeys:
    def __init__(self, *_args: object) -> None:
        pass

    async def read_key(self, subscription: str, _api: str, _which: str) -> SecretStr:
        return SecretStr(f"key of {subscription}")


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fake gateway's name exists in Azure, so a run that goes too far must not call it."""

    def refused(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"This test would call {request.url.host}.")

    network = SimpleNamespace(
        AsyncClient=lambda **_options: httpx.AsyncClient(transport=httpx.MockTransport(refused)),
        HTTPError=httpx.HTTPError,
        Headers=httpx.Headers,
    )
    monkeypatch.setattr(proof_module, "httpx", network)


@asynccontextmanager
async def _credential() -> AsyncIterator[FakeCredential]:
    yield FakeCredential()


async def _run(
    monkeypatch: pytest.MonkeyPatch,
    folder: Path,
    apim: FakeApim,
    gateway: PretendGateway,
    *options: str,
) -> tuple[int, dict[str, Any]]:
    client, path = httpx.AsyncClient(transport=gateway), folder / "report.json"
    monkeypatch.setattr(proof_module, "HeldCredential", _credential)
    monkeypatch.setattr(proof_module, "ArmClient", lambda _credential: build_arm_client(apim))
    # Its own client only: the fake API Management is called through another.
    calls = SimpleNamespace(
        AsyncClient=lambda **_options: client, HTTPError=httpx.HTTPError, Headers=httpx.Headers
    )
    monkeypatch.setattr(proof_module, "httpx", calls)
    monkeypatch.setattr(proof_module, "asyncio", SimpleNamespace(sleep=gateway.sleep))
    monkeypatch.setattr(proof_module, "time", SimpleNamespace(monotonic=lambda: gateway.now))
    monkeypatch.setattr(proof_module, "ApimCredentialClient", FakeKeys)
    monkeypatch.setattr(proof_module, "new_run", lambda: RUN)
    code = await proof_module.run(
        proof_module.parse([*gateway.arguments, *options, "--run", "--report", str(path)])
    )
    return code, json.loads(path.read_text(encoding="utf-8"))


# What API Management gives a new service.
FORWARDS_ONCE = (
    "<policies><inbound /><backend><forward-request /></backend><outbound /><on-error /></policies>"
)


def _gateway(broken: str = "", *, lasts: int | None = 120) -> tuple[FakeApim, PretendGateway]:
    apim = FakeApim(permissions=CONTRIBUTOR_PERMISSIONS)
    apim.identity = BOTH
    apim.service_policy = FORWARDS_ONCE
    return apim, PretendGateway(apim, broken, lasts=lasts)


def _left(apim: FakeApim) -> list[str]:
    # The fake keeps a deleted API's operations, which API Management deletes with it.
    return [
        path for path in apim.written
        if proof_module.PREFIX in path and "/operations/" not in path
    ]


async def test_a_whole_run_confirms_every_check_and_leaves_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    apim, gateway = _gateway()

    code, report = await _run(monkeypatch, tmp_path, apim, gateway, "--other-rule-id", OTHER_RULE)

    assert report["checks"] == dict.fromkeys(proof_module.CHECKS, "confirmed"), report["steps"]
    assert code == 0
    assert report["removed"] and report["heldTheGateway"] and report["otherListedItemsUnchanged"]
    assert _left(apim) == []
    held = f"namedValues/{guard_module.MARKER}"
    assert (apim.writes[0], apim.writes[-1]) == (("PUT", held), ("DELETE", held))
    # What the help says it costs.
    assert gateway.billed == 2
    # Neither what it prints nor its report holds a token, a digest or an ID.
    said = capsys.readouterr().out + json.dumps(report)
    for private in (
        "sk-ant-", "eyJ", _hash(gateway.traded[0]), APIM_PRINCIPAL_ID, USER_ASSIGNED,
        ORGANIZATION, AUDIENCE, RULE, OTHER_RULE, RESOURCE_ID, "gateway.example", "key of",
    ):
        assert private not in said, private


@pytest.mark.parametrize(
    ("broken", "check", "says"),
    [
        ("other identity", proof_module.SIGNS_IN, "another identity"),
        ("no answer", proof_module.SIGNS_IN, "isn't a message"),
        ("entra", proof_module.ONLY_TOKEN, "of kind entra"),
        ("swaps", proof_module.ONLY_TOKEN, "Another token arrived"),
        ("forwards", proof_module.ONLY_TOKEN, "x-api-key"),
        ("forwards query", proof_module.ONLY_TOKEN, "api-key, subscription-key"),
        ("uncached", proof_module.ONLY_TOKEN, "each signed in"),
        ("once", proof_module.AGAIN, "got 502"),
        ("stale", proof_module.AGAIN, "got 401"),
        ("only the end", proof_module.AGAIN, "isn't a whole message"),
        ("cut off", proof_module.AGAIN, "isn't a whole message"),
        ("empty", proof_module.AGAIN, "isn't a whole message"),
        ("no text streamed", proof_module.AGAIN, "isn't a whole message"),
        ("covers all", proof_module.NOT_COVERED, "got 200, not 502"),
        ("leaks", proof_module.NOT_COVERED, "another body"),
        ("leaks headers", proof_module.NOT_COVERED, "request-id"),
    ],
)
async def test_a_gateway_that_gets_one_thing_wrong_fails_its_check(
    broken: str, check: str, says: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    apim, gateway = _gateway(broken)

    code, report = await _run(monkeypatch, tmp_path, apim, gateway, "--other-rule-id", OTHER_RULE)

    assert (code, report["checks"][check]) == (1, "failed"), report["steps"]
    failed = [step for step in report["steps"] if step["result"] == "failed"]
    assert any(step["check"] == check and says in step["detail"] for step in failed), failed
    assert _left(apim) == []
    # Whatever the gateway does, no more is billed than the help says.
    assert gateway.billed <= 2


@pytest.mark.parametrize(
    ("case", "check", "says"),
    [
        ("one identity", proof_module.SIGNS_IN, "the only one this gateway has"),
        ("long token", proof_module.AGAIN, "Use a rule whose tokens last"),
        # Kept for 30 seconds, as one is when Anthropic doesn't say how long it lasts.
        ("one minute", proof_module.AGAIN, "doesn't say when the token expires"),
        ("no lifetime", proof_module.AGAIN, "doesn't say when the token expires"),
        ("later unknown", proof_module.AGAIN, "doesn't say when the token expires"),
        # The first token lasts ten minutes, which is short enough, and the next one forty.
        ("short first", proof_module.AGAIN, "Use a rule whose tokens last"),
        ("new subject", proof_module.AGAIN, "a new Entra token"),
        ("no entra", proof_module.NOT_COVERED, "Anthropic was never asked"),
        ("silent", proof_module.NOT_COVERED, "with nothing, not with the 401"),
        ("malformed", proof_module.NOT_COVERED, "with 400, not with the 401"),
        ("no other rule", proof_module.NOT_COVERED, ""),
    ],
)
async def test_what_a_run_cant_show_is_not_a_pass_or_a_failure(
    case: str, check: str, says: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    lasts = {"long token": 3600, "one minute": 60, "no lifetime": None, "short first": 2400}
    apim, gateway = _gateway(case, lasts=lasts.get(case, 120))
    if case == "one identity":
        apim.identity = {"type": "SystemAssigned", "principalId": APIM_PRINCIPAL_ID}
    options = [] if case == "no other rule" else ["--other-rule-id", OTHER_RULE]

    code, report = await _run(monkeypatch, tmp_path, apim, gateway, *options)

    expected = dict.fromkeys(proof_module.CHECKS, "confirmed")
    assert (code, report["checks"]) == (1, {**expected, check: "notRun"}), report["steps"]
    assert says in " ".join(step["detail"] for step in report["steps"] if step["check"] == check)


async def test_a_policy_the_gateway_wont_save_stops_the_run_and_is_removed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    apim, gateway = _gateway()
    apim.fail_write(f"apis/{NAMES.model(proof_module.SEEN)}/policies/policy", 400)

    code, report = await _run(monkeypatch, tmp_path, apim, gateway)

    assert (code, report["checks"][proof_module.SIGNS_IN]) == (1, "failed")
    assert (gateway.traded, _left(apim)) == ([], [])


async def test_without_run_it_only_reads(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    apim, _ = _gateway()
    monkeypatch.setattr(proof_module, "HeldCredential", _credential)
    monkeypatch.setattr(proof_module, "ArmClient", lambda _credential: build_arm_client(apim))

    assert await proof_module.run(proof_module.parse(ARGUMENTS)) == 0
    assert apim.writes == [] and "a user-assigned one too" in capsys.readouterr().out

    apim.identity = {"type": "UserAssigned", "userAssignedIdentities": {}}
    with pytest.raises(proof_module.ProofFailed, match="no system-assigned identity"):
        await proof_module.run(proof_module.parse(ARGUMENTS))


async def test_a_cut_off_run_is_removed_with_only_its_id(monkeypatch: pytest.MonkeyPatch) -> None:
    apim, _ = _gateway()
    arm, resource = build_arm_client(apim), ApimResourceId.parse(RESOURCE_ID)
    fixture = proof_module.Fixture(arm, resource, NAMES)
    await guard_module.RunGuard(arm, resource, RUN, proof_module.WHAT).start(fixture.begin)
    await fixture.create_echo()
    settings = proof_module.settings_from(proof_module.parse(ARGUMENTS))
    for kind in settings.kinds:
        await fixture.create_model("https://gateway.example.com", settings, kind)
    monkeypatch.setattr(proof_module, "HeldCredential", _credential)
    monkeypatch.setattr(proof_module, "ArmClient", lambda _credential: build_arm_client(apim))

    def remove(run: str) -> Any:
        return proof_module.run(proof_module.parse(["--gateway", RESOURCE_ID, "--remove", run]))

    with pytest.raises(proof_module.ProofFailed, match="Another run's items"):
        await fixture.require_untouched_gateway()
    with pytest.raises(guard_module.GatewayBusy, match=RUN):
        await remove("ffffffff")
    assert _left(apim) != []
    assert await remove(RUN) == 0
    assert _left(apim) == [] and f"namedValues/{guard_module.MARKER}" not in apim.written


@pytest.mark.parametrize("side", ["frontend", "backend"])
@pytest.mark.parametrize("options", [[], ["--run"]])
async def test_a_gateway_that_would_log_the_token_is_refused_before_it_writes(
    side: str, options: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    apim, _ = _gateway()
    logged = {"request": {"headers": ["Accept"]}, "response": {"headers": []}}
    apim.written["diagnostics/applicationinsights"] = {"properties": {side: logged}}
    monkeypatch.setattr(proof_module, "HeldCredential", _credential)
    monkeypatch.setattr(proof_module, "ArmClient", lambda _credential: build_arm_client(apim))

    assert await proof_module.run(proof_module.parse(ARGUMENTS)) == 0
    logged["request"]["headers"].append("AUTHORIZATION")
    with pytest.raises(proof_module.ProofFailed, match=r"\(applicationinsights\) log the Auth"):
        await proof_module.run(proof_module.parse([*ARGUMENTS, *options]))
    assert apim.writes == []


def _service_policy(backend: str) -> str:
    return (
        "<policies><inbound><cors /></inbound><backend><!-- ours -->"
        f"{backend}</backend><outbound /><on-error /></policies>"
    )


@pytest.mark.parametrize(
    ("policy", "says"),
    [
        (
            _service_policy('<retry condition="@(true)" count="3"><forward-request /></retry>'),
            "it has: retry",
        ),
        (_service_policy("<forward-request /><forward-request />"), "forward-request, forward-"),
        (_service_policy('<include-fragment fragment-id="ours" />'), "include-fragment"),
        (_service_policy(""), "it has: nothing"),
        ("<policies><inbound /></policies>", "it has: nothing"),
        ("<policies><backend>", "couldn't be read"),
        (_service_policy('<forward-request follow-redirects="true" />'), "follows redirects"),
        # What an expression gives isn't known until a call comes.
        (_service_policy('<forward-request follow-redirects="@(true)" />'), "follows redirects"),
        (_service_policy('<forward-request follow-redirects="" />'), "follows redirects"),
    ],
    ids=[
        "retry", "twice", "fragment", "empty", "missing", "broken",
        "redirects", "redirects by expression", "redirects unclear",
    ],
)
@pytest.mark.parametrize("options", [[], ["--run"]])
async def test_a_gateway_that_could_send_a_message_twice_is_refused_before_it_writes(
    options: list[str], policy: str, says: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    apim, _ = _gateway()
    apim.service_policy = policy
    monkeypatch.setattr(proof_module, "HeldCredential", _credential)
    monkeypatch.setattr(proof_module, "ArmClient", lambda _credential: build_arm_client(apim))

    with pytest.raises(proof_module.ProofFailed, match=says):
        await proof_module.run(proof_module.parse([*ARGUMENTS, *options]))
    assert apim.writes == []


@pytest.mark.parametrize(
    "policy",
    [
        None,
        _service_policy('<forward-request timeout="60" />'),
        FORWARDS_ONCE,
        _service_policy('<forward-request follow-redirects="false" />'),
    ],
    ids=["none saved", "with a comment", "as new", "without redirects"],
)
async def test_a_gateway_that_sends_each_call_once_is_ready(
    policy: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    apim, _ = _gateway()
    apim.service_policy = policy
    monkeypatch.setattr(proof_module, "HeldCredential", _credential)
    monkeypatch.setattr(proof_module, "ArmClient", lambda _credential: build_arm_client(apim))

    assert await proof_module.run(proof_module.parse(ARGUMENTS)) == 0


async def test_a_policy_changed_before_the_run_held_the_gateway_is_seen(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    apim, gateway = _gateway()
    take = proof_module.RunGuard.take

    async def changed(guard: Any) -> None:
        await take(guard)
        apim.service_policy = _service_policy("<forward-request /><forward-request />")

    monkeypatch.setattr(proof_module.RunGuard, "take", changed)
    with pytest.raises(proof_module.ProofFailed, match="forward a call once"):
        await _run(monkeypatch, tmp_path, apim, gateway)
    assert (_left(apim), gateway.billed) == ([], 0)


async def test_a_gateway_without_a_token_cache_is_refused_before_it_writes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    apim, gateway = _gateway()
    apim.sku_name = "Consumption"

    with pytest.raises(proof_module.ProofFailed, match="no built-in cache"):
        await _run(monkeypatch, tmp_path, apim, gateway)
    assert (apim.writes, gateway.traded) == ([], [])


@pytest.mark.parametrize("kind", ["real", "seen", "outside"])
def test_each_model_has_mosaics_policy_and_one_more_header_on_its_answers(
    kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    rendered = []

    def render(*args: Any) -> Any:
        rendered.append(render_governed_policy(*args))
        return rendered[-1]

    monkeypatch.setattr(proof_module, "render_governed_policy", render)
    settings = proof_module.settings_from(
        proof_module.parse([*ARGUMENTS, "--other-rule-id", OTHER_RULE])
    )

    _, written = proof_module.policies(NAMES, settings, kind)
    ours, theirs = ET.fromstring(written), ET.fromstring(rendered[-1].api_policy_xml)
    added = f"set-header[@name='{proof_module.WITNESS}']"
    # On what comes back, and on the answers that end a call. Never on what is sent.
    assert len(ours.findall(f".//{added}")) == 3
    assert ours.find(f"inbound/{added}") is None and ours.find(f"backend/{added}") is None
    for parent in ours.iter():
        for header in parent.findall(added):
            parent.remove(header)
    assert ET.canonicalize(ET.tostring(ours), strip_text=True) == ET.canonicalize(
        ET.tostring(theirs), strip_text=True
    )


def test_what_the_policies_say_about_a_call_when_they_run_as_csharp(tmp_path: Path) -> None:
    subject, token = _entra_token(APIM_PRINCIPAL_ID, 7), "sk-ant-oat01-fictional"
    keep, witness = (KEEP_VARIABLE, "@(60)"), proof_module.WITNESS_EXPRESSION
    arrived = proof_module.ARRIVED_EXPRESSION
    refused = proof_module.REFUSED_EXPRESSION.replace("STEP", "1")
    got = {TOKEN_VARIABLE: token}

    signed_in, reused, odd, anthropics, entras, none, denied, silent = run_expressions(
        tmp_path,
        [
            Steps("{}", [keep, ("said", witness)], given={SUBJECT_VARIABLE: subject, **got}),
            Steps("{}", [("said", witness)], given=got),
            Steps("{}", [keep, ("said", witness)], given={SUBJECT_VARIABLE: "no token", **got}),
            Steps(
                "{}",
                [("said", arrived)],
                headers={"Authorization": f"Bearer {token}", "X-Other": "value"},
                query={"beta": "true", "subscription-key": "a-key"},
            ),
            Steps("{}", [("said", arrived)], headers={"Authorization": f"Bearer {subject}"}),
            Steps("{}", [("said", arrived)]),
            Steps("{}", [("said", refused)], replies={REPLY_VARIABLE: (401, "{}")}),
            Steps("{}", [("said", refused)]),
        ],
    )

    credential = _hash(f"Bearer {token}")
    assert json.loads(signed_in[-1]) == {
        "signedIn": True, "credential": credential, "holder": APIM_PRINCIPAL_ID,
        "subject": _hash(subject), "keep": 60,
    }
    assert json.loads(reused[-1]) == {"signedIn": False, "credential": credential}
    assert json.loads(odd[-1])["holder"] == ""
    assert json.loads(anthropics[-1]) == {
        "kind": "anthropic", "credential": credential,
        "headers": ["Authorization", "X-Other"], "query": ["beta", "subscription-key"],
    }
    assert json.loads(entras[-1])["kind"] == "entra"
    assert json.loads(none[-1])["kind"] == "none"
    assert json.loads(denied[-1]) == {"step": 1, "status": 401}
    assert json.loads(silent[-1]) == {"step": 1, "status": 0}
    # Only digests and names come back, never a credential.
    everything = "".join(said[-1] for said in (signed_in, reused, anthropics, entras))
    assert not re.search("sk-ant|eyJ|a-key", everything)


@pytest.mark.parametrize(
    ("keep", "lasts"), [(30, None), (31, 62), (60, 120), (299, 599), (300, 600), (3300, 3600)]
)
def test_how_long_a_token_lasts_is_never_understated(keep: int, lasts: int | None) -> None:
    said = proof_module.SignIn("", True, keep=keep).lasts

    assert said is None if lasts is None else lasts <= said <= lasts + 1


@pytest.mark.parametrize(
    "wrong",
    [
        ["--rule-id", "nope"],
        ["--organization-id", "nope"],
        ["--audience", "https://a"],
        # It has the right shape, but no other service may be sent a token for it.
        ["--audience", "api://AzureADTokenExchange"],
    ],
)
def test_settings_mosaic_would_refuse_stop_before_anything_is_read(wrong: list[str]) -> None:
    with pytest.raises(proof_module.ProofFailed, match="Nothing was changed"):
        proof_module.settings_from(proof_module.parse([*ARGUMENTS, *wrong]))


def test_only_a_removal_can_leave_out_the_settings() -> None:
    with pytest.raises(SystemExit):
        proof_module.parse(["--gateway", RESOURCE_ID, "--run"])
    with pytest.raises(SystemExit):
        proof_module.parse([*ARGUMENTS, "--model", "gpt-5"])
    assert proof_module.parse(["--gateway", RESOURCE_ID, "--remove", RUN]).remove == RUN


# -- OpenAI ----------------------------------------------------------------------------------------

OPENAI_MODEL = "gpt-fictional-1"
PROVIDER_ID, ACCOUNT, OTHER_ACCOUNT = "wip_Fictional", "svc_acct_Mapped", "svc_acct_Unmapped"
OPENAI_ARGUMENTS = [
    "--provider", "openAi", "--gateway", RESOURCE_ID, "--identity-provider-id", PROVIDER_ID,
    "--service-account-id", ACCOUNT, "--audience", AUDIENCE, "--model", OPENAI_MODEL,
]
OTHER = ["--other-service-account-id", OTHER_ACCOUNT]
OPENAI = proof_module.OPENAI
SIGNS_IN, ONLY_OPENAIS, AGAIN, SECOND_REFUSED = OPENAI.checks


class PretendOpenAi(PretendGateway):
    """The same gateway, with OpenAI behind it. Its tokens look like Entra's, as they may."""

    arguments, model = OPENAI_ARGUMENTS, OPENAI_MODEL
    calls, token_url = "https://api.openai.com/v1", openai_federation.TOKEN_URL
    refused_body, covered = openai_federation.SIGN_IN_REFUSED_BODY, ACCOUNT
    token, own_header, forwarded = "eyJopenai.{}.signature", "X-Request-Id", "OpenAI-Organization"
    refuses: ClassVar[dict[str, int]] = {
        "silent": 0, "malformed": 400, "forbidden": 403, "missing": 404, "busy": 429, "down": 503,
    }

    def _exchange(self, inbound: ET.Element) -> tuple[str, dict[str, Any]] | httpx.Response:
        signed_in = super()._exchange(inbound)
        asked = self._policy(NAMES.model("seen")).findtext(
            f"outbound/set-header[@name='{proof_module.WITNESS}']/value"
        )
        if isinstance(signed_in, tuple) and signed_in[1]["signedIn"] and "entraLasts" in str(asked):
            signed_in[1]["entraLasts"] = 86_400
        return signed_in

    def _answers(
        self, token: str, sent: dict[str, Any], headers: dict[str, str]
    ) -> httpx.Response:
        if self.issued.get(token, 0.0) <= self.now:
            return httpx.Response(401, json={"error": {}}, headers=headers)
        if self.broken == "narrow":
            return httpx.Response(403, json={"error": {}}, headers=headers)
        self.billed += 1
        assert sent["max_completion_tokens"] == 16 and "max_tokens" not in sent
        if self.broken == "no answer":
            return httpx.Response(200, json={"object": "error"}, headers=headers)
        if not sent.get("stream"):
            answer = {
                "object": "chat.completion",
                "choices": [{"message": {"content": "ready"}, "finish_reason": "stop"}],
                "usage": {"completion_tokens": 2},
            }
            if self.broken == "no text":
                answer = {
                    "object": "chat.completion",
                    "choices": [{"message": {"content": None}, "finish_reason": "length"}],
                    "usage": {
                        "completion_tokens": 16,
                        "completion_tokens_details": {"reasoning_tokens": 16},
                    },
                }
            return httpx.Response(200, json=answer, headers=headers)
        # OpenAI counts only if it's asked. This caller doesn't, so the gateway has to.
        fragment = self.apim.written[f"policyFragments/{NAMES.model('real')}"]
        assert "stream_options" not in sent
        assert "include_usage" in fragment["properties"]["value"]
        # Only two of these hold text. The first says who speaks, and the fourth why it ends.
        first = {"choices": [{"delta": {"role": "assistant", "content": ""}}], "usage": None}
        text = {"choices": [{"delta": {"content": "ready"}}], "usage": None}
        ends = {"choices": [{"delta": {}, "finish_reason": "stop"}], "usage": None}
        counts = {"choices": [], "usage": {"completion_tokens": 2}}
        lines = [json.dumps(item) for item in (first, text, text, ends, counts)] + ["[DONE]"]
        if self.broken == "cut off":
            lines = lines[:-1]
        if self.broken == "uncounted":
            lines = [*lines[:4], lines[-1]]
        if self.broken == "empty":
            lines = lines[4:]
        if self.broken == "no text streamed":
            lines = [lines[0], *lines[3:]]
        if self.broken == "error halfway":
            lines = [*lines[:2], json.dumps({"error": {}}), *lines[2:]]
        return httpx.Response(
            200,
            text="".join(f"data: {line}\n\n" for line in lines),
            headers={**headers, "Content-Type": "text/event-stream; charset=utf-8"},
        )

    def _kind(self, credential: str) -> dict[str, str]:
        said = {"kind": "bearer"}
        if '"token"' in str(self._policy(NAMES.echo).findtext(".//set-body")):
            said["token"] = _hash(credential.removeprefix("Bearer "))
        return said


def _openai(broken: str = "", *, lasts: int | None = 3600) -> tuple[FakeApim, PretendOpenAi]:
    apim, _ = _gateway()
    return apim, PretendOpenAi(apim, broken, lasts=lasts)


def _said(report: dict[str, Any], check: str) -> str:
    return " ".join(step["detail"] for step in report["steps"] if step["check"] == check)


async def test_a_whole_run_for_openai_confirms_every_check_and_leaves_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    apim, gateway = _openai()

    code, report = await _run(monkeypatch, tmp_path, apim, gateway, *OTHER)

    assert report["checks"] == dict.fromkeys(OPENAI.checks, "confirmed"), report["steps"]
    assert code == 0
    assert report["removed"] and report["heldTheGateway"] and report["otherListedItemsUnchanged"]
    assert _left(apim) == []
    # What the help says it costs, and how long it holds the gateway.
    assert gateway.billed == 2 and 3600 <= gateway.now < 3900
    assert (report["provider"], report["region"]) == ("openAi", "Global")
    assert "made to last 1440 minutes" in _said(report, SIGNS_IN)
    assert "refused the sign-in, status 401." in _said(report, SECOND_REFUSED)
    said = capsys.readouterr().out + json.dumps(report)
    for private in (
        "eyJ", _hash(gateway.traded[0]), APIM_PRINCIPAL_ID, USER_ASSIGNED, PROVIDER_ID, ACCOUNT,
        OTHER_ACCOUNT, AUDIENCE, RESOURCE_ID, "openai.com", "gateway.example", "key of",
    ):
        assert private not in said, private
    assert "Anthropic" not in said and "Claude" not in said


@pytest.mark.parametrize(
    ("broken", "check", "says"),
    [
        ("other identity", SIGNS_IN, "another identity"),
        ("no answer", SIGNS_IN, "isn't a chat completion"),
        ("narrow", SIGNS_IN, "A chat call got 403"),
        ("lets nobody in", SIGNS_IN, "answered the sign-in with 401. Compare the issuer"),
        ("entra", ONLY_OPENAIS, "Entra token arrived"),
        ("swaps", ONLY_OPENAIS, "Another token arrived"),
        ("forwards", ONLY_OPENAIS, "openai-organization"),
        ("forwards query", ONLY_OPENAIS, "api-key, beta, subscription-key"),
        ("uncached", ONLY_OPENAIS, "each signed in"),
        ("once", AGAIN, "got 502"),
        ("stale", AGAIN, "got 401"),
        ("cut off", AGAIN, "isn't a whole chat completion"),
        ("uncounted", AGAIN, "isn't a whole chat completion"),
        ("empty", AGAIN, "isn't a whole chat completion"),
        ("no text streamed", AGAIN, "isn't a whole chat completion"),
        ("error halfway", AGAIN, "isn't a whole chat completion"),
        ("covers all", SECOND_REFUSED, "got 200, not 502"),
        ("leaks", SECOND_REFUSED, "another body"),
        ("leaks headers", SECOND_REFUSED, "x-request-id"),
    ],
)
async def test_a_gateway_that_gets_one_thing_wrong_with_openai_fails_its_check(
    broken: str, check: str, says: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    apim, gateway = _openai(broken)

    code, report = await _run(monkeypatch, tmp_path, apim, gateway, *OTHER)

    assert (code, report["checks"][check]) == (1, "failed"), report["steps"]
    failed = [step for step in report["steps"] if step["result"] == "failed"]
    assert any(step["check"] == check and says in step["detail"] for step in failed), failed
    assert _left(apim) == []
    assert gateway.billed <= 2


@pytest.mark.parametrize(
    ("case", "check", "says"),
    [
        ("one identity", SIGNS_IN, "the only one this gateway has"),
        ("no lifetime", AGAIN, "doesn't say when the token expires"),
        ("later unknown", AGAIN, "doesn't say when the token expires"),
        ("new subject", AGAIN, "a new Entra token"),
        ("no entra", SECOND_REFUSED, "OpenAI was never asked"),
        ("silent", SECOND_REFUSED, "with nothing, not with a refusal"),
        # These two say to try again, or that OpenAI has a problem. They don't refuse the gateway.
        ("busy", SECOND_REFUSED, "with 429, not with a refusal"),
        ("down", SECOND_REFUSED, "with 503, not with a refusal"),
        ("no other account", SECOND_REFUSED, ""),
    ],
)
async def test_what_a_run_for_openai_cant_show_is_not_a_pass_or_a_failure(
    case: str, check: str, says: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    apim, gateway = _openai(case, lasts=None if case == "no lifetime" else 3600)
    if case == "one identity":
        apim.identity = {"type": "SystemAssigned", "principalId": APIM_PRINCIPAL_ID}

    code, report = await _run(
        monkeypatch, tmp_path, apim, gateway, *([] if case == "no other account" else OTHER)
    )

    expected = {**dict.fromkeys(OPENAI.checks, "confirmed"), check: "notRun"}
    assert (code, report["checks"]) == (1, expected), report["steps"]
    assert says in _said(report, check)


@pytest.mark.parametrize(
    ("broken", "status"), [("malformed", 400), ("forbidden", 403), ("missing", 404)]
)
async def test_any_refusal_of_openais_is_recorded_without_a_reason(
    broken: str, status: int, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    apim, gateway = _openai(broken)

    code, report = await _run(monkeypatch, tmp_path, apim, gateway, *OTHER)

    assert (code, report["checks"][SECOND_REFUSED]) == (0, "confirmed"), report["steps"]
    said = _said(report, SECOND_REFUSED)
    assert f"OpenAI refused the sign-in, status {status}." in said
    # OpenAI would refuse a mistyped account too, so neither the report nor its check's name may say
    # that a missing mapping was the reason.
    assert "doesn't show why" in said and "doesn't prove that a missing mapping" in said
    assert SECOND_REFUSED == "secondAccountRefused"


@pytest.mark.parametrize("pretend", [_gateway, _openai])
@pytest.mark.parametrize(("broken", "billed"), [("no answer", 1), ("lets nobody in", 0)])
async def test_a_first_call_that_fails_isnt_followed_by_a_wait_or_another_bill(
    broken: str,
    billed: int,
    pretend: Callable[[str], tuple[FakeApim, PretendGateway]],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    apim, gateway = pretend(broken)

    code, report = await _run(monkeypatch, tmp_path, apim, gateway)

    assert (code, report["checks"][AGAIN]) == (1, "notRun"), report["steps"]
    assert gateway.billed == billed and gateway.now < 100


@pytest.mark.parametrize(
    ("pretend", "ended"),
    [(_gateway, "stop reason is max_tokens"), (_openai, "finish reason is length")],
)
async def test_a_first_answer_without_text_says_what_came_instead_and_isnt_waited_on(
    pretend: Callable[[str], tuple[FakeApim, PretendGateway]],
    ended: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    apim, gateway = pretend("no text")

    code, report = await _run(monkeypatch, tmp_path, apim, gateway)

    # Signing in worked, so nothing failed. But there's no answer, so nothing is confirmed either.
    assert (code, report["checks"][SIGNS_IN], report["checks"][AGAIN]) == (1, "notRun", "notRun")
    said = _said(report, SIGNS_IN)
    assert ended in said and "16 of its 16 output tokens went to reasoning" in said
    assert "Use one that doesn't" in said
    assert gateway.billed == 1 and gateway.now < 100


@pytest.mark.parametrize("content", [None, "", " \n", [], {"text": "ready"}])
def test_only_words_count_as_openais_answer(content: Any) -> None:
    said = {
        "choices": [{"message": {"content": content}, "finish_reason": "sk-Not a reason"}],
        "usage": {"completion_tokens": 2},
    }

    instead = OPENAI.without_text(said)

    # What isn't one of OpenAI's own words for it isn't repeated.
    assert "finish reason is missing or unknown" in instead and "sk-" not in instead
    assert "doesn't say how many" in instead
    assert OPENAI.without_text({"choices": None, "usage": None}) == instead
    said["choices"].append({"message": {"content": "ready"}})
    assert OPENAI.without_text(said) == ""


@pytest.mark.parametrize(("pretend", "lasts"), [(_gateway, 480), (_openai, 3600)])
async def test_the_wait_lasts_until_the_last_token_has_expired(
    pretend: Callable[..., tuple[FakeApim, PretendGateway]],
    lasts: int,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The first token lasts a quarter as long, and by the next call Azure has a new one too."""

    apim, gateway = pretend("short first", lasts=lasts)
    options = OTHER if pretend is _openai else ["--other-rule-id", OTHER_RULE]

    code, report = await _run(monkeypatch, tmp_path, apim, gateway, *options)

    assert (code, set(report["checks"].values())) == (0, {"confirmed"}), report["steps"]
    # As long as it takes and hardly longer, so the gateway isn't held for nothing.
    assert gateway.billed == 2 and lasts <= gateway.now < lasts + 60


@pytest.mark.parametrize("pretend", [_gateway, _openai])
@pytest.mark.parametrize("broken", ["lost", "says nothing", *UNREADABLE])
async def test_a_lost_answer_leaves_the_last_expiry_unknown_so_it_doesnt_wait(
    broken: str,
    pretend: Callable[[str], tuple[FakeApim, PretendGateway]],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    apim, gateway = pretend(broken)

    code, report = await _run(monkeypatch, tmp_path, apim, gateway)

    assert gateway.lost
    assert (code, report["checks"][proof_module.AGAIN]) == (1, "notRun"), report["steps"]
    # The step that made the call still fails by itself, unless its answer never came.
    [step] = [item for item in report["steps"] if item["step"] == "Caller's keys stay behind"]
    assert step["result"] == ("notRun" if broken == "lost" else "failed")
    assert "may have got a token that expires later" in _said(report, proof_module.AGAIN)
    assert gateway.billed == 1 and gateway.now < 100


async def test_a_run_that_finds_an_earlier_runs_token_measures_nothing_and_doesnt_wait(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    apim, gateway = _openai()
    exchange = gateway._exchange

    def held(inbound: ET.Element) -> Any:
        lookup = inbound.find("cache-lookup-value")
        assert lookup is not None
        # OpenAI never gave one to the account that has no mapping.
        if ACCOUNT in str(inbound.findtext(".//send-request/set-body")):
            gateway.cache.setdefault(lookup.attrib["key"], ("eyJearlier.0.signature", 0.0, 3000.0))
            gateway.issued.setdefault("eyJearlier.0.signature", 3300.0)
        return exchange(inbound)

    monkeypatch.setattr(gateway, "_exchange", held)
    code, report = await _run(monkeypatch, tmp_path, apim, gateway, *OTHER)

    assert (code, set(report["checks"].values())) == (1, {"notRun"}), report["steps"]
    assert gateway.billed == 1 and gateway.now < 100
    assert "already held a token" in _said(report, SIGNS_IN)
    assert "never saw the gateway's Entra token" in _said(report, ONLY_OPENAIS)


async def test_a_regional_address_is_called_and_only_its_region_is_reported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    apim, gateway = _openai()
    gateway.calls = "https://eu.api.openai.com/v1"

    code, report = await _run(
        monkeypatch, tmp_path, apim, gateway, *OTHER, "--endpoint", "https://eu.api.openai.com"
    )

    assert (code, gateway.billed, report["region"]) == (0, 2, "Europe"), report["steps"]
    assert "openai.com" not in json.dumps(report)


@pytest.mark.parametrize(
    ("setting", "says"),
    [
        ("log", "so OpenAI's token would be written"),
        ("retry", "A billed chat call could be sent twice"),
        ("redirects", "a billed chat call again, and OpenAI's token with it"),
    ],
)
@pytest.mark.parametrize("options", [[], ["--run"]])
async def test_a_gateway_unfit_for_openai_is_refused_before_it_writes(
    options: list[str], setting: str, says: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    apim, _ = _openai()
    monkeypatch.setattr(proof_module, "HeldCredential", _credential)
    monkeypatch.setattr(proof_module, "ArmClient", lambda _credential: build_arm_client(apim))
    assert await proof_module.run(proof_module.parse(OPENAI_ARGUMENTS)) == 0

    if setting == "log":
        logged = {"backend": {"request": {"headers": ["Authorization"]}}}
        apim.written["diagnostics/applicationinsights"] = {"properties": logged}
    if setting == "retry":
        apim.service_policy = _service_policy("<retry><forward-request /></retry>")
    if setting == "redirects":
        apim.service_policy = _service_policy('<forward-request follow-redirects="true" />')
    with pytest.raises(proof_module.ProofFailed, match=says):
        await proof_module.run(proof_module.parse([*OPENAI_ARGUMENTS, *options]))
    assert apim.writes == []


@pytest.mark.parametrize("kind", ["real", "seen", "outside"])
def test_each_openai_model_has_mosaics_policy_and_one_more_header_on_its_answers(
    kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    rendered = []

    def render(*args: Any) -> Any:
        rendered.append(render_governed_policy(*args))
        return rendered[-1]

    monkeypatch.setattr(proof_module, "render_governed_policy", render)
    settings = proof_module.settings_from(proof_module.parse([*OPENAI_ARGUMENTS, *OTHER]))

    fragment, written = proof_module.policies(NAMES, settings, kind)
    ours, theirs = ET.fromstring(written), ET.fromstring(rendered[-1].api_policy_xml)
    added = f"set-header[@name='{proof_module.WITNESS}']"
    assert len(ours.findall(f".//{added}")) == 3
    assert ours.find(f"inbound/{added}") is None and ours.find(f"backend/{added}") is None
    for parent in ours.iter():
        for header in parent.findall(added):
            parent.remove(header)
    assert ET.canonicalize(ET.tostring(ours), strip_text=True) == ET.canonicalize(
        ET.tostring(theirs), strip_text=True
    )
    # Nothing that has to be on the gateway already, and the account this model signs in as.
    assert "{{" not in fragment + written
    assert (OTHER_ACCOUNT if kind == "outside" else ACCOUNT) in written


def test_what_the_openai_policies_say_about_a_call_when_they_run_as_csharp(tmp_path: Path) -> None:
    claims = {"oid": APIM_PRINCIPAL_ID, "iat": 1_800_000_000, "exp": 1_800_086_400}
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    subject, token = f"eyJhbGciOiJub25lIn0.{body}.signature", "eyJopenai.7.signature"
    undated = _entra_token(APIM_PRINCIPAL_ID, 7)
    keep, witness = (KEEP_VARIABLE, "@(3300)"), proof_module.OPENAI_WITNESS_EXPRESSION
    arrived, got = proof_module.OPENAI_ARRIVED_EXPRESSION, {TOKEN_VARIABLE: token}

    signed_in, unsaid, reused, bearer, other, none = run_expressions(
        tmp_path,
        [
            Steps("{}", [keep, ("said", witness)], given={SUBJECT_VARIABLE: subject, **got}),
            Steps("{}", [keep, ("said", witness)], given={SUBJECT_VARIABLE: undated, **got}),
            Steps("{}", [("said", witness)], given=got),
            Steps(
                "{}",
                [("said", arrived)],
                headers={"Authorization": f"Bearer {token}", "X-Other": "value"},
                query={"beta": "true"},
            ),
            Steps("{}", [("said", arrived)], headers={"Authorization": "Basic secret"}),
            Steps("{}", [("said", arrived)]),
        ],
    )

    credential = _hash(f"Bearer {token}")
    known = {
        "signedIn": True, "credential": credential, "holder": APIM_PRINCIPAL_ID, "keep": 3300
    }
    assert json.loads(signed_in[-1]) == {**known, "subject": _hash(subject), "entraLasts": 86_400}
    assert json.loads(unsaid[-1]) == {**known, "subject": _hash(undated)}
    assert json.loads(reused[-1]) == {"signedIn": False, "credential": credential}
    assert json.loads(bearer[-1]) == {
        "kind": "bearer", "credential": credential, "token": _hash(token),
        "headers": ["Authorization", "X-Other"], "query": ["beta"],
    }
    assert (json.loads(other[-1])["kind"], json.loads(none[-1])["kind"]) == ("other", "none")
    everything = "".join(said[-1] for said in (signed_in, unsaid, reused, bearer, other))
    assert not re.search("eyJ|secret", everything)


@pytest.mark.parametrize(
    ("arguments", "says"),
    [
        ([*OPENAI_ARGUMENTS, "--model", MODEL], "one of OpenAI's model IDs"),
        ([*OPENAI_ARGUMENTS, "--model", "gpt 5"], "one of OpenAI's model IDs"),
        ([*OPENAI_ARGUMENTS, "--rule-id", RULE], "--rule-id can't be used with --provider openAi"),
        ([*ARGUMENTS, *OTHER], "--other-service-account-id can't be used with --provider anthro"),
        ([*ARGUMENTS, "--endpoint", "https://api.openai.com"], "--endpoint can't be used"),
        ([*OPENAI_ARGUMENTS, "--endpoint", "https://api.openai.com.example"], "OpenAI API's addre"),
        ([*OPENAI_ARGUMENTS, "--endpoint", "http://api.openai.com"], "OpenAI API's address is"),
        (["--provider", "openAi", *ARGUMENTS[:2]], "--identity-provider-id, --service-account-id"),
    ],
)
def test_each_provider_takes_only_its_own_settings(
    arguments: list[str], says: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit):
        proof_module.parse(arguments)
    assert says in " ".join(capsys.readouterr().err.split())


@pytest.mark.parametrize(
    "wrong",
    [
        ["--identity-provider-id", "not one"],
        ["--service-account-id", "not one"],
        ["--other-service-account-id", "not one"],
        ["--audience", "https://a"],
        ["--audience", "api://AzureADTokenExchange"],
    ],
)
def test_openai_settings_mosaic_would_refuse_stop_before_anything_is_read(wrong: list[str]) -> None:
    with pytest.raises(proof_module.ProofFailed, match="Nothing was changed"):
        proof_module.settings_from(proof_module.parse([*OPENAI_ARGUMENTS, *wrong]))
