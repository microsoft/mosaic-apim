# ADR 0044: Count self-hosted gateways' calls from Application Insights

**Status:** Accepted. Its counts [matched Azure's on a live gateway](../e2e/self-hosted-proof.md#usage) on
23 December 2026.

## Context

MOSAIC measures usage from two Azure resource logs, `ApiManagementGatewayLogs` and
`ApiManagementGatewayLlmLog` ([ADR 0019](0019-usage-telemetry.md)). A self-hosted gateway
[doesn't currently send them](https://learn.microsoft.com/azure/api-management/how-to-configure-cloud-metrics-logs),
so its calls were missing from the console, the portal's usage report and budget totals.

It can send traces and metrics to Application Insights. Microsoft
[doesn't guarantee that all of it arrives](https://learn.microsoft.com/azure/api-management/api-management-howto-app-insights),
because it relies on buffering in memory.

## Decision

### Read Application Insights, one source for each gateway

An administrator names the Application Insights resource a self-hosted gateway reports to. MOSAIC
suggests the ones API Management's Application Insights diagnostics send to, checks the choice, and
audits it. MOSAIC's identity needs **Monitoring Reader** on that resource. MOSAIC never changes
Application Insights or API Management diagnostic settings.

The checks inform and never block. A role assignment takes minutes to work, and a gateway nobody has
called has reported nothing, so a resource that will do can fail every check today.

The setting is kept on the self-hosted gateway's record, outside what a proof run is recorded
against, so changing it doesn't void recorded proof runs.

### Calls come from traces, tokens from a metric

| What | Where it comes from |
| --- | --- |
| Whose call it was | The attribution trace every governed policy already writes |
| Why MOSAIC refused a call | The denial trace every governed policy already writes |
| How the call ended | A new outcome trace: status, time taken, and the policy that ended it, if one did |
| Tokens | `llm-emit-token-metric`, by grant |

On a self-hosted gateway, each trace also names the call, its API and the gateway. The managed
gateway's policies don't change.

The token metric is the only source that splits prompt and completion tokens and covers streamed
responses without reading the body, which would make the gateway hold back a stream. It names a
grant, not a call, so MOSAIC combines the two by grant and hour.

A grant is enough to say whose tokens they are, because a self-hosted gateway takes only direct
grants: MOSAIC refuses to publish a security group's there. Allowing those would mean naming the
member in the metric too, which already has the five dimensions API Management allows.

API Management's own sampling setting doesn't apply to
[what a policy traces](https://learn.microsoft.com/azure/api-management/trace-policy), but a
verbosity of Error drops MOSAIC's traces.

### Count each call once

- Traces are grouped by call ID, so one that arrives twice counts once.
- Only traces that name this gateway and its API Management service count. A call the managed
  gateway served is in its own logs, and another service's gateway can have the same name.
- Application Insights uses different table names in a workspace and in its own resource. MOSAIC
  reads both, and takes the larger reading of a metric, not the sum.
- If Application Insights sampled the traces, MOSAIC warns about it. It never scales figures up.

### Keep each source's figures apart

Each self-hosted gateway has its own rollup state, facts and summaries under its API Management
service. Reports add them together. A source that fails, or that loses calls, can't delay, lower or
overwrite the managed gateway's figures.

Choosing another resource, or none, keeps what was counted. A day up to the one the resource was
chosen on never goes down, in calls or in tokens, for the gateway or for any one grant. So calls
only the new resource has that day can be missing.

### Say what may be missing

Every figure that covers a self-hosted gateway is marked as a minimum. That's true even before a
source is named, when none of its calls are counted. In the portal, a grant on such a gateway shows
no figures rather than zero.

Once an API is unpublished or moves to the managed gateway, only ranges that reach back to when the
self-hosted gateway served it are marked, in the console and the portal alike.

A person's own budget is marked even when none of their calls was reported. They aren't counted
among the people who used the cost center.

A call whose outcome trace never arrived counts as a call with an unknown outcome. It's left out of
success and error rates.

### Budgets still act on the figures they have

A minimum can prove a budget is used up, so it warns and blocks as usual. Raising the budget still
lifts a block. MOSAIC treats usage it can't price more strictly, and never lifts a block on it. Here
that would leave a block no one could lift until the next month, because better figures never come.
So a budget can let through more than its amount, by whatever wasn't reported.

### New rule versions

The policies change what a self-hosted gateway runs, so the rules become `self-hosted-chat/2` and
`self-hosted-mcp/2`. Proof runs recorded against version 1 don't count for version 2, so an open API
has to be closed, applied and proven again. No live gateway had been proven when this was decided.

## Consequences

- Self-hosted calls count in the console, the portal and budgets once a source is named.
- Limits are still enforced by each gateway, not by these figures.
- Application Insights charges for the traces, at least two for each call.
- The token metric needs custom metrics with dimensions turned on in Application Insights, and
  `"metrics": true` in the API Management diagnostic. Without them, calls count but tokens don't.
- The token metric allows
  [100 values for each dimension and 1,000 active time series](https://learn.microsoft.com/azure/api-management/llm-emit-token-metric-policy).
  Azure drops the rest without an error, so more than 100 active grants lose tokens.
- Token counts are wrong for a stream that breaks off, and some models report none for a stream
  unless the caller sets `include_usage`.
- For a streamed response, the time taken runs to the start of the response, not its end.
- A deployment's busiest minute doesn't include self-hosted calls yet.
- MOSAIC never treats these figures as proof that something wasn't used.

## Not chosen

- **Request telemetry (`AppRequests`).** It's sampled, and it doesn't carry the grant.
- **The gateway's container logs.** Collecting them depends on each customer's cluster.
- **Event Hubs.** It needs another service and a consumer, for the same information.
- **Counting tokens from response bodies.** It would hold back streamed responses.
- **The `tokens-consumed` variable.** It doesn't split prompt and completion tokens.

## To check on a live gateway

- Which table names a query in the Application Insights resource's own scope accepts.
- That a call a limit refuses writes its outcome trace in `on-error`.
- Token counts for streamed and failed calls.
