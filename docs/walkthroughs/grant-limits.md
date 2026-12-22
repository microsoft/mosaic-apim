# Limit how fast and how much someone can call

[Walkthroughs](README.md) | [Grants and gateway access](../access.md#author-grant-limits) | [Cost centers](../cost-centers.md#limits-and-pooled-quotas) | [Usage analytics](../usage-analytics.md#limits)

In this walkthrough you put two limits on one person's grant: a call rate of 20 calls a minute and a
token quota of 2,000,000 tokens a month. You then give a cost center a pooled quota of 50,000,000
tokens a month that all its members share. At the end you know what a caller sees when a limit is
hit, and where to read what's left.

It takes about 20 minutes, plus up to 20 minutes for the figures to reach Analytics.

## Before you start

- You're a MOSAIC administrator and can open the console.
- A model is published with governed access, and the person holds a grant on it. A grant is the
  record that lets one person, group or application call one resource. See
  [Publish your first model and make a first call](first-model.md) and
  [Request access in the portal and approve it](request-and-approve.md).
- The grant is charged to a cost center. This walkthrough uses **Research**. See
  [Set up a cost center for a team](cost-center-for-a-team.md).
- You know which limit you want. A rate limit caps how fast someone calls, counted over a short
  window. A quota caps how much they use in a calendar period.

## 1. Open the grant

1. In the console, open **Entitlements**. The **Grants** tab lists every grant.
2. Find the person's grant on the model and select **Edit grant**. To create a grant with limits
   from the start, select **New grant** and choose the subject, **Resource** and **Cost center**.
3. Choose **Set explicit grant limits**. The other choice, **Use cost-center per-person defaults**,
   leaves the grant on whatever the cost center sets for everyone.

Any explicit limit replaces the cost center's whole set of per-person defaults for this grant, not
only the one you fill in. Limits shared by the publication, the pool or the cost center still apply.

## 2. Set the call rate

1. Under **Calls**, enter `20` in **Calls**.
2. In **Per how many seconds**, enter `60`. A call rate takes a window of 1 to 300 seconds.
   Analytics compares use with a call rate only when the window is 60 seconds.

## 3. Set the token quota

1. Under **Tokens**, enter `2000000` in **Token quota**.
2. In **Token quota period**, choose **Monthly**.
3. Leave **Tokens per minute** empty, or enter a figure to cap tokens in any one minute as well.

An MCP server's grant has no token fields, because MCP servers are limited by calls only. For an
absolute number of calls, use **Call quota** and **Call quota period** instead. Call quota periods
follow UTC calendar boundaries, and weeks start on Monday at 00:00 UTC.

## 4. Save, then apply the gateway plan

1. Read the **Decision summary** beside the fields. **Before** shows the limits the grant has now,
   and **After** shows what you're about to save.
2. Select **Save grant**. A message says the grant's intent is saved and API Management is
   unchanged. Saving never changes the gateway.
3. On the grant's row, select **Manage model**. For a model pool it's **Manage pool**, and for an
   MCP server **Manage MCP**.
4. Review the plan, then select **Apply all pending changes**.

Applying writes the whole publication, not only this grant, so every pending change on it goes out
together. A governed model or pool can briefly deny its other callers while the batch applies, so
choose a quiet time for a busy model.

## 5. Give the cost center a pooled quota

A pooled quota is one monthly allowance shared by every grant under the cost center on one resource.
A call must fit both its own grant's limits and the pooled quota.

1. Open **Cost centers**, choose **Research**, and open its **Limits** tab.
2. In **Resource**, choose the model.
3. In **Monthly pooled tokens**, enter `50000000`. For an MCP server, or to cap calls as well, use
   **Monthly pooled calls**.
4. Leave the per-person fields empty unless you also want defaults for every grant that sets no
   limits of its own. Those are **Tokens per minute**, **Token quota**, **Calls per minute** and
   **Call quota**.
5. Select **Add limit**. The limit appears in the list above the form.
6. Select **Save limits**.
7. Review and apply the plan of each publication the limit touches. Open **Models**, choose the
   model under **Published models**, and select **Review changes**.

API Management counts each gateway separately, so the same model on two gateways has two pooled
quotas of 50,000,000 tokens each.

## 6. Check that it works

1. As the person, call the model once. Read the response headers. Each appears only when that limit
   applies to the call:

   | Response header | What's left |
   | --- | --- |
   | `x-mosaic-remaining-calls` | The grant's calls in this rate window |
   | `x-mosaic-remaining-tokens` | The grant's tokens this minute |
   | `x-mosaic-remaining-quota-tokens` | The grant's token quota |
   | `x-mosaic-cost-center-remaining-quota-tokens` | The cost center's pooled tokens this month |

2. Call more than 20 times within a minute. The call over the rate gets status `429` with a
   `Retry-After` header.
3. Wait a few minutes for the gateway's logs to arrive and the next 15-minute rollup to run, then
   open **Analytics > Limits**. The **Grant limits** table has a row for the grant, with its use
   against each limit, a status, and counts under **Throttled** and **Quota refused**.
4. In the portal, have the person open **Usage & cost**. The **Quotas** and **Rate limits** columns
   show their use against each limit, and the **Cost centers** section shows Research's use of its
   pooled quota.

## What the caller sees at a limit

| Limit reached | Response |
| --- | --- |
| The call rate, or tokens per minute | `429`, with `Retry-After` |
| A quota | `403` |

A refused call counts as a request in Analytics, with no tokens and no cost. Throttled and
quota-refused calls are counted apart from errors, so limits doing their job don't raise the error
rate.

## If something's off

| What you see | Why, and what to do |
| --- | --- |
| The limit has no effect | Saving records intent only. Apply the publication's plan (step 4). The grant's row shows its desired limits and the limits last applied. |
| The remaining headers are missing | A header appears only when that limit applies. Call quotas don't report what's left. |
| The grant's other limits disappeared | An explicit limit replaces the whole per-person set. Enter every limit the grant should keep. |
| The status is **Unknown** | MOSAIC can't tell how close the grant is. |
| The call rate isn't compared in Analytics | A call rate is compared with use only when its window is 60 seconds. |
| A quota shows **Partial window** | MOSAIC's figures start after the quota's window began. |
| Someone was refused before the page showed it | The gateway applies limits as calls arrive, and the figures trail by a few minutes plus a rollup. The response headers are the live figure. |
| A pooled token quota isn't an option | MCP servers, and models whose gateway tier can't meter tokens, have a pooled call quota only. Use **Monthly pooled calls**. |

## Variations

- **The same limits for everyone in a cost center:** set the per-person fields on the cost
  center's **Limits** tab and leave each grant on **Use cost-center per-person defaults**. A
  security-group grant gives the allowance to each member separately.
- **Remove one limit:** select **Remove call quota** to clear the call quota and keep the call
  rate. Leave every amount empty to return the grant to the cost center's defaults.
- **A dollar ceiling instead of tokens:** see [Cap a team's monthly spend](shared-budget.md) and
  [Give each person a monthly budget by role](role-budgets.md).

## Good to know

- **Near limit** means at least 80% used. **Reached** means the gateway throttled or refused the
  grant's calls in the range, or that use is at a limit.
- A model pool's pooled quota counts every call to that pool model, whichever member deployment
  served it.
- Only calls the model served have tokens, so a grant's busiest minute counts only the tokens its
  limits let through.
- Editing a grant's notes or other details without touching its limits leaves enforcement as it is.

The full references are [Author grant limits](../access.md#author-grant-limits) and
[Limits and pooled quotas](../cost-centers.md#limits-and-pooled-quotas).
