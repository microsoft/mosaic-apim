# ADR 0041: Reaching AWS Bedrock from an Azure Government gateway

**Status:** Accepted. Built and tested offline. It hasn't been run against a live Azure Government
gateway or AWS account.

## Context

[ADR 0034](0034-next-model-providers.md) ranks Claude on AWS Bedrock in GovCloud (US) first. MOSAIC
could already register a GovCloud host, but only a Commercial gateway could use it. Two rules stood
in the way:

- a gateway and its backend must be in the same Azure cloud;
- a Government gateway reaches every backend with its managed identity, never with a key.

Both rules exist for Azure backends. Bedrock isn't in any Azure cloud, and a key is the only
credential MOSAIC can give a gateway for it.

The AWS facts below come from public documentation read on 22 December 2026.

## Decision

### The same-cloud rule is about where the key is

The rule doesn't change. For a Bedrock endpoint, its Azure cloud is the cloud its key's vault is
in, because that's the part an Azure gateway has to reach. So a Government gateway uses an
endpoint registered for Azure Government, whose key is in an Azure Government vault. MOSAIC compares
the vault's address with the endpoint's cloud at registration, when the secret changes, and again
when a publication or pool is planned.

The same AWS host can be registered once for each Azure cloud. IDs already in use don't change.

### Only Bedrock gets a key on a Government gateway

An Azure backend with a key is still refused there, in every place it was before. The exception is
one provider and one API shape, `awsBedrock` with `anthropicMessages`, held in
`integrations/bedrock_govcloud.py`. Rendering a pool's policy refuses any keyed member it wasn't
told is Bedrock's.

A pool on a Government gateway can't mix Bedrock with Claude reached through managed identity.
Microsoft lists no Claude model for Azure Government, so MOSAIC has never verified that path.

### MOSAIC never holds a Government key

MOSAIC's own vault is in commercial Azure, so it refuses a pasted key and a replacement key. The
administrator stores the key in an Azure Government vault and gives MOSAIC the secret's address.

MOSAIC checks the vault, the secret and each gateway's role through Azure Resource Manager, with the
endpoint's Government connection. Resource Manager describes a secret but never returns its value.
When a check can't be made, MOSAIC says it doesn't know, never that access is denied.

### Inform, don't block

A Government gateway may call any Bedrock region, commercial ones included. That's the customer's
decision to make, and MOSAIC's job is to make sure they know. Registration, the endpoint's page, the
publication review and the pool review each say that prompts leave Azure Government and which AWS
region they go to. For a commercial region the notice says it isn't AWS GovCloud.

The endpoint's region is only where requests enter AWS. With a cross-region model ID, such as
`us-gov.anthropic.<model>`, AWS may process them in other regions, and the notice says that too. Only
the review of a model published on its own names the region that processes them, because that route
is fixed to one region and a regional model ID.

### One GovCloud model can be published on its own

Claude Sonnet 5.5, `anthropic.claude-sonnet-5-5`, on `https://bedrock-mantle.us-gov-west-1.api.aws`.
AWS lists it there as in-region, so requests stay in one GovCloud region. On `bedrock-runtime` it's
offered in GovCloud only through a profile that can use both regions, and AWS lists no
`bedrock-mantle` entry for it in `us-gov-east-1`.

It has a contract of its own. Sonnet 5.5 takes `adaptive` or `between_tools` thinking and rejects
`disabled`, which Sonnet 5 takes. A Government gateway can also publish the Sonnet 5 route in
`us-east-1`, with the stronger notice. Every other Bedrock model needs a pool.

A Commercial gateway publishes exactly what it did before.

### FIPS hosts stay refused, with the reason

AWS documents the Messages API on `bedrock-runtime` and `bedrock-mantle`. It lists a FIPS host for
`bedrock-runtime`, but doesn't say that host serves the Messages API or accepts a Bedrock API key.
MOSAIC would be sending it a credential on a guess, so it refuses the host and says why. If AWS
documents it, or an approved live test shows it works, `BedrockEndpointUrl` in `domain.py` is the
place to change.

