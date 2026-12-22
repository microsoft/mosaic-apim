"""What a self-hosted gateway's policy says about each call, and that MOSAIC's queries can read it.

Each trace's C# is worked out here as the gateway would, then handed to the same stand-in for
Application Insights the rollup's tests use. So these fail if the policy and the queries ever stop
agreeing on what a trace holds.
"""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest
import test_access_policy as models
import test_mcp_access_policy as servers
import test_pool_policy_governed as pools
from mosaic_api.domain import GatewayRuntimeChoice, McpAuthMode
from mosaic_api.integrations import runtime_usage_policy as written
from mosaic_api.integrations.access_policy import render_governed_policy
from mosaic_api.integrations.loganalytics import QueryWindow, Row, served_by
from mosaic_api.integrations.loganalytics.kql import LLM_LOG_MARGIN
from mosaic_api.integrations.loganalytics.runtime_kql import (
    runtime_calls_query,
    runtime_denials_query,
    runtime_probe_query,
)
from mosaic_api.integrations.mcp_access_policy import render_mcp_policy
from mosaic_api.integrations.trace_keys import PLACED_KEYS, PLACED_KINDS, TRACE_KEYS
from runtime_logs_double import FakeRuntimeLogs, TraceRow

RUNTIME = "plant-edge"
# The API Management service both of the borrowed publications are on.
SERVICE = models._publication().gateway_id.lower()
assert servers._publication().gateway_id.lower() == SERVICE
CHOICE = GatewayRuntimeChoice(kind="selfHosted", runtime_id="runtime-plant")
WHEN = datetime(2026, 3, 18, 10, tzinfo=UTC)
WINDOW = QueryWindow(WHEN.replace(hour=0), WHEN.replace(hour=0) + timedelta(days=1))
_LITERALS = re.compile(r'"(?:[^"\\]|\\.)*"(?: \+ "(?:[^"\\]|\\.)*")*')


@dataclass
class Policies:
    fragment: ET.Element
    api: ET.Element
    api_name: str
    facets: list[tuple[str, dict[str, str]]]


def _model(runtime: str | None = RUNTIME, **snapshot: object) -> Policies:
    publication = models._publication(runtime_target=CHOICE if runtime else None)
    result = render_governed_policy(
        publication, models._snapshot(**snapshot), self_hosted_gateway=runtime
    )
    return _policies(result, publication.api_name)


def _server(runtime: str | None = RUNTIME, **snapshot: object) -> Policies:
    publication = servers._publication(runtime_target=CHOICE if runtime else None)
    result = render_mcp_policy(
        publication,
        servers._snapshot(**snapshot),
        backend_auth=McpAuthMode.NONE,
        backend_audience=None,
        runtime=(runtime, "https://edge.contoso.com") if runtime else None,
    )
    return _policies(result, publication.api_name)


def _policies(result: object, api_name: str) -> Policies:
    return Policies(
        fragment=ET.fromstring(result.fragment_xml),
        api=ET.fromstring(result.api_policy_xml),
        api_name=api_name,
        facets=[
            (facet.summary, facet.attributes)
            for facet in result.facets
            if facet.element == "trace"
        ],
    )


@dataclass
class Call:
    """What the gateway knows about one call, for working out a trace's text."""

    id: str = "2F1C6A7E-0000-4000-8000-00000000000A"
    gateway: str | None = "Plant-Edge"
    grant: str = "k-edge"
    # A call that names no cost center, so the trace says the gateway chose one, and why.
    source: str = "inferred"
    status: int | None = 200
    elapsed: int = 900
    forwarded_at: int | None = 40
    error: str | None = None

    def says(self, message: str) -> str:
        if not message.startswith("@("):
            return message
        taken = None if self.forwarded_at is None else self.elapsed - self.forwarded_at
        values = {
            "context.RequestId.ToString()": self.id,
            written._SERVED_BY: self.gateway or "",
            written._STATUS: "" if self.status is None else str(self.status),
            written._BACKEND_TIME: "" if taken is None else str(taken),
            f"{written._ELAPSED}.ToString()": str(self.elapsed),
            written._ERROR_SOURCE: (self.error or "").replace(" ", "-"),
            '(string)context.Variables["mosaic-grant"]': self.grant,
            '(string)context.Variables["mosaic-member"]': "",
            '(string)context.Variables["mosaic-client"]': "app-1",
            '(string)context.Variables["mosaic-caller"]': "alice-oid",
            '(string)context.Variables["mosaic-mcp-call"]': "",
            '(string)context.Variables["mosaic-cost-center-source"]': self.source,
            '(string)context.Variables["mosaic-cost-center-reason"]': "priority",
        }
        text = message[2:-1]
        for expression in sorted(values, key=len, reverse=True):
            text = text.replace(expression, json.dumps(values[expression]))
        # Anything left over is C# this test doesn't know, which it must not pass over.
        assert _LITERALS.fullmatch(text), text
        return "".join(json.loads(part) for part in re.findall(r'"(?:[^"\\]|\\.)*"', text))


