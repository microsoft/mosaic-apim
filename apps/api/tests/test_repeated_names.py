"""No policy decides from a body two servers could read differently.

JSON.NET keeps the last of two fields with one name, and the gateway forwards both. These tests hold
each policy that decides from the body to checking it first, and compare that check with the real
JSON.NET (``json_net``). It isn't a gateway: API Management runs its own versions of both.
"""

import json
import random
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterator, Sequence
from pathlib import Path

import policy_double
import pytest
from apim_double import policy_expression_error
from json_net import Steps, run_expressions
from mosaic_api.domain import ApiShape, ModelProvider
from mosaic_api.integrations import access_policy
from mosaic_api.integrations.access_policy import render_governed_policy
from mosaic_api.integrations.anthropic import AnthropicTarget
from mosaic_api.integrations.body_fields import (
    CLEAR,
    DEEPEST,
    REFUSE,
    REPEATED_NAMES,
    SCAN_SUMMARY,
    SCAN_VARIABLE,
    TOO_DEEP,
    TOO_DEEP_BODY,
    UNFINISHED,
    UNFINISHED_BODY,
    UNFINISHED_TRACE_PREFIX,
    repeated_names,
)
from mosaic_api.integrations.chat_policy import chat_request_guard
from mosaic_api.integrations.policy import PublicationPolicy, render_publication_policy
from mosaic_api.integrations.pool_policy import PoolRoute, render_pool_policy
from mosaic_api.model_pools import BreakerPreset
from policy_double import Answer, Call, _Body, _Named, evaluate, run_policy
from pool_targets import anthropic_target, azure_target
from test_access_policy import _publication as _azure_publication
from test_access_policy import _snapshot as _azure_snapshot
from test_anthropic_federation import _render as _keyless
from test_external_chat_publishing import _snapshot
from test_government_key_refusals import _government_snapshot
from test_pool_policy_governed import _grant, _render
from test_pool_policy_governed import _routes as _governed_routes
from test_pool_policy_governed import _snapshot as _pool_snapshot
from test_stream_usage import _policy as _chat_policy
from test_stream_usage import _private_policy
from test_vertex_publishing import _vertex_publication

SCAN = "@{\n" + "\n".join(repeated_names()) + "\n}"
CLAUDE = {"api_shape": ApiShape.ANTHROPIC_MESSAGES}
READS_BODY = re.compile(r"Request\.Body\.As<JObject>")


def _plain(**fields: object) -> PublicationPolicy:
    return render_publication_policy(_azure_publication(**fields))


def _governed(**fields: object) -> PublicationPolicy:
    return render_governed_policy(_azure_publication(**fields), _azure_snapshot())


def _government(**fields: object) -> PublicationPolicy:
    publication = _azure_publication(**fields, azure_cloud="government")
    return render_governed_policy(publication, _government_snapshot(publication))


def _pool(shape: ApiShape, *routes: PoolRoute) -> PublicationPolicy:
    return render_pool_policy(
        pool_id="pool",
        fragment_name="mosaic-pool",
        shape=shape,
        routes=list(routes),
        preset=BreakerPreset.THROTTLING,
        safeguard=None,
    )


def _route(*names: str, us: bool = False) -> PoolRoute:
    targets = [azure_target(f"member-{name}", name) for name in names]
    if us:
        targets.append(anthropic_target("direct", "direct", AnthropicTarget(us_processing=True)))
    return PoolRoute("model-a", "model-a", tuple(targets), len(targets))


def _governed_pool(shape: ApiShape) -> PublicationPolicy:
    return _render(_pool_snapshot(_grant(1)), shape=shape, routes=_governed_routes())


DIRECT = {
    **CLAUDE,
    "provider": ModelProvider.ANTHROPIC,
    "deployment_name": "claude-opus-4-5",
    "backend_key_name": "mosaic-model-key",
}
BEDROCK = {
    **CLAUDE,
    "provider": ModelProvider.AWS_BEDROCK,
    "deployment_name": "anthropic.claude-sonnet-5",
    "backend_key_name": "mosaic-model-key",
}

