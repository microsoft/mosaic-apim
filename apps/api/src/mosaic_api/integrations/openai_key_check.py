"""How **Check key** asks OpenAI about a key, and how its model list is read.

Kept apart from ``integrations.openai_api``, which pricing imports, so pricing doesn't load the
clients a check needs.
"""

from collections.abc import Mapping
from typing import Any

from mosaic_api.domain import ApiShape, ModelProvider
from mosaic_api.integrations.openai_api import OPENAI_HOSTS
from mosaic_api.integrations.provider_key_check import ProviderKeyCheck
from mosaic_api.integrations.provider_model_list import (
    ListedModel,
    ProviderModelList,
    listed_day,
)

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


def _listed(model_id: str, entry: Mapping[str, Any]) -> ListedModel:
    # ``owned_by`` can name the customer's own organization, so it isn't kept.
    return ListedModel(
        id=model_id,
        released_on=listed_day(entry.get("created")),
        retires_on=listed_day(entry.get("shutdown_date")),
    )


# https://developers.openai.com/api/reference/resources/models/methods/list, read 23 December 2026.
OPENAI_MODEL_LIST = ProviderModelList(
    provider=ModelProvider.OPENAI,
    api_shape=ApiShape.OPENAI_CHAT,
    check=OPENAI_KEY_CHECK,
    model_format="OpenAI",
    api_version="v1",
    cursor="after",
    params={"limit": "1000"},
    # OpenAI can leave ``has_more`` out of an answer that is the whole list.
    says_if_more=False,
    parse=_listed,
)