def _messages(section: ET.Element, prefix: str) -> list[str]:
    return [
        text
        for item in section.iterfind(".//trace/message")
        if f"mosaic-{prefix} v=1" in (text := item.text or "")
    ]


def _section(policies: Policies, name: str) -> ET.Element:
    found = policies.api.find(name)
    assert found is not None
    return found


async def _read(policies: Policies, traces: list[str], *, denied: bool = False) -> list[Row]:
    logs = FakeRuntimeLogs(traces=[TraceRow(WHEN, text) for text in traces])
    query = runtime_denials_query if denied else runtime_calls_query
    return await logs.query(
        "component",
        query(WINDOW, [policies.api_name], served_by(SERVICE, RUNTIME)),
        start=WINDOW.start - LLM_LOG_MARGIN,
        end=WINDOW.end + LLM_LOG_MARGIN,
    )


@pytest.mark.parametrize("render", [_model, _server])
async def test_a_served_call_reads_as_one_call(render: type) -> None:
    policies, call = render(), Call()
    [attribution] = _messages(policies.fragment, "attribution")
    [outcome] = _messages(_section(policies, "outbound"), "outcome")
    [row] = await _read(policies, [call.says(attribution), call.says(outcome)])
    assert (row["requests"], row["ok"], row["unknown"]) == (1, 1, 0)
    assert (row["g"], row["a"], row["api"]) == ("k-edge", "app-1", policies.api_name)
    assert (row["totalTime"], row["backendTime"]) == (900, 860)
    assert row["inferredRequests"] == 1
    named = Call(source="header")
    [row] = await _read(policies, [named.says(attribution), named.says(outcome)])
    assert (row["requests"], row["inferredRequests"]) == (1, 0)
    # Only what the backend itself answered says whether it was the one that throttled.
    throttled = Call(status=429)
    [row] = await _read(policies, [throttled.says(attribution), throttled.says(outcome)])
    assert (row["throttled"], row["backendThrottled"]) == (1, 1)


@pytest.mark.parametrize("render", [_model, _server])
@pytest.mark.parametrize(
    ("status", "error", "counted"),
    [
        (429, "rate-limit-by-key", "throttled"),
        (403, "quota-by-key", "quota"),
        (403, "llm-token-limit", "quota"),
        (500, "forward-request", "serverErrors"),
        (None, None, "unknown"),
    ],
)
async def test_a_call_an_error_ended_says_which(
    render: type, status: int | None, error: str | None, counted: str
) -> None:
    policies = render()
    # A limit ends the call before it is forwarded, so there is no backend time to report.
    call = Call(status=status, error=error, forwarded_at=None)
    [attribution] = _messages(policies.fragment, "attribution")
    [outcome] = _messages(_section(policies, "on-error"), "outcome")
    [row] = await _read(policies, [call.says(attribution), call.says(outcome)])
    assert (row["requests"], row[counted]) == (1, 1)
    assert (row["backendTime"], row["backendThrottled"]) == (0, 0)


@pytest.mark.parametrize("render", [_model, _server])
async def test_every_refusal_reads_as_one_refusal(render: type) -> None:
    policies = render()
    messages = [*_messages(policies.fragment, "deny"), *_messages(policies.api, "deny")]
    assert len(messages) > 3
    for message in messages:
        text = Call().says(message)
        reason = re.search(r" r=([a-z-]+)", text)
        [row] = await _read(policies, [text], denied=True)
        assert reason is not None and (row["reason"], row["requests"]) == (reason.group(1), 1)


@pytest.mark.parametrize("render", [_model, _server])
async def test_setting_up_reporting_recognises_every_trace_the_policy_writes(render: type) -> None:
    policies, call = render(), Call()
    messages = [
        message
        for document in (policies.fragment, policies.api)
        for kind in PLACED_KINDS
        for message in _messages(document, kind)
    ]
    assert len(messages) > 5
    logs = FakeRuntimeLogs(traces=[TraceRow(WHEN, call.says(message)) for message in messages])
    start, end = WHEN - timedelta(hours=1), WHEN + timedelta(hours=1)
    [found] = await logs.query(
        "component", runtime_probe_query(served_by(SERVICE, RUNTIME)), start=start, end=end
    )
    assert (found["source"], found["rows"]) == ("calls", len(messages))
    other = runtime_probe_query(served_by(SERVICE, "other-edge"))
    assert await logs.query("component", other, start=start, end=end) == []


