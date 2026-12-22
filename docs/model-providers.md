# How a model provider plugs into MOSAIC

[Documentation](README.md) | [MOSAIC](../README.md)

This guide is for anyone adding a model provider, or working out whether MOSAIC can use one. It
describes the five places a provider connects and what each needs, taken from how the current
providers are built. [ADR 0034](adr/0034-next-model-providers.md) records which providers come next.

- [What works today](#what-works-today)
- [The five extension points](#the-five-extension-points)
- [The generic OpenAI-compatible interface](#the-generic-openai-compatible-interface)
- [Checklist for a new provider](#checklist-for-a-new-provider)

## What works today

| Provider | Register | Publish | Pools | Create deployments |
| --- | --- | --- | --- | --- |
| Azure OpenAI | Yes | Yes | Yes | Yes |
| Microsoft Foundry | Yes | Yes | Yes | Yes |
| AWS Bedrock, Claude only | Yes | [One model and region](model-publishing.md#standalone-bedrock) | Yes | No |
| Anthropic API, Claude only | Yes | [Yes](model-publishing.md#claude-from-the-anthropic-api) | Yes | No |
| Google Vertex AI, Gemini | Yes | Not yet | No | No |
| OpenAI-compatible endpoint | Yes | Not yet | No | No |

"Not yet" means MOSAIC saves the registration and lets you review a draft, but it can't write a
policy that forwards calls.
[#130](https://github.com/microsoft/mosaic-apim/issues/130) tracks that work.

Two facts about the Anthropic API, read on 22 December 2026, matter to some customers:

- The direct API has no FedRAMP authorization.
  [Anthropic's government page](https://claude.com/solutions/government) lists the ways to use Claude
  that do.
- The US Department of War has designated Anthropic a supply-chain risk, and two courts have ruled
  differently on it. [This October 2026 bulletin](https://www.taftlaw.com/news-events/law-bulletins/d-c-circuit-rules-pentagon-can-exclude-anthropic-from-supply-chain/)
  explains what stands.

## The five extension points

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/diagrams/provider-extension-points-dark.png">
  <img src="images/diagrams/provider-extension-points.png" width="100%" alt="The five places a model provider connects to MOSAIC, with what works today and what isn't built. 1 Registration: Azure resource ID, host with an API key, and declared endpoint work. 2 API shape: Azure OpenAI, Foundry Models and Anthropic Messages work; Vertex Gemini and OpenAI Chat are defined but don't forward calls. 3 Gateway authentication: managed identity and an API key in Key Vault work; token exchange and backends without a key aren't built. 4 Usage and price: gateway token logs, the price list, and Azure, AWS and GCP billing import work; provider cost APIs aren't built. 5 Discovery and deployment: Azure inventory, Azure deployments and models declared by name work; listing models from other providers isn't built.">
</picture>

File paths below are relative to `apps/api/src/mosaic_api/`.

### 1. Registration

Registration says what the endpoint is and which provider serves it.

- **Where:** `ModelProvider` and `shape_fits_provider` in `domain.py`, and `_register` in
  `services/model_endpoints.py`.
- **Today:** there are three routes. An Azure resource is registered by resource ID. An Azure or
  Bedrock host, or the Anthropic API, is registered with an API key. Vertex and OpenAI-compatible
  endpoints are declared, without MOSAIC contacting them.
- **A new provider needs:** a provider value, the shapes it serves, and strict rules for which
  hosts belong to it. A host MOSAIC doesn't recognize must be refused, never guessed at, because
  the gateway will send it a credential.

### 2. API shape

The shape is the set of routes MOSAIC publishes, and how requests and responses look. It decides
more than any other choice, so reuse one if you can.

- **Where:** `ApiShape` in `domain.py`, and the operations in `integrations/apim/model_apis.py`.
  Request rules for Vertex and OpenAI-compatible endpoints are in
  `integrations/generative_protocols.py`.
- **Today:** `azureOpenAi`, `foundryModels` and `anthropicMessages` can be published.
  `vertexGemini` and `openAiChat` are defined, but `render_publication_policy` in
  `integrations/policy.py` refuses them.
- **A new shape needs:** a fixed list of operations
  ([ADR 0010](adr/0010-publishing-models-into-apim.md)), the backend address, the headers it takes,
  and where a response reports tokens. MOSAIC doesn't translate between shapes
  ([ADR 0012](adr/0012-format-aware-model-publishing.md)), so callers use the provider's own format.
- **A provider that serves a shape at another path needs:** its own prefix in the backend URL, and a
  policy that strips the published one. `integrations/anthropic.py` does this for the Anthropic API,
  which serves `/v1/messages` where Foundry and Bedrock serve `/anthropic/v1/messages`.

Whether API Management can count tokens for the shape is a separate question, answered in
`integrations/apim/policy_capabilities.py`. It reports `vertexGemini` and `openAiChat` as unknown.
Microsoft documents both formats as supported by its
[token limit policy](https://learn.microsoft.com/en-us/azure/api-management/llm-token-limit-policy),
but MOSAIC needs evidence from a real gateway, streamed and not, before it relies on that.

### 3. Gateway authentication

This is how the gateway proves itself to the provider. It's separate from how callers prove
themselves to the gateway, and a caller's credential must never reach the provider.

- **Where:** `integrations/policy.py` for managed identity, and `integrations/backend_keys.py` for
  keys.
- **Today:** the gateway uses its managed identity for Azure, or an API key it reads from Key Vault
  ([ADR 0018](adr/0018-key-authenticated-backends.md)). `BACKEND_KEY_HEADERS` names the header for
  each shape. It has none for `openAiChat` or `vertexGemini`.
- **A new provider needs:** one of those two, or a new mode. Two are missing:
  - **Token exchange.** Google, OpenAI and Anthropic each document swapping an Entra token for a
    short-lived token of their own, so no key has to be stored. MOSAIC records that intent for
    Vertex but doesn't run it.
  - **No key.** NVIDIA NIM doesn't check a key, so the network or mutual TLS has to protect it.

A credential check also belongs here. MOSAIC tests an Azure key with a request that runs no model.
It tests an Anthropic key the same way, but only when an administrator chooses **Check key**, because
that sends the key outside Azure. A provider that lists models at `GET /v1/models` can reuse it.
Describe the check in its own file, as `integrations/anthropic_key_check.py` does, add it to
`PROVIDER_KEY_CHECKS` in `services/model_endpoints.py`, and add the company's name to
`provider-key-check.ts` in the console. If a provider has no such request, as for Bedrock, report the
key as *not confirmed* rather than making a billed call.

### 4. Usage, price and billing

Three separate things turn a call into a cost.

| Part | Where | A new provider needs |
| --- | --- | --- |
| **Usage:** tokens per call | API Management's logs, read by `integrations/loganalytics/` | Proof that the gateway logs tokens for its shape. Missing usage is unknown, never zero |
| **Price:** the rate per token | `pricing.py` and `data/model_prices.json` | A public price source, or an administrator who enters prices under a [custom cloud](pricing.md#clouds) such as `openai` |
| **Billing:** what was charged | `integrations/billing_azure.py`, `billing_aws.py`, `billing_gcp.py` | A connector, or a file in the [`mosaic_billing_v1` format](pricing.md#supported-files-and-limits) |

Start with prices an administrator enters and the billing file, because neither needs code. Build a
connector only if the provider reports cost by model through an API, as OpenAI and Anthropic do.
Those APIs take an organization-wide administrator key. Keep it apart from the key the gateway
uses, and never give it to the gateway.

A self-hosted model costs GPU time, not tokens. Price it with a
[monthly amount](pricing.md#provisioned-throughput) for the deployment.

### 5. Discovery and deployment

- **Where:** `integrations/aoai/`, `services/model_deployments.py`, and
  `services/model_lifecycle.py` for [new versions](model-endpoints.md#discover-model-changes).
- **Today:** only Azure has either. For every other provider, an administrator declares each model
  by its exact name.
- **A new provider needs:** nothing. Declared models are enough. Listing models through
  `GET /v1/models` is a useful extra, but a listed model isn't proof that the key may call it.
  Creating deployments costs money, so it needs its own review step
  ([ADR 0028](adr/0028-reviewed-azure-model-deployment.md)) and is worth it only where the provider
  has deployments to create. To report new versions, add a `LifecycleSource` beside
  `integrations/aoai/lifecycle_source.py`: it reads one account and returns exact versions and
  deployments. Comparing reads and saving drafts is shared.

[#168](https://github.com/microsoft/mosaic-apim/issues/168) and
[#188](https://github.com/microsoft/mosaic-apim/issues/188) track discovery, and
[#212](https://github.com/microsoft/mosaic-apim/issues/212) tracks deployment to AWS and Google.

## The generic OpenAI-compatible interface

**Can MOSAIC use any OpenAI-compatible provider without a separate adapter?** That's the design, and
it's partly built. **Register endpoint** > **OpenAI compatible** takes a public HTTPS address, a Key
Vault secret and the exact model names. MOSAIC can't forward calls to it yet. That lands with
[#130](https://github.com/microsoft/mosaic-apim/issues/130), which covers Gemini and this path
together.

These gaps are in the way:

| Gap | Today | Who it affects |
| --- | --- | --- |
| Forwarding policy | `render_publication_policy` refuses the shape | Everyone |
| Key header | No `Authorization: Bearer` entry for `openAiChat` | Everyone |
| Safe outbound calls | Nothing yet proves the gateway reaches only the approved host | Everyone |
| Token counting | Unknown until tested on a gateway | Everyone |
| Address | Only the root or `/v1` is accepted | Groq (`/openai/v1`), Fireworks (`/inference/v1`), Cohere (`/compatibility/v1`), Databricks, Snowflake |
| Private hosts | Refused; only public DNS names are accepted | Self-hosted vLLM and NIM |
| No key | No mode for a backend that takes none | NIM |

The first four make the interface usable. The rest widen it.

"OpenAI-compatible" covers Chat Completions only. It doesn't include the Responses API, embeddings
or tools the provider runs itself, and providers differ in which optional fields they accept.

## Checklist for a new provider

1. **Try the generic interface first.** Write an integration only if it adds something, such as
   keyless authentication, a billing connector or a tested federal configuration.
2. **Reuse a shape.** Record what the provider leaves out of it.
3. **Pin the hosts**, and refuse everything else, including lookalikes.
4. **Choose one authentication mode.** Don't fall back from one to another.
5. **Say where prices come from**, even if an administrator enters them.
6. **Keep Apply blocked** until there's evidence for every part of the path. `publication_blockers`
   in `integrations/generative_protocols.py` is the pattern.
7. **Test offline:** routes, headers, credential stripping, refused hosts, streaming, and responses
   with no usage.
8. **Get approval before any live call.** Live proof needs an owner-approved account, a spending
   limit and a rollback.
9. **Update the documentation:** the table at the top of this page,
   [model endpoints](model-endpoints.md), [publishing](model-publishing.md) and
   [pricing](pricing.md).
