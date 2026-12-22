"""Every trace MOSAIC writes is one API Management accepts while a call runs.

API Management requires a ``trace`` policy's metadata value. One that evaluates to an empty string
fails the whole call with 500, "Expression value is invalid. The value field is required.", before
it reaches the backend. A key call has no client application and a direct grant has no member, so
those values are empty for every such call. ``append_trace_metadata`` records ``-`` in their place.
These tests hold every metadata element in every governed document to that, and check that the
message the usage queries parse is unchanged.

The guard is spelled out here rather than taken from the code under test, so a broken guard fails.
"""

import ast
import json
import re
import xml.etree.ElementTree as ET
from collections import defaultdict
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path

import mosaic_api
import pytest
from mosaic_api.domain import McpAuthMode, ModelAccessSettings
from mosaic_api.integrations.access_policy import (
    TRACE_METADATA_ABSENT,
    append_trace_metadata,
    grant_counter_identity,
    render_governed_policy,
    trace_metadata_value,
)
from mosaic_api.integrations.loganalytics.kql import QueryWindow, calls_query
from mosaic_api.integrations.mcp_access_policy import McpPolicyDocuments
from mosaic_api.integrations.pool_policy import PoolRoute, PoolTarget
from mosaic_api.model_pools import PoolSafeguard
from test_access_policy import (
    _ATTRIBUTION_MESSAGE,
    AUDIENCE,
    _anthropic,
    _full_enforcement,
    _grant,
    _group_grant,
    _publication,
    _snapshot,
    _unmetered,
)
from test_cost_center_policy import _representative_mcp_snapshot, _representative_model_snapshot
from test_mcp_access_policy import _ATTRIBUTION_MESSAGE as _MCP_ATTRIBUTION_MESSAGE
from test_mcp_access_policy import _LINKED_ATTRIBUTION_MESSAGE, MODEL_CALLER
from test_mcp_access_policy import _app_grant as _mcp_app_grant
from test_mcp_access_policy import _enforcement as _mcp_enforcement
from test_mcp_access_policy import _grant as _mcp_grant
from test_mcp_access_policy import _group_grant as _mcp_group_grant
from test_mcp_access_policy import _model_caller as _mcp_model_caller
from test_mcp_access_policy import _render as _mcp_render
from test_mcp_access_policy import _snapshot as _mcp_snapshot
from test_pool_policy_governed import _SHAPES as _POOL_SHAPES
from test_pool_policy_governed import GPT as POOL_GPT
from test_pool_policy_governed import GPT_BACKEND_POOL, RESEARCH
from test_pool_policy_governed import MINI as POOL_MINI
from test_pool_policy_governed import _grant as _pool_grant
from test_pool_policy_governed import _group_grant as _pool_group_grant
from test_pool_policy_governed import _limited_grant as _pool_limited_grant
from test_pool_policy_governed import _quota as _pool_quota
from test_pool_policy_governed import _render as _pool_render
from test_pool_policy_governed import _routes as _pool_routes
from test_pool_policy_governed import _snapshot as _pool_snapshot

# The value, or "-" when it's empty or blank. The backreference holds both reads to one value.
_GUARDED = re.compile(r'@\(String\.IsNullOrWhiteSpace\((?P<value>.+)\) \? "-" : (?P=value)\)')
_BARE = re.compile(r"@\((?P<value>.+)\)")
_VARIABLE = re.compile(r'\(string\)context\.Variables\["(?P<name>[a-z-]+)"\]')
_LITERAL = re.compile(r'"(?:[^"\\]|\\.)*"')
_TERM = re.compile(r'"(?:[^"\\]|\\.)*"|\(string\)context\.Variables\["[a-z-]+"\]')
# Elements whose children run for every call that reaches them, unlike a choose's.
_UNCONDITIONAL = frozenset({"fragment", "policies", "inbound", "backend", "outbound", "on-error"})

