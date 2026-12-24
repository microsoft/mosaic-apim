"""What reaches a provider when MOSAIC sets a field in a caller's body, and what it refuses.

Each case runs the policy MOSAIC wrote twice: in ``policy_double``, and as C# with the real JSON.NET
(``json_net``). Both must give the same bytes. The double copies how JSON.NET 13 rewrites a
timestamp, as measured on a workstation. Neither is a gateway, so a real one still has to show it.
"""

import html
import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Callable, Sequence
from pathlib import Path

import policy_double
import pytest
from json_net import Steps, run_expressions
from mosaic_api.domain import ApiShape, ModelProvider, PolicySection
from mosaic_api.integrations.access_policy import render_governed_policy
from mosaic_api.integrations.anthropic import AnthropicTarget
from mosaic_api.integrations.body_fields import (
    AMBIGUOUS_BODY,
    CONFIRMING,
    READING,
    REFUSE,
    REPEATED_NAMES,
    SCAN_VARIABLE,
    UNFINISHED,
    UNFINISHED_BODY,
    WALKING,
    at_step,
    repeated_names,
)
from mosaic_api.integrations.policy import PublicationPolicy, render_publication_policy
from mosaic_api.integrations.pool_policy import (
    ATTEMPT_VARIABLE,
    MODEL_ID_VARIABLE,
    PoolRoute,
    PoolTarget,
    render_pool_policy,
)
from mosaic_api.integrations.stream_usage import STREAM_BODY_VARIABLE, STREAM_USAGE_REFUSED
from mosaic_api.model_pools import BreakerPreset
from policy_double import Answer, Call, json_net_text, run_policy
from pool_targets import anthropic_target, azure_target
from test_external_chat_publishing import _publication, _snapshot
from test_stream_usage import FIELD, REST, TIMESTAMPS

MODEL = "claude-opus-4-5"
US = AnthropicTarget(us_processing=True)
# Everything a rewrite from parsed JSON would change, and the names MOSAIC looks for used elsewhere.
OTHERS = (
    REST + ', "metadata" : {"model":"nested","inference_geo":"nested"} ,"user":"model",'
    '"note":"inference_geo", "empty":null'
)


def _pool(*routes: PoolRoute, shape: str = ApiShape.ANTHROPIC_MESSAGES) -> PublicationPolicy:
    return render_pool_policy(
        pool_id="pool",
        fragment_name="mosaic-pool",
        shape=shape,
        routes=list(routes),
        preset=BreakerPreset.THROTTLING,
        safeguard=None,
    )


def _route(*targets: PoolTarget, model_id: str = "model-a", public: str = MODEL) -> PoolRoute:
    return PoolRoute(model_id, public, targets, len(targets))


# Three members with names of their own.
RENAMED = _route(
    azure_target("first", "opus-east"),
    azure_target("second", "opus-west"),
    azure_target("third", MODEL),
)
# One that has to process in the United States, between two that don't.
WITH_US = _route(
    azure_target("first", "opus-east"),
    anthropic_target("second", "claude-direct", US),
    azure_target("third", "opus-west"),
)


def _end(steps: ET.Element) -> ET.Element:
    ET.SubElement(ET.SubElement(steps, "trace"), "message").text = "mosaic-attribution"
    return steps


def _pool_steps(policy: PublicationPolicy, attempts: int, model_id: str = "model-a") -> ET.Element:
    """The API policy's steps up to an attempt, with every attempt before it made."""

    root = ET.fromstring(policy.api_policy_xml)
    steps = ET.Element("fragment")
    ET.SubElement(steps, "set-variable", {"name": MODEL_ID_VARIABLE, "value": model_id})
    steps.extend(step for step in root.findall("inbound/*") if step.tag not in {"base"})
    [chosen] = [
        choose
        for parent in (*root.findall("backend"), *root.findall("backend/retry"))
        for choose in parent.findall("choose")
        if MODEL_ID_VARIABLE in (choose[0].get("condition") or "")
    ]
    for attempt in range(1, attempts + 1):
        ET.SubElement(steps, "set-variable", {"name": ATTEMPT_VARIABLE, "value": f"@({attempt})"})
        steps.append(chosen)
    return _end(steps)


