"""Azure Resource Manager client for API Management.

MOSAIC talks to ARM over REST rather than shelling out to the Azure CLI: the API container stays
free of the CLI, calls stay async inside request handling, and the App Service managed identity is
the only credential path.
"""

import asyncio
import re
from types import TracebackType
from typing import Any, Self

import httpx
import jwt
import structlog
from azure.core.credentials_async import AsyncTokenCredential
from azure.core.exceptions import ClientAuthenticationError

from mosaic_api.clouds import AzureCloud, cloud_profile
from mosaic_api.domain import (
    APIM_API_VERSION,
    APIM_LLM_DIAGNOSTIC_API_VERSION,
    APIM_MCP_API_VERSION,
    AUTHORIZATION_API_VERSION,
    DIAGNOSTIC_SETTINGS_API_VERSION,
    ApimResourceId,
)
from mosaic_api.errors import (
    DomainError,
    UpstreamAuthorizationError,
    UpstreamConflictError,
    UpstreamError,
    UpstreamNotFoundError,
    UpstreamUnsupportedError,
)

logger = structlog.get_logger()

ARM_SCOPE = "https://management.azure.com/.default"
ARM_BASE_URL = "https://management.azure.com"
MAX_ATTEMPTS = 4
MAX_RETRY_DELAY_SECONDS = 20.0
MAX_POLL_ATTEMPTS = 60
DEFAULT_POLL_DELAY_SECONDS = 2.0

_TERMINAL_OPERATION_STATES: frozenset[str] = frozenset({"succeeded"})
_FAILED_OPERATION_STATES: frozenset[str] = frozenset({"failed", "canceled", "cancelled"})
# Azure finishes some writes asynchronously and says so with a poll header, on an update's 200 as
# well as on a create's 201 or an accepted 202.
_POLLED_WRITE_STATUSES: frozenset[int] = frozenset({200, 201, 202})

_REQUEST_REJECTED = "Azure Resource Manager rejected the request"
_NO_USABLE_RESPONSE = "Azure Resource Manager did not return a usable response"
_OPERATION_FAILED = "The Azure operation did not succeed"

# ARM signals "this service does not speak that contract" through a small set of error codes. The
# code is matched first because it is stable; the message is only a fallback for services that
# return a bare description.
_UNSUPPORTED_VERSION_CODES: frozenset[str] = frozenset(
    {
        "invalidapiversionparameter",
        "noregisteredproviderfound",
        "unsupportedapiversion",
        "invalidresourcetype",
    }
)
_UNSUPPORTED_VERSION_MARKERS: tuple[str, ...] = ("api-version", "api version")

# Why Azure refused a request or failed a long-running operation, as Azure tells it, is carried
# into the error message, because that message is what a publish run shows. A sensitive request's
# reason never is. Every piece is bounded, and the whole is too.
_OPERATION_CODE_LIMIT = 80
_OPERATION_MESSAGE_LIMIT = 300
_OPERATION_REASON_LIMIT = 700
_ERROR_DETAIL_DEPTH = 8
_ERROR_DETAIL_NODES = 100
# Azure can echo the document it rejected. MOSAIC-authored policy markup must not cross the API
# boundary (ADR 0004), so Azure's text is cut where a tag or a policy expression begins. Naming an
# element, a line and a column is fine; the markup itself is not.
_POLICY_MARKUP = re.compile(r"(?:<|&lt;)[A-Za-z_!?/]|@[({]")
_MARKUP_OMITTED = "[policy markup omitted]"
_SENTENCE_ENDINGS: tuple[str, ...] = (".", "!", "?", "…")

JsonObject = dict[str, Any]


def self_hosted_gateway_segment(name: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,79}", name) or name.casefold() == "managed":
        raise ValueError("An existing self-hosted gateway name is required.")
    return name


def gateway_api_segment(gateway_name: str, api_name: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,79}", api_name):
        raise ValueError("An exact APIM API name is required.")
    return f"gateways/{self_hosted_gateway_segment(gateway_name)}/apis/{api_name}"


def _json_body(response: httpx.Response) -> object:
    try:
        return response.json()
    except ValueError:
        return None


def _bounded(text: str, limit: int) -> str:
    return text if len(text) <= limit else f"{text[: limit - 1].rstrip()}…"


def _clean_text(value: object, limit: int) -> str:
    """Azure-supplied text made safe to show: one line, bounded, and free of policy markup."""

    if not isinstance(value, str):
        return ""
    text = " ".join("".join(char if char.isprintable() else " " for char in value).split())
    markup = _POLICY_MARKUP.search(text)
    if markup is None:
        return _bounded(text, limit)
    kept = _bounded(text[: markup.start()].rstrip(), limit - len(_MARKUP_OMITTED) - 1)
    return f"{kept} {_MARKUP_OMITTED}".lstrip()


def _as_sentence(text: str) -> str:
    text = text.rstrip(" :;,")
    return text if not text or text.endswith(_SENTENCE_ENDINGS) else f"{text}."