GRANT = grant_counter_identity(_publication(), _grant())
MEMBER = "00000001-3333-3333-3333-333333333333"
CLIENT = "44444444-4444-4444-4444-444444444444"
# The MCP call an MCP server's model call names.
REFERENCE = "55555555-5555-5555-5555-555555555555"
# What the trace's variables hold when it runs, for each way a call is authorized. A token without
# exactly one azp claim records no client, as a key call doesn't. Only an application's model call
# can name an MCP call, and a malformed reference records "!".
KEY_CALL = {
    "mosaic-grant": GRANT,
    "mosaic-member": "",
    "mosaic-client": "",
    "mosaic-cost-center-source": "key",
    "mosaic-cost-center-reason": "",
    "mosaic-mcp-call": "",
}
# A call that named its cost center has no reason, because the gateway chose nothing.
TOKEN_CALL = {**KEY_CALL, "mosaic-client": CLIENT, "mosaic-cost-center-source": "header"}
TOKEN_WITHOUT_CLIENT = {**TOKEN_CALL, "mosaic-client": ""}
GROUP_MEMBER_CALL = {
    **TOKEN_CALL,
    "mosaic-member": MEMBER,
    "mosaic-cost-center-source": "inferred",
    "mosaic-cost-center-reason": "generous",
}
REFERENCE_CALL = {**TOKEN_CALL, "mosaic-mcp-call": REFERENCE}
MALFORMED_REFERENCE_CALL = {**TOKEN_CALL, "mosaic-mcp-call": "!"}
CALLS = (KEY_CALL, TOKEN_CALL, TOKEN_WITHOUT_CLIENT, GROUP_MEMBER_CALL)
CHOSEN = ("mosaic-cost-center-source", "mosaic-cost-center-reason")
MODEL_DIRECT = ("mosaic-grant", "mosaic-client", *CHOSEN, "mosaic-mcp-call")
MODEL_WITH_GROUPS = ("mosaic-grant", "mosaic-member", "mosaic-client", *CHOSEN, "mosaic-mcp-call")
MCP_WITH_GROUPS = ("mosaic-grant", "mosaic-member", "mosaic-client", *CHOSEN)
MCP_LINKED = (*MCP_WITH_GROUPS, "mosaic-mcp-call", "mosaic-model-caller")
# The message keys each kind of trace carries, in order.
MODEL_KEYS = ("g", "m", "a", "s", "w", "r")
MCP_KEYS = ("g", "m", "a", "s", "w")
LINKED_KEYS = ("g", "m", "a", "s", "w", "r", "i")


def _read(expression: str) -> str:
    variable = _VARIABLE.fullmatch(expression)
    assert variable is not None, f"Not a variable read: {expression!r}"
    return variable["name"]


def _value(expression: str, variables: Mapping[str, str]) -> str:
    """A variable read, or a literal the policy compiled in, as API Management evaluates it."""

    if _LITERAL.fullmatch(expression):
        literal = json.loads(expression)
        assert isinstance(literal, str)
        return literal
    return variables[_read(expression)]


def _recorded(value: str, variables: Mapping[str, str]) -> str:
    """What API Management records for a metadata value MOSAIC writes, given the variables."""

    if guarded := _GUARDED.fullmatch(value):
        recorded = _value(guarded["value"], variables)
        return "-" if not recorded.strip() else recorded
    if bare := _BARE.fullmatch(value):
        return _value(bare["value"], variables)
    assert not value.startswith("@"), f"No model for the expression {value!r}"
    return value


def _message(expression: str, variables: Mapping[str, str]) -> str:
    """A trace's message, which concatenates literals and variables and nothing else."""

    body = _BARE.fullmatch(expression)
    assert body is not None
    terms = [term.group() for term in _TERM.finditer(body["value"])]
    assert " + ".join(terms) == body["value"]
    return "".join(_value(term, variables) for term in terms)


def _usage_query_keys(traces: str) -> dict[str, str]:
    """The keys MOSAIC's usage query extracts from a gateway log row's TraceRecords.

    The patterns are read from the query itself. KQL's ``extract`` answers "" without a match.
    """

    window = QueryWindow(datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 1, 1, tzinfo=UTC))
    query = calls_query(window, ["mosaic-model"])
    patterns = {
        name: re.compile(pattern.replace('""', '"'))
        for name, pattern in re.findall(
            r'(\w+) = (?:tolower\()?extract\(@"((?:[^"]|"")*)", 1, \w+\)', query
        )
    }
    assert {"attribution", "v", "g", "m", "a", "s", "r", "i"} <= set(patterns)

    def extract(name: str, text: str) -> str:
        match = patterns[name].search(text)
        return match.group(1) if match else ""

    attribution = extract("attribution", traces)
    return {key: extract(key, attribution).lower() for key in ("v", "g", "m", "a", "s", "r", "i")}


