"""The KQL MOSAIC runs against the Application Insights resource a self-hosted gateway reports to.

A self-hosted gateway sends no resource logs, so its calls come from two other places:

- calls, from the traces MOSAIC's policy writes. The attribution or denial trace says whose call it
  was, and an outcome trace, written as the call ends, says how it was answered;
- tokens, from the metrics ``llm-emit-token-metric`` sends, which the gateway adds up by dimension
  before it sends them. They name a grant, never a call, so the two are combined by grant.

Every trace names its call, its API, and the gateway that served it, with the API Management
service that gateway belongs to, since two services can each have one of the same name. A call
counts once however many of its traces arrive, or arrive twice, and only on the gateway its traces
name, so one the managed gateway served is never read here as well as from its logs.

Application Insights names its tables ``AppTraces`` and ``AppMetrics`` in a workspace, and
``traces`` and ``customMetrics`` in its own resource. Each query reads whichever the resource
answers to. Should both answer, traces are still one per call, and a metric's larger reading is
kept, not their sum.
"""

import json
import re
from collections.abc import Iterable

from mosaic_api.errors import ValidationError

from .kql import (
    _ATTRIBUTION_KEYS,
    PROBE_HOURS,
    QueryWindow,
    _api_names,
    _dynamic,
    _latency_counts,
    _time,
)

# The keys MOSAIC's policy adds to a self-hosted gateway's trace messages, beside those every
# gateway's traces have: the call's own ID, the API's name, and the gateway that served the call, as
# ``served_by`` names it.
CALL_KEY = "c"
API_KEY = "n"
SERVED_BY_KEY = "w"
# What the outcome trace says: the status the caller got, the backend's status, the milliseconds the
# call and its backend took, and what raised the error when there was one.
OUTCOME_TRACE_PREFIX = "mosaic-outcome v=1"
# The dimensions MOSAIC's policy gives a self-hosted gateway's token metrics.
GRANT_DIMENSION = "Grant"
API_DIMENSION = "Api"
SERVED_BY_DIMENSION = "Runtime"
PROMPT_METRIC = "Prompt Tokens"
COMPLETION_METRIC = "Completion Tokens"
TOTAL_METRIC = "Total Tokens"

# An API Management gateway's name, as `context.Deployment.Gateway.Id` answers it.
_GATEWAY_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,79}$")
# MOSAIC's own ID for an API Management service.
_SERVICE_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,127}$")
# What the managed gateway answers to, which can never be a self-hosted gateway's name here.
_MANAGED = "managed"


def served_by(gateway_id: str, gateway_name: str) -> str:
    """How a trace names a self-hosted gateway: MOSAIC's ID for its service, then its own name."""

    return f"{gateway_id}/{gateway_name}".casefold()


def _served_by(name: str) -> str:
    lowered = name.casefold()
    service, _, gateway = lowered.partition("/")
    if (
        not _SERVICE_ID.fullmatch(service)
        or not _GATEWAY_NAME.fullmatch(gateway)
        or gateway == _MANAGED
    ):
        raise ValidationError("A self-hosted gateway name MOSAIC would query is not valid")
    return json.dumps(lowered)


def _scope(window: QueryWindow, apis: Iterable[str], runtime: str) -> str:
    return f"""let startTime = {_time(window.start)};
let endTime = {_time(window.end)};
let mosaicApis = {_dynamic(_api_names(apis))};
let runtimeName = {_served_by(runtime)};
"""


