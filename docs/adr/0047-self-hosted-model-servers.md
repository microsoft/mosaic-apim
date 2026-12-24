# ADR 0047: Approve one private model server for one self-hosted gateway

**Status:** Accepted

**Builds on:** [ADR 0035](0035-self-hosted-evidence.md) (recorded evidence opens a self-hosted
gateway in stages), [ADR 0037](0037-forwarding-to-openai-compatible-endpoints.md) (the policy for
Chat Completions, and the proofs that open Apply) and
[ADR 0018](0018-key-authenticated-backends.md) (keys the gateway reads from Key Vault).

## Context

Customers want to publish models they run themselves on vLLM or NVIDIA NIM
([#246](https://github.com/microsoft/mosaic-apim/issues/246)). Two rules stood in the way:

- MOSAIC refused every private address. A gateway that can be pointed at any address on a network can
  be used to reach machines nobody meant to expose.
- Every backend had to take a managed identity or a key. NIM checks neither.

MOSAIC usually can't reach these servers, so it can't check anything about them itself.

## Decision

### An approval names one address and one gateway

An administrator approves a server while registering it. The approval holds the exact host and port,
the self-hosted gateway that may call it, who approved it and when. It's stored on the endpoint and
written to the audit log.

- **The request repeats the address being approved**, and MOSAIC refuses it if it differs from the
  endpoint's own. An approval is never implied.
- **It's checked at every review and every Apply**, not only when it's given. That includes checking
  the address against every gateway registered by then.
- **It can't be edited.** Another address or gateway means removing the endpoint and registering it
  again. A gateway's record can't be forgotten while a server is approved for it, because registering
  that gateway again would bring the approval back.
- **No other gateway can use it**, including the one Azure runs for the same service.

### Some addresses can't be approved

Loopback, link-local and cloud metadata addresses, the Kubernetes API by its names, API Management
gateways, public IP addresses and plain HTTP are always refused. The address is checked as it was typed, before a URL
parser can turn a form such as `0x7f.1` into the address it means. IPv6 forms that carry an IPv4
address are refused, and so are names that DNS services turn into whatever address they spell.

MOSAIC can't check where an approved name leads, because it isn't on that network. Nor can it recognise
the private address of the gateway's own machine or of the Kubernetes API, which look like any other. The
guide tells administrators to let the gateway's outbound rules reach only the approved address.

### Each server says what keeps other callers out

| Protection | Allowed for | What shows that it works |
| --- | --- | --- |
| API key from Key Vault | vLLM, or NIM behind a proxy that checks one | The server refuses a direct call without the key |
| Client certificate | NIM | The server refuses a direct call without the certificate |
| Network only | NIM | A caller's machine is refused a connection to the server, right after the gateway reached it |

There's no mode that means only "no key". A server that checks nothing needs its network boundary
**measured**, as a check of its own that expires after 30 days. An administrator's written statement
isn't enough, because nothing would notice when it stopped being true.

vLLM always needs its key. The guide puts a proxy in front as well, because vLLM leaves several paths
open even when it has one.

### These servers have proofs of their own

The proofs in ADR 0037 were measured on a gateway Azure runs, calling a public address with a key.
They say nothing about a gateway in a customer's cluster, a private certificate authority or a client
certificate. `SELF_HOSTED_PROOFS` lists what those need, and **none of them is confirmed**, so Apply is
off for every self-hosted server.

Once they are, each runtime still has to pass the checks in ADR 0035. The proofs show that MOSAIC's
policy works. The checks show that one customer's gateway does.

### The gateway asks for token counts on a streamed call

These servers leave token counts out of a stream unless the request asks, so the gateway asks, with
the same narrow edit it makes for the OpenAI API. If a server still reports none, usage is unknown,
never zero.

It also refuses a body that names a field twice in any object, as every policy that decides from the body
does ([ADR 0024](0024-model-pools.md#checking-a-body-before-deciding-from-it)). That matters more here,
because these servers use many different JSON readers.

### Its calls are counted like the gateway's others

The policy writes the traces and token metric in [ADR 0044](0044-self-hosted-usage.md). This path has one
case that one doesn't: a server can answer with a redirect, which the policy replaces with a 502. That
ends the call before the last trace, so the policy records the outcome first, with the 502 the caller
gets and the status the server answered.

### Cost is a monthly amount

No public price describes a customer's own GPUs. These models take a monthly amount and nothing else.

## Consequences

- Only an administrator who can see the server's network can judge whether an address is the right one.
  MOSAIC records that decision and holds the gateway to it.
- Anyone who controls DNS on that network can move an approved name to another machine. The
  certificate check limits what that achieves, and outbound rules limit it further.
- The boundary check covers the machine the verifier ran on, not every machine on the network.
- A connection that times out doesn't confirm the boundary, because a slow network looks the same. A
  firewall that drops connections without answering has to reject them before the check can pass.
- MOSAIC relies on API Management running `authentication-certificate`, `llm-token-limit` and the
  certificate checks on a self-hosted gateway. Microsoft documents the first two. Nobody has measured
  any of them for MOSAIC yet.

## Alternatives considered

- **A separate list of approved hosts.** Two places could disagree, and an entry could outlive the
  endpoint it was added for.
- **Approve a range or a wildcard.** It's easier to maintain, and it would approve machines nobody has
  looked at.
- **Let an administrator confirm the network boundary in writing.** It can't expire on evidence, and it
  would open a server with no protection at all if the statement were wrong.
- **Allow plain HTTP inside a cluster.** Prompts and the key would cross the network unencrypted, and
  the gateway couldn't tell the approved server from another one.
- **Reuse the proofs from ADR 0037.** They were measured somewhere else, on a different gateway.
