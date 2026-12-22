# ADR 0035: Claude from the Anthropic API

**Status:** Accepted. Tested offline against doubles of Key Vault and API Management. No call has been
made to Anthropic.

**Builds on:** [ADR 0034](0034-next-model-providers.md), which chose this provider,
[ADR 0018](0018-key-authenticated-backends.md) for keys the gateway reads from Key Vault,
[ADR 0010](0010-publishing-models-into-apim.md), and [ADR 0024](0024-model-pools.md).

## Context

MOSAIC publishes Claude from Microsoft Foundry and AWS Bedrock. Customers also buy it directly from
Anthropic, at `https://api.anthropic.com`. The direct API takes the same requests, but it differs in
five ways that matter here:

- It serves `/v1/messages`. Foundry and Bedrock serve `/anthropic/v1/messages`, the path MOSAIC
  publishes.
- Every customer shares one host. A key belongs to a workspace, and reaches every model that workspace
  allows.
- A request can ask for processing in the United States only, for 10% more.
- It has a separate administrator key, which manages the whole organization.
- It's outside Azure.

API Management can rewrite a request's path only before a pool picks a member, so one policy can't give
each member a different path.

## Decision

**The provider's path goes in the backend URL.** The policy strips the published `/anthropic/v1`, and
each backend URL carries its provider's own prefix: `/v1` for Anthropic, and `/anthropic/v1` for the
others. A pool changes to this only when it has an Anthropic API member. Every other pool and
publication renders exactly as before, so nobody has to review unchanged APIs again.

**The host is pinned.** Only `api.anthropic.com` over HTTPS is accepted, because the gateway sends that
address a key.

**Endpoints are told apart by name.** The host can't do it, and one organization may register a
workspace for production and another for development.

**The key is never sent to check it.** MOSAIC confirms that Key Vault holds it, and reports it as not
confirmed. A Console administrator key is refused when pasted, and flagged when it's in Key Vault.

**A published model's key can't be used for another model.** The gateway refuses a request that names
any other model, or whose body it can't read. Governed access and pools already checked the model.

**US processing is a requirement on the endpoint, off by default.**
- The gateway sets it on every message, over whatever the caller sent.
- It's read at each plan and apply, and is part of what's reviewed. Changing it makes a reviewed plan
  stale, and takes effect on a gateway at the next apply.
- In a pool it belongs to the member. A retry on another provider puts back what the caller sent,
  because Foundry and Bedrock don't take the field.
- Its 10% is applied when a price becomes a cost, so the price list keeps the number an administrator
  entered. A price from billing data already includes it.

**Leaving Azure is a notice.** The review says that Anthropic processes the requests outside Azure, and
whether they may leave the United States. It doesn't block, and the console doesn't warn about FedRAMP.
Customers decide their own boundary, and [model providers](../model-providers.md#what-works-today) states
the facts.

**Administrators enter the prices**, under the `anthropic` cloud. MOSAIC recognizes the host but ships
no prices for it.

## Alternatives considered

- **Publish `/v1/messages` for Anthropic.** Simpler, but callers would need another base URL for each
  provider, and one pool couldn't mix them.
- **Always put the prefix in the backend URL.** One rule for everything, but every Claude publication
  and pool would need a new review for no benefit.
- **Check a key with `GET /v1/models`.** It would catch a wrong key early. Anthropic's documentation
  doesn't say whether the call is free, so it's left for a separate decision.
- **Set the US default in the Anthropic workspace.** It works, and suits a customer who wants it for
  every key. MOSAIC can't see it or show it in a review.

## Consequences

- Adding the first Anthropic API member to an applied pool, or removing the last, changes the other
  members' addresses. API Management writes backends and policy one after another, so calls can fail for
  a short time while the change applies. The plan warns about it. If that apply fails partway, some
  members may stay unreachable until it's applied again.
- Turning US processing on or off re-estimates past days, because MOSAIC doesn't store costs or when the
  setting changed.
- Models before Claude 4.6 refuse the US setting. MOSAIC says so, but doesn't stop an administrator from
  requiring it for one.
- The policy rewrites the JSON body to set the field, so its spacing changes, as it already does where a
  pool sets the model.

## Not included

- **Token exchange** instead of a key. It should be built once for Google, OpenAI and Anthropic.
- **Gateways in Azure Government.** MOSAIC doesn't use backend keys there yet
  ([#243](https://github.com/microsoft/mosaic-apim/issues/243)).
- **Anthropic's usage and cost reports.** They need the administrator key, which has to stay away from
  the gateway.

## Sources

Read on 22 December 2026: [data residency](https://platform.claude.com/docs/en/manage-claude/data-residency),
[administrator keys](https://platform.claude.com/docs/en/manage-claude/admin-api-keys),
[API overview](https://platform.claude.com/docs/en/api/overview).
