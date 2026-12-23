# Tags

This guide is for administrators who want to split AI usage and cost by something MOSAIC doesn't already
know, such as department, project or program. [ADR 0048](adr/0048-tags-from-token-claims.md) records the
design.

A tag is a label on a call. It never decides who gets in, who pays or what limit applies.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/diagrams/tags-from-token-claims-dark.png">
  <img src="images/diagrams/tags-from-token-claims.png" width="100%" alt="How tags work: 1 a caller's token says their department is Human Resources (EMEA); 2 API Management settles access, cost center and limits first; 3 it then reads only the claims an administrator listed and cleans each value; 4 the call's trace records department as human-resources-emea; 5 the rollup job totals calls by tag value; 6 Analytics shows calls, tokens and cost by tag, and adds the tags an administrator set by hand, which the gateway never sees.">
</picture>

## Two kinds of tag

| | Static | From the sign-in token |
| --- | --- | --- |
| Where its value comes from | You set it, on each cost center, model or MCP server | One claim of the caller's Microsoft Entra token |
| Example | `program` is `apollo` for Customer Insights | `department` is whatever the caller's `department` claim says |
| When it starts | At once, for past calls too | When you next apply each model, pool and MCP server it reaches |
| When you change it | Past figures move with it | Past calls keep the value they recorded |

> [!IMPORTANT]
> A [self-hosted gateway](self-hosted-gateways.md) reports tokens for each grant, not for each call. So a
> tag from the token splits its calls, but its **tokens and cost show as Not recorded**. Use a tag you set
> by hand to split its cost.

Calls made with a key carry no token, so a tag from the token records its fallback for them. A model or
MCP server that accepts only keys, such as one on an Azure Government gateway, records none.

A model in a pool is tagged on its own, even when another pool offers the same one. MCP calls have no
tokens or cost of their own, so a tag on an MCP server splits its calls only. A server or model you
imported can have static tags, but none from the token, because MOSAIC doesn't write its gateway policy.

## Add a tag

You need the administrator role.

1. Open **Cost centers > Tags** and choose **Add a tag**.
2. Name it, and choose where its value comes from. Two tags can't share a name, even in a different case,
   because reports, filters and exported columns show only the name.
   - **The caller's sign-in token:** enter the claim's exact name. Choose **Every call**, or the cost
     centers, models and MCP servers to record it for. Use **Try a value** to see what a value from your
     tokens would be recorded as.
   - **I set it:** choose each place and give it a value.
3. Choose **Add tag**. A static tag is ready at once.
4. For a tag from the token, the page lists the gateway policies that still use the old tags. Open each,
   choose **Review changes**, check the tag under **Telemetry**, and apply. If you listed allowed values,
   the review also shows what each claim value is recorded as.

Saving or applying a tag never changes anyone's access, and no grant shows as pending because of one.
Turn off **Record tags on calls** to stop every tag from the token, then apply the policies the page
lists. Your tags are kept, and those you set by hand stay in reports.

**Try a tag from the token on a non-production gateway first.** No real gateway has run one yet. As with
any Apply, calls are refused while it runs. If the gateway refuses the new policy:

| Published item | After the refused Apply | How we know |
| --- | --- | --- |
| Model or pool on a gateway Azure runs | Goes back to the policy it had, and calls resume | Tested on a simulated gateway |
| MCP server | Refuses calls until an Apply succeeds | Tested on a simulated gateway |
| Anything on a self-hosted gateway | Refuses calls until an Apply succeeds | Read from the code, not tested |

To get calls going again, turn **Record tags on calls** off, then review and apply the item from its own page.
In the tested cases, that brought back the earlier policy.

## See usage by tag

**Analytics > Tags** shows calls, tokens and cost for each value of one tag, with the cost centers each
was charged to. **Show only this** filters the other tabs to one value, and so does **Tag** under
**Filters**. Export the table, or the same split by cost center, as CSV. The chargeback export on the Cost
tab has a column for each tag you set by hand.