# How a usage reader from before ADR 0025 read an attribution, pattern for pattern. ADR 0025 added
# r= and i= without bumping v=1, so such a reader must still read every message the same way.
_V1_READER = {
    "attribution": r'mosaic-attribution ([^"\\]*)',
    "v": r"(?:^| )v=([^ ]*)",
    "g": r"(?:^| )g=([^ ]*)",
    "m": r"(?:^| )m=([^ ]*)",
    "a": r"(?:^| )a=([^ ]*)",
}


def _v1_reader_keys(traces: str) -> dict[str, str]:
    def extract(name: str, text: str) -> str:
        match = re.search(_V1_READER[name], text)
        return match.group(1) if match else ""

    attribution = extract("attribution", traces)
    return {key: extract(key, attribution).lower() for key in ("v", "g", "m", "a")}


def test_the_usage_query_reads_v1_keys_as_a_reader_from_before_adr_0025_did() -> None:
    window = QueryWindow(datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 1, 1, tzinfo=UTC))
    query = calls_query(window, ["mosaic-model"])

    for name, pattern in _V1_READER.items():
        source = "Traces" if name == "attribution" else "attribution"
        verbatim = re.escape(pattern.replace('"', '""'))
        line = rf'(?:^| ){name} = (?:tolower\()?extract\(@"{verbatim}", 1, {source}\)'
        assert re.search(line, query, re.MULTILINE), f"The query reads {name} differently."


def _trace_records(message: str, metadata: Mapping[str, str], placement: str) -> str:
    """A gateway log row's TraceRecords, as JSON text.

    Whether resource logs keep a trace's metadata isn't documented, so it goes before the
    message, after it, or nowhere.
    """

    record: dict[str, object] = {"source": "mosaic", "severity": "Information"}
    properties = [{"name": name, "value": value} for name, value in metadata.items()]
    if placement == "before":
        record["metadata"] = properties
    record["message"] = message
    if placement == "after":
        record["metadata"] = properties
    return json.dumps([record])


def _attribution_trace(xml: str) -> ET.Element:
    [trace] = [
        trace
        for trace in ET.fromstring(xml).iter("trace")
        if "mosaic-attribution" in (trace.findtext("message") or "")
    ]
    return trace


def _key_only_direct_grant() -> str:
    snapshot = _snapshot(
        settings=ModelAccessSettings(keys_enabled=True, entra_enabled=False), audience=None
    )
    return render_governed_policy(_publication(), snapshot).fragment_xml


def _token_only_direct_grant() -> str:
    snapshot = _snapshot(settings=ModelAccessSettings(keys_enabled=False, entra_enabled=True))
    return render_governed_policy(_publication(), snapshot).fragment_xml


def _model_with_group_and_direct_grants() -> str:
    snapshot = _snapshot(grants=[_grant(), _group_grant(2)])
    return render_governed_policy(_publication(), snapshot).fragment_xml


def _pool_key_only_direct_grant() -> str:
    return _pool_render(_pool_snapshot(_pool_grant(1), entra=False)).fragment_xml


def _pool_with_group_and_direct_grants() -> str:
    snapshot = _pool_snapshot(_pool_grant(1), _pool_group_grant(2, model=POOL_MINI))
    return _pool_render(snapshot).fragment_xml


def _keyed_pool_routes() -> list[PoolRoute]:
    """The pool's routes, with gpt-4o's member reached with a key, so callers' keys are cut."""

    target = PoolTarget(GPT_BACKEND_POOL, "gpt-4o", key_named_value="mosaic-pool-key")
    return [PoolRoute(POOL_GPT, "gpt-4o", (target,), 1), *_pool_routes()[1:]]


def _mcp_with_group_and_direct_grants() -> str:
    snapshot = _mcp_snapshot(grants=[_mcp_grant(), _mcp_group_grant(2)])
    documents: McpPolicyDocuments = _mcp_render(snapshot=snapshot)
    return documents.fragment_xml


def _mcp_with_a_model_caller() -> str:
    snapshot = _mcp_snapshot(
        grants=[_mcp_grant(), _mcp_group_grant(2)], model_caller=_mcp_model_caller()
    )
    return _mcp_render(snapshot=snapshot).fragment_xml


def _expected_text(call: Mapping[str, str], keys: tuple[str, ...]) -> str:
    values = {
        "g": call["mosaic-grant"],
        "m": call["mosaic-member"],
        "a": call["mosaic-client"],
        "s": call["mosaic-cost-center-source"],
        "w": call["mosaic-cost-center-reason"],
        "r": call["mosaic-mcp-call"],
        "i": MODEL_CALLER,
    }
    return "mosaic-attribution v=1 " + " ".join(f"{key}={values[key]}" for key in keys)


