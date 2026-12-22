"""Asking for token counts on streamed calls, for the providers MOSAIC does it for (ADR 0042).

These read the rendered policy. What its C# does to a body was checked by compiling and running it
offline, and a real gateway still has to show it: that's the ``streamUsage`` proof.
"""

import html
import xml.etree.ElementTree as ET

from mosaic_api.domain import ModelProvider, PolicyFacet
from mosaic_api.integrations.access_policy import render_governed_policy
from mosaic_api.integrations.generative_protocols import (
    STREAM_USAGE_PROVIDERS,
    publication_blockers,
    runtime_proofs,
)
from mosaic_api.integrations.policy import PublicationPolicy
from mosaic_api.integrations.stream_usage import STREAM_USAGE_NOTE, STREAM_USAGE_REFUSED
from test_external_chat_publishing import _publication, _snapshot


def _policy(provider: ModelProvider) -> PublicationPolicy:
    return render_governed_policy(_publication(provider=provider), _snapshot())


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


def test_a_streamed_call_is_asked_for_its_token_counts() -> None:
    policy = _policy(ModelProvider.OPENAI)

    [change] = _body_changes(policy)
    condition, body = change.get("condition") or "", change.findtext("set-body") or ""
    assert [element.tag for element in change] == ["set-body"]
    # Only a stream that doesn't already ask is touched.
    assert "return streamed && !(asked != null" in condition
    assert 'body["stream_options"]["include_usage"] = true;' in body
    # Without stream_options, the caller's own text is kept and never written again from JSON.
    assert 'if (options == null) {' in body
    assert body.index("text.Substring(start + 1)") < body.index("return body.ToString()")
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


def test_a_stream_the_field_cannot_be_added_to_is_refused_not_forwarded() -> None:
    policy = _policy(ModelProvider.OPENAI)
    fragment = ET.fromstring(policy.fragment_xml)

    [refusal] = [
        when
        for when in fragment.findall("choose/when")
        if when.findtext("return-response/set-body") == STREAM_USAGE_REFUSED
    ]
    status = refusal.find("return-response/set-status")
    assert status is not None and status.get("code") == "400"
    condition = refusal.get("condition") or ""
    assert "options.Type != JTokenType.Object" in condition
    assert "catch { return true; }" in condition


def test_no_brace_in_a_string_can_be_read_as_a_named_value() -> None:
    [change] = _body_changes(_policy(ModelProvider.OPENAI))
    assert "{{" not in (change.findtext("set-body") or "")
    assert r"\u007b" in (change.findtext("set-body") or "")


def test_the_review_says_what_changes_and_what_callers_will_see() -> None:
    policy = _policy(ModelProvider.OPENAI)

    [facet] = _transformations(policy)
    assert facet.attributes == {"stream_options.include_usage": "true"}
    assert "The caller's other stream options are kept." in " ".join(facet.details)
    said = " ".join(detail for item in policy.facets for detail in item.details)
    assert STREAM_USAGE_NOTE in said
    # The reminder that callers must ask for it themselves would be wrong here.
    assert "Ask for usage when you stream" not in said


def test_the_generic_provider_still_forwards_the_body_as_it_was_sent() -> None:
    policy = _policy(ModelProvider.OPENAI_COMPATIBLE)

    assert _body_changes(policy) == [] and _transformations(policy) == []
    assert "include_usage" not in html.unescape(policy.fragment_xml)


def test_a_provider_that_uses_it_needs_its_own_proof() -> None:
    """The recorded gateway run forwarded every body unchanged, so it doesn't cover the edit."""

    generic = {proof.key for proof in runtime_proofs("openAiCompatible")}
    for provider in STREAM_USAGE_PROVIDERS:
        assert {proof.key for proof in runtime_proofs(provider)} == {*generic, "streamUsage"}
    assert "streamUsage" not in generic
    assert "streamUsage" not in {proof.key for proof in runtime_proofs("googleVertex")}
    assert publication_blockers("openAiCompatible") == ()
