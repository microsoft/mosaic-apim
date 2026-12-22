"""Our own version of the case in issue #206: people who call with only their Entra token.

The customer's tenant isn't available to us, so this isn't their configuration. It's one that
produces what they reported, built the way an administrator would build it: two teams with Entra
groups and Automatic access, and an old individual grant under General. The services save it, the
compiler renders it, and each call runs through the rendered policy.
"""

import xml.etree.ElementTree as ET
from collections.abc import AsyncIterator

import pytest
from mosaic_api.attribution import AttributionPolicyUpdate
from mosaic_api.budgets import budget_key
from mosaic_api.cost_center_directory import EntraGroupBinding
from mosaic_api.cost_centers import CostCenter, CostCenterResourceAccess
from mosaic_api.domain import (
    DirectoryObject,
    EntitlementCreate,
    EntitlementSubject,
    general_cost_center_id,
    utc_now,
)
from mosaic_api.services.attribution import AttributionService
from policy_double import Answer, Call, run_policy
from test_entra_cost_center_runtime import CENTER, GROUP, OTHER_GROUP, Estate, audit
from test_governed_lifecycle import ACTOR, TENANT, USER

SUPPORT = "costCenter-support"
GENERAL = general_cost_center_id(TENANT)
CLIENT = "99999999-9999-9999-9999-999999999999"
# Ada had a grant before the teams existed. Grace joined later and has only her teams.
ADA, GRACE = USER, "77777777-7777-7777-7777-777777777777"
KINDS = ("model", "mcp", "pool")


class Contoso(Estate):
    """Everyone below is in both teams, and each team has Automatic access to everything."""

    async def open(self) -> None:
        await self.setup_all()
        self.graph.state.objects[OTHER_GROUP] = DirectoryObject(
            object_id=OTHER_GROUP, kind="securityGroup", display_name="Support"
        )
        self.graph.state.group_members[OTHER_GROUP] = [ADA, GRACE]
        await self.center()
        await self.cost_center_records.create_cost_center(
            CostCenter(
                id=SUPPORT,
                tenant_id=TENANT,
                name="Support",
                code="SUP",
                entra_binding=EntraGroupBinding(
                    directory_tenant_id=TENANT,
                    group_object_id=OTHER_GROUP,
                    provenance="attached",
                    verification_state="verified",
                    verified_at=utc_now(),
                ),
                resource_access=[
                    CostCenterResourceAccess(resource=resource, mode="automatic")
                    for resource in self.resources
                ],
            ),
            audit(),
        )
        for center in (CENTER, SUPPORT):
            await self.grants.sync_cost_center_access(ACTOR, center)
        for resource in self.resources:
            await self.grants.create_entitlement(
                ACTOR,
                EntitlementCreate(
                    subject=EntitlementSubject(kind="user", id=self.person.id), resource=resource
                ),
            )

    async def decide(self, **values: object) -> None:
        policies = AttributionService(
            self.cost_center_records,
            directory_repository=self.directory,
            entitlement_repository=self.entitlements,
            gateway_repository=self.gateways,
        )
        revision = (await policies.get(ACTOR)).revision
        await policies.save(
            ACTOR,
            AttributionPolicyUpdate.model_validate(
                {
                    "mode": "header-optional",
                    "undecided": "pick",
                    "revision": revision,
                    **values,
                }
            ),
        )

    async def call(
        self, person: str, header: str | None = None, *, blocked: str | None = None
    ) -> dict[str, Answer]:
        """One person's call to each kind of resource, with their token and nothing else."""

        answers = {}
        for kind, xml in zip(KINDS, await self.fragments(), strict=True):
            scope = "Mcp.Invoke" if kind == "mcp" else "Models.Invoke"
            answers[kind] = run_policy(
                ET.fromstring(xml),
                Call(
                    claims={
                        "oid": [person],
                        "azp": [CLIENT],
                        "scp": [scope],
                        "groups": [GROUP, OTHER_GROUP],
                    },
                    headers={} if header is None else {"x-mosaic-cost-center": header},
                    given={"mosaic-pool-model": "research"},
                ),
                named_values=(
                    {"mosaic-blocked-cost-centers": budget_key(blocked)} if blocked else None
                ),
            )
        return answers


@pytest.fixture
async def contoso() -> AsyncIterator[Contoso]:
    built = Contoso()
    await built.open()
    yield built
    await built.mcps.aclose()
    await built.pools.aclose()
    await built.close()


def charged(answers: dict[str, Answer]) -> dict[str, str]:
    return {kind: answer.cost_center for kind, answer in answers.items() if answer.allowed}


def everywhere(code: str) -> dict[str, str]:
    return dict.fromkeys(KINDS, code)


async def test_the_reported_symptoms_and_their_causes(contoso: Contoso) -> None:
    # Charged to the wrong center: Ada's old grant wins, although both her teams could pay.
    assert charged(await contoso.call(ADA)) == everywhere("general")
    # Charged unpredictably: Grace's teams are equally generous, so an identifier decides.
    lowest = {
        resource.id: min(
            (item.id, item.cost_center_id)
            for item in await contoso.entitlements.list_entitlements(TENANT)
            if item.resource == resource and item.subject.kind == "securityGroup"
        )[1]
        for resource in contoso.resources
    }
    codes = {CENTER: "res", SUPPORT: "sup"}
    assert charged(await contoso.call(GRACE)) == {
        kind: codes[lowest[resource.id]]
        for kind, resource in zip(KINDS, contoso.resources, strict=True)
    }
    # Failing: General's budget is spent, and the call is refused although two teams could pay.
    refused = await contoso.call(ADA, blocked=GENERAL)
    assert {(answer.status, answer.trace["r"]) for answer in refused.values()} == {(403, "budget")}
    assert all("x-mosaic-cost-center" in answer.body for answer in refused.values())
    # Each works as soon as the call names its center, which is why it looked like the header.
    assert charged(await contoso.call(ADA, "RES", blocked=GENERAL)) == everywhere("res")
    assert charged(await contoso.call(GRACE, "sup")) == everywhere("sup")


async def test_an_order_fixes_all_three_without_the_header(contoso: Contoso) -> None:
    await contoso.decide(order=[CENTER, SUPPORT, GENERAL])
    for person in (ADA, GRACE):
        answers = await contoso.call(person)
        assert charged(answers) == everywhere("res")
        assert {(a.trace["s"], a.trace["w"]) for a in answers.values()} == {("inferred", "order")}
    assert charged(await contoso.call(ADA, blocked=GENERAL)) == everywhere("res")
    # The header still picks another center they hold.
    assert charged(await contoso.call(ADA, "general")) == everywhere("general")


async def test_a_center_that_wants_it_explicit_says_what_to_send(contoso: Contoso) -> None:
    await contoso.decide(mode="header-required")
    for answer in (await contoso.call(GRACE)).values():
        assert (answer.status, answer.headers["x-mosaic-error"]) == (403, "cost-center-required")
        assert "res" in answer.body and "sup" in answer.body
    assert charged(await contoso.call(GRACE, "RES")) == everywhere("res")