# Each kind of policy that decides something from the body, and an operation it does that on.
DECIDES = {
    "governed Azure OpenAI": lambda: _governed(),
    "governed Azure Claude": lambda: _governed(
        **CLAUDE, provider=ModelProvider.AZURE_AI_FOUNDRY
    ),
    "governed Foundry": lambda: _governed(
        provider=ModelProvider.AZURE_AI_FOUNDRY, api_shape=ApiShape.FOUNDRY_MODELS
    ),
    "governed Anthropic API": lambda: _governed(**DIRECT),
    "governed Anthropic API in the US": lambda: _governed(**DIRECT, us_processing_only=True),
    "governed Anthropic API without a key": lambda: _keyless("governed"),
    "governed Bedrock": lambda: _governed(**BEDROCK),
    "governed Bedrock from Azure Government": lambda: _government(**BEDROCK),
    "governed Vertex AI": lambda: render_governed_policy(_vertex_publication(), _snapshot()),
    "governed OpenAI-compatible": lambda: _chat_policy(ModelProvider.OPENAI_COMPATIBLE),
    "governed OpenAI": lambda: _chat_policy(ModelProvider.OPENAI),
    "self-hosted model server": lambda: _private_policy(),
    "Anthropic API": lambda: _plain(**DIRECT),
    "Anthropic API in the US": lambda: _plain(**DIRECT, us_processing_only=True),
    "Anthropic API without a key": lambda: _keyless("plain"),
    "pool of Claude models": lambda: _pool(ApiShape.ANTHROPIC_MESSAGES, _route("model-a")),
    "pool with members of other names": lambda: _pool(
        ApiShape.ANTHROPIC_MESSAGES, _route("one", "two", us=True)
    ),
    "pool of Foundry models": lambda: _pool(ApiShape.FOUNDRY_MODELS, _route("model-a")),
    "governed pool of Claude models": lambda: _governed_pool(ApiShape.ANTHROPIC_MESSAGES),
    "governed pool of Foundry models": lambda: _governed_pool(ApiShape.FOUNDRY_MODELS),
}
# Their address names the model, so nothing in the body decides anything.
DECIDES_NOTHING = {
    "Azure OpenAI": lambda: _plain(),
    "Foundry": lambda: _plain(
        provider=ModelProvider.AZURE_AI_FOUNDRY, api_shape=ApiShape.FOUNDRY_MODELS
    ),
    "Azure Claude": lambda: _plain(**CLAUDE, provider=ModelProvider.AZURE_AI_FOUNDRY),
    "Azure OpenAI pool": lambda: _pool(ApiShape.AZURE_OPENAI, _route("one", "two")),
    "governed Azure OpenAI pool": lambda: _governed_pool(ApiShape.AZURE_OPENAI),
}


def _expressions(policy: PublicationPolicy) -> Iterator[tuple[ET.Element, str]]:
    """Every expression of a policy in the order the gateway meets them, with its element."""

    for document in (policy.fragment_xml, policy.api_policy_xml):
        for element in ET.fromstring(document).iter():
            for value in (*element.attrib.values(), element.text or ""):
                if value.strip().startswith("@"):
                    yield element, value


# -- where it applies ---------------------------------------------------------------------------


@pytest.mark.parametrize("render", DECIDES.values(), ids=DECIDES.keys())
def test_a_policy_checks_the_body_before_it_decides_from_it(render) -> None:  # type: ignore[no-untyped-def]
    policy = render()
    met = [
        "scan" if element.get("name") == SCAN_VARIABLE
        else "refusal" if SCAN_VARIABLE in value
        else "read"
        for element, value in _expressions(policy)
        if element.get("name") == SCAN_VARIABLE
        or SCAN_VARIABLE in value
        or READS_BODY.search(value)
    ]

    # Once, with its three answers and a trace, and nothing reads the body as JSON until then.
    assert met[:5] == ["scan", "refusal", "refusal", "refusal", "refusal"]
    assert set(met[5:]) == {"read"}
    for document in (policy.fragment_xml, policy.api_policy_xml):
        assert policy_expression_error(document) is None
    assert policy.unrecognized_elements == []


