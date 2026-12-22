# Look after a cost center as its contact

[Walkthroughs](README.md) | [Cost centers](../cost-centers.md#what-a-contact-can-see-and-ask-for) | [Budgets and alerts](../budgets-and-alerts.md) | [Workflow](../workflows.md#ask-for-a-budget-change)

In this walkthrough you're the billing contact for a cost center called **Research**. You check what it
spends, decide a waiting request, ask for a bigger budget, and see the answer. The last section is for
the administrator who reviews what you asked for.

It takes about 15 minutes. You do everything in the MOSAIC portal and never need the administrator
console.

## Before you start

- An administrator has made you a technical or billing contact for the cost center, in
  **Cost centers > Research > Overview > Edit points of contact**. Both roles can do everything here.
- You can sign in to the portal.
- Usage is measured from the gateways' logs. If it isn't, the page says so and the figures are empty.

## 1. Open your cost center

1. In the portal, select **Cost centers I manage**. It appears only while you're a contact.
2. If you look after more than one, choose **Research** under **Cost center**.

The top of the page shows this month's spend, the forecast, calls and tokens. **Overview** shows the
shared budget, how many requests wait for you, and any change you've asked for.

## 2. See who and what is spending

1. Select **Usage**, and choose a **Period**.
2. **Who is spending** lists each person, application and agent with their cost and share.
3. **What it is spent on** lists the models and MCP servers. **No price** means MOSAIC has no price for
   it, not that it was free.
4. Select **Budgets**. **Where each person stands** shows each person against their role's budget.

You see names because you're a contact. Other people in the cost center see only their own use.

## 3. Decide a waiting request

1. Select **Approvals**, and open a request.
2. Read the reason and any answers, enter a **Decision reason**, and approve or deny it.

You can't decide your own requests. Approving access doesn't make it work yet: an administrator still
applies the gateway plan. See [Request access in the portal and approve it](request-and-approve.md).

## 4. Ask for a bigger budget

1. Select **Request a change**.
2. Keep **The shared monthly budget**, and enter `3000`. The line below shows today's amount, what's
   spent and the forecast.
3. Under **Why**, say what changed and for how long. The administrator decides from this.
4. Check the summary, then select **Send to administrators**.

Nothing changes yet. **Change requests** shows it as **Waiting for an administrator**, and you can
withdraw it until it's decided. There can be one open request about each budget, so if another
contact has already asked, you'll see theirs.

For one role's amount, choose **A role's budget for each person**. For anything else, such as a limit
or a new model, choose **Another setting** and describe it. An administrator makes that kind of change
by hand.

## 5. Get told by email or Teams

New requests and decisions always appear under **Notifications**. Email and Teams are off until you
turn them on.

1. Open your account menu, and select **Notification preferences**.
2. For **Access requests**, choose **Immediate** for email or Teams, and save.

Each message links to the exact request. If you're signed out, you sign in first and then land on it.
The link works only while you're the cost center's contact.

## 6. For the administrator: review the change

1. In the console, open **Entitlements > Requests**, and choose the **Cost-center change**. The notice
   you received opens it directly.
2. Select **Review change request**. Today's budget and the month so far sit beside the amount asked for.
3. To agree to less, enter it under **Approve a different amount**.
4. Select **Approve and apply**. To refuse, write a note and select **Deny request**.

Approving saves the new amount straight away, under your name. Warning levels and who is emailed don't
change. If the budget changed after you opened the review, MOSAIC asks you to reload first.

If the page says **Approved, but not applied**, the decision is recorded and the budget is as it was.
Select **Apply again**, or **Close without applying** if it's no longer needed.

## Check that it worked

- The contact's **Change requests** shows **Approved and applied**, with your name and note.
- The cost center's **Budgets** section shows the new amount.
- If the cost center was blocked and the new amount is above its spend, its calls are allowed again.
  Gateways take a few minutes to follow.

## If something looks wrong

| What you see | Why, and what to do |
| --- | --- |
| **Cost centers I manage** isn't there | You're not a contact now. Ask an administrator. |
| **Cost center unavailable** | You were removed as its contact, or the link is for another cost center. |
| **A request about this is already waiting** | Another contact asked first. Open **Change requests** to see it. |
| **Approved, not applied yet** | An administrator has to finish it. Nothing is needed from you. |
| No email or Teams message | Check **Notification preferences**. Your administrator may also have that channel off. |
