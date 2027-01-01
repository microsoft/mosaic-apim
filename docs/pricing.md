# Pricing

This guide is for administrators who run MOSAIC. It explains where MOSAIC's prices come from, how
it finds the price of each deployment, how to add and correct prices, how provisioned throughput is
charged, how to maintain the public catalog without redeployment, and how maintainers refresh the
packaged baseline. The README's
[Usage and analytics](analytics-reference.md#usage-and-analytics) section lists the views and routes,
[Usage analytics](usage-analytics.md) explains the usage that's priced, and
[ADR 0020](adr/0020-price-list.md) records the original design.
[ADR 0031](adr/0031-billing-derived-pricing.md) extends it with reviewed billing-derived rates.

## What MOSAIC's costs are

MOSAIC multiplies the usage it measures by a price list. Every cost is:
- **An estimate in US dollars**, using the applicable public seed, administrator-entered, or
  approved billing-derived rate. Reports can mix these sources. Billing-derived rates reflect an
  observed month's contract-discounted, amortized consumption; they are not an invoice or a
  promise of the next month's rate. The provider's billing system remains authoritative.
- **Computed each time it's read**, by the day, at the price in effect that day. MOSAIC stores no
  cost, so a new price or a correction shows everywhere at once.
- **Null when MOSAIC can't price it**, shown as **No price**, never as $0. Each report counts the
  tokens, requests, and items it left out, and the **Unpriced deployments** tab says why each one
  has no price.
- **Only for calls the model served.** A call the gateway refused for a limit or a quota, or that
  the deployment throttled or failed itself, has no tokens, so it costs nothing. Azure doesn't
  bill a call that never reached the model, or one the deployment throttled. Whether it bills the
  prompt of a call a content filter blocked with 400 is still to be confirmed.
  [Usage analytics](usage-analytics.md#calls) says what counts.

The rollups don't separate cached prompt tokens from the rest, so every prompt token is priced at
the ordinary input price, not a separately discounted cache rate. Cost is shown for whole days
only, so the **Last 24 hours** range shows none.

## Where the prices come from

MOSAIC ships a seed of list prices, `apps/api/src/mosaic_api/data/model_prices.json`, with every
release. Every price in it cites its sources, which the **Sources** tab on the **Pricing** page
lists with the day each was read:
- **The Azure Retail Prices API**, `https://prices.azure.com/api/retail/prices`, for these
  products of the Foundry Models service: Azure OpenAI, Azure OpenAI Embedding, Azure OpenAI
  Reasoning, Azure OpenAI GPT5, and the DeepSeek, Llama, Mistral, and Phi models. Each product is a
  source, with the URL of a query that lists its prices.
- **Microsoft Learn's provisioned throughput guidance**, for how PTUs are billed and how many
  tokens a minute one PTU serves for each model.

The package is a baseline, not a freshness service. MOSAIC's repository
[refreshes it every week](#weekly-refresh) for the next release. **Pricing > Public catalog** can
bring those prices in sooner, extend its
model/meter definitions and activate reviewed public rates at runtime. The existing Government
rates and their provenance remain intact. Microsoft's current
[Retail API reference](https://learn.microsoft.com/rest/api/cost-management/retail-prices/azure-retail-prices#api-property-details)
documents Commercial regional support only, so the runtime fetch is deliberately Commercial-only.
New Government numbers need their own authoritative Government price evidence; a Commercial
meter or an availability table is not that evidence.

The seed covers Azure Commercial and Azure Government. In Azure Commercial it prices GPT-3.5
Turbo, the GPT-4o, GPT-4.1, and GPT-5 families, o1, o3, o3-mini, o4-mini, the text embedding
models, DeepSeek-R1, Llama 3.3 70B Instruct, and Phi-4, in each deployment type the API lists:
Global, Data Zone, and regional Standard, and Global and Data Zone Batch. In Azure Government it
prices the models and types the API lists there, a shorter list. It also has PTU hourly rates for
every model OpenAI, DeepSeek, Meta, and Mistral AI sell in Azure.

MOSAIC never makes a price up. A model the API doesn't list has no seeded price, and stays unpriced
until an administrator enters or publishes a suitable billing-derived rate. These have none:
- models sold through Azure Marketplace, such as Anthropic's and Cohere's;
- model versions the API lists under another name, such as Mistral Large 2411;
- models billed differently for audio and text tokens, such as the realtime models, because
  MOSAIC's figures don't tell those tokens apart.

## Billing data: import, review, publish

**Pricing > Billing data** accepts an uploaded extraction or a read-only connection to Azure,
AWS, or GCP. It can also [connect to Anthropic](#anthropic-let-mosaic-fetch-a-month), with more than read access. All paths use the same normalization and review pipeline. No billing data changes a
price until an administrator chooses **Publish rates**.

1. Choose the **pricing cloud** and **source month**. The default is the previous complete UTC
   calendar month (`YYYY-MM`); current/future months are rejected. The pricing cloud is a price
   namespace, not a billing identity, management connection, or runtime endpoint.
2. **Import billing file**, or create a connection, **Check access**, then **Fetch month**.
   The import editor provides required/optional columns, sample CSV, and the GCP extraction SQL
   from `GET /api/v1/pricing/billing/templates`. Use those schemas rather than a cost summary.
3. Review eligible and excluded spend, raw/eligible/excluded row counts, source/invoice months,
   issues, existing versus proposed rates, quantities, and normalized evidence. Unknown units,
   ambiguous models, missing benefit allocations, missing required token dimensions, and
   unsupported capacity or modality need resolution, not a guessed rate.
4. Bind each included candidate to the correct endpoint/deployment. Confirm ambiguous or
   intentional cross-account matches explicitly; the same model name is not proof of the same
   agreement. A deliberately confirmed cloud/model scope is broader than a deployment binding.
   Exclude candidates you cannot substantiate. Replacing a manual override requires a separate
   explicit acknowledgement.
5. Save mappings, review the **effective date**, and **Publish rates**. The default is the UTC
   approval date, not the source month's first day. Backdating requires acknowledgement because
   it recalculates past reports and can change budget status. A stale preview or concurrent edit
   must be reloaded and reviewed before retrying.

Rates are quantity-weighted: sum the eligible USD cost (including separately attributable amortized
benefit cost) and divide by the normalized quantity, then express the result per million input or
output tokens, per PTU-hour, or per explicitly attributed deployment-month. MOSAIC does not average
row prices, divide spend by requests, or invent separate input/output prices from blended totals.
Accounts/resources, model versions, regions, service tiers, routing, and usage categories remain
separate during derivation. A partial candidate must not replace a usable complete price.

Only **USD-denominated** rows are accepted. A mixed/non-USD file fails explicitly; auxiliary
`CostInUSD` or currency-conversion columns are not an FX service. The basis is
`contractAmortized`: negotiated consumption plus attributable commitments, excluding tax and
one-off credits. Discounts already reflected in a net/effective field are not applied again.
Zero cash-charge prepaid usage without its amortized allocation is not free usage.

### Supported files and limits

| Source | Supported extraction | Required basis and important limitations |
| --- | --- | --- |
| Azure | Cost Details `.csv` / `.csv.gz`: `Date`, `MeterCategory`, `MeterName`, `Product`, `Quantity`, `UnitOfMeasure`, `CostInBillingCurrency`, `BillingCurrencyCode` | Export **AmortizedCost**. Preserve meter/resource, region, pricing-model, benefit, charge-type and additional-info fields where available. ActualCost rows lacking prepaid allocation are blocked. Only recognized model/token/PTU meters can become rates. |
| AWS | CUR / CUR 2.0 `.csv`, `.csv.gz`, `.parquet`; legacy slash headers or snake-case columns | Preserve usage account/product/type/start/amount, pricing unit, line-item type/currency/unblended cost; include net cost and reservation/savings-plan effective-cost fields where applicable, plus model/resource/region. Cost Explorer aggregates are not supported. Bedrock ModelUnit-Hour is evidence, not an Azure PTU-hour. |
| GCP | Flattened `.csv` / `.csv.gz`, or nested `.json`, `.jsonl`, `.ndjson` | Preserve billing account, service/SKU description, usage start, amount in pricing units and pricing unit, `cost`, `currency`; keep project/resource/region, `cost_type`, invoice month and signed credit records. Filter by **usage time**, not invoice month. Recurring eligible benefit credits retain their sign; promotions/free-tier credits are excluded. Unallocated commitments block affected rates. |
| MOSAIC | `.csv` / `.csv.gz` with `schema_version=mosaic_billing_v1` | Required: `provider`, `pricing_cloud`, `source_month`, `model`, `usage_category`, `usage_quantity`, `usage_unit`, `currency`, `eligible_cost_usd`. The review warns if a row's `pricing_cloud` isn't the one you chose for the import, and uses the one you chose. Include account/resource and model/version/region/type/tier/routing facts; optional `amortized_benefit_cost_usd` is additive, so do not include it twice in eligible cost. This is a trusted administrator extraction, not independent proof of a contract. |

Default shared bounds are **15 MiB input**, **50 MiB decompressed**, and **100,000 rows** across
the acquired parts, not a truncated sample. Gzip is bounded during decompression. PDFs, Excel,
ZIP archives, arbitrary schemas, and cost-only summaries are not accepted. The CUR Parquet reader
supports a constrained set of encodings/compression (uncompressed, Snappy, Gzip); unsupported
Parquet features require a supported CSV extraction. Extract the relevant detailed model rows
upstream when a full cloud bill exceeds the bounds; retain quantities and benefit attribution.

### Anthropic: export a month and upload it

`scripts\export_anthropic_billing.py` reads what Anthropic charged one workspace for one month, and writes a file
for **Import billing file**. An administrator of the Anthropic organization runs it on their own computer. **MOSAIC
never gets their sign-in.** It has been tested only against a stand-in for Anthropic's API, not a real organization.

**The sign-in is powerful.** The script needs a token with the `org:admin` scope, because Anthropic has no sign-in
that can only read these figures. Whoever holds that token can manage the organization's members, workspaces, API keys,
service accounts and sign-in rules. It expires soon, but what someone sets up with it doesn't.

The script reads the token from `ANTHROPIC_AUTH_TOKEN` and nowhere else. It uses it for two reports on
`api.anthropic.com`, never prints it, and never writes it to the file. It changes nothing at Anthropic, calls no model,
and never asks who made a call.

You need:

- the admin role in a Claude Console organization. An organization with HIPAA readiness turned on can't use this API;
- the workspace's ID, which starts with `wrkspc_`. Use the workspace that the endpoint's key belongs to, and best one
  that only MOSAIC uses;
- [Anthropic's `ant` command](https://platform.claude.com/docs/en/manage-claude/admin-api-keys#get-a-token-with-the-org-admin-scope);
- a copy of this repository, [set up for Python](development.md).

1. See which profile is active, marked with an asterisk, so that you can go back to it. Then sign in under a new
   profile. With only this scope, it can't call Claude.

   ```powershell
   ant profile list
   ant auth login --profile mosaic-costs --scope "org:admin"
   $env:ANTHROPIC_AUTH_TOKEN = ant auth print-credentials --profile mosaic-costs --access-token
   ```

2. Export the month. Without `--month`, it's the last complete one.

   ```powershell
   uv run python scripts\export_anthropic_billing.py --workspace-id <wrkspc_...> --month <YYYY-MM>
   ```

3. Sign out, which also cancels the token at Anthropic, and go back to the profile you used before.

   ```powershell
   Remove-Item Env:ANTHROPIC_AUTH_TOKEN
   ant auth logout --profile mosaic-costs
   ant profile activate <profile>
   ```

   If you had no other profile, run `ant auth logout --all` in place of the last two.

4. Compare the total it printed with the **Cost** page of the Claude Console, for the same workspace and month.
5. In **Import billing file**, choose **MOSAIC Billing Template**, the pricing cloud `anthropic`, and the same month.
   The form starts on another cloud. If you leave it there, the review warns you. Set **Source scope** to the
   workspace's ID. Without it, importing a second workspace for the same month replaces the first one's draft, if you
   haven't published it yet.
6. Review it as [any other import](#billing-data-import-review-publish). The workspace doesn't prove which endpoint
   made the calls, so choose the deployment for each rate yourself.

   A model can have a `global` and a `us` rate. Choose by how that endpoint's calls were really processed. An endpoint
   that [requires US processing](model-endpoints.md#require-us-processing) sends every call to `us`. One that doesn't
   can still have both, because the workspace's default can be the United States, and a caller can ask for either.
   Leave the second rate out: a deployment has one price, so for a mix of the two it can't be exact.

**When there's no file.** The script stops, and says why, if Anthropic has no figures for the month yet, if they stop
before the month ends, if nothing matched, or if its tokens and costs keep coming from different refreshes of its
figures. An unknown workspace ID gives the same answer as one without usage, so
MOSAIC never reads it as zero spend. Anthropic usually has the figures within a day. It can correct a month
[until about seven days after it ends](https://platform.claude.com/docs/en/api/beta/organization/analytics/cost/list),
and [names no day from which it's final](https://platform.claude.com/docs/en/manage-claude/usage-cost-analytics-api#data-freshness).

**What becomes a rate.** Only what MOSAIC's own figures can describe: standard-tier, standard-speed tokens, in prompts up
to 200,000 tokens. The review shows the rest as excluded, with the reason: other tiers such as batch, Priority Tier, fast
mode, longer prompts, web search, code execution and agent sessions. Cache writes are kept as evidence, because MOSAIC
has no price for them. Tokens for which Anthropic gives no speed, prompt length or region count, and the script says how
much they cost.

**How it compares with MOSAIC's own figures.** The review of this file also shows, for each model, what Anthropic
reported beside what MOSAIC measured that month, and says what the difference means. **Figures** opens the numbers. It's
for reading only: it never changes a price, a report or a budget.

| It says | What to do |
| --- | --- |
| **Matches** | Nothing. The tokens and the cost are both within 2% |
| **Anthropic reports more** | Look for callers that go to Anthropic directly, or anything else that uses the workspace |
| **MOSAIC measured more** | Check which workspace each endpoint's key belongs to, then map the model to this workspace's endpoint |
| **No endpoint in MOSAIC** | Check the model's name on the endpoint, and whether the endpoint was removed or renamed since |
| **Mapping finds no endpoint** | You mapped the rate by cloud and model, and no endpoint for the model has that pricing cloud. To compare one, map the rate to a specific deployment |
| **Cache not counted separately**, **Processed in the United States**, **Some tokens at other prices** | Nothing. MOSAIC has one input and one output price for a model, so it can't show these |
| **Price differs** | Compare the price in MOSAIC with your agreement, or publish this month's rate. Beside one of the three above, it's for what they don't explain, and it says how much that is |
| **Charge without a token count** | Nothing. Anthropic charged for tokens without saying how many, so the figures can't be compared |
| **Tokens without a charge** | Nothing. Anthropic gave no charge for some of the tokens, so the cost can't be compared |
| **No price in MOSAIC** | Add a price, or publish this month's rate |
| **Not measured**, **Partly measured** | Nothing, if it names the gateway's tier: only v2 tiers count tokens for Claude. Otherwise check the gateway's telemetry. If it names a model pool, MOSAIC couldn't tell which of the pool's endpoints answered some calls |
| **Month incomplete in MOSAIC** | Don't rely on that month's figures in **Analytics** either. MOSAIC keeps a total for the month and figures for each day, and the one that its cost report reads holds less than the other |
| **Includes batches** | Nothing. Batches go straight to Anthropic, so they're named and never compared |
| **Endpoint used by two models** | Map each model to its own endpoint |
| **Not explained** | Compare the two sets of figures yourself |

- It's only for a file imported for Anthropic. If any of its rows name another provider, there's no comparison and the
  review says so. A template you filled in yourself is compared, also if you left the provider empty.
- MOSAIC's side is the endpoints that the review maps the model to. Until you map one, it's every Anthropic endpoint
  that serves the model, also one you gave another cloud's prices. **Figures** names them.
- MOSAIC's tokens and cost come from the record that **Analytics > Cost** reads for a whole month, as in its 12-month
  view, at that month's own prices. If that record is behind MOSAIC's other one, the review says so and draws no
  conclusion. A shorter range in **Analytics** reads the daily figures, so it can then show another number.
- It's worked out each time you open the review. So it changes when you save mappings, and when you publish or add a
  price that starts in that month or before it.
- If MOSAIC has no measurements for the month at all, it says so. It never shows that as zero usage.
- If the comparison can't be worked out, the review says that it isn't available right now. What you imported or saved is
  still saved.
- It isn't known yet whether a gateway counts Claude's cached tokens as prompt tokens. The tokens match if MOSAIC's count
  is near Anthropic's figure with cached tokens or without them.
- Charges that aren't for tokens, such as web search, aren't compared.
- Under the list, it names the models with calls that month that no line includes. Look there when Anthropic uses another
  name for a model, or bills it to another workspace. It also says what Anthropic named no model for.

**What it can't tell you.** The figures are for a workspace, never for a caller, a grant or a cost center. On a gateway
tier where [MOSAIC has no token counts for Claude](model-publishing.md), a published rate still leaves those calls
without a cost. Claude Haiku 5.5 costs more for prompts over 100,000 tokens, which the figures don't show, so its rate is
an average. Credits, tax and the Priority Tier fee aren't in them.
[ADR 0055](adr/0055-anthropic-billing-data.md) explains the choices.

### Anthropic: let MOSAIC fetch a month

Instead of someone running the script, MOSAIC's API can sign in to Anthropic itself and fetch the same figures, when you
ask or once a month. It keeps no key. It's off until you set it up, and
[the upload](#anthropic-export-a-month-and-upload-it) still works without it.

> **This lets MOSAIC's API act as an administrator of your Anthropic organization.** Anthropic has no sign-in that can
> only read usage and cost. The rule you create gives MOSAIC's API a short-lived token for the whole organization: its
> members, workspaces and API keys. MOSAIC uses it for one thing only: to read the usage report and the cost report of
> one workspace. To take the access away, archive the rule in the Claude Console.

Whoever can run code as MOSAIC's API in Azure could get that token too. If that's more than you want to allow, use the
upload.

> **If MOSAIC's API runs in Azure Government, this leaves it.** The sign-in and the two reports go to Anthropic, a
> commercial service outside Azure Government. What MOSAIC sends is a Microsoft Entra token, the connection's IDs and the
> month it asks for, never a prompt. This hasn't been tested from there. The page and **Check access** say so too. Register the issuer
> with the [Azure Government address](model-endpoints.md#sign-in-to-anthropic-without-a-key).

It has been tested only against stand-ins for Anthropic and Microsoft Entra.
[The walkthrough](walkthroughs/anthropic-billing.md) goes through the setup step by step, in the console.

**The identity that signs in is the API's own**: the system-assigned identity of the App Service that runs MOSAIC's API.
It's the same one for a fetch you ask for and a scheduled one, and never a gateway's or one of MOSAIC's app
registrations. Its object ID goes into the rule. The console's page shows it, if MOSAIC can look it up. So does this:

```powershell
az webapp identity show --resource-group <resource group> --name <API app> --query principalId --output tsv
```

**In Microsoft Entra**, create an app registration that stands for Anthropic, as for
[a gateway](model-endpoints.md#sign-in-to-anthropic-without-a-key). You can use the same one.

**In the Claude Console**, a person with the admin role does this. Anthropic doesn't let a program create such a rule.

1. On the **Workload identity** page, choose **Connect workload** > **Microsoft Entra**, and pick version 2 as the token
   issuer. If you did this for a gateway, use that issuer.
2. Edit the issuer so that it accepts tokens that last 24 hours (`86400` seconds). An Azure identity's token lasts that
   long, and the Console sets less.
3. Create a service account with the **admin** role, and add it to the workspace.
4. Create a rule for it with the `org:admin` scope and a token lifetime of 10 minutes. Match the application's client ID
   as the audience, and the object ID above. **A rule that names no object ID would let every identity in your tenant
   manage your Anthropic organization.**

**In MOSAIC**, open **Pricing > Billing data**, select **New billing connection** and choose **Anthropic (Claude API)**.
The page compares this with the upload. Choose **MOSAIC fetches them**, then enter the four IDs. None of them is secret.
A saved connection is listed with the others, with **Check access**, **Fetch month**, **Edit** and **Delete**.

**Through the API**, send the same settings to `POST /api/v1/pricing/billing/anthropic-connections`:

```json
{
  "name": "Claude, production workspace",
  "signIn": {
    "organizationId": "<from the Organization page of the Claude Console>",
    "ruleId": "fdrl_...",
    "workspaceId": "wrkspc_...",
    "entraAudience": "api://<application ID>"
  },
  "schedule": { "enabled": true, "dayOfMonth": 8 }
}
```

| Then | Send |
| --- | --- |
| Check access | `POST .../anthropic-connections/<id>/check`. It signs in, asks each report for one row, and warns if the token lasts over an hour |
| Fetch a month | `POST .../anthropic-connections/<id>/runs`, with `{"sourceMonth": "<YYYY-MM>"}` or nothing for the last month that's complete in UTC. Anthropic's reports start in January 2026 |
| Change or remove it | `PATCH` or `DELETE .../anthropic-connections/<id>`. The organization and the workspace can't change: add a new connection for another one. Months it fetched stay. **Removing it doesn't archive the rule** |

A fetched month appears in **Billing data** as a draft, with the same review, exclusions and comparison as an uploaded
file. Nothing is published until you publish it.

- **A rule is for billing or for gateways, never both.** MOSAIC refuses a new connection, or a change to how one signs
  in, if an endpoint's gateways use its rule. It refuses a new endpoint with a rule that a connection uses. If the two
  come to share one some other way, **MOSAIC refuses to sign in for billing**. **Check access** and every fetch fail, and
  say which endpoint has the rule. You can still rename the connection or turn its schedule off. MOSAIC also refuses to
  review or apply a model from that endpoint. MOSAIC can't see a rule that something else uses.
- **A model that's already published can't be changed while the rule is shared.** You can't take someone's access away
  either, because that reaches the gateway with the next Apply. To cut all access at once, unpublish the model. To keep
  the model:
  1. In the Claude Console, change the rule's scope from `org:admin` to `workspace:inference`. MOSAIC can't see whether
     you did. If you don't, the gateway can still get a token that manages your organization.
  2. Only then give every connection that uses the rule another one, or delete the connection. MOSAIC names them all.
  3. Apply again. There's no reason to wait until the gateway's current token runs out, because applying neither ends
     that token nor makes it last longer.

  **Keep to that order.** Once no connection uses the rule, MOSAIC sees nothing wrong with it, and anyone who can apply
  a model from that endpoint could do so while the rule still manages your organization. Billing loses nothing by it,
  because MOSAIC already doesn't use the rule for billing while an endpoint has it.
- **Steps 1 and 2 also free a model that isn't published yet, and the endpoint's Anthropic settings.** After both, review
  the model or change the settings again. For the model, you can instead make a new publication from
  [an endpoint with a rule of its own](model-endpoints.md#sign-in-to-anthropic-without-a-key). Registering that endpoint
  isn't enough by itself, because a publication keeps the endpoint it was made with.
- **Those refusals don't stop the gateways.** A published gateway signs in to Anthropic by itself, without asking MOSAIC.
  If the rule lets it in too, it can get a token that manages your whole Anthropic organization. In the Claude Console,
  do one of these:
  - Take only the gateways' object IDs off the rule. **Make sure that the API's own object ID is still on it.** A rule
    that names no object ID lets in every identity in your tenant.
  - Archive the rule, and then give every connection that uses it a new one.

  After either one, the gateway's calls to Claude fail once its token runs out, until you publish the models from
  [an endpoint with a rule of its own](model-endpoints.md#sign-in-to-anthropic-without-a-key).
- **Don't count on a change at Anthropic to end a token that a gateway already has.** The gateway can use it until it
  expires. That takes as long as the rule's token lifetime, which is 24 hours at most.
- **If a model was published with the rule before, don't publish a new one with it until that token has run out.** That
  also goes for a model you unpublished and want back, and for any other endpoint with the same rule. Count from when you
  changed the rule's scope. The gateway keeps one token for all models and endpoints with the same sign-in settings, so
  the new one would use it. If you don't want to wait, publish from an endpoint with a rule of its own.
- MOSAIC can't apply models that sign in this way yet, so no gateway it has published is affected today.
- **A token is used for one check or one fetch.** It stays in memory and is never stored, logged or shown. If it runs
  out during a fetch, MOSAIC signs in once more and starts both reports again, and then gives up. So a month that takes
  longer to read than a token lasts can't be fetched. Give the rule a longer token lifetime if that happens.
- **A fetch is whole or nothing.** One you ask for has 150 seconds, because App Service ends a request after 230. A
  scheduled one has 15 minutes. A connection runs one fetch at a time.
- **The schedule is off until you turn it on.** It fetches on day 8, because Anthropic can correct a month for about
  seven days. A month that's already in review or published isn't fetched again. If you fetch a month earlier, the
  review says that it can still change.
- **Only one workspace.** Add a connection for each. They can share a rule that covers those workspaces.

**When sign-in fails**, MOSAIC gives the status and Anthropic's request ID. Anthropic never says why in its answer. The
reason is on the **Workload identity** page, in the authentication history. The usual ones are the 24-hour setting, the
wrong object ID, and an audience that doesn't match. `jti_reused` would mean that Anthropic takes each Entra token only
once. MOSAIC can be given the same one for up to a day, so try again the next day.

### Connections and least privilege

This section is about Azure, AWS and GCP. Anthropic has
[no sign-in with less privilege](#anthropic-let-mosaic-fetch-a-month).

MOSAIC **does not create exports, buckets, datasets, roles, trust relationships, or billing
permissions**. An administrator provisions them first. For AWS and Google,
[Let MOSAIC read your AWS or Google bill](billing-access-setup.md) has a template and a script for it. Connections read billing data only; they
do not deploy models or grant runtime access. Check dataset access, not just successful sign-in.
Provider operations and access checks can incur object-read, query, storage, and network charges.

**Azure**

- Choose Commercial or Government, the existing Azure management connection (or host identity),
  billing/subscription scope, and `costDetailsApi` or `exportManifest` mode.
- Cost Details requests `AmortizedCost` asynchronously, honors polling/backoff and reads all
  report partitions. It supports up to 13 months' lookback and 64 partitions by default.
  Management-group scopes are unsupported. Subscription and supported billing-account/profile,
  invoice-section, enrollment-account, department and customer scope shapes are recognized;
  agreement/cloud support is still subject to the provider's actual API availability.
- Grant **Cost Management Reader** at the narrowest applicable Azure scope, or the agreement's
  corresponding enrollment/billing-profile read role and required cost visibility. A generic ARM
  Reader on the model account does not establish access to a billing agreement. Use **Check
  access** and correct the reported scope/agreement/permission issue; do not broaden to Owner.
- Export mode reads an existing amortized manifest and every CSV/Gzip partition from official
  cloud-specific Blob hosts. Supply a credential-free HTTPS manifest URL, with identity-based
  **Storage Blob Data Reader** access to its container. Blob reads acquire a separate
  `https://storage.azure.com/.default` token rather than reusing the ARM token; the Storage
  audience is the same in Commercial and Government while the identity authority remains
  cloud-specific. Configured manifest URLs must not embed SAS/query credentials. Provider-issued
  SAS partition URLs are read without a bearer token; unsigned Blob partitions use the Storage
  token. Arbitrary/private download hosts are refused. Configure an export for the selected
  observation month; MOSAIC does not create it or silently substitute ActualCost/retail prices.

**Signing in to AWS or Google without a stored key**

MOSAIC's API can sign in with its own Azure identity. It asks Microsoft Entra for a short-lived token,
and AWS or Google checks that token and gives back a short-lived one of its own. Nothing is stored. This
is the way to choose for a schedule, because a stored token expires. It has been tested only against
stand-ins, not yet with a real AWS or Google account.

[Let MOSAIC read your AWS or Google bill](billing-access-setup.md) has the steps. They register an application
in Microsoft Entra ID as a name both sides agree on, put its application ID URI in
`MOSAIC_BILLING_FEDERATION_AUDIENCE`, and have AWS or Google accept that audience from MOSAIC's identity only.

MOSAIC checks the setting each time it signs in:

- **Empty:** it doesn't sign in this way. **Check access** and a fetch stop and name the setting. A connection
  with a stored credential still uses that.
- **Not an application ID URI**, or `api://AzureADTokenExchange` in any Azure cloud: refused. A token for
  that one could be used to sign in to Entra itself, so MOSAIC doesn't read bills with it.
- **A version 2 token, for AWS:** refused. AWS doesn't compare the audience of one, so the app registration has to
  give version 1 tokens. Google compares it for both kinds.

The token goes only to the provider's own sign-in address, which is fixed in MOSAIC, and no redirect is
followed.

If MOSAIC's API runs in Azure Government, both this sign-in and the billing data cross between Azure
Government and commercial AWS or Google. Check that your rules allow it. It hasn't been tested from there.

**AWS**

- Use a role that only reads billing data. MOSAIC refuses one that makes keys for a Bedrock endpoint
  ([ADR 0050](adr/0050-bedrock-key-renewal.md)).
- Configure the IAM role ARN, AWS region, CUR S3 bucket and bounded prefix, optionally an export
  name/account identifier. The connector selects one authoritative manifest revision for the
  month and reads every referenced object rather than double-counting export reruns.
- The default auth path exchanges a short-lived Entra OIDC token for STS
  `AssumeRoleWithWebIdentity`; configure the AWS OIDC provider and role trust for the API
  identity's actual issuer, audience and subject. The audience is the connection's **OIDC Audience**
  (`awsAudience`) if it has one, and otherwise `MOSAIC_BILLING_FEDERATION_AUDIENCE`. The same rules apply to
  both, and there's no other default. This is not an implicit AWS ambient credential chain or a
  runtime Bedrock key. `awsExternalId` is not supported by direct
  `AssumeRoleWithWebIdentity`; that combination is rejected. External-ID trust requires signed
  `AssumeRole`, which the built-in connector does not perform. For that trust model, obtain
  short-lived role session credentials outside MOSAIC with signed `AssumeRole`, store those
  resulting credentials in the vault, leave `awsExternalId` unset, and arrange their rotation.
  Give the external source identity only `sts:AssumeRole` on the one billing-reader role.
- AWS GovCloud (US) usage is billed through the standard AWS account linked to the GovCloud one, and
  [AWS makes its billing information available only there](https://docs.aws.amazon.com/govcloud-us/latest/UserGuide/usage-and-payment.html).
  AWS says its Cost and Usage Report covers both. So connect a report from the standard account, or
  import one from it, for a Bedrock endpoint in GovCloud. A connection to the GovCloud account isn't
  tested.
- Restrict the role to `s3:ListBucket` on the one bucket, for what's under the prefix
  (`StringLike` with `s3:prefix` of `<prefix>/*`; MOSAIC lists `<prefix>/`),
  and `s3:GetObject` on that prefix's manifest/report objects. Add only the necessary
  `kms:Decrypt` permission if the export is KMS-encrypted. No Bedrock invocation, Cost Explorer,
  export creation, or S3 write permission is needed.
- Vault alternatives are a raw web-identity token, JSON with `webIdentityToken`, or JSON with
  `accessKeyId`, `secretAccessKey`, and optional `sessionToken`. Explicit keys are used directly
  for the S3 reads; MOSAIC does not use them to assume the configured role. Stored temporary
  tokens/session keys do not renew themselves; rotate them before expiry. Federation is
  preferable for schedules.
  Default discovery is bounded to five listing pages and 50 report objects; narrow the prefix
  or upload a supported extraction when those limits are exceeded.

**GCP**

- Configure query project, dataset, detailed export table (or schema-compatible restricted view),
  location, optional billing-account filter, and `gcpMaxBytesBilled`. The default job cap is
  **10,000,000,000 bytes**; the accepted configured range is 1,000,000–100,000,000,000 bytes.
- Give the querying identity **BigQuery Job User** on the query project and **BigQuery Data
  Viewer** only on the necessary table/view (with authorized-view access to the underlying data
  when appropriate). It needs table metadata/schema access plus query-result reads, not billing
  administrator or data-editor permissions. OAuth must permit `jobs.insert` (the `bigquery` or
  `cloud-platform` scope); the narrower `bigquery.readonly` OAuth scope cannot submit these jobs.
  Dataset/table read-only enforcement comes from IAM, not that unsupported job-submission scope.
- Prefer Workload Identity Federation. Two names are involved, and they aren't the same:
  - **Workload Identity Audience** (`gcpWorkloadIdentityAudience`) is Google's name for the identity
    provider you made there. It starts with `//iam.googleapis.com/projects/`. MOSAIC sends it only to Google.
  - `MOSAIC_BILLING_FEDERATION_AUDIENCE` is what MOSAIC asks Entra for a token for. List it under the
    provider's allowed audiences in Google.
- Optionally give `gcpServiceAccountEmail` for impersonation. Establish the external identity trust and the
  narrowly scoped service-account impersonation permissions yourself. Alternatives are vault
  `service_account` JSON or supported `external_account` JSON. The latter uses an embedded
  `subject_token` or the API's Entra credential; arbitrary Google ADC file/URL/executable
  `credential_source` providers are not implemented. A stored subject token expires.
- MOSAIC signs in only at `sts.googleapis.com`, `iamcredentials.googleapis.com` and
  `oauth2.googleapis.com`. It never takes an address from a stored file. If a file names another one,
  including a regional one, MOSAIC refuses the file before it sends anything. The files Google gives
  you today name the right ones. A file and its connection also have to name the same service account.
- Check access reads table/schema and performs a dry run. Acquisition uses parameterized usage
  bounds and a deterministic job ID with polling/pagination. A view must expose the nested fields
  referenced by the query (`service`, `sku`, `usage`, `location`, `resource`, `price`, `invoice`,
  and `credits`), not merely pass the minimum schema check. For a flattened extraction use the
  documented upload SQL below instead.

### GCP flattened extraction query

Run Standard SQL with timestamp parameters `usage_start` (inclusive) and `usage_end` (exclusive),
the first instants of the chosen and following UTC months. Replace only the fictional table
identifier with your configured detailed export. Preserve credits as JSON rather than joining
`UNNEST(credits)` into the outer result, which would duplicate usage/cost.

```sql
SELECT
  billing_account_id, project.id AS project_id,
  service.description AS service_description,
  sku.id AS sku_id, sku.description AS sku_description,
  usage_start_time, usage_end_time,
  usage.amount_in_pricing_units AS usage_amount_in_pricing_units,
  usage.pricing_unit AS usage_pricing_unit,
  cost, cost_type, currency,
  invoice.month AS invoice_month, location.region AS location_region,
  resource.name AS resource_name,
  price.effective_price AS price_effective_price,
  TO_JSON_STRING(credits) AS credits
FROM `example-project.billing_export.gcp_billing_export_resource_v1_EXAMPLE`
WHERE usage_start_time >= @usage_start
  AND usage_start_time < @usage_end
```

### Management credential vault

Use the isolated **API-only management credentials vault**, configured by
`MOSAIC_MANAGEMENT_KEY_VAULT_URI`, not the backend runtime-key vault. Grant the API identity secret
read/write/delete access as required by the existing management-vault setup (for example **Key
Vault Secrets Officer** on this dedicated vault); gateways must have **no access**. See
[Azure Government management setup](azure-government.md) for the existing vault separation.

The connection editor accepts write-only JSON/token material. APIs also accept
`credentialSecretUri` referencing a secret in the configured management vault. Saved connection
views expose whether a secret exists, never its value; Cosmos stores references, not credential
values. Rotation/clearing/deletion cleans up only secrets MOSAIC created and owns. Externally
supplied secret references are never deleted by these connection operations; their owner remains
responsible for rotation and retirement. Do not put
secrets in source files, screenshots, source-scope labels, URLs, or billing evidence.

Configure the vault before saving production billing credentials; a local in-memory development
store is **not durable or an acceptable production credential store**. The API identity also
needs network access to the vault
and provider endpoints. The adapters use provider HTTP/token-exchange protocols, not a general
AWS/GCP SDK credential-discovery chain.

### Schedules, late data, and recovery

- Each connection's monthly schedule is **off by default**. Enable it explicitly, choose day
  1–28, time and IANA time zone (default day 3, or 8 for Anthropic, at 04:00 UTC). The serialized field is `timeUtc`,
  but the scheduler interprets it in `timeZone`; use UTC if you want UTC execution. The target is
  the preceding calendar month in that schedule's zone. If the local scheduled time falls
  before that month has ended in UTC, the worker waits until UTC month-end before starting it.
- `MOSAIC_BILLING_REFRESH_ENABLED=true` (default) runs the worker for polling and opted-in monthly
  drafts. `MOSAIC_BILLING_REFRESH_INTERVAL_SECONDS=300` (30–86,400) controls its tick. Keep at least
  one API replica awake and set `MOSAIC_SCHEDULED_WORKERS_ALWAYS_ON=true` only when hosting
  actually guarantees it. Cosmos supplies durable state/coordination; memory resets at restart.
  `GET /api/v1/pricing/billing/scheduler` reports readiness, in-flight work, warnings and errors.
- Persisted runs/operation IDs and leases coordinate polling and monthly acquisition. A tick
  after a missed time can catch up the latest due month, not every missed historical month.
  Existing non-failed work for that connection/month suppresses another scheduled run.
  A failed acquisition is recorded; inspect it and retry/fetch explicitly rather than expecting
  unbounded automatic retries. If the worker is disabled, use **Check status** for in-flight work.
  Interactive status checks and background polls share the same per-run lease. A heartbeat
  extends ownership during provider waits without releasing the lease; losing ownership or
  cancelling the request stops retrieval before its results are published.
- Scheduled work **only creates drafts**. It never approves or activates prices. Failed, empty,
  incomplete, or expired-credential retrievals leave the approved book intact. Schedule and
  notification preferences are independent.
- A complete month is not a settled invoice. Late provider rows, credit true-ups, or corrected
  manifests require another extraction/retrieval and review. Exact duplicate uploads return the
  prior run unless forced through the API. A changed source produces a new draft and may
  supersede an earlier draft, never an approved list. `forceRerun` permits an explicit connected
  rerun; an older completed month can be selected.

### Evidence, activation, and cost effects

MOSAIC retains tenant-scoped normalized evidence in bounded chunks: source scope/month,
acquisition time, manifest/revision or content fingerprint, cost basis, currency, derivation
version, units/quantities, eligible/amortized/excluded amounts and reasons, mapping decisions,
and publication identity. Raw upload bodies are discarded after normalization, not kept as
invoice archives. Do not upload contact details or unrelated invoice data. Sources/history use
internal `mosaic://pricing/billing-runs/...` evidence references rather than fake public URLs;
only administrators can inspect account-level evidence. Portal users get cost-basis information,
not the billing dataset or credentials.

Publication prepares immutable dated price versions, then activates them with one
compare-and-swap-protected publication marker. A failed preparation must not expose half a list.
Deployment-bound approved rates outrank unrelated global seed refreshes; a broader cloud/model
rate is not a deployment override. A later source month does not retrospectively change an earlier
approved rate without a newly approved effective date.

Analytics, Dashboard spend/forecasts, chargeback, portal usage, and budgets read the same price
book. Public/manual/billing-derived/mixed provenance describes that basis; unpriced usage is
still excluded, never invented as zero. A zero denominator or missing required dimension is a
review issue, not a zero price. A supported zero-cost rate needs positive quantities and
substantiated free consumption, not a missing prepaid benefit.

Approval can raise or lower projected spend. Backdating can revise historical reports and the
current month's budget status. The existing budget worker re-evaluates and can block or unblock
cost centers at its next check; a billing connector never writes gateway access policies itself.
Export/query charges and excluded tax/credits do not become caller spend merely because the
source contains them.

## Clouds

A price is for one cloud. An ARM-managed Azure deployment's default pricing cloud comes from its
explicit resource cloud, not the cloud hosting MOSAIC. URL-only endpoints use their supported
Azure AI host family:

| Host ends in | Cloud |
| --- | --- |
| `.azure.us` or `.usgovcloudapi.net` | Azure Government |
| `.azure.com` | Azure Commercial |
| `api.anthropic.com`, the whole host | Anthropic API, whose key is `anthropic` |
| `api.openai.com`, or one of its [regional hosts](model-endpoints.md#regions) | OpenAI API, whose key is `openai` |
| Anything else | None until an administrator names one |

On the **Endpoint facts** tab, an administrator can override the cloud MOSAIC detected for an
endpoint, or name one for an endpoint whose host doesn't say. A cloud other than Azure Commercial or
Azure Government is a custom one, such as `groq` for an OpenAI-compatible provider, or a name for
another sovereign cloud. Its key is up to 40 lowercase letters, digits, and hyphens. MOSAIC ships no
prices for custom clouds, the Anthropic API or the OpenAI API, so their prices are entered like any other.

These overrides affect prices only. They never change a resource's Azure management connection,
credential authority, runtime cloud, or same-cloud publishing rules.

The same tab can override an endpoint's region, which MOSAIC otherwise reads from the endpoint.
Choosing the cloud MOSAIC detected clears the override. If another administrator saves an
endpoint's facts after you open its form, your save is refused rather than undoing theirs. Choose
**Load the latest** to see what they saved, then make your change again.

### The Anthropic API

Enter [Anthropic's standard price](https://platform.claude.com/docs/en/about-claude/pricing) for each
model, for the `anthropic` cloud and every deployment type. Or publish
[what Anthropic charged you](#anthropic-export-a-month-and-upload-it). Don't add the surcharge for US processing
yourself. While an endpoint [requires US processing](model-endpoints.md#require-us-processing), MOSAIC
multiplies its token prices by 1.1, and shows why beside the rates. A price from billing data isn't
multiplied, because it's what was charged.

Three things make the estimate differ from Anthropic's bill:
- Turning the requirement on or off re-estimates past days too, because MOSAIC doesn't store costs or
  when the setting changed.
- While it's off, a caller or the Anthropic workspace's own default can still ask for US processing.
  MOSAIC doesn't see that, so it estimates those calls without the extra 10%.
- MOSAIC doesn't price cache reads and writes separately.

### The OpenAI API

Enter [OpenAI's price](https://developers.openai.com/api/docs/pricing) for each model, for the `openai`
cloud and every deployment type.

OpenAI charges 10% more for some newer models when a region also processes the requests
([its guide](https://developers.openai.com/api/docs/guides/data-residency) says which). MOSAIC doesn't
add that for you. For an endpoint in one of those regions, enter the higher price for that endpoint's
deployment.

## How a deployment finds its price

MOSAIC prices each deployment by its facts:
- **Model, version, and publisher**, from the deployment MOSAIC observed.
- **Deployment type**, the deployment's SKU, such as `GlobalStandard`, `DataZoneStandard`,
  `Standard`, `GlobalBatch`, or `ProvisionedManaged`.
- **Capacity**, for provisioned throughput, the deployment's PTUs.
- **Cloud and region**, from its endpoint, unless an administrator overrode them.

Deployments declared on an endpoint reached with an API key have no SKU MOSAIC can read. Set their
deployment type, and the PTUs of a provisioned one, on the **Endpoint facts** tab. MOSAIC
uses the type Azure reports whenever there is one, and doesn't let an administrator override it.

A price applies to a deployment when it's for the deployment's cloud, it names the deployment's
model, one of the model's aliases, or every model of its publisher (`*`), and every other fact it
names matches. A price that leaves a fact out applies whatever that fact is. The most specific price
that applies wins:
1. a price for that one deployment;
2. then a price that names the model, before one that matches an alias, before one for every
   model;
3. then one that names the version;
4. then one that names the region;
5. then one that names the deployment type;
6. then one that names the publisher.

So when no price names the deployment's region, one without a region applies, and when none names
its version, one without a version applies. Between equally specific prices, the latest to take
effect wins. Between two with the same date, an administrator's beats a seeded one, and then the one
recorded last wins. A token price applies only to a deployment that isn't provisioned, and a PTU
rate only to one that is.

A model API's calls are priced by the deployment its publication fronts. A grant's calls are priced
by the model API it grants. An API MOSAIC adopted rather than published doesn't say which deployment
it calls, so its calls have no price. MCP servers carry no tokens and have no cost.

A [model pool](model-pools.md)'s API fronts many deployments, so MOSAIC prices each of its
calls at the member that served it. It places a call on a member by the backend the gateway logged,
or by the host and deployment that backend calls. A provisioned member's cost is shared among the
pool's callers like any other's, from the day MOSAIC first saw it behind the pool, and a member
since removed keeps its price for the days it served. A call MOSAIC can't place on a member has no
price, and the chargeback bills it to **Unknown model**. Calls an MCP server's application makes
through a pool for the people who called the server are priced the same way.

## Why a deployment has no price

The **Unpriced deployments** tab lists every deployment MOSAIC knows that has no price today, every
adopted model API with calls in the last 30 days, and every model pool with calls in that time that
MOSAIC couldn't place on a member, busiest first. Each row says why:

| Reason | What to do |
| --- | --- |
| Cloud unknown | Name the endpoint's cloud on the **Endpoint facts** tab |
| Deployment type unknown | Set the declared deployment's type on the **Endpoint facts** tab, or add a price for every type |
| PTUs unknown | Set the provisioned deployment's PTUs, or enter a monthly amount for it |
| No price listed | Add a price for the model in its cloud, from a source you trust |
| Price not yet in effect | Wait for the price's date, or add one that takes effect sooner |
| Not yet deployed | Nothing. A provisioned deployment costs nothing before it existed |
| Deployment unknown | Publish the model through MOSAIC, so it knows the deployment, or accept that the adopted API's calls are unpriced. For a model pool, check that the gateway's logs name the backend each call reached |

## Adding and correcting prices

On the **Pricing** page, **Add price** enters a new price, and **Override** on a price enters a new
version of it. Each needs:
- the cloud, the model, and optionally the publisher, version, deployment type, and regions;
- either prices per million input, cached input, and output tokens, a rate per PTU an hour, or,
  for one provisioned deployment, an amount each month;
- the day it takes effect;
- a source URL, such as a contract or a price page;
- a note saying why, for whoever reads the history.

Prices are never edited or deleted. Each one is a new version, recorded with who entered it and
when, and audited as `pricing.priceRecorded`. **History** on a price shows every version:
- **In effect:** the version that prices today.
- **Scheduled:** a version that takes effect later.
- **Superseded:** a version a later one replaced, or a seeded price a newer seed replaced, which
  shows the day it ended.
- **Corrected:** a version a later one with the same date replaced.

A new version prices only the days from its date. Days before it keep the price they had, so
recording a new price never changes the cost already reported. To correct a mistake, enter a version
with the same date as the wrong one. It beats a seeded price with that date, even after a later
release ships the seed again, and the latest of several corrections wins. Every report shows the
corrected cost the next time it's read. To change the price of days already reported, backdate the
version to the first wrong day.

A version with a later date can replace an equally scoped manual override. When Azure changes a list
price, the next release's seed brings the new price from the day it changed, and it replaces an
override that took effect before then. After upgrading, check **History** on the prices you've
overridden, and enter your price again from the new date if it should still apply. An approved
deployment-bound billing rate is more specific than the global seed and is not displaced by it.

That release-seed behavior describes installations without a runtime public catalog. After first
activation, the tenant's baseline and public timeline are pinned. A public refresh cannot displace
the manual or committed billing rate that wins under the existing baseline matching rules;
explicit manual/billing changes still use their existing approval and correction paths.

## Provisioned throughput

A provisioned deployment costs its capacity whether or not anyone calls it:
- **By the hour:** its PTUs times the PTU hourly rate, for every hour of the month. The seeded rates
  are Azure's hourly list prices.
- **By the month:** an amount you enter for that one deployment, such as a reservation's monthly
  cost. Choose the deployment and **Monthly amount** when adding the price. It's spread evenly over
  the days of each month.

A model on a [self-hosted vLLM or NVIDIA NIM server](self-hosted-models.md) is priced the same way, and
only by the month: enter what its GPU servers cost. It has no public price, no PTUs and no hourly rate. If
one server runs several models, split its cost between them.

MOSAIC charges a deployment from the day Azure created it. When it can't read that, it charges from
the day it first saw a governed API that fronts the deployment.

Each month's cost is shared among the deployment's callers by their share of its tokens that month,
whichever day they called, counted across every gateway. Filtering Analytics to one gateway doesn't
inflate anyone's share. A month's total can trail its days when a rollup cycle fails part way, so
MOSAIC also adds up the days, for every month it still keeps them, and uses the larger figure. A
month nobody called the deployment, its cost is idle: Analytics adds it to totals, and the
chargeback export charges it to **Reserved capacity with no calls**.

The **Deployments** table on the **Cost** tab shows each provisioned deployment's monthly cost,
idle cost, and utilization: its tokens against what its PTUs could serve in the range, by Microsoft
Learn's figures for the model. Output tokens count several times over, as those figures say.
Utilization is blank for a model Learn has no figures for.

## Reading cost

- **Analytics > Cost** shows the total and trend for the chosen range, cost by model, deployment,
  caller, and API, and this month's spend and forecast. **Cost by consumer** ranks the people and
  applications that called, so a security group's calls count once, under its members. The other
  tabs add a cost column where usage has one. A call whose LLM log named no model counts under the
  model MOSAIC knows its deployment serves, so cost by model adds up to the same total as cost by
  API.
- **Spend this month** is the calendar month so far, in UTC. The **Month-end forecast**, marked
  **Projected**, is pay-as-you-go spend so far, times the days in the month, divided by the days
  MOSAIC has figures for, to the hour, plus each provisioned deployment's whole month, from the
  day it was deployed. It appears once MOSAIC has a day of figures. The Dashboard shows both.
- **Monthly totals:** a range reaching past daily retention reads whole months. If a price changed
  in such a month, the month is priced as if its calls were spread evenly across it, and the
  report says so.
- **The portal** shows each person the cost of their own calls, per grant and in total, and how many
  of their resources have no price. A grant only some of whose calls have a price shows the priced
  part, says why the rest has none, and counts among the resources the total leaves out. Model
  calls an MCP server's application made for them are listed apart, priced the same way and named
  with the cost center of the application's grant, which paid for them. Their totals leave them
  out. A model in a model pool is named by its display name, never by its pool.

## Chargeback

On the **Cost** tab, choose **Chargeback by month** under **Export**, then **Export CSV**. The file
has one row per month, party, model, deployment, and endpoint, with requests, prompt, completion,
and total tokens, cost, and whether the row was priced fully, partly, or not at all. A note says
why a row isn't fully priced. The last column, **May be missing calls**, is `true` when a self-hosted
gateway served some of the row's calls, so its figures are
[a minimum](usage-analytics.md#at-least). **Cost by deployment** exports the Cost tab's deployments
table.

A grant's calls are charged to its subject: the person, application, or security group it was
granted to, with its Entra object ID. The **Cost center** and **Cost center name** columns after
**Object ID** name the [cost center](cost-centers.md) the grant charges, so the same subject has a
row for each of its cost centers. Calls MOSAIC couldn't attribute are charged to
**Unattributed calls**, and idle reserved capacity to **Reserved capacity with no calls**. Neither
belongs to a grant, so their cost center is empty, and no cost center's spend includes them. Rows
are split by calendar month, and the first and last month are cut to the chosen range. Filtering
the Cost tab by cost center exports only that cost center's rows.

Each [tag set by hand](tags.md) has a column after **Cost center name**, such as **Tag: Program**, with
the value of the grant's cost center or of what it grants. For cost by a tag read from the caller's
token, export **Tag values by cost center** from **Analytics > Tags**.

**On behalf of** and **On behalf of object ID**, after those columns, split out the model
calls an MCP server's application made for the people who called that MCP server
([MCP servers that call models](mcp-servers-that-call-models.md)):
- Each person gets a row of their own, with their calls, tokens and cost. The row is still charged
  to the application, under its grant's cost center, because the application's grant paid for the
  calls. The person is a reporting dimension only. On a model pool's grant, each person gets a row
  for each member that served their calls.
- The rest of the application's calls, its own use and any MOSAIC couldn't attribute to anyone,
  stay one row with both columns empty. A row that isn't an application's grant's leaves them
  empty too.
- The split rows add up exactly to the row they replace: the same requests and tokens, and the
  same cost to the ten-thousandth of a dollar. The row's rounded cost is shared in proportion to
  what each part's calls cost, and what rounding leaves over goes to the largest remainders, so a
  person's row can differ from their figure in Analytics by a ten-thousandth of a dollar.

## Public catalog maintenance without redeployment

This is separate from **Billing data**. It maintains public reference definitions and USD prices;
it does not acquire invoices, change an endpoint's cloud/region/provider, deploy a model, or
publish an end-user offering. The existing pricer supplies administrator analytics, forecasts,
portal usage, cost-center reports, exports and budgets.

### Update prices

**Pricing > Public catalog** shows the prices in use, whether there are new ones, how many
deployments have a price, and where the prices come from. **Update prices** takes three steps, and
nothing changes until the last one is saved.

1. **Where from.**
   - **From MOSAIC** looks for [a newer signed version](#check-for-new-prices) of the package MOSAIC
     publishes. Turn on online checks on the page first.
   - **From a file** imports a [price file](#json-package-and-bounds), signed by MOSAIC or written by
     you. It isn't for bills, and it takes no web address.
   - **Straight from Azure** reads the Retail Prices API now, for the models MOSAIC knows. It needs no
     Azure credential, and covers Azure Commercial only.
2. **What changes.** Compare each price with the one in use now: its model, type, regions and units.
   The page also counts your own prices that stay, and the deployments that would still have none.
   **Technical details** lists the sources, the evidence in the file, and what each model reads. The
   dates in a file you import are its author's claims. MOSAIC doesn't check them.
3. **Start date.** Choose the UTC day the prices start, write a note, confirm that you checked them,
   and select **Use these prices**. Today is the default, and today's costs can change. A later date
   keeps your current prices until then. No price starts before the date its source gives it.

A failed or incomplete read never replaces the prices in use. A model whose public price is missing
keeps the price it had, with its old source, or stays at **No price**. A definition that only shows
where a model is available sets no price.

Backdating is a separate acknowledged correction: it can revise earlier reports and current
budget status. Superseded retained price windows are shortened for the corrected scopes without
extending existing expiry bounds. Existing billing publication markers remain the authority for exact prepared
billing-version IDs; a public catalog is never a billing approval. No public refresh implicitly
replaces a negotiated/manual or applicable approved billing rate, and no Government gap receives
a Commercial price. A source-read date alone is not proof of complete or current provider coverage.

An immutable manifest identifies hashed 256 KiB chunks. Activation atomically commits the
tenant head, versioned draft, activation and audit outbox event. Other API replicas read the head
on their next book snapshot; no restart, rebuild or package-file replacement is required.
`pricing.catalogAcquired`, `pricing.catalogAcquisitionFailed`, `pricing.catalogActivated` and
`pricing.catalogRecovered` record source/method fingerprints, actor, date and revision context. For an
import, `signedByMosaic` says whether MOSAIC had signed the file.
`pricing.catalogOnlineChecksChanged`, `pricing.catalogUpdateCheckStarted` and
`pricing.catalogUpdateChecked` record who turned online checks on or off, who ran one, and what it found.
Historical public versions and source receipts remain available in the retained snapshots.

### JSON package and bounds

**Update prices > From a file > Write your own file** downloads a fictional example and the current JSON schema from
`GET /api/v1/pricing/catalog/template`. Replace the fictional assertions with evidence you have
reviewed; never upload credentials, signed URLs, personal invoice data or unrelated account data.

| Field | Meaning |
| --- | --- |
| `format`, `schemaVersion` | `mosaicPublicCatalog`, `1`; unknown fields/versions are refused. |
| `catalog` | Explicit Commercial/Government model, publisher, aliases, version, deployment type, region scope, token/PTU kind and exact meter names. A definition without meters needs an `availabilitySource`, which is not numeric price evidence. |
| `priceList` | Existing `PriceSeed` v1 shape: USD, source IDs/URLs/read dates, effective-dated per-million-token or PTU-hour prices. Empty prices allow a mappings-only update. |
| `evidence` | Source ID, explicit pricing cloud, referenced price IDs and a bounded source excerpt. Every new Government price requires Government numeric evidence. Existing legacy Government seed entries are not revalidated as new imports. |

Input is **15 MiB uncompressed UTF-8 JSON**, at most **2,000 definitions**, **20,000 prices** and
**256 sources**. No archives, scripts, FX, unknown units, mixed token/PTU rates, non-finite amounts,
missing required output dimension, ambiguous scope, credential-bearing URL or future claimed
source-read date is accepted. Rates use the existing 100,000 USD per stated token/PTU-unit bound.
Rate fields require literal JSON numbers, not booleans, numeric strings, arrays or objects.
Missing is distinct from a substantiated numeric zero, which remains valid. PTU sizing/throughput
changes need a separately reviewed application change; this workflow activates numeric rates,
not new telemetry.

Commercial fetches are bounded to **16 product queries**, **100 pages / 100,000 rows**,
**50 MiB response data**, and a **120-second total budget**. Requests time out after 10 seconds;
at most two transient retries fit within that budget. Unsafe continuation URLs, loops, malformed
or unfinished pages, conflicting meters, unsupported units, and incomplete required input/output
regional pairs fail closed. Fully absent public rates are visible gaps, not guessed candidates.

All catalog routes require `Admin`. In addition to status/template, the API provides:

| Route under `/api/v1/pricing/catalog` | Effect |
| --- | --- |
| `PUT /updates` | Turn online checks on or off. |
| `POST /updates/checks` | Look for a newer signed package once, at most once a minute, and stage it. Never activation. |
| `POST /imports?baseRevision=...` | Bounded JSON body, signed or not; creates a validated or explicitly failed attempt, never activation. |
| `POST /refreshes` | Explicit Commercial acquisition; `baseRevision` and an optional validated `draftId` select mapping context. No Government numeric fetch is implied. |
| `GET /drafts/{id}` | Saved status, version, source trust, evidence and mappings; reconcile an uncertain activation here. |
| `POST /drafts/{id}/preview` | Recompute against the reviewed date, catalog, explicit prices and deployment facts; return a digest. |
| `POST /drafts/{id}/activate` | Require exact draft/base versions, digest, date, note and acknowledgements. |
| `POST /recoveries` | Create a reviewable recovery draft from a prior committed revision. |

Status/preview pages default to 100 and cap at 500 rows; totals cover the complete validated
dataset. Changed meter names retain prior mappings for late billing normalization through the
tenant's pinned book; saved billing runs are never silently rederived.

### The published package

MOSAIC publishes its own package, so you don't have to write one. Each change gets the next version
number, and a maintainer approves it before it's signed. You can get it two ways:

- **Signed,** through [an online check](#check-for-new-prices), or as a file from the
  [`price-catalog` branch](https://github.com/microsoft/mosaic-apim/tree/price-catalog).
- **Not signed,** as [`catalog/public-catalog.json`](../catalog/public-catalog.json). `development`
  has the newest prices, before they are released. MOSAIC marks this file as not signed.

It holds every reviewed definition and today's Azure Commercial prices. It leaves out:

- **Azure Government prices.** An import needs Government price evidence, and the Retail Prices API
  isn't that. The Government rates your installation already has stay as they are.
- **Prices that have ended.** Your installation keeps its own history.
- **PTU sizing**, which changes only with the application.

### Check for new prices

Online checks are off until an administrator turns on **Check for new prices online**. After that,
MOSAIC looks only when someone selects **Check now** or **Check for new prices**. There is no schedule.

A check reads `raw.githubusercontent.com` over HTTPS, at the address the page shows, and sends nothing
about your installation. If your network limits outbound traffic, allow that host. MOSAIC accepts
only a package that its maintainers signed with a key this version trusts. A new version waits for
review like any other import.

| The page says | What it means |
| --- | --- |
| **Version 2 is ready to review** | Select **Review**. Your prices haven't changed. |
| **You have the latest prices** | The published version is the one you use, or none has been published. |
| **Version 3 needs a newer MOSAIC** | Your prices keep working. Upgrade MOSAIC to get the new ones. |
| **The last check didn't work** | MOSAIC couldn't reach the address, or refused what it got. The page says which. Your prices haven't changed. |
| **This version of MOSAIC can't check online yet** | It ships without a signing key. Import a file instead. |

**Without internet access,** download the newest `mosaic-prices-*.json` file from the `price-catalog`
branch on another computer, and import it with **From a file**. MOSAIC checks its signature the same
way. It never accepts a signed file that was changed, and it marks a file with no signature as **Not
signed by MOSAIC**.

A signature proves who published the prices and that they arrived unchanged. It doesn't prove that
they're right for you, so review them. [Signed price updates](adr/0046-signed-price-updates.md)
explains what signing protects against, and what it doesn't.

### Conflicts, recovery and rollout

- **Invalid source/prepare/commit:** the last usable head, rates and history stay unchanged.
  Correct the source or retry explicitly. A 15 MiB overflow is HTTP 413; schema/dimension errors
  are 422. There is no truncated-success fallback.
- **Stale review (409):** load and review the current preview. If another catalog changed the
  base revision, choose **Update prices** again to compare with the prices in use now. Do not retry
  an old digest or quietly replace another administrator's catalog.
- **MOSAIC didn't confirm the change:** choose **Check now** in the message. An identical reviewed
  activation is idempotent; changed dates/content/acknowledgements are not the same operation.
  The UI locks the uncertain approval and never automatically resubmits it.
- **Wrong but readable activated rates:** open **History** and select **Use again** beside earlier
  prices. Review the new date and effects; restoring does not erase the intervening timeline.
  A historical correction still needs its separate acknowledgement.
- **Unreadable/corrupt committed snapshot:** pricing fails explicitly rather than substitute the
  package or return successful-looking stale costs. Retry the exact immutable content; if it is
  lost, use the operator's consistent backup/restore procedure, preserving manifests, chunks,
  head, activations and audit relationships. Do not hand-edit a head to hide missing history.

Use the existing [durable-state compatibility and quiescence protocol](upgrades.md#check-durable-state-compatibility-and-backup-prerequisites).
**First runtime-catalog activation is the compatibility boundary:** all API readers must support
the head before that activation. An old binary can ignore the new entity types yet still price
incorrectly from its bundled seed; additive deserialization is not mixed-reader or downgrade
safety. No new migration, deployment, backup service, role or permission is provisioned here.

## Refreshing the packaged seed

<a id="weekly-refresh"></a>

### Every week

Azure's public prices are read every Monday and proposed as one pull request. After it merges, you
can use the package without upgrading MOSAIC: import it, or
[check for the signed version](#check-for-new-prices) once it's released.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/diagrams/workflow-price-refresh-dark.png">
  <img src="images/diagrams/workflow-price-refresh.png" width="100%" alt="Refresh public prices in seven steps. In the MOSAIC repository, every Monday and on demand: 1 read the prices from the Azure Retail Prices API with no sign-in, 2 rebuild and validate the prices, the package and the list of unread meters, 3 propose one pull request, only when something changed, 4 a maintainer reviews and merges it; new models need their own definition. In your installation, when an administrator chooses and without an upgrade: 5 import public-catalog.json, which changes nothing yet, 6 review rates, coverage and gaps, with your own prices kept, 7 activate from a date you choose.">
</picture>

The [Price catalog refresh](../.github/workflows/price-catalog.yml) workflow runs on Mondays and on
demand. It reads the Retail Prices API once, then writes four files:

| File | What it holds |
| --- | --- |
| `apps/api/src/mosaic_api/data/model_prices.json` | The prices the next release ships, with the history of the ones they replaced |
| `catalog/public-catalog.json` | [The published package](#the-published-package), which **Update prices** accepts as a file |
| `apps/api/src/mosaic_api/data/price_release.json` | The package's version number and hash. The number goes up when the package changes. |
| `catalog/azure-unread-meters.json` | Every meter the API lists that no definition reads |

- **It proposes, and never decides.** The pull request shows each rate that moved, before and after.
  A maintainer [reviews and merges it](walkthroughs/review-price-refresh.md).
- **It never adds a model.** A meter that no definition reads is listed as new the first time it
  appears. It stays unpriced until someone adds a reviewed definition to `data/model_catalog.json`.
- **A quiet week changes nothing.** When no price or meter changed, there's no pull request, and
  the read dates in the files stay as they were. The run's summary says so. If an earlier proposal is
  still open, the run closes it, because Azure no longer lists what it proposed. It leaves one that
  holds someone else's commits open, and fails so that a maintainer sees it.
- **A doubtful read writes nothing.** Throttled and failed requests are tried up to six times,
  waiting as long as the API asks, up to two minutes. The run fails if a page is incomplete, if a
  product the definitions read is missing, or if more than a quarter of today's prices are no
  longer listed. If that last one is right, run it on demand with **Accept a read that no longer
  lists more than a quarter of today's prices**.
- **Pages a person read keep the day they were read.** No script reads the two Microsoft Learn
  pages behind PTU sizing and billing. Their dates are in `DOCUMENT_SOURCES` in
  `scripts/price_seed.py`. Change one only after rereading its page.

### By hand

Run this from the repository root with the workspace's virtual environment:

```powershell
python -m scripts.price_refresh        # everything the workflow writes, without the pull request
python -m scripts.price_seed --check   # what would change in the packaged prices; writes nothing
python -m scripts.public_catalog       # rebuild the package from the reviewed files; no download
```

A read takes a few minutes, because the API throttles. `--cache <folder>` keeps the results so a
second run doesn't fetch them again, and `--date` records another day as the day the prices were
read.

**After changing `model_catalog.json` or `model_prices.json`, run `python -m scripts.public_catalog`**
and commit the package and `price_release.json` with it. A test fails if they disagree. When the new
version reaches `main`, a maintainer
[approves its publication](development.md#publish-signed-prices).

### How history is kept

The API lists only today's prices, so a refresh keeps each price it replaces. The old price gets an
`effectiveUntil`, the day before its replacement takes effect, and cites its source as it was read
before. So the days it priced keep their price. A price for every region can change region by
region, so each region keeps the old price until the day the API dates its own change. A price
the API no longer lists is kept without an end. If the API dates a replacement before the day the
old price was last read, the refresh follows the API, which is the record, and reports a warning.

### Adding a model

The definitions in `data/model_catalog.json` say exactly which meters make up each price; their
schema is `data/model_catalog.schema.json`. Runtime imports don't edit either file. To add a model:

1. Find its meter names in `catalog/azure-unread-meters.json`.
2. Confirm what each meter covers against the Azure pricing page. A model with separate
   long-context or cache-write meters doesn't fit one input, cached-input and output rate yet.
3. Add a definition for each deployment type, then run `python -m scripts.price_refresh`.
4. Review the diff and run the API's tests, which check that every price cites a source the seed
   lists and that the file matches its schema.

## Limits

- Costs use the applicable approved/manual/public rate, not full invoice reconciliation. No
  administrator percentage or fixed-dollar markup policy is implemented; billing-derived pricing
  does not complete the additional markup requirements in issue #165.
- No FX, tax allocation, arbitrary commitment allocation, invoice payment, or new AWS/GCP public
  seed is included. Models without a supported imported/manual/fallback rate remain **No price**.
- Connected retrieval is implemented and tested with synthetic provider responses; those tests
  and the fictional screenshots do not prove live customer-account connectivity.
- Cached prompt tokens are priced at the full input rate.
- MOSAIC prices tokens, not images, audio, or fine-tuning, and only for deployments it knows. Calls
  through an adopted API have no price.
- Ranges by the hour show no cost.
- Packaged prices are only as current as the release. The repository refreshes them weekly, but an
  installation gets them only from an upgrade or an import that an administrator activates. Runtime
  catalog sources retain their own read dates and trust labels.
