# Remove someone from a cost center and revoke their access

[Walkthroughs](README.md) | [Removing a member](../cost-centers.md#removing-a-member) | [Keys](../cost-centers.md#keys) | [Workflow diagram](../workflows.md#remove-a-member-and-finish-credential-revocation)

In this walkthrough you take a person out of the Research cost center at Contoso and make sure
none of their credentials still work under it. A person can hold up to three kinds of access
under a cost center, and each one ends differently:

- Automatic access through the cost center's Entra group ends when their token no longer
  carries the group.
- A grant of their own, approved for them, also stops working with a token once the group is
  gone, but the grant itself stays until you revoke it.
- A subscription key on that grant keeps working until you revoke the grant and apply the
  change to the gateway. Removing the person from the group doesn't touch it.

The work takes about 15 minutes. The person's existing token can keep working after that, until it
expires.

## Before you start

- You're a MOSAIC administrator and can open the console.
- The API's identity has consent to remove members from the group. Without it the **Members** tab
  is read-only. Remove the person in Entra instead, then start at step 2. See
  [Optional cost-center group management](../deployment.md#optional-cost-center-group-management).
- You know whether other applications use the same Entra group. Removing the person changes the
  real group, so it can change their access elsewhere too.

## 1. Remove the person from the Entra group

1. In the console, open **Cost centers**, choose the cost center, and open its **Members** tab.
2. Find the person in the list of direct members. The list shows one page of up to 100 members at
   a time. Use **Next member page** to move through it.
3. Select **Remove** beside their name. **Remove real Entra membership** opens and names the person.
4. Read the two warnings, about tokens and about keys, then select **Remove from Entra group**.

The page reports that the directory was updated, and that propagation, token refresh and key
revocation are not confirmed by it. If it reports that the change is not confirmed, see
[If something's off](#if-somethings-off) before you try again.

## 2. Find what the person still holds

1. On the **Members** tab, under **After a membership change**, select **Review affected grants and
   individual keys**. **Entitlements > Grants** opens, filtered to this cost center.
2. Look for grants whose subject is the person you removed. A grant that MOSAIC has already
   handled says it was revoked when its subject left the cost center.
3. If the cost center shows a **Recheck pending** badge, MOSAIC couldn't finish checking the
   affected grants. Open the cost center and select **Check grants again**.

The team's Automatic grant belongs to the group, not to the person, so it isn't in this list as
theirs and needs no change. If the person has no grants of their own here, skip to step 4.

## 3. Revoke their own grants

1. Select one of the person's grants.
2. Open its more-actions menu and choose **Revoke**.
3. Repeat for each of their grants under this cost center.

A grant that was already applied to the gateway now reads **Revocation pending**. The message says
that API Management is unchanged. Until you apply, a key the person copied earlier may still work.

## 4. Apply the change to the gateway

Apply once for each model that had a grant revoked.

1. Open **Entitlements > Model access settings** and choose the model under **Published model**.
2. Select **Review model changes**. The review lists the person's grant as disabled, which revokes
   both its key and its token access.
3. Select **Apply all pending changes** and wait for the run to finish.

For a model in a pool, apply the pool's plan from the pool's page. For an MCP server, apply its
plan from the **MCPs** page.

## Check that it works

1. On the cost center's **Members** tab, select **Refresh members from first page** and confirm the
   person is gone.
2. In **Entitlements > Grants**, confirm that each of their grants reads **Revoked in last apply**
   and none reads **Revocation pending**.
3. Confirm that the cost center no longer shows **Recheck pending**.
4. If you can test with the person, have them sign in again and call the model under this cost
   center. A new token without the group is refused, and so is a revoked key.

Allow for the token they already had. A person's token normally lasts 60 to 90 minutes from the
time it was issued, and it keeps its group until it expires.

## If something's off

| What you see | Why, and what to do |
| --- | --- |
| **Remove** is unavailable | The API's identity has no consent to edit this kind of member, or an earlier change for the same person is still pending or unknown. Remove the person in Entra, or resolve the earlier operation first. |
| The page says the directory change is not confirmed | Entra refused or throttled the request, or the outcome is unknown. Don't assume it worked. Inspect the recorded operation on the **Members** tab. If the button now reads **Retrieve prior removal**, use it to pick up the same operation. |
| The person is still listed after you refresh | They may belong through a nested group. The **Members** tab can't remove an inherited membership. Review the parent group in Entra. |
| The person can still call with a token | Their token was issued before the removal and hasn't expired, or Entra hasn't passed the change on yet. If it continues, look for another group that makes them a member. |
| The person can still call with a key | The grant isn't revoked, or the model's plan isn't applied. Repeat steps 3 and 4. |
| **Recheck pending** stays after **Check grants again** | Membership couldn't be verified, or the model was busy with another apply. The affected grants are left out of applies until the check completes. Try again when the other apply has finished. |

## Variations

- **The person was removed in Entra, not in MOSAIC:** MOSAIC doesn't watch the directory. Open the
  cost center's **Overview** tab, select **Recheck individual grant and key eligibility**, then
  carry on from step 2.
- **An application or a managed identity:** the steps are the same. A managed identity can keep a
  cached token for around 24 hours, and its membership change can take several hours to count.
- **Keep the person, drop one model:** this works only for a model the person holds through a
  grant of their own. Leave the group alone, revoke that one grant and apply the model's plan. If
  the model's access mode is **Automatic**, they still get it through the cost center's group
  grant, and revoking their own grant changes nothing. Automatic access covers every member, so to
  exclude one person, change the model to **Request only** and grant the others one at a time.
- **End key use for the whole cost center:** edit the cost center and turn **Keys allowed** off.
  Affected keys are suspended at the next apply.
- **Bring the person back:** add them on the **Members** tab, then select **Re-enable** on a grant
  and apply. See [Set up a cost center for a team](cost-center-for-a-team.md).

## Good to know

- Removal isn't an instant cut-off. MOSAIC can't recall a token that Entra has already issued.
- A key is a credential that anyone holding it can use. It doesn't expire because its owner left a
  group. Only the revoke and the apply end it.
- Removing a member never rebuilds the team's Automatic grant, and nobody else is affected.
- Deleting a key in the portal and removing a member are separate actions. One doesn't do the
  other.
- Removing someone from one cost center leaves their grants under other cost centers, including
  General, as they were.

The full reference is [Removing a member](../cost-centers.md#removing-a-member).
