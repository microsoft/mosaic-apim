"""Asking for token counts on streamed calls, for the providers MOSAIC does it for.

These run the rendered policy in ``policy_double``, which copies how JSON.NET rewrites a timestamp.
The same expression was also compiled as C# and run against JSON.NET 13 on a workstation. Neither is
a gateway. What a real one did is recorded in docs/verification.md, as the ``streamUsage`` proof.
"""

import html
import json
import xml.etree.ElementTree as ET

import pytest
from mosaic_api.domain import GatewayRuntimeChoice, ModelProvider, PolicyFacet
from mosaic_api.integrations.access_policy import render_governed_policy
from mosaic_api.integrations.generative_protocols import (
    STREAM_USAGE_PROVIDERS,
    publication_blockers,
    runtime_proofs,
)
from mosaic_api.integrations.policy import PublicationPolicy
from mosaic_api.integrations.stream_usage import (
    STREAM_BODY_VARIABLE,
    STREAM_USAGE_NOTE,
    STREAM_USAGE_REFUSED,
)
from policy_double import Answer, Call, json_net_object, json_net_text, run_policy
from test_external_chat_publishing import API, _publication, _snapshot


def _policy(provider: ModelProvider) -> PublicationPolicy:
    return render_governed_policy(_publication(provider=provider), _snapshot())


def _private_policy() -> PublicationPolicy:
    """The policy for a vLLM server that one self-hosted gateway is approved to call."""

    return render_governed_policy(
        _publication(
            private_backend={
                "server": "vllm", "address": "vllm.plant.internal:8443", "protection": "apiKey",
            },
            runtime_target=GatewayRuntimeChoice(kind="selfHosted", runtime_id="runtime-plant"),
        ),
        _snapshot(),
        self_hosted_gateway="plant-edge",
    )


def _body_changes(policy: PublicationPolicy) -> list[ET.Element]:
    """The steps that change what's forwarded, not the fixed bodies of refusals."""

    fragment = ET.fromstring(policy.fragment_xml)
    return [
        when
        for when in fragment.findall("choose/when")
        if when.find("set-body") is not None and when.find("return-response") is None
    ]


def _transformations(policy: PublicationPolicy) -> list[PolicyFacet]:
    return [facet for facet in policy.facets if facet.element == "set-body"]


def _forward(
    body: str, policy: PublicationPolicy | None = None, *, gateway: str = "managed"
) -> Answer:
    """What the policy does with a body: the steps that read or change it, in their order.

    The request guard before them isn't run, because the double doesn't know the C# it uses. The
    caller's variables are, because a refusal's trace names them.
    """

    fragment = ET.fromstring((policy or _policy(ModelProvider.OPENAI)).fragment_xml)
    steps = ET.Element("fragment")
    for step in fragment:
        name = step.get("name", "")
        if step.tag == "set-variable" and (
            name == STREAM_BODY_VARIABLE or not step.get("value", "").startswith("@")
        ):
            steps.append(step)
        elif step.tag == "choose" and STREAM_BODY_VARIABLE in ET.tostring(step, "unicode"):
            steps.append(step)
    ET.SubElement(ET.SubElement(steps, "trace"), "message").text = "mosaic-attribution"
    return run_policy(steps, Call(body=body, gateway=gateway))


# Each is a whole message. JSON.NET reads the marked ones as dates and writes them back differently,
# on a gateway set to UTC. Elsewhere, any offset but the gateway's own changes too.
TIMESTAMPS = {
    "2026-12-22T10:00:00.000Z": True,
    "2026-12-22T10:00:00.120": True,
    "2026-12-22T10:00:00.5-05:00": True,
    "2026-12-22T10:00:00+0530": True,
    "2026-12-22T24:00:00Z": True,
    "2026-12-22T10:00:00Z": False,
    "2026-12-22T10:00:00+00:00": False,
    "2026-12-22T10:00:00.1234567Z": False,
    "2026-12-22": False,
    "2026-12-22 10:00:00": False,
    "Moved from 2026-12-22T10:00:00.000Z to 2026-12-23T10:00:00+00:00.": False,
}
# Spacing, escapes and numbers a rewrite would also change.
REST = (
    '"temperature" : 1.0, "seed":12345678901234567890,'
    '"stop":["\\u00e9 \\"stream_options\\": null", "a { b ] } [ \\\\"],  "messages":['
    + ",".join(json.dumps({"role": "user", "content": text}) for text in TIMESTAMPS)
    + "]"
)
FIELD = '"include_usage":true'


