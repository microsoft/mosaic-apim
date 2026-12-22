"""Answer rules narrow approval policies; anything unreadable stays with a person (ADR 0035)."""

import json
from copy import deepcopy
from typing import Any, cast

import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from mosaic_api.approval_answers import (
    answers_match,
    evaluate_answer_rule,
    require_policy_answer_evidence,
    validate_answer_rule,
)
from mosaic_api.approvals import (
    POLICY_SYSTEM_ACTOR,
    ApprovalAnswerRule,
    ApprovalDecisionProvenance,
    ApprovalPolicy,
    ApprovalPolicyDryRun,
    ApprovalPolicySaveInput,
)
from mosaic_api.auth import AuthContext
from mosaic_api.config import AuthMode, Environment, RepositoryBackend, Settings
from mosaic_api.domain import (
    AccessRequest,
    AccessRequestApproval,
    AccessRequestCreate,
    Entitlement,
    EntitlementSubject,
    RequestFormDefinition,
    RequestFormPublishInput,
)
from mosaic_api.errors import ConflictError, ValidationError
from mosaic_api.main import create_app
from mosaic_api.repositories.cosmos_entitlements import CosmosEntitlementRepository
from mosaic_api.request_forms import form_hash
from mosaic_api.services.directory import Actor
from mosaic_api.services.notification_events import access_request_event
from pydantic import ValidationError as SchemaError
from test_approval_workflows import ADMIN, NOW, RESOURCE, TENANT, USER, Harness, audit
from test_request_forms import (
    definition,
    flexible_definition,
    flexible_submission,
    submission,
    validated,
)

WRITE_IN = "A fictional write-in."
RULE: dict[str, Any] = {
    "formRevision": 1,
    "conditions": [
        {"questionId": "data", "operator": "oneOf", "optionIds": ["synthetic"]},
        {"questionId": "uses", "operator": "onlyFrom", "optionIds": ["synthetic"]},
        {"questionId": "ack", "operator": "acknowledged"},
    ],
}
SCALAR_RULE: dict[str, Any] = {
    "formRevision": 1, "conditions": [RULE["conditions"][0], RULE["conditions"][2]],
}
ACCEPTED = {"optionIds": ["synthetic"]}


def rule(value: dict[str, Any] = RULE) -> ApprovalAnswerRule:
    return ApprovalAnswerRule.model_validate(value)


async def publish(h: Harness, config: RequestFormDefinition, expected: int = 0) -> None:
    await h.entitlements.publish_request_form(ADMIN, RequestFormPublishInput(
        expected_revision=expected, definition=config, enable_confirmed=True,
    ))


async def answered(
    h: Harness, single: object = ACCEPTED, multiple: object = ACCEPTED,
    config: RequestFormDefinition | None = None, revision: int = 1, user: str = USER,
) -> AccessRequest:
    config = config or flexible_definition()
    body = flexible_submission(config, single, multiple).model_dump()
    if revision != 1:
        current = submission(config, revision)
        body |= {"revision": revision, "contextRevision": current.context_revision}
    created = await h.entitlements.create_access_request(
        Actor(tenant_id=TENANT, object_id=user),
        AccessRequestCreate.model_validate(
            {"resource": RESOURCE.model_dump(), "requestForm": body}
        ),
    )
    aged = created.model_copy(update={"created_at": NOW.replace(hour=1)})
    h.repository.access_requests[created.id] = aged
    return aged


async def ready(environment: str = "development") -> Harness:
    h = Harness()
    await h.seed(environment)
    await publish(h, flexible_definition())
    return h


async def run(h: Harness) -> None:
    await h.service.pause(ADMIN, False)
    await h.service.run_once(TENANT)


