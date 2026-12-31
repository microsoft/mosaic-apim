"""Anthropic's usage and cost figures for one workspace and month, as billing template rows.

It reads two reports of Anthropic's Usage and Cost Analytics API, which is in beta: tokens from
``/analytics/usage`` and dollars from ``/analytics/cost``. Any credential that can read them can
also manage the whole Anthropic organization. So this builds only those two requests, sends them
only to Anthropic's own host, and never asks who made a call.

What the reports hold is from
https://platform.claude.com/docs/en/manage-claude/usage-cost-analytics-api and its API reference,
read 28 December 2026.
"""

import asyncio
import csv
import io
import re
from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

from mosaic_api.billing_pricing import (
    MOSAIC_TEMPLATE_SCHEMA_VERSION,
    BillingUsageCategory,
    parse_source_month,
)
from mosaic_api.errors import UpstreamError, ValidationError
from mosaic_api.integrations.anthropic import ANTHROPIC_CLOUD, ANTHROPIC_ORIGIN

_REPORTS = f"{ANTHROPIC_ORIGIN}/v1/organizations/analytics"
_HEADERS = {
    "anthropic-version": "2026-10-21",
    "anthropic-beta": "analytics-usage-cost-2026-08-24",
    "Accept": "application/json",
}
# What tells one price from another. The API takes five at most, besides kinds of cost and token.
_DIMENSIONS = ("model", "service_tier", "context_window", "inference_geo", "speed")
_PAGE_ROWS, _MOST_PAGES = 1000, 100
# A page's cursor expires when Anthropic refreshes the figures, and reading starts again.
_READS = 3
_WAITS, LONGEST_WAIT_SECONDS = 3, 60
_REQUEST_ID = re.compile(r"req_[A-Za-z0-9]{1,64}")

_FIRST_DAY = date(2026, 1, 1)
# The API reference says a month's figures can change until about this long after it ends. The guide
# names no day from which they're final.
_SETTLES_AFTER = timedelta(days=7)

_TOKENS = "tokens"
_CATEGORIES: dict[str, BillingUsageCategory] = {
    "uncached_input_tokens": "inputTokens",
    "cache_read_input_tokens": "cachedInputTokens",
    "cache_creation.ephemeral_5m_input_tokens": "cacheWriteTokens",
    "cache_creation.ephemeral_1h_input_tokens": "cacheWriteTokens",
    "output_tokens": "outputTokens",
}
_OTHER_CHARGES = {
    "web_search": "Web search. It's billed for each search, not for tokens.",
    "code_execution": "Code execution. It's billed for its time, not for tokens.",
    "session_usage": "Managed agent sessions. They're billed for their time, not for tokens.",
}
# Then the kind Anthropic named. One of tokens ends in "tokens", and any other in "charge".
_NEW_KIND = "MOSAIC has no price for Anthropic's "
_NO_CHARGE = "Anthropic reported these tokens without a cost."

_COLUMNS = (
    "schema_version",
    "provider",
    "pricing_cloud",
    "source_month",
    "source_account_id",
    "publisher",
    "model",
    "service_tier",
    "routing_mode",
    "usage_category",
    "usage_quantity",
    "usage_unit",
    "currency",
    "eligible_cost_usd",
    "excluded_cost_usd",
    "excluded_reason",
)


@dataclass(frozen=True)
class _Caller:
    """Who asks, and how. The credential never shows in a ``repr``."""

    http: httpx.AsyncClient
    credential: str = field(repr=False)
    longest_wait: float
    hints: Mapping[int, str]


@dataclass(frozen=True)
class Combination:
    """The calls that Anthropic prices alike, as far as its reports can tell them apart."""

    model: str | None
    service_tier: str | None
    context_window: str | None
    inference_geo: str | None
    speed: str | None


@dataclass(frozen=True)
class Line:
    """One kind of token, or one other charge, for one combination."""

    combination: Combination
    kind: str
    tokens: int
    charged: Decimal
    at_list_price: Decimal
    # Why it can't be part of a price. None when it can.
    left_out: str | None


@dataclass(frozen=True)
class MonthFigures:
    workspace_id: str
    month: str
    refreshed_at: datetime
    lines: tuple[Line, ...]


@dataclass
class _Cost:
    charged: Decimal = field(default_factory=Decimal)
    at_list_price: Decimal = field(default_factory=Decimal)


def settles_on(month: str) -> date:
    """The day from which a month's figures are unlikely to change."""

    return parse_source_month(month)[1] + timedelta(days=1) + _SETTLES_AFTER


