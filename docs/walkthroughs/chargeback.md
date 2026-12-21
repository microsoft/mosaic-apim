# See who spent what and charge it back

[Walkthroughs](README.md) | [Usage analytics](../usage-analytics.md) | [Pricing](../pricing.md#chargeback) | [Analytics reference](../analytics-reference.md#usage-analytics-in-the-console)

In this walkthrough you confirm that MOSAIC is measuring usage and how current its figures are, read
last month's spend by cost center and by person or application, give a price to a deployment that
has none, and export the month as a CSV file for finance.

It takes about 20 minutes.

## Before you start

- You're a MOSAIC administrator and can open the console.
- At least one model is published and has been called through the gateway. See
  [Publish your first model and make a first call](first-model.md).
- Grants are charged to cost centers. This walkthrough uses one named **Research**. See
  [Set up a cost center for a team](cost-center-for-a-team.md).
- To add a price, you need the rate and a source for it, such as a contract or a price page.

## 1. Confirm that usage is flowing

MOSAIC never sits in the traffic path. Every 15 minutes a job reads each gateway's logs and totals
the calls. That step is called a rollup, and every figure you read comes from those totals.

1. Open the **Dashboard** and read the **Telemetry health** panel. Each gateway has a status:

   | Status | Meaning |
   | --- | --- |
   | **Current** | The last rollup succeeded recently, within an hour at the default interval |
   | **Delayed** | The last success is older than that, or not every gateway has been rolled up yet |
   | **Failing** | The last rollup failed, and nothing has succeeded since |
   | **Waiting for data** | MOSAIC hasn't rolled the gateway up yet |
   | **No governed APIs** | MOSAIC governs nothing on the gateway, so it has nothing to read |

2. For more detail, open **Analytics**. On the **Overview** tab, the **Gateway health** table
   shows when each gateway was last rolled up and how far its figures reach.
3. To bring a gateway up to date, select **Refresh now** on its row. It runs a rollup straight
   away, at most once a minute.

Figures trail calls by a few minutes of log delivery plus up to one rollup interval. If a gateway is
**Failing** or stays **Waiting for data**, open the gateway's page and read the **Telemetry** card
on its **Overview** tab. It runs each check and shows the command that fixes what's missing.

## 2. Read spend by cost center

1. In **Analytics**, open the **Cost** tab.
2. Select **Filters**. In **Range**, choose **Custom**, set **Start** and **End** to the first and
   last day of last month, and select **Apply filters**. Cost is priced by whole days, so
   **Last 24 hours** shows none.
3. Read the cards at the top. **Cost in this range** is the month you chose. **Spend this month**
   and **Month-end forecast** always describe the current UTC calendar month.
4. Read **Cost by cost center**. It ranks each cost center by what its grants' calls cost.

Every cost is an estimate in US dollars at MOSAIC's prices. It isn't an invoice.

## 3. Read spend by person or application

1. Select **Filters**, choose **Research** under **Cost center**, and select **Apply filters**.
   The tab now counts only calls made through Research's grants.
2. Read **Cost by consumer**. It ranks the people and applications that called. A security group's
   calls count once, under the members who made them.
3. Open the **Consumers** tab for the full table. It lists each person, agent, application and
   security group with requests, tokens, cost, grants and when they were last seen. Below it are
   each cost center, each grant and each client application.

Calls MOSAIC couldn't link to a grant, refused calls, and reserved capacity nobody called belong to
no cost center. The filter leaves them out, and the tab says so. Clear the filter and open the
**Unattributed** tab to see unlinked calls and what they cost.

## 4. Find and fix a deployment with no price

Usage MOSAIC can't price shows **No price**, never $0, and is left out of every total.

1. On the **Cost** tab, look for the **Usage with no price** card. It appears only when the range
   has unpriced usage, and lists each deployment or API with the reason.
2. Open **Pricing** and its **Unpriced deployments** tab. It lists every deployment with no price
   today, busiest first, and says why.
3. Fix the row according to its reason:

   | Reason | What to do |
   | --- | --- |
   | Cloud unknown, deployment type unknown, or PTUs unknown | Select **Set facts** and fill in what's missing on the **Endpoint facts** tab |
   | No price listed | Select **Add price**, as in the next step |
   | Price not yet in effect | Wait for its date, or add a price that takes effect sooner |
   | Deployment unknown | Publish the model through MOSAIC so it knows the deployment, or accept that an adopted API's calls stay unpriced |

4. To add a price, select **Add price** on the row. Check **Cloud** and **Model**, then keep the
   choice the editor makes under **Charged by**, which follows the deployment's type:
   - **Tokens**, for a pay-as-you-go deployment. Enter **Input per 1M tokens** and
     **Output per 1M tokens**.
   - **PTU hours**, for a provisioned deployment. Enter **Per PTU an hour**. A token price never
     applies to a provisioned deployment, so switching it to **Tokens** leaves it unpriced.
5. In **In effect from**, enter the first day the price should apply. A price covers only the days
   from that date, so to price last month's usage, enter the first day of last month or earlier.
6. Enter a **Source URL** and a **Note** saying why, then select **Save price**.

MOSAIC stores no cost. It computes cost each time a report is read, so the new price shows
everywhere the next time you open a report. Go back to **Analytics > Cost** and confirm that the
deployment is gone from **Usage with no price**.

## 5. Export the month for finance

1. On the **Cost** tab, set the range to last month again. To export one cost center, keep the
   **Cost center** filter on it. To export all of them, clear the filter.
2. Under **Export**, choose **Chargeback by month**.
3. Select **Export CSV**. The browser downloads the file.

The file has one row per month, party, model, deployment and endpoint. Each row has requests,
prompt, completion and total tokens, cost, and whether the row was priced fully, partly or not at
all, with a note when it wasn't fully priced.

- The party is the grant's subject: the person, application or security group it was granted to,
  with its Entra object ID.
- **Cost center** and **Cost center name** follow **Object ID**. Someone who holds grants under two
  cost centers has a row for each.
- **Unattributed calls** and **Reserved capacity with no calls** are parties of their own, with an
  empty cost center.
- **On behalf of** names the person an MCP server's application made a model call for. The row is
  still charged to the application's cost center.

## Check that it works

1. Open the CSV and confirm that every row sits in last month, and that every row for Research
   says it was fully priced.
2. Add up the cost of Research's rows and compare it with Research under **Cost by cost center**
   for the same range and filters.
3. Confirm that **Telemetry health** was **Current** when you exported. If it wasn't, refresh and
   export again.

## If something's off

| What you see | Why, and what to do |
| --- | --- |
| Cost shows a dash | The range is **Last 24 hours**. Choose 7 days or more, or custom dates. |
| A gateway is **Delayed** or **Failing** | Select **Refresh now**. If it still fails, read the gateway's **Telemetry** card for the failing check and its fix. |
| A caller shows as **Unknown caller** or **Unknown application** | MOSAIC has no record of the caller and couldn't name them from Microsoft Graph. |
| A person's export rows don't match their line on **Consumers** | The export charges a grant's calls to its subject, so calls through a security-group grant sit on the group's row. **Consumers** counts them under the member who called. |
| A large share is unattributed | The **Unattributed** tab gives the reason: **No subscription key**, **Unknown key** or **Shared key**. To see who uses a shared key, grant access per caller instead. |
| A row is only partly priced | Some of its usage has no price. Add the price with **In effect from** on or before the first unpriced day, then export again. |
| Last month's figures changed since you last exported | Someone recorded a backdated price. Each price's history, under its row's actions on **Pricing**, shows who entered it and when. |

## Good to know

- Recording a new price never changes days before its date. To correct a wrong price, enter a
  version with the same date as the wrong one.
- A backdated price also changes what budgets see, so the next budget check can block or unblock a
  cost center. See [Cap a team's monthly spend](shared-budget.md).
- A provisioned deployment costs its capacity whether or not anyone calls it. Each month's cost is
  shared among its callers by their share of its tokens.
- MOSAIC keeps daily figures for 400 days by default and monthly totals until they're deleted, so
  reports outlive the Log Analytics workspace's own retention.
- The export names people and carries their Entra object IDs, so share it accordingly.
- A file holds at most 10,000 rows.

The full references are [Usage analytics](../usage-analytics.md) and
[Pricing](../pricing.md#chargeback).
