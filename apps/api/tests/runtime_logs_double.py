"""A stand-in for the Application Insights resource a self-hosted gateway reports to.

It keeps the raw trace and metric rows a gateway sends, not calls, so a test can lose one, repeat
one, or hold the same row under both of the names Application Insights gives its tables. Each query
is recognised by its shape and answered by applying in Python what its KQL does. What a trace names
is read with the query's own patterns, so a message the real query would misread is misread here.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from mosaic_api.integrations.loganalytics import Row
from mosaic_api.integrations.loganalytics.kql import LLM_LOG_MARGIN
from mosaic_api.integrations.trace_keys import API_KEY, CALL_KEY, SERVED_BY_KEY
from mosaic_api.usage_telemetry import LATENCY_BUCKETS_MS

_START = re.compile(r"let startTime = datetime\(([^)]+)\);")
_END = re.compile(r"let endTime = datetime\(([^)]+)\);")
_APIS = re.compile(r"let mosaicApis = dynamic\((\[.*?\])\);")
_RUNTIME = re.compile(r'let runtimeName = "([^"]+)";')
_KIND = re.compile(r"mosaic-(attribution|deny|outcome) (.*)$")
# The patterns a query reads the call, API and gateway with, and the one the probe reads with.
_NAMES = re.compile(r'(call|api|servedBy) = tolower\(extract\(@"([^"]+)", 1, entry\)\)')
_PROBED = re.compile(r'tolower\(extract\(@"(mosaic-(?:[^"]|"")+)", 1,\s+tostring\(')
TOKEN_METRICS = ("Prompt Tokens", "Completion Tokens", "Total Tokens")


@dataclass
class TraceRow:
    time: datetime
    message: str
    table: str = "AppTraces"
    # How many traces the row stands for, once Application Insights has sampled some out.
    items: int = 1


@dataclass
class MetricRow:
    time: datetime
    name: str
    amount: float
    emitted: int
    dimensions: dict[str, str]
    table: str = "AppMetrics"


def _keys(message: str) -> dict[str, str]:
    pairs = [part.split("=", 1) for part in message.split(" ") if "=" in part]
    keys = [key for key, _ in pairs]
    # KQL reads the first of two pairs with one key, so the second would be lost.
    assert len(set(keys)) == len(keys), f"a key is in one trace twice: {message}"
    return dict(pairs)


def _first(pattern: str, text: str) -> str:
    """What KQL's ``tolower(extract(pattern, 1, text))`` answers."""

    found = re.search(pattern, text)
    return found.group(1).lower() if found else ""


@dataclass
class _Call:
    id: str
    api: str
    time: datetime
    parts: dict[str, dict[str, str]] = field(default_factory=dict)

    def outcome(self, key: str) -> int | None:
        value = self.parts.get("outcome", {}).get(key, "")
        return int(value) if value.isdigit() else None

    @property
    def status_code(self) -> int | None:
        return self.outcome("s")

    @property
    def elapsed(self) -> int | None:
        return self.outcome("t")

    @property
    def error_source(self) -> str:
        return self.parts.get("outcome", {}).get("e", "")

    @property
    def reason(self) -> str:
        if "deny" in self.parts:
            return self.parts["deny"].get("r") or "unknown"
        if "attribution" not in self.parts and self.status_code == 401:
            source = self.error_source
            return "token-invalid" if "token" in source or "jwt" in source else "unauthenticated"
        return ""

    @property
    def status(self) -> str:
        code = self.status_code
        if code is None:
            return "unknown"
        if code == 429:
            return "throttled"
        if code == 403 and ("token-limit" in self.error_source or "quota" in self.error_source):
            return "quota"
        if 200 <= code < 400:
            return "ok"
        return "clientError" if 400 <= code < 500 else "serverError"


