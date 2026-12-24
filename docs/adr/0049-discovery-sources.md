# ADR 0049: Which model catalogs MOSAIC reads, and what follows from a read

**Status:** Accepted. The Azure Government path is tested offline against test doubles. No live
Government account has been read.

**Extends:** [ADR 0042](0042-model-catalog-watcher-and-onboarding-policies.md), whose watcher and
policies this limits to named paths. **Builds on:**
[ADR 0026](0026-cross-cloud-government-management.md) for Government connections.

## Context

[Model discovery](../model-endpoints.md#discover-model-changes) read only commercial Azure accounts.
[#188](https://github.com/microsoft/mosaic-apim/issues/188) asks for Azure Government, endpoints
reached with an API key, AWS and other providers, each with a documented source and the least
permission it needs.

The watcher and onboarding policies used every endpoint discovery could read. So adding a source would
have scheduled reads of it, raised events from it, and let a policy deploy there, although nobody had
decided that. An administrator's own read raises events too, so leaving an endpoint out of the
schedule wouldn't have been enough.

## Decision

**Azure Government comes first.** It uses the three Azure Resource Manager reads commercial accounts
use: the account, its models and its deployments. It needs Reader on the account, which syncing the
endpoint already needs, and it adds no new kind of request.

**A Government account is read only through its own connection.** The endpoint's stored cloud picks the
host, the authority and the identity. MOSAIC's own identity never reads one. A missing or wrong-cloud
connection fails the read before any request. A page link to another host is refused.

**The cloud is part of a read's identity.** The same resource path in two clouds has separate reads,
versions and drafts.

**Reading a catalog and acting on it are separate decisions.** An administrator can read any endpoint
that has a source. Scheduled reads, new-model events, notifications and policies use only the paths in
`WATCHED_PATHS`. A path is a kind of source and a cloud. Today it holds one: Azure accounts in
commercial Azure. A test fails if an unnamed source or cloud reaches any of them.

**Azure Government isn't watched yet.** It joins after one approved live read shows that its API
answers as expected.

**An endpoint without a source says why.** Each provider has its own reason. MOSAIC never guesses a
catalog from public prices, from another cloud, or from a gateway that already works.

## The other paths

| Path | Now | What it's waiting for |
| --- | --- | --- |
| Anthropic API, OpenAI API | Read when an administrator asks, on endpoints where that is turned on. Not watched | Nothing. See [Reading a provider's model list](0051-provider-model-lists.md) |
| Azure reached with an API key | Declared | Nothing. [Decided against](#azure-reached-with-an-api-key-stays-declared) |
| AWS Bedrock | Read with the AWS role that renews an endpoint's key, when an administrator asks and turned that on. Not watched | Nothing. See [Reading AWS's model list](0052-bedrock-model-lists.md) |
| Google Vertex AI | Declared | The live proof its publishing waits for ([#130](https://github.com/microsoft/mosaic-apim/issues/130)) |
| OpenAI-compatible | Declared | Nothing. MOSAIC never contacts these endpoints |

### Azure reached with an API key stays declared

The maintainer decided on 23 December 2026 not to read a list for these endpoints. MOSAIC publishes
deployments, and what the key can read doesn't describe them:

- `GET /openai/models` lists the models a resource could deploy, and its fine-tuned ones. Its documentation
  never mentions deployments.
- An entry has no version field, and the documented examples are years old. Tying an entry to a declared
  deployment would be a guess, and a deployment can upgrade its version by itself.
- No list a key can read was found for Claude or the other models a Foundry resource serves, which is the case
  [ADR 0018](0018-key-authenticated-backends.md) was written for.
- These resources are usually in another tenant, so the administrator couldn't deploy a new model there anyway.

A retirement date would be useful, but it would rest on the same guess, and a wrong "not retiring" is worse than
none.

## Alternatives considered

- **Let each source say whether it's watched.** The person adding a source would decide it in the same
  file, where a reviewer could miss it. One list shows everything that automation can reach.
- **Watch Government accounts but keep them out of policies.** Events and notifications would then
  depend on an API nobody has seen answer.
- **Show Government finds under New models without scheduling reads.** A policy acts on what is listed
  there, so the two can't be separated safely.

## Consequences

- An administrator has to open a Government endpoint to learn about a new version.
- Adding a source takes a second, visible change before anything runs without a person.
- Existing commercial reads and drafts are unchanged, and stay current.

## Not included

Deploying to providers other than Azure
([#212](https://github.com/microsoft/mosaic-apim/issues/212)), and other sovereign clouds.
