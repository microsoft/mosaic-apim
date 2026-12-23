"""What the gateway records from a caller's token, by running the compiled policies.

Every case runs on a model, a pool model and an MCP server, and is compared with
``tags.recorded_tags``, which says the same thing in Python.
"""

import json
import re
import xml.etree.ElementTree as ET
from functools import cached_property
from pathlib import Path
from typing import Any

import mosaic_api
import pytest
from apim_double import policy_expression_error
from json_net import Steps, run_expressions
from mosaic_api.domain import TAG_VALUE_PATTERN, AppliedTag, AppliedTagValue
from mosaic_api.errors import ValidationError
from mosaic_api.integrations.access_policy import (
    MAX_FRAGMENT_BYTES,
    append_trace_metadata,
    render_governed_policy,
)
from mosaic_api.integrations.tag_policy import (
    MAX_TAG_BYTES,
    TAGS,
    TAGS_VARIABLE,
    append_tags,
    describe_tag,
    tag_policy_bytes,
)
from mosaic_api.tags import read_tags, recorded_tags, recorded_value
from policy_double import Answer, Call, run_policy
from test_access_policy import _publication as _model_publication
from test_access_policy import _snapshot as _model_snapshot
from test_attribution_policy import (
    CALLERS,
    CODES,
    FINANCE,
    GENERAL,
    HEADER,
    INSIGHTS,
    KINDS,
    MEGAN,
    POLICIES,
    Access,
    Kind,
    _claims,
    _everything,
    _member,
)
from test_mcp_access_policy import _render as _render_mcp
from test_mcp_access_policy import _snapshot as _mcp_snapshot
from test_pool_policy_governed import GPT, MINI
from test_pool_policy_governed import _render as _render_pool
from test_pool_policy_governed import _snapshot as _pool_snapshot
from test_trace_keys import _assert_listed_once, _written


def tag(key: str, claim: str | None = None, **values: Any) -> AppliedTag:
    return AppliedTag.model_validate(
        {"key": key, "claim": claim or key, "fallback": "unknown", "max_length": 32, **values}
    )


def listed(*pairs: tuple[str, str]) -> list[AppliedTagValue]:
    return [AppliedTagValue(match=match, value=value) for match, value in pairs]


class Tagged:
    """An access scenario whose snapshot also records tags."""

    def __init__(self, access: Access, *tags: AppliedTag) -> None:
        self.access = access
        self.tags = list(tags)

    @cached_property
    def documents(self) -> Any:
        grants, update = self.access.grants, {"tags": self.tags}
        if self.access.kind == "model":
            snapshot = _model_snapshot(grants=grants).model_copy(update=update)
            return render_governed_policy(_model_publication(), snapshot)
        if self.access.kind == "pool":
            return _render_pool(_pool_snapshot(*grants).model_copy(update=update))
        return _render_mcp(snapshot=_mcp_snapshot(grants=grants).model_copy(update=update))

    @cached_property
    def fragment(self) -> ET.Element:
        return ET.fromstring(self.documents.fragment_xml)

    def call(
        self,
        claims: dict[str, list[str]] | None,
        header: str | None = None,
        *,
        model: str = "gpt-4o",
        **values: Any,
    ) -> Answer:
        return run_policy(
            self.fragment,
            Call(
                claims=claims,
                headers={} if header is None else {HEADER: header},
                given={"mosaic-pool-model": model},
                **values,
            ),
        )


def _one_center(kind: Kind) -> Access:
    return Access(kind).person(INSIGHTS)


def _token(kind: Kind, **claims: Any) -> dict[str, list[str]]:
    return {**_claims(kind, _member(INSIGHTS)), **claims}


def _queried(message: str, key: str) -> str:
    """One key as ``kql.py`` reads it, from the message as a resource log holds it."""

    logged = json.dumps([{"message": message}])
    found = re.search(r'mosaic-attribution ([^"\\]*)', logged)
    assert found is not None
    value = re.search(rf"(?:^| ){key}=([^ ]*)", found[1])
    return value[1] if value else ""


