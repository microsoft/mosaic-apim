"""How **Check key** asks Anthropic about a key.

Kept apart from ``integrations.anthropic``, which pricing and policy import, so neither of them
loads the clients a check needs.
"""

from mosaic_api.integrations.anthropic import ANTHROPIC_HOST
from mosaic_api.integrations.provider_key_check import ProviderKeyCheck

# ``GET /v1/models`` runs no model, and Anthropic lists no charge for it. The key is sent as the
# gateway sends it. What each answer means is from Anthropic's pages on API keys, errors and the
# IP allowlist, read 22 December 2026.
ANTHROPIC_KEY_CHECK = ProviderKeyCheck(
    provider="Anthropic",
    hosts=frozenset({ANTHROPIC_HOST}),
    headers=lambda key: {"x-api-key": key, "anthropic-version": "2023-06-01"},
    hints={
        400: (
            "A key scoped to the whole organization gets this answer. Use a key scoped to one "
            "workspace."
        ),
        401: "It may be wrong, expired or turned off. Replace the key, then check it again.",
        403: (
            "The key may lack permission, or your organization's IP allowlist may leave out "
            "MOSAIC's address. A gateway calls from its own address, so its answer can differ."
        ),
    },
)
