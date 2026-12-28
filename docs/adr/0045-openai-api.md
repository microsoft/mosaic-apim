# ADR 0045: GPT models from the OpenAI API

**Status:** Accepted. Tested offline against doubles of Key Vault and API Management. The gateway's part is
[proven on a real gateway](../verification.md#openai-stream-usage-proof-2026-12-23) with a pretend model, so
Apply is open. No call has been made to OpenAI.

**Changed by:** [Reading a provider's model list](0051-provider-model-lists.md). Where an administrator
turns it on, MOSAIC may also read and keep part of OpenAI's list. **Check key** still doesn't.
[Signing in without a key](0056-openai-without-a-key.md) is a second way to reach OpenAI, with Apply off
until it's proven.

**Builds on:** [ADR 0034](0034-next-model-providers.md), which chose this provider,
[ADR 0037](0037-forwarding-to-openai-compatible-endpoints.md) for forwarding Chat Completions,
[ADR 0018](0018-key-authenticated-backends.md) for keys the gateway reads from Key Vault, and
[ADR 0039](0039-anthropic-api.md) for **Check key**. **Makes an exception to:**
[ADR 0012](0012-format-aware-model-publishing.md).

## Context

An administrator could already register `https://api.openai.com/v1` as an OpenAI-compatible endpoint.
That left four gaps:

- Nothing told them that OpenAI has regional addresses, or what each one promises.
- An administrator key was accepted like any other. It manages the whole organization and can't call a
  model.
- Nothing could show whether OpenAI accepts the key before a caller used it.
- OpenAI leaves token counts out of a stream unless the caller asks for them, so MOSAIC recorded those
  calls as unknown usage.

## Decision

**OpenAI is a provider of its own, `openAi`, on the existing Chat Completions path.** Forwarding,
request rules, limits and token counting are the ones every compatible provider gets. What's added is
below.

**The hosts are pinned.** Eleven are accepted: the global host, and one for each region in OpenAI's
[data residency guide](https://developers.openai.com/api/docs/guides/data-residency). The console offers
them as a list, so nobody types an address. Any other host, port or path is refused, because the gateway
sends that address a key. OpenAI's own domain is also refused as a generic OpenAI-compatible endpoint,
so the protections here can't be skipped by accident.

**Every region is offered, with what it promises.** Six regions store and process requests. Four only
store data, and the global host promises neither. MOSAIC says which it is at registration and in the
review, and blocks none of them. It doesn't determine whether an address or a project is inside OpenAI's
FedRAMP boundary. Customers decide their own boundary.

**Endpoints are told apart by name.** Projects share a host, and one organization may register a project
for production and another for development.

**An administrator key is refused** when it's pasted, and flagged when it's in Key Vault. **Check key**
never sends one.

**The key is checked only when an administrator asks.** **Check key** sends one `GET /v1/models` request,
which runs no model. OpenAI lists no charge for it, and doesn't say outright that it's free. The rules in
ADR 0039 apply: MOSAIC sends it and not the gateway, a good answer proves only that OpenAI accepts the
key, and a refusal blocks nothing.

**The gateway asks for token counts on streamed calls.** When a call is streamed and doesn't already ask,
the policy sets `stream_options.include_usage` to `true`. This is a named exception to ADR 0012's rule
that MOSAIC doesn't edit a request body, so it's kept narrow:

- It applies only to providers in `STREAM_USAGE_PROVIDERS`. A generic compatible endpoint's calls are
  forwarded as they were sent.
- A call that isn't streamed, or that already asks, isn't changed.
- Otherwise the field is set inside the caller's own text, and every other character is forwarded as they
  sent it, including any other stream options.
- A streamed call the gateway can't set the field on is refused with `400`. It's never forwarded
  uncounted.
- A call that a server could read differently from the gateway is refused too, streamed or not. API
  Management's JSON library accepts more than strict JSON does, and keeps the last of two fields with one
  name. In a body with `"stream":true,"stream":false` it sees no stream, but a server that keeps the first
  would stream without counts. So a name at the top level or in `stream_options` can appear only once and
  can't have escapes, and `stream`, `stream_options` and `include_usage` can't appear in another case, such
  as `Stream`. Single quotes, bare names and comments aren't accepted.

The check is the one pools and US-only processing use. It's described in
[ADR 0024](0024-model-pools.md#setting-a-field-in-a-request-body). Since 23 December 2026 the policy also
refuses a name that's repeated deeper down, such as in a tool, before any of its checks read the body
([the same ADR](0024-model-pools.md#checking-a-body-before-deciding-from-it)).

**Apply waits for proof of that step.** The [recorded gateway run](../verification.md#compatible-chat-proof-2026-12-22)
confirmed forwarding, key safety and token counting, with bodies forwarded unchanged. It didn't cover
an edited one. So `openAi` needs a fourth check, `streamUsage`. A real gateway
[passed it](../verification.md#openai-stream-usage-proof-2026-12-23) on 23 December 2026, which opened Apply.
The other three keep their earlier record.

**Administrators enter the prices**, under the `openai` cloud. MOSAIC recognizes the hosts but ships no
prices for them.

## Alternatives considered

- **Keep OpenAI as an OpenAI-compatible endpoint, and add hints.** Less code, but an administrator key
  would still reach a gateway, and streamed calls would still go uncounted.
- **Refuse a streamed call that doesn't ask for usage.** It leaves the body alone, but breaks most
  existing clients until each is changed.
- **Leave streamed usage unknown.** Budgets and cost reports would silently miss it.
- **Set the field on the parsed body, and write that back.** It's shorter, but it can change the prompt.
  API Management's JSON library reads a message that is only a timestamp as a date and writes it in another
  form: `2026-12-22T10:00:00.000Z` becomes `2026-12-22T10:00:00Z`, and an offset can move to the gateway's
  time zone. So the gateway reads the body as JSON only to decide and to check.
- **Offer only the regions that also process requests.** Safer by default, but it makes the customer's
  decision for them.
- **Apply now, on the recorded run.** The step that edits the body is the part that run didn't cover.

## Consequences

- A stream ends with one more chunk, which has `usage` and an empty `choices` list. Client code that
  expects a choice in every chunk has to allow for it.
- A new OpenAI region needs a MOSAIC change before it can be registered.
- An endpoint already registered as OpenAI-compatible at OpenAI's address keeps working. To get the
  behavior here, register it again as the OpenAI API and publish from that. One that was never opted in
  to chat has to be registered this way.

## Not included

- **The Responses API, embeddings, images and audio.** Only Chat Completions is published.
- **Model pools.** No provider that serves Chat Completions outside Azure can join one yet.
- **Token exchange** instead of a key. Added on 28 December 2026
  ([ADR 0056](0056-openai-without-a-key.md)).
- **OpenAI's usage and cost reports.** They need the administrator key, which has to stay away from the
  gateway.
- **Gateways in Azure Government.** Added on 23 December 2026
  ([ADR 0041](0041-bedrock-from-azure-government.md#amendment-2026-12-23-anthropic-and-openai-endpoints)).

## Sources

Read on 22 December 2026: [data residency](https://developers.openai.com/api/docs/guides/data-residency)
and [administrator keys](https://developers.openai.com/api/docs/guides/admin-apis).
