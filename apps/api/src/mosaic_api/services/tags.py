"""Reads and saves the tenant's tags, and says which gateways record them yet. See ADR 0099.

Saving changes what the next apply compiles. It never touches a gateway or a grant.
"""

from collections.abc import Iterable
from typing import Any

import structlog

from mosaic_api.cost_centers import COST_CENTERS_BUSY, COST_CENTERS_SCOPE
from mosaic_api.domain import (
    McpAccessSnapshot,
    ModelAccessSnapshot,
    PoolAccessSnapshot,
    utc_now,
)
from mosaic_api.errors import ConflictError, ValidationError
from mosaic_api.integrations.tag_policy import MAX_TAG_BYTES, tag_policy_bytes
from mosaic_api.repositories import CostCenterRepository, GatewayRepository
from mosaic_api.services.cost_centers import cost_center_audit, load_book
from mosaic_api.services.directory import Actor
from mosaic_api.services.model_access import scope_lease
from mosaic_api.tags import (
    TagDefinition,
    TagPreview,
    TagPreviewRequest,
    TagPublication,
    TagRules,
    TagSettings,
    TagSettingsUpdate,
    TagSettingsView,
    applied_tags,
    default_tag_settings,
    recorded_value,
)

logger = structlog.get_logger()

CHANGED = "The tags changed since you opened them. Reload and try again."
AccessSnapshot = ModelAccessSnapshot | McpAccessSnapshot | PoolAccessSnapshot


async def load_tags(repository: CostCenterRepository | None, tenant_id: str) -> TagSettings | None:
    return None if repository is None else await repository.get_tag_settings(tenant_id)


def _policy_bytes(rules: TagRules, codes: dict[str, str]) -> int:
    """What every claim tag would add to one policy that all of them reached."""

    return tag_policy_bytes(
        [
            item.compiled(
                ()
                if item.everywhere
                else [codes[use.cost_center_id] for use in item.uses if use.cost_center_id in codes]
            )
            for item in rules.definitions
            if item.source == "claim"
        ]
    )