def test_the_double_rewrites_a_timestamp_as_json_net_does() -> None:
    """The control: a policy that wrote the body back would fail the tests below."""

    assert {text: json_net_text(text) != text for text in TIMESTAMPS} == TIMESTAMPS
    # What JSON.NET 13 gave for these on a workstation, with offsets moved to a gateway in UTC.
    assert json_net_text("2026-12-22T10:00:00.000Z") == "2026-12-22T10:00:00Z"
    assert json_net_text("2026-12-22T10:00:00+0530") == "2026-12-22T04:30:00+00:00"
    assert json_net_text("2026-12-22T24:00:00Z") == "2026-12-23T00:00:00Z"

    steps = ET.Element("fragment")
    ET.SubElement(
        steps, "set-body"
    ).text = "@{ return context.Request.Body.As<JObject>(preserveContent: true).ToString(); }"
    ET.SubElement(ET.SubElement(steps, "trace"), "message").text = "mosaic-attribution"
    written_back = json.loads(run_policy(steps, Call(body="{" + REST + "}")).forwarded)
    changed = [
        sent
        for sent, message in zip(TIMESTAMPS, written_back["messages"], strict=True)
        if message["content"] != sent
    ]
    assert changed == [text for text, changes in TIMESTAMPS.items() if changes]


@pytest.mark.parametrize(
    ("sent", "forwarded"),
    [
        ('{"stream":true,~}', '{"stream_options":{' + FIELD + '},"stream":true,~}'),
        (
            ' \n{ ~ , "stream" : true }',
            ' \n{"stream_options":{' + FIELD + '}, ~ , "stream" : true }',
        ),
        (
            '{"stream":true,"stream_options" : { "include_usage" : false , "x":1.0},~}',
            '{"stream":true,"stream_options" : { "include_usage" : true , "x":1.0},~}',
        ),
        (
            '{"stream":true,"stream_options":{"include_usage":null},~}',
            '{"stream":true,"stream_options":{' + FIELD + "},~}",
        ),
        (
            '{~,"stream_options":{ "include_obfuscation":false },"stream":true}',
            '{~,"stream_options":{' + FIELD + ', "include_obfuscation":false },"stream":true}',
        ),
        (
            '{~,"stream_options":{},"stream":true}',
            '{~,"stream_options":{' + FIELD + '},"stream":true}',
        ),
        (
            '{"stream":true,"stream_options": null ,~}',
            '{"stream":true,"stream_options": {' + FIELD + "} ,~}",
        ),
        # The same names elsewhere in the body aren't the ones to set.
        (
            '{"metadata":{"stream_options":null,"include_usage":false},"user":"stream_options",'
            '"tools":[{"stream_options":{"include_usage":false}}],'
            '"stream_options":{"include_usage":false},"stream":true,~}',
            '{"metadata":{"stream_options":null,"include_usage":false},"user":"stream_options",'
            '"tools":[{"stream_options":{"include_usage":false}}],'
            '"stream_options":{"include_usage":true},"stream":true,~}',
        ),
    ],
)
def test_only_the_field_changes_and_every_other_character_arrives(
    sent: str, forwarded: str
) -> None:
    answer = _forward(sent.replace("~", REST))

    assert answer.allowed
    assert answer.forwarded == forwarded.replace("~", REST)
    body = json.loads(answer.forwarded)
    assert body["stream_options"]["include_usage"] is True
    assert [message["content"] for message in body["messages"]] == list(TIMESTAMPS)


