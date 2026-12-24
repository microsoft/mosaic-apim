"""Which standalone Bedrock calls could have used prompt caching, as the gateway records it.

Every request here goes through the policy MOSAIC writes twice: in ``policy_double``, and as C# with
the real JSON.NET (``json_net``). Neither is a gateway. ``scripts/verify_bedrock_request.py`` sends
the same requests, from ``scripts/bedrock_requests.py``, to a real one.
"""

import importlib
import re
import sys
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import test_pool_policy_governed as pools
from apim_double import policy_expression_error
from json_net import Steps, run_expressions
from mosaic_api.domain import ApiShape, ModelProvider, Publication
from mosaic_api.integrations import access_policy
from mosaic_api.integrations.access_policy import render_governed_policy
from mosaic_api.integrations.bedrock_govcloud import (
    GOVCLOUD_SONNET_5_5,
    SONNET_5,
    StandaloneContract,
)
from mosaic_api.integrations.bedrock_request import (
    MAY_CACHE,
    NEVER_CACHES,
    REQUEST_REFUSED,
    REQUEST_VARIABLE,
)
from mosaic_api.integrations.body_fields import CLEAR, REFUSE, SCAN_VARIABLE
from mosaic_api.integrations.policy import PublicationPolicy
from policy_double import Answer, Call, run_policy
from test_access_policy import _anthropic, _snapshot, _unmetered
from test_government_key_refusals import _government_snapshot

# The pytest console entry point doesn't put the repository root on sys.path.
sys.path.append(str(Path(__file__).parents[3]))
cases = importlib.import_module("scripts.bedrock_requests")
ACCEPTED: dict[str, Any] = cases.ACCEPTED
REFUSED: dict[str, Any] = cases.REFUSED
COMPARED: dict[str, Any] = cases.COMPARED

SNAPSHOT = Path(__file__).parent / "policy_snapshots" / "bedrock-government-request-check.txt"
EVERY = {**ACCEPTED, **REFUSED}


def _publication(contract: StandaloneContract, cloud: str = "commercial") -> Publication:
    return _anthropic(
        azure_cloud=cloud,
        provider=ModelProvider.AWS_BEDROCK,
        deployment_name=contract.model,
        backend_key_name="fictional-bedrock-key",
    )


def _commercial() -> PublicationPolicy:
    return render_governed_policy(_publication(SONNET_5), _snapshot())


def _government(contract: StandaloneContract = SONNET_5) -> PublicationPolicy:
    """A Government gateway can publish either contract, so both forms can be given one model."""

    publication = _publication(contract, "government")
    return render_governed_policy(publication, _government_snapshot(publication))


def _send(policy: PublicationPolicy, request: Any) -> Answer:
    """One call with the grant's key, through the whole fragment."""

    fragment = ET.fromstring(policy.fragment_xml)
    key = re.search(r"mosaic-grant-\w+", policy.fragment_xml)
    assert key is not None
    return run_policy(
        fragment,
        Call(
            subscription=key.group(),
            headers=request.headers,
            operation="messages",
            body=request.body,
        ),
    )


def _merged_check(policy: PublicationPolicy) -> str:
    [step] = ET.fromstring(policy.fragment_xml).findall(
        f"set-variable[@name='{REQUEST_VARIABLE}']"
    )
    return step.attrib["value"]


def _government_check(policy: PublicationPolicy) -> str:
    [condition] = [
        when.attrib["condition"]
        for when in ET.fromstring(policy.fragment_xml).iter("when")
        if 'body["max_tokens"]' in when.attrib["condition"]
    ]
    return condition


# -- what is recorded -----------------------------------------------------------------------------


@pytest.mark.parametrize("name", ACCEPTED)
def test_a_call_records_whether_it_could_have_used_the_cache(name: str) -> None:
    request = ACCEPTED[name]
    answer = _send(_commercial(), request)

    assert answer.allowed, answer.body
    assert answer.trace["p"] == (MAY_CACHE if request.may_cache else NEVER_CACHES)
    # AWS gets the caller's body, character for character.
    assert answer.forwarded == request.body