HOSTILE = [
    "finance g=0000000000000000000000000000000000000000000000000000000000000000",
    'x" + context.Variables["mosaic-grant"] + "',
    "mosaic-attribution v=1 g=someone-else m= a=",
    "mosaic-deny v=1 r=budget",
    "a=b|c;d,e:f",
    "department:other,app:forged",
    'back\\slash "quoted" \'single\'',
    "line\r\nbreak\ttab",
    "nul\x00byte",
    "{{mosaic-blocked-cost-centers}}",
    "@(context.Request.Url.Host)",
    "</message><set-variable name='mosaic-grant' value='x'/>",
    "a" * 10_000,
    "- " * 5_000,
    "-" * 10_000,
    "\u202egnitekram\u200b\u200d",
    "\uff1d\uff5c\uff1b full width",
    "\u0130stanbul \u0131",
    "Stra\u00dfe",
    "\U0001f680 rocket",
    "\u55b6\u696d\u90e8",
    "...",
    "- -",
    "  Finance  ",
    "R&D",
]


@pytest.mark.parametrize("kind", KINDS)
def test_a_hostile_value_can_only_ever_be_a_short_plain_one(kind: Kind) -> None:
    tagged = Tagged(_one_center(kind), tag("department"), tag("project", max_length=8))
    plain = Tagged(_one_center(kind)).call(_token(kind))
    for text in HOSTILE:
        answer = tagged.call(_token(kind, department=[text], project=[text]))
        assert answer.allowed, text
        # Every other field reads exactly as it does without tags.
        for key in ("g", "m", "a", "s", "w", "r", "i"):
            assert _queried(answer.message, key) == plain.trace.get(key, ""), (key, text)
        recorded = read_tags(_queried(answer.message, "t"))
        assert list(recorded) == ["department", "project"], text
        assert all(re.fullmatch(TAG_VALUE_PATTERN, value) for value in recorded.values()), text
        assert len(recorded["project"]) <= 8
        assert _queried(answer.message, "t") == recorded_tags(
            tagged.tags, {"department": [text], "project": [text]}, CODES[INSIGHTS]
        )


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("Finance", "finance"),
        ("  Finance  ", "finance"),
        ("R&D", "r-d"),
        ("R D", "r-d"),
        ("cost.center_9-a", "cost.center_9-a"),
        ("Human Resources (EMEA)", "human-resources-emea"),
        ("\u55b6\u696d\u90e8", "other"),
        ("...", "other"),
        ("a" * 40, "a" * 32),
        ("a" * 31 + " b", "a" * 31),
    ],
)
def test_a_free_value_is_cleaned_the_same_way_everywhere(text: str, value: str) -> None:
    tagged = Tagged(_one_center("model"), tag("department"))
    assert recorded_value(tagged.tags[0], {"department": [text]}) == value
    assert tagged.call(_token("model", department=[text])).trace["t"] == f"department:{value}"


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("claims", [{}, {"team": []}, {"team": [""]}, {"team": ["  "]},
                                    {"team": ["a", "b"]}])
@pytest.mark.parametrize("values", [[], [("a", "alpha")]])
def test_a_claim_without_one_value_records_the_fallback(
    kind: Kind, claims: dict[str, list[str]], values: list[tuple[str, str]]
) -> None:
    tagged = Tagged(_one_center(kind), tag("team", fallback="none", values=listed(*values)))
    answer = tagged.call(_token(kind, **claims))
    assert answer.allowed
    assert answer.trace["t"] == "team:none"
    assert recorded_tags(tagged.tags, claims, CODES[INSIGHTS]) == "team:none"


