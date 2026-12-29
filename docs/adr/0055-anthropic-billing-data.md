# ADR 0055: Anthropic's usage and cost figures as billing data

**Status:** Accepted. The upload is built and tested offline, against a stand-in written from Anthropic's
documentation. So is the comparison with MOSAIC's own figures, with invented months. No figures have been read from
Anthropic. Federation isn't built.

**Extends:** [ADR 0031](0031-billing-derived-pricing.md), whose import, review and publication it uses
unchanged. **Changes:** [ADR 0039](0039-anthropic-api.md), which left these figures out.

## Context

MOSAIC ships no prices for the Anthropic API, so administrators enter them. Anthropic can report what it
really charged, by workspace, model and kind of token.

On classic gateway tiers, such as Developer, it's the only cost there is. API Management counts tokens for
Anthropic's Messages format only on v2 tiers, so on the others MOSAIC has calls to Claude and no cost for them.
There, the review of an import shows what the workspace cost in the month, and nothing finer.

The hard part is the credential. For a Claude Console organization, whatever can read these figures can also
manage the whole organization: its members, workspaces and API keys. A token for it can also manage service
accounts and sign-in rules, so whoever took one could set up access that outlasts it. Anthropic documents no
read-only credential for one. AWS and Google billing credentials can be limited to one bucket or table. This one can't
be limited at all.

## Decision

**An upload first, and MOSAIC holds nothing.** An administrator of the Anthropic organization runs
`scripts/export_anthropic_billing.py` on their own computer, with their own sign-in, and uploads the file it
writes. If MOSAIC is broken into, nothing at Anthropic is exposed.

**Federation next, for customers who want it unattended.** MOSAIC's API would trade its own Azure identity for a
short-lived administrator token, under a rule that a person makes in the Claude Console. It's off until an
administrator sets it up, and the form says plainly what that token can do. That's a warning and not a refusal,
as for other choices about a customer's own boundary.

**No stored administrator key.** It would have about the same power as the federated token, last longer, and work from
anywhere. Nothing needs it that federation can't do.

**The newer API only.** The Usage and Cost Analytics API is in beta. It reports the charged and the list price,
the cost of each kind of token, and the real service tier. The older usage and cost reports still work, but
Anthropic calls them legacy. MOSAIC has no code for them.

**Only two requests are possible.** The code builds one for tokens and one for cost, sends them only to
`api.anthropic.com`, and follows no redirect. It never groups by who made a call, because that returns people's
names and email addresses.

**A missing figure is never zero spend.** No file is written when:

- Anthropic has no figures for the month yet, in either report;
- its figures stop before the month ends;
- nothing matched. Anthropic answers an unknown workspace ID the same way;
- its tokens and its costs come from different refreshes of its figures. Both are read again up to three times. A
  corrected cost beside an older count of tokens would give a wrong rate;
- an answer isn't in the form the documentation describes.

**One price for each model, from the calls MOSAIC's figures describe.** MOSAIC's price list has one price for each
model, so a rate comes only from standard-tier, standard-speed tokens with a cost, in prompts up to 200,000 tokens.
Everything else is kept as evidence, with its reason, and never moves a rate:

| Left out | Why |
| --- | --- |
| Priority Tier | Its tokens cost nothing in the report, because a commitment covers them. The fee isn't there |
| Batch, flex and any other tier | They have prices of their own |
| Fast mode | It has a price of its own |
| Prompts over 200,000 tokens | Anthropic reports them apart. For most models they cost the same, so leaving them out changes nothing |
| Web search, code execution, agent sessions | They aren't priced by token |
| Tokens without a cost, or a cost without tokens | Neither is a price |

US-only processing keeps a rate of its own, beside the global one, because an endpoint can require it.

**A missing speed, prompt length or region doesn't leave tokens out.** Anthropic's reference says a value is missing
where a row has none for it, and models before Claude 4.6 have no region at all. So nothing suggests another price, and
leaving those tokens out could leave a model without any rate. The script says how much they cost. Tokens without a
service tier are left out, because the tier alone can halve a price.

**The workspace is evidence, not a match.** It doesn't prove which endpoint made the calls, so nothing is bound until
an administrator chooses the deployment.

**A file says which pricing cloud it's for, and the review warns when another was chosen.** The import form starts on
another cloud, and MOSAIC used to ignore what the file said. The warning is for every template file. It doesn't refuse
one, because an administrator may mean it, and because files that import today should still import.

**The review compares the month with MOSAIC's own figures, and only explains.** For each model it says whether the
tokens and the cost agree, and what a difference shows.

- It's worked out from the evidence and the usage rollups each time a run is read. Nothing is stored, and nothing reads it
  to set a price, a report or a budget. An administrator alone reads a run, so nobody else gets these figures.
- It never fails an import, a save or a read. If it can't be worked out, the answer says so, and the log says why.
- It's only for a file imported for Anthropic's pricing cloud. That choice says whose figures these are, unless the file's
  own rows name another provider. The import then adds a warning to the review, and there's no comparison. The warning is
  how a stored run says so: an earlier version of MOSAIC reads any warning, and refuses a run with a field it doesn't
  know, so its Billing data page would stop loading after a rollback.