def _written(*documents: ET.Element | str) -> dict[str, set[str]]:
    """The keys each kind of trace is written with, having checked that none repeats one."""

    found: dict[str, set[str]] = {}
    for document in documents:
        root = ET.fromstring(document) if isinstance(document, str) else document
        for message in root.iterfind(".//trace/message"):
            text = message.text or ""
            # In C#, only a literal can hold a key.
            said = re.findall(r'"((?:[^"\\]|\\.)*)"', text) if text.startswith("@(") else [text]
            kind = re.search(r"mosaic-([a-z]+) v=1", text)
            assert kind is not None, text
            keys = [key for part in said for key in re.findall(r"(?:^| )([a-z]+)=", part)]
            assert len(keys) == len(set(keys)), f"a key appears twice in {text}"
            found.setdefault(kind.group(1), set()).update(keys)
    return found


def test_every_trace_key_is_listed_and_appears_once() -> None:
    pool = pools._render(pools._snapshot(pools._grant(1)))
    bridged = _server(None, model_caller=servers._model_caller())
    managed = _written(
        *(document for item in (_model(None), bridged) for document in (item.fragment, item.api)),
        pool.fragment_xml,
        pool.api_policy_xml,
    )
    # Both ways round: a new key has to be listed, and the list can't keep one nothing writes.
    assert managed == {
        kind: set(keys) for kind, keys in TRACE_KEYS.items() if kind != "outcome"
    }
    for policies in (_model(), _server()):
        for kind, keys in _written(policies.fragment, policies.api).items():
            assert kind in PLACED_KINDS
            assert set(PLACED_KEYS) <= keys <= {*PLACED_KEYS, *TRACE_KEYS[kind]}
        [outcome] = {frozenset(_written(policies.api)["outcome"])}
        assert outcome == {*PLACED_KEYS, *TRACE_KEYS["outcome"]}


@pytest.mark.parametrize("kind", PLACED_KINDS)
def test_what_a_self_hosted_gateway_adds_never_reuses_a_key(kind: str) -> None:
    # A key not on a self-hosted policy today, such as an MCP server's model caller, may be later.
    assert not set(PLACED_KEYS) & set(TRACE_KEYS[kind])


@pytest.mark.parametrize("render", [_model, _server])
@pytest.mark.parametrize("gateway", [None, "managed", "other-edge"])
async def test_a_call_on_another_gateway_is_never_counted(
    render: type, gateway: str | None
) -> None:
    policies, call = render(), Call(gateway=gateway)
    said = [call.says(message) for message in _messages(policies.api, "deny")]
    # Refused before MOSAIC knows the gateway exists, which must still produce a message.
    assert any("r=wrong-runtime" in text for text in said)
    assert await _read(policies, said, denied=True) == []


async def test_a_token_no_policy_accepted_is_a_refusal() -> None:
    policies = _model()
    [outcome] = _messages(_section(policies, "on-error"), "outcome")
    call = Call(status=401, error="validate-azure-ad-token", forwarded_at=None)
    [row] = await _read(policies, [call.says(outcome)], denied=True)
    assert (row["reason"], row["requests"]) == ("token-invalid", 1)


@pytest.mark.parametrize("enforced", [True, False])
def test_tokens_name_their_grant_api_and_gateway(enforced: bool) -> None:
    limits = {} if enforced else {"publication_enforcement": None}
    [metric] = _model(**limits).fragment.iter("llm-emit-token-metric")
    dimensions = {item.attrib["name"]: item.attrib["value"] for item in metric}
    # API Management accepts at most five.
    assert list(dimensions) == ["Publication", "Deployment", "Grant", "Api", "Runtime"]
    assert dimensions["Grant"] == '@((string)context.Variables["mosaic-grant"])'
    assert dimensions["Api"] == '@("mosaic-model")'
    assert dimensions["Runtime"] == f'@("{SERVICE}/" + {written._SERVED_BY})'
    assert not list(_server().fragment.iter("llm-emit-token-metric"))


@pytest.mark.parametrize("render", [_model, _server])
def test_the_policy_never_reads_a_body_and_ends_with_its_outcome(render: type) -> None:
    policies = render()
    for name in ("outbound", "on-error"):
        *_, last = _section(policies, name)
        assert last.tag == "trace" and last.attrib["severity"] == "information"
        [message] = _messages(_section(policies, name), "outcome")
        assert ".Body" not in message
    *_, last = _section(policies, "inbound")
    assert (last.tag, last.attrib["name"]) == ("set-variable", "mosaic-forwarded-at")
    kinds = [attributes.get("trace") for _, attributes in policies.facets]
    assert kinds.count("outcome") == 1


@pytest.mark.parametrize("render", [_model, _server])
def test_the_managed_gateways_policy_gains_nothing(render: type) -> None:
    policies = render(None)
    for document in (policies.fragment, policies.api):
        text = ET.tostring(document, encoding="unicode")
        assert "mosaic-outcome" not in text
        assert "mosaic-forwarded-at" not in text
        assert "Deployment.Gateway" not in text
    assert [item.attrib["name"] for item in policies.fragment.iter("dimension")] in (
        ["Publication", "Deployment"],
        [],
    )
