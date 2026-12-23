"""Requests for the standalone Bedrock Messages route, and what the gateway must do with each.

The offline tests (``test_bedrock_cache_evidence.py``) and the gateway proof
(``verify_bedrock_request.py``) send the same ones, so what a real gateway is asked to show is what
the tests expect. All of them are fictional. They suit Claude Sonnet 5, on ``us-east-1``.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field

MESSAGE = '"messages":[{"role":"user","content":"Hello"}]'
MODEL = '"model":"anthropic.claude-sonnet-5",'
START = f'{{{MODEL}"max_tokens":16,'


@dataclass(frozen=True)
class Request:
    """A body as a caller wrote it, and what the gateway must do with it.

    ``may_cache`` says whether the call could read or write the prompt cache. ``answer`` is the
    status a refused one gets, or for :data:`COMPARED` the one that is assumed.
    """

    body: str
    may_cache: bool = False
    answer: int = 400
    headers: Mapping[str, str] = field(default_factory=dict)


def _with(fields: str, **options: bool) -> Request:
    return Request(f"{START}{fields},{MESSAGE}}}", **options)


def _content(text: str, **options: bool) -> Request:
    """``text`` is JSON as it's written, so an escape in it stays one."""

    return Request(
        f'{START}"messages":[{{"role":"user","content":[{{"type":"text","text":{text}}}]}}]}}',
        **options,
    )


def _limited(max_tokens: str) -> Request:
    return Request(f'{{{MODEL}"max_tokens":{max_tokens},{MESSAGE}}}')


def _headers(**headers: str) -> Request:
    return Request(
        f"{START}{MESSAGE}}}",
        headers={name.replace("_", "-"): value for name, value in headers.items()},
    )


_SCHEMA = '"input_schema":{"type":"object"}'
_MARK = '"cache_control":{"type":"ephemeral"}'
_CLIENT_TOOLS = (
    "computer_toolset_20260801",
    "browser_toolset_20260801",
    "bash_20250124",
    "text_editor_20250728",
    "memory_20250818",
)

# Requests the gateway lets through.
ACCEPTED: dict[str, Request] = {
    # None of these asks for caching.
    "ordinary": Request(f"{START}{MESSAGE}}}"),
    "streamed": _with('"stream":true'),
    "not streamed": _with('"stream":false'),
    "the largest answer": _limited("128000"),
    "the documented version": _headers(anthropic_version="2023-06-01"),
    "adaptive thinking": _with('"thinking":{"type":"adaptive"}'),
    "thinking off": _with('"thinking":{"type":"disabled"}'),
    "a custom tool": _with(f'"tools":[{{"name":"look","type":"custom",{_SCHEMA}}}]'),
    "a tool with no type": _with(f'"tools":[{{"name":"look",{_SCHEMA}}}]'),
    "client tools": _with(
        '"tools":[' + ",".join(f'{{"type":"{name}"}}' for name in _CLIENT_TOOLS) + "]"
    ),
    "unusual spacing": Request(f'  {{ {MODEL}\r\n\t"max_tokens" : 5 , {MESSAGE} }} \n'),
    "a word about caches": _content('"Clear the cache control panel, or a cache-control"'),
    # What .NET and Python write for a backtick, a quote, a bracket and an accent.
    "escapes that aren't letters": _content(r'"\u0060a\u0060 \u0022x\u0022 \u003cb\u003e \u00e9"'),
    "an escape for an emoji": _content(r'"\ud83d\ude00"'),
    # These ask for it, each in a place AWS or Anthropic documents.
    "cached at the top": _with(_MARK, may_cache=True),
    "a cached message": Request(
        f'{START}"messages":[{{"role":"user","content":'
        f'[{{"type":"text","text":"Hi",{_MARK}}}]}}]}}',
        may_cache=True,
    ),
    "a cached system prompt": _with(
        f'"system":[{{"type":"text","text":"Be brief",{_MARK}}}]', may_cache=True
    ),
    "a cached tool": _with(f'"tools":[{{"name":"look",{_SCHEMA},{_MARK}}}]', may_cache=True),
    "cached for an hour": _with(
        '"cache_control":{"type":"ephemeral","ttl":"1h"}', may_cache=True
    ),
    "cached and streamed": _with(f'"stream":true,{_MARK}', may_cache=True),
    # The name written another way, which a JSON reader takes for the same name.
    "an escaped underscore": _with(
        r'"cache\u005fcontrol":{"type":"ephemeral"}', may_cache=True
    ),
    "an escape in capitals": _with(
        r'"cache\u005Fcontrol":{"type":"ephemeral"}', may_cache=True
    ),
    "an escaped letter": _with(r'"\u0063ache_control":{"type":"ephemeral"}', may_cache=True),
    "an escaped last letter": _with(r'"cache_contro\u006c":{"type":"ephemeral"}', may_cache=True),
    "twice, first without": _with(f'"cache_control":null,{_MARK}', may_cache=True),
    "twice, last without": _with(f'{_MARK},"cache_control":null', may_cache=True),
    # These probably don't, but the gateway can't be sure, so it says they may.
    "the name in capitals": _with('"CACHE_CONTROL":{"type":"ephemeral"}', may_cache=True),
    "a question about it": _content('"What does cache_control do?"', may_cache=True),
    "an escaped letter in a message": _content(r'"\u0041BC"', may_cache=True),
}