def test_the_record_can_only_be_one_of_two_words() -> None:
    """Nothing a caller wrote can reach the log this way."""

    recorded = {_send(_commercial(), request).trace["p"] for request in ACCEPTED.values()}
    assert recorded == {NEVER_CACHES, MAY_CACHE} == {"0", "1"}
    returned = set(re.findall(r'"([^"]*)"(?=;| :)', _merged_check(_commercial())))
    assert returned == {REQUEST_REFUSED, NEVER_CACHES, MAY_CACHE}


def test_a_search_that_fails_says_the_call_may_have_cached_and_lets_it_through() -> None:
    policy = _commercial()
    broken = policy.fragment_xml.replace("text.IndexOf(", "text.NoSuchMethod(")
    assert broken != policy.fragment_xml

    answer = _send(replace(policy, fragment_xml=broken), ACCEPTED["ordinary"])
    assert (answer.status, answer.trace["p"]) == (200, MAY_CACHE)


def test_the_two_offline_runners_agree_on_every_request(tmp_path: Path) -> None:
    """The real JSON.NET gives each request the answer that the policy double does.

    The check for repeated names runs first, as it does in the policy.
    """

    [first] = ET.fromstring(_commercial().fragment_xml).findall(
        f"set-variable[@name='{SCAN_VARIABLE}']"
    )
    steps = (
        (SCAN_VARIABLE, first.attrib["value"]),
        ("merged", _merged_check(_commercial())),
        ("government", _government_check(_government())),
    )
    requests = {**EVERY, **COMPARED}
    results = run_expressions(
        tmp_path,
        [Steps(request.body, steps, headers=request.headers) for request in requests.values()],
    )

    apart = set()
    for (name, request), (scanned, merged, government) in zip(
        requests.items(), results, strict=True
    ):
        lets_through = name in ACCEPTED or request.answer == 200
        assert (scanned == CLEAR and merged != REQUEST_REFUSED) is lets_through, name
        assert (scanned == CLEAR and government == "false") is lets_through, name
        if name in ACCEPTED:
            assert merged == (MAY_CACHE if request.may_cache else NEVER_CACHES), name
        if (merged == REQUEST_REFUSED) != (government == "true"):
            apart.add(name)
            # So the two forms can differ alone without any call being answered another way.
            assert scanned == REFUSE, name
    # What a gateway showed on 24 December 2026, when the check for repeated names wasn't there yet.
    assert apart == {"text after the request", "two requests"}


# -- what is refused ------------------------------------------------------------------------------


@pytest.mark.parametrize("name", EVERY)
def test_the_two_forms_refuse_and_accept_the_same_requests(name: str) -> None:
    answers = [_send(policy, EVERY[name]) for policy in (_commercial(), _government())]

    expected = REFUSED[name].answer if name in REFUSED else 200
    assert [answer.status for answer in answers] == [expected] * 2
    if name in REFUSED:
        assert answers[0].body == answers[1].body
        assert answers[0].trace == answers[1].trace
        assert answers[0].trace["r"] == ("request" if expected == 400 else "model")


@pytest.mark.parametrize("name", COMPARED)
def test_the_two_forms_answer_odd_bodies_alike(name: str) -> None:
    """How API Management reads these isn't documented. The doubles read them as a gateway did."""

    old, new = (_send(policy, COMPARED[name]) for policy in (_government(), _commercial()))
    assert (old.status, old.body) == (new.status, new.body)
    assert new.status == COMPARED[name].answer


def test_both_forms_take_their_rules_from_one_list() -> None:
    """Every rule in one form is in the other, word for word but for how it says no."""

    def rules(expression: str) -> str:
        return expression.replace(f'return "{REQUEST_REFUSED}";', "return true;")

    merged, government = rules(_merged_check(_commercial())), _government_check(_government())
    before, rest = government.split("var body = context.Request.Body.As<JObject>")
    after = rest.split("\n", 1)[1].split("return false;")[0]
    assert merged.startswith(before)
    assert after in merged


