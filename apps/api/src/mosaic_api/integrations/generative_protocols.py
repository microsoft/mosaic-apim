"""Offline, versioned external model contracts. Nothing here opens a network connection.

A contract says what MOSAIC accepts and where it forwards. It doesn't say that a real gateway does
it: :data:`RUNTIME_PROOFS` records that separately, and Apply stays refused until every proof a
format needs is confirmed (ADR 0037).
"""

import base64
import binascii
import ipaddress
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from io import BytesIO
from typing import Any
from urllib.parse import urlencode, urlsplit

from PIL import Image, UnidentifiedImageError

from mosaic_api.integrations.entra_audiences import FEDERATION_AUDIENCE_REFUSED

CONTRACT_VERSION = "2026-12-22"
VERTEX_ORIGIN = "https://aiplatform.us.rep.googleapis.com"
VERTEX_MODEL = "gemini-3.8-flash"
STS_URL = "https://sts.googleapis.com/v1/token"
OAUTH_URL = "https://oauth2.googleapis.com/token"
GOOGLE_SCOPE = "https://www.googleapis.com/auth/cloud-platform"
MAX_REQUEST_BYTES = 16 * 1024 * 1024
MAX_IMAGE_BYTES = 4 * 1024 * 1024
MAX_IMAGES = 8
MAX_IMAGE_PIXELS = 16_000_000

CHAT_PATH = "/chat/completions"
MAX_BASE_PATH_SEGMENTS = 6
BASE_PATH_SEGMENT = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]{0,62}[A-Za-z0-9])?")

# The Chat Completions fields MOSAIC forwards. An allowlist, because a provider's own fields can
# start tools or searches the provider runs itself, which this contract leaves out. The offline
# validator and the gateway policy both read it, so they can't disagree.
CHAT_REQUEST_FIELDS: tuple[str, ...] = (
    "model",
    "messages",
    "stream",
    "temperature",
    "top_p",
    "n",
    "max_tokens",
    "max_completion_tokens",
    "stop",
    "presence_penalty",
    "frequency_penalty",
    "logit_bias",
    "user",
    "seed",
    "response_format",
    "tools",
    "tool_choice",
    "parallel_tool_calls",
    "stream_options",
    "logprobs",
    "top_logprobs",
    "reasoning_effort",
    "metadata",
    "store",
    "service_tier",
    "modalities",
)
# The same two lists for Google's own format. Thought signatures pass through untouched.
NATIVE_REQUEST_FIELDS: tuple[str, ...] = (
    "contents",
    "systemInstruction",
    "generationConfig",
    "safetySettings",
    "tools",
    "toolConfig",
    "model",
)
NATIVE_PART_FIELDS: tuple[str, ...] = (
    "text",
    "inlineData",
    "functionCall",
    "functionResponse",
    "thoughtSignature",
    "thought",
)
# What each part that holds an object may contain. A function response can carry media of its own in
# ``parts``, by address as well as inline, so it's held to its name and result.
NATIVE_PART_OBJECTS: dict[str, tuple[str, ...]] = {
    "inlineData": ("mimeType", "data"),
    "functionCall": ("id", "name", "args", "partialArgs", "willContinue"),
    "functionResponse": ("id", "name", "response"),
}
CHAT_REFUSED_MESSAGE_FIELDS: tuple[str, ...] = (
    "audio",
    "video",
    "input_audio",
    "file",
    "attachments",
)
CHAT_IMAGE_PREFIXES: tuple[str, ...] = ("data:image/png;base64,", "data:image/jpeg;base64,")
# What each small object in a chat request may hold. Some servers ignore case in names, as Go's JSON
# reader does, and could take ``Type`` for the ``type`` the gateway checked. A name is here only if
# a mainstream client sends it in ordinary use and no server acts on it unchecked: the OpenAI SDKs
# have all of these but ``cache_control``, which LiteLLM keeps for servers other than OpenAI's.
CHAT_PART_FIELDS: tuple[str, ...] = (
    "type",
    "text",
    "image_url",
    "prompt_cache_breakpoint",
    "cache_control",
)
CHAT_IMAGE_FIELDS: tuple[str, ...] = ("url", "detail")
# Nothing here depends on what a tool's ``function`` holds, so that has no list.
CHAT_TOOL_FIELDS: tuple[str, ...] = ("type", "function", "cache_control")
CHAT_TOOL_CHOICE_FIELDS: tuple[str, ...] = ("type", "function")
CHAT_TOOL_CHOICE_FUNCTION_FIELDS: tuple[str, ...] = ("name",)
# A message has no such list. Clients send an assistant message back with every field its server
# gave it, and servers add their own. So only another spelling of a name the gateway reads is
# refused.
CHAT_READ_MESSAGE_FIELDS: tuple[str, ...] = ("content", *CHAT_REFUSED_MESSAGE_FIELDS)
# The only letters outside ASCII that Go counts as another case of an ASCII one: the long s and the
# Kelvin sign. .NET's comparison that ignores case doesn't.
CASE_VARIANTS: dict[str, str] = {"\u017f": "s", "\u212a": "k"}


