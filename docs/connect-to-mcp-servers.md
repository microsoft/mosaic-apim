# Connect to MCP servers published through MOSAIC

This guide is for people, agent builders and administrators who need to call an MCP server that
MOSAIC published through API Management. Commercial servers use Microsoft Entra tokens;
Azure Government servers use grant-scoped subscription keys. Both use API Management enforcement.
Imported MCP servers are different: MOSAIC records those grants, but the
imported server's own gateway policy decides who can call it.

## Before you start

You need an applied MCP grant, and the server must be published with gateway enforcement applied.
Copy these values from the exact offering's MCP connection details in the portal. For an
individual grant, the equivalent API route is
`GET /api/v1/me/entitlements/{id}/mcp-connection`:

| Field | What it's for |
| --- | --- |
| `tenantId` | The Entra tenant that issues the runtime token |
| `serverUrl` | The MCP streamable HTTP URL, ending in `/mcp` |
| `resourceMetadataUrl` | The protected resource metadata URL clients can fetch before sign-in |
| `entraAudience` | The runtime audience, normally `api://<model-runtime-client-id>` |
| `delegatedScope` | The user or agent-user scope, `api://<model-runtime-client-id>/Mcp.Invoke` |
| `applicationScope` | The application scope, `api://<model-runtime-client-id>/.default` |
| `requiredAppRole` | The app role an application or agent identity needs |
| `limits` | The call limits the gateway applies |
| `costCenter` | The [cost center](cost-centers.md) the grant charges: its name and `code` |
| `costCenterHeader` | `x-mosaic-cost-center`, the header that names a cost center on a call |

Connection details never include runtime tokens or upstream MCP credentials.

## Azure Government: subscription keys only

Check `azureCloud` before following the sign-in instructions below. For `government`, MOSAIC
continues to use your commercial portal sign-in, but that token **cannot** authorize a Government
gateway call. The Entra scope, audience and protected-resource metadata fields are absent. A key-only
server does not advertise commercial OAuth metadata or a bearer-token challenge.

An administrator must review and apply your **direct** grant. Approval alone changes no gateway
policy. After a successful apply, MOSAIC automatically issues the initial API-scoped subscription
if the cost center permits keys. `runtime.keyState` distinguishes pending/preparing, ready, failed,
deleted and ineligible setup; connect only when the grant is applied and `keyExists` is true.
Security-group grants do not become shared Government keys, and a cost center that disallows keys
makes Government key access unavailable.

Use **Reveal key** explicitly; creation never reveals, emails or stores the value in MOSAIC.
The existing `/api/v1/me/entitlements/{id}/keys` create/delete and `keys/reveal` / `keys/rotate`
actions also support Government MCP grants. Reveal is authorized, audited and non-cacheable.
Keep keys in a secure client input or secret store, not a checked-in configuration:

```json
{
  "servers": {
    "mosaic-government-example": {
      "type": "http",
      "url": "https://<government-gateway-host>/<api-path>/mcp",
      "headers": { "Ocp-Apim-Subscription-Key": "${input:mosaic-government-key}" }
    }
  },
  "inputs": [
    {
      "id": "mosaic-government-key",
      "type": "promptString",
      "description": "Government MCP subscription key",
      "password": true
    }
  ]
}
```

Clients must support custom HTTP headers. Do not send a commercial `Authorization` header alongside
the key: bearer credentials are refused, never an authorization fallback. The validated key maps
to its exact enabled, applied grant and cost center; shared/product/all-API subscriptions do not
bypass those checks. A mismatched cost-center header is refused.

Rotation affects only the selected primary or secondary slot. Explicit deletion is durable:
refreshing the portal or applying again will not silently replace it; choose create explicitly to
reprovision. Failed or interrupted initial issuance is retried from persisted lifecycle state
without rotating an existing key. A key attributes usage to its grant holder; it does not prove
which person physically used it or establish a Government account link.

Before issuance, retry, rotation or reveal, MOSAIC checks the API's live subscription requirement
and the exact policy confirmed by the reviewed apply. Policy drift blocks these actions until
an administrator reviews and reapplies the intended enforcement. Government native MCP support
must be confirmed on the gateway; unknown or unsupported capabilities block publishing.

