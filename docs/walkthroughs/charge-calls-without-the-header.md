# Charge the right cost center when a call names none

[Walkthroughs](README.md) | [Cost centers](../cost-centers.md#decide-who-pays-without-the-header) | [ADR 0038](../adr/0038-cost-center-attribution.md) | [FAQ](../faq.md)

People often call a model with only their token and never send `x-mosaic-cost-center`. In this
walkthrough you decide where those calls are charged. Contoso has two cost centers, Research and
Support, and the built-in General. Some people are in both teams, and some still have an individual
grant under General from before the teams existed. You put the teams before General, give one person a
priority of their own, make Finance's grants require the header, and check the result.

It takes about 15 minutes, plus the time API Management needs to act on the apply.

## Before you start

- You're a MOSAIC administrator and can open the console.
- At least two cost centers can use the same model. See
  [Set up a cost center for a team](cost-center-for-a-team.md).
- The model accepts Microsoft Entra tokens. Calls with a key always charge the key's own cost center,
  so nothing here changes them.

## 1. See who pays now

1. In the console, open **Cost centers** and choose **Attribution**.
2. Under **Who pays?**, choose someone who is in both teams, and the model. Select **Check**.
3. Read the answer. It names the cost center charged without the header, why, and every cost center
   the person holds the model under.

A reason such as "the most generous of their group grants" means nobody decided this. The next steps
do.

## 2. Put the cost centers in order

1. Under **Order of cost centers**, select **Set an order**. Your cost centers are listed by name with
   General last.
2. Move each one with the arrows until the one to charge first is at the top.
3. Leave **When nothing decides between two cost centers** as it is. With every cost center in the
   order, it decides for everyone.

## 3. Give one person their own priority

1. Under **Priority for a person or group**, select **Add a priority**.
2. In **Who**, choose the person. A security group works too, for all its members.
3. In **Add to the priority**, choose the cost center to charge first, then the next one.
4. Select **Add priority**.

It applies only where the person holds a grant. It never gives them one.

## 4. Require the header for one cost center

1. Under **Exceptions**, select **Add an exception**.
2. In **Scope**, choose **Cost center**. In **Applies to**, choose Finance. In **Cost center header**,
   choose **Header required**.
3. Select **Add exception**.

Calls are now charged to Finance only when they name it.

## 5. Save, then apply

1. Select **Save attribution**. A message confirms it, and says the gateways keep the old rules.
2. Follow the link to **Entitlements**. Grants the change affects show as pending.
3. For each model, pool or MCP server with pending grants, open its review, read it, and apply. The
   review shows each grant's setting under **when a call names no cost center**.

## 6. Check that it worked

1. Go back to **Cost centers > Attribution** and run **Who pays?** again for the same person. The
   answer now gives the order, or their priority, as the reason.
2. Ask them to open **My access** in the portal, open the model's **Connection details**, and select
   the information button beside **Cost center header**. It names the same cost center.
3. Ask them to call without the header. The call succeeds and is charged there.
4. Ask someone who holds only Finance's grant to call without the header. They get `403`, and the
   message says which header to send.

In **Analytics > Consumers**, **Grants** counts these calls under **No cost center named** after the
next rollup.

## If something doesn't look right

| What you see | What to do |
| --- | --- |
| **Who pays?** still gives the old answer | The change isn't applied to that model's gateway yet. Repeat step 5 for it |
| **Who pays?** says it couldn't read the person's groups | Grants through a group are missing from the answer. Check [directory lookup](../deployment.md) |
| A caller gets `403` with `x-mosaic-error: cost-center-required` | Every grant they hold there requires the header. They must send it |
| A caller gets `403` that says their token doesn't list their groups | They're in too many groups for a token. No order or priority can help. See [the FAQ](../faq.md#what-happens-when-membership-changes-or-a-caller-belongs-to-too-many-groups) |
| A warning that some grants require the header while others ignore it | Someone with both can't be charged to the one that requires it. Remove one of the settings |

## What's next

- [Cap a team's monthly spend](shared-budget.md), now that its calls are charged to it.
- [See who spent what and charge it back](chargeback.md).