@pytest.mark.parametrize("render", DECIDES_NOTHING.values(), ids=DECIDES_NOTHING.keys())
def test_a_policy_that_decides_nothing_from_the_body_has_no_check(render) -> None:  # type: ignore[no-untyped-def]
    policy = render()

    assert not any(READS_BODY.search(value) for _, value in _expressions(policy))
    assert SCAN_VARIABLE not in policy.fragment_xml + policy.api_policy_xml
    assert not any(facet.summary == SCAN_SUMMARY for facet in policy.facets)


def test_every_module_that_reads_a_body_is_covered_above() -> None:
    """A module added here needs a policy in ``DECIDES`` too."""

    folder = Path(access_policy.__file__).parent
    readers = {
        path.relative_to(folder).as_posix()
        for path in folder.rglob("*.py")
        if READS_BODY.search(path.read_text(encoding="utf-8"))
    }
    assert readers == {
        "access_policy.py",
        "anthropic.py",
        "bedrock_request.py",
        "body_fields.py",
        "chat_policy.py",
        "pool_policy.py",
        "stream_usage.py",
        "vertex_policy.py",
    }


def test_it_runs_only_on_the_calls_whose_body_decides() -> None:
    # A governed Azure OpenAI call that names its deployment in the address is left alone.
    twice = '{"model":"gpt-4o-prod","model":"other"}'
    policy = DECIDES["governed Azure OpenAI"]()

    assert _answer(policy, twice, operation="responses").status == 400
    assert _answer(policy, twice, operation="chat-completions").allowed


def test_a_governed_pool_answers_before_it_looks_for_a_grant() -> None:
    """The grant depends on the model in the body, so the body has to be clear first."""

    fragment = ET.fromstring(DECIDES["governed pool of Claude models"]().fragment_xml)
    variables = [step.get("name") for step in fragment.iter("set-variable")]

    assert variables.index("mosaic-has-token") < variables.index(SCAN_VARIABLE)
    assert variables.index(SCAN_VARIABLE) < variables.index("mosaic-pool-model")
    assert variables.index(SCAN_VARIABLE) < variables.index("mosaic-key-match")


# -- what a caller sees -------------------------------------------------------------------------


def _answer(
    policy: PublicationPolicy,
    body: str,
    *,
    operation: str = "messages",
    given: dict[str, str] | None = None,
) -> Answer:
    """What the check's own steps do with a body, wherever the policy holds them."""

    steps = ET.Element("fragment")
    for name in ("mosaic-caller", "mosaic-client"):
        ET.SubElement(steps, "set-variable", {"name": name, "value": ""})
    for step in ET.fromstring(policy.fragment_xml):
        nested = step.tag == "choose" and step.find("when/set-variable") is not None
        if step.get("name") == SCAN_VARIABLE or (
            SCAN_VARIABLE in ET.tostring(step, "unicode")
            and (nested or SCAN_VARIABLE in (step[0].get("condition") or ""))
        ):
            steps.append(step)
    ET.SubElement(ET.SubElement(steps, "trace"), "message").text = "mosaic-attribution"
    return run_policy(steps, Call(body=body, operation=operation, given=given or {}))


def _message(kind: str, answer: Answer) -> str:
    """The refusal's text, from the error format of the API it answers for."""

    if kind.startswith("governed") or kind == "self-hosted model server":
        return answer.body
    error = json.loads(answer.body)["error"]
    assert answer.headers == {"Content-Type": "application/json"}
    return str(error["message"])


def _operation(kind: str) -> str:
    return {
        "governed Azure OpenAI": "responses",
        "governed Vertex AI": "generate-content",
        "governed Foundry": "chat-completions",
        "governed OpenAI-compatible": "chat-completions",
    }.get(kind, "messages")