def reported_month(month: str) -> tuple[date, date]:
    """A month's first and last day, if Anthropic's reports go back that far."""

    first, last = parse_source_month(month)
    if first < _FIRST_DAY:
        raise ValidationError("Anthropic's reports start in January 2026.")
    return first, last


def _caller(
    http: httpx.AsyncClient,
    credential: str,
    longest_wait: float,
    hints: Mapping[int, str] | None,
) -> _Caller:
    if not credential or not all("!" <= character <= "~" for character in credential):
        # An HTTP client's error for one of these would quote it.
        raise ValidationError("The Anthropic credential is empty, or has a space or line break.")
    return _Caller(http, credential, longest_wait, {**_HINTS, **(hints or {})})


def _asked(workspace_id: str, month: str, rows: int) -> dict[str, list[tuple[str, str]]]:
    """What each report is asked. This is everything MOSAIC ever asks them."""

    first, last = reported_month(month)
    asked = [
        ("starting_at", f"{first}T00:00:00Z"),
        ("ending_at", f"{last + timedelta(days=1)}T00:00:00Z"),
        ("workspace_ids[]", workspace_id),
        *(("group_by[]", name) for name in _DIMENSIONS),
        ("limit", str(rows)),
    ]
    split = [("group_by[]", "cost_type"), ("group_by[]", "token_type")]
    return {"usage": asked, "cost": [*asked, *split]}


async def has_figures(
    http: httpx.AsyncClient,
    credential: str,
    *,
    workspace_id: str,
    month: str,
    longest_wait: float = LONGEST_WAIT_SECONDS,
    hints: Mapping[int, str] | None = None,
) -> bool:
    """Ask for one row of each report. It raises when the credential can't read them."""

    caller = _caller(http, credential, longest_wait, hints)
    found = False
    for report, asked in _asked(workspace_id, month, 1).items():
        reply = await _get(caller, report, asked)
        if reply is None or not isinstance(reply.get("data"), list):
            raise _unreadable(report)
        found = found or bool(reply["data"])
    return found


async def read_month(
    http: httpx.AsyncClient,
    credential: str,
    *,
    workspace_id: str,
    month: str,
    longest_wait: float = LONGEST_WAIT_SECONDS,
    hints: Mapping[int, str] | None = None,
) -> MonthFigures:
    """Read a complete month of one workspace, or say why its figures can't be used.

    ``hints`` says what an answer of Anthropic's means to a caller that didn't sign in by hand.
    """

    caller = _caller(http, credential, longest_wait, hints)
    asked = _asked(workspace_id, month, _PAGE_ROWS)
    first, last = parse_source_month(month)
    end = datetime.combine(last + timedelta(days=1), datetime.min.time(), UTC)
    for _ in range(_READS):
        usage, usage_until = await _read(caller, "usage", asked["usage"])
        cost, cost_until = await _read(caller, "cost", asked["cost"])
        if usage_until is None or cost_until is None:
            raise UpstreamError(
                f"Anthropic has no figures for {first:%B %Y} yet. That isn't the same as no usage. "
                "Try again in a day."
            )
        until = min(usage_until, cost_until)
        if until < end:
            raise UpstreamError(
                f"Anthropic's figures for {first:%B %Y} go only up to {until.day} "
                f"{until:%B %Y, %H:%M} UTC. Try again in a day."
            )
        # A cost belongs only to the tokens it was worked out from.
        if usage_until == cost_until:
            break
    else:
        raise UpstreamError(
            "Anthropic gave tokens and costs from different refreshes of its figures each time, so "
            "they can't be put together. Try again in a few hours."
        )
    if not usage and not cost:
        raise UpstreamError(reports_nothing(month))
    return MonthFigures(workspace_id, month, until, tuple(_lines(usage, cost)))


def reports_nothing(month: str) -> str:
    return (
        f"Anthropic reports nothing for this workspace in {parse_source_month(month)[0]:%B %Y}. It "
        "gives the same answer for a workspace ID it doesn't know, so check the ID."
    )


async def _read(
    caller: _Caller, report: str, asked: Sequence[tuple[str, str]]
) -> tuple[list[Mapping[str, Any]], datetime | None]:
    """Every row of a report, and the refresh of Anthropic's figures that they come from."""

    for _ in range(_READS):
        rows: list[Mapping[str, Any]] = []
        refresh: datetime | None = None
        page: str | None = None
        for number in range(_MOST_PAGES):
            cursor = [("page", page)] if page else []
            reply = await _get(caller, report, [*asked, *cursor])
            if reply is None:
                break
            try:
                rows += [_row(item) for item in reply["data"]]
                said = reply["data_refreshed_at"]
                at = None if said is None else datetime.fromisoformat(said).astimezone(UTC)
                page = _next_page(reply["has_more"], reply["next_page"])
            except (KeyError, TypeError, ValueError):
                raise _unreadable(report) from None
            if number and at != refresh:
                break
            refresh = at
            if page is None:
                return rows, refresh
        else:
            raise UpstreamError(f"Anthropic's {report} report has more rows than MOSAIC reads.")
    raise UpstreamError(
        f"Anthropic's {report} report kept changing while it was read. Try again in a few minutes."
    )


