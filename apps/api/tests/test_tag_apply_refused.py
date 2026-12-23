"""What a publication keeps of a tag from the token, once an apply fails or it's unpublished.

No gateway has run that expression yet, so this is what an administrator would meet if one didn't
accept it. Each refused case applies a governed publication, has the gateway refuse any policy that
reads tags, applies again with one, and then turns tags off, which is the way back.
"""

from collections.abc import AsyncIterator
from typing import Any, Protocol

import apim_double
import pytest
from conftest import reviewed_unpublish
from mosaic_api.domain import EntitlementSubjectKind, PublishRun, PublishRunStatus
from mosaic_api.repositories import InMemoryGatewayRepository
from mosaic_api.services import mcp_publishing, model_pools, publishing
from mosaic_api.services.publishing import DENY_ALL_POLICY
from mosaic_api.services.self_hosted import same_policy
from mosaic_api.tags import TagSettings, default_tag_settings
from test_governed_lifecycle import ACTOR as MODEL_ACTOR
from test_governed_lifecycle import Harness as ModelHarness
from test_mcp_publishing import ACTOR as MCP_ACTOR
from test_mcp_publishing import Harness as McpHarness
from test_model_pools import ACTOR as POOL_ACTOR
from test_model_pools import _policy as _written
from test_pool_governed import GovernedEstate
from test_tags import claim_tag

READS_TAGS = 'name="mosaic-tags"'


class Tags:
    """The tenant's one claim tag, on or off, for every publishing service."""

    def __init__(self, patch: pytest.MonkeyPatch) -> None:
        self.enabled = False
        self._patch = patch
        for service in (publishing, model_pools, mcp_publishing):
            patch.setattr(service, "load_tags", self._load)

    async def _load(self, _repository: object, tenant_id: str) -> TagSettings:
        return TagSettings.model_validate(
            {
                **default_tag_settings(tenant_id).model_dump(),
                "enabled": self.enabled,
                "definitions": [claim_tag(everywhere=True)],
            }
        )

    def refuse(self) -> None:
        """Have the gateway refuse every policy that reads tags, as it does one it can't parse."""

        parse = apim_double.policy_expression_error

        def refused(xml: str) -> tuple[str, int, int, str] | None:
            return ("set-variable", 1, 1, "Not allowed.") if READS_TAGS in xml else parse(xml)

        self._patch.setattr(apim_double, "policy_expression_error", refused)


@pytest.fixture
def tags(monkeypatch: pytest.MonkeyPatch) -> Tags:
    return Tags(monkeypatch)


class Published(Protocol):
    """One governed publication on an Azure-run gateway, with a caller."""

    gateways: InMemoryGatewayRepository

    async def apply(self) -> PublishRun: ...

    async def unpublish(self) -> PublishRun: ...

    async def record(self) -> Any: ...

    def policies(self) -> tuple[str, str]:
        """Its policy fragment and its API's policy, as the gateway holds them."""
        ...


class Model:
    def __init__(self) -> None:
        self.harness = ModelHarness()
        self.gateways = self.harness.gateways

    async def setup(self) -> None:
        await self.harness.setup()
        await self.harness.grant()
        await self.harness.govern()
        self.publication = await self.record()

    async def apply(self) -> PublishRun:
        return await self.harness.apply()

    async def unpublish(self) -> PublishRun:
        service = self.harness.service
        run = await reviewed_unpublish(service, MODEL_ACTOR, self.harness.publication_id)
        await service.wait_for_idle()
        return await service.get_run(MODEL_ACTOR, run.id)

    async def record(self) -> Any:
        return await self.harness.service.get_publication(
            MODEL_ACTOR, self.harness.publication_id
        )

    def policies(self) -> tuple[str, str]:
        return _documents(self.harness.apim, self.publication)


class Pool:
    def __init__(self) -> None:
        self.estate = GovernedEstate()
        self.gateways = self.estate.gateway_repository

    async def setup(self) -> None:
        await self.estate.setup()
        self.pool = await self.estate.governed_pool()
        await self.estate.grant(self.pool, await self.estate.principal("Ada"))

    async def apply(self) -> PublishRun:
        plan = await self.estate.service.plan(POOL_ACTOR, self.pool.id)
        return await self.estate.apply(self.pool.id, plan)

    async def unpublish(self) -> PublishRun:
        return await self.estate.unpublish(self.pool.id)

    async def record(self) -> Any:
        return await self.estate.service.get_pool(POOL_ACTOR, self.pool.id)

    def policies(self) -> tuple[str, str]:
        return _documents(self.estate.apim, self.pool)


