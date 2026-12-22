# Set up Google Cloud for Vertex AI

[Documentation](README.md) | [Model endpoints](model-endpoints.md#google-vertex-ai) | [FAQ](faq.md)

This guide gets a Google Cloud project ready so that MOSAIC's gateway can call Gemini without a
stored key. The gateway proves who it is with its Azure identity, and Google gives it a token that
lasts an hour.

> MOSAIC can't publish Vertex AI models yet. Apply stays off until the sign-in has been
> [proven on a real gateway](verification.md#models-outside-azure). You can do this setup first.

You need someone who can create Google Cloud projects and billing budgets, and someone who can
register an application in Microsoft Entra ID.

## What you'll have at the end

| Value | Looks like | Where it's used |
| --- | --- | --- |
| Google project ID | `contoso-gemini` | MOSAIC |
| Google service account | `mosaic-gateway@contoso-gemini.iam.gserviceaccount.com` | MOSAIC |
| Google identity provider | `//iam.googleapis.com/projects/123456789/locations/global/workloadIdentityPools/mosaic/providers/azure` | MOSAIC |
| Microsoft Entra application ID URI | `api://00000000-0000-0000-0000-000000000000` | MOSAIC and Google |

None of these is a secret.

## 1. Create the project and cap what it can spend

1. In the [Google Cloud console](https://console.cloud.google.com), create a project used for
   nothing else, and link it to a billing account.
2. Under **Billing** > **Budgets & alerts**, add a budget for this project, with email alerts at 50%,
   90% and 100%.

A budget that only sends alerts **doesn't stop spending**. If Google offers a spend cap for this
service when you create the budget, choose it. Otherwise lower the project's Vertex AI request quotas
under **IAM & Admin** > **Quotas**. MOSAIC's own token limits and budgets apply too, once the model is
published.

## 2. Turn on the APIs

Open Cloud Shell in that project and run:

```bash
gcloud services enable aiplatform.googleapis.com iam.googleapis.com \
  cloudresourcemanager.googleapis.com iamcredentials.googleapis.com sts.googleapis.com
```

## 3. Create an application in Microsoft Entra ID

This application is only a name that Azure and Google agree on. It needs no secret, no certificate
and no permissions.

1. In the [Microsoft Entra admin center](https://entra.microsoft.com), go to **App registrations** >
   **New registration**. Name it `MOSAIC to Google`, keep it to this organization only, and register.
2. Go to **Expose an API**. Next to **Application ID URI**, select **Add**, accept the suggested
   `api://<application ID>`, and save. Copy it.
3. Under **Enterprise applications**, check that `MOSAIC to Google` is listed. If it isn't, run:

   ```powershell
   az ad sp create --id <application ID>
   ```

Also copy your **tenant ID** from the Entra overview page, and the gateway's **object (principal)
ID** from the API Management instance's **Managed identities** page in the Azure portal.

## 4. Let Google trust that identity

Run these in Cloud Shell. Replace the four values first.

```bash
TENANT_ID="<your Entra tenant ID>"
APP_ID_URI="api://<application ID>"
GATEWAY_ID="<the gateway's object ID>"
PROJECT_NUMBER="$(gcloud projects describe "$(gcloud config get-value project)" --format='value(projectNumber)')"

gcloud iam workload-identity-pools create mosaic --location=global \
  --display-name="MOSAIC gateways"

gcloud iam workload-identity-pools providers create-oidc azure \
  --location=global --workload-identity-pool=mosaic \
  --issuer-uri="https://sts.windows.net/${TENANT_ID}" \
  --allowed-audiences="${APP_ID_URI}" \
  --attribute-mapping="google.subject=assertion.sub" \
  --attribute-condition="assertion.sub == '${GATEWAY_ID}'"
```

The last line matters: only this one gateway can sign in, not everything in your tenant. For a second
gateway, add its ID to the condition, and repeat the last command of step 5 for it.

## 5. Create the service account the gateway acts as

```bash
PROJECT_ID="$(gcloud config get-value project)"
ACCOUNT="mosaic-gateway@${PROJECT_ID}.iam.gserviceaccount.com"

gcloud iam service-accounts create mosaic-gateway --display-name="MOSAIC gateway"

gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:${ACCOUNT}" --role="roles/aiplatform.user"

gcloud iam service-accounts add-iam-policy-binding "$ACCOUNT" \
  --role="roles/iam.workloadIdentityUser" \
  --member="principal://iam.googleapis.com/projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/mosaic/subject/${GATEWAY_ID}"
```

Don't create a key for this service account. MOSAIC never uses one.

Then print the two values that MOSAIC needs:

```bash
echo "$ACCOUNT"
echo "//iam.googleapis.com/projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/mosaic/providers/azure"
```

## 6. Register it in MOSAIC

1. Go to **Models** > **Model endpoints** > **Register endpoint** > **Google Vertex AI**.
2. Enter the four values from the table at the top, and choose the environment.
3. Select **Register**. This saves the settings. It doesn't contact Google.

## If sign-in fails

Callers get a 502 that says the gateway couldn't sign in. The gateway's trace says which step it was:

| Trace | What to check |
| --- | --- |
| `step=0` | The gateway has a system-assigned managed identity, and the application ID URI is right |
| `step=1` | The issuer, the allowed audience, and the gateway's ID in the condition. The issuer has to match the token exactly, and Entra can write it with a `/` at the end. If it does, add the `/` to the provider's issuer |
| `step=2` | The service account's **Workload Identity User** binding, and that its API is turned on |

If sign-in works but Google answers 403, check that the service account has the
`roles/aiplatform.user` role. Google's console may call it **Agent Platform User**.

## Undo it

Delete the Google project. That removes the service account and the trust, and ends billing for it.
Then delete the application in Microsoft Entra ID.

## Where this comes from

Google's guides for
[workload identity federation with other clouds](https://docs.cloud.google.com/iam/docs/workload-identity-federation-with-other-clouds)
and [Vertex AI locations](https://docs.cloud.google.com/vertex-ai/generative-ai/docs/learn/locations),
read on 22 December 2026. These steps haven't been run against a live project yet.