- MOSAIC's counts and cost are the ones a cost report shows for the whole month, at the month's own prices: the same
  record, chosen by the same rule, and the same function. The report reads the month's record, or its days if a price
  changes in it and they're all kept.
- A rollup that failed part way can leave the month's record behind its days. Then the review shows the report's figure,
  says it's too low, and draws no conclusion. Using the fuller days instead would show a second cost for one month.
- "Served" is the calls that succeeded. A served call without a token count isn't a gap by itself, because Claude's own
  token counting is a served call that uses none. An endpoint that served calls on a gateway and counted no token at all
  is a gap, told apart for each self-hosted gateway. So are the calls whose end a self-hosted gateway never reported,
  which aren't counted as served. If MOSAIC's count is then lower than Anthropic's, the review draws no conclusion.
- A model pool can answer calls that MOSAIC can't place on one of its members. They're in the pool's figures and in no
  endpoint's, so the review draws no conclusion for a model in that pool. A call the pool may have refused isn't one.
- What cached tokens, US processing and other prices explain is limited to what they can. Cached tokens and those at
  another price explain their own charge. US processing explains up to 10% of MOSAIC's price for the tokens it was used
  for. What's left is a price that differs, and the review says how much.
- A charge for tokens that Anthropic gives no count of is kept apart. Its count is then only the least it can be, so the
  review concludes nothing except that Anthropic has more, when it does. The other way round, tokens without a charge are
  still counted, and the cost isn't compared. That's also so for a long prompt or fast mode: its other price explains
  nothing when there's no charge. Priority Tier is the exception, because a commitment pays for it.
- It reads the endpoints the review maps a model to. A new import maps none, because the workspace proves no endpoint. Until
  one is mapped, it reads every Anthropic endpoint that serves the model. An endpoint's provider decides that and not its
  pricing cloud, which an administrator can change, because the provider is who sends the bill. A mapping that an
  administrator confirmed is kept also when it finds no endpoint, because publishing that rate would price none. The
  review then says that the mapping finds none, and not that MOSAIC has none.
- Tokens that can't become a rate are still compared, because MOSAIC's count includes those calls. Batches aren't,
  because a published model offers only messages and token counting.
- A month MOSAIC holds nothing for is said to be unmeasured, never to have no usage.
- Calls to an Anthropic endpoint that no line includes are named under the list, because a line for each of Anthropic's
  models would never mention them.

## Alternatives considered

- **Add Anthropic as a billing source of its own.** The template already has every column these figures need, so it
  would add a stored value and a page change for nothing.
- **Blend every tier into one rate.** It would match the bill better in total, and be wrong for every call.
- **Split a workspace's cost across callers by their number of calls.** One long prompt can cost more than a thousand
  short ones.
- **Show Anthropic's spend in Analytics.** It would be the first cost MOSAIC stores, and it can't be split by caller.
  That needs a decision of its own.

## Consequences

- A rate is what was charged that month, so it follows discounts, and includes the 10% for US processing. MOSAIC never
  added that to a price from billing data, but the pricing page and the cost report said it did. They no longer do.
- A caller, grant or cost center can't be told apart in these figures. On a classic tier, Claude's calls still have no
  cost of their own, even once a rate is published.
- An import changes nothing. Only **Publish rates** does, and then the next budget check can block or unblock a cost
  center, as for the other clouds.
- Claude Haiku 5.5 costs more for prompts over 100,000 tokens, and the report doesn't show that limit. Its rate is an
  average over both.
- Anthropic can correct a month's figures. Its API reference says until about seven days after the month ends, and its
  guide names no day from which they're final. The script says so when it's run within those seven days.
- The administrator needs Python and a copy of this repository.

## Not known until it runs against a real organization

- Whether the model names in the report match the ones an endpoint declares. MOSAIC refuses to bind a rate to a
  deployment that serves another name.
- Whether the speed, prompt length or tier is ever missing for ordinary calls, and what that means.
- Whether the two reports say the same refresh time when they're read together. If they never do, no month can be
  exported.
- How close the charged amount is to the invoice. Credits and tax aren't in it.
- Which prompt count a v2 gateway gives for a call that used Claude's cache. The comparison accepts either one.
- Whether 2% is the right margin for calling two figures the same. No real month has been compared.

## Sources

Read on 28 December 2026:
[Usage and Cost Analytics API](https://platform.claude.com/docs/en/manage-claude/usage-cost-analytics-api),
its [usage](https://platform.claude.com/docs/en/api/beta/organization/analytics/usage/list) and
[cost](https://platform.claude.com/docs/en/api/beta/organization/analytics/cost/list) references,
[administrator keys and tokens](https://platform.claude.com/docs/en/manage-claude/admin-api-keys),
[the CLI's sign-in](https://platform.claude.com/docs/en/cli-sdks-libraries/cli/authentication) and
[pricing](https://platform.claude.com/docs/en/about-claude/pricing).
