"""Every trace MOSAIC's policies write uses listed keys, each once.

The queries take the first pair with a key, so a key written twice hides its second value.
"""

import re
import xml.etree.ElementTree as ET

import pytest
from mosaic_api.integrations.access_policy import render_governed_policy
from mosaic_api.integrations.trace_keys import TRACE_KEYS, trace_pairs
from test_access_policy import _publication as _model_publication
from test_access_policy import _snapshot as _model_snapshot
from test_attribution_policy import KINDS, POLICIES, Kind, _everything
from test_mcp_access_policy import _render as _render_mcp
from test_mcp_access_policy import _snapshot as _mcp_snapshot
from test_pool_policy_governed import _render as _render_pool
from test_pool_policy_governed import _snapshot as _pool_snapshot
from test_token_exchange import _google
from test_token_exchange import _render as _render_exchange


def trace_messages(*documents: str) -> list[str]:
    return [
        message.text or ""
        for document in documents
        for message in ET.fromstring(document).iterfind(".//trace/message")
    ]


def check_trace_keys(messages: list[str]) -> set[str]:
    """Fail on an unlisted or repeated key, and return the kinds of trace that were checked."""

    kinds: set[str] = set()
    for message in messages:
        found = re.search(r"mosaic-([a-z]+) v=1", message)
        assert found is not None, message
        keys = re.findall(r'["\s]([a-z]+)=', message)
        assert len(set(keys)) == len(keys), message
        assert set(keys) <= set(TRACE_KEYS[found[1]]), message  # type: ignore[index]
        kinds.add(found[1])
    return kinds


@pytest.mark.parametrize("kind", KINDS)
def test_each_rendered_trace_has_each_key_once_and_only_listed_ones(kind: Kind) -> None:
    grants = _everything(kind, POLICIES["refuse"]).grants
    if kind == "model":
        documents = render_governed_policy(_model_publication(), _model_snapshot(grants=grants))
    elif kind == "pool":
        documents = _render_pool(_pool_snapshot(*grants))
    else:
        documents = _render_mcp(snapshot=_mcp_snapshot(grants=grants))
    kinds = check_trace_keys(trace_messages(documents.fragment_xml, documents.api_policy_xml))
    assert kinds == {"attribution", "deny", *(["attempt"] if kind == "pool" else [])}


def test_a_failed_exchange_with_another_cloud_uses_listed_keys_too() -> None:
    inbound = ET.tostring(_render_exchange(_google()), encoding="unicode")
    assert check_trace_keys(trace_messages(inbound)) == {"exchange"}


def test_a_trace_refuses_a_key_twice_or_one_nobody_listed() -> None:
    with pytest.raises(ValueError, match="already has"):
        trace_pairs("attribution", [("w", '""'), ("w", '""')])
    with pytest.raises(ValueError, match="already has"):
        trace_pairs("attribution", [("v", '""')])
    with pytest.raises(ValueError, match="no key"):
        trace_pairs("attribution", [("zz", '""')])