@pytest.mark.parametrize(
    "single,multiple,statuses,code",
    [
        (ACCEPTED, ACCEPTED, ["matched", "matched", "matched"], None),
        ({"optionIds": ["unsure"]}, ACCEPTED, ["notMatched", "matched", "matched"], None),
        # An accepted option can't hide an unaccepted one.
        (
            ACCEPTED, {"optionIds": ["synthetic", "unsure"]},
            ["matched", "notMatched", "matched"], None,
        ),
        (
            {"optionIds": [], "customText": WRITE_IN}, ACCEPTED,
            ["writeIn", "matched", "matched"], "answerWriteIn",
        ),
        (
            ACCEPTED, {"optionIds": ["synthetic"], "customText": WRITE_IN},
            ["matched", "writeIn", "matched"], "answerWriteIn",
        ),
    ],
)
def test_every_operator_and_write_ins(
    single: object, multiple: object, statuses: list[str], code: str | None
) -> None:
    config = flexible_definition()
    snapshot = validated(config, flexible_submission(config, single, multiple))
    evaluation, blocker = evaluate_answer_rule(rule(), form_hash(config), snapshot)
    assert [item.status for item in evaluation.conditions] == statuses
    assert (blocker.code if blocker else None) == code
    assert answers_match(evaluation) is (set(statuses) == {"matched"})
    assert WRITE_IN not in evaluation.model_dump_json()


def test_format_one_scalar_answers_and_missing_evidence() -> None:
    config = definition()
    snapshot = validated(config, submission(config))
    assert snapshot is not None
    evaluation, blocker = evaluate_answer_rule(rule(SCALAR_RULE), form_hash(config), snapshot)
    assert blocker is None and answers_match(evaluation)

    none, blocker = evaluate_answer_rule(rule(SCALAR_RULE), form_hash(config), None)
    assert blocker and blocker.code == "answerEvidenceMissing"
    assert not answers_match(none)

    for changed in ({"revision": 2}, {"schema_hash": "0" * 64}):
        _, blocker = evaluate_answer_rule(
            rule(SCALAR_RULE), form_hash(config), snapshot.model_copy(update=changed)
        )
        assert blocker and blocker.code == "answerFormStale"
    _, blocker = evaluate_answer_rule(rule(SCALAR_RULE), None, snapshot)
    assert blocker and blocker.code == "answerFormStale"

    # Not asked (outside its scope), not answered, and unreadable all need a person.
    unasked = snapshot.model_copy(
        update={"questions": [item for item in snapshot.questions if item.id != "data"]}
    )
    unanswered = snapshot.model_copy(
        update={"answers": [item for item in snapshot.answers if item.question_id != "ack"]}
    )
    for partial in (unasked, unanswered):
        _, blocker = evaluate_answer_rule(rule(SCALAR_RULE), form_hash(config), partial)
        assert blocker and blocker.code == "answerEvidenceMissing"
    broken = snapshot.model_copy(update={"answers": [
        item.model_copy(update={"value": "gone"}) if item.question_id == "data" else item
        for item in snapshot.answers
    ]})
    _, blocker = evaluate_answer_rule(rule(SCALAR_RULE), form_hash(config), broken)
    assert blocker and blocker.code == "answerEvidenceInvalid"


def test_an_unticked_optional_acknowledgment_is_not_accepted() -> None:
    payload = definition().model_dump()
    payload["questions"][3]["required"] = False
    config = RequestFormDefinition.model_validate(payload)
    body = submission(config).model_dump()
    body["answers"][3]["value"] = False
    snapshot = validated(config, type(submission(config)).model_validate(body))
    evaluation, blocker = evaluate_answer_rule(rule(SCALAR_RULE), form_hash(config), snapshot)
    assert blocker is None
    assert [item.status for item in evaluation.conditions] == ["matched", "notMatched"]