def _attempts(
    route: PoolRoute,
    body: str,
    *,
    operation: str = "messages",
    policy: PublicationPolicy | None = None,
) -> list[Answer]:
    rendered = policy or _pool(route)
    return [
        run_policy(
            _pool_steps(rendered, attempt, route.model_id), Call(body=body, operation=operation)
        )
        for attempt in range(1, len(route.targets) + 1)
    ]


def _anthropic_policy() -> PublicationPolicy:
    return render_publication_policy(
        _publication(
            deployment_name=MODEL,
            provider=ModelProvider.ANTHROPIC,
            api_shape=ApiShape.ANTHROPIC_MESSAGES,
            us_processing_only=True,
        )
    )


def _only_choices(fragment: ET.Element) -> ET.Element:
    steps = ET.Element("fragment")
    steps.extend(
        step for step in fragment if step.tag == "choose" or step.get("name") == SCAN_VARIABLE
    )
    return _end(steps)


def _publish_us(body: str, *, operation: str = "messages") -> Answer:
    fragment = ET.fromstring(_anthropic_policy().fragment_xml)
    for choose in fragment.findall("choose"):
        if choose.find("when/rewrite-uri") is not None:
            fragment.remove(choose)
    return run_policy(_only_choices(fragment), Call(body=body, operation=operation))


def _stream(body: str) -> Answer:
    policy = render_governed_policy(_publication(provider=ModelProvider.OPENAI), _snapshot())
    steps = ET.Element("fragment")
    for step in ET.fromstring(policy.fragment_xml):
        literal = step.tag == "set-variable" and not step.get("value", "").startswith("@")
        if literal or STREAM_BODY_VARIABLE in ET.tostring(step, "unicode"):
            steps.append(step)
    return run_policy(_end(steps), Call(body=body))


# -- what's forwarded ---------------------------------------------------------------------------

# A body, and what follows MOSAIC's own model in what each attempt sends.
RENAMES = [
    ('{"model":"claude-opus-4-5",~}', ",~}"),
    ('{~,"model":"claude-opus-4-5"}', ",~}"),
    ('{"max_tokens" : 5 , "model" : "claude-opus-4-5" , ~ }', ',"max_tokens" : 5 , ~ }'),
    (' \r\n\t{ "model": "claude-opus-4-5" ,\n ~\n}\n', ",\n ~\n}\n"),
    ('{"model":"claude-opus-4-5"}', "}"),
    ('{ "model" : "claude-opus-4-5" }', "}"),
    ('{"messages":[],"model":"claude-opus-4-5"}', ',"messages":[]}'),
]


@pytest.mark.parametrize(("sent", "rest"), RENAMES)
def test_each_attempt_changes_the_model_and_no_other_character(sent: str, rest: str) -> None:
    answers = _attempts(RENAMED, sent.replace("~", OTHERS))

    assert [answer.forwarded for answer in answers] == [
        f'{{"model":"{name}"{rest.replace("~", OTHERS)}'
        for name in ("opus-east", "opus-west", MODEL)
    ]
    for answer in answers:
        body = json.loads(answer.forwarded)
        if "~" in sent:
            assert [message["content"] for message in body["messages"]] == list(TIMESTAMPS)


# A body, what an attempt that requires US processing sends after its fields, and what others do.
LOCATIONS = [
    ('{"model":"claude-opus-4-5",~}', ",~}", ",~}"),
    (
        '{"model":"claude-opus-4-5","inference_geo" : "global",~}',
        ",~}",
        ',"inference_geo" : "global",~}',
    ),
    ('{"inference_geo":null,~,"model":"claude-opus-4-5"}', ",~}", ',"inference_geo":null,~}'),
    ('{~,"model":"claude-opus-4-5","inference_geo":"us"}', ",~}", ',~,"inference_geo":"us"}'),
    ('{"inference_geo":"eu","model":"claude-opus-4-5"}', "}", ',"inference_geo":"eu"}'),
]