def _operation_status(payload: object) -> str:
    """The state a poll reports: an operation's ``status`` or a resource's provisioning state."""

    if not isinstance(payload, dict):
        return ""
    status = payload.get("status")
    if not isinstance(status, str) or not status.strip():
        properties = payload.get("properties")
        status = properties.get("provisioningState") if isinstance(properties, dict) else None
    return status.strip() if isinstance(status, str) else ""


def _operation_error(payload: object) -> JsonObject | None:
    """An operation's error, at the top level or, on a resource body, under ``properties``."""

    if not isinstance(payload, dict):
        return None
    error = payload.get("error")
    if not isinstance(error, dict):
        properties = payload.get("properties")
        error = properties.get("error") if isinstance(properties, dict) else None
    return error if isinstance(error, dict) else None


def _error_children(node: JsonObject) -> list[JsonObject]:
    details = node.get("details")
    return [item for item in details if isinstance(item, dict)] if isinstance(details, list) else []


def _has_message(node: JsonObject) -> bool:
    message = node.get("message")
    return isinstance(message, str) and bool(message.strip())


def _error_leaves(error: JsonObject) -> list[tuple[int, JsonObject]]:
    """Nested details that carry a message of their own, with their depth, in document order.

    A detail whose children carry messages is a heading for them, such as "One or more fields
    contain incorrect values:", so only the details beneath it count.
    """

    leaves: list[tuple[int, JsonObject]] = []
    stack = [(1, child) for child in reversed(_error_children(error))]
    visited = 0
    while stack and visited < _ERROR_DETAIL_NODES:
        depth, node = stack.pop()
        visited += 1
        children = _error_children(node) if depth < _ERROR_DETAIL_DEPTH else []
        if _has_message(node) and not any(_has_message(child) for child in children):
            leaves.append((depth, node))
        stack.extend((depth + 1, child) for child in reversed(children))
    return leaves


def _operation_reason(error: JsonObject) -> tuple[str | None, str]:
    """Azure's code and message, then the most specific nested detail, as one bounded string."""

    code = _clean_text(error.get("code"), _OPERATION_CODE_LIMIT) or None
    message = _as_sentence(_clean_text(error.get("message"), _OPERATION_MESSAGE_LIMIT))
    if code and message:
        reason = f"{code}: {message}"
    else:
        reason = message or (f"{code}." if code else "")
    leaves = _error_leaves(error)
    if leaves:
        # The deepest detail is the most specific. max() keeps the first of equally deep ones.
        _, leaf = max(leaves, key=lambda item: item[0])
        detail = _as_sentence(_clean_text(leaf.get("message"), _OPERATION_MESSAGE_LIMIT))
        if detail and detail != message:
            detail_code = _clean_text(leaf.get("code"), _OPERATION_CODE_LIMIT)
            if detail_code and detail_code != code:
                detail = f"{detail_code}: {detail}"
            target = _clean_text(leaf.get("target"), _OPERATION_CODE_LIMIT)
            if target and target not in detail:
                detail = f"{detail} (target: {target})"
            others = len(leaves) - 1
            if others:
                detail = f"{detail} (+{others} more detail{'' if others == 1 else 's'})"
            reason = f"{reason} Detail: {detail}".strip()
    return code, _bounded(reason, _OPERATION_REASON_LIMIT)


def _operation_failure(
    *, resource_url: str, poll_url: str, state: str, payload: object
) -> UpstreamError:
    error = _operation_error(payload)
    code, reason = _operation_reason(error) if error is not None else (None, "")
    if reason:
        message = f"{_OPERATION_FAILED} ({state}). {reason}"
    else:
        message = (
            f"{_OPERATION_FAILED} ({state}) and Azure returned no reason. "
            "Check the Azure activity log for this resource."
        )
    return UpstreamError(
        message,
        details={
            "url": resource_url,
            "pollUrl": poll_url,
            "status": state,
            "code": code,
            "reason": reason or None,
        },
        summary=_OPERATION_FAILED,
    )


def _request_failure_message(
    summary: str, response: httpx.Response | None, *, sensitive: bool
) -> str:
    """Why Azure refused a request: its HTTP status and, when Azure gave one, its reason.

    The reason goes through the same extraction, bounds and policy-markup redaction as a failed
    operation's. A sensitive request's message stays the bare summary, because a credential
    response must never be reflected in an error.
    """

    if sensitive or response is None:
        return summary
    error = _operation_error(_json_body(response))
    _, reason = _operation_reason(error) if error is not None else (None, "")
    status = f"HTTP {response.status_code}"
    return f"{summary} ({status}). {reason}" if reason else f"{summary} ({status})"


def _poll_url(response: httpx.Response) -> str | None:
    header = response.headers.get("Azure-AsyncOperation") or response.headers.get("Location")
    return header if isinstance(header, str) and header else None


