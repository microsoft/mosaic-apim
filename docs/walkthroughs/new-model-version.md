# Find a new model version and plan its rollout

[Walkthroughs](README.md) | [Model endpoints](../model-endpoints.md#discover-model-changes) | [Discovery diagram](../workflows.md#discover-a-new-model-version)

In this walkthrough you check an Azure account for new model versions, see how far each one has
got, and save a draft of where a new version should go. Then you follow the draft: deploy, publish
and give cost centers access.

To have MOSAIC do the watching and prepare the deployment for you, see
[Onboard new models as they appear](onboard-new-models.md).

Discovery takes about five minutes. Nothing changes in Azure, on a gateway or in anyone's access
until step 4.

## Before you start

- You're a MOSAIC administrator.
- The account is registered by its Azure resource ID, in commercial Azure or Azure Government.
  For the Anthropic API and the OpenAI API, see
  [Read a provider's model list](../model-endpoints.md#read-a-providers-model-list), and for AWS Bedrock,
  [Read AWS's model list](../model-endpoints.md#read-awss-model-list). Others
  [aren't covered yet](../model-endpoints.md#what-discovery-can-read).
- MOSAIC can read the account. The endpoint's page says so under **MOSAIC access**.

## 1. Read the account

1. In the console, open **Models**, then **Model endpoints**, and select the endpoint.
2. Select **Model discovery**. The page shows the last saved read. Opening it doesn't contact Azure.
3. Select **Discover changes**. MOSAIC reads the account's model catalog and its deployments.

The first complete read is the baseline, so every version says **Baseline listing**. Run it again
later to see what changed.

## 2. See what is new

Each row is one exact version. Read it from left to right:

| Column | What it tells you |
| --- | --- |
| **Change** | Whether the version is new, changed or gone since the baseline. **New** and **changed** stay on in later reads |
| **Provider catalog** | Whether Azure lists the version for this account |
| **Azure deployment** | The deployments that run it, by name |
| **Publication** | Whether MOSAIC published it on a gateway, and the pools that use it |
| **Caller access** | Whether anyone could reach it through existing grants |
| **Draft** | Whether you've saved a plan for it |

Select **New or changed** to hide everything else. A listed version isn't deployed, and a deployed
version isn't available to anyone, until the later columns say so.

## 3. Save a draft

1. Select the version. Its row opens.
2. Choose the **Environment** and the **Gateway to publish on**. The gateway list shows the ones in
   the environment you chose. You can leave either undecided.
3. Under **Cost centers to give access**, tick every cost center that should be able to call the
   model. General is ticked to start with.
   - For everyone, tick **All cost centers, including ones added later**.
   - To publish the model without giving anyone access yet, clear every box. Publishing doesn't
     need a cost center.
4. Select **Save draft**. The bar beside the button changes from **You have unsaved changes** to
   **Saved** and the time.

If you leave with unsaved changes, MOSAIC asks first. A draft with no environment or gateway is
saved as **Incomplete**.

## 4. Follow the draft

The draft doesn't do any of this for you. Each step has its own review:

1. **Deploy.** On the endpoint's page, select **Deploy model** and choose the same version. See
   [Deploy a new Azure model](../model-endpoints.md#deploy-a-new-azure-model). This is where quota
   and permission are checked, and where Azure charges can start.
2. **Publish.** Publish the deployment on the gateway from the draft. See
   [Publish your first model](first-model.md).
3. **Give access.** Add a grant for each cost center you ticked. Every cost center except General
   needs its Entra group set up first. See
   [Set up a cost center for a team](cost-center-for-a-team.md).

## Check that it worked

Open **Model discovery** again and select **Discover changes**. The version should show its
deployment, **Applied on 1 gateway**, and **By existing grants**.

## If something looks wrong

| What you see | What it means |
| --- | --- |
| **Discovery incomplete** | Azure answered only part of the read. The last complete read is still shown, and drafts can't be saved until a read completes. |
| **Not confirmed** under **Azure deployment** | A deployment could belong to more than one listed version. Check it in Azure. |
| **Out of date** under **Draft** | The version, gateway, environment or a chosen cost center changed since you saved. Check the draft and save it again. |
| **No longer listed** | Azure stopped listing the version. MOSAIC doesn't remove or replace deployments that use it. |