@pytest.mark.parametrize(
    "conditions",
    [
        [],
        [{"questionId": "data", "operator": "oneOf", "optionIds": []}],
        [{"questionId": "ack", "operator": "acknowledged", "optionIds": ["synthetic"]}],
        [{"questionId": "data", "operator": "oneOf", "optionIds": ["synthetic", "synthetic"]}],
        [{"questionId": "ack", "operator": "acknowledged"}] * 2,
        [{"questionId": "purpose", "operator": "contains", "optionIds": ["synthetic"]}],
    ],
)
def test_malformed_rules_are_rejected(conditions: list[dict[str, Any]]) -> None:
    with pytest.raises(SchemaError):
        rule({"formRevision": 1, "conditions": conditions})


@pytest.mark.parametrize(
    "condition",
    [
        {"questionId": "unknown", "operator": "acknowledged"},
        {"questionId": "purpose", "operator": "oneOf", "optionIds": ["synthetic"]},
        {"questionId": "charge", "operator": "acknowledged"},
        {"questionId": "uses", "operator": "oneOf", "optionIds": ["synthetic"]},
        {"questionId": "data", "operator": "oneOf", "optionIds": ["other"]},
    ],
)
def test_rules_must_fit_the_form_version_they_name(condition: dict[str, Any]) -> None:
    with pytest.raises(ValidationError) as refused:
        validate_answer_rule(
            rule({"formRevision": 1, "conditions": [condition]}), flexible_definition()
        )
    assert refused.value.details == {
        "reason": "invalidAnswerRule", "questionId": condition["questionId"],
    }


async def test_a_matching_policy_approves_and_records_what_it_relied_on() -> None:
    h = await ready()
    request = await answered(h)
    before = deepcopy(h.gateways.publications)
    policy = await h.policy(answerRule=RULE)
    await run(h)
    stored = h.repository.access_requests[request.id]
    assert stored.state == "approved" and stored.request_form == request.request_form
    assert h.gateways.publications == before
    provenance = stored.approval_provenance
    assert provenance is not None
    assert (provenance["policyRevision"], provenance["policyName"]) == (1, policy.name)
    assert provenance["answerEvidence"]["formRevision"] == 1
    assert provenance["answerEvidence"]["schemaHash"] == form_hash(flexible_definition())
    assert provenance["answerEvidence"]["conditions"][0]["optionIds"] == ["synthetic"]
    assert "formRevision:1" in provenance["matchedFacts"]
    # Limits still come only from the grant template.
    [grant] = h.repository.entitlements.values()
    assert grant.enforcement == policy.grant_template.enforcement

    events = json.dumps(
        [event.model_dump(mode="json") for event in h.repository.audit_events.values()]
    )
    assert '"questionIds": ["data", "uses", "ack"]' in events
    assert '"synthetic"' not in events
    [listed] = await h.entitlements.list_access_request_items(ADMIN, state="approved")
    assert listed.approval_provenance and "answerEvidence" not in listed.approval_provenance
    detail = await h.entitlements.access_request_detail(ADMIN, request.id)
    assert detail.approval_provenance == provenance


@pytest.mark.parametrize(
    "single,outcome,code",
    [
        ({"optionIds": ["unsure"]}, "notMatched", None),
        ({"optionIds": [], "customText": WRITE_IN}, "blocked", "answerWriteIn"),
    ],
)
async def test_other_answers_wait_for_a_person(
    single: object, outcome: str, code: str | None
) -> None:
    h = await ready()
    request = await answered(h, single)
    policy = await h.policy(answerRule=RULE)
    [evaluation] = await h.service.evaluate(ADMIN, request.id, [policy])
    assert evaluation.outcome == outcome
    assert [item.code for item in evaluation.blockers] == ([code] if code else [])
    assert WRITE_IN not in evaluation.model_dump_json()
    await run(h)
    assert h.repository.access_requests[request.id].state == "pending"
    assert not h.repository.entitlements


