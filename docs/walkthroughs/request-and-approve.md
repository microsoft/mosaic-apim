# Request access in the portal and approve it

[Walkthroughs](README.md) | [Approvals and notifications](../approvals-and-notifications.md) | [Grants and gateway access](../access.md) | [Workflow diagram](../workflows.md#request-access-and-make-it-effective)

In this walkthrough a person at Contoso finds a model in the portal and asks for it under the
Research cost center. An approver reviews the request and approves it, an administrator applies
the change to the gateway, and the person copies their connection details and makes a call.

Three things happen in order, and each one is separate: the request, the approval, and the gateway
apply. An approval saves a grant, which is permission for one person to call one exact model under
one cost center. The grant doesn't work until the model's plan is applied.

It takes about 15 minutes across the three people involved.

## Before you start

- The cost center exists, its Entra group is verified, and the model's access mode under it is
  **Request only**. See [Set up a cost center for a team](cost-center-for-a-team.md).
- The person asking is a member of the cost center's Entra group and can sign in to the portal.
  General, the built-in cost center, has no group to belong to.
- The approver is a MOSAIC administrator, or a point of contact for the cost center. A point of
  contact is a person an administrator has named as the cost center's technical or billing contact.
- An administrator is available to apply the gateway plan. A point of contact can approve, but
  can't apply.

## 1. Find the model in the catalog

The person asking does this in the portal.

1. Open **Catalog**. Use the search box, or the **Cost center** and **Resource type** filters, to
   find the model. The **Your access** column shows what's on offer.
2. Select **View options** on the model's row. A panel named for the model opens.
3. In **Access option**, choose the exact offering. The same model can be offered in more than one
   environment or pool, and each one is requested separately.
4. In **Cost center**, choose `Research`. The panel shows a **Request-only** badge.

If the badge reads **Automatic through your cost center**, the person already has the model and
there's nothing to request. If it reads **Not available**, the cost center doesn't offer it.

## 2. Send the request

1. Type a reason in the justification box. It's optional, and the approver reads it.
2. Select **Request access**.
3. If the panel offers **Continue request** instead, the administrators have published questions
   for this offering. Select it, then work through **Offering**, **Questions** and **Review** with
   **Next: Questions** and **Next: Review**, and finish with **Request access**. Don't put
   secrets, credentials or personal data in an answer.

The portal confirms that the request was submitted and links to **My requests**, where it's listed
as **Pending**. To take a request back before it's decided, select **Withdraw**.

## 3. Approve it as an administrator

1. In the console, open **Entitlements > Requests**. The button above the tabs shows how many
   requests are pending.
2. Select the request. The heading says who asked for what. Check the environment, the
   **Cost center**, **Why they need it** and any answers. Object IDs and sign-in details are under
   **Technical details**.
3. Select **Approve**. **Approve access request** opens.
4. If the request carries answers, the review has three steps: **Evidence**, **Grant** and
   **Confirm**. Read the recorded answers, then move on with **Next: Grant settings** and
   **Next: Confirm**.
5. Leave the limits empty to use the cost center's per-person defaults, or enter limits for this
   grant. Add a **Decision note** if you want one recorded.
6. Select **Approve and create grant**.

A banner says that the request was approved and that API Management is unchanged. To refuse a
request instead, select **Deny**, then **Deny request**.

## 4. Or approve it as a point of contact

A point of contact does this in the portal, not the console.

1. Open **Approvals**. The page appears once an administrator has assigned you to a cost center.
2. Choose `Research` under **Assigned cost center** and select the request in the
   **Approval queue**.
3. Read the requester, the justification and any recorded answers. **Boundary & effect** says what
   approving will do.
4. Enter a **Decision reason**. It's required.
5. Select **Approve resource access**, or **Deny request**.

The grant uses the cost center's per-person limits. A point of contact can't change them, can't
move the request to another cost center, and can't decide their own request.

## 5. Apply the change to the gateway

An administrator does this after either kind of approval.

1. In the console, open **Entitlements > Model access settings** and choose the model under
   **Published model**. After an administrator's approval, the link in the banner takes you there.
2. Select **Review model changes**. The review lists every grant and setting the plan will deploy
   for the model, including the new grant.
3. Select **Apply all pending changes** and wait for the run to finish.

For a model in a pool, apply the pool's plan from the pool's page. For an MCP server, apply its
plan from the **MCPs** page.

## 6. Get the connection details and make a call

The person who asked does this in the portal.

1. Open **My requests**. The request reads **Approved**, with a link to **My access**.
2. In **My access**, find the model. Its gateway state reads **Applied to APIM** once the plan is
   applied. Before that it reads **APIM changes pending**.
3. Select **View access**, choose the grant under **Grant**, and open **Connection details**. The
   panel shows the endpoint, the operation URLs, the Entra tenant, client ID and scope, the limits,
   and the cost center's `x-mosaic-cost-center` header with a curl sample.
4. Run the sample under **Get a token (Python)** to sign in and get a token.
5. Call the model with the token. Replace the placeholders with the values from the panel:

   ```bash
   curl "<endpoint>/openai/deployments/<deploymentName>/chat/completions?api-version=<api-version>" \
     -H "Authorization: Bearer $MOSAIC_ACCESS_TOKEN" \
     -H "x-mosaic-cost-center: RES-100" \
     -H "Content-Type: application/json" \
     -d '{"messages":[{"role":"user","content":"Hello"}]}'
   ```

The header is needed only when the person holds the same model under more than one cost center.

## Check that it works

- The call returns a completion.
- The response carries headers such as `x-mosaic-remaining-tokens` for each limit that applies.
- In the console, the grant under **Entitlements > Grants** reads **Applied**.

## If something's off

| What you see | Why, and what to do |
| --- | --- |
| The catalog shows **Not available** for the cost center | The offering isn't **Request only** under that cost center, the cost center's group isn't set up, or the person's token doesn't show them as a member. An administrator checks the cost center's **Resource access** and **Members** tabs. |
| The panel says a request is already open | A request for this offering under this cost center is already pending. Track it in **My requests**, or withdraw it. |
| The questions changed while the person was answering | The portal keeps the draft and asks them to reload and review. Nothing was submitted. |
| **Approve** is unavailable in the console | The request is no longer pending, or the offering is no longer available. |
| A person has no **Approvals** page | They aren't a point of contact for any cost center. An administrator assigns them from the cost center's **Overview** tab with **Edit points of contact**. |
| The request is approved but the call is refused | The plan may not be applied yet (step 5). If it is, the token may be for the wrong audience, or it may lack the cost center's group. Get a new token with the values from **Connection details**. See [Troubleshooting](../call-models-with-entra-tokens.md#troubleshooting). |

## Variations

- **A subscription key:** when both the model and the cost center allow keys, **Connection
  details** offers **Create key** and then **Show primary key**. The key belongs to this one grant.
- **Several requests at once:** in **Entitlements > Requests**, select **Bulk resource approval
  review**. See [Approve several requests](../approvals-and-notifications.md#approve-several-requests).
- **Approval by rule:** an approval policy can approve simple requests for you. See
  [Let a policy approve simple requests](#let-a-policy-approve-simple-requests).
- **Questions on the request:** author them under **Entitlements > Request form**. See
  [Governance questions](../access.md#governance-questions-on-access-requests).
- **No request at all:** set the model to **Automatic** for the cost center. See
  [Set up a cost center for a team](cost-center-for-a-team.md).

## Let a policy approve simple requests

An administrator can write down which answers are fine, so that a person doesn't have to read every
request. In this example Contoso approves production requests that use only public or synthetic data.

1. Under **Entitlements > Request form**, publish a form with a single-choice question such as
   `Data class`. A policy can check choices and acknowledgments. It can't check typed
   answers, and can approve a request without anyone reading them.
2. Open **Entitlements > Approval policies** and select **New approval policy**. Name it
   `Synthetic data in production`.
3. Beside **Which requests**, select **Edit**. Choose **Production** and **Models**, confirm that the
   policy may approve production access, and select **Done**.
4. Beside **Which answers are OK**, select **Edit**. Switch on `Data class`, choose
   `Public / synthetic`, and select **Done**.
5. Set at least one limit in **What they get**, and the approval hours and waiting time in
   **When it runs**.
6. Beside **Preview**, select **See**. Each waiting request shows what would happen and why. Nothing
   is approved.
7. Turn on the switch at the top, read the summary, and select **Turn on**. Then select **Save**.
8. If the evaluator at the top of **Approval policies** reads **Paused**, select
   **Resume evaluator**. No policy approves anything while it's paused.

To see a decision, open **Entitlements > Requests** and set **Request status** to **Approved**. The
request reads **Approved automatically** and lists the answers the policy checked. You still apply the
change to the gateway, as in step 5 above.

When you publish a new version of the form, requests sent on it wait for a person. Open the policy,
edit **Which answers are OK**, select **Use the new form**, and save.

## Good to know

- An approval isn't access. Until the plan is applied, the grant is saved but the gateway doesn't
  know about it.
- Under a custom cost center, a token must carry the cost center's group even for an approved
  grant. Approval doesn't add anyone to the group.
- Answers to questions are the requester's own statements. They don't prove identity, membership or
  permission, even when a policy checks them.
- A grant for an MCP server doesn't cover the models that server calls, and the reverse is also
  true.

The full reference is [Approvals and notifications](../approvals-and-notifications.md).
