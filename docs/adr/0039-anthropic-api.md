# ADR 0039: Claude from the Anthropic API

**Status:** Accepted. Tested offline against doubles of Key Vault and API Management. No call has been
made to Anthropic.

**Changed by:** [Reading a provider's model list](0051-provider-model-lists.md). Where an administrator
turns it on, MOSAIC may also read and keep part of Anthropic's list. **Check key** still doesn't.
[Anthropic's usage and cost figures as billing data](0055-anthropic-billing-data.md) can now set a price.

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

**A key is checked only when an administrator asks.** **Check key** on the endpoint sends the key to
Anthropic once, in a `GET /v1/models` request, which lists models and runs none. MOSAIC sends it, not
the gateway. Until then the key is reported as not checked. Registering an endpoint, replacing its key
and MOSAIC's own background work never send it.
- A good answer means only that Anthropic accepts the key. It doesn't prove the key may call a listed
  model, so MOSAIC doesn't say so, and doesn't keep the list.
- A refusal is reported and blocks nothing. A gateway calls from another address, so an IP allowlist
  can give it a different answer.
- The check is a small shared piece, in `integrations/provider_key_check.py`. Another provider that
  has such a request adds its host, its headers and what its answers mean.

**A Console administrator key is refused** when it's pasted, and flagged when it's in Key Vault. The
check never sends one.

**Callers can't choose the workspace.** The gateway removes a caller's `anthropic-workspace-id` header,
so usage stays in the workspace the administrator chose. A key scoped to the whole organization needs
that header, so it doesn't work here.

**A published model's key can't be used for another model.** The gateway refuses a request that names
any other model, or whose body it can't read. Governed access and pools already checked the model. It also
refuses a body that names a field twice, so Anthropic can't read another model than the gateway did
([ADR 0024](0024-model-pools.md#checking-a-body-before-deciding-from-it)).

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
- **Check the key at registration, or on a schedule.** It would catch a wrong key without a click, but
  it sends a credential out of Azure when nobody asked for that. Anthropic's documentation lists no
  charge for the request, and doesn't say outright that it's free.
- **Check the key by calling a model.** It would prove more, but it's billed.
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
- The policy sets the field inside the caller's own text, so every other character reaches Anthropic as it
  was sent. A message Anthropic could read differently from the gateway is refused with `400`.
  [ADR 0024](0024-model-pools.md#setting-a-field-in-a-request-body) says how, and why. Until
  22 December 2026 the policy wrote the body back from parsed JSON, which could change a prompt.

## Not included

- **Token exchange** instead of a key. It was added later, and
  [ADR 0043](0043-token-exchange-for-other-clouds.md#anthropic) records it.
- **Gateways in Azure Government, with a key.** Added on 23 December 2026
  ([ADR 0041](0041-bedrock-from-azure-government.md#amendment-2026-12-23-anthropic-and-openai-endpoints)).
- **Anthropic's usage and cost reports.** They need an administrator's credential, which has to stay away
  from the gateway. An upload that keeps it away from MOSAIC too was added on 28 December 2026
  ([ADR 0055](0055-anthropic-billing-data.md)).

## Sources

Read on 22 December 2026: [data residency](https://platform.claude.com/docs/en/manage-claude/data-residency),
[administrator keys](https://platform.claude.com/docs/en/manage-claude/admin-api-keys),
[API overview](https://platform.claude.com/docs/en/api/overview),
[authentication](https://platform.claude.com/docs/en/manage-claude/authentication),
[listing models](https://platform.claude.com/docs/en/api/models/list),
[errors](https://platform.claude.com/docs/en/api/errors),
[IP allowlists](https://platform.claude.com/docs/en/manage-claude/ip-allowlist).