@pytest.mark.parametrize(("sent", "us", "others"), LOCATIONS)
def test_us_processing_stays_with_the_member_that_requires_it(
    sent: str, us: str, others: str
) -> None:
    body = sent.replace("~", OTHERS)

    first, second, third = (answer.forwarded for answer in _attempts(WITH_US, body))

    kept = others.replace("~", OTHERS)
    assert first == '{"model":"opus-east"' + kept
    assert second == '{"model":"claude-direct","inference_geo":"us"' + us.replace("~", OTHERS)
    # What the caller asked for is back exactly as it was sent, or still absent.
    assert third == '{"model":"opus-west"' + kept
    # Counting tokens takes no location, so nobody's is changed.
    counted = _attempts(WITH_US, body, operation="count-tokens")
    assert [answer.forwarded for answer in counted] == [
        f'{{"model":"{name}"{kept}' for name in ("opus-east", "claude-direct", "opus-west")
    ]


def test_an_attempt_before_the_first_change_sends_the_callers_body() -> None:
    route = _route(azure_target("first", MODEL), anthropic_target("second", MODEL, US))
    body = f' {{ {OTHERS} , "model":"{MODEL}" }}'

    first, second = (answer.forwarded for answer in _attempts(route, body))

    assert first == body
    assert second == f'{{"model":"{MODEL}","inference_geo":"us", {OTHERS} }}'


PUBLISHED = [
    ('{"model":"claude-opus-4-5",~}', ',"model":"claude-opus-4-5",~}'),
    ('{"inference_geo":"global", "model":"claude-opus-4-5",~}', ', "model":"claude-opus-4-5",~}'),
    ('{"model":"claude-opus-4-5",~, "inference_geo" : null }', ',"model":"claude-opus-4-5",~}'),
]


@pytest.mark.parametrize(("sent", "rest"), PUBLISHED)
def test_a_published_model_sets_the_location_and_no_other_character(sent: str, rest: str) -> None:
    body = sent.replace("~", OTHERS)

    assert _publish_us(body).forwarded == '{"inference_geo":"us"' + rest.replace("~", OTHERS)
    assert _publish_us(body, operation="count-tokens").forwarded == body


def test_a_deployment_name_is_written_as_json_whatever_it_holds() -> None:
    name = 'opus "west"\\ {{key}} é'
    route = _route(azure_target("first", name))
    policy = _pool(route)

    [answer] = _attempts(route, f'{{"model":"{MODEL}",{OTHERS}}}')

    body = json.loads(answer.forwarded)
    assert body["model"] == name
    assert answer.forwarded.endswith("," + OTHERS + "}")
    assert "{{" not in policy.api_policy_xml


# -- what's refused -----------------------------------------------------------------------------

# Each has a field MOSAIC sets, %s, beside something two servers could read differently.
AMBIGUOUS = {
    "two of the field": '{"%s":"first","%s":"%v",~}',
    "two of another field": '{"%s":"%v","top_k":1,"top_k":2,~}',
    "an escaped name": '{"\\u%h":"first","%s":"%v",~}',
    "another field's escaped name": '{"%s":"%v","top\\u005fk":1,~}',
    "a name in another case": '{"%s":"%v","%c":"other",~}',
    "a name without quotes": '{"%s":"%v",top_k:1,~}',
    "a name in single quotes": "{\"%s\":\"%v\",'top_k':1,~}",
    "a value in single quotes": "{\"%s\":\"%v\",\"top_k\":'1',~}",
    "a comment": '{"%s":"%v",/* , "%s":"first" */~}',
    "a comment to the end of a line": '{"%s":"%v",// "\n~}',
    "a nested comment": '{"%s":"%v","top_k":[/* ] */1],~}',
    "a constructor": '{"%s":"%v","top_k":new Date(1,2),~}',
    "a constructor as the field": '{"%s":new Date(1,2),~}',
    "text after the object": '{"%s":"%v",~}{"%s":"first"}',
    "an unfinished string": '{"%s":"%v",~,"top_k":"',
    "an unfinished object": '{"%s":"%v",~',
    "an array": '["%s"]',
    "a string": '"%s"',
    "nothing": "",
}