_REDACTED_REFERENCE = "[redacted]"


def _scrub_text(value: object, redact: tuple[str, ...]) -> object:
    if not isinstance(value, str):
        return value
    for literal in redact:
        if literal:
            value = re.sub(re.escape(literal), _REDACTED_REFERENCE, value, flags=re.IGNORECASE)
    return value


def _scrubbed[ErrorT: DomainError](error: ErrorT, redact: tuple[str, ...]) -> ErrorT:
    """The same error with each literal replaced wherever Azure's text repeated it."""

    return type(error)(
        str(_scrub_text(error.message, redact)),
        details={key: _scrub_text(value, redact) for key, value in error.details.items()},
        summary=str(_scrub_text(error.summary, redact)),
    )


class ArmClient:
    """Thin ARM transport: token acquisition, retry, paging, and typed error mapping."""

    def __init__(
        self,
        credential: AsyncTokenCredential,
        *,
        client: httpx.AsyncClient | None = None,
        base_url: str = ARM_BASE_URL,
        scope: str | None = None,
        sleep: Any = asyncio.sleep,
    ) -> None:
        self._credential = credential
        self._base_url = base_url.rstrip("/")
        profiles = (cloud_profile("commercial"), cloud_profile("government"))
        profile = next(
            (profile for profile in profiles if profile.arm_endpoint == self._base_url), None
        )
        if profile is None or (scope is not None and scope != profile.arm_scope):
            raise ValueError("ARM endpoint and token scope must match a supported Azure cloud")
        self._scope = profile.arm_scope
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=10.0))
        self._owns_client = client is None
        self._sleep = sleep

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.close()

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def require_cloud(self, cloud: AzureCloud) -> None:
        if cloud_profile(cloud).arm_endpoint != self._base_url:
            raise ValueError("ARM transport does not match the resource's Azure cloud")

    async def caller_object_id(self) -> str | None:
        """The object ID of the identity MOSAIC calls Azure with.

        Read from the ``oid`` claim of MOSAIC's own access token. This cannot come from Bicep: the
        API's app settings are an input to the web app that owns the identity, so injecting the
        principal ID there would be circular. The token is not verified because MOSAIC issued the
        request for it and only uses the value to build a role-assignment command for an operator.
        """

        try:
            token = await self._credential.get_token(self._scope)
            claims = jwt.decode(token.token, options={"verify_signature": False})
        except (ClientAuthenticationError, jwt.PyJWTError, ValueError):
            return None
        object_id = claims.get("oid")
        return object_id if isinstance(object_id, str) and object_id else None

    async def _authorization_header(self) -> str:
        try:
            token = await self._credential.get_token(self._scope)
        except ClientAuthenticationError:
            raise UpstreamAuthorizationError(
                "MOSAIC could not acquire an Azure Resource Manager token",
                details={"reason": "Authentication failed for the selected Azure connection"},
            ) from None
        return f"Bearer {token.token}"

    @staticmethod
    def _retry_delay(response: httpx.Response, attempt: int) -> float:
        header = response.headers.get("Retry-After")
        if header:
            try:
                return min(float(header), MAX_RETRY_DELAY_SECONDS)
            except ValueError:
                pass
        return min(2.0**attempt, MAX_RETRY_DELAY_SECONDS)

    @staticmethod
    def _upstream_detail(response: httpx.Response) -> str:
        try:
            payload = response.json()
        except ValueError:
            return response.reason_phrase or f"HTTP {response.status_code}"
        error = payload.get("error") if isinstance(payload, dict) else None
        if isinstance(error, dict):
            message = error.get("message")
            if isinstance(message, str) and message:
                return message
        return response.reason_phrase or f"HTTP {response.status_code}"

    @staticmethod
    def _upstream_code(response: httpx.Response) -> str | None:
        """The machine-readable ARM error code, which is far steadier than its message text."""

        try:
            payload = response.json()
        except ValueError:
            return None
        error = payload.get("error") if isinstance(payload, dict) else None
        if isinstance(error, dict):
            code = error.get("code")
            if isinstance(code, str) and code:
                return code
        return None

    async def request(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        allow_not_found: bool = False,
    ) -> httpx.Response | None:
        return await self._send("GET", url, params=params, allow_not_found=allow_not_found)

    def _absolute(self, url: str) -> str:
        try:
            target = httpx.URL(url)
            origin = httpx.URL(self._base_url)
            if (
                target.username or target.password or target.fragment
                or (target.is_absolute_url and (
                    target.scheme != origin.scheme or target.host != origin.host
                    or target.port != origin.port
                ))
                or (
                    not target.is_absolute_url
                    and (not url.startswith("/") or url.startswith("//"))
                )
            ):
                raise ValueError
        except (httpx.InvalidURL, ValueError):
            raise UpstreamError(
                "Azure returned an untrusted ARM continuation or operation URL"
            ) from None
        return str(target) if target.is_absolute_url else f"{self._base_url}{url}"

    async def _send(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, str] | None = None,
        json: JsonObject | None = None,
        if_match: str | None = None,
        if_none_match: str | None = None,
        allow_not_found: bool = False,
        sensitive: bool = False,
        return_client_errors: bool = False,
        retry: bool = True,
    ) -> httpx.Response | None:
        """Send one ARM request with the shared retry policy and typed error mapping.

        A refused request says why. A 4xx the mapping does not treat specially, or a 429 or 5xx
        that outlasts the retries, raises with its HTTP status and Azure's reason in the message.
        The 401/403, 404 and 412 mappings keep their fixed messages, because the console keys
        remediation off them. A sensitive request's message never carries Azure's text.

        ``return_client_errors`` hands a 4xx the mapping does not treat specially back to the
        caller. Polling needs it: a failed operation can answer its Location URL with a 4xx whose
        body says why, and that reason is the point of the error the poller raises.
        """

        target = self._absolute(url)
        last_error: str = "unknown error"
        last_response: httpx.Response | None = None
        attempts = MAX_ATTEMPTS if retry else 1
        for attempt in range(attempts):
            headers = {
                "Authorization": await self._authorization_header(),
                "Accept": "application/json",
            }
            if if_match is not None:
                headers["If-Match"] = if_match
            if if_none_match is not None:
                headers["If-None-Match"] = if_none_match
            try:
                response = await self._client.request(
                    method, target, params=params, json=json, headers=headers,
                    follow_redirects=False,
                )
            except httpx.HTTPError as error:
                last_error = "Credential request transport failure" if sensitive else str(error)
                if attempt == attempts - 1:
                    failure = UpstreamError(
                        "MOSAIC could not reach Azure Resource Manager",
                        details={"url": target, "method": method, "reason": last_error},
                    )
                    if sensitive:
                        raise failure from None
                    raise failure from error
                await self._sleep(min(2.0**attempt, MAX_RETRY_DELAY_SECONDS))
                continue

            if 300 <= response.status_code < 400:
                raise UpstreamError("Azure Resource Manager redirects are not permitted")
            if response.status_code in {401, 403}:
                raise UpstreamAuthorizationError(
                    "MOSAIC's identity is not authorized for this Azure resource",
                    details={
                        "url": target,
                        "method": method,
                        "statusCode": response.status_code,
                        "reason": "Access denied" if sensitive else self._upstream_detail(response),
                    },
                )
            if response.status_code == 404:
                if allow_not_found:
                    return None
                raise UpstreamNotFoundError(
                    "The Azure resource was not found",
                    details={
                        "url": target,
                        "method": method,
                        "statusCode": response.status_code,
                        "reason": (
                            "Resource not found" if sensitive else self._upstream_detail(response)
                        ),
                    },
                )
            if response.status_code == 412:
                raise UpstreamConflictError(
                    "The Azure resource changed since MOSAIC last read it",
                    details={
                        "url": target,
                        "method": method,
                        "statusCode": response.status_code,
                        "reason": (
                            "Resource changed" if sensitive else self._upstream_detail(response)
                        ),
                    },
                )
            if response.status_code == 429 or response.status_code >= 500:
                last_response = response
                last_error = (
                    f"Credential request returned HTTP {response.status_code}"
                    if sensitive else self._upstream_detail(response)
                )
                if attempt == attempts - 1:
                    break
                delay = self._retry_delay(response, attempt)
                logger.warning(
                    "arm_request_retry",
                    url=target,
                    method=method,
                    status_code=response.status_code,
                    delay_seconds=delay,
                )
                await self._sleep(delay)
                continue
            if response.status_code >= 400:
                if return_client_errors:
                    return response
                raise UpstreamError(
                    _request_failure_message(_REQUEST_REJECTED, response, sensitive=sensitive),
                    details={
                        "url": target,
                        "method": method,
                        "statusCode": response.status_code,
                        "code": None if sensitive else self._upstream_code(response),
                        "reason": (
                            "Credential request rejected"
                            if sensitive else self._upstream_detail(response)
                        ),
                    },
                    summary=_REQUEST_REJECTED,
                )
            return response

        raise UpstreamError(
            _request_failure_message(_NO_USABLE_RESPONSE, last_response, sensitive=sensitive),
            details={
                "url": target, "method": method, "reason": last_error,
                "statusCode": last_response.status_code if last_response is not None else None,
            },
            summary=_NO_USABLE_RESPONSE,
        )

    async def post_sensitive(
        self, url: str, *, params: dict[str, str]
    ) -> JsonObject:
        """Read ARM credentials without reflecting response content in errors or diagnostics."""

        response = await self._send("POST", url, params=params, sensitive=True)
        if response is None:
            raise UpstreamError("Azure did not return the requested credentials")
        try:
            payload = response.json()
        except ValueError:
            raise UpstreamError("Azure returned an invalid credential response") from None
        if not isinstance(payload, dict):
            raise UpstreamError("Azure returned an invalid credential response")
        return payload

    async def post_action(self, url: str, *, params: dict[str, str]) -> None:
        """Run an ARM action that answers with no content, such as regenerating a key.

        Sent as sensitive, so nothing Azure answers reaches an error message or a log line.
        """

        await self._send("POST", url, params=params, sensitive=True)

    async def get(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        allow_not_found: bool = False,
        require_object: bool = False,
    ) -> JsonObject | None:
        response = await self.request(url, params=params, allow_not_found=allow_not_found)
        if response is None:
            return None
        try:
            payload = response.json()
        except ValueError as error:
            raise UpstreamError(
                "Azure Resource Manager returned a response MOSAIC could not parse",
                details={"url": url},
            ) from error
        if require_object and not isinstance(payload, dict):
            raise UpstreamError("Azure returned an invalid collection; retry the read")
        return payload if isinstance(payload, dict) else {"value": payload}

    async def list(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        allow_not_found: bool = False,
        max_pages: int = 50,
        require_complete: bool = False,
        allow_initial_absence: bool = False,
    ) -> list[JsonObject]:
        items: list[JsonObject] = []
        next_url: str | None = url
        next_params = params
        pages = 0
        while next_url and pages < max_pages:
            payload = await self.get(
                next_url, params=next_params, allow_not_found=allow_not_found,
                **({"require_object": True} if require_complete else {}),
            )
            if payload is None:
                if allow_initial_absence and pages == 0:
                    return []
                if require_complete:
                    raise UpstreamError("Azure returned an incomplete collection; retry the read")
                return items
            values = payload.get("value")
            if require_complete and (
                not isinstance(values, list) or any(not isinstance(item, dict) for item in values)
            ):
                raise UpstreamError("Azure returned an invalid collection; retry the read")
            if isinstance(values, list):
                items.extend(item for item in values if isinstance(item, dict))
            link = payload.get("nextLink")
            if require_complete and link is not None and not isinstance(link, str):
                raise UpstreamError("Azure returned an invalid collection continuation")
            next_url = link if isinstance(link, str) and link else None
            next_params = None
            pages += 1
        if next_url:
            logger.warning("arm_paging_truncated", url=url, pages=pages)
            if require_complete:
                raise UpstreamError("Azure returned an incomplete collection; retry the read")
        return items

    async def _await_operation(
        self, response: httpx.Response, *, resource_url: str, redact: tuple[str, ...] = ()
    ) -> None:
        """Poll an Azure long-running operation to completion.

        Until Azure finishes a write, the write has not happened. Treating it as done would make
        the *next* plan step fail against a resource that does not exist, or report an update as
        applied while the resource still holds its previous content, and the reported cause would
        be the wrong step entirely.

        Azure says a write is still running with a poll header, on a create's 201 or an accepted
        202 and also on an update's 200. The 2024-05-01 contract answers both a create and an
        update of a policy fragment or an API with ``Azure-AsyncOperation`` and ``Location``.

        The two polling styles are handled together. An ``Azure-AsyncOperation`` endpoint answers
        200 with a ``status`` body throughout, so completion is decided by that status and never by
        the response code. A ``Location`` endpoint answers 202 while running and then returns the
        resource itself, which carries no operation status at all.

        A failure says why. API Management validates some writes only after accepting them: a
        policy fragment whose ``set-backend-service`` names a backend that does not exist is
        answered 201, or 200 when it replaces an existing fragment, and its Location poll then
        reports ``Failed`` with a ValidationError naming the element, line and column. The error's
        code, message and most specific nested detail go into the raised message, because that
        message is what a publish run shows. A failed poll with no error body is reported by its
        terminal state. No further read is made to find a reason: after a failed create the
        resource does not exist, after a failed update it still holds its previous content, and
        the activity log needs subscription-scope access MOSAIC is not granted.
        """

        poll_url = _poll_url(response)
        if not poll_url:
            return
        poll_url = self._absolute(poll_url)
        delay = self._poll_delay(response, DEFAULT_POLL_DELAY_SECONDS)
        for _ in range(MAX_POLL_ATTEMPTS):
            await self._sleep(delay)
            polled = await self._send(
                "GET", poll_url, allow_not_found=True, return_client_errors=True
            )
            if polled is None:
                return
            payload = _json_body(polled)
            state = _operation_status(payload)
            if state.casefold() in _FAILED_OPERATION_STATES or polled.status_code >= 400:
                failure = _operation_failure(
                    resource_url=resource_url,
                    poll_url=poll_url,
                    state=(
                        _clean_text(state, _OPERATION_CODE_LIMIT)
                        or f"HTTP {polled.status_code}"
                    ),
                    payload=payload,
                )
                if redact:
                    failure = _scrubbed(failure, redact)
                logger.warning(
                    "arm_operation_failed",
                    url=resource_url,
                    poll_url=poll_url,
                    status=failure.details["status"],
                    code=failure.details["code"],
                    reason=failure.details["reason"],
                )
                raise failure
            if state.casefold() in _TERMINAL_OPERATION_STATES:
                return
            if not state and polled.status_code != 202:
                return
            delay = self._poll_delay(polled, delay)

        raise UpstreamError(
            "The Azure operation did not complete in time",
            details={"url": resource_url, "pollUrl": poll_url},
        )

    @staticmethod
    def _poll_delay(response: httpx.Response, fallback: float) -> float:
        header = response.headers.get("Retry-After")
        if header:
            try:
                return min(float(header), MAX_RETRY_DELAY_SECONDS)
            except ValueError:
                pass
        return min(fallback, MAX_RETRY_DELAY_SECONDS)

    async def put(
        self,
        url: str,
        payload: JsonObject,
        *,
        params: dict[str, str] | None = None,
        if_match: str | None = None,
        redact: tuple[str, ...] = (),
        retry: bool = True,
    ) -> JsonObject | None:
        """Create or replace a resource. Idempotent, so the shared retry policy is safe.

        A write Azure answers with a poll header is waited for, whatever its 2xx status. A 200
        without one finished synchronously and costs no further request. Creation-only callers
        without conditional-create support set ``retry=False`` to avoid replaying an uncertain
        upsert. Poll reads still use the shared retry policy. ``redact`` names literals,
        such as a Key Vault secret identifier the payload carries, that must not reach an error
        message or a log line even when Azure repeats them in its reason for refusing the write.
        """

        try:
            response = await self._send(
                "PUT", url, params=params, json=payload, if_match=if_match, retry=retry
            )
            if response is None:
                return None
            if response.status_code in _POLLED_WRITE_STATUSES and _poll_url(response):
                await self._await_operation(
                    response, resource_url=self._absolute(url), redact=redact
                )
        except DomainError as error:
            if not redact:
                raise
            raise _scrubbed(error, redact) from None
        try:
            body = response.json()
        except ValueError:
            return None
        return body if isinstance(body, dict) else None

    async def put_create_status(
        self, url: str, payload: JsonObject, *, params: dict[str, str], create_only: bool
    ) -> int:
        """Return the original result, without replaying an uncertain ownership write."""
        response = await self._send(
            "PUT", url, params=params, json=payload, retry=False,
            if_none_match="*" if create_only else None,
        )
        if response is None or response.status_code not in {200, 201}:
            raise UpstreamError("API Management did not confirm the create outcome.")
        if _poll_url(response):
            await self._await_operation(response, resource_url=self._absolute(url))
        return response.status_code

    async def write_once(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, str],
        json: JsonObject | None = None,
        if_match: str | None = None,
        if_none_match: str | None = None,
    ) -> int | None:
        """Send one conditional write once, and return the status it was first answered with.

        A long-running operation isn't waited for, so an error is always about the write itself and
        never about a later poll. ``None`` means that there was nothing to delete.
        """

        response = await self._send(
            method, url, params=params, json=json, if_match=if_match, if_none_match=if_none_match,
            allow_not_found=method == "DELETE", retry=False,
        )
        return None if response is None else response.status_code

    async def delete(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        if_match: str | None = None,
    ) -> bool:
        """Remove a resource. Returns whether it was there to remove.

        A 404 is success, not an error: rollback and unpublish both need deleting something already
        gone to be a no-op rather than a failure that masks the real one.
        """

        response = await self._send(
            "DELETE", url, params=params, if_match=if_match, allow_not_found=True
        )
        if response is None:
            return False
        if response.status_code == 202:
            await self._await_operation(response, resource_url=self._absolute(url))
        return response.status_code != 204


