# Review the weekly price refresh

[Walkthroughs](README.md) | [Pricing](../pricing.md#weekly-refresh) | [Development](../development.md#branches-and-merging)

In this walkthrough you check the pull request that brings in Azure's latest public prices, merge
it, and see what to do about models MOSAIC doesn't price yet.

Merging changes no installation: an administrator still has to
import the package, or upgrade.

## Before you start

- You're a maintainer of MOSAIC's repository.
- The **Price catalog refresh** workflow has run. It runs on Mondays. To run it now, open
  **Actions**, select **Price catalog refresh**, then **Run workflow** on `development`.

## 1. Open the pull request

Look for **Refresh the Azure price catalog**. If it isn't there, open the latest run:

| The run says | What to do |
| --- | --- |
| Azure's prices and meters match `development` | Nothing. There's no pull request this week. If an earlier one was still open, the run closed it and deleted its branch, because Azure no longer lists what it proposed. |
| The pull request is out of date, and has commits this workflow didn't make | Close it, or keep only those commits. Don't merge its prices: Azure no longer lists them. |
| The branch is ready, but GitHub Actions couldn't open the pull request | Select the link in the run's summary, then **Create pull request**. The summary holds the description. The next run copies it into the pull request. |
| Nothing was written | The read failed or looked wrong. Run the workflow again. If it reports many prices no longer listed, check the Azure pricing page before you accept a large change. |
| The branch has commits this workflow didn't make, which includes **Update branch** and any other merge | Merge or close the open pull request and delete its branch, then run the workflow again. |

If CI hasn't run on the latest commit, close the pull request and reopen it. GitHub doesn't start CI
for a branch that a workflow pushed.

## 2. Check the rates that moved

The **Rates** table has a row for each price that changed, with the regions it covers.

1. Compare each changed rate with the
   [Azure OpenAI pricing page](https://azure.microsoft.com/pricing/details/cognitive-services/openai-service/),
   or the publisher's own page there.
2. Look at **Move**. A change of 1,000 times, or close to it, is a change of unit and not of price.
   Don't merge it.
3. **New** with **No price** before it means Azure added a region, which is the usual change.
4. Read **Check these**, if it's there. It lists prices Azure stopped listing, whose last price is
   kept, and replacements that Azure dated earlier than expected.

## 3. Look at the new meters

**New meters no definition reads** is how you notice a new model. Nothing about them is priced, and
merging doesn't change that.

- If one belongs to a model people use, add a definition for it in its own pull request. See
  [Adding a model](../pricing.md#adding-a-model).
- If not, there's nothing to do. It won't be listed as new again.

## 4. Merge it

1. If the changed rates or dates show in the pricing screenshots the description names, regenerate
   them, as [AGENTS.md](../../AGENTS.md) describes. Do it in a separate pull request: the workflow
   won't replace a branch that holds someone else's commits.
2. Merge once CI passes.

## 5. Use the prices in an installation

The prices ship with the next release, and are
[signed and published](../development.md#publish-signed-prices) when it reaches `main`. After that, an
administrator can [check for them](../pricing.md#check-for-new-prices) without upgrading. To use them
sooner, import [the package](../pricing.md#the-published-package):

1. Download `catalog/public-catalog.json` from `development`. This copy isn't signed.
2. In the console, open **Pricing**, then **Public catalog**. Select **Update prices**, then **From a file**.
3. Review the changes, choose the date they start, and select **Use these prices**.

**Check that it worked:** **Where prices come from** shows the day of the refresh, and
**Prices** shows the new rates from the date you chose. Manual and billing-derived prices are
unchanged.
