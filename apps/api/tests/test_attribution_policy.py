"""Which cost center each kind of call is charged to, by running the compiled policies.

Every scenario runs through ``policy_double`` on a model, a pool model and an MCP server, and is
compared with ``attribution.resolve``, which MOSAIC uses to explain the same decision.
"""

import itertools
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from datetime import UTC, datetime
from functools import cached_property
from typing import Any, Literal

import pytest
from apim_double import policy_expression_error
from mosaic_api.attribution import (
    AttributionCaller,
    AttributionException,
    AttributionPolicy,
    AttributionPriority,
    describe_attribution,
    grant_attribution,
    ordered_grants,
    resolve,
)
from mosaic_api.domain import (
    Entitlement,
    EntitlementResource,
    EntitlementSubject,
    EntitlementSubjectKind,
    ModelAccessSettings,
    Principal,
    PrincipalKind,
)
from mosaic_api.integrations.access_policy import (
    grant_counter_identity,
    render_governed_policy,
)
from mosaic_api.model_pools import pool_key_name
from policy_double import Answer, Call, run_policy
from test_access_policy import _fragment as _model_fragment
from test_access_policy import _grant as _model_grant
from test_access_policy import _group_grant as _model_group_grant
from test_access_policy import _publication as _model_publication
from test_access_policy import _snapshot as _model_snapshot
from test_mcp_access_policy import _fragment as _mcp_fragment
from test_mcp_access_policy import _grant as _mcp_grant
from test_mcp_access_policy import _group_grant as _mcp_group_grant
from test_mcp_access_policy import _publication as _mcp_publication
from test_mcp_access_policy import _snapshot as _mcp_snapshot
from test_pool_policy_governed import GPT, POOL_ID, _pool
from test_pool_policy_governed import _fragment as _pool_fragment
from test_pool_policy_governed import _grant as _pool_grant
from test_pool_policy_governed import _group_grant as _pool_group_grant
from test_pool_policy_governed import _snapshot as _pool_snapshot

Kind = Literal["model", "pool", "mcp"]
KINDS: tuple[Kind, ...] = ("model", "pool", "mcp")
TENANT = "11111111-1111-1111-1111-111111111111"
HEADER = "x-mosaic-cost-center"
RESOURCE = {
    "model": EntitlementResource(kind="modelApi", id="model-1"),
    "pool": EntitlementResource(kind="poolModel", id=GPT, scope_id="pool-1"),
    "mcp": EntitlementResource(kind="mcpServer", id="server-1"),
}
MEGAN = "00000001-3333-3333-3333-333333333333"
AGENT = "00000002-3333-3333-3333-333333333333"
OTHER = "00000003-3333-3333-3333-333333333333"
# A cost center whose code starts like a mode's name, so the two can't be confused.
INSIGHTS, SUPPORT, FINANCE, GENERAL = "cc-insights", "cc-support", "cc-finance", "cc-general"
CODES = {INSIGHTS: "insights", SUPPORT: "Required.CS", FINANCE: "FIN-310", GENERAL: "general"}
CENTER_GROUPS = {
    INSIGHTS: "0000000a-cccc-cccc-cccc-cccccccccccc",
    SUPPORT: "0000000b-cccc-cccc-cccc-cccccccccccc",
    FINANCE: "0000000c-cccc-cccc-cccc-cccccccccccc",
}
TEAM = "0000000d-cccc-cccc-cccc-cccccccccccc"