@pytest.mark.parametrize("kind", DECIDES)
def test_a_repeated_name_is_refused_and_a_stopped_check_is_not_the_callers(kind: str) -> None:
    policy, operation = DECIDES[kind](), _operation(kind)
    tools = '{"model":"m","tools":[{"type":"web_search","type":"function"}]}'

    refused = _answer(policy, tools, operation=operation)
    assert (refused.status, _message(kind, refused)) == (400, REPEATED_NAMES)

    # A body that goes too deep is told so, and not that it repeats a name.
    deep = '{"model":"m","tools":' + "[" * DEEPEST + "]" * DEEPEST + "}"
    stopped = _answer(policy, deep, operation=operation)
    assert (stopped.status, _message(kind, stopped)) == (400, TOO_DEEP_BODY)
    assert f"more than {DEEPEST} levels deep" in TOO_DEEP_BODY and "name" not in TOO_DEEP_BODY

    # Anything that isn't one of its answers counts as a check that stopped, so nothing slips by.
    for value in (f"{UNFINISHED} step=names ms=9 reason=x", "", "Clear"):
        failed = _answer(policy, "{}", operation=operation, given={SCAN_VARIABLE: value})
        assert (failed.status, _message(kind, failed)) == (500, UNFINISHED_BODY)
        assert f"{UNFINISHED_TRACE_PREFIX} {value}" in failed.messages
    if kind.startswith("governed"):
        assert [answer.trace["r"] for answer in (refused, stopped, failed)] == [
            "request", "request", "unfinished"
        ]

    once = '{"model":"m","tools":[{"type":"function"}]}'
    assert _answer(policy, once, operation=operation).forwarded == once


@pytest.mark.parametrize("kind", DECIDES)
def test_a_review_says_what_it_refuses(kind: str) -> None:
    [line] = [facet for facet in DECIDES[kind]().facets if facet.summary == SCAN_SUMMARY]

    assert line.managed_by_mosaic
    said = " ".join(line.details)
    assert "answers 400" in said and "more than 64 levels" in said and "forwards both" in said


# -- what the check refuses ---------------------------------------------------------------------

