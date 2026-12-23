"""Every trace a policy writes uses only listed keys, and each of them once.

The queries take the first of two pairs with one key, so a repeated key hides a value without
failing anything. These read the keys out of the real policies.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET

import pytest
import test_mcp_access_policy as servers
import test_pool_policy_governed as pools
from mosaic_api.domain import ModelProvider
from mosaic_api.integrations.access_policy import render_governed_policy
from mosaic_api.integrations.trace_keys import (
    PLACED_KEYS,
    TRACE_KEYS,
    TraceKind,
    _placed,
    trace_pairs,
)
from test_access_policy import _publication as _model_publication
from test_access_policy import _snapshot as _model_snapshot
from test_attribution_policy import KINDS, POLICIES, Kind, _everything
from test_external_chat_publishing import _publication, _snapshot
from test_runtime_usage_policy import _model, _private, _server
from test_vertex_publishing import _vertex_publication


def _written(*documents: ET.Element) -> list[tuple[str, list[str]]]:
    """Each trace's kind and the keys its message is written with, in order."""

    found = []
    for document in documents:
        for message in document.iterfind(".//trace/message"):
            text = message.text or ""
            kind = re.search(r"mosaic-([a-z]+) v=1", text)
            assert kind is not None, text
            # In C#, only a string literal can hold a key.
            parts = re.findall(r'"((?:[^"\\]|\\.)*)"', text) if text.startswith("@(") else [text]
            keys = [key for part in parts for key in re.findall(r"(?:^| )([a-z]+)=", part)]
            found.append((kind.group(1), keys))
    return found


def _assert_listed_once(traces: list[tuple[str, list[str]]]) -> None:
    for kind, keys in traces:
        assert len(keys) == len(set(keys)), (kind, keys)
        assert set(keys) <= set(TRACE_KEYS[kind]), (kind, keys)  # type: ignore[index]


def test_the_managed_gateways_traces_use_listed_keys_once() -> None:
    model, server = _model(None), _server(None, model_caller=servers._model_caller())
    pool = pools._render(pools._snapshot(pools._grant(1)))
    google = render_governed_policy(_vertex_publication(), _snapshot())
    # It also refuses a streamed call whose tokens it couldn't count.
    openai = render_governed_policy(_publication(provider=ModelProvider.OPENAI), _snapshot())
    traces = _written(
        model.fragment,
        model.api,
        server.fragment,
        server.api,
        ET.fromstring(pool.fragment_xml),
        ET.fromstring(pool.api_policy_xml),
        ET.fromstring(google.fragment_xml),
        ET.fromstring(google.api_policy_xml),
        ET.fromstring(openai.fragment_xml),
        ET.fromstring(openai.api_policy_xml),
    )
    _assert_listed_once(traces)
    assert {kind for kind, _ in traces} == {
        "attribution", "deny", "attempt", "exchange", "unfinished"
    }
    # The longest attribution message, which an MCP server's model caller makes.
    assert any({"s", "w", "r", "i"} <= set(keys) for _, keys in traces)


@pytest.mark.parametrize("kind", KINDS)
def test_every_kind_of_grant_is_traced_with_listed_keys_once(kind: Kind) -> None:
    grants = _everything(kind, POLICIES["refuse"]).grants
    if kind == "model":
        documents = render_governed_policy(_model_publication(), _model_snapshot(grants=grants))
    elif kind == "pool":
        documents = pools._render(pools._snapshot(*grants))
    else:
        documents = servers._render(snapshot=servers._snapshot(grants=grants))
    traces = _written(
        ET.fromstring(documents.fragment_xml), ET.fromstring(documents.api_policy_xml)
    )
    _assert_listed_once(traces)
    assert {"attribution", "deny"} <= {found for found, _ in traces}


@pytest.mark.parametrize("render", [_model, _private, _server])
def test_a_self_hosted_gateways_traces_use_listed_keys_once(render: type) -> None:
    policies = render()
    traces = _written(policies.fragment, policies.api)
    _assert_listed_once(traces)
    assert {kind for kind, _ in traces} - {"unfinished"} == {"attribution", "deny", "outcome"}
    for kind, keys in traces:
        if kind == "unfinished":
            # The denial written beside it names the call.
            continue
        assert set(PLACED_KEYS) <= set(keys), kind
        if kind == "outcome":
            assert set(keys) == set(TRACE_KEYS["outcome"])


@pytest.mark.parametrize("key", PLACED_KEYS)
def test_no_other_key_can_take_one_a_self_hosted_gateway_adds(key: str) -> None:
    with pytest.raises(ValueError, match=f"already adds \\['{key}'\\]"):
        _placed({"v": "version", key: "something else"})


@pytest.mark.parametrize(
    ("kind", "keys", "reason"),
    [
        ("attribution", ["w", "w"], "already has the key 'w'"),
        ("attribution", ["v"], "already has the key 'v'"),
        ("attribution", ["zz"], "has no key 'zz'"),
        ("attempt", ["f"], "has no key 'f'"),
    ],
)
def test_a_repeated_or_unlisted_key_is_refused(
    kind: TraceKind, keys: list[str], reason: str
) -> None:
    with pytest.raises(ValueError, match=reason):
        trace_pairs(kind, [(key, '""') for key in keys])
