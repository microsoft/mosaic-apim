# ADR 0034: Which model providers MOSAIC supports next

**Status:** Accepted. This records a direction. It adds no provider and changes no code.

## Context

MOSAIC publishes models from Azure OpenAI and Microsoft Foundry, and Claude on AWS Bedrock. Google
Vertex AI and OpenAI-compatible endpoints can be registered, but MOSAIC can't forward calls to them
yet ([#130](https://github.com/microsoft/mosaic-apim/issues/130)).
[#213](https://github.com/microsoft/mosaic-apim/issues/213) asks which providers come next, judged
on customer demand (federal and regulated customers especially), API compatibility, authentication,
usage and billing data, residency and compliance, and whether MOSAIC could deploy models or only
register them.

The facts below come from public documentation read on **22 December 2026**. None was tested against
a live service, and authorizations change, so check them again before relying on one.

## Decision

### Five providers go forward

| Rank | Provider | API shape | Gateway authentication | Usage and billing data | Federal position | Deploy or register |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | **AWS Bedrock in GovCloud (US)** | `anthropicMessages`, as today | Bedrock API key | AWS Cost and Usage Report, through the linked commercial account | FedRAMP High and IL4/IL5, per model | Register |
| 2 | **OpenAI API** | `openAiChat` | Project key, or a token exchanged for a managed identity's | Usage and cost APIs, by project, key and model | FedRAMP 20x Moderate, in a listing that names the API Platform | Register |
| 3 | **Anthropic API** | `anthropicMessages` | Key, or a token exchanged for a managed identity's | Usage and cost APIs, by workspace and model | No authorization for the direct API | Register |
| 4 | **Self-hosted vLLM and NVIDIA NIM** | `openAiChat` | vLLM: API key. NIM: none | Response usage and server metrics; the cost is GPU capacity | Inherits the customer's own boundary, including disconnected ones | Register |
| 5 | **Google Vertex AI** | `vertexGemini` | Workload identity federation, service account or key | Cloud Billing export to BigQuery | FedRAMP High and IL4/IL5 for listed Gemini models | Register |

The rank is the order of value, not of work. Ranks 2 and 4 depend on the forwarding that #130 adds
for `openAiChat`, and rank 5 is #130 itself, so #130 has to start before either of them can finish.

1. **Bedrock in GovCloud** offers the most to federal customers. Microsoft's list of models sold in
   Azure Government names no Claude model, and AWS offers Claude in both GovCloud regions with the
   same Messages API and API keys MOSAIC already uses. MOSAIC already accepts a GovCloud host and
   can put it in a pool behind a Commercial gateway. The gaps are:
   - a gateway in Azure Government can't use it, because MOSAIC refuses backend keys on Government
     gateways and requires a backend in the gateway's own Azure cloud;
   - FIPS hosts are refused;
   - standalone publication accepts one model in `us-east-1` only.

   [ADR 0036](0036-bedrock-from-azure-government.md) has since closed the first gap, added a
   GovCloud model for the third, and kept FIPS hosts refused.
2. **The OpenAI API** has broad demand, and of the ten hosted APIs compared, it's the only one with
   a FedRAMP certification that names it. Its cost API makes a billing connector practical. OpenAI's
   primary API is now Responses, which MOSAIC publishes only from Azure, so the first version is
   Chat Completions only.
3. **The Anthropic API** reuses a shape and key header MOSAIC already has. It ranks below OpenAI
   because the direct API has no FedRAMP authorization, and because a US Department of War
   supply-chain designation of Anthropic was still in litigation in the latest source found, from
   November 2026. A customer with defense contracts needs its own legal advice.
4. **vLLM and NIM** serve disconnected and sovereign environments. They need the most: #130's
   forwarding, private hosts, a mode for a backend that takes no key, and the self-hosted gateway
   work in [#166](https://github.com/microsoft/mosaic-apim/issues/166).
5. **Vertex AI** isn't a new provider, but it isn't finished either. The contract MOSAIC registers,
   Gemini on the US multi-region, is one Google lists for FedRAMP High and IL4/IL5. The work stays
   in #130.

### One generic interface instead of an adapter per provider

Every chat provider compared speaks an API shape MOSAIC defines. So a provider that only offers an
OpenAI-compatible API gets no adapter of its own: it's registered through the
[generic interface](../model-providers.md#the-generic-openai-compatible-interface). A named
integration has to add something that interface can't, such as keyless authentication, a billing
connector, or a tested federal configuration.

### On demand, or not now

| Provider | Decision | Why |
| --- | --- | --- |
| Fireworks AI, Together AI, Groq, Cerebras | Through the generic interface | OpenAI-compatible; none has a FedRAMP listing |
| Cohere, chat only | Through the generic interface | Its [compatibility API](https://docs.cohere.com/docs/compatibility-api) serves Chat Completions. Its FedRAMP High authorization is through Second Front's platform and doesn't clearly cover the public API. Its chat models are also in Foundry and Bedrock |
| Azure Databricks | On demand | Takes Entra tokens, which suits MOSAIC well, but its model serving isn't available in Azure Government yet |
| xAI, Mistral | On demand | Already in Foundry and Bedrock. xAI's FedRAMP High authorization is in process; Mistral has no listing |
| Snowflake Cortex | On demand | In government regions it reaches models only through cross-region calls to AWS, and its Azure Government region closes in early 2027 |
| Google Gemini API (AI Studio) | Not planned | No usage API or residency control found; Google points to Vertex AI for enterprise data terms |
| Embeddings and reranking from Cohere, Voyage AI and Jina AI | Not planned | Outside Azure, these need a shape MOSAIC doesn't have |
| Ollama, Hugging Face TGI | Not planned | Ollama has no local authentication. TGI was archived in March 2026 |

## Consequences

- #130 carries more weight than its title suggests: ranks 2 and 4 and the generic interface wait
  for the same forwarding policy.
- API Management v2 tiers aren't listed for any Azure Government region, and its token policies
  read Anthropic Messages only on v2. So Claude calls through a Government gateway can have call
  limits but not token limits.
- OpenAI and Anthropic each document exchanging a managed identity's Entra token for a short-lived
  one. MOSAIC has no such mode, and Google's federation needs one too, so it should be built once.
- No provider here gets deployment management. Only Azure has it.

## Not confirmed

- Which OpenAI host or project setting places calls inside its FedRAMP boundary.
- Whether Bedrock's FIPS runtime host serves the Messages API, and whether `bedrock-mantle` has a
  FIPS host.
- Whether listing models is free of charge at the hosted providers. None says so.
- Whether API Management's token policies read Anthropic Messages on a self-hosted gateway.

## Sources

All read on 22 December 2026.

- **AWS:** [endpoints by region](https://docs.aws.amazon.com/bedrock/latest/userguide/endpoints-region-availability.html),
  [Messages API](https://docs.aws.amazon.com/bedrock/latest/userguide/inference-messages-api.html),
  [API key regions](https://docs.aws.amazon.com/bedrock/latest/userguide/api-keys-supported.html),
  [models by region](https://docs.aws.amazon.com/bedrock/latest/userguide/models-region-compatibility.html),
  [Bedrock in GovCloud](https://docs.aws.amazon.com/govcloud-us/latest/UserGuide/govcloud-bedrock.html),
  [GovCloud billing](https://docs.aws.amazon.com/govcloud-us/latest/UserGuide/usage-and-payment.html)
- **OpenAI:** [FedRAMP listing](https://fedramp.gov/marketplace/products/FR2533155773),
  [managed identity federation](https://developers.openai.com/api/docs/guides/workload-identity-federation/microsoft-azure.md),
  [Chat Completions](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create),
  [usage API](https://developers.openai.com/api/reference/resources/organization/subresources/audit_logs/subresources/usage)
- **Anthropic:** [managed identity federation](https://platform.claude.com/docs/en/manage-claude/wif-providers/azure),
  [usage and cost API](https://platform.claude.com/docs/en/build-with-claude/usage-cost-api),
  [government](https://claude.com/solutions/government),
  [designation litigation](https://www.legal500.com/intelligence/united-states/government-public-sector/supply-chain-risk-designation-upheld-anthropics-loss-in-the-dc-circuit)
- **Self-hosted:** [vLLM security](https://docs.vllm.ai/en/latest/usage/security/),
  [NIM configuration](https://docs.nvidia.com/nim/large-language-models/latest/configuration.html),
  [NIM without a network](https://docs.nvidia.com/nim/large-language-models/latest/deploy-air-gap.html),
  [Ollama authentication](https://docs.ollama.com/api/authentication),
  [TGI](https://github.com/huggingface/text-generation-inference)
- **Google:** [Gemini for government](https://docs.cloud.google.com/docs/security/compliance/deploy-gemini-gov),
  [compliance scope](https://docs.cloud.google.com/architecture/security/fedramp-dod-compliance-scope),
  [federation from other clouds](https://docs.cloud.google.com/iam/docs/workload-identity-federation-with-other-clouds),
  [Gemini API data terms](https://aistudio.google.com/docs/zdr)
- **Microsoft:** [token limit policy](https://learn.microsoft.com/en-us/azure/api-management/llm-token-limit-policy),
  [API Management regions](https://learn.microsoft.com/en-us/azure/api-management/api-management-region-availability),
  [Azure Government models](https://learn.microsoft.com/en-us/azure/foundry/foundry-models/concepts/models-sold-directly-by-azure-gov)
- **Others:** [FedRAMP marketplace](https://www.fedramp.gov/marketplace/products/),
  [Cohere's FedRAMP announcement](https://www.secondfront.com/resources/news/cohere-achieves-fedramp-high-authorization-through-second-front-expanding-secure-ai-access-for-federal-agencies/),
  [Databricks regions](https://learn.microsoft.com/en-us/azure/databricks/resources/feature-region-support),
  [Snowflake regions](https://docs.snowflake.com/en/user-guide/intro-regions),
  [Snowflake cross-region inference](https://docs.snowflake.com/en/user-guide/snowflake-cortex/cross-region-inference)