| Row | What it holds |
| --- | --- |
| The fallback, such as `unknown` | Calls with a key, or whose token didn't have one value for the claim |
| `other` | Values the tag doesn't list, or beyond the 200 most used in a day |
| **Not recorded** | Calls from before the tag was applied, somewhere it isn't used, or whose claim the gateway couldn't read, and the tokens and cost of a self-hosted gateway's calls |
| **Not set** | For a tag you set, calls where neither the cost center nor what was called has a value |

If a cost center and what was called both have a value for the same tag, the cost center's counts,
because it pays. Calls MOSAIC couldn't link to a grant carry no tag. Members of a security group aren't
named when you filter by a tag from the token, because MOSAIC never keeps a value beside a person. Peak
minutes show as unknown under that filter, because MOSAIC keeps them for a grant or deployment, not for a
value.

The exports say when each row's last call was. For **Not recorded** it's blank when MOSAIC can't tell. It
counts a grant's calls by the day, or by the month for older ones, and if some of them had a value, it
doesn't know when the last one without a value was.

## Choose a claim

MOSAIC reads only the claims you name. Each must be in the **access token** the caller sends to the
gateway, not just in their ID token or profile.

- `azp`, the calling application's ID, is in every token.
- Department, project and cost code aren't. Add them to MOSAIC's runtime app registration as a
  directory extension or a custom claim, then sign in again and look at a new token for the claim's exact
  name.
- One tag reads one claim, and the claim must hold one value. A list counts as no value.

**Some claims can't be used.** MOSAIC refuses those that decide access (`groups`, `roles`, `scp`,
`wids`), those it records another way (`oid`, `sub`), and those that differ in every token, such as
`nonce` and `exp`.

**Claims that identify a person are off by default.** That covers `upn`, `email`, `name`,
`preferred_username` and similar. Allowing them applies to your whole tenant and is audited, and every
review of a gateway change says which tag identifies a person. MOSAIC already reports use by person, so
you rarely need one.

> [!IMPORTANT]
> MOSAIC can't tell what a custom claim holds. Check that it isn't personal data, and that people can't
> edit it themselves if you'll use the figures to charge anyone.

## What gets recorded

By default a tag accepts any value and cleans it. Each run of spaces, symbols and letters outside A to Z
becomes one dash, then the value is lowercased and cut to the length you set:

| The claim says | MOSAIC records |
| --- | --- |
| `Human Resources (EMEA)` | `human-resources-emea` |
| `R&D`, or `R D` | `r-d` |
| `営業部` | `other` |
| Nothing, or several values | `unknown`, or the fallback you set |

**List the allowed values** when that isn't good enough. You write each value the claim can hold and what
to record for it, so `営業部` can be `sales`. Anything you didn't list is recorded as `other`, and nothing
from the token itself is ever written down. Capital letters don't matter. Use a list when:

- the values aren't in the Latin alphabet;
- two values would clean to the same text;
- callers could send many different values;
- the claim might hold something you don't want in your logs.

## Limits and cost

- A tenant can define 20 tags, 8 of them from the token. Each can list 50 allowed values.
- Tags may add at most 32 KB to one gateway policy. A tag adds about 1 KB, and each allowed value or
  chosen place about 0.1 KB. **Privacy and limits** on the page shows the total.
- Each tag adds up to 90 characters to a call's log row, which your Log Analytics workspace bills as
  ingestion.
- Tags aren't sent as custom metric dimensions. API Management drops metrics silently once a namespace
  has too many combinations, and MOSAIC's own token metric is in that namespace.

## Privacy

A tag's values are stored where usage already is: in the trace in your Log Analytics workspace, in
Application Insights if the gateway sends traces there, and in MOSAIC's usage rollups. Your retention and
access rules for each apply to them. MOSAIC keeps daily figures for `MOSAIC_USAGE_ROLLUP_RETENTION_DAYS`
and monthly ones until you delete them.

Turning a tag off stops new values once you apply the gateways it reached. It doesn't remove values
already recorded.
