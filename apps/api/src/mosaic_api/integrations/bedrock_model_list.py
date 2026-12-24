"""Read AWS Bedrock's own lists of Anthropic models and inference profiles with an AWS role.

Two read-only calls to AWS's control plane in the endpoint's region, signed with a temporary session
of the role that renews the endpoint's key. No API key is sent, and no model runs.

Only the fields of :class:`AwsModel` are kept. The rest of each answer and every response header are
dropped, and nothing from either is logged or repeated in a message. The answers' shapes are from
AWS's API reference, read 23 December 2026. This hasn't run against a live AWS account.
"""

import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import astuple, dataclass
from datetime import UTC, date, datetime
from typing import Any

import httpx

from mosaic_api.domain import ApiShape, ModelProvider
from mosaic_api.integrations.billing_aws import AwsSessionCredentials, sign_aws_sigv4_headers
from mosaic_api.integrations.provider_model_list import (
    MAX_PAGES,
    IncompleteModelList,
    can_declare,
    listed_day,
    listed_text,
    read_json_page,
)

# What the role has to be allowed, and all this ever asks for.
LIST_ACTIONS = ("bedrock:ListFoundationModels", "bedrock:ListInferenceProfiles")
LIST_STATEMENT: dict[str, object] = {
    "Effect": "Allow",
    "Action": list(LIST_ACTIONS),
    "Resource": "*",
}
# MOSAIC serves only Claude from Bedrock.
_ANTHROPIC = "anthropic."
_MODEL_ARN = re.compile(
    r"arn:aws(?:-[^:]+)?:bedrock:[a-z0-9-]{1,20}::foundation-model/(?P<id>[A-Za-z0-9.:_-]+)"
)


@dataclass(frozen=True)
class AwsModel:
    """Everything MOSAIC keeps about one listed model."""

    id: str
    name: str | None = None
    status: str | None = None
    # The day, in UTC, of the moment AWS says the model is no longer available.
    ends_on: date | None = None
    # The inference profiles AWS says route to it.
    profiles: tuple[str, ...] = ()

    @property
    def digest(self) -> str:
        return hashlib.sha256(json.dumps(astuple(self), default=str).encode()).hexdigest()


@dataclass(frozen=True)
class AwsModelList:
    models: list[AwsModel]
    # How many models and profiles had an ID that can't be declared, so they were left out.
    unusable: int = 0


def catalog_host(region: str) -> str:
    return f"bedrock.{region}.amazonaws.com"


def _can_declare(model_id: str) -> bool:
    return can_declare(ModelProvider.AWS_BEDROCK, ApiShape.ANTHROPIC_MESSAGES, model_id)


def _entries(page: Mapping[str, Any], name: str) -> list[dict[str, Any]]:
    entries = page.get(name)
    if not isinstance(entries, list) or not all(isinstance(item, dict) for item in entries):
        raise IncompleteModelList("AWS's answer wasn't a list of models.")
    return entries


def _id(entry: Mapping[str, Any], name: str) -> str:
    value = entry.get(name)
    if not isinstance(value, str) or not value:
        raise IncompleteModelList("The list has an entry without an ID.")
    return value


def _routes_to(profile: Mapping[str, Any]) -> set[str]:
    """The models a profile names. One model in several regions is one model."""

    found: set[str] = set()
    for model in _entries(profile, "models"):
        match = _MODEL_ARN.fullmatch(str(model.get("modelArn")))
        if match is None:
            raise IncompleteModelList("The list has an inference profile MOSAIC couldn't read.")
        found.add(match["id"])
    if not found:
        # AWS says a profile has at least one, so part of the answer is missing.
        raise IncompleteModelList("The list has an inference profile without a model.")
    return found


class BedrockCatalogReader:
    """Sends the requests, over a client that follows no redirects."""

    def __init__(self, client: httpx.AsyncClient | None = None, *, timeout: float = 15.0) -> None:
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, connect=10.0), follow_redirects=False
        )
        self._owns_client = client is None

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def read(
        self,
        region: str,
        credentials: AwsSessionCredentials,
        allow: Callable[[], Awaitable[None]],
    ) -> AwsModelList:
        """``allow`` is awaited immediately before each request, and raises to stop."""

        async def ask(path: str, action: str, params: dict[str, str]) -> dict[str, Any]:
            await allow()
            url = f"https://{catalog_host(region)}{path}"
            return await read_json_page(
                self._client,
                provider="AWS",
                url=url,
                params=params,
                headers=sign_aws_sigv4_headers(
                    method="GET", url=url, region=region, credentials=credentials,
                    timestamp=datetime.now(UTC), service="bedrock", params=params,
                ),
                hints={
                    403: (
                        f"The role needs {LIST_ACTIONS[0]} and {LIST_ACTIONS[1]}. AWS refused "
                        f"{action}."
                    ),
                    429: "AWS is limiting requests. Try again shortly.",
                },
            )

        listed: dict[str, AwsModel] = {}
        page = await ask("/foundation-models", LIST_ACTIONS[0], {"byProvider": "Anthropic"})
        for entry in _entries(page, "modelSummaries"):
            model_id = _id(entry, "modelId")
            if not model_id.startswith(_ANTHROPIC):
                continue
            if model_id in listed:
                raise IncompleteModelList("The list repeated a model.")
            lifecycle = entry.get("modelLifecycle")
            if lifecycle is None:
                lifecycle = {}
            elif not isinstance(lifecycle, dict):
                raise IncompleteModelList("The list has a model status MOSAIC couldn't read.")
            listed[model_id] = AwsModel(
                id=model_id,
                name=listed_text(entry.get("modelName")),
                status=listed_text(lifecycle.get("status")),
                ends_on=listed_day(lifecycle.get("endOfLifeTime")),
            )

        profiles: dict[str, set[str]] = defaultdict(set)
        profile_ids: set[str] = set()
        # AWS's own profiles. A customer's can't be declared, and its name can say what it's for.
        params = {"maxResults": "1000", "type": "SYSTEM_DEFINED"}
        seen: set[str] = set()
        for _ in range(MAX_PAGES):
            page = await ask("/inference-profiles", LIST_ACTIONS[1], params)
            for entry in _entries(page, "inferenceProfileSummaries"):
                profile_id = _id(entry, "inferenceProfileId")
                if profile_id in profile_ids:
                    raise IncompleteModelList("The list repeated an inference profile.")
                profile_ids.add(profile_id)
                for model_id in _routes_to(entry):
                    if model_id.startswith(_ANTHROPIC):
                        profiles[model_id].add(profile_id)
            token = page.get("nextToken")
            if token is None:
                break
            if not isinstance(token, str) or not token or token in seen:
                raise IncompleteModelList("The list didn't say where its next page starts.")
            seen.add(token)
            params["nextToken"] = token
        else:
            raise IncompleteModelList("The list has more pages than MOSAIC reads.")

        unusable = 0
        models: list[AwsModel] = []
        # A profile can route to a model this region's own list leaves out. AWS still names it.
        for model_id in [*listed, *sorted(profiles.keys() - listed.keys())]:
            usable = sorted(item for item in profiles[model_id] if _can_declare(item))
            unusable += len(profiles[model_id]) - len(usable)
            if not _can_declare(model_id):
                unusable += 1
                continue
            known = listed.get(model_id, AwsModel(model_id))
            models.append(
                AwsModel(known.id, known.name, known.status, known.ends_on, tuple(usable))
            )
        return AwsModelList(models, unusable)