REFUSED = {
    "a name twice": '{"model":"a","model":"b"}',
    "a name twice, far apart": '{"a":1,"messages":[{"role":"user"}],"stream":true,"a":2}',
    "a name twice in a tool": '{"tools":[{"type":"web_search","type":"function"}]}',
    "a name twice, deep down": '{"a":[[{"b":{"c":[{"d":1,"e":2,"d":3}]}}]]}',
    "two top-level names in different cases": '{"model":"a","Model":"b"}',
    "a long s beside an s": '{"stream":true,"\u017ftream":false}',
    "a Kelvin sign beside a k": '{"top_\\u212a":1,"top_k":2}',
    "a name beside its own escape": '{"model":"a","mod\\u0065l":"b"}',
    "a name beside its own escape, deep down": '{"a":[{"\\u0074ype":"b","type":"c"}]}',
    "escapes in upper and lower case": '{"a":{"gr\\u00F6":1,"gr\\u00f6":2}}',
    "an emoji beside its escapes": '{"a":{"\\ud83d\\ude00":1,"\U0001f600":2}}',
    "a tab beside its other escape": '{"a":{"x\\t":1,"x\\u0009":2}}',
    "an empty name twice": '{"a":{"":1,"":2}}',
    "half an emoji": '{"a\\ud83d":1}',
    "the other half": '{"a\\ude00":1}',
    "two first halves": '{"\\ud83d\\ud83d":1}',
    "half an emoji before a letter": '{"\\ud83dx":1}',
    "an escape JSON doesn't have": '{"a\\q":1}',
    "an escape that isn't hexadecimal": '{"a\\u12g4":1}',
    "an escape that is too short": '{"a\\u12":1}',
    "a comment": '{"a":1/* , "a":2 */}',
    "a comment to the end of a line": '{"a":1 // "\n}',
    "a name in single quotes": "{'a':1}",
    "a value in single quotes": "{\"a\":'1'}",
    "a name without quotes": '{"a":1,b:2}',
    "a constructor": '{"a":new Date(1,2)}',
    "text after the body": '{"a":1}{"a":2}',
    "a comma after the body": '{"a":1},',
    "a bracket that doesn't match": '{"a":[1}]',
    "a bracket too many": '{"a":1}}',
    "an unfinished string": '{"a":"',
    "an unfinished escape": '{"a\\',
    "an unfinished body": '{"a":{"b":1}',
    "a list left open": '{"a":[1',
    "not JSON": "model=a",
    "a string": '"a"',
    "a space": " ",
}
DEEP = {
    "a list": '{"a":' + "[" * DEEPEST + "]" * DEEPEST + "}",
    "an object": '{"a":' * (DEEPEST + 1) + "0" + "}" * (DEEPEST + 1),
    "one that ends there": '{"a":' + "[" * DEEPEST,
    "a very deep one": "[" * 100_000,
}
CLEARED = {
    "an ordinary request": '{"model":"a","stream":true,"messages":[{"role":"user","content":"hi"},'
    '{"role":"assistant","content":"yes"}],"tools":[{"type":"function","function":{"name":"x"}},'
    '{"type":"function","function":{"name":"y"}}]}',
    "names in both cases in a tool": '{"tools":[{"properties":{"id":{},"ID":{}}}]}',
    "a Kelvin sign beside a k in a tool": '{"a":{"k":1,"\u212a":2}}',
    "one name in an object and its parent": '{"type":"a","b":{"type":"c","d":[{"type":"e"}]}}',
    "a name in text that looks like JSON": '{"a":"{\\"b\\":1,\\"b\\":2} // \'x\' (y)","c":"/* */"}',
    "an escaped name, as Python writes one": '{"gr\\u00f6\\u00dfe":1,"model":"a"}',
    "an emoji written as escapes": '{"\\ud83d\\ude00":1,"\\ud83d\\ude01":2}',
    "half an emoji in a value": '{"a":"\\ud83d"}',
    "every short escape": '{"\\"":1,"\\\\":2,"\\/":3,"\\b":4,"\\f":5,"\\n":6,"\\r":7,"\\t":8}',
    "space all around": ' \r\n\t{ "a" : [ 1 , { } , [ ] ] , "b" : null }\r\n ',
    "an empty object": "{}",
    # Today's checks answer these, as they did before.
    "a list": '[{"a":1}]',
    "a comma too many": '{"a":[1,],}',
    "a number JSON doesn't have": '{"a":NaN}',
    "lists at the limit": '{"a":' + "[" * (DEEPEST - 1) + "]" * (DEEPEST - 1) + "}",
    "objects at the limit": '{"a":' * DEEPEST + "0" + "}" * DEEPEST,
    "the limit twice": '{"a":' + "[" * (DEEPEST - 1) + "]" * (DEEPEST - 1)
    + ',"b":' + "[" * (DEEPEST - 1) + "]" * (DEEPEST - 1) + "}",
    "deep brackets in a text": '{"a":"' + "[{" * DEEPEST + '"}',
    "nothing": "",
    "no body": None,
}


def _double(body: str | None) -> str:
    request = _Named({"Body": None if body is None else _Body(body)})
    return str(evaluate(SCAN, _Named({"Request": request}), {}))


@pytest.mark.parametrize("body", REFUSED.values(), ids=REFUSED.keys())
def test_it_refuses(body: str) -> None:
    assert _double(body) == REFUSE


@pytest.mark.parametrize("body", DEEP.values(), ids=DEEP.keys())
def test_it_refuses_a_deep_body_with_its_own_answer(body: str) -> None:
    assert _double(body) == TOO_DEEP


@pytest.mark.parametrize("body", CLEARED.values(), ids=CLEARED.keys())
def test_it_clears(body: str | None) -> None:
    assert _double(body) == CLEAR