_HINTS = {
    400: (
        "It gives this answer to an organization with HIPAA readiness turned on, and for a month "
        "it no longer keeps."
    ),
    401: "The sign-in may have expired. Sign in again.",
    403: "The sign-in needs the org:admin scope, which only an organization's administrators get.",
    404: "This organization may not have the Usage and Cost Analytics API.",
    429: "It's getting too many requests. Try again in a few minutes.",
}


async def _get(
    caller: _Caller, report: str, asked: Sequence[tuple[str, str]]
) -> Mapping[str, Any] | None:
    """One page, or None when its cursor has expired."""

    for waits_left in range(_WAITS, -1, -1):
        try:
            reply = await caller.http.get(
                f"{_REPORTS}/{report}",
                params=list(asked),
                headers={**_HEADERS, "Authorization": f"Bearer {caller.credential}"},
                follow_redirects=False,
            )
        except httpx.HTTPError as error:
            reason = type(error).__name__
            raise UpstreamError(f"MOSAIC couldn't reach Anthropic ({reason}).") from None
        if reply.status_code != 429 or not waits_left:
            break
        asked_for = reply.headers.get("retry-after", "")
        seconds = int(asked_for) if asked_for.isdecimal() else 10
        await asyncio.sleep(min(seconds, caller.longest_wait))
    status = reply.status_code
    if status == 410:
        return None
    if status != 200:
        # Not the body, which can repeat part of a request.
        hint = caller.hints.get(status, "")
        said = [f"Anthropic answered {status} to the {report} report.", hint, request_id(reply)]
        raise UpstreamError(" ".join(filter(None, said)), details={"statusCode": status})
    try:
        page = reply.json()
    except ValueError:
        page = None
    if not isinstance(page, Mapping):
        raise _unreadable(report)
    return page


def request_id(reply: httpx.Response) -> str:
    """Says Anthropic's own number for a request, if it's one. Records keep it, so nothing else."""

    number = reply.headers.get("request-id", "")
    return f"Its request ID is {number}." if _REQUEST_ID.fullmatch(number) else ""


def _unreadable(report: str) -> UpstreamError:
    return UpstreamError(
        f"Anthropic's {report} report isn't in the form its documentation describes, so MOSAIC "
        "can't use it."
    )


def _next_page(has_more: Any, cursor: Any) -> str | None:
    """The cursor of the next page. One without the other could hide the rest of a report."""

    if has_more is True and isinstance(cursor, str) and cursor:
        return cursor
    if has_more is False and cursor is None:
        return None
    raise ValueError


def _row(item: Any) -> Mapping[str, Any]:
    if not isinstance(item, Mapping) or not isinstance(item["group"], Mapping):
        raise TypeError
    return item


def _lines(usage: Sequence[Mapping[str, Any]], cost: Sequence[Mapping[str, Any]]) -> Iterator[Line]:
    """Match each count of tokens with what it cost."""

    tokens: dict[tuple[Combination, str], int] = defaultdict(int)
    costs: dict[tuple[Combination, str], _Cost] = defaultdict(_Cost)
    report = "usage"
    try:
        for row in usage:
            counts = {**row["usage"]}
            for name, count in counts["cache_creation"].items():
                counts[f"cache_creation.{name}"] = count
            for kind in _CATEGORIES:
                tokens[_combination(row["group"]), kind] += _count(counts[kind])
        report = "cost"
        for row in cost:
            group, amounts = row["group"], row["cost"]
            if amounts["currency"] != "USD":
                raise UpstreamError("Anthropic's cost report isn't in US dollars.")
            kind = group["cost_type"] or "unnamed"
            if kind == _TOKENS:
                kind = group["token_type"] or "unnamed"
                if kind not in _CATEGORIES:
                    kind = f"{kind} tokens"
            total = costs[_combination(group), kind]
            total.charged += _dollars(amounts["amount"])
            total.at_list_price += _dollars(amounts["list_amount"])
    except (AttributeError, InvalidOperation, KeyError, TypeError, ValueError):
        raise _unreadable(report) from None
    for combination, kind in sorted({*tokens, *costs}, key=_order):
        count, total = tokens[combination, kind], costs[combination, kind]
        if count or total.charged or total.at_list_price:
            left_out = _why_left_out(combination, kind, count, total.charged)
            yield Line(combination, kind, count, total.charged, total.at_list_price, left_out)


