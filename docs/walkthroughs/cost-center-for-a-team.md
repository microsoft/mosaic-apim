# Set up a cost center for a team

[Walkthroughs](README.md) | [Cost centers](../cost-centers.md) | [Grants and gateway access](../access.md) | [Workflow diagrams](../workflows.md#set-up-an-entra-backed-cost-center)

In this walkthrough you create a cost center named Research for a team at Contoso, tie it to a
Microsoft Entra security group, add the team, and give every member one model without a request.
A cost center is the team, project or budget line that pays for AI. Its Entra group decides who
belongs to it, and its resource access decides which models and MCP servers those people get.

It takes about 20 minutes of work. A new member's first call can take longer, because Entra has to
pass the membership on and the member needs a new token.

## Before you start

- You're a MOSAIC administrator and can open the console.
- The model is published through a managed gateway. See
  [Publish your first model and make a first call](first-model.md).
- The model accepts Microsoft Entra tokens from callers. Open **Entitlements > Model access
  settings**, choose the model under **Published model**, and confirm that **Microsoft Entra bearer
  tokens** is on. Automatic access can't be chosen without it.
- You have an Entra security group for the team, or MOSAIC is allowed to create one. An existing
  group must be an ordinary cloud-managed security group with assigned membership. It can't be
  mail-enabled, role-assignable, dynamic, or managed on-premises, and it can belong to only one
  cost center.
- To create a group or add members from MOSAIC, the API's identity needs optional directory
  consent. See [Optional cost-center group management](../deployment.md#optional-cost-center-group-management).
  Without it you can still attach a group and manage its members in Entra.

## 1. Create the cost center

1. In the console, open **Cost centers** and select **New cost center**.
2. Under **Center details**, enter a **Name**, such as `Research`, and a **Code**, such as
   `RES-100`. Calls and reports use the code. It can hold 1 to 64 letters, digits, dots, hyphens and
   underscores.
3. In **Owners**, enter the email addresses of the people responsible for the spend. These are
   contacts only. They don't become members or group owners.
4. Leave **Keys allowed** on if members with their own grants may use subscription keys.

Stay in this editor for the next two sections. Nothing is saved yet.

## 2. Bind the Entra group

Under **Entra group setup**, choose one of these:

1. **Attach existing group** if the team already has a group. Type its name in **Find Entra
   security group**, pick it from the results, and tick the acknowledgment below it. The
   acknowledgment says that membership edits change the real group and can affect other
   applications that use it.
2. **Create with MOSAIC** if there's no group yet. Enter a **New group display name**, or leave it
   blank to use the cost center's name. The preview shows what MOSAIC will create: a security group
   with assigned membership, owned by the API's service principal, with no members.
3. **Finish setup later** if you don't have consent yet. The cost center is saved, but nobody can
   use it until a group is verified.

To see what the API's identity is allowed to do, expand **Directory capabilities and optional
permissions**. The check reads permissions and changes nothing.

## 3. Choose what the team gets

An access mode says how members get one exact offering: a published model, a model in one pool, or
an MCP server.

1. Scroll to **Resource access** and find the model. **Filter resource offerings** narrows the
   list.
2. Select the model and set its access mode to **Automatic**. Every member then gets the model
   through one group grant, with no request and no approval.
3. For anything the team should ask for one person at a time, choose **Request only**. Anything you
   leave alone stays **Not available** under this cost center.
4. Select **Create cost center**.

MOSAIC saves the cost center first and then verifies or creates the group. When that succeeds, the
cost center's badge reads **Group ready**. If it reads **Setup required**, see
[If something's off](#if-somethings-off).

## 4. Add the team

1. Open the cost center and select its **Members** tab. It lists the group's real direct members,
   read from Entra. An attached group keeps the members it already had.
2. Under **Add directory member**, keep **Directory identity type** on **People**.
3. Type at least two characters of the person's name in **Find directory member** and pick them
   from the results.
4. Select **Add to Entra group**.

The page reports that the directory was updated and that propagation and a token refresh are still
pending. Repeat for each person. Adding a member writes to Entra only. It creates no grant and no
key for that person, and it changes nothing in API Management.

## 5. Review and apply the gateway plan

Saving the access mode records what you want. The gateway doesn't act on it until you apply the
model's plan.

1. Open the cost center's **Resource access** tab and select the model. It shows a **Managed
   automatic group grant** and that grant's state, which isn't **Applied** yet.
2. Select **Review resource configuration and plan/apply**. For a model this opens **Entitlements >
   Model access settings** with the model chosen.
3. Select **Review model changes**. The review lists every grant and setting the plan will deploy
   for this model, including the Research group's grant.
4. Select **Apply all pending changes** and wait for the run to finish.

A model in a pool is applied from its pool's page, and an MCP server from the **MCPs** page. The
link in step 2 takes you to the right place. You apply once for each offering you changed, not
once for each member.

## 6. Check that it works

1. Back on the **Resource access** tab, confirm that the model's group grant now reads **Applied**.
2. Ask a member to sign in to the portal and open **My access**. The model is listed as
   **Automatic through your cost center**.
3. Have them select **View access**, choose the grant, and open **Connection details**. The panel
   shows the endpoint and, under **Get a token (Python)**, a sample that signs them in.
4. Have them get a new token and call the model. See
   [Call a published model with an Entra token](../call-models-with-entra-tokens.md#get-a-token).

A token issued before the person joined the group doesn't carry the group, so the call is refused
until they get a new one.

## If something's off

| What you see | Why, and what to do |
| --- | --- |
| **Automatic** can't be chosen for a model | The model doesn't accept Entra tokens from callers. Turn on **Microsoft Entra bearer tokens** in **Model access settings**, select **Save access settings**, apply the model's plan, and come back. |
| The cost center reads **Setup required** | The group isn't verified. It may be an unsupported type, already bound to another cost center, or MOSAIC lacks consent to create it. Read the message on the **Overview** tab, then select **Finish group setup**. |
| A warning says the creation outcome is unknown | The request may have reached Entra. Don't create another cost center or group. Inspect the saved cost center's recorded operation, and look in Entra if it can't be recovered. |
| **Add to Entra group** is unavailable | The API's identity has no consent to edit members, so the **Members** tab is read-only. Add the person to the group in Entra, or grant the optional consent. |
| The model shows no managed group grant | The group wasn't verified when you saved. Finish group setup, then refresh. |
| A member's call is refused | Check that the plan is applied, then have them get a new token. If they belong to too many groups, Entra leaves the group list out of the token and the gateway can't confirm membership. See [Access through a security group](../call-models-with-entra-tokens.md#access-through-a-security-group). |

## Variations

- **Approval for each person:** set the model to **Request only**, then follow
  [Request access in the portal and approve it](request-and-approve.md).
- **Let the team's leads approve:** under **Points of contact** in the new cost center editor,
  add a **Technical POC** or **Billing POC**. They can then decide requests for this cost center in
  the portal.
- **Let people ask to join:** edit the cost center and, under **Portal publication**, turn on
  **Discoverable in My cost centers**. Membership requests must also be allowed in the console's
  settings for cost centers. See
  [My cost centers and self-service settings](../cost-centers.md#my-cost-centers-and-self-service-settings).
- **Limits and budgets:** see [Limit how fast and how much someone can call](grant-limits.md),
  [Cap a team's monthly spend](shared-budget.md) and
  [Give each person a monthly budget by role](role-budgets.md).
- **An application or agent as a member:** see
  [Give an application or an agent access to a model](app-or-agent-access.md).

## Good to know

- Membership lives in Entra. Adding or removing someone through MOSAIC changes the real group, so
  prefer a group that only this cost center uses.
- Automatic access gives no key. Members call with their own Entra token.
- General, the built-in cost center, needs no group. Azure Government offerings aren't part of
  this workflow.
- Deleting a cost center doesn't delete its Entra group.

The full reference is [Cost centers](../cost-centers.md#set-up-cost-centers).
