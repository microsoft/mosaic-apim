# ADR 0037: Forward to OpenAI-compatible endpoints behind recorded gateway proofs

**Status:** Accepted

**Builds on:** [ADR 0018](0018-key-authenticated-backends.md) (keys the gateway reads from Key
Vault), [ADR 0012](0012-format-aware-model-publishing.md) (MOSAIC doesn't translate between
formats) and [ADR 0034](0034-next-model-providers.md) (one generic interface instead of an adapter
per provider).

## Context

MOSAIC could register an OpenAI-compatible endpoint or Google Vertex AI and review a draft, but it
refused to write a policy that forwards calls
([#130](https://github.com/microsoft/mosaic-apim/issues/130)). Three written reasons blocked Apply.
Each named evidence that only a real gateway can give, but nothing said how that evidence would be
recorded, or how one format could move ahead of the other.

These backends are also different from the ones MOSAIC already publishes. They are outside Azure,
MOSAIC has no list of their hosts, and the gateway sends them a key.

## Decision

### A table of proofs decides whether Apply opens

`RUNTIME_PROOFS` in `integrations/generative_protocols.py` lists what a real gateway has to show
for each format:

| Format | Proof |
| --- | --- |
| OpenAI-compatible chat | Calls reach only the approved host |
| OpenAI-compatible chat | The key can't be sent anywhere else |
| OpenAI-compatible chat | Token limits and usage |
| Vertex Gemini | Calls reach only Google |
| Vertex Gemini | Keyless sign-in to Google |
| Vertex Gemini | Token limits and usage |

- A proof is confirmed only by naming its dated entry in [verification](../verification.md). A test
  fails if the entry isn't there, so confirming a proof and recording its evidence are one change.
- The review, Apply, the endpoint page and the token-limit check all read this table. While any
  proof a format needs is missing, the server refuses Apply, whatever the console shows.
- The proofs are about MOSAIC's policy on API Management, not about one customer's endpoint. A
  customer's own key and model access show up on their first authorized call.

This is a different gate from the evidence a self-hosted gateway needs, which each administrator
records for their own runtime and which expires. A publication can need both.

### The policy for OpenAI-compatible chat

It is always a governed publication. After MOSAIC's authorization and limits, the policy:

1. requires the body's `model` to be exactly the declared model. Before that, it refuses a body that names
   a field twice in any object
   ([ADR 0024](0024-model-pools.md#checking-a-body-before-deciding-from-it));
2. accepts only standard Chat Completions fields, text and inline PNG or JPEG images, and function
   tools the caller's application runs. A provider's own fields can start searches or tools that
   the provider runs, so unknown fields are refused rather than passed on. Some servers ignore case
   in field names, so the fields of a part, an image, a tool and a tool choice are held to lists too.
   A message isn't, because clients send back every field a server gave them. It's refused only when
   it spells a field the gateway checks in another case, such as `Content`;
3. removes every credential the caller sent, the caller's cookies, and the two OpenAI headers that
   choose which account is charged;
4. rewrites the request to the one operation and drops all query parameters;
5. sets `Authorization: Bearer` from the Key Vault-backed named value;
6. forwards once, unbuffered so streams flow, and never follows a redirect. A redirect becomes a
   502 with no `Location`.

### What keeps the key on the approved host

- The address is in the API Management backend that MOSAIC writes. Nothing a caller sends can
  change it.
- MOSAIC writes that backend with certificate chain and name checks turned on explicitly, reads it
  back, and fails the apply if API Management didn't keep it exactly. If a DNS answer changes, the
  server it points to can't present the approved host's certificate, so the connection fails before
  any header is sent.
- An inherited gateway or product policy that customizes the backend section stops the review,
  because this policy replaces the inherited forward and would drop it.

### Say where the data goes, and let the customer choose

Registration and the review both say that prompts, images and function messages leave Azure for the
named provider. The notice informs and never blocks: whether that's acceptable is the customer's
decision. It doesn't loosen any of the checks above.

### Base paths

An address can have a base path of up to six plain segments, such as `/openai/v1`. With no path,
MOSAIC uses `/v1`. Dots that climb, encoded characters, queries, ports and an address that already
ends in `/chat/completions` are refused.

## Evidence

The three proofs for OpenAI-compatible chat were confirmed on 22 December 2026, on a Developer-tier
gateway with a pretend model. [Verification](../verification.md#compatible-chat-proof-2026-12-22) has
what was measured and what wasn't. Apply is open for that format, and still refused for Vertex AI.

## Consequences

- A provider that speaks Chat Completions over public HTTPS needs no code in MOSAIC.
- A request that uses a provider's extra fields is refused with a 400. Adding a field is a reviewed
  change to one list.
- Usage for a streamed call is known only if the caller asks for it with
  `stream_options.include_usage`. MOSAIC doesn't edit the request body, so without that field the
  usage can be unknown. Token limits still apply, using API Management's estimate.
- Vertex AI waits for its own proofs. [ADR 0043](0043-token-exchange-for-other-clouds.md) covers its
  keyless sign-in.
- Private hosts and backends with no key are still refused
  ([#246](https://github.com/microsoft/mosaic-apim/issues/246)).

## Alternatives considered

- **Remove the blockers once the code exists.** Offline tests can't show that API Management
  recognizes a format's tokens or refuses a wrong certificate.
- **Ask every customer to run the proof first.** It suits settings that differ for each customer,
  such as Vertex federation, and could be added later. The behavior proven here is the same on
  every gateway.
- **Pass unknown fields through.** It would accept more requests, and let a caller turn on
  provider-run tools that nobody reviewed.
