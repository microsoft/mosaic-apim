"""Ordinary APIs as a governed resource, next to models and MCP servers. See ADR 0054."""

from datetime import datetime
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import Field, field_validator

from mosaic_api.domain import (
    AiBackendKind,
    CatalogVisibility,
    Entity,
    MosaicModel,
    deterministic_id,
    utc_now,
)
from mosaic_api.observed import ObservedOperation

# What an API Management API is governed as. An API has one of these at most.
GovernedAs = Literal["api", "modelApi", "mcpServer"]


class GovernedApi(Entity):
    """An API Management API an administrator adopted as an ordinary API.

    Desired state, like a model API or an MCP server: it says MOSAIC governs this API, and it
    survives the sweep that rebuilds ``observed-state`` on every sync. Adopting writes this record
    and nothing in Azure. The API's own settings keep deciding who can call it.
    """

    entity_type: Literal["governedApi"] = "governedApi"
    gateway_id: str
    api_name: str
    display_name: str
    path: str
    service_url: str | None = None
    protocols: list[str] = Field(default_factory=list)
    api_type: str | None = None
    api_revision: str | None = None
    api_version: str | None = None
    subscription_required: bool = True
    operation_count: int = 0
    product_names: list[str] = Field(default_factory=list)
    # Written by administrators, so adopting the API again carries these forward.
    visibility: CatalogVisibility = CatalogVisibility.CATALOG
    summary: str | None = None
    owning_team: str | None = None
    contact_url: str | None = None
    adopted_from_snapshot_id: str
    adopted_at: datetime = Field(default_factory=utc_now)
    adopted_by: str | None = None


class GovernedApiUpdate(MosaicModel):
    """What administrators write about an API. Omitted fields stay as they are.

    An empty or null text clears it. ``visibility`` can't be cleared, so null leaves it alone.
    """

    visibility: CatalogVisibility | None = None
    summary: str | None = Field(default=None, max_length=2000)
    owning_team: str | None = Field(default=None, max_length=200)
    contact_url: str | None = Field(
        default=None,
        max_length=2000,
        description="Where to reach the owning team: an https, http or mailto link.",
    )

    @field_validator("summary", "owning_team", "contact_url", mode="before")
    @classmethod
    def _trimmed(cls, value: Any) -> Any:
        return value.strip() or None if isinstance(value, str) else value

    @field_validator("contact_url")
    @classmethod
    def _followable(cls, value: str | None) -> str | None:
        """Allow only links that are safe to render, because people will click this one."""

        if value is not None and not _is_contact_link(value):
            raise ValueError("Enter a link that starts with https://, http:// or mailto:")
        return value


def _is_contact_link(value: str) -> bool:
    if not value.isprintable() or " " in value:
        return False
    try:
        parts = urlsplit(value)
        if parts.scheme == "mailto":
            return "@" in parts.path.strip("@")
        web = parts.scheme in {"https", "http"}
        return web and bool(parts.hostname) and "@" not in parts.netloc
    except ValueError:
        return False


class GovernedApiCandidate(MosaicModel):
    """An API on the gateway, and what it's governed as already, if anything."""

    api_name: str
    display_name: str
    path: str
    service_url: str | None = None
    api_type: str | None = None
    subscription_required: bool = True
    operation_count: int = 0
    product_names: list[str] = Field(default_factory=list)
    # The model provider MOSAIC recognizes behind the API. Such an API usually belongs in Models.
    ai_kind: AiBackendKind = AiBackendKind.NONE
    # The first of them, when records older than the one-kind rule give an API two.
    governed_as: GovernedAs | None = None
    # True, or null when that sync couldn't say and this is what an earlier one saw.
    in_latest_sync: bool | None = None


class GovernedApiCandidateList(MosaicModel):
    gateway_id: str
    snapshot_id: str | None = None
    last_synced_at: datetime | None = None
    candidates: list[GovernedApiCandidate] = Field(default_factory=list)


class GovernedApiDetail(MosaicModel):
    """A governed API with what the gateway's latest sync says about it."""

    api: GovernedApi
    # False once the API is gone from API Management. The record stays until someone removes it.
    # Null when the latest sync couldn't read everything, so it can't say either way.
    in_latest_sync: bool | None
    last_synced_at: datetime | None = None
    operations: list[ObservedOperation] = Field(default_factory=list)


def governed_api_id(tenant_id: str, gateway_id: str, api_name: str) -> str:
    """Deterministic, so adopting an API again updates its record instead of duplicating it."""

    return deterministic_id("governedApi", tenant_id, gateway_id, api_name)