async def test_legacy_requests_and_policies_keep_their_behavior() -> None:
    h = Harness()
    await h.seed()
    legacy = await h.request("legacy-user")
    await publish(h, flexible_definition())
    recorded = await answered(h)
    plain = await h.policy(enabled=False)
    checked = await h.policy(answerRule=RULE, enabled=False)
    assert "answerRule" not in plain.model_dump() and "answerSchemaHash" not in plain.model_dump()

    async def outcome(request: AccessRequest, policy: ApprovalPolicy) -> tuple[str, list[str]]:
        [value] = await h.service.evaluate(
            ADMIN, request.id, [policy], persist=False, preview_disabled=True
        )
        return value.outcome, [item.code for item in value.blockers]

    assert await outcome(legacy, plain) == ("eligible", [])
    assert await outcome(legacy, checked) == ("blocked", ["answerEvidenceMissing"])
    assert await outcome(recorded, plain) == ("blocked", ["manualGovernanceReviewRequired"])
    assert await outcome(recorded, checked) == ("eligible", [])


async def test_environment_and_eligibility_still_win_over_matching_answers() -> None:
    h = await ready("production")
    config = RequestFormDefinition.model_validate({
        **flexible_definition().model_dump(),
        "questions": [
            {**item, "scope": {}} for item in flexible_definition().model_dump()["questions"]
        ],
    })
    await publish(h, config, 1)
    resolved = await h.entitlements.resolve_request_form(
        Actor(tenant_id=TENANT, object_id=USER),
        cast(Any, AccessRequestCreate.model_validate({"resource": RESOURCE.model_dump()})),
    )
    body = flexible_submission(config, ACCEPTED, ACCEPTED).model_dump()
    request = await h.entitlements.create_access_request(
        Actor(tenant_id=TENANT, object_id=USER),
        AccessRequestCreate.model_validate({
            "resource": RESOURCE.model_dump(),
            "requestForm": {
                **body, "revision": 2, "contextRevision": resolved.context_revision,
            },
        }),
    )
    scope = {"environments": ["production"], "resourceKinds": ["modelApi"]}
    policy = await h.policy(
        answerRule={**RULE, "formRevision": 2}, scope=scope, minimumRequestAgeSeconds=0
    )
    [evaluation] = await h.service.evaluate(ADMIN, request.id, [policy])
    assert evaluation.outcome == "blocked"
    assert [item.code for item in evaluation.blockers] == ["productionOptIn"]
    assert evaluation.answers and answers_match(evaluation.answers)

    h.gateways.gateways["gateway"] = h.gateways.gateways["gateway"].model_copy(
        update={"environment": "development"}
    )
    moved = await h.policy(answerRule={**RULE, "formRevision": 2}, minimumRequestAgeSeconds=0)
    [evaluation] = await h.service.evaluate(ADMIN, request.id, [moved])
    assert evaluation.blockers[0].code == "environmentChanged"
    await run(h)
    assert not h.repository.entitlements


async def test_a_new_form_version_stops_new_matches_until_the_policy_is_rechecked() -> None:
    h = await ready()
    earlier = await answered(h, user="earlier-user")
    policy = await h.policy(answerRule=RULE)
    changed = flexible_definition().model_dump()
    changed["questions"][1]["options"][0]["label"] = "Public, synthetic or internal"
    config = RequestFormDefinition.model_validate(changed)
    await publish(h, config, 1)
    later = await answered(h, config=config, revision=2)

    [old] = await h.service.evaluate(ADMIN, earlier.id, [policy])
    [new] = await h.service.evaluate(ADMIN, later.id, [policy])
    assert old.outcome == "eligible"
    assert new.outcome == "blocked" and new.blockers[0].code == "answerFormStale"
    assert new.answers and new.answers.recorded_form_revision == 2

    # The saved version may stay; a new rule must read the active form.
    kept = await h.service.save_policy(ADMIN, ApprovalPolicySaveInput.model_validate({
        **_input(policy), "description": "Same rule", "expectedRevision": 1,
        "enableConfirmed": True,
    }), policy.id)
    assert kept.revision == 2 and kept.answer_rule == policy.answer_rule
    with pytest.raises(ConflictError) as stale:
        await h.policy(answerRule=RULE)
    assert stale.value.details == {"reason": "answerFormStale", "revision": 2}
    rechecked = await h.service.save_policy(ADMIN, ApprovalPolicySaveInput.model_validate({
        **_input(kept), "answerRule": {**RULE, "formRevision": 2}, "expectedRevision": 2,
        "enableConfirmed": True,
    }), policy.id)
    [now] = await h.service.evaluate(ADMIN, later.id, [rechecked])
    assert now.outcome == "eligible"


