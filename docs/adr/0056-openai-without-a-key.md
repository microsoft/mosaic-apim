# ADR 0056: Signing in to the OpenAI API without a key

**Status:** Accepted. Tested offline only. No gateway has signed in to OpenAI, so **Apply is off** for
these endpoints. An endpoint with a key isn't affected.

**Builds on:** [ADR 0043](0043-token-exchange-for-other-clouds.md), whose token exchange this uses, and
[ADR 0045](0045-openai-api.md), whose endpoints, hosts and request rules it keeps.

## Context

A gateway calls the OpenAI API with a project key from Key Vault. A key can leak, and someone has to
replace it. OpenAI also lets a workload trade its own identity token for a short-lived OpenAI token. ADR
0043 left that out, because the call was documented only through OpenAI's SDK.

OpenAI now documents the call itself. This was read directly on 28 December 2026:

- One request, `POST https://auth.openai.com/oauth/token`, with a JSON body. It names an identity
  provider and a service account, and carries the Microsoft Entra token. There's no client secret.
- The token lasts an hour at most, and never longer than the Entra token it was traded for. The answer says
  how long.
- The customer sets up a **workload identity provider** (whose tokens to accept, by issuer and audience) and,
  on it, a **mapping** (which identity may sign in, and as which service account).
- The token can do what the service account can, unless the mapping's permissions narrow it. It can't call
  OpenAI's administration API.

## Decision

**An OpenAI API endpoint has a key or sign-in settings, never both.** The settings are the identity
provider's ID, the Entra application ID URI, and the gateways that can sign in. None is secret. MOSAIC
stores no key and never calls OpenAI for these endpoints, so **Check key** and reading OpenAI's model list
don't apply.

**The policy is a description, not new code.** OpenAI's call is one `TokenExchange` step. Where the
exchange goes, how the token is kept, and what happens when it fails are ADR 0043's: after every check, in
the gateway's own cache until shortly before it ends, and a `502` with no fallback. The error body has the
shape OpenAI's clients read. Everything else in the policy is what an endpoint with a key gets.

**The administrator ticks the gateways.** MOSAIC can't read a mapping, because that takes an administrator
key. So it works as it does for Anthropic: a tick records the object ID the gateway had, and a review, and
Apply, refuse a gateway that isn't ticked or whose identity changed. Both providers now share that code.
What an Anthropic endpoint does and says hasn't changed.

**Each ticked gateway names its own service account.** OpenAI's guide says it "enforces a unique mapping
for each (provider, service account) pair". We read that as one mapping, so one gateway, for each service
account under a provider. The guide doesn't say it outright. Two gateways with the same service account are
therefore allowed, with a warning, and the design works under either reading.

**Only the gateways can change later.** Another identity provider or audience is another endpoint. A new
service account for a gateway needs a new review, and Apply stops if it changes while Apply is checking.

**What was applied keeps the sign-in it was applied with.** MOSAIC refuses to replace a policy it doesn't
recognize, and it recognizes its own by rendering it again. After the service account changes, the gateway
still runs the old one, so that rendering uses the sign-in stored with the applied access. The review shows
the old and the new service account.

**The guide asks for version 2 Entra tokens, and OpenAI's audience is then the client ID.** Microsoft's
[claims reference](https://learn.microsoft.com/entra/identity-platform/access-token-claims-reference) says
that a version 2 token's audience is always the client ID. OpenAI's Azure guide says to use the application ID
URI, but its sample token has a version 2 issuer beside `appid`, a claim that only version 1 tokens have. We
follow Microsoft, which issues the tokens. The guide for Anthropic already does. MOSAIC's own setting stays
the application ID URI, because that's what a gateway asks Entra for.

**What isn't known is said, and blocks nothing.** The review says that:

- MOSAIC can't check the mapping, so a wrong one shows up as a `502` on the first call;
- the token is as broad as its service account, unless the mapping narrows it;
- OpenAI's pages don't say whether this works with a regional address. The sign-in goes to one worldwide
  address, with the gateway's identity token and no prompts;
- on an Azure Government gateway, requests and the identity token leave Azure Government. OpenAI's pages
  don't say whether it accepts tokens from there, and it hasn't been tested.

**Apply waits for a check of its own.** `tokenExchange` for the OpenAI API is required only of an endpoint
without a key. A real gateway has to show it against a real OpenAI organization.

### Choices shown to the maintainer

| Choice | Status |
| --- | --- |
| The console's form reuses the layout picked for Anthropic | Decided 28 December 2026 |
| A mapping matches the gateway's object ID, which MOSAIC already reads and shows. OpenAI's example uses the identity's client ID | Shown 26 December 2026, not changed |
| Every OpenAI region is allowed, with the notice above | Shown 26 December 2026, not changed |
| Each ticked gateway gets its own service account box in the form | Asked 28 December 2026, open. The API takes one for each gateway either way |

## Consequences

- **The console doesn't know these endpoints yet.** They're registered through the API, and until the console
  is changed it describes them as if they had a key to check.
- **An older MOSAIC can't read these records**, and one of them fails the whole list of endpoints. Remove
  them before [going back to a version without this change](../upgrades.md). An OpenAI endpoint with a key
  is stored as before.
- A mapping that's changed or removed at OpenAI can keep working for up to an hour, until the gateway's
  token ends.
- Any identity in the tenant can ask Entra for a token with the endpoint's audience. Only the mapping stops
  it, so a mapping has to name one gateway's exact object ID.
- **Calls can fail for up to 30 seconds** if the gateway trades an Entra token that's about to end. OpenAI's
  token ends with it, but the shared exchange keeps every token for at least 30 seconds. With less than that
  left, calls get OpenAI's refusal from when the token ends until the 30 seconds are up. Then the gateway signs
  in again. We don't know whether API Management ever hands out a token that close to its end. The minimum is
  part of the policies for Google and Anthropic too, so changing it is a change of its own.

## What only a real run can show

- OpenAI accepts a gateway's **system-assigned** identity. Its Azure guide shows only user-assigned ones.
- **The same Entra token is accepted again** after an hour. Azure reuses a gateway's token for up to a
  day, so if OpenAI refused it, calls would stop after the first hour.
- An Entra token that lasts a day is accepted at all.
- The issuer and the client ID as the audience are what OpenAI compares.
- Which mapping permissions are enough for Chat Completions.
- Whether it works with a regional address.

## Alternatives considered

- **One service account for the whole endpoint.** One field fewer, but under our reading of OpenAI's guide
  only one gateway could ever sign in.
- **Refuse two gateways with one service account.** It would block a setup OpenAI may allow.
- **Let MOSAIC create the mappings.** It would have to hold a key that manages the whole organization.
- **Allow only `api.openai.com` until a region is tested.** Where data goes is the customer's decision.

## Not included

Model pools, self-hosted gateways, user-assigned identities, the certificate sign-in OpenAI also documents,
and OpenAI's usage and cost reports.

## Sources

Read on 28 December 2026:
[reference](https://developers.openai.com/api/reference/workload-identity-federation),
[guide](https://developers.openai.com/api/docs/guides/workload-identity-federation) and
[Azure guide](https://developers.openai.com/api/docs/guides/workload-identity-federation/microsoft-azure), and
Microsoft's [access token claims
reference](https://learn.microsoft.com/entra/identity-platform/access-token-claims-reference).