def _ambiguous(template: str, field: str, value: str) -> str:
    # The first letter as an escape, then the rest of the name.
    escaped = f"\\u{ord(field[0]):04x}{field[1:]}"
    return (
        template.replace("\\u%h", escaped)
        .replace("%c", field.title())
        .replace("%s", field)
        .replace('"%v"', value)
        .replace("~", OTHERS)
    )


@pytest.mark.parametrize("template", AMBIGUOUS.values(), ids=AMBIGUOUS.keys())
@pytest.mark.parametrize("route", [RENAMED, WITH_US], ids=["renamed", "with-us"])
def test_a_pool_refuses_a_body_it_could_misread(template: str, route: PoolRoute) -> None:
    body = _ambiguous(template, "model", f'"{MODEL}"')

    for answer in _attempts(route, body):
        assert answer.status == 400
        assert json.loads(answer.body)["error"] == {
            "code": "InvalidRequest",
            "message": AMBIGUOUS_BODY,
        }


def test_a_pool_checks_the_location_only_when_it_sets_one() -> None:
    body = f'{{"model":"{MODEL}","inference_geo":"us","Inference_Geo":"global",{OTHERS}}}'

    assert [answer.status for answer in _attempts(WITH_US, body)] == [400] * 3
    assert [answer.status for answer in _attempts(RENAMED, body)] == [200] * 3


@pytest.mark.parametrize("template", AMBIGUOUS.values(), ids=AMBIGUOUS.keys())
def test_a_published_model_refuses_a_body_it_could_misread(template: str) -> None:
    ambiguous = _ambiguous(template, "inference_geo", '"global"')
    body = ambiguous.replace("{", f'{{"model":"{MODEL}",', 1)

    answer = _publish_us(body)

    assert answer.status == 400
    error = json.loads(answer.body)
    assert (error["type"], error["error"]["type"]) == ("error", "invalid_request_error")
    # Most are refused by the check for repeated names. It allows an escaped name, which setting a
    # field doesn't, and a body that isn't an object is left to the check for the published model.
    assert error["error"]["message"] in {
        REPEATED_NAMES,
        AMBIGUOUS_BODY,
        "Send a JSON body whose model is the one this API publishes.",
    }


@pytest.mark.parametrize(
    "body",
    [
        '{"stream":false,"Stream":true,~}',
        '{"Stream":true,~}',
        '{"stream":true,"stream_options":{"include_usage":true},"Stream_Options":null,~}',
        '{"stream":true,"STREAM_OPTIONS":{"include_usage":false},~}',
        '{"stream":true,"user":"a","user":"b",~}',
        '{"stream":true,"stream_options":{"x":1,"x":2},~}',
        '{"stream":false,"seconds":new Date(1,2),~}',
    ],
)
def test_a_streamed_call_is_refused_for_the_same_reasons(body: str) -> None:
    """The rest of streaming's own rules are in ``test_stream_usage``."""

    answer = _stream(body.replace("~", REST))

    assert (answer.status, answer.body) == (400, STREAM_USAGE_REFUSED)


# -- the real JSON.NET --------------------------------------------------------------------------


def _pool_expressions(policy: PublicationPolicy, attempt: int) -> list[tuple[str, str]]:
    """The expressions that decide what one attempt sends for a message, in order."""

    root = ET.fromstring(policy.api_policy_xml)
    checks = [
        (step.get("name", ""), step.get("value", ""))
        for step in root.findall("inbound/set-variable")
    ]
    target = root.findall("backend/retry/choose/when/choose/when")[attempt - 1]
    sent = target.findtext("choose/when/set-body") or target.findtext("set-body") or ""
    return [*checks, ("sent", sent)]


