"""Read an Anthropic workspace's figures with a sign-in of MOSAIC's own (ADR 0055).

MOSAIC's API asks Microsoft Entra for a token for its own identity, and Anthropic trades it for a
short-lived one. A token that can read the usage and cost reports can also manage the whole
Anthropic organization, so what's done with it is kept small:

- one token for each check or fetch, held in memory until it ends, and never stored or logged;
- three requests, all to api.anthropic.com: the trade, and the two reports ``billing_anthropic``
  already reads for the export script;
- never through a gateway, and never with a rule that a gateway signs in with.

Read from https://platform.claude.com/docs/en/manage-claude/wif-reference on 29 December 2026.
Nothing here has been run against Anthropic.
"""

import asyncio
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from time import monotonic
from typing import Any

import httpx
from azure.core.credentials_async import AsyncTokenCredential
from azure.core.exceptions import AzureError

from mosaic_api.billing_pricing import (
    AnthropicBillingSignIn,
    BillingConnectionCheckResult,
    BillingConnectorPayloadPart,
    BillingConnectorStepResult,
    parse_source_month,
    previous_complete_month,
)
from mosaic_api.domain import utc_now
from mosaic_api.errors import UpstreamAuthorizationError, UpstreamError, ValidationError
from mosaic_api.integrations.anthropic_federation import TOKEN_URL, exchange_fields
from mosaic_api.integrations.billing_anthropic import (
    LONGEST_WAIT_SECONDS,
    MonthFigures,
    has_figures,
    read_month,
    reported_month,
    reports_nothing,
    request_id,
    settles_on,
    template_csv,
)
from mosaic_api.integrations.entra_audiences import require_federation_audience
from mosaic_api.integrations.mcp.credentials import EntraTokenProvider

ADMIN_SCOPE = "org:admin"
# The API's host ends a request after 230 seconds, and what was fetched still has to be saved.
FETCH_SECONDS, PERSON_WAIT_SECONDS = 150, 15
CHECK_SECONDS = 60
# Nobody waits for a scheduled fetch, but the next connection's does.
SCHEDULED_FETCH_SECONDS = 900
_LONG_TOKEN_SECONDS = 3600

_APPLICATION_ID_URI = re.compile(r"api://[A-Za-z0-9][A-Za-z0-9._/-]{0,199}")
_SCOPE = re.compile(r"[a-z_]{1,40}:[a-z_]{1,40}")
_SHOWN_SCOPES = 10

_REFUSED = (
    "Anthropic never says why. The authentication history in the Claude Console does. If it says "
    "jti_reused, Anthropic takes each Microsoft Entra token only once, and MOSAIC can be given the "
    "same one for up to a day."
)
_SIGN_IN_HINTS = {
    400: "Check the organization ID, the workspace ID and the rule ID.",
    401: _REFUSED,
    429: "It's getting too many requests. Try again in a few minutes.",
}
GOVERNMENT_NOTICE = (
    "MOSAIC's API runs in Azure Government, and Anthropic doesn't. The sign-in and the two reports "
    "go to a commercial service outside it. MOSAIC hasn't been tested from there."
)
_REPORT_HINTS = {
    401: "It refused the token it had just given MOSAIC.",
    403: (
        f"The rule needs the {ADMIN_SCOPE} scope, and its service account the admin role. "
        "Anthropic has no lesser one that can read these reports."
    ),
}


@dataclass(frozen=True)
class _SignedIn:
    token: str = field(repr=False)
    # Whether Anthropic said a scope, and what of it is fit to show, which can be nothing.
    scope_said: bool
    scope: str | None
    # None when Anthropic didn't say.
    lifetime_seconds: int | None
    asked_at: float

    def ran_out(self) -> bool:
        """Whether its time is up. Without a lifetime there's no telling, so perhaps."""

        return (
            self.lifetime_seconds is None or monotonic() - self.asked_at >= self.lifetime_seconds
        )


