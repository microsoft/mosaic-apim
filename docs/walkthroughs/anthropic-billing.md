# Bring Anthropic's billing figures into MOSAIC

[Walkthroughs](README.md) | [Pricing](../pricing.md#anthropic-let-mosaic-fetch-a-month) | [Endpoints](../model-endpoints.md#sign-in-to-anthropic-without-a-key)

In this walkthrough you connect MOSAIC to one workspace of your Anthropic organization, fetch last month's usage and
cost, and review what it makes of them. No rate changes until you publish it.

The connection has been tested only against stand-ins for Anthropic and Microsoft Entra, not a real organization.

## Before you start

- You're a MOSAIC administrator.
- Someone with the **admin** role in your Anthropic organization can work in the Claude Console with you.
- Someone can create an app registration in Microsoft Entra, unless a gateway of yours already signs in to Anthropic
  without a key. Then you can use the same one.
- The workspace has usage in a month that has ended, from January 2026 on.

## 1. Choose how MOSAIC gets the figures

1. Open **Pricing**, then **Billing data**, and select **New billing connection**.
2. In **Billing provider**, choose **Anthropic (Claude API)**.
3. Read **What each way means**. Both ways give the same figures:

| Choose | If |
| --- | --- |
| **You export a file and upload it** | MOSAIC should have no access at Anthropic. Select **Import billing file** and follow [the upload's steps](../pricing.md#anthropic-export-a-month-and-upload-it) instead of the rest of this page. |
| **MOSAIC fetches them** | You accept that MOSAIC's API can get a short-lived token that can manage your whole Anthropic organization. Anthropic has no token that can only read these reports. |

If MOSAIC runs in Azure Government, the page says that the sign-in and the reports leave it. If the page can't tell
where MOSAIC runs, it says that instead.

## 2. Let MOSAIC's API sign in

Keep the page open, and open **How to set this up in the Claude Console**. It shows the object ID to copy.

1. In Microsoft Entra, create an app registration that stands for Anthropic, set to version 2 tokens. Copy its
   application ID URI and its client ID.
2. In the Claude Console, open **Workload identity**, choose **Connect workload** > **Microsoft Entra**, and pick
   version 2 as the token issuer. Then edit the issuer so that it accepts tokens that last 24 hours.
3. Create a service account with the **admin** role, and add it to the workspace.
4. Create a rule for that service account, for billing only:
   - **Object ID**: the one from MOSAIC's page. Without it, every identity in your tenant could manage your Anthropic
     organization.
   - **Audience**: the app registration's client ID.
   - **Scope**: `org:admin`.
   - **Token lifetime**: 10 minutes.

Don't use a rule that a gateway signs in with. MOSAIC refuses it.

## 3. Create the connection

1. Give it a name, such as `Claude, production workspace`.
2. Enter the organization ID, the workspace ID, the rule's ID and the application ID URI. None of them is secret.
3. To have it run by itself, select **Fetch last month's figures every month**. Keep day 8, because Anthropic can correct
   a month for about a week after it ends.
4. Select **Create connection**.

## 4. Check it, then fetch a month

1. In **Connected billing sources**, select **Check access** beside the connection. MOSAIC signs in and asks each report
   for one row.
2. Set **Source month to fetch**, then select **Fetch month**. It can take up to two and a half minutes.
3. In **Billing runs & draft reviews**, open the month with **Review & publish**. The review also shows
   [Anthropic's figures beside MOSAIC's](../pricing.md#anthropic-export-a-month-and-upload-it).

If the check fails, look at the **Workload identity** page's authentication history in the Claude Console. Anthropic gives
the reason only there. The usual ones are the 24-hour setting, the object ID and the audience.

**Check that it worked:** the connection says **Ready**, and the month is in **Billing runs & draft reviews**, ready
for review. **Prices** is unchanged until you publish.

## To stop it

Archive the rule in the Claude Console. That takes the access away. Deleting the connection in MOSAIC only stops MOSAIC
from asking. Months it fetched stay.
