# MCP servers that call models through MOSAIC

This guide is for administrators who publish MCP servers through MOSAIC, and for the people who
build those servers. It covers how a published MCP server's tools call governed models through
MOSAIC, so that each model call is recorded for the person whose tool call it served. The person
needs no grant on the model. [ADR 0025](adr/0025-mcp-model-calls-on-a-persons-behalf.md) records
the design.

## How it works

The MCP server calls models as its own application, on its own model grant. That grant decides
whether a model call is allowed, what limits apply, and which cost center pays. The person who
called the MCP server decides none of that. MOSAIC only records them, so usage can be reported by
person.

The client-to-MCP and server-to-model legs remain independent under
[Entra-backed cost centers](cost-centers.md). Each exact offering has its own mode and grant;
Automatic MCP access does not grant model access. The server application still needs model
invocation permission and applied model authorization, and its JWT must carry the model center's
group ID for a custom center even when its model grant is individual. The client must separately
satisfy the MCP center's membership and invocation rules. The two legs can charge different
eligible centers; an attribution header changes neither permission nor membership.

Adding the server application to a center group is an optional, explicitly consented API-identity
directory operation, not a Graph permission required by APIM or a runtime callback. Managed-identity
token/authorization caching can be around 24 hours per resource. Removing membership does not
invalidate already-issued tokens or independent keys; see
[removal and credential follow-up](cost-centers.md#removing-a-member).

For Azure Government, both hops use eligible applied direct-grant subscription keys, not commercial
bearer tokens. The MCP server needs its own application model grant and its own workload key, kept
in its secret store. The Government gateway passes the same opaque reference, and accepts it on a
model hop only after the application's subscription maps to its exact applied grant. Correlation
uses trusted grant history, the administrator-bound model caller, the same gateway and the call
window—not a supplied commercial object ID, UPN or bearer token. A reference grants no access.
A shared pool key still authorizes only the pool models applied for its subject and cost center.
Keys identify a grant holder, not a verified Government human account. The Entra diagram and code
below describe Commercial connections.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/diagrams/sequence-mcp-on-behalf-of-dark.png">
  <img src="images/diagrams/sequence-mcp-on-behalf-of.png" width="100%" alt="Sequence for an MCP server that calls a model, between a person, API Management and the MCP server. 1 the person makes an MCP tool call with their token; APIM checks the person's MCP grant, removes any x-mosaic-on-behalf-of header they sent, and records the request ID and application. 2 APIM forwards the tool call with x-mosaic-on-behalf-of set to the request ID. 3 the server makes a model call with the application's token and the same header; APIM checks the application's model grant, records the same request ID, and removes the header. 4 the model response returns to the server, 5 the server returns the tool result, and 6 APIM returns it to the person.">
</picture>

The header carries the MCP call's request ID, never the person's identity. When MOSAIC reads the
gateway's logs, it matches the model call's `r=` to the MCP call's, and records the model call
for that MCP call's caller. It does this only when:
- the MCP server names the application that made the model call;
- the model call happened while the MCP call ran.

## Name the application the server calls models as

An administrator names the application once, on the published MCP server. On the console's
**MCP servers** page, the **Calls models as** column of **Published MCP servers** names it:
- **Choose** offers the service principals, managed identities and agent identities MOSAIC records,
  and **Change** and **Clear** follow once one is named.
- **Applied** means the server's live policy names the same application. **Not applied yet** means
  it doesn't, and says what's still live. Plan and apply the server to bring it in line.
- The Identity page marks each application an MCP server calls models as, naming the servers.

Through the API:

```http
PUT /api/v1/mcp-publications/{id}/model-caller
Content-Type: application/json

{ "principalId": "<MOSAIC principal ID>" }
```

- **Only an application.** The principal must be one MOSAIC records as a service principal, a
  managed identity or an agent identity. It needs a GUID object ID, the one in the application's
  tokens. A person, an agent user or a group can't call models for an MCP server.
- **One per server.** An MCP publication has at most one. An application can serve several.
- **Audited.** Each change is audited as `mcpPublication.modelCallerChanged`, with the previous and
  new principal. `DELETE` on the same route clears it.
- **Applied with the next plan.** Like any change to a publication, it discards the saved plan.
  Plan and apply the MCP server again. The plan's review shows that the server receives each call's
  reference, and names the application. The applied access snapshot's `modelCaller` shows what's
  live.
- **The application needs its own model grant.** For Commercial, assign the runtime
  `Models.Invoke.Application` app role separately, configure the application's grants for the exact
  models its tools call on the same gateway, and apply them. A grant on a model in a
  governed [model pool](model-pools.md) counts too. The plan warns when MOSAIC can't find
  an enabled direct grant for the application on a model this gateway publishes, or on a model in
  one of its governed pools. It
  warns too when MOSAIC can no longer name the principal as an application. Then the server
  receives no reference until that's fixed, and its own access is unaffected.
  For Government, apply the application's direct key-only model grant and securely provide its
  automatically issued workload key to the MCP server; no commercial app-role token authorizes it.
- **Can't be deleted while named.** MOSAIC refuses to delete a principal an MCP server calls models
  as, or to change it to a kind that isn't an application. Clear it on the server first.

Models need no setting of their own. Every governed model and governed model pool records a
reference from an application token. Re-apply each once after upgrading, so that its policy reads
and removes the header.

## Pass the reference on

A server whose model caller is named receives `x-mosaic-on-behalf-of` on each MCP request the
gateway forwards. For each such request:
- **Copy the value**, exactly as received, onto every model call the server makes while serving
  that request.
- **Call the model through the same MOSAIC gateway**, as the server's own application. Use an Entra
  token for `api://<model-runtime-client-id>/.default`, with the `Models.Invoke.Application` app
  role. For Commercial, MOSAIC ignores the header on a call made with a key, or with a person's
  token. For Government, send the application's applied workload key using
  `Ocp-Apim-Subscription-Key`, without a bearer token; references from personal key grants are ignored.
- **Treat the value as opaque.** Don't parse it, store it, change it, or send it on another request.
  It grants nothing, and it's valid only while its MCP call runs.

This example uses the MCP Python SDK over streamable HTTP and `httpx`. Other SDKs expose the same
header on the HTTP request a tool call arrives on.

```python
import httpx
from azure.identity.aio import DefaultAzureCredential
from mcp.server.fastmcp import Context, FastMCP

ON_BEHALF = "x-mosaic-on-behalf-of"
MODEL_URL = (
    "https://<gateway-host>/<model-api-path>/openai/deployments/<deployment>/chat/completions"
)
credential = DefaultAzureCredential()  # the server's own application or managed identity
mcp = FastMCP("Contoso Support Tools")


@mcp.tool()
async def summarize_ticket(ticket: str, ctx: Context) -> str:
    request = ctx.request_context.request  # the MCP request this tool call arrived on
    token = (await credential.get_token("api://<model-runtime-client-id>/.default")).token
    headers = {"Authorization": f"Bearer {token}"}
    if request is not None and (reference := request.headers.get(ON_BEHALF)):
        headers[ON_BEHALF] = reference
    async with httpx.AsyncClient() as client:
        response = await client.post(
            MODEL_URL,
            params={"api-version": "2024-10-21"},
            headers=headers,
            json={"messages": [{"role": "user", "content": f"Summarize: {ticket}"}]},
        )
    response.raise_for_status()
    return str(response.json()["choices"][0]["message"]["content"])
```

Create the credential once, so it can reuse its tokens across tool calls, and close it when the
server stops with `await credential.close()`. An `azure.identity.aio` credential keeps its HTTP
connections open until it's closed.

The gateway removes the header before the call reaches the model.

## What MOSAIC records

The gateway's traces record the reference beside the grant that admitted each call:
- An MCP call to a server with a model caller records
  `mosaic-attribution v=1 g=<grant> m=<member> a=<client> s=<source> w=<reason> r=<request ID> i=<object ID>`. `i` is
  the application's object ID.
- A governed model call records `mosaic-attribution v=1 g=<grant> m=<member> a=<client> s=<source> w=<reason> r=<reference>`.
  `r` is empty unless an application's token brought one GUID in the header, and `!` when it
  brought anything else.
- Application Insights repeats them as the properties `mosaic-mcp-call` and
  `mosaic-model-caller`, with `-` for a value the call doesn't have.

The person's identity never travels in the header. MOSAIC already knows who made the MCP call:
it's the validated member, or the grant's subject, of the MCP call's trace.

When MOSAIC rolls up the gateway's logs, it matches each model call's `r=` to its MCP call and
records the model call for that MCP call's caller. It keeps the call the application's own in every
other figure, and counts a reference it couldn't use by its reason. See
[Usage analytics](usage-analytics.md#callers).

## Where the use shows

- **Analytics, Consumers tab.** **Model use through MCP servers** lists each person's model calls
  through each MCP server, with the application that made them, their requests, tokens and cost.
  A line above it counts the references MOSAIC couldn't use, by reason. The same calls still count
  as the application's own in every other table, so the list adds to no total. Its CSV export is
  **Model use through MCP servers**.
- **The chargeback export.** The application's grant rows are split by person, with
  **On behalf of** and **On behalf of object ID**. Every row stays charged to the application's
  grant and its cost center. See [Pricing](pricing.md#chargeback).
- **The portal.** Each person's **Usage & cost** page lists their own model use through MCP
  servers, by MCP server and model, with its estimated cost and the cost center of the
  application's grant, which paid for it. It's not in their totals, and nobody sees anyone else's.

Calls to a model in a [model pool](model-pools.md) count the same way. Each is priced at
the member that served it, as the application's own pool calls are. The portal names the model,
never the pool, and says "Unknown model" once the model is gone from its pool.

## Limits

- **The same gateway.** MOSAIC reads each gateway's logs on their own, so a model call through
  another gateway can't be matched to its MCP call.
- **One hop.** Every MCP server MOSAIC publishes removes a reference a caller sends. A tool that
  calls another MCP server, which then calls a model, doesn't pass the first caller on.
- **While the MCP call runs.** A model call made after its MCP call ended, plus a few minutes'
  allowance, isn't matched.
- **The application's own calls.** Model calls without a reference, or whose reference can't be
  matched, stay the application's own use, charged to its grant's cost center as before.

## Troubleshooting

| What the model call's trace shows | Cause and fix |
| --- | --- |
| `r=` is empty | The server didn't send the header, or called with a key or a person's token. Forward the header and use the application's Entra token. |
| `r=!` | The server sent something other than the one value it received. Copy the header's value exactly. The rollup counts it as **malformed**. |
| `r=<GUID>`, but the MCP call's trace has no `i=` | The MCP server has no model caller, or its publication hasn't been applied since one was named. Name it, then plan and apply. The rollup counts it as **missing**, as it does a model call through another gateway. |
| `r=<GUID>`, counted as **caller** | The model call was made by an application other than the one the MCP server names. Call the model as that application, or name the one the server uses. |
| `r=<GUID>`, counted as **late** | The model call was made after its MCP call ended. Make model calls while the tool call is still running. |
