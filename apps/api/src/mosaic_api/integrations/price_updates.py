"""Download the price package MOSAIC publishes. It returns bytes nobody has verified yet.

The address is built from fixed parts. The published pointer supplies only a commit and a file name
that fits one pattern, so it can't name another host, repository or folder. Nothing about this
installation is sent. ``signed_prices`` decides whether the bytes can be trusted.
"""

import asyncio
import json
import re

import httpx

from mosaic_api.errors import UpstreamError
from mosaic_api.signed_prices import MAX_SIGNED_BYTES

REPOSITORY = "https://raw.githubusercontent.com/microsoft/mosaic-apim"
LATEST_URL = f"{REPOSITORY}/price-catalog/latest.json"
FILE_NAME = re.compile(r"mosaic-prices-[1-9][0-9]{0,8}-20[0-9]{6}\.json", re.ASCII)

_COMMIT = re.compile(r"[a-f0-9]{40}", re.ASCII)
_MAX_POINTER_BYTES = 1024
_TIMEOUT = httpx.Timeout(10.0, connect=3.0)
_TOTAL_SECONDS = 60
# Identity, so the size limit counts what is held in memory.
_HEADERS = {"Accept": "application/json", "Accept-Encoding": "identity", "User-Agent": "MOSAIC"}


def package_url(pointer: bytes) -> str:
    """The package's address, from a pointer that is exactly a commit and a file name."""

    try:
        value = json.loads(pointer)
    except (ValueError, RecursionError):
        value = None
    if (
        not isinstance(value, dict)
        or value.keys() != {"commit", "filename"}
        or not all(isinstance(item, str) for item in value.values())
        or not _COMMIT.fullmatch(value["commit"])
        or not FILE_NAME.fullmatch(value["filename"])
    ):
        raise UpstreamError("The list of published prices isn't valid. Nothing was downloaded.")
    return f"{REPOSITORY}/{value['commit']}/{value['filename']}"


class PriceUpdateFeed:
    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client

    async def download(self) -> bytes | None:
        """The newest published package, or None when MOSAIC hasn't published one."""

        try:
            async with asyncio.timeout(_TOTAL_SECONDS):
                pointer = await self._get(LATEST_URL, _MAX_POINTER_BYTES)
                if pointer is None:
                    return None
                package = await self._get(package_url(pointer), MAX_SIGNED_BYTES)
        except (TimeoutError, httpx.HTTPError) as exc:
            raise UpstreamError(
                "MOSAIC couldn't reach raw.githubusercontent.com. Try again, or import a file."
            ) from exc
        if package is None:
            raise UpstreamError("The published prices couldn't be found. Try again later.")
        return package

    async def _get(self, url: str, limit: int) -> bytes | None:
        async with self._client.stream(
            "GET", url, headers=_HEADERS, timeout=_TIMEOUT, follow_redirects=False
        ) as response:
            if response.status_code == 404:
                return None
            if response.status_code != 200:
                raise UpstreamError(
                    f"raw.githubusercontent.com answered {response.status_code}. Try again later."
                )
            content = bytearray()
            async for chunk in response.aiter_raw():
                content.extend(chunk)
                if len(content) > limit:
                    raise UpstreamError("The published file is larger than MOSAIC accepts.")
            return bytes(content)