@pytest.mark.parametrize("kind", ["model", "pool"])
def test_a_key_has_no_claims_so_it_records_the_fallback(kind: Kind) -> None:
    access = _one_center(kind)
    tagged = Tagged(access, tag("team"))
    answer = tagged.call(None, subscription=access.key(0))
    assert answer.allowed
    assert answer.trace["t"] == "team:unknown"


@pytest.mark.parametrize("kind", KINDS)
def test_with_allowed_values_only_those_are_ever_recorded(kind: Kind) -> None:
    tagged = Tagged(
        _one_center(kind),
        tag(
            "division",
            "department",
            values=listed(
                ("Sales & Marketing", "sales"), ("\u55b6\u696d\u90e8", "sales"),
                ("Stra\u00dfe", "street"), ("\U0001f680", "rocket"),
            ),
        ),
    )
    for text, value in {
        "Sales & Marketing": "sales",
        "SALES & marketing": "sales",
        "\u55b6\u696d\u90e8": "sales",
        "\U0001f680": "rocket",
        "STRA\u00dfE": "street",
        "STRASSE": "other",
        "Sales": "other",
        "sales\n": "other",
    }.items():
        answer = tagged.call(_token(kind, department=[text]))
        assert answer.trace["t"] == f"division:{value}", text
        assert recorded_value(tagged.tags[0], {"department": [text]}) == value, text
    recordable = {"division:sales", "division:street", "division:rocket", "division:other"}
    for text in HOSTILE:
        assert tagged.call(_token(kind, department=[text])).trace["t"] in recordable, text


@pytest.mark.parametrize("kind", KINDS)
def test_names_an_administrator_could_not_save_still_stay_inside_their_string(kind: Kind) -> None:
    """The settings refuse these. A compiled policy must hold even if something let one through."""

    for nasty in (
        'dep"art\\ment\n',
        '"); context.Variables["mosaic-grant"] = "x',
        "{{mosaic-blocked-cost-centers}}",
        "</value>&amp;'",
        "a\r\nb\tc",
    ):
        tagged = Tagged(_one_center(kind), tag("dept", nasty, values=listed((nasty, "ok"))))
        assert policy_expression_error(tagged.documents.fragment_xml) is None
        assert tagged.call(_token(kind, **{nasty: [nasty]})).trace["t"] == "dept:ok"
        assert tagged.call(_token(kind, **{nasty: ["else"]})).trace["t"] == "dept:other"
        assert tagged.call(_token(kind)).trace["t"] == "dept:unknown"


@pytest.mark.parametrize("kind", KINDS)
def test_a_cost_centers_tag_is_only_on_its_own_calls(kind: Kind) -> None:
    tagged = Tagged(
        _everything(kind, None),
        tag("app", "azp"),
        tag("team", cost_center_codes=[CODES[FINANCE].casefold(), CODES[INSIGHTS]]),
    )
    caller = _member(INSIGHTS, FINANCE)
    for center, expected in {
        INSIGHTS: ["app", "team"], FINANCE: ["app", "team"], GENERAL: ["app"]
    }.items():
        answer = tagged.call({**_claims(kind, caller), "team": ["Blue"]}, CODES[center])
        assert answer.cost_center == CODES[center].casefold()
        assert list(read_tags(answer.trace["t"])) == expected
        assert answer.trace["t"] == recorded_tags(
            tagged.tags, {**_claims(kind, caller), "team": ["Blue"]}, CODES[center]
        )