class Access:
    """One resource's grants, compiled under a policy as MOSAIC compiles them."""

    def __init__(self, kind: Kind, policy: AttributionPolicy | None = None) -> None:
        self.kind = kind
        self.policy = policy
        self.grants: list[Any] = []

    def _add(
        self, build: Any, center: str, subject: EntitlementSubject, object_id: str, **values: Any
    ) -> "Access":
        number = len(self.grants) + 1
        principal_kind = {
            EntitlementSubjectKind.USER: PrincipalKind.USER,
            EntitlementSubjectKind.APPLICATION: PrincipalKind.AGENT_IDENTITY,
            EntitlementSubjectKind.SECURITY_GROUP: PrincipalKind.SECURITY_GROUP,
        }[subject.kind]
        entitlement = Entitlement(
            id=f"entitlement-{number}",
            tenant_id=TENANT,
            subject=subject,
            resource=RESOURCE[self.kind],
            cost_center_id=center,
            enabled=True,
        )
        principal = Principal(
            id=subject.id, tenant_id=TENANT, object_id=object_id, kind=principal_kind
        )
        default = bool(values.pop("default", False))
        if self.kind == "pool" and subject.kind != EntitlementSubjectKind.SECURITY_GROUP:
            values["key_name"] = pool_key_name(TENANT, POOL_ID, subject.id, center)
        grant = build(
            number,
            **({"model": GPT} if self.kind == "pool" else {}),
            object_id=object_id,
            # Later grants are older, so no order passes just because grants were added in it.
            granted_at=datetime(2026, 1, 28 - number, tzinfo=UTC),
            default_cost_center=default,
            required_cost_center_group_id=CENTER_GROUPS.get(center),
            attribution=grant_attribution(
                entitlement,
                principal,
                self.policy,
                default_for_subject=default,
                tenant_default_id=GENERAL,
            ),
            **values,
        )
        charged = {
            "subject": subject,
            "cost_center_id": center,
            "cost_center_code": CODES[center],
        }
        self.grants.append(grant.model_copy(update=charged))
        return self

    def person(self, center: str, object_id: str = MEGAN, **values: Any) -> "Access":
        build = {"model": _model_grant, "pool": _pool_grant, "mcp": _mcp_grant}[self.kind]
        kind = (
            EntitlementSubjectKind.APPLICATION
            if object_id == AGENT
            else EntitlementSubjectKind.USER
        )
        subject = EntitlementSubject(kind=kind, id=f"principal-{object_id[:8]}")
        return self._add(build, center, subject, object_id, **values)

    def automatic(self, center: str, **values: Any) -> "Access":
        """A cost center's Automatic access: its own group's grant."""

        build = {
            "model": _model_group_grant,
            "pool": _pool_group_grant,
            "mcp": _mcp_group_grant,
        }[self.kind]
        subject = EntitlementSubject(
            kind=EntitlementSubjectKind.SECURITY_GROUP, id=f"group-{center}"
        )
        return self._add(build, center, subject, CENTER_GROUPS[center], **values)

    @cached_property
    def fragment(self) -> ET.Element:
        if self.kind == "model":
            return _model_fragment(_model_snapshot(grants=self.grants))
        if self.kind == "pool":
            return _pool_fragment(_pool_snapshot(*self.grants))
        return _mcp_fragment(_mcp_snapshot(grants=self.grants))

    def key(self, index: int) -> str:
        grant = self.grants[index]
        return str(grant.key_name if self.kind == "pool" else grant.subscription_name)

    def identity(self, grant: Any) -> str:
        owner = {"model": _model_publication, "pool": _pool, "mcp": _mcp_publication}[self.kind]()
        return grant_counter_identity(owner, grant)

    def call(
        self,
        caller: AttributionCaller | None = None,
        header: str | Sequence[str] | None = None,
        *,
        subscription: str | None = None,
        claims: dict[str, list[str]] | None = None,
        named_values: dict[str, str] | None = None,
    ) -> Answer:
        return run_policy(
            self.fragment,
            Call(
                claims=_claims(self.kind, caller) if caller else claims,
                subscription=subscription,
                headers={} if header is None else {HEADER: header},
                given={"mosaic-pool-model": "gpt-4o"},
            ),
            named_values=named_values,
        )


def _claims(kind: Kind, caller: AttributionCaller) -> dict[str, list[str]]:
    prefix = "Mcp" if kind == "mcp" else "Models"
    claims = {"oid": [caller.object_id], "azp": [OTHER]}
    if caller.application:
        claims["roles"] = [f"{prefix}.Invoke.Application"]
    else:
        claims["scp"] = [f"{prefix}.Invoke"]
    if caller.groups_missing:
        claims["_claim_names"] = ['{"groups":"src1"}']
    else:
        claims["groups"] = sorted(caller.group_ids)
    return claims


def _member(*centers: str, extra: Sequence[str] = (), **values: Any) -> AttributionCaller:
    groups = frozenset([*(CENTER_GROUPS[center] for center in centers), *extra])
    return AttributionCaller(object_id=MEGAN, group_ids=groups, **values)