def _order(key: tuple[Combination, str]) -> tuple[str, ...]:
    combination, kind = key
    return (*(getattr(combination, name) or "" for name in _DIMENSIONS), kind)


def _combination(group: Mapping[str, Any]) -> Combination:
    values = [group[name] for name in _DIMENSIONS]
    if not all(value is None or isinstance(value, str) for value in values):
        raise TypeError
    return Combination(*values)


def _count(value: Any) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    raise ValueError


def _dollars(cents: Any) -> Decimal:
    """Anthropic writes an amount in cents: ``"41280.000000"`` is $412.80."""

    amount = Decimal(cents) if isinstance(cents, str) else None
    if amount is None or not amount.is_finite():
        raise ValueError
    return amount / 100


def _why_left_out(of: Combination, kind: str, tokens: int, charged: Decimal) -> str | None:
    """Why a line can't be part of a price. MOSAIC's price list has one price for each model.

    A line without a speed or a prompt length counts. The reference says a value is missing where a
    row has none, so nothing suggests another price, and the script says how much this is.
    """

    if kind in _OTHER_CHARGES:
        return _OTHER_CHARGES[kind]
    if kind not in _CATEGORIES:
        return f"{_NEW_KIND}{kind}." if kind.endswith(" tokens") else f"{_NEW_KIND}{kind} charge."
    if of.model is None:
        return "Anthropic didn't say which model these tokens are for."
    # Before what makes a price another one, or the row would be added to rows that have tokens.
    if charged > 0 and not tokens:
        return "Anthropic reported this cost without tokens."
    if of.service_tier == "priority":
        return "Priority Tier. A commitment covers these tokens, and its fee isn't in the figures."
    # Also before that, or a missing charge would pass for another price.
    if charged <= 0:
        return _NO_CHARGE
    if of.service_tier != "standard":
        return f"Service tier {of.service_tier or 'not given'}. A price is for the standard tier."
    if of.speed not in {None, "standard"}:
        return f"The {of.speed} speed has its own price, and MOSAIC can't tell its calls apart."
    if of.context_window not in {None, "0-200k"}:
        return "Prompts over 200,000 tokens. MOSAIC can't tell them from shorter ones."
    return None


def not_for_tokens(left_out: str | None) -> bool:
    """Whether a line was left out because its charge is for something else, such as a search."""

    reason = left_out or ""
    return reason in _OTHER_CHARGES.values() or (
        reason.startswith(_NEW_KIND) and reason.endswith(" charge.")
    )


def no_charge(left_out: str | None) -> bool:
    """Whether a line was left out because Anthropic gave its tokens and no charge for them."""

    return left_out == _NO_CHARGE


def template_csv(figures: MonthFigures) -> str:
    """The month as a ``mosaic_billing_v1`` file. The same figures always give the same text."""

    rows: dict[tuple[str, ...], list[Any]] = {}
    for line in figures.lines:
        of, left_out = line.combination, line.left_out
        key = (
            of.model or "",
            # The template's own word for it. Another one is a tier the review warns about.
            "Standard" if of.service_tier == "standard" else of.service_tier or "",
            of.inference_geo or "",
            "excluded" if left_out else _CATEGORIES[line.kind],
            left_out or "",
        )
        total = rows.setdefault(key, [0, Decimal()])
        total[0] += line.tokens
        total[1] += line.charged
    text = io.StringIO()
    writer = csv.DictWriter(text, _COLUMNS, lineterminator="\n")
    writer.writeheader()
    for (model, tier, geo, category, left_out), (tokens, charged) in rows.items():
        cost = format(charged, "f")
        writer.writerow(
            {
                "schema_version": MOSAIC_TEMPLATE_SCHEMA_VERSION,
                "provider": ANTHROPIC_CLOUD,
                "pricing_cloud": ANTHROPIC_CLOUD,
                "source_month": figures.month,
                "source_account_id": figures.workspace_id,
                "publisher": "Anthropic",
                "model": model,
                "service_tier": tier,
                "routing_mode": geo,
                "usage_category": category,
                "usage_quantity": tokens,
                "usage_unit": "tokens",
                "currency": "USD",
                "eligible_cost_usd": "0" if left_out else cost,
                "excluded_cost_usd": cost if left_out else "0",
                "excluded_reason": left_out,
            }
        )
    return text.getvalue()