You still need network connectivity to the Government gateway. The gateway uses its own
Government managed identity for the registered Government backend and strips caller credentials
before forwarding. Management and telemetry metadata processed by commercial MOSAIC cross a cloud
boundary; obtain organizational approval for that arrangement. No live Government feature or
compliance equivalence is implied by the offline tests.

## Commercial Entra connections

The remaining sign-in instructions apply to Commercial offerings.

## People and VS Code

Add the published server URL to `.vscode/mcp.json` as an HTTP MCP server:

```json
{
  "servers": {
    "mosaic-example": {
      "type": "http",
      "url": "https://<gateway-host>/<api-path>/mcp"
    }
  }
}
```

When the client receives the gateway's `401`, it follows the `resource_metadata` URL in the
`WWW-Authenticate` header. The metadata names the tenant authorization server and the delegated
scope:

```text
api://<model-runtime-client-id>/Mcp.Invoke
```

Sign in to the tenant shown by the metadata. The VS Code Microsoft sign-in client, or any other
delegated client you use, needs consent for that scope. MOSAIC does not grant consent when it saves
your access grant. If sign-in shows **Need admin approval**, ask an administrator to consent the
client for `api://<model-runtime-client-id>/Mcp.Invoke`.

## Agent identities

An Entra Agent ID agent identity calls a published MCP server as an application. It requests:

```text
api://<model-runtime-client-id>/.default
```

The agent identity must receive the `Mcp.Invoke.Application` app role on the model-runtime
registration. The assignment can be direct to the agent identity, or inherited through the agent
identity blueprint when the runtime app is configured as an inheritable resource and the permission
is granted on the blueprint principal. Assigning the app role to a group is not enough for service
principals; app roles assigned through groups are not emitted in service-principal tokens.

Use the Agent ID token flow or SDK to get the token. Send it as a bearer token to `serverUrl`.

## Agent users

An agent user calls with delegated context through its parent agent identity. Request:

```text
api://<model-runtime-client-id>/Mcp.Invoke
```

The token must represent the agent user, and the client that obtains it is the parent agent
identity. MOSAIC grants the `agentUser` principal as a user subject, so direct grants and
security-group grants are evaluated against the token's user object ID and groups.

## Security groups

If your grant reaches you through an Entra security group, call the same `serverUrl` with an Entra
runtime token. The token must contain the group's object ID in its `groups` claim.

- People and agent users use `api://<model-runtime-client-id>/Mcp.Invoke`.
- Applications, managed identities and agent identities use
  `api://<model-runtime-client-id>/.default` and need `Mcp.Invoke.Application`.
- Security-group grants have no key path. Commercial MCP servers published through MOSAIC use
  Entra tokens rather than APIM subscription keys.

Each member gets the group's full call allowance in the grant window. If you also have a direct
grant, the direct grant wins. If you match several groups, the gateway uses the most generous
enabled group grant, within the selected center and subject to its mandatory group check.

Microsoft Entra omits `groups` from access tokens when the caller is in too many groups and marks
the token as an overage token. API Management cannot call Microsoft Graph during MCP invocation. If
your token has overage, a direct token grant cannot bypass a custom center's required group claim.
Resolve claim eligibility with an administrator. General retains its exempt direct-token path.

## Cost centers

Every grant is charged to a cost center. A custom center uses one verified exclusively bound Entra
group for membership and Automatic, Request-only, or Not available for this **exact MCP offering**.
Automatic supplies a stable group JWT grant after apply, not a personal key or a grant on the
server's models. Request-only needs an individual approval and gateway apply; Not available blocks
new grants/requests. General is exempt from the mandatory group. Government's existing key-only
workflow above is excluded from these new center modes; this adds no commercial MCP key path.

An individual MCP token grant still requires the custom center group ID in its validated runtime
token. Adding a group member changes Entra, not the Automatic APIM policy or a collection of
per-person automatic grants. Membership edits require optional API-identity consent, not Graph
permissions on APIM or the caller.

