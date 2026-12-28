"""The headers MOSAIC's policies set and remove, against what API Management lets them change."""

import pytest
import test_mcp_access_policy as servers
import test_pool_policy_governed as pools
from apim_double import removed_header_error
from mosaic_api.domain import ApiShape, ModelProvider
from mosaic_api.integrations.access_policy import render_governed_policy
from mosaic_api.integrations.bedrock_govcloud import GOVCLOUD_SONNET_5_5, SONNET_5
from test_access_policy import _anthropic, _publication, _snapshot, _unmetered
from test_external_chat_publishing import _publication as _chat
from test_external_chat_publishing import _snapshot as _chat_snapshot
from test_government_key_refusals import _government_snapshot
from test_vertex_publishing import _vertex_publication

KEY = "fictional-key"


def _bedrock(model: str, **overrides: object):  # type: ignore[no-untyped-def]
    return _anthropic(
        provider=ModelProvider.AWS_BEDROCK,
        deployment_name=model,
        backend_key_name=KEY,
        **overrides,
    )


def _government(model: str):  # type: ignore[no-untyped-def]
    publication = _bedrock(model, azure_cloud="government")
    return render_governed_policy(publication, _government_snapshot(publication))


POLICIES = {
    "Bedrock": lambda: render_governed_policy(_bedrock(SONNET_5.model), _snapshot()),
    "Bedrock from Azure Government": lambda: _government(SONNET_5.model),
    "Bedrock in AWS GovCloud": lambda: _government(GOVCLOUD_SONNET_5_5.model),
    "Claude on Foundry": lambda: render_governed_policy(_anthropic(), _unmetered()),
    "Anthropic API": lambda: render_governed_policy(
        _anthropic(provider=ModelProvider.ANTHROPIC, backend_key_name=KEY), _unmetered()
    ),
    "Azure OpenAI": lambda: render_governed_policy(_publication(), _snapshot()),
    "OpenAI API": lambda: render_governed_policy(
        _chat(provider=ModelProvider.OPENAI), _chat_snapshot()
    ),
    "Vertex AI": lambda: render_governed_policy(_vertex_publication(), _chat_snapshot()),
    "pool": lambda: pools._render(pools._snapshot(pools._grant(1))),
    "Claude pool": lambda: pools._render(
        pools._snapshot(pools._grant(1)), shape=ApiShape.ANTHROPIC_MESSAGES
    ),
    "MCP server": lambda: servers._render(snapshot=servers._snapshot()),
}


@pytest.mark.parametrize("kind", POLICIES)
def test_no_policy_changes_a_header_the_gateway_keeps(kind: str) -> None:
    """A gateway refused the standalone Bedrock policy on 24 December 2026, for deleting Host."""

    rendered = POLICIES[kind]()

    assert removed_header_error(rendered.fragment_xml) is None
    assert removed_header_error(rendered.api_policy_xml) is None