def ignoring_case(name: str) -> str:
    """The lower-case name a server that ignores case could read ``name`` as."""

    for letter, plain in CASE_VARIANTS.items():
        name = name.replace(letter, plain)
    return name.lower()


@dataclass(frozen=True)
class RuntimeProof:
    """One thing only a real gateway can show about a format, and whether one has shown it.

    ``record`` names the dated entry in ``docs/verification.md`` that holds the evidence. A proof
    without one is unproven, so confirming a proof and recording its evidence are one change.
    ``providers`` narrows a proof to the ones whose policy does something others with the same
    format don't, and ``keyless_only`` to endpoints the gateway signs in to without a key.
    """

    key: str
    shape: str
    label: str
    detail: str
    record: str | None = None
    providers: frozenset[str] | None = None
    keyless_only: bool = False

    @property
    def confirmed(self) -> bool:
        return self.record is not None


# Providers whose streamed calls the gateway asks to report token counts (``stream_usage``). The
# generic provider isn't one: some compatible servers refuse the field.
STREAM_USAGE_PROVIDERS: frozenset[str] = frozenset({"openAi"})

TOKEN_POLICIES_PROOF = "tokenPolicies"
_CHAT_PROOF = "compatible-chat-proof-2026-12-22"
_STREAM_USAGE_PROOF = "openai-stream-usage-proof-2026-12-23"
RUNTIME_PROOFS: tuple[RuntimeProof, ...] = (
    RuntimeProof(
        "forwarding",
        "openAiChat",
        "Calls reach only the approved host",
        "The gateway forwards to the one approved address, and removes the caller's own key or "
        "token first.",
        record=_CHAT_PROOF,
    ),
    RuntimeProof(
        "egress",
        "openAiChat",
        "The key can't be sent anywhere else",
        "A wrong certificate or a redirect stops the call, and the key isn't sent on.",
        record=_CHAT_PROOF,
    ),
    RuntimeProof(
        TOKEN_POLICIES_PROOF,
        "openAiChat",
        "Token limits and usage",
        "The gateway counts tokens, streamed and not, so limits and cost reports work.",
        record=_CHAT_PROOF,
    ),
    # The run above forwarded every request body as it was sent, so this edit has a run of its own.
    RuntimeProof(
        "streamUsage",
        "openAiChat",
        "Streamed calls report their tokens",
        "The gateway asks for token counts on a streamed call, and changes nothing else the "
        "caller sent.",
        record=_STREAM_USAGE_PROOF,
        providers=STREAM_USAGE_PROVIDERS,
    ),
    RuntimeProof(
        "tokenExchange",
        "openAiChat",
        "Keyless sign-in to OpenAI",
        "The gateway swaps its Azure identity for a short-lived OpenAI token, so no key is "
        "stored.",
        providers=frozenset({"openAi"}),
        keyless_only=True,
    ),
    RuntimeProof(
        "forwarding",
        "vertexGemini",
        "Calls reach only Google",
        "The gateway forwards to the one approved Google address, and removes the caller's own "
        "key or token first.",
    ),
    RuntimeProof(
        "tokenExchange",
        "vertexGemini",
        "Keyless sign-in to Google",
        "The gateway swaps its Azure identity for a short-lived Google token, so no key is "
        "stored.",
    ),
    RuntimeProof(
        TOKEN_POLICIES_PROOF,
        "vertexGemini",
        "Token limits and usage",
        "The gateway counts Gemini tokens, streamed and not, so limits and cost reports work.",
    ),
    RuntimeProof(
        "tokenExchange",
        "anthropicMessages",
        "Keyless sign-in to Anthropic",
        "The gateway swaps its Azure identity for a short-lived Anthropic token, so no key is "
        "stored.",
    ),
)
# What a self-hosted gateway has to show before it calls a private model server. They are
# apart from the list above because those were measured on a gateway Azure runs, calling a public
# host: they say nothing about a gateway in a customer's network, or about a client certificate.
SELF_HOSTED_PROOFS: tuple[RuntimeProof, ...] = (
    RuntimeProof(
        "privateForwarding",
        "openAiChat",
        "Calls reach only the approved private address",
        "The self-hosted gateway forwards to the one approved host and port, checks its "
        "certificate, and removes the caller's own key or token first.",
    ),
    RuntimeProof(
        "privateTokenPolicies",
        "openAiChat",
        "Token limits and usage on a self-hosted gateway",
        "The self-hosted gateway counts this format's tokens, streamed and not.",
    ),
    RuntimeProof(
        "privateStreamUsage",
        "openAiChat",
        "Streamed calls report their tokens",
        "The self-hosted gateway asks for token counts on a streamed call, changes nothing else "
        "the caller sent, and the model server accepts it.",
    ),
    RuntimeProof(
        "apiKey",
        "openAiChat",
        "The key reaches only the model server",
        "A self-hosted gateway sends the key from Key Vault, and a wrong certificate or a redirect "
        "stops the call before the key is sent on.",
    ),
    RuntimeProof(
        "mutualTls",
        "openAiChat",
        "The gateway presents its client certificate",
        "The model server accepts a call from the gateway, and refuses one without the "
        "certificate.",
    ),
)
_PROTECTION_PROOFS = frozenset({"apiKey", "mutualTls"})
_PROVIDER_SHAPES = {
    "googleVertex": "vertexGemini",
    "openAiCompatible": "openAiChat",
    "openAi": "openAiChat",
}
# Formats only a keyless endpoint has something to prove for. With a key they aren't held back.
_KEYLESS_SHAPES = {"anthropic": "anthropicMessages"}
UNSUPPORTED_VERTEX_AUTH = (
    "MOSAIC signs in to Google only with workload identity federation. This endpoint uses a "
    "stored Google credential, which can't be published."
)


