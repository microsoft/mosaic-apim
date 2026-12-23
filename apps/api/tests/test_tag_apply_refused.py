"""What callers keep when a gateway refuses the first policy that reads a tag from their token.

No gateway has run that expression yet, so this is what an administrator would meet if one didn't
accept it. Each case applies a governed publication, has the gateway refuse any policy that reads
tags, applies again with one, and then turns tags off, which is the way back.
"""

from collections.abc import Awaitable, Callable

import apim_double
import pytest
from mosaic_api.domain import EntitlementSubjectKind, PublishRun, PublishRunStatus
from mosaic_api.services import mcp_publishing, model_pools, publishing
from mosaic_api.services.publishing import DENY_ALL_POLICY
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


async def _refused_then_off(
    tags: Tags, apply: Callable[[], Awaitable[PublishRun]], read: Callable[[], tuple[str, str]]
) -> tuple[tuple[str, str], tuple[str, str]]:
    """Both policy documents before the tag, and after the gateway refused it.

    It ends with tags off and applied, when the documents have to be the first ones again.
    """

    first = await apply()
    assert first.status == PublishRunStatus.SUCCEEDED, first.errors
    before = read()
    assert before[1] != DENY_ALL_POLICY and READS_TAGS not in before[0]
    tags.enabled = True
    tags.refuse()
    failed = await apply()
    assert failed.status == PublishRunStatus.FAILED
    assert any("Not allowed." in error for error in failed.errors), failed.errors
    after = read()
    tags.enabled = False
    last = await apply()
    assert last.status == PublishRunStatus.SUCCEEDED, last.errors
    assert read() == before
    return before, after


async def test_a_model_goes_back_to_the_policy_it_had(tags: Tags) -> None:
    harness = ModelHarness()
    await harness.setup()
    await harness.grant()
    await harness.govern()
    publication = await harness.service.get_publication(MODEL_ACTOR, harness.publication_id)

    def read() -> tuple[str, str]:
        return (
            _written(harness.apim, f"policyFragments/{publication.fragment_name}"),
            _written(harness.apim, f"apis/{publication.api_name}/policies/policy"),
        )

    before, after = await _refused_then_off(tags, harness.apply, read)
    assert after == before
    await harness.close()


async def test_a_pool_goes_back_to_the_policy_it_had(tags: Tags) -> None:
    governed = GovernedEstate()
    await governed.setup()
    pool = await governed.governed_pool()
    await governed.grant(pool, await governed.principal("Ada"))

    async def apply() -> PublishRun:
        return await governed.apply(pool.id, await governed.service.plan(POOL_ACTOR, pool.id))

    def read() -> tuple[str, str]:
        return (
            _written(governed.apim, f"policyFragments/{pool.fragment_name}"),
            _written(governed.apim, f"apis/{pool.api_name}/policies/policy"),
        )

    before, after = await _refused_then_off(tags, apply, read)
    assert after == before


async def test_an_mcp_server_refuses_calls_until_tags_are_off_and_applied(tags: Tags) -> None:
    """An MCP server's failed apply never restores a grant, whatever made it fail."""

    harness = McpHarness()
    await harness.setup()
    publication_id = await harness.create()
    publication = await harness.service.get_publication(MCP_ACTOR, publication_id)
    principal = await harness.principal(
        "tagged-person", "11111111-2222-3333-4444-555555555555"
    )
    await harness.entitlement(
        "tagged-grant", EntitlementSubjectKind.USER, principal.id, publication.mcp_server_id
    )

    async def apply() -> PublishRun:
        plan = await harness.service.plan(MCP_ACTOR, publication_id)
        run = await harness.service.apply(MCP_ACTOR, publication_id, plan.id)
        await harness.service.wait_for_idle()
        return await harness.service.get_run(MCP_ACTOR, publication_id, run.id)

    def read() -> tuple[str, str]:
        return (
            _written(harness.apim, f"policyFragments/{publication.fragment_name}"),
            _written(harness.apim, f"apis/{publication.api_name}/policies/policy"),
        )

    _, after = await _refused_then_off(tags, apply, read)
    assert after[1] == DENY_ALL_POLICY