class Server:
    def __init__(self) -> None:
        self.harness = McpHarness()
        self.gateways = self.harness.gateway_repository

    async def setup(self) -> None:
        await self.harness.setup()
        self.id = await self.harness.create()
        self.publication = await self.record()
        principal = await self.harness.principal(
            "tagged-person", "11111111-2222-3333-4444-555555555555"
        )
        await self.harness.entitlement(
            "tagged-grant",
            EntitlementSubjectKind.USER,
            principal.id,
            self.publication.mcp_server_id,
        )

    async def apply(self) -> PublishRun:
        plan = await self.harness.service.plan(MCP_ACTOR, self.id)
        return await self._finished(
            await self.harness.service.apply(MCP_ACTOR, self.id, plan.id)
        )

    async def unpublish(self) -> PublishRun:
        return await self._finished(
            await reviewed_unpublish(self.harness.service, MCP_ACTOR, self.id)
        )

    async def _finished(self, run: PublishRun) -> PublishRun:
        await self.harness.service.wait_for_idle()
        return await self.harness.service.get_run(MCP_ACTOR, self.id, run.id)

    async def record(self) -> Any:
        return await self.harness.service.get_publication(MCP_ACTOR, self.id)

    def policies(self) -> tuple[str, str]:
        return _documents(self.harness.apim, self.publication)


def _documents(apim: Any, item: Any) -> tuple[str, str]:
    return (
        _written(apim, f"policyFragments/{item.fragment_name}"),
        _written(apim, f"apis/{item.api_name}/policies/policy"),
    )


@pytest.fixture(params=[Model, Pool, Server], ids=["model", "pool", "mcp"])
async def published(request: pytest.FixtureRequest) -> AsyncIterator[Published]:
    item = request.param()
    await item.setup()
    yield item


async def _applied(item: Published) -> tuple[str, str]:
    run = await item.apply()
    assert run.status == PublishRunStatus.SUCCEEDED, run.errors
    return item.policies()


async def test_a_refused_tag_leaves_what_the_guide_says(tags: Tags, published: Published) -> None:
    """A model or pool gets back the policy it had. An MCP server's grants are never restored
    after a failed apply, whatever made it fail, so it refuses calls until one succeeds.
    """

    before = await _applied(published)
    assert before[1] != DENY_ALL_POLICY and READS_TAGS not in before[0]
    tags.enabled = True
    tags.refuse()
    failed = await published.apply()
    assert failed.status == (
        PublishRunStatus.FAILED
        if isinstance(published, Server)
        else PublishRunStatus.ROLLED_BACK
    )
    assert any("Not allowed." in error for error in failed.errors), failed.errors
    after = published.policies()
    if isinstance(published, Server):
        assert after[1] == DENY_ALL_POLICY
    else:
        # The gateway lays out again whatever it's given, so only the layout can differ.
        assert all(map(same_policy, after, before))
    # The way back is the same for all three.
    tags.enabled = False
    assert await _applied(published) == before


@pytest.mark.parametrize("step", ["turn tags off and apply", "unpublish"])
async def test_no_publication_keeps_a_tag_a_downgrade_would_meet(
    tags: Tags, published: Published, step: str
) -> None:
    """A version from before tags can't read a record that holds one, and one record it can't read
    fails the whole list. The Tags page doesn't list what's unpublished, so that has to clear it.
    """

    tags.enabled = True
    assert READS_TAGS in (await _applied(published))[0]
    assert "tags" in (await published.record()).model_dump(mode="json")["appliedAccess"]
    if step == "unpublish":
        run = await published.unpublish()
        assert run.status == PublishRunStatus.SUCCEEDED, run.errors
    else:
        tags.enabled = False
        await _applied(published)
    assert "tags" not in (await published.record()).model_dump(mode="json")["appliedAccess"]
    # The review and the run keep what they applied. The upgrade guide says what that means.
    assert _saved_tags(published) == {"plans", "runs"}


def _saved_tags(published: Published) -> set[str]:
    kept = {"plans": published.gateways.publish_plans, "runs": published.gateways.publish_runs}
    return {
        name
        for name, saved in kept.items()
        if any('"tags"' in item.model_dump_json() for item in saved.values())
    }