@pytest.mark.parametrize(
    ("fragment", "names", "expression", "keys", "calls"),
    [
        pytest.param(
            _key_only_direct_grant,
            MODEL_DIRECT,
            _ATTRIBUTION_MESSAGE,
            MODEL_KEYS,
            [KEY_CALL],
            id="model-key-only-direct",
        ),
        pytest.param(
            _token_only_direct_grant,
            MODEL_DIRECT,
            _ATTRIBUTION_MESSAGE,
            MODEL_KEYS,
            [TOKEN_CALL, TOKEN_WITHOUT_CLIENT, REFERENCE_CALL, MALFORMED_REFERENCE_CALL],
            id="model-token-only-direct",
        ),
        pytest.param(
            _model_with_group_and_direct_grants,
            MODEL_WITH_GROUPS,
            _ATTRIBUTION_MESSAGE,
            MODEL_KEYS,
            [*CALLS, REFERENCE_CALL],
            id="model-group-and-direct",
        ),
        # A pool's calls are recorded as a governed model API's are (ADR 0024).
        pytest.param(
            _pool_key_only_direct_grant,
            MODEL_DIRECT,
            _ATTRIBUTION_MESSAGE,
            MODEL_KEYS,
            [KEY_CALL],
            id="pool-key-only-direct",
        ),
        pytest.param(
            _pool_with_group_and_direct_grants,
            MODEL_WITH_GROUPS,
            _ATTRIBUTION_MESSAGE,
            MODEL_KEYS,
            [*CALLS, REFERENCE_CALL, MALFORMED_REFERENCE_CALL],
            id="pool-group-and-direct",
        ),
        pytest.param(
            _mcp_with_group_and_direct_grants,
            MCP_WITH_GROUPS,
            _MCP_ATTRIBUTION_MESSAGE,
            MCP_KEYS,
            [TOKEN_CALL, TOKEN_WITHOUT_CLIENT, GROUP_MEMBER_CALL],
            id="mcp-group-and-direct",
        ),
        pytest.param(
            _mcp_with_a_model_caller,
            MCP_LINKED,
            _LINKED_ATTRIBUTION_MESSAGE,
            LINKED_KEYS,
            [
                {**TOKEN_CALL, "mosaic-mcp-call": REFERENCE},
                {**GROUP_MEMBER_CALL, "mosaic-mcp-call": REFERENCE},
            ],
            id="mcp-with-a-model-caller",
        ),
    ],
)
def test_every_property_is_recorded_even_when_the_call_has_no_value_for_it(
    fragment: Callable[[], str],
    names: tuple[str, ...],
    expression: str,
    keys: tuple[str, ...],
    calls: list[dict[str, str]],
) -> None:
    trace = _attribution_trace(fragment())
    metadata = {item.attrib["name"]: item.attrib["value"] for item in trace.findall("metadata")}

    assert tuple(metadata) == names
    for name, value in metadata.items():
        guarded = _GUARDED.fullmatch(value)
        assert guarded is not None, f"{name} can evaluate to an empty value: {value}"
        if name == "mosaic-model-caller":
            assert json.loads(guarded["value"]) == MODEL_CALLER
        else:
            assert _read(guarded["value"]) == name
    # The usage queries parse it, and readers that predate a key ignore it.
    message = trace.findtext("message") or ""
    assert message == expression
    for call in calls:
        recorded = {name: _recorded(value, call) for name, value in metadata.items()}
        expected = {**call, "mosaic-model-caller": MODEL_CALLER}
        assert recorded == {name: expected[name] or TRACE_METADATA_ABSENT for name in names}
        text = _message(message, call)
        assert text == _expected_text(call, keys)
        for placement in ("before", "after", "none"):
            properties = {} if placement == "none" else recorded
            traces = _trace_records(text, properties, placement)
            assert _usage_query_keys(traces) == {
                "v": "1",
                "g": call["mosaic-grant"],
                "m": call["mosaic-member"],
                "a": call["mosaic-client"],
                "s": call["mosaic-cost-center-source"],
                "r": call["mosaic-mcp-call"] if "r" in keys else "",
                "i": MODEL_CALLER if "i" in keys else "",
            }
            # A reader from before ADR 0025 added r= and i=, and ADR 0038 s= and w=, reads the
            # rest as it always did.
            assert _v1_reader_keys(traces) == {
                "v": "1",
                "g": call["mosaic-grant"],
                "m": call["mosaic-member"],
                "a": call["mosaic-client"],
            }