def _published_expressions(policy: PublicationPolicy) -> list[tuple[str, str]]:
    [messages] = [
        when
        for when in ET.fromstring(policy.fragment_xml).findall("choose/when")
        if when.find("set-body") is not None
    ]
    [check] = messages.findall("set-variable")
    return [
        (check.get("name", ""), check.get("value", "")),
        ("sent", messages.findtext("set-body") or ""),
    ]


def _stream_expressions() -> list[tuple[str, str]]:
    policy = render_governed_policy(_publication(provider=ModelProvider.OPENAI), _snapshot())
    return [
        (STREAM_BODY_VARIABLE, step.get("value", ""))
        for step in ET.fromstring(policy.fragment_xml).iter("set-variable")
        if step.get("name") == STREAM_BODY_VARIABLE
    ]


def _expected(answer: Answer) -> str:
    return answer.forwarded if answer.allowed else REFUSE


def _seen(values: Sequence[str]) -> str:
    """What the policy does with the values its expressions gave: refuse, or send the last."""

    return REFUSE if REFUSE in values[:-1] else values[-1]


def test_json_net_gives_the_same_bytes_and_refuses_the_same_calls(tmp_path: Path) -> None:
    calls: list[Steps] = []
    expected: list[str] = []

    def add(body: str, expressions: list[tuple[str, str]], answer: Answer) -> None:
        calls.append(Steps(body, expressions))
        expected.append(_expected(answer))

    ambiguous = [
        _ambiguous(template, "model", f'"{MODEL}"') for template in AMBIGUOUS.values()
    ]
    bodies = [sent.replace("~", OTHERS) for sent in (*(item[0] for item in RENAMES),
                                                    *(item[0] for item in LOCATIONS))]
    for route in (RENAMED, WITH_US):
        policy = _pool(route)
        for body in (*bodies, *ambiguous):
            for attempt, answer in enumerate(_attempts(route, body, policy=policy), start=1):
                add(body, _pool_expressions(policy, attempt), answer)
    published = _published_expressions(_anthropic_policy())
    for sent, _ in PUBLISHED:
        body = sent.replace("~", OTHERS)
        add(body, published, _publish_us(body))
    for template in AMBIGUOUS.values():
        body = _ambiguous(template, "inference_geo", '"global"')
        calls.append(Steps(body, published))
        expected.append(REFUSE)

    given = run_expressions(tmp_path, calls)

    assert [_seen(values) for values in given] == expected
    # The control: the bodies above hold timestamps that JSON.NET would have changed.
    assert any(json_net_text(text) != text for text in TIMESTAMPS)
    assert expected.count(REFUSE) == len(AMBIGUOUS) * 7


def test_json_net_agrees_about_streamed_calls(tmp_path: Path) -> None:
    options = [
        '{"stream":true,~}',
        '{"stream":true,"stream_options" : { "include_usage" : false , "x":1.0},~}',
        '{"stream":true,"stream_options":{ "include_usage" : null },~}',
        '{~,"stream_options":{ "include_obfuscation":false },"stream":true}',
        '{~,"stream_options":{},"stream":true}',
        '{"stream":true,"stream_options": null ,~}',
        '{"stream":true,"stream_options":{"include_usage": true},~}',
        '{"stream":false,"stream_options":{"include_usage":false},~}',
        "{~}",
        '{"stream":true,"stream_options":[1],~}',
        '{"stream":true,"stream_options":,~}',
        '{"stream":true,"Stream_Options":null,~}',
        '{"stream":true,"stream":false,~}',
        '{"stream":true,"stream_options":{"include_usage":true,"Include_Usage":false},~}',
        '{"stream":true,"stream_options":{"include_usage":new Date(1,2)},~}',
        '{"stream":false,"seconds":new Date(1,2),~}',
        '{/**/"stream":false,~}',
        '{"stream":,~}',
    ]
    bodies = [option.replace("~", REST) for option in options]

    given = run_expressions(tmp_path, [Steps(body, _stream_expressions()) for body in bodies])

    for body, [value] in zip(bodies, given, strict=True):
        answer = _stream(body)
        # Nothing to change is an empty value, and the caller's body is forwarded.
        assert (value or body) == _expected(answer), body
    assert sum(FIELD in value or '"include_usage" : true' in value for [value] in given) == 6


