# Onboard new models as they appear

[Walkthroughs](README.md) | [Onboard new models](../model-onboarding.md) | [Diagram](../workflows.md#onboard-new-models-by-policy)

In this walkthrough you have MOSAIC watch an Azure account, write a policy that prepares a plan for
each new GPT-4 model, and approve one. At the end you can let the policy work without asking.

Steps 1 to 3 change nothing in Azure. Step 4 creates a billed deployment.

## Before you start

- You're a MOSAIC administrator.
- The account is commercial Azure OpenAI or Microsoft Foundry, registered by its resource ID.
- **Manage deployments** is on for the endpoint. **Models** > **Model endpoints** shows it, and
  **Deploy model** is where you turn it on.
- The endpoint and gateway have an environment. See [Environments](../environments.md).

## 1. Watch for new models

1. Open **Models**, then **New models**.
2. Turn on **Check for new models**, and leave it at **every day**.

The first read is the starting point, so the list stays empty until Azure lists something new. If
you've used **Model discovery** on the endpoint before, what it found may already be here.

## 2. Write a policy that asks first

1. Select **Policies**, then **New policy**.
2. **When** > **Change**: tick **OpenAI**, and under **Name** enter `gpt-4*`. Select **Done**.
3. **On** > **Change**: tick the endpoint.
4. **Deploy as** > **Change**: choose **Global Standard**, then set **but no more than** to `150`.
5. **Then** > **Change**: choose **Publish it on a gateway**, and check the gateway and the limit.
6. Leave **Ask first?** as **Yes**.
7. Enter a **Policy name**.

## 3. Turn it on

1. Read **Preview**. **See each** lists every new model with what would happen and why.
2. Turn on the switch at the top. MOSAIC shows the whole policy once more. Select **Turn on**.
3. Select **Save**.

Within a minute or two, each new model the policy covers has a plan. You're notified when one is ready.

## 4. Approve a plan

1. Select **What was found**, then a model that says **Needs your approval**.
2. Read **What will happen** and **Checked for this plan**.
3. Select **Approve and deploy**.

MOSAIC checks everything again, creates the deployment, then publishes it. Azure can take several
minutes. You can leave the page.

If it says that something changed, nothing was deployed. Read the updated plan and approve it if it's
still right.

## 5. Give people access

Nobody can call the model yet. Select **Give access**, and add a grant for each cost center that should
use it. See [Set up a cost center for a team](cost-center-for-a-team.md).

## 6. Let it work without asking

Do this once you've approved a few plans and they were all right.

1. Open the policy and select **Edit**.
2. **Ask first?** > **Change**: choose **No, deploy without asking**.
3. **Safety limits** > **Change**: set the hours, the wait, how many in 30 days, and the most you'd pay
   for input tokens. Production stays off unless you tick it.
4. Select **Save**, read the warning, and confirm.
5. Turn on **Automatic deployment** at the top of **New models**.

A model outside any limit still gets a plan, and it says why it's waiting for you.

## Check that it worked

The model says **Deployed**, or **Deployed automatically**. **What happened** lists each step with its
time. The deployment is on the endpoint's page, and the publication is under
**Published models**.

## If something looks wrong

| What you see | What it means |
| --- | --- |
| **Automatic deployment** won't turn on | The hosting isn't declared as always running. See [Deploy without asking](../model-onboarding.md#deploy-without-asking). |
| **This plan can't run yet** | A check failed. It's at the top of **Checked for this plan**. Fix it, then select **Check again**. |
| A plan says there's no price | The [price list](../pricing.md) doesn't have the model. You can still approve it. |
| **Needs attention** | MOSAIC can't confirm what happened. The message says where to look. It won't create the deployment again. |
