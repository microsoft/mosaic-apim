"""Read a model provider's list of models with an endpoint's API key.

It's the request **Check key** sends (:mod:`mosaic_api.integrations.provider_key_check`), with the
same hosts, headers and checks on the key. The difference is that the answer is read, and only the
fields of :class:`ListedModel` are kept from it. The rest of the body and every response header are
dropped, and nothing from either is logged or repeated in a message.

The caller decides whether a request may be sent. ``allow`` is awaited immediately before each one,
and raises to stop.
"""

import hashlib
import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import astuple, dataclass, field
from datetime import UTC, date, datetime
from typing import Any

import httpx
import structlog

from mosaic_api.domain import (
    ApiShape,
    DeclaredDeploymentCreate,
    ModelProvider,
    validate_declarations,
)
from mosaic_api.errors import UpstreamError, ValidationError
from mosaic_api.integrations.provider_key_check import ProviderKeyCheck

logger = structlog.get_logger()

MAX_PAGES = 20
MAX_PAGE_BYTES = 4 * 1024 * 1024
_MAX_NAME = 200


class IncompleteModelList(Exception):
    """The provider answered, and MOSAIC couldn't read all of it. The message is safe to show."""


@dataclass(frozen=True)
class ListedModel:
    """Everything MOSAIC keeps about one listed model."""

    id: str
    name: str | None = None
    status: str | None = None
    released_on: date | None = None
    deprecated_on: date | None = None
    retires_on: date | None = None

    @property
    def digest(self) -> str:
        return hashlib.sha256(json.dumps(astuple(self), default=str).encode()).hexdigest()


@dataclass(frozen=True)
class ModelList:
    models: list[ListedModel]
    # How many had an ID that can't be declared, so they were left out.
    unusable: int = 0


@dataclass(frozen=True)
class ProviderModelList:
    """How one provider lists its models."""

    provider: ModelProvider
    # The API its models are declared with.
    api_shape: ApiShape
    # The same hosts, headers and hints as Check key.
    check: ProviderKeyCheck
    # The format name its models are recorded under.
    model_format: str
    # The API version recorded with a read.
    api_version: str
    # The query parameter that takes the last ID of the page before.
    cursor: str
    # The kept fields of one entry whose ID has been checked.
    parse: Callable[[str, Mapping[str, Any]], ListedModel]
    params: Mapping[str, str] = field(default_factory=dict)
    # Whether every page says if there are more. Where it does, one that doesn't isn't complete.
    says_if_more: bool = True

    def can_declare(self, model_id: str) -> bool:
        return can_declare(self.provider, self.api_shape, model_id)


def can_declare(provider: ModelProvider, api_shape: ApiShape, model_id: str) -> bool:
    """Whether an administrator could declare this ID, by the rules that declaring applies."""

    try:
        [declaration] = validate_declarations(
            [
                DeclaredDeploymentCreate(
                    deployment_name=model_id, model_name=model_id, api_shape=api_shape
                )
            ],
            provider,
        )
    except ValueError:
        return False
    # Declaring trims spaces, so an ID that has them would become another one.
    return declaration.deployment_name == model_id


def left_out_note(unusable: int) -> list[str]:
    if not unusable:
        return []
    one = unusable == 1
    return [
        f"{unusable} listed model{'' if one else 's'} {'has an ID' if one else 'have IDs'} MOSAIC "
        f"can't use, so {'it isn' if one else 'they aren'}'t shown."
    ]


def listed_day(value: object) -> date | None:
    """The day a provider gives, as a date, a time, or seconds since 1970. Unset stays unset."""

    if value is None:
        return None
    try:
        if isinstance(value, bool):
            raise ValueError
        if isinstance(value, int | float):
            return datetime.fromtimestamp(value, UTC).date()
        if isinstance(value, str):
            return datetime.fromisoformat(value).date()
    except (ValueError, OverflowError, OSError):
        pass
    raise IncompleteModelList("The list has a date MOSAIC couldn't read.")


