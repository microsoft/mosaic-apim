"""How **Check key** asks Anthropic about a key, and how its model list is read.

Kept apart from ``integrations.anthropic``, which pricing and policy import, so neither of them
loads the clients a check needs.
"""

from collections.abc import Mapping
from typing import Any

from mosaic_api.domain import ApiShape, ModelProvider
from mosaic_api.integrations.anthropic import ANTHROPIC_HOST
from mosaic_api.integrations.provider_key_check import ProviderKeyCheck
from mosaic_api.integrations.provider_model_list import (
    ListedModel,
    ProviderModelList,
    listed_day,
    listed_text,
)

_API_VERSION = "2023-06-01"

# ``GET /v1/models`` runs no model, and Anthropic lists no charge for it. The key is sent as the
# gateway sends it. What each answer means is from Anthropic's pages on API keys, errors and the
# IP allowlist, read 22 December 2026.
ANTHROPIC_KEY_CHECK = ProviderKeyCheck(
    provider="Anthropic",
    hosts=frozenset({ANTHROPIC_HOST}),
    headers=lambda key: {"x-api-key": key, "anthropic-version": _API_VERSION},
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


def _listed(model_id: str, entry: Mapping[str, Any]) -> ListedModel:
    released = listed_day(entry.get("created_at"))
    return ListedModel(
        id=model_id,
        name=listed_text(entry.get("display_name")),
        status=listed_text(entry.get("lifecycle")),
        # Anthropic gives an epoch value when it doesn't know the release date.
        released_on=released if released is not None and released.year > 1970 else None,
        deprecated_on=listed_day(entry.get("deprecated_at")),
        retires_on=listed_day(entry.get("retires_at")),
    )


# https://platform.claude.com/docs/en/api/models/list, read 23 December 2026. Without a
# ``lifecycle`` filter it lists active and deprecated models, not retired ones.
ANTHROPIC_MODEL_LIST = ProviderModelList(
    provider=ModelProvider.ANTHROPIC,
    api_shape=ApiShape.ANTHROPIC_MESSAGES,
    check=ANTHROPIC_KEY_CHECK,
    model_format="Anthropic",
    api_version=_API_VERSION,
    cursor="after_id",
    params={"limit": "1000"},
    parse=_listed,
)
