"""Ask AWS, once, whether it accepts a Bedrock API key, without running a model.

AWS documents counting tokens with an API key on ``bedrock-mantle`` hosts. The request here counts
the tokens in one fixed message. AWS says counting isn't charged on ``bedrock-runtime`` and doesn't
say for ``bedrock-mantle``, so nothing in MOSAIC may call it free. AWS doesn't say that a
``bedrock-runtime`` host takes a key for it, so MOSAIC never sends one there.

A key goes only to the host it's registered for, and no redirect is followed. Only the status code
is read. An acceptance shows that AWS takes the key, not that a gateway is sending it.
"""

import re
from datetime import datetime

import httpx
import structlog

from mosaic_api.bedrock_key_lifecycle import KeyCheckAnswer, KeyCheckEvidence
from mosaic_api.domain import BedrockEndpointUrl

logger = structlog.get_logger()

COUNT_TOKENS_PATH = "/anthropic/v1/messages/count_tokens"
_MANTLE_HOST = re.compile(r"^bedrock-mantle\.[a-z0-9-]+\.api\.aws$")


def can_check_host(origin: str) -> bool:
    try:
        return _MANTLE_HOST.fullmatch(BedrockEndpointUrl.parse(origin).host) is not None
    except ValueError:
        return False


class BedrockKeyCheck:
    def __init__(self, client: httpx.AsyncClient | None = None, *, timeout: float = 15.0) -> None:
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, connect=10.0), follow_redirects=False
        )
        self._owns_client = client is None

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def check(
        self, origin: str, key: str, *, model: str, now: datetime
    ) -> KeyCheckEvidence:
        if not can_check_host(origin):
            return KeyCheckEvidence(answer=KeyCheckAnswer.NO_ANSWER, checked_at=now)
        if not key or not all("!" <= character <= "~" for character in key):
            # An HTTP client's error for such a value would quote it, so it's never given one.
            return KeyCheckEvidence(answer=KeyCheckAnswer.REFUSED, checked_at=now)
        try:
            # Streamed, so leaving the block closes the connection with the body unread.
            async with self._client.stream(
                "POST",
                BedrockEndpointUrl.parse(origin).origin + COUNT_TOKENS_PATH,
                headers={"x-api-key": key, "anthropic-version": "2023-06-01"},
                json={
                    "model": model,
                    "messages": [{"role": "user", "content": "MOSAIC key check"}],
                },
                follow_redirects=False,
            ) as response:
                status = response.status_code
        except httpx.HTTPError as error:
            logger.warning("bedrock_key_check_unreachable", error_type=type(error).__name__)
            return KeyCheckEvidence(answer=KeyCheckAnswer.NO_ANSWER, checked_at=now)
        answer = (
            KeyCheckAnswer.ACCEPTED if 200 <= status < 300
            else KeyCheckAnswer.REFUSED if status in {401, 403}
            else KeyCheckAnswer.NO_ANSWER
        )
        return KeyCheckEvidence(answer=answer, checked_at=now, status_code=status)