class AnthropicBillingConnector:
    """Signs in as the API's own identity, for a check or to fetch one month."""

    def __init__(
        self,
        *,
        http: httpx.AsyncClient,
        credential: AsyncTokenCredential,
        clock: Callable[[], datetime] = utc_now,
        in_government: bool = False,
        fetch_seconds: float = FETCH_SECONDS,
        scheduled_fetch_seconds: float = SCHEDULED_FETCH_SECONDS,
        check_seconds: float = CHECK_SECONDS,
    ) -> None:
        self._http = http
        self._entra = EntraTokenProvider(credential)
        self._clock = clock
        self.in_government = in_government
        self._fetch_seconds = fetch_seconds
        self._scheduled_fetch_seconds = scheduled_fetch_seconds
        self._check_seconds = check_seconds

    async def check(self, sign_in: AnthropicBillingSignIn) -> BillingConnectionCheckResult:
        """Sign in, and ask for one row of each report."""

        month = previous_complete_month(self._clock().astimezone(UTC).date())
        try:
            async with asyncio.timeout(self._check_seconds):
                signed_in = await self._sign_in(sign_in)
                found = await has_figures(
                    self._http,
                    signed_in.token,
                    workspace_id=sign_in.workspace_id,
                    month=month,
                    longest_wait=PERSON_WAIT_SECONDS,
                    hints=_REPORT_HINTS,
                )
        except TimeoutError:
            raise _took_too_long(self._check_seconds) from None
        lifetime = signed_in.lifetime_seconds
        warnings = [] if found else [reports_nothing(month)]
        if not signed_in.scope_said:
            warnings.append("Anthropic didn't say which scope the token has.")
        if lifetime is not None and lifetime > _LONG_TOKEN_SECONDS:
            warnings.append(
                f"Each token lasts {_duration(lifetime)}. MOSAIC needs one for a few minutes, so "
                "give the rule a shorter token lifetime, such as 10 minutes."
            )
        lasts = (
            f"The token lasts {_duration(lifetime)}."
            if lifetime is not None
            else "Anthropic didn't say how long the token lasts."
        )
        return BillingConnectionCheckResult(
            status="ready",
            message=f"Signed in to Anthropic and read both reports. {lasts}",
            warnings=warnings,
            details={"scope": signed_in.scope, "tokenLifetimeSeconds": lifetime},
        )

    async def fetch(
        self,
        sign_in: AnthropicBillingSignIn,
        *,
        month: str,
        scheduled: bool,
        before_signing_in_again: Callable[[], Awaitable[None]],
    ) -> BillingConnectorStepResult:
        """One month, whole or not at all. There's never anything to come back for.

        ``before_signing_in_again`` raises if the rule may no longer be used. Minutes can have
        passed since the caller looked.
        """

        reported_month(month)
        seconds = self._scheduled_fetch_seconds if scheduled else self._fetch_seconds
        longest_wait = LONGEST_WAIT_SECONDS if scheduled else PERSON_WAIT_SECONDS
        try:
            async with asyncio.timeout(seconds):
                figures = await self._month(
                    sign_in, month, longest_wait, before_signing_in_again
                )
        except TimeoutError:
            raise _took_too_long(seconds) from None
        content = template_csv(figures).encode()
        warnings = []
        settled = settles_on(month)
        if self._clock().astimezone(UTC).date() < settled:
            warnings.append(
                f"Anthropic can still correct {parse_source_month(month)[0]:%B}'s figures, until "
                f"about {settled.day} {settled:%B %Y}. Fetch the month again after that."
            )
        return BillingConnectorStepResult(
            status="completed",
            parts=[BillingConnectorPayloadPart(name=f"anthropic-{month}.csv", content=content)],
            total_read_bytes=len(content),
            warnings=warnings,
        )

    async def _month(
        self,
        sign_in: AnthropicBillingSignIn,
        month: str,
        longest_wait: float,
        before_signing_in_again: Callable[[], Awaitable[None]],
    ) -> MonthFigures:
        signed_in = await self._sign_in(sign_in)
        try:
            return await self._read(signed_in, sign_in, month, longest_wait)
        except UpstreamError as error:
            if error.details.get("statusCode") != 401 or not signed_in.ran_out():
                raise
        await before_signing_in_again()
        # Once more and no further. A rule whose tokens are too short would go on for ever.
        signed_in = await self._sign_in(sign_in)
        try:
            return await self._read(signed_in, sign_in, month, longest_wait)
        except UpstreamError as error:
            if error.details.get("statusCode") != 401:
                raise
            raise UpstreamError(
                "Anthropic stopped accepting the token twice before the figures were read. If the "
                "rule's tokens are short, give it a longer token lifetime, such as 10 minutes.",
                details=error.details,
            ) from None

    async def _read(
        self,
        signed_in: _SignedIn,
        sign_in: AnthropicBillingSignIn,
        month: str,
        longest_wait: float,
    ) -> MonthFigures:
        return await read_month(
            self._http,
            signed_in.token,
            workspace_id=sign_in.workspace_id,
            month=month,
            longest_wait=longest_wait,
            hints=_REPORT_HINTS,
        )

    async def _sign_in(self, sign_in: AnthropicBillingSignIn) -> _SignedIn:
        """Trade an Entra token for one of Anthropic's. It's asked once: nothing here retries."""

        audience = sign_in.entra_audience
        # Whoever is sent a token for another audience, such as Azure's own, could use it there.
        if not _APPLICATION_ID_URI.fullmatch(audience):
            raise ValidationError(
                "The Microsoft Entra application ID URI has to be one of your own, such as "
                "api://<application ID>."
            )
        require_federation_audience(audience)
        try:
            assertion = await self._entra.token_for(audience)
        except (AzureError, UpstreamAuthorizationError):
            raise UpstreamError(
                f"Microsoft Entra gave MOSAIC's API no token for {audience}. Check that an app "
                "registration in this tenant has that application ID URI."
            ) from None
        asked_at = monotonic()
        try:
            reply = await self._http.post(
                TOKEN_URL,
                json={**exchange_fields(sign_in), "assertion": assertion},
                headers={"Accept": "application/json"},
                follow_redirects=False,
            )
        except httpx.HTTPError as error:
            reason = type(error).__name__
            raise UpstreamError(f"MOSAIC couldn't reach Anthropic to sign in ({reason}).") from None
        if reply.status_code != 200:
            raise _sign_in_refused(reply)
        return _signed_in(reply, asked_at)