class ApimClient:
    """API Management reads. Every method on this class is read-only by construction."""

    def __init__(self, arm: ArmClient, resource: ApimResourceId) -> None:
        arm.require_cloud(resource.azure_cloud)
        self._arm = arm
        self._resource = resource
        self._base = resource.canonical
        self._params = {"api-version": APIM_API_VERSION}
        self._mcp_params = {"api-version": APIM_MCP_API_VERSION}

    @property
    def resource(self) -> ApimResourceId:
        return self._resource

    async def get_service(self) -> JsonObject | None:
        return await self._arm.get(self._base, params=self._params, allow_not_found=True)

    async def effective_permissions(self) -> list[JsonObject] | None:
        url = f"{self._base}/providers/Microsoft.Authorization/permissions"
        try:
            return await self._arm.list(
                url,
                params={"api-version": AUTHORIZATION_API_VERSION},
                allow_not_found=True,
            )
        except (UpstreamAuthorizationError, UpstreamError):
            return None

    async def _collection(
        self, segment: str, *, strict: bool = False, allow_initial_absence: bool = False,
        **extra: str,
    ) -> list[JsonObject]:
        return await self._arm.list(
            f"{self._base}/{segment}",
            params={**self._params, **extra},
            allow_not_found=not strict or allow_initial_absence,
            require_complete=strict,
            allow_initial_absence=allow_initial_absence,
        )

    async def list_apis(self) -> list[JsonObject]:
        return await self._collection("apis")

    async def list_self_hosted_gateways(self) -> list[JsonObject]:
        return await self._arm.list(
            f"{self._base}/gateways", params=self._params, require_complete=True
        )

    async def get_self_hosted_gateway(self, name: str) -> JsonObject | None:
        return await self._sub_resource(f"gateways/{self_hosted_gateway_segment(name)}")

    async def list_gateway_apis(self, gateway_name: str) -> list[JsonObject]:
        name = self_hosted_gateway_segment(gateway_name)
        return await self._arm.list(
            f"{self._base}/gateways/{name}/apis", params=self._params, require_complete=True
        )

    async def get_gateway_api(self, gateway_name: str, api_name: str) -> JsonObject | None:
        """The API's link to a self-hosted gateway, or None when the gateway doesn't serve it.

        Azure answers 405 to a GET of one link, so this finds it in the gateway's own list. A
        gateway that no longer exists serves nothing.
        """

        name = self_hosted_gateway_segment(gateway_name)
        links = await self._arm.list(
            f"{self._base}/gateways/{name}/apis", params=self._params,
            allow_not_found=True, allow_initial_absence=True, require_complete=True,
        )
        return next(
            (link for link in links if str(link.get("name")).casefold() == api_name.casefold()),
            None,
        )

    async def list_operations(
        self, api_name: str, *, strict: bool = False, allow_initial_absence: bool = False,
    ) -> list[JsonObject]:
        return await self._collection(
            f"apis/{api_name}/operations", strict=strict,
            allow_initial_absence=allow_initial_absence,
        )

    async def list_api_products(self, api_name: str, *, strict: bool = False) -> list[JsonObject]:
        return await self._collection(
            f"apis/{api_name}/products", strict=strict, allow_initial_absence=strict,
        )

    async def list_products(self) -> list[JsonObject]:
        return await self._collection("products")

    async def list_product_apis(self, product_name: str) -> list[JsonObject]:
        return await self._collection(f"products/{product_name}/apis")

    async def list_subscriptions(self) -> list[JsonObject]:
        return await self._collection("subscriptions")

    async def list_users(self) -> list[JsonObject]:
        return await self._collection("users")

    async def list_user_groups(self, user_name: str) -> list[JsonObject]:
        return await self._collection(f"users/{user_name}/groups")

    async def list_groups(self) -> list[JsonObject]:
        return await self._collection("groups")

    async def list_group_users(self, group_name: str) -> list[JsonObject]:
        return await self._collection(f"groups/{group_name}/users")

    async def list_backends(self) -> list[JsonObject]:
        return await self._collection("backends")

    async def list_named_values(self) -> list[JsonObject]:
        return await self._collection("namedValues")

    @staticmethod
    def _is_unsupported_version(error: UpstreamError) -> bool:
        if error.details.get("statusCode") not in {400, 404}:
            return False
        code = str(error.details.get("code") or "").casefold()
        if code in _UNSUPPORTED_VERSION_CODES:
            return True
        reason = str(error.details.get("reason") or "").casefold()
        return any(marker in reason for marker in _UNSUPPORTED_VERSION_MARKERS)

    async def _mcp_collection(self, segment: str, **extra: str) -> list[JsonObject]:
        """Read an MCP sub-resource on the preview contract.

        A service that does not implement the preview version raises
        ``UpstreamUnsupportedError`` so the caller can record an absent capability. Every other
        failure propagates unchanged, because "MOSAIC could not read this" and "this gateway has no
        MCP servers" must never collapse into the same answer.
        """

        try:
            return await self._arm.list(
                f"{self._base}/{segment}",
                params={**self._mcp_params, **extra},
                allow_not_found=True,
            )
        except UpstreamError as error:
            if self._is_unsupported_version(error):
                raise UpstreamUnsupportedError(
                    "This API Management service does not support MCP servers",
                    details={
                        "apiVersion": APIM_MCP_API_VERSION,
                        "reason": error.details.get("reason"),
                    },
                ) from error
            raise

    async def list_mcp_servers(self) -> list[JsonObject]:
        return await self._mcp_collection("apis", **{"$filter": "type eq 'mcp'"})

    async def list_mcp_tools(self, mcp_server_name: str) -> list[JsonObject]:
        return await self._mcp_collection(f"apis/{mcp_server_name}/tools")

    async def list_policy_fragments(self) -> list[JsonObject]:
        return await self._collection("policyFragments")

    async def _policy_value(self, path: str, *, strict: bool = False) -> str | None:
        payload = await self._arm.get(
            path,
            params={**self._params, "format": "rawxml"},
            allow_not_found=True,
        )
        if payload is None:
            return None
        properties = payload.get("properties")
        value = properties.get("value") if isinstance(properties, dict) else None
        if strict and (not isinstance(value, str) or not value.strip()):
            raise UpstreamError("API Management returned unreadable policy evidence")
        return value if isinstance(value, str) else None

    async def get_service_policy(self, *, strict: bool = False) -> str | None:
        return await self._policy_value(f"{self._base}/policies/policy", strict=strict)

    async def get_api_policy(self, api_name: str, *, strict: bool = False) -> str | None:
        return await self._policy_value(
            f"{self._base}/apis/{api_name}/policies/policy", strict=strict
        )

    async def get_product_policy(self, product_name: str, *, strict: bool = False) -> str | None:
        return await self._policy_value(
            f"{self._base}/products/{product_name}/policies/policy", strict=strict
        )

    async def get_operation_policy(
        self, api_name: str, operation_name: str, *, strict: bool = False
    ) -> str | None:
        return await self._policy_value(
            f"{self._base}/apis/{api_name}/operations/{operation_name}/policies/policy",
            strict=strict,
        )

    async def get_policy_fragment(self, name: str, *, strict: bool = False) -> str | None:
        return await self._policy_value(f"{self._base}/policyFragments/{name}", strict=strict)

    async def _sub_resource(self, segment: str) -> JsonObject | None:
        return await self._arm.get(
            f"{self._base}/{segment}", params=self._params, allow_not_found=True
        )

    async def get_api(self, name: str) -> JsonObject | None:
        return await self._sub_resource(f"apis/{name}")

    async def get_api_operation(self, api_name: str, name: str) -> JsonObject | None:
        return await self._sub_resource(f"apis/{api_name}/operations/{name}")

    async def get_backend(self, name: str) -> JsonObject | None:
        return await self._sub_resource(f"backends/{name}")

    async def get_named_value(self, name: str) -> JsonObject | None:
        """A named value's metadata. A secret's value is never part of this read.

        MOSAIC never calls ``listValue``, the action that would return it.
        """

        return await self._sub_resource(f"namedValues/{name}")

    async def get_client_certificate(self, certificate_id: str) -> JsonObject | None:
        """A client certificate's metadata: its subject, expiry and Key Vault status.

        API Management never returns the private key from this read.
        """

        return await self._sub_resource(f"certificates/{certificate_id}")

    async def get_product(self, name: str) -> JsonObject | None:
        return await self._sub_resource(f"products/{name}")

    async def get_subscription(self, name: str) -> JsonObject | None:
        return await self._sub_resource(f"subscriptions/{name}")

    async def get_policy_fragment_resource(self, name: str) -> JsonObject | None:
        return await self._sub_resource(f"policyFragments/{name}")

    async def get_mcp_api(self, name: str) -> JsonObject | None:
        """Read an API of any type on the preview contract, which also describes MCP servers."""

        return await self._arm.get(
            f"{self._base}/apis/{name}", params=self._mcp_params, allow_not_found=True
        )

    async def list_mcp_api_operations(self, name: str) -> list[JsonObject]:
        return await self._arm.list(
            f"{self._base}/apis/{name}/operations",
            params=self._mcp_params, require_complete=True,
        )

    async def get_mcp_api_policy(self, api_name: str, *, strict: bool = False) -> str | None:
        payload = await self._arm.get(
            f"{self._base}/apis/{api_name}/policies/policy",
            params={**self._mcp_params, "format": "rawxml"},
            allow_not_found=True,
        )
        if payload is None:
            return None
        properties = payload.get("properties")
        value = properties.get("value") if isinstance(properties, dict) else None
        if strict and (not isinstance(value, str) or not value.strip()):
            raise UpstreamError("API Management returned an invalid MCP policy.")
        return value if isinstance(value, str) else None

    async def get_logger(self, name: str) -> JsonObject | None:
        return await self._sub_resource(f"loggers/{name}")

    async def get_api_diagnostic(self, api_name: str, name: str) -> JsonObject | None:
        """Read an API's diagnostic on the contract that describes its LLM log settings."""

        return await self._arm.get(
            f"{self._base}/apis/{api_name}/diagnostics/{name}",
            params={"api-version": APIM_LLM_DIAGNOSTIC_API_VERSION},
            allow_not_found=True,
        )

    async def get_diagnostic(self, name: str) -> JsonObject | None:
        """Read the service's diagnostic, set for All APIs, which an API without its own uses."""

        return await self._arm.get(
            f"{self._base}/diagnostics/{name}",
            params={"api-version": APIM_LLM_DIAGNOSTIC_API_VERSION},
            allow_not_found=True,
        )

    async def list_diagnostic_settings(self) -> list[JsonObject]:
        """The service's Azure Monitor diagnostic settings: where its resource logs are sent."""

        return await self._arm.list(
            f"{self._base}/providers/Microsoft.Insights/diagnosticSettings",
            params={"api-version": DIAGNOSTIC_SETTINGS_API_VERSION},
            allow_not_found=True,
        )
