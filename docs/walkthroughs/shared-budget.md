# Cap a team's monthly spend

[Walkthroughs](README.md) | [Budgets and alerts](../budgets-and-alerts.md) | [Notification setup](../notification-setup.md) | [Cost centers](../cost-centers.md)

In this walkthrough you give one cost center a shared monthly budget of $2,000. MOSAIC emails the
owners and the finance mailbox at 80% and 100%, and the gateways refuse the cost center's calls once
the budget is used up. You also set an organization-wide budget that only warns, and you lift a
block by raising the amount.

It takes about 20 minutes, plus the time an Exchange administrator needs if email isn't set up yet.

## Before you start

- You're a MOSAIC administrator and can open the console.
- The cost center exists and its people hold grants under it. This walkthrough calls it
  **Research**. See [Set up a cost center for a team](cost-center-for-a-team.md).
- Usage is measured from the gateways' logs and priced. Open **Analytics > Cost** and confirm that
  the cost center shows spend. A budget can't be judged until usage is priced. See
  [See who spent what and charge it back](chargeback.md).
- For email, you need an existing Exchange Online mailbox to send from, and an Exchange
  administrator who can grant MOSAIC's API identity permission to send as that mailbox.

## 1. Set up the email sender, if it isn't yet

Open the **Dashboard** and read the **Budgets** card. If it says email is off, do this section.
Otherwise go to section 2. Budgets still reach their thresholds, show on the Dashboard and block
with email off. The emails are recorded as not sent.

1. Ask the Exchange administrator to grant the API's managed identity **Application Mail.Send**,
   scoped to the one sender mailbox. Don't use an organization-wide Mail.Send grant. The commands
   are in [Notification setup](../notification-setup.md#grant-mailbox-scoped-send-access).
2. In the console, open **Settings > Notifications > Email** and select **Configure sender**.
3. In **Sender mailbox object ID**, paste the mailbox's Entra user object ID. This is the ID of the
   mailbox's user, not an email address and not an application ID.
4. Tick **Send budget email**, then select **Save email settings**. The card now shows
   **Sender saved**.
5. Select **Check email access**. It sends nothing and changes no permissions.
6. Under **Send a test email**, enter an address you can read in **Test recipient**, select
   **Send test email**, and confirm. A result of **Graph accepted the test** means Microsoft Graph
   took the request. Check the recipient's inbox and junk folder to confirm it arrived.

## 2. Set the cost center's budget

1. Open **Cost centers** and choose **Research**.
2. Open its **Budget** tab.
3. In **Monthly amount (USD)**, enter `2000`.
4. Keep **Warn at (%)** at `80, 100`. These are the thresholds: the percentages of the amount at
   which MOSAIC sends an email. You can list up to five.
5. Keep **Email the owners** on, so the cost center's owners get the emails.
6. In **Also email**, enter `finance@contoso.com`. Separate several addresses with commas. They
   don't need a MOSAIC account.
7. Under **At 100% of the budget**, choose **Block calls at the gateway until the budget is raised
   or the month ends**.
8. Select **Set budget**.

Saving judges the budget at once. The tab now shows the month's spend against $2,000, a status of
**On track**, **Near its limit**, **Over budget** or **Blocked**, the month-end forecast, the
thresholds reached, and the emails sent this month. Because this budget blocks, it also lists each
gateway MOSAIC manages and whether it's allowing or refusing the cost center's calls.

The month is the UTC calendar month, and every budget starts afresh when it begins.

## 3. Add an organization-wide budget that warns

The organization's budget counts every priced call, including calls MOSAIC couldn't link to a grant
and reserved capacity nobody called. It never blocks.

1. Open **Cost centers** and choose **Organization-wide budget**.
2. Enter a **Monthly amount (USD)**, for example `10000`, and keep **Warn at (%)** at `80, 100`.
3. In **Email**, enter the addresses to warn, for example `finance@contoso.com`.
4. Select **Set budget**.

## 4. See what people are shown

- **Dashboard:** the **Budgets** card lists the organization's budget first, then the cost centers
  nearest their budgets, each with its spend, forecast and status. Select a row to open that budget.
- **Cost centers:** a cost center near or past its budget carries a badge with its status.
- **Portal:** when Research reaches 80%, passes 100% or is blocked, everyone with an enabled grant
  under it sees a banner on **My access** and **Usage & cost**. It gives the cost center's share of
  its budget and what happens at 100%. It never shows anyone's own use.
- **Email:** each threshold sends one email in the month, with the spend, the amount, the forecast
  and what happens at 100%. A block and its lifting each send one too. None says who spent it.

## 5. Check that it works

You can test the block without waiting for real spend. This refuses the cost center's real calls
while it lasts, so use a test cost center or a quiet time.

1. On the **Budget** tab, note the month's spend, then set **Monthly amount (USD)** to a figure
   below it and select **Save budget**.
2. Confirm that:
   - the status is **Blocked**, and each managed gateway shows **Refusing calls**;
   - once API Management has applied the change, a call charged to the cost center gets
     `403 Forbidden` and a message that the cost center has used its monthly budget;
   - the same person's call under another cost center still works;
   - the owners and `finance@contoso.com` get the blocked email, and the tab lists it.

## 6. Lift the block by raising the amount

1. On the **Budget** tab, set **Monthly amount (USD)** above the month's spend, for example back to
   `2000` or higher.
2. Select **Save budget**.

The block lifts in the same request. The tab says when it was unblocked and why, the gateways show
**Allowing calls**, and MOSAIC emails that calls are allowed again. A block also lifts when the
month ends, when you switch to **Let calls continue, and email**, or when you select
**Remove budget**.

## If something's off

| What you see | Why, and what to do |
| --- | --- |
| Spend is over the amount but calls still work | Blocking follows usage by 15 to 30 minutes. If it's been longer, check that the budget blocks rather than emails, and apply again any publication that was applied before budgets existed. |
| The budget never reaches a threshold | MOSAIC can't judge it until usage is priced. The tab says how many tokens this month have no price. Add the missing prices under **Pricing**. |
| No email arrived | Check that **Send budget email** is on and the sender is saved, then send a test. The tab lists each notice and how it went. A threshold is emailed once a month. |
| A gateway shows **Not updated** | MOSAIC couldn't write the block to that gateway yet. It tries again at the next check. |
| Every governed call on a gateway gets `503` | The gateway's list of blocked cost centers isn't one MOSAIC wrote. Don't edit or delete it. The next check writes it again. |
| The email test fails with 403 | The mailbox-scoped permission is missing, wrong, or still propagating. See [Notification setup](../notification-setup.md#save-check-and-test). |

## Variations

- **Warn only:** choose **Let calls continue, and email** at 100%. Nothing is refused.
- **An earlier or later warning:** change **Warn at (%)**, for example `50, 80, 100, 120`. A
  percentage can go up to 1,000.
- **A budget for each person:** add roles beneath the shared budget. See
  [Give each person a monthly budget by role](role-budgets.md).

## Good to know

- This isn't a hard cap. A block lands 15 to 30 minutes after the spend passes the amount, so a
  little more gets through.
- A block refuses calls and nothing else. Grants, keys and limits stay as they are.
- Spend is what **Analytics > Cost** shows for the cost center. It's an estimate at MOSAIC's
  prices, not an invoice.
- Recording a backdated price can raise or lower the month's spend, and the next check can then
  block or unblock a cost center.
- A gateway MOSAIC only observes doesn't enforce a block.

The full reference is [Budgets and alerts](../budgets-and-alerts.md).