def runtime_proofs(
    provider: str, protection: str | None = None, sign_in: str | None = None
) -> tuple[RuntimeProof, ...]:
    """Every proof a provider's format needs, confirmed or not, in the order to show them.

    ``protection`` is set for a self-hosted model server, which has proofs of its own. A server
    protected only by its network needs that measured on each gateway instead, so it adds none.
    ``sign_in`` is the endpoint's ``ModelEndpoint.sign_in``. The Anthropic API has a proof only for
    signing in without a key, and the OpenAI API has one more for it.
    """

    if protection is not None:
        return tuple(
            proof for proof in SELF_HOSTED_PROOFS
            if proof.key not in _PROTECTION_PROOFS or proof.key == protection
        )
    shape = _PROVIDER_SHAPES.get(provider)
    if shape is None and sign_in is not None:
        shape = _KEYLESS_SHAPES.get(provider)
    return tuple(
        proof
        for proof in RUNTIME_PROOFS
        if proof.shape == shape
        and (proof.providers is None or provider in proof.providers)
        and (sign_in is not None or not proof.keyless_only)
    )


def token_policies_confirmed(shape: str | None) -> bool:
    """Whether a real gateway has counted this format's tokens. Documentation isn't enough."""

    return any(
        proof.confirmed
        for proof in RUNTIME_PROOFS
        if proof.shape == shape and proof.key == TOKEN_POLICIES_PROOF
    )


MISSING_ENTRA_AUDIENCE = (
    "This endpoint was registered before MOSAIC could sign in to Google. Remove it and register it "
    "again with its Microsoft Entra application ID URI."
)

MISSING_ANTHROPIC_SIGN_IN = (
    "This endpoint has neither an Anthropic API key nor the settings to sign in without one. "
    "Remove it and register it again."
)

MISSING_OPENAI_SIGN_IN = (
    "This endpoint has neither an OpenAI project key nor the settings to sign in without one. "
    "Remove it and register it again."
)

