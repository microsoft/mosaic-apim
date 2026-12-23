"""The policy that signs the gateway in to another cloud. Structure only: no exchange runs here."""

import hashlib
import json
import xml.etree.ElementTree as ET
from dataclasses import replace
from pathlib import Path
from urllib.parse import parse_qs

import pytest
from apim_double import policy_expression_error
from json_net import Steps, run_expressions
from mosaic_api.domain import VertexConfiguration
from mosaic_api.integrations.token_exchange import (
    CACHE_KEY_PREFIX,
    ExchangeStep,
    TokenExchange,
    append_token_exchange,
    json_body,
)
from mosaic_api.integrations.vertex_policy import google_token_exchange

ENTRA = "api://00000000-1111-2222-3333-444444444444"
ACCOUNT = "runtime@fictional-project.iam.gserviceaccount.com"
AUDIENCE = (
    "//iam.googleapis.com/projects/123456789/locations/global/"
    "workloadIdentityPools/fictional/providers/azure"
)


GOOGLE_POLICY_SHA256 = "c7e733f91acf9befcbe32bb388b0c584652077eff13b718ade2688872381eb91"


def _google(**overrides: str) -> TokenExchange:
    return google_token_exchange(
        VertexConfiguration.model_validate(
            {
                "project_id": "fictional-project",
                "auth_mode": "workloadIdentityFederation",
                "service_account": ACCOUNT,
                "workload_identity_audience": AUDIENCE,
                "entra_audience": ENTRA,
                **overrides,
            }
        )
    )


def _inbound() -> ET.Element:
    inbound = ET.Element("inbound")
    ET.SubElement(inbound, "base")
    ET.SubElement(inbound, "include-fragment", {"fragment-id": "fictional"})
    return inbound


def _render(exchange: TokenExchange) -> ET.Element:
    inbound = _inbound()
    append_token_exchange(inbound, exchange)
    assert policy_expression_error(ET.tostring(inbound, encoding="unicode")) is None
    return inbound


def test_an_exchange_goes_only_after_the_fragment_that_authorizes_the_call() -> None:
    """API Management doesn't support ``cache-lookup-value`` inside a policy fragment."""

    fragment, too_early = ET.Element("fragment"), ET.Element("inbound")
    ET.SubElement(fragment, "include-fragment")
    for parent in (fragment, too_early):
        with pytest.raises(ValueError, match="API policy's inbound section"):
            append_token_exchange(parent, _google())
    inbound = _render(_google())
    assert [element.tag for element in inbound] == [
        "base",
        "include-fragment",
        "cache-lookup-value",
        "choose",
        "set-header",
    ]
    # Each cache policy is allowed once in a section.
    with pytest.raises(ValueError, match="only one token exchange"):
        append_token_exchange(inbound, _google())


def test_google_takes_two_fixed_calls_and_stores_nothing_outside_the_gateway() -> None:
    lookup, choose, header = list(_render(_google()))[2:]
    miss = choose.find("when")
    assert miss is not None
    assert [element.tag for element in miss] == [
        "authentication-managed-identity",
        "choose",
        "send-request",
        "set-variable",
        "choose",
        "send-request",
        "set-variable",
        "choose",
        "cache-store-value",
    ]
    identity, store = miss[0], miss[-1]
    assert identity.get("resource") == ENTRA
    # A token written to a variable is never sent to the model as it is.
    assert identity.get("output-token-variable-name") == "mosaic-exchange-subject"
    assert lookup.get("caching-type") == store.get("caching-type") == "internal"
    assert lookup.get("key") == store.get("key")
    assert str(lookup.get("key")).startswith(CACHE_KEY_PREFIX)
    assert store.get("duration") == "3300"

    first, second = miss.findall("send-request")
    assert [call.findtext("set-url") for call in (first, second)] == [
        "https://sts.googleapis.com/v1/token",
        f"https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/{ACCOUNT}"
        ":generateAccessToken",
    ]
    assert first.find("set-header[@name='Authorization']") is None
    fixed = json.loads((first.findtext("set-body") or "").split("(", 1)[1].split(" + ")[0])
    form = parse_qs(fixed, keep_blank_values=True)
    assert form["audience"] == [AUDIENCE] and form["subject_token"] == [""]
    assert form["grant_type"] == ["urn:ietf:params:oauth:grant-type:token-exchange"]
    assert "UrlEncode" in (first.findtext("set-body") or "")
    assert json.loads(second.findtext("set-body") or "")["lifetime"] == "3600s"
    assert "Bearer" in (second.findtext("set-header[@name='Authorization']/value") or "")

    assert header.attrib == {"name": "Authorization", "exists-action": "override"}


def test_every_step_that_gives_no_token_ends_the_call_and_says_only_which_step() -> None:
    stops = _render(_google()).findall("choose/when/choose/when")
    assert len(stops) == 3
    for number, stop in enumerate(stops):
        assert [element.tag for element in stop] == ["trace", "return-response"]
        assert stop.findtext("trace/message") == f"mosaic-exchange v=1 p=google step={number}"
        status = stop.find("return-response/set-status")
        assert status is not None and status.get("code") == "502"
        body = stop.findtext("return-response/set-body") or ""
        # A fixed sentence: nothing the provider answered, and no expression that could hold it.
        assert "@" not in body and "context" not in body
        assert "couldn't sign in" in json.loads(body)["error"]["message"]


