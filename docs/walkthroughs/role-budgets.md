# Give each person a monthly budget by role

[Walkthroughs](README.md) | [Budgets and alerts](../budgets-and-alerts.md#budgets-by-role) | [Cost centers](../cost-centers.md)

In this walkthrough you give the people in one cost center their own monthly budgets: $100 for
engineers, $80 for power users and $50 for everyone else. A person who uses up their budget is
blocked under that cost center until the month ends, and nobody else is affected.

It takes about 15 minutes, plus up to 30 minutes for the gateways to act on the first block.

## Before you start

- You're a MOSAIC administrator and can open the console.
- The cost center exists and its people already hold grants under it. See
  [Set up a cost center for a team](cost-center-for-a-team.md). General works too.
- Usage is measured from the gateways' logs and priced. Open **Analytics > Cost** and confirm that
  the cost center shows spend. Without prices, MOSAIC can't judge a dollar budget. See
  [Pricing](../pricing.md#why-a-deployment-has-no-price).
- You have an Entra security group for the engineers and one for the power users, or you know the
  people by name. This walkthrough calls the groups **Engineers** and **Power users**.

## 1. Open the cost center's budget

1. In the console, open **Cost centers** and choose the cost center.
2. Open its **Budget** tab.
3. Scroll to **Budgets by role** and select **Add roles**. The editor opens with one role already
   in it, **Everyone else**. That's the default role, and you set it in step 4.

The shared budget at the top of the tab is separate. It still covers everyone together, and you can
set it, change it, or leave it empty without touching the roles.

## 2. Add the Engineer role

1. Select **Add role**. The new role appears above **Everyone else**, which always stays last.
2. In **Role**, type `Engineer`.
3. In **Who has it**, keep **Entra group**, type `Engineers`, and pick the group from the results.
   To name one person instead, switch to **Person**.
4. Under **Each person's budget**, enter `100`, and keep **US dollars** and **per month**.

## 3. Add the Power user role

1. Select **Add role** again.
2. Name it `Power user`, and add the **Power users** group under **Who has it**.
3. Enter `80`, **US dollars**, **per month**.

A person gets the first role, from the top, that names them or a group they belong to. Someone in
both groups is an Engineer here, because Engineer is first. Use the arrows on a role to reorder.

## 4. Set the default role for everyone else

1. Find the **Everyone else** role at the bottom of the editor. It has no members to choose,
   because it covers anyone the roles above don't.
2. Rename it `Daily user`.
3. Enter `50`, **US dollars**, **per month**.

If you removed the default role earlier, select **Add default role** to bring it back. Without
one, people that no role covers have no budget of their own. The page counts them, so you can tell.

## 5. Choose what happens at the limit, and save

1. Under **When a person reaches their budget**, choose **Block only that person under this cost
   center until the budget resets**. To start gently, choose **Let their calls continue, and show a
   warning** and switch later.
2. Select **Save roles**.

Saving judges everyone at once. The **People** table lists everyone who has used the cost center
this month, nearest their budget first, with their role, what they've used, and a status:
**On track**, **Nearly used up**, **Over budget**, or **Blocked**.

![A cost center's Budgets by role card in the fictional demo estate, with three roles and a table of people, their roles, what they have used and their status](../images/screenshots/console-role-budgets.png)

## 6. Apply your publications once more

Models, pools and MCP servers that were applied before MOSAIC v0.3.0 don't check the list of blocked
people. Open each one and apply its plan again. You do this once per publication, not once per
role. See [Publishing models](../model-publishing.md#publishing-models).

## 7. Check that it works

Try it on a test person before you rely on it.

1. Edit the roles and add a role above the others, named `Test`, with only that person under
   **Who has it** and a budget of `1000` **tokens** **per day**. Save.
2. As that person, call a model under this cost center until they've used more than 1,000 tokens.
3. Wait 15 to 30 minutes. That's how long the gateway's logs, the usage rollup and API Management
   take.
4. Confirm that:
   - the **People** table shows them as **Blocked**;
   - their next call is refused with `403` and a message that they've used their budget;
   - another person's calls under the same cost center still work;
   - in the portal, their **Usage & cost** page shows the budget as **Blocked** and when it resets.
5. Remove the `Test` role and save. The block lifts at once in MOSAIC, and their calls work again
   once API Management has applied the change.

## What people see

Each person sees only their own budget. In the portal, **Usage & cost** shows what they've used of
each amount and when it resets, and **My access** shows it once they reach 80%. MOSAIC sends no
email about a person's own budget.

## If something's off

| What you see | Why, and what to do |
| --- | --- |
| Someone is over their budget but not blocked | Blocking follows usage by 15 to 30 minutes. If it's been longer, check that the roles block rather than warn, and that the publication was applied again (step 6). |
| A person shows **Not fully priced** | Some of their usage has no price, so their spend is at least the amount shown. Add the missing price under **Pricing**. Token budgets aren't affected. |
| The page says it couldn't identify some callers | MOSAIC couldn't look them up in Entra, or couldn't read their groups. They aren't judged until it can. It tries again at each check. |
| Someone has the wrong role | Roles apply from the top. Move the role you want above the other. A change of group membership takes up to 30 minutes to count; saving the roles reads it again. |
| An application or agent isn't listed | Role budgets are for people. Applications and agents are limited by their grants and the shared budget. |

## Variations

- **Tokens instead of dollars:** choose **tokens** for an amount. Token budgets need no prices.
- **A daily or weekly cap as well:** select **Add another amount** on a role, for example `100`
  **US dollars** **per month** and `500000` **tokens** **per day**. Reaching either one uses the
  budget up. Days and weeks are UTC, and weeks start on Monday.
- **A shared ceiling too:** set the cost center's own budget on the same tab. See
  [Cap a team's monthly spend](shared-budget.md).

## Good to know

- This isn't a hard cap. A person can go over by what they use in the 15 to 30 minutes before the
  block lands, which matters most for daily budgets.
- Someone charged to two cost centers has a separate budget in each.
- About 1,260 people can be blocked at once across all cost centers.

The full reference is [Budgets by role](../budgets-and-alerts.md#budgets-by-role).
