"""How **Check key** asks OpenAI about a key.

Kept apart from ``integrations.openai_api``, which pricing imports, so pricing doesn't load the
clients a check needs.
"""

from mosaic_api.integrations.openai_api import OPENAI_HOSTS
from mosaic_api.integrations.provider_key_check import ProviderKeyCheck

# ``GET /v1/models`` runs no model, and OpenAI lists no charge for it. The key is sent as the
# gateway sends it. OpenAI can limit a key to some of its API, so a refusal here isn't proof that
# the key can't call a model.
OPENAI_KEY_CHECK = ProviderKeyCheck(
    provider="OpenAI",
    hosts=frozenset(OPENAI_HOSTS),
    headers=lambda key: {"Authorization": f"Bearer {key}"},
    hints={
        401: (
            "It may be wrong, expired or turned off, or its project may belong to another region. "
            "Check the region, or replace the key, then check it again."
        ),
        403: (
            "A key that can't list models gets this answer and may still be able to call one. "
            "Otherwise its project may not allow this region or MOSAIC's address."
        ),
    },
)
