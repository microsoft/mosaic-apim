"""What the gateway lets through in a chat request, for a server that ignores case in field names.

Go's JSON reader does, so a second ``Content`` could replace the ``content`` the gateway checked.

Each request goes through three readers that must agree: the guard from the rendered policy, run in
``policy_double`` and as C# with the real JSON.NET (``json_net``), and the offline contract. None of
them is a gateway or a model server.
"""

import json
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest
from json_net import Steps, run_expressions
from mosaic_api.domain import ModelProvider
from mosaic_api.integrations.access_policy import render_governed_policy
from mosaic_api.integrations.chat_policy import CHAT_REQUEST_REFUSED
from mosaic_api.integrations.generative_protocols import CASE_VARIANTS, validate_request
from policy_double import Call, run_policy
from test_external_chat_publishing import MODEL, _publication, _snapshot
from test_generative_contracts import _png

IMAGE = "data:image/png;base64," + _png()
REMOTE = "http://images.example.com/a.png"
TEXT = {"type": "text", "text": "hi"}
REMOTE_PART = {"type": "image_url", "image_url": {"url": REMOTE}}
FUNCTION = {"name": "look", "parameters": {"type": "object"}}


def _message(**fields: Any) -> dict[str, Any]:
    return {"messages": [{"role": "user", **fields}]}


def _part(**fields: Any) -> dict[str, Any]:
    return _message(content=[fields])


def _tool(**fields: Any) -> dict[str, Any]:
    return {**_message(content="hi"), "tools": [{"type": "function", **fields}]}


def _choice(**fields: Any) -> dict[str, Any]:
    return {**_tool(function=FUNCTION), "tool_choice": {"type": "function", **fields}}


# The gateway let each of these through at first.
HIDDEN: dict[str, dict[str, Any]] = {
    "a part's type": _part(**TEXT, Type="image_url", image_url={"url": REMOTE}),
    "a part's type alone": _part(**TEXT, Type="image_url"),
    "a part's image": _part(
        type="image_url", image_url={"url": IMAGE}, Image_URL={"url": REMOTE}
    ),
    "an image's address": _part(type="image_url", image_url={"url": IMAGE, "URL": REMOTE}),
    "an image in a text part": _part(**TEXT, image_url={"url": REMOTE}),
    "a message's content": _message(content="hi", Content=[REMOTE_PART]),
    "a message's only content": _message(CONTENT=[REMOTE_PART]),
    "content that is one object": _message(content=REMOTE_PART),
    "content that is a number": _message(content=42),
    "content that is a fraction": _message(content=0.5),
    "content that is false": _message(content=False),
    "content that is true": _message(content=True),
    "audio": _message(content="hi", Audio={"id": "audio"}),
    "video": _message(content="hi", VIDEO={"url": REMOTE}),
    "input audio": _message(content="hi", Input_Audio={"data": "UklGRg==", "format": "wav"}),
    "a file": _message(content="hi", File={"file_id": "file"}),
    "attachments": _message(content="hi", Attachments=[{"file_id": "file"}]),
    "a letter Go reads as an s": _message(content="hi", **{"attachment\u017f": ["file"]}),
    "a tool's type": _tool(function=FUNCTION, Type="web_search"),
    "a tool's function": _tool(function=FUNCTION, Function={"name": "other"}),
    "a tool choice's type": _choice(function={"name": "look"}, Type="web_search"),
    "a tool choice's function": _choice(function={"name": "look"}, Function={"name": "other"}),
    "a tool choice's name": _choice(function={"name": "look", "Name": "other"}),
    "a tool choice with no function": _choice(),
    # A server can keep an image under this name, and reuse it for another caller's request.
    "a name for a cached image": _part(type="image_url", image_url={"url": IMAGE}, uuid="cat"),
}
# These were refused before, and still are.
OUTSIDE: dict[str, dict[str, Any]] = {
    "a remote image": _message(content=[REMOTE_PART]),
    "audio by its usual name": _message(content="hi", audio={"id": "audio"}),
    "a part with no type": _part(text="hi"),
    "a part that is only text": _message(content=["hi"]),
    "a tool the provider runs": {**_message(content="hi"), "tools": [{"type": "web_search"}]},
    "a choice of a provider's tool": {
        **_message(content="hi"),
        "tool_choice": {"type": "web_search"},
    },
}
CALLS = [
    {"id": "call", "type": "function", "function": {"name": "look", "arguments": "{}"}},
]
# What ordinary clients send. Replayed messages hold every field the server gave, nulls included.
ORDINARY: dict[str, dict[str, Any]] = {
    "text": _message(content="hi", name="Pat"),
    "no content": _message(content=None),
    "no text": _message(content=""),
    # JSON.NET reads each of these as a date and not as text.
    "a time": _message(content="2026-12-22T09:30:00.000Z"),
    "a time with an offset": _message(content="2026-12-22T09:30:00+02:00"),
    "a time in an older form": _message(content="/Date(0)/"),
    "parts": _message(
        content=[
            TEXT,
            {"type": "image_url", "image_url": {"url": IMAGE, "detail": "low"}},
        ]
    ),
    "a part with an unused image": _part(**TEXT, image_url=None),
    "cached parts": _message(
        content=[
            {**TEXT, "prompt_cache_breakpoint": {"mode": "explicit"}},
            {**TEXT, "cache_control": {"type": "ephemeral"}},
        ]
    ),
    "a replayed OpenAI answer": {
        "messages": [
            {"role": "developer", "content": [TEXT]},
            {
                "role": "assistant",
                "content": None,
                "refusal": None,
                "annotations": [],
                "audio": None,
                "function_call": None,
                "tool_calls": CALLS,
                "parsed": None,
            },
            {"role": "tool", "tool_call_id": "call", "content": [TEXT]},
        ]
    },
    "a replayed vLLM answer": _message(
        content="hi",
        refusal=None,
        audio=None,
        function_call=None,
        reasoning="Because.",
        reasoning_content="Because.",
    ),
    "an app's own message fields": _message(content="hi", createdAt="today", messageId=1),
    # A tool's schema is the caller's own, and can hold names that differ only in case.
    "a free schema": _tool(
        function={
            "name": "look",
            "description": "Looks.",
            "strict": None,
            "parameters": {
                "type": "object",
                "properties": {"id": {}, "ID": {}, "type": {}, "Type": {}, "URL": {}},
            },
            "return": {"type": "string"},
        },
        cache_control={"type": "ephemeral"},
    ),
    "a chosen function": _choice(function={"name": "look"}),
    "a choice left to the model": {**_tool(function=FUNCTION), "tool_choice": "auto"},
}