def _sign_in_refused(reply: httpx.Response) -> UpstreamError:
    # Not the body, which can repeat part of the request.
    status = reply.status_code
    said = [
        f"Anthropic answered {status} when MOSAIC signed in.",
        _SIGN_IN_HINTS.get(status, ""),
        request_id(reply),
    ]
    return UpstreamError(" ".join(filter(None, said)), details={"signInStatusCode": status})


def _signed_in(reply: httpx.Response, asked_at: float) -> _SignedIn:
    try:
        said: Any = reply.json()
    except ValueError:
        said = None
    if not isinstance(said, dict):
        said = {}
    token, kind, scope = said.get("access_token"), said.get("token_type"), said.get("scope")
    if not (
        # A token has no spaces, so no two of the scopes shown can spell it between them.
        isinstance(token, str)
        and token.split() == [token]
        and isinstance(kind, str)
        and kind.casefold() == "bearer"
        and (scope is None or isinstance(scope, str))
    ):
        raise UpstreamError(
            "Anthropic's answer to the sign-in isn't in the form its documentation describes, so "
            "MOSAIC can't use it."
        )
    scopes = scope.split() if scope else []
    # The one that's needed is looked for in all of it, not only in what's fit to show.
    shown = _fit_to_show(scopes, token)
    if scope and ADMIN_SCOPE not in scopes:
        gives = f"gives the scope {shown}" if shown else "doesn't give MOSAIC the scope it needs"
        raise UpstreamError(f"The rule {gives}. {_REPORT_HINTS[403]}")
    lasts = said.get("expires_in")
    known = isinstance(lasts, int) and not isinstance(lasts, bool) and lasts > 0
    return _SignedIn(token, bool(scope), shown, lasts if known else None, asked_at)


def _fit_to_show(scopes: list[str], token: str) -> str | None:
    """Only what looks like a scope, never the token, and the one that's needed first.

    Everything else is counted, so nobody takes the list for all of it.
    """

    names = [name for name in scopes if _SCOPE.fullmatch(name) and token not in name]
    names = sorted(names, key=lambda name: name != ADMIN_SCOPE)[:_SHOWN_SCOPES]
    if not names:
        return None
    more = len(scopes) - len(names)
    return " ".join(names) + (f" and {more} more" if more else "")


def _took_too_long(seconds: float) -> UpstreamError:
    return UpstreamError(
        f"Anthropic didn't answer everything within {_duration(round(seconds))}, so MOSAIC stopped "
        "and kept nothing. Try again in a few minutes."
    )


def _duration(seconds: int) -> str:
    for size, name in ((3600, "hour"), (60, "minute")):
        if seconds >= size and seconds % size == 0:
            count = seconds // size
            return f"{count} {name}{'' if count == 1 else 's'}"
    return f"{seconds} seconds"