def test_a_pool_models_tag_is_only_on_calls_to_it_or_to_its_cost_centers() -> None:
    access = Access("pool").person(INSIGHTS).person(INSIGHTS).person(GENERAL, default=True)
    access.grants[1] = access.grants[1].model_copy(update={"pool_model_id": MINI})
    tagged = Tagged(
        access,
        tag("either", pool_model_ids=[MINI], cost_center_codes=["general"]),
        tag("small", pool_model_ids=[MINI]),
    )
    claims = {**_claims("pool", _member(INSIGHTS)), "either": ["Yes"], "small": ["Yes"]}
    for model, center, expected in (
        ("gpt-4o-mini", INSIGHTS, "either:yes,small:yes"),
        ("gpt-4o", INSIGHTS, ""),
        ("gpt-4o", GENERAL, "either:yes"),
    ):
        answer = tagged.call(claims, CODES[center], model=model)
        assert answer.allowed, (model, center)
        assert answer.trace["t"] == expected, (model, center)
        called = MINI if model == "gpt-4o-mini" else GPT
        assert recorded_tags(tagged.tags, claims, CODES[center], called) == expected
    details = " ".join(d for facet in tagged.documents.facets for d in facet.details)
    assert "for calls charged to general and for calls to 1 of the pool's models" in details
    assert describe_tag(tagged.tags[1], {MINI: "GPT-4o mini"}).endswith("for calls to GPT-4o mini")


@pytest.mark.parametrize("kind", KINDS)
def test_no_tag_changes_who_gets_in_who_pays_or_what_limits_apply(kind: Kind) -> None:
    """Every caller, with claims that name other cost centers and grants, with and without tags."""

    tags = [tag("app", "azp"), tag("center", cost_center_codes=["insights"]), tag("grant")]
    forged = {"center": [CODES[FINANCE]], "grant": ["entitlement-1"], "team": ["x"]}
    for policy in ("none", "mixed", "refuse"):
        plain = Tagged(_everything(kind, POLICIES[policy]))
        tagged = Tagged(_everything(kind, POLICIES[policy]), *tags)
        for caller in CALLERS:
            for header in (None, CODES[FINANCE]):
                claims = {**_claims(kind, caller), **forged}
                before, after = plain.call(claims, header), tagged.call(claims, header)
                assert (before.status, before.body, before.headers) == (
                    after.status, after.body, after.headers
                )
                recorded = after.variables.pop(TAGS_VARIABLE, None)
                assert (recorded is not None) == after.allowed
                assert after.variables == before.variables
                after.trace.pop("t", None)
                assert after.trace == before.trace


@pytest.mark.parametrize("kind", KINDS)
def test_tags_only_add_to_a_policy_and_no_tags_add_nothing(kind: Kind) -> None:
    """Take out the one variable and the trace's own field, and today's exact policy is left."""

    plain = Tagged(_everything(kind, POLICIES["mixed"])).documents
    tagged = Tagged(_everything(kind, POLICIES["mixed"]), tag("department"), tag("app", "azp"))
    assert TAGS_VARIABLE not in plain.fragment_xml
    assert tagged.documents.api_policy_xml == plain.api_policy_xml
    assert tagged.documents.content_sha256 != plain.content_sha256

    fragment = ET.fromstring(tagged.documents.fragment_xml)
    [variable] = fragment.findall(f"set-variable[@name='{TAGS_VARIABLE}']")
    order = list(fragment)
    trace = order[order.index(variable) + 1]
    assert trace.tag == "trace"
    fragment.remove(variable)
    [repeated] = trace.findall(f"metadata[@name='{TAGS_VARIABLE}']")
    trace.remove(repeated)
    message = trace.find("message")
    assert message is not None and message.text is not None
    assert message.text.count(f' + " t=" + {TAGS}') == 1
    message.text = message.text.replace(f' + " t=" + {TAGS}', "")
    # Only the layout between elements may differ, since one was taken out.
    assert ET.canonicalize(
        ET.tostring(fragment, encoding="unicode"), strip_text=True
    ) == ET.canonicalize(plain.fragment_xml, strip_text=True)