def _priority(object_id: str, *centers: str, group: bool = False) -> AttributionPriority:
    return AttributionPriority(
        principal_id=f"principal-{object_id[:8]}",
        object_id=object_id,
        kind="securityGroup" if group else "user",
        display_name="Someone",
        cost_center_ids=list(centers),
    )


def _center_mode(center: str, mode: Any) -> AttributionException:
    return AttributionException(scope="costCenter", cost_center_id=center, mode=mode)


# -- the customer's symptoms, reproduced on today's order ----------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_today_an_old_individual_grant_outranks_a_teams_automatic_access(kind: Kind) -> None:
    """Calls without the header are charged to General although the team's center is available."""

    access = Access(kind).automatic(INSIGHTS).person(GENERAL, default=True)
    answer = access.call(_member(INSIGHTS))
    assert (answer.cost_center, answer.trace["s"], answer.trace["w"]) == (
        "general",
        "inferred",
        "default",
    )
    named = access.call(_member(INSIGHTS), "INSIGHTS")
    assert (named.cost_center, named.trace["s"], named.trace["w"]) == ("insights", "header", "")


@pytest.mark.parametrize("kind", KINDS)
def test_today_a_member_of_two_centers_is_charged_by_an_identifier(kind: Kind) -> None:
    """Two equally generous Automatic grants: the lower entitlement ID decides who pays."""

    first = Access(kind).automatic(SUPPORT).automatic(INSIGHTS)
    second = Access(kind).automatic(INSIGHTS).automatic(SUPPORT)
    caller = _member(INSIGHTS, SUPPORT)
    assert first.call(caller).cost_center == "required.cs"
    assert second.call(caller).cost_center == "insights"


@pytest.mark.parametrize("kind", KINDS)
def test_the_organizations_order_fixes_both(kind: Kind) -> None:
    policy = AttributionPolicy(order=[INSIGHTS, SUPPORT])
    old = Access(kind, policy).automatic(INSIGHTS).person(GENERAL, default=True)
    answer = old.call(_member(INSIGHTS))
    assert (answer.cost_center, answer.trace["w"]) == ("insights", "order")
    for centers in ((INSIGHTS, SUPPORT), (SUPPORT, INSIGHTS)):
        access = Access(kind, policy)
        for center in centers:
            access.automatic(center)
        assert access.call(_member(INSIGHTS, SUPPORT)).cost_center == "insights"


@pytest.mark.parametrize("kind", KINDS)
def test_a_blocked_center_the_gateway_chose_says_how_to_charge_another(kind: Kind) -> None:
    """The call fails although another grant would work, so the refusal names the way out."""

    from mosaic_api.budgets import budget_key

    access = Access(kind).automatic(INSIGHTS).person(GENERAL, default=True)
    blocked = {"mosaic-blocked-cost-centers": budget_key(GENERAL)}
    refused = access.call(_member(INSIGHTS), named_values=blocked)
    assert refused.status == 403 and refused.trace["r"] == "budget"
    assert "send the x-mosaic-cost-center header" in refused.body
    assert access.call(_member(INSIGHTS), "insights", named_values=blocked).allowed
    named = access.call(_member(INSIGHTS), "general", named_values=blocked)
    assert named.status == 403 and "header" not in named.body


@pytest.mark.parametrize("kind", KINDS)
def test_a_blocked_center_never_offers_a_header_the_gateway_ignores(kind: Kind) -> None:
    from mosaic_api.budgets import budget_key

    policy = AttributionPolicy(order=[INSIGHTS], exceptions=[_center_mode(INSIGHTS, "infer-only")])
    access = Access(kind, policy).automatic(INSIGHTS).person(GENERAL)
    blocked = {"mosaic-blocked-cost-centers": budget_key(INSIGHTS)}
    for header in (None, "general"):
        refused = access.call(_member(INSIGHTS), header, named_values=blocked)
        assert refused.trace["r"] == "budget"
        assert "only an administrator can change it" in refused.body
        assert "send the" not in refused.body
    # Someone who isn't a member has their header followed, so it's still the way out.
    general = {"mosaic-blocked-cost-centers": budget_key(GENERAL)}
    assert "send the x-mosaic" in access.call(_member(), named_values=general).body