def _documents() -> Iterator[tuple[str, str]]:
    """Every governed document, labelled, across the settings, grants and shapes that change it."""

    for keys, entra in ((True, True), (True, False), (False, True), (False, False)):
        grant_sets = [[_grant()], [_grant(enforcement=_full_enforcement())]]
        if entra:
            grant_sets += [[_grant(), _group_grant(2)], [_group_grant(2)]]
        for grants in grant_sets:
            snapshot = _snapshot(
                settings=ModelAccessSettings(keys_enabled=keys, entra_enabled=entra),
                audience=AUDIENCE if entra else None,
                grants=grants,
            )
            for publication in (_publication(), _anthropic(backend_key_name="mosaic-model-key")):
                result = render_governed_policy(publication, snapshot)
                label = f"{publication.api_shape} keys={keys} entra={entra} grants={len(grants)}"
                yield label, result.fragment_xml
                yield f"{label} API policy", result.api_policy_xml
    grants = [_grant(), _group_grant(2)]
    yield "unmetered", render_governed_policy(_anthropic(), _unmetered(grants=grants)).fragment_xml
    model = render_governed_policy(_publication(), _representative_model_snapshot())
    yield "representative model", model.fragment_xml
    # A pool's API policy is left out: it only routes, and its one trace, each attempt's, records
    # no metadata.
    for keys, entra in ((True, True), (True, False), (False, True), (False, False)):
        pool_grant_sets = [
            [_pool_grant(1)],
            [_pool_limited_grant(1), _pool_grant(2, model=POOL_MINI)],
        ]
        if entra:
            pool_grant_sets += [
                [_pool_grant(1), _pool_group_grant(2, model=POOL_MINI)],
                [_pool_group_grant(2)],
            ]
        for pool_grants in pool_grant_sets:
            for shape in _POOL_SHAPES:
                for routes in (None, _keyed_pool_routes()):
                    pool = _pool_render(
                        _pool_snapshot(*pool_grants, keys=keys, entra=entra),
                        shape=shape,
                        routes=routes,
                    )
                    label = (
                        f"pool {shape} keys={keys} entra={entra} grants={len(pool_grants)} "
                        f"keyed={routes is not None}"
                    )
                    yield label, pool.fragment_xml
    pool_snapshot = _pool_snapshot(
        _pool_grant(1),
        _pool_grant(2, cost_center=RESEARCH),
        _pool_group_grant(3, model=POOL_MINI),
        quotas=[_pool_quota(POOL_GPT, RESEARCH, monthly_tokens=1_000_000, monthly_calls=10)],
    )
    safeguard = PoolSafeguard(
        tokens_per_minute=10_000, token_quota=5_000_000, token_quota_period="Monthly"
    )
    yield "representative pool", _pool_render(pool_snapshot, safeguard=safeguard).fragment_xml
    mcp_grant_sets = [
        [_mcp_grant()],
        [_mcp_grant(enforcement=_mcp_enforcement()), _mcp_group_grant(2)],
        [_mcp_group_grant(2, enforcement=_mcp_enforcement())],
        [_mcp_grant(), _mcp_group_grant(3), _mcp_app_grant()],
    ]
    backends = ((McpAuthMode.NONE, None), (McpAuthMode.MANAGED_IDENTITY, "api://backend"))
    for mcp_grants in mcp_grant_sets:
        for auth, audience in backends:
            for caller in (None, _mcp_model_caller()):
                mcp = _mcp_render(
                    snapshot=_mcp_snapshot(grants=mcp_grants, model_caller=caller),
                    backend_auth=auth,
                    backend_audience=audience,
                )
                label = f"mcp {auth} grants={len(mcp_grants)} model caller={caller is not None}"
                yield label, mcp.fragment_xml
                yield f"{label} API policy", mcp.api_policy_xml
                yield f"{label} metadata policy", mcp.metadata_policy_xml
    yield "representative mcp", _mcp_render(snapshot=_representative_mcp_snapshot()).fragment_xml


