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
| AWS Bedrock, Claude only | Yes | [Two exact routes](model-publishing.md#standalone-bedrock), not yet tested against AWS | Yes | No |
| Anthropic API, Claude only | Yes | [Yes](model-publishing.md#claude-from-the-anthropic-api) | Yes | No |
| Anthropic API, [without a key](model-endpoints.md#sign-in-to-anthropic-without-a-key) | Yes | Built, waiting for proof | No | No |
| OpenAI API | Yes | [Yes](model-publishing.md#models-from-the-openai-api) | No | No |
| OpenAI API, [without a key](model-endpoints.md#sign-in-to-openai-without-a-key) | Through the API only | Built, waiting for proof | No | No |
| Google Vertex AI, Gemini 3.8 Flash | Yes | Built, waiting for proof | No | No |
| OpenAI-compatible endpoint | Yes | Yes | No | No |
| [Self-hosted vLLM or NVIDIA NIM](self-hosted-models.md) | Yes | [Reviewed; Apply waits for a live proof](self-hosted-models.md#publish-and-prove-it) | No | No |

From an Azure Government gateway, Azure OpenAI works with the gateway's managed identity. AWS Bedrock,
the Anthropic API, the OpenAI API and OpenAI-compatible endpoints work with a key. See
[Models outside Azure](azure-government.md#models-outside-azure).

"Built, waiting for proof" means MOSAIC can write the policy that forwards calls. Apply opens for a
format outside Azure only when a real gateway has
[shown that it works](verification.md#models-outside-azure).
[#130](https://github.com/microsoft/mosaic-apim/issues/130) tracks that work. The OpenAI API with a key has
passed all of its checks, the last of them [on 23 December 2026](verification.md#openai-stream-usage-proof-2026-12-23).

MOSAIC doesn't determine whether an OpenAI address or project is inside OpenAI's FedRAMP boundary.
Confirm that with OpenAI if it matters to you.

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
  <img src="images/diagrams/provider-extension-points.png" width="100%" alt="The five places a model provider connects to MOSAIC, with what works today and what isn't built. 1 Registration: Azure resource ID, host with an API key, and declared endpoint work. 2 API shape: Azure OpenAI, Foundry Models and Anthropic Messages work; OpenAI Chat works; Vertex Gemini is built and waits for proof on a gateway. 3 Gateway authentication: managed identity and an API key in Key Vault work; token exchange is built for Google and Anthropic and waits for proof; no key, for NVIDIA NIM behind a client certificate or a measured network, is built and waits for proof. 4 Usage and price: gateway token logs, the price list, and Azure, AWS and GCP billing import work; provider cost APIs aren't built. 5 Discovery and deployment: Azure inventory, Azure deployments, models declared by name, and lists read on request from OpenAI, Anthropic and AWS work.">
</picture>

File paths below are relative to `apps/api/src/mosaic_api/`.

### 1. Registration

Registration says what the endpoint is and which provider serves it.

- **Where:** `ModelProvider` and `shape_fits_provider` in `domain.py`, and `_register` in
  `services/model_endpoints.py`.
- **Today:** there are three routes. An Azure resource is registered by resource ID. An Azure or
  Bedrock host, the Anthropic API, or the OpenAI API is registered with an API key. Vertex and OpenAI-compatible
  endpoints are declared, without MOSAIC contacting them. A model server on the customer's own network is
  declared too, and registering it approves one exact address for one self-hosted gateway. Its address
  rules are in `integrations/private_hosts.py`, apart from the ones for public hosts.
- **A new provider needs:** a provider value, the shapes it serves, and strict rules for which
  hosts belong to it. A host MOSAIC doesn't recognize must be refused, never guessed at, because
  the gateway will send it a credential.

### 2. API shape

The shape is the set of routes MOSAIC publishes, and how requests and responses look. It decides
more than any other choice, so reuse one if you can.

- **Where:** `ApiShape` in `domain.py`, and the operations in `integrations/apim/model_apis.py`.
  Request rules for Vertex and OpenAI-compatible endpoints are in
  `integrations/generative_protocols.py`.
- **Today:** `azureOpenAi`, `foundryModels`, `anthropicMessages` and `openAiChat` can be published.
  `vertexGemini` has a policy that waits for its proofs. The parts particular to the last two are in
  `integrations/chat_policy.py` and `integrations/vertex_policy.py`.
- **A provider that leaves token counts out of a stream needs:** a place in `STREAM_USAGE_PROVIDERS`.
  The gateway then asks for them, as `integrations/stream_usage.py` does for the OpenAI API. The
  [recorded gateway run](verification.md#openai-stream-usage-proof-2026-12-23) covers what the gateway
  does, so check first that the provider accepts the field and ends its streams the same way
  ([ADR 0045](adr/0045-openai-api.md)). It asks every self-hosted server as well, and that needs a proof
  of its own.
- **A new shape needs:** a fixed list of operations
  ([ADR 0010](adr/0010-publishing-models-into-apim.md)), the backend address, the headers it takes,
  and where a response reports tokens. MOSAIC doesn't translate between shapes
  ([ADR 0012](adr/0012-format-aware-model-publishing.md)), so callers use the provider's own format.
- **A provider that serves a shape at another path needs:** its own prefix in the backend URL, and a
  policy that strips the published one. `integrations/anthropic.py` does this for the Anthropic API,
  which serves `/v1/messages` where Foundry and Bedrock serve `/anthropic/v1/messages`.

Whether API Management can count tokens for the shape is a separate question, answered in
`integrations/apim/policy_capabilities.py`. Microsoft documents both formats outside Azure as
supported by its
[token limit policy](https://learn.microsoft.com/en-us/azure/api-management/llm-token-limit-policy),
but MOSAIC needs evidence from a real gateway, streamed and not, before it relies on that. It has it
for `openAiChat`, and reports `vertexGemini` as unknown.

### 3. Gateway authentication

This is how the gateway proves itself to the provider. It's separate from how callers prove
themselves to the gateway, and a caller's credential must never reach the provider.

- **Where:** `integrations/policy.py` for managed identity, `integrations/backend_keys.py` for keys,
  and `integrations/token_exchange.py` for exchanged tokens.
- **Today:** the gateway uses its managed identity for Azure, a token it exchanges for Google, Anthropic or
  OpenAI ([ADR 0043](adr/0043-token-exchange-for-other-clouds.md)), or an API key it reads from Key Vault
  ([ADR 0018](adr/0018-key-authenticated-backends.md)). `BACKEND_KEY_HEADERS` names the header for
  each shape, and `BACKEND_KEY_PREFIXES` what comes before the key, such as `Bearer`. A gateway in
  Azure Government takes a key only for the providers listed in `integrations/bedrock_govcloud.py`, from
  a vault in Azure Government ([ADR 0041](adr/0041-bedrock-from-azure-government.md)). Add a new provider
  there too, or such a gateway refuses it.
- **No key:** NVIDIA NIM doesn't check one. MOSAIC accepts that only for a self-hosted server, and only
  with something else that keeps callers out: a client certificate the gateway presents, or a network
  boundary that a proof run measures
  ([decision record](adr/0047-self-hosted-model-servers.md)).
- **A new provider needs:** one of those, or a new mode. Google, OpenAI and Anthropic each document
  swapping an Entra token for a short-lived token of their own, so no key has to be stored. To add one,
  describe its calls as a `TokenExchange` in `integrations/token_exchange.py`. Google's is in
  `integrations/vertex_policy.py`, Anthropic's in `integrations/anthropic_federation.py`, and OpenAI's in
  `integrations/openai_federation.py`. Where only the customer can say which gateways the provider accepts,
  `integrations/covered_gateways.py` holds them to it.

A credential check also belongs here. MOSAIC tests an Azure key with a request that runs no model.
It tests an Anthropic or OpenAI key the same way, but only when an administrator chooses **Check key**,
because that sends the key outside Azure. A provider that lists models at `GET /v1/models` can reuse it.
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
uses, and never give it to the gateway. For Anthropic,
[an administrator exports the month](pricing.md#anthropic-export-a-month-and-upload-it) on their own computer, so
MOSAIC never holds one.

A self-hosted model costs GPU time, not tokens, so MOSAIC takes only a
[monthly amount](self-hosted-models.md#price-it) for it.

### 5. Discovery and deployment

- **Where:** `integrations/aoai/`, `services/model_deployments.py`, and
  `services/model_lifecycle.py` for [new versions](model-endpoints.md#discover-model-changes).
- **Today:** only Azure has both. MOSAIC can
  [show what the Anthropic API and the OpenAI API list](model-endpoints.md#read-a-providers-model-list),
  and [what AWS lists](model-endpoints.md#read-awss-model-list), when an administrator asks. For every provider but Azure, an administrator declares each model by its
  exact name.
- **A new provider needs:** nothing. Declared models are enough. Listing models through
  `GET /v1/models` is a useful extra, but a listed model isn't proof that the key may call it.
  Creating deployments costs money, so it needs its own review step
  ([ADR 0028](adr/0028-reviewed-azure-model-deployment.md)) and is worth it only where the provider
  has deployments to create.
- **To let an administrator discover its models,** add a `LifecycleSource` beside
  `integrations/aoai/lifecycle_source.py`, give it its own `kind`, and list it where `main.py` builds
  `ModelLifecycleService`. It reads one account and returns exact versions, what each can do, its
  deployment types, and what is deployed. It must never write. If the provider doesn't say which
  deployment types a version has, leave `sku_names` unset rather than empty. Comparing reads and
  drafts are shared. Until it has a source, give it a reason in `services/model_lifecycle.py`.
- **If it lists models to an API key,** it needs no source of its own. Describe the list beside its key
  check, as `integrations/openai_key_check.py` does, and add it to `MODEL_LISTS` in
  `integrations/provider_list_source.py`. Parse only what MOSAIC may keep
  ([ADR](adr/0051-provider-model-lists.md)). A list read another way gets a source of its own, as AWS's does in
  `integrations/bedrock_list_source.py` ([ADR](adr/0052-bedrock-model-lists.md)).
- **To read it on a schedule and report new models,** also add its `kind` and cloud to `WATCHED_PATHS`
  in `model_onboarding.py`. That turns on [new-model events, notifications and
  policies](model-onboarding.md) for it, so it's a decision of its own
  ([ADR](adr/0049-discovery-sources.md)).
- **To let onboarding policies deploy them,** also implement `DeploymentExecutor` in
  `model_onboarding.py`, and pass it to `build_model_onboarding`. `ModelDeploymentService` is Azure's.
  `plan` writes nothing. `apply` does the work once per plan, checks live facts immediately before it
  writes, awaits `authorize` as the last thing before the write, and never changes something that
  exists. An outcome it can't confirm is `interrupted`.
  Without an executor, new models are reported and nothing is prepared. The
  [ADR](adr/0042-model-catalog-watcher-and-onboarding-policies.md) has the reasons.

[#168](https://github.com/microsoft/mosaic-apim/issues/168) and
[#188](https://github.com/microsoft/mosaic-apim/issues/188) track discovery, and
[#212](https://github.com/microsoft/mosaic-apim/issues/212) tracks deployment to AWS and Google.

## The generic OpenAI-compatible interface

**Can MOSAIC use any OpenAI-compatible provider without a separate adapter?** Yes, by design.
**Register endpoint** > **OpenAI compatible** takes a public HTTPS address, a Key Vault secret and
the exact model names, and MOSAIC writes the policy that forwards calls to it
([ADR 0037](adr/0037-forwarding-to-openai-compatible-endpoints.md)):

| Part | Today | Who it affects |
| --- | --- | --- |
| Forwarding policy and key header | [Proven on a gateway](verification.md#compatible-chat-proof-2026-12-22) | Everyone |
| Calls and key stay on the approved host | [Proven on a gateway](verification.md#compatible-chat-proof-2026-12-22) | Everyone |
| Token counting | Proven on the Developer tier. Consumption has no token limits | Everyone |
| Address | Any plain base path, such as `/openai/v1` | Groq, Fireworks, Cohere, Databricks, Snowflake |

A server on your own network speaks the same format, but it isn't registered here. **OpenAI compatible**
accepts only public DNS names. Use **Self-hosted**, which approves one private address for one
self-hosted gateway. See [Self-hosted vLLM and NVIDIA NIM](self-hosted-models.md).

"OpenAI-compatible" covers Chat Completions only. It doesn't include the Responses API, embeddings
or tools the provider runs itself, and providers differ in which optional fields they accept.

## Checklist for a new provider

1. **Try the generic interface first.** Write an integration only if it adds something, such as
   keyless authentication, a billing connector or a tested federal configuration.
2. **Reuse a shape.** Record what the provider leaves out of it.
3. **Pin the hosts**, and refuse everything else, including lookalikes.
4. **Choose one authentication mode.** Don't fall back from one to another.
5. **Say where prices come from**, even if an administrator enters them.
6. **Keep Apply blocked** until there's evidence for every part of the path. Add a row for each part
   to `RUNTIME_PROOFS` in `integrations/generative_protocols.py`, or to `SELF_HOSTED_PROOFS` for a
   self-hosted gateway, and record the evidence in
   [verification](verification.md#models-outside-azure).
7. **Test offline:** routes, headers, credential stripping, refused hosts, streaming, and responses
   with no usage.
8. **Get approval before any live call.** Live proof needs an owner-approved account, a spending
   limit and a rollback.
9. **Update the documentation:** the table at the top of this page,
   [model endpoints](model-endpoints.md), [publishing](model-publishing.md) and
   [pricing](pricing.md).