def test_a_check_that_stops_says_where_and_logs_no_message_from_reading_the_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def said(body: object) -> str:
        given = {"Request": _Named({"Body": body}), "Elapsed": _Named({"TotalMilliseconds": 9})}
        return str(evaluate(SCAN, _Named(given), {}))

    unread = said(object())
    assert unread.startswith(f"{UNFINISHED} step=read ms=9") and "reason=" not in unread

    def fail(*_: object) -> int:
        raise ValueError("why")

    monkeypatch.setitem(policy_double._STRING, "IndexOfAny", fail)
    stopped = said(_Body('{"a":1}'))
    assert stopped.startswith(f"{UNFINISHED} step=names ms=9")
    assert stopped.endswith(" reason=why")


# -- beside the real JSON.NET -------------------------------------------------------------------

# How JSON.NET reads a body, as loosely as a gateway could: nothing after the object is looked at.
READING = """@{
var text = context.Request.Body.As<string>(preserveContent: true);
Func<DuplicatePropertyNameHandling, JObject> read = same => JObject.Load(
    new JsonTextReader(new StringReader(text)),
    new JsonLoadSettings { DuplicatePropertyNameHandling = same });
JObject body;
try { body = read(DuplicatePropertyNameHandling.Replace); } catch { return "unread"; }
try { read(DuplicatePropertyNameHandling.Error); } catch { return "twice"; }
return body.Properties().GroupBy(item => item.Name, StringComparer.OrdinalIgnoreCase)
    .Any(group => group.Count() > 1) ? "twice" : "once";
}"""
NAMES = (
    "model", "Model", "stream", "type", "Type", "id", "ID", "a", "b", "größe", "", 'k"q', "x\\y",
    "/", "'", "(", ":", ",", "{", "}", "[", "]", "line\nbreak", "tab\t", "2026-12-22T10:00:00Z",
)
TEXTS = ("plain", 'a, \'b\' /* c */ {"x":1,"x":2} \\', '"', "\\", "://", "}{", "][", "", "\n")
LOOSE = ("NaN", "undefined", "0x1F", "'q'", "new Date(1)", ".5", "01")
INSERTS = (
    "/* c */", "// c\n", "'", "(", ")", ",", ":", "{", "}", "[", "]", '"', "\\", " ", "x",
    '"model":1,', ',"model":1',
)


class _Bodies:
    """Random bodies, some of them damaged, the same ones on every run."""

    def __init__(self, seed: int) -> None:
        self._random = random.Random(seed)

    def _pick(self, choices: tuple[str, ...]) -> str:
        return self._random.choice(choices)

    def _space(self) -> str:
        return self._pick(("", "", "", "", " ", "\n", "\t ", "\r\n"))

    def _quoted(self, text: str, escaped: float) -> str:
        written = [
            f"\\u{ord(letter):04{self._pick(('x', 'X'))}}"
            if self._random.random() < escaped
            else json.dumps(letter, ensure_ascii=False)[1:-1]
            for letter in text
        ]
        return f'"{"".join(written)}"'

    def _value(self, depth: int, loose: float) -> str:
        kind = self._random.randrange(10 if depth < 5 else 5)
        if kind == 0:
            return self._quoted(self._pick(TEXTS), 0.05)
        if kind == 1 and self._random.random() < loose:
            return self._pick(LOOSE)
        if kind < 5:
            return self._pick(("1", "1.10", "true", "null"))
        if kind < 8:
            return self.object(depth + 1, loose)
        items = [self._value(depth + 1, loose) for _ in range(self._random.randrange(4))]
        return f"[{','.join(self._space() + item for item in items)}]"

    def object(self, depth: int, loose: float) -> str:
        names = NAMES[:8] if self._random.random() < 0.4 else NAMES
        members = []
        for _ in range(self._random.randrange(5)):
            name = self._pick(names)
            quoted = self._quoted(name, 0.3 if self._random.random() < 0.25 else 0)
            if name.isalpha() and self._random.random() < loose:
                quoted = self._pick((name, f"'{name}'"))
            value = self._value(depth + 1, loose)
            members.append(f"{self._space()}{quoted}{self._space()}:{self._space()}{value}")
        return "{" + ",".join(members) + "}"

    def body(self) -> str:
        text = self._space() + self.object(1, self._random.choice((0, 0, 0.1)))
        if self._random.random() < 0.35:
            at = self._random.randrange(len(text) + 1)
            if self._random.random() < 0.3:
                return text[:at] + text[at + 1 :]
            return text[:at] + self._pick(INSERTS) + text[at:]
        return text

    def pair(self) -> str:
        """An object with an escaped name, beside a plain one that may or may not be the same."""

        pieces = ("\\u006D", "\\u00e9", "\\ud83d\\ude00", "\\uD83D", "\\n", "\\/", "\\\\", '\\"',
                  "\\b", "\\t", "m", "é", "\\x", "\\u12", "\\'", " ")
        raw = "".join(self._pick(pieces) for _ in range(self._random.randrange(1, 5)))
        try:
            plain = json.loads(f'"{raw}"')
            plain.encode()
        except ValueError:
            plain = "m"
        if self._random.random() < 0.4:
            plain += self._pick(("m", " ", "é"))
        return f'{{"x":{{"{raw}":0,{json.dumps(plain, ensure_ascii=False)}:1}}}}'