def test_endpoints_share_a_cached_token_only_when_they_would_get_the_same_one() -> None:
    base = _google().cache_key
    assert _google().cache_key == base
    assert _google(service_account="other@fictional-project.iam.gserviceaccount.com").cache_key != (
        base
    )
    assert _google(entra_audience="api://another").cache_key != base
    # The project isn't part of signing in.
    assert _google(project_id="another-project").cache_key == base


def test_googles_policy_is_byte_for_byte_what_it_was_before_replies_could_set_a_lifetime() -> None:
    """Its digest on ``development`` at 5b2d21d6, before ``lifetime_field`` existed."""

    rendered = ET.tostring(_render(_google()), encoding="unicode")
    assert hashlib.sha256(rendered.encode()).hexdigest() == GOOGLE_POLICY_SHA256


def _one_call(**overrides: object) -> TokenExchange:
    exchange = TokenExchange(
        provider="example",
        entra_audience=ENTRA,
        steps=(
            ExchangeStep(
                url="https://api.example.com/v1/oauth/token",
                content_type="application/json",
                body=json_body(
                    {"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer"},
                    token_field="assertion",
                ),
                token_field="access_token",
            ),
        ),
        lifetime_seconds=600,
        failure_body='{"error":"sign-in failed"}',
    )
    return replace(exchange, **overrides)  # type: ignore[arg-type]


def test_a_one_call_json_provider_needs_no_new_code() -> None:
    """The form Anthropic documents, to show the module isn't Google's alone."""

    miss = _render(_one_call()).find("choose/when")
    assert miss is not None
    [call] = miss.findall("send-request")
    assert 'new JProperty("assertion", context.Variables' in (call.findtext("set-body") or "")
    assert miss[-1].get("duration") == "300"


# What a reply says about how long its token lasts, and how long the gateway then keeps it.
LIFETIMES: list[tuple[str, int]] = [
    ('"expires_in":60', 30),
    ('"expires_in":61', 30),
    ('"expires_in":599', 299),
    ('"expires_in":600', 300),
    ('"expires_in":3600', 3_300),
    ('"expires_in":86400', 86_100),
    # Never longer than the provider's longest, whatever the reply says.
    ('"expires_in":31536000', 86_100),
    # Nothing usable: kept briefly rather than not at all, or for a guessed time.
    ('"scope":"none"', 30),
    ('"expires_in":null', 30),
    ('"expires_in":"3600"', 30),
    ('"expires_in":3600.5', 30),
    ('"expires_in":{}', 30),
    ('"expires_in":0', 30),
    ('"expires_in":-3600', 30),
    # Cut to 32 bits without a floor, this one would be kept for a very long time.
    ('"expires_in":-9223372034707292161', 30),
    ('"expires_in":99999999999999999999999', 30),
]


def test_a_token_is_kept_for_less_time_than_its_reply_says_it_lasts(tmp_path: Path) -> None:
    exchange = _one_call(lifetime_field="expires_in", lifetime_seconds=86_400)
    miss = _render(exchange).find("choose/when")
    assert miss is not None
    # Read first, and kept, because the step after it uses the reply up.
    assert [element.tag for element in miss][2:6] == [
        "send-request", "set-variable", "set-variable", "choose",
    ]
    keep, token = miss.findall("set-variable")
    reply = str(miss.find("send-request").get("response-variable-name"))  # type: ignore[union-attr]
    steps = [
        (str(keep.get("name")), str(keep.get("value"))),
        (str(token.get("name")), str(token.get("value"))),
        ("duration", str(miss[-1].get("duration"))),
    ]
    given = run_expressions(
        tmp_path,
        [
            Steps("{}", steps, replies={reply: (200, f'{{"access_token":"fictional",{said}}}')})
            for said, _ in LIFETIMES
        ]
        + [Steps("{}", steps, replies={reply: (401, '{"error":"invalid_grant"}')})],
    )
    assert given == [
        *([str(kept), "fictional", str(kept)] for _, kept in LIFETIMES),
        # A refusal has no token, so the call ends before anything is kept.
        ["30", "", "30"],
    ]


@pytest.mark.parametrize(
    "change",
    [
        {"lifetime_field": 'expires_in"] ?? 1 //'},
        {"lifetime_field": ""},
        {"entra_audience": "https://management.azure.com"},
        {"entra_audience": 'api://x" /><send-request />'},
        {"entra_audience": "api://@(context.Request.Headers)"},
        {"steps": ()},
        {"lifetime_seconds": 300},
    ],
)
def test_a_configuration_that_is_not_fixed_text_is_never_written(change: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        _render(replace(_google(), **change))  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "url",
    [
        "http://sts.googleapis.com/v1/token",
        "https://user@sts.googleapis.com/v1/token",
        "https://sts.googleapis.com:8443/v1/token",
        "https://sts.googleapis.com/v1/token?key=secret",
        "https://{{named-value}}/token",
    ],
)
def test_an_exchange_calls_only_plain_https_addresses(url: str) -> None:
    exchange = _google()
    with pytest.raises(ValueError, match="fixed HTTPS"):
        _render(replace(exchange, steps=(replace(exchange.steps[0], url=url),)))