@pytest.mark.parametrize(
    "sent",
    [
        "{~}",
        '{"stream":false,"stream_options":{"include_usage":false},~}',
        '{"stream":true,"stream_options":{"include_usage": true},~}',
    ],
)
def test_a_call_that_needs_nothing_is_forwarded_as_it_was_sent(sent: str) -> None:
    body = sent.replace("~", REST)

    assert _forward(body).forwarded == body


@pytest.mark.parametrize(
    "sent",
    [
        '{"stream":true,"stream_options":[1],~}',
        '{"stream":true,"stream_options":"include_usage",~}',
        '{"stream":true,"stream_options":{"include_usage":"true"},~}',
        # Written twice or in escapes, a name could mean something else to the provider.
        '{"stream":true,"stream_options":null,"stream_options":{"include_usage":false},~}',
        '{"stream":true,"stream_options":{"include_usage":false,"include_usage":null},~}',
        '{"stream":true,"stream\\u005foptions":null,~}',
        "[1]",
        "not JSON",
    ],
)
def test_a_stream_the_field_cannot_be_set_on_is_refused(sent: str) -> None:
    answer = _forward(sent.replace("~", REST))

    assert (answer.status, answer.body) == (400, STREAM_USAGE_REFUSED)


COUNTED = '{"include_usage":true}'
UNCOUNTED = '{"include_usage":false}'


@pytest.mark.parametrize(
    ("sent", "streams", "asks"),
    [
        # JSON.NET keeps the last of two members with one name. A server could keep the first.
        ('{"stream":true,"stream":false,~}', False, None),
        ('{"stream":false,"stream":true,"stream_options":' + COUNTED + ",~}", True, True),
        (
            '{"stream":true,"stream_options":' + UNCOUNTED + ',"stream_options":' + COUNTED + ",~}",
            True,
            True,
        ),
        (
            '{"stream":true,"stream_options":{"include_usage":false,"include_usage":true},~}',
            True,
            True,
        ),
        # JSON.NET reads an escaped name as the name it spells.
        (
            '{"stream":true,"stream_\\u006fptions":'
            + UNCOUNTED
            + ',"stream_options":'
            + COUNTED
            + ",~}",
            True,
            True,
        ),
        ('{"str\\u0065am":false,~}', False, None),
        (
            '{"stream":true,"stream_options":{"include\\u005fusage":false,"include_usage":true},~}',
            True,
            True,
        ),
        # JSON.NET accepts these, and strict JSON doesn't.
        ("{'stream':true,\"stream_options\":" + COUNTED + ",~}", True, True),
        ('{"stream":true,stream:false,~}', False, None),
        ('{/* "stream":true, */"stream":false,~}', False, None),
        ('{"stream":/**/true,"stream_options":' + COUNTED + ",~}", True, True),
        # A server that ignores a name's case would read these as include_usage.
        (
            '{"stream":true,"stream_options":{"include_usage":true,"Include_Usage":false},~}',
            True,
            True,
        ),
    ],
)
def test_a_body_a_server_could_read_differently_is_refused(
    sent: str, streams: bool, asks: bool | None
) -> None:
    """Each would otherwise be forwarded as sent, because of how the gateway reads it."""

    body = sent.replace("~", REST)
    read = json_net_object(body)
    assert read["stream"] is streams
    assert read.get("stream_options", {}).get("include_usage") is asks

    answer = _forward(body)

    assert (answer.status, answer.body) == (400, STREAM_USAGE_REFUSED)