def test_the_review_says_what_is_recorded() -> None:
    """An administrator can read in the review everything the policy records."""

    def recorded(policy: PublicationPolicy) -> list[str]:
        [trace] = [facet for facet in policy.facets if "MOSAIC grant" in facet.summary]
        return [detail for detail in trace.details if "prompt caching" in detail]

    assert recorded(_commercial()) == [
        "Records 0 for a call that can't have used prompt caching, and 1 for one that may have. "
        "Nothing the caller wrote is recorded with it."
    ]
    assert recorded(_government()) == []


# -- what stays as it was -------------------------------------------------------------------------


@pytest.mark.parametrize("contract", [SONNET_5, GOVCLOUD_SONNET_5_5], ids=lambda item: item.model)
def test_the_government_check_is_byte_for_byte_what_it_was(contract: StandaloneContract) -> None:
    """No Government gateway is available to prove a changed policy on, so it must not change."""

    was = SNAPSHOT.read_text(encoding="utf-8").replace("\r\n", "\n")
    assert _government_check(_government(contract)) == was.replace(
        "THE_OTHER_THINKING_TYPE", contract.thinking[1]
    )
    policy = _government(contract)
    assert REQUEST_VARIABLE not in policy.fragment_xml
    assert '" p="' not in policy.fragment_xml


UNTOUCHED: dict[str, Callable[[], PublicationPolicy]] = {
    "government, its own model": lambda: _government(GOVCLOUD_SONNET_5_5),
    "government, the commercial model": _government,
    "Claude on Foundry": lambda: render_governed_policy(_anthropic(), _unmetered()),
    "the Anthropic API": lambda: render_governed_policy(
        _anthropic(provider=ModelProvider.ANTHROPIC, backend_key_name="fictional-key"),
        _unmetered(),
    ),
    "a pool": lambda: pools._render(pools._snapshot(pools._grant(1))),
    "a pool of Claude models": lambda: pools._render(
        pools._snapshot(pools._grant(1)), shape=ApiShape.ANTHROPIC_MESSAGES
    ),
}


@pytest.mark.parametrize("route", UNTOUCHED)
def test_no_other_route_changes(route: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """With the new check taken away, each is written exactly the same, so none uses it."""

    written = UNTOUCHED[route]()

    def unused(*_: object, **__: object) -> str:
        raise AssertionError("This route has the new check.")

    monkeypatch.setattr(access_policy, "checked_request", unused)
    monkeypatch.setattr(access_policy, "CACHE_KEY", None)
    without = UNTOUCHED[route]()
    assert (without.fragment_xml, without.api_policy_xml) == (
        written.fragment_xml, written.api_policy_xml
    )
    with pytest.raises(AssertionError, match="has the new check"):
        _commercial()


def test_the_answer_is_never_read_and_the_call_is_forwarded_once_unbuffered() -> None:
    policy = _commercial()
    fragment, api = ET.fromstring(policy.fragment_xml), ET.fromstring(policy.api_policy_xml)

    assert "Response.Body" not in policy.fragment_xml + policy.api_policy_xml
    [forward] = api.findall("backend/*")
    assert (forward.tag, forward.attrib) == (
        "forward-request", {"buffer-response": "false", "follow-redirects": "false"}
    )
    assert not list(fragment.iter("send-request")) and not list(api.iter("send-request"))
    assert not fragment.findall("set-body")


# -- what it costs --------------------------------------------------------------------------------


def test_the_check_reads_the_body_once_and_never_character_by_character() -> None:
    check = _merged_check(_commercial())

    assert check.count("context.Request.Body") == 1
    assert "for (" not in check and "while (" not in check
    # The only loop is over the caller's tools, as before.
    assert check.count("foreach (") == 1
    assert policy_expression_error(_commercial().fragment_xml) is None


def test_a_large_body_is_searched_to_its_end(tmp_path: Path) -> None:
    size = 10 * 1024 * 1024
    bodies = [cases.body_of_size(size, may_cache=asks).body for asks in (False, True)]
    assert all(len(body) >= size for body in bodies)
    steps = [("check", _merged_check(_commercial()))]
    found = run_expressions(tmp_path, [Steps(body, steps) for body in bodies])
    assert found == [[NEVER_CACHES], [MAY_CACHE]]