# -- each path, with and without the header ------------------------------------------------------


@pytest.mark.parametrize("kind", ("model", "pool"))
@pytest.mark.parametrize("mode", ("header-optional", "header-required", "infer-only"))
def test_a_key_always_charges_its_own_center(kind: Kind, mode: Any) -> None:
    access = Access(kind, AttributionPolicy(mode=mode, order=[INSIGHTS]))
    access.person(INSIGHTS).person(GENERAL)
    for index, code in ((0, "insights"), (1, "general")):
        for caller in (None, _member(INSIGHTS)):
            answer = access.call(caller, subscription=access.key(index))
            assert (answer.cost_center, answer.trace["s"], answer.trace["w"]) == (code, "key", "")
            assert access.call(caller, code, subscription=access.key(index)).cost_center == code
    conflicting = access.call(None, "general", subscription=access.key(0))
    if mode == "infer-only":
        assert conflicting.cost_center == "insights"
    else:
        assert (conflicting.status, conflicting.headers["x-mosaic-error"]) == (
            403,
            "cost-center-mismatch",
        )


@pytest.mark.parametrize("kind", KINDS)
def test_an_agent_is_charged_for_its_own_grants_and_an_agent_user_for_the_persons(
    kind: Kind,
) -> None:
    policy = AttributionPolicy(order=[SUPPORT, INSIGHTS])
    access = Access(kind, policy).person(INSIGHTS, AGENT).automatic(SUPPORT).person(GENERAL)
    agent = AttributionCaller(
        AGENT, application=True, group_ids=frozenset({CENTER_GROUPS[INSIGHTS]})
    )
    assert access.call(agent).cost_center == "insights"
    # A token exchanged on a person's behalf carries that person's oid and groups.
    assert access.call(_member(SUPPORT)).cost_center == "required.cs"
    # An application's token never reaches a person's grant, whatever the header says.
    as_person = AttributionCaller(MEGAN, application=True)
    # A pool says the same to everyone who holds nothing, so it never says which models it serves.
    unheld = "no-grant" if kind == "pool" else "cost-center"
    assert access.call(as_person, "general").trace["r"] == unheld
    assert access.call(as_person).trace["r"] == "no-grant"


@pytest.mark.parametrize("kind", KINDS)
def test_a_required_center_is_only_charged_by_name(kind: Kind) -> None:
    policy = AttributionPolicy(exceptions=[_center_mode(FINANCE, "header-required")])
    alone = Access(kind, policy).automatic(FINANCE)
    refused = alone.call(_member(FINANCE))
    assert (refused.status, refused.trace["r"], refused.headers["x-mosaic-error"]) == (
        403,
        "cost-center-required",
        "cost-center-required",
    )
    assert "x-mosaic-cost-center" in refused.body and "fin-310" in refused.body
    assert alone.call(_member(FINANCE), "fin-310").cost_center == "fin-310"
    both = Access(kind, policy).automatic(FINANCE).person(GENERAL)
    assert both.call(_member(FINANCE)).cost_center == "general"


@pytest.mark.parametrize("kind", KINDS)
def test_an_infer_only_center_ignores_its_members_header(kind: Kind) -> None:
    policy = AttributionPolicy(
        order=[INSIGHTS], exceptions=[_center_mode(INSIGHTS, "infer-only")]
    )
    access = Access(kind, policy).automatic(INSIGHTS).person(GENERAL)
    for header in ("general", "insights", "nonsense", "not a code!", ["general", "insights"]):
        answer = access.call(_member(INSIGHTS), header)
        assert (answer.cost_center, answer.trace["s"], answer.trace["w"]) == (
            "insights",
            "ignored",
            "order",
        )
    # Someone who isn't a member still chooses.
    assert access.call(_member(), "general").trace["s"] == "header"
    assert access.call(_member(), "not a code!").trace["r"] == "cost-center"