def _runtime_calls(window: QueryWindow) -> str:
    """One row per call, from every trace that names it.

    Traces are read either side of the window, and the call belongs to the window its first trace
    falls in, so a call that runs past midnight is counted whole, on one day. A call whose outcome
    trace never arrived keeps a null status.
    """

    start, end = window.timespan
    return f"""let runtimeCalls = union isfuzzy=true
    (AppTraces
    | where TimeGenerated >= {_time(start)} and TimeGenerated < {_time(end)}
    | project TimeGenerated, message = tostring(Message)),
    (traces
    | where timestamp >= {_time(start)} and timestamp < {_time(end)}
    | project TimeGenerated = timestamp, message = tostring(message)),
    (datatable(TimeGenerated: datetime, message: string)[])
| extend kind = extract(@"mosaic-(attribution|deny|outcome) ", 1, message)
| where isnotempty(kind)
| extend entry = extract(@"mosaic-(?:attribution|deny|outcome) ([^""\\\\]*)", 1, message)
| extend call = tolower(extract(@"(?:^| ){CALL_KEY}=([^ ]*)", 1, entry)),
    api = tolower(extract(@"(?:^| ){API_KEY}=([^ ]*)", 1, entry)),
    servedBy = tolower(extract(@"(?:^| ){SERVED_BY_KEY}=([^ ]*)", 1, entry))
| where isnotempty(call) and servedBy == runtimeName and api in (mosaicApis)
| summarize TimeGenerated = min(TimeGenerated),
    attribution = take_anyif(entry, kind == "attribution"),
    denial = take_anyif(entry, kind == "deny"),
    outcome = take_anyif(entry, kind == "outcome")
    by call, api
| where TimeGenerated >= startTime and TimeGenerated < endTime
| extend ResponseCode = toint(extract(@"(?:^| )s=([0-9]+)", 1, outcome)),
    BackendResponseCode = toint(extract(@"(?:^| )b=([0-9]+)", 1, outcome)),
    TotalTime = tolong(extract(@"(?:^| )t=([0-9]+)", 1, outcome)),
    BackendTime = tolong(extract(@"(?:^| )d=([0-9]+)", 1, outcome)),
    LastErrorSource = extract(@"(?:^| )e=([^ ]*)", 1, outcome)
| extend reason = case(
    isnotempty(denial), coalesce(extract(@"(?:^| )r=([^ ]*)", 1, denial), "unknown"),
    isempty(attribution) and ResponseCode == 401,
        iff(LastErrorSource has "token" or LastErrorSource has "jwt", "token-invalid",
            "unauthenticated"),
    "");
"""


def _runtime_tokens() -> str:
    """The gateway's token metrics by minute, grant and API, once whichever table holds them."""

    names = _dynamic([PROMPT_METRIC, COMPLETION_METRIC, TOTAL_METRIC])
    return f"""let tokenMetrics = {names};
let runtimeTokens = union isfuzzy=true
    (AppMetrics
    | where TimeGenerated >= startTime and TimeGenerated < endTime
    | where Name in (tokenMetrics)
    | project TimeGenerated, holder = "AppMetrics", metric = tostring(Name),
        amount = todouble(Sum), emitted = tolong(ItemCount), dimensions = todynamic(Properties)),
    (customMetrics
    | where timestamp >= startTime and timestamp < endTime
    | where name in (tokenMetrics)
    | project TimeGenerated = timestamp, holder = "customMetrics", metric = tostring(name),
        amount = todouble(valueSum), emitted = tolong(valueCount),
        dimensions = todynamic(customDimensions)),
    (datatable(TimeGenerated: datetime, holder: string, metric: string, amount: real,
        emitted: long, dimensions: dynamic)[])
| extend servedBy = tolower(tostring(dimensions["{SERVED_BY_DIMENSION}"])),
    g = tolower(tostring(dimensions["{GRANT_DIMENSION}"])),
    api = tolower(tostring(dimensions["{API_DIMENSION}"]))
| where servedBy == runtimeName and api in (mosaicApis)
| summarize amount = sum(amount), emitted = sum(emitted)
    by holder, metric, g, api, minute = bin(TimeGenerated, 1m)
| summarize amount = max(amount), emitted = max(emitted) by metric, g, api, minute;
"""


def runtime_calls_query(window: QueryWindow, apis: Iterable[str], runtime: str) -> str:
    """Admitted calls by hour, grant, client and API, with the columns ``calls_query`` answers.

    ``unknown`` counts the calls whose outcome trace never arrived. Tokens are left to
    :func:`runtime_tokens_query`.
    """

    return (
        _scope(window, apis, runtime)
        + _runtime_calls(window)
        + f"""runtimeCalls
| where isempty(reason)
{_ATTRIBUTION_KEYS}| extend status = case(
    isnull(ResponseCode), "unknown",
    ResponseCode == 429, "throttled",
    ResponseCode == 403 and (LastErrorSource contains "token-limit"
        or LastErrorSource contains "quota"), "quota",
    ResponseCode >= 200 and ResponseCode < 400, "ok",
    ResponseCode >= 400 and ResponseCode < 500, "clientError",
    "serverError")
| summarize requests = count(),
    unknown = countif(status == "unknown"),
    ok = countif(status == "ok"),
    throttled = countif(status == "throttled"),
    quota = countif(status == "quota"),
    clientErrors = countif(status == "clientError"),
    serverErrors = countif(status == "serverError"),
    backendThrottled = countif(BackendResponseCode == 429),
    totalTime = sum(TotalTime),
    backendTime = sum(BackendTime),
    {_latency_counts()},
    lastSeen = max(TimeGenerated)
    by hour = hourofday(TimeGenerated), v, g, m, a, api
"""
    )


