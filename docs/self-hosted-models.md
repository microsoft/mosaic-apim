# Self-hosted vLLM and NVIDIA NIM

[Documentation](README.md) | [Model endpoints](model-endpoints.md) | [Self-hosted gateways](self-hosted-gateways.md)

- [How it fits together](#how-it-fits-together)
- [What's supported](#whats-supported)
- [Before you start](#before-you-start)
- [Set up vLLM](#set-up-vllm)
- [Set up NVIDIA NIM](#set-up-nvidia-nim)
- [Certificates](#certificates)
- [Register and approve the server](#register-and-approve-the-server)
- [Publish and prove it](#publish-and-prove-it)
- [Price it](#price-it)
- [Change or remove it](#change-or-remove-it)
- [Addresses MOSAIC never allows](#addresses-mosaic-never-allows)

You can run an open model on your own GPUs with [vLLM](https://docs.vllm.ai/) or
[NVIDIA NIM](https://docs.nvidia.com/nim/large-language-models/latest/), and publish it through a
[self-hosted gateway](self-hosted-gateways.md) on the same network. Prompts and answers stay on that
network. MOSAIC doesn't deploy, start or update the model server.

> **Proof status.** This is covered by offline tests with pretend servers. No gateway has called a
> real vLLM or NIM server for MOSAIC yet, so you can register a server and review a publication, but
> **Apply stays off**. [Verification](verification.md#self-hosted-model-servers) lists what still has
> to be shown. The server settings below come from each vendor's documentation, read on
> 22 December 2026.

## How it fits together

1. A caller on your network calls the self-hosted gateway with their own Entra token.
2. The gateway checks the token, the grant and its limits, and removes the caller's credentials.
3. It calls the one address you approved, and signs in to the server the way you chose.

No other gateway may call the server. The gateway that Azure runs for the same API Management service
refuses the API.

## What's supported

| Part | First version |
| --- | --- |
| Servers | vLLM 0.35.0 and NVIDIA NIM for LLMs 2.1.8. Later versions may work, but this guide doesn't describe them |
| API | Chat Completions, streamed or not, at the server's base path, `/v1` unless you give another |
| Requests | Text, inline PNG or JPEG images, and functions the caller's own application runs |
| Address | One exact HTTPS address on your network. Plain HTTP is refused |
| Gateway | One [supported self-hosted gateway](self-hosted-gateways.md#whats-supported) |
| Callers | People with their own grant and an Entra token |

The Responses API, embeddings and model pools aren't included. vLLM's `uuid` on an image is refused,
because vLLM can answer from an image it kept under that name without checking it against the one sent.

## Before you start

You need:

- A self-hosted gateway [registered in MOSAIC](gateways.md#self-hosted-gateways). Its API Management
  service needs an environment, because the server takes the same one.
- The server's full DNS name, or its private IP address, and its port.
- A certificate for that name which the gateway trusts. See [Certificates](#certificates).
- One way to keep other callers out:

| Way | Server | How it works |
| --- | --- | --- |
| **API key** | vLLM, or NIM behind a proxy that checks a key | The gateway reads the key from Key Vault and sends it as a bearer token |
| **Client certificate** (mutual TLS) | NIM | The server accepts only a caller that presents a certificate you trust, and the gateway presents one |
| **Network only** | NIM | The server checks nothing. Your network has to stop everything but the gateway, and a proof run has to measure that |

Whichever you choose, let the gateway's outbound rules reach only the approved address. MOSAIC
approves a name, and it can't see where that name leads on your network.

## Set up vLLM

vLLM checks its key only on some paths. In 0.35.0, `--api-key` covers paths that start with `/v1`,
`/v2`, `/inference` and `/cohere`. Others, such as `/tokenize`, `/metrics`, `/pooling` and `/pause`,
answer anyone. [vLLM's security guide](https://docs.vllm.ai/en/stable/usage/security.html) says not to
rely on the key alone, so put a proxy in front that lets through only the path you publish.

1. Put a long random key in Key Vault, and give the API Management service's identity the
   **Key Vault Secrets User** role on it.
2. Start vLLM where only the proxy can reach it:

   ```bash
   export VLLM_API_KEY="<the same key>"
   export VLLM_NO_USAGE_STATS=1
   export VLLM_MEDIA_URL_ALLOW_REDIRECTS=0
   vllm serve <model> --served-model-name <model-id> --host 127.0.0.1 --port 8000
   ```

3. Put the proxy in front. This one is nginx. It passes the key on, and vLLM checks it:

   ```nginx
   server {
     listen 8443 ssl;
     server_name vllm.models.plant.internal;
     ssl_certificate     /certs/tls.crt;
     ssl_certificate_key /certs/tls.key;

     location = /v1/chat/completions {
       proxy_pass http://127.0.0.1:8000;
       proxy_buffering off;
       proxy_read_timeout 600s;
     }
     location / { return 404; }
   }
   ```

- **`--served-model-name`** is the model ID you declare in MOSAIC.
- **`VLLM_NO_USAGE_STATS=1`** stops vLLM's usage reports. They're **on by default**, and send details
  such as the GPU type and model architecture to the vLLM project.
  [vLLM lists what it collects](https://docs.vllm.ai/en/stable/usage/usage_stats.html). On a
  disconnected network the reports fail, but turn them off anyway.
- **`proxy_buffering off`** lets a streamed answer arrive as it's written.

## Set up NVIDIA NIM

NIM checks no key of its own: anyone who can reach it can use it. NVIDIA's documentation describes
mutual TLS, which is the stronger choice.

**The licence.** NVIDIA's free Developer Program covers development and testing. NVIDIA says
production use needs **NVIDIA AI Enterprise**. [Check NVIDIA's terms](https://developer.nvidia.com/nim)
before you give people access. MOSAIC doesn't check your licence.

**Mutual TLS.** Give the container its certificate, its key, and the authority that signed the
gateway's client certificate:

```bash
NIM_SSL_MODE=MTLS
NIM_SSL_KEY_PATH=/certs/tls.key
NIM_SSL_CERTS_PATH=/certs/tls.crt
NIM_SSL_CA_CERTS_PATH=/certs/gateway-client-ca.crt
```

Then upload the gateway's client certificate to API Management, under **Certificates**, and note its
ID. MOSAIC reads that certificate's name and expiry, never its private key.

**Network only.** If you can't use mutual TLS, set `NIM_SSL_MODE=TLS` and allow connections to the
server only from the gateway. In Kubernetes, that's a NetworkPolicy on the server which admits only
the gateway's pods. MOSAIC doesn't take your word for it. See
[the network boundary check](#the-network-boundary-check).

**No internet access.** NVIDIA describes how to
[run NIM on a disconnected network](https://docs.nvidia.com/nim/large-language-models/latest/deploy-air-gap.html)
from a model cache you copy in. The self-hosted gateway is different: it can keep serving while it's
cut off, but it needs to reach Azure for new configuration.

## Certificates

The gateway checks the server's certificate and name before it sends anything. If a private authority
signed the server's certificate, tell the gateway to trust it:

1. Upload the authority's certificate to API Management.
2. Link it to the self-hosted gateway with the
   [Gateway Certificate Authority](https://learn.microsoft.com/rest/api/apimanagement/gateway-certificate-authority/create-or-update)
   API. A self-hosted gateway
   [ignores authorities uploaded only to the service](https://learn.microsoft.com/azure/api-management/api-management-howto-ca-certificates).

MOSAIC doesn't do either step.

## Register and approve the server

Registering the server is also how you approve its address. You need the MOSAIC administrator role.

1. Open **Models** > **Model endpoints** > **Register endpoint**, and choose **Self-hosted**.
2. Choose the **Model server** and the **Self-hosted gateway** that will call it.
3. Enter the **Server address**, such as `https://vllm.models.plant.internal:8443`. Leave out
   `/chat/completions`.
4. Read the approval, which names the gateway and the exact host and port, and tick it.
5. For vLLM, give the **Key Vault secret URI**. For NIM, choose what keeps other callers out.
6. Enter each model's exact ID, and select **Register**.

MOSAIC records your name, the time, the gateway and the address, in the endpoint and in the audit
log. It contacts nothing. It checks the approval again in every review and every Apply. If someone has
since registered a gateway at that address, both are refused.

The approval covers one address for one gateway. The endpoint's page shows it, and so does the
gateway's page under **Gateways** > **Self-hosted gateways**.

## Publish and prove it

1. In **Models**, publish the model. Choosing it also chooses its gateway.
2. Save the draft and review it. The review shows the server's address, how the gateway signs in, and
   each check that isn't proven. While Apply is off, it reads saved settings only, so it doesn't look at
   the client certificate.
3. When Apply is on for your kind of server, follow
   [From closed to open](self-hosted-gateways.md#from-closed-to-open). The API is attached while it
   refuses everyone. You prove it with your own grant, and then open it.

The [verifier](self-hosted-gateways.md#run-the-verifier) needs one more option for these servers. Give
it the address you approved, and it stops if MOSAIC has another:

```powershell
python scripts\verify_self_hosted_runtime.py --stage traffic <the usual options> `
  --model-server vllm.models.plant.internal:8443
```

Straight after a call through the gateway succeeds, the verifier tries the server directly, without a
key or a certificate:

| Protection | What has to happen |
| --- | --- |
| API key, or client certificate | The server refuses the call, or the connection is refused |
| Network only | The connection is refused |

A network that answers "no route to host" counts as a refused connection.

**Run the verifier where your callers are**, not in the gateway's cluster and not through a
port-forward to the server. From anywhere else, this check says nothing about your callers. If the
server's name isn't in DNS there, add `--model-server-connect-to <IP address>:<port>`.

A call that fails any other way shows nothing, and the verifier reports the check as not run. That
includes a connection that times out, because a slow network looks the same. Many firewalls and
Kubernetes network policies drop a connection without answering, which also ends in a timeout. For the
check to pass there, have the firewall reject connections from the verifier's machine instead.

### The network boundary check

A server protected only by its network has one more check, **Network boundary**. It's confirmed only
when a caller's machine was refused a connection at a moment when the gateway could reach the server.
Like the other checks it lasts 30 days, and a failed one withdraws the last confirmation. It covers
the machine the verifier ran on, so run it from each network your callers use.

## Price it

A self-hosted model costs GPU time, not tokens, so no public price applies. On **Pricing** >
**Unpriced deployments**, select **Add price** and enter what its servers cost each month. MOSAIC takes
only a monthly amount for these models. See
[provisioned throughput](pricing.md#provisioned-throughput) for how a monthly amount is spread over
days and shared between teams.

Tokens still matter for limits, and for sharing the monthly amount between teams. When a caller streams,
the gateway asks the server for its token counts, by setting `stream_options.include_usage`. NVIDIA's
documentation doesn't mention that field. If a server reports no counts, that call's usage is unknown, not
zero.

Nothing else in the request changes. The gateway refuses a call with a `400` if it
[names a field twice](model-publishing.md#requests-with-a-repeated-field), or
if its JSON has comments, single quotes or names without quotes, because the server could read it
differently. Bodies written by an SDK or a JSON library aren't affected.

> **Tell callers who stream.** The stream ends with one more chunk, which has `usage` and an empty
> `choices` list. Code that reads `choices[0]` from every chunk fails on it.

## Count its calls

MOSAIC counts these calls once you [set up usage reporting](self-hosted-gateways.md#count-its-usage) for
the gateway, as it does for every self-hosted gateway. They then appear in the Dashboard, Analytics,
budgets and the portal's usage report, under the person and cost center whose grant was used. Until
then the figures leave them out.

If the server answers with a redirect, the caller gets a 502 and the call counts as a server error. See
[what the figures can't tell you](self-hosted-gateways.md#what-the-figures-cant-tell-you) for the limits
every self-hosted gateway has.

## Change or remove it

| Change | What to do |
| --- | --- |
| The address, or the gateway | Remove the endpoint and register it again. A new address needs a new approval |
| The key | Store a new version in Key Vault. To use another secret, edit the endpoint |
| NIM's protection, or its client certificate | Edit the endpoint. Published models need a new review, Apply and proof run |
| Forget the gateway in MOSAIC | Remove the endpoints approved for it first |

Removing the endpoint removes its approval. MOSAIC refuses while a model from it is still published.
Nothing changes on the server.

## Addresses MOSAIC never allows

Approval can't override these:

- The gateway's own machine, by its usual names and addresses: `localhost`, `127.x.x.x`, `::1`, and
  names that mean the same
- Link-local and cloud metadata addresses, such as `169.254.169.254`
- The Kubernetes API, by its names, such as `kubernetes.default.svc`
- An API Management gateway: any `azure-api.net` name, or the address of a gateway in MOSAIC
- Public IP addresses, and names that spell an IP address, such as `10.0.0.5.nip.io`
- Unusual spellings of an IP address, such as `0x7f.1` or `2130706433`
- One-word names, such as `vllm`, which can mean a different machine on each network
- Plain HTTP, and addresses with a user name, a query or a wildcard

The gateway never follows a redirect, so an approved server can't send a call on to another address.

> **Your outbound rules have to cover the rest.** The gateway's machine and the Kubernetes API also have
> ordinary private addresses. On Azure Kubernetes Service, for example, the API is usually at `10.0.0.1`.
> MOSAIC can't tell those from a model server's, or see that a name leads to one. Let the gateway reach
> only the approved address.

[The decision record](adr/0047-self-hosted-model-servers.md) explains why it works this way.