@dataclass
class FakeRuntimeLogs:
    """Answers the runtime queries from ``traces`` and ``metrics``."""

    traces: list[TraceRow] = field(default_factory=list)
    metrics: list[MetricRow] = field(default_factory=list)
    # MOSAIC's ID for the API Management service the gateways belong to, unless a call names one.
    service: str = "gateway-prod"
    failure: Exception | None = None
    # Fails only the queries of one kind: calls, tokens, peaks or denials.
    failing: str | None = None
    queries: list[tuple[str, str]] = field(default_factory=list)

    def serve(
        self,
        time: datetime,
        call_id: str,
        *,
        grant: str = "k-edge",
        client_app: str = "app-1",
        cost_center: str = "header",
        tags: str = "",
        api: str = "edge-chat",
        gateway: str = "plant-edge",
        service: str | None = None,
        status: int | None = 200,
        backend_status: int | None = 200,
        elapsed_ms: int = 900,
        error_source: str = "",
        prompt: int | None = 80,
        completion: int | None = 20,
        runs_for: timedelta = timedelta(seconds=1),
        table: str = "",
    ) -> None:
        """One served call. ``status=None`` loses its outcome, ``prompt=None`` its tokens."""

        served_by = f"{service or self.service}/{gateway}"
        place = f"{CALL_KEY}={call_id} {API_KEY}={api} {SERVED_BY_KEY}={served_by}"
        named = f"s={cost_center} w={'' if cost_center == 'header' else 'priority'}"
        named += f" t={tags}" if tags else ""
        traces, metrics = (table or "AppTraces"), ("customMetrics" if table else "AppMetrics")
        self.traces.append(
            TraceRow(
                time,
                f"mosaic-attribution v=1 g={grant} m= a={client_app} {named} {place}",
                table=traces,
            )
        )
        ended = time + runs_for
        if status is not None:
            answered = "" if backend_status is None else str(backend_status)
            self.traces.append(
                TraceRow(
                    ended,
                    f"mosaic-outcome v=1 {place} s={status} b={answered} t={elapsed_ms} "
                    f"d={elapsed_ms - 50} e={error_source}",
                    table=traces,
                )
            )
        if prompt is not None and completion is not None:
            dimensions = {"Grant": grant, "Api": api, "Runtime": served_by}
            for name, amount in zip(
                TOKEN_METRICS, (prompt, completion, prompt + completion), strict=True
            ):
                self.metrics.append(MetricRow(ended, name, amount, 1, dimensions, table=metrics))

    def refuse(
        self,
        time: datetime,
        call_id: str,
        reason: str,
        *,
        caller: str = "",
        api: str = "edge-chat",
        gateway: str = "plant-edge",
        service: str | None = None,
    ) -> None:
        served_by = f"{service or self.service}/{gateway}"
        self.traces.append(
            TraceRow(
                time,
                f"mosaic-deny v=1 r={reason} o={caller} a= "
                f"{CALL_KEY}={call_id} {API_KEY}={api} {SERVED_BY_KEY}={served_by}",
            )
        )

    async def query(
        self, resource_id: str, query: str, *, start: datetime, end: datetime
    ) -> list[Row]:
        kind = self._kind(query)
        self.queries.append((kind, resource_id))
        if self.failure is not None and self.failing in (None, kind):
            raise self.failure
        if kind == "probe":
            return self._probe(query, start, end)
        since, until = (
            datetime.fromisoformat(pattern.search(query).group(1).replace("Z", "+00:00"))  # type: ignore[union-attr]
            for pattern in (_START, _END)
        )
        assert start == since - LLM_LOG_MARGIN and end == until + LLM_LOG_MARGIN
        apis = set(json.loads(_APIS.search(query).group(1)))  # type: ignore[union-attr]
        runtime = _RUNTIME.search(query).group(1)  # type: ignore[union-attr]
        if kind == "tokens":
            return self._tokens(self._token_minutes(since, until, apis, runtime))
        calls = self._calls(dict(_NAMES.findall(query)), since, until, apis, runtime)
        if kind == "denials":
            return self._denials(call for call in calls if call.reason)
        admitted = [call for call in calls if not call.reason]
        if kind == "peaks":
            return self._peaks(admitted, self._token_minutes(since, until, apis, runtime))
        return self._admitted(admitted)

    @staticmethod
    def _kind(query: str) -> str:
        if "sampled = countif" in query:
            return "probe"
        if "by link, hour" in query:
            return "peaks"
        if "by hour = hourofday(minute), g, api" in query:
            return "tokens"
        return "denials" if "| where isnotempty(reason)" in query else "calls"

    def _probe(self, query: str, start: datetime, end: datetime) -> list[Row]:
        runtime = _RUNTIME.search(query).group(1)  # type: ignore[union-attr]
        # One for each table, and they must agree.
        [pattern] = {found.replace('""', '"') for found in _PROBED.findall(query)}
        traces = [
            row
            for row in self.traces
            if start < row.time <= end and _first(pattern, row.message) == runtime
        ]
        totals = [
            row
            for row in self.metrics
            if start < row.time <= end
            and row.name == "Total Tokens"
            and row.dimensions.get("Runtime", "").lower() == runtime
        ]
        return [
            {
                "source": source,
                "rows": len(rows),
                "sampled": sum(getattr(row, "items", 1) > 1 for row in rows),
                "lastSeen": max(row.time for row in rows),
            }
            for source, rows in (("calls", traces), ("tokens", totals))
            if rows
        ]

    def _calls(
        self,
        names: dict[str, str],
        since: datetime,
        until: datetime,
        apis: set[str],
        runtime: str,
    ) -> list[_Call]:
        assert set(names) == {"call", "api", "servedBy"}
        found: dict[tuple[str, str], _Call] = {}
        for row in sorted(self.traces, key=lambda item: item.time):
            if not since - LLM_LOG_MARGIN <= row.time < until + LLM_LOG_MARGIN:
                continue
            match = _KIND.search(row.message)
            if match is None:
                continue
            entry = match.group(2)
            call_id, api = _first(names["call"], entry), _first(names["api"], entry)
            if not call_id or api not in apis or _first(names["servedBy"], entry) != runtime:
                continue
            call = found.setdefault((call_id, api), _Call(call_id, api, row.time))
            call.parts.setdefault(match.group(1), _keys(entry))
        return [call for call in found.values() if since <= call.time < until]

    def _token_minutes(
        self, since: datetime, until: datetime, apis: set[str], runtime: str
    ) -> dict[tuple[str, str, str, datetime], tuple[float, int]]:
        """Each metric's minutes, added up within a table and then the larger of the tables'."""

        held: dict[tuple[str, ...], dict[datetime, list[float]]] = defaultdict(dict)
        for row in self.metrics:
            dimensions = row.dimensions
            api = dimensions.get("Api", "").lower()
            if not since <= row.time < until or api not in apis:
                continue
            if dimensions.get("Runtime", "").lower() != runtime:
                continue
            minute = row.time.replace(second=0, microsecond=0)
            key = (row.table, row.name, dimensions.get("Grant", "").lower(), api)
            total = held[key].setdefault(minute, [0.0, 0])
            total[0] += row.amount
            total[1] += row.emitted
        best: dict[tuple[str, str, str, datetime], tuple[float, int]] = {}
        for (_, name, grant, api), minutes in held.items():
            for minute, (amount, emitted) in minutes.items():
                before = best.get((name, grant, api, minute), (0.0, 0))
                best[(name, grant, api, minute)] = (
                    max(before[0], amount),
                    int(max(before[1], emitted)),
                )
        return best

    @staticmethod
    def _tokens(minutes: dict[tuple[str, str, str, datetime], tuple[float, int]]) -> list[Row]:
        columns = dict(
            zip(TOKEN_METRICS, ("promptTokens", "completionTokens", "totalTokens"), strict=True)
        )
        rows: dict[tuple[int, str, str], dict[str, Any]] = {}
        for (name, grant, api, minute), (amount, emitted) in minutes.items():
            row = rows.setdefault(
                (minute.hour, grant, api),
                {"hour": minute.hour, "g": grant, "api": api, "metered": 0}
                | dict.fromkeys(columns.values(), 0),
            )
            row[columns[name]] += int(amount)
            if name == "Total Tokens":
                row["metered"] += emitted
        return list(rows.values())

    @staticmethod
    def _admitted(calls: Iterable[_Call]) -> list[Row]:
        groups: dict[tuple[Any, ...], list[_Call]] = defaultdict(list)
        for call in calls:
            keys = call.parts.get("attribution", {})
            groups[
                (
                    call.time.hour,
                    keys.get("v", ""),
                    keys.get("g", ""),
                    keys.get("m", ""),
                    keys.get("a", ""),
                    keys.get("t", ""),
                    call.api,
                )
            ].append(call)
        rows: list[Row] = []
        for (hour, version, grant, member, client_app, tags, api), members in groups.items():
            statuses = [call.status for call in members]
            timed = [call.elapsed for call in members if call.elapsed is not None]
            buckets = [0] * (len(LATENCY_BUCKETS_MS) + 1)
            for elapsed in timed:
                buckets[sum(1 for bound in LATENCY_BUCKETS_MS if elapsed >= bound)] += 1
            rows.append(
                {
                    "hour": hour,
                    "v": version,
                    "g": grant,
                    "m": member,
                    "a": client_app,
                    "t": tags,
                    "api": api,
                    "requests": len(members),
                    "unknown": statuses.count("unknown"),
                    "ok": statuses.count("ok"),
                    "throttled": statuses.count("throttled"),
                    "quota": statuses.count("quota"),
                    "clientErrors": statuses.count("clientError"),
                    "serverErrors": statuses.count("serverError"),
                    "backendThrottled": sum(call.outcome("b") == 429 for call in members),
                    "inferredRequests": sum(
                        call.parts.get("attribution", {}).get("s") in {"inferred", "ignored"}
                        for call in members
                    ),
                    "totalTime": sum(timed),
                    "backendTime": sum(call.outcome("d") or 0 for call in members),
                    **{f"l{index}": count for index, count in enumerate(buckets)},
                    "lastSeen": max(call.time for call in members),
                }
            )
        return rows

    @staticmethod
    def _denials(calls: Iterable[_Call]) -> list[Row]:
        groups: dict[tuple[Any, ...], list[_Call]] = defaultdict(list)
        for call in calls:
            keys = call.parts.get("deny", {})
            groups[
                (call.time.hour, call.reason, keys.get("o", ""), keys.get("a", ""), call.api)
            ].append(call)
        return [
            {
                "hour": hour,
                "reason": reason,
                "o": caller,
                "a": client_app,
                "api": api,
                "v": "1",
                "requests": len(members),
                "lastSeen": max(call.time for call in members),
            }
            for (hour, reason, caller, client_app, api), members in groups.items()
        ]

    @staticmethod
    def _peaks(
        calls: Iterable[_Call],
        tokens: dict[tuple[str, str, str, datetime], tuple[float, int]],
    ) -> list[Row]:
        minutes: dict[tuple[str, datetime], list[int]] = defaultdict(lambda: [0, 0])
        for call in calls:
            keys = call.parts.get("attribution", {})
            if keys.get("v") == "1" and keys.get("g"):
                link = f"t:{keys['g']}|{keys.get('m', '')}"
                minutes[(link, call.time.replace(second=0, microsecond=0))][1] += 1
        for (name, grant, _, minute), (amount, _) in tokens.items():
            if name == "Total Tokens" and grant:
                minutes[(f"t:{grant}|", minute)][0] += int(amount)
        peaks: dict[tuple[str, int], list[int]] = defaultdict(lambda: [0, 0])
        for (link, minute), (total, requests) in minutes.items():
            held = peaks[(link, minute.hour)]
            held[0], held[1] = max(held[0], total), max(held[1], requests)
        return [
            {"link": link, "hour": hour, "peakTokens": held[0], "peakRequests": held[1]}
            for (link, hour), held in peaks.items()
        ]


def at(day: datetime, hour: int, minute: int = 0) -> datetime:
    return day.astimezone(UTC).replace(hour=hour, minute=minute, second=0, microsecond=0)