def runtime_denials_query(window: QueryWindow, apis: Iterable[str], runtime: str) -> str:
    """Refused calls, with the columns ``denials_query`` answers."""

    return (
        _scope(window, apis, runtime)
        + _runtime_calls(window)
        + """runtimeCalls
| where isnotempty(reason)
| extend v = extract(@"(?:^| )v=([^ ]*)", 1, denial),
    o = tolower(extract(@"(?:^| )o=([^ ]*)", 1, denial)),
    a = tolower(extract(@"(?:^| )a=([^ ]*)", 1, denial))
| summarize requests = count(), lastSeen = max(TimeGenerated)
    by hour = hourofday(TimeGenerated), reason, o, a, api, v
"""
    )


def runtime_tokens_query(window: QueryWindow, apis: Iterable[str], runtime: str) -> str:
    """Tokens by hour, grant and API. ``metered`` counts the calls that reported any."""

    return (
        _scope(window, apis, runtime)
        + _runtime_tokens()
        + f"""runtimeTokens
| summarize promptTokens = tolong(sumif(amount, metric == "{PROMPT_METRIC}")),
    completionTokens = tolong(sumif(amount, metric == "{COMPLETION_METRIC}")),
    totalTokens = tolong(sumif(amount, metric == "{TOTAL_METRIC}")),
    metered = sumif(emitted, metric == "{TOTAL_METRIC}")
    by hour = hourofday(minute), g, api
"""
    )


def runtime_peaks_query(window: QueryWindow, apis: Iterable[str], runtime: str) -> str:
    """Each hour's busiest minute per grant, with the columns ``peaks_query`` answers."""

    return (
        _scope(window, apis, runtime)
        + _runtime_calls(window)
        + _runtime_tokens()
        + f"""union
    (runtimeCalls
    | where isempty(reason)
{_ATTRIBUTION_KEYS}    | where v == "1" and isnotempty(g)
    | summarize requests = count(), tokens = long(0)
        by link = strcat("t:", g, "|", m), minute = bin(TimeGenerated, 1m)),
    (runtimeTokens
    | where metric == "{TOTAL_METRIC}" and isnotempty(g)
    | summarize requests = long(0), tokens = tolong(sum(amount))
        by link = strcat("t:", g, "|"), minute)
| summarize tokens = sum(tokens), requests = sum(requests) by link, minute
| summarize peakTokens = max(tokens), peakRequests = max(requests)
    by link, hour = hourofday(minute)
"""
    )


def runtime_probe_query(runtime: str) -> str:
    """Whether a self-hosted gateway's calls and tokens arrive, over the last day.

    ``sampled`` counts trace rows that stand for more than one trace, which means Application
    Insights dropped some. MOSAIC never scales figures up for them.
    """

    return f"""let runtimeName = {_served_by(runtime)};
union isfuzzy=true
    (AppTraces
    | where TimeGenerated > ago({PROBE_HOURS}h)
    | where tolower(extract(@"mosaic-[a-z]+ (?:.* )?{SERVED_BY_KEY}=([^ ""\\\\]*)", 1,
        tostring(Message))) == runtimeName
    | project TimeGenerated, source = "calls", items = tolong(ItemCount)),
    (traces
    | where timestamp > ago({PROBE_HOURS}h)
    | where tolower(extract(@"mosaic-[a-z]+ (?:.* )?{SERVED_BY_KEY}=([^ ""\\\\]*)", 1,
        tostring(message))) == runtimeName
    | project TimeGenerated = timestamp, source = "calls", items = tolong(itemCount)),
    (AppMetrics
    | where TimeGenerated > ago({PROBE_HOURS}h) and Name == "{TOTAL_METRIC}"
    | where tolower(tostring(todynamic(Properties)["{SERVED_BY_DIMENSION}"])) == runtimeName
    | project TimeGenerated, source = "tokens", items = long(1)),
    (customMetrics
    | where timestamp > ago({PROBE_HOURS}h) and name == "{TOTAL_METRIC}"
    | where tolower(tostring(todynamic(customDimensions)["{SERVED_BY_DIMENSION}"])) == runtimeName
    | project TimeGenerated = timestamp, source = "tokens", items = long(1)),
    (datatable(TimeGenerated: datetime, source: string, items: long)[])
| summarize rows = count(), sampled = countif(items > 1), lastSeen = max(TimeGenerated) by source
"""
