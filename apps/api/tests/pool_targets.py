"""Pool targets for tests that render a pool's policy without the pool service.

The gateway signs in to an Azure endpoint with its own identity, so those targets say which
endpoint they are. Anyone else's take a key.
"""

from typing import Any

from mosaic_api.domain import ModelProvider
from mosaic_api.integrations.anthropic import AnthropicTarget
from mosaic_api.integrations.policy import IdentityBackend
from mosaic_api.integrations.pool_policy import PoolTarget


def azure_target(backend_name: str, deployment_name: str, **fields: Any) -> PoolTarget:
    """A target on an Azure endpoint, reached with the gateway's identity."""

    identity = (IdentityBackend(backend_name, ModelProvider.AZURE_AI_FOUNDRY),)
    return PoolTarget(backend_name, deployment_name, identity=identity, **fields)


def anthropic_target(
    backend_name: str, deployment_name: str, anthropic: AnthropicTarget
) -> PoolTarget:
    """A target on the Anthropic API, reached with a key."""

    return PoolTarget(
        backend_name,
        deployment_name,
        key_named_value=f"{backend_name}-key",
        anthropic=anthropic,
    )