@pytest.mark.parametrize("kind", KINDS)
def test_priorities_go_person_then_groups_in_the_administrators_order(kind: Kind) -> None:
    policy = AttributionPolicy(
        order=[INSIGHTS, SUPPORT, FINANCE],
        priorities=[
            _priority(TEAM, SUPPORT, group=True),
            _priority(CENTER_GROUPS[FINANCE], FINANCE, group=True),
            _priority(OTHER, FINANCE, SUPPORT),
        ],
    )
    access = Access(kind, policy).automatic(INSIGHTS).automatic(SUPPORT).automatic(FINANCE)
    everywhere = _member(INSIGHTS, SUPPORT, FINANCE, extra=[TEAM])
    assert access.call(everywhere).cost_center == "required.cs"
    assert access.call(everywhere).trace["w"] == "priority"
    assert access.call(_member(INSIGHTS, SUPPORT, FINANCE)).cost_center == "fin-310"
    assert access.call(_member(INSIGHTS, SUPPORT)).cost_center == "insights"
    other = AttributionCaller(OTHER, group_ids=everywhere.group_ids)
    assert access.call(other).cost_center == "fin-310"
    # A priority never reaches a center the token doesn't match.
    elsewhere = AttributionCaller(OTHER, group_ids=frozenset({CENTER_GROUPS[INSIGHTS]}))
    assert access.call(elsewhere).cost_center == "insights"


@pytest.mark.parametrize("kind", KINDS)
def test_an_own_default_outranks_the_order_but_the_organizations_does_not(kind: Kind) -> None:
    policy = AttributionPolicy(order=[INSIGHTS, SUPPORT])
    own = Access(kind, policy).person(INSIGHTS).person(SUPPORT, default=True)
    assert own.call(_member(INSIGHTS, SUPPORT)).cost_center == "required.cs"
    assert own.call(_member(INSIGHTS, SUPPORT)).trace["w"] == "default"
    shared = Access(kind, policy).person(INSIGHTS).person(GENERAL, default=True)
    assert shared.call(_member(INSIGHTS)).cost_center == "insights"


@pytest.mark.parametrize("kind", KINDS)
def test_an_undecided_call_is_refused_only_when_an_administrator_asks(kind: Kind) -> None:
    caller = _member(INSIGHTS, SUPPORT)
    for undecided in ("pick", "refuse"):
        policy = AttributionPolicy(undecided=undecided, order=[FINANCE])
        access = Access(kind, policy).automatic(INSIGHTS).automatic(SUPPORT)
        answer = access.call(caller)
        if undecided == "pick":
            assert answer.trace["w"] == "generous"
            continue
        assert (answer.status, answer.headers["x-mosaic-error"]) == (403, "cost-center-ambiguous")
        assert "insights, required.cs" in answer.body
        assert access.call(caller, "insights").allowed
        assert access.call(_member(INSIGHTS)).cost_center == "insights"


@pytest.mark.parametrize("kind", KINDS)
def test_group_overage_fails_closed_under_every_mode(kind: Kind) -> None:
    missing = AttributionCaller(MEGAN, groups_missing=True)
    for mode in ("header-optional", "header-required", "infer-only"):
        policy = AttributionPolicy(mode=mode, order=[INSIGHTS])
        access = Access(kind, policy).automatic(INSIGHTS).person(SUPPORT)
        for header in (None, "insights", "required.cs"):
            answer = access.call(missing, header)
            assert (answer.status, answer.trace["r"]) == (403, "groups-overage")
    # An undecidable call isn't quietly charged to the one grant that needs no group.
    refuse = AttributionPolicy(undecided="refuse", order=[INSIGHTS])
    access = Access(kind, refuse).automatic(INSIGHTS).person(GENERAL, default=True)
    assert access.call(missing).trace["r"] == "cost-center-ambiguous"
    assert access.call(missing, "general").cost_center == "general"


@pytest.mark.parametrize("kind", KINDS)
def test_a_priority_does_not_settle_a_token_that_lists_no_groups(kind: Kind) -> None:
    """Megan's first choice needs a group, so charging the second would be a quiet guess."""

    missing = AttributionCaller(MEGAN, groups_missing=True)
    priorities = [_priority(MEGAN, INSIGHTS, GENERAL)]
    refuse = AttributionPolicy(undecided="refuse", priorities=priorities)
    access = Access(kind, refuse).automatic(INSIGHTS).person(GENERAL, default=True)
    refused = access.call(missing)
    assert (refused.status, refused.headers["x-mosaic-error"]) == (403, "cost-center-ambiguous")
    assert "does not list your groups" in refused.body
    assert "Send the x-mosaic-cost-center header" in refused.body
    assert "set a priority" not in refused.body
    assert access.call(missing, "general").cost_center == "general"
    # With her groups in the token, the priority decides.
    assert access.call(_member(INSIGHTS)).trace["w"] == "priority"
    # An organization that lets the gateway pick still gets the next one she holds.
    pick = AttributionPolicy(priorities=priorities)
    picks = Access(kind, pick).automatic(INSIGHTS).person(GENERAL, default=True)
    assert picks.call(missing).cost_center == "general"


