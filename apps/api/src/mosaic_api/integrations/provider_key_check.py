"""**Check key**: ask a model provider, once, whether it accepts an API key.

An administrator presses the button. MOSAIC then reads the key from Key Vault and sends one request
that lists models, from MOSAIC itself and not through a gateway. Nothing sends it on its own:
registering an endpoint, replacing its key and every background task leave the key unsent.

The key goes only to a host the provider's own entry names, whatever a stored record says, and never
follows a redirect. Only the status code is read. The response body, which could list an
organization's models or repeat part of a request, is never read, kept or logged.

A provider joins by describing itself with :class:`ProviderKeyCheck`.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx
import structlog

from mosaic_api.domain import AccessEvaluation, EndpointAccess, ModelEndpointStatus
from mosaic_api.integrations.aoai.key_check import KeyCheckOutcome, KeyCheckResult

logger = structlog.get_logger()


@dataclass(frozen=True)
class ProviderKeyCheck:
    """How one provider's key is checked, and what its answers mean."""

    # The provider's name, as a message says it.
    provider: str
    # The only hosts its key may be sent to.
    hosts: frozenset[str]
    # The headers that carry the key, the same way the gateway sends it.
    headers: Callable[[str], Mapping[str, str]]
    path: str = "/v1/models"
    # What an answer usually means for this provider, by status code, as a sentence.
    hints: Mapping[int, str] = field(default_factory=dict)

    @property
    def not_checked_message(self) -> str:
        return (
            f"MOSAIC read the API key from Key Vault, and hasn't checked it with {self.provider} "
            "yet. Check key sends it there once, in a request that runs no model."
        )

    def url(self, origin: str) -> str | None:
        """Where the check goes for an endpoint, or None if the key can't be sent there."""

        try:
            parts = urlsplit(origin)
            port = parts.port
        except ValueError:
            return None
        host = (parts.hostname or "").rstrip(".")
        if (
            parts.scheme != "https"
            or host not in self.hosts
            or port not in {None, 443}
            or parts.username is not None
            or parts.password is not None
        ):
            return None
        return f"https://{host}{self.path}"


class ProviderKeyProbe:
    """Sends the one request, over a client that follows no redirects."""

    def __init__(self, client: httpx.AsyncClient | None = None, *, timeout: float = 15.0) -> None:
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, connect=10.0), follow_redirects=False
        )
        self._owns_client = client is None

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def check(self, check: ProviderKeyCheck, origin: str, key: str) -> KeyCheckResult:
        url = check.url(origin)
        if url is None:
            return KeyCheckResult(KeyCheckOutcome.INCONCLUSIVE)
        if not key or not all("!" <= character <= "~" for character in key):
            # No provider's key has a space, a control character or an accent. An HTTP client's
            # error for one would quote the key, so it's never given one.
            return KeyCheckResult(KeyCheckOutcome.REFUSED)
        try:
            # Streamed, so leaving the block closes the connection with the body unread.
            async with self._client.stream(
                "GET",
                url,
                headers={**check.headers(key), "Accept": "application/json"},
                follow_redirects=False,
            ) as response:
                status = response.status_code
        except httpx.HTTPError as error:
            logger.warning(
                "provider_key_check_unreachable",
                provider=check.provider,
                error_type=type(error).__name__,
            )
            return KeyCheckResult(KeyCheckOutcome.UNREACHABLE)
        if 200 <= status < 300:
            return KeyCheckResult(KeyCheckOutcome.ACCEPTED, status)
        if status in {401, 403}:
            return KeyCheckResult(KeyCheckOutcome.REFUSED, status)
        logger.warning(
            "provider_key_check_inconclusive", provider=check.provider, status_code=status
        )
        return KeyCheckResult(KeyCheckOutcome.INCONCLUSIVE, status)


def key_check_verdict(
    check: ProviderKeyCheck, result: KeyCheckResult
) -> tuple[EndpointAccess, ModelEndpointStatus]:
    """What an endpoint's page says after a check. It says only whether the key was accepted."""

    provider = check.provider
    hint = check.hints.get(result.status_code or 0)
    more = f" {hint}" if hint else ""
    if result.outcome == KeyCheckOutcome.ACCEPTED:
        return (
            EndpointAccess(
                can_read=True,
                evaluation=AccessEvaluation.PROBE,
                message=f"{provider} accepted the API key.",
            ),
            ModelEndpointStatus.CONNECTED,
        )
    if result.outcome == KeyCheckOutcome.REFUSED:
        return (
            EndpointAccess(
                can_read=False,
                evaluation=AccessEvaluation.PROBE,
                message=(
                    f"{provider} refused the API key (HTTP {result.status_code}).{more}"
                    if result.status_code
                    else "The value in Key Vault has characters no API key has, so MOSAIC didn't "
                    f"send it to {provider}. Store the key alone."
                ),
            ),
            ModelEndpointStatus.UNAUTHORIZED,
        )
    if result.outcome == KeyCheckOutcome.UNREACHABLE:
        return (
            EndpointAccess(
                can_read=False,
                evaluation=AccessEvaluation.NOT_EVALUATED,
                message=(
                    f"MOSAIC couldn't reach {provider} to check the API key. This isn't a "
                    "denial. Check it again shortly."
                ),
            ),
            ModelEndpointStatus.UNREACHABLE,
        )
    detail = f" (HTTP {result.status_code})" if result.status_code else ""
    return (
        EndpointAccess(
            can_read=False,
            evaluation=AccessEvaluation.NOT_EVALUATED,
            message=(
                f"{provider}'s answer{detail} didn't say whether it accepts the API key. This "
                f"isn't a denial.{more}"
            ),
        ),
        ModelEndpointStatus.DEGRADED,
    )