REFUSED_ENTRA_AUDIENCE = (
    f"{FEDERATION_AUDIENCE_REFUSED} Remove this endpoint and register it again with that ID URI."
)


def publication_blockers(
    provider: str, sign_in: str | None = None, protection: str | None = None
) -> tuple[str, ...]:
    """Why Apply is refused for a provider, or nothing when every proof is confirmed.

    ``sign_in`` is the endpoint's ``ModelEndpoint.sign_in``. A proof covers MOSAIC's policy, so an
    endpoint that can't use that policy stays blocked whatever is proven. ``protection`` is a
    self-hosted server's, which has proofs of its own.
    """

    unsupported: tuple[str, ...] = ()
    if provider == "googleVertex" and sign_in == "incompleteFederation":
        unsupported = (MISSING_ENTRA_AUDIENCE,)
    elif provider == "anthropic" and sign_in == "incompleteFederation":
        unsupported = (MISSING_ANTHROPIC_SIGN_IN,)
    elif provider == "openAi" and sign_in == "incompleteFederation":
        unsupported = (MISSING_OPENAI_SIGN_IN,)
    elif provider in {"googleVertex", "anthropic", "openAi"} and sign_in == "refusedAudience":
        unsupported = (REFUSED_ENTRA_AUDIENCE,)
    elif provider == "googleVertex" and sign_in not in {None, "workloadIdentityFederation"}:
        unsupported = (UNSUPPORTED_VERTEX_AUTH,)
    where = "real" if protection is None else "self-hosted"
    return unsupported + tuple(
        f"Not proven on a {where} gateway: {proof.label[0].lower()}{proof.label[1:]}."
        for proof in runtime_proofs(provider, protection, sign_in)
        if not proof.confirmed
    )


def boundary_notice(provider: str, url: str) -> str:
    """What an administrator should know before sending calls to a provider outside Azure.

    It informs and never blocks: where a customer's data may go is the customer's decision.
    """

    named = {"googleVertex": "Google Cloud", "openAi": "OpenAI"}
    destination = named.get(provider) or urlsplit(url).hostname
    return (
        f"Prompts, images and function messages leave Azure for {destination}. Azure's regions and "
        "compliance commitments don't cover them there, so check that provider's own."
    )


def private_boundary_notice(address: str, gateway_name: str) -> str:
    """What an administrator should know before a gateway calls a server on their own network."""

    return (
        f"The self-hosted gateway {gateway_name} sends prompts, images and function messages to "
        f"{address}. MOSAIC can't see that network, so it can't check where the name leads or who "
        "else can reach the server."
    )


def admit_custom_chat_url(url: str) -> str:
    """Validate public-host syntax only; never claim this proves DNS or gateway egress.

    A base path is allowed because compatible providers put the API under one, such as
    ``/openai/v1``. Each segment is a plain name, so nothing in it can climb out of the path or
    carry a credential.
    """
    parts = urlsplit(url)
    host = parts.hostname or ""
    segments = [segment for segment in parts.path.split("/") if segment]
    if (
        parts.scheme != "https"
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
        or parts.port not in {None, 443}
        or "//" in parts.path
        or len(segments) > MAX_BASE_PATH_SEGMENTS
        or not all(BASE_PATH_SEGMENT.fullmatch(segment) for segment in segments)
        or not re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9.-]*[a-zA-Z0-9])?", host)
        or "." not in host
        or host.lower().endswith(
            (
                ".localhost",
                ".local",
                ".internal",
                ".invalid",
                ".test",
                ".lan",
                ".home",
            )
        )
        or not re.fullmatch(r"[a-zA-Z]{2,63}", host.rsplit(".", 1)[-1])
    ):
        raise ValueError(
            "Give a public HTTPS address with a DNS name and, if the provider needs one, a plain "
            "base path such as /v1 or /openai/v1. It can't hold a port, a query or a credential"
        )
    if [segment.lower() for segment in segments[-2:]] == ["chat", "completions"]:
        raise ValueError(
            "Give the base address without /chat/completions. MOSAIC adds that part itself"
        )
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if all(
            re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
            for label in host.split(".")
        ):
            return url.rstrip("/")
    raise ValueError("Custom chat requires a public DNS hostname, not an IP address")