@pytest.mark.parametrize("kind", KINDS)
def test_an_undecided_refusal_never_offers_a_header_the_gateway_ignores(kind: Kind) -> None:
    policy = AttributionPolicy(
        undecided="refuse", exceptions=[_center_mode(INSIGHTS, "infer-only")]
    )
    access = Access(kind, policy).automatic(INSIGHTS).automatic(SUPPORT)
    refused = access.call(_member(INSIGHTS, SUPPORT), "insights")
    assert refused.headers["x-mosaic-error"] == "cost-center-ambiguous"
    assert "only an administrator can change this" in refused.body
    assert "Send the" not in refused.body


@pytest.mark.parametrize("kind", KINDS)
def test_a_refusal_lists_only_centers_the_callers_token_matches(kind: Kind) -> None:
    policy = AttributionPolicy(order=[INSIGHTS, SUPPORT, FINANCE])
    access = Access(kind, policy).automatic(INSIGHTS).automatic(FINANCE).person(SUPPORT, OTHER)
    refused = access.call(_member(INSIGHTS), "fin-310")
    assert refused.headers["x-mosaic-error"] == "cost-center"
    assert "insights" in refused.body
    assert "fin-310" not in refused.body and "required.cs" not in refused.body
    stranger = access.call(_member(), "insights")
    assert not stranger.allowed and "insights" not in stranger.body


# -- the compiled policy and its explanation agree -----------------------------------------------

POLICIES = {
    "none": None,
    "order": AttributionPolicy(order=[SUPPORT, INSIGHTS, GENERAL]),
    "required": AttributionPolicy(mode="header-required"),
    "infer-only": AttributionPolicy(mode="infer-only", order=[INSIGHTS]),
    "refuse": AttributionPolicy(undecided="refuse"),
    "refuse-ordered": AttributionPolicy(undecided="refuse", order=[GENERAL]),
    # Megan holds the first only through its group, which a token can leave out.
    "refuse-priority": AttributionPolicy(
        undecided="refuse", priorities=[_priority(MEGAN, INSIGHTS, GENERAL)]
    ),
    "mixed": AttributionPolicy(
        order=[FINANCE, INSIGHTS],
        priorities=[_priority(TEAM, SUPPORT, INSIGHTS, group=True), _priority(MEGAN, GENERAL)],
        exceptions=[
            _center_mode(FINANCE, "header-required"),
            AttributionException(
                scope="entitlement", entitlement_id="entitlement-4", mode="infer-only"
            ),
        ],
    ),
    "required-but-one": AttributionPolicy(
        mode="header-required",
        undecided="refuse",
        priorities=[_priority(TEAM, FINANCE, SUPPORT, group=True)],
        exceptions=[_center_mode(SUPPORT, "header-optional")],
    ),
}
CALLERS = [
    AttributionCaller(object_id, application=object_id == AGENT, group_ids=frozenset(groups))
    for object_id in (MEGAN, AGENT, OTHER)
    for size in (0, 1, 2, 4)
    for groups in itertools.combinations([*CENTER_GROUPS.values(), TEAM], size)
] + [
    AttributionCaller(object_id, application=object_id == AGENT, groups_missing=True)
    for object_id in (MEGAN, AGENT, OTHER)
]