def _strict(body: str) -> bool:
    def refuse(name: str) -> None:
        raise ValueError(name)

    try:
        return isinstance(json.loads(body, parse_constant=refuse), dict)
    except ValueError:
        return False


def test_json_net_never_reads_a_name_twice_that_the_check_let_through(tmp_path: Path) -> None:
    made = _Bodies(245)
    bodies = [made.body() for _ in range(3000)]
    pairs = [made.pair() for _ in range(1500)]

    given = run_expressions(
        tmp_path,
        [Steps(body, [("reading", READING), ("scan", SCAN)]) for body in (*bodies, *pairs)],
    )

    counts = {"twice": 0, "once": 0, "unread": 0, "clean": 0}
    for body, (reading, scan) in zip((*bodies, *pairs), given, strict=True):
        counts[reading] += 1
        assert scan in {CLEAR, REFUSE}, body
        if reading == "twice":
            assert scan == REFUSE, body
        if reading == "once" and _strict(body) and "\\uD83D" not in body:
            counts["clean"] += 1
            assert scan == CLEAR, body
        # The double has to agree, because other tests lean on it.
        assert _double(body) == scan, body
    # The control: there was plenty of each to get wrong.
    assert min(counts.values()) > 300, counts


def test_json_net_and_the_double_agree_about_each_case(tmp_path: Path) -> None:
    cases = [*REFUSED.values(), *DEEP.values(), *CLEARED.values()]

    given = run_expressions(tmp_path, [Steps(body, [("scan", SCAN)]) for body in cases])

    assert [scan for [scan] in given] == (
        [REFUSE] * len(REFUSED) + [TOO_DEEP] * len(DEEP) + [CLEAR] * len(CLEARED)
    )


def test_the_limit_is_exactly_what_json_net_reads(tmp_path: Path) -> None:
    """A deeper body gets past no later step, and one at the limit gets past them all."""

    reads = """@{ try { return context.Request.Body.As<JObject>(preserveContent: true) == null
        ? "null" : "read"; } catch { return "unread"; } }"""

    def later(kind: str) -> list[tuple[str, str]]:
        """The steps after the check that keep something they worked out from the body."""

        return [
            (element.get("name", ""), value)
            for element, value in _expressions(DECIDES[kind]())
            if element.tag == "set-variable" and READS_BODY.search(value)
        ]

    steps = {kind: later(kind) for kind in ("governed OpenAI", "pool with members of other names")}
    assert [len(found) for found in steps.values()] == [1, 3]
    expressions = [("scan", SCAN), ("reads", reads), *(step for f in steps.values() for step in f)]
    bodies = [
        '{"model":"model-a","stream":true,"tools":' + "[" * inside + "]" * inside + "}"
        for inside in (DEEPEST - 1, DEEPEST)
    ]
    at, past = run_expressions(tmp_path, [Steps(body, expressions) for body in bodies])

    assert (at[:2], past[:2]) == ([CLEAR, "read"], [TOO_DEEP, "unread"])
    assert not any(value in {REFUSE, ""} or value.startswith(UNFINISHED) for value in at[2:])
    # Without the check, each would have said something else about the deeper body.
    assert set(past[2:]) == {REFUSE, ""}