def _input(policy: ApprovalPolicy) -> dict[str, Any]:
    fields = set(ApprovalPolicySaveInput.model_fields) & set(ApprovalPolicy.model_fields)
    return policy.model_dump(include=fields)


async def test_dry_run_explains_a_draft_without_saving_or_approving() -> None:
    h = await ready()
    request = await answered(h)
    policy = await h.policy(enabled=False, answerRule=RULE)
    draft = {**_input(policy), "answerRule": SCALAR_RULE}
    [result] = await h.service.dry_run(ADMIN, ApprovalPolicyDryRun.model_validate(
        {"requestIds": [request.id], "policy": draft}
    ))
    assert result.outcome == "eligible" and result.answers
    assert [item.question_id for item in result.answers.conditions] == ["data", "ack"]
    assert await h.service.list_policies(ADMIN) == [policy]
    assert not h.repository.entitlements and not h.approvals.evaluations
    draft["answerRule"] = {"formRevision": 1, "conditions": [
        {"questionId": "charge", "operator": "acknowledged"},
    ]}
    with pytest.raises(ValidationError, match="typed answer"):
        await h.service.dry_run(ADMIN, ApprovalPolicyDryRun.model_validate(
            {"requestIds": [request.id], "policy": draft}
        ))


async def test_a_rule_changed_mid_evaluation_cannot_commit(monkeypatch: Any) -> None:
    h = await ready()
    request = await answered(h)
    policy = await h.policy(answerRule=RULE)
    original = h.entitlements.approve_access_request

    async def change_first(*args: Any, **kwargs: Any) -> AccessRequest:
        await h.service.save_policy(ADMIN, ApprovalPolicySaveInput.model_validate({
            **_input(policy), "answerRule": SCALAR_RULE, "expectedRevision": 1,
            "enableConfirmed": True,
        }), policy.id)
        return await original(*args, **kwargs)

    monkeypatch.setattr(h.entitlements, "approve_access_request", change_first)
    await run(h)
    assert h.repository.access_requests[request.id].state == "pending"
    assert not h.repository.entitlements


async def test_write_guards_do_not_trust_the_evaluator() -> None:
    h = await ready()
    matching = await answered(h)
    other = await answered(h, {"optionIds": ["unsure"]}, user="other-user")
    policy = await h.policy(answerRule=RULE)
    assert policy.answer_rule and policy.answer_schema_hash
    base: dict[str, Any] = {
        "origin": "policy", "actorObjectId": POLICY_SYSTEM_ACTOR, "policyId": policy.id,
        "policyRevision": 1, "contextRevision": "a" * 64,
    }
    evidence = {
        "formRevision": 1, "schemaHash": policy.answer_schema_hash,
        "conditions": RULE["conditions"],
    }
    good = ApprovalDecisionProvenance.model_validate({**base, "answerEvidence": evidence})
    require_policy_answer_evidence(matching, good, policy)
    with pytest.raises(ConflictError, match="don't match"):
        await h.entitlements.approve_access_request(
            Actor(tenant_id=TENANT, object_id=POLICY_SYSTEM_ACTOR), other.id,
            AccessRequestApproval(), provenance=good,
        )
    bare = ApprovalDecisionProvenance.model_validate(base)
    with pytest.raises(ConflictError) as unchecked:
        require_policy_answer_evidence(matching, bare)
    assert unchecked.value.details["reason"] == "manualGovernanceReviewRequired"
    with pytest.raises(ConflictError) as changed:
        require_policy_answer_evidence(matching, bare, policy)
    assert changed.value.details["reason"] == "answerRuleChanged"
    with pytest.raises(ConflictError):
        require_policy_answer_evidence(
            matching.model_copy(update={"request_form": None}), good, policy
        )
    with pytest.raises(SchemaError):
        ApprovalDecisionProvenance.model_validate({
            "actorObjectId": "admin", "answerEvidence": evidence,
        })
    cosmos = object.__new__(CosmosEntitlementRepository)
    grant = Entitlement(
        id="grant", tenant_id=TENANT, resource=RESOURCE,
        subject=EntitlementSubject(kind="user", id="person"),
    )
    with pytest.raises(ConflictError, match="don't match"):
        await cosmos.approve_access_request_with_events(
            other, grant, [audit()], [access_request_event(other)],
            provenance=good, policy_guard=policy,
        )
    assert not h.repository.entitlements


