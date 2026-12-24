# ADR 0054: Govern ordinary APIs as a third kind of resource

**Status:** Accepted for adopting an API and recording what administrators say about it, which is what's built.
[Three questions](#open-questions) about what comes next are open. Tested offline against a test double of API
Management, not on a live gateway.

**Amends:** [ADR 0005](0005-adopting-model-apis-and-mcp-servers.md), which adopts model APIs and MCP servers.
**Builds on:** [ADR 0004](0004-gateway-onboarding-and-policy-abstraction.md) for observed state and
[ADR 0010](0010-publishing-models-into-apim.md) for what MOSAIC may write.

## Context

Organizations run ordinary APIs in the same API Management service as their models and MCP servers. MOSAIC
listed those APIs on the gateway page and could do nothing more with them, except one thing by accident. ADR 0005
offers every API in the Models import, so that a model MOSAIC doesn't recognize can still be governed. An ordinary
API could therefore be filed as a model.

## Decision

**An ordinary API is its own kind of governed resource.** A `GovernedApi` record says that MOSAIC governs an API.
It holds what the latest sync saw (name, path, products, whether a key is needed, how many operations) and what
administrators write: a summary, whether the catalog may list it, the owning team, and a link to reach that team.
Its environment is its gateway's, as [ADR 0014](0014-environments.md) has it for every record made from a gateway.

**Adopting writes to MOSAIC's records and nothing else.** No policy, product, key or logging setting changes in
API Management, in `observe` or in `manage`. The API's own settings keep deciding who can call it. The service
that adopts holds no Azure client. It decides from what the last sync read, so it doesn't read Azure either.

**An API is governed as one kind only:** a model, an MCP server or an ordinary API. Two records for one API would
let two sets of grants and limits describe the same calls. Each import refuses an API that's already governed as
another kind, names it, and imports nothing. Both imports and adoption hold one lease per gateway while they check
and record, so two administrators can't file one API two ways at the same moment.

**MOSAIC's own APIs aren't offered.** An API MOSAIC created for a model, a pool or an MCP server is left out, going
by what each apply recorded and not by the name. MCP servers aren't offered either.

**Adoption follows ADR 0005 otherwise.** One name the last sync didn't see refuses the whole request. Adopting an
API again refreshes what the gateway says and keeps what administrators wrote. Removing the record leaves the API as
it is, and removing a gateway removes its records.

**The Models import still offers every API,** for ADR 0005's reason. Nothing already filed as a model moves by itself.

**The owning team is plain text.** MOSAIC has no list of teams to choose from, and a grant or an approval doesn't
depend on it. The contact has to be a web or mail link, because people will follow it.

## What this doesn't do yet

- **Grants, requests and the portal.** A grant can't name an API, so nobody can request one and no approval policy
  can cover one. Issue 207 rules out automatic approval for APIs. The server has to refuse it in the same change that
  lets a grant name an API, because an approval policy accepts every kind a grant can name.
- **Usage.** Calls to a governed API aren't counted.
- **The console.** There's no APIs page. These records are reached through MOSAIC's own API.
- **Registering a new API** from an OpenAPI description, and presenting an API's operations as an MCP server.

## Open questions

These change what the product does, so the maintainer decides them. **None is decided.** A recommendation is only that.

### What does "managed" mean for an adopted API?

| Option | What it means |
| --- | --- |
| Record only | MOSAIC never writes anything for an adopted API. Its owner keeps giving out access. |
| Beside | After a reviewed plan, MOSAIC adds its own product, limits and keys next to the API, and never edits the API's policy. Access that existed before keeps working. Keys only, no Entra tokens. |
| Inside | Beside, plus one MOSAIC line in the API's own policy, so that every caller is checked. MOSAIC would edit a policy it didn't write for the first time. |

*Recommendation: beside.* Replacing the policy of an API MOSAIC doesn't own isn't an option in any of them.

### What does a call without tokens cost?

| Option | What it means |
| --- | --- |
| No price | Calls, latency and errors only, as for MCP servers today. |
| Per 1,000 calls | An optional rate on each API, off by default, that counts toward budgets. |
| Per call and per GB | Also needs request and response sizes, which MOSAIC doesn't read today. |

*Recommendation: an optional rate per 1,000 calls.*

### What happens to products and subscriptions that already reach an API?

| Option | What it means |
| --- | --- |
| Show and link | List them. An administrator can link a key to a person or application for reporting. MOSAIC changes none. |
| Turn each into a grant | One step, but it creates grants nobody reviewed, and a product's key would look like access to one API while it opens several. |
| Leave them out | Their calls stay unattributed until callers move to new keys. |

*Recommendation: show and link.*

## Consequences

- Adoption carries no risk to a running API and needs no Azure role beyond reading the gateway.
- `POST /gateways/{id}/import-apis` and `POST /gateways/{id}/import-mcp-servers` can now answer `409` with the reason
  `governedAsAnotherKind`. Before, no API had a third kind to conflict with.
- A record can outlive its API, as ADR 0005 accepts for models. Reading one API says whether the latest sync still
  saw it.
- Publishing doesn't check for a governed API's record. MOSAIC never publishes over an API that exists, but if an
  adopted API is deleted in Azure and MOSAIC later publishes under the same name, both records remain until someone
  removes the older one.
- Changing an API from a model to an ordinary API means removing one record and adopting the other. A grant names the
  record, so grants don't follow.