# -- where it applies ---------------------------------------------------------------------------


def _policies_that_leave_the_body_alone() -> list[PublicationPolicy]:
    same = _route(azure_target("first", MODEL), azure_target("second", MODEL))
    azure = _route(azure_target("first", "gpt-east"), azure_target("second", "gpt-west"))
    direct = _route(anthropic_target("first", MODEL, AnthropicTarget()))
    return [
        _pool(same),
        _pool(azure, shape=ApiShape.AZURE_OPENAI),
        _pool(direct),
        render_publication_policy(
            _publication(
                deployment_name=MODEL,
                provider=ModelProvider.ANTHROPIC,
                api_shape=ApiShape.ANTHROPIC_MESSAGES,
            )
        ),
        render_governed_policy(_publication(), _snapshot()),
    ]


def test_a_policy_that_sets_no_field_has_none_of_it() -> None:
    for policy in _policies_that_leave_the_body_alone():
        for document in (policy.fragment_xml, policy.api_policy_xml):
            assert "mosaic-body-rest" not in document
            assert "Substring(0, cutAt)" not in html.unescape(document)
        assert not any("Prepares the request's body" in facet.summary for facet in policy.facets)


def test_one_model_that_needs_it_has_every_call_to_the_pool_checked() -> None:
    plain = _route(azure_target("plain", "claude-haiku"), model_id="model-b", public="claude-haiku")
    policy = _pool(plain, RENAMED)
    body = f'{{"model":"claude-haiku",{OTHERS}}}'

    [answer] = _attempts(plain, body, policy=policy)
    assert answer.forwarded == body

    twice = body.replace("{", '{"model":"claude-opus-4-5",', 1)
    [answer] = _attempts(plain, twice, policy=policy)
    assert answer.status == 400


def test_the_check_is_made_once_however_many_members_there_are() -> None:
    root = ET.fromstring(_pool(WITH_US).api_policy_xml)

    inbound = [step.tag for step in root.findall("inbound/*")]
    assert inbound == ["base", "include-fragment", "set-variable", "set-variable", "choose"]
    # An attempt puts two texts together, and reads no JSON.
    attempts = [body.text or "" for body in root.findall("backend")[0].iter("set-body")]
    assert len(attempts) == 4
    assert not any("JObject" in text for text in attempts)


def test_no_brace_in_an_expression_can_be_read_as_a_named_value() -> None:
    for document in (_pool(WITH_US).api_policy_xml, _anthropic_policy().fragment_xml):
        root = ET.fromstring(document)
        expressions = [
            value
            for element in root.iter()
            for value in (element.text or "", *element.attrib.values())
            if value.startswith("@") and "mosaic-body-rest" not in value and "JObject" in value
        ]
        assert expressions
        assert not any("{{" in value or "}}" in value for value in expressions)


def test_a_review_says_what_the_check_does_in_plain_words() -> None:
    policy = _pool(WITH_US)

    [check] = [
        facet
        for facet in policy.facets
        if facet.section == PolicySection.INBOUND and facet.element == "set-body"
    ]
    assert check.managed_by_mosaic
    said = " ".join(check.details)
    assert "forwarded as the caller sent it" in said and "refused with 400" in said
    assert not any("mosaic-body-rest" in facet.summary for facet in policy.facets)
    assert policy.unrecognized_elements == []


# -- a large body, and a check that stops ---------------------------------------------------------


