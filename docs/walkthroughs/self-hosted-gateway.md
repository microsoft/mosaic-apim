# Publish a model to a self-hosted gateway

[Walkthroughs](README.md) | [Self-hosted gateways](../self-hosted-gateways.md) | [Verification](../verification.md)

In this walkthrough you publish one Azure OpenAI chat model to a gateway running in your own
Kubernetes cluster. You attach it while it refuses everyone, prove it with your own grant, and then
open it to a colleague.

It takes about an hour, most of it spent running the verifier.

> The console steps work today. The live path hasn't been proven on a real runtime yet, so use a
> non-production service and read the [proof record](../e2e/self-hosted-proof.md) first.

## Before you start

- You're a MOSAIC administrator, and the parent API Management service is registered and in
  **Manage** mode. It has to be Developer tier in Azure Commercial.
- The self-hosted gateway already runs in your cluster: one replica of image `2.13.2`, with an HTTPS
  address and a workload identity that can call the model. MOSAIC doesn't deploy it.
- You know its image digest. `kubectl get pods -o json` shows it as `imageID`.
- The model accepts Entra tokens and not keys. See
  [Give an application or an agent access to a model](app-or-agent-access.md#1-let-the-model-accept-entra-tokens).

## 1. Register the runtime

1. Open **Gateways** and choose **Self-hosted gateways**.
2. In **Parent APIM service**, choose the service, and select **Onboard self-hosted gateway**.
3. Choose the gateway, and enter the local HTTPS address, the image version and the image digest.
4. Select **Register runtime**.

Registering records what you entered. It doesn't call the gateway or change an API.

## 2. Attach the API closed

1. Open **Models** and select **Publish a model**.
2. Choose the parent service in **Gateway**, and your runtime in **Gateway runtime**.
3. Choose the model, select **Configure**, and then **Review plan**.
4. **Runtime evidence** shows stage 1, **Attached closed**. Nobody can call the API yet, so nothing
   has to be proven. Select **Apply all pending changes**.

## 3. Prove the address and the replica

1. From a machine that reaches the local address, run the verifier's
   [closed stage](../self-hosted-gateways.md#run-the-verifier) with `--record`.
2. In the model's review, select **Refresh evidence**. **Local ingress** and **Topology** read
   **Confirmed**.

If you ran it without `--record`, select **Record proof run** and choose `proof.json`.

## 4. Grant yourself, and prove traffic

1. Open **Entitlements** and grant the model to yourself, with a small call limit such as 5 calls a
   minute.
2. Review and apply the change. The review says that Apply is allowed for your own grant only.
3. Set the API's Application Insights diagnostic to the W3C or Legacy correlation protocol, so that
   the verifier can find its own calls.
4. Run the [traffic stage](../self-hosted-gateways.md#run-the-verifier) with your grant's ID.
5. The policy also has a tokens-per-minute limit. Give your grant a small one, apply, and run the
   traffic stage again with `--prove-limit`.

When every check reads **Confirmed** and no limit is listed as not seen, the runtime is proven.

## 5. Open it

1. Grant the model to a colleague.
2. Review the change. The stage is **Open to callers** and every check is confirmed.
3. Select **Apply all pending changes**.

## Check that it worked

- On **Gateways**, **Self-hosted gateways**, the runtime lists the model as **Open to callers**.
- Your colleague's connection details show the local address.
- The same path on the Azure-managed address is refused.

## Afterwards

- Run the verifier again within 30 days. See
  [Renew, revoke and unpublish](../self-hosted-gateways.md#renew-revoke-and-unpublish).
- Set up usage reporting on the runtime's page, so that its calls appear in usage, cost and budgets.
  See [Count its usage](../self-hosted-gateways.md#count-its-usage).