def custom_base_url(endpoint: str) -> str:
    """The backend address a custom chat endpoint forwards to, without the operation path.

    ``/v1`` is assumed when the address has no base path, as it is for most compatible servers.
    """

    base = admit_custom_chat_url(endpoint)
    parts = urlsplit(base)
    return f"https://{(parts.hostname or '').lower()}{parts.path or '/v1'}"


@dataclass(frozen=True)
class AuthRequest:
    method: str
    url: str
    headers: Mapping[str, str] = field(repr=False)
    body: str = field(repr=False)


def sts_exchange(audience: str, subject_token: str) -> AuthRequest:
    """RFC 8693 exchange: deliberately no Authorization header and no credential fallback."""
    if not re.fullmatch(
        r"//iam\.googleapis\.com/projects/[0-9]+/locations/global/"
        r"workloadIdentityPools/[a-z0-9-]+/providers/[a-z0-9-]+",
        audience,
    ):
        raise ValueError("Invalid workload identity provider audience")
    if not subject_token or any(c in subject_token for c in "\r\n"):
        raise ValueError("A fresh managed-identity subject token is required")
    return AuthRequest(
        "POST",
        STS_URL,
        {"Content-Type": "application/x-www-form-urlencoded"},
        urlencode(
            {
                "grant_type": "urn:ietf:params:oauth:grant-type:token-exchange",
                "audience": audience,
                "requested_token_type": "urn:ietf:params:oauth:token-type:access_token",
                "subject_token_type": "urn:ietf:params:oauth:token-type:jwt",
                "scope": GOOGLE_SCOPE,
                "subject_token": subject_token,
            }
        ),
    )


def _service_account(value: str) -> str:
    if not re.fullmatch(
        r"[a-zA-Z0-9][a-zA-Z0-9._-]*@[a-z][a-z0-9-]*\.iam\.gserviceaccount\.com", value
    ):
        raise ValueError("Invalid Google service-account email")
    return value


def impersonation_url(service_account: str) -> str:
    return (
        "https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/"
        f"{_service_account(service_account)}:generateAccessToken"
    )


def impersonation_request(service_account: str, sts_token: str) -> AuthRequest:
    url = impersonation_url(service_account)
    if not sts_token or any(c in sts_token for c in "\r\n"):
        raise ValueError("A fresh STS access token is required")
    return AuthRequest(
        "POST",
        url,
        {"Content-Type": "application/json", "Authorization": f"Bearer {sts_token}"},
        json.dumps(
            {"scope": [GOOGLE_SCOPE], "lifetime": "3600s"}
        ),
    )


def service_account_claims(service_account: str, issued_at: int) -> dict[str, str | int]:
    """Claims for an external, separately proved signer; this helper does not sign a JWT."""
    return {
        "iss": _service_account(service_account),
        "aud": OAUTH_URL,
        "scope": GOOGLE_SCOPE,
        "iat": issued_at,
        "exp": issued_at + 3600,
    }