### Call limits, not token limits

API Management counts Claude tokens only on v2 tiers, and Azure Government has none. Grants and
publications can limit calls, and a token limit is refused with that reason.

## Consequences

- An administrator needs an Azure Government connection before registering one of these endpoints,
  and rotates the key in the vault rather than through MOSAIC.
- A different AWS region or secret changes what was reviewed, so it needs
  a new review.
- Token use on these routes may be unknown. Budgets that depend on it can't see it.
- If another provider needs a key on a Government gateway, it needs its own decision. Nothing here
  opens that path for one. The [amendment below](#amendment-2026-12-23-anthropic-and-openai-endpoints)
  is that decision for Anthropic and OpenAI.

## Not confirmed

- That an Azure Government gateway reads the key and calls GovCloud. That needs an approved test on
  a non-production gateway and AWS account.
- Whether a Government gateway's logs carry any token counts for Claude.
- Whether Bedrock's FIPS hosts serve the Messages API.

## Amendment 2026-12-23: Anthropic and OpenAI endpoints

This replaces "Only Bedrock gets a key on a Government gateway" above. The rest of the decision stands.

A Government gateway can now also call the Anthropic API, the OpenAI API, and OpenAI-compatible
endpoints registered with `compatibleChat`. MOSAIC used to refuse them. Where a customer's data may go
is the customer's decision, so MOSAIC now says plainly that requests leave Azure Government, and doesn't
stop them.

**The rules are Bedrock's.** The key is in an Azure Government vault, named by its secret's address.
MOSAIC takes no pasted key and never reads the one in the vault. An Azure Government connection is
required, because that's how MOSAIC checks the vault. Callers use keys only.

**It's still a list of what's allowed.** A provider is let through by name, with the one API it serves,
and only at an address that is its own. These stay refused:

- an Azure address with a key, whatever provider it's recorded as;
- an older OpenAI-compatible record that never opted into chat;
- a self-hosted model server;
- Google Vertex AI, whose token exchange hasn't been designed for Azure Government.

**Check key can't work there.** It would mean reading the key. **Check access** says whether the secret
exists and which gateways can read it. So MOSAIC can't notice an administrator key either. For the same
reason it doesn't read the provider's model list for these endpoints
([ADR 0051](0051-provider-model-lists.md)), and refuses to turn that on.

**The console asks each provider's tab the question Bedrock's tab asks:** which gateways will call this
endpoint? Two other designs were considered. Asking once above the tabs would also have changed the Azure
AI and Bedrock tabs. Asking where the key is kept assumed people know that the vault decides which
gateways can call.

**An OpenAI-compatible host can be anywhere**, Azure Government included. For one of those, the review
says MOSAIC can't tell where the server runs. It doesn't claim that requests leave.

**Limits differ by API.** Claude gets call limits only, as above. Chat Completions keeps the token limits
the gateway's tier has.

**Pools** can mix Bedrock and the Anthropic API. They still can't use OpenAI-compatible endpoints, on any
gateway.

This is built and tested offline. The gateway checks recorded for Chat Completions ran on a commercial
gateway, and none has run on a Government one.

## Sources

- **AWS:** [Sonnet 5.5 model card](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-anthropic-claude-sonnet-5-5.html),
  [Messages API](https://docs.aws.amazon.com/bedrock/latest/userguide/inference-messages-api.html),
  [endpoints by region](https://docs.aws.amazon.com/bedrock/latest/userguide/endpoints-region-availability.html),
  [GovCloud billing](https://docs.aws.amazon.com/govcloud-us/latest/UserGuide/usage-and-payment.html)
- **Microsoft:** [token limit policy](https://learn.microsoft.com/en-us/azure/api-management/llm-token-limit-policy),
  [API Management regions](https://learn.microsoft.com/en-us/azure/api-management/api-management-region-availability),
  [Azure Government models](https://learn.microsoft.com/en-us/azure/foundry/foundry-models/concepts/models-sold-directly-by-azure-gov)