def test_policies_with_rules_round_trip_and_older_documents_still_load() -> None:
    document = {
        "id": "policy", "tenantId": TENANT, "name": "Rule", "revision": 3,
        "scope": {"environments": ["development"], "resourceKinds": ["modelApi"]},
        "schedule": {"timeZone": "UTC", "windows": [
            {"daysOfWeek": [0], "startTime": "09:00", "endTime": "17:00"},
        ]},
        "grantTemplate": {"enforcement": {"requests": {"callQuota": 10, "callQuotaPeriod": "Daily",
            "counterKeyExpression": "@(context.Subscription.Id)"}}},
    }
    assert ApprovalPolicy.model_validate(document).answer_rule is None
    policy = ApprovalPolicy.model_validate(
        {**document, "answerRule": RULE, "answerSchemaHash": "0" * 64}
    )
    assert ApprovalPolicy.model_validate_json(policy.model_dump_json()) == policy


async def test_answer_rules_are_admin_only_over_http() -> None:
    h = await ready()
    request = await answered(h)

    class Auth:
        roles = frozenset({"User"})

        async def authenticate(self, _request: Request) -> AuthContext:
            return AuthContext(object_id="someone", tenant_id=TENANT, roles=self.roles)

        async def close(self) -> None:
            pass

    settings = Settings(
        environment=Environment.TEST, auth_mode=AuthMode.LOCAL,
        repository_backend=RepositoryBackend.MEMORY, tenant_id=TENANT,
    )
    policy = await h.policy(enabled=False, answerRule=RULE)
    body = json.loads(policy.model_dump_json(
        include=set(ApprovalPolicySaveInput.model_fields) & set(ApprovalPolicy.model_fields)
    ))
    with TestClient(create_app(settings)) as client:
        app = cast(Any, client.app)
        app.state.entitlement_service = h.entitlements
        app.state.approval_service = h.service
        app.state.authenticator = auth = Auth()
        dry_run = {"requestIds": [request.id], "policy": body}
        assert client.post("/api/v1/approval-policies", json=body).status_code == 403
        assert client.post("/api/v1/approval-policies/dry-run", json=dry_run).status_code == 403
        auth.roles = frozenset({"Admin"})
        created = client.post("/api/v1/approval-policies", json=body)
        assert created.status_code == 201, created.text
        assert created.json()["answerRule"]["formRevision"] == 1
        # The schema hash is the service's own evidence, so a caller can't supply it.
        forged = client.post(
            "/api/v1/approval-policies", json={**body, "answerSchemaHash": "0" * 64}
        )
        assert forged.status_code == 422
        preview = client.post("/api/v1/approval-policies/dry-run", json=dry_run)
        assert preview.status_code == 200, preview.text
        assert preview.json()[0]["answers"]["conditions"][0]["status"] == "matched"
