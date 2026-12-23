# ADR 0032: Fall back across models in a fallback pool

**Status:** Accepted

**Amends:** [ADR 0024](0024-model-pools.md), which kept every pool model to deployments of one
model. A fallback pool's model chains several models, in tiers. Everything else in ADR 0024 holds.

## Context

ADR 0024's pools spread one model's traffic over its deployments. When every deployment of a
frontier model is throttled or failing, callers get an error, even when a smaller model on the
same gateway could have answered. Administrators asked for an ordered preference across models
([#205](https://github.com/microsoft/mosaic-apim/issues/205)): try the frontier model first, then
a cheaper or more available one, and say which model answered.

Falling back to another model changes what callers get. Its context window, features, and price
can differ, so the administrator has to see those differences before publishing, and callers and
reports have to see which model served each call.

## Decision

### A fourth pool type, with tiers

- A **fallback** pool type joins breaker, preferential, and linear. Each of its pool models has
  **tiers**, numbered from 1 without gaps. Each tier serves one model, from one or more
  deployments, and no two tiers serve the same model. Tier 1's model is the pool model's model.
- Requests try tier 1 first, then each later tier in turn. Within a tier, members are tried in the
  administrator's order, as a linear pool's are. A failure moves a request on according to the
  pool's failure handling: **throttling**, or **throttling and errors**.
- Every member is a target of its own, with no backend pool. Each member reached with the
  gateway's identity has its own circuit breaker, with the pool's preset, wherever the gateway's
  tier has breakers. A tripped member answers 503 at once, so the request moves on without waiting
  for it, and the next request skips it too while its breaker is open. Members reached with a key
  have no breaker, as in ADR 0024's phase 3.
- A Consumption-tier gateway has no circuit breakers, so there every request starts at tier 1. The
  plan says so.
- One request makes at most 10 attempts, as in a linear pool, so a fallback pool model has at most
  10 active members across its tiers.
- Members on different versions are refused within a tier, unless the administrator allows mixed
  versions. Each tier is compared with its own model and version, at plan time and in health.
- Other pool types refuse tiers, and their stored records and intent digests don't change.

### No cross-vendor chains

Every tier must serve the pool's vendor through the pool's API shape, as every member of any pool
must. A Claude model can fall back to another Claude model, and a GPT model to another GPT model,
but not one to the other. Requests and responses differ between API shapes, and the policy would
have to translate them, which ADR 0012 keeps out of the gateway.

### The `model` field

Callers send the pool model's public name, as for any pool, and never name a tier. Where callers
name the model in the request body, the policy writes each attempt's deployment name or Bedrock
model ID there, so each tier gets the model it serves. Everything else in the body stays as the caller
wrote it ([ADR 0024](0024-model-pools.md#setting-a-field-in-a-request-body)). For the Azure OpenAI shape, which names
the model in the route, each member's backend URL carries its own deployment, as in any pool.

### Entitlements

A grant is on the pool model, so it covers every tier. Callers can't ask for one tier or avoid
another, and granting a pool model means accepting its fallback models. An administrator who
wants a caller to reach only the frontier model grants a different pool model, or a publication.

### Budgets, quotas, and the safeguard

The cost center's budget check, its pooled quotas, and the pool's safeguard all run before routing
and count the pool model, not a tier. Fallback never lets a call past a limit, and a call that
falls back counts once.

Spend is priced at the member deployment that served the call, as in ADR 0024, and that deployment
serves its tier's model. A call that tier 2 answered is priced at tier 2's model.

### What the plan shows

Before publishing, the plan:

- names the chain;
- warns when a tier has no active deployment, so requests skip it;
- compares each later tier with tier 1: a smaller context window or output limit, the features tier
  1 has and it lacks, and capabilities MOSAIC couldn't read;
- warns when a later tier's token price is higher than tier 1's, from the
  [price list](0020-price-list.md).

These are warnings, not refusals. A smaller fallback model is often the point.

### Saying which model answered

The policy sets two response headers whenever a tier answered:

- `x-mosaic-served-model`: the model the tier serves;
- `x-mosaic-model-tier`: its tier number.

A response that every attempt failed gets ADR 0024's generic error, without these headers. Usage
traces already name the member deployment, so Analytics, chargeback, and the usage report place
each call on the model that served it with no new telemetry.

## Alternatives considered

- **A backend pool per tier.** API Management's priority groups could express tiers, but a backend
  pool's members must share one request body, and each tier's model needs its own `model` value.
- **Chains across pool models.** A pool model could name another as its fallback. That would make
  a grant on one pool model reach another model's deployments through a second grant check, and
  would let chains form loops.
- **Letting callers opt out with a header.** It would split one grant into several behaviors. A
  caller that must reach one model gets a pool model or publication for it.

## Consequences

- Callers of a fallback pool model can get answers from a smaller or different model. They can read
  `x-mosaic-served-model` to tell, and administrators see the differences in the plan.
- A later tier that costs more raises spend without any change to the caller's behavior. The plan
  warns about it, and budgets still cap it.
- On a Consumption gateway, a saturated tier 1 adds its attempts to every request.
