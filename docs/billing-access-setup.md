# Let MOSAIC read your AWS or Google bill

[Documentation](README.md) | [Pricing](pricing.md#billing-data-import-review-publish)

This guide gives MOSAIC read-only access to one AWS cost export or one Google billing table, so that it can
fetch each month's bill and suggest prices from it. MOSAIC signs in with its own Azure identity. No AWS or
Google key is made, and MOSAIC stores nothing that could be used to sign in.

> **Not proven yet.** The setup files are tested against a pretend AWS and Google, never against real accounts.
> Try them where a mistake does no harm. [What a first run has to show](verification.md#billing-connections)
> says how to help.

You need someone who can register an application in Microsoft Entra ID and set a value on MOSAIC's API, and
an administrator of the AWS account or the Google Cloud project that holds the bill.

## What you are allowing

| | AWS | Google |
| --- | --- | --- |
| MOSAIC's API can | List and read the files in one folder of one S3 bucket | Read one BigQuery table, and run queries in its project, which the project pays for |
| It can't | Read another folder or bucket, change or delete anything, see your resources, or call a model | Read your other tables, change anything, or see the billing account |
| Who can use it | Only the managed identity of MOSAIC's API. Nobody else in your tenant | The same |
| For how long | Each sign-in lasts an hour. Access stays until you [undo it](#undo-it) | The same |

A bill shows what every team spends, by account and service. The export has all of that, so use a folder or a
table for this only, and leave out what MOSAIC doesn't need.

## 1. Register an application in Microsoft Entra ID

The application is only a name that MOSAIC and AWS or Google agree on. It needs no secret, no certificate and no
permissions. One registration can serve both.

1. In the [Microsoft Entra admin center](https://entra.microsoft.com), go to **App registrations** > **New
   registration**. Name it `MOSAIC billing`, keep it to this organization only, and register.
2. Go to **Expose an API**. Next to **Application ID URI**, select **Add**, accept the suggested
   `api://<application ID>`, and save. Copy it.
3. Under **Manifest**, check that `requestedAccessTokenVersion` is `null` or `1`. AWS doesn't compare the audience of
   a version 2 token, so MOSAIC refuses to sign in to AWS with one, and the setup files here are written for version 1.
   On a new registration, set it before you go on. **Don't change it on one that's already in use:** see below.
4. Under **Enterprise applications**, check that `MOSAIC billing` is listed. If it isn't, run
   `az ad sp create --id <application ID>`.

**Using a registration you have.** One for [renewing Bedrock
keys](model-endpoints.md#renew-a-bedrock-key-automatically) fits, and then AWS needs no second audience. One for Anthropic
or OpenAI doesn't, because those need version 2 tokens.

**If yours gives version 2 tokens and something uses it already,** leave it as it is. Changing the version changes the
issuer and the audience of its tokens, so every provider that trusts them now would refuse the next sign-in. If that's
Google, MOSAIC's next fetch fails. Instead:

- **Make a separate version 1 registration for AWS** (easiest). **Leave `MOSAIC_BILLING_FEDERATION_AUDIENCE` as it is,**
  because Google goes on using it. Use the new application ID URI in two places only: as `Audience` in the
  [AWS stack](#give-mosaic-access), and as **OIDC Audience** on the AWS connection, where it wins over the setting.
- **Or move Google to version 1 first.** Run [the Google script](#give-mosaic-access-1) with a `POOL` and an
  `ACCOUNT_NAME` of its own, change the registration to version 1, and enter what the script printed on the Google
  connection. Azure can go on giving the old kind of token for up to a day, so fetch nothing until **Check access**
  passes. Then undo the old setup.

## 2. Tell MOSAIC about it

**Skip the setting if you just made a separate registration for AWS and Google already works.** Changing it would break
Google's next fetch. You still need the two IDs at the end of this step.

Otherwise, set `MOSAIC_BILLING_FEDERATION_AUDIENCE` on MOSAIC's API to the application ID URI:

- **azd:** run `azd env set MOSAIC_BILLING_FEDERATION_AUDIENCE api://<application ID>`, then provision.
- **Terraform:** set `billing_federation_audience`, then plan and apply.

**If MOSAIC is already running, provisioning with azd puts placeholder images back.** Afterward, deploy the real API,
console and portal images again, as [When provisioning is required](upgrades.md#when-provisioning-is-required) says. Or
don't provision now: run the `azd env set`, and add the same value to the API web app's settings yourself. Do both,
because a value that's only in the web app's settings is removed the next time you provision.

Then note two IDs for the next step. Neither is a secret:

- the **tenant ID**, from the Entra overview page;
- the **object (principal) ID** of MOSAIC's API, from the API web app's **Identity** page in the Azure portal. It
  isn't an application ID.

Now follow [AWS](#aws), [Google](#google) or both.

## AWS

### Turn on the export

In the AWS account that pays the bill, open **Billing and Cost Management** > **Data Exports** and create a
**Standard data export**:

| Setting | Choose |
| --- | --- |
| Table | CUR 2.0 |
| Time granularity | **Daily**, or **Monthly** for a large account |
| Compression and format | **gzip – text/csv**, or **Parquet**. MOSAIC can't read zip |
| File versioning | **Overwrite existing data export file** |
| S3 bucket and prefix | A folder used for nothing else, such as `billing/mosaic` |
| Export name | Any name. You enter it in MOSAIC too |

AWS refreshes the export at least once a day. Its guide doesn't say whether a new export has earlier months, so
expect the first full month to be the one after you make it.

**If your bill is large:** MOSAIC reads at most 15 MiB and 100,000 rows for a month. An export made with the AWS CLI
can leave rows out with a `WHERE` in its query, for example by `line_item_product_code`. First look in Cost Explorer
at which services your models are billed under, because AWS's guide doesn't list the codes for every provider's
models. Keep [the columns MOSAIC needs](pricing.md#supported-files-and-limits).

If your models run in AWS GovCloud (US), use the standard account that's linked to it. AWS shows billing
[only there](pricing.md#connections-and-least-privilege).

### Give MOSAIC access

[`infra/billing-access/aws/mosaic-billing-reader.yaml`](../infra/billing-access/aws/mosaic-billing-reader.yaml) is a
CloudFormation template. It makes one role and, if needed, one identity provider. Create the stack in the account
that owns the bucket, in the console or in AWS CloudShell:

```bash
aws cloudformation deploy \
  --stack-name mosaic-billing-reader \
  --template-file mosaic-billing-reader.yaml \
  --capabilities CAPABILITY_NAMED_IAM \
  --parameter-overrides \
    EntraTenantId=<tenant ID> \
    MosaicObjectId=<object ID of MOSAIC's API> \
    Audience=api://<application ID> \
    BucketName=<bucket> \
    ExportFolder=<folder, such as billing/mosaic> \
  --no-execute-changeset
```

That only prepares the change, so you can read it. To make it, run the same without `--no-execute-changeset`.

- **`Audience`** is what MOSAIC signs in to AWS with: the value of `MOSAIC_BILLING_FEDERATION_AUDIENCE`, or the separate
  registration's URI if you made one for AWS.
- **If the export is encrypted with a KMS key of your own,** add `KmsKeyArn=<key ARN>`. MOSAIC may then use the key to
  read files from S3, and for nothing else.
- **If the account already has an identity provider for your tenant,** AWS refuses a second one. That's so if MOSAIC
  renews Bedrock keys there. Add
  `ExistingProviderArn=arn:aws:iam::<account>:oidc-provider/sts.windows.net/<tenant ID>/`, with the `/` at the end.
  If that provider doesn't list your audience yet, add it:

  ```bash
  aws iam add-client-id-to-open-id-connect-provider \
    --open-id-connect-provider-arn arn:aws:iam::<account>:oidc-provider/sts.windows.net/<tenant ID>/ \
    --client-id api://<application ID>
  ```

- **Never use the role that renews a Bedrock key.** MOSAIC refuses it, because that role can call models.

### Connect it in MOSAIC

Go to **Pricing** > **Billing data** > **New billing connection** and choose AWS:

| Field | Value |
| --- | --- |
| IAM Role ARN | `RoleArn` from the stack's outputs |
| S3 CUR Bucket | The bucket |
| S3 Prefix | The folder, as you gave it to the template |
| Export name | The export's name |
| AWS Region | The bucket's region |
| OIDC Audience | Leave empty. If you made a separate registration for AWS, enter its application ID URI, the same as the stack's `Audience` |
| External ID and the credential | Leave empty |

Then go to [Check it](#check-it-and-choose-a-day).

## Google

### Turn on the export

In the [Google Cloud console](https://console.cloud.google.com), go to **Billing** > **Billing export** > **BigQuery
export**, and turn on **Detailed usage cost**. Use a dataset for this only.

**Choose the dataset's location with care.** You can't change it later:

- In a multi-region, **US** or **EU**, Google adds costs from the start of the month before. That can take up to
  five days.
- In a single region, the data starts on the day you turn the export on.

The first data can take a few hours. The table is then called `gcp_billing_export_resource_v1_<billing account ID>`.

### Give MOSAIC access

[`infra/billing-access/gcp/setup.sh`](../infra/billing-access/gcp/setup.sh) makes a service account without a key, lets
only MOSAIC's identity use it, and lets it read the one table. Open Cloud Shell, upload the file, and run:

```bash
TENANT_ID=<tenant ID> \
APP_ID_URI=api://<application ID> \
MOSAIC_OBJECT_ID=<object ID of MOSAIC's API> \
TABLE=<project>.<dataset>.<table> \
bash setup.sh
```

That only shows what it would do. To do it, run the same with `bash setup.sh --apply`. At the end it prints what to enter
in MOSAIC. If a step fails, run it again: it goes on from what it made.

**What it makes is for one table and one MOSAIC installation.** Before it grants anything, it looks at the pool, the
provider and the service account, and at what they may do in the project, the dataset and the table. It says what it
found and grants nothing if one of them:

- is deleted or turned off,
- is for another tenant, audience, identity or table,
- can be used by anything else, such as through a key, another provider, or signing keys someone uploaded, or
- may do anything the script didn't allow, such as change the table.

Then:

- **For a second installation or another table,** add `POOL=<another name>` and `ACCOUNT_NAME=<another name>`.
- **For a pool or a provider you deleted,** use another name, or bring it back with the command it prints. Google keeps
  the name for about 30 days.

Don't add another provider to the pool, or give the account anything else. Google knows an identity by the pool and not
by the provider, so [it advises one provider in each
pool](https://docs.cloud.google.com/iam/docs/best-practices-for-using-workload-identity-federation). To look at any time
without changing anything, run `bash setup.sh --check` with the same values.

**What the script can't see,** so ask whoever manages the project if the account or the pool has been there for a while:

- What the account or the pool may do on anything but this project, dataset and table, such as another table.
- Roles they get from a folder, from the organization, or through a group.
- Who may use every service account in the project, because of a role on the project itself.

### Connect it in MOSAIC

Go to **Pricing** > **Billing data** > **New billing connection**, choose Google, and enter the five values that the
script printed. Enter the dataset's location as **BigQuery Location**. Leave the credential empty.

## Check it, and choose a day

Choose **Check access** on the connection. It signs in, finds the export and changes nothing. AWS counts a few
requests, which cost a fraction of a cent. Google's check is free. Fetching a month reads the export's files, or runs
one query, which Google charges for once the account has used its free amount for the month.

To fetch each month by itself, turn on the connection's schedule. **A month's bill can still change after it ends**, so
don't pick the first days:

- **AWS** says it may update the last month's export for two weeks. Day 16 or later is safe.
- **Google** names no day, and promises none for the export. Day 10 is a fair start.

If you fetch sooner, fetch the month again later. MOSAIC then makes a new draft, and never changes a price you
approved. A scheduled fetch only makes a draft too. Nothing changes until you choose **Publish rates**.

## If MOSAIC runs in Azure Government

This sign-in and the bill then cross between Azure Government and commercial AWS or Google. MOSAIC doesn't stop
you. Check that your rules allow it. It hasn't been tested from there.

## If it doesn't work

**Check access** says what failed.

| It says | What to check |
| --- | --- |
| `MOSAIC_BILLING_FEDERATION_AUDIENCE` isn't set, or can't be used | [Step 2](#2-tell-mosaic-about-it) |
| Microsoft Entra gave MOSAIC no token | The application is listed under **Enterprise applications** |
| Microsoft Entra gave MOSAIC a version 2 token | The manifest, in [step 1](#1-register-an-application-in-microsoft-entra-id) |
| AWS `InvalidIdentityToken` | The account has an identity provider for your tenant, with the `/` at the end, and it lists your audience |
| AWS `AccessDenied` at sign-in | The object ID and the audience in the stack's parameters. The audience is the connection's **OIDC Audience** if it has one, and otherwise the setting |
| AWS `AccessDenied` for S3 | The bucket and the folder match in the export, the stack and MOSAIC. With a KMS key, the key's own policy allows the role |
| Google's token exchange failed | The tenant ID, the audience and the object ID that you gave the script. Google needs the issuer to match the token exactly, and Entra can write it with a `/` at the end. If so, add the `/` to the provider's issuer |
| `setup.sh` granted nothing | What it lists. [Give MOSAIC access](#give-mosaic-access-1) says what to do about each |
| Google service account impersonation failed | The script finished, and a minute has passed |
| BigQuery denied access | The table's name, and the project in **BigQuery Project ID** |
| BigQuery's query exceeds `maximumBytesBilled` | The connection's own limit, which you can raise. Google charges by what a query reads |
| The month is too large, or has too many rows | MOSAIC's [limits](pricing.md#supported-files-and-limits), and for AWS [what to do about a large bill](#turn-on-the-export) |

## Undo it

First delete the connection in MOSAIC. Then:

**AWS.** Delete the stack. That removes the role, and MOSAIC can't sign in any more. The identity provider stays,
because another role may use it, such as one that renews a Bedrock key. If none does, delete it in IAM. The export and
its files stay until you delete them.

**Google.** In Cloud Shell, run the script with `--check` and exactly the values you set it up with. If you gave a `POOL`
and an `ACCOUNT_NAME`, give them again. Without them, the script looks at the setup with the usual names, which can be
another installation's:

```bash
TENANT_ID=<tenant ID> APP_ID_URI=api://<application ID> MOSAIC_OBJECT_ID=<object ID of MOSAIC's API> \
TABLE=<project>.<dataset>.<table> bash setup.sh --check
```

It changes nothing. **At the end it shows the commands to run, with the names it just checked,** so you have none to
fill in:

- **If the pool, the provider and the account are each "this script's own, with nothing added",** it shows how to undo all
  of it. Run the first command, which stops MOSAIC. Before you run the others, ask whoever manages the project whether
  anything else uses the account or the pool. The check [can't see everything](#give-mosaic-access-1).
- **If it found something else,** it says what, and shows one command at most. That one takes away MOSAIC's permission and
  leaves the rest. Don't delete the account or the pool before you know what else uses them, because deleting them
  would stop that too.

**Microsoft Entra ID.** Clear `MOSAIC_BILLING_FEDERATION_AUDIENCE` unless the other cloud's connection still uses it.
Delete the application if nothing else uses it. Renewing Bedrock keys may.

## Where this comes from

Read on 29 and 31 December 2026:

- AWS: [creating an export](https://docs.aws.amazon.com/cur/latest/userguide/dataexports-create-standard.html),
  [where it's delivered](https://docs.aws.amazon.com/cur/latest/userguide/dataexports-export-delivery.html),
  [its query](https://docs.aws.amazon.com/cur/latest/userguide/dataexports-data-query.html), and the
  [identity provider](https://docs.aws.amazon.com/AWSCloudFormation/latest/TemplateReference/aws-resource-iam-oidcprovider.html)
  and [role](https://docs.aws.amazon.com/AWSCloudFormation/latest/TemplateReference/aws-resource-iam-role.html) in
  CloudFormation, [its patterns](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/cfn-regexes.html), and
  [access to one folder](https://docs.aws.amazon.com/AmazonS3/latest/userguide/walkthrough1.html).
- Google: [signing in from Azure](https://docs.cloud.google.com/iam/docs/workload-identity-federation-with-other-clouds),
  [pools](https://docs.cloud.google.com/iam/docs/reference/rest/v1/projects.locations.workloadIdentityPools),
  [providers](https://docs.cloud.google.com/iam/docs/reference/rest/v1/projects.locations.workloadIdentityPools.providers) and
  [one in each pool](https://docs.cloud.google.com/iam/docs/best-practices-for-using-workload-identity-federation),
  [exporting the bill](https://docs.cloud.google.com/billing/docs/how-to/export-data-bigquery),
  [access to a table and a dataset](https://docs.cloud.google.com/bigquery/docs/control-access-to-resources-iam) and
  [how a dataset lists it](https://docs.cloud.google.com/bigquery/docs/reference/rest/v2/datasets).
