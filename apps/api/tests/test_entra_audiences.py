"""Entra's own token-exchange audience is never sent to another provider. Nothing calls Entra."""

from dataclasses import replace

import pytest
from mosaic_api.domain import ModelEndpointCreate, VertexConfiguration
from mosaic_api.errors import ValidationError
from mosaic_api.integrations.access_policy import render_governed_policy
from mosaic_api.integrations.entra_audiences import is_entra_token_exchange
from mosaic_api.integrations.generative_protocols import publication_blockers
from test_external_chat_publishing import _snapshot
from test_generative_contracts import vertex_payload
from test_token_exchange import _google, _render
from test_vertex_publishing import VERTEX, _vertex_publication

ENTRAS_OWN = [
    "api://AzureADTokenExchange",
    "api://azureadtokenexchange",
    "api://AzureADTokenExchange/.default",
    "api://AzureADTokenExchangeUSGov",
    "api://AzureADTokenExchangeChina",
]


@pytest.mark.parametrize("audience", ENTRAS_OWN)
def test_an_endpoint_cant_be_registered_with_entras_own_audience(audience: str) -> None:
    payload = vertex_payload()
    payload["vertex"]["entraAudience"] = audience
    with pytest.raises(ValueError, match="own token-exchange audience"):
        ModelEndpointCreate.model_validate(payload)


@pytest.mark.parametrize("audience", ENTRAS_OWN)
def test_a_record_saved_earlier_loads_but_is_never_written_to_a_gateway(audience: str) -> None:
    saved = VertexConfiguration.model_validate(
        {**vertex_payload()["vertex"], "entraAudience": audience}
    )
    assert saved.sign_in() == "refusedAudience"
    reasons = " ".join(publication_blockers("googleVertex", saved.sign_in()))
    assert "own token-exchange audience" in reasons and "register it again" in reasons

    publication = _vertex_publication(
        vertex=VERTEX.model_copy(update={"entra_audience": audience})
    )
    with pytest.raises(ValidationError, match="own token-exchange audience"):
        render_governed_policy(publication, _snapshot())


@pytest.mark.parametrize("provider", ["google", "anthropic", "openai"])
def test_the_policy_refuses_it_for_every_provider(provider: str) -> None:
    exchange = replace(_google(), provider=provider, entra_audience=ENTRAS_OWN[0])
    with pytest.raises(ValidationError, match="own token-exchange audience"):
        _render(exchange)


def test_an_applications_own_audience_is_allowed() -> None:
    for audience in ("api://00000000-1111-2222-3333-444444444444", "api://contoso-anthropic"):
        assert not is_entra_token_exchange(audience)
        _render(replace(_google(), entra_audience=audience))