def jwt_bearer_exchange(signed_assertion: str) -> AuthRequest:
    if not re.fullmatch(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+", signed_assertion):
        raise ValueError("A separately signed service-account JWT is required")
    return AuthRequest(
        "POST",
        OAUTH_URL,
        {"Content-Type": "application/x-www-form-urlencoded"},
        urlencode(
            {
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": signed_assertion,
            }
        ),
    )


def vertex_auth_headers(auth_mode: str, credential: str) -> dict[str, str]:
    """Local wire contract only, not authorization to execute any of these unproved routes."""
    if not credential or any(character in credential for character in "\r\n"):
        raise ValueError("A fresh credential for the explicitly selected auth mode is required")
    if auth_mode == "apiKey":
        return {"x-goog-api-key": credential}
    if auth_mode in {"workloadIdentityFederation", "serviceAccountKey"}:
        return {"Authorization": f"Bearer {credential}"}
    raise ValueError("Unsupported explicit Vertex authentication mode")


def vertex_operation_url(
    project_id: str, model_id: str, *, streaming: bool, query: Mapping[str, str] | None = None
) -> str:
    if not re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", project_id) or model_id != VERTEX_MODEL:
        raise ValueError("Unsupported exact Vertex project/model binding")
    expected = {"alt": "sse"} if streaming else {}
    if query is not None and dict(query) != expected:
        raise ValueError("Only alt=sse on streamGenerateContent is allowed")
    operation = "streamGenerateContent" if streaming else "generateContent"
    return (
        f"{VERTEX_ORIGIN}/v1/projects/{project_id}/locations/us/publishers/google/"
        f"models/{model_id}:{operation}" + ("?alt=sse" if streaming else "")
    )


def custom_operation_url(endpoint: str) -> str:
    return custom_base_url(endpoint) + CHAT_PATH


def _image(data: object, mime: object) -> None:
    if mime not in {"image/png", "image/jpeg"} or not isinstance(data, str):
        raise ValueError("Only inline base64 PNG/JPEG images are supported")
    if len(data) > ((MAX_IMAGE_BYTES + 2) // 3) * 4:
        raise ValueError("Inline image exceeds the contract byte limit")
    try:
        raw = base64.b64decode(data, validate=True)
    except (ValueError, binascii.Error):
        raise ValueError("Invalid inline image encoding") from None
    if len(raw) > MAX_IMAGE_BYTES:
        raise ValueError("Inline image exceeds the contract byte limit")
    try:
        with Image.open(BytesIO(raw)) as image:
            expected = "PNG" if mime == "image/png" else "JPEG"
            if image.format != expected or image.width * image.height > MAX_IMAGE_PIXELS:
                raise ValueError("Inline image does not match the permitted MIME/dimension bound")
            image.verify()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise ValueError("Invalid inline PNG/JPEG image") from None


def validate_request(
    shape: str, model_id: str, body: dict[str, Any], *, streaming: bool = False
) -> dict[str, Any]:
    """Validate the bounded envelope without translating, dropping defaults or opaque signatures.

    The unchanged body is returned. Function calls/results belong to the application, not MOSAIC.
    The gateway enforces the chat contract's field, tool and image rules in its own policy; image
    sizes and dimensions are checked only here.
    """
    if len(json.dumps(body, allow_nan=False).encode()) > MAX_REQUEST_BYTES:
        raise ValueError("Request exceeds the contract byte limit")
    images = 0
    if shape == "vertexGemini":
        if model_id != VERTEX_MODEL or ("model" in body and body["model"] != model_id):
            raise ValueError("Request does not match the exact native model binding")
        if "stream" in body:
            raise ValueError("Native streaming uses a separate operation, not body.stream")
        if set(body) - set(NATIVE_REQUEST_FIELDS):
            raise ValueError("Unsupported native request field")
        config = body.get("generationConfig", {})
        # Google also reads each field by its snake_case name, which the checks below don't know.
        if not isinstance(config, dict) or any("_" in name for name in config):
            raise ValueError("Invalid native generationConfig")
        modalities = config.get("responseModalities", ["TEXT"])
        if (
            not isinstance(modalities, list)
            or any(modality != "TEXT" for modality in modalities)
            or "speechConfig" in config
        ):
            raise ValueError("Audio/video/image output is outside this contract")
        contents = body.get("contents")
        if not isinstance(contents, list) or not contents:
            raise ValueError("Native contents must be a nonempty array")
        instructions = [body["systemInstruction"]] if "systemInstruction" in body else []
        for content in [*contents, *instructions]:
            if not isinstance(content, dict) or not isinstance(content.get("parts"), list):
                raise ValueError("Native content requires parts")
            for part in content["parts"]:
                if not isinstance(part, dict) or set(part) - set(NATIVE_PART_FIELDS):
                    raise ValueError(
                        "Only text, inline images and application function parts are allowed"
                    )
                for kind, fields in NATIVE_PART_OBJECTS.items():
                    if kind in part and (
                        not isinstance(part[kind], dict) or set(part[kind]) - set(fields)
                    ):
                        raise ValueError(f"Unsupported field in a native {kind} part")
                if "inlineData" in part:
                    inline = part["inlineData"]
                    _image(inline.get("data"), inline.get("mimeType"))
                    images += 1
        tools = body.get("tools", [])
        if not isinstance(tools, list) or any(
            not isinstance(tool, dict) or set(tool) != {"functionDeclarations"} for tool in tools
        ):
            raise ValueError("Only application-executed function declarations are supported")
        tool_config = body.get("toolConfig", {})
        if not isinstance(tool_config, dict) or set(tool_config) - {"functionCallingConfig"}:
            raise ValueError("Only application function-calling configuration is supported")
    elif shape == "openAiChat":
        if body.get("model") != model_id or not isinstance(body.get("messages"), list):
            raise ValueError("Chat requires messages and the exact declared body.model")
        if body.get("stream", False) is not streaming:
            raise ValueError("Chat streaming flag does not match the selected operation")
        if set(body) - set(CHAT_REQUEST_FIELDS):
            raise ValueError("Unsupported custom chat request field")
        modalities = body.get("modalities", ["text"])
        if not isinstance(modalities, list) or any(modality != "text" for modality in modalities):
            raise ValueError("Audio/video/provider-hosted tools are outside this contract")
        for message in body["messages"]:
            if not isinstance(message, dict):
                raise ValueError("Invalid chat message")
            if any(
                name not in CHAT_READ_MESSAGE_FIELDS
                and ignoring_case(name) in CHAT_READ_MESSAGE_FIELDS
                for name in message
            ):
                raise ValueError("Write chat message field names in their usual case")
            # Clients echo an assistant message back with its unused fields as null.
            if any(message.get(name) is not None for name in CHAT_REFUSED_MESSAGE_FIELDS):
                raise ValueError("Audio/video/files are outside this chat contract")
            parts = message.get("content")
            if parts is not None and not isinstance(parts, (str, list)):
                raise ValueError("Chat content must be text or a list of parts")
            if isinstance(parts, list):
                for part in parts:
                    if (
                        not isinstance(part, dict)
                        or set(part) - set(CHAT_PART_FIELDS)
                        or part.get("type") not in {"text", "image_url"}
                        or (part["type"] == "text" and part.get("image_url") is not None)
                    ):
                        raise ValueError(
                            "Only text and inline PNG/JPEG content parts are supported"
                        )
                    if part["type"] == "image_url":
                        image = part.get("image_url")
                        if not isinstance(image, dict) or set(image) - set(CHAT_IMAGE_FIELDS):
                            raise ValueError("Unsupported field in an image part")
                        url = image.get("url")
                        match = (
                            re.fullmatch(
                                r"data:(image/png|image/jpeg);base64,([A-Za-z0-9+/=]+)", url
                            )
                            if isinstance(url, str)
                            else None
                        )
                        if match is None:
                            raise ValueError("Remote media is not supported; use inline PNG/JPEG")
                        _image(match[2], match[1])
                        images += 1
        tools = body.get("tools", [])
        if not isinstance(tools, list) or any(
            not isinstance(tool, dict)
            or tool.get("type") != "function"
            or set(tool) - set(CHAT_TOOL_FIELDS)
            for tool in tools
        ):
            raise ValueError("Only application-executed function tools are supported")
        choice = body.get("tool_choice", "auto")
        if not (
            (isinstance(choice, str) and choice in {"auto", "none", "required"})
            or (
                isinstance(choice, dict)
                and choice.get("type") == "function"
                and set(choice) == set(CHAT_TOOL_CHOICE_FIELDS)
                and isinstance(choice["function"], dict)
                and set(choice["function"]) == set(CHAT_TOOL_CHOICE_FUNCTION_FIELDS)
                and isinstance(choice["function"]["name"], str)
            )
        ):
            raise ValueError("tool_choice can select only application-executed functions")
    else:
        raise ValueError("Unsupported versioned generative contract")
    if images > MAX_IMAGES:
        raise ValueError("Too many inline images")
    return body


def usage_counts(shape: str, response: Mapping[str, Any]) -> tuple[int | None, int | None]:
    """Missing usage is unknown, never a fabricated zero (including streamed responses)."""
    usage = response.get("usageMetadata" if shape == "vertexGemini" else "usage")
    if not isinstance(usage, dict):
        return None, None
    names = (
        ("promptTokenCount", "candidatesTokenCount")
        if shape == "vertexGemini"
        else ("prompt_tokens", "completion_tokens")
    )
    values = tuple(usage.get(name) for name in names)
    return (
        values[0] if type(values[0]) is int and values[0] >= 0 else None,
        values[1] if type(values[1]) is int and values[1] >= 0 else None,
    )