@pytest.mark.parametrize("kind", KINDS)
def test_a_tag_that_throws_never_costs_the_call(kind: Kind) -> None:
    """An expression that throws ends a call with a 500, so the tags' own must never do so."""

    # A claim that holds something other than text, which throws as soon as it's read as text.
    claims = _token(kind, azp=["portal"], department=[object()])
    tagged = Tagged(_one_center(kind), tag("app", "azp"), tag("department")).call(claims)
    plain = Tagged(_one_center(kind)).call(claims)
    assert tagged.allowed and tagged.status == plain.status
    # No tag is recorded, not a fallback, which would say the token had no department.
    assert _queried(tagged.message, "t") == ""
    for key in ("g", "m", "a", "s", "w", "r", "i"):
        assert _queried(tagged.message, key) == plain.trace.get(key, "")
    assert tagged.cost_center == plain.cost_center


def test_real_csharp_records_what_python_says(tmp_path: Path) -> None:
    """The same expression, compiled and run by .NET instead of the double."""

    listing = listed(
        ("Sales & Marketing", "sales"), ("\u55b6\u696d\u90e8", "sales"),
        ("Stra\u00dfe", "street"),
    )
    tags = [
        tag("department"),
        tag("division", "department", values=listing),
        tag("project", max_length=8, cost_center_codes=["insights"]),
        tag("tier", "department", pool_model_ids=[GPT]),
    ]
    parent = ET.Element("fragment")
    append_tags(parent, tags)
    expression = parent[0].attrib["value"]
    texts = [
        *HOSTILE, "Sales & Marketing", "SALES & marketing", "STRA\u00dfE", "STRASSE", "a.b_c-9",
    ]
    tokens: list[dict[str, list[str]] | None] = [
        None, {}, {"department": []}, {"department": ["a", "b"]}, {"department": [" "]},
        *({"department": [text], "project": [text]} for text in texts),
    ]
    places = [("insights", GPT), ("general", ""), ("insights", MINI)]
    calls = [(claims, center, model) for claims in tokens for center, model in places]
    ran = run_expressions(
        tmp_path,
        [
            Steps(
                "{}", [(TAGS_VARIABLE, expression)], claims,
                {"mosaic-cost-center": center, "mosaic-pool-model-id": model},
            )
            for claims, center, model in calls
        ],
    )
    assert [recorded for [recorded] in ran] == [recorded_tags(tags, *call) for call in calls]


def test_real_csharp_that_throws_records_no_tag(tmp_path: Path) -> None:
    parent = ET.Element("fragment")
    append_tags(parent, [tag("app", "azp"), tag("department", cost_center_codes=["insights"])])
    steps = [(TAGS_VARIABLE, parent[0].attrib["value"])]
    claims = {"azp": ["portal"], "department": ["Finance"]}
    # Without the cost center's variable, reading it throws before any tag is recorded.
    ran = run_expressions(
        tmp_path,
        [
            Steps("{}", steps, claims, {"mosaic-cost-center": "insights"}),
            Steps("{}", steps, claims),
        ],
    )
    assert ran == [["app:portal,department:finance"], [""]]


@pytest.mark.parametrize("kind", KINDS)
def test_only_the_trace_and_its_property_read_the_tags(kind: Kind) -> None:
    tagged = Tagged(_everything(kind, POLICIES["mixed"]), tag("department"), tag("app", "azp"))
    documents = [tagged.documents.fragment_xml, tagged.documents.api_policy_xml]
    if kind == "mcp":
        documents.append(tagged.documents.metadata_policy_xml)
    uses = [
        (parent.tag, element.tag, name)
        for document in documents
        for parent in ET.fromstring(document).iter()
        for element in parent
        for name, text in (*element.attrib.items(), ("text", element.text or ""))
        if TAGS_VARIABLE in text
    ]
    assert sorted(uses) == [
        ("fragment", "set-variable", "name"),
        ("trace", "message", "text"),
        ("trace", "metadata", "name"),
        ("trace", "metadata", "value"),
    ]


def test_no_other_module_names_the_tags_variable() -> None:
    """A new reader of the variable has to be a decision someone makes here, on purpose."""

    source = Path(mosaic_api.__file__).parent
    readers = {
        path.relative_to(source).as_posix()
        for path in source.rglob("*.py")
        if re.search(rf"{TAGS_VARIABLE}\b|TAGS_VARIABLE|\bTAG_TRACE_KEY\b",
                     path.read_text(encoding="utf-8"))
    }
    assert readers == {"integrations/tag_policy.py"}


