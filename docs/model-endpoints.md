# Register and deploy model endpoints

[Documentation](README.md) | [MOSAIC](../README.md)

- [Model endpoints](#model-endpoints)
- [Discover model changes](#discover-model-changes)
- [Deploy a new Azure model](#deploy-a-new-azure-model)
- [Endpoint and gateway access](#endpoint-and-gateway-access)
- [Endpoints reached with an API key](#endpoints-reached-with-an-api-key)
- [AWS Bedrock endpoints](#aws-bedrock-endpoints)
- [Anthropic API endpoints](#anthropic-api-endpoints)
- [OpenAI API endpoints](#openai-api-endpoints)
- [Google Vertex AI and OpenAI-compatible endpoints](#native-google-vertex-ai-and-custom-chat)

[Model providers](model-providers.md) compares what each provider supports today, and explains how to
add one.

## Model endpoints

A model endpoint is an Azure OpenAI or Azure AI Foundry resource that a gateway fronts.
Administrators register one by resource ID, or accept a suggestion. MOSAIC then reads the
deployments on it and defaults to read-only. It never calls a model. An administrator can separately
opt into reviewed creation of new Azure model deployments, as described below. A resource MOSAIC's
managed identity can't reach, such as one in another Microsoft Entra tenant, can instead be
registered by URL with an API key held in Key Vault; see
[Endpoints reached with an API key](model-endpoints.md#endpoints-reached-with-an-api-key). A
[model pool](model-pools.md) for Claude can also use Claude on
[AWS Bedrock endpoints](model-endpoints.md#aws-bedrock-endpoints) and
[Anthropic API endpoints](model-endpoints.md#anthropic-api-endpoints).

Azure endpoints registered by resource ID have three separately checked access relationships:

| Relationship | Identity | Plane | What it enables |
| --- | --- | --- | --- |
| Onboarding | MOSAIC's managed identity | Control plane | Listing the deployed models |
| Optional deployment management | MOSAIC's managed identity or selected management connection | Control plane | Creating a new deployment after endpoint opt-in and review |
| Runtime | **The gateway's** managed identity | Data plane | Actually calling those models |

They are reported separately, because an endpoint MOSAIC reads perfectly well can still be
uncallable through a gateway.

Onboarding asks only for `Reader`; enabling deployment management is a separate decision. For the
gateway MOSAIC recommends a built-in role, but it accepts **any**
role whose data actions cover the operations the published API calls:

| Purpose | Recommended role | Role definition ID |
| --- | --- | --- |
| MOSAIC enumerating models | Reader | `acdd72a7-3385-48ef-bd42-f606fba81ae7` |
| Gateway calling an Azure OpenAI resource (`kind: OpenAI`) | Cognitive Services OpenAI User | `5e0bd9bd-7b93-4f28-af87-19fc36ad61bd` |
| Gateway calling an AI Services or Foundry resource, including one registered by Foundry project, and its Claude models | Foundry User | `53ca6127-db72-4b80-b1b0-d745d6d5456d` |
| Gateway calling a resource MOSAIC cannot read yet | Foundry User, which is accepted for either kind | `53ca6127-db72-4b80-b1b0-d745d6d5456d` |

How the gateway's access is judged:

- **The scope is the account the published API calls.** This holds even for an endpoint registered
  by Foundry project, because models are deployed on the parent resource. A grant on the project
  does not reach the account, so it is reported as narrower than what is needed and is not
  counted. Grants on the resource group or subscription do count, and are labelled as inherited.
- **MOSAIC reads each assignment's role definition.** It checks `dataActions` minus
  `notDataActions` against the exact data actions of the operations it publishes. So Cognitive
  Services User, Cognitive Services OpenAI Contributor, or a custom role counts wherever it covers
  them.
- **An AI Services account must cover every API MOSAIC publishes from it.** That includes the
  Anthropic Messages API for Claude, even before a Claude model is deployed. Both of its routes need
  `Microsoft.CognitiveServices/accounts/AIServices/providers/action`.
  - Foundry User and Cognitive Services User grant it.
  - Azure AI Developer doesn't. MOSAIC reports it as missing and names the API that needs the
    action.
  - The `services.ai.azure.com` host and the `https://ai.azure.com` token audience that API uses
    don't change the scope or the roles: it's the same account.
- **Unreadable definitions fall back to a list.** When MOSAIC cannot read a role definition, only
  built-ins already known to be sufficient are trusted.
- **Conditions and deny assignments stop short of "can invoke".** A role assigned under an ABAC
  condition MOSAIC cannot prove holds for those calls is reported as *not confirmed*, never as
  access. A deny assignment covering those calls overrides the role.
- **The network path is part of the verdict.** If public network access is disabled and the gateway
  is not connected to a virtual network, the gateway cannot invoke, whatever roles it holds.
  Private endpoints and firewalls MOSAIC cannot fully evaluate are reported as *not confirmed*, not
  as a denial.
- **Advice matches the check.** Whatever MOSAIC recommends, the check accepts. When the kind is not
  known yet, MOSAIC says so, and granting it `Reader` first lets it recommend the exact role.

[ADR 0013](adr/0013-runtime-readiness-by-data-actions.md) records these rules.

## Discover model changes

Select a registered endpoint under **Models > Model endpoints**, then choose **Model discovery**.
**Discover changes** reads the account's model catalog and deployments and compares them with the
last complete read. Opening the page only shows saved records. **Sync models** refreshes a separate
inventory. For the job step by step, see
[Find a new model version and plan its rollout](walkthroughs/new-model-version.md).

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/diagrams/workflow-model-discovery-dark.png">
  <img src="images/diagrams/workflow-model-discovery.png" width="100%" alt="Discover a new model version. Discover and draft, with nothing changed in Azure, on a gateway or in access: 1 read the account's model catalog and deployments, 2 compare with the last complete read, 3 review a version's catalog, deployment, publication and access, 4 save a draft with an environment, gateway and cost centers. Act on it later, each with its own review: 5 deploy in Azure, 6 plan and explicitly apply the publication on a gateway, 7 grant access for each cost center that should call it.">
</picture>

### What discovery can read

| Endpoint | Discovery | What MOSAIC reads, and what it needs |
| --- | --- | --- |
| Azure OpenAI or Foundry in commercial Azure, registered by resource ID | On request, and [on a schedule](model-onboarding.md) if you turn that on | The account, its models and its deployments, from Azure Resource Manager. **Reader** on the account for MOSAIC's identity or the chosen connection |
| The same in Azure Government | On request only | The same three reads, from Azure Government's own Resource Manager. **Reader** on the account for the [Government connection](azure-government.md#configure-a-management-connection)'s service principal |
| Azure OpenAI or Foundry reached with an API key | No | You declare its deployments. The key lists what the resource could deploy, not what is deployed |
| Anthropic API, OpenAI API | On request only, once you [turn it on](#read-a-providers-model-list) for the endpoint | The provider's model list, with the endpoint's own API key. No other permission. Not for an endpoint that [signs in without a key](#sign-in-to-anthropic-without-a-key), which has none, or one whose key is in Azure Government, which MOSAIC never reads |
| AWS Bedrock | On request only, once you [turn it on](#read-awss-model-list) for the endpoint | AWS's list of Anthropic models and inference profiles, with the AWS role that [renews the endpoint's key](#renew-a-bedrock-key-automatically). Two read-only permissions on that role. An endpoint without the role has none to read it with |
| Google Vertex AI | No | You declare the model IDs |
| OpenAI-compatible | No | You declare the model IDs. MOSAIC never contacts the endpoint |

**Reader** is the role syncing the endpoint already needs, so Azure discovery asks for nothing more. A
Foundry project uses its parent account. An endpoint MOSAIC can't read doesn't show **Model
discovery**, and the API says why. [#188](https://github.com/microsoft/mosaic-apim/issues/188) tracks
the others, and [this ADR](adr/0049-discovery-sources.md) has the reasons.

Azure Government discovery has been tested with test doubles, not against a live account. What an
account lists there can differ from commercial Azure. MOSAIC shows what the account returns and never
fills in a version from another cloud.

### Read a provider's model list

An Anthropic API or OpenAI API endpoint serves the models you declare. MOSAIC can also show what the
provider lists, so you can see a new model, a retirement date, or an ID you mistyped. It's off until an
administrator turns it on for the endpoint.

1. Open the endpoint, choose **Model discovery**, and turn on **Let MOSAIC read Anthropic's model list**,
   or OpenAI's. MOSAIC says what is sent and kept, and asks you to confirm.
2. Choose **Discover changes**. Each model says whether it's **Listed by** the provider, **Declared by
   you**, or both.
3. Open a model to [save a draft](#onboarding-drafts). To serve it, declare it on the endpoint.

| | |
| --- | --- |
| **What is sent** | The endpoint's API key, to the provider's own address, in the request [Check key](#check-key) sends. It lists models and runs none. A long list takes more than one request |
| **When** | Only when an administrator chooses **Discover changes**, or an application with the **Admin** role asks through the API. Never on a schedule |
| **What MOSAIC keeps from Anthropic** | Each model's ID, name and status, and its release, deprecation and retirement dates |
| **What MOSAIC keeps from OpenAI** | Each model's ID, and its release and shutdown dates. A fine-tuned model's ID can include your organization's name |
| **What it doesn't keep** | Anything else in the answer, and every response header |

- **A listed model isn't proof that this key can call it.** Neither provider says its list is limited to
  what one key may use.
- **Nothing follows from a read.** It doesn't declare, publish or remove a model, and a model that leaves
  the list changes nothing you declared. What it finds isn't under **New models**, sends no notification,
  and can't be used by a [policy](model-onboarding.md).
- **Not on the list as written** means only that. The ID may be an alias the provider accepts, or a
  mistake. IDs match exactly, capitals included.
- **An incomplete list changes nothing.** The page keeps the last complete one, with its time.
- **Turning it off** stops reads and keeps the last list, with its time. **Removing the endpoint** deletes
  its lists and drafts, and the audit entry says how many.

Turning it on or off is in the audit trail with who did it, and so is every read. Through the API, send
`PATCH /api/v1/model-endpoints/{id}` with `readModelList` set to `true` or `false`, on its own. To turn it on for
an AWS Bedrock endpoint, also send `modelListRole`, the ARN of the role that renews its key.

This has been tested with test doubles. No list has been read from Anthropic or OpenAI.

### Read AWS's model list

For an AWS Bedrock endpoint, MOSAIC can show which Anthropic models AWS lists in its region, the day each one
stops working, and which model an inference profile you declared reaches. It signs in to the AWS role that
[renews the endpoint's key](#renew-a-bedrock-key-automatically), and never sends the API key for this.

1. **Have a role.** Turn on **Renew automatically** for the endpoint's API key, if it isn't on. An endpoint whose
   key MOSAIC can't renew stays declared-only, and the page says so.
2. **Turn it on.** Choose **Model discovery**, then **Let MOSAIC read AWS's model list**. MOSAIC names the role
   and says what is kept, and asks you to confirm.
3. **Add two permissions to the role** in AWS. The page has the statement to copy:

   ```json
   {
     "Effect": "Allow",
     "Action": ["bedrock:ListFoundationModels", "bedrock:ListInferenceProfiles"],
     "Resource": "*"
   }
   ```

4. Choose **Discover changes**. If AWS refuses, MOSAIC says which permission is missing.

| | |
| --- | --- |
| **What is sent** | Two kinds of signed request to `bedrock.<region>.amazonaws.com`, in the endpoint's own region. No API key, and no model runs |
| **When** | Only when an administrator chooses **Discover changes**, or an application with the **Admin** role asks through the API. Never on a schedule |
| **What MOSAIC keeps** | Each Anthropic model's ID, name and status, the day it stops working, and the IDs of AWS's inference profiles that route to it |
| **What it doesn't keep** | Anything else in the answers, every response header, the AWS session, and your own application inference profiles |

- **Keys made from the role could read the list too,** because a short-term key gets its role's permissions. On a
  `bedrock-mantle` endpoint, these two are the role's first permissions on AWS's main Bedrock service.
- **It's turned on for one role.** If another role starts renewing the key, or renewal is turned off and on, reading
  is off until someone turns it on again. The last list stays until a new one is read. Another role's first list is
  a new baseline, because the role may belong to another AWS account.
- **A model has one row,** with its inference profiles inside. A profile you declared is shown on the model AWS says
  it reaches, not matched by name.
- **Not on the list as written** can also mean that a `bedrock-mantle` host names a model differently from AWS's list.
  AWS doesn't say whether the two agree.
- **A listed model isn't proof that this account can call it.** The rest works as it does
  [for Anthropic and OpenAI](#read-a-providers-model-list): nothing follows from a read, an incomplete list changes
  nothing, turning it off keeps the last list, and removing the endpoint deletes it.

To stop, turn it off here, and remove the two permissions from the role in AWS.

This was built from AWS's documentation and tested with doubles. It hasn't run against AWS.

### What each version shows

Each row is one exact version, and its facts are kept apart because none implies the next:

| Column | Source | It doesn't mean |
| --- | --- | --- |
| Provider catalog | The account's catalog | That there is quota or capacity to deploy it |
| Azure deployment | The account's deployments | That a gateway serves it |
| Publication | MOSAIC's record of the gateways that serve the version, through an applied publication or a pool. A pool counts once an apply has finished, while it has a member on the deployment that isn't drained. **In pool** names every pool with a member on it, applied or not | That anyone has a grant |
| Caller access | A gateway serves it, so grants decide | That a particular person can call it |

The first complete read is the baseline. Later reads mark versions as new, changed or no longer
listed. **New** and **changed** labels stay on in later reads, so a version you haven't looked at
doesn't slip past. A change is a different lifecycle status, capability, retirement date, default version or
set of deployment types. Azure sometimes repeats a deployment type's row, and an exact repeat isn't
a change.

A partial or failed read keeps the last complete one with its original times, and can't mark a
version as no longer listed. If a deployment could belong to more than one listed version, its match
is **Not confirmed**. A publisher named on only one side still matches, but two different publishers
don't. Discovery never replaces, upgrades or retires a deployment.

### Onboarding drafts

Open a version to record what you intend for it, then select **Save draft**:

- **Environment** and **Gateway to publish on.** Either can stay undecided, which leaves the draft
  **Incomplete**. The gateway must be classified in the chosen environment. A draft names one
  gateway.
- **Cost centers to give access.** Tick none, one, several or **All cost centers, including ones
  added later**. General is ticked to start with. Publishing a model needs no cost center, so none
  is a complete answer. The page says which chosen cost centers still need setup.

A draft is a note, not a plan that can run. It doesn't assign an environment, deploy, publish, change
a pool, create a grant or set a budget. Those keep their own reviews and checks, including
[deployment permission and quota](#deploy-a-new-azure-model), which discovery doesn't evaluate.

A draft goes **Out of date** when the version, the gateway's or endpoint's environment, or a chosen
cost center's setup changes. Check it and save it again. A newer read doesn't refresh the
endpoint's separate gateway access check.

### API

The routes are under `/api/v1/model-endpoints/{id}/model-lifecycle` and need the administrator role.

| Route | Use |
| --- | --- |
| `POST /discoveries` | Read the account. Send a UUID `requestId`; the same one returns that attempt without reading Azure again |
| `GET /discoveries/{runId}` | Check one attempt |
| `GET /proposals` | Every version from the last complete read, with its deployments, publications, pools and draft status |
| `GET /proposals/{proposalId}` | One version, its evidence and its saved draft |
| `PUT /proposals/{proposalId}/context` | Save a draft: `environment`, `gatewayId`, and either `allCostCenters` or `costCenterIds` |

A save names the read it was based on (`evidenceRunId`, `evidenceDigest`) and the draft revision it
replaces (`expectedRevision`). It's refused if either has moved on.

Removing an Azure registration hides its discovery records, and registering the account again starts a
new baseline. Removing an endpoint reached with an API key deletes them.

To have MOSAIC read the catalog on a schedule, tell administrators what is new, and prepare the
deployment, see [Onboard new models](model-onboarding.md). A read here and a scheduled one save the
same records, so either finds the same models.

## Deploy a new Azure model

In **Models > Model endpoints**, select an Azure resource and choose **Deploy model**. For a
discovered but unregistered resource, **Register and deploy** first records the endpoint, then
opens the same workflow. Cancelling deployment does not undo registration.

Endpoints stay **Read-only** until an administrator explicitly enables **Manage deployments**.
The workflow reads the live account catalogue, not the last inventory sync. Choose an exact model
version, an Azure-advertised deployment type, capacity in that SKU's native units, an optional
existing content-filter policy, and version-upgrade behavior. Review the parent account, cloud,
region, model, capacity, quota, processing scope, and billing warnings before **Deploy to Azure**.
Foundry projects always deploy onto their parent account.

The management identity needs these actions at the account or an ancestor scope:
`Microsoft.CognitiveServices/accounts/read`, `accounts/models/read`, `accounts/deployments/read`,
and `accounts/deployments/write` (the last three also have the `Microsoft.CognitiveServices/`
prefix). It must be able to read its effective permissions, the subscription's regional usages,
and, for provisioned deployments, the selected model's regional physical capacity. Account-only
Reader does not authorize subscription-level quota reads. Missing, unknown, blocked, unmapped, or
insufficient quota blocks creation; so do unverifiable write permissions. MOSAIC assigns no roles.
The endpoint and the **Deploy model** workspace both show **Deployment readiness**. The summary distinguishes
reading model inventory from creating deployments and reading regional quota. It shows
which checks need attention. Ask an Azure administrator to grant the management identity the
listed deployment actions on the Azure account, and **Cognitive Services Usages Reader** on the
subscription if quota access is missing. An unreadable or empty quota response is not evidence
that quota is exhausted. After changing access, recheck permissions before enabling deployment
management or reviewing a deployment. Gateway invocation uses a different identity and is
reported separately.

Pay-as-you-go, provisioned throughput, batch, and other account-advertised SKUs use Azure's own
capacity limits and quota `usageName` mapping, not a universal tokens-per-minute conversion.
Azure sometimes lists the same deployment type more than once for a model. When the copies are
identical, MOSAIC shows the type once. When they are a base model and its fine-tuning variant,
for an Azure OpenAI model or a Foundry model from another publisher, MOSAIC uses the base-model
row's limits and quota. It never substitutes fine-tuning quota for missing base-model quota.
When the copies disagree in any other way, MOSAIC leaves that one deployment type out for that
model version and says so in Deploy model; every other model and type stays available. To use a
type that was left out, create the deployment in Azure AI Foundry, then sync models.
Provisioned capacity can be billable while idle. Quota checks reserve nothing and are not a price
quote. Partner-model Marketplace agreements and other prerequisites must already be satisfied in
Azure; MOSAIC reports Azure's refusal instead of accepting terms or buying capacity.

Creation records a durable operation before contacting Azure and verifies terminal provisioning,
including responses initially marked **Accepted**. A successful create automatically refreshes
inventory. If only refresh fails, use **Retry inventory refresh**; do not create again. After a
timeout or API restart, open **Deployment history** and **Check outcome in Azure**. Uncertain
operations keep the account locked. Before **Confirm worker-stopped recovery**, verify the original
deployment worker has stopped; a terminal Azure resource alone cannot fence a worker paused before
its write. For an absent deployment, also verify that no Azure operation is pending.
If a terminal deployment no longer matches the reviewed configuration, confirmed recovery records
a failed operation and releases the account lock without changing Azure. A running inventory
refresh also requires confirmation that its original worker stopped before **Reconcile interrupted
refresh** releases its claim.

MOSAIC refuses existing deployment names, does not resize, replace, or delete deployments, and
serializes its own deployment writes and endpoint-management changes. Azure's deployment PUT is
an upsert without documented conditional-create support: another external writer can still claim
the name between MOSAIC's last read and PUT. Avoid concurrent external deployment changes on that
account. Provisioning does not publish to APIM, create a grant, or add a pool member; batch
deployments remain ineligible for synchronous publication and pools.

API-key-only Azure registrations, AWS Bedrock, the Anthropic API, the OpenAI API, and OpenAI-compatible
endpoints do not support this management workflow. Commercial and Government resources use their stored cloud and management
connection throughout. See [ADR 0028](adr/0028-reviewed-azure-model-deployment.md).

<a id="native-google-vertex-ai-and-custom-chat"></a>

## Google Vertex AI and OpenAI-compatible endpoints

These models run outside Azure, so MOSAIC can't discover them. You register the address, the exact
model IDs and, where one is needed, the Key Vault secret that holds the key.

**Your data leaves Azure.** Prompts, images and function messages go to the provider you register.
Azure's regions and compliance commitments don't cover them there. MOSAIC says so when you register
and again in the review, and leaves the decision to you.

**Register**, **Review**, **Apply publication**, and **Grant and connect** are separate steps.
Registering saves settings only: it reads no key, contacts no provider and gives nobody access.

Apply opens for a format only when MOSAIC has proven it on a real gateway. The review lists each
check and whether it's **Confirmed** or **Not proven**, and the server refuses Apply until all of
them are confirmed. These checks ship with MOSAIC; you don't run them.
[ADR 0037](adr/0037-forwarding-to-openai-compatible-endpoints.md) explains them, and
[verification](verification.md#models-outside-azure) records the evidence.

### Google Vertex AI

MOSAIC serves one model from Vertex AI: **Gemini 3.8 Flash** from Google's U.S. multi-region, in
Google's own request format. [Set up Google Cloud](google-vertex-setup.md) first. Then choose
**Google Vertex AI** and give:

| Field | What it is |
| --- | --- |
| Google Cloud project ID | The project that's billed |
| Google service account | The account the gateway acts as |
| Google identity provider | The full name of the provider that trusts your Entra tenant |
| Microsoft Entra application ID URI | What the gateway asks Entra for a token for. The provider has to allow the same value |

**How the gateway signs in.** It swaps its own Azure identity's token for a Google token that lasts
an hour, and keeps that in its memory. No Google key is stored anywhere. If signing in fails, the
call ends with a 502, and there's no other method to fall back to.
[ADR 0043](adr/0043-token-exchange-for-other-clouds.md) has the details.

**What callers can send.** Google's `generateContent` and `streamGenerateContent` requests, with
text, inline PNG or JPEG images, and functions the caller's own application runs. Remote files,
audio, video and tools that Google runs, such as search, are refused with a 400. So is an image or
file inside a function's result; send an image as a part of its own. Thought signatures pass through
unchanged. The gateway writes the Google address itself, so a caller can't choose
another project, location or model.

**Checking access.** Only the gateway can sign in to Google, so MOSAIC checks that the settings are
complete and nothing more. An authorized call tells whether Google accepts them.

An endpoint registered earlier with a service-account key or an API key can't be published, because
MOSAIC doesn't support those methods. One registered without an application ID URI can't either.
Remove it and register it again.

### OpenAI-compatible endpoints

Choose **OpenAI compatible** for any provider that serves Chat Completions over public HTTPS. OpenAI
itself has [its own tab](#openai-api-endpoints), and MOSAIC refuses its address here. Give:

- **Endpoint URL.** The provider's address with its base path. MOSAIC adds `/chat/completions`, and
  uses `/v1` if you give no path.

  | Provider | Endpoint URL |
  | --- | --- |
  | Most servers | `https://models.example.com/v1` |
  | Groq | `https://api.groq.com/openai/v1` |
  | Fireworks AI | `https://api.fireworks.ai/inference/v1` |
  | Cohere | `https://api.cohere.ai/compatibility/v1` |

- **Key Vault secret URI.** The secret that holds the provider's key. MOSAIC stores the URI, never
  the key.
- **Model IDs.** Exactly as the provider spells them. A slash is fine. Two IDs that differ only in
  case are refused, because usage couldn't be told apart.

For a gateway in Azure Government, answer **Which gateways will call this endpoint?** with **Azure
Government gateways**, and keep the key in an Azure Government vault. See
[Models outside Azure](azure-government.md#models-outside-azure).

For a server on your own network, use [**Self-hosted**](self-hosted-models.md) instead. Here,
MOSAIC refuses private, local and metadata addresses, IP addresses, other ports, and addresses with
a query or a credential. The same address can be registered once in each environment.

**What callers can send.** Standard Chat Completions requests, with text, inline PNG or JPEG
images, and function tools that the caller's own application runs. Remote images, audio, files,
tools the provider runs, and fields outside the standard are refused with a 400. So is a request that
[names a field twice](model-publishing.md#requests-with-a-repeated-field). A text part, an image
or a tool can hold only its usual fields. A message's `content` must be text, a list of parts, or null.
A message can have other fields, but it can't write one the gateway checks in another case, such as
`Content`, because some servers would read that one instead. The Responses API and embeddings aren't
included.

**What the gateway does.** It removes every credential the caller sent, adds the provider's key,
and sends the call only to the registered address. It checks that server's certificate before
sending the key, and never follows a redirect.

**Checking access.** MOSAIC confirms that it and each gateway can read the key from Key Vault. It
doesn't send the key to the provider, so a wrong key or an unavailable model shows up on the first
authorized call.

**Streaming.** Ask callers to set `stream_options.include_usage`. Without it a stream can end with
no token count, and MOSAIC records that call's usage as unknown, not zero.

An endpoint registered before this option existed keeps working as a saved record. It can't be
published until you opt it in.

## Endpoint and gateway access

On the Models page, select an endpoint to open its **Access** card.

The endpoint URL and provider each carry their own evidence. A resource-ID registration starts
with a generated URL and default or supplied provider label; these are **Unconfirmed** until an
account read supplies the corresponding facts. A host-derived provider remains **Inferred from
URL**, not account-confirmed. Older registrations whose provenance was not saved say
**Confirmation not recorded**. A URL registered with an API key is a **Registered URL**, not proof
that MOSAIC read the account. Signing in, a provider label, and account confirmation do not prove
model/runtime or API-schema support.

A successful account-description read can confirm the URL/provider even when MOSAIC still lacks
permission to enumerate models. Confirmation records when each fact was observed. If a later read
fails, the last-confirmed identity and account facts remain visible with their original times;
the failed check is reported separately. An inventory count without a completed sync is **Not
synced**, not evidence that the resource has no models.

Access evidence is dated and names the readiness-rule revision that produced it. **Not checked**
means no attempted check was recorded. An endpoint outside Azure can say why its models can't be
published yet without having been checked, so it stays **Not checked**. **Check out of date**
means a previous check has no revision or used rules different from this API's current rules, even
if its old result said it could invoke or recommended a particular role. Previous verdicts and role commands are available
under a disclosure explicitly marked historical, not as current recommendations. **Check access**
records a new result and shows its outcome and time, including an unchanged verdict or a failed
check. Matching rules mean checked under those rules, not continuously verified access or a
successful model invocation; there is no age-based expiry.

Reading, selecting, or refreshing saved endpoint/access evidence never runs an access check.
This includes
`GET /api/v1/model-endpoints/{id}/runtime-access`, which now retrieves saved evidence rather than
re-evaluating access. API clients that intentionally want a new check must use the existing
`POST /api/v1/model-endpoints/{id}/preflight` and consume its returned endpoint. GET retains its
tenant-scoped list response and unknown-endpoint `404`. Model sync refreshes inventory only,
not the access check. Pool readiness and publish warnings treat old verdicts as not confirmed
without changing existing grants, publications, or applied gateway state.

- **Gateways calling this endpoint** gives each gateway a verdict: *can invoke*, *cannot invoke*,
  or *not confirmed*.
  - When a role satisfies the check, it names the role and the scope where it is assigned.
  - When no role does, it gives the reason for each role the gateway holds: missing data actions, a
    narrower scope, or a condition.
  - When a role is missing, it shows the recommended role and the `az role assignment create`
    command. MOSAIC never runs the command itself.
- **Endpoint settings**, above the gateway verdicts, shows the resource kind, public network access,
  firewall, and key authentication. Those settings decide whether a gateway can reach the endpoint
  at all. Azure omits `disableLocalAuth` from accounts where it was never set, and its default is
  `false`, so MOSAIC shows an unset value as key authentication *Enabled*.

**Persistence compatibility:** new `detailEvidence`, `access.rulesRevision`, and
`runtimeAccess[].rulesRevision` metadata is optional and omitted while unset, so existing
registrations load without a migration. Responses additionally project freshness and the running
rules revision; those derived values are not stored. The first new registration or recorded
access check (including existing key-replacement verification) can populate metadata that an
older extra-forbid API binary cannot read. Reads and inventory sync alone do not backfill it.
The new `accountKindUnconfirmed` runtime reason also requires a reader that understands it.
Upgrade all readers before allowing those writes, using a compatible reader-first rollout or
coordinated replacement. After the first populated write, image-only rollback to a strict older
reader is not safe: follow the [durable-state compatibility and backup
prerequisites](upgrades.md#check-durable-state-compatibility-and-backup-prerequisites) and
quiescence guidance. No automatic metadata downgrade, migration, or deployment tooling is
provided by this feature.

Every role whose name begins `Cognitive Services` or `Foundry` that grants control-plane deployment
read also grants data-plane inference, and most also grant `listKeys`. `Reader` is the only built-in
that grants the read alone. It also covers the role-assignment, role-definition, and
deny-assignment reads that the runtime check needs. MOSAIC also emits a narrower custom role
definition for operators who want one. That role omits the role-assignment read, so runtime access
then reports as *not confirmed* rather than guessing. Roles are compared by GUID rather than name,
because Microsoft renamed the Foundry roles in 2026 (`Azure AI User` became `Foundry User`) without
changing their IDs.

MOSAIC finds endpoints three ways: a pasted resource ID, hosts it already observed as AI backends
inside a registered gateway, and an enumeration of Azure AI accounts across visible subscriptions.
The last needs `Reader` at subscription scope, which MOSAIC does not grant itself — a subscription
it cannot read is reported with the command that would fix it and skipped, so one missing assignment
never blanks the list. When MOSAIC can't see any subscription, or couldn't list them, the Models page
now says so and gives the `Reader` command for the subscription MOSAIC was deployed into and for
each registered gateway's subscription, instead of showing an empty list.

A subscription MOSAIC can list is not necessarily one it can read in full: Azure answers a
subscription-wide list with only the resources the caller can read, and doesn't say anything was
left out. So MOSAIC also checks the permissions it holds at each subscription itself. When those
don't let it read every Azure AI resource there, typically because its roles are on a resource
group or on individual resources, the Models page says MOSAIC can read only part of that
subscription, still offers what it found, and gives the subscription-scope `Reader` command instead
of reporting nothing new to register. If MOSAIC can't read its own permissions, it makes no claim
either way.

Azure can take several minutes, and occasionally longer, to apply a new role. So when MOSAIC asks
for `Reader` on its own identity to read an endpoint or to scan subscriptions, it says so: if
**Check access** or the scan still fails right after the grant, wait a few minutes and try again.

An Azure OpenAI or Foundry URL isn't registered as OpenAI-compatible: it takes the key path below.
For other providers, see [OpenAI-compatible endpoints](#openai-compatible-endpoints).

## Endpoints reached with an API key

Register an Azure OpenAI or Foundry resource by resource ID whenever MOSAIC can reach it: MOSAIC
then reads its deployments with its managed identity, and no key is involved. When it can't, most
often because the resource is in another Microsoft Entra tenant and its answer is "Token tenant ...
does not match resource tenant", register the resource by URL with its API key, or with the Key
Vault secret that holds it. [ADR 0018](adr/0018-key-authenticated-backends.md) records the
design, and [ADR 0021](adr/0021-keys-mosaic-keeps.md) how MOSAIC keeps a key it's given.

1. **Give MOSAIC the key, or the secret that holds it.**
   - **Paste the key**, the console's default. MOSAIC writes it into a new secret in the Key Vault
     deployed with it, named `mosaic-apikey-<resource>-<random>` and tagged with the endpoint, and
     keeps only the secret's URI. It never shows the key again. The environment's API Management
     can already read that vault, so the key is ready to publish. **Replace API key** on the
     endpoint's **Access** card writes a new version of the same secret, and removing the endpoint
     deletes the secret.
   - **Or store the key in Key Vault yourself**, and give MOSAIC only the secret's URI. The Key
     Vault deployed with MOSAIC (`azd env get-value KEY_VAULT_NAME`) already lets MOSAIC's API and
     the environment's API Management read secrets. Add the key as a secret in the Azure portal, or
     with `az keyvault secret set --vault-name <vault> --name <name> --file <file holding the key>`,
     which keeps the key out of your shell history. The file must hold the key alone, with no line
     break at its end: MOSAIC reports a key that starts or ends with one and never sends it. For
     another vault, grant Key Vault Secrets User on it to MOSAIC's API identity and to each gateway
     that publishes from the endpoint. The endpoint's **Access** card gives the exact commands.
2. **Register it.** On the Models page, **Register endpoint** > **Azure AI with an API key**. Give
   the resource endpoint (`https://<resource>.services.ai.azure.com`, `.cognitiveservices.azure.com`
   or `.openai.azure.com`) or a Foundry project endpoint
   (`https://<resource>.services.ai.azure.com/api/projects/<project>`), and the key or the secret URI
   (`https://<vault>.vault.azure.net/secrets/<name>`). The same request is
   `POST /api/v1/model-endpoints` with `endpoint`, `apiKey` or `credentialSecretUri` and,
   optionally, `deployments`.
3. **Declare its deployments.** An API key can't list a resource's deployments: Foundry lists them
   only to a Microsoft Entra token. So name each deployment to publish and the API it takes: the
   Azure OpenAI API, the Foundry Models API, or the Anthropic Messages API for Claude. Declare them
   while registering, or later from the endpoint's **Deployments** card
   (`POST` and `DELETE /api/v1/model-endpoints/{id}/declared-deployments[/{name}]`). The console
   marks them *declared, not discovered*. A declared deployment can't be removed while it's
   published, or while a model pool's gateway may still hold its backend. Otherwise the pools that
   use it forget it, as they do when its endpoint is removed.

What MOSAIC does with it:

- **It stores the URI, not the key, and without its version.** MOSAIC and API Management both read
  the current version, so a rotated key reaches the gateway within four hours without touching
  MOSAIC.
- **It keeps a key it's given only in Key Vault.** `apiKey` is write-only: no response, record, log
  or error repeats it, and a request MOSAIC refuses isn't repeated back either. MOSAIC trims what
  was pasted around a key and refuses anything with a space or line break inside. To replace a key
  MOSAIC keeps, use **Replace API key**, or `PATCH /api/v1/model-endpoints/{id}` with only
  `apiKey`. After Key Vault accepts it, MOSAIC records the replacement with writes that can't
  conflict. If that record still fails, MOSAIC says the new key is in use, and **Check access**
  refreshes the status. API Management picks up the new version within four hours, so paste the
  resource's other key and regenerate the old one afterwards. A key MOSAIC keeps can't be swapped
  for a secret URI, or the reverse: remove the endpoint and register it again.
- **It checks the key and keeps nothing.** Registration and **Check access** read the secret with
  MOSAIC's identity and send one request that runs no model (`GET /openai/models`) with the key in
  `api-key`. MOSAIC reads only the status code and drops the key. It never logs, stores or returns
  a key, or puts one in an error. **Sync models** doesn't apply to these endpoints.
- **It registers a resource once, whatever host names it.** A resource answers on three hostnames
  that share its subdomain. A second registration of it by key, or by resource ID when it's
  already reached by key, or the reverse, is refused with a `409` that names the existing one.
- **It reports the two relationships these endpoints have.**
  - **MOSAIC**: whether it read the key and whether the endpoint accepted it. If it can't read the
    secret, the card gives the `az role assignment create` command for Key Vault Secrets User on
    the vault.
  - **Each gateway**: whether its managed identity can read the key from Key Vault. Any role whose
    data actions include `Microsoft.KeyVault/vaults/secrets/getSecret/action` counts, whether it's
    on the secret, the vault or above. An access-policy vault counts Get. A firewall that doesn't
    admit trusted Microsoft services is *not confirmed*. A missing role comes with its command.
    MOSAIC needs Reader on a vault to read who holds roles there. Without it, or when MOSAIC
    can't find the vault in the subscriptions it can read, the verdict is *not confirmed*, never a
    denial, and the command resolves the vault with `az keyvault show`.

**One registration per Azure AI resource.** Deployments live on the resource (the account), never
on a Foundry project, so a project and its parent resource list the same models. MOSAIC treats every
registration as covering its resource:

- Registering a resource whose project is already registered, a project whose resource is, or a
  second project on the same resource is refused with a `409`. The message names the endpoint that
  already lists those models, and `details` carries its `id` and `name`.
- Discovery doesn't suggest a resource that a registered project already covers.
- Registering the exact same resource ID again is refused as before.

Overlapping records registered before this check are left as they are. Remove one of them to stop
the duplicate listing.

**Removing an endpoint.** Remove on the Models page asks first. The dialog says what goes: MOSAIC's
record of the endpoint, its synced models and its sync history. Nothing changes in Azure. The API
(`DELETE /api/v1/model-endpoints/{id}`) refuses with a `409` while any publication from the endpoint
may still own resources in API Management, because without the endpoint that publication could
never be planned, applied or unpublished again, and its API would keep serving traffic. A
publication blocks when it:

- recorded resources it created, including a failed apply that left some behind;
- is applying, or its access change is applying or was interrupted (`accessState` unknown);
- still has an enabled grant applied at the gateway;
- is locked by a run in progress;
- was served on a [self-hosted gateway](self-hosted-gateways.md) through resources MOSAIC didn't create, and its
  record hasn't been removed. That record holds when callers were turned off, which the gateway's other
  publications wait for. Remove it first, from the gateway's **Retire this gateway** page.

The refusal lists the blocking publications (id, display name, status) in `details`, and the dialog
shows them. Unpublish those models first. Publication records that own nothing — drafts, planned or
rolled-back publications, and unpublished ones — are deleted with the endpoint and audited as
`publication.removed`, because they could never be planned again without it.

[Model pools](model-pools.md) are checked the same way. Removal is refused with a `409` while a pool
that uses the endpoint is applying or locked by a run, or its gateway may still hold a backend the
pool wrote for one of the endpoint's deployments. `details.modelPools` lists those pools. Remove
the deployments from them and apply them again first. Any other pool forgets the endpoint's
deployments, and any model they leave empty, and is audited as `modelPool.membersRemoved`. Its
last plan no longer describes it, so it has to be planned again.

## AWS Bedrock endpoints

A Claude [model pool](model-pools.md) can use Claude models on Amazon Bedrock, alongside Foundry
deployments. MOSAIC reaches Bedrock through its Anthropic Messages API, with a Bedrock API key held
in Key Vault. Requests to these models, prompts included, leave Azure, and AWS processes them.
[ADR 0024](adr/0024-model-pools.md) records the design.

1. **Get a Bedrock API key.** AWS recommends short-term keys for production (at most 12 hours);
   long-term keys are for exploration. This is the first key. After you register, MOSAIC can
   [renew it for you](#renew-a-bedrock-key-automatically).
2. **Register the host.** On the Models page, **Register endpoint** > **AWS Bedrock**. Give the
   Bedrock host for one AWS region: `https://bedrock-runtime.<region>.amazonaws.com`, which AWS
   recommends, or `https://bedrock-mantle.<region>.api.aws`. Then paste the key, which MOSAIC keeps
   as it does an Azure key, or give the URI of the Key Vault secret that holds it. The same request
   is `POST /api/v1/model-endpoints` with `provider` set to `awsBedrock`. MOSAIC also infers that
   provider from a Bedrock host given with a key or with model IDs.
3. **Declare the model IDs to serve**, up to 50, each with the Anthropic Messages API. A model ID
   is `anthropic.<model>`, or an inference profile such as `us.anthropic.<model>` or
   `global.anthropic.<model>`. A Bedrock API key can't list models, so **Sync models** doesn't
   apply.

What MOSAIC does with it:

- **It registers a host once for each Azure cloud.** Every AWS account in a region shares the
  region's hosts. To use another key, replace the endpoint's key. The region comes from the host.
  FIPS, China, and control-plane hosts are refused, and so is a model ARN, which provisioned
  throughput needs. FIPS hosts are refused because AWS documents the Messages API only on
  `bedrock-runtime` and `bedrock-mantle`, and doesn't say whether a FIPS host serves it or accepts
  a Bedrock API key.
- **Pools remain supported.** Standalone governed publication is also available for the exact
  `anthropic.claude-sonnet-5` declaration on `https://bedrock-mantle.us-east-1.api.aws`,
  on an APIM v2 gateway. An Azure Government gateway can also publish
  `anthropic.claude-sonnet-5-5` on `https://bedrock-mantle.us-gov-west-1.api.aws`. Other
  model/origin tuples are shown as not publishable with a reason.
  See [standalone Bedrock publication](model-publishing.md#standalone-bedrock).
- **Registration never sends the key to AWS.** Registration and **Check access** only read the key
  from Key Vault, and say so. **Check key** does send it, on hosts where AWS documents a check. See
  [The key's status](#the-keys-status). A pool member on the endpoint is never more than *not
  confirmed*, because AWS accepting a key doesn't show that the gateway sends it. Each gateway's verdict is whether its managed identity can read the key from
  Key Vault, as for an Azure key.
- **It reads capacity from the model ID.** Every ID MOSAIC accepts is pay-as-you-go. An
  `anthropic.` model is regional, a `global.` profile is global, and another geography's profile,
  such as `us.` or `eu.`, is a data zone. Any other ID's scope is unknown.
- **It leaves the price to an administrator.** MOSAIC can't tell which cloud an AWS host is in, so
  calls to these models are unpriced until an administrator names the endpoint's cloud and adds a
  [price](analytics-reference.md#pricing). Standalone cost remains incomplete even with a price:
  aggregate gateway usage cannot distinguish cache reads and writes. This does not change the
  price of an eligible neighboring pool using the same endpoint and deployment.
- **It warns that token counting may fail on `bedrock-runtime`.** AWS documents the Anthropic
  API's token counting only on `bedrock-mantle` hosts, so a pool's plan says a token count sent to
  a `bedrock-runtime` member may fail. A governed pool doesn't offer token counting.

### The key's status

**API key** on the endpoint's page says when the key stops working and what happens next. The list of
endpoints shows the same status. **How MOSAIC knows** opens five separate proofs:

| Proof | What it means |
| --- | --- |
| Key made | When, by whom, and what says when it ends |
| Stored in Key Vault | When the newest version was stored |
| Gateway asked to read it | API Management accepted MOSAIC's request |
| Gateway read Key Vault | API Management's last successful read is later than the newest version. API Management doesn't say which version it holds, so MOSAIC doesn't either |
| AWS accepted the key | AWS answered a check made with it. That doesn't show that the gateway is sending it |

- **MOSAIC looks at a key it renews about every 15 minutes.** It looks at any other key only when you open
  the endpoint's page, choose to look again or replace the key. Until then the list shows the endpoint's
  access instead, and **Needs a look** means that a warning may be out of date.
- **Replacing a key asks each gateway that uses it to read the new one.** So does **Look for a new version**.
  Opening the page doesn't. For a key it renews, MOSAIC asks again every 15 minutes
  until the gateway has. API Management's own refresh takes up to four hours.
- **Check key** sends the key to AWS once, to count the tokens in a fixed message. It runs no model.
  AWS doesn't say whether that's free on `bedrock-mantle` hosts, the only ones where it documents the
  check with a key. The endpoint needs a declared model.
- **The end date** comes from AWS for a key MOSAIC made, from the key itself for a short-term key you
  pasted, or from the expiry date on your Key Vault secret. A pasted key can stop sooner, when the AWS
  session that made it ends. Long-term keys carry no date.
- **Replace a key between 6 h 05 min and 4 h 05 min before it ends.** Later than that, the gateway's
  own refresh may miss it, and the page says **At risk**.

### Renew a Bedrock key automatically

MOSAIC can make the next key itself, from an AWS role you create. It hasn't been proven with a live AWS
account yet, so try it on a non-production endpoint first.
[ADR 0050](adr/0050-bedrock-key-renewal.md) explains the design and what misuse of the role would mean.

It's available for a key you pasted into MOSAIC. MOSAIC doesn't write to a Key Vault secret you manage,
and never holds a key kept in Azure Government.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/diagrams/sequence-bedrock-key-renewal-dark.png">
  <img src="images/diagrams/sequence-bedrock-key-renewal.png" width="100%" alt="Sequence for renewing a Bedrock API key, between the MOSAIC API, Microsoft Entra ID, AWS, Key Vault and the APIM gateway. It starts when 6 h 05 min are left on the key in use, if an administrator turned renewal on. 1 MOSAIC asks Entra for a token of its own identity; 2 swaps it at AWS for a 12-hour session of one role; 3 makes the key from the session, then drops the session; 4 counts tokens with the new key, on bedrock-mantle hosts only. A key AWS refuses is never stored, and the key in use stays. 5 MOSAIC stores the key as the secret's next version, with its end date; 6 asks the gateway to read the secret again; 7 the gateway reads the secret, now or within four hours; 8 MOSAIC asks when the gateway last read Key Vault; 9 the gateway answers with the time, never which version; 10 the gateway sends calls to AWS with the key.">
</picture>

1. **Name an audience, once for each MOSAIC installation.** Register an application in Microsoft Entra ID. It's
   only a name that MOSAIC and AWS agree on, so it needs no secret, no certificate and no permissions. Under
   **Expose an API**, accept the suggested application ID URI, `api://<application ID>`. Then set
   `MOSAIC_AWS_FEDERATION_AUDIENCE` on MOSAIC's API to that URI. With azd, run
   `azd env set MOSAIC_AWS_FEDERATION_AUDIENCE api://<application ID>` and provision. With Terraform, set
   `aws_federation_audience`.

   **If MOSAIC is already running, provisioning with azd puts placeholder images back.** Afterward, deploy the real
   API, console and portal images again, as [When provisioning is
   required](upgrades.md#when-provisioning-is-required) says. Or don't provision now: run the `azd env set`, so that
   the value is kept later, and add the same value to the API web app's settings yourself.

   If you made a registration for
   [reading bills](billing-access-setup.md), you can use the same URI here.

   **The registration has to give version 1 tokens.** Under **Manifest**, check that `requestedAccessTokenVersion`
   is `null` or `1`. AWS doesn't compare the audience of a version 2 token, so MOSAIC refuses to sign in with one and
   writes no policy for it. A registration made for Anthropic or OpenAI gives version 2, so don't use that one, and don't
   change it. **Don't change one that Google trusts either:** its tokens would get another issuer and audience, and
   Google would refuse them. [Make a separate one for AWS](billing-access-setup.md#1-register-an-application-in-microsoft-entra-id).
   That's quicker too, because after a change Azure can go on giving the old kind for up to a day.
2. **Open the endpoint** and turn on **Renew automatically**.
3. **Open Policies to paste in AWS.** In AWS IAM, add an identity provider for the address and audience
   shown. Then create a role with the trust policy and permissions policy shown. Set its maximum
   session duration to **12 hours**. Use a role for this endpoint only.
4. **Paste the role's ARN** and choose **Turn on and make a key**. MOSAIC makes, checks and stores a first
   key. If that doesn't finish, the message says why, and whether anything may have changed. The switch
   shows whether renewal is on.

After that MOSAIC makes a new key when 6 h 05 min are left, about four times a day.

MOSAIC checks the audience each time it signs in. If it's missing, isn't an application ID URI, or is Entra's
own `api://AzureADTokenExchange`, MOSAIC doesn't sign in. The page then says what to set, and shows no policies.
To see the policies again while renewal is on, for example after you change the audience,
[ask the API for them](upgrades.md#name-the-audience-for-renewing-bedrock-keys). Don't turn renewal off for it.

If a renewal fails, the page says why and when it tries again. You can:

- fix what it names, usually the role's trust policy, permissions or session duration, then choose **Try
  again now**;
- paste a key you made yourself with **Replace API key**. MOSAIC carries on from that key when it's due;
- turn **Renew automatically** off. The current key stays.

If the page says **Apply again**, what's published on a gateway names another Key Vault secret, one older
version of this one, or none. Asking it to read again can't help. Review and apply each published model or
pool that uses the endpoint.

If a gateway is late, check that its managed identity still has Key Vault Secrets User on the vault and
that the vault's firewall lets API Management in. Then choose **Ask the gateway again**. If it still doesn't
read the key, apply what's published there again.

MOSAIC never unpublishes a model or removes access because of a key.

Two settings apply: `MOSAIC_BEDROCK_KEY_WORKER_ENABLED` and `MOSAIC_AWS_FEDERATION_AUDIENCE`. See
[Development](development.md).

### For Azure Government gateways

An Azure Government gateway can call Claude on Bedrock too. The key has to be in an Azure Government
Key Vault, because the gateway reads it from there with its own identity.
[ADR 0041](adr/0041-bedrock-from-azure-government.md) explains the design.

1. **Connect Azure Government** if you haven't:
   [Configure a management connection](azure-government.md#configure-a-management-connection).
2. **Store the Bedrock API key** as a secret in an Azure Government Key Vault. For AWS GovCloud (US),
   create the key in your GovCloud account.
3. **Assign two roles on that vault.** Give each gateway's managed identity **Key Vault Secrets
   User**, so it can read the key. Give the connection's service principal **Reader**, so MOSAIC can
   check that the vault and secret exist and who can read them. Reader doesn't show secret values.
4. **Register the host.** On the **AWS Bedrock** tab, answer **Which gateways will call this
   endpoint?** with **Azure Government gateways**. Choose the connection, then give the host, the
   secret's URI and the model IDs. Through the API, add `azureCloud` set to `government`,
   `azureConnectionId` and `credentialSecretUri`.

What's different:

- **Prompts leave Azure Government.** The form, the endpoint's page and every review say which AWS
  region they go to. With a cross-region model ID, such as `us-gov.anthropic.<model>`, AWS may
  process them in other regions too. Any Bedrock region is accepted. If it's a commercial AWS
  region, MOSAIC says so plainly and leaves the decision to you.
- **MOSAIC never reads the key.** It can't take a pasted key, because its own vault is in commercial
  Azure. **Check access** reports whether the secret exists, is enabled and can be read by each
  gateway. It can't tell whether the value is right.
- **You renew the key in the vault.** Add a new version of the same secret, and set its expiry date.
  MOSAIC shows that date, warns before it, and asks each gateway to read the new version. Allow up to
  four hours for that.
- **You can limit calls, not tokens.** API Management counts Claude tokens only on v2 tiers, which
  Azure Government doesn't have.
- **AWS bills GovCloud usage through your standard AWS account.** See
  [Pricing](pricing.md#connections-and-least-privilege).

## Anthropic API endpoints

MOSAIC can use Claude directly from Anthropic, at `https://api.anthropic.com`, with an API key held in
Key Vault. A gateway can also [sign in without a key](#sign-in-to-anthropic-without-a-key), but those
models can't be applied yet. With a key, a model can be
[published on its own](model-publishing.md#claude-from-the-anthropic-api) or join a Claude
[model pool](model-pools.md#claude-on-the-anthropic-api). Requests to these models, prompts included,
leave Azure, and Anthropic processes them.
[ADR 0039](adr/0039-anthropic-api.md) records the design.

1. **Create an API key** in the Claude Console, scoped to the one workspace whose models you want to
   serve. A key scoped to the whole organization doesn't work here. Don't use an administrator key. It manages your whole organization and can't call a model. MOSAIC refuses
   a Console administrator key you paste, and flags one it reads from Key Vault. It can't recognize one
   made in claude.ai.
2. **Register the endpoint.** On the Models page, **Register endpoint** > **Anthropic API**. Paste the
   key, which MOSAIC keeps as it does an Azure key, or give the URI of the Key Vault secret that holds
   it. The address is filled in, because there's only one. The same request is
   `POST /api/v1/model-endpoints` with `provider` set to `anthropic`.
3. **Declare the model IDs to serve**, such as `claude-sonnet-4-6`, up to 50.
4. **Decide where requests are processed.** Turn on **Require US processing** to keep inference in the
   United States. It's off by default.
5. **Check the key.** After you register, choose **Check key** on the endpoint.

What MOSAIC does with it:

- **It tells endpoints apart by name.** Every Anthropic customer shares one host, and a key belongs to
  one workspace. Register one endpoint for each workspace, such as production and development, and
  give each its own name.
- **It sends the key to Anthropic only when you ask.** That's [Check key](#check-key) and, where you turn
  it on, [reading Anthropic's model list](#read-a-providers-model-list).
- **It keeps callers in your workspace.** The gateway removes any key and any `anthropic-workspace-id`
  header a caller sends.
- **It accepts only Anthropic's host.** Any other address, port or path is refused, because the
  gateway sends that address a key.
- **It leaves the price to an administrator**, under the `anthropic` cloud. See
  [prices for the Anthropic API](pricing.md#the-anthropic-api).
- **Gateways in Azure Government need their own registration.** Answer **Which gateways will call this
  endpoint?** with **Azure Government gateways**. The key stays in an Azure Government vault that MOSAIC
  never reads, so **Check key** can't work there. See
  [Models outside Azure](azure-government.md#models-outside-azure).

### Check key

Registering an endpoint or replacing its key only reads the key from Key Vault. The page then says
**Key not checked yet**. **Check key** sends the key to Anthropic once, in a request that lists models
and runs none. MOSAIC sends it, not your gateway.

| The page says | What it means |
| --- | --- |
| **Anthropic accepts the key** | The key works. It isn't proof that the key may call a particular model |
| **Anthropic refused the key** | It may be wrong, expired or turned off. With HTTP 403, it may lack permission, or your organization's IP allowlist may leave out MOSAIC |
| **MOSAIC couldn't check the key** | Anthropic didn't answer, or its answer settled nothing. This isn't a refusal. HTTP 400 can mean that the key is scoped to the whole organization |

A refusal doesn't stop you from publishing. If you use an IP allowlist, add your gateway's outbound
address as well as MOSAIC's, because each calls from its own.

### Require US processing

When this is on, the gateway sets `inference_geo` to `us` on every message, whatever the caller asked
for. [Anthropic charges 10% more](https://platform.claude.com/docs/en/manage-claude/data-residency)
for it, and MOSAIC adds that to its estimates. Models before Claude 4.6 refuse the setting, so calls to
them fail while it's on. Token counts don't take it.

The gateway changes nothing else in a message. It refuses one with a `400` if it names a top-level field
twice, or if its JSON has comments or single quotes, because Anthropic could read it differently from the
gateway. Bodies written by an SDK or a JSON library aren't affected. If it can't finish checking a message,
it answers `500` and logs where it stopped.

When it's off, Anthropic follows its workspace's own default, which is anywhere unless you changed it,
and a caller who sends `inference_geo` gets what they asked for. MOSAIC says requests may leave the
United States when a model is reviewed, and doesn't block it.

Changing the setting changes nothing on a gateway by itself. Review and apply each publication and
pool that uses the endpoint again. Until then, they keep the setting they were last applied with.
Estimates change straight away, for past days too.

It covers where Anthropic runs the model. Where Anthropic stores data is a workspace setting in the
Claude Console.

### Sign in to Anthropic without a key

The gateway shows Anthropic its own Azure identity and gets a token that lasts a day at most, so there
is no key to store or rotate. A rule in your Claude Console says which identities may do that. The identity
is always the gateway's **system-assigned** one, so turn that on in Azure first.

> You can register these endpoints and review their models now. **Apply stays off** until the sign-in has
> been [proven on a real gateway](verification.md#models-outside-azure). Nothing here has been tested live.

**In Microsoft Entra**, create an app registration that stands for Anthropic, and copy its application ID
URI, `api://<application ID>`. It needs no secret and no permissions. Set it to issue version 2 tokens, and
make sure it has a service principal. Anthropic's
[guide for Microsoft Entra](https://platform.claude.com/docs/en/manage-claude/wif-providers/azure#register-the-token-audience)
has the commands.

**In the Claude Console**, on the **Workload identity** page:

1. Choose **Connect workload** > **Microsoft Entra**, and pick version 2 as the token issuer.
2. **Then edit the issuer so that it accepts tokens that last 24 hours** (`86400` seconds). A gateway's
   Azure token lasts that long. The Console sets less and doesn't ask, so every sign-in fails until you
   change it.
3. In the rule, match the application's client ID as the audience, and the object ID of each gateway. The
   MOSAIC form lists the object IDs to copy. A rule that names no object ID lets in every identity in
   your tenant.
4. Give the rule the `workspace:inference` scope, which is enough to call models, and a token lifetime of
   one hour. A gateway keeps its token until shortly before it expires, so a rule you change or turn off
   can take that long to have an effect.

**In MOSAIC**, choose **Register endpoint** > **Anthropic API** >
**Without a key, using the gateway's Azure identity**, and give:

| Field | What it is |
| --- | --- |
| Anthropic organization ID | From the **Organization** page of the Claude Console |
| Sign-in rule ID | The rule you made. It starts with `fdrl_`. MOSAIC refuses the one it [reads billing figures with](pricing.md#anthropic-let-mosaic-fetch-a-month), which can manage the whole organization |
| Workspace ID | Required if the rule covers all workspaces, or more than one. Sign-in fails without it. It starts with `wrkspc_` |
| Microsoft Entra application ID URI | What the gateway asks Entra for a token for. Entra's own token-exchange audience is refused |
| Gateways this rule covers | Tick each gateway whose object ID is in the rule |

**MOSAIC can't read the rule**, because that takes a token that manages your whole Anthropic organization.
It goes by what you tick:

- The review refuses a gateway that isn't ticked, and one whose identity changed after you ticked it. It
  names the object ID to add to the rule. Choose **Check access** on the gateway if its identity changed, then
  tick it on the endpoint's page.
- Apply, and a review you can apply, read the gateway's identity from Azure again, so they notice a new one
  by themselves. While **Apply stays off** for this sign-in, a review uses the identity MOSAIC last saved.
  Choose **Check access** on the gateway to update it.
- A gateway whose identity MOSAIC hasn't read can't be ticked. Choose **Check access** on the gateway first.
  You need to do that once for gateways last checked before MOSAIC v0.4.0.
- A gateway with only user-assigned identities can't be ticked, because the sign-in doesn't use those.
- If the rule itself is wrong, the first call still fails with a `502`.
- The review and Apply also refuse a model if a billing connection uses the endpoint's rule. MOSAIC doesn't let
  you set that up, so you'd only see it with records that an earlier version saved. [Pricing](pricing.md#anthropic-let-mosaic-fetch-a-month)
  has what to do.

One endpoint holds one rule ID. Anthropic recommends a rule for each identity, so for several gateways you
can register an endpoint for each. To share one endpoint, use a rule whose condition lists every object ID.

**When sign-in fails**, callers get a `502` that says only that the gateway couldn't sign in. The reason is
in the Claude Console, on the **Workload identity** page's authentication history. The usual ones are the
24-hour setting above, an object ID that isn't in the rule, and an audience that doesn't match.

**Azure Government gateways** can use these endpoints. Answer **Which gateways will call this endpoint?**
with **Azure Government gateways**. Without a key, no connection is asked for. The form and the review warn
that requests leave Azure Government, and that this hasn't been tested from there. The Anthropic API [has no
FedRAMP authorization](model-providers.md#what-works-today). Set the app registration to version 2 tokens
and register the issuer as `https://login.microsoftonline.us/<tenant ID>/v2.0`. Anthropic's guide covers
only the commercial address.

**What isn't supported yet:** [model pools](model-pools.md#claude-on-the-anthropic-api) and self-hosted
gateways. Gateways on the Consumption tier can't do it at all: they have no built-in cache to keep the token
in, so every call would sign in again. The sign-in settings can't be changed later, and an endpoint can't switch between a key and no
key. Register another one. There's no key, so **Check key** and **Model discovery** aren't offered, and
MOSAIC never calls Anthropic for these endpoints.
[ADR 0043](adr/0043-token-exchange-for-other-clouds.md#anthropic) has the design.

## OpenAI API endpoints

MOSAIC can use models directly from OpenAI, with a project's API key held in Key Vault. A gateway can also
[sign in without a key](#sign-in-to-openai-without-a-key), but those models can't be applied yet. A model
can be [published on its own](model-publishing.md#models-from-the-openai-api), but not added to a model pool.
Requests to these models, prompts included, leave Azure, and OpenAI processes them.
[ADR 0045](adr/0045-openai-api.md) explains the design.

1. **Create an API key** in the OpenAI project whose models you want to serve. Don't use an
   administrator key. It manages your whole organization and can't call a model. MOSAIC refuses one you
   paste, and flags one it reads from Key Vault.
2. **Register the endpoint.** On the Models page, **Register endpoint** > **OpenAI API**. Choose the
   region, keep **With a project key**, then paste the key, or give the URI of the Key Vault secret that
   holds it. The same request is
   `POST /api/v1/model-endpoints` with `provider` set to `openAi` and `endpoint` set to the region's
   address.
3. **Declare the model IDs to serve**, exactly as OpenAI writes them, up to 50.
4. **Check the key.** After you register, choose **Check key** on the endpoint.

### Regions

The project the key belongs to has to be set up for the region at OpenAI. MOSAIC offers the addresses in
[OpenAI's data residency guide](https://developers.openai.com/api/docs/guides/data-residency), as read on
22 December 2026, and refuses any other.

| Region | Address | What OpenAI does there |
| --- | --- | --- |
| Global | `api.openai.com` | No country is promised for storing or processing requests |
| United States, Europe, Australia, India, Japan, United Arab Emirates | `us.`, `eu.`, `au.`, `in.`, `jp.` or `ae.api.openai.com` | Stores and processes requests |
| Canada, Singapore, South Korea, United Kingdom | `ca.`, `sg.`, `kr.` or `gb.api.openai.com` | Stores data. It may process requests in other countries |

MOSAIC tells you this when you register and again in the review. It doesn't block any of them.

What MOSAIC does with the endpoint:

- **It tells endpoints apart by name.** Projects share an address. Register one endpoint for each
  project, such as production and development, and give each its own name.
- **It sends the key to OpenAI only when you ask.** **Check key** works
  [as it does for Anthropic](#check-key): one request that lists models and runs none, sent by MOSAIC and
  not your gateway. A good answer means that OpenAI accepts the key. It isn't proof that the key may
  call a particular model. Where you turn it on, MOSAIC can also
  [read OpenAI's model list](#read-a-providers-model-list).
- **It explains a refusal, and doesn't stop you from publishing.** With HTTP 401, the key may be wrong,
  turned off, or from a project in another region. With HTTP 403, the key may not be allowed to list
  models, and could still be able to call one.
- **Gateways in Azure Government need their own registration.** Answer **Which gateways will call this
  endpoint?** with **Azure Government gateways**. The key stays in an Azure Government vault that MOSAIC
  never reads, so **Check key** can't work there. See
  [Models outside Azure](azure-government.md#models-outside-azure).
- **It leaves the price to an administrator**, under the `openai` cloud. See
  [prices for the OpenAI API](pricing.md#the-openai-api).

An endpoint registered earlier as **OpenAI compatible** at OpenAI's address keeps working as it did. To
get the key check, the region notices and token counts for streamed calls, register it again here.

### Sign in to OpenAI without a key

The gateway shows OpenAI its own Azure identity and gets a token that lasts an hour at most, so there is no
key to store or rotate. A mapping at OpenAI says which identity may do that. The identity is always the
gateway's **system-assigned** one, so turn that on in Azure first.

> You can register these endpoints and review their models now. **Apply stays off** until the sign-in has
> been [proven on a real gateway](verification.md#models-outside-azure). Nothing here has been tested live.

**In Microsoft Entra**, create an app registration that stands for OpenAI, and copy its application ID URI,
`api://<application ID>`. Don't reuse the one for another provider. It needs no secret and no permissions.
Copy its application (client) ID too. Set it to issue version 2 tokens, and make sure it has a service
principal.

**At OpenAI**, under **Organization settings** > **Security** > **Workload Identity Provider**. OpenAI's
[guide for Azure](https://developers.openai.com/api/docs/guides/workload-identity-federation/microsoft-azure)
has the details:

1. Add a provider. Its issuer is `https://login.microsoftonline.com/<tenant ID>/v2.0`. **Its audience is the
   application's client ID**, the GUID alone, without `api://`. Both have to equal what's in the token, and in
   a version 2 token the audience is
   [always the client ID](https://learn.microsoft.com/entra/identity-platform/access-token-claims-reference).
   OpenAI's guide says to use the application ID URI. Only a version 1 token can have that.
2. Add a mapping for **each gateway**, to a service account of its own in the project whose models you want.
   Match the claim `oid` to the gateway's exact object ID, and `tid` to your tenant ID. Don't use a wildcard,
   or the tenant ID alone: any identity in your tenant can ask Entra for a token with this audience.
3. Narrow the mapping's permissions to calling models. Without any, the token can do everything the service
   account can. We haven't confirmed which ones Chat Completions needs.

**In MOSAIC**, choose **Register endpoint** > **OpenAI API** >
**Without a key, using the gateway's Azure identity**, and give:

| Field | What it is |
| --- | --- |
| OpenAI identity provider ID | From the **Workload Identity Provider** page at OpenAI. OpenAI's examples start with `wip_` |
| Microsoft Entra application ID URI | What the gateway asks Entra for a token for, so here it's the application ID URI, not the client ID. Entra's own token-exchange audience is refused |
| Gateways with a mapping at OpenAI | Tick each gateway whose object ID has a mapping. The form lists the object IDs to copy |
| Service account ID for each ticked gateway | The service account that gateway's mapping names. OpenAI's examples start with `svc_acct_` |

The same request is `POST /api/v1/model-endpoints`, without `apiKey` or `credentialSecretUri`:

```json
{
  "provider": "openAi",
  "endpoint": "https://api.openai.com",
  "name": "GPT without a key",
  "environment": "development",
  "deployments": [
    { "deploymentName": "<model ID>", "modelName": "<model ID>", "apiShape": "openAiChat" }
  ],
  "openAi": {
    "federation": {
      "identityProviderId": "wip_example",
      "entraAudience": "api://<application ID>",
      "gateways": [
        {
          "gatewayId": "<the gateway's ID in MOSAIC>",
          "objectId": "<its object ID>",
          "serviceAccountId": "svc_acct_example"
        }
      ]
    }
  }
}
```

`GET /api/v1/gateways` lists each gateway's `id`, and its object ID as `capabilities.principalId`.

**MOSAIC can't read the mappings**, because that takes an administrator key. It goes by the gateways you tick:

- The review refuses a gateway that isn't ticked, and one whose identity changed afterward. It names the
  object ID to use. So does Apply, which reads the identity from Azure again.
- A gateway whose identity MOSAIC hasn't read can't be ticked, and neither can one with only user-assigned
  identities. Choose **Check access** on the gateway first.
- **To change the gateways**, use the endpoint's page. Unticking one is saved at once. Ticking one asks for its
  service account ID, then **Save**. To give a gateway another service account, untick it and tick it again. A
  model on that gateway needs a new review before it's applied again. In the API, send
  `PATCH /api/v1/model-endpoints/<endpoint ID>` with `{"openAi": {"gateways": [...]}}` and the whole list.
- Nothing else about the sign-in can change, and an endpoint can't switch between a key and no key. Register
  another endpoint for that.
- Two gateways can have the same service account, with a warning. OpenAI's guide suggests that a service
  account can have only one mapping under a provider, so the second one may not be able to sign in.

**When sign-in fails**, callers get a `502` that says only that the gateway couldn't sign in. Look for an
issuer or audience that doesn't match, such as the application ID URI where OpenAI needs the client ID, an
object ID without a mapping, and a mapping to another service account. A mapping you change or remove can keep
working for up to an hour.

**Regional addresses** are allowed. OpenAI's pages don't say whether they accept this sign-in, and the review
says so. The sign-in itself always goes to `auth.openai.com`, with the gateway's identity token and no
prompts.

**Azure Government gateways** can use these endpoints. Answer **Which gateways will call this endpoint?** with
**Azure Government gateways**, or set `azureCloud` to `government` in the API. Without a key, no connection is
asked for. At OpenAI, the provider's issuer is `https://login.microsoftonline.us/<tenant ID>/v2.0`. The audience
is still the client ID. The form and the review warn that requests leave Azure Government and that this hasn't
been tested from there. OpenAI's guide covers only the commercial address, and its pages don't say whether it
accepts tokens from Azure Government.

**What isn't supported yet:** model pools and self-hosted gateways. Gateways on the Consumption tier can't do
it at all, because they have no built-in cache to keep the token in. There's no key, so **Check key** and
**Model discovery** aren't offered, and MOSAIC never calls OpenAI for these endpoints.
[ADR 0056](adr/0056-openai-without-a-key.md) has the design.