Removal does not invalidate already-issued JWTs. Human tokens normally last 60-90 minutes from
issuance; actual remaining `exp`, token policy, and propagation matter. Managed-identity
per-resource token/authorization caching can be around 24 hours, with changes taking several hours.
There is no immediate revocation/CAE promise or universal 90-minute bound. Existing independent
individual keys elsewhere require explicit eligibility recheck and revoke/apply, not merely a
directory change. See [removal consequences](cost-centers.md#removing-a-member).

When you hold the same MCP server under several cost
centers, name the one your calls charge with the `x-mosaic-cost-center` header, set to the cost
center's `code`. The code is compared without case. In VS Code, add it to the server's headers:

```json
{
  "servers": {
    "mosaic-example": {
      "type": "http",
      "url": "https://<gateway-host>/<api-path>/mcp",
      "headers": { "x-mosaic-cost-center": "<costCenter.code>" }
    }
  }
}
```

The header is optional unless your organization requires it. Without it, the gateway [chooses one of
your grants](cost-centers.md#decide-who-pays-without-the-header), and connection details say which. A
refusal names the header and the codes you can send. A header naming a
cost center you hold no grant under is refused with 403. The gateway removes the header before the
call reaches the MCP server. The header and personal/tenant defaults select among authorized
grants; they do not add anyone to the group or authorize a resource.

Only MCP servers MOSAIC publishes, with your grant applied, read the header. Don't send it to an
imported server: its own policy doesn't read or remove it, so the server would receive it.
Connection details show the header, and add it to the VS Code snippet, only when the gateway
enforces your grant.

## Limits

MCP grants use call limits only. The gateway can return `429` when a short request window or longer
quota is exhausted. There is no token budget for MCP calls, and MOSAIC does not inspect MCP message
bodies to count model tokens or tool payloads. A cost center can also set a pooled monthly call
quota that every grant under it on the server shares. When your grant has a rate limit, responses
carry `x-mosaic-remaining-calls`, the calls left in the current window.

## When the server calls models

Some MCP servers call governed models through MOSAIC as their own application, to serve your tool
calls. You need no grant on those models. Their access, limits and cost come from the server's own
grant, and MOSAIC records which of the server's model calls served your tool calls. The gateway
removes any `x-mosaic-on-behalf-of` header you send. [MCP servers that call models](mcp-servers-that-call-models.md)
explains how it works, for administrators and for the people who build those servers.

The server application must separately satisfy model invocation permission and, for a
custom-center model JWT path, that center's group membership. The MCP and model centers can be
different; one grant or the attribution reference never authorizes both legs.

## Troubleshooting

| What you see | Cause and fix |
| --- | --- |
| HTTP 401 with `resource_metadata` | The request had no token or an invalid token. Let the client fetch the metadata URL, then sign in for the tenant and scope it returns. |
| The metadata URL does not return JSON | The server is not a MOSAIC-published MCP server, or the publication is not applied correctly. Ask an administrator to re-plan and apply the publication. |
| Consent or **Need admin approval** during sign-in | The client is not consented for `api://<model-runtime-client-id>/Mcp.Invoke`. An administrator consents that delegated scope for the client. |
| HTTP 403 with `insufficient_scope` | Check `Mcp.Invoke` / `Mcp.Invoke.Application`, the exact applied MCP grant, and the custom center group claim, including for an individual grant. Copy the scope from connection details. |
| HTTP 403 that names the cost center | The `x-mosaic-cost-center` header names a cost center you hold no applied grant under, or isn't a valid code. Use `costCenter.code` from connection details, or remove the header. |
| HTTP 403 mentioning group overage | The token lacks usable group IDs. Resolve claim eligibility with an administrator; an individual token grant cannot bypass a custom center's group check. General retains its exempt direct-token path. |
| HTTP 403 **Access unavailable** | The last apply failed, the publication is not applied, or the server was unpublished. An administrator needs to review the publication status and apply access again. |
| Imported server grant is visible but the gateway denies it | Imported servers are recorded in MOSAIC but not enforced by MOSAIC. The server's existing API Management policy decides access. |

## What MOSAIC does not enforce

MOSAIC enforces only MCP servers it publishes and whose publication is applied. It does not enforce
grants on imported MCP servers, customer-owned MCP APIs, SSE-only upstreams, or API-key upstreams in
this phase.