@pytest.mark.parametrize("kind", KINDS)
def test_a_tagged_trace_has_each_key_once_and_only_listed_ones(kind: Kind) -> None:
    documents = Tagged(_everything(kind, POLICIES["refuse"]), tag("department")).documents
    traces = _written(
        ET.fromstring(documents.fragment_xml), ET.fromstring(documents.api_policy_xml)
    )
    _assert_listed_once(traces)
    assert all("t" in keys for found, keys in traces if found == "attribution")


# -- what it costs ---------------------------------------------------------------------------------


def test_what_each_tag_adds_to_a_policy_is_what_the_adr_says() -> None:
    def added(*tags: AppliedTag) -> int:
        with_tags = Tagged(_one_center("model"), *tags).documents.fragment_xml
        return len(with_tags.encode()) - len(Tagged(_one_center("model")).documents.fragment_xml)

    one = added(tag("department"))
    two = added(tag("department"), tag("project"))
    ten = [(f"Department {number}", f"d{number}") for number in range(10)]
    one_listed = added(tag("department", values=listed(*ten[:1])))
    ten_listed = added(tag("department", values=listed(*ten)))
    scoped = added(tag("department", cost_center_codes=["insights"]))
    assert one < 1_400
    assert two - one < 760
    assert one_listed < 1_100
    assert (ten_listed - one_listed) / 9 < 110
    assert scoped - one < 140
    pooled = [tag("department", pool_model_ids=[GPT, MINI][:number]) for number in (1, 2)]
    assert tag_policy_bytes([pooled[1]]) - tag_policy_bytes([pooled[0]]) < 75
    assert MAX_TAG_BYTES < MAX_FRAGMENT_BYTES / 10


def test_a_policy_refuses_more_than_tags_may_add() -> None:
    crowded = [
        tag(f"t{index}", values=listed(*((f"{index}-{n}" + "x" * 50, f"v{n}") for n in range(50))))
        for index in range(8)
    ]
    assert tag_policy_bytes(crowded) > MAX_TAG_BYTES
    with pytest.raises(ValidationError, match="the most they may add"):
        append_tags(ET.Element("fragment"), crowded)
    assert tag_policy_bytes([]) == 0
    empty = ET.Element("fragment")
    assert append_tags(empty, []) == [] and len(empty) == 0


@pytest.mark.parametrize("kind", KINDS)
def test_a_reviewed_policy_says_which_claims_it_records(kind: Kind) -> None:
    tagged = Tagged(
        _one_center(kind),
        tag("department", cost_center_codes=["insights"]),
        tag("who", "upn", personal=True),
        tag("tier", values=listed(("Gold", "gold"))),
    )
    details = " ".join(d for facet in tagged.documents.facets for d in facet.details)
    assert "records the caller's department claim" in details
    assert "for calls charged to insights" in details
    assert "records the caller's upn claim; which identifies a person" in details
    assert "as one of gold, or other" in details
    assert "They never decide access" in details
    assert not tagged.documents.unrecognized_elements


def test_the_property_that_repeats_the_tags_is_never_empty() -> None:
    """The double fails on an empty one, as API Management does; a call may have no tag."""

    tagged = Tagged(_everything("model", None), tag("team", cost_center_codes=["insights"]))
    answer = tagged.call(_claims("model", _member()), CODES[GENERAL])
    assert answer.allowed
    assert answer.trace["t"] == ""
    trace = ET.Element("trace")
    append_trace_metadata(trace, TAGS_VARIABLE, TAGS)
    assert '"-"' in trace[0].attrib["value"]
    assert MEGAN and describe_tag(tagged.tags[0]).endswith("for calls charged to insights")