class TagService:
    def __init__(
        self, repository: CostCenterRepository, *, gateway_repository: GatewayRepository
    ) -> None:
        self._repository = repository
        self._gateways = gateway_repository

    async def get(self, actor: Actor) -> TagSettingsView:
        """The saved tags, without places that have been deleted since they were saved."""

        saved = await self._repository.get_tag_settings(actor.tenant_id)
        rules = saved or default_tag_settings(actor.tenant_id)
        codes, models = await self._places(actor.tenant_id)
        definitions = [
            item.model_copy(
                update={
                    "uses": [
                        use
                        for use in item.uses
                        if use.cost_center_id in codes or use.model_api_id in models
                    ]
                }
            )
            for item in rules.definitions
        ]
        return TagSettingsView(
            revision=saved.etag if saved else None,
            enabled=rules.enabled,
            personal_claims_allowed=rules.personal_claims_allowed,
            definitions=definitions,
            personal_keys=[item.key for item in definitions if item.personal],
            policy_bytes=_policy_bytes(rules, codes),
            policy_limit_bytes=MAX_TAG_BYTES,
            publications=await self._publications(actor.tenant_id, rules),
        )

    async def _places(self, tenant_id: str) -> tuple[dict[str, str], set[str]]:
        """Each cost center's code by ID, and every model API's ID."""

        book = await load_book(self._repository, tenant_id)
        models = await self._gateways.list_model_apis(tenant_id)
        return (
            {item.id: item.code.casefold() for item in book.by_id.values()},
            {item.id for item in models},
        )

    async def _publications(self, tenant_id: str, rules: TagRules) -> list[TagPublication]:
        """Every applied publication that records a tag, or will once it's applied again."""

        found: list[TagPublication] = []

        def add(
            kind: Any, item: Any, snapshot: AccessSnapshot | None, model_api_id: str | None = None
        ) -> None:
            if snapshot is None or item.unpublished_at is not None:
                return
            wanted = applied_tags(
                rules,
                snapshot.grants,
                tokens=snapshot.settings.entra_enabled,
                model_api_id=model_api_id,
            )
            if not wanted and not snapshot.tags:
                return
            found.append(
                TagPublication(
                    kind=kind,
                    id=item.id,
                    name=item.display_name,
                    gateway_id=item.gateway_id,
                    applied_keys=[tag.key for tag in snapshot.tags],
                    wanted_keys=[tag.key for tag in wanted],
                    waiting=wanted != snapshot.tags,
                )
            )

        for model in await self._gateways.list_publications(tenant_id):
            add("model", model, model.applied_access, model.model_api_id)
        for server in await self._gateways.list_mcp_publications(tenant_id):
            add("mcp", server, server.applied_access)
        for pool in await self._gateways.list_model_pools(tenant_id):
            add("pool", pool, pool.applied_access)
        return sorted(found, key=lambda item: (not item.waiting, item.name.casefold(), item.id))

    async def save(self, actor: Actor, request: TagSettingsUpdate) -> TagSettingsView:
        """Replace every tag over the revision that was read. Nothing reaches a gateway yet."""

        async with scope_lease(
            self._gateways, actor.tenant_id, COST_CENTERS_SCOPE, busy_message=COST_CENTERS_BUSY
        ):
            saved = await self._repository.get_tag_settings(actor.tenant_id)
            if (saved.etag if saved else None) != request.revision:
                raise ConflictError(CHANGED, details={"reason": "tagsChanged"})
            before = saved or default_tag_settings(actor.tenant_id)
            codes, models = await self._places(actor.tenant_id)
            self._check_places(request.definitions, codes, models)
            size = _policy_bytes(request, codes)
            if size > MAX_TAG_BYTES:
                raise ValidationError(
                    f"Together these tags would add {size:,} bytes to a policy; the most they may "
                    f"add is {MAX_TAG_BYTES:,}. Use fewer allowed values or cost centers.",
                    details={"reason": "tagsTooLarge", "bytes": size, "limit": MAX_TAG_BYTES},
                )
            settings = before.model_copy(
                update={
                    "enabled": request.enabled,
                    "personal_claims_allowed": request.personal_claims_allowed,
                    "definitions": request.definitions,
                    "updated_at": utc_now(),
                }
            )
            await self._repository.save_tag_settings(
                settings,
                cost_center_audit(
                    actor,
                    "tags.updated",
                    settings.id,
                    _changes(before, settings),
                    resource_type="tagSettings",
                ),
            )
        logger.info(
            "tags_updated",
            tenant_id=actor.tenant_id,
            enabled=settings.enabled,
            tags=len(settings.definitions),
            personal_claims_allowed=settings.personal_claims_allowed,
        )
        return await self.get(actor)

    @staticmethod
    def _check_places(
        definitions: Iterable[TagDefinition], codes: dict[str, str], models: set[str]
    ) -> None:
        for item in definitions:
            for use in item.uses:
                if use.cost_center_id not in codes and use.model_api_id not in models:
                    kind, id_ = use.place
                    raise ValidationError(
                        f"The tag {item.key} is used on a cost center or model that no longer "
                        "exists. Reload and try again.",
                        details={"reason": "unknownPlace", "key": item.key, kind: id_},
                    )

    @staticmethod
    def preview(request: TagPreviewRequest) -> TagPreview:
        """What a claim's text would be recorded as. Nothing is stored or logged."""

        tag = request.definition
        if tag.claim is None:
            raise ValidationError("A static tag doesn't read a claim")
        return TagPreview(value=recorded_value(tag.compiled(), {tag.claim: [request.text]}))


def _changes(before: TagRules, after: TagRules) -> dict[str, Any]:
    """What an audit reader needs: each setting and tag that changed, before and after."""

    changes: dict[str, Any] = {
        name: {"from": getattr(before, name), "to": getattr(after, name)}
        for name in ("enabled", "personal_claims_allowed")
        if getattr(before, name) != getattr(after, name)
    }
    old = {item.key: item.model_dump(mode="json") for item in before.definitions}
    new = {item.key: item.model_dump(mode="json") for item in after.definitions}
    tags = {
        key: {"from": old.get(key), "to": new.get(key)}
        for key in sorted({*old, *new})
        if old.get(key) != new.get(key)
    }
    return {**changes, **({"tags": tags} if tags else {})}