def _by_character(expression: str) -> str:
    """The same check as it was before it searched: one that looks at every character."""

    # In the policy, `text` is the caller's body, and `part` is a piece of it for streamed calls.
    found = re.search(r"i < (\w+)\.Length; i\+\+", expression)
    assert found is not None
    text = found[1]
    for searched, by_character in (
        (f"if (depth > 1) {{ i = {text}.IndexOfAny(marks, i); }}\n", ""),
        (
            f"i = {text}.IndexOfAny(ends, from);\n"
            f"while (i >= 0 && {text}[i] == '\\\\') {{\n"
            f"i = i + 2 < {text}.Length ? {text}.IndexOfAny(ends, i + 2) : -1;\n}}\n",
            f"i++;\nwhile (i < {text}.Length && {text}[i] != '\"') "
            f"{{ i = i + ({text}[i] == '\\\\' ? 2 : 1); }}\n"
            f"if (i >= {text}.Length) {{ i = -1; }}\n",
        ),
    ):
        assert expression.count(searched) == 1, searched
        expression = expression.replace(searched, by_character)
    assert "IndexOfAny" not in expression
    return expression


def _nested(depth: int) -> str:
    return "[" * depth + "]" * depth


# What stands in for ~ in a body, where a search could lose its place and a slower walk wouldn't.
AWKWARD = {
    "escaped quotes": r'"a":"\"","b":"x\"y\"","c":"\"\""',
    "a backslash at the end of a string": r'"a":"\\","b":"x\\\\","c":"\\\""',
    "an escaped quote after a backslash": r'"a":["\\\"]}","\\"]',
    "surrogate pairs": r'"a":"😀","b":["\ud83d\ude00\"😀"],"😀":"😀\\"',
    "half a surrogate pair": r'"a":["\ud83d","\ude00\\"]',
    "marks inside strings": r'"a":[{"b":"}]{[()/*\u0027 \u0022,:"}],"c":"{\"model\":\"x\"}"',
    "empty strings and values": '"":"","a":[],"b":{},"c":[[],{},""]',
    "as deep as JSON.NET reads": f'"a":{_nested(63)}',
    "one deeper than that": f'"a":{_nested(64)}',
    "an unterminated string": r'"a":"never ends',
    "an unterminated string that ends in an escape": r'"a":["\"',
    "an unterminated string that ends in a backslash": "\"a\":[\"\\",
    "a string that takes the closing braces": r'"a":["x\"',
}