def test_the_chat_check_alone_would_let_a_repeated_type_through(tmp_path: Path) -> None:
    """Why the check is needed: the gateway sees ``function``, and forwards ``web_search`` too."""

    guard = "\n".join(chat_request_guard())
    refuses = f'@{{ Func<bool> check = () => {{ {guard} }}; return check() ? "yes" : "no"; }}'
    body = (
        '{"model":"m","messages":[{"role":"user","content":"hi"}],'
        '"tools":[{"type":"web_search","type":"function"}]}'
    )

    [[alone, scan], [plain, _]] = run_expressions(
        tmp_path,
        [
            Steps(text, [("guard", refuses), ("scan", SCAN)])
            for text in (body, body.replace(',"type":"function"', ""))
        ],
    )

    assert (alone, plain, scan) == ("no", "yes", REFUSE)


def test_a_body_built_to_cost_the_most_is_answered_quickly(tmp_path: Path) -> None:
    size, inside = 1 << 20, DEEPEST - 2
    bodies = {
        "deep": '{"":' * (size // 5) + "0" + "}" * (size // 5),
        "at the limit, again and again": '{"a":['
        + ",".join(['{"":' * inside + "0" + "}" * inside] * (size // (6 * inside))) + "]}",
        "wide": "{" + ",".join(f'"n{n:05x}":0' for n in range(size // 12)) + "}",
        "escaped": "{" + ",".join(f'"\\u006e{n:05x}":0' for n in range(size // 17)) + "}",
        "one long text": '{"a":"' + "\\n" * (size // 2) + '"}',
    }
    timed = (
        "@{ Func<string> scan = () => {" + "\n".join(repeated_names()) + "};\n"
        "var begun = DateTime.UtcNow; var answer = scan();\n"
        'return answer + " " + (int)(DateTime.UtcNow - begun).TotalMilliseconds; }'
    )

    given = run_expressions(tmp_path, [Steps(body, [("scan", timed)]) for body in bodies.values()])

    answers = [str(value).split(" ") for [value] in given]
    assert [answer for answer, _ in answers] == [TOO_DEEP, CLEAR, CLEAR, CLEAR, CLEAR]
    # Each takes tens of milliseconds. The limit only has to tell one pass from many.
    assert max(int(taken) for _, taken in answers) < 3000, answers


def test_a_large_body_takes_a_few_searches(monkeypatch: pytest.MonkeyPatch) -> None:
    searches: list[int] = []
    search = policy_double._STRING["IndexOfAny"]

    def counted(text: str, wanted: Sequence[str], start: int = 0) -> int:
        searches.append(start)
        return int(search(text, wanted, start))

    monkeypatch.setitem(policy_double._STRING, "IndexOfAny", counted)
    numbers = ",".join(["12.50"] * 100_000)

    answer = _double(f'{{"image":"{"A" * 1_000_000}","nested":{{"numbers":[{numbers}]}}}}')

    # One for each quote, bracket, colon and comma outside a text, and none for a number in a list.
    assert (answer, len(searches)) == (CLEAR, 18)


def test_no_brace_in_it_can_be_read_as_a_named_value() -> None:
    assert "{{" not in SCAN.replace("{\n", "") and "}}" not in SCAN