def _everything(kind: Kind, policy: AttributionPolicy | None) -> Access:
    return (
        Access(kind, policy)
        .automatic(INSIGHTS)
        .person(GENERAL, default=True)
        .automatic(FINANCE)
        .automatic(SUPPORT)
        .person(FINANCE)
        .person(INSIGHTS, AGENT)
        .person(SUPPORT, AGENT, default=True)
        .person(SUPPORT)
    )


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("name", POLICIES)
def test_the_gateway_decides_what_the_explanation_says(kind: Kind, name: str) -> None:
    access = _everything(kind, POLICIES[name])
    # Malformed headers are refused before a grant is looked for, unless a mode ignores them.
    for caller, header in itertools.product(CALLERS, ("", *CODES.values(), "unknown")):
        expected = resolve(access.grants, caller, header=header)
        answer = access.call(caller, header or None)
        where = (kind, name, caller, header, answer.trace)
        assert answer.allowed == (expected.grant is not None), where
        if expected.grant is not None:
            assert answer.variables["mosaic-grant"] == access.identity(expected.grant), where
            assert answer.trace["s"] == expected.source, where
            assert answer.trace["w"] == (expected.reason or ""), where
        elif expected.refusal and name != "none" and expected.codes:
            assert answer.headers["x-mosaic-error"] == expected.refusal, where
            assert ", ".join(expected.codes) in answer.body, where
        elif not expected.codes and caller.groups_missing:
            assert answer.trace["r"] == "groups-overage", where


@pytest.mark.parametrize("kind", KINDS)
def test_no_policy_lets_a_caller_reach_a_grant_they_do_not_hold(kind: Kind) -> None:
    """The header and every setting only choose: each charge is one plain matching allows."""

    unset = _everything(kind, None)
    held = {
        caller: {
            code.casefold() for code in CODES.values() if unset.call(caller, code).allowed
        }
        for caller in CALLERS
    }
    for policy in POLICIES.values():
        access = _everything(kind, policy)
        for caller, header in itertools.product(CALLERS, (None, *CODES.values())):
            answer = access.call(caller, header)
            if answer.allowed:
                assert answer.cost_center in held[caller]


@pytest.mark.parametrize("kind", KINDS)
def test_every_rendered_expression_is_one_api_management_parses(kind: Kind) -> None:
    for policy in POLICIES.values():
        xml = ET.tostring(_everything(kind, policy).fragment, encoding="unicode")
        assert policy_expression_error(xml) is None


def test_without_a_policy_the_order_is_the_documented_one() -> None:
    access = _everything("model", None)
    order = [(grant.entitlement_id, why) for grant, why in ordered_grants(access.grants)]
    assert order == [
        ("entitlement-7", "default"),
        ("entitlement-2", "default"),
        ("entitlement-8", "oldest"),
        ("entitlement-6", "oldest"),
        ("entitlement-5", "oldest"),
        ("entitlement-1", "generous"),
        ("entitlement-3", "generous"),
        ("entitlement-4", "generous"),
    ]


def test_tokens_off_leaves_keys_alone() -> None:
    access = Access("model", AttributionPolicy(mode="header-required")).person(INSIGHTS)
    fragment = _model_fragment(
        _model_snapshot(
            grants=access.grants,
            settings=ModelAccessSettings(keys_enabled=True, entra_enabled=False),
        ),
    )
    answer = run_policy(fragment, Call(subscription=access.key(0)))
    assert answer.cost_center == "insights"


def test_reordering_a_priority_shows_in_the_apply_review() -> None:
    def described(*centers: str) -> list[str]:
        policy = AttributionPolicy(priorities=[_priority(TEAM, *centers, group=True)])
        access = Access("model", policy).automatic(INSIGHTS).automatic(SUPPORT)
        return [describe_attribution(grant) for grant in access.grants]

    before, after = described(INSIGHTS, SUPPORT), described(SUPPORT, INSIGHTS)
    assert before != after
    assert "position 1 in the priority for group" in before[0]
    assert "position 2 in the priority for group" in after[0]


def test_a_reviewed_policy_says_what_its_attribution_does() -> None:
    def described(policy: AttributionPolicy | None) -> str:
        access = _everything("model", policy)
        rendered = render_governed_policy(
            _model_publication(), _model_snapshot(grants=access.grants)
        )
        return " ".join(detail for facet in rendered.facets for detail in facet.details)

    assert "under their default cost center applies" in described(None)
    chosen = described(POLICIES["mixed"])
    assert "an administrator's priority" in chosen
    assert "2 of 8 grants are charged only when the call names their cost center" in chosen
    assert "The header is ignored for anyone who holds a grant" in chosen
    assert "nothing decides between two cost centers" in described(POLICIES["refuse"])
