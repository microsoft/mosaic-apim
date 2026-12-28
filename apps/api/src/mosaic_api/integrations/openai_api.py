"""The OpenAI API: the hosts MOSAIC sends its key to, and what an administrator is told about each.

OpenAI serves one API at a global host and at one host for each region it offers. The gateway sends
the chosen host a key, so the list is exact and nothing is matched by pattern. Forwarding, limits
and token counting are the ones every Chat Completions provider gets (``chat_policy``), with the
usage step in ``stream_usage``.

Nothing here sends a request: ``provider_key_check`` sends the one MOSAIC makes, when an
administrator asks for it, as ``openai_key_check`` describes.
"""

from dataclasses import dataclass
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict

from mosaic_api.domain import ModelEndpoint, ModelEndpointStatus

OPENAI_LABEL = "OpenAI API"
# The key its prices are entered under, beside Azure's clouds.
OPENAI_CLOUD = "openai"
_BASE_PATHS = frozenset({"", "/v1"})


@dataclass(frozen=True)
class OpenAiRegion:
    """A region OpenAI offers, and whether it also processes requests there or only stores data."""

    name: str
    processes: bool = True


# From https://developers.openai.com/api/docs/guides/data-residency, read 22 December 2026. The
# global host has no region.
OPENAI_HOSTS: dict[str, OpenAiRegion | None] = {
    "api.openai.com": None,
    "us.api.openai.com": OpenAiRegion("United States"),
    "eu.api.openai.com": OpenAiRegion("Europe"),
    "au.api.openai.com": OpenAiRegion("Australia"),
    "jp.api.openai.com": OpenAiRegion("Japan"),
    "in.api.openai.com": OpenAiRegion("India"),
    "ae.api.openai.com": OpenAiRegion("United Arab Emirates"),
    "ca.api.openai.com": OpenAiRegion("Canada", processes=False),
    "sg.api.openai.com": OpenAiRegion("Singapore", processes=False),
    "kr.api.openai.com": OpenAiRegion("South Korea", processes=False),
    "gb.api.openai.com": OpenAiRegion("United Kingdom", processes=False),
}

OPENAI_ENDPOINT_NOTES: tuple[str, ...] = (
    "MOSAIC reaches the OpenAI API with a project key from Key Vault. It stores only the secret's "
    "identifier, and API Management reads the key from Key Vault itself.",
    "MOSAIC sends the key to OpenAI only when an administrator asks: Check key, or, where it's "
    "turned on, reading OpenAI's model list. Both list models and run none. Neither shows which "
    "models the key can call.",
    "Models are declared by their OpenAI model ID.",
)
NO_DISCOVERY_MESSAGE = (
    "MOSAIC doesn't add models from OpenAI's list, because a listed model isn't proof that the key "
    "can call it. Declare the model IDs to serve instead. Model discovery can show the list."
)
KEY_NOT_CHECKED_MESSAGE = (
    "This endpoint's API key hasn't been checked with OpenAI yet. Choose Check key on the "
    "endpoint, or the first request will show whether OpenAI accepts it."
)
# An administrator key manages the whole organization, and can't call a model.
# https://developers.openai.com/api/docs/guides/admin-apis, read 22 December 2026.
_ADMIN_KEY_PREFIX = "sk-admin-"
ADMIN_KEY_MESSAGE = (
    "This is an OpenAI administrator key. It manages your whole organization and can't call a "
    "model, so a gateway must never hold it. Use a project's API key instead."
)
REGISTER_AS_OPENAI_MESSAGE = (
    "That's OpenAI's own address. Register it as the OpenAI API instead, so MOSAIC can check its "
    "key and count the tokens of streamed calls"
)


def _folded(host: str | None) -> str:
    return (host or "").casefold().rstrip(".")


def is_openai_host(host: str | None) -> bool:
    """Whether a host is one the OpenAI API is served from."""

    return _folded(host) in OPENAI_HOSTS


def is_openai_domain(host: str | None) -> bool:
    """Whether a host is any of OpenAI's, including one MOSAIC won't send a key to."""

    folded = _folded(host)
    return folded == "openai.com" or folded.endswith(".openai.com")


def is_admin_key(key: str) -> bool:
    """Whether a key is an OpenAI administrator key, by the prefix OpenAI gives them."""

    return key.strip().casefold().startswith(_ADMIN_KEY_PREFIX)


class OpenAiEndpointUrl(BaseModel):
    """An address of the OpenAI API. The gateway sends it a key, so only a known host is taken."""

    model_config = ConfigDict(frozen=True)

    host: str

    @classmethod
    def parse(cls, value: str) -> "OpenAiEndpointUrl":
        expected = (
            "The OpenAI API's address is https://api.openai.com, or a region's own, such as "
            "https://eu.api.openai.com"
        )
        try:
            parts = urlsplit(value.strip())
            port = parts.port
        except ValueError:
            raise ValueError(expected) from None
        if (
            parts.scheme.casefold() != "https"
            or not is_openai_host(parts.hostname)
            or parts.username is not None
            or parts.password is not None
            or port not in {None, 443}
            or parts.query
            or parts.fragment
        ):
            raise ValueError(f"{expected}, over https with no port, query or fragment")
        if parts.path.rstrip("/").casefold() not in _BASE_PATHS:
            raise ValueError(f"{expected}, without an operation path")
        return cls(host=_folded(parts.hostname))

    @property
    def origin(self) -> str:
        return f"https://{self.host}"

    @property
    def region(self) -> OpenAiRegion | None:
        return OPENAI_HOSTS[self.host]

    @property
    def label(self) -> str:
        """What an endpoint here is called until it's given a name."""

        return OPENAI_LABEL if self.region is None else f"{OPENAI_LABEL} ({self.region.name})"


# -- what a review and an endpoint's page say ------------------------------------------------


def region_notice(host: str | None, *, project_of: str = "The key's") -> str:
    """Where OpenAI keeps and processes what this address is sent, as OpenAI describes it.

    ``project_of`` says whose project has to be set up for a region: a key's, or, for a gateway
    that signs in without one, its service account's.
    """

    region = OPENAI_HOSTS.get(_folded(host))
    if region is None:
        return (
            "This is OpenAI's global address, which doesn't promise a country for storing or "
            "processing requests. A regional address does."
        )
    if region.processes:
        return (
            f"OpenAI stores and processes these requests in this region: {region.name}. "
            f"{project_of} project has to be set up for it at OpenAI."
        )
    return (
        f"OpenAI stores this data in this region: {region.name}. It may process requests in other "
        f"countries. {project_of} project has to be set up for the region at OpenAI."
    )


def key_concern(endpoint: ModelEndpoint) -> str | None:
    """Why the key might not work, as of its last check, or None once OpenAI accepted it."""

    if endpoint.access.can_read:
        return None
    if endpoint.azure_cloud == "government":
        # Check key can't run there: MOSAIC never reads a key kept in Azure Government.
        return endpoint.access.message
    if endpoint.status == ModelEndpointStatus.PENDING:
        return KEY_NOT_CHECKED_MESSAGE
    return endpoint.access.message or KEY_NOT_CHECKED_MESSAGE


def publication_notices(endpoint: ModelEndpoint) -> list[str]:
    """What an administrator is told before publishing a model reached with an OpenAI key."""

    concern = key_concern(endpoint)
    return [region_notice(endpoint.endpoint.host), *([concern] if concern else [])]