def _set_for_every_caller(root: ET.Element, before: ET.Element) -> set[str]:
    """The variables a document sets before ``before`` outside any choose, so for every call."""

    parents = {child: parent for parent in root.iter() for child in parent}
    order = list(root.iter())
    names: set[str] = set()
    for element in order[: order.index(before)]:
        if element.tag != "set-variable":
            continue
        ancestor = parents.get(element)
        while ancestor is not None and ancestor.tag in _UNCONDITIONAL:
            ancestor = parents.get(ancestor)
        if ancestor is None:
            names.add(element.attrib["name"])
    return names


def test_no_trace_in_any_governed_document_can_record_an_empty_value() -> None:
    """Fails as soon as any document gains a metadata element that skips the guard."""

    checked = 0
    for label, xml in _documents():
        root = ET.fromstring(xml)
        for trace in root.iter("trace"):
            # The message is required too. Each one starts with a literal.
            message = trace.findtext("message") or ""
            assert message.strip(), f"{label}: a trace has no message"
            if message.startswith("@"):
                assert _message(message, defaultdict(str)).strip()
            initialized = _set_for_every_caller(root, trace)
            for element in trace.iter("metadata"):
                checked += 1
                name, value = element.get("name", ""), element.get("value", "")
                assert name.strip(), f"{label}: a trace property has no name"
                guarded = _GUARDED.fullmatch(value)
                assert guarded is not None, f"{label}: {name} can evaluate to an empty value"
                if _LITERAL.fullmatch(guarded["value"]):
                    assert json.loads(guarded["value"]).strip(), f"{label}: {name} is empty"
                    continue
                # Reading a variable that hasn't been set fails the call just the same.
                variable = _read(guarded["value"])
                assert variable in initialized, f"{label}: {name} reads {variable} before it's set"
                for call in CALLS:
                    assert _recorded(value, defaultdict(str, call)).strip()
    assert checked


class _MetadataElements(ast.NodeVisitor):
    """Where the source creates a ``metadata`` element, or writes one as XML text."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.function = ""
        self.found: list[tuple[str, str]] = []

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        outer, self.function = self.function, node.name
        self.generic_visit(node)
        self.function = outer

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Call(self, node: ast.Call) -> None:
        function = node.func
        name = function.attr if isinstance(function, ast.Attribute) else ""
        name = function.id if isinstance(function, ast.Name) else name
        # Where each way of creating an element takes its tag.
        position = {"SubElement": 1, "Element": 0, "makeelement": 0}.get(name)
        if position is not None and len(node.args) > position:
            tag = node.args[position]
            if isinstance(tag, ast.Constant) and tag.value == "metadata":
                self.found.append((self.path.name, self.function))
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        if isinstance(node.value, str) and "<metadata" in node.value:
            self.found.append((self.path.name, self.function))


def test_only_the_guard_adds_metadata_elements() -> None:
    """Fails when code adds a metadata element some other way, even one no test renders."""

    found: list[tuple[str, str]] = []
    for path in sorted(Path(mosaic_api.__file__).parent.rglob("*.py")):
        visitor = _MetadataElements(path)
        visitor.visit(ast.parse(path.read_text(encoding="utf-8"), filename=str(path)))
        found.extend(visitor.found)

    assert found == [("access_policy.py", "append_trace_metadata")]


def test_the_guard_takes_a_bare_expression_and_a_name() -> None:
    value = '(string)context.Variables["mosaic-client"]'
    assert trace_metadata_value(value) == (
        f'@(String.IsNullOrWhiteSpace({value}) ? "-" : {value})'
    )
    assert TRACE_METADATA_ABSENT == "-"
    for expression in ("", "  ", f"@({value})", f" @({value})"):
        with pytest.raises(ValueError, match="C# expression"):
            trace_metadata_value(expression)
    trace = ET.Element("trace")
    with pytest.raises(ValueError, match="name"):
        append_trace_metadata(trace, " ", value)
    append_trace_metadata(trace, "mosaic-client", value)
    assert [element.attrib for element in trace] == [
        {"name": "mosaic-client", "value": trace_metadata_value(value)}
    ]


def test_the_attribution_facet_says_what_an_absent_value_records() -> None:
    for facets in (
        render_governed_policy(_publication(), _snapshot()).facets,
        _mcp_render().facets,
        _pool_render(_pool_snapshot(_pool_grant(1))).facets,
    ):
        facet = next(
            facet
            for facet in facets
            if facet.element == "trace" and "MOSAIC grant" in facet.summary
        )
        assert any(
            "properties" in detail and f" {TRACE_METADATA_ABSENT} " in detail
            for detail in facet.details
        )