def _body(request: dict[str, Any]) -> str:
    return json.dumps({"model": MODEL, **request})


def _guard(provider: ModelProvider) -> ET.Element:
    """The step that refuses a request outside the contract, as the policy has it."""

    policy = render_governed_policy(_publication(provider=provider), _snapshot())
    [guard] = [
        choose
        for choose in ET.fromstring(policy.fragment_xml).iter("choose")
        if '"input_audio"' in (choose[0].get("condition") or "")
    ]
    return guard


def _status(request: dict[str, Any]) -> int:
    fragment = ET.fromstring(
        render_governed_policy(
            _publication(provider=ModelProvider.OPENAI), _snapshot()
        ).fragment_xml
    )
    steps = ET.Element("fragment")
    # A refusal's trace names the caller's variables.
    steps.extend(
        step
        for step in fragment
        if step.tag == "set-variable" and not step.get("value", "").startswith("@")
    )
    steps.append(_guard(ModelProvider.OPENAI))
    ET.SubElement(ET.SubElement(steps, "trace"), "message").text = "mosaic-attribution"
    answer = run_policy(steps, Call(body=_body(request)))
    assert answer.allowed or CHAT_REQUEST_REFUSED in answer.body
    return answer.status


@pytest.mark.parametrize("name", [*HIDDEN, *OUTSIDE])
def test_a_request_a_server_could_read_differently_is_refused(name: str) -> None:
    request = {**HIDDEN, **OUTSIDE}[name]

    assert _status(request) == 400
    with pytest.raises(ValueError):
        validate_request("openAiChat", MODEL, json.loads(_body(request)))


@pytest.mark.parametrize("name", ORDINARY)
def test_an_ordinary_clients_request_goes_through(name: str) -> None:
    body = json.loads(_body(ORDINARY[name]))

    assert _status(ORDINARY[name]) == 200
    assert validate_request("openAiChat", MODEL, body) is body


def test_json_net_refuses_the_same_requests(tmp_path: Path) -> None:
    refused = {**HIDDEN, **OUTSIDE}
    condition = _guard(ModelProvider.OPENAI)[0].get("condition") or ""
    requests = {**refused, **ORDINARY}

    given = run_expressions(
        tmp_path,
        [Steps(_body(request), [("refused", condition)]) for request in requests.values()],
    )

    assert dict(zip(requests, (values == ["true"] for values in given), strict=True)) == {
        name: name in refused for name in requests
    }


def test_every_openai_compatible_provider_has_the_same_guard() -> None:
    conditions = {
        _guard(provider)[0].get("condition")
        for provider in (ModelProvider.OPENAI, ModelProvider.OPENAI_COMPATIBLE)
    }
    assert len(conditions) == 1


def test_no_other_letter_is_another_case_of_an_ascii_one() -> None:
    folded = {
        letter: plain
        for letter in map(chr, range(128, 0x110000))
        if len(plain := letter.casefold()) == 1 and plain.isascii()
    }
    assert folded == CASE_VARIANTS