@pytest.mark.parametrize(
    ("sent", "forwarded"),
    [
        ('{"stream":true,~}', '{"stream_options":{' + FIELD + '},"stream":true,~}'),
        (
            '{"stream":true,"stream_options":' + UNCOUNTED + ",~}",
            '{"stream":true,"stream_options":' + COUNTED + ",~}",
        ),
        ('{"stream":true,"stream_options":' + COUNTED + ",~}", None),
        ('{"stream":false,~}', None),
        ("{~}", None),
        ('{"stream":true,"stream_options":[1],~}', STREAM_USAGE_REFUSED),
        ('{"stream":true,"stream":false,~}', STREAM_USAGE_REFUSED),
        ('{"str\\u0065am":false,~}', STREAM_USAGE_REFUSED),
    ],
)
def test_a_private_servers_calls_are_asked_and_refused_as_openais_are(
    sent: str, forwarded: str | None
) -> None:
    body = sent.replace("~", REST)
    answer = _forward(body, _private_policy(), gateway="plant-edge")

    if forwarded == STREAM_USAGE_REFUSED:
        assert (answer.status, answer.body) == (400, STREAM_USAGE_REFUSED)
        # The refusal is counted under the gateway that made it.
        names = {key: answer.trace[key] for key in ("r", "c", "n", "f")}
        assert names == {"r": "request", "c": "call-1", "n": API, "f": "gateway/plant-edge"}
    else:
        assert answer.allowed
        assert answer.forwarded == (forwarded or sent).replace("~", REST)
    public = _forward(body)
    assert (answer.status, answer.body, answer.forwarded) == (
        public.status, public.body, public.forwarded,
    )


def test_the_policy_never_writes_the_body_back_from_json() -> None:
    policy = _policy(ModelProvider.OPENAI)

    [change] = _body_changes(policy)
    assert [element.tag for element in change] == ["set-body"]
    assert "ToString" not in html.unescape(policy.fragment_xml).split(STREAM_BODY_VARIABLE)[1]
    assert policy.unrecognized_elements == []


def test_the_body_changes_after_every_check_and_before_the_key_is_set() -> None:
    fragment = ET.fromstring(_policy(ModelProvider.OPENAI).fragment_xml)
    steps = list(fragment)
    change_at = next(
        index
        for index, step in enumerate(steps)
        if step.tag == "choose" and step.find("when/set-body") is not None
    )
    limits = [index for index, step in enumerate(steps) if "limit" in step.tag]
    refusals = [
        index for index, step in enumerate(steps) if step.find("when/return-response") is not None
    ]
    key_at = next(
        index
        for index, step in enumerate(steps)
        if step.tag == "set-header" and step.get("exists-action") == "override"
    )
    assert max(limits) < change_at and max(refusals) < change_at < key_at


def test_no_brace_in_a_string_can_be_read_as_a_named_value() -> None:
    fragment = ET.fromstring(_policy(ModelProvider.OPENAI).fragment_xml)
    [worked_out] = [
        step.get("value", "")
        for step in fragment.iter("set-variable")
        if step.get("name") == STREAM_BODY_VARIABLE
    ]
    assert "{{" not in worked_out and "}}" not in worked_out
    assert r"\u007b" in worked_out


def test_the_review_says_what_changes_and_what_callers_will_see() -> None:
    policy = _policy(ModelProvider.OPENAI)

    [facet] = _transformations(policy)
    assert facet.attributes == {"stream_options.include_usage": "true"}
    assert "Everything else is forwarded exactly as the caller sent it." in " ".join(facet.details)
    said = " ".join(detail for item in policy.facets for detail in item.details)
    assert STREAM_USAGE_NOTE in said
    # The reminder that callers must ask for it themselves would be wrong here.
    assert "Ask for usage when you stream" not in said


def test_the_generic_provider_still_forwards_the_body_as_it_was_sent() -> None:
    policy = _policy(ModelProvider.OPENAI_COMPATIBLE)

    assert _body_changes(policy) == [] and _transformations(policy) == []
    assert "include_usage" not in html.unescape(policy.fragment_xml)


def test_a_provider_that_uses_it_needs_its_own_proof() -> None:
    """The compatible provider's run forwarded every body unchanged, so it can't cover this."""

    generic = {proof.key for proof in runtime_proofs("openAiCompatible")}
    for provider in STREAM_USAGE_PROVIDERS:
        assert {proof.key for proof in runtime_proofs(provider)} == {*generic, "streamUsage"}
    assert "streamUsage" not in generic
    assert "streamUsage" not in {proof.key for proof in runtime_proofs("googleVertex")}
    assert publication_blockers("openAiCompatible") == ()