def test_searching_gives_what_reading_every_character_does(tmp_path: Path) -> None:
    """Run as C#, with the real JSON.NET, for each of the three policies that use the walk."""

    policy = _pool(WITH_US)
    checks = [
        *_pool_expressions(policy, 1)[:-1],
        _published_expressions(_anthropic_policy())[0],
        *_stream_expressions(),
    ]
    shapes = (
        '{"model":"m","stream":true,~}',
        '{~,"stream":true,"model":"m"}',
        '{"tools":[{~}],"inference_geo":"eu","stream":true,"stream_options":{~},"model":"m"}',
    )
    bodies = [shape.replace("~", text) for text in AWKWARD.values() for shape in shapes]
    bodies += [_ambiguous(template, "model", '"m"') for template in AMBIGUOUS.values()]

    given = run_expressions(
        tmp_path,
        [
            Steps(body, [(name, code), (name, _by_character(code))])
            for body in bodies
            for name, code in checks
        ],
    )

    kept = refused = 0
    for index, (searched, by_character) in enumerate(given):
        assert searched == by_character, bodies[index // len(checks)]
        # A body that isn't JSON is the caller's to fix, so none of these is unfinished.
        assert not searched.startswith(UNFINISHED)
        refused += searched == REFUSE
        kept += searched != REFUSE
    # Seven texts are fine in every shape. The deep one is too deep inside another object. The two
    # checks that don't set `model` accept `Model` beside it.
    assert (kept, refused) == ((7 * 3 + 2) * len(checks) + 2, len(given) - 94)


def test_a_large_body_is_searched_and_not_read_a_character_at_a_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    searches: list[int] = []
    search = policy_double._STRING["IndexOfAny"]

    def counted(text: str, wanted: Sequence[str], start: int = 0) -> int:
        searches.append(start)
        return int(search(text, wanted, start))

    monkeypatch.setitem(policy_double._STRING, "IndexOfAny", counted)
    numbers = ",".join(["12.50"] * 100_000)
    image = f'{{"type":"image","data":"{"A" * 10_000_000}"}}'
    others = f'"messages":[{image}],"nested":{{"numbers":[{numbers}]}}'

    [first, *_] = _attempts(RENAMED, f'{{"model":"{MODEL}",{others}}}')

    assert first.forwarded == f'{{"model":"opus-east",{others}}}'
    # Each of the three attempts here runs the check, and each check is a few dozen searches.
    assert len(searches) < 200


@pytest.mark.parametrize("surface", ["pool", "published", "streamed"])
def test_a_check_that_stops_is_not_blamed_on_the_callers_json(
    surface: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    search = policy_double._STRING["IndexOfAny"]

    def stops(text: str, marks: list[str], *start: int) -> int:
        # In a body without a list, only the check for repeated names looks for a colon. It runs
        # first, and ``test_repeated_names`` has what happens when that one stops.
        if "(" in marks and ":" not in marks:
            raise TimeoutError("The time allowed ran out.")
        return int(search(text, marks, *start))

    send: Callable[[str], Answer] = {
        "pool": lambda body: _attempts(RENAMED, body)[0],
        "published": _publish_us,
        "streamed": _stream,
    }[surface]
    monkeypatch.setitem(policy_double._STRING, "IndexOfAny", stops)

    answer = send(f'{{"model":"{MODEL}","stream":true,"more":{{"a":1}}}}')

    assert answer.status == 500
    assert UNFINISHED_BODY in answer.body
    assert "ran out" not in answer.body
    assert f" step={WALKING} " in answer.messages[0] and "ran out" in answer.messages[0]
    # A body that isn't JSON is still the caller's to fix.
    assert send('{"model":').status == 400


def test_json_that_cant_be_read_as_text_is_not_blamed_on_the_caller(tmp_path: Path) -> None:
    """Run as C#, for the three policies that read a body as JSON and then as text, and for the
    check for a repeated name, which reads only the text."""

    checks = [
        _pool_expressions(_pool(RENAMED), 1)[0],
        _published_expressions(_anthropic_policy())[0],
        *_stream_expressions(),
        ("names", "@{\n" + "\n".join(repeated_names()) + "\n}"),
    ]
    body = f'{{"model":"{MODEL}","stream":true,"messages":[]}}'

    given = run_expressions(tmp_path, [Steps(body, checks, unreadable=True)])

    # The number .NET gives an OutOfMemoryException. Its message, which has the body, isn't there.
    assert given == [["unfinished step=read ms=0 code=-2147024882"] * 4]


def test_the_log_says_where_a_check_stopped_and_why_but_never_quotes_the_body() -> None:
    pool = ET.fromstring(_pool(RENAMED).api_policy_xml)
    [trace] = pool.findall("inbound/choose/when/trace")
    assert trace.attrib == {"source": "mosaic", "severity": "error"}
    [check] = pool.findall("inbound/set-variable")
    code = check.get("value", "")
    # JSON.NET runs before the walk and after it, and its messages can quote what the caller sent.
    walk = code.index(at_step(WALKING)), code.index(at_step(CONFIRMING))
    assert code.index("As<JObject>") < code.index(at_step(READING)) < code.index("As<string>")
    assert code.index("As<string>") < walk[0] < walk[1] < code.index("JObject.Parse")
    assert code.count("error.Message") == 1
    assert 'step == "walk" ? " reason=" + error.Message : ""' in code
    # Every step says what kind of failure it was, as a number.
    assert '" code=" + error.HResult + (step == "walk"' in code
