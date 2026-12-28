# ADR 0043: Sign the gateway in to other clouds by exchanging its token

**Status:** Accepted

**Builds on:** [ADR 0037](0037-forwarding-to-openai-compatible-endpoints.md) (proofs decide whether
Apply opens) and [ADR 0034](0034-next-model-providers.md), which said to build this once.

## Context

Google Vertex AI, OpenAI and Anthropic each document a way for a workload to swap a Microsoft Entra
token for a short-lived token of their own. No key is stored, so nothing has to be rotated and
nothing can leak from a vault. MOSAIC recorded that choice for Vertex AI but couldn't write a policy
that does it ([#130](https://github.com/microsoft/mosaic-apim/issues/130)).

MOSAIC also offered two other Google sign-in methods, a service-account key and an API key. Neither
was ever usable. A service-account key needs a signing step that API Management doesn't document.
Google's API keys for this service are blocked by default in its organizations.

## Decision

### One module that any provider can use

`integrations/token_exchange.py` writes the policy. A provider is a short description: the Entra
audience, one or two fixed HTTPS calls, and which field of each answer holds the token. The policy:

1. looks for a cached token;
2. if there is none, asks Entra for a token of the gateway's own identity, for the agreed audience;
3. makes each call in turn. The second uses the first one's token;
4. caches the result until five minutes before it expires. Where the provider's administrator sets how
   long a token lasts, that is read from the answer. A token that lasts under ten minutes is kept for
   half its life;
5. sets `Authorization: Bearer`.

It runs after MOSAIC's authorization and limits, so a refused call never reaches the provider. The
gateway's Entra token goes only to the exchange address, never to the model.

The Entra audience is the application ID URI of an app registration made for that provider. Entra's own
token-exchange audience, `api://AzureADTokenExchange` in any Azure cloud, is refused: a token for it could
be used to sign in to Entra. `integrations/entra_audiences.py` holds that rule, and sign-in to MCP servers
uses it too. It's checked at registration, and again when the policy is written, so an endpoint saved
before the rule can't be published. Its review says to register it again.

### Where it goes

The exchange is in the API policy, straight after the line that includes MOSAIC's policy fragment.
The other two ways to sign in, a managed identity or a key, stay in the fragment. This one can't,
because API Management
[doesn't support looking up a cached value in a fragment](https://learn.microsoft.com/en-us/azure/api-management/cache-lookup-value-policy#usage-notes).
The code refuses to write it anywhere else. An API can have only one exchange, because API Management
allows each cache policy once in a section.

### No fallback

If a step gives no token, the call ends with a 502 that says only that sign-in failed. A trace
records which step it was, and never what the provider answered. Nothing falls back to another
sign-in method.

### The token stays in the gateway

It's kept in API Management's built-in cache, never in an external one, because another system could
read that. The cache key names the exact configuration, so two endpoints share a token only if they
would have been given the same one. Anyone who can edit policies on the gateway could read the
cached token, as they could read a key today.

### Vertex AI

- The two calls are Google's token service, then a one-hour token of the service account named on
  the endpoint. Google now recommends granting access directly, without a service account. MOSAIC
  keeps the service account because saved endpoints already name one, and because Google's pages
  don't confirm the direct way for Vertex AI. It's one step fewer, so it can be added later.
- Registration needs one new value, the **Microsoft Entra application ID URI**: what the gateway
  asks Entra for, and what the Google identity provider must allow. An endpoint saved without it has
  to be registered again.
- The form offers only this sign-in method. An endpoint saved with another keeps its record and
  says that it can't be published.
- The policy writes the full Google address for each operation. A caller can't choose the project,
  location or model.
- Requests are held to the same kind of allowlist as in ADR 0037: Google's standard fields, text and
  inline images, and functions the caller's application runs. The system instruction is held to it
  too. A function's result can be data but can't carry images or files of its own.

### Anthropic

Added on 23 December 2026 for [#245](https://github.com/microsoft/mosaic-apim/issues/245). An Anthropic API
endpoint has either a key, as in [ADR 0039](0039-anthropic-api.md), or these settings, never both.

- It's one call, to `https://api.anthropic.com/v1/oauth/token`, with the customer's organization ID, the ID
  of a rule in their Claude Console, and a workspace ID if the rule covers all workspaces, or more than
  one. None is secret.
- **MOSAIC doesn't read the rule.** That takes a token that manages the whole Anthropic organization. So
  the administrator ticks the gateways the rule covers, and MOSAIC stores the object ID each one had. A
  review, and Apply, refuse a gateway that isn't ticked or whose object ID has changed, and name the one to
  add. A tick is a statement and not proof: if the rule is wrong, the first call gets the 502. The form and
  the review say so.
- **The identity is the system-assigned one**, because the policy names none and that's what API Management
  then uses. MOSAIC records which kind it read, and doesn't let a gateway with only user-assigned identities
  be ticked. A review that can be applied, and Apply, read the identity from Azure again. Apply also reads
  the ticks again just before it starts. An untick after that is the same as one after the model is
  published: it doesn't stop the model.
- The gateways can be changed on a registered endpoint. The IDs can't, because another rule is another
  endpoint.
- **Azure Government gateways are allowed, with a warning.** No key is kept there, and where the data may go
  is the customer's decision. The warning also says that it hasn't been tested from there.
- A record with neither a key nor these settings is refused, and never gets the gateway's Azure token
  ([ADR 0018](0018-key-authenticated-backends.md#amendment-2026-12-22-who-gets-the-gateways-azure-identity)).
- Pools and self-hosted gateways refuse these endpoints for now. A pool has to go on when one member fails,
  and a failed sign-in ends the call.
- Apply stays off until a check of its own is recorded. Vertex AI's checks don't count for it.

## Consequences

- The OpenAI integration can add a description instead of a second mechanism. When this was written, its
  exchange call wasn't documented outside its SDK. It is now, and
  [ADR 0056](0056-openai-without-a-key.md) adds it.
- A rule that's changed or turned off at the provider has no effect until the gateway's cached token
  expires. For Anthropic that can be up to a day, so the guide recommends a one-hour lifetime.
- The first call after a token expires is slower by the exchange, usually well under a second.
- Consumption gateways can't use this, because they have no built-in cache. MOSAIC refuses Anthropic
  without a key on them. They already can't publish Vertex AI models, because they have no token limits.
- Everything here is tested offline only. Apply stays off for Vertex AI until its three proofs are
  recorded, and for Anthropic without a key until its one is. OpenAI without a key has one of its own too.

## Alternatives considered

- **Store a Google key.** Simplest, but it brings back the key to rotate, and Google advises against
  it for production.
- **Exchange the token in MOSAIC and give it to the gateway.** MOSAIC would hold provider tokens and
  sit in the path of every call.
- **Exchange on every call, with no cache.** Each call would wait for up to two more.

## Correction, 23 December 2026

This record used to say that Anthropic lets one Entra token be exchanged only once. That holds only for a
token with a `jti` claim. [Anthropic's reference](https://platform.claude.com/docs/en/manage-claude/wif-reference#jwt-verification)
says: "Assertions without a `jti` claim are not subject to it." Its
[guide for Microsoft Entra](https://platform.claude.com/docs/en/manage-claude/wif-providers/azure) shows a
managed identity's token without that claim. It matters because Azure reuses an identity's token for up to
24 hours, so a gateway has to exchange the same one again. Nobody has tested this live, and it's part of
[the check](../verification.md#models-outside-azure).
