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
another kind, names it, and imports nothing. That includes a name that has two records from before this rule: neither
kind can be imported again until one record is removed.

**One lease per gateway guards the rule.** Both imports, adoption, a new draft MCP publication and removing the
gateway each hold it while they check and record. The lease runs out by itself, so a crash can't block a gateway.
A holder therefore renews it before every write, and gives up on a write that takes longer than the lease is sure to
last. If it lost the lease it starts no more writes. What it had already recorded stays, so a request that stalled can
be left partly done, and says so.

**Removing a gateway holds the same lease,** so nothing adopts or imports an API of a gateway that's going away. It
takes the lease before it deletes anything, so a refusal leaves the gateway as it was. The gateway's records go in
batches, each its own leased write, and the gateway's own record goes last. A removal that stops partway says so, and
removing the gateway again finishes it.

**MOSAIC's own APIs aren't offered.** An API MOSAIC created for a model, a pool or an MCP server is left out, going
by what each apply recorded and not by a name that looks like MOSAIC's. An apply records an API only once it exists,
so while one is running, or its outcome is unknown, the names it would create are left out too. Once an apply or a
cleanup has settled, only the APIs it recorded are. MCP servers aren't offered either.

**A draft doesn't govern an API.** An MCP publication has a server record before anything is on the gateway. Until it's
applied, that record doesn't stop anyone adopting the API that has its name, because MOSAIC won't publish over an API
it didn't create. A server that someone imported counts even when a draft points at it. A new draft can't take the
name of an API that's already governed as another kind.

**Adoption follows ADR 0005 otherwise.** One name MOSAIC hasn't observed refuses the whole request. As with the
imports, that's judged by what MOSAIC still has on record: a sync that couldn't read something keeps what an earlier
one saw ([ADR 0004](0004-gateway-onboarding-and-policy-abstraction.md)). So an API deleted in Azure can be adopted
after such a sync. `inLatestSync` says what is known: true when the latest sync saw the API, false when a sync that
read everything didn't, and null when the latest sync failed or missed something, so nobody can say. Adopting an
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

## Known limits

- **A write that was already sent can land late.** A holder that gives up on a write lets the lease go, but Cosmos may
  still be working on what it was sent. If that write lands after the next holder has decided, an API can end up with two
  records, or a record can outlive its gateway. It takes a write that stalls for 30 seconds and then succeeds.
  Checking who holds the lease in the same Cosmos transaction as the record would close this. The two are in one
  container and one partition, so that's possible, but every write under the lease would have to carry the check.
- **Applying a publication doesn't check for a governed API's record,** and neither does creating a draft for a model
  or a pool. MOSAIC never publishes over an API that exists, but if an adopted API is deleted in Azure and MOSAIC then
  publishes under the same name, both records remain until someone removes the older one.

## Consequences

- Adoption carries no risk to a running API and needs no Azure role beyond reading the gateway.
- `POST /gateways/{id}/import-apis` and `POST /gateways/{id}/import-mcp-servers` can now answer `409` with the reason
  `governedAsAnotherKind`. Before, no API had a third kind to conflict with.
- A record can outlive its API, as ADR 0005 accepts for models. Reading one API says whether the latest sync still
  saw it.
- Editing a model's or an MCP server's catalog entry answers `409` when someone removed or changed the record
  meanwhile. Before, the edit could bring a removed record back.
- Changing an API from a model to an ordinary API means removing one record and adopting the other. A grant names the
  record, so grants don't follow.