# Requests the gateway answers itself, before the model is called.
REFUSED: dict[str, Request] = {
    "another version": _headers(anthropic_version="2026-10-21"),
    "a beta": _headers(anthropic_beta="files-api-2025-04-14"),
    "a beta in the body": _with('"anthropic_beta":["x"]'),
    "a version in the body": _with('"anthropic_version":"bedrock-2023-05-31"'),
    "no limit": Request(f"{{{MODEL}{MESSAGE}}}"),
    "a limit of zero": _limited("0"),
    "a negative limit": _limited("-1"),
    "one token too many": _limited("128001"),
    "a limit that isn't whole": _limited("1.5"),
    "a limit in quotes": _limited('"5"'),
    "an empty limit": _limited("null"),
    "stream in quotes": _with('"stream":"true"'),
    "an empty stream": _with('"stream":null'),
    "another kind of thinking": _with('"thinking":{"type":"enabled"}'),
    "a thinking budget": _with('"thinking":{"type":"adaptive","budget_tokens":1024}'),
    "thinking that isn't an object": _with('"thinking":"adaptive"'),
    "a service tier": _with('"service_tier":"default"'),
    "no messages": Request(f'{{{MODEL}"max_tokens":5}}'),
    "an empty list of messages": Request(f'{START}"messages":[]}}'),
    "messages that aren't a list": Request(f'{START}"messages":{{}}}}'),
    "tools that aren't a list": _with('"tools":{}'),
    "a tool that isn't an object": _with('"tools":["look"]'),
    "a tool with no schema": _with('"tools":[{"name":"look"}]'),
    "a tool the provider runs": _with(
        '"tools":[{"type":"web_search_20250305","name":"web_search"}]'
    ),
    "a refused request that caches": _with(f'"service_tier":"default",{_MARK}'),
    # The gateway reads the model before anything else, and can't in these.
    "a list": Request("[]", answer=403),
    "not JSON": Request("hello", answer=403),
    "cut short": Request(f"{START}{MESSAGE}", answer=403),
}

# What the gateway does with these depends on how API Management reads a body, which isn't
# documented. The check used to read it with ``Body.As<JObject>()``. It now reads the text and
# parses that, so a gateway has to answer each of them as it did before.
#
# ``answer`` is what the offline runners assume it is: that ``Body.As<JObject>()`` reads a body
# just as ``JObject.Parse`` reads its text. That refuses anything but white space after the object,
# a byte-order mark, and an empty body, and accepts comments, single quotes and repeated names. A
# 403 is the model check's, which reads the body first. The proof says where a gateway differs.
COMPARED: dict[str, Request] = {
    "nothing": Request("", answer=403),
    "text after the request": Request(f"{START}{MESSAGE}}} and more", answer=403),
    "two requests": Request(f"{START}{MESSAGE}}}{START}{MESSAGE}}}", answer=403),
    "a line after the request": Request(f"{START}{MESSAGE}}}\n\n", answer=200),
    "a byte-order mark": Request(f"\ufeff{START}{MESSAGE}}}", answer=403),
    "a comment": Request(f"{START}/* cache */{MESSAGE}}}", answer=200),
    "single quotes": Request(f"{START}'stream':true,{MESSAGE}}}", answer=200),
    "a limit given twice": Request(
        f'{{{MODEL}"max_tokens":0,"max_tokens":5,{MESSAGE}}}', answer=200
    ),
    "a limit written as 1e3": _limited("1e3"),
    "an enormous limit": _limited("9" * 40),
    "accents and an emoji": Request(
        f'{START}"messages":[{{"role":"user","content":"caf\u00e9 \U0001f600"}}]}}', answer=200
    ),
    "a message that is only a time": Request(
        f'{START}"messages":[{{"role":"user","content":"2026-12-22T10:00:00.000Z"}}]}}',
        answer=200,
    ),
}


def body_of_size(size: int, *, may_cache: bool = False) -> Request:
    """A request with an image of about ``size`` bytes. What asks for caching comes after it."""

    image = {
        "type": "image",
        "source": {"type": "base64", "media_type": "image/png", "data": "A" * size},
    }
    if may_cache:
        image["cache_control"] = {"type": "ephemeral"}
    body = {
        "model": "anthropic.claude-sonnet-5",
        "max_tokens": 5,
        "messages": [{"role": "user", "content": [image]}],
    }
    return Request(json.dumps(body, separators=(",", ":")), may_cache=may_cache)