def listed_text(value: object) -> str | None:
    text = " ".join(value.split())[:_MAX_NAME] if isinstance(value, str) else ""
    return text or None


class ModelListReader:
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
        listing: ProviderModelList,
        origin: str,
        key: str,
        allow: Callable[[], Awaitable[None]],
    ) -> ModelList:
        provider = listing.check.provider
        url = listing.check.url(origin)
        if url is None:
            raise ValidationError(
                f"This endpoint's address isn't one MOSAIC sends a key for {provider} to, so "
                "nothing was sent."
            )
        if not key or not all("!" <= character <= "~" for character in key):
            # As for Check key: an HTTP client's error for such a key would quote it.
            raise ValidationError(
                "The value in Key Vault has characters no API key has, so MOSAIC didn't send it to "
                f"{provider}. Store the key alone."
            )
        models: list[ListedModel] = []
        unusable = 0
        seen: set[str] = set()
        params = dict(listing.params)
        for _ in range(MAX_PAGES):
            await allow()
            page = await self._page(listing, url, params, key)
            entries = page.get("data")
            if not isinstance(entries, list):
                raise IncompleteModelList(f"{provider}'s answer wasn't a list of models.")
            for entry in entries:
                model_id = entry.get("id") if isinstance(entry, dict) else None
                if not isinstance(model_id, str) or not model_id:
                    raise IncompleteModelList("The list has a model without an ID.")
                if listing.can_declare(model_id):
                    models.append(listing.parse(model_id, entry))
                else:
                    unusable += 1
            more = page.get("has_more", None if listing.says_if_more else False)
            if not isinstance(more, bool):
                raise IncompleteModelList("The list didn't say whether it has more pages.")
            if not more:
                return ModelList(models, unusable)
            last = page.get("last_id")
            if not isinstance(last, str) or not last or last in seen:
                raise IncompleteModelList("The list didn't say where its next page starts.")
            seen.add(last)
            params[listing.cursor] = last
        raise IncompleteModelList("The list has more pages than MOSAIC reads.")

    async def _page(
        self, listing: ProviderModelList, url: str, params: Mapping[str, str], key: str
    ) -> dict[str, Any]:
        return await read_json_page(
            self._client,
            provider=listing.check.provider,
            url=url,
            params=params,
            headers=listing.check.headers(key),
            hints=listing.check.hints,
        )


async def read_json_page(
    client: httpx.AsyncClient,
    *,
    provider: str,
    url: str,
    params: Mapping[str, str],
    headers: Mapping[str, str],
    hints: Mapping[int, str],
) -> dict[str, Any]:
    """One page of a provider's list. No log or error repeats what was sent or answered."""

    body = bytearray()
    try:
        async with client.stream(
            "GET",
            url,
            params=params,
            headers={**headers, "Accept": "application/json"},
            follow_redirects=False,
        ) as response:
            status = response.status_code
            if 200 <= status < 300:
                async for chunk in response.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_PAGE_BYTES:
                        raise IncompleteModelList("The list is larger than MOSAIC reads.")
    except httpx.HTTPError as error:
        logger.warning(
            "provider_model_list_unreachable", provider=provider, error_type=type(error).__name__
        )
        # Not chained: a transport's own error can quote what was sent.
        raise UpstreamError(
            f"MOSAIC couldn't reach {provider} to read its model list. Try again shortly."
        ) from None
    if not 200 <= status < 300:
        logger.warning("provider_model_list_refused", provider=provider, status_code=status)
        hint = hints.get(status)
        raise UpstreamError(
            f"{provider} didn't return its model list (HTTP {status})."
            + (f" {hint}" if hint else "")
        )
    try:
        page = json.loads(bytes(body))
    except (ValueError, RecursionError):
        # Not JSON, or nested too deeply to be a list of models.
        page = None
    if not isinstance(page, dict):
        raise IncompleteModelList(f"{provider}'s answer wasn't a list of models.")
    return page
